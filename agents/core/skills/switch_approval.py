"""Durable, approval-bound writes to the H329 skill switches."""

from __future__ import annotations

import hashlib
import json
import logging
import sqlite3
import threading
import time
from collections.abc import Mapping

from agents.core import settings_db
from agents.core.autonomy.policy import RiskTier
from agents.core.kernel import kernel_enabled
from agents.core.permission_ledger import KIND, PermissionRequestError

from . import signing, switches

logger = logging.getLogger("jarvis.skills.switch_approval")
_REQUEST_LOCK = threading.RLock()
#: A task in one of these states applies nothing any more, so its request may be asked again.
_OVER = frozenset({"done", "failed", "rejected", "quarantined", "expired"})

_SCHEMA_BASE = """
CREATE TABLE IF NOT EXISTS skill_switch_revision (id INTEGER PRIMARY KEY CHECK(id=1), revision INTEGER NOT NULL);
INSERT OR IGNORE INTO skill_switch_revision(id, revision) VALUES (1, 0);
CREATE TABLE IF NOT EXISTS skill_switch_requests (
 task_id INTEGER PRIMARY KEY, binding TEXT NOT NULL UNIQUE, record TEXT NOT NULL,
 status TEXT NOT NULL CHECK(status IN ('pending','applied'))
);
CREATE TABLE IF NOT EXISTS skill_switch_receipts (
 task_id INTEGER PRIMARY KEY, binding TEXT NOT NULL, revision INTEGER NOT NULL,
 approver TEXT NOT NULL, grant_id TEXT NOT NULL, applied_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS skill_switch_events (
 id INTEGER PRIMARY KEY AUTOINCREMENT, action TEXT NOT NULL, task_id INTEGER,
 approver TEXT NOT NULL, binding TEXT, targets TEXT NOT NULL, channel TEXT NOT NULL,
 revision INTEGER NOT NULL, at REAL NOT NULL
);
CREATE TRIGGER IF NOT EXISTS skill_switch_insert AFTER INSERT ON settings
WHEN NEW.category='skills' AND NEW.key IN ('disabled','channel_disabled')
BEGIN UPDATE skill_switch_revision SET revision=revision+1 WHERE id=1; END;
CREATE TRIGGER IF NOT EXISTS skill_switch_update AFTER UPDATE OF value ON settings
WHEN NEW.category='skills' AND NEW.key IN ('disabled','channel_disabled')
BEGIN UPDATE skill_switch_revision SET revision=revision+1 WHERE id=1; END;
CREATE TRIGGER IF NOT EXISTS skill_switch_delete AFTER DELETE ON settings
WHEN OLD.category='skills' AND OLD.key IN ('disabled','channel_disabled')
BEGIN UPDATE skill_switch_revision SET revision=revision+1 WHERE id=1; END;
"""
#: H204: the two rows for one agent and for toolsets move the same revision.
_SCHEMA_SCOPES = """
CREATE TRIGGER IF NOT EXISTS skill_switch_scope_update AFTER UPDATE OF value ON settings
WHEN NEW.category='skills' AND NEW.key IN ('agent_disabled','toolsets_disabled')
BEGIN UPDATE skill_switch_revision SET revision=revision+1 WHERE id=1; END;
CREATE TRIGGER IF NOT EXISTS skill_switch_scope_delete AFTER DELETE ON settings
WHEN OLD.category='skills' AND OLD.key IN ('agent_disabled','toolsets_disabled')
BEGIN UPDATE skill_switch_revision SET revision=revision+1 WHERE id=1; END;
CREATE TRIGGER IF NOT EXISTS skill_switch_scope_insert AFTER INSERT ON settings
WHEN NEW.category='skills' AND NEW.key IN ('agent_disabled','toolsets_disabled')
BEGIN UPDATE skill_switch_revision SET revision=revision+1 WHERE id=1; END;
"""
_SCHEMA = _SCHEMA_BASE + _SCHEMA_SCOPES


def _connection():
    switches.preflight_persisted_rows()
    settings_db.ensure_initialized()
    conn = settings_db.get_conn()
    try:
        conn.executescript(_SCHEMA_BASE)
        switches.adopt_scope_rows(conn)
        return conn
    except BaseException:
        conn.close()
        raise


