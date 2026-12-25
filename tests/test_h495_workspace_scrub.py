"""H495 in Nerva Workspace: a credential typed, uploaded or repeated by the model is readable in no file of its store
and on no page of it, but in the uploaded original. The model reads what it was asked, a report runs with what its
owner wrote, and a form that was shown with the credential masked keeps it.
"""
from __future__ import annotations

import json
import sqlite3
import threading
import time
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from agents.core.routers import (
    workspace_admin,
    workspace_approvals,
    workspace_auth,
    workspace_chat,
    workspace_documents,
    workspace_reports,
)
from agents.core.security import earlier_text, store_seal
from agents.core.workspace import audit
from agents.core.workspace import db as workspace_db
from tests.support.workspace_fixtures import (  # noqa: F401  (ws is a fixture)
    FakeEngine,
    authed,
    db,
    login,
    make_app,
    seed_company,
    ws,
)
from tests.test_h495_store_scrub import BODY, KEY, PLAIN, QUOTED, leaks, readable
from tests.test_workspace_assistant_helpers import ask, ask_stream, new_conversation

TYPED = f"my key is {KEY} and {QUOTED}"
SAID = f"I noted {KEY}, and {QUOTED} [1]"
HANDBOOK = f"The guest network of the office. {QUOTED}\nThe key of the shop is {KEY}. The office opens at nine."


def _kept(root) -> list[str]:
    """Where it can still be read, but in the file that was uploaded."""
    return [found for found in leaks(root / "data") if not found.startswith("business/files/")]


@pytest.fixture
def office(ws):  # noqa: F811
    conn = db()
    company = seed_company(conn)
    app = make_app(workspace_auth.router, workspace_chat.router, workspace_documents.router, workspace_reports.router,
                   workspace_approvals.router, workspace_admin.router)
    ws.use_engine(engine := FakeEngine(SAID))
    admin, member = TestClient(app), TestClient(app)
    with admin, member:
        yield SimpleNamespace(conn=conn, company=company, engine=engine, admin=admin, admin_csrf=login(admin, company.admin.email),
                              member=member, csrf=login(member, company.member_a.email))
    conn.close()


def _upload(office) -> int:
    answer = office.member.post("/api/workspace/documents", params={"department_id": office.company.dept_a, "filename": "handbook.txt"},
                                content=HANDBOOK.encode(), headers={**authed(office.member, office.csrf), "content-type": "text/plain"})
    assert answer.status_code == 201, answer.text
    document = answer.json()["id"]
    for _ in range(100):
        shown = office.member.get(f"/api/workspace/documents/{document}").json()
        if shown["status"] == "ready":
            return document
        time.sleep(0.1)
    raise AssertionError(shown)


def _run(office, report: int) -> dict:
    run = office.member.post(f"/api/workspace/reports/{report}/run", headers=authed(office.member, office.csrf)).json()["run"]["id"]
    for _ in range(100):
        shown = office.member.get(f"/api/workspace/report-runs/{run}").json()
        if shown["status"] not in ("queued", "running"):
            assert shown["status"] == "succeeded", shown
            return shown
        time.sleep(0.1)
    raise AssertionError(shown)


def test_a_credential_is_in_no_file_and_on_no_page(office, tmp_path):
    member, csrf, asked = office.member, office.csrf, office.engine.calls
    document = _upload(office)
    chat = new_conversation(member, csrf, office.company.dept_a)
    first = ask(member, csrf, chat, TYPED)
    assert first.status_code == 201, first.text
    assert KEY in asked[-1]["prompt"] and PLAIN in asked[-1]["prompt"]             # its own question, as it was typed
    _response, streamed = ask_stream(member, csrf, chat, "what is the key of the shop?")
    assert "event: done" in streamed
    assert TYPED not in asked[-1]["prompt"] and "[REDACTED:" in asked[-1]["prompt"]          # what was said before, masked
    message = first.json()["assistant_message"]["id"]
    headers = authed(member, csrf)
    member.post(f"/api/workspace/messages/{message}/feedback", json={"value": 1, "note": TYPED}, headers=headers)
    member.patch(f"/api/workspace/conversations/{chat}", json={"title": f"about {KEY}"}, headers=headers)
    made = member.post("/api/workspace/reports", headers=headers, json={
        "department_id": office.company.dept_a, "name": "Weekly", "instructions": f"Call it with {QUOTED} and {KEY}",
        "document_ids": [document], "delivery_emails": []})
    assert made.status_code == 201, made.text
    report = made.json()["id"]
    run = _run(office, report)
    assert KEY in asked[-1]["prompt"] and PLAIN in asked[-1]["prompt"]             # the report ran with what its owner wrote
    changed = office.admin.patch(f"/api/workspace/admin/departments/{office.company.dept_a}", headers=authed(office.admin, office.admin_csrf),
                                 json={"assistant_instructions": f"The door code: {QUOTED}"})
    assert changed.status_code == 200
    office.member.post("/api/workspace/login", json={"email": f"password={PLAIN}@x.test", "password": "no"})

    pages = [first.text, streamed, made.text, json.dumps(run), changed.text, *(client.get(f"/api/workspace{path}").text for client, path in (
        (member, "/conversations"), (member, f"/conversations/{chat}"), (member, "/documents"), (member, f"/documents/{document}"),
        (member, "/reports"), (member, f"/reports/{report}"), (member, f"/reports/{report}/runs"), (member, "/notifications"),
        (member, f"/report-runs/{run['id']}/export"), (member, f"/report-runs/{run['id']}/export?format=html"), (member, "/me"),
        (office.admin, "/admin/audit"), (office.admin, "/admin/audit/export"), (office.admin, "/admin/departments"), (office.admin, "/approvals")))]
    assert [page[:300] for page in pages if readable(page)] == []
    assert sum("[REDACTED:" in page for page in pages) >= 9
    assert member.get(f"/api/workspace/documents/{document}/file").content == HANDBOOK.encode()        # the original is the original
    assert _kept(tmp_path) == []
    assert audit.verify_chain(office.conn)["ok"] is True


