"""H438 — one filter for every verb that means "the chats that ...".

The list, the stats, the bulk archive and the bulk delete take the same fields
(:class:`FilterFields`), read by one parser and judged by one function (:func:`matches`), so
what ``nerva sessions list`` shows for a filter is what ``nerva sessions prune`` reviews.

A chat is a conversation: every session of a continued chat together. Its age runs from its
latest message (or the owner's later unarchive or resume), never from when it was started.

What a chat used is read from its saved replies and from the cost ledger
(``cost_tracker``). Neither is complete for every chat: an imported reply names no model, a
model without a price has no cost, and the ledger keeps the newest chats only. So each figure
says whether it is all of it. "At least" is answered from what is known; "at most" is answered
only for a figure that is complete, because a delete rule must not take a chat for cheap or
small when nobody measured it.
"""
from __future__ import annotations

import json
import logging
import sqlite3
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any, Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StrictBool,
    StrictInt,
    StrictStr,
    field_validator,
    model_validator,
)

logger = logging.getLogger("jarvis.session_filter")

MAX_DAYS = 36500
_COUNT_MAX = 10**12
_RANGES = (("min_cost_usd", "max_cost_usd"), ("min_tokens", "max_tokens"), ("min_tool_calls", "max_tool_calls"))


class FilterFields(BaseModel):
    """The fields a request may filter by. Every one given must hold."""
    model_config = ConfigDict(extra="forbid")
    older_than_days: StrictInt | None = Field(default=None, ge=1, le=MAX_DAYS)
    newer_than_days: StrictInt | None = Field(default=None, ge=1, le=MAX_DAYS)
    source: Literal["native", "claude", "codex", "hermes", "nerva"] | None = None
    title: StrictStr | None = Field(default=None, min_length=1, max_length=256)
    model: StrictStr | None = Field(default=None, min_length=1, max_length=256)
    provider: StrictStr | None = Field(default=None, min_length=1, max_length=128)
    min_cost_usd: float | None = Field(default=None, strict=True, ge=0, le=10**9, allow_inf_nan=False)
    max_cost_usd: float | None = Field(default=None, strict=True, ge=0, le=10**9, allow_inf_nan=False)
    min_tokens: StrictInt | None = Field(default=None, ge=0, le=_COUNT_MAX)
    max_tokens: StrictInt | None = Field(default=None, ge=0, le=_COUNT_MAX)
    min_tool_calls: StrictInt | None = Field(default=None, ge=0, le=_COUNT_MAX)
    max_tool_calls: StrictInt | None = Field(default=None, ge=0, le=_COUNT_MAX)
    telegram: Literal["only", "hide"] | None = None
    empty_only: StrictBool = False
    archived: Literal["any", "active", "archived"] = "any"

    @field_validator("title", "model", "provider")
    @classmethod
    def _says_something(cls, value):
        if value is not None and not value.strip():
            raise ValueError("a blank text would match every chat")
        return value.strip() if value is not None else None

    @model_validator(mode="after")
    def _can_match(self):
        for low, high in _RANGES:
            least, most = getattr(self, low), getattr(self, high)
            if least is not None and most is not None and least > most:
                raise ValueError(f"{low} is above {high}")
        if (self.older_than_days is not None and self.newer_than_days is not None
                and self.newer_than_days <= self.older_than_days):
            raise ValueError("newer_than_days must be more than older_than_days")
        return self

    def chosen(self) -> dict:
        """The fields that say something: what an answer repeats, and what makes a rule. "At most
        0" does; "at least 0" is every chat."""
        return {name: value for name, value in self.model_dump().items()
                if (known := FilterFields.model_fields.get(name)) and value != known.default
                and not (name.startswith("min_") and value == 0)}

    def is_rule(self) -> bool:
        """Whether this names chats at all; "archived ones" alone is where, not which."""
        return bool(self.chosen().keys() - {"archived"})


#: Fields that need the chat's saved messages and the ledger; the rest is in its row.
_USAGE = ("model", "provider", "min_cost_usd", "max_cost_usd", "min_tokens", "max_tokens",
          "min_tool_calls", "max_tool_calls")


