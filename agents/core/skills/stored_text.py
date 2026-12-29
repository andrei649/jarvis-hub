"""stored_text.py — the text this hub keeps and hands to a model, read for skill names (H348).

A skill is named from more than the holders with a field for it (bundles, jobs, switches:
:mod:`skills.references`). Text the owner stored once reaches an agent again and again: a
webhook's prompt, a channel's instructions, a room's description, a persona. A consolidation
retires a skill only when none of it names the skill. What cannot be read is an ``unreadable``
entry, which keeps the skill active: it is never taken for "nothing names it".

The rule is the other way round from a list of places to read, because such a list is stale
with the next store somebody adds: **everything under the data folder is read, except what
:data:`RECORDS` names, with why**. :data:`SOURCES` holds the places that need a reader of their
own: one that leaves out finished work, names the place as the owner knows it, or lies elsewhere
(the personas, the project's convention files, a script a hook runs). Every other file is read by
:func:`_stored_files`, whoever wrote it. Of a history kept beside the present text (``versions``,
``revisions``) only the last entry counts, and an entry that says it is closed (rejected, done,
expired) does not count.

Not read: what :data:`RECORDS` lists (conversations, long-term memory, notes, documents, plans
saved by ``/plan``, the output of earlier runs and of a board task's earlier attempts, logs and ledgers, packages under review, the
company workspace, whose chats load no skill), an append-only ``.jsonl`` log, an encrypted store,
convention files in the project's subfolders, text inside an archive, and another computer's
files. Another profile of this installation is read as well, file by file, for a skill in the folder
the profiles share. Nothing here writes; an entry says where a name stands, never the text around it.
"""

from __future__ import annotations

import json
import logging
import os
import re
import sqlite3
from collections.abc import Callable, Iterable, Iterator
from contextlib import closing
from fnmatch import fnmatchcase
from pathlib import Path
from typing import Any

logger = logging.getLogger("jarvis.skills.stored_text")

#: What one folder is read up to; past any of these it counts as not read.
MAX_TREE_FILES = 5_000
MAX_TREE_FILE_BYTES = 16 * 1024 * 1024
MAX_TREE_BYTES = 64 * 1024 * 1024
#: Made from the files beside them, or a history nothing runs.
_DERIVED_DIRS = frozenset({"__pycache__", ".git"})

#: Settings reported by name in :func:`references.outside`, or that hold only names of other things.
_REPORTED = frozenset({("commands", "quick_commands"), ("skills", "disabled"), ("skills", "channel_disabled"),
                       ("skills", "agent_disabled")})
#: Settings whose every string is text for a model, however short.
_ALL_TEXT = frozenset({("llm", "channel_overrides"), ("skills", "template_vars")})


def decode(data: bytes) -> str:
    """``data`` as text to look for a name in. Bytes that are not UTF-8 are kept around, not
    skipped; text of two bytes a letter (UTF-16) is read as well."""
    text = data.decode("utf-8", "replace")
    if b"\0" in data:
        text += "\n" + data.replace(b"\0", b"").decode("utf-8", "replace")
    return text


def folder_texts(folder: Path | None) -> tuple[list[tuple[str, str]], list[tuple[str, str]]]:
    """``(texts, unread)``: every file under ``folder`` as ``(relative path, text)``, and every
    one that was not read as ``(relative path, why)``. A link is not followed, so it is not read."""
    texts: list[tuple[str, str]] = []
    unread: list[tuple[str, str]] = []
    if folder is None or not Path(folder).exists():
        return texts, unread
    root = Path(folder)
    total = 0

    def rel(path: Path) -> str:
        return path.relative_to(root).as_posix() if path != root else "."

    def failed(exc: OSError) -> None:
        unread.append((rel(Path(exc.filename)) if exc.filename else ".", "the folder could not be listed"))

    for here, dirs, files in os.walk(root, followlinks=False, onerror=failed):
        dirs[:] = sorted(d for d in dirs if d not in _DERIVED_DIRS)
        for name in list(dirs):
            if (Path(here) / name).is_symlink():
                unread.append((rel(Path(here) / name), "it is a link"))
        for name in sorted(files):
            path = Path(here) / name
            if len(texts) >= MAX_TREE_FILES or total >= MAX_TREE_BYTES:
                unread.append((rel(path), "the folder is too large to read whole"))
                return texts, unread
            try:
                if path.is_symlink():
                    unread.append((rel(path), "it is a link"))
                elif not path.is_file():
                    unread.append((rel(path), "it is not a regular file"))
                elif path.stat().st_size > MAX_TREE_FILE_BYTES:
                    unread.append((rel(path), f"it is over {MAX_TREE_FILE_BYTES // (1024 * 1024)} MB"))
                else:
                    data = path.read_bytes()
                    total += len(data)
                    texts.append((rel(path), decode(data)))
            except OSError:
                unread.append((rel(path), "it could not be read"))
    return texts, unread


