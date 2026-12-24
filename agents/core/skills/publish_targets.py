"""H352 — the repositories a skill may be published to, and the record of what went there.

A **publish target** is one GitHub repository, its base branch, the folder its skills live
in, and the *name* of the stored key the hub may use there. Adding one is an
irreversible-tier card (``skills.publish_target``), like a trusted skill source
(:mod:`.taps`); nothing is sent when it is accepted. Removing one narrows what the hub may
do, so it happens at once; the record of earlier publications stays.

A **publication** is one approved change to one skill folder of a target
(:mod:`.remote_publish` makes it). Its states:

* ``requested``  waits for the owner's card;
* ``sending``    the card was accepted and the pull request is being opened;
* ``open``       the pull request waits for the target's own review;
* ``merged`` / ``closed``  what the people of that repository decided;
* ``failed``     nothing was opened; publishing the same package again goes on from here;
* ``unconfirmed``  GitHub's answer was lost after something was sent; a check settles it;
* ``declined``   the card was refused, or ended without being applied.

Both live in the marketplace database, next to the packages they came from. The value of
the key is never in either: a row holds its name.
"""

from __future__ import annotations

import json
import logging
import re
import sqlite3
import time
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

from .taps import tap_id, valid_path, valid_repo

logger = logging.getLogger("jarvis.skills.publish_targets")

#: The irreversible-tier kind a request to add a target queues.
APPROVAL_KIND = "skills.publish_target"
MAX_TARGETS = 16
#: Finished publications kept per target and folder.
KEEP_FINISHED = 50
DEFAULT_KEY = "github_token"
#: Only a key stored for GitHub can be named: no other stored value can be sent there.
_KEY_NAME = re.compile(r"github_token(?:_[a-z0-9_]{1,40})?\Z")
_BRANCH = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*(?:/[A-Za-z0-9][A-Za-z0-9._-]*)*\Z")
#: Branches the hub makes start with this, so no target may use one as its base.
BRANCH_PREFIX = "nerva/"
#: A folder of the target with one of these is not free for another package.
BUSY = ("requested", "sending", "open", "unconfirmed")
#: Task states after which a card can no longer be applied.
_TASK_OVER = frozenset({"done", "failed", "rejected", "quarantined", "expired"})


class PublishRefused(ValueError):
    """A bounded refusal: a code, and a sentence for the owner. Never text from GitHub."""

    def __init__(self, code: str, detail: str = "", **extra: Any):
        self.code, self.detail, self.extra = code, detail, extra
        super().__init__(code)

    def as_dict(self) -> dict:
        return {"error": self.code, **({"detail": self.detail} if self.detail else {}), **self.extra}


def record_intent(orch: Any, actor: str, action: str, why: str, metadata: dict) -> None:
    audit = getattr(orch, "intent_log", None)
    if callable(getattr(audit, "record", None)):
        try:
            audit.record(actor=actor, action=action, why=why, cause="skills.publishing", metadata=metadata)
        except Exception:  # noqa: BLE001 — a projection
            logger.warning("skill publishing intent projection failed", exc_info=True)


def valid_branch(name: object) -> bool:
    return (isinstance(name, str) and len(name) <= 100 and bool(_BRANCH.fullmatch(name)) and ".." not in name
            and not name.startswith(BRANCH_PREFIX) and not any(p.endswith((".lock", ".")) for p in name.split("/")))


# ── the two tables ──────────────────────────────────────────────────────────────

def market(orch: Any) -> Any:
    found = getattr(orch, "marketplace", None)
    if found is None:
        raise PublishRefused("marketplace_unavailable")
    return found


@contextmanager
def _db(orch: Any) -> Iterator[sqlite3.Connection]:
    """One immediate transaction, so two requests cannot both find a folder free."""
    conn = sqlite3.connect(str(market(orch).db_path), check_same_thread=False, timeout=60, isolation_level=None)
    try:
        conn.row_factory = sqlite3.Row
        conn.execute("BEGIN IMMEDIATE")
        yield conn
        conn.execute("COMMIT")
    except BaseException:
        if conn.in_transaction:
            conn.execute("ROLLBACK")
        raise
    finally:
        conn.close()


