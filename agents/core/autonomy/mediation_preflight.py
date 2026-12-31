"""Would signed task mediation work here? Answered before ``JARVIS_TASK_MEDIATION`` changes.

``nerva doctor`` shows it as the row ``task_mediation`` (``scripts/doctor.py``). No data is
written: the queue database is copied into memory and the queue's own start-up runs on that
copy, so the rows named here are the ones the hub itself would set aside.
"""

from __future__ import annotations

import json
import sqlite3
import time
from collections.abc import Callable, Iterable, Mapping
from contextlib import closing
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path

from agents.core.autonomy.mediation import DetachedHMACSigner, MonotonicHeadAnchor
from agents.core.autonomy.mediation_head_store import MEDIATION_MODES, FileMediationHeadStore
from agents.core.autonomy.queue import TaskQueue
from agents.core.env_config import truthy
from agents.core.security import store_seal
from agents.core.security.anchor import sign_with_key, signing_key_paths

#: Every kind the program itself can put on the queue. A tool of a connected MCP server
#: (``toolrpc.<name>``) and a kind the owner wrote in a scheduled job are read from the data
#: folder instead. ``tests/test_mediate_desktop_and_speak_cards.py`` holds this list to the source.
PRODUCER_KINDS = frozenset({
    "a2a.task", "agent_promotion", "ambient.action", "ambient.decision", "backup.restore", "call.outbound",
    "channel.reply", "checkpoint.maintenance", "checkpoint.restore", "create_task",
    "extensions.install", "extensions.source_add", "files.delete", "files.move", "files.rename", "files.trash", "git.action",
    "goal.approve", "hermes.runtime",
    "hooks.define", "host.control", "hub.restart", "hub.update", "hub.update_channel", "hub.update_rollback",
    "hub.update_trust", "kanban.worker", "lsp.install", "media.image", "media.present", "media.restore",
    "media.thumbnail", "media.video", "memory.forget", "model.pull", "monitor.alert", "monitor.log_daily",
    "monitor.log_spike", "monitor.log_trend", "monitor.recovery", "node.dispatch",
    "permission.grant", "plugin.egress", "prompt_optimization", "repo.sync", "report.export",
    "restart_service", "roompeer.call", "roompeer.confirm", "roompeer.invite", "session.purge",
    "settings.retention", "settings.voice_command", "skill.install", "skills.publish", "skills.publish_target",
    "skills.tap_add", "social.postiz.schedule",
    "social.x.dm", "social.x.post", "social.x.reply", "system.uninstall", "tech_scout.finding", "tool.rpc",
    "toolrpc.a2a_call", "toolrpc.a2a_orchestrate", "toolrpc.browser_run", "toolrpc.channel_send",
    "toolrpc.desktop_run", "toolrpc.execute_code_run", "toolrpc.file_delete", "toolrpc.file_patch", "toolrpc.file_write",
    "toolrpc.outside_agent", "toolrpc.skill_run", "toolrpc.speak", "toolrpc.terminal_run",
    "toolrpc.text_to_speech", "toolrpc.vision_analyze_cloud", "ui_plugins.install", "writeback.github.comment_issue",
    "writeback.github.create_issue", "writeback.github.review_pull",
    "writeback.google_calendar.create_event", "writeback.notion.append_block",
    "writeback.notion.create_page",
})
#: A kind last queued before this no longer says what the program or the owner asks for.
RECENT_DAYS = 30
#: A larger queue database is not copied into memory; the check says so.
MAX_QUEUE_BYTES = 512 * 1024 * 1024


class _NotReadable(Exception):
    """A file of the data folder that cannot be read without changing it, or at all."""


@dataclass(frozen=True)
class Problem:
    """One thing that stands between this hub and a working ``enforce``."""

    code: str
    text: str
    fix: str


@dataclass
class Preflight:
    """``mode`` is the setting as it stands; the rest is what ``target`` would meet."""

    mode: str                                   # off | hold | enforce, "" when unreadable
    target: str = "enforce"
    kernel_on: bool = False
    key: str = ""                               # present | none_yet | empty | unreadable
    key_source: str = ""
    head: str = ""                              # present | none_yet | unreadable
    judged: bool = False                        # whether the next two lists say anything
    set_aside: list[str] = field(default_factory=list)      # the kind of each such row
    waiting: list[str] = field(default_factory=list)
    refused_kinds: dict[str, str] = field(default_factory=dict)   # kind -> who asks for it
    server_tools: list[str] = field(default_factory=list)
    kinds_seen: list[str] = field(default_factory=list)
    problems: list[Problem] = field(default_factory=list)


