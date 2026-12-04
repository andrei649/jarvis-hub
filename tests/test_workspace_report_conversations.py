"""A report run can seed one private conversation without copying its content."""

from __future__ import annotations

import concurrent.futures

import pytest

from agents.core.routers import workspace_reports
from agents.core.workspace import db
from tests.support.workspace_fixtures import authed, login, seed_company, ws  # noqa: F401
from tests.support.workspace_fixtures import db as workspace_conn
from tests.test_workspace_assistant_helpers import (
    ask_stream,
    chat_client,
    new_conversation,
    parse_sse,
)


@pytest.fixture
def cast(ws):
    conn = workspace_conn()
    company = seed_company(conn)
    client = chat_client()
    client.app.include_router(workspace_reports.router)
    csrf = login(client, company.member_a.email)
    yield conn, company, client, csrf
    conn.close()


def run(conn, department_id, *, status="succeeded", content="A report body", active=1,
        shared=0, name="Quarterly sales"):
    stamp = db.now()
    with db.tx(conn):
        report_id = conn.execute(
            "INSERT INTO reports (department_id, name, instructions, active, created_at, updated_at) "
            "VALUES (?, ?, 'Summarize', ?, ?, ?)",
            (department_id, name, active, stamp, stamp),
        ).lastrowid
        run_id = conn.execute(
            "INSERT INTO report_runs (report_id, status, trigger, content_md, shared_company, "
            "created_at) VALUES (?, ?, 'manual', ?, ?, ?)",
            (report_id, status, content, shared, stamp),
        ).lastrowid
    return int(run_id), int(report_id)


def create(client, csrf, department_id, run_id, **extra):
    return client.post("/api/workspace/conversations",
                       json={"department_id": department_id, "report_run_id": run_id, **extra},
                       headers=authed(client, csrf))


def test_linked_conversation_is_private_empty_and_idempotent(cast):
    conn, company, client, csrf = cast
    run_id, _ = run(conn, company.dept_a)
    first = create(client, csrf, company.dept_a, run_id)
    assert first.status_code == 201, first.text
    body = first.json()
    assert (body["title"], body["report_linked"], body["report_run_id"],
            body["report_run_title"], body["message_count"]) == (
                "Conversație nouă", True, run_id, "Quarterly sales", 0)
    assert client.get(f"/api/workspace/conversations/{body['id']}").json() == {
        "conversation": body, "messages": [], "truncated": False}
    second = create(client, csrf, company.dept_a, run_id, title="Ignored repeat title")
    assert (second.status_code, second.json()) == (200, body)
    assert conn.execute("SELECT COUNT(*) FROM messages").fetchone()[0] == 0
    assert conn.execute("SELECT COUNT(*) FROM conversations").fetchone()[0] == 1


@pytest.mark.parametrize("value,reason", [(0, "too_small"), (-1, "too_small"),
                                            ("1", "type"), (True, "type")])
def test_report_run_id_validation(cast, value, reason):
    _, company, client, csrf = cast
    response = create(client, csrf, company.dept_a, value)
    assert (response.status_code, response.json()["field"], response.json()["reason"]) == (
        422, "report_run_id", reason)


def test_unlinked_creation_still_works(cast):
    _, company, client, csrf = cast
    response = client.post("/api/workspace/conversations",
                           json={"department_id": company.dept_a},
                           headers=authed(client, csrf))
    assert response.status_code == 201
    assert response.json()["report_run_id"] is None
    assert response.json()["report_run_title"] is None
    assert response.json()["report_linked"] is False


@pytest.mark.parametrize("status,content,active", [
    ("failed", "A report body", 1), ("running", "A report body", 1),
    ("succeeded", None, 1), ("succeeded", " \n\t\u00a0 ", 1),
])
def test_unusable_run_cannot_seed_chat(cast, status, content, active):
    conn, company, client, csrf = cast
    run_id, _ = run(conn, company.dept_a, status=status, content=content, active=active)
    response = create(client, csrf, company.dept_a, run_id)
    assert response.status_code == 404
    assert conn.execute("SELECT COUNT(*) FROM conversations").fetchone()[0] == 0


def test_paused_report_keeps_its_successful_run_readable(cast):
    conn, company, client, csrf = cast
    run_id, _ = run(conn, company.dept_a, active=0)
    assert create(client, csrf, company.dept_a, run_id).status_code == 201


