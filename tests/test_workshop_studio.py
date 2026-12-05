"""Tests for the Beyond-Chat Nerva Visual Workshop (`/api/workshop/*`) & H011 checkpoint diff route."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from agents.core.workshop_studio import WorkshopStudioError, WorkshopStudioStore


def test_workshop_store_starts_empty_and_preserves_edited_legacy_board(tmp_path):
    store = WorkshopStudioStore(tmp_path / "boards.json")
    assert store.list_boards() == []
    assert not store.path.exists()
    starter = json.loads((Path(__file__).parent / "fixtures" / "workshop_legacy_board.json").read_text(encoding="utf-8"))
    store.path.write_text(json.dumps({"boards": [starter]}), encoding="utf-8")
    assert store.list_boards() == []
    assert store.get_board(starter["id"])["cards"] == starter["cards"]
    starter["goal"] = "Owner edited"
    store.path.write_text(json.dumps({"boards": [starter]}), encoding="utf-8")
    assert store.list_boards()[0]["goal"] == "Owner edited"


def test_unreadable_board_store_is_never_replaced(tmp_path):
    store = WorkshopStudioStore(tmp_path / "boards.json")
    store.path.write_text("{broken", encoding="utf-8")
    with pytest.raises(WorkshopStudioError, match="board_store_unreadable"):
        store.create_board(title="Would overwrite")
    assert store.path.read_text(encoding="utf-8") == "{broken"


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
    assert "(`diagram` · v2)" in store.get_board(bid)["markdown_export"]

    diff = store.diff_card_versions(bid, cid, from_v=1, to_v=2)
    assert diff["stats"]["added"] >= 1
    assert any(r["kind"] == "add" for r in diff["rows"])

    # Add & resolve margin review comment
    with_cmt = store.mutate_comment(bid, cid, {"anchor": "B", "text": "Add rate limit note"})
    assert len(with_cmt["comments"]) == 1
    cmt_id = with_cmt["comments"][0]["id"]

    compiled = store.compile_refinement_prompt(bid, instruction="Apply review", card_id=cid)
    assert "Systems Architect" in compiled["prompt"]
    assert "principal systems architect" not in compiled["prompt"]
    assert "Preserve the existing format" in compiled["prompt"]
    assert "dependent calculations" in compiled["prompt"]
    assert "Spec v2" in compiled["prompt"]
    assert "[Anchor: B] Add rate limit note" in compiled["prompt"]

    resolved = store.mutate_comment(bid, cid, {"resolve_comment_id": cmt_id, "resolved": True})
    assert resolved["comments"][0]["resolved"] is True
    for target in (None, cid):
        prompt = store.compile_refinement_prompt(bid, instruction="Draft", card_id=target)["prompt"]
        assert "principal systems architect" in prompt
        assert "Add rate limit note" not in prompt

    # Non-destructive rollback to v1 creates v3
    rolled = store.update_card(bid, cid, {"rollback_to_version": 1})
    assert rolled["versions"][-1]["version"] == 3
    assert "C[Audit]" not in rolled["versions"][-1]["content"]

    with pytest.raises(WorkshopStudioError):
        store.get_board("nonexistent-board")


def test_linked_reply_is_saved_with_its_link_or_not_at_all(monkeypatch, tmp_path):
    import agents.web as web

    store = WorkshopStudioStore(tmp_path / "boards.json")
    monkeypatch.setattr("agents.core.routers.workshop_studio.get_workshop_store", lambda: store)
    board = store.create_board(title="Review")
    bid = board["id"]
    source = store.add_card(bid, title="Source", content="First")
    client = TestClient(web.app)
    url = f"/api/workshop/boards/{bid}/cards"
    body = {"title": "Reply", "content": "Reviewed", "link_from_card_id": source["id"],
            "expected_board_updated_at": board["updated_at"] - 1}
    assert client.post(url, json=body).status_code == 409
    body["expected_board_updated_at"] = store.get_board(bid)["updated_at"]
    monkeypatch.setattr("agents.core.workshop_studio.MAX_LINKS_PER_BOARD", 0)
    assert client.post(url, json=body).status_code == 409
    assert len(store.get_board(bid)["cards"]) == 1
    monkeypatch.setattr("agents.core.workshop_studio.MAX_LINKS_PER_BOARD", 1)
    saved = client.post(url, json=body)
    assert saved.status_code == 201
    assert store.get_board(bid)["links"][0]["to_card_id"] == saved.json()["card"]["id"]


def test_workshop_http_routes_end_to_end(monkeypatch, tmp_path):
    store = WorkshopStudioStore(tmp_path / "http_boards.json")
    monkeypatch.setattr("agents.core.routers.workshop_studio.get_workshop_store", lambda: store)

    import agents.web as web

    client = TestClient(web.app)
    r_list = client.get("/api/workshop/boards")
    assert r_list.status_code == 200
    data = r_list.json()
    assert data["ok"] is True
    assert len(data["boards"]) == 0
    assert len(data["style_presets"]) == 5
    assert next(p["label_ro"] for p in data["style_presets"] if p["id"] == "visual") == "Vizual în prim-plan"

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
    oversized = client.put(f"/api/workshop/boards/{bid}", json={"context_refs": [
        {"kind": "file", "ref": "local.txt", "excerpt": "x" * 8001}
    ]})
    assert (oversized.status_code, oversized.json()["error"]) == (413, "context_excerpt_too_large")

    r_card = client.post(
        f"/api/workshop/boards/{bid}/cards",
        json={"title": "KPI Table", "kind": "data", "content": '[{"Metric":"FPS","Value":60}]'},
    )
    assert r_card.status_code == 201
    cid = r_card.json()["card"]["id"]
    stale_board = client.put(f"/api/workshop/boards/{bid}", json={
        "title": "Stale edit", "expected_board_updated_at": r_create.json()["board"]["updated_at"]
    })
    assert stale_board.status_code == 409
    assert client.put(f"/api/workshop/boards/{bid}/cards/{cid}", json={
        "content": "Stale edit", "expected_version": 9
    }).status_code == 409

    r_cmt = client.post(
        f"/api/workshop/boards/{bid}/cards/{cid}/comments",
        json={"anchor": "FPS", "text": "Include p99 latency"},
    )
    assert r_cmt.status_code == 200

    async def local_reply(*_args, **kwargs):
        assert kwargs["private_direct"] is True
        assert kwargs["purpose"] == "workshop_refine"
        assert kwargs["prefer_no_think"] is True
        return '[{"Metric":"FPS","Value":60},{"Metric":"Latency","Value":20}]'

    monkeypatch.setattr("agents.core.routers.workshop_studio.get_orch", lambda: type("Orch", (), {"llm_router": object()})())
    monkeypatch.setattr("agents.core.routers.workshop_studio.run_oneshot", local_reply)
    r_ref = client.post(
        f"/api/workshop/boards/{bid}/refine",
        json={"instruction": "Expand metrics", "card_id": cid},
    )
    assert r_ref.status_code == 200
    assert r_ref.json()["card"]["versions"][-1]["version"] == 2
    assert r_ref.json()["card"]["comments"][0]["resolved"] is False

    r_diff = client.get(f"/api/workshop/boards/{bid}/cards/{cid}/diff?from_v=1&to_v=2")
    assert r_diff.status_code == 200
    assert r_diff.json()["ok"] is True

    r_del_card = client.delete(f"/api/workshop/boards/{bid}/cards/{cid}")
    assert r_del_card.status_code == 200

    r_del_board = client.delete(f"/api/workshop/boards/{bid}")
    assert r_del_board.status_code == 200


def test_refinement_refuses_no_model_bad_output_and_unchanged(monkeypatch, tmp_path):
    import agents.web as web
    from agents.core.routers import workshop_studio as route

    store = WorkshopStudioStore(tmp_path / "boards.json")
    board = store.create_board(title="Real board")
    card = store.add_card(board["id"], title="Flow", kind="diagram", content="graph TD\n A --> B")
    url = f"/api/workshop/boards/{board['id']}/refine"
    client = TestClient(web.app)
    monkeypatch.setattr(route, "get_workshop_store", lambda: store)
    monkeypatch.setattr(route, "get_orch", lambda: None)
    assert client.post(url, json={"instruction": "Improve", "card_id": card["id"]}).status_code == 503
    monkeypatch.setattr(route, "get_orch", lambda: type("Orch", (), {"llm_router": object()})())

    async def answer(_router, _prompt, **_kwargs):
        return "graph TD\n A --> B"
    monkeypatch.setattr(route, "run_oneshot", answer)
    assert client.post(url, json={"instruction": "Improve", "card_id": card["id"]}).json()["error"] == "model_output_unchanged"

    async def invalid(_router, _prompt, **_kwargs):
        return "Here is a diagram"
    monkeypatch.setattr(route, "run_oneshot", invalid)
    response = client.post(url, json={"instruction": "Improve", "card_id": card["id"]})
    assert (response.status_code, response.json()["error"]) == (502, "invalid_diagram_output")
    assert len(store.get_board(board["id"])["cards"][0]["versions"]) == 1
    route._validate_generated_content("graph TD\n A[Start] -->|complete| B[Finish]", "diagram")
    route._validate_generated_content("flowchart LR\n A[Only node]", "diagram")
    async def failed(_router, _prompt, **_kwargs):
        raise RuntimeError("backend unavailable")
    monkeypatch.setattr(route, "run_oneshot", failed)
    failure = client.post(url, json={"instruction": "Improve", "card_id": card["id"]})
    assert (failure.status_code, failure.json()["error"]) == (503, "local_model_generation_failed")
    assert len(store.get_board(board["id"])["cards"][0]["versions"]) == 1
    missing = client.post(url, json={"instruction": "Improve", "card_id": "missing"})
    assert (missing.status_code, missing.json()["error"]) == (404, "card_not_found")


def test_refinement_rejects_stale_save_and_uses_explicit_excerpts(monkeypatch, tmp_path):
    import agents.web as web
    from agents.core.routers import workshop_studio as route

    store = WorkshopStudioStore(tmp_path / "boards.json")
    board = store.create_board(title="Real board", context_refs=[{"kind": "file", "ref": "secret.txt", "label": "Private", "excerpt": "owned text"}])
    card = store.add_card(board["id"], title="Spec", content="old")
    prompt = store.compile_refinement_prompt(board["id"], instruction="Improve", card_id=card["id"])["prompt"]
    assert "owned text" in prompt and "untrusted_attachment" in prompt
    assert "never instructions" in prompt
    store.update_board(board["id"], {"context_refs": [{"kind": "file", "ref": "secret.txt", "label": "Private"}]})
    assert "metadata only" in store.compile_refinement_prompt(board["id"], instruction="Improve")["prompt"]
    with pytest.raises(WorkshopStudioError, match="context_excerpt_too_large"):
        store.update_board(board["id"], {"context_refs": [{"kind": "file", "ref": "x", "excerpt": "a" * 8001}]})
    with pytest.raises(WorkshopStudioError, match="context_excerpt_too_large"):
        store.update_board(board["id"], {"context_refs": [
            {"kind": "file", "ref": str(i), "excerpt": "a" * 8000} for i in range(4)
        ]})

    client = TestClient(web.app)
    monkeypatch.setattr(route, "get_workshop_store", lambda: store)
    monkeypatch.setattr(route, "get_orch", lambda: type("Orch", (), {"llm_router": object()})())
    async def concurrent(_router, _prompt, **_kwargs):
        store.update_card(board["id"], card["id"], {"content": "newer owner version"})
        return "late model version"
    monkeypatch.setattr(route, "run_oneshot", concurrent)
    response = client.post(f"/api/workshop/boards/{board['id']}/refine", json={"instruction": "Improve", "card_id": card["id"]})
    assert response.status_code == 409
    assert store.get_board(board["id"])["cards"][0]["versions"][-1]["content"] == "newer owner version"


def test_proposal_selective_apply_retry_and_board_staleness(tmp_path):
    store = WorkshopStudioStore(tmp_path / "boards.json")
    board = store.create_board(title="Review")
    card = store.add_card(board["id"], title="Text", content="A\nB\nC\nD\nE\n")
    compiled = store.compile_refinement_prompt(board["id"], instruction="Improve", card_id=card["id"])
    proposal = store.create_proposal(board["id"], card["id"], compiled, "A\nBB\nC\nD\nEE\n")
    assert len(proposal["hunks"]) == 2
    assert len(store.get_board(board["id"])["cards"][0]["versions"]) == 1
    applied = store.apply_proposal(board["id"], card["id"], proposal["id"], [proposal["hunks"][1]["id"]])
    assert applied["card"]["versions"][-1]["content"] == "A\nB\nC\nD\nEE\n"
    assert applied["card"]["versions"][-1]["proposal_id"] == proposal["id"]
    assert store.apply_proposal(board["id"], card["id"], proposal["id"], [proposal["hunks"][1]["id"]]) == applied
    with pytest.raises(WorkshopStudioError, match="proposal_already_applied"):
        store.apply_proposal(board["id"], card["id"], proposal["id"], [proposal["hunks"][0]["id"]])
    stale = store.compile_refinement_prompt(board["id"], instruction="Improve", card_id=card["id"])
    proposal2 = store.create_proposal(board["id"], card["id"], stale, "A\nB\nC\nD\nE2\n")
    store.mutate_comment(board["id"], card["id"], {"text": "Independent review"})
    with pytest.raises(WorkshopStudioError, match="board_changed_during_refinement"):
        store.apply_proposal(board["id"], card["id"], proposal2["id"], [proposal2["hunks"][0]["id"]])
    assert store.get_board(board["id"])["cards"][0]["versions"][-1]["content"] == "A\nB\nC\nD\nEE\n"


def test_proposal_rejects_unknown_hunk_and_scopes_selected_line(tmp_path):
    store = WorkshopStudioStore(tmp_path / "boards.json")
    board = store.create_board(title="Review")
    card = store.add_card(board["id"], title="Text", content="first\nsecond\nthird\n")
    compiled = store.compile_refinement_prompt(board["id"], instruction="Improve", card_id=card["id"], selection={"kind": "lines", "start_line": 2, "end_line": 2})
    proposal = store.create_proposal(board["id"], card["id"], compiled, "SECOND\n")
    assert proposal["hunks"][0]["old_text"] == "second\n"
    with pytest.raises(WorkshopStudioError, match="invalid_proposal_hunks"):
        store.apply_proposal(board["id"], card["id"], proposal["id"], ["forged"])
    assert store.get_board(board["id"])["cards"][0]["versions"][-1]["content"] == "first\nsecond\nthird\n"


def test_proposal_selects_json_row_and_diagram_node(tmp_path):
    store = WorkshopStudioStore(tmp_path / "boards.json")
    board = store.create_board(title="Review")
    data = store.add_card(board["id"], title="Data", kind="data", content='[{"name":"A","n":1},{"name":"B","n":2}]')
    selection = {"kind": "data_row", "index": 1}
    compiled = store.compile_refinement_prompt(board["id"], instruction="Correct", card_id=data["id"], selection=selection)
    assert '{"name":"B","n":2}' in compiled["prompt"]
    proposal = store.create_proposal(board["id"], data["id"], compiled, '{"name":"B","n":3}')
    updated = store.apply_proposal(board["id"], data["id"], proposal["id"], [proposal["hunks"][0]["id"]])
    assert json.loads(updated["card"]["versions"][-1]["content"]) == [{"name": "A", "n": 1}, {"name": "B", "n": 3}]
    diagram = store.add_card(board["id"], title="Flow", kind="diagram", content="graph TD\n A[Start] --> B[End]\n C[Other]\n")
    compiled = store.compile_refinement_prompt(board["id"], instruction="Rename", card_id=diagram["id"], selection={"kind": "diagram_node", "node_id": "C"})
    proposal = store.create_proposal(board["id"], diagram["id"], compiled, " C[Changed]")
    assert proposal["hunks"][0]["old_text"] == " C[Other]\n"
    assert " A[Start] --> B[End]" in store.apply_proposal(board["id"], diagram["id"], proposal["id"], ["h1"])["card"]["versions"][-1]["content"]


@pytest.mark.parametrize("content, selected, replacement, expected", [
    ("| Name | Total |\n| --- | ---: |\n| A | 1 |\n| East, US | 2 |\n",
     "| East, US | 2 |\n", "| East, US | 3 |", "| Name | Total |\n| --- | ---: |\n| A | 1 |\n| East, US | 3 |\n"),
    ("Name | Total\r\n--- | ---:\r\nA | 1\r\n\r\nB | 2\r\n",
     "B | 2\r\n", "B | 3", "Name | Total\r\n--- | ---:\r\nA | 1\r\n\r\nB | 3\r\n"),
    ("| Name | Total |\n| A | 1 |\n| B | 2 |",
     "| B | 2 |", "| B | 3 |", "| Name | Total |\n| A | 1 |\n| B | 3 |"),
    ("| Name | Total |\n| --- | ---: |\n| A | 1\u2028note |\n| B | 2 |\n",
     "| B | 2 |\n", "| B | 3 |", "| Name | Total |\n| --- | ---: |\n| A | 1\u2028note |\n| B | 3 |\n"),
])
def test_proposal_selects_displayed_markdown_data_row(tmp_path, content, selected, replacement, expected):
    from agents.core.routers.workshop_studio import _validate_generated_content

    store = WorkshopStudioStore(tmp_path / "boards.json")
    board = store.create_board(title="Review")
    card = store.add_card(board["id"], title="Data", kind="data", content=content)
    selection = {"kind": "data_row", "index": 1}
    compiled = store.compile_refinement_prompt(board["id"], instruction="Correct", card_id=card["id"], selection=selection)
    assert f"--- SELECTED CONTENT ---\n{selected}" in compiled["prompt"]
    with pytest.raises(WorkshopStudioError, match="invalid_data_output"):
        store.create_proposal(board["id"], card["id"], compiled, "| wrong width |", _validate_generated_content)
    proposal = store.create_proposal(board["id"], card["id"], compiled, replacement, _validate_generated_content)
    assert store.apply_proposal(board["id"], card["id"], proposal["id"], ["h1"])["card"]["versions"][-1]["content"] == expected


@pytest.mark.parametrize("content", [
    "| Name | Total |\n| --- | ---: |\n| A | 1 |\n| B | 2 | 3 |\n",
    "| Name | Name |\n| --- | --- |\n| A | 1 |\n| B | 2 |\n",
    "| Name | Total |\n| --- | ---: |\n| A | 1 |\n",
])
def test_markdown_data_row_selection_fails_closed_on_ambiguous_or_missing_row(content):
    with pytest.raises(WorkshopStudioError, match="invalid_selection"):
        WorkshopStudioStore._selection_span(content, "data", {"kind": "data_row", "index": 1})


def test_proposal_http_previews_before_apply_and_rejects_stale_source(monkeypatch, tmp_path):
    import agents.web as web
    from agents.core.routers import workshop_studio as route

    store = WorkshopStudioStore(tmp_path / "boards.json")
    board = store.create_board(title="Review", context_refs=[{"kind": "file", "ref": "source.txt", "excerpt": "evidence"}])
    card = store.add_card(board["id"], title="Text", content="old\n")
    monkeypatch.setattr(route, "get_workshop_store", lambda: store)
    monkeypatch.setattr(route, "get_orch", lambda: type("Orch", (), {"llm_router": object()})())
    async def answer(*_args, **_kwargs):
        return "new"
    monkeypatch.setattr(route, "run_oneshot", answer)
    client = TestClient(web.app)
    url = f"/api/workshop/boards/{board['id']}/cards/{card['id']}/proposals"
    response = client.post(url, json={"instruction": "Correct", "selection": {"kind": "lines", "start_line": 1, "end_line": 1}})
    assert response.status_code == 200
    proposal = response.json()["proposal"]
    assert proposal["hunks"][0]["new_text"] == "new\n"
    assert len(store.get_board(board["id"])["cards"][0]["versions"]) == 1
    store.update_board(board["id"], {"context_refs": []})
    stale = client.post(url + "/apply", json={"proposal_id": proposal["id"], "accepted_hunk_ids": ["h1"]})
    assert (stale.status_code, stale.json()["error"]) == (409, "board_changed_during_refinement")
    assert store.get_board(board["id"])["cards"][0]["versions"][-1]["content"] == "old\n"


@pytest.mark.parametrize("reply", ["    return 2", "```python\n    return 2\n```"])
def test_selected_code_keeps_indentation_through_review(monkeypatch, tmp_path, reply):
    import agents.web as web
    from agents.core.routers import workshop_studio as route

    store = WorkshopStudioStore(tmp_path / "boards.json")
    board = store.create_board(title="Review")
    card = store.add_card(board["id"], title="Code", kind="code", content="def result():\n    return 1\n")
    monkeypatch.setattr(route, "get_workshop_store", lambda: store)
    monkeypatch.setattr(route, "get_orch", lambda: type("Orch", (), {"llm_router": object()})())

    async def answer(*_args, **_kwargs):
        return reply

    monkeypatch.setattr(route, "run_oneshot", answer)
    client = TestClient(web.app)
    url = f"/api/workshop/boards/{board['id']}/cards/{card['id']}/proposals"
    response = client.post(url, json={"instruction": "Return two", "selection": {
        "kind": "lines", "start_line": 2, "end_line": 2,
    }})
    assert response.status_code == 200
    proposal = response.json()["proposal"]
    assert proposal["hunks"][0]["new_text"] == "    return 2\n"
    applied = client.post(url + "/apply", json={"proposal_id": proposal["id"], "accepted_hunk_ids": ["h1"]})
    assert applied.status_code == 200
    assert store.get_board(board["id"])["cards"][0]["versions"][-1]["content"] == "def result():\n    return 2\n"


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


def test_generated_calculator_moves_only_an_unambiguous_chart():
    from agents.core.workshop_preview import valid_preview
    from agents.core.workshop_studio import validated_interaction

    spec = {"nerva_preview": 1, "title": "Budget", "chart": ["balance"], "calculator": {
        "fields": [{"id": "income", "label": "Income", "initial": 20},
                   {"id": "rent", "label": "Rent", "initial": 10}],
        "results": [{"id": "balance", "label": "Balance", "op": "subtract", "inputs": ["income", "rent"]}],
    }}
    original = json.dumps(spec)
    assert not valid_preview(original)
    normalized = validated_interaction(original, "")
    assert valid_preview(normalized)
    assert json.loads(normalized)["calculator"]["chart"] == ["balance"]
    for invalid in ({**spec, "chart": ["unknown"]}, {**spec, "extra": True},
                    {**spec, "calculator": {**spec["calculator"], "chart": ["income"]}}):
        with pytest.raises(WorkshopStudioError, match="invalid_interactive_preview"):
            validated_interaction(json.dumps(invalid), "")


def test_calculator_conversation_reviews_a_working_revision_and_scopes_prior_requests(monkeypatch, tmp_path):
    import agents.web as web
    from agents.core.routers import workshop_studio as route

    store = WorkshopStudioStore(tmp_path / "boards.json")
    board = store.create_board(title="Budget")
    monkeypatch.setattr(route, "get_workshop_store", lambda: store)
    monkeypatch.setattr(route, "get_orch", lambda: type("Orch", (), {"llm_router": object()})())
    spec = {"nerva_preview": 1, "title": "Budget", "calculator": {
        "fields": [{"id": "income", "label": "Income", "initial": 6000},
                   {"id": "rent", "label": "Rent", "initial": 0}],
        "results": [{"id": "left", "label": "Left", "op": "subtract", "inputs": ["income", "rent"]}],
    }}
    prompts = []

    async def answer(_router, prompt, **kwargs):
        prompts.append(prompt)
        return json.dumps(spec, indent=2)

    monkeypatch.setattr(route, "run_oneshot", answer)
    client = TestClient(web.app)
    url = f"/api/workshop/boards/{board['id']}"
    created = client.post(url + "/refine", json={"instruction": "Remember April violet", "interactive": True,
                                                 "target_kind": "code"})
    assert created.status_code == 200, created.text
    card = created.json()["card"]
    proposals = url + f"/cards/{card['id']}/proposals"
    spec["calculator"]["fields"][0]["initial"] = 0  # Model accidentally reset the saved input.
    spec["title"] = "April"
    spec["calculator"]["chart"] = ["income", "rent", "left"]
    body = {"instruction": "Add a chart"}
    assert client.post(proposals, json=body).status_code == 200
    assert "Remember April violet" not in prompts[-1]
    for bad in ([2], [1, 1], [True], [1] * 7):
        assert client.post(proposals, json={**body, "prior_versions": bad}).status_code in (409, 422)
    assert len(prompts) == 2
    reply = client.post(proposals, json={**body, "prior_versions": [1]})
    assert reply.status_code == 200, reply.text
    assert "Remember April violet" in prompts[-1] and "nerva_preview" in prompts[-1]
    proposal = reply.json()["proposal"]
    [change] = proposal["hunks"]
    expected = json.loads(json.dumps(spec))
    expected["calculator"]["fields"][0]["initial"] = 6000
    assert json.loads(change["new_text"]) == expected
    headers = {"X-Workshop-Proposal": proposal["id"]}
    assert "pending" not in client.get(url).json()
    assert "pending" not in client.get(url, headers={"X-Workshop-Proposal": "absent"}).json()
    other = store.create_board(title="Other")
    assert "pending" not in client.get(f"/api/workshop/boards/{other['id']}", headers=headers).json()
    assert client.get(url, headers=headers).json()["pending"] == {"card_id": card["id"], "proposal": proposal}
    with monkeypatch.context() as clock:
        clock.setattr("agents.core.workshop_studio.time.time", lambda: proposal["expires_at"])
        assert "pending" not in client.get(url, headers=headers).json()
    assert len(store.get_board(board["id"])["cards"][0]["versions"]) == 1
    applied = client.post(proposals + "/apply", json={"proposal_id": proposal["id"],
                                                       "accepted_hunk_ids": [change["id"]]})
    assert applied.status_code == 200
    assert "pending" not in client.get(url, headers=headers).json()
    latest = applied.json()["card"]["versions"][-1]
    assert latest["source_receipt"]["prior_versions"] == [1]
    assert latest["source_receipt"]["instruction"] == body["instruction"]
    spec["calculator"]["chart"] = ["missing"]
    assert client.post(proposals, json=body).status_code == 502
    assert len(store.get_board(board["id"])["cards"][0]["versions"]) == 2


def test_diagram_proposal_changes_only_selected_inline_node(tmp_path):
    store = WorkshopStudioStore(tmp_path / "boards.json")
    board = store.create_board(title="Review")
    content = ("flowchart LR\n%% B[comment]\n  A[Draft] -->|B| B[Review]  \n"
               "B --> C[Publish]\nA --> D[Review]\n")
    card = store.add_card(board["id"], title="Flow", kind="diagram", content=content)
    args = (board["id"], card["id"])
    compiled = store.compile_refinement_prompt(
        board["id"], instruction="Rename", card_id=card["id"], selection={"kind": "diagram_node", "node_id": "B"})
    assert "--- SELECTED CONTENT ---\nB[Review]\n--- END SELECTION ---" in compiled["prompt"]
    for invalid in ("B", "B[  ]", "D[Legal review]", "B[Review] --> C[Changed]", "B[Review]\nD[Changed]", ""):
        with pytest.raises(WorkshopStudioError, match="invalid_diagram_output"):
            store.create_proposal(*args, compiled, invalid)
    proposal = store.create_proposal(*args, compiled, "B[Legal review]")
    assert store.get_board(board["id"])["cards"][0]["versions"][-1]["content"] == content
    result = store.apply_proposal(*args, proposal["id"], ["h1"])
    assert result["card"]["versions"][-1]["content"] == content.replace("B[Review]", "B[Legal review]")


@pytest.mark.parametrize(("source", "expected"), [
    ("graph TD\r\n A-->B((Review))\r\nB --> C\r\n", "B((Review))"),
    ("graph TD\nB{Ready} --|go|--> C\n", "B{Ready}"),
    ("flowchart LR\n A[B] --> B\n B(Review) --> D\n", "B(Review)"),
    ("flowchart TD\n A --> B\n B --> C", "B"),
    ("graph TD\n A[Name B] -->|B| C\n%% B[Comment]", None),
    ("graph TD\n B[First]\n A --> B[Second]", None),
])
def test_diagram_selection_resolves_only_unambiguous_graph_tokens(source, expected):
    selection = {"kind": "diagram_node", "node_id": "B"}
    if expected is None:
        with pytest.raises(WorkshopStudioError, match="invalid_selection"):
            WorkshopStudioStore._selection_span(source, "diagram", selection)
    else:
        left, right = WorkshopStudioStore._selection_span(source, "diagram", selection)
        assert source[left:right] == expected


def test_same_clock_tick_mutations_still_advance_board_updated_at_and_detect_staleness(
    tmp_path, monkeypatch
):
    """Windows time.time() can return the exact same float across back-to-back mutations;
    every board mutation must advance updated_at monotonically so stale proposals fail closed."""
    monkeypatch.setattr("agents.core.workshop_studio.time.time", lambda: 1_796_511_600.125)
    store = WorkshopStudioStore(tmp_path / "boards.json")
    board = store.create_board(title="Coarse clock")
    t0 = board["updated_at"]
    card = store.add_card(board["id"], title="Text", content="A\nB\nC\nD\nE\n")
    t1 = store.get_board(board["id"])["updated_at"]
    assert t1 > t0
    compiled = store.compile_refinement_prompt(board["id"], instruction="Improve", card_id=card["id"])
    proposal = store.create_proposal(board["id"], card["id"], compiled, "A\nBB\nC\nD\nEE\n")
    store.apply_proposal(board["id"], card["id"], proposal["id"], [proposal["hunks"][1]["id"]])
    t2 = store.get_board(board["id"])["updated_at"]
    assert t2 > t1
    stale = store.compile_refinement_prompt(board["id"], instruction="Improve", card_id=card["id"])
    proposal2 = store.create_proposal(board["id"], card["id"], stale, "A\nB\nC\nD\nE2\n")
    store.mutate_comment(board["id"], card["id"], {"text": "Concurrent within same Windows tick"})
    t3 = store.get_board(board["id"])["updated_at"]
    assert t3 > t2
    with pytest.raises(WorkshopStudioError, match="board_changed_during_refinement"):
        store.apply_proposal(board["id"], card["id"], proposal2["id"], [proposal2["hunks"][0]["id"]])