def _row(row: sqlite3.Row) -> dict:
    columns = {key: row[key] for key in row.keys() if key != "detail"}  # noqa: SIM118 — a Row iterates its values
    return {**json.loads(row["detail"]), **columns}


def _save(conn: sqlite3.Connection, row: dict) -> None:
    detail = {k: v for k, v in row.items() if k not in ("id", "target", "folder", "state", "task_id", "package_zip")}
    conn.execute(
        "INSERT INTO marketplace_publications (id, target, folder, state, task_id, detail) VALUES (?,?,?,?,?,?) "
        "ON CONFLICT(id) DO UPDATE SET state=excluded.state, task_id=excluded.task_id, detail=excluded.detail",
        (row["id"], row["target"], row["folder"], row["state"], row.get("task_id"), json.dumps(detail, sort_keys=True)))


_PUBLICATION = "SELECT id, target, folder, state, task_id, detail FROM marketplace_publications "


def get(orch: Any, ident: str) -> dict:
    with _db(orch) as conn:
        found = conn.execute(_PUBLICATION + "WHERE id=?", (ident,)).fetchone()
        if found is None:
            raise PublishRefused("not_found", "there is no such publication")
        return _settle(orch, conn, _row(found))


def package(orch: Any, ident: str) -> bytes | None:
    with _db(orch) as conn:
        found = conn.execute("SELECT package_zip FROM marketplace_publications WHERE id=?", (ident,)).fetchone()
    return found[0] if found is not None else None


def change(orch: Any, ident: str, *, expect: tuple[str, ...] | None = None, **values: Any) -> dict | None:
    """Update one publication when it is still in one of the *expect*ed states; None when not."""
    with _db(orch) as conn:
        found = conn.execute(_PUBLICATION + "WHERE id=?", (ident,)).fetchone()
        if found is None or (expect is not None and found["state"] not in expect):
            return None
        row = {**_row(found), **values, "updated_at": time.time()}
        _save(conn, row)
        if row["state"] not in ("requested", "sending", "failed", "unconfirmed"):
            conn.execute("UPDATE marketplace_publications SET package_zip=NULL WHERE id=?", (ident,))
        return row


def _task_state(orch: Any, task_id: Any) -> str:
    """The state of a card, "" when the queue cannot be asked (then it counts as waiting)."""
    getter = getattr(getattr(getattr(orch, "autonomy", None), "queue", None), "get", None)
    if not callable(getter) or not isinstance(task_id, int):
        return ""
    try:
        task = getter(task_id)
    except Exception:  # noqa: BLE001 — a queue that cannot answer says nothing about the card
        logger.warning("the approval queue could not say what became of a publishing card", exc_info=True)
        return ""
    return "gone" if task is None else str(getattr(task, "status", "") or "")


def card_over(orch: Any, task_id: Any) -> bool:
    return _task_state(orch, task_id) in _TASK_OVER | {"gone"}


def _settle(orch: Any, conn: sqlite3.Connection, row: dict) -> dict:
    """A card that ended without being applied frees its folder. One that ended while it was
    sending (the hub was stopped) may have opened a pull request, so that is checked first."""
    if row["state"] not in ("requested", "sending") or not card_over(orch, row.get("task_id")):
        return row
    row = {**row, "state": "declined" if row["state"] == "requested" else "unconfirmed",
           "reason": "card_not_applied" if row["state"] == "requested" else "interrupted", "updated_at": time.time()}
    _save(conn, row)
    if row["state"] == "declined":
        conn.execute("UPDATE marketplace_publications SET package_zip=NULL WHERE id=?", (row["id"],))
    return row


def publications(orch: Any, *, target: str | None = None, folder: str | None = None) -> list[dict]:
    """Newest first."""
    with _db(orch) as conn:
        rows = [_row(found) for found in conn.execute(
            _PUBLICATION + "WHERE (? IS NULL OR target=?) AND (? IS NULL OR folder=?) ORDER BY rowid DESC",
            (target, target, folder, folder)).fetchall()]
        return [_settle(orch, conn, row) for row in rows]


