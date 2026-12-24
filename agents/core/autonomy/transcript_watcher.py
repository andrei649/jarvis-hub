"""
transcript_watcher.py — H12.25 Meeting transcript → governed tasks.

Turns a meeting transcript / notes into action items and drops each into the
autonomy **approval queue** (never creates anything directly). On approval, a
downstream executor routes the task to Notion / Todoist — so the creation of an
external task is always a human-gated step (`autonomy_level="ask"`), exactly like
the rest of H6 autonomy.

Extraction is **high-precision** (checkbox lines, explicit "action item:/todo:/
next step:" prefixes, and "<Name> will/to <verb>" assignments) to avoid turning
ordinary discussion into tasks. Pure-Python, offline-testable; the enqueue sink
is injected so it works with or without a live queue.
"""

from __future__ import annotations

import logging
import re
from typing import Callable, Optional

logger = logging.getLogger("jarvis.autonomy.transcript")

# Explicit task markers at the start of a line → the remainder is the task.
# The task group starts with `\S` (not `.+`) so it can't overlap the preceding
# `\s*`; that overlap would let the engine split a whitespace run two ways and
# backtrack polynomially (CWE-1333) on untrusted transcript input. The greedy
# `\s*` already consumes all leading whitespace, so this is behavior-identical.
_PREFIX_RE = re.compile(
    r"^\s*(?:[-*]\s*)?(?:\[[ x]?\]\s*)?"                       # optional bullet / checkbox
    r"(?:action item|action|todo|to-do|ai|next step|follow[\s-]?up)\s*[:\-]\s*"
    r"(?P<task>\S.*)$",
    re.IGNORECASE,
)
# Bare checkbox line ("- [ ] do the thing") with no keyword prefix.
_CHECKBOX_RE = re.compile(r"^\s*(?:[-*]\s*)?\[[ x]?\]\s*(?P<task>\S.*)$")
# "<Name> will/to <verb...>" — an assignment we can attribute.
_ASSIGN_RE = re.compile(
    r"^\s*(?:[-*]\s*)?(?:@)?(?P<who>[A-Z][\w.-]{1,30})\s+(?:will|to|should|needs? to)\s+"
    r"(?P<task>\S.*)$",
)

_VALID_TARGETS = ("todoist", "notion")
_MAX_ITEMS = 100   # bound a single transcript


