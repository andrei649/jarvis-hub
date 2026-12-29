"""A copy of a profile to try things on, in which nothing starts or sends by itself (SW-05).

``nerva backup restore-clone ARCHIVE --profile NAME`` unpacks an archive the way ``nerva
profile import`` does (``profile_lifecycle``: a new name only, built in a hidden folder, one
rename at the end) and changes the copy before it gets its name. The rule about jobs is the one
of the shared profile file (``profile_bundle_import``): a definition travels and arrives
paused, what the original had in hand stays with the original. Here every other thing that
recurs or was already decided is held the same way, because the copy is a whole profile.

What is left out is what reaches people as the owner: the channels' keys and addresses, the
owner's chat, and the account sign-ins, whose refresh in a second hub can end the first one's.
Model keys stay, or no job could be tried. A path into the original's own folder is changed to
the same path in the copy, so a job that is tried does not write there. The report names
things and never shows a value.
"""
from __future__ import annotations

import io
import json
import os
import re
import shutil
import sqlite3
import time
from collections.abc import Iterator, Mapping
from contextlib import closing, contextmanager, suppress
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from unittest.mock import patch
from urllib.parse import quote

from agents.core import backup, profile_lifecycle
from agents.core.env_config import resolve_spellings
from agents.core.local_profiles import DESCRIPTION_FILE
from agents.core.persistence.json_store import atomic_write_json

REASON = "copied for a trial"

#: Names of keys, addresses and people of a channel, in ``.env``, in the stored keys and in a
#: password manager's list. The platforms Nerva no longer speaks to are still in old files.
_CHANNEL = re.compile(
    r"(?<![A-Za-z])(?:TELEGRAM|DISCORD|SLACK|WHATSAPP|SIGNAL|MATRIX|MATTERMOST|NTFY|PUSHOVER|TWILIO|SMS|SMTP|IMAP|"
    r"EMAIL|GMAIL|POSTIZ|ROOM_PEERS|AUTONOMY_OWNER)(?![A-Za-z])", re.I)
_COMPANY_MODE = re.compile(r"(?:JARVIS|NERVA)_COMPANY_MODE\Z")
_ASSIGNED = re.compile(r"([A-Za-z_][A-Za-z0-9_]*)\s*=")
_SETTINGS = {
    ("autonomy", "owner_chat_id"): "the owner's chat", ("autonomy", "owner_user_ids"): "the owner's channel ids",
    ("channels", "directory"): "the named chats", ("channels", "config"): "the channels' settings",
    ("channels", "inbound_rules"): "who is answered in each chat, and when",
    ("plugins", "twilio_account_sid"): "the SMS account", ("plugins", "twilio_auth_token"): "the SMS account",
    ("plugins", "twilio_from_number"): "the SMS account",
}
#: Switches that start work on a schedule of the hub's own.
_SWITCHES = {("llm", "kanban_dispatch"): "the board's worker", ("autonomy", "tech_scout_enabled"): "the tech scout"}
_FILES = {
    "sender_pairing.json": "who may write to it",
    "channel_routes.sqlite": "its channel conversations",
    "channel_reliability.db": "what it sent to channels",
    "channel_inbox.json": "messages that came through channels",
    "voice_modes.json": "voice choices per chat",
    "turn_progress.json": "progress choices per chat",
    "workflows/pending.json": "workflow runs that waited for their turn",
    "room_peers_keys.json": "its rooms' keys to other hubs",
    "tokens": "account sign-ins: sign in again in the copy",
    "security/nous-auth.sqlite3": "the Nous sign-in",
    "security/chatgpt-plan.sqlite3": "the ChatGPT sign-in",
    # An unfinished one would make the copy's first start roll this checkout back.
    "update": "update receipts, which belong to the hub that was updated",
}


@dataclass
class Report:
    paused: list[str] = field(default_factory=list)
    left_out: list[str] = field(default_factory=list)
    moved: list[str] = field(default_factory=list)
    #: What the administrator's file gives every profile, this one too.
    still_there: list[str] = field(default_factory=list)
    #: The original is the default profile and its hub's ``.env`` was not in its folder.
    env_outside: bool = False


