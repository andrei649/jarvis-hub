"""H434: the context engines — what becomes of the older messages once a conversation is too long.

With *Compress long context* on, every request hands its conversation to the engine the owner
chose (``memory.context_engine``). The setting is read for each request, so the next message
already uses a new choice; nothing restarts.

An engine answers for ONE request and never touches the saved conversation:

* :meth:`ContextEngine.select` — which saved messages stand in front of the model this time. By
  default the latest ones (``memory.context_window``).
* :meth:`ContextEngine.stay` — which of the older ones stay, word for word, when that is over the
  budget. The others are left out and one line says how many.

What surrounds the two answers is the same for every engine and not its to change
(``ContextCompressor.compact``): when to act, that old images go first, that the first and the
latest messages are kept, the checkpoint that must land before a message leaves the prompt
(H427), and the lineage row.

``summary``   the default: the older messages become one summary (``ContextCompressor`` itself)
``matching``  the older messages that share words with the present one stay
``recent``    only the latest messages stay

The last two ask no model. An engine that is not known, fails, takes too long or answers with a
message it was not given does not serve the request: ``summary`` does, and the reply says so
(:class:`Guarded`).

To add one, subclass :class:`ContextEngine` here and name it in :data:`ENGINES`; the setting, the
fallback, ``/context`` and the tests that every engine must pass read that table. An engine is
part of Nerva's own code: none is loaded from a folder or a package.
"""

from __future__ import annotations

import asyncio
import logging
import re
from typing import TYPE_CHECKING, Any

from .context_compressor import ContextCompressor, _strip_image

if TYPE_CHECKING:
    from .llm.effective_window import Capacity

logger = logging.getLogger("jarvis.context_engines")

SETTING = "memory.context_engine"
DEFAULT = "summary"
NOTICE_CODE = "context_engine"
#: How long an engine may think about one request before the default one takes it.
ENGINE_SECONDS = 15.0
#: What the line about the messages left out costs, with its label.
_NOTE_TOKENS = 40


class EngineAnswerRefused(ValueError):
    """An engine answered with something other than the messages it was given."""


def left_out(count: int) -> str:
    many = count != 1
    return (f"[{count} message{'s' if many else ''} of this conversation {'are' if many else 'is'} not shown here; "
            f"the saved conversation still has {'them' if many else 'it'}]")


def _note(count: int) -> dict:
    return {"role": "assistant", "agent_id": "note", "content": left_out(count), "synthetic_summary": True}


class ContextEngine(ContextCompressor):
    """An engine that leaves messages out and rewords none. By itself it keeps the first and the
    latest ones only."""

    name = ""
    #: What happens to an older message, to follow "older messages …" in what the owner reads.
    does = "are left out"

    def __init__(self, *, question: str = "", saved: int = 0, **options: Any) -> None:
        super().__init__(**options)
        self.question = question            # the message being answered
        self.saved = saved                 # how many messages the conversation holds

    def select(self, window: list[dict], saved: list[dict], budget: int) -> list[dict]:
        """The messages for this request: *window* is the latest ones, *saved* all of them, both
        oldest first. What is returned is made of *saved*, in its order, and ends as *window* does."""
        return window

    def stay(self, older: list[dict], room: int) -> list[int]:
        """The positions in *older* that stay when the request is over its budget, within *room* tokens."""
        return []

    def cost(self, rows: list[dict]) -> int:
        return sum(self._cost(row) + 4 for row in rows)          # 4: the "[user]: " label

    async def compress(self, turns: list[dict], prior: dict | None = None) -> dict:
        turns = list(turns or [])
        total = sum(self._turn_tokens(row) for row in turns)
        rows = [row for row in turns if not row.get("synthetic_summary")]
        whole = {"compressed": False, "kept": turns, "kept_first": [], "summary": "",
                 "evicted": 0, "tokens": total, "covered": 0}
        if total <= self.max_tokens or len(rows) <= self.keep_first + self.keep_recent:
            return whole
        first, recent = rows[:self.keep_first], rows[-self.keep_recent:]
        older = rows[self.keep_first:-self.keep_recent]
        room = self.max_tokens - self.cost([*first, *recent]) - _NOTE_TOKENS
        # In a thread, so an engine that computes for long holds up this request and not the hub.
        chosen = set(await asyncio.to_thread(self.stay, older, room)) if room > 0 else set()
        staying = [row for at, row in enumerate(older) if at in chosen]
        leaving = [row for at, row in enumerate(older) if at not in chosen]
        if not leaving:
            return whole
        held = await self._held_back(leaving, turns, total)
        if held is not None:
            return held
        shown = [*first, *staying, *recent]
        line = left_out(max(len(leaving), self.saved - len(shown)))
        tokens = sum(self._turn_tokens(row) for row in shown) + self.estimate_tokens(line)
        if tokens >= total:
            return whole
        return {"compressed": True, "kept": recent, "kept_first": [*first, *staying], "summary": line,
                "evicted": len(leaving), "tokens": tokens, "covered": 0, "summary_method": "left_out"}


