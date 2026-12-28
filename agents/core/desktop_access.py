"""Does Nerva really see this screen? The proof after a grant, not the setting itself (H044).

``desktop_setup`` works from facts: a library is there, macOS says a permission is on. This module
tries it. Through the driver the operator uses it takes one look at the controls in sight and one
picture of the screen, and looks at nothing but whether they are worth anything: at least one
control was named, and the picture is one of more than a single colour, which is what several systems
hand out instead of an error. No name, no text and no pixel leaves this module: the answer holds a
count, a state and a reason.

Three limits keep it a check:

* :data:`LOOKS` is all it can ask of a driver, so it cannot press, type or start anything.
* A permission that macOS reports as missing, or does not report, is not tried: trying is what makes
  macOS put its own question on the owner's screen, and asking is the owner's move.
* The answer is about the program that ran it, at that moment. On a Mac each program has its own
  permissions, and with Wayland the consent ends with the session.
"""

from __future__ import annotations

import asyncio
import base64
import binascii
import io
import time
from collections.abc import Awaitable, Callable, Mapping
from typing import Any

from .host_probe import REFUSAL_HINTS, HostProbe

EFFECTIVE, REFUSED, UNKNOWN = "effective", "refused", "unknown"
#: The only two things this check can ask of a driver, with what the owner reads.
LOOKS = {"observe": "Reading the controls in sight", "screenshot": "A picture of the screen"}

#: A look that failed because there was too much to look at was still allowed to look.
_TOO_MUCH = {
    "element_list_truncated": "allowed, but more is open than Nerva reads at once (200 controls, or 16 programs "
                              "on Linux); it works only in a window that the step names, or once others are closed",
    "screenshot_too_large": "allowed, but the picture is larger than the 4 MB Nerva takes",
}
HINTS: Mapping[str, str] = {
    **REFUSAL_HINTS,
    "nothing_in_sight": "No button, field or text was in sight. Open a window that has some, bring it to the front and check again.",
    "no_focused_application": "No program is in front. Click a window and check again.",
    "blank_picture": "The system handed out a picture of one colour. The screen may be locked or off. On a Mac this is also what a "
                     "program without Screen Recording can get: switch it off and on again for the program, then restart that program.",
    "unreadable_picture": "What came back is not a picture that Nerva can open.",
    "no_answer_in_time": "The desktop did not answer. A program that hangs can hold up the whole list; close it and check again.",
    "held_for_approval": "Every step waits for your yes in the mode Nerva is in now, so this check did not run. Switch the mode to Auto "
                         "for a moment, or run `nerva desktop verify --here`.",
    "unified_action_api_disabled": "Nerva's desktop part is switched off. It needs NERVA_UNIFIED_ACTION_API=1 in the .env, then a "
                                   "restart of the hub.",
    "action_kernel_disabled": "Nerva's desktop part is switched off. It needs NERVA_ACTION_KERNEL=1 in the .env, then a restart of "
                              "the hub.",
}
_OTHERWISE = "The hub's log says more, without what was on the screen."


def _picture(image: Any) -> str:
    """'' for a picture with something on it, else the reason it is not one."""
    from PIL import Image

    try:
        with Image.open(io.BytesIO(base64.b64decode(image, validate=True)), formats=("PNG",)) as opened:
            shown = opened.convert("RGB")
    except (TypeError, ValueError, OSError, SyntaxError, binascii.Error, Image.DecompressionBombError):
        return "unreadable_picture"
    return "" if any(low != high for low, high in shown.getextrema()) else "blank_picture"


def _judge(action: str, result: Any) -> tuple[str, str, str]:
    """``(state, reason, detail)`` of one look. An answer that is not one is never a yes."""
    result = result if isinstance(result, Mapping) else {}
    reason = str(result.get("reason") or "")
    if result.get("ok") is not True:
        if reason in _TOO_MUCH:
            return EFFECTIVE, reason, _TOO_MUCH[reason]
        return (UNKNOWN if reason in ("no_focused_application", "no_answer_in_time") else REFUSED), reason or "no_answer", ""
    if action == "screenshot":
        reason = _picture(result.get("image_base64"))
        return (REFUSED, reason, "") if reason else (EFFECTIVE, "", "a picture with something on it")
    elements = result.get("elements")
    count = len(elements) if isinstance(elements, list) else 0
    if not any(isinstance(one, Mapping) and str(one.get("name") or "").strip() for one in elements or ()):
        return UNKNOWN, "nothing_in_sight", ""
    return EFFECTIVE, "", f"{count}{' or more' if result.get('truncated') else ''} in sight"


def _not_granted(action: str, probe: HostProbe) -> tuple[str, str] | None:
    """macOS's own answer, where it says no or nothing. Then the look itself is left out."""
    if probe.platform != "macos":
        return None
    fact, reason = (("accessibility_trusted", "accessibility_permission_missing") if action == "observe"
                    else ("screen_capture", "screen_recording_permission_missing"))
    granted = probe.permissions.get(fact)
    return None if granted is True else (REFUSED if granted is False else UNKNOWN, reason)


async def check_access(look: Callable[[str], Awaitable[Any]], probe: HostProbe) -> dict[str, Any]:
    """Try both looks through *look* (an action name in, the driver's answer out)."""
    checks = []
    for action, title in LOOKS.items():
        result: Any = None
        withheld = _not_granted(action, probe)
        if withheld is not None:
            state, reason, detail = *withheld, ""
        else:
            result = await look(action)
            state, reason, detail = await asyncio.to_thread(_judge, action, result)    # a large picture takes a while
        own = str(result.get("hint") or "") if isinstance(result, Mapping) else ""
        hint = "" if state == EFFECTIVE else HINTS.get(reason) or own or _OTHERWISE
        checks.append({"key": action, "title": title, "state": state, "reason": reason, "detail": detail, "hint": hint})
    return {"effective": all(one["state"] == EFFECTIVE for one in checks), "platform": probe.platform,
            "checks": checks, "checked_at": time.time()}


async def check_here(probe: HostProbe) -> dict[str, Any]:
    """The same for the program that runs this, without a hub: what ``nerva desktop verify`` does when
    none answers. The driver is asked directly, which only a person at this terminal gets to do; it
    still has the driver's own switches to pass."""
    from .desktop_drivers import driver_for_host

    choice = driver_for_host(probe)

    async def look(action: str) -> Any:
        if not choice.ok or action not in LOOKS:
            return {"ok": False, "reason": choice.reason or "no_answer"}
        return await choice.driver.perform(action, {})

    try:
        return await check_access(look, probe)
    finally:
        close = getattr(choice.driver, "close", None)
        if callable(close):
            await close()


def render(report: Mapping[str, Any]) -> str:
    marks = {EFFECTIVE: " ok ", REFUSED: "STOP", UNKNOWN: "  ? "}
    width = max(len(one["title"]) for one in report["checks"])
    lines = []
    for one in report["checks"]:
        lines.append(f"  {marks[one['state']]}  {one['title'].ljust(width)}  {one['detail'] or one['reason']}")
        if one["hint"]:
            lines.append(f"        {one['hint']}")
    return "\n".join(lines) + "\n"


__all__ = ["EFFECTIVE", "HINTS", "LOOKS", "REFUSED", "UNKNOWN", "check_access", "check_here", "render"]
