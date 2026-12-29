"""review_policy.py — H443: what a post-turn review inherits from the turn it reviews,
what it replays, and what it tells the owner afterwards.

**Inheritance.** The review runs after the turn, in a task of its own, so the turn's
context is gone by the time it writes. :class:`ReviewScope` is that context, taken while
the turn still holds it: who spoke (the principal), on which surface, whether the turn
or its conversation read untrusted content, and whether the turn's own posture was
offered the ``memory`` and ``skill_propose`` tools (asked of the tool-profile resolver
itself, so a toolset the owner disabled, or a posture the tool is withheld from, is
withheld from the review too). H675: the resolver is asked once per agent that answered
the turn, with that agent's own ``tools:`` list, and a tool counts as offered only when
every one of them was offered it, so a leg absent from any parent is absent from the
review. A ``/refine`` is asked the same of the agents whose answers it reads
(``background_review.snapshot_agents``). The other half of the intersection is the owner's:
``learning.review_tools`` names the tools the review may use (:func:`review_grant`). It can
only admit what the turn had: a tool named there and absent from the turn stays refused,
and a tool taken out of it gives that leg nothing, not even a proposal. The review can do
nothing the turn could not:

==========================================  =========================================
the turn                                    the review's memory writes
==========================================  =========================================
not the owner's (a guest, a non-admin       the review does not run
token, a job, a webhook, a workflow, an
internal channel)
the owner's, at the operator surface,       written, or held for approval when
clean, ``memory`` offered                   ``memory.write_approval`` is on or the
                                            approval dial is ``ask``
the owner's, but it read untrusted content  never written: held for the owner's
(an inbound channel, web text, a flagged    approval, marked as such
recall, an attached file), or its
conversation is not clean (an earlier turn
did, a guest wrote in it, it was not
watched from its start), or its posture is
not offered ``memory``; and a local turn
with no principal bound (the terminal)
the owner's, but ``learning.review_tools``  nothing is kept or proposed; with no tool
does not name ``memory``                    named at all the review does not run
approval dial ``off``                       the per-turn review does not run; a
                                            ``/refine`` holds its writes
==========================================  =========================================

**Replay.** Hermes replays the whole conversation on the main chat model and a compact
digest on a cheaper one. The review here is one strict-local call on the auxiliary rail's
``review`` task: with no ``NERVA_AUX_REVIEW_MODEL`` override it runs on the active local
chat model and reads the conversation whole, newest turns first, as far as one call
carries (:func:`replay_budget`: what the local backend says its window for that model is,
less the answer and the prompt; a backend that reports no window gets
:data:`UNKNOWN_WINDOW_CHARS`). Pointed at
a different model it reads the last :data:`DIGEST_TAIL_TURNS` turns verbatim under a
digest of the older ones (Hermes's ``USER: …`` / ``ASSISTANT[tools: …]: …`` lines, cut
short), in two thirds and one third of the same budget. The digest is cut from the stored
turns by code — no model writes it — so it holds nothing the turns did not.

**Notifications.** ``display.memory_notifications`` (``off`` | ``on`` | ``verbose``)
decides only the line the owner reads beside a later reply; the writes are decided by the
table above. ``on`` names what happened without content; ``verbose`` adds a short preview
of each fact and what was not kept, and why. H403: the lines still waiting for that reply
are kept on disk (:class:`ReviewNoticeStore`), so a restart does not lose them.
"""

from __future__ import annotations

import logging
import re
import secrets
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from ..persistence import JsonStore, atomic_write_json

logger = logging.getLogger("jarvis.learning.review")

