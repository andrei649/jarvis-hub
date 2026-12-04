"""Named Workshop publication through real Workspace sessions and approvals."""

from __future__ import annotations

from fastapi.testclient import TestClient

from agents.core.routers import workspace_approvals, workspace_auth, workspace_workshop_publications
from agents.core.workshop_handoff import make_package, snapshot_cache
from agents.core.workshop_studio import WorkshopStudioStore
from tests.support.workspace_fixtures import (  # noqa: F401
    authed,
    db,
    login,
    make_app,
    make_department,
    make_user,
    seed_org,
    ws,
)


def _snapshot(store, board_id):
    data, preview = make_package(store.get_board(board_id))
    return data, preview, snapshot_cache.add(data, preview)


def test_named_publication_approval_rollback_and_revocation(ws, monkeypatch, tmp_path):
    conn = db()
    seed_org(conn)
    department = make_department(conn, "Local workshop")
    owner = make_user(conn, role="member", department_ids=[department])
    approver = make_user(conn, role="admin", department_ids=[department])
    recipient = make_user(conn, role="member", department_ids=[department])
    outsider = make_user(conn, role="member", department_ids=[department])
    store = WorkshopStudioStore(tmp_path / "boards.json")
    board = store.create_board(title="Private board")
    card = store.add_card(board["id"], title="Artifact", content="first")
    _, preview, snapshot_id = _snapshot(store, board["id"])
    monkeypatch.setattr(workspace_workshop_publications, "get_workshop_store", lambda: store)

    app = make_app(workspace_auth.router, workspace_approvals.router,
                   workspace_workshop_publications.router)
    app.dependency_overrides[workspace_workshop_publications.admin_guard] = lambda: None
    clients = [TestClient(app) for _ in range(4)]
    owner_client, admin_client, recipient_client, outsider_client = clients
    owner_csrf, admin_csrf, recipient_csrf, outsider_csrf = [
        login(client, user.email) for client, user in zip(
            clients, (owner, approver, recipient, outsider), strict=True)
    ]
    assert owner_client.get("/api/workspace/workshop-publications/recipients").status_code == 200
    created = owner_client.post("/api/workspace/workshop-publications", json={
        "snapshot_id": snapshot_id, "expected_sha256": preview["sha256"], "board_id": board["id"],
        "recipient_ids": [recipient.id],
    }, headers=authed(owner_client, owner_csrf))
    assert created.status_code == 201, created.text
    draft = created.json()
    pub_id, rev1 = draft["publication_id"], draft["revision_id"]
    path = f"/api/workspace/workshop-publications/{pub_id}"
    assert recipient_client.get(f"{path}/download").status_code == 404
    assert outsider_client.get(path).status_code == 404
    assert recipient_client.get("/api/workspace/workshop-publications").json()["items"] == []

    def request_approval(revision, sha, expected):
        generation = owner_client.get(path).json()["generation"]
        response = owner_client.post(f"{path}/activate", json={
            "revision_id": revision, "sha256": sha, "expected_current_revision_id": expected,
            "expected_generation": generation,
        }, headers=authed(owner_client, owner_csrf))
        assert response.status_code == 201, response.text
        assert response.json()["status"] == "pending"
        return response.json()["id"]

    def approve(approval_id):
        response = admin_client.post(f"/api/workspace/approvals/{approval_id}/decide",
                                     json={"decision": "approve", "note": "Reviewed digest"},
                                     headers=authed(admin_client, admin_csrf))
        assert response.status_code == 200, response.text
        assert response.json()["status"] == "approved"

    approval1 = request_approval(rev1, draft["sha256"], None)
    review = admin_client.get(f"/api/workspace/approvals/{approval1}").json()["payload"]
    assert review["recipients"] == [{"id": recipient.id, "name": recipient.name,
                                      "email": recipient.email}]
    assert review["review_preview"]["cards"][0]["latest_excerpt"] == "first"
    assert review["sha256"] == preview["sha256"]
    duplicate = owner_client.post(f"{path}/activate", json={
        "revision_id": rev1, "sha256": draft["sha256"],
        "expected_current_revision_id": None, "expected_generation": 0,
    }, headers=authed(owner_client, owner_csrf))
    assert duplicate.status_code == 409 and duplicate.json()["error"] == "already_requested"
    assert recipient_client.get(f"{path}/download").status_code == 404
    assert recipient_client.post(f"/api/workspace/approvals/{approval1}/decide",
                                 json={"decision": "approve"},
                                 headers=authed(recipient_client, recipient_csrf)).status_code in (403, 404)
    approve(approval1)
    first_copy = recipient_client.get(f"{path}/download")
    assert first_copy.status_code == 200
    assert b"first" in first_copy.content
    assert outsider_client.get(f"{path}/download").status_code == 404

    store.update_card(board["id"], card["id"], {"content": "second"})
    _, preview2, snapshot2 = _snapshot(store, board["id"])
    second = owner_client.post(f"{path}/revisions", json={
        "snapshot_id": snapshot2, "expected_sha256": preview2["sha256"], "board_id": board["id"],
    }, headers=authed(owner_client, owner_csrf))
    assert second.status_code == 201, second.text
    rev2 = second.json()["revision_id"]
    approval2 = request_approval(rev2, preview2["sha256"], rev1)
    approve(approval2)
    assert b"second" in recipient_client.get(f"{path}/download").content
    assert first_copy.content != recipient_client.get(f"{path}/download").content

    rollback = request_approval(rev1, preview["sha256"], rev2)
    approve(rollback)
    assert recipient_client.get(f"{path}/download").content == first_copy.content
    stale_aba = owner_client.post(f"{path}/activate", json={
        "revision_id": rev2, "sha256": preview2["sha256"],
        "expected_current_revision_id": rev1, "expected_generation": 1,
    }, headers=authed(owner_client, owner_csrf))
    assert stale_aba.status_code == 409 and stale_aba.json()["error"] == "stale_publication"
    revoked = owner_client.post(f"{path}/recipients/{recipient.id}/revoke",
                                headers=authed(owner_client, owner_csrf))
    assert revoked.status_code == 200
    assert recipient_client.get(f"{path}/download").status_code == 404
    assert recipient_client.get("/api/workspace/workshop-publications").json()["items"] == []
    assert owner_client.get(path).json()["current_revision_id"] == rev1
    assert b"first" in first_copy.content  # a previously downloaded copy cannot be recalled
    assert outsider_client.get(path).status_code == 404
    conn.close()