def _copy_in_memory(path: Path, read: Callable[[bytes], str]) -> sqlite3.Connection | None:
    """*path* copied into memory, None when there is no such file.

    A database that no program has open has no ``-wal`` file; it is opened as immutable,
    because an ordinary read-only connection leaves two new files beside it."""
    held = sqlite3.connect(":memory:", check_same_thread=False)
    held.text_factory = read         # H495: a credential in a row is encrypted in the file and signed as it was
    try:
        if not path.exists():
            held.close()
            return None
        if path.stat().st_size > MAX_QUEUE_BYTES:
            raise _NotReadable(f"{path} is larger than {MAX_QUEUE_BYTES // (1024 * 1024)} MB")
        live = path.with_name(path.name + "-wal").exists()
        if live and not path.with_name(path.name + "-shm").exists():
            raise _NotReadable(f"{path} was copied while a hub was writing it; start the hub once")
        flags = "mode=ro" if live else "mode=ro&immutable=1"
        with closing(sqlite3.connect(f"{path.resolve().as_uri()}?{flags}", uri=True, timeout=5)) as source:
            source.backup(held)
        return held
    except (OSError, sqlite3.Error) as exc:
        held.close()
        raise _NotReadable(f"{path} cannot be read ({type(exc).__name__})") from exc
    except _NotReadable:
        held.close()
        raise


class _Rehearsal(TaskQueue):
    """The queue's start-up on a copy. Setting a row aside is noted, not signed."""

    def __init__(self, copy: sqlite3.Connection | None, **options) -> None:
        super().__init__(":memory:", mediation_scope="*",
                         mediation_policy_revision="nerva.action.v1", **options)
        self._copy = copy
        self.noted: list[str] = []

    def _connect(self) -> sqlite3.Connection:
        return self._copy

    def _quarantine_locked(self, row, *, verified_state=None) -> None:
        self.noted.append(str(row["kind"]))

    def _write_expiry_locked(self, row, now):
        self._quarantine_locked(row)          # too old to run: for the owner the same answer

    def noted_at_start(self) -> list[str]:
        found, self.noted = self.noted, []
        return found

    def noted_once_approved(self) -> list[str]:
        """The cards waiting for a person that could not run after a yes."""
        with self._lock:
            self._conn.execute("UPDATE tasks SET status='done' "
                               "WHERE status IN ('proposed', 'approved', 'running')")
            self._conn.execute("UPDATE tasks SET status='approved' WHERE status IN ('blocked', 'deferred')")
            self._conn.commit()
        self.scan_unmediated_tasks()
        return self.noted_at_start()

    def recent_kinds(self) -> list[str]:
        since = (datetime.now(UTC) - timedelta(days=RECENT_DAYS)).isoformat()
        with self._lock:
            rows = self._conn.execute("SELECT kind FROM tasks GROUP BY kind HAVING MAX(created_at) >= ?",
                                      (since,)).fetchall()
        return [str(row["kind"]) for row in rows]


def _signing_key(environ: Mapping[str, str], data_root: Path) -> tuple[str, str, bytes | None]:
    """``(state, where, key)``, read as ``IntentLog`` reads it, without making one."""
    if environ.get("JARVIS_AUDIT_KEY"):
        return "present", "JARVIS_AUDIT_KEY", environ["JARVIS_AUDIT_KEY"].encode("utf-8")
    paths = signing_key_paths(data_root / "security" / "intent_log.json", environ)
    for path in paths:
        try:
            key = path.read_text(encoding="utf-8").strip().encode("utf-8")
        except FileNotFoundError:
            continue
        except (OSError, ValueError):
            return "unreadable", str(path), None
        return ("present" if key else "empty"), str(path), key
    return "none_yet", str(paths[0]), None