def restore(environ: Mapping[str, str], archive: str, name: str) -> dict:
    """Unpack *archive* (a name ``nerva backup list`` shows, or a path) as the new profile *name*."""
    from agents.core.managed_scope import env_pins
    from agents.core.paths import data_root, install_root, profiles_root

    own = backup.resolve_backup_arg(archive, str(backup.default_backup_dir(data_root(environ))))
    report = Report(still_there=sorted(key for key in env_pins(strict=False) if _CHANNEL.search(key)))

    def adapt(root: Path) -> None:
        try:
            moved = _Paths(root, profiles_root(install_root(environ)) / name)
            report.env_outside = not moved.of_named_profile and not (root / ".env").is_file()
            with _own_keys(root):
                _hold(root, report, moved)
                atomic_write_json(root / DESCRIPTION_FILE, {"description": f"trial copy, made from {source.name}"[:200]})
                profile_lifecycle.record_in(root, "profile_cloned",
                                            f"profile {name}: a trial copy, {len(report.paused)} item(s) paused")
        except (sqlite3.Error, ValueError, backup.SecretStoreError) as exc:
            raise profile_lifecycle.ProfileFailed(f"the copy could not be made safe, so none was made: {exc}") from exc

    source = own or Path(archive)
    # A plain archive says nothing about who made it: only one in this profile's own backups counts.
    done = profile_lifecycle.import_archive(environ, source, name, adapt=adapt, plain=own is not None)
    return {**done, "archive": source.name, "reason": REASON, "paused": report.paused, "left_out": report.left_out,
            "moved": report.moved, "still_there": report.still_there, "env_outside": report.env_outside}


class _Paths:
    """Text that names a place inside the original, changed to the same place in the copy."""

    def __init__(self, root: Path, home: Path) -> None:
        old = str(json.loads((root / backup._MANIFEST_NAME).read_text(encoding="utf-8")).get("source_root") or "")
        folders = re.split(r"[\\/]+", old.rstrip("\\/"))          # <installation>-profiles/<name>, on any system
        self.of_named_profile = len(folders) > 1 and folders[-2].casefold().endswith("-profiles")
        spelled = {old: str(home), json.dumps(old)[1:-1]: json.dumps(str(home))[1:-1], old.replace("\\", "/"): home.as_posix()}
        # A folder whose name only starts like it (.../work-2, the profiles beside the default one) is another.
        self._changes = [(re.compile(rf"(?<![\w.-]){re.escape(before)}(?![\w-])"), after)
                         for before, after in spelled.items() if len(old) > 1]

    def __call__(self, text: str) -> str:
        for pattern, after in self._changes:
            text = pattern.sub(lambda _found, after=after: after, text)
        return text


def _hold(root: Path, report: Report, moved: _Paths) -> None:
    _jobs(root, report, moved)
    _tasks(root, report)
    _company(root, report)
    _conversations(root, report)
    _agent_heartbeats(root, report)
    _hooks(root, report)
    _outbound_webhooks(root, report)
    values = _Values()
    if report.env_outside:                       # the command has loaded that file (backup.load_hub_keys)
        for key, value in os.environ.items():
            if _CHANNEL.search(key):
                values.add(value)
    _settings_of_channels(root, report, values)
    _env_files(root, report, values, moved)
    _stored_keys(root, report, values)
    _other_settings(root, report, values, moved)
    _workspace(root, report)
    _board_subscriptions(root, report)
    for relative, what in _FILES.items():
        path = root / relative
        if path.is_dir():
            if any(path.iterdir()):
                report.left_out.append(f"{relative} ({what})")
            shutil.rmtree(path)
        elif path.exists():
            path.unlink()
            report.left_out.append(f"{relative} ({what})")


# ── what runs by itself ──────────────────────────────────────────────────────

@contextmanager
def _database(path: Path) -> Iterator[sqlite3.Connection | None]:
    if not path.is_file():
        yield None
        return
    with closing(sqlite3.connect(path)) as conn:
        conn.execute("PRAGMA secure_delete=ON")
        with conn:
            yield conn


def _has(conn: sqlite3.Connection, table: str) -> bool:
    return conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone() is not None


def _count(number: int, one: str, several: str) -> str:
    return f"{number} {one if number == 1 else several}"