def test_target_scope_and_share_revocation(cast):
    conn, company, client, csrf = cast
    own_run, report_id = run(conn, company.dept_a)
    own_link = create(client, csrf, company.dept_a, own_run).json()["id"]
    foreign_run, foreign_report = run(conn, company.dept_b)
    assert create(client, csrf, company.dept_a, foreign_run).status_code == 404
    with db.tx(conn):
        conn.execute("UPDATE report_runs SET shared_company = 1 WHERE id = ?", (foreign_run,))
    linked = create(client, csrf, company.dept_a, foreign_run)
    assert linked.status_code == 201
    linked_id = linked.json()["id"]
    with db.tx(conn):
        conn.execute("UPDATE report_runs SET shared_company = 0 WHERE id = ?", (foreign_run,))
    shown = client.get(f"/api/workspace/conversations/{linked_id}").json()["conversation"]
    assert (shown["title"], shown["report_linked"], shown["report_run_id"],
            shown["report_run_title"]) == ("Conversație nouă", True, None, None)
    assert create(client, csrf, company.dept_a, foreign_run).status_code == 404
    with db.tx(conn):
        conn.execute("UPDATE reports SET department_id = ? WHERE id = ?", (company.dept_b, report_id))
    moved = client.get(f"/api/workspace/conversations/{own_link}").json()["conversation"]
    assert (moved["report_run_id"], moved["report_run_title"]) == (None, None)
    assert create(client, csrf, company.dept_a, own_run).status_code == 404
    assert foreign_report


def test_revoked_source_blocks_new_question_and_hides_citation_metadata(cast):
    conn, company, client, csrf = cast
    run_id, _ = run(conn, company.dept_b, shared=1)
    linked_id = create(client, csrf, company.dept_a, run_id).json()["id"]
    with db.tx(conn):
        message_id = conn.execute(
            "INSERT INTO messages (conversation_id, role, content, citations_json, "
            "created_at) VALUES (?, 'assistant', 'A previous answer', ?, ?)",
            (linked_id,
             f'[{{"n":1,"report_run_id":{run_id},"title":"Quarterly sales",'
             '"excerpt":"A report body","page":null}]', db.now()),
        ).lastrowid
    before = client.get(f"/api/workspace/conversations/{linked_id}").json()["messages"][0]
    assert before["citations"][0]["can_open"] is True
    with db.tx(conn):
        conn.execute("UPDATE report_runs SET shared_company = 0 WHERE id = ?", (run_id,))
    after = client.get(f"/api/workspace/conversations/{linked_id}").json()["messages"][0]
    assert after["citations"][0]["can_open"] is False
    assert after["citations"][0]["title"] == ""
    assert after["citations"][0]["excerpt"] == ""
    feedback = client.post(f"/api/workspace/messages/{message_id}/feedback",
                           json={"value": 1}, headers=authed(client, csrf))
    assert feedback.status_code == 200
    assert feedback.json()["message"]["citations"][0]["can_open"] is False
    assert feedback.json()["message"]["citations"][0]["excerpt"] == ""
    response = client.post(f"/api/workspace/conversations/{linked_id}/messages",
                           json={"content": "What changed?"}, headers=authed(client, csrf))
    assert (response.status_code, response.json()["error"]) == (409, "source_unavailable")
    assert conn.execute("SELECT COUNT(*) FROM messages WHERE conversation_id = ?",
                        (linked_id,)).fetchone()[0] == 1


def test_linked_stream_cites_report_with_report_shape(cast):
    conn, company, client, csrf = cast
    run_id, _ = run(conn, company.dept_a)
    linked_id = create(client, csrf, company.dept_a, run_id).json()["id"]
    response, body = ask_stream(client, csrf, linked_id, "What does the report say?")
    assert response.status_code == 200
    events = dict(parse_sse(body))
    [citation] = events["sources"]["citations"]
    assert set(citation) == {"n", "report_run_id", "title", "excerpt", "page"}
    assert (citation["report_run_id"], citation["title"], citation["page"]) == (
        run_id, "Quarterly sales", None)
    assert events["done"]["assistant_message"]["citations"][0]["can_open"] is True


def test_archived_target_department_blocks_create(cast):
    conn, company, _, _ = cast
    run_id, _ = run(conn, company.dept_a)
    with db.tx(conn):
        conn.execute("UPDATE departments SET archived = 1 WHERE id = ?", (company.dept_a,))
    client = chat_client()
    csrf = login(client, company.admin.email)
    response = create(client, csrf, company.dept_a, run_id)
    assert (response.status_code, response.json()["error"]) == (409, "department_archived")


