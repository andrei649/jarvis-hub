"""trace_history.py — what each finished turn did and cost, kept for fourteen days (H282).

The Trace Explorer (``tracer.py``) holds 500 turns in memory and forgets them at a restart, so it
cannot say why last Tuesday's overnight run cost what it did. This keeps one line for each turn that
leaves a trace, in ``trace_history/<UTC day>.jsonl``.

A line holds names and numbers from a fixed list (:func:`row_of`): agents, models, times, tokens
and what the cost ledger took for each call. No question, no answer, no error text, no keyword the
router found, no conversation id. A name that does not look like one is replaced.

``models`` has one entry for each row the turn wrote into the cost ledger (``cost_tracker``), under
the ledger's own day, route and model, so the lines of a day add up to what the ledger holds for
its turns. Work outside a turn (titles, reviews) is in the ledger only.
"""

from __future__ import annotations

import contextlib
import json
import logging
import re
import threading
import time
from collections.abc import Iterable, Iterator, Mapping
from datetime import UTC, date, datetime, timedelta
from functools import lru_cache
from pathlib import Path
from typing import Any

logger = logging.getLogger("jarvis.trace_history")

FOLDER = "trace_history"
KEEP_DAYS = 14
#: A day's file stops growing here (some 10,000 turns); what is left out is counted.
MAX_DAY_BYTES = 8 * 1024 * 1024
#: Names, lookups and calls kept of one turn.
MAX_NAMES = 32
MAX_CALLS = 64
UNNAMED = "(unnamed)"

_NAME = re.compile(r"[A-Za-z0-9_.:/@+-]{1,160}")
_STEPS = ("classify", "route", "plugin", "synthesize")


@lru_cache(maxsize=2048)
def plain(text: str) -> str:
    """*text* when it is a name, else :data:`UNNAMED`. A model that is a file on this computer is
    named by its file: the folders in front of it often hold the owner's name."""
    from agents.core.security.log_redaction import scrub_credentials
    from agents.core.security.scanner import PIIScanner

    text = text.strip()
    if not text:
        return ""
    if text[0] in "/~\\" or "\\" in text or re.match(r"[A-Za-z]:[\\/]", text) or "/home/" in text or "/Users/" in text:
        text = re.split(r"[\\/]", text.rstrip("\\/"))[-1]
    if _NAME.fullmatch(text) and scrub_credentials(text) == text and PIIScanner().redact(text) == text:
        return text
    return UNNAMED


def _count(value: Any) -> int:
    return max(0, int(value)) if isinstance(value, (int, float)) and not isinstance(value, bool) else 0


def _no_number(word: str) -> Any:
    raise ValueError(f"{word} in a kept trace")


def _names(values: Iterable[Any]) -> list[str]:
    return [plain(str(value)) for value in list(dict.fromkeys(values))[:MAX_NAMES]]


def _call(found: Mapping[str, Any], latencies: Mapping[str, float]) -> dict[str, Any]:
    """One row of the cost ledger, as the turn wrote it."""
    counted = found.get("provider_usage")
    agent = str(found.get("agent") or "")
    return {
        "agent": plain(agent), "provider": plain(str(found.get("provider") or "")),
        "model": plain(str(found.get("model") or "")), "route": plain(str(found.get("route") or "")),
        "place": plain(str(found.get("locality") or "unknown")),
        "tokens_in": _count(found.get("input_tokens")), "tokens_out": _count(found.get("output_tokens")),
        "counted_by": "provider" if counted is True else "estimate",
        "cost_usd": round(float(found.get("cost_usd") or 0.0), 6), "priced": found.get("priced") is True,
        # The ledger's day; "" for a call that it did not take.
        "ledger_day": str(found.get("day") or ""),
        "ms": _count(1000 * latencies.get(agent, 0.0)),
    }


def row_of(trace: Mapping[str, Any], calls: Iterable[Mapping[str, Any]], *, ended: float, channel: str, agents: Iterable[str],
           lookups: Iterable[str], failed: bool, held: bool, latencies: Mapping[str, float] | None = None) -> dict[str, Any]:
    """The line of one turn. *calls* are the rows its bill wrote (``Orchestrator._write_call_rows``);
    *held* says that a strictly local agent, or something only this computer may read, took part."""
    timings = trace.get("timings") or {}
    kept = [_call(found, latencies or {}) for found in list(calls)[:MAX_CALLS]]
    return {
        "id": str(trace["id"]), "ended": round(float(ended), 3), "ms": _count(timings.get("total_ms")),
        "steps": {name: _count(timings.get(name)) for name in _STEPS},
        # "telegram:12345" names a chat; the part before it does not.
        "channel": plain(str(channel or "unknown").partition(":")[0]),
        "chosen_by": plain(str(trace.get("intent") or "")),
        "agents": _names(agents), "lookups": _names(lookups), "ok": not failed, "held": held,
        "tokens_in": sum(call["tokens_in"] for call in kept), "tokens_out": sum(call["tokens_out"] for call in kept),
        "cost_usd": round(sum(call["cost_usd"] for call in kept), 6),
        "unpriced_calls": sum(not call["priced"] for call in kept), "models": kept,
    }


