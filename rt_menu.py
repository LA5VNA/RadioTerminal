# RadioTerminal - multi-mode digital HF terminal
# Copyright (C) 2026 Steinar Aanesland (LA5VNA) and contributors.
# Portions ported from fldigi and other GPL-licensed projects; upstream
# authorship is noted per file and in README.md.
#
# This program is free software: you can redistribute it and/or modify it under
# the terms of the GNU General Public License as published by the Free Software
# Foundation, either version 3 of the License, or (at your option) any later
# version. This program is distributed WITHOUT ANY WARRANTY; without even the
# implied warranty of MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.
# See the GNU General Public License (LICENSE) for details.

"""
System-menu item builder for RadioTerminal (step 2 of the registry-driven modes
work — the GUI System menu is the first consumer of the mode-descriptor cards).

Pure, Tk-free logic that turns the mode registry (config.RSID_MODE_REGISTRY,
passed in as an argument — this module imports nothing at module level, to keep
it independent and unit-testable without a soundcard or a display) into an
ordered list of System-menu item descriptors. radioterminal.py renders these to
a tk.Menu.

Each descriptor is one of:
    {"kind": "mode",   "placement": "system"|"legacy", "label": str, "value": str}
    {"kind": "olivia", "placement": "system",          "label": str}

Ordering: registry insertion order. The renderer routes each item to the System
menu or the Legacy submenu by its "placement". Within each placement group the
registry order already matches the historical hand-written menu, so no explicit
sort key is needed.

Only entries that carry a descriptor card (identified by a "display_name") are
emitted. The OLIVIA entry becomes the special "olivia" cascade item (a speed-
preset submenu the renderer builds from config.OLIVIA_SPEED_PRESETS); every other
mode becomes a flat "mode" radiobutton.

The radiobutton/system value is the registry key, unless the card overrides it
with "system_value" (used by LightFHSS, whose historical menu value is the mixed-
case "LightFHSS" rather than the upper-case registry key "LIGHTFHSS"). Preserving
the exact string keeps the radiobutton check-mark and saved-settings round-trip
byte-identical to the previous hand-written menu.
"""

CARD_MARKER = "display_name"
OLIVIA_KEY = "OLIVIA"


def build_system_menu_items(registry):
    """Return the ordered System-menu item descriptors for `registry`
    (a dict shaped like config.RSID_MODE_REGISTRY). Pure: no Tk, no I/O."""
    items = []
    for mode_name, entry in registry.items():
        if not isinstance(entry, dict) or CARD_MARKER not in entry:
            continue
        placement = entry.get("menu_placement", "system")
        label = entry[CARD_MARKER]
        if mode_name == OLIVIA_KEY:
            items.append({
                "kind": "olivia",
                "placement": placement,
                "label": label,
            })
        else:
            items.append({
                "kind": "mode",
                "placement": placement,
                "label": label,
                "value": entry.get("system_value", mode_name),
            })
    return items
