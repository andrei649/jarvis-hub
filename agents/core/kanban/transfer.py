"""Scoped Nerva board archive export/import shared by Kanban HTTP and CLI.

A board moves whole: its cards with their ids, what waits for what, comments, history and
attachments. What it does not take along is the computer it was on (H685): the claims, processes
and heartbeats of its workers, the folders its cards worked in, the chats that asked to be told
about them. That is taken out of the copy before it is archived, and out of a received one again,
since an archive can come from anywhere.

A received board is always a new one. Its rows are read out of the archive into a database this
hub makes, so nothing else in the file is kept, and nothing on it starts by itself: a card that
would have started waits, blocked, until the owner lets it go on. It is made out of sight and moved
to its place in one step (H466), so a hub that stops in the middle leaves no half board behind.
"""

from __future__ import annotations

import json
import ntpath
import os
import re
import secrets
import shutil
import sqlite3
import tempfile
import time
from collections import Counter, defaultdict
from collections.abc import Iterator
from contextlib import closing, contextmanager, suppress
from dataclasses import replace
from pathlib import Path
from typing import NamedTuple

from agents.core import archive_safe
from agents.core.security.log_redaction import scrub_record
from agents.core.security.store_scrub import scrub_stored_text
from agents.core.security.store_seal import mask_database, open_text

from . import triage, wakes
from .cli_upstream.board_selection import select_board
from .context import kanban_scope, require_context, require_mutation
from .upstream import kanban_db as kb
from .upstream import kanban_db_connect as kbc
from .upstream.compat import require_scoped_path

#: What names a computer, a process on it or a chat of its owner, by table and column.
_MACHINE_COLUMNS = {
    "tasks": ("claim_lock", "claim_expires", "worker_pid", "worker_started_at", "last_heartbeat_at",
              "current_run_id", "session_id", "workspace_path"),
    "task_runs": ("claim_lock", "claim_expires", "worker_pid", "worker_started_at", "last_heartbeat_at"),
}
#: The same inside the history and the notes of a run, which are JSON, and in the error a dead worker left.
_MACHINE_JSON = (("task_events", "payload"), ("task_runs", "metadata"))
_MACHINE_KEYS = frozenset({
    "pid", "prev_pid", "worker_pid", "worker_started_at", "claimer", "lock", "prev_lock", "stale_lock", "claim_lock",
    "claim_expires_now", "claim_expires_was", "last_heartbeat_at", "host", "hostname", "session_id", "workspace_path",
    "cwd", "chat_id", "thread_id", "user_id"})
_MACHINE_TEXT = (("tasks", "last_failure_error"), ("task_runs", "error"))
_PID_SAID = re.compile(r"\bpid \d+\b")
_LOCK_SAID = re.compile(r"\b(stale_lock|lock)=\S+")
#: A value that is the whole path of a file of that computer. Under a key that names files a path may
#: hold spaces; anywhere else it must look like nothing but a path, since people write there too.
_PATH_KEYS = frozenset({"artifacts", "path", "paths", "file", "files", "stored_path"})
_ABSOLUTE = re.compile(r"(?:/|\\\\|[A-Za-z]:[\\/])[^\r\n]+")
_ONLY_A_PATH = re.compile(r"(?:/[^/\s]+/|\\\\|[A-Za-z]:[\\/])\S+")
#: What a board is made of. Nothing else in its database travels: not who asked to be told and where
#: (``kanban_notify_subs``), not this hub's queue records and approvals (``nerva_*``).
_TABLES = ("tasks", "task_links", "task_comments", "task_events", "task_runs", "task_attachments")
_TASK_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}\Z")
_IMPORT_WAIT_SECONDS = 10
_PLANNED_BY_YOU = ("This card came with a board from another place, so the hub does not plan it by itself. "
                   "Specify or split it, or change its text.")
_HELD = "This card came with a board from another place. Read it, then unblock it to let it start."


def _without_machine(value, key: str = ""):
    """*value* (JSON) without the keys that name a computer, and with only the name of a file
    where it holds a whole path."""
    if isinstance(value, dict):
        drop = _MACHINE_KEYS | {"started_at"} if "pid" in value else _MACHINE_KEYS    # when the process started
        return {name: _without_machine(item, name) for name, item in value.items() if name not in drop}
    if isinstance(value, list):
        return [_without_machine(item, key) for item in value]
    if isinstance(value, str):
        if key == "error":
            return _said_without_machine(value)
        if (_ABSOLUTE if key in _PATH_KEYS else _ONLY_A_PATH).fullmatch(value):
            return ntpath.basename(value.rstrip("/\\"))    # it splits on both kinds of separator
    return value