def test_deleting_report_nulls_link_without_deleting_chat(cast):
    conn, company, client, csrf = cast
    run_id, report_id = run(conn, company.dept_a)
    linked_id = create(client, csrf, company.dept_a, run_id).json()["id"]
    with db.tx(conn):
        conn.execute("DELETE FROM reports WHERE id = ?", (report_id,))
    shown = client.get(f"/api/workspace/conversations/{linked_id}")
    assert shown.status_code == 200
    assert shown.json()["conversation"]["report_run_id"] is None
    assert conn.execute("SELECT report_run_id FROM conversations WHERE id = ?",
                        (linked_id,)).fetchone()[0] is None
    response = client.post(f"/api/workspace/conversations/{linked_id}/messages",
                           json={"content": "What changed?"}, headers=authed(client, csrf))
    assert (response.status_code, response.json()["error"]) == (409, "source_unavailable")


def test_separate_user_gets_own_linked_chat(cast):
    conn, company, client, csrf = cast
    run_id, _ = run(conn, company.dept_a)
    first = create(client, csrf, company.dept_a, run_id).json()["id"]
    other = chat_client()
    other_csrf = login(other, company.approver_a.email)
    second = create(other, other_csrf, company.dept_a, run_id)
    assert second.status_code == 201 and second.json()["id"] != first
    assert other.get(f"/api/workspace/conversations/{first}").status_code == 404


def test_parallel_create_returns_one_row(cast):
    conn, company, client, csrf = cast
    run_id, _ = run(conn, company.dept_a)
    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: create(client, csrf, company.dept_a, run_id), range(2)))
    assert sorted(response.status_code for response in results) == [200, 201]
    assert results[0].json()["id"] == results[1].json()["id"]
    assert conn.execute("SELECT COUNT(*) FROM conversations WHERE report_run_id = ?",
                        (run_id,)).fetchone()[0] == 1


def test_migrations_preserve_preexisting_conversations_and_reports(ws, monkeypatch):
    old_migrations = db.MIGRATIONS
    monkeypatch.setattr(db, "MIGRATIONS", old_migrations[:5])
    conn = workspace_conn()
    company = seed_company(conn)
    with db.tx(conn):
        conversation_id = conn.execute(
            "INSERT INTO conversations (user_id, department_id, title, created_at, updated_at) "
            "VALUES (?, ?, 'Old chat', 1, 1)",
            (company.member_a.id, company.dept_a),
        ).lastrowid
    _, report_id = run(conn, company.dept_a)
    assert conn.execute("PRAGMA user_version").fetchone()[0] == 5
    monkeypatch.setattr(db, "MIGRATIONS", old_migrations)
    assert db.migrate(conn) == db.schema_version()
    assert conn.execute("SELECT origin_conversation_id FROM reports WHERE id = ?",
                        (report_id,)).fetchone()[0] is None
    row = conn.execute("SELECT title, report_linked, report_run_id FROM conversations WHERE id = ?",
                       (conversation_id,)).fetchone()
    assert (row["title"], row["report_linked"], row["report_run_id"]) == ("Old chat", 0, None)
    indexes = conn.execute("PRAGMA index_list(conversations)").fetchall()
    assert any(index["name"] == "idx_conversations_report_run" and index["unique"]
               for index in indexes)
    conn.close()


def _origin_report(client, csrf, department, origin):
    return client.post("/api/workspace/reports", headers=authed(client, csrf), json={
        "department_id": department, "origin_conversation_id": origin,
        "name": "Daily summary", "instructions": "Summarize selected documents",
        "schedule": {"kind": "daily", "time": "08:00", "timezone": "Europe/Bucharest"},
    })


def _finished_run(conn, report_id, text):
    with db.tx(conn):
        return conn.execute(
            "INSERT INTO report_runs (report_id, status, trigger, content_md, created_at) "
            "VALUES (?, 'succeeded', 'schedule', ?, ?)", (report_id, text, db.now()),
        ).lastrowid


def _ask_with_run(client, csrf, conversation, run_id):
    return client.post(f"/api/workspace/conversations/{conversation}/messages",
                       headers={**authed(client, csrf), "Accept": "text/event-stream"},
                       json={"content": "Summarize this result", "report_run_id": run_id})