def test_digest_and_stale_activation_rejected(ws, monkeypatch, tmp_path):
    conn = db()
    seed_org(conn)
    dept = make_department(conn, "Local workshop")
    owner = make_user(conn, role="member", department_ids=[dept])
    approver = make_user(conn, role="admin", department_ids=[dept])
    recipient = make_user(conn, role="member", department_ids=[dept])
    store = WorkshopStudioStore(tmp_path / "boards.json")
    board = store.create_board(title="Board")
    store.add_card(board["id"], title="Card", content="v1")
    _, preview, token = _snapshot(store, board["id"])
    monkeypatch.setattr(workspace_workshop_publications, "get_workshop_store", lambda: store)
    app = make_app(workspace_auth.router, workspace_approvals.router,
                   workspace_workshop_publications.router)
    app.dependency_overrides[workspace_workshop_publications.admin_guard] = lambda: None
    client = TestClient(app)
    csrf = login(client, owner.email)
    wrong = client.post("/api/workspace/workshop-publications", json={
        "snapshot_id": token, "expected_sha256": "0" * 64, "board_id": board["id"], "recipient_ids": [recipient.id],
    }, headers=authed(client, csrf))
    assert wrong.status_code == 409
    assert conn.execute("SELECT COUNT(*) FROM workshop_publications").fetchone()[0] == 0
    created = client.post("/api/workspace/workshop-publications", json={
        "snapshot_id": token, "expected_sha256": preview["sha256"], "board_id": board["id"], "recipient_ids": [recipient.id],
    }, headers=authed(client, csrf))
    assert created.status_code == 201
    item = created.json()
    stale = client.post(f"/api/workspace/workshop-publications/{item['publication_id']}/activate",
                        json={"revision_id": item["revision_id"], "sha256": preview["sha256"],
                              "expected_current_revision_id": 999, "expected_generation": 0}, headers=authed(client, csrf))
    assert stale.status_code == 409
    forged = client.post(f"/api/workspace/workshop-publications/{item['publication_id']}/activate",
                         json={"revision_id": item["revision_id"], "sha256": "0" * 64,
                               "expected_current_revision_id": None, "expected_generation": 0}, headers=authed(client, csrf))
    assert forged.status_code == 409
    requested = client.post(f"/api/workspace/workshop-publications/{item['publication_id']}/activate",
                            json={"revision_id": item["revision_id"], "sha256": preview["sha256"],
                                  "expected_current_revision_id": None, "expected_generation": 0},
                            headers=authed(client, csrf))
    assert requested.status_code == 201 and requested.json()["status"] == "pending"
    assert client.post(f"/api/workspace/workshop-publications/{item['publication_id']}/recipients/{recipient.id}/revoke",
                       headers=authed(client, csrf)).status_code == 200
    admin = TestClient(app)
    admin_csrf = login(admin, approver.email)
    decided = admin.post(f"/api/workspace/approvals/{requested.json()['id']}/decide",
                         json={"decision": "approve"}, headers=authed(admin, admin_csrf))
    assert decided.status_code == 200 and decided.json()["status"] == "failed"
    assert decided.json()["error_code"] == "stale_recipients"
    assert client.get(f"/api/workspace/workshop-publications/{item['publication_id']}").json()["current_revision_id"] is None
    conn.close()
