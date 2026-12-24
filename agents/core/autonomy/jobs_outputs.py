"""Bounded latest substantive output and unread results inbox for scheduled jobs."""

from __future__ import annotations

import json
import re
from datetime import UTC, datetime

MAX_OUTPUT_CHARS = 8_000
MAX_OUTPUT_BYTES = 32 * 1024
MAX_CONTEXT_BYTES = 64 * 1024
MAX_CONTEXT_SOURCES = 8
MAX_INBOX_ITEMS = 200
_ID = re.compile(r"[0-9a-f]{12}\Z")


def _utc_now() -> str:
    return datetime.now(UTC).isoformat()


def context_ids(value: object) -> list[str]:
    if isinstance(value, str):
        entries = [value]
    elif isinstance(value, list):
        entries = value
    else:
        raise ValueError("context_from must be an ID or list of IDs")
    if len(entries) > MAX_CONTEXT_SOURCES:
        raise ValueError("context_from has too many sources")
    result = []
    for item in entries:
        if not isinstance(item, str):
            raise ValueError("context_from IDs must be text")
        normalized = item.lower()
        if normalized != "self" and not _ID.fullmatch(normalized):
            raise ValueError("context_from requires 12-hex job IDs or self")
        if normalized in result:
            raise ValueError("context_from contains a duplicate source")
        result.append(normalized)
    return result


def bounded_content(value: str) -> tuple[str, bool]:
    if not isinstance(value, str):
        raise ValueError("job output must be text")
    clipped = value[:MAX_OUTPUT_CHARS]
    if len(clipped.encode("utf-8")) > MAX_OUTPUT_BYTES:
        lower, upper = 0, len(clipped)
        while lower < upper:
            middle = (lower + upper + 1) // 2
            if len(clipped[:middle].encode("utf-8")) <= MAX_OUTPUT_BYTES:
                lower = middle
            else:
                upper = middle - 1
        clipped = clipped[:lower]
    return clipped, clipped != value


def classify_job_kind(action_raw: str | dict | None, options_raw: str | dict | None) -> str:
    """Classify a job's execution kind for inbox continuation eligibility."""
    try:
        action = json.loads(action_raw) if isinstance(action_raw, str) else (action_raw or {})
    except (ValueError, TypeError):
        action = {}
    try:
        options = json.loads(options_raw) if isinstance(options_raw, str) else (options_raw or {})
    except (ValueError, TypeError):
        options = {}
    if not isinstance(action, dict):
        action = {}
    if not isinstance(options, dict):
        options = {}
    action_type = str(action.get("type") or "").strip().lower()
    if options.get("no_agent") is True or action_type == "script":
        return "script"
    if action_type in ("ask", "brief"):
        return "agent"
    return "reminder"


def render_context_block(source_id: str, content: str, bounded: bool) -> str:
    """Render exactly the host text budgeted for one external job output."""
    from agents.core.security.quarantine import fence_tool_result

    fenced, _ = fence_tool_result(
        json.dumps({"output": content}, ensure_ascii=True),
        source="scheduled-job-context",
    )
    return (
        f"\n\n## Output from job '{source_id}'\n"
        "Use this preceding job's output as context for your analysis.\n"
        + ("This saved output is bounded and incomplete.\n" if bounded else "")
        + fenced
    )


def _format_inbox_row(row) -> dict[str, object]:
    try:
        action = json.loads(row["job_action"]) if row["job_action"] else {}
    except (ValueError, TypeError):
        action = {}
    if not isinstance(action, dict):
        action = {}
    agent_id = str(action.get("agent") or "jarvis").strip() or "jarvis"
    prompt = str(action.get("prompt") or action.get("message") or "").strip()
    content = str(row["content"] or "")
    collapsed = " ".join(content.split())
    summary = collapsed[:180] + ("…" if len(collapsed) > 180 else "")
    job_kind = str(row["job_kind"] or "agent")
    read_at = row["read_at"]
    return {
        "run_id": int(row["run_id"]),
        "job_id": str(row["job_id"]),
        "job_name": str(row["job_name"] or row["job_id"]),
        "agent_id": agent_id,
        "prompt": prompt,
        "job_kind": job_kind,
        "content": content,
        "summary": summary,
        "recorded_at": str(row["recorded_at"]),
        "bounded": bool(row["bounded"]),
        "tainted": bool(row["tainted"]),
        "read_at": str(read_at) if read_at else None,
        "unread": read_at is None,
        "continued_session_id": (
            str(row["continued_session_id"]) if row["continued_session_id"] else None
        ),
        "can_continue_in_chat": job_kind == "agent" and bool(content.strip()),
    }


