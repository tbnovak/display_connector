import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from src.controller.display_events import DisplayEventsMixin
from src.controller.navigation import NavigationMixin
from src.controller.spoolman import SpoolmanMixin
from src.controller.wifi_settings import WifiSettingsMixin
from src.elegoo_display import ElegooDisplayMapper
from src.elegoo_display.spool_screens import ElegooSpoolScreensMixin
from src.elegoo_display.wifi_screens import ElegooWifiScreensMixin
from src.mapping import (
    PAGE_MAIN,
    PAGE_PRINTING,
    PAGE_PRINTING_FILAMENT,
    PAGE_SETTINGS_WIFI,
    PAGE_SETTINGS_WIFI_CONFIRM,
    PAGE_SETTINGS_WIFI_ERROR,
    PAGE_SPOOLS,
    PAGE_SPOOL_MENU,
)
from src.openneptune_display import OpenNeptuneDisplayMapper
from src.spoolman import format_weight, is_low, parse_spool, rgb565, sort_spools, spool_label


def spool_data(spool_id, name="Grey", material="PETG", **fields):
    filament = {"id": 1, "name": name, "material": material, "color_hex": "828282"}
    filament.update(fields.pop("filament", {}))
    return {"id": spool_id, "filament": filament, "remaining_weight": 500.0, "archived": False, **fields}


def spool(spool_id, *args, **kwargs):
    return parse_spool(spool_data(spool_id, *args, **kwargs))


# Labels and parsing

def test_rgb565():
    assert rgb565("FFFFFF") == 65535
    assert rgb565("#ff0000") == 63488
    assert rgb565("0000FF80") == 31  # with alpha
    assert rgb565("") == rgb565(None) == rgb565("808080")


def test_parse_spool_with_fields_left_out():
    # Spoolman omits unset fields; only the id and filament are certain
    parsed = parse_spool({"id": 7, "filament": {"id": 1}})
    assert parsed["remaining"] is None and parsed["last_used"] == "" and parsed["vendor"] == ""
    assert parsed["colors"] == [rgb565(None)]
    assert format_weight(parsed) == "" and not is_low(parsed)
    assert spool_label(parsed, 18) == "#7"


def test_parse_multicolor_spool():
    parsed = spool(1, filament={"color_hex": None, "multi_color_hexes": "381667,090A0A"})
    assert parsed["colors"] == [rgb565("381667"), rgb565("090A0A")]


def test_weight():
    assert format_weight(spool(1, remaining_weight=109.6)) == "110 g"
    assert format_weight(spool(1, remaining_weight=-3.0)) == "0 g"
    assert is_low(spool(1, remaining_weight=2.3)) and not is_low(spool(1))


@pytest.mark.parametrize("name, material, label", [
    ("Sky Blue", "PLA+", "#36 PLA+ Sky Blue"),
    ("RAPID PETG Grey", "PETG", "#36 PETG Grey"),  # material isn't repeated
    ("White (Glow Blue)", "PLA", "#36 PLA White"),
    ("Silk Purple Black PLA", "PLA", "#36 PLA Black"),
    ("Unbelievablylongname", "PLA", "#36 PLA Unbeliev.."),
    ("", "PLA", "#36 PLA"),
])
def test_spool_label(name, material, label):
    assert spool_label(spool(36, name, material), 18) == label
    assert len(label) <= 18


def test_sort_active_then_recent_then_unused():
    spools = [
        spool(5), spool(2),
        spool(3, last_used="2026-12-01T10:00:00Z"),
        spool(4, last_used="2026-12-08T10:00:00Z"),
        spool(9),
    ]
    assert [s["id"] for s in sort_spools(spools, 9)] == [9, 4, 3, 2, 5]
    assert [s["id"] for s in sort_spools(spools, None)] == [4, 3, 2, 5, 9]


# Screens

class FakeDisplay(ElegooSpoolScreensMixin, ElegooWifiScreensMixin):
    def __init__(self):
        self.mapper = ElegooDisplayMapper()
        self._serial_lock = asyncio.Lock()
        self.extra_response_actions = {}
        self.sent = []
        self.special_page_handling = AsyncMock()
        self.write = AsyncMock()

    async def _execute_command(self, command, timeout=None):
        self.sent.append(command)

    async def navigate_to(self, page_id):
        self.sent.append(f"page {page_id}")
        self.sent += self.page_entry_commands(page_id)


async def on_page():
    return True