def _revision(conn) -> int:
    row = conn.execute("SELECT revision FROM skill_switch_revision WHERE id=1").fetchone()
    if row is None or not isinstance(row[0], int):
        raise settings_db.SettingsUnreadable("skill switch revision unavailable")
    return row[0]


def revision() -> int:
    conn = _connection()
    try:
        return _revision(conn)
    finally:
        conn.close()


def _skill_rows(state: dict) -> dict:
    """A skill switch state as the rows that hold it: with nothing off for one agent, that row is empty."""
    return {**state, switches.AGENT_KEY: state.get(switches.AGENT_KEY, {})}


def _write_state(conn, rows: dict) -> None:
    from agents.core.managed_scope import check_setting_write

    for key, value in rows.items():      # G1: a pinned switch is refused
        check_setting_write(switches.CATEGORY, key, value)
    for key, value in rows.items():
        result = conn.execute(
            "UPDATE settings SET value=? WHERE category=? AND key=?",
            (json.dumps(value, sort_keys=True), switches.CATEGORY, key),
        )
        if result.rowcount != 1:
            raise settings_db.SettingsUnreadable("skill switch row missing")


def _event(conn, action: str, *, task_id=None, approver: str, binding=None,
           targets: list[str], channel: str, agent: str = "") -> None:
    """One switch in the store's own record. No channel has a ``:``, so ``agent:<id>`` in that
    column is the one agent it was for."""
    conn.execute(
        "INSERT INTO skill_switch_events(action,task_id,approver,binding,targets,channel,revision,at) "
        "VALUES (?,?,?,?,?,?,?,?)",
        (action, task_id, approver, binding, json.dumps(targets), f"agent:{agent}" if agent else channel,
         _revision(conn), time.time()),
    )


def _check_scope(channel: str, agent: str) -> None:
    if channel and agent:
        raise ValueError("a switch is for one channel or one agent, not both")
    if channel and switches.clean_channel(channel) != channel:
        raise ValueError("invalid skill channel")
    if agent and switches.clean_agent(agent) != agent:
        raise ValueError("invalid agent")


def _narrow(targets: list[str], decide, rows_of, *, action: str, channel: str, agent: str, actor: str) -> dict:
    """Store a switch-off now: *decide* reads the transaction's own state, *rows_of* names what it writes."""
    _check_scope(channel, agent)
    with switches._WRITE_LOCK:
        conn = _connection()
        try:
            conn.execute("BEGIN IMMEDIATE")
            settings_db._require_readable_store()
            outcome = decide(conn)
            # Updating one row, including on a no-op, moves the durable revision.
            rows = rows_of(outcome["state"])
            _write_state(conn, rows)
            _event(conn, action, approver=actor, targets=targets, channel=channel, agent=agent)
            conn.commit()
        except BaseException:
            conn.rollback()
            raise
        finally:
            conn.close()
    settings_db._changed(switches.CATEGORY, rows)
    return outcome


def disable(skills: list, *, channel: str = "", actor: str = "owner", agent: str = "") -> dict:
    """Narrow immediately. Even a redundant disable invalidates older requests."""
    return _narrow([s.name for s in skills],
                   lambda conn: switches.plan(skills, enabled=False, channel=channel, agent=agent,
                                              now=switches.state_from_connection(conn)),
                   _skill_rows, action="disable", channel=channel, agent=agent, actor=actor)


def disable_toolsets(ids: list[str], *, agent: str = "", actor: str = "owner") -> dict:
    """H204 — withhold these toolsets from every agent, or from one, from its next call on."""
    return _narrow(list(ids), lambda conn: _plan_toolsets(conn, ids, enabled=False, agent=agent),
                   lambda state: {switches.TOOLSET_KEY: state},
                   action="toolset.disable", channel="", agent=agent, actor=actor)


def _plan_toolsets(conn, ids: list[str], *, enabled: bool, agent: str) -> dict:
    return switches.plan_toolsets(ids, enabled=enabled, agent=agent, now=switches.toolsets_from_connection(conn))


class SourceChanged(ValueError):
    """A skill's files are not the ones this hub loaded, so no approval can stand for it."""


