"""H195 - a chat is forked at a selected message and filed in a project without losing any of
its history: every stored field, message and time is in the copy, and the original is as it was."""

import os
import time
import uuid

import pytest

from agents.core import (
    own_messages,
    session_branch,
    session_commands,
    session_copy,
    workshop_studio,
)
from agents.core.foreign_history import status
from agents.core.kernel import plan_mode
from agents.core.memory import persistence
from agents.core.memory.manager import MemoryManager
from agents.core.session_continuation import create_continuation, load_for_paging, prepare_session
from agents.core.session_import import import_turns
from agents.core.session_transcript import whole_history
from tests.test_session_transcript import client, host  # noqa: F401

OWNER = {"X-Admin-Token": "owner-secret"}
GUEST = {"X-User-Token": "guest-secret"}
MEDIA = {"kind": "image", "count": 2, "model": "local-vision", "backend": "ollama", "local": True}
SECRET = "sk-" + "A" * 44
pytestmark = pytest.mark.asyncio


@pytest.fixture
def hub(host, monkeypatch):  # noqa: F811
    orch, root = host
    boards = workshop_studio.WorkshopStudioStore(root / "boards.json")
    monkeypatch.setattr(workshop_studio, "get_workshop_store", lambda: boards)
    http = client(monkeypatch, orch)
    http.headers.update(OWNER)
    return orch, http, root, boards.create_board(title="Draft")["id"]


def restart(orch):
    limit = orch.memory.conversation.max_turns
    orch.memory = MemoryManager()
    orch.memory.set_checkpoint_manager(orch.checkpoints)
    orch.memory.conversation.max_turns = limit


async def start(orch, sid):
    orch.checkpoints.create_session_record(sid)
    await orch.memory.new_session(sid)


async def rich(orch, sid="chosen"):
    """One message of every kind the store keeps something about."""
    add = orch.memory.add_turn
    await start(orch, sid)
    await add(sid, "user", "Compare the two quotes", exchange="a" * 16, contributors=[])
    await add(sid, "assistant", "The second is cheaper", agent_id="mercury", tools=["web_search", "read_file"],
              model_calls=[{"provider": "ollama", "model": "m-1"}], exchange="a" * 16, contributors=["mercury"],
              tool_activity={"proposed": 2, "queued": 0, "executed": 2, "failures": 0, "basis": "observed"})
    await add(sid, "user", "", media=MEDIA)
    await add(sid, "assistant", "Two pictures of a fence", agent_id="jarvis", media=MEDIA)
    await add(sid, "system", "a note the hub keeps for itself")
    await add(sid, "user", "long " + "x" * 40_000 + " " + SECRET)
    await add(sid, "assistant", "read it all", agent_id="frigga", contributors=["frigga"], exchange="b" * 16)
    await add(sid, "user", "a later question")
    return sid


async def go_on(orch, sid, text):
    """What every door does with a message for a saved chat: open it, then add to it."""
    await prepare_session(orch, sid)
    await orch.memory.add_turn(sid, "user", text)


async def rows(orch, sid):
    """What is on disk for *sid*, all of it, every field."""
    instance = orch.checkpoints._conn.execute("SELECT instance_id FROM sessions WHERE id=?", (sid,)).fetchone()[0]
    return whole_history(orch, sid, instance, await load_for_paging(orch, sid))[0]


def fork(http, sid, turn, project=None, **query):
    view = http.get(f"/sessions/{sid}/branch", params=query)
    assert view.status_code == 200, view.text
    body = {"revision": view.json()["revision"], "through_turn": turn, "project_id": project,
            "request_id": str(uuid.uuid4())}
    return http.post(f"/sessions/{sid}/branch", json=body), body


def files(root, sid):
    return {path.name: path.read_bytes() for path in root.glob(f"{sid}.*")}