def _said_without_machine(text: str) -> str:
    """What the dispatcher said about a worker, without its process and host."""
    return _LOCK_SAID.sub(r"\1", _PID_SAID.sub("the worker", text))


def _columns(conn: sqlite3.Connection, table: str) -> list[str]:
    return [row[1] for row in conn.execute(f"PRAGMA table_info({table})")]


def _strip_machine_state(conn: sqlite3.Connection) -> None:
    """Take out of a copy of a board everything that belongs to the computer it was on."""
    for table, names in _MACHINE_COLUMNS.items():
        have = [name for name in names if name in _columns(conn, table)]
        if have:
            conn.execute(f"UPDATE {table} SET " + ", ".join(f"{name} = NULL" for name in have))  # nosec B608 - fixed names
    for table, column in _MACHINE_JSON:
        if column not in _columns(conn, table):
            continue
        for ident, text in conn.execute(
                f"SELECT id, {column} FROM {table} WHERE {column} IS NOT NULL").fetchall():  # nosec B608 - fixed names
            try:
                clean = json.dumps(_without_machine(json.loads(text)), ensure_ascii=False)
            except (TypeError, ValueError, RecursionError):
                clean = None                                     # not what the board writes there
            conn.execute(f"UPDATE {table} SET {column} = ? WHERE id = ?", (clean, ident))  # nosec B608 - fixed names
    for table, column in _MACHINE_TEXT:
        if column in _columns(conn, table):
            for ident, text in conn.execute(
                    f"SELECT id, {column} FROM {table} WHERE {column} IS NOT NULL").fetchall():  # nosec B608 - fixed names
                conn.execute(f"UPDATE {table} SET {column} = ? WHERE id = ?",  # nosec B608 - fixed names
                             (_said_without_machine(str(text)), ident))


def _only_the_board(conn: sqlite3.Connection) -> None:
    """Leave a board's own tables and nothing else: who asked to be told, the queue of this hub and
    the approvals given on it stay here, and so does what a deleted card left behind."""
    for kind, name in conn.execute("SELECT type, name FROM sqlite_master WHERE type IN ('table', 'view', 'trigger') "
                                   "AND name NOT LIKE 'sqlite~_%' ESCAPE '~'").fetchall():
        if name not in _TABLES:
            quoted = name.replace('"', '""')
            conn.execute(f'DROP {kind} IF EXISTS "{quoted}"')
    for table in _TABLES[1:]:
        for name in {"task_id", "parent_id", "child_id"} & set(_columns(conn, table)):
            conn.execute(f"DELETE FROM {table} WHERE {name} NOT IN (SELECT id FROM tasks)")  # nosec B608 - fixed names


class BoardNotFoundError(FileNotFoundError):
    """Requested Kanban board slug does not exist."""


class BoardAlreadyExistsError(FileExistsError):
    """Target Kanban board slug already exists when rename is disallowed."""


def format_bytes(size: int) -> str:
    n = max(0, int(size))
    if n < 1024:
        return f"{n} B"
    if n < 1024 * 1024:
        return f"{n / 1024:.1f} KiB"
    if n < 1024 * 1024 * 1024:
        return f"{n / (1024 * 1024):.1f} MiB"
    return f"{n / (1024 * 1024 * 1024):.1f} GiB"


def _owner_mutation_context():
    context = require_mutation()
    if context.delegated or context.task_id is not None or context.run_id is not None:
        raise PermissionError("Kanban board transfer requires the owner scope")
    return context


def resolve_transfer_path(raw: str | None, *, default: Path | None = None) -> Path:
    home = require_context().home.expanduser().resolve()
    cleaned = (raw or "").strip()
    if not cleaned:
        if default is None:
            raise ValueError("path is required")
        candidate = default
    else:
        candidate = Path(cleaned).expanduser()
        if not candidate.is_absolute():
            candidate = home / candidate
    return require_scoped_path(candidate)


