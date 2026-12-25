"""desktop_launchers.py — which program each allowlisted app key opens on Windows.

``desktop.app_launchers`` maps a key of the desktop allowlist (``desktop_control.APPS``) to
the program a launch step starts: a list whose first item is the program's full path and
whose other items are its fixed arguments. It is written with the admin settings only. A
launch step carries the key and nothing else, so a request, an agent or a model never
supplies a path or an argument.

The rules below are checked when the setting is written and again when it is read, so a
store edited by hand or restored from a backup cannot put past them what a write refuses.
"""

from __future__ import annotations

import re
from typing import Any

from agents.core.desktop_control import APPS

CATEGORY, KEY = "desktop", "app_launchers"
SETTING = f"{CATEGORY}.{KEY}"
NOT_SET = "desktop_app_launchers_not_set"
#: The same bounds ``WindowsDesktopDriver`` keeps for its launchers.
MAX_ITEMS, MAX_ITEM_CHARS = 16, 2_048
# A path on a drive of this computer that ends in .exe. A bare name would be searched for,
# the hub's own folder first; a share is another computer's file; a .bat or .cmd file is
# opened by Windows in a command shell even when none is asked for. The characters a file
# name cannot hold are refused, so a quote never ends the path early.
_PROGRAM = re.compile(r'[A-Za-z]:[\\/][^<>:"|?*]+\.exe', re.IGNORECASE)
_CONTROL = re.compile(r"[\x00-\x1f\x7f]")


def _entry_problem(app: Any, argv: Any) -> str | None:
    if not isinstance(app, str) or app not in APPS:
        return f"the apps are {', '.join(sorted(APPS))}"
    if not isinstance(argv, list) or not 1 <= len(argv) <= MAX_ITEMS:
        return f"{app} needs a list: the program, then up to {MAX_ITEMS - 1} fixed arguments"
    if any(not isinstance(item, str) or not 0 < len(item) <= MAX_ITEM_CHARS or _CONTROL.search(item)
           for item in argv):
        return f"{app}: every item is one line of text, 1 to {MAX_ITEM_CHARS} characters"
    if not _PROGRAM.fullmatch(argv[0]):
        return (f"{app}: the program is a full path on a drive of this computer that ends in .exe, "
                r'written "C:\\Program Files\\App\\app.exe" in JSON')
    return None


def configuration_problem(value: Any) -> str | None:
    """Why a written map is refused, or None."""
    if not isinstance(value, dict):
        return f"{KEY}: expected a map of app keys to programs"
    for app, argv in value.items():
        problem = _entry_problem(app, argv)
        if problem:
            return f"{KEY}: {problem}"
    return None


def configured() -> dict[str, tuple[str, ...]]:
    """The owner's map as it is now. An entry a write would refuse is left out."""
    from agents.core import settings_db

    value = settings_db.get_value(CATEGORY, KEY, {})
    if not isinstance(value, dict):
        return {}
    return {app: tuple(argv) for app, argv in value.items() if _entry_problem(app, argv) is None}


def not_set_detail(app: str) -> str:
    """What the owner does about a launch of *app* with no program set for it."""
    return (f"No program is set for {app}. Name it in the admin setting {SETTING}, for example "
            f'{{"{app}": ["C:\\\\full\\\\path\\\\program.exe"]}}.')


def not_started_detail(app: str) -> str:
    """The same for a program Windows would not start. Its path is not quoted."""
    return f"Windows could not start the program set for {app} in the admin setting {SETTING}. Check its path."
