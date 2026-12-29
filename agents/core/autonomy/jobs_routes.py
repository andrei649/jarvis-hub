"""H455 — where one run's text goes, decided when the job runs.

A delivery list holds channel names, the owner's ``#names`` and two routing words:

* ``origin``: the chat the owner scheduled the job from. A Telegram chat, and topic, is used
  only while that chat is still confirmed as the owner's; a group only while it is also one
  of the owner's named channels, because everyone in it reads what arrives there. A chat in
  Nerva (H115) is used while it is kept. Otherwise the home channel gets the result and the
  receipt says why;
* ``all``: every channel that can receive at that moment, so one connected after the job was
  made is included. The owner's ``#names`` are chats, not channels, and are not.

Each :class:`Route` becomes one delivery receipt. A later send of that receipt reads the
place again through what was recorded (:func:`place`), so it reaches that place or none. One
exception is written into the receipt first: when Telegram proves the chat that asked is gone,
the run, or the message quiet hours held, goes to the home channel. The owner's retry does not.
"""

from __future__ import annotations

from contextlib import suppress
from dataclasses import dataclass, replace
from typing import Any

from ..channels import directory
from . import jobs_conversation

ORIGIN, ALL = "origin", "all"
#: Why a place was chosen: the owner's list, no list, or one of the two routing words.
EXPLICIT, DEFAULT, ORIGIN_FALLBACK = "explicit", "default", "origin_fallback_home"
_ORIGIN_KEYS = ("channel", "chat", "sender", "scope", "thread")
_ASKED = "the chat that asked"


@dataclass(frozen=True)
class Route:
    target: str                 # the receipt's key: ``origin``, a channel id or a ``#name``
    requested: str              # what the job's delivery list says
    resolved_from: str
    destination: tuple          # (adapter, address), as ``ScheduledText.destination`` gives it
    label: str                  # for the owner; never a chat id


def origin_of(principal: Any, orch: Any) -> dict | None:
    """The chat a command came from, as a job keeps it: the owner's Telegram chat, or their
    saved conversation in the app or the terminal."""
    if getattr(principal, "channel", "") in jobs_conversation.SURFACES:
        return jobs_conversation.record_of(orch, principal)
    if getattr(principal, "admin", False) is not True or getattr(principal, "channel", "") != "telegram":
        return None
    found = {key: str(getattr(principal, key, None) or "") for key in _ORIGIN_KEYS}
    return found if _address(found) else None


def answer_here(principal: Any, orch: Any) -> dict:
    """The arguments of ``JobRunner.arm`` for a reminder typed in this chat. One from Telegram
    comes back to it. One from the app goes to the owner's phone, as it always did, and comes
    back to its chat where there is no such channel (:func:`where_nobody_chose`)."""
    found = origin_of(principal, orch)
    if not found:
        return {}
    return {"origin": found} if _in_nerva(found) else {"options": {"deliver": [ORIGIN]}, "origin": found}


def where_nobody_chose(delivery: Any, action: Any, options: dict | None, origin: dict | None) -> dict | None:
    """*options* of a new job, with its own chat as the place when it names none and the owner's
    channel is not set up: its result would reach nobody."""
    if not origin or options or not isinstance(action, dict) or "media_ids" in action or action.get("channel"):
        return options
    if action.get("type") == "remind":
        wanted = True
    else:
        wanted = action.get("type") == "ask" and action.get("deliver", True) and not _stays_local(action)
    if not wanted or not delivery.destination_problem("telegram", delivery.destination("telegram")):
        return options
    return {"deliver": [ORIGIN]}


def _in_nerva(origin: Any) -> bool:
    return isinstance(origin, dict) and origin.get("channel") in jobs_conversation.SURFACES


def _stays_local(action: Any) -> bool:
    from ..kernel.capabilities import LOCAL_ONLY_AGENTS

    return action.get("type") == "ask" and str(action.get("agent") or "").strip().lower() in LOCAL_ONLY_AGENTS