def _legacy_file_signers(environ: Mapping[str, str], data_root: Path, active_key: bytes) -> tuple[DetachedHMACSigner, ...]:
    if not environ.get("JARVIS_AUDIT_KEY"):
        return ()
    signers: list[DetachedHMACSigner] = []
    seen = {active_key}
    for path in signing_key_paths(data_root / "security" / "intent_log.json", environ):
        try:
            raw = path.read_text(encoding="utf-8").strip().encode("utf-8")
        except OSError:
            continue
        if not raw or raw in seen:
            continue
        seen.add(raw)
        signers.append(DetachedHMACSigner(lambda payload, k=raw: sign_with_key(k, payload)))
    return tuple(signers)


def _start_up(
    data_root: Path,
    target: str,
    key: bytes,
    read: Callable[[bytes], str],
    legacy_signers: tuple[DetachedHMACSigner, ...] = (),
) -> tuple[_Rehearsal, bool]:
    """The queue started on a copy, and whether its signed record is whole. A running hub
    moves the head file and the database one after the other, so a mismatch is read again."""
    signer = DetachedHMACSigner(lambda payload: sign_with_key(key, payload))
    store = FileMediationHeadStore(data_root / "security" / "task_mediation_head.json")
    for attempt in range(3):
        if attempt:
            time.sleep(0.05)
        copy = _copy_in_memory(data_root / "autonomy.db", read)
        try:
            held = [store.load()]
        except Exception:  # noqa: BLE001 — absent or not a head: the store reads both as none
            held = [None]

        def move(expected, replacement, held=held) -> bool:
            if held[0] != expected:
                return False
            held[0] = replacement
            return True

        queue = _Rehearsal(copy or sqlite3.connect(":memory:", check_same_thread=False),
                           mediation_mode=target, mediation_signer=signer,
                           mediation_legacy_signers=legacy_signers,
                           mediation_head_anchor=MonotonicHeadAnchor(lambda held=held: held[0], move))
        try:
            queue.initialize()
        except sqlite3.Error as exc:
            raise _NotReadable(f"{data_root / 'autonomy.db'} is damaged ({type(exc).__name__})") from exc
        whole = queue.verified_mediation_stats()["valid"] is True
        if whole:
            break
    return queue, whole


def _job_kinds(data_root: Path, read: Callable[[bytes], str]) -> dict[str, str]:
    """``{kind: who asks}`` for the enabled scheduled jobs that queue a task."""
    copy = _copy_in_memory(data_root / "autonomy" / "jobs.db", read)
    if copy is None:
        return {}
    with closing(copy):
        try:
            rows = copy.execute("SELECT name, action FROM jobs WHERE enabled=1 ORDER BY id").fetchall()
        except sqlite3.Error as exc:
            raise _NotReadable(f"{data_root / 'autonomy' / 'jobs.db'} is damaged ({type(exc).__name__})") from exc
    kinds: dict[str, str] = {}
    for name, text in rows:
        try:
            action = json.loads(text)
        except (TypeError, ValueError):
            continue
        if isinstance(action, dict) and action.get("type") == "task" and action.get("kind"):
            kinds.setdefault(str(action["kind"]), f"the scheduled job '{_plain(name)}'")
    return kinds


def _plain(text: object) -> str:
    """A stored name as one short printable piece: a job or a kind can hold anything."""
    shown = "".join(ch if ch.isprintable() else " " for ch in str(text))
    return shown if len(shown) <= 80 else shown[:79] + "…"


def _counted(kinds: Iterable[str]) -> str:
    kinds = [_plain(kind) for kind in kinds]
    names = sorted(set(kinds), key=lambda kind: (-kinds.count(kind), kind))
    text = ", ".join(f"{kinds.count(kind)} {kind}" for kind in names[:6])
    return text + (f" and {len(names) - 6} more kinds" if len(names) > 6 else "")


