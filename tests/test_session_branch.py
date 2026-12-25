"""Owner-reviewed independent conversation copies and atomic Workshop placement."""

import json
import uuid

import pytest

from agents.core import workshop_studio
from agents.core.foreign_history import status
from agents.core.memory.manager import MemoryManager
from agents.core.session_continuation import create_continuation, current_instance
from agents.core.session_import import import_turns
from tests.test_session_transcript import client, host, seed  # noqa: F401

OWNER = {"X-Admin-Token": "owner-secret"}
URL = "/sessions/chosen/branch"
MOVE = "/sessions/chosen/project"
pytestmark = pytest.mark.asyncio


@pytest.fixture
def setup(host, monkeypatch):
    orch, root = host
    boards = workshop_studio.WorkshopStudioStore(root / "boards.json")
    monkeypatch.setattr(workshop_studio, "get_workshop_store", lambda: boards)
    project = boards.create_board(title="Draft", goal="private board content")["id"]
    http = client(monkeypatch, orch)
    http.headers.update(OWNER)
    return orch, http, project


def request(view, project=None, turn=0):
    return {
        "revision": view["revision"],
        "through_turn": turn,
        "project_id": project,
        "request_id": str(uuid.uuid4()),
    }


async def test_review_expected_instance_rejects_stale_window_before_disclosure(setup):
    orch, http, _ = setup
    await seed(orch)
    instance = current_instance(orch.checkpoints, "chosen")
    assert http.get(URL, params={"expected_session_instance": instance}).status_code == 200
    stale = http.get(URL, params={"expected_session_instance": "previous"})
    assert stale.status_code == 409
    assert stale.json() == {"error": "session_replaced"}
    assert stale.headers["cache-control"] == "no-store"
    assert "chosen text" not in stale.text
    assert http.get(URL).status_code == 200


async def test_the_review_is_redacted_and_the_copy_is_independent_replayable_and_resumable(setup):
    orch, http, project = setup
    secret = "sk-" + "A" * 44
    await seed(orch, text="Copy " + secret)
    await orch.memory.add_turn("chosen", "system", "omitted instruction")
    await orch.memory.add_turn("chosen", "user", "last copied")
    await orch.memory.add_turn("chosen", "assistant", "later reply")
    view = http.get(URL)
    assert view.status_code == 200 and view.headers["cache-control"] == "no-store"
    assert all(
        value not in view.text for value in (secret, "private board content", "omitted instruction")
    )
    assert [r["turn"] for r in view.json()["turns"]] == [0, 1, 3, 4]
    body = request(view.json(), project, 3)
    assert http.post(URL, json=dict(body, through_turn=2)).status_code == 422
    first = http.post(URL, json=body)
    assert first.status_code == 201, first.text
    sid = first.json()["session_id"]
    assert first.json() == {
        "session_id": sid,
        "session_instance": http.get(f"/sessions/{sid}/view").json()["session_instance"],
        "source_session_id": "chosen",
        "through_turn": 3,
        "project_id": project,
        "turn_count": 3,
        "existing": False,
    }
    assert http.post(URL, json=body).json() == dict(first.json(), existing=True)
    assert http.post(URL, json=dict(body, project_id=None)).status_code == 409
    assert http.post(URL, json=dict(body, request_id=str(uuid.uuid4()))).json()["session_id"] != sid
    assert orch.checkpoints.lineage_members(sid) == [sid]
    # H195: a copy of a Nerva chat is one too, not an import (tests/test_h195_native_fork.py).
    assert not status(orch.checkpoints, sid).tainted
    assert not status(orch.checkpoints, "chosen").tainted
    child = http.get(f"/sessions/{sid}/branch").json()
    assert child["branch_from"] == {"session_id": "chosen", "source": "native", "through_turn": 3}
    assert child["project_id"] == project and child["source"] == "native"
    assert [r["content"] for r in child["turns"]] == [
        "Copy [REDACTED:openai_key]",
        "answer",
        "last copied",
    ]
    assert http.get(URL).json() == view.json()
    assert http.post("/sessions/resume", json={"session_id": sid}).status_code == 200


async def test_review_binds_history_and_projects_and_requires_owner(setup):
    orch, http, project = setup
    await seed(orch)
    body = request(http.get(URL).json(), project)
    http.headers.clear()
    http.headers.update({"X-User-Token": "guest-secret"})
    for result in (
        http.get(URL),
        http.post(URL, json=body),
        http.put(MOVE, json={"revision": body["revision"], "project_id": None}),
    ):
        assert result.status_code in (401, 403)
    http.headers.clear()
    http.headers.update(OWNER)
    for changes in (
        {"through_turn": True},
        {"project_id": "../invalid"},
        {"extra": True},
        {"request_id": "bad"},
        {"revision": "bad"},
    ):
        assert http.post(URL, json=dict(body, **changes)).status_code == 422
    assert http.post(URL, json=dict(body, project_id="missing")).status_code == 409
    workshop_studio.get_workshop_store().create_board(title="New")
    assert http.post(URL, json=body).status_code == 409
    body = request(http.get(URL).json(), project)
    await orch.memory.add_turn("chosen", "user", "changed")
    assert http.post(URL, json=body).status_code == 409
    assert (
        http.put(MOVE, json={"revision": body["revision"], "project_id": project}).status_code
        == 409
    )
    assert not orch.checkpoints._conn.execute("SELECT 1 FROM session_imports").fetchall()