class Recent(ContextEngine):
    """As many of the latest messages as fit, and no older one."""

    name = "recent"

    def stay(self, older: list[dict], room: int) -> list[int]:
        kept = []
        for at in range(len(older) - 1, -1, -1):
            room -= self.cost([older[at]])
            if room < 0:
                break
            kept.append(at)
        return kept


class Matching(ContextEngine):
    """The latest messages, and the older exchanges that share words with the present message.

    It reads the whole saved conversation, so a question about something said long ago brings
    that exchange back word for word; no model is asked and nothing is reworded. Only the
    latest messages (``memory.compaction_protect_last``) come before a match when there is not
    room for both."""

    name = "matching"
    does = "stay only where they share words with your message"

    @staticmethod
    def _exchanges(rows: list[dict]) -> list[list[int]]:
        """A message of a person with the replies to it, as positions in *rows*."""
        found: list[list[int]] = []
        for at, row in enumerate(rows):
            if row.get("role") == "user" or not found:
                found.append([at])
            else:
                found[-1].append(at)
        return found

    def _best(self, rows: list[dict], room: int) -> list[int]:
        from .memory.fact_rules import word_scores

        exchanges = self._exchanges(rows)
        scores = word_scores(self.question, ["\n".join(str(rows[at].get("content") or "") for at in pair)
                                             for pair in exchanges])
        kept: list[int] = []
        # The best first; of two that match as well, the newer.
        for score, pair in sorted(zip(scores, exchanges, strict=True), key=lambda one: (-one[0], -one[1][0])):
            cost = self.cost([rows[at] for at in pair])
            if score > 0 and cost <= room:
                room -= cost
                kept.extend(pair)
        return sorted(kept)

    def select(self, window: list[dict], saved: list[dict], budget: int) -> list[dict]:
        before = saved[:len(saved) - len(window)]
        room = budget - self.cost(window[-self.keep_recent:]) - _NOTE_TOKENS
        if not before or room <= 0:
            return window
        back = [before[at] for at in self._best(before, room)]
        if not back:
            return window
        missing = len(before) - len(back)
        return [*back, *([_note(missing)] if missing else []), *window]

    def stay(self, older: list[dict], room: int) -> list[int]:
        return self._best(older, room)


#: Every engine there is, the default one first. The setting offers these names.
ENGINES: dict[str, type[ContextCompressor]] = {DEFAULT: ContextCompressor, Recent.name: Recent, Matching.name: Matching}


def does(name: str) -> str:
    """What *name* does with an older message, for a sentence that starts with "older messages"."""
    return getattr(ENGINES.get(name), "does", "become one summary")


def chosen(orch: Any) -> str:
    """The engine that serves the next request, by name. One this version does not have is
    :data:`DEFAULT`, and the reply says so."""
    name = str(orch.get_setting(SETTING, DEFAULT) or DEFAULT).strip()
    if name in ENGINES:
        return name
    logger.warning("the chosen context engine does not exist here; the default one is used")
    _tell("There is no context engine by the chosen name, so this reply used the default one, where older messages "
          "become one summary. Choose one under Settings, Memory.")
    return DEFAULT


async def reads(orch: Any, agent: str = "jarvis") -> Capacity | None:
    """How many tokens the model of the next message reads at once, and how that is known (H673);
    None when there is nothing to say (no model answers, or the hub is still starting)."""
    from . import session_runtime
    from .llm.effective_window import read_window

    try:
        router = orch.llm_router
        backend, model = (session_runtime.route_for(router, agent) or router.select_backend(agent, ""))[:2]
        return (await read_window(backend, model)).capacity(model)
    except Exception:  # noqa: BLE001 — a choice of model never fails because of this figure
        logger.debug("the model's window is not known", exc_info=True)
        return None


