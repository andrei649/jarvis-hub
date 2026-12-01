"""Tests for the Beyond-Chat Nerva Visual Workshop (`/api/workshop/*`) & H011 checkpoint diff route."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from agents.core import workshop_studio
from agents.core.workshop_studio import WorkshopStudioError, WorkshopStudioStore


def test_workshop_store_seeds_starter_board_and_exports_markdown(tmp_path):
    store = WorkshopStudioStore(tmp_path / "boards.json")
    summaries = store.list_boards()
    assert len(summaries) == 1
    assert summaries[0]["card_count"] == 4
    board = store.get_board(summaries[0]["id"])
    assert "Nerva Beyond-Chat Workbench" in board["markdown_export"]
    assert len(board["links"]) == 2


def test_workshop_store_card_versions_diff_rollback_and_comments(tmp_path):
    store = WorkshopStudioStore(tmp_path / "boards.json", seed_default=False)
    board = store.create_board(
        title="Product Launch Studio",
        goal="Ship visual workbench",
        style_preset="architect",
        context_refs=[{"kind": "vault", "ref": "specs/v2", "label": "Spec v2"}],
    )
    bid = board["id"]
    card = store.add_card(
        bid,
        title="Service Flow",
        kind="diagram",
        content="graph TD\n  A[Client] --> B[Hub]",
    )
    cid = card["id"]

    updated = store.update_card(
        bid,
        cid,
        {"content": "graph TD\n  A[Client] --> B[Hub]\n  B --> C[Audit]"},
    )
    assert len(updated["versions"]) == 2

    diff = store.diff_card_versions(bid, cid, from_v=1, to_v=2)
    assert diff["stats"]["added"] >= 1
    assert any(r["kind"] == "add" for r in diff["rows"])

    # Add & resolve margin review comment
    with_cmt = store.mutate_comment(bid, cid, {"anchor": "B", "text": "Add rate limit note"})
    assert len(with_cmt["comments"]) == 1
    cmt_id = with_cmt["comments"][0]["id"]

    compiled = store.compile_refinement_prompt(bid, instruction="Apply review", card_id=cid)
    assert "Systems Architect" in compiled["prompt"]
    assert "Spec v2" in compiled["prompt"]
    assert "[Anchor: B] Add rate limit note" in compiled["prompt"]

    synth = store.synthesize_local_fallback(compiled, "Apply review")
    assert "B --> Rev1" in synth

    resolved = store.mutate_comment(bid, cid, {"resolve_comment_id": cmt_id, "resolved": True})
    assert resolved["comments"][0]["resolved"] is True

    # Non-destructive rollback to v1 creates v3
    rolled = store.update_card(bid, cid, {"rollback_to_version": 1})
    assert rolled["versions"][-1]["version"] == 3
    assert "C[Audit]" not in rolled["versions"][-1]["content"]

    with pytest.raises(WorkshopStudioError):
        store.get_board("nonexistent-board")


def test_workshop_http_routes_end_to_end(monkeypatch, tmp_path):
    store = WorkshopStudioStore(tmp_path / "http_boards.json")
    monkeypatch.setattr("agents.core.routers.workshop_studio.get_workshop_store", lambda: store)

    import agents.web as web

    client = TestClient(web.app)
    r_list = client.get("/api/workshop/boards")
    assert r_list.status_code == 200
    data = r_list.json()
    assert data["ok"] is True
    assert len(data["boards"]) == 1
    assert len(data["style_presets"]) == 5

    r_create = client.post(
        "/api/workshop/boards",
        json={
            "title": "API Board",
            "goal": "Test visual endpoints",
            "style_preset": "visual",
            "context_refs": [{"kind": "file", "ref": "README.md", "label": "README"}],
        },
    )
    assert r_create.status_code == 201
    bid = r_create.json()["board"]["id"]

    r_card = client.post(
        f"/api/workshop/boards/{bid}/cards",
        json={"title": "KPI Table", "kind": "data", "content": '[{"Metric":"FPS","Value":60}]'},
    )
    assert r_card.status_code == 201
    cid = r_card.json()["card"]["id"]

    r_cmt = client.post(
        f"/api/workshop/boards/{bid}/cards/{cid}/comments",
        json={"anchor": "FPS", "text": "Include p99 latency"},
    )
    assert r_cmt.status_code == 200

    r_ref = client.post(
        f"/api/workshop/boards/{bid}/refine",
        json={"instruction": "Expand metrics", "card_id": cid},
    )
    assert r_ref.status_code == 200
    assert r_ref.json()["card"]["versions"][-1]["version"] == 2

    r_diff = client.get(f"/api/workshop/boards/{bid}/cards/{cid}/diff?from_v=1&to_v=2")
    assert r_diff.status_code == 200
    assert r_diff.json()["ok"] is True

    r_del_card = client.delete(f"/api/workshop/boards/{bid}/cards/{cid}")
    assert r_del_card.status_code == 200

    r_del_board = client.delete(f"/api/workshop/boards/{bid}")
    assert r_del_board.status_code == 200


def test_backup_checkpoint_diff_route_rejects_invalid_and_serves_preview(monkeypatch):
    import agents.web as web

    monkeypatch.setattr(web, "_admin_credential_ok", lambda _tok: True)
    client = TestClient(web.app)

    bad = client.get(
        "/api/admin/backup/checkpoints/not a valid id!!/diff",
        headers={"X-Admin-Token": "adm"},
    )
    assert bad.status_code == 400

    monkeypatch.setattr(
        "agents.core.checkpoint_commands.diff_checkpoint",
        lambda ident, project=None: {"ok": True, "identifier": ident, "diff": "+hello"},
    )
    good = client.get(
        "/api/admin/backup/checkpoints/1/diff",
        headers={"X-Admin-Token": "adm"},
    )
    assert good.status_code == 200
    assert good.json()["diff"] == "+hello"