def _jobs(root: Path, report: Report, moved: _Paths) -> None:
    from agents.core.autonomy.jobs import JobStore, utc_now

    path = root / "autonomy" / "jobs.db"
    if not path.is_file():
        return
    store = JobStore(path)                      # brings an older file up to date first
    try:
        for job in store.list():
            was = (f"it was paused already ({job.paused_reason})" if job.paused_reason
                   else job.schedule_text if job.enabled else "it was switched off already")
            store.pause(job.id, REASON)
            report.paused.append(f"job {job.name} ({job.id}): {was}")
        store._conn.execute("PRAGMA secure_delete=ON")
        with store._lock, store._conn as conn:
            for ident, action, options in conn.execute("SELECT id, action, options FROM jobs").fetchall():
                now = (moved(action), moved(options))
                if now != (action, options):         # any write of these starts a page monitor over
                    conn.execute("UPDATE jobs SET action=?, options=? WHERE id=?", (*now, ident))
                    report.moved.append(f"job {ident}")
            unsent = conn.execute("SELECT count(*) FROM job_held WHERE id NOT IN (SELECT held_id FROM job_deliveries "
                                  "WHERE held_id IS NOT NULL AND status='held')").fetchone()[0]
            conn.execute("DELETE FROM job_held")
            unsent += conn.execute("DELETE FROM job_deliveries WHERE status NOT IN ('sent','acknowledged')").rowcount
            conn.execute("UPDATE jobs SET last_delivery_status=NULL WHERE last_delivery_status='held'")
            if _has(conn, "job_media_receipts"):
                unsent += conn.execute("DELETE FROM job_media_receipts WHERE status NOT IN "
                                       "('sent','failed','discarded')").rowcount
            if _has(conn, "job_media_bindings"):
                bound = conn.execute("DELETE FROM job_media_bindings").rowcount
                if bound:
                    report.left_out.append("the chat of " + _count(bound, "job", "jobs")
                                           + " with attachments: save each again to send them")
            asked = conn.execute("UPDATE job_requests SET status='cancelled', reason=? "
                                 "WHERE status IN ('queued','running','waiting')", (REASON,)).rowcount
            conn.execute("UPDATE job_runs SET status='skipped', finished_at=?, summary=? WHERE status='pending'",
                         (utc_now(), REASON))
            conn.execute("DELETE FROM job_direct_attempts")
            conn.execute("UPDATE job_script_attempts SET state='failed' WHERE state NOT IN ('done','failed')")
    finally:
        store.close()
    if unsent:
        report.left_out.append(_count(unsent, "held or unfinished delivery", "held or unfinished deliveries"))
    if asked:
        report.left_out.append(_count(asked, "job run that was asked for", "job runs that were asked for"))


def _tasks(root: Path, report: Report) -> None:
    from agents.core.autonomy.queue import TERMINAL

    ended = sorted(status.value for status in TERMINAL)
    now = datetime.now(UTC).isoformat()
    with _database(root / "autonomy.db") as conn:
        if conn is None:
            return
        if _has(conn, "tasks"):
            marks = ",".join("?" * len(ended))
            closed = conn.execute(
                "UPDATE tasks SET status='rejected', decided_by='trial-copy', decision=?, updated_at=? "
                f"WHERE status NOT IN ({marks})", (REASON, now, *ended)).rowcount  # nosec B608 - only placeholders
            if closed:
                report.left_out.append(_count(closed, "open task", "open tasks") + " (closed in the copy)")
        if _has(conn, "subagent_delegations"):
            conn.execute("UPDATE subagent_delegations SET status='stopped', finished_at=? "
                         "WHERE status IN ('running', 'waiting')",
                         (time.time(),))
            conn.execute("UPDATE subagent_delegations SET delivered_at=?, delivered_to=? WHERE delivered_at IS NULL",
                         (time.time(), REASON))


def _company(root: Path, report: Report) -> None:
    from agents.core.autonomy.work_runs import TERMINAL_STATUSES

    with _database(root / "work_runs.db") as conn:
        if conn is None or not _has(conn, "runs"):
            return
        marks = ",".join("?" * len(TERMINAL_STATUSES))
        stopped = conn.execute(
            f"UPDATE runs SET status='stopped', stop_reason=?, updated_at=? WHERE status NOT IN ({marks})",  # nosec B608
            (REASON, time.time(), *TERMINAL_STATUSES)).rowcount
    if stopped:
        report.left_out.append(_count(stopped, "company run", "company runs") + " (stopped in the copy)")