def preflight(environ: Mapping[str, str], data_root: Path) -> Preflight:
    """What the hub would meet, started with *environ* (names in their ``JARVIS_`` spelling,
    the ``.env`` files already laid under it) on *data_root*."""
    mode = str(environ.get("JARVIS_TASK_MEDIATION") or "").strip().lower() or "off"
    if mode not in MEDIATION_MODES:
        return Preflight(mode="")
    found = Preflight(mode=mode, target="enforce" if mode == "off" else mode,
                      kernel_on=truthy(environ.get("JARVIS_ACTION_KERNEL")))
    add = found.problems.append
    read = store_seal.reader(data_root, environ.get("JARVIS_SECRET_KEY") or "")
    if not found.kernel_on:
        add(Problem("kernel_off", "the Action Kernel is off, so every new task that needs a signed record "
                    "is refused", "set JARVIS_ACTION_KERNEL=1 and restart the hub"))
    found.key, found.key_source, key = _signing_key(environ, data_root)
    if found.key == "unreadable":
        add(Problem("signing_key_unreadable", f"the signing key {found.key_source} cannot be read, so the hub "
                    "would sign with a new key at each start", "let the account that runs the hub read that file"))
    elif found.key == "empty":
        add(Problem("signing_key_empty", f"the signing key {found.key_source} is empty, so anyone could sign",
                    "put the key back from a backup; if there never was one, delete the empty file and "
                    "start the hub, which makes a new key"))
    head_file = data_root / "security" / "task_mediation_head.json"
    head_store = FileMediationHeadStore(head_file)
    try:
        head_store.load()
        found.head = "present"
    except FileNotFoundError:
        found.head = "none_yet"
    except Exception:  # noqa: BLE001 — not readable, not JSON, or not a head
        found.head = "unreadable"
    asked = dict.fromkeys(sorted(PRODUCER_KINDS), "the hub itself")
    try:
        asked.update(_job_kinds(data_root, read))
    except _NotReadable as exc:
        add(Problem("jobs_not_checked", f"scheduled jobs were not checked: {exc}", "repair it, then run this again"))
    whole = False
    try:
        # With no key to read, any key shows what an unsigned row meets.
        legacy = _legacy_file_signers(environ, data_root, key) if key is not None else ()
        queue, whole = _start_up(data_root, found.target, b"no key yet" if key is None else key, read, legacy)
    except _NotReadable as exc:
        add(Problem("queue_not_checked", f"waiting tasks were not checked: {exc}", "repair it, then run this again"))
        queue = _Rehearsal(None, mediation_mode=found.target)      # it still knows the kinds
    else:
        found.kinds_seen = queue.recent_kinds()
    found.judged = whole
    with closing(queue):
        if whole:       # otherwise every row is refused, for the one reason named below
            found.set_aside = queue.noted_at_start()
            found.waiting = queue.noted_once_approved()
        for kind in found.kinds_seen:
            asked.setdefault(kind, f"a task of the last {RECENT_DAYS} days")
        for kind, who in asked.items():
            if queue.classify_mediation(kind) is not None:
                continue
            if kind.startswith("toolrpc."):
                found.server_tools.append(_plain(kind.removeprefix("toolrpc.")))
            else:
                found.refused_kinds[_plain(kind)] = who
    if not head_store.accessible():
        add(Problem("head_no_access", f"this account cannot read and replace the head file {head_file}, which changes "
                    "with every signed record, so a hub it runs refuses every task that needs one",
                    f"give the account that runs the hub read and write access to {head_file.parent} and the files in it"))
    elif not whole and found.head == "unreadable":
        add(Problem("head_unreadable", f"the head file {head_file} cannot be read, so every task that needs a "
                    "signed record is refused",
                    "put the whole data folder back from a backup: that file and autonomy.db belong together"))
    elif not whole and found.key != "unreadable" and not any(p.code == "queue_not_checked" for p in found.problems):
        add(Problem("record_broken", "the signed record in autonomy.db does not match its head file and the "
                    "signing key read here, so every task that needs a signed record is refused",
                    "run this with the environment the hub has (JARVIS_AUDIT_KEY, JARVIS_KEY_DIR); if it says "
                    "the same, put the data folder and the key back from one backup"))
    if found.set_aside:
        add(Problem("older_tasks", f"tasks without a valid signed record would be set aside at the start and never "
                    f"run: {_counted(found.set_aside)}", "let them finish or reject them first, or ask again afterwards"))
    if found.waiting:
        add(Problem("older_cards", f"cards waiting for you could not run after a yes: {_counted(found.waiting)}",
                    "answer them first, or reject them and ask again afterwards"))
    if found.refused_kinds:
        named = "; ".join(f"{kind} ({who})" for kind, who in list(found.refused_kinds.items())[:6])
        more = len(found.refused_kinds) - 6
        add(Problem("refused_kinds", f"requests of a kind the hub cannot sign would be refused: {named}"
                    + (f"; and {more} more" if more > 0 else ""),
                    "give a scheduled job one of the kinds the hub knows (such as summarize or reminder); a kind "
                    "the hub itself asks for needs a fix in Nerva, so keep the mode off and report it"))
    return found
