"""WP-08: stable workshop search and exact version reopening."""

from __future__ import annotations

from fastapi.testclient import TestClient

from agents.core.routers import workshop_search
from agents.core.workshop_studio import WorkshopStudioStore


def test_search_reopens_exact_version_amid_duplicate_titles_and_restart(tmp_path):
    path = tmp_path / "boards.json"
    store = WorkshopStudioStore(path)
    first = store.create_board(title="Project")
    second = store.create_board(title="Project")
    card = store.add_card(first["id"], title="Artifact", content="needle old")
    store.update_card(first["id"], card["id"], {"content": "needle new"})
    store.add_card(second["id"], title="Artifact", content="needle other")
    restarted = WorkshopStudioStore(path)
    hits = workshop_search.search_workshop(restarted, "needle")["hits"]
    assert {(hit["board_id"], hit.get("version")) for hit in hits if hit["kind"] == "artifact"} >= {
        (first["id"], 1), (first["id"], 2), (second["id"], 1),
    }
    old = workshop_search.inspect_workshop(restarted, first["id"], card_id=card["id"], version=1)
    assert old["content"] == "needle old"
    assert old["version"] == 1
    assert old["board_id"] == first["id"] and old["card_id"] == card["id"]


def test_search_source_identity_survives_move_and_detachment(tmp_path):
    store = WorkshopStudioStore(tmp_path / "boards.json")
    board = store.create_board(title="Project", context_refs=[{"kind": "file", "ref": "old.csv", "label": "Old source", "excerpt": "needle source"}])
    ref = store.get_board(board["id"])["context_refs"][0]
    card = store.add_card(board["id"], title="Chart", content="artifact", source_receipt={"sources": [{
        "source_id": ref["source_id"], "sha256": ref["sha256"], "kind": "file", "ref": "old.csv",
        "label": "Old source", "start_line": 1, "end_line": 1, "quote": "needle source",
    }]})
    store.update_board(board["id"], {"context_refs": [{**ref, "ref": "moved.csv", "label": "Moved source"}]})
    source = workshop_search.inspect_workshop(store, board["id"], source_id=ref["source_id"])
    assert source["source"]["ref"] == "moved.csv"
    assert source["used_by"][0]["card_id"] == card["id"]
    assert workshop_search.inspect_workshop(store, board["id"], card_id=card["id"], version=1)["dependencies"]["sources"][0]["status"] == "current"
    store.update_board(board["id"], {"context_refs": []})
    detached = workshop_search.inspect_workshop(store, board["id"], card_id=card["id"], version=1)
    assert detached["dependencies"]["sources"][0]["status"] == "detached"
    assert workshop_search.search_workshop(store, "Old source")["hits"]


def test_search_skips_metadata_only_source_without_reopenable_identity(tmp_path):
    store = WorkshopStudioStore(tmp_path / "boards.json")
    store.create_board(title="Project", context_refs=[{"kind": "file", "ref": "missing.txt", "label": "Metadata only"}])
    assert not [hit for hit in workshop_search.search_workshop(store, "Metadata only")["hits"] if hit["kind"] == "source"]


def test_search_http_is_bounded_and_inspect_404(monkeypatch, tmp_path):
    from fastapi import FastAPI

    store = WorkshopStudioStore(tmp_path / "boards.json")
    board = store.create_board(title="Project")
    monkeypatch.setattr(workshop_search, "get_workshop_store", lambda: store)
    app = FastAPI()
    app.include_router(workshop_search.router)
    app.dependency_overrides[workshop_search.user_guard] = lambda: None
    client = TestClient(app)
    assert client.get("/api/workshop/search?query=Project").json()["hits"][0]["board_id"] == board["id"]
    assert client.get("/api/workshop/search", params={"query": "x" * 121}).status_code == 422
    assert client.get(f"/api/workshop/inspect?board_id={board['id']}&card_id=missing").status_code == 404
