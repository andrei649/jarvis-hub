"""WP-17 portable Workshop copies preserve history without promoting imported claims."""

from __future__ import annotations

import hashlib
import json

from fastapi import FastAPI
from fastapi.testclient import TestClient

from agents.core.routers import workshop_handoff
from agents.core.workshop_handoff import inspect_package, make_package
from agents.core.workshop_studio import WorkshopStudioStore


def _client(monkeypatch, store):
    monkeypatch.setattr(workshop_handoff, "get_workshop_store", lambda: store)
    app = FastAPI()
    app.include_router(workshop_handoff.router)
    app.dependency_overrides[workshop_handoff.admin_guard] = lambda: None
    return TestClient(app)


def test_preview_download_inspect_import_preserves_history_with_new_ids(monkeypatch, tmp_path):
    source = WorkshopStudioStore(tmp_path / "source.json")
    board = source.create_board(title="Project", context_refs=[{"kind": "file", "ref": "C:/private/notes.txt",
                                                                 "label": "Notes", "excerpt": "owned source"}])
    ref = source.get_board(board["id"])["context_refs"][0]
    receipt = {"instruction": "Draft", "base_version": 1, "prior_versions": [1], "comment_ids": [], "task_id": 44,
               "models": [{"model": "claimed-model"}], "sources": [{"kind": "file", "ref": ref["ref"],
               "label": ref["label"], "source_id": ref["source_id"], "sha256": ref["sha256"],
               "start_line": 1, "end_line": 1, "quote": "owned source"}]}
    card = source.add_card(board["id"], title="Artifact", content="first", source_receipt=receipt)
    source.update_card(board["id"], card["id"], {"content": "second", "author": "workshop:strict-local",
                                                  "summary": "Revision", "source_receipt": receipt})
    source.mutate_comment(board["id"], card["id"], {"text": "Check this"})
    target = WorkshopStudioStore(tmp_path / "target.json")
    client = _client(monkeypatch, source)
    preview_response = client.post(f"/api/workshop/boards/{board['id']}/handoff/preview")
    assert preview_response.status_code == 200
    preview = preview_response.json()["preview"]
    assert (preview["card_count"], preview["version_count"], preview["origin_verified"]) == (1, 2, False)
    source.update_card(board["id"], card["id"], {"content": "third after preview"})
    data = client.get(f"/api/workshop/handoff/download/{preview_response.json()['snapshot_id']}").content
    assert b"third after preview" not in data
    assert b"C:/private/notes.txt" not in data
    assert b"claimed-model" not in data and b'"task_id"' not in data
    assert inspect_package(data)[1]["sha256"] == preview["sha256"]
    monkeypatch.setattr(workshop_handoff, "get_workshop_store", lambda: target)
    inspected = client.post("/api/workshop/handoff/inspect", content=data, headers={"content-type": "application/json"})
    assert inspected.status_code == 200
    imported = client.post(f"/api/workshop/handoff/import?expected_sha256={preview['sha256']}",
                           content=data, headers={"content-type": "application/json"})
    assert imported.status_code == 201
    fresh = imported.json()["board"]
    assert fresh["id"] != board["id"] and fresh["cards"][0]["id"] != card["id"]
    assert fresh["context_refs"][0]["source_id"] != ref["source_id"]
    assert [v["content"] for v in fresh["cards"][0]["versions"]] == ["first", "second"]
    assert fresh["cards"][0]["versions"][-1]["author"] == "imported:unverified"
    assert fresh["cards"][0]["versions"][-1]["claimed_author"] == "workshop:strict-local"
    assert fresh["cards"][0]["versions"][-1]["source_receipt"]["imported_unverified"] is True
    assert fresh["cards"][0]["versions"][-1]["source_receipt"]["prior_versions"] == [1]
    assert "task_id" not in fresh["cards"][0]["versions"][-1]["source_receipt"]
    assert fresh["cards"][0]["comments"][0]["id"] != source.get_board(board["id"])["cards"][0]["comments"][0]["id"]
    assert WorkshopStudioStore(tmp_path / "target.json").get_board(fresh["id"])["cards"][0]["versions"][-1]["content"] == "second"


def test_tampering_and_oversize_refused_before_import(monkeypatch, tmp_path):
    store = WorkshopStudioStore(tmp_path / "boards.json")
    board = store.create_board(title="Project")
    store.add_card(board["id"], title="Card", content="first")
    data, preview = make_package(store.get_board(board["id"]))
    client = _client(monkeypatch, store)
    tampered = data.replace(b"first", b"other")
    assert client.post("/api/workshop/handoff/inspect", content=tampered,
                       headers={"content-type": "application/json"}).status_code == 422
    assert client.post(f"/api/workshop/handoff/import?expected_sha256={'0' * 64}", content=data,
                       headers={"content-type": "application/json"}).status_code == 422
    assert client.post("/api/workshop/handoff/inspect", content=b"x" * 2_000_001,
                       headers={"content-type": "application/json"}).status_code == 413
    malformed = json.loads(data)
    malformed["payload"]["board"]["links"] = [{"from_card_id": [], "to_card_id": "card-x", "label": "bad"}]
    malformed["sha256"] = hashlib.sha256(json.dumps(malformed["payload"], ensure_ascii=False,
                                                    sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    assert client.post("/api/workshop/handoff/inspect", json=malformed).status_code == 422
    assert len(store.list_boards()) == 1
    assert hashlib.sha256(json.dumps(json.loads(data)["payload"], ensure_ascii=False,
                                     sort_keys=True, separators=(",", ":")).encode()).hexdigest() == preview["sha256"]
