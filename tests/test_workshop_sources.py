"""Source range identity and immutable citation evidence on the public Workshop routes."""

import pytest
from fastapi.testclient import TestClient

from agents.core.workshop_studio import WorkshopStudioError, WorkshopStudioStore


def test_galaxy_binding_survives_replacement_and_rejects_stale_board(monkeypatch, tmp_path):
    import agents.web as web
    from agents.core.routers import workshop_studio as routes

    store = WorkshopStudioStore(tmp_path / "boards.json")
    monkeypatch.setattr(routes, "get_workshop_store", lambda: store)
    client = TestClient(web.app)
    path = "/api/workshop/boards"
    bound = {"kind": "vault", "ref": "Plan.md", "excerpt": "First", "galaxy_id": "a" * 64}
    legacy = {"kind": "vault", "ref": "Other.md", "excerpt": "Keep"}
    response = client.post(path, json={"title": "Notes", "context_refs": [bound, legacy]})
    assert response.status_code == 201, response.text
    path += "/" + response.json()["board"]["id"]
    board = client.get(path).json()["board"]
    current, other = board["context_refs"]
    assert current["galaxy_id"] == bound["galaxy_id"] and "galaxy_id" not in other
    change = {"expected_board_updated_at": board["updated_at"],
              "context_refs": [{**current, "excerpt": "Second"}, other]}
    assert client.put(path, json=change).status_code == 200
    assert client.put(path, json=change).status_code == 409
    updated, untouched = client.get(path).json()["board"]["context_refs"]
    assert updated["source_id"] == current["source_id"] and updated["galaxy_id"] == bound["galaxy_id"]
    assert updated["sha256"] != current["sha256"] and untouched == other
    for invalid in ({"kind": "file"}, {"galaxy_id": "bad"}, {"excerpt": None}):
        assert client.put(path, json={"context_refs": [{**bound, **invalid}]}).status_code in (400, 422)
    assert client.get(path).json()["board"]["context_refs"] == [updated, untouched]


def test_selected_source_roundtrip_replace_and_detach(monkeypatch, tmp_path):
    import agents.web as web
    from agents.core.routers import workshop_studio as routes

    store = WorkshopStudioStore(tmp_path / "boards.json")
    monkeypatch.setattr(routes, "get_workshop_store", lambda: store)
    monkeypatch.setattr(routes, "get_orch", lambda: type("Orch", (), {"llm_router": object()})())
    async def answer(router, prompt, **kwargs):
        assert "South,4,11" in prompt
        assert "region,units,price" not in prompt
        assert "North,7,9" not in prompt
        assert "unrelated attachment" not in prompt
        return "South accounts for 44."
    monkeypatch.setattr(routes, "run_oneshot", answer)
    client = TestClient(web.app)
    board = client.post("/api/workshop/boards", json={"title": "Regions", "context_refs": [
        {"kind": "file", "ref": "units.csv", "excerpt": "region,units,price\nNorth,7,9\nSouth,4,11\n"},
        {"kind": "file", "ref": "units.csv", "excerpt": "unrelated attachment"},
    ]}).json()["board"]
    api = "/api/workshop/boards/" + board["id"]
    refs = client.get(api).json()["board"]["context_refs"]
    src = refs[0]
    assert src["source_id"] != refs[1]["source_id"]
    selection = {"source_id": src["source_id"], "sha256": src["sha256"], "start_line": 3, "end_line": 3}
    request = {"instruction": "Calculate South's value", "target_kind": "note", "source_range": selection}
    response = client.post(api + "/refine", json=request)
    assert response.status_code == 200, response.text
    def saved():
        return client.get(api).json()["board"]["cards"][0]["versions"][0]["source_receipt"]
    receipt = saved()
    assert receipt["instruction"] == request["instruction"]
    assert receipt["models"] == []  # the stub has no observed physical dispatch
    assert len(receipt["prompt_sha256"]) == 64
    cite, = receipt["sources"]
    assert (cite["start_line"], cite["end_line"], cite["quote"], cite["status"]) == (3, 3, "South,4,11\n", "current")
    refs[0]["excerpt"] = refs[0]["excerpt"].replace("South,4", "South,5")
    assert client.put(api, json={"context_refs": refs}).status_code == 200
    assert saved()["sources"][0]["status"] == "changed"
    assert client.post(api + "/refine", json=request).status_code == 409
    assert client.put(api, json={"context_refs": refs[1:]}).status_code == 200
    old = saved()["sources"][0]
    assert (old["quote"], old["status"]) == ("South,4,11\n", "detached")
    markdown = client.get(api).json()["board"]["markdown_export"]
    assert "units.csv" in markdown and "L3" in markdown and "South,4,11" in markdown