def answers_in(runner: Any, job: Any, *, romanian: bool = False) -> str:
    """One sentence for the reply that armed *job* from a chat: where its results will go."""
    if not getattr(job, "origin", None):
        return ""
    try:
        [route] = runner.text_delivery.routes(job)[0]
    except Exception:  # noqa: BLE001 — the job is armed; the reply must not read as a refusal
        return ""
    if romanian:
        if _in_nerva(job.origin) and route.target != ORIGIN:
            return (f"Rezultatele ajung la {_in_romanian(route.label)}. Ca să le primești în conversația aceasta, bifează "
                    "Chat that asked la livrarea sarcinii. ")
        more = " Ca să le primești în acest grup, trimite aici /channels name NUME." if "named channels" in route.label else ""
        return f"Rezultatele ajung la {_in_romanian(route.label)}.{more} "
    if _in_nerva(job.origin) and route.target != ORIGIN:
        return f"Results go to {route.label}. To get them in this chat, tick Chat that asked in the job's Delivery. "
    more = " To get them in this group, send /channels name NAME here." if "named channels" in route.label else ""
    return f"Results go to {route.label}.{more} "


def _in_romanian(label: str) -> str:
    """A place of ``_label`` in Romanian; what is not one of its own words (a name, a reason) stays as it is."""
    for english, romanian in ((_ASKED, "conversația care a cerut"), (", in Nerva", ", din Nerva"), ("home channel", "canalul principal"),
                              ("owner chat", "conversația ta"), (", topic ", ", subiectul "), (" was not used: ", " nu s-a folosit: ")):
        label = label.replace(english, romanian)
    return label


def _address(origin: dict) -> str:
    topic = f":topic:{origin['thread']}" if origin.get("thread") else ""
    address = f"{origin.get('chat', '')}{topic}"
    try:
        directory.parse_address(address)
    except ValueError:
        return ""
    return address


def _origin_address(orch: Any, job: Any) -> tuple[str, str]:
    """``(address, "")`` of the chat a job came from, or ``("", why it cannot be used)``.
    The saved chat grants nothing by itself: its owner is decided again, as for a message."""
    from .jobs_text import OUTSIDE_TEXT, _author

    origin = job.origin
    if _in_nerva(origin):
        why = (jobs_conversation.LOCAL_AGENT if _stays_local(job.action)
               else jobs_conversation.FROM_OUTSIDE if _author(job) == OUTSIDE_TEXT
               else jobs_conversation.problem(orch, str(origin.get("session") or "")))
        return ("", why) if why else (f"{jobs_conversation.PREFIX}{origin['session']}", "")
    address = _address(origin) if isinstance(origin, dict) else ""
    if not address:
        return "", "this job was not created from a Telegram chat or a chat in Nerva"
    judge = getattr(orch, "_channel_principal", None)
    chat = directory.parse_address(address)["chat_id"]
    private = origin.get("scope") == "dm" and chat > 0      # Telegram numbers groups below zero
    principal = judge("telegram", origin.get("sender") or None, origin["chat"],
                      "private" if private else "supergroup") if callable(judge) else None
    if getattr(principal, "admin", False) is not True:
        return "", "that chat is no longer confirmed as yours"
    if not private and chat not in _named_chats(getattr(orch, "get_setting", None)):
        return "", "that group is not one of your named channels"
    return address, ""


def _named_chats(getter: Any) -> set[int]:
    found = set()
    for name in directory.names(getter):
        with suppress(directory.DirectoryError):      # one unreadable entry names no chat
            found.add(directory.resolve(getter, name).chat_id)
    return found


def place(delivery: Any, job: Any, target: str, resolved_from: str | None) -> tuple:
    """``(adapter, address)`` of a recorded route now. An origin that is no longer usable is
    not replaced here: only :func:`resolve`, when the job runs, chooses the home channel."""
    if target != ORIGIN:
        return delivery.destination(target)
    adapter, home = delivery.destination("telegram")
    if resolved_from == ORIGIN_FALLBACK:
        return adapter, home
    found, why = _origin_place(delivery, job, adapter)
    if why in (jobs_conversation.DELETED, jobs_conversation.ARCHIVED):
        # A held or unsent message still has this address: the attempt finds the chat gone and moves
        # it home, with the reason, as it does for a chat that Telegram refuses.
        return found[0], f"{jobs_conversation.PREFIX}{job.origin['session']}"
    return found


def _origin_place(delivery: Any, job: Any, adapter: Any) -> tuple[tuple, str]:
    """``((adapter, address), "")`` of the chat that asked, or an address nothing can be sent
    to and why. *adapter* is Telegram's."""
    from .jobs_text import _author

    address, why = _origin_address(delivery.runner._orch, job)
    if _in_nerva(job.origin):
        adapter = jobs_conversation.Conversation(delivery.runner._orch, _author(job))
    return (adapter, address or f"!{why}"), why


