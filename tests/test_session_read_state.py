"""Only an explicitly reviewed assistant reply can change its owner's read marker."""

import json
import uuid

import pytest

from agents.core.checkpoint import CheckpointManager
from agents.core.memory.manager import MemoryManager
from agents.core.session_continuation import create_continuation
from agents.core.session_import import import_turns
from tests.test_session_transcript import client, host, seed  # noqa: F401

pytestmark = pytest.mark.asyncio
OWNER = {"X-Admin-Token": "owner-secret"}
GUEST = {"X-User-Token": "guest-secret"}


def preview(http, sid="chosen"):
    response = http.get(f"/sessions/{sid}/transcript?read_state=true", headers=OWNER)
    assert response.status_code == 200 and response.headers["cache-control"] == "no-store"
    return response.json()


def listed(http, sid="chosen"):
    page = http.get("/sessions/page?read_state=true&activity=true", headers=OWNER).json()
    return next(row for row in page["sessions"] if row["id"] == sid)


def mark(http, view, read=True):
    return http.put(
        f"/sessions/{view['session_id']}/read-state",
        headers=OWNER,
        json={"revision": view["read_revision"], "read": read},
    )


async def test_two_windows_cannot_mark_a_later_reply_and_a_restart_keeps_the_choice(
    host, monkeypatch
):
    orch, root = host
    await seed(orch)
    http = client(monkeypatch, orch)
    first = preview(http)
    assert first["read_state"] == listed(http)["read_state"] == "unread"
    assert "read_revision" not in listed(http)
    assert "read_marker" not in json.dumps(listed(http))
    assert "read_state" not in http.get("/sessions/chosen/transcript", headers=OWNER).json()
    assert "read_state" not in http.get("/sessions/page", headers=OWNER).json()["sessions"][0]
    assert mark(http, first).json()["read_state"] == "read"
    assert mark(http, first, False).status_code == 409
    await orch.memory.add_turn("chosen", "user", "waiting")
    assert listed(http)["read_state"] == "read"
    older = preview(http)
    await orch.memory.add_turn("chosen", "assistant", "a newer answer")
    assert mark(http, older).status_code == 409
    assert listed(http)["read_state"] == "unread"
    result = mark(http, preview(http)).json()
    assert result == {
        "session_id": "chosen",
        "read_state": "read",
        "read_revision": preview(http)["read_revision"],
    }
    orch.checkpoints.close()
    orch.checkpoints = CheckpointManager(str(root / "cp.db"))
    orch.checkpoints.initialize()
    try:
        orch.memory = MemoryManager()
        orch.memory.set_checkpoint_manager(orch.checkpoints)
        assert listed(http)["read_state"] == preview(http)["read_state"] == "read"
        assert mark(http, preview(http), False).json()["read_state"] == "unread"
        assert listed(http)["read_state"] == "unread"
        marker = orch.checkpoints.session_rows_for_backup("chosen")["history_instance"][
            "read_marker"
        ]
        assert marker and "newer answer" not in marker
    finally:
        orch.checkpoints.close()


async def test_import_and_continuation_have_independent_markers(host, monkeypatch):
    orch, _ = host
    http = client(monkeypatch, orch)
    sid = import_turns(
        orch.checkpoints,
        source="hermes",
        external_id="example",
        request_id=str(uuid.uuid4()),
        turns=[{"role": "assistant", "content": "imported", "timestamp": "2026-01-01T00:00:00Z"}],
    )["session_id"]
    assert preview(http, sid)["read_state"] == listed(http, sid)["read_state"] == "unmarked"
    assert mark(http, preview(http, sid)).status_code == 200
    child = (await create_continuation(orch, sid, str(uuid.uuid4())))["session_id"]
    assert preview(http, child)["read_state"] == "unmarked"
    assert mark(http, preview(http, child), False).status_code == 200
    assert preview(http, sid)["read_state"] == "read"
    assert preview(http, child)["read_state"] == "unread"