NOTIFY_SETTING = "display.memory_notifications"
#: Hermes's ``display.platforms.<platform>.memory_notifications``: one mode per platform
#: (``telegram``, ``web`` …) that overrides the global one there.
PLATFORM_NOTIFY_SETTING = "display.platform_memory_notifications"
NOTIFY_HELD = "held"
NOTIFY_MODES: tuple[str, ...] = ("off", "on", "verbose")
NOTIFY_DEFAULT = "on"
#: What a review reads of the conversation on a backend that does not report its context
#: window, and the least it is given on a small one. A reported window decides otherwise.
FULL_REPLAY_CHARS = 24_000
UNKNOWN_WINDOW_CHARS = FULL_REPLAY_CHARS
MIN_REPLAY_CHARS = 2_000
#: A hard ceiling on one replay whatever a window says (a corrupt report is not a reason
#: to read a megabyte); far above what a conversation of 100 turns holds.
MAX_REPLAY_CHARS = 400_000
#: A token is taken as three characters, and the prompt's fixed part as this many tokens.
CHARS_PER_TOKEN = 3
PROMPT_OVERHEAD_TOKENS = 900
#: The digest replay: the newest turns verbatim, the older ones as short digest lines.
DIGEST_TAIL_TURNS = 24
DIGEST_TAIL_CHARS = 8_000
DIGEST_OLDER_CHARS = 4_000
REPLAY_TURN_CHARS = 2_000
DIGEST_USER_CHARS = 300
DIGEST_ASSISTANT_CHARS = 200
DIGEST_HEADER = ("[Earlier conversation digest: older turns cut short to bound the review's cost on its "
                 "own model. Recent turns follow verbatim below.]")
PREVIEW_CHARS = 80
#: The legs a review has, each one a tool the reviewed turn's posture must have been offered.
LEG_TOOLS: dict[str, str] = {"memory": "memory", "skills": "skill_propose"}
#: H675: the tools the owner lets the review use. It narrows what the turn was offered and
#: never adds to it.
REVIEW_TOOLS_SETTING = "learning.review_tools"
MAX_REVIEW_TOOLS = 32


def _tool_names(value: Any) -> list[str] | None:
    """The names in a ``learning.review_tools`` value, spaces off and each once; None when
    it is not a list of names."""
    if not isinstance(value, list) or len(value) > MAX_REVIEW_TOOLS or not all(
            isinstance(name, str) and name.strip() for name in value):
        return None
    return list(dict.fromkeys(name.strip() for name in value))


def review_tools_problem(value: Any) -> str | None:
    """Why a write of ``learning.review_tools`` is refused, or None."""
    names = _tool_names(value)
    known = ", ".join(LEG_TOOLS.values())
    if names is None:
        return f"expected a list of tool names; the review can use {known}"
    other = [name for name in names if name not in LEG_TOOLS.values()]
    if other:
        return f"the review has no use for {', '.join(name[:64] for name in other)}; it can use {known}"
    return None


def review_grant(get_setting: Callable[[str, Any], Any]) -> tuple[frozenset[str], tuple[str, ...]]:
    """``(the review's tools the owner grants, the other names in the list)``. A value that
    is not a list of names grants nothing. A name that is not one of :data:`LEG_TOOLS`
    (a row restored from a backup or edited by hand) grants nothing either."""
    names = _tool_names(get_setting(REVIEW_TOOLS_SETTING, list(LEG_TOOLS.values()))) or []
    return (frozenset(name for name in names if name in LEG_TOOLS.values()),
            tuple(name for name in names if name not in LEG_TOOLS.values()))