def _managed_slug(raw_slug: str) -> str:
    context = require_context()
    slug = kb._normalize_board_slug(raw_slug) or kb.DEFAULT_BOARD
    root = context.home.expanduser().resolve()
    boards_root = kb.boards_root()
    if boards_root.resolve() != root / "kanban" / "boards":
        raise PermissionError("board root escapes the scoped data home")
    if slug != kb.DEFAULT_BOARD:
        path = kb.board_dir(slug)
        if path.resolve() != boards_root / slug:
            raise PermissionError("board path escapes the scoped data home")
    return slug


def _expected_db_path(slug: str) -> Path:
    home = require_context().home.expanduser().resolve()
    expected = home / "kanban.db" if slug == kb.DEFAULT_BOARD else kb.board_dir(slug) / "kanban.db"
    if kb.kanban_db_path(slug).resolve() != expected:
        raise PermissionError("board database escapes the scoped data home")
    return expected


def export_board_archive(
    slug: str | None,
    output: str | None = None,
    *,
    include_attachments: bool = True,
    include_logs: bool = False,
) -> dict:
    context = _owner_mutation_context()
    norm_slug = _managed_slug(slug or kb.get_current_board())
    if not kb.board_exists(norm_slug):
        raise BoardNotFoundError(f"board {norm_slug!r} does not exist")
    _expected_db_path(norm_slug)

    exports, stamp = context.home.expanduser().resolve() / "kanban" / "exports", time.strftime("%Y%m%d-%H%M%S")
    names = (f"{norm_slug}-{stamp}{again}.tar.gz" for again in ("", *(f"-{number}" for number in range(2, 1000))))
    default_out = next(exports / name for name in names if not os.path.lexists(exports / name))
    out_path = resolve_transfer_path(output, default=default_out)
    if not out_path.name.lower().endswith((".tar.gz", ".tgz")):
        raise ValueError("name the archive .tar.gz")
    if os.path.lexists(out_path):
        raise ValueError(f"{out_path.name} is there already; choose another name, or move it away")
    out_path.parent.mkdir(parents=True, exist_ok=True)

    # The board's own words only: its default folder and project are this computer's.
    known = kb.read_board_metadata(norm_slug)
    meta = {"slug": norm_slug, **{key: known.get(key) for key in ("name", "description", "icon", "color", "created_at")}}
    # H495: an exported board goes somewhere else, so its credentials are masked in it.
    if wakes.board_is_paused(norm_slug):
        meta["dispatch_paused"] = True
    meta_bytes = (json.dumps(scrub_record(meta), indent=2, ensure_ascii=False) + "\n").encode("utf-8")

    tasks_count = 0
    comments_count = 0
    attachment_files_count = 0
    sent_as: dict[str, int] = {}                # the attachment a file belongs to, by ``<card>/<name>``

    with tempfile.TemporaryDirectory() as tmpdir:
        snap_db = Path(tmpdir) / "kanban.db"
        with (
            kb.scoped_current_board(norm_slug),
            closing(kb.connect(board=norm_slug)) as src_conn,
            closing(sqlite3.connect(snap_db)) as dst_conn,
        ):
            src_conn.backup(dst_conn)
            # Not the board's own reader: that one opens what is encrypted, and here it must be masked.
            dst_conn.text_factory = _as_stored
            tasks_count = int(dst_conn.execute("SELECT COUNT(*) FROM tasks").fetchone()[0])
            comments_count = int(dst_conn.execute("SELECT COUNT(*) FROM task_comments").fetchone()[0])
            cards = {row[0] for row in dst_conn.execute("SELECT id FROM tasks")}
            _only_the_board(dst_conn)
            _strip_machine_state(dst_conn)
            if not include_attachments:
                dst_conn.execute("DELETE FROM task_attachments")
            for ident, task_id, stored in dst_conn.execute("SELECT id, task_id, stored_path FROM task_attachments").fetchall():
                dst_conn.execute("UPDATE task_attachments SET stored_path = ? WHERE id = ?",
                                 (f"{task_id}/{_name_to_send(ntpath.basename(open_text(stored)), ident)}", ident))
                sent_as[f"{task_id}/{ntpath.basename(open_text(stored))}"] = ident
            mask_database(dst_conn)                              # it commits
            # What was taken out is still in the file's free pages until it is written anew.
            dst_conn.execute("PRAGMA journal_mode=DELETE")
            dst_conn.execute("VACUUM")

        archive_files: list[tuple[Path, str]] = [(snap_db, "kanban.db")]
        if include_attachments:
            att_root = require_scoped_path(kb.attachments_root(norm_slug))
            if att_root.is_dir():
                files = [fp for fp in archive_safe.collect_regular_files(att_root)[0]
                         if _belongs_to(fp.relative_to(att_root), cards)]
                attachment_files_count = len(files)
                for number, fp in enumerate(files):
                    rel = fp.relative_to(att_root)
                    name = _name_to_send(rel.name, sent_as.get(rel.as_posix(), f"left-{number}"))
                    archive_files.append((fp, f"attachments/{rel.with_name(name).as_posix()}"))
        if include_logs:
            log_root = require_scoped_path(kb.worker_logs_dir(norm_slug))
            if log_root.is_dir():
                for fp in archive_safe.collect_regular_files(log_root)[0]:
                    if not _belongs_to(fp.relative_to(log_root), cards):
                        continue
                    archive_files.append((fp, f"logs/{fp.relative_to(log_root).as_posix()}"))
        size_bytes = archive_safe.write_tar_gz(
            out_path,
            files=archive_files,
            blobs=[("board.json", meta_bytes)],
        )

    return {
        "ok": True,
        "board": norm_slug,
        "slug": norm_slug,
        "archive": str(out_path),
        "output": str(out_path),
        "size": size_bytes,
        "size_bytes": size_bytes,
        "counts": {
            "tasks": tasks_count,
            "task_comments": comments_count,
            "attachment_files": attachment_files_count,
        },
    }