def test_first_line_context_requires_opt_in_and_keeps_separate_receipts(tmp_path):
    from agents.core.workshop_handoff import import_package, inspect_package, make_package

    store = WorkshopStudioStore(tmp_path / "boards.json")
    board = store.create_board(title="Regions", context_refs=[
        {"kind": "file", "ref": "units.csv", "excerpt": "region,units,price\nNorth,7,9\nSouth,4,11\n"},
    ])
    source = store.get_board(board["id"])["context_refs"][0]
    selection = {"source_id": source["source_id"], "sha256": source["sha256"],
                 "start_line": 3, "end_line": 3}
    default = store.compile_refinement_prompt(board["id"], instruction="Calculate South's value",
                                              source_range=selection)
    assert "region,units,price" not in default["prompt"]
    assert [cite["quote"] for cite in default["source_receipt"]["sources"]] == ["South,4,11\n"]

    selected = store.compile_refinement_prompt(
        board["id"], instruction="Calculate South's value",
        source_range={**selection, "include_first_line": True})
    prompt = selected["prompt"]
    assert prompt.index("L1–L1") < prompt.index("L3–L3")
    assert "region,units,price" in prompt and "South,4,11" in prompt
    assert "North,7,9" not in prompt
    citations = selected["source_receipt"]["sources"]
    assert [(cite["start_line"], cite["end_line"], cite["quote"]) for cite in citations] == [
        (1, 1, "region,units,price\n"), (3, 3, "South,4,11\n")]
    assert all(cite["source_id"] == source["source_id"] and cite["sha256"] == source["sha256"]
               for cite in citations)

    first = store.compile_refinement_prompt(
        board["id"], instruction="Use the header",
        source_range={**selection, "start_line": 1, "end_line": 1, "include_first_line": True})
    assert len(first["source_receipt"]["sources"]) == 1
    card = store.add_card(board["id"], title="South value", kind="note", content="44",
                          source_receipt=selected["source_receipt"])
    presented = store.get_board(board["id"])
    assert presented["markdown_export"].count("**Source**") == 2
    package, preview = make_package(presented)
    payload, _ = inspect_package(package)
    packaged = payload["board"]["cards"][0]["versions"][0]["source_receipt"]["sources"]
    assert [(cite["start_line"], cite["quote"]) for cite in packaged] == [
        (1, "region,units,price\n"), (3, "South,4,11\n")]
    imported = import_package(WorkshopStudioStore(tmp_path / "imported.json"), package,
                              preview["sha256"])
    assert len(imported["cards"][0]["versions"][0]["source_receipt"]["sources"]) == 2
    assert card["id"] != imported["cards"][0]["id"]

    store.update_board(board["id"], {"context_refs": [
        {"kind": "file", "ref": "units.csv", "source_id": source["source_id"],
         "excerpt": "region,units,price\nNorth,7,9\nSouth,5,11\n"}]})
    with pytest.raises(WorkshopStudioError, match="source_changed_or_detached"):
        store.compile_refinement_prompt(board["id"], instruction="Calculate South's value",
                                        source_range={**selection, "include_first_line": True})


def test_partial_acceptance_validates_combined_data_before_saving(tmp_path):
    from agents.core.routers.workshop_studio import _validate_generated_content

    store = WorkshopStudioStore(tmp_path / "boards.json")
    board = store.create_board(title="Quotation")
    original = 'region,sales\nNorth,3\nSouth,4\nEast,5\n'
    card = store.add_card(board["id"], title="Sales", kind="data", content=original)
    args = board["id"], card["id"]
    compiled = store.compile_refinement_prompt(args[0], card_id=args[1], instruction="Group the last rows")
    proposed = 'region,sales\nNorth,"3\nSouth,4\nEast,5"\n'
    proposal = store.create_proposal(*args, compiled, proposed, _validate_generated_content)
    assert len(proposal["hunks"]) == 2
    with pytest.raises(WorkshopStudioError, match="invalid_combined_changes"):
        store.apply_proposal(*args, proposal["id"], ["h1"])
    assert store.get_board(args[0])["cards"][0]["versions"] == card["versions"]
    accepted = store.apply_proposal(*args, proposal["id"], ["h1", "h2"])
    assert accepted["card"]["versions"][-1]["content"] == proposed
    compiled = store.compile_refinement_prompt(args[0], card_id=args[1], instruction="Replace multiline row",
                                               selection={"kind": "data_row", "index": 0})
    p = store.create_proposal(*args, compiled, "North,12", _validate_generated_content)
    assert store.apply_proposal(*args, p["id"], ["h1"])["card"]["versions"][-1]["content"] == "region,sales\nNorth,12\n"


def test_approved_task_concurrent_repeat_saves_one_revision(tmp_path):
    from concurrent.futures import ThreadPoolExecutor

    store = WorkshopStudioStore(tmp_path / "boards.json")
    board = store.create_board(title="Task review")
    card = store.add_card(board["id"], title="Sales", content="Original")
    args = board["id"], card["id"]
    compiled = store.compile_refinement_prompt(args[0], card_id=args[1], instruction="Include the total")
    options = {"task_id": 7, "expected_board_updated_at": compiled["expected_board_updated_at"], "expected_version": 1,
               "content": "Total 44", "instruction": "Include the total", "source_receipt": compiled["source_receipt"]}
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: store.apply_board_task(*args, **options), range(2)))
    assert results[0] == results[1]
    assert len(results[0]["versions"]) == 2
    with pytest.raises(WorkshopStudioError, match="task_result_changed"):
        store.apply_board_task(*args, **{**options, "content": "Different"})
    with pytest.raises(WorkshopStudioError, match="board_changed"):
        store.apply_board_task(*args, **{**options, "task_id": 8, "content": "Later"})
