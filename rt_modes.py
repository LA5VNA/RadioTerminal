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
Mode-registry lookups for RadioTerminal (step 3 of the registry-driven modes
work — replacing hand-maintained, mode-specific constants with registry lookups,
one subsystem at a time).

Pure, Tk-free helpers that operate on the mode registry (config.RSID_MODE_REGISTRY,
passed in as an argument — this module imports nothing at module level, so it
stays independent and unit-testable without a soundcard or a display).

Step 3a uses is_known_mode() to replace the hardcoded 12-mode membership guard
that previously had to be edited by hand whenever a mode was added. Later sub-
steps (FEC dropdown, sync-hold timing, default centre frequency) will add a
companion card_for() lookup here.
"""


def is_known_mode(registry, name):
    """True if `name` is a mode key in `registry` (case-insensitive).

    Mirrors the previous hardcoded guard exactly: the registry keys are the same
    upper-case mode names the guard tuple listed, and callers pass an already
    upper-cased name, so this is a byte-for-byte equivalent membership test.
    Empty / None names are treated as unknown.
    """
    return bool(name) and name.upper().strip() in registry


def card_for(registry, name):
    """Return the descriptor "card" dict for `name` (case-insensitive), or None.

    `name` is upper-cased and stripped before lookup, matching how the rest of
    the app normalises the selected-mode string, so callers can pass the raw
    system_var value. Returns None for an unknown / empty / None name; callers
    that index into the result should use `card_for(...) or {}`.
    """
    if not name:
        return None
    return registry.get(name.upper().strip())