def _as_stored(raw: bytes) -> str:
    """A text of the database as the file has it, encrypted parts too; a damaged byte does not stop it."""
    return raw.decode("utf-8", errors="replace")


def _name_to_send(name: str, ident: int | str) -> str:
    """What a file is called in the archive: its own name, or one made from *ident* when its name
    holds a credential (H495). A mask is no file name everywhere, and two of them could be the same."""
    return name if scrub_stored_text(name) == name else f"attachment-{ident}"


def _belongs_to(rel: Path, cards: set[str]) -> bool:
    """*rel* is ``<card>/<file>`` (an attachment) or ``<card>.log`` of a card on the board. What a
    deleted card left on the disk belongs to none."""
    return rel.parts[0] in cards or rel.parts[0].partition(".")[0] in cards


def _free_names(requested: str, *, allow_rename: bool) -> Iterator[str]:
    """The names a received board can take, best first. None is that of a board you have."""
    for number in range(1, 1000):
        slug = requested if number == 1 else _managed_slug(f"{requested[:56].rstrip('-')}-{number}")
        folder = require_scoped_path(kb.board_dir(slug))
        if not kb.board_exists(slug) and not (folder.is_dir() and any(folder.iterdir())):
            _expected_db_path(slug)
            yield slug
        if not allow_rename:
            raise BoardAlreadyExistsError(f"board {slug!r} already exists")
    raise BoardAlreadyExistsError(f"board {requested!r} already exists and no suffix was free")


@contextmanager
def _staging() -> Iterator[Path]:
    """An empty data home, on the disk of the real one, where a board is put together. One import
    has it at a time, so what is found there was left by one that was interrupted."""
    home = require_scoped_path(require_context().home / "kanban" / "importing")
    give_up = time.monotonic() + _IMPORT_WAIT_SECONDS
    while True:
        with kbc._dispatch_tick_lock(home, strict=True) as held:
            if held:
                shutil.rmtree(home, ignore_errors=True)
                work = home / secrets.token_hex(8)           # the board store remembers a path it has opened
                work.mkdir(parents=True)
                try:
                    yield work
                finally:
                    shutil.rmtree(home, ignore_errors=True)
                return
        if time.monotonic() > give_up:
            raise ValueError("another import is still running; try again when it is done")
        time.sleep(0.05)


def _projects_here() -> set[str]:
    """The projects this profile knows, by id."""
    from .upstream import projects_db

    if not projects_db.projects_db_path().is_file():
        return set()
    with closing(projects_db.connect()) as conn:
        return {project.id for project in projects_db.list_projects(conn, include_archived=True)}