def _conversations(root: Path, report: Report) -> None:
    """``/loop``, the recurring instruction and the background turn of a conversation."""
    path = root / "sessions" / "session_meta.json"
    if path.is_file():
        rows = json.loads(path.read_text(encoding="utf-8"))
        for key, raw in rows.items() if isinstance(rows, dict) else ():
            state = json.loads(raw) if key.startswith("loop:") and raw else None
            if isinstance(state, dict) and state.get("status", "active") == "active":
                rows[key] = json.dumps({**state, "status": "paused", "paused_reason": REASON, "awaiting_response": False})
                report.paused.append(f"loop of conversation {key.removeprefix('loop:')}")
        atomic_write_json(path, rows)
    with _database(root / "checkpoints" / "checkpoints.db") as conn:
        if conn is None:
            return
        if _has(conn, "session_heartbeats"):
            for (sid,) in conn.execute("SELECT session_id FROM session_heartbeats WHERE "
                                       "json_extract(state,'$.status') IN ('active','running')").fetchall():
                conn.execute("UPDATE session_heartbeats SET state=json_set(state,'$.status','paused','$.reason',?,"
                             "'$.next_at',NULL) WHERE session_id=?", (REASON, sid))
                report.paused.append(f"recurring instruction of conversation {sid}")
        columns = {row[1] for row in conn.execute("PRAGMA table_info(session_history_instances)")}
        if "background_task" in columns:
            ended = conn.execute(
                "UPDATE session_history_instances SET background_task=json_remove(json_set(background_task,"
                "'$.status','cancelled','$.reason',?),'$.prompt','$.route') "
                "WHERE json_extract(background_task,'$.status') IN ('queued','running')", (REASON,)).rowcount
            if ended:
                report.left_out.append(_count(ended, "background turn", "background turns"))


def _agent_heartbeats(root: Path, report: Report) -> None:
    """The agents' own schedules ship with Nerva, so the copy says off for each of them: a
    profile's ``souls/<agent>/HEARTBEAT.local.md`` wins over the shipped file and ``agents.yaml``."""
    from agents.core.heartbeat import HeartbeatScheduler
    from agents.core.paths import app_root

    souls = root / "souls"
    shipped = app_root() / "agents"
    names = sorted(path.parent.name for path in shipped.glob("*/SOUL.md") if not path.parent.name.startswith("_"))
    reader = HeartbeatScheduler(str(shipped))
    for name in names:
        mine = souls / name / "HEARTBEAT.local.md"
        standard = next((path for path in (mine, shipped / name / "HEARTBEAT.md") if path.is_file()), None)
        found = None
        with suppress(ValueError):                   # half written: the hub cannot read its name either
            found = reader._parse_heartbeat(standard) if standard else None
        agent = str((found if isinstance(found, dict) else {}).get("agent") or name)
        mine.parent.mkdir(parents=True, exist_ok=True)
        note = "Delete this file to have this agent's schedule back."
        if mine.exists():
            os.replace(mine, mine.with_name("HEARTBEAT.before-trial.md"))
            note = "To have this agent's schedule back, put HEARTBEAT.before-trial.md in the place of this file."
        mine.write_text(f"---\nagent: {json.dumps(agent)}\nenabled: false\n---\n\n{REASON}. {note}\n", encoding="utf-8")
    report.paused.append("the agents' own schedules (souls/<agent>/HEARTBEAT.local.md)")


def _hooks(root: Path, report: Report) -> None:
    path = root / "hooks" / "hooks.json"
    if not path.is_file():
        return
    data = json.loads(path.read_text(encoding="utf-8"))
    rows = data.get("hooks") if isinstance(data, dict) else None
    active = [row for row in rows if isinstance(row, dict) and row.get("status") == "active"] \
        if isinstance(rows, list) else []
    for row in active:
        row["status"] = "disabled"
        report.paused.append(f"hook {row.get('id')} on {row.get('event')}")
    if active:
        atomic_write_json(path, data)


def _outbound_webhooks(root: Path, report: Report) -> None:
    """H409: the owner's receivers hear the original. The copy keeps the addresses, switched off,
    and gives up what still waited to be sent."""
    from agents.core.outbound_webhooks import DB_NAME

    with _database(root / DB_NAME) as conn:
        if conn is None or not _has(conn, "subscribers"):
            return
        held = conn.execute("UPDATE subscribers SET enabled=0 WHERE enabled=1").rowcount
        conn.execute("DELETE FROM deliveries WHERE state='waiting'")
        if held:
            report.paused.append(_count(held, "outbound webhook", "outbound webhooks"))


