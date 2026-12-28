"""onboarding_steps.py — the first-run steps, and how far one install got through them.

One list for everyone who needs it: the wizard and its funnel route
(``routers/onboarding.py``), the partner export and the activation-rate report. The last two
run without the hub, so this module imports nothing.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from typing import Any

WIZARD_STEPS = [
    {"key": "intro", "title": "Welcome to Nerva"},
    {"key": "model", "title": "Connect a model"},
    {"key": "test_chat", "title": "Say hello"},
    {"key": "autonomy", "title": "Set your autonomy budget"},
    {"key": "product_posture", "title": "Choose product posture"},
]
STEP_KEYS = tuple(step["key"] for step in WIZARD_STEPS)

_EVENT = re.compile(r"funnel\.([a-z0-9_-]+)\.([a-z0-9_-]+)")
DONE_EVENTS = frozenset({"complete", "completed", "done"})


def progress(names: Iterable[str]) -> dict[str, Any]:
    """Every step's state from recorded event names, oldest first.

    Compared with the whole list, so a step nobody opened is reported as open and one
    finished step is not a finished onboarding. ``last_step`` is the step of the newest
    event. Events of a step that is not in the list are ignored.
    """
    seen: set[str] = set()
    done: set[str] = set()
    last = None
    for name in names:
        match = _EVENT.fullmatch(str(name))
        if match is None or match.group(1) not in STEP_KEYS:
            continue
        last, event = match.groups()
        seen.add(last)
        if event in DONE_EVENTS:
            done.add(last)
    return {
        "steps": {key: "done" if key in done else "started" if key in seen else "not_started"
                  for key in STEP_KEYS},
        "seen_steps": [key for key in STEP_KEYS if key in seen],
        "completed_steps": [key for key in STEP_KEYS if key in done],
        "open_steps": [key for key in STEP_KEYS if key not in done],
        "last_step": last,
        "complete": len(done) == len(STEP_KEYS),
    }


def reached(onboarding: Mapping[str, Any]) -> str | None:
    """The last step a packet's ``onboarding`` block says was reached, or None.

    A packet of the first version names no ``last_step``; its last seen step stands in.
    Anything that is not one of the steps above is not repeated: the file is someone else's.
    """
    last = onboarding.get("last_step")
    if last is None:
        seen = onboarding.get("seen_steps")
        last = seen[-1] if isinstance(seen, list) and seen else None
    return last if isinstance(last, str) and last in STEP_KEYS else None
