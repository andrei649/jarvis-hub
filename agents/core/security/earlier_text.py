"""earlier_text.py: what the hub had written before it masked or encrypted credentials (H495).

A store that is written again is masked, or encrypted, by that. A file nobody writes again would
keep a credential in the clear for good: an old chat, a board nobody opens, a report, an export. So
this goes through the data folder once after an update, and once more after something older was put
back (:func:`again`):

* **Files of a store that opens what is encrypted in them** (:data:`SEALED`): each credential is
  encrypted (``store_seal.seal_text``), and the store reads exactly what it read before.
* **Files whose text is masked when it is written** (:data:`MASKED`), and chats: each credential is
  masked, which is how they have been shown since. What stood there is gone from the file.
* **Databases** (:data:`DATABASES`), the one or the other, row by row.

The files of the stores come first, before any store of this start has read its own
(:func:`before_stores`): a store holds its file in memory and would write over what is done here. The
chats and the databases follow while the hub runs (:func:`behind`), a little at a time and under the
locks their writers take. A step that fails is tried again at the next start; none of them keeps the
hub from starting.

Left as they are: the audit log and the signed records, where a changed row would break the proof
that nobody changed one (they are masked where they are shown); backups, which hold what the folder
held when they were made; what the owner keeps in the vault; and files that are not the hub's own.
"""
from __future__ import annotations

import contextlib
import json
import logging
import os
import sqlite3
import threading
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

from .log_redaction import scrub_record
from .store_scrub import scrub_stored_text
from .store_seal import SealedConnection, SealUnavailable, change_earlier, earlier_left, seal_text

logger = logging.getLogger("jarvis.security.earlier_text")

#: Where it says how far it came. Each name in it is a part that is done.
RECORD = ("security", "earlier_text.json")
_VERSION = 1
#: How long a start waits for the files of the stores; the file that is being read is finished.
START_SECONDS = 5.0
#: The share of the time that :func:`behind` works, so that a chat does not feel it.
_SHARE = 0.25

SEALED: tuple[str, ...] = (
    "a2a.json", "a2a_sent.json", "action_approvals.json", "agent_roster.json", "arena.json", "autonomy/tech_scout.json",
    "bitemporal_kg.json", "canvas.json", "channel_inbox.json", "code_review/*.json", "cognition/graph_edits.json",
    "cognition/memory_undo.json", "cognition/search_memory_places.json", "data_spaces.json", "e2e_sync_state.json",
    "eval/**/*.jsonl", "gateways/*.json", "git_actions.json", "hooks/hooks.json", "ingestion/shared_ontology.json", "kanban/**/board.json",
    "learning/*.json", "market/watchlist.json", "media/*.json", "moa_presets.json", "notes.json", "outside_agents.json",
    "passive_capture.json", "payments.json", "personality_overlays.json", "pets.json", "reflection/*.json", "reply_pace.json",
    "research_reports/*.json", "review_queue.json", "room_peers.json", "room_relay.json", "rooms.json", "runtime_choices.json",
    "security/skill_approvals.json", "security/skill_projects.json", "sender_pairing.json", "session_moves.json",
    "sessions/session_meta.json", "skill-bundles/*", "skills/history.json", "soul_versions.json", "turn_progress.json",
    "composer_vision/*.json", "voice/command_requests.json", "voice_modes.json", "webhooks.json", "widgets.json",
    "workflows/*.json", "workshop_studio/*.json", "worktrees/sessions.json",
)
MASKED: tuple[str, ...] = (
    "cognition/core_memory.json", "cognition/living_tiers.json", "cognition/user_core.json", "compaction_archive/*.jsonl",
    "diagnostics.md", "entities.json", "exports/*.json", "kill_switch.json", "learning/*.jsonl", "plans/*.md", "problems.jsonl",
    "reports/**/*.json", "reports/**/*.md", "run_history.json", "sessions/plan_mode.json", "subagents/*.jsonl",
    "subagents/transcripts/*.jsonl", "workspace/tool_results/**/*",
)
#: Those of :data:`MASKED` whose top-level names are those of things, not of fields.
BY_RECORD: tuple[str, ...] = ("entities.json",)
#: ``{name: whether its store opens what is encrypted}``.
DATABASES: dict[str, bool] = {
    "autonomy.db": True, "autonomy/jobs.db": True, "business/workspace.db": True, "checkpoints/checkpoints.db": True, "feedback.db": True,
    "imports/imports.db": True, "kanban/**/*.db": True, "missions.db": True, "notes.db": True, "openai_api.db": True,
    "permissions.db": True, "work_runs.db": True, "vector_memory/*.db": False,
}
#: A word index that triggers keep in step. They do not run for a text that is only encrypted now, so it is made again.
WORD_INDEX = {"business/workspace.db": "chunks_fts"}