def _label(delivery: Any, target: str, resolved_from: str, address: str) -> str:
    from .jobs_text import is_name, transport

    if transport(target) != "telegram":
        return target.replace("_", " ").capitalize()
    if jobs_conversation.is_conversation(address):
        return f"{_ASKED}, in Nerva"
    if resolved_from == ORIGIN:
        where = _ASKED
    elif is_name(target):
        where = target
    else:
        try:
            home = directory.home(getattr(delivery.runner._orch, "get_setting", None))
        except directory.DirectoryError:
            home = None
        where = "home channel" if home is not None else "owner chat"
    try:
        topic = directory.parse_address(address).get("message_thread_id")
    except ValueError:
        topic = None
    return f"Telegram, {where}" + (f", topic {topic}" if topic else "")


def fallback(delivery: Any, job: Any, why: str) -> Route:
    destination = place(delivery, job, ORIGIN, ORIGIN_FALLBACK)
    label = _label(delivery, ORIGIN, ORIGIN_FALLBACK, destination[1])
    return Route(ORIGIN, ORIGIN, ORIGIN_FALLBACK, destination, f"{label} ({_ASKED} was not used: {why})")


def _one(delivery: Any, job: Any, name: str, resolved_from: str, requested: str) -> Route:
    destination = delivery.destination(name)
    return Route(name, requested, resolved_from, destination, _label(delivery, name, resolved_from, destination[1]))


def _origin(delivery: Any, job: Any) -> Route:
    destination, why = _origin_place(delivery, job, delivery.destination("telegram")[0])
    if why == jobs_conversation.LOCAL_AGENT:
        # Never moved to a channel: that would send off this computer what the owner kept on it.
        return Route(ORIGIN, ORIGIN, ORIGIN, destination, f"{_ASKED}, in Nerva")
    if why:
        return fallback(delivery, job, why)
    return Route(ORIGIN, ORIGIN, ORIGIN, destination, _label(delivery, ORIGIN, ORIGIN, destination[1]))


def resolve(delivery: Any, job: Any, names: list[str], *, default: bool = False) -> tuple[list[Route], list[str]]:
    """``(routes, channels "all" left out)``: one route for each different place, in order.

    *default*: the job has no delivery list, so *names* is where such a job sends."""
    from .jobs_text import transport

    found: list[Route] = []
    left_out: list[str] = []
    for name in names:
        if name == ORIGIN:
            found.append(_origin(delivery, job))
        elif name == ALL:
            ready, left_out = delivery.reachable()
            # With nothing to reach, the run names Telegram's own problem, as a job without a list does.
            found.extend(_one(delivery, job, channel, ALL, ALL) for channel in ready or ["telegram"])
        else:
            found.append(_one(delivery, job, name, DEFAULT if default else EXPLICIT, name))
    places: dict[tuple, Route] = {}
    for route in found:
        address = route.destination[1]
        usable = transport(route.target) == "telegram" and address and not address.startswith("!")
        key = ("telegram", address) if usable else ("", route.target)
        first = places.get(key)
        if first is None:
            places[key] = route
        elif route.requested not in first.requested.split(", "):
            places[key] = replace(first, requested=f"{first.requested}, {route.requested}")
    return list(places.values()), left_out


def choices(rows: list[dict], jobs: Any = ()) -> list[dict]:
    """The two routing words for the picker and the terminal, from the channels' own rows. The chat
    that asked needs no Telegram once one of *jobs* was set in a chat in Nerva."""
    channels = [row for row in rows if not row["id"].startswith("#")]
    telegram = next(row for row in channels if row["id"] == "telegram")
    here = not telegram["ready"] and any(_in_nerva(job.origin) for job in jobs)
    return [
        {"id": ORIGIN, "label": "Chat that asked", "ready": True,
         "reason": f"Only for a job you set in a chat in Nerva. {telegram['reason']}"} if here else
        {"id": ORIGIN, "label": "Chat that asked", "ready": telegram["ready"],
         "reason": "The chat you scheduled the job from, in Telegram or in Nerva. If it was made elsewhere "
                   "or that chat cannot be used, your home channel gets the result." if telegram["ready"] else telegram["reason"]},
        {"id": ALL, "label": "Every connected channel", "ready": any(row["ready"] for row in channels),
         "reason": "Each channel that can receive when the job runs. Chats you named with # are not included."
                   if any(row["ready"] for row in channels) else "No channel can receive results now."},
    ]


__all__ = ["ALL", "ORIGIN", "ORIGIN_FALLBACK", "Route", "answer_here", "choices", "fallback", "origin_of",
           "place", "resolve", "where_nobody_chose"]
