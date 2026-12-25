"""V62 — bounded owner pagination over the complete saved-session list."""
from __future__ import annotations

import sys
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "agents"))

from agents.core.checkpoint import CheckpointManager  # noqa: E402
from tests.test_h064_lifecycle_commands import Telegram, Web, rig  # noqa: E402,F401 - the fixture


@pytest.fixture
def cp(tmp_path):
    manager = CheckpointManager(str(tmp_path / "checkpoints.db"))
    manager.initialize()
    yield manager
    manager.close()


def _client(monkeypatch, cp, *, remote=False):
    from fastapi.testclient import TestClient

    from agents import web
    from agents.core.routers import sessions

    monkeypatch.setattr(sessions, "get_orch", lambda: SimpleNamespace(checkpoints=cp))
    monkeypatch.delenv("JARVIS_ADMIN_TOKEN", raising=False)
    return TestClient(web.app, client=("192.0.2.10", 4000) if remote else ("127.0.0.1", 4000))


def _seed(cp, count=27):
    for index in range(count):
        sid = f"session-{index:02d}"
        cp.create_session_record(sid)
        # Deliberate ties prove the id is the stable second ordering key.
        started = f"2026-11-{1 + index // 3:02d}T10:00:00+00:00"
        with cp._lock:
            cp._conn.execute("UPDATE sessions SET started_at=? WHERE id=?", (started, sid))
        cp._conn.commit()


def test_owner_page_endpoint_is_additive_and_lists_beyond_legacy_twenty(cp, monkeypatch):
    _seed(cp)
    client = _client(monkeypatch, cp)

    legacy = client.get("/sessions")
    assert legacy.status_code == 200
    assert len(legacy.json()["sessions"]) == 20

    first = client.get("/sessions/page", params={"limit": 7})
    assert first.status_code == 200
    body = first.json()
    assert len(body["sessions"]) == 7
    assert body["next_cursor"]
    all_rows = list(body["sessions"])
    cursor = body["next_cursor"]
    while cursor:
        page = client.get("/sessions/page", params={"limit": 7, "cursor": cursor})
        assert page.status_code == 200
        next_body = page.json()
        all_rows.extend(next_body["sessions"])
        cursor = next_body["next_cursor"]

    assert [row["id"] for row in all_rows] == [f"session-{i:02d}" for i in range(26, -1, -1)]
    assert len({row["id"] for row in all_rows}) == 27


def test_new_empty_startup_placeholder_does_not_consume_history_slots(cp, monkeypatch):
    cp.create_session_record("session_named_empty")
    cp.create_session_record("session_old_unmarked")
    cp.create_session_record("session_bootstrap", metadata={"startup_placeholder": True})
    cp.create_session_record("session_renamed", metadata={"startup_placeholder": True})
    with cp._lock, cp._conn:
        for second, sid in enumerate(("session_named_empty", "session_old_unmarked",
                                      "session_bootstrap", "session_renamed")):
            cp._conn.execute("UPDATE sessions SET started_at=? WHERE id=?",
                             (f"2026-12-01T00:00:0{second}+00:00", sid))
    assert cp.rename_session("session_renamed", "Saved for later") is True
    client = _client(monkeypatch, cp)

    first = client.get("/sessions/page", params={"limit": 2}).json()
    assert [row["id"] for row in first["sessions"]] == ["session_renamed", "session_old_unmarked"]
    assert first["next_cursor"] is not None
    second = client.get("/sessions/page", params={"limit": 2, "cursor": first["next_cursor"]}).json()
    assert [row["id"] for row in second["sessions"]] == ["session_named_empty"]
    assert second["next_cursor"] is None
    assert [row["id"] for row in client.get("/sessions").json()["sessions"]] == [
        "session_renamed", "session_old_unmarked", "session_named_empty"]

    reopened = CheckpointManager(cp.db_path)
    reopened.initialize()
    assert [row["id"] for row in reopened.get_sessions_page()[0]] == [
        "session_renamed", "session_old_unmarked", "session_named_empty"]
    reopened.close()

    cp.update_session("session_bootstrap", turn_count=1)
    after_turn = [row["id"] for row in client.get("/sessions/page").json()["sessions"]]
    assert len(after_turn) == 4
    assert set(after_turn) == {"session_renamed", "session_bootstrap", "session_old_unmarked", "session_named_empty"}