_lock = threading.Lock()


def _done(root: Path) -> dict[str, Any]:
    with contextlib.suppress(OSError, ValueError, TypeError):
        held = json.loads(root.joinpath(*RECORD).read_text(encoding="utf-8"))
        if held.get("version") == _VERSION:
            return held
    return {"version": _VERSION}


def _note(root: Path, **parts: Any) -> None:
    from ..persistence.private_file import atomic_private_write

    with _lock:
        held = json.dumps({**_done(root), **parts}, sort_keys=True)
        path = root.joinpath(*RECORD)
        path.parent.mkdir(parents=True, exist_ok=True)
        atomic_private_write(path, lambda stage: stage.write_text(held, encoding="utf-8"))


def again(root: Path) -> None:
    """Something older is in the folder now (a restore, an import): the next start goes through it again."""
    with contextlib.suppress(OSError):
        Path(root).joinpath(*RECORD).unlink(missing_ok=True)


def finished(root: Path) -> bool:
    held = _done(Path(root))
    return all(held.get(part) is True for part in ("stores", "chats", "databases"))


def _files(root: Path, patterns: tuple[str, ...]) -> Iterator[Path]:
    seen = set()
    for pattern in patterns:
        for path in root.glob(pattern):
            if path not in seen and not path.is_symlink() and path.is_file():
                seen.add(path)
                yield path


def rewrite(path: Path, text: str, *, before: os.stat_result) -> None:
    """Put *text* in the place of the file. It stays as old as it was, but for a moment that tells an index of it
    that it changed: the newest chat is the one the hub opens."""
    from ..persistence.private_file import atomic_private_write

    data = text.encode("utf-8")
    atomic_private_write(path, lambda stage: stage.write_bytes(data))
    os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns + 1000))


def changed_text(text: str, change: Callable[[str], str], *, by_line: bool) -> str:
    return "\n".join(change(line) for line in text.split("\n")) if by_line else change(text)


def _clean(path: Path, change: Callable[[str], str]) -> bool:
    before = path.stat()
    try:
        text = path.read_bytes().decode("utf-8")
    except UnicodeDecodeError:
        return False                        # a picture, a sound, or encrypted whole
    new = changed_text(text, change, by_line=path.suffix == ".jsonl")
    if new == text:
        return False
    rewrite(path, new, before=before)
    return True


def _by_record(text: str) -> str:
    """A file of records that are filed under names (``entities.json``). A thing that is called "Token" or
    "Password" is no field that holds one: as one JSON text, its whole record would be masked away. So each
    name and each record is masked on its own."""
    try:
        held = json.loads(text)
    except ValueError:
        held = None
    if not isinstance(held, dict):
        return scrub_stored_text(text)
    masked = {scrub_record(name): scrub_record(record) for name, record in held.items()}
    return text if masked == held else json.dumps(masked, ensure_ascii=False, indent=2)