def insert(orch: Any, row: dict, package_zip: bytes | None, enqueue: Any) -> dict:
    """Record *row* and queue its card in one transaction: a folder has one undecided
    publication, and there is no card without a row nor a row without a card."""
    with _db(orch) as conn:
        for found in conn.execute(_PUBLICATION + "WHERE target=? AND folder=?",
                                  (row["target"], row["folder"])).fetchall():
            other = _settle(orch, conn, _row(found))
            if other["state"] in BUSY and other["id"] != row["id"]:
                raise PublishRefused("undecided_publication", _undecided(other), publication=other["id"])
        row["task_id"] = enqueue()
        conn.execute("DELETE FROM marketplace_publications WHERE id=?", (row["id"],))   # asked again: the newest now
        _save(conn, row)
        conn.execute("UPDATE marketplace_publications SET package_zip=? WHERE id=?", (package_zip, row["id"]))
        conn.execute(
            "DELETE FROM marketplace_publications WHERE target=? AND folder=? AND state IN ('declined', 'closed', "
            "'failed') AND id<>? AND rowid NOT IN (SELECT rowid FROM marketplace_publications WHERE target=? AND "
            "folder=? ORDER BY rowid DESC LIMIT ?)",
            (row["target"], row["folder"], row["id"], row["target"], row["folder"], KEEP_FINISHED))
    return row


def _undecided(row: dict) -> str:
    return {"requested": "an earlier request for this skill still waits for your decision",
            "sending": "an earlier pull request for this skill is being opened",
            "unconfirmed": "it is not known whether an earlier pull request for this skill was opened; check it first",
            }.get(row["state"], "an earlier pull request for this skill is still open; check it, or take it back first")


# ── targets ─────────────────────────────────────────────────────────────────────

def targets(orch: Any) -> list[dict]:
    with _db(orch) as conn:
        kept = []
        for row in [_row(found) for found in conn.execute(
                "SELECT id, status, task_id, detail FROM marketplace_publish_targets ORDER BY id").fetchall()]:
            if row["status"] == "pending" and card_over(orch, row["task_id"]):       # its card was refused
                conn.execute("DELETE FROM marketplace_publish_targets WHERE id=?", (row["id"],))
            else:
                kept.append(row)
    return kept


def active(orch: Any, ident: str) -> dict:
    row = next((t for t in targets(orch) if t["id"] == ident), None)
    if row is None:
        raise PublishRefused("unknown_target", "add this repository as a publish target first")
    if row["status"] != "active":
        raise PublishRefused("target_not_approved", "the card that adds this publish target still waits for you")
    return row


def _payload(row: dict) -> dict:
    where = f"{row['repo']} ({row['base']}), folder {row['path']}"
    return {"operation": APPROVAL_KIND, "target_id": row["id"], "target": where, "repo": row["repo"],
            "base": row["base"], "path": row["path"], "key_name": row["key_name"],
            "url": f"https://github.com/{row['repo']}"}