# ── what reaches people ──────────────────────────────────────────────────────

@contextmanager
def _own_keys(root: Path) -> Iterator[None]:
    """Read the copy's stores with the keys its own ``.env`` names, as its hub will."""
    from dotenv import dotenv_values

    path = root / ".env"
    held = dotenv_values(path, interpolate=False, encoding="utf-8") if path.is_file() else {}
    named = {name: resolve_spellings(held, name)[0] for name in ("JARVIS_SECRET_KEY", "JARVIS_AUDIT_KEY")}
    with patch.dict(os.environ, {name: value for name, value in named.items() if value}):
        yield


class _Values:
    """The keys, addresses and ids taken out, to find where else they stand."""

    def __init__(self) -> None:
        self._found: set[str] = set()

    def add(self, text: str | None) -> None:
        for value in re.split(r"[,;\s\"'\[\]{}]+", text or ""):
            if len(value) >= 6 and any(ch.isdigit() for ch in value):       # not a word such as "true"
                self._found |= {value, quote(value, safe="")}

    def in_(self, text: str) -> bool:
        # A long value is one wherever it stands, a short number only as a word of its own.
        return any(value in text if len(value) >= 16 else re.search(rf"(?<!\w){re.escape(value)}(?!\w)", text)
                   for value in self._found)


def _env_files(root: Path, report: Report, values: _Values, moved: _Paths) -> None:
    """Take the channels' lines out of ``.env`` and its copies, commented ones too, and any
    other line that repeats one of their values. Every other byte stays as it was, but for a
    path into the original's folder."""
    from dotenv.parser import parse_stream

    files = {}
    for path in sorted(root.glob(".env*")):
        if path.is_file():
            with path.open(encoding="utf-8", newline="") as source:
                files[path] = list(parse_stream(io.StringIO(source.read(), newline="")))
    channel = _CHANNEL.search
    for binding in (row for bindings in files.values() for row in bindings):
        if binding.key and channel(binding.key):
            values.add(binding.value)
    for path, bindings in files.items():
        kept = []
        for binding in bindings:
            text = binding.original.string
            named = [binding.key] if binding.key else _ASSIGNED.findall(text)
            if any(channel(name) or _COMPANY_MODE.match(name) for name in named) or values.in_(text):
                if binding.key:
                    report.left_out.append(f"{binding.key} in {path.name}")
                continue
            kept.append(moved(text))
            if kept[-1] != text and binding.key:
                report.moved.append(f"{binding.key} in {path.name}")
        after = "".join(kept)
        if after != "".join(binding.original.string for binding in bindings):
            with path.open("w", encoding="utf-8", newline="") as out:
                out.write(after)


def _stored_keys(root: Path, report: Report, values: _Values) -> None:
    """The channels' keys in the encrypted store, and what a password manager gives for them."""
    from agents.core.integration_keys import KEY_PREFIX
    from agents.core.security.secret_sources import registry

    path = root / "security" / "secrets.enc"
    if not path.is_file():
        return
    store = backup.SecretStore(path)

    def opened(name: str) -> str | None:
        try:
            return store.get(name)
        except backup.SecretStoreError:
            return None                          # its own hub could not read it either

    for name in store.names():
        if not _CHANNEL.search(name):
            continue
        values.add(opened(name))
        store.delete(name)
        report.left_out.append(f"stored key {name.removeprefix(KEY_PREFIX)}")
    for name in store.names():
        value = opened(name)
        if value is not None and values.in_(value):
            store.delete(name)
            report.left_out.append(f"stored key {name.removeprefix(KEY_PREFIX)}")
        elif name.startswith(registry._CONFIG_PREFIX):
            provider = name.removeprefix(registry._CONFIG_PREFIX)
            config = _json_object(value)
            if config is None:
                store.delete(name)
                report.left_out.append(f"the {provider} key source, TELEGRAM_BOT_TOKEN included: it could not be read")
                continue
            gone = sorted(key for key in config.get("env") or {} if _CHANNEL.search(key))
            for section in ("env", "references"):
                if isinstance(config.get(section), dict):
                    config[section] = {key: row for key, row in config[section].items() if key not in gone}
            if config.pop("hub_keys", None):     # hands the hub every key it knows the name of
                gone.append("the keys it gives to the hub")
            if gone:
                store.set(name, json.dumps(config, sort_keys=True))
                report.left_out += [f"{key} from {provider}" for key in gone]


