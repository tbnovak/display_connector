"""Choosing the active Spoolman spool on the touch screen, through Moonraker, for DisplayController."""

import asyncio

from src.mapping import (
    PAGE_MAIN,
    PAGE_PRINTING,
    PAGE_PRINTING_FILAMENT,
    PAGE_SPOOLS,
    PAGE_SPOOL_MENU,
)
from src.elegoo_display.spool_screens import SPOOL_ROWS_PER_PAGE
from src.spoolman import parse_spool, sort_spools
from src.controller.common import (
    logger,
)

# Seconds to wait for Moonraker, which in turn asks the Spoolman server
SPOOLMAN_TIMEOUT = 10

# Pages with a line for the active spool, which opens the spool list
SPOOL_STRIP_PAGES = (PAGE_MAIN, PAGE_PRINTING_FILAMENT)
SPOOL_PAGES = (PAGE_SPOOLS, PAGE_SPOOL_MENU)


class SpoolmanError(Exception):
    """Moonraker or Spoolman refused a request or could not be reached."""


class SpoolmanMixin:
    """Active spool line, spool list and spool menu.

    All of it stays hidden unless Moonraker has a [spoolman] section. Moonraker
    does the filament tracking; this only tells it which spool is in use.
    """

    def _init_spoolman(self):
        self.spoolman_enabled = False
        self.active_spool_id = None
        self.active_spool = None  # its details, None while they aren't known
        self.spool_message = "Loading spool..."  # shown while active_spool is None
        self.spools = []
        self.spools_page = 0
        self.spools_status = None  # replaces the page number in the list header
        self.selected_spool = None  # spool whose menu is shown
        self._spool_task = None
        self._spool_load_task = None
        self._spool_refresh_task = None
        self._spool_refresh_again = False

    async def _spoolman_request(self, method, params=None):
        try:
            answer = await asyncio.wait_for(
                self._send_moonraker_request(method, params), SPOOLMAN_TIMEOUT
            )
        except (asyncio.TimeoutError, ConnectionError) as e:
            raise SpoolmanError(f"{method}: {e or 'timed out'}") from e
        if "result" not in answer:
            raise SpoolmanError(f"{method}: {answer.get('error')}")
        return answer["result"]

    async def _spoolman_get(self, path, query=None):
        """GET from Spoolman itself, by way of Moonraker's proxy."""
        params = {"request_method": "GET", "path": path, "use_v2_response": True}
        if query:
            params["query"] = query
        result = await self._spoolman_request("server.spoolman.proxy", params)
        if result.get("error"):
            raise SpoolmanError(f"{path}: {result['error']}")
        return result["response"]

    async def detect_spoolman(self):
        """Once connected to Moonraker: is Spoolman set up there, and which spool is in use?"""
        if self._page_id(PAGE_SPOOLS) is None:
            return
        try:
            info = await self._spoolman_request("server.info")
        except SpoolmanError as e:
            logger.warning(f"Could not check for Spoolman: {e}")
            return
        self.spoolman_enabled = "spoolman" in info.get("components", [])
        if self.spoolman_enabled:
            self.refresh_active_spool()

    def handle_spoolman_notification(self):
        """The active spool or the Spoolman connection changed, here or in a web UI."""
        if self.spoolman_enabled:
            self.refresh_active_spool()

    def refresh_active_spool(self):
        """Reload the active spool in the background and redraw its line."""
        if self._spool_refresh_task and not self._spool_refresh_task.done():
            # The running one may already have read the old spool
            self._spool_refresh_again = True
            return
        self._spool_refresh_task = self._loop.create_task(self._refresh_active_spool())

    async def _refresh_active_spool(self):
        while True:
            self._spool_refresh_again = False
            await self._load_active_spool()
            if not self._spool_refresh_again:
                break
        await self._draw_spool_strip()

    async def _load_active_spool(self):
        try:
            status = await self._spoolman_request("server.spoolman.status")
            spool_id = status.get("spool_id")
            if spool_id != self.active_spool_id:
                self.active_spool = None
            self.active_spool_id = spool_id
            if spool_id is None:
                self.spool_message = "No spool selected"
                return
            self.spool_message = f"Spool #{spool_id}"
            if not status.get("spoolman_connected"):
                # Keep showing what is known about it, if anything
                self.spool_message += " (offline)"
                return
            self.active_spool = parse_spool(await self._spoolman_get(f"/v1/spool/{spool_id}"))
        except SpoolmanError as e:
            logger.warning(f"Could not load the active spool: {e}")

    async def show_spool_strip(self, page):
        """Page entry: show what is known, then reload, since printing uses filament up."""
        if self.spoolman_enabled and page in SPOOL_STRIP_PAGES:
            await self._draw_spool_strip()
            self.refresh_active_spool()

    async def _on_page(self, page):
        async with self._history_lock:
            return bool(self.history) and self.history[-1] == page

    async def _draw_spool_strip(self):
        for page in SPOOL_STRIP_PAGES:
            if await self._on_page(page):
                await self.display.draw_spool_strip(
                    page, self.active_spool, self.spool_message,
                    lambda page=page: self._on_page(page),
                )

    async def show_spool_list(self):
        """Page entry, also when coming back from the menu."""
        if await self._on_page(PAGE_SPOOLS):
            await self.display.draw_spool_list(
                self.spools, self.spools_page, self.active_spool_id, self.spools_status,
                lambda: self._on_page(PAGE_SPOOLS),
            )

    def _run_spool_task(self, coro):
        """Run one spool operation at a time; taps while one is running are ignored."""
        if self._spool_task is not None and not self._spool_task.done():
            coro.close()
            return
        self._spool_task = self._loop.create_task(coro)

    def handle_spool_action(self, action):
        if not self.spoolman_enabled:
            return
        if action == "spool_open":
            self._run_spool_task(self._open_spool_list())
        elif action == "spool_refresh":
            self._load_spools()
        elif action in ("spool_page_prev", "spool_page_next"):
            self._run_spool_task(self._change_spool_page(-1 if action == "spool_page_prev" else 1))
        elif action.startswith("spool_select_"):
            index = self.spools_page * SPOOL_ROWS_PER_PAGE + int(action.rsplit("_", 1)[1])
            if index < len(self.spools):
                self._run_spool_task(self._open_spool_menu(self.spools[index]))
        elif action == "spool_menu_use":
            self._run_spool_task(self._toggle_selected_spool())
        elif action == "spool_menu_cancel":
            self._run_spool_task(self._leave_spool_menu())

    async def _open_spool_list(self):
        self.spools_page = 0
        self.spools_status = "Loading..."
        self.display.stage_spool_list(self.spools_status)
        self._load_spools()
        await self._navigate_to_page(PAGE_SPOOLS)

    def _load_spools(self):
        """Reload the list in the background; the spools already shown stay usable."""
        if self._spool_load_task is None or self._spool_load_task.done():
            self._spool_load_task = self._loop.create_task(self._fetch_spools())

    async def _fetch_spools(self):
        self.spools_status = "Loading..."
        await self.display.draw_spool_status(self.spools_status, lambda: self._on_page(PAGE_SPOOLS))
        try:
            status = await self._spoolman_request("server.spoolman.status")
            self.active_spool_id = status.get("spool_id")
            spools = await self._spoolman_get("/v1/spool", "allow_archived=false")
            self.spools = sort_spools([parse_spool(spool) for spool in spools], self.active_spool_id)
            self.spools_status = None if self.spools else "No spools"
        except SpoolmanError as e:
            logger.warning(f"Could not load the spools: {e}")
            self.spools_status = "Unavailable"
        self.spools_page = min(self.spools_page, self._last_spool_page())
        await self.show_spool_list()

    def _last_spool_page(self):
        return max(0, (len(self.spools) - 1) // SPOOL_ROWS_PER_PAGE)

    async def _change_spool_page(self, step):
        page = min(max(self.spools_page + step, 0), self._last_spool_page())
        if page != self.spools_page:
            self.spools_page = page
            await self.show_spool_list()

    async def _open_spool_menu(self, spool):
        if not await self._on_page(PAGE_SPOOLS):
            return
        self.selected_spool = spool
        self.display.stage_spool_menu(spool, spool["id"] == self.active_spool_id)
        await self._navigate_to_page(PAGE_SPOOL_MENU)

    async def _leave_spool_menu(self):
        if await self._on_page(PAGE_SPOOL_MENU):
            await self._go_back()

    async def _toggle_selected_spool(self):
        """Use the spool in the menu, or stop using it if it is the active one."""
        spool = self.selected_spool
        if spool is None or not await self._on_page(PAGE_SPOOL_MENU):
            return
        use = spool["id"] != self.active_spool_id
        # Without a spool_id Moonraker clears the active spool
        params = {"spool_id": spool["id"]} if use else {}
        try:
            await self._spoolman_request("server.spoolman.post_spool_id", params)
        except SpoolmanError as e:
            logger.error(f"Could not change the active spool: {e}")
            if await self._on_page(PAGE_SPOOL_MENU):
                await self._wifi_show_message(
                    f"Spool #{spool['id']}", ["Could not change the spool"], error=True
                )
            return
        logger.info(f"Active spool set to {spool['id'] if use else None}")
        self.active_spool_id = spool["id"] if use else None
        self.active_spool = spool if use else None
        self.spool_message = "No spool selected"
        # Back to where the list was opened from, which shows the spool now in use
        async with self._history_lock:
            if self.history[-1:] != [PAGE_SPOOL_MENU]:
                return
            self.history.pop()
        await self._go_back()

    def _on_spool_page_of_a_print(self, page):
        """Is this a spool page opened while printing? It has to close with the print."""
        return page in SPOOL_PAGES and PAGE_PRINTING in self.history
