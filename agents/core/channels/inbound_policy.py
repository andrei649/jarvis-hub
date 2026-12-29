"""inbound_policy.py — the owner's rules for who is answered on a channel, and when (H111).

One ordered chain decides what becomes of a message a person writes on any channel. The first rule
that applies ends it:

1. an unknown kind of chat is dropped;
2. a room that is not on ``TELEGRAM_ALLOWED_CHAT_IDS``, when that list names any, is dropped;
3. a chat or topic whose rule says ``answer: false`` is dropped;
4. in a room, a sender not on ``TELEGRAM_GROUP_ALLOWED_USER_IDS`` or not on the place's own
   ``senders`` is dropped;
5. in a room, a message must address the bot (a mention, a reply to it, ``/command@bot`` or one of
   the place's ``wake_words``) unless ``mention`` is false there; any other is dropped, or kept as
   context where ``observe`` is true;
6. outside the place's ``hours`` nothing is answered: dropped, or kept as context as in 5.

The chain is :func:`.group_policy.gate_message`. An adapter with rooms asks it early, before it reads
an attachment; the gateway asks it again for every channel, after pairing, so an adapter that asks
nothing is still held to the rules it can be held to. Pairing itself is not here: a rule narrows who
is answered and admits nobody.

The rules are one setting, ``channels.inbound_rules``: an object keyed by place. ``*`` is every
channel, ``telegram`` one channel, ``telegram:-1001`` one chat of it and ``telegram:-1001:7`` one
forum topic. Each field is taken from the narrowest place that sets it. For ``mention`` and
``observe`` the two ``TELEGRAM_GROUP_*`` variables stand between the chat and the channel, and a
variable the administrator pinned stands above everything. The two lists of the environment are a
limit no rule widens.

The owner is not shut out by the rules of a direct chat, nor by the hours when what they write is a
command, so ``/stop`` works at night. A stored table that cannot be read closes the rooms and leaves
direct chats as they were.
"""

from __future__ import annotations

import contextlib
import contextvars
import dataclasses
import hashlib
import json
import logging
import re
import threading
import time
from collections import OrderedDict
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

from .catalog import SHIPPED
from .descriptor import INBOUND_RULES
from .group_policy import ANSWER, DROP, OBSERVE, GateDecision, GroupPolicy, PlaceRules, gate_message

logger = logging.getLogger("jarvis.channels.policy")

CATEGORY, KEY = "channels", "inbound_rules"
SETTING = f"{CATEGORY}.{KEY}"
EVERYWHERE = "*"
MAX_PLACES = 100
MAX_ITEMS = 64
MAX_WINDOWS = 14
MAX_WAKE_WORDS = 16
#: Which rule of a channel's descriptor a field belongs to.
FIELDS = {"mention": "mention", "wake_words": "mention", "observe": "mention",
          "senders": "sender", "answer": "group", "hours": "schedule"}
_ENV = {"mention": "TELEGRAM_GROUP_REQUIRE_MENTION", "observe": "TELEGRAM_GROUP_OBSERVE"}
_DAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
_WINDOW = re.compile(r"([a-z,-]+) +([0-9]{1,2}):([0-9]{2}) *- *([0-9]{1,2}):([0-9]{2})")
_CHAT = re.compile(r"-?[1-9][0-9]{0,19}")
_ID = re.compile(r"[1-9][0-9]{0,19}")

OUTSIDE_HOURS = "outside_hours"
UNREADABLE = "rules_unreadable"


class InboundRuleError(ValueError):
    """What is wrong with a rule, in words for the owner."""


class StoredRulesDamaged(InboundRuleError):
    """The table in the settings store is not valid, so nothing is added to it."""


# ── hours ────────────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class Window:
    days: frozenset[int]
    start: int                  # minute of the day
    end: int                    # minute of the day it closes; at or before *start*: the next day
    text: str

    def holds(self, day: int, minute: int) -> bool:
        if self.end > self.start:
            return day in self.days and self.start <= minute < self.end
        return (day in self.days and minute >= self.start) or ((day - 1) % 7 in self.days and minute < self.end)


def _days(text: str) -> frozenset[int]:
    if text == "daily":
        return frozenset(range(7))
    found: set[int] = set()
    for part in text.split(","):
        first, dash, last = part.partition("-")
        if first not in _DAYS or (dash and last not in _DAYS):
            raise InboundRuleError("a day is mon, tue, wed, thu, fri, sat or sun, a range of them, or daily")
        begin = _DAYS.index(first)
        count = (_DAYS.index(last) - begin) % 7 + 1 if dash else 1
        found |= {(begin + step) % 7 for step in range(count)}
    return frozenset(found)