# ── the places ───────────────────────────────────────────────────────────────────────
# Each reader yields {"name", "field", "text"} (and "id" when it has one), or raises.

def _data(*parts: str) -> Path:
    from agents.core import paths

    return Path(paths.data_path(*parts))


def _json(path: Path) -> Any:
    """A JSON file's content, None when there is none; one that does not parse raises (the
    stores themselves would read it as empty)."""
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None


def _leaves(value: Any, at: str = "") -> Iterator[tuple[str, str]]:
    """``(path, string)`` for every string in a JSON value, its keys included."""
    if isinstance(value, str):
        yield at, value
    elif isinstance(value, dict):
        for key, item in value.items():
            here = f"{at}.{key}" if at else str(key)
            yield here, str(key)
            yield from _leaves(item, here)
    elif isinstance(value, (list, tuple)):
        for item in value:
            yield from _leaves(item, at)


#: Under these keys a list is what a text used to be: only its last entry is the present one.
_PAST = frozenset({"versions", "revisions", "history"})
#: ``approved`` is not one of them: the owner said yes, and the work is still to be done.
_CLOSED = frozenset({
    "applied", "archived", "canceled", "cancelled", "completed", "dead", "discarded", "dismissed", "done",
    "exhausted", "expired", "failed", "finished", "rejected", "resolved", "stopped", "succeeded", "superseded", "undone"})


def _present(value: Any) -> Any:
    """``value`` without what is over: closed entries and all but the last of a history. JSON
    kept as text inside JSON is opened, so an entry closed in there is over too."""
    if isinstance(value, str) and value[:1] in ("{", "["):
        try:
            return _present(json.loads(value))
        except ValueError:
            return value
    if isinstance(value, dict):
        if str(value.get("status") or "").casefold() in _CLOSED or value.get("resolved") is True:
            return None
        return {key: _present(item[-1:] if key in _PAST and isinstance(item, list) else item)
                for key, item in value.items()}
    if isinstance(value, list):
        return [_present(item) for item in value]
    return value


def _query(path: Path, table: str, sql: str) -> list[sqlite3.Row]:
    """Rows of ``table`` in a database file read as it is, never created. A file its store has
    not set up yet has no such table, so it holds nothing."""
    if not path.is_file():
        return []
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=5)) as conn:
        conn.row_factory = sqlite3.Row
        if conn.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?", (table,)).fetchone() is None:
            return []
        return conn.execute(sql).fetchall()


def _db_path(store: Any, default: str) -> Path:
    path = getattr(store, "db_path", None)
    return Path(path) if isinstance(path, (str, Path)) else _data(default)


def _webhooks(_orch: Any) -> Iterator[dict]:
    from agents.core.routers.webhooks import _get_webhook_store

    store = _get_webhook_store()
    if store.path is not None:
        _json(Path(store.path))
    for hook in store.list():
        yield {"id": str(hook.get("id")), "name": str(hook.get("name") or hook.get("id")), "field": "prompt",
               "text": str(hook.get("prompt") or "")}


def _settings(_orch: Any) -> Iterator[dict]:
    from agents.core import settings_db

    for category, rows in settings_db.get_all().items():
        for row in rows:
            key = row["key"]
            if category == "loadset" or (category, key) in _REPORTED or settings_db.is_secret_setting(category, key):
                continue
            for at, text in _leaves(row["value"]):
                # A lone plain word is a mode or a plugin's name; an instruction has more, and a name
                # with a separator in it says what it means.
                if (category, key) in _ALL_TEXT or re.search(r"[\s/_-]", text.strip()):
                    yield {"name": f"{category}.{key}", "field": at or "value", "text": text}