def test_page_applies_archived_and_continuation_filters_before_limit(cp, monkeypatch):
    _seed(cp, 6)
    # The newest row is a continued part and must not consume a visible page slot.
    from agents.core.session_continuation import ContinuationStore

    child = ContinuationStore(cp).create(
        "session-05", "00000000-0000-4000-8000-000000000123",
        [{"role": "user", "content": "Continue", "timestamp": datetime.now(UTC).isoformat(),
          "token_count": 1}],
        cp.clock_snapshot("session-05"),
    )["session_id"]
    assert cp.set_archived("session-04", True)
    client = _client(monkeypatch, cp)

    live = client.get("/sessions/page", params={"limit": 2}).json()["sessions"]
    assert [row["id"] for row in live] == [child, "session-03"]
    archived = client.get("/sessions/page", params={"archived": "true", "limit": 2}).json()["sessions"]
    assert [row["id"] for row in archived] == ["session-04"]


@pytest.mark.parametrize("cursor", ["!", "e30", "eyJ2IjoxfQ", "a" * 513])
def test_malformed_cursor_fails_closed(cp, monkeypatch, cursor):
    response = _client(monkeypatch, cp).get("/sessions/page", params={"cursor": cursor})
    assert response.status_code == 400
    assert response.json()["error"] == "invalid_cursor"


def test_project_filter_precedes_pagination_and_binds_the_cursor(cp, monkeypatch):
    _seed(cp, 6)
    project = "p" * 128
    for sid in ("session-00", "session-02", "session-04"):
        assert cp.set_session_project(sid, project)
    assert cp.set_session_project("session-05", "other")
    assert cp.set_archived("session-02", True)
    client = _client(monkeypatch, cp)
    params = {"project_id": project, "limit": 1}
    first = client.get("/sessions/page", params=params).json()
    assert first["project_id"] == project
    assert [row["id"] for row in first["sessions"]] == ["session-04"]
    cursor = first["next_cursor"]
    second = client.get("/sessions/page", params={**params, "cursor": cursor}).json()
    assert [row["id"] for row in second["sessions"]] == ["session-00"]
    assert second["next_cursor"] is None
    archived = client.get("/sessions/page", params={**params, "archived": True}).json()
    assert [row["id"] for row in archived["sessions"]] == ["session-02"]
    for other in ({}, {"project_id": "other"}, {**params, "archived": True}):
        assert client.get("/sessions/page", params={**other, "cursor": cursor}).status_code == 400
    all_page = client.get("/sessions/page", params={"limit": 1}).json()
    assert "project_id" not in all_page
    assert client.get("/sessions/page", params={**params, "cursor": all_page["next_cursor"]}).status_code == 400
    for invalid in ("", "a/b", "x" * 129):
        assert client.get("/sessions/page", params={"project_id": invalid}).status_code == 400


TELEGRAM_CHAT = "ch_telegram_thread_" + "a1" * 10


def _delivered(client, **params):
    """Every row of one view, two to a page: ``{id: delivery_channel}`` in listed order."""
    seen, cursor = {}, None
    while True:
        response = client.get("/sessions/page", params={"limit": 2, **params, **({"cursor": cursor} if cursor else {})})
        assert response.status_code == 200, response.text
        body = response.json()
        assert body.get("telegram") == params.get("telegram")
        seen.update({row["id"]: row["delivery_channel"] for row in body["sessions"]})
        cursor = body["next_cursor"]
        if cursor is None:
            return seen