def test_scheduled_results_follow_the_selected_turn_and_keep_earlier_citations(cast, ws):
    conn, company, client, csrf = cast
    origin = new_conversation(client, csrf, company.dept_a, "Private title")
    response = _origin_report(client, csrf, company.dept_a, origin)
    assert response.status_code == 201, response.text
    assert "Private title" not in response.text
    report_id = response.json()["id"]
    runs = [_finished_run(conn, report_id, text) for text in ("First edition", "Second edition")]
    for run_id in reversed(runs):
        detail = client.get(f"/api/workspace/report-runs/{run_id}").json()
        assert detail["origin_conversation_id"] == origin
        response = _ask_with_run(client, csrf, origin, run_id)
        assert response.status_code == 200, response.text
        event = dict(parse_sse(response.text))
        [source] = event["sources"]["citations"]
        assert source["report_run_id"] == run_id
        assert event["done"]["assistant_message"]["citations"][0]["can_open"]
    # Another tab without the explicit selection still has an ordinary conversation.
    _, body = ask_stream(client, csrf, origin, "Continue without a report")
    assert not dict(parse_sse(body))["sources"]["citations"]
    assert [call["report"] for call in ws.engine.calls] == [True, True, False]
    detail = client.get(f"/api/workspace/conversations/{origin}").json()
    assert detail["conversation"]["report_linked"] is False
    citations = [c for m in detail["messages"] for c in m["citations"]]
    assert [(c["report_run_id"], c["can_open"]) for c in citations] == [(r, True) for r in reversed(runs)]
    with db.tx(conn):
        conn.execute("DELETE FROM report_runs WHERE id = ?", (runs[0],))
    messages = client.get(f"/api/workspace/conversations/{origin}").json()["messages"]
    remaining, gone = [c for m in messages for c in m["citations"]]
    assert remaining["can_open"] and not gone["can_open"] and not gone["excerpt"]
    assert _ask_with_run(client, csrf, origin, runs[0]).status_code == 409
    assert len(client.get(f"/api/workspace/conversations/{origin}").json()["messages"]) == len(messages)


def test_origin_is_private_to_its_owner_and_deleted_chat_leaves_report_intact(cast):
    conn, company, client, csrf = cast
    origin = new_conversation(client, csrf, company.dept_a)
    report_id = _origin_report(client, csrf, company.dept_a, origin).json()["id"]
    run_id = _finished_run(conn, report_id, "Result")
    other = chat_client()
    other.app.include_router(workspace_reports.router)
    other_csrf = login(other, company.approver_a.email)
    assert _origin_report(other, other_csrf, company.dept_a, origin).status_code == 404
    url = f"/api/workspace/report-runs/{run_id}"
    shown = other.get(url)
    assert shown.status_code == 200 and "origin_conversation_id" not in shown.json()
    separate = create(other, other_csrf, company.dept_a, run_id).json()["id"]
    assert separate != origin
    unrelated = new_conversation(client, csrf, company.dept_a)
    assert _ask_with_run(client, csrf, unrelated, run_id).status_code == 409
    assert client.delete(f"/api/workspace/conversations/{origin}", headers=authed(client, csrf)).status_code == 204
    assert "origin_conversation_id" not in client.get(url).json()
    assert conn.execute("SELECT origin_conversation_id FROM reports WHERE id=?", (report_id,)).fetchone()[0] is None


def test_origin_refuses_invalid_ids_and_fixed_source_conversations(cast):
    conn, company, client, csrf = cast
    run_id, _ = run(conn, company.dept_a)
    fixed = create(client, csrf, company.dept_a, run_id).json()["id"]
    assert _origin_report(client, csrf, company.dept_a, fixed).status_code == 404
    assert _origin_report(client, csrf, company.dept_a, True).status_code == 422
    assert _ask_with_run(client, csrf, fixed, "1").status_code == 422
    assert _origin_report(client, csrf, company.dept_a, 999999).status_code == 404
    assert conn.execute("SELECT COUNT(*) FROM reports").fetchone()[0] == 1


def test_department_move_severs_the_private_return_path_even_if_moved_back(cast):
    conn, company, client, csrf = cast
    origin = new_conversation(client, csrf, company.dept_a)
    report_id = _origin_report(client, csrf, company.dept_a, origin).json()["id"]
    run_id = _finished_run(conn, report_id, "Original result")
    admin = chat_client()
    admin.app.include_router(workspace_reports.router)
    admin_csrf = login(admin, company.admin.email)
    run_url = f"/api/workspace/report-runs/{run_id}"
    assert "origin_conversation_id" not in admin.get(run_url).json()
    assert _origin_report(admin, admin_csrf, company.dept_b, origin).status_code == 404
    for department in (company.dept_b, company.dept_a):
        moved = admin.patch(f"/api/workspace/reports/{report_id}",
                            json={"department_id": department}, headers=authed(admin, admin_csrf))
        assert moved.status_code == 200, moved.text
    assert "origin_conversation_id" not in client.get(run_url).json()
    assert _ask_with_run(client, csrf, origin, run_id).status_code == 409