def _received(staged_db: Path, conn: sqlite3.Connection) -> dict[str, int]:
    """Copy the rows of a received board into *conn*, a database this hub just made. Only the
    tables and columns a board has are read, so nothing else in the file (a trigger, an approval,
    a table of its own) comes along, and only rows that belong to a card."""
    rows, columns = {}, {}
    try:
        with closing(sqlite3.connect(staged_db.resolve().as_uri() + "?mode=ro", uri=True)) as theirs:
            theirs.text_factory = kb._lossy_text
            theirs.execute("PRAGMA trusted_schema = OFF")
            kinds = dict(theirs.execute("SELECT name, type FROM sqlite_master"))
            if kinds.get("tasks") != "table" or theirs.execute("PRAGMA quick_check(1)").fetchone()[0] != "ok":
                raise ValueError("the archive does not hold a sound board database")
            for table in _TABLES:
                if kinds.get(table) != "table":
                    continue
                have = set(_columns(theirs, table)) - set(_MACHINE_COLUMNS.get(table, ()))
                kept = [row for row in conn.execute(f"PRAGMA table_info({table})").fetchall() if row["name"] in have]
                columns[table] = [row["name"] for row in kept]
                number = [row["type"].upper().startswith("INT") for row in kept]
                rows[table] = theirs.execute(
                    f"SELECT {', '.join(columns[table])} FROM {table}").fetchall()  # nosec B608 - names from our own schema
                if not all(value is None or type(value) is (int if whole else str)
                           for row in rows[table] for value, whole in zip(row, number, strict=True)):
                    raise ValueError(f"the archive's {table} hold a value a board never writes there")
    except sqlite3.DatabaseError as exc:
        raise ValueError("the archive's board database cannot be read") from exc
    if "id" not in columns["tasks"]:
        raise ValueError("the archive does not hold a sound board database")
    at = columns["tasks"].index("id")
    cards = {row[at] for row in rows["tasks"]}
    if not all(ident and _TASK_ID.match(ident) for ident in cards):
        raise ValueError("a card in the archive has an id a board does not use")
    try:
        for table, found in rows.items():
            ends = [columns[table].index(name) for name in ("task_id", "parent_id", "child_id") if name in columns[table]]
            conn.executemany(
                f"INSERT INTO {table} ({', '.join(columns[table])}) "  # nosec B608 - names from our own schema
                f"VALUES ({', '.join('?' for _ in columns[table])})",
                [row for row in found if all(row[at] in cards for at in ends)])
    except sqlite3.IntegrityError as exc:
        raise ValueError("the archive's board does not hold together") from exc
    if _circular(conn):
        raise ValueError("cards in the archive wait for each other in a circle")
    marks = ", ".join("?" for _ in kb.VALID_STATUSES)
    conn.execute(f"UPDATE tasks SET status = 'triage' WHERE status NOT IN ({marks})",  # nosec B608 - placeholders only
                 sorted(kb.VALID_STATUSES))
    return {table: conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] for table in _TABLES}  # nosec B608


def _circular(conn: sqlite3.Connection) -> bool:
    """Whether a card waits, through others, for itself. A board never lets that be linked."""
    waits, blocks = Counter(), defaultdict(list)
    for parent, child in conn.execute("SELECT parent_id, child_id FROM task_links"):
        waits[child] += 1
        blocks[parent].append(child)
    free = [card for card in blocks if not waits[card]]
    while free:
        for child in blocks.pop(free.pop(), ()):
            waits[child] -= 1
            if not waits[child]:
                free.append(child)
    return any(waits.values())


def _settle_references(conn: sqlite3.Connection, root: Path, files: set[str], here: set[str]) -> tuple[int, int]:
    """Point each attachment at its file under *root* and drop one whose file did not come; let go of
    a project that is not among *here*. Returns ``(attachments dropped, cards without their project)``."""
    dropped = 0
    for ident, task_id, stored, filename in conn.execute(
            "SELECT id, task_id, stored_path, filename FROM task_attachments").fetchall():
        name = next((part for part in map(ntpath.basename, (str(stored or ""), str(filename or "")))
                     if part and f"{task_id}/{part}" in files), None)
        if name is None:
            conn.execute("DELETE FROM task_attachments WHERE id = ?", (ident,))
            dropped += 1
        else:
            conn.execute("UPDATE task_attachments SET stored_path = ? WHERE id = ?",
                         (str(root / task_id / name), ident))
    foreign = [row[0] for row in conn.execute("SELECT id, project_id FROM tasks WHERE project_id IS NOT NULL")
               if row[1] not in here]
    conn.executemany("UPDATE tasks SET project_id = NULL WHERE id = ?", [(ident,) for ident in foreign])
    return dropped, len(foreign)