@dataclass
class Usage:
    """What one conversation used, and whether each figure is all of it."""
    models: set[str] = field(default_factory=set)
    providers: set[str] = field(default_factory=set)
    tool_calls: int = 0
    tool_calls_known: bool = True
    tokens: int = 0
    tokens_known: bool = True
    cost_usd: float = 0.0
    cost_known: bool = True

    def fields(self) -> dict:
        return {"models": sorted(self.models), "providers": sorted(self.providers),
                "tool_calls": self.tool_calls if self.tool_calls_known else None,
                "tokens": self.tokens, "tokens_known": self.tokens_known,
                "cost_usd": round(self.cost_usd, 6), "cost_known": self.cost_known}


def _seed(session: Any, store: Any) -> list[dict] | None:
    """The messages of an imported or continued chat nobody wrote in yet: what it starts from."""
    with store._lock:
        row = store._conn.execute(
            "SELECT seed_json FROM session_imports WHERE session_id=? AND instance_id=? "
            "UNION ALL SELECT seed_json FROM session_continuations WHERE session_id=?",
            (session.id, session.instance, session.id)).fetchone()
    turns = json.loads(row[0]) if row else None
    return turns if isinstance(turns, list) and all(isinstance(turn, dict) for turn in turns) else None


def _turns(session: Any, store: Any) -> list[dict] | None:
    """Every saved message of one session, the ones that left the window too; None when they
    cannot be read or are another chat's."""
    from agents.core.memory import earlier_turns
    from agents.core.session_archive import _files

    path = _files(session.id, None)["snapshot"]
    try:
        document = json.loads(path.read_text(encoding="utf-8"))
        if document.get("instance_id") not in (None, session.instance):
            return None
        turns, _first, complete = earlier_turns.joined(path.parent, document)
        return turns if complete and all(isinstance(turn, dict) for turn in turns) else None
    except FileNotFoundError:
        if not session.seeded:
            return None if session.turns else []
        try:
            return _seed(session, store)
        except (sqlite3.Error, ValueError, AttributeError, RecursionError):
            return None
    except (OSError, ValueError, KeyError, TypeError, AttributeError, RecursionError):
        logger.warning("a saved chat could not be read for its usage", exc_info=True)
        return None


def _number(value: Any) -> float | None:
    return value if type(value) in (int, float) and value >= 0 else None


def _session_usage(session: Any, store: Any, seen: set[tuple[str, str]]) -> Usage:
    """What one session used. ``seen`` holds the replies of the parts before it: the ones it
    was started from are theirs, not its own."""
    from agents.core import cost_tracker
    from agents.core.memory.conversation import MAX_TOOL_NAMES

    usage, turns = Usage(), _turns(session, store)
    if turns is None:
        usage.tool_calls_known = usage.tokens_known = usage.cost_known = False
    # An import keeps some of the other program's tool names, not each of its calls.
    usage.tool_calls_known &= not session.source
    calls, unbilled, own = 0, False, set()
    for turn in turns or []:
        if turn.get("role") != "assistant":
            continue
        reply = (str(turn.get("timestamp") or ""), str(turn.get("content")))
        if reply[0] and reply in seen:
            continue
        own.add(reply)
        usage.tool_calls_known &= not turn.get("foreign_origin")
        tools = turn.get("tools") or []
        if isinstance(tools, list) and all(isinstance(name, str) for name in tools):
            usage.tool_calls += len(tools)
            usage.tool_calls_known &= len(tools) < MAX_TOOL_NAMES      # the reply may have made more
        else:
            usage.tool_calls_known = False
        for call in turn.get("model_calls") or []:
            if isinstance(call, dict):
                usage.models |= {call["model"]} if isinstance(call.get("model"), str) else set()
                usage.providers |= {call["provider"]} if isinstance(call.get("provider"), str) else set()
        spent = turn.get("reply_usage")
        if not isinstance(spent, dict):
            unbilled = True
            continue
        calls += int(_number(spent.get("api_calls")) or 0)
        tokens = [_number(spent.get(key)) for key in ("input_tokens", "output_tokens")]
        cost = _number(spent.get("estimated_cost_usd"))
        usage.tokens += int(sum(value or 0 for value in tokens))
        usage.tokens_known &= None not in tokens
        usage.cost_usd += cost or 0.0
        usage.cost_known &= cost is not None
    seen |= own
    # The ledger cannot vouch for a reply saved without its figures: its row may have begun later.
    usage.tokens_known &= not unbilled
    usage.cost_known &= not unbilled
    row = cost_tracker.session_usage(session.id)
    if row is not None:
        measured = not row.get(cost_tracker.UNMEASURED)
        usage.tokens = max(usage.tokens, int(row.get("input_tokens", 0) + row.get("output_tokens", 0)))
        usage.tokens_known &= measured
        usage.cost_usd = max(usage.cost_usd, float(row.get("cost_usd", 0.0)))
        # A row from before unpriced calls were counted is complete only when the replies have all its calls.
        usage.cost_known &= measured and (row["unpriced_calls"] == 0 if "unpriced_calls" in row
                                          else row["calls"] <= calls)
    return usage


