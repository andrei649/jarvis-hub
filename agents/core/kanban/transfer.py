"""Scoped Nerva board archive export/import shared by Kanban HTTP and CLI."""

from __future__ import annotations

import json
import shutil
import sqlite3
import tempfile
import time
from contextlib import closing, suppress
from pathlib import Path

from agents.core import archive_safe

from .cli_upstream.board_selection import select_board
from .context import require_context, require_mutation
from .upstream import kanban_db as kb
from .upstream.compat import require_scoped_path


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

    default_out = context.home.expanduser().resolve() / "kanban" / "exports" / f"{norm_slug}.tar.gz"
    out_path = resolve_transfer_path(output, default=default_out)
    out_path.parent.mkdir(parents=True, exist_ok=True)

    meta = kb.read_board_metadata(norm_slug)
    meta.pop("db_path", None)
    meta["slug"] = norm_slug
    meta_bytes = (json.dumps(meta, indent=2, ensure_ascii=False) + "\n").encode("utf-8")

    tasks_count = 0
    comments_count = 0
    attachment_files_count = 0

    with tempfile.TemporaryDirectory() as tmpdir:
        snap_db = Path(tmpdir) / "kanban.db"
        with (
            kb.scoped_current_board(norm_slug),
            closing(kb.connect(board=norm_slug)) as src_conn,
            closing(sqlite3.connect(snap_db)) as dst_conn,
        ):
            src_conn.backup(dst_conn)
            with suppress(sqlite3.OperationalError):
                row = dst_conn.execute("SELECT COUNT(*) FROM tasks").fetchone()
                tasks_count = int(row[0]) if row else 0
            with suppress(sqlite3.OperationalError):
                row = dst_conn.execute("SELECT COUNT(*) FROM task_comments").fetchone()
                comments_count = int(row[0]) if row else 0
            with suppress(sqlite3.OperationalError):
                dst_conn.execute("DELETE FROM task_notify_subscriptions")
                dst_conn.execute(
                    "UPDATE tasks SET workspace_path = NULL WHERE workspace_kind = 'scratch'"
                )
                if not include_attachments:
                    dst_conn.execute("DELETE FROM task_attachments")
                dst_conn.commit()

        archive_files: list[tuple[Path, str]] = [(snap_db, "kanban.db")]
        if include_attachments:
            att_root = require_scoped_path(kb.attachments_root(norm_slug))
            if att_root.is_dir():
                files, _ = archive_safe.collect_regular_files(att_root)
                attachment_files_count = len(files)
                for fp in files:
                    archive_files.append((fp, f"attachments/{fp.relative_to(att_root).as_posix()}"))
        if include_logs:
            log_root = require_scoped_path(kb.worker_logs_dir(norm_slug))
            if log_root.is_dir():
                files, _ = archive_safe.collect_regular_files(log_root)
                for fp in files:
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


def _next_available_slug(base_slug: str) -> str:
    for idx in range(2, 1000):
        candidate = _managed_slug(f"{base_slug[:56].rstrip('-')}-{idx}")
        if not kb.board_exists(candidate):
            return candidate
    raise BoardAlreadyExistsError(f"board {base_slug!r} already exists and no suffix was free")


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

        raw_slug = (slug or "").strip() or str(meta.get("slug") or "imported")
        requested_slug = _managed_slug(raw_slug)
        renamed = False
        target_slug = requested_slug
        if kb.board_exists(target_slug):
            if not allow_rename:
                raise BoardAlreadyExistsError(f"board {target_slug!r} already exists")
            target_slug = _next_available_slug(requested_slug)
            renamed = True

        final_meta = kb.write_board_metadata(
            target_slug,
            name=meta.get("name") if isinstance(meta.get("name"), str) else None,
            description=meta.get("description") if isinstance(meta.get("description"), str) else None,
            icon=meta.get("icon") if isinstance(meta.get("icon"), str) else None,
            color=meta.get("color") if isinstance(meta.get("color"), str) else None,
        )
        dest_db = require_scoped_path(_expected_db_path(target_slug))
        dest_db.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(staged_db)) as src_conn, closing(sqlite3.connect(dest_db)) as dst_conn:
            src_conn.backup(dst_conn)

        for folder, dest_root in (
            ("attachments", require_scoped_path(kb.attachments_root(target_slug))),
            ("logs", require_scoped_path(kb.worker_logs_dir(target_slug))),
        ):
            src_sub = stage / folder
            if src_sub.is_dir():
                files, _ = archive_safe.collect_regular_files(src_sub)
                for fp in files:
                    rel = fp.relative_to(src_sub)
                    dst_fp = require_scoped_path(dest_root / rel)
                    dst_fp.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copyfile(fp, dst_fp)

    now = int(time.time())
    tasks_count = 0
    parked = 0
    with kb.scoped_current_board(target_slug), closing(kb.connect(board=target_slug)) as conn:
        t_row = conn.execute("SELECT COUNT(*) AS n FROM tasks").fetchone()
        tasks_count = int(t_row["n"]) if t_row else 0
        running_rows = conn.execute("SELECT id FROM tasks WHERE status = 'running'").fetchall()
        for r in running_rows:
            if kb.block_task(
                conn,
                r["id"],
                kind="needs_input",
                reason="imported while running; review before resuming",
            ):
                parked += 1
        with kb.write_txn(conn):
            conn.execute(
                "UPDATE tasks SET claim_lock = NULL, worker_pid = NULL, current_run_id = NULL "
                "WHERE claim_lock IS NOT NULL OR worker_pid IS NOT NULL OR current_run_id IS NOT NULL"
            )
            conn.execute(
                "UPDATE task_runs SET status = 'blocked', outcome = 'interrupted', ended_at = ? "
                "WHERE ended_at IS NULL",
                (now,),
            )
            with suppress(sqlite3.OperationalError):
                rows = conn.execute("SELECT id, task_id, filename FROM task_attachments").fetchall()
                for row in rows:
                    fname = Path(str(row["filename"])).name
                    repointed = str(kb.task_attachments_dir(row["task_id"], board=target_slug) / fname)
                    conn.execute(
                        "UPDATE task_attachments SET stored_path = ? WHERE id = ?",
                        (repointed, row["id"]),
                    )
        kb.recompute_ready(conn)

    if activate:
        select_board(target_slug)
    current = target_slug if activate else _managed_slug(kb.get_current_board())
    warnings: list[str] = []
    if parked:
        warnings.append(f"Parked {parked} running task(s) in blocked (needs_input) for review.")

    return {
        "ok": True,
        "board": target_slug,
        "slug": target_slug,
        "name": str(final_meta.get("name") or target_slug),
        "path": str(dest_db.parent),
        "renamed": renamed,
        "requested_board": requested_slug,
        "activated": bool(activate),
        "current": current,
        "parked_running": parked,
        "counts": {"tasks": tasks_count},
        "warnings": warnings,
    }