def before_stores(root: Path, *, seconds: float = START_SECONDS) -> bool:
    """The files of the stores, before one of them is read; whether that is done. Small ones first; what is not
    reached in *seconds* is done at the next start."""
    root = Path(root)
    if _done(root).get("stores") is True:
        return True
    until, found, failed = time.monotonic() + seconds, 0, False
    try:
        work = [(path.stat().st_size, str(path), path, change) for patterns, change in (
                    (SEALED, seal_text), (tuple(name for name in MASKED if name not in BY_RECORD), scrub_stored_text),
                    (BY_RECORD, _by_record))
                for path in _files(root, patterns)]
        passed = set(_done(root).get("passed") or [])
        for _size, name, path, change in sorted(work, key=lambda one: one[:2]):
            rel = Path(name).relative_to(root).as_posix()
            if rel in passed:
                continue
            if time.monotonic() > until:
                _note(root, passed=sorted(passed))
                logger.info("texts from before credentials were masked: %d files are checked, the rest at the next start", len(passed))
                return False
            try:
                found += _clean(path, change)
                passed.add(rel)
            except (OSError, SealUnavailable) as exc:
                failed = True
                logger.warning("a file of an earlier version could not be masked (%s)", type(exc).__name__)
        _note(root, stores=not failed, passed=sorted(passed) if failed else [])
    except Exception:
        logger.warning("texts from before credentials were masked were not all checked", exc_info=True)
        return False
    if found:
        logger.info("%d files from before credentials were masked held one; none is readable in them any more", found)
    return not failed


# ── while the hub runs ───────────────────────────────────────────────────────


def _pace(stop: threading.Event, worked: float) -> bool:
    """Rest for as long as this share allows; whether to go on."""
    return not stop.wait(min(30.0, worked * (1 / _SHARE - 1)))


def _chats(root: Path, checkpoints: Any, stop: threading.Event) -> bool:
    from ..memory import persistence
    from ..session_files import is_session_stem

    after = _done(root).get("chats")
    if after is True:
        return True
    names = sorted({path.name.split(".", 1)[0] for path in (*root.glob("*.json"), *root.glob("*.jsonl"))
                    if not path.is_symlink()})
    ok = True
    for name in names:
        if (isinstance(after, str) and name <= after) or not is_session_stem(name):
            continue
        begun = time.monotonic()
        try:
            persistence.mask_earlier_chat(name, checkpoints)
        except Exception as exc:  # noqa: BLE001 — one chat that cannot be read keeps none of the others
            ok = False
            logger.warning("one earlier chat was not masked on the disk (%s)", type(exc).__name__)
        else:
            if ok:
                _note(root, chats=name)
        if not _pace(stop, time.monotonic() - begun):
            return False
    if ok:
        _note(root, chats=True)
    return ok


def _index_again(conn: sqlite3.Connection, table: str) -> None:
    conn.execute("PRAGMA secure_delete=ON")
    with conn:
        conn.execute(f"INSERT INTO {table}({table}) VALUES('rebuild')")  # nosec B608 — a name from this module
    conn.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchall()


def _databases(root: Path, stop: threading.Event) -> bool:
    if _done(root).get("databases") is True:
        return True
    ok = True
    for pattern, opens in DATABASES.items():
        for path in _files(root, (pattern,)):
            try:
                with contextlib.closing(sqlite3.connect(path.absolute().as_uri() + "?mode=rw", uri=True, timeout=5,
                                                        factory=SealedConnection)) as conn:
                    left, found = True, 0
                    while left:
                        begun = time.monotonic()
                        found += change_earlier(conn, path.name, seal_text if opens else scrub_stored_text)
                        left = earlier_left(conn)
                        if not left and found and path.relative_to(root).as_posix() in WORD_INDEX:
                            _index_again(conn, WORD_INDEX[path.relative_to(root).as_posix()])
                        if not _pace(stop, time.monotonic() - begun):
                            return False
            except sqlite3.Error as exc:
                ok = False
                logger.warning("the earlier rows of %s were not all checked (%s)", path.name, type(exc).__name__)
    if ok:
        _note(root, databases=True)
    return ok


class Behind:
    """The chats and the databases, in a thread of its own while the hub runs."""

    def __init__(self, root: Path, checkpoints: Any) -> None:
        self.root, self.checkpoints = Path(root), checkpoints
        self._stop = threading.Event()
        self._thread = None if finished(self.root) else threading.Thread(target=self._run, name="earlier-text", daemon=True)

    def start(self) -> Behind:
        if self._thread is not None:
            self._thread.start()
        return self

    def _run(self) -> None:
        try:
            if _chats(self.root, self.checkpoints, self._stop) and _databases(self.root, self._stop):
                logger.info("the chats and databases from before credentials were masked are checked")
        except Exception:
            logger.warning("texts from before credentials were masked were not all checked", exc_info=True)

    def stop(self, seconds: float = 10.0) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(seconds)