def _was_in_review(conn: sqlite3.Connection, ident: str) -> bool:
    """The run a card was in the middle of was a reviewer's."""
    run = conn.execute("SELECT id FROM task_runs WHERE task_id = ? AND ended_at IS NULL ORDER BY id DESC LIMIT 1",
                       (ident,)).fetchone()
    return run is not None and kb._retry_status_for_run(conn, ident, run["id"]) == "review"


def _hold(conn: sqlite3.Connection) -> dict[str, int]:
    """Block every card a dispatcher would start: a board from elsewhere acts only once its owner
    here let it. A card that waits for another one keeps waiting for it, so nothing else changes."""
    held = {}
    for status in ("running", "ready", "review"):
        rows = [row["id"] for row in conn.execute("SELECT id FROM tasks WHERE status = ?", (status,))]
        for ident in rows:
            back = "review" if status == "review" or _was_in_review(conn, ident) else "ready"
            conn.execute("UPDATE tasks SET status = 'blocked', block_kind = 'needs_input', block_recurrences = 1 "
                         "WHERE id = ?", (ident,))
            kb._append_event(conn, ident, "blocked", {"kind": "needs_input", "reason": _HELD, "source_status": back})
        held[status] = len(rows)
    for card in kb.list_tasks(conn, status="triage"):
        triage.decline(conn, card, _PLANNED_BY_YOU)             # nor does the hub plan them by itself
    return held


def _count(number: int, one: str, many: str) -> str:
    return f"{number} {one if number == 1 else many}"


class _Made(NamedTuple):
    """A received board that is ready to be moved to its place, and what happened to it."""

    folder: Path
    name: str
    counts: dict[str, int]
    held: dict[str, int]
    dropped: int
    foreign: int
    homeless: int
    dated: int


def _put_together(home: Path, stage: Path, staged_db: Path, slug: str, words: dict, projects: set[str],
                  *, paused: bool) -> _Made:
    """Make the board *slug* in the empty data home *home*, with every path it holds written as it
    will be once the board is in its place."""
    attachments = require_scoped_path(kb.attachments_root(slug))
    with kanban_scope(replace(require_mutation(), home=home, board=slug)):
        meta = kb.create_board(slug, **words)
        with closing(kb.connect(board=slug)) as conn:
            with kb.write_txn(conn):
                counts = _received(staged_db, conn)
                cards = {row["id"] for row in conn.execute("SELECT id FROM tasks")}
                files = _received_files(stage, slug, cards)
                dropped, foreign = _settle_references(conn, attachments, files, projects)
            wakes.wake_due(conn)                             # its date came on the way: held like a ready one
            kb.recompute_ready(conn)
            if paused:
                wakes.set_paused(conn, True)
            with kb.write_txn(conn):
                held = _hold(conn)
                conn.execute("UPDATE task_runs SET status = 'blocked', outcome = 'interrupted', ended_at = ? "
                             "WHERE ended_at IS NULL", (int(time.time()),))
                _strip_machine_state(conn)
                homeless = conn.execute(
                    "SELECT COUNT(*) FROM tasks WHERE workspace_kind != 'scratch' "
                    "AND status NOT IN ('done', 'archived')").fetchone()[0]
                dated = len(wakes.dates(conn))
        return _Made(kb.board_dir(slug), str(meta.get("name") or slug), counts, held, dropped, foreign, homeless, dated)