async def test_forking_a_chat_at_a_message_into_a_project_keeps_every_stored_field(hub):
    orch, http, root, project = hub
    sid = await rich(orch)
    before, on_disk = await rows(orch, sid), files(root, sid)
    assert {"tools", "model_calls", "media", "contributors", "exchange", "tool_activity"} <= {k for r in before for k in r}

    reply, _ = fork(http, sid, 6, project)
    assert reply.status_code == 201, reply.text
    copy = reply.json()["session_id"]
    assert reply.json()["project_id"] == project and reply.json()["turn_count"] == 6
    assert await rows(orch, copy) == before[:7]
    # The review names what a message carries beside its text, and shows no secret.
    shown = http.get(f"/sessions/{copy}/branch")
    assert SECRET not in shown.text and "a note the hub" not in shown.text
    assert [(r.get("images"), r.get("tools")) for r in shown.json()["turns"]] == [
        (None, None), (None, 2), (2, None), (2, None), (None, None), (None, None)]
    assert shown.json()["source"] == "native" and not status(orch.checkpoints, copy).tainted

    restart(orch)
    assert await rows(orch, copy) == before[:7]
    listed = http.get("/sessions/page", params={"project_id": project}).json()["sessions"]
    assert [row["id"] for row in listed] == [copy]
    # The copy goes on by itself, and nothing touched the original.
    await go_on(orch, copy, "another way")
    restart(orch)
    assert [r["content"] for r in (await rows(orch, copy))[7:]] == ["another way"]
    assert files(root, sid) == on_disk

    # Moving the original too changes where it is filed and none of its messages.
    view = http.get(f"/sessions/{sid}/branch").json()
    moved = http.put(f"/sessions/{sid}/project", json={"revision": view["revision"], "project_id": project})
    assert moved.json() == {"session_id": sid, "project_id": project, "moved": 1}
    restart(orch)
    assert await rows(orch, sid) == before and files(root, sid) == on_disk


async def test_a_chat_longer_than_it_loads_is_forked_whole_at_any_message(hub):
    orch, http, _root, project = hub
    orch.memory.conversation.max_turns = 6
    await start(orch, "chosen")
    for i in range(230):
        await orch.memory.add_turn("chosen", "user" if i % 2 == 0 else "assistant", f"orchard {i}" + " lighthouse" * (i == 2))
    before = await rows(orch, "chosen")
    assert len(before) == 230

    newest = http.get("/sessions/chosen/branch").json()
    assert newest["turns"][0]["turn"] == newest["earlier_turns"] == 130
    oldest = http.get("/sessions/chosen/branch", params={"from_turn": 0}).json()
    assert [r["turn"] for r in oldest["turns"]] == list(range(100)) and oldest["next_turn"] == 100
    assert oldest["revision"] == newest["revision"]

    for turn in (3, 220):
        reply, _ = fork(http, "chosen", turn, project)
        assert reply.status_code == 201 and reply.json()["turn_count"] == turn + 1
        copy = reply.json()["session_id"]
        restart(orch)
        orch.memory.conversation.max_turns = 6
        assert await rows(orch, copy) == before[:turn + 1]
        await go_on(orch, copy, "one more")
        *kept, last = await rows(orch, copy)
        assert kept == before[:turn + 1] and last["content"] == "one more"
    hits = http.post("/sessions/search", json={"query": "lighthouse", "limit": 20}).json()["hits"]
    assert (copy, 2) in {(hit["session_id"], hit["turn"]) for hit in hits}      # it no longer loads this one


async def test_the_chat_command_keeps_every_field_too(hub):
    orch, _http, _root, _project = hub
    sid = await rich(orch)
    orch.memory.conversation.max_turns = 4
    before = await rows(orch, sid)
    prepared = await session_commands.prepare(orch, sid, session_commands.SessionChange("branch", 2, "Side trip"))
    await start(orch, "side")
    await session_commands.fill(orch, sid, "side", prepared)
    assert await rows(orch, "side") == before[:len(prepared.turns)] and "not in the new session" not in prepared.lead
    await go_on(orch, "side", "go on")
    restart(orch)
    assert [r["content"] for r in (await rows(orch, "side"))[len(prepared.turns):]] == ["go on"]
    assert await rows(orch, sid) == before


