"""Durable, instance-bound background turns and owner notices."""

import json
import time
import uuid

from .session_heartbeat_route import HeartbeatRefused
from .session_titles import title_fields


def _revision():
    return uuid.uuid4().hex


def _db(cp):
    conn = getattr(cp, "_conn", None)
    if conn is None or getattr(cp, "_lock", None) is None:
        raise HeartbeatRefused("The chat store is unavailable.", 503)
    return conn


def _bound(value, instance):
    data = json.loads(value) if value else None
    return data if data and data.get("instance") == instance else None


def _row(conn, sid, instance):
    row = conn.execute("""SELECT s.metadata, h.background_task, h.background_notice
        FROM sessions AS s JOIN session_history_instances AS h ON h.session_id=s.id
        WHERE s.id=? AND s.instance_id=? AND h.instance_id=?""",
                       (sid, instance, instance)).fetchone()
    if row is None:
        raise HeartbeatRefused("The chat has changed or was deleted.")
    return row[0], _bound(row[1], instance), _bound(row[2], instance)


def _archived(metadata):
    try:
        value = json.loads(metadata or "{}")
        return isinstance(value, dict) and bool(value.get("archived_at"))
    except (TypeError, ValueError):
        return False


def _item(sid, instance, title, task, notice):
    return {
        "session_id": sid,
        "session_instance": instance,
        "title": title or None,
        "task": ({key: task.get(key) for key in ("revision", "status", "agent", "updated_at", "reason")}
                 if task else None),
        "notice": ({key: notice[key] for key in ("revision", "count", "updated_at", "kind")}
                   if notice else None),
    }


def _current(conn, sid, instance):
    metadata, task, notice = _row(conn, sid, instance)
    return _item(sid, instance, title_fields(metadata)["title"], task, notice)


def _notice(previous, kind, instance):
    return {"revision": _revision(), "count": (previous or {}).get("count", 0) + 1,
            "updated_at": time.time(),
            "kind": "review" if kind == "review" or previous and previous.get("kind") == "review" else "reply",
            "instance": instance}


def list_items(cp, sid=None, instance=None):
    """At most 50 newest active or unread chats, plus an exact selected chat."""
    with cp._lock:
        conn = _db(cp)
        rows = conn.execute("""SELECT s.id, s.instance_id, s.metadata,
            h.background_task, h.background_notice
            FROM sessions AS s JOIN session_history_instances AS h ON h.session_id=s.id
            WHERE s.instance_id=h.instance_id
            AND ((json_extract(h.background_notice, '$.instance')=s.instance_id) OR
                 (json_extract(h.background_task, '$.instance')=s.instance_id AND
                  json_extract(h.background_task, '$.status') IN ('queued','running')))
            ORDER BY MAX(COALESCE(json_extract(h.background_task, '$.updated_at'), 0),
                         COALESCE(json_extract(h.background_notice, '$.updated_at'), 0)) DESC
            LIMIT 51""").fetchall()
        items = [_item(key, inst, title_fields(meta)["title"], _bound(task, inst), _bound(notice, inst))
                 for key, inst, meta, task, notice in rows]
        try:
            current = _current(conn, sid, instance) if sid and instance else None
        except HeartbeatRefused:
            current = None
    return {"items": items[:50], "more": len(items) > 50, "current": current}


def active(cp, limit=16):
    """The queued and running tasks, oldest first, without instructions or titles."""
    with cp._lock:
        rows = _db(cp).execute("""SELECT s.id, s.instance_id, h.background_task
            FROM sessions AS s JOIN session_history_instances AS h ON h.session_id=s.id
            WHERE s.instance_id=h.instance_id
            AND json_extract(h.background_task, '$.instance')=s.instance_id
            AND json_extract(h.background_task, '$.status') IN ('queued','running')
            ORDER BY json_extract(h.background_task, '$.updated_at') LIMIT ?""", (limit,)).fetchall()
    return [{"session_id": sid, "session_instance": instance, "id": task_id(task),
             **{key: task[key] for key in ("revision", "status", "agent", "updated_at")}}
            for sid, instance, task in ((sid, instance, json.loads(raw)) for sid, instance, raw in rows)]


def task_id(task):
    """A short name that stays the same from the queue to the end of the run."""
    return "bg-" + str(task.get("id") or task["revision"])[:8]