def _rooms(orch: Any) -> Iterator[dict]:
    store = getattr(orch, "rooms", None)
    data = _json(Path(getattr(store, "path", None) or _data("rooms.json"))) or {}
    rooms = data.get("rooms", data) if isinstance(data, dict) else {}
    for key, room in (rooms.items() if isinstance(rooms, dict) else ()):
        if isinstance(room, dict):
            yield {"id": str(key), "name": str(room.get("name") or key), "field": "description",
                   "text": f"{room.get('name') or ''}\n{room.get('description') or ''}"}


def _workflows(_orch: Any) -> Iterator[dict]:
    for path in sorted(_data("workflows").glob("*.json")):
        if path.name == "runs.json":           # what ran, not what will
            continue
        data = _json(path)
        for at, text in _leaves(_present(data)):
            yield {"name": str((data.get("name") if isinstance(data, dict) else "") or path.stem), "field": at,
                   "text": text}


def _missions(orch: Any) -> Iterator[dict]:
    for row in _query(_db_path(getattr(orch, "missions", None), "missions.db"), "missions",
                      "SELECT id, title, goal, plan FROM missions "
                      "WHERE status NOT IN ('done', 'failed', 'cancelled')"):
        for key in ("title", "goal", "plan"):
            yield {"id": str(row["id"]), "name": row["title"], "field": key, "text": str(row[key] or "")}


def _tasks(orch: Any) -> Iterator[dict]:
    path = _db_path(getattr(orch, "autonomy_queue", None), "autonomy.db")
    for row in _query(path, "tasks", "SELECT id, title, payload FROM tasks WHERE status NOT IN "
                                     "('done', 'failed', 'rejected', 'quarantined', 'expired')"):
        for key in ("title", "payload"):
            yield {"id": str(row["id"]), "name": row["title"], "field": key, "text": str(row[key] or "")}


def _goals(orch: Any) -> Iterator[dict]:
    """Each running work run with the goal the owner approved, which its task's payload holds."""
    runs = _query(_data("work_runs.db"), "runs",
                  "SELECT id, title, approved_by FROM runs WHERE status NOT IN "
                  "('succeeded', 'failed', 'exhausted', 'stopped')")
    wanted = {}
    for run in runs:
        yield {"id": str(run["id"]), "name": run["title"], "field": "title", "text": str(run["title"])}
        approved = re.match(r"task:(\d+):", str(run["approved_by"]))
        if approved:
            wanted[int(approved.group(1))] = run
    if runs:
        open_runs = {str(run["id"]): run for run in runs}
        added: dict[tuple[str, str], tuple] = {}         # what the owner added since and did not take back
        for row in _query(_data("work_runs.db"), "run_events",
                          "SELECT run_id, kind, detail FROM run_events WHERE kind IN "
                          "('subgoal.added', 'subgoal.removed') ORDER BY seq"):
            run, detail = open_runs.get(str(row["run_id"])), json.loads(row["detail"])
            if run is not None:
                key = (str(row["run_id"]), str(detail.get("id")))
                if row["kind"] == "subgoal.removed":
                    added.pop(key, None)
                else:
                    added[key] = (run, str(detail.get("describe") or ""))
        for run, text in added.values():
            yield {"id": str(run["id"]), "name": run["title"], "field": "goal", "text": text}
    if wanted:
        path = _db_path(getattr(orch, "autonomy_queue", None), "autonomy.db")
        for row in _query(path, "tasks", "SELECT id, payload FROM tasks WHERE kind = 'goal.approve'"):
            run = wanted.get(row["id"])
            if run is not None:
                yield {"id": str(run["id"]), "name": run["title"], "field": "goal", "text": str(row["payload"] or "")}