class TraceHistory:
    """The files of one process's data folder. Every method reads or writes a disk."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._pruned = ""
        self._error: str | None = None
        self._left_out = 0
        self._forgot = 0.0

    @staticmethod
    def folder() -> Path:
        from agents.core.paths import data_path

        return Path(data_path(FOLDER))

    def add(self, row: Mapping[str, Any]) -> bool:
        """Append one line. A disk that refuses is said in :meth:`health`; the turn goes on. False
        only for a turn from before a forget: nothing of it may be kept or sent."""
        day = datetime.fromtimestamp(row["ended"], UTC).date().isoformat()
        line = json.dumps(row, separators=(",", ":"), ensure_ascii=True).encode() + b"\n"
        with self._lock:
            if row["ended"] <= self._forgot:            # it waited here while the owner erased everything
                return False
            try:
                folder = self.folder()
                folder.mkdir(parents=True, exist_ok=True)
                mark = f"{folder}|{day}"
                if self._pruned != mark:
                    self._prune(folder, day)
                    self._pruned = mark
                with open(folder / f"{day}.jsonl", "ab+") as handle:
                    size = handle.seek(0, 2)
                    if size + len(line) > MAX_DAY_BYTES:
                        self._left_out += 1
                        return True
                    if size:
                        handle.seek(size - 1)
                        if handle.read(1) != b"\n":     # a line cut short by a crash spoils itself only
                            line = b"\n" + line
                    handle.write(line)
                self._error = None
            except OSError as exc:
                if self._error is None:
                    logger.warning("a turn's trace could not be kept (%s)", type(exc).__name__)
                self._error = f"{FOLDER} in the data folder could not be written ({type(exc).__name__})"
        return True

    @staticmethod
    def _days(folder: Path) -> list[tuple[str, Path]]:
        found = []
        for path in folder.glob("*.jsonl"):
            with contextlib.suppress(ValueError):
                if date.fromisoformat(path.stem).isoformat() == path.stem:
                    found.append((path.stem, path))
        return sorted(found, reverse=True)

    def _prune(self, folder: Path, today: str) -> None:
        oldest = (date.fromisoformat(today) - timedelta(days=KEEP_DAYS - 1)).isoformat()
        for day, path in self._days(folder):
            if day < oldest:
                path.unlink(missing_ok=True)

    def rows(self, days: int = KEEP_DAYS, day: str = "") -> Iterator[dict[str, Any]]:
        """The turns of one UTC *day*, or of the last *days*, newest first. A damaged line is
        left out. A file that cannot be read raises ``OSError``: it is not an empty day."""
        first = (datetime.now(UTC).date() - timedelta(days=days - 1)).isoformat()
        for name, path in self._days(self.folder()):
            if (name != day) if day else (name < first):
                continue
            with self._lock:
                try:
                    lines = path.read_bytes().splitlines()
                except FileNotFoundError:
                    continue
            for line in reversed(lines):
                try:
                    row = json.loads(line, parse_constant=_no_number)
                    if not isinstance(row["models"], list) or not isinstance(row["id"], str):
                        raise ValueError("not a trace")
                    float(row["ended"]), float(row["cost_usd"]), int(row.get("unpriced_calls", 0))
                except (ValueError, KeyError, TypeError, RecursionError):
                    continue
                yield row

    def clear(self) -> None:
        with self._lock:
            for _day, path in self._days(self.folder()):
                path.unlink(missing_ok=True)

    @contextlib.contextmanager
    def forgetting(self, root: str | Path) -> Iterator[None]:
        """Nothing is written while a forget erases the data folder *root*, and no turn from
        before it is written after it. The forget itself erases the files."""
        with self._lock:
            yield
            if self.folder().is_relative_to(Path(root)):
                self._forgot = time.time()

    def health(self) -> dict[str, Any]:
        folder = self.folder()
        with self._lock:
            error, left_out = self._error, self._left_out
            try:
                days = [found for found in self._days(folder) if found[1].stat().st_size]
                last = days[0][1].stat().st_mtime if days else None
            except OSError as exc:
                return {"since": None, "last": None, "error": f"{FOLDER} cannot be read ({type(exc).__name__})"}
        if error is None and left_out:
            error = f"{left_out} turns were not kept: a day's file is full at {MAX_DAY_BYTES // 1024 ** 2} MB"
        return {"since": days[-1][0] if days else None, "last": last, "error": error}


#: The process-wide history, written by ``trace_export.after_turn``.
TRACE_HISTORY = TraceHistory()

__all__ = ["KEEP_DAYS", "TRACE_HISTORY", "TraceHistory", "row_of"]