def route_of(cp, sid, instance, revision):
    """Where a task answers: its Telegram route, or None for desktop Chat."""
    with cp._lock:
        _, task, _ = _row(_db(cp), sid, instance)
    if not task or task["revision"] != revision:
        raise HeartbeatRefused("The background task changed.")
    return task.get("route")


def start(cp, sid, instance, revision, prompt, agent, route=None):
    with cp._lock, _db(cp) as conn:
        conn.execute("BEGIN IMMEDIATE")
        metadata, previous, _ = _row(conn, sid, instance)
        if _archived(metadata):
            raise HeartbeatRefused("The chat is archived.")
        if (previous or {}).get("revision") != revision:
            raise HeartbeatRefused("The background task changed.")
        if previous and previous["status"] in {"queued", "running"}:
            raise HeartbeatRefused("A background task is already active.")
        task = {"id": _revision(), "revision": _revision(), "instance": instance, "status": "queued",
                "prompt": prompt, "agent": agent, "updated_at": time.time(), "reason": ""}
        if route and route["channel"] != "web":
            task["route"] = route
        conn.execute("""UPDATE session_history_instances SET background_task=?
            WHERE session_id=? AND instance_id=?""", (json.dumps(task), sid, instance))
        return _current(conn, sid, instance)


def cancel(cp, sid, instance, revision):
    with cp._lock, _db(cp) as conn:
        conn.execute("BEGIN IMMEDIATE")
        _, task, notice = _row(conn, sid, instance)
        if not task or task["revision"] != revision or task["status"] not in {"queued", "running"}:
            raise HeartbeatRefused("The background task changed.")
        running = task["status"] == "running"
        _end(conn, sid, instance, task, notice, "cancelled",
             "Review the conversation and any external effects." if running else "",
             "review" if running else None)
        return _current(conn, sid, instance)


def _end(conn, sid, instance, task, notice, status, reason, kind):
    task.pop("prompt", None)
    task.pop("seen_at", None)
    if status in {"failed", "interrupted"} and task.get("route"):
        task["tell"] = True     # the chat it was started from has heard nothing yet
    else:
        task.pop("route", None)
    task.update(revision=_revision(), status=status, updated_at=time.time(), reason=reason)
    if kind:
        notice = _notice(notice, kind, instance)
    conn.execute("""UPDATE session_history_instances
        SET background_task=?, background_notice=? WHERE session_id=? AND instance_id=?""",
        (json.dumps(task), json.dumps(notice) if notice else None, sid, instance))


def archive_queued(conn, sid):
    """Called inside the archive transaction. Already claimed turns may finish."""
    row = conn.execute("""SELECT instance_id, background_task, background_notice
        FROM session_history_instances WHERE session_id=? AND background_task IS NOT NULL""", (sid,)).fetchone()
    if row:
        instance, raw, notice = row
        task = _bound(raw, instance)
        if task and task["status"] == "queued":
            _end(conn, sid, instance, task, _bound(notice, instance), "cancelled",
                 "Conversation archived before dispatch.", "review")


def dismiss(cp, sid, instance, revision):
    with cp._lock, _db(cp) as conn:
        conn.execute("BEGIN IMMEDIATE")
        _, _, notice = _row(conn, sid, instance)
        if not notice or notice["revision"] != revision:
            raise HeartbeatRefused("The notice changed.")
        conn.execute("""UPDATE session_history_instances SET background_notice=NULL
            WHERE session_id=? AND instance_id=?""", (sid, instance))
        return _current(conn, sid, instance)


def notify(cp, sid, instance, kind="reply"):
    if kind not in {"reply", "review"}:
        raise ValueError("invalid_notice_kind")
    with cp._lock, _db(cp) as conn:
        conn.execute("BEGIN IMMEDIATE")
        _, _, previous = _row(conn, sid, instance)
        conn.execute("""UPDATE session_history_instances SET background_notice=?
            WHERE session_id=? AND instance_id=?""",
            (json.dumps(_notice(previous, kind, instance)), sid, instance))


def due(cp):
    with cp._lock:
        return _db(cp).execute("""SELECT s.id, s.instance_id, json_extract(h.background_task, '$.revision')
            FROM sessions AS s JOIN session_history_instances AS h ON h.session_id=s.id
            WHERE s.instance_id=h.instance_id
            AND json_extract(h.background_task, '$.instance')=s.instance_id
            AND json_extract(h.background_task, '$.status')='queued'
            ORDER BY json_extract(h.background_task, '$.updated_at')""").fetchall()


