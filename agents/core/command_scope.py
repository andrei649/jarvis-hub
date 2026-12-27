"""H203: a slash command that changes a setting names its profile before it changes it.

The HUD and `nerva` show the profile first and say so with the turn (``X-Nerva-Profile``,
``Principal.profile_shown``). A chat that has no such line (Telegram, an editor, the galaxy
page, a script) gets it as the answer to its first command that would change a setting:
nothing is changed, and the same command sent again goes through. Only an installation with
more than one profile asks.
"""
from __future__ import annotations

import os
from collections.abc import Callable, Mapping
from typing import Any

from .owner_language import say

#: Commands that change a setting of the running profile, and when their words do. The
#: others read, work, act on one conversation, or stop every profile at once.
_EDITS: dict[str, Callable[[list[str]], bool]] = {
    "approvals": bool,
    "memory": lambda words: words[:1] == ["approval"] and len(words) > 1,
    "personality": lambda words: words[:1] == ["global"],
    "verify": lambda words: words[:1] in (["on-stop"], ["onstop"], ["coding"]),
    "platform": lambda words: words[:1] in (["pause"], ["resume"]),
    "skin": lambda words: words[:1] not in ([], ["list"], ["show"], ["help"]),
    "pet": lambda words: words[:1] in (["select"], ["scale"], ["roam"], ["overlay"], ["on"], ["off"]),
    # Without --global these act on one conversation; "reset" can start the whole file anew.
    "model": lambda words: "--global" in words and len(words) > 1 or words[:1] == ["reset"],
    "reasoning": lambda words: "--global" in words and len(words) > 1,
    "sethome": lambda words: words in ([], ["off"]),
    "channels": lambda words: words[:1] in (["name"], ["forget"]) and len(words) > 1,
    "hatch": lambda words: words[:1] == ["adopt"],
}
_MAX_SHOWN = 1024
#: Conversations that were told, since this hub started.
_shown: set[tuple] = set()


def edits_a_setting(command: str, args: str) -> bool:
    edits = _EDITS.get(command)
    return edits is not None and edits(args.lower().split())


def several_profiles(environ: Mapping[str, str] | None = None) -> str | None:
    """The running profile when an edit has to say that it is this one's: the installation
    has others, or they cannot be listed. None when it is the only one."""
    from .local_profiles import list_profiles
    from .paths import profile_name

    env = os.environ if environ is None else environ
    try:
        found = list_profiles(env)
        return found["active"] if len(found["profiles"]) > 1 else None
    except (OSError, RuntimeError, ValueError):
        return profile_name(env) or "default"


def told_first(principal: Any, session: str | None) -> str | None:
    """The answer in place of the change, or None when this conversation knows the profile."""
    if getattr(principal, "profile_shown", False):
        return None
    profile = several_profiles()
    if profile is None:
        return None
    here = (profile, principal.channel, principal.sender, principal.chat, session)
    if here in _shown:
        return None
    if len(_shown) >= _MAX_SHOWN:
        _shown.clear()
    _shown.add(here)
    return say(f"Applies to profile: {profile}. The other profiles of this installation keep their own setting. "
               "Nothing was changed yet: send the command again to change it here.",
               f"Se aplică profilului {profile}. Celelalte profiluri ale instalării își păstrează setarea. "
               "Nu s-a schimbat încă nimic: trimite din nou comanda ca să o schimbi aici.")