def request_target(orch: Any, *, repo: str, base: str = "main", path: str = "skills",
                   key_name: str = DEFAULT_KEY) -> dict:
    """Queue the card that adds a target: ``{"pending": task id, "target": …}``."""
    from agents.core.autonomy import irreversible

    if not valid_repo(repo) or repo.split("/")[1].endswith(".git"):
        raise PublishRefused("invalid_repo", "write the repository as owner/repo")
    if not valid_branch(base):
        raise PublishRefused("invalid_branch", "name the branch pull requests go to, like main")
    if not valid_path(path):
        raise PublishRefused("invalid_path", "name a folder of the repository, like skills")
    if not isinstance(key_name, str) or not _KEY_NAME.fullmatch(key_name):
        raise PublishRefused("invalid_key_name", "the key is stored as github_token, or github_token_<something>")
    row = {"id": tap_id(repo), "repo": repo, "base": base, "path": path, "key_name": key_name,
           "requested_at": time.time()}
    known = {t["id"] for t in targets(orch)}
    if row["id"] in known:
        raise PublishRefused("exists", "remove this publish target first, then add it with the new settings")
    if len(known) >= MAX_TARGETS:
        raise PublishRefused("too_many_targets")
    payload = _payload(row)
    preview = {"action": "Allow skills to be published to a GitHub repository", "repository": repo, "base_branch": base,
               "folder": path, "key": f"the stored {key_name}",
               "effect": ("nothing is sent now; each skill published there asks you again, and arrives as a pull "
                          "request that the people of that repository accept or close")}
    with _db(orch) as conn:
        if conn.execute("SELECT 1 FROM marketplace_publish_targets WHERE id=?", (row["id"],)).fetchone():
            raise PublishRefused("exists")
        queued = irreversible.enqueue(orch, APPROVAL_KIND, title=f"Allow publishing skills to {repo} (pull requests "
                                      f"into {base}, folder {path})", payload=payload, preview=preview)
        if "pending" not in queued:
            raise PublishRefused(str(queued.get("refused") or "approval_queue_unavailable"),
                                 str(queued.get("detail") or ""))
        conn.execute("INSERT INTO marketplace_publish_targets (id, status, task_id, detail) VALUES (?,?,?,?)",
                     (row["id"], "pending", queued["pending"],
                      json.dumps({k: v for k, v in row.items() if k != "id"}, sort_keys=True)))
    return {"pending": queued["pending"], "target": {**row, "status": "pending", "task_id": queued["pending"]}}


async def apply_target(task: Any, orch: Any) -> dict:
    """A person accepted the card: activate the target it names, only as it was asked."""
    refusal, payload = card_problem(task)
    if refusal:
        return refusal
    with _db(orch) as conn:
        found = conn.execute("SELECT id, status, task_id, detail FROM marketplace_publish_targets WHERE id=?",
                             (str(payload.get("target_id") or ""),)).fetchone()
        row = _row(found) if found is not None else None
        if row is None or row["task_id"] != getattr(task, "id", None):
            return {"status": "refused", "reason": "not_requested"}
        if row["status"] != "pending":
            return {"status": "refused", "reason": "already_applied"}
        if any(payload.get(k) != v for k, v in _payload(row).items()):
            return {"status": "refused", "reason": "payload_changed"}
        detail = {k: v for k, v in row.items() if k not in ("id", "status", "task_id")}
        detail |= {"approved_by": str(getattr(task, "decided_by", "") or "owner"), "approved_at": time.time()}
        conn.execute("UPDATE marketplace_publish_targets SET status='active', detail=? WHERE id=?",
                     (json.dumps(detail, sort_keys=True), row["id"]))
    record_intent(orch, detail["approved_by"], "skill.publish_target.add",
           f"skills may be published to {row['repo']} by pull request (task {row['task_id']})",
           {"target": row["id"], "base": row["base"], "path": row["path"]})
    return {"status": "ok", "target": row["id"]}


def card_problem(task: Any) -> tuple[dict | None, dict]:
    """``(refusal or None, payload)``: only a plain accept applies; an edited card does not."""
    if str(getattr(task, "decision", "") or "").strip().lower() not in ("accept", "approve"):
        return {"status": "refused", "reason": "edit_not_supported"}, {}
    return None, dict(getattr(task, "payload", {}) or {})


def remove_target(orch: Any, ident: str, *, actor: str = "owner") -> dict:
    with _db(orch) as conn:
        if conn.execute("DELETE FROM marketplace_publish_targets WHERE id=?", (ident,)).rowcount == 0:
            raise PublishRefused("not_found", "there is no such publish target")
    record_intent(orch, actor, "skill.publish_target.remove", f"publish target {ident} removed", {"target": ident})
    return {"removed": ident}


__all__ = ["APPROVAL_KIND", "BRANCH_PREFIX", "BUSY", "DEFAULT_KEY", "PublishRefused", "active", "apply_target",
           "card_over", "card_problem", "change", "get", "insert", "market", "package", "publications",
           "record_intent", "remove_target", "request_target", "targets", "valid_branch"]