async def test_exact_retry_recovers_original_receipt_after_changes_and_source_removal(setup):
    orch, http, project = setup
    await seed(orch)
    body = request(http.get(URL).json(), project, 1)
    first = http.post(URL, json=body).json()
    sid = first["session_id"]
    await orch.memory.add_turn("chosen", "user", "new work")
    workshop_studio.get_workshop_store().create_board(title="Another project")
    revision = http.get(f"/sessions/{sid}/branch").json()["revision"]
    assert (
        http.put(
            f"/sessions/{sid}/project", json={"revision": revision, "project_id": None}
        ).status_code
        == 200
    )
    assert http.post(URL, json=body).json() == dict(first, existing=True)
    assert http.get(f"/sessions/{sid}/branch").json()["project_id"] is None
    orch.checkpoints.delete_session_rows("chosen")
    assert http.get(URL).status_code == 404
    orch.memory = MemoryManager()
    orch.memory.set_checkpoint_manager(orch.checkpoints)
    restored = http.get(f"/sessions/{sid}/branch").json()
    assert [turn["content"] for turn in restored["turns"]] == ["chosen text", "answer"]
    assert restored["branch_from"]["source"] == "native"
    assert http.post(URL, json=body).json() == dict(first, existing=True)
    assert http.post(URL, json=dict(body, through_turn=0)).status_code == 409
    assert http.post(URL, json=dict(body, request_id=str(uuid.uuid4()))).status_code == 404


async def test_refuse_an_editor_source_and_copy_a_message_of_any_length(setup):
    orch, http, _ = setup
    await seed(orch, "acp_example")
    assert http.get("/sessions/acp_example/branch").status_code == 409
    await seed(orch)
    await orch.memory.add_turn("chosen", "user", "a" * 32769)
    view = http.get(URL).json()
    made = http.post(URL, json=request(view, turn=2))
    assert made.status_code == 201 and made.json()["turn_count"] == 3


async def test_a_text_copy_from_an_earlier_version_still_answers_its_retry(setup):
    from agents.core.session_branch import _digest
    from agents.core.session_import import _canonical, _commit

    orch, http, project = setup
    await seed(orch)
    body = request(http.get(URL).json(), project, 1)
    turns = [{"role": "user", "content": "chosen text", "timestamp": "2026-01-02T03:04:05Z"}]
    placement = {"archived": False, "pinned": False, "title": "Branch through message 1", "project_id": project}
    old = _commit(orch.checkpoints, source="nerva", external_id="branch-" + _digest(["chosen", body]),
                  request_id=body["request_id"], source_sha256=None, value=_canonical("nerva", turns), count=1,
                  placement=placement)
    with orch.checkpoints._conn as db:
        db.execute("UPDATE sessions SET metadata=json_set(metadata,'$.branch_from',json(?)) WHERE id=?", (json.dumps(
            {"session_id": "chosen", "source": "native", "through_turn": 1, "copied_turns": 1}), old["session_id"]))
    again = http.post(URL, json=body)
    assert again.status_code == 201
    assert again.json()["session_id"] == old["session_id"] and again.json()["existing"] is True


async def test_project_move_covers_split_import_and_continuation_atomically(setup):
    orch, http, project = setup
    cp = orch.checkpoints
    ids = []
    for part in (1, 2):
        receipt = import_turns(
            cp,
            source="hermes",
            external_id="same",
            request_id=str(uuid.uuid4()),
            turns=[{"role": "user", "content": str(part), "timestamp": "2026-01-02T03:04:05Z"}],
            hermes_part=("a" * 64, part, 2, f"Part {part}"),
        )
        ids.append(receipt["session_id"])
    child = await create_continuation(orch, ids[0], str(uuid.uuid4()))
    ids.append(child["session_id"])
    url = f"/sessions/{ids[-1]}"
    view = http.get(url + "/branch").json()
    assert {m["session_id"] for m in view["members"]} == set(ids)
    assert view["source"] == "hermes"
    fork = http.post(url + "/branch", json=request(view)).json()["session_id"]
    assert http.get(f"/sessions/{fork}/branch").json()["branch_from"]["source"] == "hermes"
    cp.set_pinned(ids[1], True)
    cp.set_archived(ids[1], True)
    before = dict(cp._conn.execute("SELECT id,metadata FROM sessions"))
    assert json.loads(before[ids[1]])["pinned_at"] and json.loads(before[ids[1]])["archived_at"]
    body = {"revision": view["revision"], "project_id": project}
    cp._conn.execute("""CREATE TRIGGER refuse_second BEFORE UPDATE OF metadata ON sessions
        WHEN (SELECT count(*) FROM sessions WHERE metadata LIKE '%project_id%') > 0
        BEGIN SELECT RAISE(ABORT,'private failure'); END""")
    failed = http.put(url + "/project", json=body)
    assert failed.status_code == 503 and "private failure" not in failed.text
    assert dict(cp._conn.execute("SELECT id,metadata FROM sessions")) == before
    cp._conn.execute("DROP TRIGGER refuse_second")
    assert http.put(url + "/project", json=body).json() == {
        "session_id": ids[-1],
        "project_id": project,
        "moved": 3,
    }
    assert http.put(url + "/project", json=body).status_code == 409
    moved = http.get(url + "/branch").json()
    assert all(m["project_id"] == project for m in moved["members"])
    assert http.get(f"/sessions/{fork}/branch").json()["project_id"] is None
    assert (
        http.put(
            url + "/project", json={"revision": moved["revision"], "project_id": None}
        ).status_code
        == 200
    )
    assert {
        sid: json.loads(meta) for sid, meta in cp._conn.execute("SELECT id,metadata FROM sessions")
    } == {sid: json.loads(meta) for sid, meta in before.items()}