async def test_a_copy_is_no_more_trusted_or_public_than_its_source(hub, monkeypatch):
    orch, http, _root, _project = hub
    sid = await rich(orch)
    marked = []
    monkeypatch.setattr(orch, "session_trust", lambda _sid: "unclean", raising=False)

    async def taint(_self, target, reason=None):
        marked.append((target, reason, orch.checkpoints._conn.execute(
            "SELECT 1 FROM sessions WHERE id=?", (target,)).fetchone()))

    monkeypatch.setattr(type(orch), "_note_turn_taint", taint)
    own_messages.note_others(orch.checkpoints, sid)
    own_messages.note(orch.checkpoints, sid, "Compare the two quotes")
    # Everyone recorded in the source is a house guest, who may therefore read it.
    with orch.checkpoints._lock, orch.checkpoints._conn as db:
        db.execute("UPDATE session_speakers SET speaker='house_guest' WHERE session_id=?", (sid,))
    plans = plan_mode.default_store()
    plans.enter(sid, owner=True, by="test")
    copy = fork(http, sid, 3)[0].json()["session_id"]
    assert marked == [(copy, "foreign_import", None)]       # known before the copy could be read
    assert own_messages.others(orch.checkpoints, copy)
    assert own_messages.holds(orch.checkpoints, copy, "Compare the two quotes")
    assert plans.is_active(copy)
    http.headers.clear()
    assert [http.get(f"/sessions/{at}/view", headers=GUEST).status_code for at in (sid, copy)] == [200, 403]


async def test_an_imported_chat_is_copied_whole_and_stays_imported(hub):
    orch, http, _root, project = hub
    root_sid = import_turns(orch.checkpoints, source="hermes", external_id="original", request_id=str(uuid.uuid4()),
                            turns=[{"role": "user", "content": f"apple {i}", "timestamp": "2026-01-02T03:04:05Z"}
                                   for i in range(90)])["session_id"]
    sid = (await create_continuation(orch, root_sid, str(uuid.uuid4())))["session_id"]
    await load_for_paging(orch, sid)
    for i in range(40):
        await orch.memory.add_turn(sid, "assistant", f"pear {i}", agent_id="jarvis", tools=["web_search"])
    before = await rows(orch, sid)
    assert len(before) == 130 and before[0]["foreign_origin"] == "hermes"
    for turn in (10, 125):
        copy = fork(http, sid, turn, project)[0].json()["session_id"]
        restart(orch)
        assert await rows(orch, copy) == before[:turn + 1]
        origin = status(orch.checkpoints, copy)
        assert (origin.kind, origin.source) == ("derived", "hermes")
        await prepare_session(orch, copy)
        assert "<untrusted-history-data" in await orch.memory.get_context(copy, 1)
        assert http.get(f"/sessions/{copy}/branch").json()["branch_from"]["source"] == "hermes"
        http.headers.pop("X-Admin-Token", None)
        assert http.get(f"/sessions/{copy}/view", headers=GUEST).status_code == 403
        http.headers.update(OWNER)
    # The original's own records are untouched: a missing-board repair still finds one family.
    assert orch.checkpoints._conn.execute(
        "SELECT count(*) FROM session_imports WHERE external_id='original'").fetchone() == (2,)


async def test_a_hub_that_stops_in_the_middle_leaves_a_whole_copy_or_none(hub, monkeypatch):
    orch, http, root, project = hub
    sid = await rich(orch)
    before = await rows(orch, sid)
    view = http.get(f"/sessions/{sid}/branch").json()
    body = {"revision": view["revision"], "through_turn": 6, "project_id": project, "request_id": str(uuid.uuid4())}
    known = {path.name for path in root.iterdir()}

    def stop(*_a, **_k):
        raise RuntimeError("private stop")

    with monkeypatch.context() as patch:            # a write that fails takes its files along
        patch.setattr(session_branch, "_insert_copy_locked", stop)
        refused = http.post(f"/sessions/{sid}/branch", json=body)
        assert refused.status_code == 503 and "private stop" not in refused.text
        assert {p.name for p in root.iterdir() if not p.name.endswith(".lock")} <= known
        patch.setattr(session_copy, "end_copy", stop)       # the process is gone before it can
        assert http.post(f"/sessions/{sid}/branch", json=body).status_code == 503
    (mark,) = root.glob("*" + persistence.COPYING)
    half = mark.name.removesuffix(persistence.COPYING)
    assert (root / f"{half}.json").exists()
    os.utime(root / f"{half}.json")                 # even as the newest file it is no conversation
    restart(orch)
    assert orch.memory.conversation.current_session_id == sid and half not in persistence.list_sessions()
    assert half not in http.get("/sessions/page").text
    await orch._select_startup_session()            # another process could still be writing it
    assert (root / f"{half}.json").exists()
    old = time.time() - 3_600
    os.utime(mark, (old, old))
    await orch._select_startup_session()
    assert not [p.name for p in root.glob(f"{half}.*") if not p.name.endswith(".lock")]
    # The same request, sent again, makes the copy once.
    made = http.post(f"/sessions/{sid}/branch", json=body).json()
    assert made["existing"] is False and await rows(orch, made["session_id"]) == before[:7]
    assert http.post(f"/sessions/{sid}/branch", json=body).json() == {**made, "existing": True}
    assert not list(root.glob("*" + persistence.COPYING))


