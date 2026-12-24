"""Unattended origins (H676) — what a request becomes when nobody is there to answer it.

The scheduler files requests at whatever hour a job is due, with no operator present.
Each of its doors binds an origin label of its own, and this module is the one
definition of what a request from each door becomes:

* ``queue`` — one blocked card in the Decision Inbox. The risk policy, the autonomy
  mode, a worker tick and the level the producer asked for never approve it. A decision
  moves it: the owner's, or that of a standing policy the owner enabled beforehand. One
  such policy decides with nobody present: with Smart approvals on
  (``JARVIS_SMART_APPROVALS``), the approval judge can approve a scheduled script's run
  while no one is there. A job's ``task`` action carries an untrusted label, so the judge
  can deny a terminal command from that door and never approve one.
* ``deny`` — refused where it is made, with an audit row. Nothing is queued and nothing
  runs. The governed intake reads the label wherever the request carries it, passed by
  its caller or bound on the context, so a bound untrusted origin (``inbound``) never
  turns it into a card.

Neither disposition is granted by the policy alone. A card no one decides waits in the
inbox, and a card with a deadline expires as a denial (H487).

=====================================  =====================================  =======
Door                                   Origin label                           Becomes
=====================================  =====================================  =======
a scheduled job's ``task`` action      ``inbound:job:<job>``                  queue
a scheduled script's run               ``job-script:<job>:<run>``             queue
a URL monitor's request (one per hop)  ``job-script:<job>:<run>:hop:<hop>``   queue
any other label with those prefixes    (names no door the scheduler has)      deny
=====================================  =====================================  =======

Both front doors read this table: the Action Kernel (``kernel.authorize``) and the
governed intake (``AutonomyWorker.govern_enqueue`` and ``submit``), so it holds with the
Action Kernel flag off, its default. It only tightens. An approval already recorded for
that exact task (a sealed receipt: the owner's, or the Smart-approvals judge's) is
untouched, and a label that is not in the table is decided exactly as before.

Not in this table: the model turns these doors start. Tool profiles govern them. A
scheduled job's turn is offered no approval-bound tool unless the owner turns on
``llm.internal_actuation``, and then each such call becomes a queued card. A
script-wake turn and a webhook delivery are inbound turns with no principal: they are
never offered one. Webhook, API and room doors bind the plain ``inbound`` label, which
an owner chatting from Telegram binds too, so they cannot be told apart here.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

__all__ = ["QUEUE", "DENY", "UnattendedDoor", "UNATTENDED_DOORS", "unattended_door"]

QUEUE = "queue"
DENY = "deny"

#: Label prefixes only the scheduler binds. A label that starts with one of them and
#: does not match a door below exactly is refused: it names no door the scheduler has.
_SCHEDULER_PREFIXES = ("inbound:job:", "job-script:")


@dataclass(frozen=True)
class UnattendedDoor:
    """One door that can file a request while nobody is there to answer it."""

    name: str
    description: str
    disposition: str

    @property
    def reason(self) -> str:
        """What the audit row and the approval card say about this door."""
        return f"unattended origin ({self.description}) → {self.disposition}"


#: Each door with the exact shape of the label it binds (``fullmatch``), most specific
#: first. A job ID is one segment without ``:`` or whitespace; a run and a hop are digits.
UNATTENDED_DOORS: tuple[tuple[re.Pattern[str], UnattendedDoor], ...] = (
    (re.compile(r"inbound:job:[^:\s]+"),
     UnattendedDoor("job-task", "a scheduled job's task action", QUEUE)),
    (re.compile(r"job-script:[^:\s]+:[0-9]+:hop:[0-9]+"),
     UnattendedDoor("job-url-monitor", "a scheduled URL monitor's request", QUEUE)),
    (re.compile(r"job-script:[^:\s]+:[0-9]+"),
     UnattendedDoor("job-script", "a scheduled script's run", QUEUE)),
)

_UNKNOWN_SCHEDULER_LABEL = UnattendedDoor(
    "unknown", "a scheduler label that names no scheduler door", DENY,
)


def unattended_door(origin: object) -> UnattendedDoor | None:
    """The door *origin* names, or ``None`` when it names no unattended door.

    ``None`` means this table has nothing to say, and the ordinary gates decide as
    before. A label carrying a scheduler prefix in any letter case, with surrounding
    whitespace, or in a shape no door binds, is the deny door: it fails closed.
    """
    if not isinstance(origin, str):
        return None
    label = origin.strip()
    if not label.lower().startswith(_SCHEDULER_PREFIXES):
        return None
    if label != origin:
        return _UNKNOWN_SCHEDULER_LABEL
    for pattern, door in UNATTENDED_DOORS:
        if pattern.fullmatch(label):
            return door
    return _UNKNOWN_SCHEDULER_LABEL