@dataclass(frozen=True)
class ReviewScope:
    """What the review inherits from the turn (see the module docstring)."""

    session_id: str
    #: The turn's principal is the owner (an admin credential, a paired owner sender).
    owner: bool = False
    #: No principal was bound and the turn came in on an operator channel (the local
    #: voice loop, the terminal): the hub's own machine, nobody it can name.
    local_unbound: bool = False
    #: The turn read untrusted content, or its conversation is not on the clean list
    #: (an earlier turn did, or it was not watched from its first turn).
    tainted: bool = True
    #: The turn's posture was offered the ``memory`` tool / the ``skill_propose`` tool,
    #: and so was every agent that answered it (its own ``tools:`` list, H675).
    memory_offered: bool = False
    skills_offered: bool = False
    #: H675: the tools ``learning.review_tools`` lets the review use.
    granted: frozenset[str] = frozenset(LEG_TOOLS.values())
    #: H675: ``(tool, why)`` for each tool this review may not use.
    refused: tuple[tuple[str, str], ...] = ()
    #: The approval dial as the turn ran (``auto`` | ``ask`` | ``off``).
    mode: str = "ask"
    channel: str = ""

    @property
    def admitted(self) -> bool:
        """Whether this turn is reviewed at all."""
        return self.owner or self.local_unbound

    def refusal(self, leg: str) -> str:
        """Why this review may not use *leg*'s tool, and what it may use; "" when it may."""
        why = dict(self.refused).get(LEG_TOOLS[leg])
        if why is None:
            return ""
        blocked = {tool for tool, _why in self.refused}
        may = [tool for tool in LEG_TOOLS.values() if tool not in blocked]
        return f"{why}; this review may use {', '.join(may) or 'no other tool'}"

    def describe(self) -> dict:
        return {"owner": self.owner, "local_unbound": self.local_unbound, "tainted": self.tainted,
                "memory_offered": self.memory_offered, "skills_offered": self.skills_offered,
                "refused": dict(self.refused), "mode": self.mode, "channel": self.channel}


def memory_disposition(scope: ReviewScope | None, *, write_approval: bool) -> tuple[str, str]:
    """``(what, why)`` for the memory leg: ``write`` it, ``stage`` it for the owner, or
    ``drop`` it. *scope* None is a reviewer driven directly with no turn (a unit under
    test): only the gate decides. Every unknown resolves to the stricter side."""
    if scope is None:
        return ("stage", "write_approval") if write_approval else ("write", "")
    if not scope.admitted:
        return "drop", "not_owner"
    if LEG_TOOLS["memory"] not in scope.granted:
        return "drop", "review_tools"
    if scope.tainted:
        return "stage", "untrusted_content"
    if not scope.owner:
        return "stage", "no_principal"
    if not scope.memory_offered:
        return "stage", "memory_tool_withheld"
    if scope.mode != "auto":
        return "stage", f"approval_mode_{scope.mode}"
    if write_approval:
        return "stage", "write_approval"
    return "write", ""


STAGE_REASONS: dict[str, str] = {
    "write_approval": "memory write approval is on",
    "untrusted_content": "the conversation read untrusted content, or was not watched from its start",
    "before_compression": "it was read from older messages before they were compressed",
    "captured_text": "the text was captured, not written by you to Nerva",
    "imported_memory": "it was imported from another assistant's memory file",
    "no_principal": "the turn had no owner signed in",
    "memory_tool_withheld": "the turn was not offered the memory tool",
    "approval_mode_ask": "the approval dial is on ask",
    "approval_mode_off": "the approval dial is off",
}


# ── replay ───────────────────────────────────────────────────────────────────

def replay_mode(router: Any) -> str:
    """``full`` when the review runs on the active local chat model, ``digest`` when the
    auxiliary rail's ``review`` task is pointed at another one. Decided from the rail's
    own resolution; a rail that cannot resolve reads ``digest`` (the smaller replay)."""
    try:
        from ..llm.auxiliary_text import resolve_auxiliary_model, task_backend, task_provider

        active = getattr(router, "active_model", None)
        if not isinstance(active, str) or not active.strip():
            return "digest"
        # H261: the same name on another server is another copy of the model.
        if task_provider("review") and task_backend(router, "review") is not router.local_backend:
            return "digest"
        return "full" if resolve_auxiliary_model("review", active) == active else "digest"
    except Exception:
        logger.debug("review replay: the review model could not be resolved; digest replay", exc_info=True)
        return "digest"


def replay_budget(router: Any, max_tokens: int) -> int:
    """How many characters of conversation one review call may carry: the window the
    local backend reports for the review's model (read, never probed), less the answer's
    *max_tokens* and the prompt's fixed part; :data:`UNKNOWN_WINDOW_CHARS` when it reports
    none or cannot be asked. Between :data:`MIN_REPLAY_CHARS` and :data:`MAX_REPLAY_CHARS`."""
    try:
        from ..llm.auxiliary_text import resolve_auxiliary_model, task_backend
        from ..llm.effective_window import resolve_effective_window

        model = resolve_auxiliary_model("review", getattr(router, "active_model", None))
        window = resolve_effective_window(task_backend(router, "review"), model)
        tokens = window.tokens if window.valid else None
    except Exception:
        tokens = None
    if type(tokens) is not int or tokens <= 0:
        return UNKNOWN_WINDOW_CHARS
    answer = max_tokens if type(max_tokens) is int and max_tokens > 0 else 512
    room = (tokens - answer - PROMPT_OVERHEAD_TOKENS) * CHARS_PER_TOKEN
    return max(MIN_REPLAY_CHARS, min(MAX_REPLAY_CHARS, room))