def _board_texts(path: Path) -> Iterator[dict]:
    """What a worker of an open task on one board is told: the task, its comments, and a prompt
    already prepared for it. What earlier attempts and parent tasks reported is output."""
    open_tasks = {}
    for row in _query(path, "tasks", "SELECT * FROM tasks WHERE status NOT IN ('done', 'archived')"):
        open_tasks[row["id"]] = {"id": str(row["id"]), "name": row["title"]}
        for key in ("title", "body", "skills"):
            if key in row.keys():       # noqa: SIM118 — a sqlite3.Row's ``in`` looks at the values
                yield {**open_tasks[row["id"]], "field": key, "text": str(row[key] or "")}
    if not open_tasks:
        return
    for row in _query(path, "task_comments", "SELECT task_id, body FROM task_comments ORDER BY id"):
        if row["task_id"] in open_tasks:
            yield {**open_tasks[row["task_id"]], "field": "comment", "text": str(row["body"] or "")}
    for row in _query(path, "nerva_dispatches", "SELECT task_id, prompt FROM nerva_dispatches "
                                                "WHERE state IN ('prepared', 'queued', 'running')"):
        if row["task_id"] in open_tasks:
            yield {**open_tasks[row["task_id"]], "field": "prepared prompt", "text": str(row["prompt"] or "")}


def _board_tasks(_orch: Any) -> Iterator[dict]:
    home = _data("kanban")
    for path in [home / "kanban.db", *sorted((home / "kanban" / "boards").glob("*/kanban.db"))]:
        yield from _board_texts(path)


def _loops(_orch: Any) -> Iterator[dict]:
    for key, value in (_json(_data("sessions", "session_meta.json")) or {}).items():
        if not isinstance(value, str) or not str(key).startswith(("loop:", "goal:")):
            continue
        state = json.loads(value)
        if isinstance(state, dict) and state.get("status") in ("active", "paused"):
            for at, text in _leaves(state):
                yield {"id": str(key), "name": str(key), "field": at, "text": text}


def _job_notes(orch: Any) -> Iterator[dict]:
    store = getattr(getattr(orch, "jobs", None), "store", None)
    notes = getattr(store, "notepad_kv", None)
    if notes is None:
        return
    for job in store.list():
        yield {"id": str(job.id), "name": str(job.name), "field": "notepad", "text": str(getattr(job, "notepad", "") or "")}
        for row in notes.list(job.id):
            yield {"id": str(job.id), "name": str(job.name), "field": f"note {row['key']}",
                   "text": f"{row['key']}\n{row['value']}"}


def _file(path: Path, name: str) -> Iterator[dict]:
    try:
        data = path.read_bytes()
    except FileNotFoundError:
        return
    yield {"name": name, "field": "text", "text": decode(data)}


def _personas(orch: Any) -> Iterator[dict]:
    from agents.core import paths
    from agents.core.agent import identity_path, soul_path_for

    agents = Path(paths.app_root()) / "agents"
    souls = paths.user_souls_dir()
    ids = {str(a) for a in (getattr(orch, "agents", None) or {})}
    for base, pattern in ((agents, "*/SOUL*.md"), (agents, "*/HEARTBEAT*.md"), (souls, "*/*.local.md")):
        if base is not None:
            ids |= {path.parent.name for path in Path(base).glob(pattern)}
    yield from _file(Path(identity_path()), "the shared contract")
    for agent in sorted(ids):
        yield from _file(Path(soul_path_for(agent)), f"{agent} persona")
        beats = ([Path(souls) / agent / "HEARTBEAT.local.md"] if souls is not None else []) + [
            agents / agent / "HEARTBEAT.local.md", agents / agent / "HEARTBEAT.md"]
        yield from _file(next((b for b in beats if b.exists()), beats[-1]), f"{agent} heartbeat")
    listed = getattr(getattr(orch, "config", None), "path", None) or agents / "_system" / "agents.yaml"
    yield from _file(Path(listed), "the agent list")


def _personalities(_orch: Any) -> Iterator[dict]:
    for path in sorted(_data("personalities").glob("*.md")):
        yield from _file(path, path.stem)


def _core_memory(_orch: Any) -> Iterator[dict]:
    for name in ("core_memory.json", "user_core.json"):
        for _at, text in _leaves(_json(_data("cognition", name))):
            yield {"name": "core memory" if name == "core_memory.json" else "what it knows about you", "field": "facts",
                   "text": text}


def _shares(_orch: Any) -> Iterator[dict]:
    from agents.core.security import credential_scope

    shares = (_json(Path(credential_scope.ledger_path())) or {}).get("shares") or {}
    for grant in shares:
        kind, name, _guest = credential_scope.parse_grant(str(grant))
        if kind == credential_scope.KIND_SKILL:
            yield {"name": "setup values shared with a guest", "field": "skill", "text": name}


