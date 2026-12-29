"""Unattended origins (H676) — what a request becomes when nobody is there to answer it.

A webhook, a website visitor, an API client or the scheduler can ask for something that needs
a permission at an hour when no operator is present. This module is the one definition of
what a request from each such door becomes:

* ``queue`` — one blocked card in the Decision Inbox. A decision moves it: the owner's, or
  that of a standing policy the owner enabled beforehand. One such policy decides with nobody
  present: with Smart approvals on (``JARVIS_SMART_APPROVALS``), the approval judge can
  approve a scheduled script's run, or a command the owner's own work asked for, while no one
  is there. It never approves a request with an untrusted label, which every outside door and
  a job's ``task`` action carry.
* ``deny`` — refused where it is made, with an audit row. Nothing is queued and nothing runs,
  and the refusal says what to change (:data:`SETTING`).

Neither is a permission. A card no one decides waits in the inbox, and a card with a deadline
expires as a denial (H487). The owner chooses per door with ``security.unattended_policy``
(``{"webhook": "deny"}``); a door that is not named there keeps ``queue``. A stored value
that cannot be read refuses at every door.

Two ways to know the door
-------------------------

**The scheduler's labels.** The scheduler files requests itself and names its door in the
origin label (:data:`UNATTENDED_DOORS`):

=====================================  =====================================  =======
Door                                   Origin label                           Becomes
=====================================  =====================================  =======
a scheduled job's ``task`` action      ``inbound:job:<job>``                  queue
a scheduled script's run               ``job-script:<job>:<run>``             queue
a URL monitor's request (one per hop)  ``job-script:<job>:<run>:hop:<hop>``   queue
any other label with those prefixes    (names no door the scheduler has)      deny
=====================================  =====================================  =======

**The door bound on the turn.** Everything else is a model turn or a call that a door
started, and the plain origin cannot tell those apart (the owner's own Telegram is
``inbound`` too). The entry point binds its name with :func:`through_door`
(:data:`TURN_DOORS`):

* *Outside callers*: ``webhook``, ``api-guest``, ``widget``, ``room-peer``, ``a2a``, ``mcp-guest``, ``satellite``.
  Like the scheduler's labels they are held: the risk policy, the autonomy mode, a worker
  tick and the level the producer asked for never approve such a request. At most
  :data:`MAX_WAITING` cards of one of these doors wait at once; past that a request is
  refused, so a stranger cannot fill the inbox.
* *The owner's own work with nobody watching* (``own_work``): ``mcp-owner``, ``api-owner``,
  ``job-turn``, ``heartbeat``, ``loop``, ``board``, ``discussion``. What the owner's own policy lets through without asking
  still goes through; only a request that would wait for an answer is queued or refused.

A door name that is not in the table is refused.

Both front doors read this module: the Action Kernel (``kernel.authorize``) and the governed
intake (``AutonomyWorker.govern_enqueue`` and ``submit``), so it holds with the Action Kernel
flag off, its default. It only tightens. An approval already recorded for that exact task (a
sealed receipt: the owner's, or the Smart-approvals judge's) is untouched, and an approved
task runs outside the door that asked for it.

Which tools a turn is *offered* is a separate, earlier gate (tool profiles): a guest's turn
and an internal turn are offered no approval-bound tool unless the owner opened that.
A chat channel (Telegram) is no unattended door: the owner's decision cards arrive there.
The hub's own watchers (log scanner, learning, transcript watcher) propose cards on their own
account; they answer no caller and are not in this table.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, replace

from ..action_origin import (
    bind_unattended_door,
    current_unattended_door,
    reset_unattended_door,
)
from .budget import one_caller

__all__ = ["CHANNEL_DOORS", "DENY", "FULL", "MAX_WAITING", "QUEUE", "SETTING", "TURN_DOORS", "UNATTENDED_DOORS",
           "UnattendedDoor", "bound_door", "check_only", "closed_door", "door_title", "is_check_only", "named_door",
           "policy_problem", "through_channel", "through_door", "unattended_door", "with_policy"]

QUEUE = "queue"
DENY = "deny"

#: The owner's choice per door, ``{door name: "queue" | "deny"}``.
SETTING = "security.unattended_policy"

#: How many undecided cards one outside door may have in the inbox before it is refused.
MAX_WAITING = 50

#: Label prefixes only the scheduler binds. A label that starts with one of them and
#: does not match a door below exactly is refused: it names no door the scheduler has.
_SCHEDULER_PREFIXES = ("inbound:job:", "job-script:")


@dataclass(frozen=True)
class UnattendedDoor:
    """One door that can file a request while nobody is there to answer it."""

    name: str
    description: str
    disposition: str
    #: The owner's own work: what the policy grants without asking stands.
    own_work: bool = False
    #: Why the disposition is not the table's own ("" when it is).
    why: str = ""

    @property
    def reason(self) -> str:
        """What the audit row and the approval card say about this door."""
        because = f", {self.why}" if self.why else ""
        return f"unattended origin ({self.description}) → {self.disposition}{because}"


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

#: The doors an entry point binds by name (:func:`through_door`).
TURN_DOORS: dict[str, UnattendedDoor] = {door.name: door for door in (
    UnattendedDoor("webhook", "a webhook delivery", QUEUE),
    UnattendedDoor("api-guest", "an API client with a guest key", QUEUE),
    UnattendedDoor("widget", "a website visitor", QUEUE),
    UnattendedDoor("room-peer", "a remote room member", QUEUE),
    UnattendedDoor("a2a", "another agent (A2A)", QUEUE),
    UnattendedDoor("satellite", "somebody in a room with a paired satellite", QUEUE),
    UnattendedDoor("mcp-guest", "an MCP client that is not yours", QUEUE),
    UnattendedDoor("mcp-owner", "an MCP client with your credential", QUEUE, own_work=True),
    UnattendedDoor("api-owner", "an API client with your key", QUEUE, own_work=True),
    UnattendedDoor("job-turn", "a scheduled job", QUEUE, own_work=True),
    UnattendedDoor("heartbeat", "a heartbeat", QUEUE, own_work=True),
    UnattendedDoor("loop", "a repeating chat loop", QUEUE, own_work=True),
    UnattendedDoor("board", "a board task", QUEUE, own_work=True),
    UnattendedDoor("discussion", "a discussion between agents in a room", QUEUE, own_work=True),
)}

#: The door a turn's channel names, for an entry point that only passes its channel on.
CHANNEL_DOORS = {"webhook": "webhook", "widget": "widget", "openai_api": "api-guest", "mcp": "mcp-guest",
                 "room_peer": "room-peer", "a2a": "a2a", "job": "job-turn", "satellite": "satellite"}

_UNKNOWN_SCHEDULER_LABEL = UnattendedDoor(
    "unknown", "a scheduler label that names no scheduler door", DENY,
)
_UNKNOWN_DOOR = UnattendedDoor("unknown", "a door that is not in the table", DENY)

#: How a refusal for a full door ends (:data:`MAX_WAITING`).
FULL = f"because {MAX_WAITING} of its requests already wait for an answer"
_CHOSEN = f"as {SETTING} says"
_UNREADABLE = f"because {SETTING} cannot be read"


def unattended_door(origin: object) -> UnattendedDoor | None:
    """The scheduler door *origin* names, or ``None`` when it names none.

    ``None`` means the label has nothing to say, and the ordinary gates decide as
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