def test_a_telegram_chat_beyond_the_first_page_is_found_or_hidden_within_its_project(cp, monkeypatch):
    _seed(cp, 6)
    lookalikes = ("ch_telegram_notes", "ch_telegram_x_thread_" + "a1" * 10, "chXtelegramXthreadX" + "a1" * 10)
    for sid in (TELEGRAM_CHAT, TELEGRAM_CHAT + "_g2", *lookalikes):
        cp.create_session_record(sid)
        with cp._lock, cp._conn as db:       # older than every other chat, so on the last page
            db.execute("UPDATE sessions SET started_at='2025-01-01T00:00:00+00:00' WHERE id=?", (sid,))
    for sid in (TELEGRAM_CHAT, "session-01", "session-04"):
        assert cp.set_session_project(sid, "board")
    client = _client(monkeypatch, cp)

    first = client.get("/sessions/page", params={"limit": 2}).json()
    assert [row["delivery_channel"] for row in first["sessions"]] == ["unknown", "unknown"]
    assert "telegram" not in first
    # One row is a full first page: the filter runs before the limit.
    only = client.get("/sessions/page", params={"limit": 1, "telegram": "only"}).json()
    assert [row["id"] for row in only["sessions"]] == [TELEGRAM_CHAT + "_g2"] and only["next_cursor"]
    telegram = {TELEGRAM_CHAT + "_g2": "telegram", TELEGRAM_CHAT: "telegram"}
    others = {**{f"session-{i:02d}": "unknown" for i in range(6)}, **dict.fromkeys(lookalikes, "unknown")}
    assert _delivered(client, telegram="only") == telegram
    assert _delivered(client, telegram="hide") == others
    assert _delivered(client) == {**telegram, **others}
    assert _delivered(client, telegram="only", project_id="board") == {TELEGRAM_CHAT: "telegram"}
    assert list(_delivered(client, telegram="hide", project_id="board")) == ["session-04", "session-01"]
    assert cp.set_archived(TELEGRAM_CHAT, True)
    assert _delivered(client, telegram="only", archived=True) == {TELEGRAM_CHAT: "telegram"}
    assert _delivered(client, telegram="hide", archived=True) == {}

    cursor = only["next_cursor"]
    for other in ({}, {"telegram": "hide"}, {"telegram": "only", "project_id": "board"},
                  {"telegram": "only", "archived": True}):
        assert client.get("/sessions/page", params={**other, "cursor": cursor}).status_code == 400
    plain = client.get("/sessions/page", params={"limit": 1}).json()["next_cursor"]
    assert client.get("/sessions/page", params={"telegram": "only", "cursor": plain}).status_code == 400
    assert client.get("/sessions/page", params={"telegram": "discord"}).status_code == 422


def test_an_imported_chat_keeps_its_source_and_is_not_labelled_telegram(cp, monkeypatch, tmp_path):
    from uuid import uuid4

    from agents.core.memory import persistence
    from agents.core.session_import import import_turns

    monkeypatch.setattr(persistence, "MEMORY_DIR", tmp_path)
    sid = import_turns(cp, source="hermes", external_id=TELEGRAM_CHAT, request_id=str(uuid4()),
                       turns=[{"role": "user", "timestamp": "2026-01-01T00:00:00Z",
                               "content": "from my telegram bot"}])["session_id"]
    cp.create_session_record(TELEGRAM_CHAT)
    client = _client(monkeypatch, cp)
    rows = client.get("/sessions/page?activity=true").json()["sessions"]
    assert {row["id"]: (row["source"], row["delivery_channel"]) for row in rows} == {
        sid: ("hermes", "unknown"), TELEGRAM_CHAT: ("native", "telegram")}
    assert _delivered(client, telegram="hide") == {sid: "unknown"}