def import_board_archive(
    archive: str,
    slug: str | None = None,
    *,
    activate: bool = False,
    allow_rename: bool = False,
) -> dict:
    _owner_mutation_context()
    src_path = resolve_transfer_path(archive)
    if not src_path.is_file():
        raise BoardNotFoundError("archive not found")

    with tempfile.TemporaryDirectory() as tmpdir:
        stage = Path(tmpdir) / "extracted"
        archive_safe.extract_tar_path(src_path, stage)

        staged_db = stage / "kanban.db"
        if not staged_db.is_file():
            raise ValueError("archive does not contain kanban.db")

        meta: dict = {}
        meta_file = stage / "board.json"
        if meta_file.is_file():
            with suppress(OSError, ValueError):
                parsed = json.loads(meta_file.read_text(encoding="utf-8-sig"))
                if isinstance(parsed, dict):
                    meta = parsed

        requested_slug = _managed_slug((slug or "").strip() or str(meta.get("slug") or "imported"))
        words = {key: meta[key] for key in ("name", "description", "icon", "color") if isinstance(meta.get(key), str)}
        paused = meta.get("dispatch_paused", False) is not False
        names, projects = _free_names(requested_slug, allow_rename=allow_rename), _projects_here()
        with _staging() as home:
            target_slug = next(names)
            while True:
                made = _put_together(home, stage, staged_db, target_slug, words, projects, paused=paused)
                folder = require_scoped_path(kb.board_dir(target_slug))
                folder.parent.mkdir(parents=True, exist_ok=True)
                try:
                    if folder.is_dir():
                        folder.rmdir()                       # an empty one is in the way on Windows only
                    os.rename(made.folder, folder)           # a whole board, or none
                    break
                except OSError:
                    if not folder.exists():
                        raise
                    shutil.rmtree(made.folder)               # somebody made this board in the meantime
                    target_slug = next(names)
    held, counts, dropped = made.held, made.counts, made.dropped

    if activate:
        select_board(target_slug)
    current = target_slug if activate else _managed_slug(kb.get_current_board())
    waiting = sum(held.values())
    warnings: list[str] = []
    if waiting:
        warnings.append(f"{_count(waiting, 'card waits', 'cards wait')} for you, blocked, instead of starting by "
                        "itself. Read and unblock what should go on here."
                        + (f" Of these, {_count(held['running'], 'was', 'were')} running on the other computer."
                           if held["running"] else ""))
    if made.dated:
        warnings.append(f"{_count(made.dated, 'parked card keeps its date and goes', 'parked cards keep their dates and go')} "
                        "on by itself then. Like any card, it starts only after you dispatch this board and approve it.")
    if paused:
        warnings.append("Dispatch is paused on this board, as it was on the other computer: nothing on it starts until "
                        f"you resume it (`nerva kanban boards resume {target_slug}`, or the board's menu).")
    if made.homeless:
        warnings.append(f"{_count(made.homeless, 'open card', 'open cards')} worked in a folder of the other computer. "
                        "Give this board its folder here before you let them go on (`nerva kanban boards "
                        f"set-default-workdir {target_slug} <folder>`, or the board's settings).")
    if made.foreign:
        warnings.append(f"{_count(made.foreign, 'card', 'cards')} belonged to a project this profile does not have.")
    if dropped:
        warnings.append(f"{_count(dropped, 'attachment', 'attachments')} did not come with the archive.")

    return {
        "ok": True,
        "board": target_slug,
        "slug": target_slug,
        "name": made.name,
        "path": str(folder),
        "renamed": target_slug != requested_slug,
        "requested_board": requested_slug,
        "activated": bool(activate),
        "dispatch_paused": paused,
        "current": current,
        "parked_running": held["running"],
        "held": waiting,
        "counts": {"tasks": counts["tasks"], "links": counts["task_links"], "comments": counts["task_comments"],
                   "attachments": counts["task_attachments"] - dropped},
        "warnings": warnings,
    }


def _received_files(stage: Path, slug: str, cards: set[str]) -> set[str]:
    """Copy the attachments (and worker logs) that belong to a received card; the attachments
    copied, as ``<card>/<name>``."""
    copied = set()
    for folder, dest_root in (("attachments", require_scoped_path(kb.attachments_root(slug))),
                              ("logs", require_scoped_path(kb.worker_logs_dir(slug)))):
        source = stage / folder
        if not source.is_dir():
            continue
        for path in archive_safe.collect_regular_files(source)[0]:
            rel = path.relative_to(source)
            if not _belongs_to(rel, cards):
                continue
            target = require_scoped_path(dest_root / rel)
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(path, target)
            if folder == "attachments":
                copied.add(rel.as_posix())
    return copied