def closed_door(reason: object) -> bool:
    """Whether *reason*, of a kernel denial, is a door's (:attr:`UnattendedDoor.reason`)."""
    return isinstance(reason, str) and reason.startswith("unattended origin (")


# ── the door bound on the turn ───────────────────────────────────────────────

def named_door(name: str) -> UnattendedDoor | None:
    """The turn door called *name*; ``None`` for no name, the deny door for an unknown one."""
    return TURN_DOORS.get(name, _UNKNOWN_DOOR) if name else None


def bound_door() -> UnattendedDoor | None:
    """The door the current turn or call came through, or ``None``: an operator is there."""
    return named_door(current_unattended_door())


@contextmanager
def through_door(name: str) -> Iterator[None]:
    """Run the block as coming through the door *name*.

    An outside door stays over whatever it starts, so a webhook's workflow step is still the
    webhook's. ``""`` takes the door off, for work a decision has already released.
    What an outside door asks for is counted for that door, so it cannot open the hub's loop breaker.
    """
    outer = bound_door()
    if name and outer is not None and not outer.own_work:
        yield
        return
    door = named_door(name)
    token = bind_unattended_door(name)
    try:
        with one_caller("" if door is None or door.own_work else name):
            yield
    finally:
        reset_unattended_door(token)


@contextmanager
def through_channel(channel: str | None) -> Iterator[None]:
    """:func:`through_door` for the door *channel* names, for a turn whose entry point bound
    none. A door the entry point bound says more (whose key it was), so it stays."""
    name = CHANNEL_DOORS.get(str(channel or "").strip().lower())
    if name is None or bound_door() is not None:
        yield
        return
    with through_door(name):
        yield