def _json_object(text: str | None) -> dict[str, Any] | None:
    try:
        value = json.loads(text) if text else None
    except ValueError:
        return None
    return value if isinstance(value, dict) else None


def _settings_of_channels(root: Path, report: Report, values: _Values) -> None:
    with _database(root / "settings.db") as conn:
        if conn is None or not _has(conn, "settings"):
            return
        held = {(row[0], row[1]): row[2] for row in conn.execute("SELECT category, key, value FROM settings")}
        for place, what in _SETTINGS.items():
            if held.get(place, '""') not in ('""', "null", "{}", "[]", ""):
                report.left_out.append(f"{'.'.join(place)} ({what})")
                values.add(held[place])
            conn.execute("DELETE FROM settings WHERE category=? AND key=?", place)     # the shipped, empty value
        for place, what in _SWITCHES.items():
            if held.get(place) == "true":
                conn.execute("UPDATE settings SET value='false' WHERE category=? AND key=?", place)
                report.paused.append(f"{what} ({'.'.join(place)})")
        # An undo, or a setting kept from an older version, would bring an address back.
        if _has(conn, "settings_resets") and conn.execute("DELETE FROM settings_resets").rowcount:
            report.left_out.append("the undo of earlier settings resets")
        if _has(conn, "settings_retired"):
            for category, key in conn.execute("SELECT category, key FROM settings_retired").fetchall():
                if category == "channels" or _CHANNEL.search(key):
                    conn.execute("DELETE FROM settings_retired WHERE category=? AND key=?", (category, key))
                    report.left_out.append(f"{category}.{key} (a setting of an older version)")


def _other_settings(root: Path, report: Report, values: _Values, moved: _Paths) -> None:
    with _database(root / "settings.db") as conn:
        if conn is None or not _has(conn, "settings"):
            return
        for category, key, value in conn.execute("SELECT category, key, value FROM settings").fetchall():
            if values.in_(value):
                conn.execute("DELETE FROM settings WHERE category=? AND key=?", (category, key))
                report.left_out.append(f"{category}.{key} (it repeats a channel's key or address)")
            elif moved(value) != value:
                conn.execute("UPDATE settings SET value=? WHERE category=? AND key=?", (moved(value), category, key))
                report.moved.append(f"{category}.{key}")


def _board_subscriptions(root: Path, report: Report) -> None:
    """Which board cards the owner's chat hears about: the original says it, not the copy too."""
    gone = 0
    for path in (root / "kanban" / "kanban.db", *(root / "kanban" / "kanban" / "boards").glob("*/kanban.db")):
        with _database(path) as conn:
            if conn is not None and _has(conn, "kanban_notify_subs"):
                gone += conn.execute("DELETE FROM kanban_notify_subs").rowcount
                if _has(conn, "nerva_board_updates"):
                    conn.execute("DELETE FROM nerva_board_updates")
    if gone:
        report.left_out.append(_count(gone, "board card's updates", "board cards' updates") + " to the owner's chat")


def _workspace(root: Path, report: Report) -> None:
    from agents.core.workspace import config, db, mailer

    folder = root / config.DATA_DIRNAME
    with _database(folder / db.DB_FILE) as conn:
        if conn is not None and _has(conn, "reports"):
            held = conn.execute("UPDATE reports SET active=0, next_run_at=NULL "
                                "WHERE active=1 AND schedule_kind!='manual'").rowcount
            if held:
                report.paused.append(_count(held, "scheduled workspace report", "scheduled workspace reports"))
            conn.execute("UPDATE report_runs SET status='failed', error=?, finished_at=? "
                         "WHERE status IN ('queued','running')", (REASON, time.time()))
            for org, raw in conn.execute("SELECT id, settings_json FROM org").fetchall():
                settings = _json_object(raw) or {}
                if settings.pop(mailer.SETTINGS_KEY, None):
                    conn.execute("UPDATE org SET settings_json=? WHERE id=?", (json.dumps(settings), org))
                    report.left_out.append("the workspace's outgoing mail")
    path = folder / mailer.STORE_FILE
    if path.is_file():
        backup.SecretStore(path).delete(mailer.CREDENTIAL_NAME)


__all__ = ["REASON", "Report", "restore"]