@pytest.mark.asyncio
async def test_list_fills_rows_and_hides_the_rest():
    display = FakeDisplay()
    await display.draw_spool_list([spool(36), spool(8, remaining_weight=2.0)], 0, 36, None, on_page)
    assert 'b[40].txt="Spools"' in display.sent
    assert 'b[27].txt="Page 1/1"' in display.sent and 'b[28].txt="2 spools"' in display.sent
    assert 'b[4].txt="#36 PETG Grey"' in display.sent and 'b[7].txt="#8 PETG Grey"' in display.sent
    assert any(command.startswith("xstr") and command.endswith('"2 g"') for command in display.sent)
    assert "vis b[6],1" in display.sent and "vis b[9],0" in display.sent
    # The WiFi icons and switch never show
    assert "vis b[5],0" in display.sent and "vis b[41],0" in display.sent


@pytest.mark.asyncio
async def test_nothing_is_drawn_after_leaving_the_page():
    async def gone():
        return False

    display = FakeDisplay()
    await display.draw_spool_list([spool(1)], 0, None, None, gone)
    await display.draw_spool_strip(PAGE_MAIN, spool(1), "", gone)
    assert display.sent == []


@pytest.mark.asyncio
async def test_quotes_in_names_cannot_end_the_command():
    display = FakeDisplay()
    await display.draw_spool_strip(PAGE_MAIN, spool(1, 'A"B\\'), "", on_page)
    assert any('"#1 PETG A\'B\\\\"' in command for command in display.sent)


def test_spool_list_header_stays_off_the_wifi_list():
    # Both are the same stock page; only the spool list's title may change
    display = FakeDisplay()
    display.stage_spool_list("Loading...")
    assert display.page_entry_commands(display.mapper.map_page(PAGE_SPOOLS))
    assert not display.page_entry_commands(display.mapper.map_page(PAGE_SETTINGS_WIFI))


# Controller

class FakeController(SpoolmanMixin, WifiSettingsMixin, NavigationMixin, DisplayEventsMixin):
    """The real spool, navigation and touch code, on a fake display and Moonraker."""

    def __init__(self, loop, history=(PAGE_MAIN,)):
        self._loop = loop
        self.display = FakeDisplay()
        self.history = list(history)
        self._history_lock = asyncio.Lock()
        self._filename_lock = asyncio.Lock()
        self._thumbnail_task = None
        self._thumbnail_displayed = True
        self._last_thumbnail_request = None
        self._bed_leveling_complete = False
        self.current_filename = None
        self.printing_selected_heater = "extruder"
        self.printing_target_temps = {"extruder": 0}
        self.printing_selected_temp_increment = "10"
        self.display.update_printing_heater_settings_ui = AsyncMock()
        self.display.update_printing_temperature_increment_ui = AsyncMock()
        self._init_wifi_settings()
        self._init_spoolman()
        self.spoolman_enabled = True
        self.active = 36
        self.components = ["spoolman"]
        self.connected_to_spoolman = True
        self.fail = None
        self.requests = []
        self.actions = []

    def execute_action(self, action):
        self.actions.append(action)
        if action.startswith("spool_"):
            self.handle_spool_action(action)

    async def _send_moonraker_request(self, method, params=None):
        self.requests.append((method, params))
        if method == self.fail:
            return {"error": {"code": 500, "message": "failed"}}
        if method == "server.info":
            return {"result": {"components": self.components}}
        if method == "server.spoolman.status":
            return {"result": {"spoolman_connected": self.connected_to_spoolman, "spool_id": self.active}}
        if method == "server.spoolman.post_spool_id":
            self.active = params.get("spool_id")
            return {"result": {"spool_id": self.active}}
        assert method == "server.spoolman.proxy" and params["request_method"] == "GET"
        if params["path"] == "/v1/spool":
            return {"result": {"response": [spool_data(i) for i in range(30, 40)], "error": None}}
        return {"result": {"response": spool_data(int(params["path"].rsplit("/", 1)[1])), "error": None}}

    def posted(self):
        return [params for method, params in self.requests if method == "server.spoolman.post_spool_id"]


async def settle(controller):
    for _ in range(50):
        await asyncio.sleep(0)


async def open_menu(controller, row):
    controller.handle_spool_action("spool_open")
    await settle(controller)
    controller.handle_response(131, row + 1)
    await settle(controller)
    assert controller.history[-1] == PAGE_SPOOL_MENU


@pytest.mark.asyncio
async def test_detect_spoolman():
    controller = FakeController(asyncio.get_running_loop())
    await controller.detect_spoolman()
    await settle(controller)
    assert controller.spoolman_enabled and controller.active_spool["id"] == 36
    assert any('"#36 PETG Grey"' in command for command in controller.display.sent)