def _target_record(skills: list) -> list[dict]:
    records = []
    for skill in sorted(skills, key=lambda item: item.name.casefold()):
        loaded = getattr(skill, "source_fingerprint", None)
        live = signing.source_snapshot(skill.path).fingerprint
        if not loaded or loaded != live:
            raise SourceChanged(f"the files of {skill.name} changed since this hub read them, so nothing was asked for: "
                                "write /reload_skills in a chat, then try again")
        records.append({"name": skill.name, "path": str(skill.path.resolve()), "fingerprint": live})
    return records


def _binding(record: dict) -> str:
    data = json.dumps(record, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(data.encode("utf-8")).hexdigest()


def _retire_grant(ledger, grant, *, reason: str) -> None:
    """A refused apply writes no receipt, so the once grant it just minted is retired here."""
    try:
        ledger.revoke(grant.id, by="skill_switch", reason=reason)
    except Exception:
        logger.warning("refused skill switch grant cleanup pending", exc_info=True)


def _is_toolset(record: dict) -> bool:
    return record.get("kind") == "toolset"


def _named_label(record: dict) -> str:
    """The card of a switch H204 added: what is left out of a long list is counted, never cut silently."""
    names = [item["name"] for item in record["targets"]]
    shown = names[:]
    while len(shown) > 1 and len(", ".join(shown)) > 220:
        shown.pop()
    listed = ", ".join(name if len(name) <= 128 else f"{name[:125]}..." for name in shown)
    if len(shown) < len(names):
        listed += f" and {len(names) - len(shown)} more (all named on the Skills page)"
    if _is_toolset(record):
        tools = [tool for item in record["targets"] for tool in item["tools"]]
        named = ", ".join(tools)
        what = f"the {'tool group' if len(names) == 1 else f'{len(names)} tool groups'} {listed}"
        what += f" ({named if len(named) <= 160 else f'{len(tools)} tools'})"
    else:
        what = f"the {'skill' if len(names) == 1 else f'{len(names)} skills'} {listed}"
    where = f"agent {record['agent']}" if record.get("agent") else record["channel"] and f"channel {record['channel']}"
    return f"Switch on {what} for {where or 'every agent'}"


def _approval_label(record: dict) -> str:
    if record.get("agent") or record.get("listed") or _is_toolset(record):
        return _named_label(record)
    display = ", ".join(item["name"] for item in record["targets"])
    if len(display) > 120:
        display = display[:117] + "..."
    label = f"Switch on {display}{' on ' + record['channel'] if record['channel'] else ' everywhere'}"
    if record["category"]:
        label += f" (category {record['category'][:40]})"
    if record.get("bundle"):
        label += f" (bundle {record['bundle'][:40]})"
    return label


def _expected_payload(record: dict, binding: str) -> dict:
    return {"kind": KIND, "surface": "skill_switch", "key": binding, "scope": "once",
            "requested_by": record["requested_by"], "reason": _approval_label(record),
            "risk_tier": int(RiskTier.EXTERNAL), "reversible": True}


def request_enable(orch, skills: list, *, channel: str = "", category: str = "",
                   requested_by: str = "owner", bundle: str = "", agent: str = "", listed: bool = False) -> dict:
    """Queue one governed, exact-target approval; do not widen the switches.

    H026: *bundle* (a bundle's slug) names the bundle the targets came from. The
    approval still binds the exact targets; the worker also refuses it when the bundle
    no longer resolves to them, as it does for a category. H204: *agent* asks for one agent
    only, and *listed* says that the owner named these skills one by one."""
    _check_scope(channel, agent)

    def read(conn):
        state = switches.state_from_connection(conn)
        return state, switches.plan(skills, enabled=True, channel=channel, agent=agent, now=state)

    def terms(changed: list[str]) -> dict:
        # A list is what the owner ticked: the card names those of it that the approval switches.
        asked = [s for s in skills if s.name in changed] if listed else skills
        # Only when given: a skill, category or bundle request keeps its binding unchanged.
        return {"targets": _target_record(asked), "channel": channel, "category": category,
                **({"bundle": bundle} if bundle else {}), **({"agent": agent} if agent else {}),
                **({"listed": True} if listed else {})}

    with _REQUEST_LOCK:
        return _request_locked(orch, read, terms, requested_by=requested_by)


def request_toolsets(orch, ids: list[str], *, agent: str = "", requested_by: str = "owner") -> dict:
    """H204 — ask to offer these toolsets again, by the same approval, which is
    bound to the tools of each: once a group holds others, the approval does not count."""
    from agents.core.job_toolsets import CATALOG

    _check_scope("", agent)

    def read(conn):
        outcome = _plan_toolsets(conn, ids, enabled=True, agent=agent)
        return outcome["before"], outcome

    def terms(changed: list[str]) -> dict:
        return {"kind": "toolset",
                "targets": [{"name": name, "tools": list(CATALOG[name])} for name in sorted(changed)],
                "channel": "", "category": "", **({"agent": agent} if agent else {})}

    with _REQUEST_LOCK:
        return _request_locked(orch, read, terms, requested_by=requested_by)


def _request_locked(orch, read, terms, *, requested_by: str) -> dict:
    ledger = getattr(orch, "permission_ledger", None)
    worker = getattr(orch, "autonomy", None)
    conn = _connection()
    try:
        # SQLite's read transaction pins the switch rows and revision to one snapshot.
        conn.execute("BEGIN")
        state, outcome = read(conn)
        if not outcome["changed"]:
            conn.rollback()
            return {**outcome, "status": "unchanged"}
        if (not kernel_enabled() or ledger is None or getattr(ledger, "_authorizer", None) is None
                or worker is None or not callable(getattr(worker, "govern_enqueue", None))):
            raise PermissionRequestError("skill switch approval intake or Action Kernel unavailable")
        record = {**terms(outcome["changed"]), "revision": _revision(conn), "requested_by": requested_by}
        conn.rollback()
        binding = _binding(record)
        prior = conn.execute("SELECT task_id FROM skill_switch_requests WHERE binding=? AND status='pending'",
                             (binding,)).fetchone()
        task_queue = getattr(worker, "queue", None)
        if prior is not None and callable(getattr(task_queue, "get", None)):
            existing_task = task_queue.get(prior["task_id"])
            if existing_task is None or getattr(existing_task, "status", None) in _OVER:
                conn.execute("DELETE FROM skill_switch_requests WHERE task_id=? AND status='pending'",
                             (prior["task_id"],))
                conn.commit()
                prior = None
            elif (getattr(existing_task, "kind", None) != KIND
                  or not isinstance(getattr(existing_task, "payload", None), Mapping)
                  or dict(existing_task.payload) != _expected_payload(record, binding)
                  or getattr(existing_task, "title", None) != _approval_label(record)
                  or getattr(existing_task, "agent", None) != "jarvis"):
                raise PermissionRequestError("pending approval task binding mismatch")
        if prior is not None:
            return {**outcome, "status": "pending", "task_id": prior["task_id"],
                    "changed": [], "pending": outcome["changed"], "state": state}
        label = _approval_label(record)
        task_id = ledger.request("skill_switch", binding, "once", requested_by,
                                 worker.govern_enqueue, title=label, reason=label)
        if not isinstance(task_id, int) or isinstance(task_id, bool) or task_id <= 0:
            raise PermissionRequestError("approval intake did not return a durable task")
        conn.execute("BEGIN IMMEDIATE")
        try:
            conn.execute("INSERT INTO skill_switch_requests(task_id,binding,record,status) VALUES (?,?,?,'pending')",
                         (task_id, binding, json.dumps(record, sort_keys=True)))
            conn.commit()
        except sqlite3.IntegrityError:
            conn.rollback()
            # Another process won. The newly queued task has no request row and
            # cannot pass apply_approved; surface the original pending task.
            prior = conn.execute("SELECT task_id FROM skill_switch_requests WHERE binding=? AND status='pending'",
                                 (binding,)).fetchone()
            if prior is None:
                raise
            task_id = prior["task_id"]
        return {**outcome, "status": "pending", "task_id": task_id,
                "changed": [], "pending": outcome["changed"], "state": state}
    except BaseException:
        conn.rollback()
        raise
    finally:
        conn.close()


def waiting(orch) -> list[dict]:
    """H204 — the switches that wait for the owner's yes, each with everything it names."""
    queue = getattr(getattr(orch, "autonomy", None), "queue", None)
    get = getattr(queue, "get", None)
    if not callable(get):
        return []
    conn = _connection()
    try:
        rows = conn.execute("SELECT task_id, record FROM skill_switch_requests WHERE status='pending' "
                            "ORDER BY task_id DESC LIMIT 50").fetchall()
        now = _revision(conn)
    finally:
        conn.close()
    out = []
    for row in rows:
        task, record = get(row["task_id"]), json.loads(row["record"])
        if getattr(task, "status", None) in {None, *_OVER}:
            continue
        out.append({"task_id": row["task_id"], "kind": "toolset" if _is_toolset(record) else "skill",
                    "names": [item["name"] for item in record["targets"]], "agent": record.get("agent") or None,
                    "channel": record["channel"] or None,
                    # A switch that changed since makes the approval refuse: say so before it is given.
                    "stale": record["revision"] != now})
    return out


def _still_the_targets(record: dict, loader) -> tuple[list, str]:
    """``(targets, "")`` while what was approved is what is installed, else ``([], why)``."""
    if _is_toolset(record):
        from agents.core.job_toolsets import CATALOG

        same = all(list(CATALOG.get(item["name"], ())) == item["tools"] for item in record["targets"])
        return ([item["name"] for item in record["targets"]], "") if same else ([], "stale_toolset")
    current = []
    for target in record["targets"]:
        skill = loader.skills.get(target["name"])
        if (skill is None or str(skill.path.resolve()) != target["path"]
                or getattr(skill, "source_fingerprint", None) != target["fingerprint"]
                or signing.source_snapshot(skill.path).fingerprint != target["fingerprint"]):
            return [], "stale_skill_source"
        current.append(skill)
    return current, ""


async def apply_approved(task, *, ledger, loader, usage=None, intent_log=None) -> dict:
    """Apply one human-approved request with attribution in the same settings commit."""
    payload = getattr(task, "payload", None)
    task_id = getattr(task, "id", None)
    if (getattr(task, "kind", None) != KIND or not isinstance(payload, Mapping)
            or payload.get("surface") != "skill_switch" or payload.get("scope") != "once"
            or not isinstance(task_id, int) or isinstance(task_id, bool)):
        return {"status": "refused", "reason": "task_binding_mismatch"}
    if not kernel_enabled() or getattr(ledger, "_authorizer", None) is None:
        return {"status": "refused", "reason": "kernel_unavailable"}
    conn = _connection()
    try:
        row = conn.execute("SELECT * FROM skill_switch_requests WHERE task_id=?", (task_id,)).fetchone()
        if row is not None and row["status"] == "applied" and row["binding"] == payload.get("key"):
            receipt = conn.execute("SELECT grant_id FROM skill_switch_receipts WHERE task_id=? AND binding=?",
                                   (task_id, row["binding"])).fetchone()
            if receipt is not None:
                try:
                    ledger.consume_skill_switch_grant(receipt["grant_id"], task_id=task_id, binding=row["binding"])
                except Exception:
                    logger.warning("approved skill switch grant cleanup pending", exc_info=True)
            return {"status": "refused", "reason": "task_already_applied"}
        if row is None or row["status"] != "pending" or row["binding"] != payload.get("key"):
            return {"status": "refused", "reason": "task_binding_mismatch"}
        record = json.loads(row["record"])
        if (_binding(record) != row["binding"] or dict(payload) != _expected_payload(record, row["binding"])
                or getattr(task, "title", None) != _approval_label(record)
                or getattr(task, "agent", None) != "jarvis"):
            return {"status": "refused", "reason": "task_binding_mismatch"}
        grant_result = await ledger.apply_grant(task)
        if grant_result.get("status") != "ok" or grant_result.get("grant_status") != "active":
            return {"status": "refused", "reason": grant_result.get("reason", "grant_not_active")}
        grant = ledger.get(grant_result["grant_id"])
        if (grant is None or grant.task_id != task_id or grant.scope != "once"
                or grant.key != row["binding"] or grant.surface != "skill_switch"
                or not grant.granted_by):
            return {"status": "refused", "reason": "task_binding_mismatch"}
        with switches._WRITE_LOCK:
            conn.execute("BEGIN IMMEDIATE")
            settings_db._require_readable_store()
            fresh = conn.execute("SELECT * FROM skill_switch_requests WHERE task_id=?", (task_id,)).fetchone()
            if (fresh is None or fresh["status"] != "pending" or fresh["binding"] != row["binding"]
                    or fresh["record"] != row["record"] or _revision(conn) != record["revision"]):
                conn.rollback()
                _retire_grant(ledger, grant, reason="stale_switch_request")
                return {"status": "refused", "reason": "stale_switch_request"}
            current, stale = _still_the_targets(record, loader)
            if stale:
                conn.rollback()
                _retire_grant(ledger, grant, reason=stale)
                return {"status": "refused", "reason": stale}
            if record["category"]:
                from agents.core.routers.skills import _skill_category

                current_members = {s.name for s in loader.skills.values()
                                   if _skill_category(s).casefold() == record["category"].casefold()}
                if current_members != {s.name for s in current}:
                    conn.rollback()
                    _retire_grant(ledger, grant, reason="stale_skill_category")
                    return {"status": "refused", "reason": "stale_skill_category"}
            if record.get("bundle"):
                from . import bundles

                named = bundles.get(record["bundle"])
                members = ({s.name for s in bundles.resolve(named.skills, loader.skills.values())[0]}
                           if named is not None else None)
                if members != {s.name for s in current}:
                    conn.rollback()
                    _retire_grant(ledger, grant, reason="stale_skill_bundle")
                    return {"status": "refused", "reason": "stale_skill_bundle"}
            toolset, agent = _is_toolset(record), record.get("agent", "")
            if toolset:
                outcome = _plan_toolsets(conn, current, enabled=True, agent=agent)
                rows = {switches.TOOLSET_KEY: outcome["state"]}
            else:
                outcome = switches.plan(current, enabled=True, channel=record["channel"], agent=agent,
                                        now=switches.state_from_connection(conn))
                rows = _skill_rows(outcome["state"])
            _write_state(conn, rows)
            conn.execute("UPDATE skill_switch_requests SET status='applied' WHERE task_id=?", (task_id,))
            conn.execute("INSERT INTO skill_switch_receipts(task_id,binding,revision,approver,grant_id,applied_at) "
                         "VALUES (?,?,?,?,?,?)", (task_id, row["binding"], _revision(conn), grant.granted_by,
                                                grant.id, time.time()))
            _event(conn, "toolset.enable" if toolset else "enable", task_id=task_id, approver=grant.granted_by,
                   binding=row["binding"], targets=outcome["changed"], channel=record["channel"], agent=agent)
            conn.commit()
        settings_db._changed(switches.CATEGORY, rows)
        try:
            ledger.consume_skill_switch_grant(grant.id, task_id=task_id, binding=row["binding"])
        except Exception:
            # The settings receipt is the sole effect authority and bars replay even
            # when ledger cleanup must be retried on a later worker invocation.
            logger.warning("approved skill switch grant cleanup pending", exc_info=True)
        if not toolset and usage is not None and callable(getattr(usage, "bump", None)):
            for name in outcome["changed"]:
                try:
                    usage.bump(name, "switch_on")
                except Exception:
                    logger.warning("skill usage clock could not be updated", exc_info=True)
        if intent_log is not None and callable(getattr(intent_log, "record", None)):
            try:
                intent_log.record(actor=grant.granted_by, action="toolset.enable" if toolset else "skill.enable",
                                  why="approved toolset switch task applied" if toolset
                                  else "approved skill switch task applied", cause="skills.switch",
                                  metadata={"task_id": task_id, "toolsets" if toolset else "skills": outcome["changed"],
                                            **({"agent": agent} if agent else {})})
            except Exception:
                logger.warning("optional skill switch projection failed", exc_info=True)
        return {"status": "ok", "task_id": task_id, "changed": outcome["changed"]}
    except (sqlite3.Error, settings_db.SettingsUnreadable, ValueError, OSError):
        conn.rollback()
        logger.warning("skill switch approval could not be applied", exc_info=True)
        return {"status": "failed", "reason": "switch_store_unavailable"}
    finally:
        conn.close()