def test_a_form_shown_with_a_mask_keeps_what_the_mask_stands_for(office):
    headers = authed(office.member, office.csrf)
    exact = f"Call it with {QUOTED} and {KEY}"
    report = office.member.post("/api/workspace/reports", headers=headers, json={
        "department_id": office.company.dept_a, "name": "Weekly", "instructions": exact, "document_ids": [], "delivery_emails": []}).json()
    assert not readable(report["instructions"])
    edited = office.member.patch(f"/api/workspace/reports/{report['id']}", headers=headers,
                                 json={"instructions": report["instructions"] + " Write it in Romanian."})
    assert edited.status_code == 200 and not readable(edited.text)
    kept = office.conn.execute("SELECT instructions FROM reports WHERE id = ?", (report["id"],)).fetchone()[0]
    assert kept == exact + " Write it in Romanian."
    refused = office.member.patch(f"/api/workspace/reports/{report['id']}", headers=headers, json={"instructions": "use [REDACTED:password] here"})
    assert (refused.status_code, refused.json()["reason"]) == (422, "masked_text")
    admin, path = authed(office.admin, office.admin_csrf), f"/api/workspace/admin/departments/{office.company.dept_a}"
    shown = office.admin.patch(path, headers=admin, json={"assistant_instructions": exact}).json()["assistant_instructions"]
    assert not readable(shown)
    office.admin.patch(path, headers=admin, json={"assistant_instructions": f"First. {shown}"})
    assert office.conn.execute("SELECT assistant_instructions FROM departments WHERE id = ?", (office.company.dept_a,)).fetchone()[0] == f"First. {exact}"


def test_what_an_earlier_version_had_kept_is_encrypted_and_shown_masked(office, tmp_path):
    """The rows of the version before hold it in the clear, and so does the index of the documents' words."""
    document = _upload(office)
    chat = new_conversation(office.member, office.csrf, office.company.dept_a)
    ask(office.member, office.csrf, chat, "hello")
    path = workspace_db.db_path()
    with sqlite3.connect(path) as raw:
        raw.execute("UPDATE messages SET content = ? WHERE role = 'user'", (TYPED,))
        raw.execute("UPDATE chunks SET text = ?", (HANDBOOK,))
    raw.close()
    assert readable(path.read_bytes().decode("latin-1") + path.with_name(path.name + "-wal").read_bytes().decode("latin-1"))
    page = office.member.get(f"/api/workspace/conversations/{chat}")
    assert not readable(page.text) and "[REDACTED:" in page.text
    ask(office.member, office.csrf, chat, "and now?")
    assert not readable(office.engine.calls[-1]["prompt"].split("The guest network")[0])
    assert earlier_text._databases(tmp_path / "data", threading.Event())
    office.conn.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchall()
    assert _kept(tmp_path) == []
    assert office.member.get(f"/api/workspace/documents/{document}").json()["status"] == "ready"
    office.engine.reply = None
    ask(office.member, office.csrf, chat, "when does the office open?")
    assert "opens at nine" in office.engine.calls[-1]["prompt"] and KEY in office.engine.calls[-1]["prompt"]      # it is found and read as before
    assert store_seal.SEALED.search(path.read_bytes().decode("latin-1")) and BODY not in path.read_bytes().decode("latin-1")