class JobOutputs:
    def __init__(self, store) -> None:
        self.store = store
        with store._lock:
            store._conn.execute(
                """CREATE TABLE IF NOT EXISTS job_latest_outputs (
                job_id TEXT PRIMARY KEY, run_id INTEGER NOT NULL,
                source_created_at TEXT NOT NULL, content TEXT NOT NULL,
                recorded_at TEXT NOT NULL, bounded INTEGER NOT NULL,
                tainted INTEGER NOT NULL DEFAULT 1)"""
            )
            store._conn.execute(
                """CREATE TABLE IF NOT EXISTS job_run_inbox (
                run_id INTEGER PRIMARY KEY,
                job_id TEXT NOT NULL,
                source_created_at TEXT NOT NULL,
                job_kind TEXT NOT NULL,
                content TEXT NOT NULL,
                recorded_at TEXT NOT NULL,
                bounded INTEGER NOT NULL,
                read_at TEXT,
                continued_session_id TEXT,
                tainted INTEGER NOT NULL DEFAULT 1)"""
            )
            # H457: whether the run that wrote the text had read anything untrusted. A row from
            # before the column says nothing about it, so it counts as tainted.
            for table in ("job_latest_outputs", "job_run_inbox"):
                if "tainted" not in {row[1] for row in store._conn.execute(f"PRAGMA table_info({table})")}:
                    store._conn.execute(f"ALTER TABLE {table} ADD COLUMN tainted INTEGER NOT NULL DEFAULT 1")
            store._conn.execute(
                "CREATE INDEX IF NOT EXISTS job_run_inbox_job ON job_run_inbox(job_id, run_id DESC)"
            )
            store._conn.commit()

    def _publish_locked(
        self,
        conn,
        job_id: str,
        run_id: int,
        content: str,
        recorded_at: str,
        expected_created_at: str,
        *,
        tainted: bool = True,
    ) -> bool:
        clipped, bounded = bounded_content(content)
        if not clipped.strip():
            return False
        source = conn.execute(
            "SELECT created_at, action, options FROM jobs WHERE id=? AND created_at=?",
            (job_id, expected_created_at),
        ).fetchone()
        if source is None:
            return False
        run = conn.execute(
            "SELECT status FROM job_runs WHERE id=? AND job_id=?",
            (run_id, job_id),
        ).fetchone()
        if run is None or run["status"] != "ok":
            return False
        conn.execute(
            """INSERT INTO job_latest_outputs
            (job_id, run_id, source_created_at, content, recorded_at, bounded, tainted) VALUES (?,?,?,?,?,?,?)
            ON CONFLICT(job_id) DO UPDATE SET run_id=excluded.run_id,
            source_created_at=excluded.source_created_at,content=excluded.content,
            recorded_at=excluded.recorded_at,bounded=excluded.bounded,tainted=excluded.tainted""",
            (job_id, run_id, source["created_at"], clipped, recorded_at, int(bounded), int(tainted)),
        )
        job_kind = classify_job_kind(source["action"], source["options"])
        conn.execute(
            """INSERT INTO job_run_inbox (
                run_id, job_id, source_created_at, job_kind, content, recorded_at, bounded, tainted, read_at,
                continued_session_id
            ) VALUES (?,?,?,?,?,?,?,?,NULL,NULL)
            ON CONFLICT(run_id) DO UPDATE SET
                job_id=excluded.job_id,
                source_created_at=excluded.source_created_at,
                job_kind=excluded.job_kind,
                content=excluded.content,
                recorded_at=excluded.recorded_at,
                bounded=excluded.bounded,
                tainted=excluded.tainted""",
            (run_id, job_id, source["created_at"], job_kind, clipped, recorded_at, int(bounded), int(tainted)),
        )
        conn.execute(
            """DELETE FROM job_run_inbox WHERE run_id NOT IN (
                SELECT run_id FROM job_run_inbox ORDER BY run_id DESC LIMIT ?
            )""",
            (MAX_INBOX_ITEMS,),
        )
        return True

    def get_locked(self, conn, job_id: str) -> dict | None:
        row = conn.execute(
            """SELECT o.* FROM job_latest_outputs o
                JOIN jobs j ON j.id=o.job_id AND j.created_at=o.source_created_at
                WHERE o.job_id=?""",
            (job_id,),
        ).fetchone()
        return dict(row) if row else None

    def get(self, job_id: str) -> dict | None:
        with self.store._lock:
            return self.get_locked(self.store._conn, job_id)

    def unread_count_locked(self, conn) -> int:
        row = conn.execute(
            """SELECT COUNT(*) FROM job_run_inbox i
                JOIN jobs j ON j.id=i.job_id AND j.created_at=i.source_created_at
                WHERE i.read_at IS NULL"""
        ).fetchone()
        return int(row[0]) if row else 0

    def unread_count(self) -> int:
        with self.store._lock:
            return self.unread_count_locked(self.store._conn)

    def list_inbox(
        self,
        *,
        unread_only: bool = False,
        job_id: str | None = None,
        limit: int = 50,
    ) -> list[dict[str, object]]:
        clauses = ["1=1"]
        params: list[object] = []
        if unread_only:
            clauses.append("i.read_at IS NULL")
        if job_id is not None:
            clauses.append("i.job_id = ?")
            params.append(str(job_id))
        params.append(max(1, min(int(limit), 100)))
        where_sql = " AND ".join(clauses)
        query = (
            "SELECT i.*, j.name AS job_name, j.action AS job_action "
            "FROM job_run_inbox i "
            "JOIN jobs j ON j.id=i.job_id AND j.created_at=i.source_created_at "
            f"WHERE {where_sql} "  # nosec B608 - fixed static clauses only, parameterized values
            "ORDER BY i.run_id DESC LIMIT ?"
        )
        with self.store._lock:
            rows = self.store._conn.execute(query, tuple(params)).fetchall()
        return [_format_inbox_row(row) for row in rows]

    def get_inbox_item(self, run_id: int) -> dict[str, object] | None:
        with self.store._lock:
            row = self.store._conn.execute(
                """SELECT i.*, j.name AS job_name, j.action AS job_action
                   FROM job_run_inbox i
                   JOIN jobs j ON j.id=i.job_id AND j.created_at=i.source_created_at
                   WHERE i.run_id=?""",
                (int(run_id),),
            ).fetchone()
        return _format_inbox_row(row) if row else None

    def mark_read(self, run_id: int, *, read: bool = True) -> dict[str, object] | None:
        stamp = _utc_now() if read else None
        with self.store._lock:
            conn = self.store._conn
            row = conn.execute(
                """SELECT i.run_id FROM job_run_inbox i
                   JOIN jobs j ON j.id=i.job_id AND j.created_at=i.source_created_at
                   WHERE i.run_id=?""",
                (int(run_id),),
            ).fetchone()
            if row is None:
                return None
            if read:
                conn.execute(
                    "UPDATE job_run_inbox SET read_at=COALESCE(read_at, ?) WHERE run_id=?",
                    (stamp, int(run_id)),
                )
            else:
                conn.execute("UPDATE job_run_inbox SET read_at=NULL WHERE run_id=?", (int(run_id),))
            conn.commit()
            updated = conn.execute(
                """SELECT i.*, j.name AS job_name, j.action AS job_action
                   FROM job_run_inbox i
                   JOIN jobs j ON j.id=i.job_id AND j.created_at=i.source_created_at
                   WHERE i.run_id=?""",
                (int(run_id),),
            ).fetchone()
        return _format_inbox_row(updated) if updated else None

    def record_continuation(self, run_id: int, session_id: str) -> dict[str, object] | None:
        stamp = _utc_now()
        with self.store._lock:
            conn = self.store._conn
            row = conn.execute(
                """SELECT i.run_id FROM job_run_inbox i
                   JOIN jobs j ON j.id=i.job_id AND j.created_at=i.source_created_at
                   WHERE i.run_id=?""",
                (int(run_id),),
            ).fetchone()
            if row is None:
                return None
            conn.execute(
                """UPDATE job_run_inbox
                   SET continued_session_id=?, read_at=COALESCE(read_at, ?)
                   WHERE run_id=?""",
                (str(session_id), stamp, int(run_id)),
            )
            conn.commit()
            updated = conn.execute(
                """SELECT i.*, j.name AS job_name, j.action AS job_action
                   FROM job_run_inbox i
                   JOIN jobs j ON j.id=i.job_id AND j.created_at=i.source_created_at
                   WHERE i.run_id=?""",
                (int(run_id),),
            ).fetchone()
        return _format_inbox_row(updated) if updated else None

    def snapshot_locked(self, conn, destination_id: str, options: dict) -> list[dict]:
        result = []
        total = 0
        for source_id in context_ids(options.get("context_from", [])):
            if source_id == "self" or source_id == destination_id:
                continue
            row = conn.execute(
                """SELECT o.* FROM job_latest_outputs o
                JOIN jobs j ON j.id=o.job_id AND j.created_at=o.source_created_at
                WHERE o.job_id=?""",
                (source_id,),
            ).fetchone()
            if row is None or not row["content"]:
                continue
            content = row["content"]
            remaining = MAX_CONTEXT_BYTES - total
            if remaining <= 0:
                break

            def size(prefix: str, *, bounded: bool, current_id: str = source_id) -> int:
                return len(render_context_block(current_id, prefix, bounded).encode("utf-8"))

            if size(content, bounded=bool(row["bounded"])) > remaining:
                lower, upper = 0, len(content)
                while lower < upper:
                    middle = (lower + upper + 1) // 2
                    if size(content[:middle], bounded=True) <= remaining:
                        lower = middle
                    else:
                        upper = middle - 1
                content = content[:lower]
            if not content:
                break
            bounded = bool(row["bounded"]) or content != row["content"]
            result.append(
                {
                    "job_id": source_id,
                    "source_created_at": row["source_created_at"],
                    "content": content,
                    "bounded": bounded,
                }
            )
            total += size(content, bounded=bounded)
        return result

    def snapshot(self, destination_id: str, options: dict) -> list[dict]:
        with self.store._lock:
            return self.snapshot_locked(self.store._conn, destination_id, options)

    def still_live(self, source_id: str, created_at: str) -> bool:
        with self.store._lock:
            row = self.store._conn.execute(
                "SELECT 1 FROM jobs WHERE id=? AND created_at=?",
                (source_id, created_at),
            ).fetchone()
        return row is not None