@pytest.mark.asyncio
async def test_nothing_changes_without_spoolman():
    controller = FakeController(asyncio.get_running_loop())
    controller.components = []
    await controller.detect_spoolman()
    await controller.show_spool_strip(PAGE_MAIN)
    controller.handle_spool_action("spool_open")
    controller.handle_spoolman_notification()
    await settle(controller)
    assert controller.history == [PAGE_MAIN] and controller.display.sent == []


@pytest.mark.asyncio
async def test_display_without_the_pages_never_asks():
    controller = FakeController(asyncio.get_running_loop())
    controller.spoolman_enabled = False
    controller.display.mapper = OpenNeptuneDisplayMapper()
    await controller.detect_spoolman()
    assert not controller.spoolman_enabled and controller.requests == []


@pytest.mark.asyncio
async def test_use_another_spool():
    controller = FakeController(asyncio.get_running_loop())
    await open_menu(controller, 1)
    assert controller.selected_spool["id"] == 30
    controller.handle_response(136, 1)
    await settle(controller)
    assert controller.posted() == [{"spool_id": 30}]
    assert controller.history == [PAGE_MAIN] and controller.active_spool["id"] == 30


@pytest.mark.asyncio
async def test_active_spool_is_first_and_can_be_cleared():
    controller = FakeController(asyncio.get_running_loop())
    await open_menu(controller, 0)
    assert 'b[4].txt="Stop using"' in controller.display.sent
    controller.handle_response(136, 1)
    await settle(controller)
    assert controller.posted() == [{}]
    assert controller.active_spool is None and controller.history == [PAGE_MAIN]


@pytest.mark.asyncio
async def test_swap_while_printing_goes_back_to_the_filament_page():
    controller = FakeController(asyncio.get_running_loop(), [PAGE_PRINTING, PAGE_PRINTING_FILAMENT])
    await controller.handle_custom_touch(130, 406)
    await settle(controller)
    assert controller.history[-1] == PAGE_SPOOLS
    assert controller._on_spool_page_of_a_print(PAGE_SPOOLS)
    controller.handle_response(131, 2)
    await settle(controller)
    controller.handle_response(136, 1)
    await settle(controller)
    assert controller.history == [PAGE_PRINTING, PAGE_PRINTING_FILAMENT]
    assert controller.posted() == [{"spool_id": 30}]


@pytest.mark.asyncio
async def test_filament_page_keeps_its_back_arrow():
    controller = FakeController(asyncio.get_running_loop(), [PAGE_PRINTING, PAGE_PRINTING_FILAMENT])
    controller.handle_response(28, 0)
    await settle(controller)
    assert controller.history == [PAGE_PRINTING]


@pytest.mark.asyncio
async def test_failed_change_is_reported():
    controller = FakeController(asyncio.get_running_loop())
    await open_menu(controller, 1)
    controller.fail = "server.spoolman.post_spool_id"
    controller.handle_response(136, 1)
    await settle(controller)
    assert controller.history == [PAGE_MAIN, PAGE_SPOOLS, PAGE_SETTINGS_WIFI_ERROR]
    assert controller.active_spool_id == 36


@pytest.mark.asyncio
async def test_spoolman_offline():
    controller = FakeController(asyncio.get_running_loop())
    controller.connected_to_spoolman = False
    controller.fail = "server.spoolman.proxy"
    controller.refresh_active_spool()
    controller.handle_spool_action("spool_open")
    await settle(controller)
    assert controller.spool_message == "Spool #36 (offline)"
    assert controller.spools_status == "Unavailable"


@pytest.mark.asyncio
async def test_change_during_a_refresh_is_not_missed():
    controller = FakeController(asyncio.get_running_loop())
    controller.refresh_active_spool()
    await asyncio.sleep(0)
    controller.active = 31
    controller.handle_spoolman_notification()
    await settle(controller)
    assert controller.active_spool["id"] == 31


def test_shared_pages_keep_their_wifi_actions():
    for page, logical, component, action in (
        (131, PAGE_SETTINGS_WIFI, 1, "wifi_select_0"),
        (131, PAGE_SETTINGS_WIFI, 12, "wifi_toggle"),
        (136, PAGE_SETTINGS_WIFI_CONFIRM, 1, "wifi_confirm_yes"),
        (131, PAGE_SPOOLS, 1, "spool_select_0"),
        (131, PAGE_SPOOLS, 12, ""),
        (136, PAGE_SPOOL_MENU, 3, ""),
    ):
        controller = SimpleNamespace(
            display=SimpleNamespace(extra_response_actions={}), history=[logical], execute_action=MagicMock()
        )
        DisplayEventsMixin.handle_response(controller, page, component)
        controller.execute_action.assert_called_once_with(action)