async def switch_warning(orch: Any, session: str, had: Capacity | None, has: Capacity | None) -> str:
    """What a model that reads less at once means for the next message of this conversation:
    a sentence for the owner who just chose it, or "" when nothing changes for them."""
    if had is None or has is None or has.tokens >= had.tokens:
        return ""
    was, now = had.tokens, has.tokens
    from .context_compressor import ContextCompressor

    rows = await orch.memory.get_history(session, orch.get_setting("memory.context_window", 6))
    held = ContextCompressor()._used(rows)
    known = f" ({has.words})" if has.estimated else ""
    start = f" It reads about {now:,} tokens at once{known}, less than the model before it, and "
    policy = orch._compaction_policy()
    if orch.get_setting("memory.context_compression", False):
        budget = int(orch.get_setting("memory.compression_max_tokens", 2000) or 0)

        def bound(window: int) -> int:
            return min(budget or window, int(policy.soft * window))

        if not bound(now) <= held < bound(was):
            return ""
        return (f"{start}the latest messages here hold about {held:,}: when you write next, older messages "
                f"{does(chosen(orch))}. The saved conversation keeps them all.")
    from .context_meter import _fixed_floor

    fixed = await asyncio.to_thread(_fixed_floor, orch, "jarvis")
    needed = held + sum(row["tokens"] for rows in fixed.values() for row in rows)
    if needed <= int(policy.hard * now) or needed > int(policy.hard * was):
        return ""
    return (f"{start}your next message here needs about {needed:,}, so it may be refused. Turn on Compress long "
            "context under Settings, Memory, or start again with /new.")


def _tell(text: str) -> None:
    from .turn_notices import record_turn_notice

    record_turn_notice(NOTICE_CODE, text)


def _same(shown: dict, given: dict) -> bool:
    return all(shown.get(key) == given.get(key) for key in ("role", "agent_id")) and shown.get("content") in (
        given.get("content"), _strip_image(given)["content"])


def _is_note(row: dict) -> bool:
    number = re.match(r"\[(\d{1,9}) ", str(row.get("content")))
    return number is not None and row == _note(int(number[1]))


def check(rows: Any, given: list[dict]) -> list[dict]:
    """*rows* when they are messages out of *given*, in their order, with the last one last;
    raises :class:`EngineAnswerRefused` otherwise. The line that counts what is not shown, and a
    summary that *given* already has, may stand between them."""
    if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
        raise EngineAnswerRefused("not a list of messages")
    told = [row for row in rows if not row.get("synthetic_summary")]
    lines = [row for row in given if row.get("synthetic_summary")]
    if not all(_is_note(row) or any(_same(row, one) for one in lines) for row in rows if row.get("synthetic_summary")):
        raise EngineAnswerRefused("a line that is not the hub's")
    source = iter([row for row in given if not row.get("synthetic_summary")])
    if not all(any(_same(row, one) for one in source) for row in told):
        raise EngineAnswerRefused("a message that is not in the conversation, or in another order")
    last = next((row for row in reversed(given) if not row.get("synthetic_summary")), None)
    if last is not None and not (told and _same(told[-1], last)):
        raise EngineAnswerRefused("the latest message is missing")
    return rows


class Guarded:
    """The engine the owner chose, for one request, with the default one behind it.

    It takes the place of the ``ContextCompressor`` the turn works with, so the turn does not
    know which engine it has. *limit* is how long the turn waits for the whole pass before it is
    refused: the engine gets at most half of it, so the default one still has its time."""

    def __init__(self, name: str, default: ContextCompressor, *, limit: float = 2 * ENGINE_SECONDS,
                 **options: Any) -> None:
        self.name = name
        self.default = default
        self.engine: Any = None
        self.seconds = min(ENGINE_SECONDS, limit / 2)
        self.max_tokens = default.max_tokens
        self._used = default._used
        try:
            self.engine = ENGINES[name](**options)
        except Exception as exc:  # noqa: BLE001 — a turn never ends because of its engine
            self._stand_in(exc)

    def _stand_in(self, exc: Exception) -> None:
        self.engine = None
        logger.warning("the context engine %s did not serve this request (%s); the default one does",
                       self.name, type(exc).__name__)
        _tell(f"The context engine “{self.name}” did not work for this message, so the default one was used: older "
              "messages became one summary.")

    async def select(self, window: list[dict], saved: list[dict], budget: int) -> list[dict]:
        if self.engine is None:
            return window
        try:
            # Copies: what an engine writes into a message is seen by `check` and never by the default engine.
            async with asyncio.timeout(self.seconds):
                rows = await asyncio.to_thread(
                    self.engine.select, [dict(row) for row in window], [dict(row) for row in saved], budget)
            return check(list(rows), saved)
        except Exception as exc:  # noqa: BLE001
            self._stand_in(exc)
            return window

    async def compact(self, rows: list[dict], **how: Any) -> dict:
        if self.engine is not None:
            try:
                async with asyncio.timeout(self.seconds):
                    result = await self.engine.compact([dict(row) for row in rows], **how)
                check([*result["kept_first"], *result["kept"]], rows)
                if not isinstance(result["summary"], str) or type(result["tokens"]) is not int:
                    raise EngineAnswerRefused("not the shape of an answer")
                return result
            except Exception as exc:  # noqa: BLE001
                self._stand_in(exc)
        return await self.default.compact(rows, **how)