def _own_code(_orch: Any) -> Iterator[dict]:
    for folder in ("scripts", "plugins"):
        texts, unread = folder_texts(_data(folder))
        for rel, text in texts:
            yield {"name": f"{folder}/{rel}", "field": "text", "text": text}
        for rel, why in unread:
            yield {"name": f"{folder}/{rel}", "why": why}
    hooks = _json(_data("hooks", "hooks.json"))
    seen = set()
    for at, text in _leaves(hooks):
        yield {"name": "hooks", "field": at, "text": text}
        # What a hook runs lies wherever the owner put it.
        if os.path.isabs(text) and text not in seen and Path(text).is_file():
            seen.add(text)
            with Path(text).open("rb") as fh:
                if b"\0" in fh.read(4096):
                    continue                 # a compiled program (the interpreter), not the owner's text
            if Path(text).stat().st_size > MAX_TREE_FILE_BYTES:
                yield {"name": f"hook {Path(text).name}", "why": "it is too large to read whole"}
            else:
                yield from _file(Path(text), f"hook {Path(text).name}")


def _project_files(_orch: Any) -> Iterator[dict]:
    from agents.core import project_context, settings_db

    # Read with the setting off or in safe mode too: turning it on again reads the same files.
    scope = project_context._scope()
    start = project_context.start_dir(scope, settings_db.get_value("llm", "project_dir", ""))
    for folder in project_context.chain(start, scope):
        for path in project_context.candidates(folder)[0]:
            yield from _file(path, path.relative_to(folder).as_posix())


def _workshop(_orch: Any) -> Iterator[dict]:
    """A Visual Workshop board is handed to the model on every refinement: its title, goal,
    instructions and references, and a card's present text and open comments."""
    data = _json(_data("workshop_studio", "boards.json"))
    boards = data.get("boards") if isinstance(data, dict) else []
    if data is not None and not isinstance(boards, list):
        raise ValueError("the boards file has another shape")
    for board in boards:
        board = _present(board) or {}
        for at, text in _leaves(board):
            yield {"id": str(board.get("id")), "name": str(board.get("title") or board.get("id")), "field": at,
                   "text": text}


def _approvals(orch: Any) -> Iterator[dict]:
    """What waits for the owner's yes. A skill change's card is left out: its proposal or batch is
    read by :func:`references.outside`."""
    from .batch import CARD_TOOL as BATCH_CARD
    from .proposals import CARD_TOOL as PATCH_CARD

    path = getattr(getattr(orch, "action_approvals", None), "path", None) or _data("action_approvals.json")
    for key, card in (_json(Path(path)) or {}).items():
        if isinstance(card, dict) and card.get("status") == "pending" and card.get("tool") not in (BATCH_CARD, PATCH_CARD):
            for at, text in _leaves({k: card.get(k) for k in ("summary", "args")}):
                yield {"id": str(key), "name": str(card.get("tool") or key), "field": at, "text": text}


# ── everything else under the data folder ────────────────────────────────────────────

#: What is read by a source above, by :mod:`skills.references`, or as a skill.
_READ_ELSEWHERE = (
    "webhooks.json", "settings.db", "rooms.json", "workflows", "missions.db", "autonomy.db", "work_runs.db",
    "kanban/kanban.db", "kanban/kanban/boards/*/kanban.db", "sessions/session_meta.json", "autonomy/jobs.db",
    "souls", "personalities", "cognition/core_memory.json*", "cognition/user_core.json*", "scripts", "plugins",
    "hooks", "workshop_studio/boards.json", "action_approvals.json", "skills", "skill-bundles",
    "learning/skill_proposals.json", "learning/skill_batches.json",
)

