"""Spoolman spools as the touch screen needs them: parsing, ordering and short labels."""

import re

# Remaining weight (g) below which a spool is shown as nearly empty
LOW_WEIGHT = 50
DEFAULT_COLOR = "808080"


def rgb565(hex_color):
    """Spoolman colour ("FD7C18", alpha allowed) as the panel's 16 bit colour."""
    match = re.match(r"#?([0-9a-fA-F]{6})", hex_color or "")
    value = int(match.group(1) if match else DEFAULT_COLOR, 16)
    return (value >> 19 & 31) << 11 | (value >> 10 & 63) << 5 | value >> 3 & 31


def parse_spool(data):
    """The parts of a Spoolman spool the screens use.

    Spoolman leaves out fields that aren't set instead of sending null.
    """
    filament = data.get("filament") or {}
    colors = filament.get("multi_color_hexes") or filament.get("color_hex") or ""
    return {
        "id": data["id"],
        "name": (filament.get("name") or "").strip(),
        "material": (filament.get("material") or "").strip(),
        "vendor": ((filament.get("vendor") or {}).get("name") or "").strip(),
        "colors": [rgb565(color) for color in colors.split(",")],
        "remaining": data.get("remaining_weight"),
        "last_used": data.get("last_used") or "",
    }


def sort_spools(spools, active_id):
    """Active spool first, then the most recently used, then unused ones by id."""
    spools = sorted(spools, key=lambda spool: spool["id"])
    spools.sort(key=lambda spool: spool["last_used"], reverse=True)
    spools.sort(key=lambda spool: spool["id"] != active_id)
    return spools


def format_weight(spool):
    remaining = spool["remaining"]
    return "" if remaining is None else f"{max(remaining, 0):.0f} g"


def is_low(spool):
    return spool["remaining"] is not None and spool["remaining"] < LOW_WEIGHT


def spool_label(spool, limit):
    """"#36 PETG Grey": id, material and as much of the name as fits.

    The id tells identical spools apart, so it always stays. Names usually end
    with the colour, so words are dropped from the front.
    """
    prefix = f"#{spool['id']}"
    material = spool["material"]
    words = [word for word in spool["name"].split() if word.lower() != material.lower()]

    def build(words):
        return " ".join(filter(None, [prefix, material, *words]))

    if len(build(words)) > limit:
        # "White (Glow Blue)" -> "White"
        plain = re.sub(r"\([^)]*\)", " ", " ".join(words)).split()
        words = plain or words
    while len(words) > 1 and len(build(words)) > limit:
        words = words[1:]
    label = build(words)
    return label if len(label) <= limit else label[: limit - 2] + ".."