async def test_making_a_copy_does_not_select_it_and_its_reply_is_not_news(hub):
    orch, http, _root, _project = hub
    sid = await rich(orch)
    copy = fork(http, sid, 6)[0].json()["session_id"]
    assert orch.memory.conversation.current_session_id == sid
    state = {r["id"]: r["read_state"] for r in http.get("/sessions/page", params={"read_state": True}).json()["sessions"]}
    assert state == {sid: "unread", copy: "unmarked"}
    restart(orch)
    assert orch.memory.conversation.current_session_id == sid


async def test_a_message_that_is_not_shown_cannot_be_selected(hub):
    orch, http, _root, _project = hub
    sid = await rich(orch)
    for turn in (4, 99):                            # the hub's own note, and past the end
        reply, _ = fork(http, sid, turn)
        assert reply.status_code == 422 and reply.json() == {"error": "invalid_turn"}
    assert orch.checkpoints._conn.execute("SELECT count(*) FROM sessions").fetchone() == (1,)


async def test_a_message_said_twice_where_the_copy_stops_loading_is_kept_twice(hub):
    """An import can hold the same words at the same second twice; the reader of a long chat takes
    such a pair for one message left in both files by a crash, so the copy never parts it."""
    orch, http, _root, _project = hub
    orch.memory.conversation.max_turns = 6
    sid = import_turns(orch.checkpoints, source="hermes", external_id="twice", request_id=str(uuid.uuid4()),
                       turns=[{"role": "user", "content": f"apple {i // 2}", "timestamp": "2026-01-02T03:04:05Z"}
                              for i in range(30)])["session_id"]
    before = await rows(orch, sid)
    assert len(before) == 30
    for turn in (19, 20):
        copy = fork(http, sid, turn)[0].json()["session_id"]
        assert await rows(orch, copy) == before[:turn + 1]


async def test_a_copy_does_not_write_a_credential_that_an_older_file_still_holds(hub):
    """H495 - messages are masked before they are kept; a file from before that is left as it is."""
    orch, http, root, _project = hub
    orch.memory.conversation.max_turns = 4
    await start(orch, "chosen")
    for i in range(8):
        await orch.memory.add_turn("chosen", "user" if i % 2 == 0 else "assistant", f"orchard {i}")
    earlier = root / "chosen.earlier.jsonl"
    earlier.write_bytes(earlier.read_bytes().replace(b"orchard 1", b"it is " + SECRET.encode()))
    restart(orch)
    assert SECRET in str(await rows(orch, "chosen"))

    reply, _ = fork(http, "chosen", 6)
    assert reply.status_code == 201, reply.text
    copy = reply.json()["session_id"]
    prepared = await session_commands.prepare(orch, "chosen", session_commands.SessionChange("branch", None, "Side trip"))
    await start(orch, "side")
    await session_commands.fill(orch, "chosen", "side", prepared)
    for sid, count in ((copy, 7), ("side", 8)):
        assert SECRET.encode() not in b"".join(files(root, sid).values()), sid
        copied = await rows(orch, sid)
        assert len(copied) == count and "[REDACTED:" in copied[1]["content"] and copied[2]["content"] == "orchard 2"
    assert SECRET.encode() in earlier.read_bytes(), "the original stays as it was"