@pytest.mark.parametrize("shared", [False, True])
async def test_a_telegram_message_marks_the_chat_it_continues(rig, monkeypatch, shared):  # noqa: F811
    """Through the adapter, the gateway and the hub: a chat whose own id says nothing."""
    from agents.core.session_continuation import create_continuation

    telegram, cp = Telegram(rig), rig.orch.checkpoints
    rig.orch._session_id_default, setting = "s", rig.orch.get_setting
    rig.orch.get_setting = lambda key, default=None: (
        shared if key == "memory.cross_channel_sessions" else setting(key, default))
    listed = _client(monkeypatch, cp)
    await rig.orch.memory.add_turn("s", "user", "typed on the desktop", channel="web")
    await rig.orch.memory.add_turn("s", "assistant", "sent to the phone as well", channel="telegram")
    assert _delivered(listed, telegram="only") == {}        # nothing was said from Telegram yet

    await telegram.say("hello from the phone")
    sid, = _delivered(listed, telegram="only")
    assert (sid == "s") is shared
    assert _delivered(listed, telegram="hide") == ({} if shared else {"s": "unknown"})

    # Continued on the desktop, the chat is listed under a new id and is still found.
    child = (await create_continuation(rig.orch, sid, "00000000-0000-4000-8000-000000000145"))["session_id"]
    assert not child.startswith("ch_")
    assert _delivered(listed, telegram="only") == {child: "telegram"}
    reopened = CheckpointManager(cp.db_path)
    reopened.initialize()
    try:
        assert [row["id"] for row in reopened.get_sessions_page(telegram="only")[0]] == [child]
    finally:
        reopened.close()

    # A copy made at the desktop holds the same messages.
    desk = Web(rig)
    desk.session = child
    try:
        assert "Session:" in await desk.say("/branch")
    finally:
        await desk.close()
    assert desk.session != child
    assert _delivered(_client(monkeypatch, cp), telegram="only") == {child: "telegram", desk.session: "telegram"}


def test_cursor_cannot_be_reused_for_different_archive_view(cp, monkeypatch):
    _seed(cp)
    client = _client(monkeypatch, cp)
    cursor = client.get("/sessions/page", params={"limit": 1}).json()["next_cursor"]
    response = client.get("/sessions/page", params={"archived": "true", "cursor": cursor})
    assert response.status_code == 400
    assert response.json()["error"] == "invalid_cursor"


def test_page_endpoint_requires_owner_authentication(cp, monkeypatch):
    monkeypatch.setenv("JARVIS_ADMIN_TOKEN", "owner-secret")
    from fastapi.testclient import TestClient

    from agents import web
    from agents.core.routers import sessions

    monkeypatch.setattr(sessions, "get_orch", lambda: SimpleNamespace(checkpoints=cp))
    response = TestClient(web.app, client=("192.0.2.10", 4000)).get("/sessions/page")
    assert response.status_code in (401, 403)


def test_activity_is_opt_in_and_counts_retained_assistant_calls_without_opening_chats(cp, monkeypatch, tmp_path):
    from uuid import uuid4

    from agents.core.memory import persistence
    from agents.core.session_import import import_turns

    monkeypatch.setattr(persistence, "MEMORY_DIR", tmp_path)
    turn = {"role": "assistant", "timestamp": "2026-01-01T00:00:00Z", "content": "private body"}
    imported = import_turns(cp, source="hermes", external_id="example", request_id=str(uuid4()),
                            turns=[{**turn, "tools": ["private-tool"]}])["session_id"]
    cp.create_session_record("local")
    persistence.save_memory("local", [{**turn, "role": "user", "tools": ["ignore"]},
                                      {**turn, "tools": ["private-tool", "private-tool"]}],
                            instance_id=cp.clock_snapshot("local").instance_id)
    cp.create_session_record("plain")
    persistence.save_memory("plain", [turn], instance_id=cp.clock_snapshot("plain").instance_id)
    client = _client(monkeypatch, cp)  # No memory manager or active chat.
    initial = client.get("/sessions/page", params={"limit": 1}).json()
    assert "tool_calls" not in initial["sessions"][0] and "source" not in initial["sessions"][0]
    query = {"activity": True, "limit": 1}
    seen = {}
    while True:
        response = client.get("/sessions/page", params=query)
        assert response.status_code == 200 and "no-store" in response.headers["cache-control"]
        assert "private-tool" not in response.text and "private body" not in response.text
        page = response.json()
        row, = page["sessions"]
        seen[row["id"]] = row["source"], row["tool_calls"]
        if not page["next_cursor"]:
            break
        query["cursor"] = page["next_cursor"]
    assert seen == {imported: ("hermes", 1), "local": ("native", 2), "plain": ("native", 0)}
    assert not (tmp_path / f"{imported}.json").exists()


