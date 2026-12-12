"""Spoolman screens (stock wifi_list and "Leveling mode" pages) for ElegooDisplayCommunicator."""

from src.mapping import (
    PAGE_MAIN,
    PAGE_PRINTING_FILAMENT,
    PAGE_SPOOLS,
    PAGE_SPOOL_MENU,
)
from src.colors import (
    BACKGROUND_GRAY,
    TEXT_ERROR,
    TEXT_HIGHLIGHT,
    TEXT_NORMAL,
    TEXT_SUCCESS,
)
from src.elegoo_display.wifi_screens import _quote, _text
from src.spoolman import format_weight, is_low, spool_label

SPOOL_ROWS_PER_PAGE = 8

# wifi_list: see wifi_screens.py for the row component ids
_ROW_BUTTON, _ROW_TEXT, _ROW_SIGNAL, _ROW_LOCK = 3, 4, 5, 32
_ROW_TEXT_Y = (85, 130, 171, 215, 257, 301, 342, 386)
_STATUS_TEXT = 27  # left of the header line
_COUNT_TEXT = 28  # right of it
_TITLE_TEXT = 40
_RADIO_SWITCH = 41
_LABEL_MAX_CHARS = 18

# leveling_mode: title and two row texts
_MENU_TITLE = 2
_MENU_ROWS = (4, 7)

# Free line on the pages that show the active spool: y of its text (24 high)
_STRIP_Y = {PAGE_MAIN: 63, PAGE_PRINTING_FILAMENT: 395}
_STRIP_LABEL_MAX_CHARS = 17

_SWATCH_BORDER = 33840  # grey, so a black spool shows on the dark background


def _xstr(x, y, w, h, text, color=TEXT_NORMAL, align=0):
    """Draw text on the page background. align: 0 left, 1 centre, 2 right."""
    return f'xstr {x},{y},{w},{h},1,{color},{BACKGROUND_GRAY},{align},1,1,"{_quote(text)}"'


def _swatch(x, y, w, h, colors):
    """A bordered box with the filament colour, split for multicolour ones."""
    colors = colors[:w]
    commands = []
    for index, color in enumerate(colors):
        left, right = w * index // len(colors), w * (index + 1) // len(colors)
        commands.append(f"fill {x + left},{y},{right - left},{h},{color}")
    commands.append(f"draw {x - 1},{y - 1},{x + w},{y + h},{_SWATCH_BORDER}")
    return commands


def _weight_color(spool, color=TEXT_NORMAL):
    return TEXT_ERROR if is_low(spool) else color


class ElegooSpoolScreensMixin:
    """Active spool line, spool list and spool menu.

    The list and menu are the stock pages the WiFi settings use, with their
    texts swapped. What they have no component for (colours, weights) is drawn
    on top, so it has to be drawn again whenever the page is.
    """

    async def draw_spool_strip(self, page, spool, message, still_on_page):
        """The active spool, or a message, on one of the pages in _STRIP_Y."""
        y = _STRIP_Y[page]
        commands = [f"fill 10,{y},254,24,{BACKGROUND_GRAY}"]
        if spool is None:
            commands.append(_xstr(14, y, 246, 24, message))
        else:
            commands += _swatch(15, y + 3, 18, 18, spool["colors"])
            commands.append(_xstr(40, y, 154, 24, spool_label(spool, _STRIP_LABEL_MAX_CHARS)))
            commands.append(_xstr(
                196, y, 66, 24, format_weight(spool), _weight_color(spool, TEXT_HIGHLIGHT), align=2
            ))
        await self._write_while_on(commands, still_on_page)

    def _spool_header_commands(self, status, count):
        """Title and header line of the list, also sent as it is opened."""
        commands = [
            _text(_TITLE_TEXT, "Spools"),
            _text(_STATUS_TEXT, status, 12),
            _text(_COUNT_TEXT, count),
            # The WiFi switch is also part of the background, so paint it over too
            f"vis b[{_RADIO_SWITCH}],0",
            f"fill 204,4,64,36,{BACKGROUND_GRAY}",
        ]
        self._set_page_entry(PAGE_SPOOLS, commands)
        return list(commands)

    def stage_spool_list(self, status):
        """Header for the next time the list is shown."""
        self._spool_header_commands(status, "")

    async def draw_spool_status(self, status, still_on_page):
        """Replace the page number in the header, leaving the rows alone."""
        await self._write_while_on([_text(_STATUS_TEXT, status, 12)], still_on_page)

    async def draw_spool_list(self, spools, page, active_id, status, still_on_page):
        """Fill the 8 rows with one page of spools."""
        pages = max(1, -(-len(spools) // SPOOL_ROWS_PER_PAGE))
        count = f"{len(spools)} spool{'' if len(spools) == 1 else 's'}" if spools else ""
        commands = self._spool_header_commands(status or f"Page {page + 1}/{pages}", count)
        shown = spools[page * SPOOL_ROWS_PER_PAGE:(page + 1) * SPOOL_ROWS_PER_PAGE]
        for row, text_y in enumerate(_ROW_TEXT_Y):
            button, text, signal, lock = (
                _ROW_BUTTON + 3 * row,
                _ROW_TEXT + 3 * row,
                _ROW_SIGNAL + 3 * row,
                _ROW_LOCK + row,
            )
            commands += [f"vis b[{signal}],0", f"vis b[{lock}],0"]
            # Clears what was drawn on the row before; stays inside its frame
            commands.append(f"fill 10,{text_y - 1},250,26,{BACKGROUND_GRAY}")
            if row >= len(shown):
                commands += [f"vis b[{button}],0", f"vis b[{text}],0"]
                continue
            spool = shown[row]
            commands += [
                f"vis b[{button}],1",
                f"vis b[{text}],1",
                f"b[{text}].pco={TEXT_SUCCESS if spool['id'] == active_id else TEXT_NORMAL}",
                _text(text, spool_label(spool, _LABEL_MAX_CHARS)),
                *_swatch(11, text_y + 5, 12, 16, spool["colors"]),
                _xstr(196, text_y, 62, 25, format_weight(spool), _weight_color(spool), align=2),
            ]
        await self._write_while_on(commands, still_on_page)

    def stage_spool_menu(self, spool, active):
        """One spool's details, with what can be done with it."""
        commands = [
            _text(_MENU_TITLE, f"Spool #{spool['id']}", 12),
            _text(_MENU_ROWS[0], "Stop using" if active else "Use this spool"),
            _text(_MENU_ROWS[1], "Cancel"),
            # The stock page has a save icon here
            f"fill 204,4,64,36,{BACKGROUND_GRAY}",
            *_swatch(22, 168, 54, 54, spool["colors"]),
        ]
        kind = " ".join(filter(None, [spool["vendor"], spool["material"]]))
        weight = format_weight(spool)
        lines = [(kind, TEXT_NORMAL), (spool["name"], TEXT_NORMAL)]
        if weight:
            lines.append((f"{weight} left", _weight_color(spool)))
        if active:
            lines.append(("In use", TEXT_SUCCESS))
        for index, (line, color) in enumerate(lines):
            commands.append(_xstr(90, 156 + 26 * index, 176, 24, _shorten_line(line), color))
        self._set_page_entry(PAGE_SPOOL_MENU, commands)


def _shorten_line(text, limit=20):
    return text if len(text) <= limit else text[: limit - 2] + ".."