def claim(cp, sid, instance, revision):
    with cp._lock, _db(cp) as conn:
        conn.execute("BEGIN IMMEDIATE")
        metadata, task, _ = _row(conn, sid, instance)
        if not task or task["revision"] != revision or task["status"] != "queued":
            raise HeartbeatRefused("The background task changed.")
        if _archived(metadata):
            raise HeartbeatRefused("The chat is archived.")
        when = time.time()
        task.update(revision=_revision(), status="running", updated_at=when, seen_at=when,
                    reason="If the hub stopped, inspect the conversation and cancel the uncertain attempt before starting again.")
        conn.execute("""UPDATE session_history_instances SET background_task=?
            WHERE session_id=? AND instance_id=?""", (json.dumps(task), sid, instance))
        return {key: task.get(key) for key in ("prompt", "agent", "revision", "route")}


def is_running(cp, sid, instance, revision):
    with cp._lock:
        row = _db(cp).execute("""SELECT 1 FROM sessions AS s
            JOIN session_history_instances AS h ON h.session_id=s.id
            WHERE s.id=? AND s.instance_id=? AND h.instance_id=?
            AND json_extract(h.background_task, '$.revision')=?
            AND json_extract(h.background_task, '$.instance')=s.instance_id
            AND json_extract(h.background_task, '$.status')='running'""",
            (sid, instance, instance, revision)).fetchone()
    return row is not None


def finish(cp, sid, instance, revision, status, reason=""):
    if status not in {"done", "failed", "interrupted"}:
        raise ValueError("invalid_task_status")
    with cp._lock, _db(cp) as conn:
        conn.execute("BEGIN IMMEDIATE")
        _, task, notice = _row(conn, sid, instance)
        if (not task or task["revision"] != revision
                or not (task["status"] == "running" or task["status"] == "queued" and status == "failed")):
            raise HeartbeatRefused("The background task changed.")
        # A reply already delivered to its own chat is not unread work for the desktop.
        kind = None if status == "done" and task.get("route") else "reply" if status == "done" else "review"
        _end(conn, sid, instance, task, notice, status, reason, kind)
        return _current(conn, sid, instance)


def beat(cp, sid, instance, revision):
    """The process that runs this claim is alive."""
    with cp._lock, _db(cp) as conn:
        conn.execute("""UPDATE session_history_instances
            SET background_task=json_set(background_task, '$.seen_at', ?)
            WHERE session_id=? AND instance_id=? AND json_extract(background_task, '$.revision')=?
            AND json_extract(background_task, '$.status')='running'""",
                     (time.time(), sid, instance, revision))


def lost(cp, before):
    """Running claims whose process has not been heard since *before*."""
    with cp._lock:
        return _db(cp).execute("""SELECT s.id, s.instance_id, json_extract(h.background_task, '$.revision')
            FROM sessions AS s JOIN session_history_instances AS h ON h.session_id=s.id
            WHERE s.instance_id=h.instance_id
            AND json_extract(h.background_task, '$.instance')=s.instance_id
            AND json_extract(h.background_task, '$.status')='running'
            AND COALESCE(json_extract(h.background_task, '$.seen_at'),
                         json_extract(h.background_task, '$.updated_at')) < ?""", (before,)).fetchall()


def untold(cp):
    """Ended tasks whose chat still has to hear about it."""
    with cp._lock:
        rows = _db(cp).execute("""SELECT s.id, s.instance_id, h.background_task
            FROM sessions AS s JOIN session_history_instances AS h ON h.session_id=s.id
            WHERE s.instance_id=h.instance_id
            AND json_extract(h.background_task, '$.instance')=s.instance_id
            AND json_extract(h.background_task, '$.tell')=1""").fetchall()
    return [(sid, instance, json.loads(raw)) for sid, instance, raw in rows]


def settle_telling(cp, sid, instance, revision):
    """Take the notice before sending it. True for the one caller that may send."""
    with cp._lock, _db(cp) as conn:
        return conn.execute("""UPDATE session_history_instances
            SET background_task=json_remove(background_task, '$.tell', '$.route')
            WHERE session_id=? AND instance_id=? AND json_extract(background_task, '$.revision')=?
            AND json_extract(background_task, '$.tell')=1""", (sid, instance, revision)).rowcount == 1