def _conversation_turns(turns: Any) -> list[dict]:
    """The stored turns that are conversation: commands and their replies left out."""
    from ..commands import CommandRegistry

    kept: list[dict] = []
    for turn in turns or []:
        if not isinstance(turn, dict):
            continue
        content = turn.get("content")
        if content is None or not str(content).strip():
            continue
        if turn.get("agent_id") == "commands" or (
                turn.get("role") == "user" and CommandRegistry.parse(str(content).strip()) is not None):
            continue
        kept.append(turn)
    return kept


def _verbatim(turns: list[dict], limit: int) -> tuple[list[str], int]:
    """The newest of *turns* as ``role: content`` lines within *limit* characters, oldest
    first, and how many turns were taken (contiguous from the end)."""
    lines: list[str] = []
    used = 0
    for turn in reversed(turns):
        line = f"{turn.get('role') or '?'}: {str(turn.get('content'))[:REPLAY_TURN_CHARS]}"
        sep = 1 if lines else 0
        if used + sep + len(line) > limit:
            break
        lines.append(line)
        used += sep + len(line)
    return list(reversed(lines)), len(lines)


def _digest_line(turn: dict) -> str:
    text = " ".join(str(turn.get("content") or "").split())
    if turn.get("role") == "user":
        return f"USER: {text[:DIGEST_USER_CHARS]}"
    tools = [str(name) for name in (turn.get("tools") or []) if isinstance(name, str)][:8]
    label = f"ASSISTANT[tools: {', '.join(tools)}]" if tools else "ASSISTANT"
    return f"{label}: {text[:DIGEST_ASSISTANT_CHARS]}"


