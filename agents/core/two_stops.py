"""The hub has two stops, and whoever asks about one is told of the other.

``estop`` (``/pause``, ``/stop``, ``nerva estop``) holds back new work that Nerva starts by itself.
The app's *Stop all agents* is the kill switch: every action is refused until it is lifted there.
They stay two, because they stop different things. What must not happen is that a person lifts one,
reads that nothing is stopped, and finds the agents still standing.
"""
from __future__ import annotations

from typing import Any

from .owner_language import known

AGENTS_STOPPED = ("\"Stop all agents\" is on: no action of an agent runs. /resume and `nerva estop resume` do not "
                  "lift it. Lift it in the app: Trust, Emergency stop, disengage.")
WORK_PAUSED = ("The emergency stop is on too: no new work starts by itself. Releasing the agents does not lift it. "
               "Lift it with /resume in a chat or `nerva estop resume`.")
UNKNOWN = "Whether \"Stop all agents\" is on could not be read. Look in the app: Trust, Emergency stop."


def agents_stopped(orch: Any) -> str:
    """What to add to an answer about the emergency stop: "" when the app's stop is off."""
    switch = getattr(orch, "kill_switch", None)
    if switch is None:
        return ""
    try:
        return known(AGENTS_STOPPED) if switch.public_status()["global"] is True else ""
    except Exception:  # noqa: BLE001 — a state that cannot be read is said, never taken for "off"
        return known(UNKNOWN)


def work_paused() -> dict[str, str]:
    """What to add to an answer about the app's stop: nothing when the emergency stop is off."""
    from . import estop

    return {"other_stop": known(WORK_PAUSED)} if estop.get_state() is not None else {}