def usage_of(chat: Any, store: Any) -> Usage:
    """What a conversation used, over all its sessions, the root first. A continued part
    repeats messages it was started from; each reply counts once."""
    total, seen = Usage(), set()
    for part in (_session_usage(session, store, seen) for session in chat.sessions):
        total.models |= part.models
        total.providers |= part.providers
        total.tool_calls += part.tool_calls
        total.tool_calls_known &= part.tool_calls_known
        total.tokens += part.tokens
        total.tokens_known &= part.tokens_known
        total.cost_usd += part.cost_usd
        total.cost_known &= part.cost_known
    return total


def _within(least: float | None, most: float | None, value: float, whole: bool) -> bool:
    return (least is None or value >= least) and (most is None or (whole and value <= most))


def _names(wanted: str | None, found: set[str]) -> bool:
    """A name, or a part of one, whatever its case (``qwen`` finds ``qwen3.6:27b``)."""
    return wanted is None or any(wanted.casefold() in name.casefold() for name in found)


def _moment(value: str | None) -> datetime | None:
    try:
        at = datetime.fromisoformat((value or "").replace("Z", "+00:00"))
    except ValueError:
        return None
    return at.replace(tzinfo=UTC) if at.tzinfo is None else at


def matches(chat: Any, asked: FilterFields, *, now: datetime, empty: Any = None) -> bool:
    """Whether ``chat`` (``session_prune._Chat``) is one the filter means, the cheap fields
    first. ``empty`` answers for a chat whether nothing was ever said or kept in it."""
    last = _moment(chat.activity)
    if asked.older_than_days is not None and not (
            last and last < now - timedelta(days=asked.older_than_days)):
        return False
    if asked.newer_than_days is not None and not (
            last and last >= now - timedelta(days=asked.newer_than_days)):
        return False
    if (asked.source and chat.source != asked.source
            or asked.archived != "any" and chat.archived != (asked.archived == "archived")
            or asked.telegram and chat.telegram != (asked.telegram == "only")
            or asked.title and not any(asked.title.casefold() in title.casefold() for title in chat.titles)):
        return False
    if any(getattr(asked, name) is not None for name in _USAGE):
        used = chat.usage
        if not (_names(asked.model, used.models) and _names(asked.provider, used.providers)
                and _within(asked.min_cost_usd, asked.max_cost_usd, used.cost_usd, used.cost_known)
                and _within(asked.min_tokens, asked.max_tokens, used.tokens, used.tokens_known)
                and _within(asked.min_tool_calls, asked.max_tool_calls, used.tool_calls, used.tool_calls_known)):
            return False
    return not asked.empty_only or bool(empty and empty(chat))


__all__ = ["FilterFields", "MAX_DAYS", "Usage", "matches", "usage_of"]