def build_replay(turns: Any, mode: str, budget: int = FULL_REPLAY_CHARS) -> dict:
    """The conversation as the review reads it, within *budget* characters: ``{"text",
    "mode", "verbatim", "digested", "omitted", "window"}`` (``window``: the stored turns
    the text was cut from). ``full`` keeps the newest turns whole. ``digest`` keeps the
    newest :data:`DIGEST_TAIL_TURNS` verbatim (two thirds of the budget, at most
    :data:`DIGEST_TAIL_CHARS`) under one-line digests of the older turns, the newest of
    those first to go in (the rest, at most :data:`DIGEST_OLDER_CHARS`). Anything else
    reads as digest."""
    kept = _conversation_turns(turns)
    budget = max(0, min(MAX_REPLAY_CHARS, budget if type(budget) is int else UNKNOWN_WINDOW_CHARS))
    if mode == "full":
        lines, taken = _verbatim(kept, budget)
        return {"text": "\n".join(lines), "mode": "full", "verbatim": taken, "digested": 0,
                "omitted": len(kept) - taken, "window": kept[len(kept) - taken:]}
    tail_chars = min(DIGEST_TAIL_CHARS, budget * 2 // 3)
    older_chars = min(DIGEST_OLDER_CHARS, budget - tail_chars) - len(DIGEST_HEADER) - 1
    lines, taken = _verbatim(kept[-DIGEST_TAIL_TURNS:], tail_chars)
    older = kept[:len(kept) - taken]
    digest: list[str] = []
    used = 0
    for turn in reversed(older):
        line = _digest_line(turn)
        if used + 1 + len(line) > older_chars:
            break
        digest.append(line)
        used += 1 + len(line)
    digest.reverse()
    parts = ([DIGEST_HEADER, *digest] if digest else []) + lines
    return {"text": "\n".join(parts), "mode": "digest", "verbatim": taken, "digested": len(digest),
            "omitted": len(older) - len(digest),
            "window": older[len(older) - len(digest):] + kept[len(kept) - taken:]}


# ── notifications ────────────────────────────────────────────────────────────

def notification_choice(get_setting: Callable[[str, Any], Any] | None, platform: str | None = None,
                        said: tuple[str, str] | None = None) -> tuple[str, str]:
    """How a review's line is shown on *platform*, and who says so. *said* is the verbosity the owner
    set for the place of the reply and which place that is (H114): a chat's or a topic's comes before
    the platform's own entry of ``display.platform_memory_notifications``, a channel's after it, and
    ``normal`` leaves it to these settings. ``held``: not shown there, and kept for a place that
    shows it. A value that is not one of the three modes, or a read that fails, is ``on``: the line
    that carries no content."""
    verbosity, place = said or ("", "")
    level = {"quiet": NOTIFY_HELD, "detailed": "verbose"}.get(verbosity)
    if level and place in ("topic", "chat"):
        return level, place
    source = "global"
    try:
        raw = get_setting(NOTIFY_SETTING, NOTIFY_DEFAULT) if callable(get_setting) else NOTIFY_DEFAULT
        per = get_setting(PLATFORM_NOTIFY_SETTING, {}) if callable(get_setting) and platform else {}
        if isinstance(per, dict) and str(platform or "") in per:
            raw, source = per[str(platform)], "platform"
        elif level:
            return level, place
    except Exception:
        return NOTIFY_DEFAULT, source
    if raw is False:                      # a YAML 1.1 bare ``off``
        return "off", source
    return raw if isinstance(raw, str) and raw in NOTIFY_MODES else NOTIFY_DEFAULT, source


def notification_mode(get_setting: Callable[[str, Any], Any] | None, platform: str | None = None,
                      said: tuple[str, str] | None = None) -> str:
    """The mode of :func:`notification_choice`."""
    return notification_choice(get_setting, platform, said)[0]


def _preview(text: Any) -> str:
    flat = " ".join(str(text or "").split())
    return flat if len(flat) <= PREVIEW_CHARS else flat[:PREVIEW_CHARS - 1].rstrip() + "…"


def notification_lines(result: Any, mode: str, label: str = "Background review") -> str:
    """The one line a review leaves for the owner, or "" (nothing happened, the mode is
    ``off``, or the pass did not run). ``on`` joins the pass's actions, which name rings,
    counts and skills and never a fact. ``verbose`` adds each written or proposed fact's
    preview and what was found and not kept."""
    if mode not in ("on", "verbose") or not isinstance(result, dict) or not result.get("ran"):
        return ""
    actions = [str(a).strip() for a in result.get("actions") or [] if str(a or "").strip()]
    if mode == "verbose":
        details = result.get("details") if isinstance(result.get("details"), dict) else {}
        extra: list[str] = []
        for kind, mark in (("written", "➕"), ("proposed", "⏳")):
            for row in details.get(kind) or []:
                if isinstance(row, dict) and row.get("text"):
                    extra.append(f"{mark} {row.get('label') or row.get('target')}: “{_preview(row['text'])}”")
        for row in details.get("skipped") or []:
            if isinstance(row, dict) and row.get("count"):
                extra.append(f"{row['count']} not kept ({row.get('why') or 'refused'})")
        actions += extra
    return f"{label}: {'; '.join(actions)}" if actions else ""


class ReviewNotice(str):
    """A review's line as it waits for a reply that can show it: the text is the ``on``
    line (what happened, no content), :attr:`verbose` the same with the previews. Which
    one is shown, if any, is decided where it is shown. :attr:`counts_only`: the pass
    reviewed a turn nobody signed in to (the local voice loop, the terminal), so its
    previews are never shown. :attr:`explain`: the one line that says why this
    conversation's memory waits for approval (once per conversation). :attr:`id` names this
    notice and no later one of the same conversation; :attr:`finished_at` is when the review
    ended (epoch seconds, 0 when an older build saved it)."""

    verbose: str
    counts_only: bool = False
    explain: str = ""
    id: str
    finished_at: float

    def __new__(cls, on: str, verbose: str = ""):
        instance = super().__new__(cls, on)
        instance.verbose = verbose or on
        instance.id, instance.finished_at = secrets.token_hex(8), time.time()
        return instance


def unclean_explanation(channel: str | None) -> str:
    """H443 — why a conversation's memory waits for approval, and what to do about it."""
    from ..action_origin import OPERATOR_TURN_CHANNELS

    if str(channel or "").strip().lower() in OPERATOR_TURN_CHANNELS:
        return ("Memory from this conversation waits for your approval: it read untrusted content, or "
                "it began before the review could watch it. A new conversation (/new) is one the "
                "review can learn from on its own; /memory pending lists what waits.")
    where = str(channel or "this channel")
    return (f"Memory from {where} conversations always waits for your approval (a channel message is "
            "outside input); /memory pending lists what waits, and the HUD's Long-Term Memory "
            "panel shows it in full.")


def review_notice(result: Any, label: str = "Background review") -> ReviewNotice | None:
    """The notice a pass leaves, or None for a pass that did not run, did nothing and
    skipped nothing. A pass that only found facts it did not keep has no ``on`` line (the
    text is empty: nothing happened) and a ``verbose`` one that says what and why."""
    line = notification_lines(result, "on", label)
    verbose = notification_lines(result, "verbose", label)
    if not line and not verbose:
        return None
    notice = ReviewNotice(line, verbose)
    notice.verbose = verbose
    return notice


# ── H403: the notices still waiting for the owner, kept across a restart ─────────────

#: How every line a review leaves begins (:func:`review_notice`'s default label), and the
#: line that says why a conversation's memory waits (:func:`unclean_explanation`). A stored
#: line that does not begin so is not one this module wrote, and is not shown.
NOTICE_PREFIX = "Background review: "
EXPLAIN_PREFIX = "Memory from "
#: The most waiting notices the file holds (the orchestrator passes its own bound), and
#: the longest line or conversation id read back: anything longer was not written here
#: (a longer line is cut to the bound before it is saved, :func:`_bounded_line`).
MAX_SAVED_NOTICES = 64
MAX_SAVED_LINE_CHARS = 4_000
MAX_SAVED_SESSION_CHARS = 256
NOTICE_FILE_VERSION = 1


def _saved_line(value: Any, prefix: str) -> str | None:
    """A stored line as it may be shown: "" or bounded text that begins with *prefix*;
    None for anything else."""
    if value == "":
        return ""
    if isinstance(value, str) and value.startswith(prefix) and len(value) <= MAX_SAVED_LINE_CHARS:
        return value
    return None


def _bounded_line(text: str) -> str:
    """*text* as the file keeps it: whole up to :data:`MAX_SAVED_LINE_CHARS`, past that
    cut to the bound and ended with an ellipsis, as a preview is. A verbose line can pass
    the bound (``learning.review_max_facts`` allows 20 facts per ring, each previewed).
    Cut from its end, a line keeps the prefix it began with, so :func:`_saved_line` reads
    back every line saved here and a restart drops no summary for its length."""
    return text if len(text) <= MAX_SAVED_LINE_CHARS else text[:MAX_SAVED_LINE_CHARS - 1] + "…"


def _notice_record(session_id: Any, notice: Any) -> dict:
    """One waiting notice as the file keeps it, each line within the bound it is read
    back with (:func:`_bounded_line`). A counts-only notice keeps its counts line twice:
    its previews never reach the disk."""
    on = _bounded_line(str(notice))
    counts_only = getattr(notice, "counts_only", False) is True
    return {"session": str(session_id), "on": on,
            "verbose": on if counts_only else _bounded_line(str(getattr(notice, "verbose", on) or "")),
            "counts_only": counts_only, "explain": _bounded_line(str(getattr(notice, "explain", "") or "")),
            "id": getattr(notice, "id", ""), "finished_at": getattr(notice, "finished_at", 0)}


def _saved_notice(record: Any) -> tuple[str, ReviewNotice] | None:
    """A stored record as the notice it was, or None. Fails closed: a record this module
    would not have written is dropped, and one that does not say it may show previews
    (``counts_only`` exactly ``false``) shows counts only."""
    if not isinstance(record, dict):
        return None
    session_id = record.get("session")
    if (not isinstance(session_id, str) or not session_id or len(session_id) > MAX_SAVED_SESSION_CHARS
            or not session_id.isprintable()):
        return None
    on = _saved_line(record.get("on"), NOTICE_PREFIX)
    verbose = _saved_line(record.get("verbose", ""), NOTICE_PREFIX)
    if on is None or verbose is None:
        return None
    counts_only = record.get("counts_only") is not False
    if counts_only:
        verbose = on
    if not on and not verbose:
        return None
    notice = ReviewNotice(on, verbose)
    if isinstance(record.get("id"), str) and re.fullmatch(r"[0-9a-f]{16}", record["id"]):
        notice.id = record["id"]
    when = record.get("finished_at")
    notice.finished_at = float(when) if type(when) in (int, float) and 0 <= when < 1e11 else 0.0
    notice.counts_only = counts_only
    notice.explain = _saved_line(record.get("explain", ""), EXPLAIN_PREFIX) or ""
    return session_id, notice


class ReviewNoticeStore(JsonStore):
    """H403 — the review notices still waiting for the owner's next reply, on disk
    (``<data>/learning/review_notices.json``, oldest first), so a restart neither loses
    one not yet shown nor shows one again. :attr:`notices` is what the file held when it
    was opened; the orchestrator's dict is the live copy from then on. A change is
    numbered where it is made (:meth:`snapshot`, on the event loop) and written off it
    (:meth:`write`): writes may finish out of order, and an older one never replaces a
    newer one. A damaged or unreadable file reads as no notices (:class:`JsonStore`)."""

    def __init__(self, path: Any, *, limit: int = MAX_SAVED_NOTICES) -> None:
        self._limit = max(0, int(limit))
        self._taken = 0          # the newest snapshot numbered
        self._written = 0        # the newest snapshot on disk
        self.notices: dict[str, ReviewNotice] = {}
        super().__init__(path)

    def _deserialize(self, raw: Any) -> None:
        records = raw.get("notices") if isinstance(raw, dict) else None
        notices: dict[str, ReviewNotice] = {}
        for record in records if isinstance(records, list) else []:
            saved = _saved_notice(record)
            if saved is not None:
                session_id, notice = saved
                notices.pop(session_id, None)        # the later record is the newer
                notices[session_id] = notice
        while len(notices) > self._limit:
            del notices[next(iter(notices))]
        self.notices = notices

    def snapshot(self, notices: dict) -> tuple[int, dict]:
        """What :meth:`write` puts on disk for *notices* as they are now, numbered."""
        self._taken += 1
        return self._taken, {"version": NOTICE_FILE_VERSION,
                             "notices": [_notice_record(sid, notice) for sid, notice in notices.items()]}

    def write(self, number: int, data: dict) -> bool:
        """Put snapshot *number* on disk unless a newer one is there already. Blocking;
        whether it was written. Raises when the disk refuses it."""
        if self.path is None:
            return False
        with self._lock:
            if number <= self._written:
                return False
            atomic_write_json(self.path, data)
            self._written = number
            return True


__all__ = [
    "DIGEST_HEADER", "DIGEST_TAIL_TURNS", "FULL_REPLAY_CHARS", "LEG_TOOLS", "MAX_REPLAY_CHARS", "NOTIFY_DEFAULT", "NOTIFY_MODES",
    "REVIEW_TOOLS_SETTING", "review_grant", "review_tools_problem",
    "NOTIFY_SETTING", "PLATFORM_NOTIFY_SETTING", "STAGE_REASONS", "UNKNOWN_WINDOW_CHARS", "ReviewNotice",
    "ReviewNoticeStore", "ReviewScope", "build_replay", "unclean_explanation",
    "memory_disposition", "replay_budget", "review_notice",
    "notification_choice", "notification_lines", "notification_mode", "replay_mode",
]