def door_title(title: str, door: UnattendedDoor | None, limit: int = 512) -> str:
    """*title* as the card shows it: which door asked, for a door a turn bound (a room
    member's card names the member already). A title with no room left for it is not cut.
    Applying it twice changes nothing."""
    if door is None or door.name not in TURN_DOORS or door.name == "room-peer":
        return title
    suffix = f" — asked by {door.description}"
    return title if title.endswith(suffix) or len(title) + len(suffix) > limit else title + suffix


# ── the owner's choice ───────────────────────────────────────────────────────

def policy_problem(value: object) -> str | None:
    """Why *value* is no valid :data:`SETTING`, or ``None``."""
    names = [door.name for _pattern, door in UNATTENDED_DOORS] + list(TURN_DOORS)
    if not isinstance(value, Mapping):
        return 'unattended_policy: expected JSON {"door": "queue" or "deny"}'
    unknown = [str(name)[:40] for name in value if name not in names]
    if unknown:
        return f"unattended_policy: {', '.join(unknown[:3])} is no door; the doors are {', '.join(names)}"
    odd = [name for name, choice in value.items() if choice not in (QUEUE, DENY)]
    if odd:
        return (f'unattended_policy: {odd[0]} must be "queue" (wait for you) or "deny" (refuse); '
                "nothing here can approve a request")
    return None


def with_policy(door: UnattendedDoor | None, source: Callable[[], object] | None) -> UnattendedDoor | None:
    """*door* with the owner's choice applied. *source* reads the stored setting (``None``
    when there is none). A value that cannot be read or is malformed refuses."""
    if door is None or door.disposition != QUEUE or source is None:
        return door
    try:
        stored = source()
    except Exception:  # noqa: BLE001 — an unreadable policy refuses, it never queues by guess
        return replace(door, disposition=DENY, why=_UNREADABLE)
    if stored is None:
        return door
    if policy_problem(stored) is not None:
        return replace(door, disposition=DENY, why=_UNREADABLE)
    return replace(door, disposition=DENY, why=_CHOSEN) if stored.get(door.name) == DENY else door


# ── checks that never file a card ────────────────────────────────────────────

_check_only: ContextVar[bool] = ContextVar("jarvis_kernel_check_only", default=False)


@contextmanager
def check_only() -> Iterator[None]:
    """Ask the kernel about something that would never become a card (a page a tool reads, or a
    task that was approved already): its caller lets a ``queue`` verdict pass or refuses it
    itself, so there is no request for the owner's ``deny`` to refuse. Every other gate holds
    as usual, and the governed intake is not affected."""
    token = _check_only.set(True)
    try:
        yield
    finally:
        _check_only.reset(token)


def is_check_only() -> bool:
    return _check_only.get()
