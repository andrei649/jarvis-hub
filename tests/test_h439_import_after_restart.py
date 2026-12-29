"""H439 - older, detached and orphaned chats are imported, and after a restart, before anybody
opens one, search, visibility, origin and project placement are what the owner chose."""

import hashlib
import json
import sqlite3
import uuid
from contextlib import contextmanager

import pytest

from agents.core import workshop_studio
from agents.core.checkpoint import CheckpointManager
from agents.core.foreign_history import status
from agents.core.memory import conversation, persistence
from agents.core.memory.manager import MemoryManager
from agents.core.orchestrator import Orchestrator
from agents.core.session_continuation import prepare_session
from tests.test_hermes_transfer import cli, fixture
from tests.test_session_transcript import client, household, seed

OWNER = {"X-Admin-Token": "owner-secret"}
GUEST = {"X-User-Token": "guest-secret"}
pytestmark = pytest.mark.asyncio


@contextmanager
def running_hub(profile, monkeypatch):
    """A hub on *profile* as it starts: only what is on disk is known, and no chat is open."""
    with monkeypatch.context() as patch:
        patch.setattr(persistence, "MEMORY_DIR", profile)
        patch.setattr(conversation, "MEMORY_DIR", profile)
        boards = workshop_studio.WorkshopStudioStore(profile / "workshop_studio" / "boards.json")
        patch.setattr(workshop_studio, "get_workshop_store", lambda: boards)
        cp = CheckpointManager(str(profile / "checkpoints" / "checkpoints.db"))
        cp.initialize()
        orch = Orchestrator.__new__(Orchestrator)
        orch.checkpoints, orch.memory = cp, MemoryManager()
        orch.memory.set_checkpoint_manager(cp)
        orch._session_id_default, orch._turn_lease_max_wait = "existing-default", .01
        household(patch, orch)          # the widest a guest can be let in
        http = client(patch, orch)
        try:
            yield orch, http
        finally:
            http.close()
            cp.close()


def transfer(profile, action, *args):
    code, out, err = cli(profile, [action, "--destination-root", str(profile), *args, "--json"])
    assert code == 0, err
    return json.loads(out)


def add_chats(source):
    """Three chats with a marker each, one of them older than fifty others."""
    with sqlite3.connect(source / "state.db") as db:
        db.execute("DELETE FROM messages")
        db.executemany("INSERT INTO sessions(id,started_at,title) VALUES (?,?,?)", [
            ("chat_old", 1700000000.0, "Old"),
            *((f"new_{i:03d}", 1764547400.0 + i, "Recent") for i in range(60))])
        db.executemany("INSERT INTO messages(session_id,role,content,timestamp,active) VALUES (?,?,?,?,1)", [
            ("chat_one", "user", "refiled marmalade", 1764547200.0),
            ("chat_one", "assistant", "in the blue jar", 1764547201.0),
            ("chat_two", "user", "detached marmalade", 1764547300.0),
            ("chat_old", "user", "older marmalade", 1700000000.0),
            *((f"new_{i:03d}", "user", "filler", 1764547400.0 + i) for i in range(60))])


def marmalade(http):
    reply = http.post("/sessions/search", headers=OWNER, json={"query": "marmalade"})
    assert reply.status_code == 200, reply.text
    return {hit["session_id"]: hit["snippet"] for hit in reply.json()["hits"]}


def pages(http, **query):
    reply = http.get("/sessions/page", headers=OWNER, params={"activity": True, **query})
    assert reply.status_code == 200, reply.text
    return {row["id"]: row for row in reply.json()["sessions"]}