def test_activity_distinguishes_unavailable_history_from_zero(cp, monkeypatch, tmp_path):
    import json

    from agents.core.memory import persistence

    monkeypatch.setattr(persistence, "MEMORY_DIR", tmp_path)
    for sid in ("missing", "replaced", "invalid", "broken"):
        cp.create_session_record(sid)
    turn = {"role": "assistant", "timestamp": "2026-01-01T00:00:00Z", "content": "ok"}
    persistence.save_memory("replaced", [turn], instance_id="old")
    persistence.save_memory("invalid", [{**turn, "tools": "bad"}],
                            instance_id=cp.clock_snapshot("invalid").instance_id)
    (tmp_path / "broken.json").write_text(json.dumps([]), encoding="utf8")
    rows = _client(monkeypatch, cp).get("/sessions/page?activity=true").json()["sessions"]
    assert len(rows) == 4
    assert all(row["source"] == "native" and row["tool_calls"] is None for row in rows)


def test_archived_import_activity_survives_restart_and_refuses_inconsistent_origin(cp, monkeypatch, tmp_path):
    from uuid import uuid4

    from agents.core.memory import persistence
    from agents.core.session_import import import_turns

    monkeypatch.setattr(persistence, "MEMORY_DIR", tmp_path)
    sid = import_turns(cp, source="codex", external_id="example", request_id=str(uuid4()),
                       turns=[{"role": "assistant", "timestamp": "2026-01-01T00:00:00Z",
                               "content": "answer", "tools": ["time"]}])["session_id"]
    cp.set_archived(sid, True)
    cp.close()
    reopened = CheckpointManager(str(tmp_path / "checkpoints.db"))
    reopened.initialize()
    try:
        client = _client(monkeypatch, reopened)
        url = "/sessions/page?activity=true&archived=true"
        row, = client.get(url).json()["sessions"]
        assert (row["source"], row["tool_calls"]) == ("codex", 1)
        with reopened._lock, reopened._conn as db:
            db.execute("UPDATE session_imports SET source='hermes' WHERE session_id=?", (sid,))
        row, = client.get(url).json()["sessions"]
        assert (row["source"], row["tool_calls"]) == ("unknown", None)
    finally:
        reopened.close()


def test_activity_does_not_attach_an_old_count_to_a_reused_id(cp, monkeypatch, tmp_path):
    from agents.core import session_continuation
    from agents.core.memory import persistence

    monkeypatch.setattr(persistence, "MEMORY_DIR", tmp_path)
    cp.create_session_record("same")
    instance = cp.clock_snapshot("same").instance_id
    persistence.save_memory("same", [{"role": "assistant", "timestamp": "2026-01-01T00:00:00Z",
                                      "content": "answer", "tools": ["time"]}], instance_id=instance)
    load = session_continuation._load_locked

    def replace_after_read(*args, **kwargs):
        turns = load(*args, **kwargs)
        cp.delete_session_rows("same")
        cp.create_session_record("same")
        return turns

    monkeypatch.setattr(session_continuation, "_load_locked", replace_after_read)
    client = _client(monkeypatch, cp)
    row, = client.get("/sessions/page?activity=true").json()["sessions"]
    assert cp.clock_snapshot("same").instance_id != instance
    assert (row["source"], row["tool_calls"]) == ("unknown", None)