def _clean(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip().rstrip(".")


def extract_action_items(transcript: str) -> list[dict]:
    """Extract `{text, assignee}` action items from a transcript (deduped, ordered)."""
    items: list[dict] = []
    seen: set[str] = set()
    for line in (transcript or "").splitlines():
        assignee = ""
        task = ""
        m = _PREFIX_RE.match(line) or _CHECKBOX_RE.match(line)
        if m:
            task = m.group("task")
            a = _ASSIGN_RE.match(task)          # prefix may still name an owner
            if a:
                assignee, task = a.group("who"), a.group("task")
        else:
            a = _ASSIGN_RE.match(line)
            if a:
                assignee, task = a.group("who"), a.group("task")
        task = _clean(task)
        if not task or len(task) < 3:
            continue
        key = task.lower()
        if key in seen:
            continue
        seen.add(key)
        items.append({"text": task, "assignee": assignee})
        if len(items) >= _MAX_ITEMS:
            break
    return items


# Workshop suggestions never enter the task queue. Keep the wider language
# coverage here so existing automatic ingestion retains its original criteria.
_DECISION = re.compile(
    r"^(?:(?:decision|decizie|hot[ăa]r[âa]re|hot[ăa]r[âa]t|stabilit|concluzie|agreed|resolved)\s*[:–-]|"
    r"(?:we decided|we agreed|am decis|am stabilit|s-a decis|s-a hot[ăa]r[âa]t|s-a stabilit)\b\s*[:–-]?)\s*(\S.*)$",
    re.I,
)
_RO_ACTION = re.compile(r"^(?:ac[țţt]iune|sarcin[ăa]|de f[ăa]cut|pasul urm[ăa]tor)\s*[:–-]\s*(\S.*)$", re.I)
_WS_ASSIGN_EN = re.compile(
    r"^@?([A-ZĂÂÎȘȚŞŢ][\w.-]{1,30}(?: [A-ZĂÂÎȘȚŞŢ][\w.-]{1,30})?)\s+"
    r"(?:will|to|should|needs? to)\s+(\S.*)$"
)
_RO_ASSIGN = re.compile(
    r"^@?([A-ZĂÂÎȘȚŞŢ][\w.-]{1,30}(?: [A-ZĂÂÎȘȚŞŢ][\w.-]{1,30})?)\s+"
    r"(?:va|o s[ăa]|urmeaz[ăa] s[ăa]|trebuie s[ăa]|se ocup[ăa] de)\s+(\S.*)$"
)
_SPEAKER = re.compile(r"^([^\n]{1,64}?):(?:\*{1,2}|_{1,2})?\s+(\S.*)$")
_BRACKET_SPEAKER = re.compile(r"^\[(@?[A-Za-zĂÂÎȘȚŞŢăâîșțşţ][^\[\]:\n]{0,62})\]\s+(\S.*)$")
_SPEAKER_TS = re.compile(r"\s*[\(\[]\d{1,2}:\d{2}(?::\d{2})?(?:[.,]\d+)?[\)\]]\s*$")
_TIMESTAMP = re.compile(r"^\[?\d{1,2}:\d{2}(?::\d{2})?(?:[.,]\d+)?\]?\s+")
_FIRST_PERSON = re.compile(
    r"^(?:I will|I['’]ll|I can take|m[ăa] ocup eu de|preiau eu|o s[ăa]|voi)\s+(\S.*)$", re.I,
)


def _clean_speaker(raw: str) -> str:
    label = raw.strip().strip("*_").strip()
    label = _SPEAKER_TS.sub("", label).strip("*_").strip()
    return label


def _meeting_line(line: str, speaker: str = "") -> tuple[str, str, str] | None:
    line = re.sub(r"^(?:[-•]\s*|\*\s+)", "", line.strip())
    if line.lower().startswith("[x]"):
        return None
    if decision := _DECISION.match(line):
        return "decision", decision[1], ""
    marker = _PREFIX_RE.match(line) or _CHECKBOX_RE.match(line) or _RO_ACTION.match(line)
    task = marker[1] if marker else line
    if assignment := _WS_ASSIGN_EN.match(task) or _RO_ASSIGN.match(task):
        return "action", assignment[2], assignment[1]
    if speaker and (promise := _FIRST_PERSON.match(task)):
        return "action", promise[1], speaker
    if marker:
        return "action", task, ""
    if not speaker and (label := _SPEAKER.match(line) or _BRACKET_SPEAKER.match(line)):
        cleaned = _clean_speaker(label[1])
        if cleaned:
            return _meeting_line(label[2], cleaned)
    return None


def preview_meeting(transcript: str) -> dict:
    """Suggest explicit decisions and assignments with verbatim review evidence."""
    from ..security.quarantine import detect_injection_normalized

    items = []
    seen = set()
    truncated = False
    for number, quote in enumerate(transcript.splitlines(), 1):
        parsed = _meeting_line(_TIMESTAMP.sub("", quote.strip()))
        if not parsed:
            continue
        kind, text, assignee = parsed
        key = (kind, assignee.casefold(), text.casefold().strip())
        if key in seen:
            continue
        if len(items) == _MAX_ITEMS:
            truncated = True
            break
        seen.add(key)
        items.append({"kind": kind, "text": text.strip(), "assignee": assignee, "line": number, "quote": quote})
    return {"ok": True, "items": items, "truncated": truncated,
            "suspicious": bool(detect_injection_normalized(transcript))}


class TranscriptWatcher:
    """Extracts action items and enqueues them as governed (ask-tier) tasks."""

    def __init__(self, enqueue: Optional[Callable] = None, agent: str = "scribe",
                 target: str = "todoist") -> None:
        # enqueue(agent, kind, title, payload=, risk_tier=, autonomy_level=, origin=) -> id
        self._enqueue = enqueue
        self.agent = agent
        self.target = target if target in _VALID_TARGETS else "todoist"

    def ingest(self, transcript: str, source: str = "", target: Optional[str] = None) -> dict:
        """Extract action items → approval queue. Returns extracted + enqueued ids.

        With no enqueue sink this is a **preview** (extraction only, nothing queued).
        """
        tgt = target if target in _VALID_TARGETS else self.target
        items = extract_action_items(transcript)
        # Transcripts are untrusted input. The tasks are already hard-gated to
        # ask-tier (nothing auto-executes), but flag any prompt-injection patterns
        # so the owner SEES the taint on the approval card — an informed human gate.
        from ..kernel.budget import one_request
        from .irreversible import card_title
        from .queue import intake_refusal

        injection_flags: list = []
        try:
            from ..security.quarantine import detect_injection
            injection_flags = detect_injection(transcript)
        except Exception:
            injection_flags = []
        enqueued = []
        # The whole transcript is one request of one person to the loop breaker.
        with one_request():
            for item in items:
                title = item["text"][:120]
                payload = {
                    "system": tgt,
                    "text": item["text"],
                    "assignee": item["assignee"],
                    "source": source,
                    "action": "create_task",
                    "injection_flags": injection_flags,
                    "untrusted_source": True,
                }
                if self._enqueue is None:
                    enqueued.append({"title": title, "queued": False, **item})
                    continue
                try:
                    task_id = self._enqueue(
                        self.agent, "create_task",
                        card_title(f"Task from {source or 'transcript'}: {title}"),
                        payload=payload, risk_tier=3, autonomy_level="ask", origin="generated")
                    enqueued.append({"title": title, "task_id": task_id, "queued": True, **item})
                except Exception as exc:
                    logger.warning("transcript task enqueue failed", exc_info=True)
                    enqueued.append({"title": title, "queued": False, **intake_refusal(exc), **item})
        return {"source": source, "target": tgt, "count": len(items),
                "injection_flags": injection_flags, "suspicious": bool(injection_flags),
                "items": enqueued,
                **({} if self._enqueue is None else {
                    "enqueued": sum(row["queued"] for row in enqueued)})}