async def test_imported_chats_keep_search_visibility_origin_and_project_after_a_restart(tmp_path, monkeypatch):
    source, profile = fixture(tmp_path)
    add_chats(source)
    source_hash = hashlib.sha256((source / "state.db").read_bytes()).hexdigest()
    boards = workshop_studio.WorkshopStudioStore(profile / "workshop_studio" / "boards.json")
    gone, kept = (boards.create_board(title=title)["id"] for title in ("Gone", "Kept"))
    took = ("--source-root", str(source))

    # The older chat is not among the newest fifty: it comes from the second page, unfiled.
    assert "chat_old" not in {row["id"] for row in transfer(profile, "review", *took)["sessions"]}
    second = transfer(profile, "review", *took, "--page", "2")
    assert "chat_old" in {row["id"] for row in second["sessions"]}
    old = transfer(profile, "apply", *took, "--session", "chat_old", "--page", "2",
                   "--confirm", second["review_sha256"])["sessions"][0]["session_id"]
    placed = {}
    for chat in ("chat_one", "chat_two"):
        choices = transfer(profile, "review", *took, "--session", chat, "--with-projects")["projects"]
        placed[chat] = transfer(profile, "apply", *took, "--session", chat, "--project", gone, "--confirm", next(
            row["review_sha256"] for row in choices if row["id"] == gone))["sessions"][0]["session_id"]
    one, two = placed["chat_one"], placed["chat_two"]

    with running_hub(profile, monkeypatch) as (orch, http):
        await seed(orch, "ours", "our own words")
        # One import goes on in a continuation, and is branched.
        request = {"source_session_id": one, "request_id": str(uuid.uuid4())}
        child = http.post("/sessions/continue", headers=OWNER, json=request).json()["session_id"]
        await prepare_session(orch, child)
        await orch.memory.add_turn(child, "user", "continued marmalade")
        view = http.get(f"/sessions/{one}/branch", headers=OWNER).json()
        fork = http.post(f"/sessions/{one}/branch", headers=OWNER, json={
            "revision": view["revision"], "through_turn": 0, "project_id": None, "request_id": str(uuid.uuid4())})
        assert fork.status_code == 201, fork.text
        fork = fork.json()["session_id"]
        # A chat kept from another profile, filed there in a project this one does not have.
        document = http.get("/sessions/ours/transcript?transfer=true", headers=OWNER).json()
        document["session_id"] = "elsewhere"
        document["placement"]["project_id"] = "board-that-is-missing"
        document["turns"][0]["content"] = "orphaned marmalade"
        body = {"transcript": json.dumps(document)}
        preview = http.post("/sessions/import", headers=OWNER, json=body).json()
        orphan = http.post("/sessions/import", headers=OWNER,
                           json={**body, "confirm_sha256": preview["preview_sha256"]}).json()
        assert orphan["project_status"] == "absent" and orphan["requested_project_id"] == "board-that-is-missing"
        orphan = orphan["session_id"]

    # Their project is deleted: one conversation is filed in another, the other in none.
    boards.delete_board(gone)
    review = transfer(profile, "repair-project", "--session", "chat_one")
    assert review["continuation_ids"] == [child]
    transfer(profile, "repair-project", "--session", "chat_one", "--project", kept, "--confirm", next(
        row["review_sha256"] for row in review["projects"] if row["id"] == kept))
    detach = transfer(profile, "repair-project", "--session", "chat_two")["review_sha256"]
    transfer(profile, "repair-project", "--session", "chat_two", "--detach", "--confirm", detach)

    with running_hub(profile, monkeypatch) as (orch, http):
        assert set(orch.memory.conversation.sessions) <= {orch.memory.conversation.current_session_id}
        # Search: the owner finds each of them, a guest may not ask.
        found = marmalade(http)
        assert set(found) == {one, two, old, orphan, child, fork}
        for sid, word in ((one, "refiled"), (two, "detached"), (old, "older"), (orphan, "orphaned")):
            assert word in found[sid]
        assert http.post("/sessions/search", headers=GUEST, json={"query": "marmalade"}).status_code in (401, 403)
        # Visibility: the household sees the hub's own chat and none of the imported ones.
        assert [row["id"] for row in http.get("/sessions", headers=GUEST).json()["sessions"]] == ["ours"]
        # The owner's lists show a continued conversation as its latest part.
        rows, listed = pages(http), http.get("/sessions", headers=OWNER).json()["sessions"]
        assert {row["id"] for row in listed} == set(rows) == {"ours", *found} - {one}
        assert {http.get(f"/sessions/{sid}/view", headers=GUEST).status_code for sid in found} == {403}
        # Provenance: where each came from, also for what was made from an import here.
        assert {sid: row["source"] for sid, row in rows.items()} == {
            two: "hermes", old: "hermes", child: "hermes", fork: "hermes", orphan: "nerva", "ours": "native"}
        assert {sid: status(orch.checkpoints, sid).kind for sid in found} == {
            one: "imported", two: "imported", old: "imported", orphan: "imported", child: "derived", fork: "derived"}
        # Placement: the repaired conversation is in its new project, whole, and nothing else is.
        assert set(pages(http, project_id=kept)) == {child} and pages(http, project_id=gone) == {}
        members = http.get(f"/sessions/{one}/branch", headers=OWNER).json()["members"]
        assert {row["session_id"]: row["project_id"] for row in members} == {one: kept, child: kept}
        assert {rows[sid]["project_id"] for sid in (two, old, orphan, fork, "ours")} == {None}
    assert hashlib.sha256((source / "state.db").read_bytes()).hexdigest() == source_hash