def test_user_credential_cannot_read_owner_page_but_admin_can(cp, monkeypatch):
    monkeypatch.setenv("JARVIS_ADMIN_TOKEN", "owner-secret")
    monkeypatch.setenv("JARVIS_USER_TOKEN", "guest-secret")
    from fastapi.testclient import TestClient

    from agents import web
    from agents.core.routers import sessions

    monkeypatch.setattr(sessions, "get_orch", lambda: SimpleNamespace(checkpoints=cp))
    client = TestClient(web.app, client=("192.0.2.10", 4000))
    denied = client.get("/sessions/page", headers={"X-User-Token": "guest-secret"})
    assert client.get("/sessions/page?activity=true", headers={"X-User-Token": "guest-secret"}).status_code == denied.status_code
    assert denied.status_code in (401, 403)
    allowed = client.get("/sessions/page", headers={"X-Admin-Token": "owner-secret"})
    assert allowed.status_code == 200


def test_cursor_is_a_boundary_not_a_reference_to_a_live_row(cp, monkeypatch):
    _seed(cp)
    client = _client(monkeypatch, cp)
    first = client.get("/sessions/page", params={"limit": 3}).json()
    cursor = first["next_cursor"]
    boundary_id = first["sessions"][-1]["id"]
    with cp._lock:
        cp._conn.execute("DELETE FROM sessions WHERE id=?", (boundary_id,))
        cp._conn.execute("INSERT INTO sessions(id,started_at,metadata) VALUES(?,?,?)",
                          ("newer-arrival", "2026-12-01T00:00:00+00:00", "{}"))
        cp._conn.commit()
    second = client.get("/sessions/page", params={"limit": 3, "cursor": cursor})
    assert second.status_code == 200
    ids = [row["id"] for row in second.json()["sessions"]]
    assert boundary_id not in ids
    assert "newer-arrival" not in ids
    assert ids == ["session-23", "session-22", "session-21"]


def test_null_timestamps_are_paginated_after_dated_rows_by_id(cp, monkeypatch):
    _seed(cp, 5)
    with cp._lock:
        cp._conn.execute("UPDATE sessions SET started_at=NULL WHERE id IN (?,?)",
                         ("session-01", "session-03"))
        cp._conn.commit()
    client = _client(monkeypatch, cp)
    rows = []
    cursor = None
    while True:
        params = {"limit": 2}
        if cursor:
            params["cursor"] = cursor
        body = client.get("/sessions/page", params=params).json()
        rows.extend(row["id"] for row in body["sessions"])
        cursor = body["next_cursor"]
        if not cursor:
            break
    assert rows == ["session-04", "session-02", "session-00", "session-03", "session-01"]


@pytest.mark.parametrize("limit", [0, 101])
def test_page_limit_is_bounded(cp, monkeypatch, limit):
    assert _client(monkeypatch, cp).get("/sessions/page", params={"limit": limit}).status_code == 422


def test_closed_checkpoint_store_is_unavailable_not_exhausted(cp, monkeypatch):
    client = _client(monkeypatch, cp)
    cp.close()
    response = client.get("/sessions/page")
    assert response.status_code == 503
    assert response.json() == {"error": "session_page_unavailable"}


def test_page_success_and_cursor_errors_are_never_cached(cp, monkeypatch):
    client = _client(monkeypatch, cp)
    for params in ({}, {"cursor": "!"}):
        response = client.get("/sessions/page", params=params)
        assert response.headers["cache-control"] == "no-store"


@pytest.mark.parametrize("limit", [True, 0, 101, "20"])
def test_store_rejects_invalid_page_limits(cp, limit):
    with pytest.raises(ValueError, match="invalid session page limit"):
        cp.get_sessions_page(limit)