def parse_window(value: object) -> Window:
    text = " ".join(value.lower().split()) if isinstance(value, str) and len(value) <= 80 else ""
    match = _WINDOW.fullmatch(text)
    if match is None:
        raise InboundRuleError('hours are written "mon-fri 08:00-20:00", "sat,sun 10:00-14:00" or "daily 22:00-02:00"')
    hour, minute, end_hour, end_minute = (int(match.group(n)) for n in range(2, 6))
    start, end = hour * 60 + minute, end_hour * 60 + end_minute
    if minute > 59 or end_minute > 59 or start >= 1440 or end > 1440:
        raise InboundRuleError("a time of day goes from 00:00 to 23:59, and hours can end at 24:00")
    if start == end:
        raise InboundRuleError('hours that end when they start name no time; for no limit write "always"')
    return Window(_days(match.group(1)), start, end, text)


def is_open(windows: tuple[Window, ...], at: float, zone: Any) -> bool:
    """Whether *at* falls in one of *windows*; no window is no limit."""
    if not windows:
        return True
    here = datetime.fromtimestamp(at, zone)
    return any(window.holds(here.weekday(), here.hour * 60 + here.minute) for window in windows)


def next_open(windows: tuple[Window, ...], at: float, zone: Any) -> float | None:
    """When the next of *windows* begins, after *at*."""
    here = datetime.fromtimestamp(at, zone)
    midnight = here.replace(hour=0, minute=0, second=0, microsecond=0, fold=0)
    starts = [begin for window in windows for ahead in range(8)
              if (day := midnight + timedelta(days=ahead)).weekday() in window.days
              and (begin := day.replace(hour=window.start // 60, minute=window.start % 60).timestamp()) > at]
    return min(starts, default=None)


# ── the stored table ─────────────────────────────────────────────────────────


def split_place(place: object) -> tuple[str, str | None, str | None]:
    """``telegram:-1001:7`` as (channel, chat, topic), or :class:`InboundRuleError`."""
    channel, *rest = str(place).split(":")
    if channel == EVERYWHERE and not rest:
        return channel, None, None
    rules = SHIPPED[channel].inbound_rules if channel in SHIPPED else None
    if rules is None:
        raise InboundRuleError(f"{str(place)[:60]!r} names no channel of this hub")
    if rest and "group" not in rules:
        raise InboundRuleError(f"{channel} has no separate chats to make a rule for")
    if len(rest) > 2 or (rest and not _CHAT.fullmatch(rest[0])) or (len(rest) == 2 and not _ID.fullmatch(rest[1])):
        raise InboundRuleError(f"{str(place)[:60]!r} is not channel, channel:chat id or channel:chat id:topic id")
    return channel, rest[0] if rest else None, rest[1] if len(rest) == 2 else None


def _flag(name: str, value: object) -> bool:
    if type(value) is not bool:
        raise InboundRuleError(f"{name} is true or false")
    return value


def _wake_words(value: object) -> tuple[str, ...]:
    if not isinstance(value, list) or len(value) > MAX_WAKE_WORDS:
        raise InboundRuleError(f"wake_words is a list of at most {MAX_WAKE_WORDS} words or short phrases")
    words = []
    for word in value:
        text = " ".join(word.split()) if isinstance(word, str) else ""
        if not 2 <= len(text) <= 64 or not text.isprintable() or not any(ch.isalnum() for ch in text):
            raise InboundRuleError("a wake word has from 2 to 64 characters, with a letter or a digit among them")
        words.append(text.casefold())
    return tuple(dict.fromkeys(words))


def _senders(value: object) -> frozenset[str] | None:
    if value == "any":
        return None
    ids = [str(item) for item in value] if isinstance(value, list) else []
    if not 0 < len(ids) <= MAX_ITEMS or not all(_ID.fullmatch(item) for item in ids):
        raise InboundRuleError(f'senders is a list of 1 to {MAX_ITEMS} user ids, or "any" for everyone who is admitted')
    return frozenset(ids)


def _hours(value: object) -> tuple[Window, ...]:
    if value == "always":
        return ()
    if not isinstance(value, list) or not 0 < len(value) <= MAX_WINDOWS:
        raise InboundRuleError(f'hours is a list of 1 to {MAX_WINDOWS} times such as "mon-fri 08:00-20:00", or "always"')
    return tuple(parse_window(item) for item in value)


_PARSE: dict[str, Callable[[object], Any]] = {
    "mention": lambda value: _flag("mention", value), "observe": lambda value: _flag("observe", value),
    "answer": lambda value: _flag("answer", value), "wake_words": _wake_words, "senders": _senders, "hours": _hours}


def parse_rule(place: str, raw: object) -> dict[str, Any]:
    channel, chat, _topic = split_place(place)
    if not isinstance(raw, dict) or not raw:
        raise InboundRuleError(f"{place}: a rule is an object with at least one of {', '.join(FIELDS)}")
    applies = INBOUND_RULES if channel == EVERYWHERE else SHIPPED[channel].inbound_rules
    entry = {}
    for name, value in raw.items():
        if name not in FIELDS:
            raise InboundRuleError(f"{place}: {str(name)[:40]!r} is not a rule; the rules are {', '.join(FIELDS)}")
        if FIELDS[name] not in applies:
            raise InboundRuleError(f"{place}: {name} has no meaning there, it applies to rooms")
        if chat is None and name in ("answer", "senders"):
            raise InboundRuleError(f"{place}: {name} belongs to one chat or topic, such as telegram:-1001")
        try:
            entry[name] = _PARSE[name](value)
        except InboundRuleError as exc:
            raise InboundRuleError(f"{place}: {exc}") from None
    return entry


def parse(value: object) -> dict[str, dict[str, Any]]:
    """The whole table, or :class:`InboundRuleError` naming the first thing wrong."""
    if value in (None, ""):
        return {}
    if not isinstance(value, dict):
        raise InboundRuleError("expected an object keyed by place, such as telegram or telegram:-1001")
    if len(value) > MAX_PLACES:
        raise InboundRuleError(f"at most {MAX_PLACES} places")
    return {str(place): parse_rule(str(place), raw) for place, raw in value.items()}


def configuration_problem(value: object) -> str | None:
    """The settings screen's check of ``channels.inbound_rules``."""
    try:
        parse(value)
    except InboundRuleError as exc:
        return f"{KEY}: {exc}"
    return None


def _stored() -> Any:
    from .. import settings_db

    found, value = settings_db.read_setting(CATEGORY, KEY)
    return value if found else {}


def _pinned_flags() -> dict[str, bool]:
    """The two flags of the environment an administrator fixed: no rule changes those."""
    from ..env_config import is_recognized_bool, truthy
    from ..managed_scope import env_pins

    pins = env_pins(strict=False)
    return {name: truthy(pins[env]) for name, env in _ENV.items() if is_recognized_bool(pins.get(env))}


def resolve(table: Mapping[str, Mapping[str, Any]], channel: str, chat: Any = None, topic: Any = None,
            base: GroupPolicy | None = None, pinned: Callable[[], Mapping[str, bool]] = _pinned_flags,
            ) -> tuple[PlaceRules, dict[str, str]]:
    """What holds in one place, and where each field comes from."""
    base = base or GroupPolicy()
    places = [name for name in ((f"{channel}:{chat}:{topic}" if chat is not None and topic is not None else None),
                                (f"{channel}:{chat}" if chat is not None else None), ".env", channel, EVERYWHERE)
              if name is not None]
    from_env = {name: value for name, value in (("mention", base.require_mention), ("observe", base.observe_mode))
                if name in base.stated or value != getattr(PlaceRules, name)}
    layers = [(name, from_env if name == ".env" else table.get(name) or {}) for name in places]
    values: dict[str, Any] = {}
    origin: dict[str, str] = {}
    fixed = pinned() if any({"mention", "observe"} & set(layer) for _name, layer in layers) else {}
    for name in FIELDS:
        found = next(((place, layer[name]) for place, layer in [("managed", fixed), *layers] if name in layer), None)
        if found is not None:
            origin[name], values[name] = found
    return PlaceRules(**values), origin


# ── when a message was written ───────────────────────────────────────────────

_WRITTEN: contextvars.ContextVar[float | None] = contextvars.ContextVar("inbound-written-at", default=None)


@contextlib.contextmanager
def written(at: float | None):
    """The turn in here answers a message written *at*: that moment is what the hours are read
    for, however long it waited for the hub to start or for the chat's running turn."""
    reset = _WRITTEN.set(at)
    try:
        yield
    finally:
        _WRITTEN.reset(reset)


# ── the policy of one hub ────────────────────────────────────────────────────


@dataclass
class Tally:
    """What the rules kept from being answered, by place and rule. Counts only."""

    limit: int = 200
    rows: OrderedDict = field(default_factory=OrderedDict)

    def count(self, place: str, rule: str, at: float) -> bool:
        """Count one; True when this place and rule were not counted yet on this day."""
        row = self.rows.pop((place, rule), None) or {"count": 0, "last": 0.0}
        fresh = int(row["last"] // 86400) != int(at // 86400)
        self.rows[(place, rule)] = {"count": row["count"] + 1, "last": at}
        while len(self.rows) > self.limit:
            self.rows.popitem(last=False)
        return fresh

    def view(self) -> list[dict[str, Any]]:
        return [{"place": place, "rule": rule, **row} for (place, rule), row in reversed(self.rows.items())]


class InboundPolicy:
    """The rules as they stand now, read for every message."""

    AUDITS_A_DAY = 200

    def __init__(self, *, rules: Callable[[], Any] = _stored, is_owner: Callable[..., bool] | None = None,
                 audit: Callable[[str, str], None] | None = None, clock: Callable[[], float] = time.time,
                 zone: Callable[[], Any] | None = None) -> None:
        self._rules, self._is_owner, self._audit, self._clock, self._zone = rules, is_owner, audit, clock, zone
        self._parsed: tuple[str, dict] = ("{}", {})
        self._read = False
        self._warned = ""
        self._told: OrderedDict[tuple, float] = OrderedDict()
        self._audited = (0, 0)
        self.tally = Tally()
        self._lock = threading.Lock()

    # ── what is stored ──

    def table(self) -> dict[str, dict[str, Any]]:
        """The rules now, or :class:`InboundRuleError`. A store that cannot be read for a moment
        leaves the rules it gave last; one that never gave any is an error."""
        try:
            raw = self._rules()
        except Exception as exc:
            if self._read:
                return self._parsed[1]
            raise InboundRuleError("the settings store cannot be read") from exc
        text = json.dumps(raw, sort_keys=True, default=str)
        if text != self._parsed[0]:
            self._parsed = (text, parse(raw))
        self._read = True
        return self._parsed[1]

    def problem(self) -> str | None:
        try:
            self.table()
        except InboundRuleError as exc:
            return str(exc)
        return None

    def zone(self) -> Any:
        from ..autonomy.schedule_timezone import app_schedule_timezone

        try:
            return (self._zone or app_schedule_timezone)()
        except ValueError:
            return None         # the clock of this computer, as quiet hours fall back too

    def owner(self, channel: str, sender: Any, chat_id: Any) -> bool:
        if sender is None:
            # The hub's own browser and microphone name nobody: whoever uses them commands it.
            return channel in SHIPPED and "sender" not in SHIPPED[channel].inbound_rules
        try:
            return self._is_owner is not None and self._is_owner(channel, sender, chat_id) is True
        except Exception:
            logger.warning("Inbound rules: who the owner is could not be read", exc_info=True)
            return False

    # ── one message ──

    def judge(self, channel: str, text: str, *, chat_type: Any = "private", chat_id: Any = None, topic: Any = None,
              sender: Any = None, base: GroupPolicy | None = None, addressed: bool | None = None,
              hours: bool = True, at: float | None = None, **facts: Any) -> GateDecision:
        """What becomes of *text* here. *addressed* True: its adapter has already found that it
        speaks to the bot. *hours* False leaves the last rule out: what answers a question the
        bot asked, or takes back what it offered, belongs to a turn that was let in."""
        direct = str(chat_type or "").strip().lower() == "private"
        base = base or GroupPolicy()
        try:
            rules, _origin = resolve(self.table(), channel, chat_id, topic, base)
        except InboundRuleError as exc:
            if not direct:
                if self._warned != str(exc):
                    self._warned = str(exc)
                    logger.warning("Inbound rules: %s is not valid (%s); no room is answered until it is", SETTING, exc)
                return GateDecision(DROP, UNREADABLE, text)
            rules = PlaceRules(mention=base.require_mention, observe=base.observe_mode)
        is_owner = bool(rules.hours or (direct and not rules.answer)) and self.owner(channel, sender, chat_id)
        if direct and is_owner and sender is not None:
            rules = dataclasses.replace(rules, answer=True, hours=())
        opened = not (hours and rules.hours) or is_open(rules.hours, self._moment(at), self.zone())
        decision = gate_message(base, chat_type=chat_type, chat_id=chat_id, thread_id=topic, sender_id=sender,
                                text=text, rules=rules, addressed=addressed, opened=opened, **facts)
        if decision.reason == OUTSIDE_HOURS and is_owner:
            from .batching import is_command

            plain = gate_message(base, chat_type=chat_type, chat_id=chat_id, thread_id=topic, sender_id=sender,
                                 text=text, rules=rules, addressed=addressed, **facts)
            if is_command(plain.text):
                return plain
        return decision

    def _moment(self, at: float | None = None) -> float:
        """When the message being judged was written: now, unless its adapter knows better."""
        at = _WRITTEN.get() if at is None else at
        return self._clock() if at is None else at

    def note(self, channel: str, chat_id: Any, topic: Any, rule: str) -> None:
        """Keep that *rule* left a message unanswered, also one kept as context: a count the owner
        can look at, and one line of the audit log a day for each place and rule."""
        rule = "not_addressed" if rule == OBSERVE else rule
        place = ":".join(str(part) for part in (channel, chat_id, topic) if part is not None)[:80]
        now = self._clock()
        with self._lock:
            fresh = self.tally.count(place, rule, now)
            day, written_today = self._audited
            if day != int(now // 86400):
                day, written_today = int(now // 86400), 0
            if not fresh or self._audit is None or written_today >= self.AUDITS_A_DAY:
                self._audited = (day, written_today)
                return
            self._audited = (day, written_today + 1)
        chat = hashlib.sha256(place.encode()).hexdigest()[:12]
        try:
            self._audit(f"{channel} message left unanswered: {rule} (place {chat})", "inbound_ignored")
        except Exception:
            logger.warning("Inbound rules: an audit row could not be written", exc_info=True)

    def closed_notice(self, channel: str, chat_id: Any, topic: Any = None, *, always: bool = False) -> str | None:
        """What a person who writes outside the hours is told: once until the place opens again,
        or each time with *always*. None when they were told."""
        try:
            rules, _origin = resolve(self.table(), channel, chat_id, topic)
        except InboundRuleError:
            return None
        zone = self.zone()
        opens = next_open(rules.hours, self._moment(), zone)
        if opens is None:
            return None
        key = (channel, str(chat_id), str(topic))
        with self._lock:
            if not always and self._told.get(key) == opens:
                return None
            self._told.pop(key, None)
            self._told[key] = opens
            while len(self._told) > 512:
                self._told.popitem(last=False)
        when = "; ".join(window.text for window in rules.hours)
        return (f"Nerva answers here {when} ({zone or 'the time of its computer'}). "
                "This message was not passed on; write again then.")

    # ── what the owner sees ──

    def view(self, base: GroupPolicy | None = None) -> dict[str, Any]:
        base = base or GroupPolicy()
        try:
            stored: Any = self._rules()
        except Exception:
            stored = None
        problem = self.problem()
        table = {} if problem else self.table()
        places = [EVERYWHERE, *SHIPPED, *sorted(name for name in table if ":" in name)]
        rows = []
        for place in places:
            channel, chat, topic = split_place(place)
            rules, origin = resolve(table, channel, chat, topic, base if channel == "telegram" else None)
            applies = INBOUND_RULES if channel == EVERYWHERE else SHIPPED[channel].inbound_rules
            rows.append({
                "place": place, "own": (stored or {}).get(place) if not problem else None,
                "applies": [name for name, rule in FIELDS.items() if rule in applies
                            and (chat is not None or name not in ("answer", "senders"))],
                "in_force": {"mention": rules.mention, "observe": rules.observe, "answer": rules.answer,
                             "wake_words": list(rules.wake_words),
                             "senders": "any" if rules.senders is None else sorted(rules.senders),
                             "hours": [window.text for window in rules.hours] or "always"},
                "from": origin})
        return {"setting": SETTING, "problem": problem, "zone": str(self.zone() or "the time of this computer"),
                "places": rows, "ignored": self.tally.view(),
                "limits": {"chats": sorted(base.allowed_chat_ids), "senders": sorted(base.allowed_sender_ids)}}


def save(place: str, rule: Mapping[str, Any] | None) -> None:
    """Store the rule of one place, or remove it. The caller holds the settings-write lock."""
    from .. import settings_db

    table = _stored()
    try:
        parse(table)
    except InboundRuleError as exc:
        raise StoredRulesDamaged(str(exc)) from None
    changed = {name: value for name, value in (table or {}).items() if name != place}
    if rule is not None:
        parse_rule(place, dict(rule))
        changed[place] = dict(rule)
    parse(changed)
    settings_db.put_category(CATEGORY, {KEY: changed})


__all__ = ["ANSWER", "DROP", "EVERYWHERE", "InboundPolicy", "InboundRuleError", "OBSERVE", "OUTSIDE_HOURS", "SETTING", "StoredRulesDamaged",
           "configuration_problem", "is_open", "next_open", "parse", "parse_window", "resolve", "save", "written"]