#: ``why: paths``, relative to the data folder. A store that is a record of what was, or not text
#: for a model, is named here; any other is read.
RECORDS: dict[str, tuple[str, ...]] = {
    "conversations": (
        "session_index.db", "openai_api.db", "channel_routes.sqlite", "channel_reliability.db", "channel_inbox.json", "acp", "a2a_hermes",
        "composer_vision", "compaction_archive", "passive_capture.json", "sessions/plan_mode.json"),
    "long-term memory": (
        "vector_memory", "memory", "embedding_cache", "bitemporal_kg.json", "entities.json", "decay.json", "ambient",
        "cognition/living_tiers.json", "cognition/memory_undo.json", "reflection", "house"),
    "notes, documents and the files agents work on": (
        "notes.db", "notes.json", "vault", "vault_os_index.sqlite", "verified_vault_fts.sqlite", "drive_ai", "ingestion",
        "archive", "plans", "workspace", "worktrees", "code_sessions", "file_tools", "oracle", "kanban/kanban/workspaces",
        "kanban/kanban/attachments", "kanban/kanban/boards/*/workspaces", "kanban/kanban/boards/*/attachments"),
    "the output of earlier runs": (
        "outputs", "reply-attachments", "reply-attachments.db", "media", "audio", "canvas.json", "reports", "research_reports", "code_review", "support_reports",
        "trajectories", "checkpoints", "subagents", "arena.json", "run_history.json", "autonomy/tech_scout.json",
        "kanban/kanban/logs", "kanban/kanban/boards/*/logs", "diagnostics.md"),
    "logs, counters and ledgers": (
        "logs", "lifecycle", "evidence", "reality", "eval", "benchmarks", "trace_history", "analytics.db", "cost_usage.json", "tool_stats.json", "token_calibration.json", "cloud_requests.db", "feedback.db",
        "review_queue.json", "idempotency.db", "provider_quota.db", "permissions.db", "egress_ledger.db", "marketplace.db",
        "operator_benchmark.json", "environments", "identity", "soul_versions.json", "skill_ledger", "verify/evidence.db",
        "skills_prompt_index.json", "skill_scans.db", "learning/skill_usage.json*", "learning/skill_consolidations.json",
        "learning/review_notices.json", "learning/curator", "learning/curator_runs.json", "mcp_children.json",
        "activation.json", "boot-refusal.json", "e2e_sync_state.json*", "outbound_webhooks.db"),
    "copies, caches and programs": (
        "backups", "exports", "update", "skill-update-backups", "cache", "mcp_cache", "tools", "voice/piper",
        "hermes-runtime"),
    "secrets, and what guards them": ("security", "secrets", "tokens"),
    "packages under review": ("acquisition",),
    "the company workspace, whose chats load no skill": ("business",),
    "another computer's files": ("synced_skills", "gateways"),
}

#: Never text for a model: a log that only grows, an encrypted store, a lock, a file set aside or half written.
_NOT_TEXT = ("*.jsonl", "*.enc", "*.lock", "*.tmp", "*.sha256", "*.corrupt*", "*.damaged-*",
             "*-wal", "*-shm", "*-journal", "*.pid")

#: Of a database another profile keeps, the tables that hold work to do; any other table is a record.
_LIVE_TABLES = {
    "jobs.db": ("jobs", "job_proposals", "job_notepad_kv"), "autonomy.db": ("tasks",), "missions.db": ("missions",),
    "work_runs.db": ("runs",), "settings.db": ("settings",),
}


def _db_texts(path: Path) -> str:
    """The text of every open row of a database file, read as it is."""
    if path.name == "kanban.db":
        return "\n".join(row["text"] for row in _board_texts(path))
    parts: list[str] = []
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=5)) as conn:
        conn.row_factory = sqlite3.Row
        for (table,) in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'").fetchall():
            if table not in _LIVE_TABLES.get(path.name, (table,)):
                continue
            quoted = table.replace('"', '""')          # the file's own catalog names it, never a caller
            for row in conn.execute(f'SELECT * FROM "{quoted}"'):  # nosec B608  # noqa: S608
                parts += [text for _at, text in _leaves(_present(dict(row)))]
    return "\n".join(parts)


def _file_text(path: Path) -> str:
    """One stored file's present text, "" for a conversation saved in the data folder itself."""
    from agents.core.session_files import is_session_snapshot_payload

    if path.suffix in (".db", ".sqlite", ".sqlite3"):
        return _db_texts(path) if path.stat().st_size else ""
    text = decode(path.read_bytes())
    if path.suffix != ".json":
        return text
    try:
        value = json.loads(text)
    except ValueError:
        return text                    # not what its name says: read as it stands
    if is_session_snapshot_payload(value):
        return ""
    return "\n".join(leaf for _at, leaf in _leaves(_present(value)))