async def test_empty_missing_history_owner_and_strict_inputs(host, monkeypatch):
    orch, _ = host
    http = client(monkeypatch, orch)
    orch.checkpoints.create_session_record("chosen")
    await orch.memory.new_session("chosen")
    await orch.memory.add_turn("chosen", "user", "only a question")
    view = preview(http)
    assert view["read_state"] == "empty" and view["read_revision"] is None
    assert listed(http)["read_state"] == "empty"
    path = "/sessions/chosen/read-state"
    body = {"read": True, "revision": "a" * 64}
    assert http.put(path, headers=OWNER, json=body).status_code == 409
    assert http.put(path, headers=GUEST, json=body).status_code in (401, 403)
    assert http.get("/sessions/page?read_state=true", headers=GUEST).status_code in (401, 403)
    for bad in (dict(body, read=1), dict(body, revision="short"), dict(body, extra=True)):
        assert http.put(path, headers=OWNER, json=bad).status_code == 422
    assert (
        http.get(
            "/sessions/chosen/transcript?read_state=true&transfer=true", headers=OWNER
        ).status_code
        == 422
    )
    orch.checkpoints.create_session_record("missing")
    assert listed(http, "missing")["read_state"] == "unknown"


async def test_reused_id_rejects_an_old_review_and_marker(host, monkeypatch):
    orch, root = host
    await seed(orch)
    http = client(monkeypatch, orch)
    assert mark(http, preview(http)).status_code == 200
    old = preview(http)
    orch.checkpoints.delete_session_rows("chosen")
    (root / "chosen.json").unlink()
    orch.memory = MemoryManager()
    orch.memory.set_checkpoint_manager(orch.checkpoints)
    await seed(orch)
    assert mark(http, old).status_code == 409
    assert listed(http)["read_state"] == "unread"


async def test_read_only_page_preserves_unknown_and_excludes_activity_fields(host, monkeypatch):
    orch, root = host
    await seed(orch)
    http = client(monkeypatch, orch)
    row = http.get("/sessions/page?read_state=true", headers=OWNER).json()["sessions"][0]
    assert row["read_state"] == "unread" and "tool_calls" not in row
    view = preview(http)
    snapshot = root / "chosen.json"
    saved = json.loads(snapshot.read_text(encoding="utf8"))
    saved["turns"][-1]["content"] = "saved by a second writer"
    snapshot.write_text(json.dumps(saved), encoding="utf8")
    assert mark(http, view).status_code == 409
    assert listed(http)["read_state"] == "unread"
    saved["instance_id"] = "older"
    snapshot.write_text(json.dumps(saved), encoding="utf8")
    assert listed(http)["read_state"] == "unknown"


async def test_trimming_an_older_turn_keeps_the_same_reply_read(host, monkeypatch):
    orch, _ = host
    orch.memory.conversation.max_turns = 2
    await seed(orch)
    http = client(monkeypatch, orch)
    assert mark(http, preview(http)).status_code == 200
    await orch.memory.add_turn("chosen", "user", "next question")
    assert orch.memory.conversation.sessions["chosen"][0].role == "assistant"
    assert listed(http)["read_state"] == preview(http)["read_state"] == "read"
    await orch.memory.add_turn("chosen", "assistant", "answer", agent_id="jarvis")
    assert listed(http)["read_state"] == "unread"


async def test_marking_a_branch_never_marks_its_source(host, monkeypatch):
    from agents.core import workshop_studio

    orch, root = host
    await seed(orch)
    store = workshop_studio.WorkshopStudioStore(root / "boards.json")
    monkeypatch.setattr(workshop_studio, "get_workshop_store", lambda: store)
    http = client(monkeypatch, orch)
    path = "/sessions/chosen/branch"
    body = {
        "revision": http.get(path, headers=OWNER).json()["revision"],
        "project_id": None,
        "through_turn": 1,
        "request_id": str(uuid.uuid4()),
    }
    child = http.post(path, headers=OWNER, json=body).json()["session_id"]
    assert listed(http, child)["read_state"] == "unmarked"
    assert mark(http, preview(http, child)).status_code == 200
    assert listed(http, child)["read_state"] == "read"
    assert listed(http)["read_state"] == "unread"