def _tree_files(root: Path, skip: Iterable[str]) -> Iterator[dict]:
    """``{name, field, text}`` of every file under ``root`` that ``skip`` does not name, and
    ``{name, why}`` of each one that could not be read."""
    if not root.is_dir():
        return
    skip = tuple(skip)
    total = count = 0

    def failed(exc: OSError) -> None:
        unlisted.append(Path(exc.filename).relative_to(root).as_posix() if exc.filename else ".")

    unlisted: list[str] = []
    for here, dirs, files in os.walk(root, followlinks=False, onerror=failed):
        base = Path(here)

        def left_out(name: str, base: Path = base) -> bool:
            rel = (base / name).relative_to(root).as_posix()
            return any(fnmatchcase(rel, pattern) for pattern in skip)

        dirs[:] = sorted(d for d in dirs if d not in _DERIVED_DIRS and not left_out(d))
        names = [d for d in dirs if (base / d).is_symlink()] + sorted(
            f for f in files if not left_out(f) and not any(fnmatchcase(f, pattern) for pattern in _NOT_TEXT))
        for name in names:
            path = base / name
            row = {"name": path.relative_to(root).as_posix(), "field": "text"}
            try:
                if path.is_symlink():
                    yield {**row, "why": "it is a link"}
                    continue
                size = path.stat().st_size
                if size > MAX_TREE_FILE_BYTES:
                    yield {**row, "why": f"it is over {MAX_TREE_FILE_BYTES // (1024 * 1024)} MB"}
                    continue
                total, count = total + size, count + 1
                if total > MAX_TREE_BYTES or count > MAX_TREE_FILES:
                    yield {**row, "why": "the stored files are too large to read whole"}
                    return
                yield {**row, "text": _file_text(path)}
            except (OSError, sqlite3.Error):
                yield {**row, "why": "it could not be read"}
    for rel in unlisted:
        yield {"name": rel, "why": "the folder could not be listed"}


def _records() -> list[str]:
    return [path for paths in RECORDS.values() for path in paths]


def _stored_files(_orch: Any) -> Iterator[dict]:
    yield from _tree_files(_data(), [*_READ_ELSEWHERE, *_records()])


def _other_profiles(_orch: Any) -> Iterator[dict]:
    from agents.core import paths

    base = Path(paths.install_root())
    others = Path(paths.profiles_root(base))
    roots = [("default", base)] if paths.profile_name() else []
    if others.is_dir():
        roots += [(path.name, path) for path in sorted(others.iterdir()) if path.is_dir() and path.name[:1] != "."]
    here = _data().resolve()
    for name, root in roots:
        if root.is_dir() and root.resolve() != here:
            # Its own skills name each other, not one of ours.
            for row in _tree_files(root, [*_records(), "skills", "learning"]):
                yield {**row, "name": f"{name}: {row['name']}"}


#: ``holder: reader``, for a place :func:`_stored_files` would misread or not see.
SOURCES: dict[str, Callable[[Any], Iterator[dict]]] = {
    "webhook": _webhooks, "setting": _settings, "room": _rooms, "workflow": _workflows, "mission": _missions,
    "task": _tasks, "goal": _goals, "board_task": _board_tasks, "loop": _loops, "job": _job_notes,
    "workshop_board": _workshop, "approval": _approvals,
    "persona": _personas, "personality": _personalities, "memory": _core_memory, "credential_share": _shares,
    "owner_code": _own_code, "project_file": _project_files, "stored_file": _stored_files,
    "other_profile": _other_profiles,
}


def read(orch: Any = None) -> tuple[list[dict], list[dict]]:
    """``(texts, unread)`` of every place in :data:`SOURCES` as it is now. A text is
    ``{holder, id?, name, field, text}``; one not read is a reference entry (``unreadable``)."""
    texts: list[dict] = []
    unread: list[dict] = []
    for holder, reader in SOURCES.items():
        try:
            for row in reader(orch):
                if "text" in row:
                    texts.append({"holder": holder, **row})
                else:
                    unread.append({"holder": holder, "unreadable": True, **row})
        except Exception:
            logger.warning("skill references: the %s text could not be read", holder, exc_info=True)
            unread.append({"holder": holder, "unreadable": True})
    return texts, unread


__all__ = ["RECORDS", "SOURCES", "decode", "folder_texts", "read"]
