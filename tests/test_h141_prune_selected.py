"""H141 — the owner prunes the conversations they picked, and can take it back.

Hermes' dashboard selects chats and deletes them together, offers "delete empty", imports
exported chats and refreshes itself. Here a delete of several chats is two steps: a review
that names exactly what would go (`POST /sessions/prune/review`) and a confirmation bound to
that review (`POST /sessions/prune`), which deletes nothing when any of the chats changed
since. Every deleted chat is backed up first, the backups of one run are kept together, and
`POST /sessions/deleted/{set}/restore` puts the chats back as they were.

Real checkpoints, transcripts, turn leases and routes; nothing is stubbed but the model.
"""
from __future__ import annotations

import asyncio
import json
import os
import sqlite3
import tracemalloc
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from agents import web
from agents.core import data_purge, session_archive, todo_tool, trajectory
from agents.core import own_messages as own
from agents.core.autonomy.queue import TaskQueue
from agents.core.checkpoint import CheckpointManager
from agents.core.memory import conversation, persistence
from agents.core.memory.manager import MemoryManager
from agents.core.memory.precompress import TranscriptArchive
from agents.core.memory.sqlite_vectors import SQLiteVectorStore, _connection
from agents.core.notes import NotesStore
from agents.core.orchestrator import Orchestrator
from agents.core.routers import sessions as route
from agents.core.session_continuation import create_continuation

OWNER = {"X-Admin-Token": "owner-secret"}
GUEST = {"X-User-Token": "guest-secret"}


class Hub:
    def __init__(self, orch, root, http):
        self.orch, self.root, self.http, self.cp = orch, root, http, orch.checkpoints

    def post(self, path, body=None, headers=OWNER):
        return self.http.post(path, json=body or {}, headers=headers)

    def get(self, path, headers=OWNER):
        return self.http.get(path, headers=headers)

    async def chat(self, sid, text="hello", *, title="", days_old=0, pinned=False, archived=False):
        self.cp.create_session_record(sid)
        await self.orch.memory.new_session(sid)
        if text:
            await self.orch.memory.add_turn(sid, "user", text)
            await self.orch.memory.add_turn(sid, "assistant", f"answer to {text}", agent_id="jarvis")
        if title:
            assert self.cp.set_session_title(sid, title, "human")
        if pinned:
            self.cp.set_pinned(sid, True)
        if archived:
            self.cp.set_archived(sid, True, reason="manual")
        if days_old:
            when = (datetime.now(UTC) - timedelta(days=days_old)).isoformat()
            with self.cp._lock, self.cp._conn as db:
                db.execute("UPDATE sessions SET started_at=?, ended_at=? WHERE id=?", (when, when, sid))
        return sid

    def ids(self):
        return {row["id"] for row in self.cp.get_sessions(limit=500)}

    def review(self, **selection):
        answer = self.post("/sessions/prune/review", selection)
        assert answer.status_code == 200, answer.text
        assert answer.headers["cache-control"] == "no-store"
        return answer.json()

    def prune(self, chats, request_id=None, **extra):
        return self.post("/sessions/prune", {
            "chats": [{"session_id": c["session_id"], "revision": c["revision"]} for c in chats],
            "confirm": "DELETE", "request_id": request_id or str(uuid.uuid4()), **extra})

    def turns(self, sid):
        answer = self.get(f"/sessions/{sid}/transcript")
        assert answer.status_code == 200, answer.text
        return answer.json()

    def found(self, words):
        answer = self.post("/sessions/search", {"query": words})
        assert answer.status_code == 200, answer.text
        return {hit["session_id"] for hit in answer.json()["hits"]}

    def meta(self, sid):
        return json.loads(self.cp.session_row(sid)["metadata"])

    def copies(self):
        return sorted(p.name for p in session_archive.default_backup_dir().glob("*.json.enc"))

    def restart(self):
        """What a hub restart forgets: every in-memory copy, not the files."""
        memory = MemoryManager()
        memory.set_checkpoint_manager(self.cp)
        self.orch.memory = memory


@pytest.fixture
def hub(tmp_path, monkeypatch):
    root = tmp_path / "data"
    root.mkdir()
    monkeypatch.setenv("JARVIS_HOME", str(root))
    monkeypatch.setenv("JARVIS_KEY_DIR", str(tmp_path / "keys"))
    monkeypatch.delenv("JARVIS_FORGET_ARCHIVE_DIR", raising=False)
    monkeypatch.delenv("JARVIS_SESSION_BACKUP_KEEP", raising=False)
    monkeypatch.setenv("JARVIS_ADMIN_TOKEN", "owner-secret")
    monkeypatch.setenv("JARVIS_USER_TOKEN", "guest-secret")
    monkeypatch.setattr(persistence, "MEMORY_DIR", root)
    monkeypatch.setattr(conversation, "MEMORY_DIR", root)
    monkeypatch.setattr(todo_tool, "TODOS", todo_tool.TodoStore())
    cp = CheckpointManager(str(root / "cp.db"))
    cp.initialize()
    memory = MemoryManager()
    memory.set_checkpoint_manager(cp)
    orch = Orchestrator.__new__(Orchestrator)
    orch.checkpoints, orch.memory = cp, memory
    orch.notes = NotesStore(root / "notes.json")
    orch.autonomy_queue = TaskQueue(str(root / "queue.db"))
    orch.autonomy_queue.initialize()
    orch._session_id_default = "open-now"
    orch._turn_lease_max_wait = .05
    monkeypatch.setattr(web, "orch", orch)
    monkeypatch.setattr(route, "get_orch", lambda: orch)
    yield Hub(orch, root, TestClient(web.app, client=("192.0.2.10", 4000)))
    orch.autonomy_queue.close()
    cp.close()


# ── select, confirm, undo ────────────────────────────────────────────────────────

async def test_pruned_selected_sessions_come_back_whole_after_undo(hub):
    for sid, title in (("a", "Trip"), ("b", "Bills"), ("keep", "Garden")):
        await hub.chat(sid, f"words of {sid}", title=title, days_old=3)
    hub.cp.set_pinned("a", True)
    hub.cp.set_session_project("a", "board-1")
    hub.orch.notes.set("a", "bring the map")
    todo_tool.TODOS.write("a", [{"id": "1", "content": "pack", "status": "pending"}], posture="guest", tainted=True)
    own.note(hub.cp, "a", "words of a")
    before = {sid: (hub.turns(sid), hub.meta(sid), hub.cp.session_row(sid)) for sid in ("a", "b")}
    mtime = (hub.root / "a.json").stat().st_mtime_ns

    review = hub.review(session_ids=["b", "a"])
    assert [(c["session_id"], c["title"], c["pinned"]) for c in review["chats"]] == [
        ("b", "Bills", False), ("a", "Trip", True)]
    assert hub.ids() == {"a", "b", "keep"} and not hub.copies(), "a review deletes nothing"

    done = hub.prune(review["chats"])
    assert done.status_code == 200, done.text
    body = done.json()
    assert body["ok"] and [c["session_id"] for c in body["deleted"]] == ["b", "a"] and not body["failed"]
    assert hub.ids() == {"keep"} and not (hub.root / "a.json").exists()
    assert hub.found("words") == {"keep"}
    listed = hub.get("/sessions/deleted").json()["sets"]
    assert [(s["set_id"], s["conversations"], sorted(s["titles"]), s["back"]) for s in listed] == [
        (body["set_id"], 2, ["Bills", "Trip"], False)]

    back = hub.post(f"/sessions/deleted/{body['set_id']}/restore")
    assert back.status_code == 200, back.text
    assert sorted(c["session_id"] for c in back.json()["restored"]) == ["a", "b"] and not back.json()["failed"]
    hub.restart()
    for sid, (turns, meta, row) in before.items():
        assert hub.turns(sid) == turns
        after = hub.meta(sid)
        assert after.pop("kept_at") and after.pop("restored_copies") and after == meta
        now = hub.cp.session_row(sid)
        assert {k: now[k] for k in ("instance_id", "started_at", "ended_at", "turn_count")} == {
            k: row[k] for k in ("instance_id", "started_at", "ended_at", "turn_count")}
    assert hub.orch.notes.get("a") == "bring the map"
    item, = todo_tool.TODOS.read("a")["todos"]
    assert (item["content"], item["tainted"], item["by"]) == ("pack", True, "guest")
    assert own.holds(hub.cp, "a", "words of a")
    assert (hub.root / "a.json").stat().st_mtime_ns == mtime, "a restored chat is not the newest one"
    assert hub.found("words") == {"a", "b", "keep"}
    assert hub.get("/sessions/deleted").json()["sets"][0]["back"] is True

    again = hub.post(f"/sessions/deleted/{body['set_id']}/restore").json()
    assert again["ok"] and {c["existing"] for c in again["restored"]} == {True}, "a second undo changes nothing"


def _evicted_turns(sid):
    """Older turns moved out of the live transcript, by the hub's own writer."""
    store = TranscriptArchive()
    turns = [{"role": "user", "content": f"old {i}{mark}tail", "timestamp": str(i)}
             for i, mark in enumerate(("\u2028", "\u2029", "\x85", " "))]
    store.on_pre_compress(turns, session_id=sid)
    return store, turns


def _captured_turn(sid):
    recorder = trajectory.TrajectoryRecorder(agent_id="jarvis", model="local", system="s", prompt="one\u2028two\x85")
    recorder.finish("three\u2029four")
    assert trajectory.save(sid, recorder)


async def test_every_stored_file_comes_back_byte_for_byte(hub):
    await hub.chat("a", "first\u2028second\x85third")
    store, turns = _evicted_turns("a")
    _captured_turn("a")
    await hub.chat("odd", "x")
    files = session_archive._files("odd", None)
    # What a crash, an editor or another writer can leave: none of it is ours to tidy up.
    files["log"].write_bytes(b'{"b":1,"a":"\\u0103"}\r\n\n  {"role": "user"}\n"quoted"\n{"torn": "\xe2\x80\xa8 ha')
    files["snapshot"].write_bytes(files["snapshot"].read_bytes().replace(b"\n", b"\r\n"))
    files["compaction_archive"].write_bytes(b"")

    def stored():
        return {(sid, name): path.read_bytes() for sid in ("a", "odd")
                for name, path in session_archive._files(sid, None).items() if path.exists()}

    before = stored()
    assert {name for sid, name in before if sid == "a"} == {"snapshot", "log", "compaction_archive", "trajectory"}
    done = hub.prune(hub.review(session_ids=["a", "odd"])["chats"]).json()
    assert done["ok"] and not stored()
    assert hub.post(f"/sessions/deleted/{done['set_id']}/restore").json()["ok"]
    assert stored() == before
    assert len(store.read("a")) == 4 and store.verify_pre_compress(turns, session_id="a")
    hub.restart()
    assert hub.turns("a")["turns"][0]["content"] == "first\u2028second\x85third"


async def test_a_copy_an_earlier_version_cut_at_a_line_separator_comes_back_as_whole_turns(hub):
    """Single deletes made before the undo existed kept such a turn in pieces."""
    await hub.chat("a", "short")
    store, turns = _evicted_turns("a")
    deleted = hub.http.delete("/sessions/a?confirm=DELETE", headers=OWNER).json()
    copy = session_archive.read_backup(deleted["backup"])
    copy.pop("raw", None)
    lines = [line for turn in copy["compaction_archive"]
             for line in json.dumps(turn, ensure_ascii=False).splitlines()]
    copy["compaction_archive"] = [json.loads(line) if line.endswith("}") and line.startswith("{") else line
                                  for line in lines]
    assert len(copy["compaction_archive"]) == 7
    session_archive._write_backup(copy, Path(deleted["backup"]))
    listed, = hub.get("/sessions/deleted").json()["sets"]
    assert hub.post(f"/sessions/deleted/{listed['set_id']}/restore").json()["ok"]
    assert [" ".join(row["content"].split()) for row in store.read("a")] == [f"old {i} tail" for i in range(4)]


async def test_a_chat_that_changed_after_the_review_stops_the_whole_delete(hub):
    await hub.chat("a", title="Trip")
    await hub.chat("b", title="Bills")
    chats = hub.review(session_ids=["a", "b"])["chats"]
    await hub.orch.memory.add_turn("b", "user", "one more thing")
    refused = hub.prune(chats)
    assert refused.status_code == 409 and refused.json()["reason"] == "changed"
    assert [(c["session_id"], c["reason"]) for c in refused.json()["changed"]] == [("b", "changed")]
    assert hub.ids() == {"a", "b"} and not hub.copies()
    hub.cp.set_pinned("a", True)                    # a pin set in another tab counts as a change too
    assert hub.prune(chats[:1]).status_code == 409


@pytest.mark.parametrize("change", [{"confirm": "yes"}, {"confirm": ""}, {"request_id": "x"}, {"chats": []},
                                    {"chats": [{"session_id": "../a", "revision": "0" * 64}]},
                                    {"chats": [{"session_id": "a", "revision": "short"}]}, {"extra": 1}])
async def test_a_delete_without_a_real_confirmation_is_refused(hub, change):
    await hub.chat("a")
    chat, = hub.review(session_ids=["a"])["chats"]
    body = {"chats": [{"session_id": "a", "revision": chat["revision"]}], "confirm": "DELETE",
            "request_id": str(uuid.uuid4()), **change}
    answer = hub.post("/sessions/prune", body)
    assert answer.status_code in (400, 422), answer.text
    assert hub.ids() == {"a"} and not hub.copies()


async def test_only_the_owner_can_review_prune_list_or_restore(hub):
    await hub.chat("a", title="Trip")
    chat, = hub.review(session_ids=["a"])["chats"]
    done = hub.prune([chat]).json()
    for headers in (GUEST, {}):
        assert hub.post("/sessions/prune/review", {"session_ids": ["a"]}, headers).status_code in (401, 403)
        assert hub.post("/sessions/prune", {}, headers).status_code in (401, 403)
        assert hub.get("/sessions/deleted", headers).status_code in (401, 403)
        assert hub.post(f"/sessions/deleted/{done['set_id']}/restore", {}, headers).status_code in (401, 403)
    assert hub.ids() == set()


async def test_the_chat_in_use_is_never_pruned(hub):
    await hub.chat("open-now", "talking")
    await hub.chat("a")
    review = hub.review(session_ids=["open-now", "a", "ghost"])
    assert [c["session_id"] for c in review["chats"]] == ["a"]
    assert {(s["session_id"], s["reason"]) for s in review["skipped"]} == {("open-now", "in_use"), ("ghost", "not_found")}
    hub.orch._channel_sessions = {"telegram:1": "a"}       # someone opens it after the review
    refused = hub.prune(review["chats"])
    assert refused.status_code == 409 and refused.json()["changed"][0]["reason"] == "in_use"
    assert hub.ids() == {"open-now", "a"}


async def test_a_continued_chat_goes_and_comes_back_as_one_conversation(hub):
    await hub.chat("root", "the first part", title="Novel")
    child = (await create_continuation(hub.orch, "root", str(uuid.uuid4())))["session_id"]
    review = hub.review(session_ids=[child, "root"])
    chat, = review["chats"]
    assert (chat["session_id"], chat["sessions"]) == (child, 2)
    done = hub.prune([chat]).json()
    assert done["ok"] and hub.ids() == set() and len(hub.copies()) == 2
    back = hub.post(f"/sessions/deleted/{done['set_id']}/restore").json()
    assert back["ok"] and hub.ids() == {"root", child}
    assert hub.cp.lineage_members(child) == ["root", child]
    hub.restart()
    assert [t["content"] for t in hub.turns(child)["turns"]] == ["the first part", "answer to the first part"]


async def test_an_undone_chat_keeps_the_standing_of_imported_text(hub):
    raw = json.dumps({"schema_version": 1, "session_id": "elsewhere", "scope": "retained_current_history",
                      "redacted": True, "turn_count": 1, "turns": [
                          {"turn": 0, "role": "user", "content": "copied words", "agent_id": None,
                           "timestamp": "2026-09-01T10:00:00+00:00"}]})
    sha = hub.post("/sessions/import", {"transcript": raw}).json()["preview_sha256"]
    sid = hub.post("/sessions/import", {"transcript": raw, "confirm_sha256": sha}).json()["session_id"]
    done = hub.prune(hub.review(session_ids=[sid])["chats"]).json()
    assert hub.post(f"/sessions/deleted/{done['set_id']}/restore").json()["ok"]
    from agents.core import foreign_history

    assert foreign_history.status(hub.cp, sid).tainted
    assert hub.get("/sessions", GUEST).json().get("sessions", []) == [] or hub.get("/sessions", GUEST).status_code == 403


# ── rules: empty, old, source ────────────────────────────────────────────────────

async def test_delete_empty_finds_only_chats_with_nothing_in_them(hub):
    for sid in ("e1", "e2"):
        await hub.chat(sid, "")
    await hub.chat("open-now", "")
    await hub.chat("talk", "words")
    await hub.chat("noted", "")
    hub.orch.notes.set("noted", "keep me")
    await hub.chat("pinned", "", pinned=True)
    await hub.chat("torn", "")
    (hub.root / "torn.json").write_bytes(b'{"turns": [')         # cannot be read: not known to be empty
    review = hub.review(empty_only=True)
    assert {c["session_id"] for c in review["chats"]} == {"e1", "e2"} and review["total"] == 2
    assert {(s["session_id"], s["reason"]) for s in review["skipped"]} == {("open-now", "in_use"), ("pinned", "pinned")}


async def test_the_age_rule_and_the_source_rule_combine(hub):
    await hub.chat("old", "x", days_old=40)
    await hub.chat("old-pinned", "x", days_old=40, pinned=True)
    await hub.chat("old-away", "x", days_old=40, archived=True)
    await hub.chat("new", "x")
    assert {c["session_id"] for c in hub.review(older_than_days=30)["chats"]} == {"old", "old-away"}
    assert {c["session_id"] for c in hub.review(older_than_days=30, archived="active")["chats"]} == {"old"}
    assert {c["session_id"] for c in hub.review(older_than_days=30, source="native")["chats"]} == {"old", "old-away"}
    assert hub.review(older_than_days=30, source="hermes")["chats"] == []
    assert hub.review(older_than_days=41)["total"] == 0


@pytest.mark.parametrize("bad", [{}, {"older_than_days": 0}, {"older_than_days": True}, {"empty_only": False},
                                 {"session_ids": []}, {"session_ids": ["a"], "empty_only": True},
                                 {"session_ids": ["a/b"]}, {"source": "nowhere"}, {"archived": "archived", "x": 1}])
async def test_a_rule_that_would_mean_everything_is_refused(hub, bad):
    await hub.chat("a")
    assert hub.post("/sessions/prune/review", bad).status_code == 422


async def test_a_long_match_says_how_many_more_there_are(hub, monkeypatch):
    from agents.core import session_prune

    monkeypatch.setattr(session_prune, "MAX_CHATS", 2)
    for n in range(3):
        await hub.chat(f"c{n}", "x", days_old=10 + n)
    review = hub.review(older_than_days=5)
    assert (len(review["chats"]), review["total"], review["more"]) == (2, 3, 1)


# ── the undo window ──────────────────────────────────────────────────────────────

async def test_a_large_prune_can_be_undone_whole_after_many_later_deletes(hub, monkeypatch):
    monkeypatch.setenv("JARVIS_SESSION_BACKUP_KEEP", "3")
    many = [await hub.chat(f"m{n}", f"text {n}") for n in range(12)]
    done = hub.prune(hub.review(session_ids=many)["chats"]).json()
    assert done["ok"] and done["undo"] == {"kept_until_newer_deletes": 3}
    for n in range(2):                                            # two later deletes, the usual single route
        await hub.chat(f"later{n}")
        assert hub.http.delete(f"/sessions/later{n}?confirm=DELETE", headers=OWNER).status_code == 200
    back = hub.post(f"/sessions/deleted/{done['set_id']}/restore").json()
    assert back["ok"] and hub.ids() == set(many)


async def test_a_retry_of_the_same_request_finishes_the_delete_once(hub, monkeypatch):
    for sid in ("a", "b", "c"):
        await hub.chat(sid)
    chats = hub.review(session_ids=["a", "b", "c"])["chats"]
    request, real, calls = str(uuid.uuid4()), session_archive._write_backup, []

    def full_disk(record, target):
        calls.append(record["session_id"])
        if record["session_id"] == "b":
            raise OSError("disk full")
        return real(record, target)

    with monkeypatch.context() as patch:
        patch.setattr(session_archive, "_write_backup", full_disk)
        first = hub.prune(chats, request).json()
    assert not first["ok"] and [c["session_id"] for c in first["deleted"]] == ["a", "c"]
    assert [(c["session_id"], c["reason"]) for c in first["failed"]] == [("b", "backup_failed")]
    assert hub.ids() == {"b"}
    second = hub.prune(chats, request).json()
    assert second["ok"] and second["set_id"] == first["set_id"]
    assert {c["session_id"] for c in second["deleted"]} == {"a", "b", "c"}
    assert len(hub.copies()) == 3 and hub.ids() == set()
    assert hub.post(f"/sessions/deleted/{first['set_id']}/restore").json()["ok"] and hub.ids() == {"a", "b", "c"}
    # the same request again, after the undo: the chats were kept since, so it is not confirmed
    assert hub.prune(chats, request).status_code == 409 and hub.ids() == {"a", "b", "c"}


def _failing_backup(monkeypatch, failing):
    """A backup folder with no room for one session."""
    real = session_archive._write_backup

    def full_disk(record, target):
        if record["session_id"] == failing:
            raise OSError("disk full")
        return real(record, target)

    patch = monkeypatch.context()
    patch.__enter__().setattr(session_archive, "_write_backup", full_disk)
    return lambda: patch.__exit__(None, None, None)


async def _novel(hub):
    await hub.chat("root", "the first part", title="Novel")
    return (await create_continuation(hub.orch, "root", str(uuid.uuid4())))["session_id"]


async def test_a_delete_that_stops_between_the_parts_of_a_chat_says_so_and_the_same_request_finishes_it(hub, monkeypatch):
    child = await _novel(hub)
    await hub.chat("other")
    chats, request = hub.review(session_ids=[child, "other"])["chats"], str(uuid.uuid4())
    room = _failing_backup(monkeypatch, "root")
    first = hub.prune(chats, request).json()
    stopped, = first["failed"]
    assert (stopped["session_id"], stopped["sessions"], stopped["parts"], stopped["left"], stopped["reason"]) == (
        child, 1, 2, "root", "backup_failed")
    assert [c["session_id"] for c in first["deleted"]] == ["other"] and hub.ids() == {"root"}
    assert hub.prune(chats, request).json()["failed"] == [stopped], "still full: the same answer, nothing else"
    room()
    second = hub.prune(chats, request)
    assert second.status_code == 200, second.text
    assert second.json()["ok"] and hub.ids() == set() and second.json()["set_id"] == first["set_id"]
    assert [(c["session_id"], c["sessions"], c["parts"]) for c in second.json()["deleted"]] == [
        (child, 2, 2), ("other", 1, 1)]
    assert hub.post(f"/sessions/deleted/{first['set_id']}/restore").json()["ok"]
    assert hub.ids() == {"root", child, "other"} and hub.cp.lineage_members(child) == ["root", child]
    assert hub.prune(chats, request).status_code == 409, "an undo ends that confirmation"


async def test_a_half_deleted_chat_can_be_undone_or_is_refused_with_what_went_before(hub, monkeypatch):
    child = await _novel(hub)
    chats, request = hub.review(session_ids=[child])["chats"], str(uuid.uuid4())
    room = _failing_backup(monkeypatch, "root")
    stopped = hub.prune(chats, request).json()
    room()
    await hub.orch.memory.add_turn("root", "user", "said since")
    refused = hub.prune(chats, request)
    assert refused.status_code == 409 and hub.ids() == {"root"}
    body = refused.json()
    assert (body["set_id"], body["left"]) == (stopped["set_id"], ["root"])
    assert [(c["session_id"], c["title"], c["reason"], c["sessions"], c["parts"]) for c in body["changed"]] == [
        (child, "Novel #2", "changed", 1, 2)]
    back = hub.post(f"/sessions/deleted/{body['set_id']}/restore").json()
    assert back["ok"] and hub.cp.lineage_members(child) == ["root", child]


async def test_undo_leaves_a_part_that_was_never_deleted_and_was_used_since(hub, monkeypatch):
    child = await _novel(hub)
    chats, real = hub.review(session_ids=[child])["chats"], hub.orch.memory.forget_session_embeddings

    async def recall_down(sid):
        if sid == "root":
            raise OSError("no answer")                  # after the root's copy was written
        return await real(sid)

    monkeypatch.setattr(hub.orch.memory, "forget_session_embeddings", recall_down)
    stopped = hub.prune(chats).json()
    assert stopped["failed"][0]["reason"] == "recall_unavailable" and hub.ids() == {"root"} and len(hub.copies()) == 1
    await hub.orch.memory.add_turn("root", "user", "said since")
    back, = hub.post(f"/sessions/deleted/{stopped['set_id']}/restore").json()["restored"]
    assert (back["existing"], back["other_version"]) == (False, False) and hub.ids() == {"root", child}
    assert hub.turns("root")["turns"][-1]["content"] == "said since"


async def test_a_file_that_cannot_be_removed_is_not_called_a_chat_that_was_kept(hub, monkeypatch):
    await hub.chat("a", "the words", title="Trip")
    hub.orch.notes.set("a", "bring the map")
    chats, request = hub.review(session_ids=["a"])["chats"], str(uuid.uuid4())
    real = Path.unlink

    def held_open(self, *args, **kwargs):
        if self.name == "a.json":
            raise PermissionError("another program has it open")
        return real(self, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(Path, "unlink", held_open)
        first = hub.prune(chats, request).json()
    assert not first["ok"] and hub.ids() == set()
    assert [(c["reason"], c["sessions"], c["parts"], c["left"]) for c in first["failed"]] == [("files_left", 1, 1, None)]
    assert (hub.root / "a.json").exists() and hub.orch.notes.get("a") == ""
    assert hub.prune(chats, request).json()["ok"] and not (hub.root / "a.json").exists()
    assert hub.post(f"/sessions/deleted/{first['set_id']}/restore").json()["ok"]
    hub.restart()
    assert hub.turns("a")["turns"][0]["content"] == "the words" and hub.orch.notes.get("a") == "bring the map"


async def test_a_left_file_with_a_line_separator_does_not_block_the_undo(hub, monkeypatch):
    await hub.chat("a", "one\u2028two")
    before, real = (hub.root / "a.jsonl").read_bytes(), Path.unlink

    def held_open(self, *args, **kwargs):
        if self.name == "a.jsonl":
            raise PermissionError("another program has it open")
        return real(self, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(Path, "unlink", held_open)
        done = hub.prune(hub.review(session_ids=["a"])["chats"]).json()
    assert done["failed"][0]["reason"] == "files_left"
    assert hub.post(f"/sessions/deleted/{done['set_id']}/restore").json()["ok"]
    assert (hub.root / "a.jsonl").read_bytes() == before


# ── what counts as a change ──────────────────────────────────────────────────────

def _write_note(hub, sid):
    hub.orch.notes.set(sid, "written after the review")


def _write_checklist(hub, sid):
    todo_tool.TODOS.write(sid, [{"id": "1", "content": "written after the review", "status": "pending"}])


def _write_compacted_turns(hub, sid):
    path = session_archive._files(sid, None)["compaction_archive"]
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text('{"content": "older words"}\n', encoding="utf-8")


def _plan_a_schedule(hub, sid):
    instance = hub.cp.session_row(sid)["instance_id"]
    with hub.cp._lock, hub.cp._conn as db:
        db.execute("INSERT INTO session_heartbeats VALUES (?,?,?)", (
            sid, instance, json.dumps({"status": "paused", "instruction": "look"})))


WRITES = pytest.mark.parametrize("write", [_write_note, _write_checklist, _write_compacted_turns, _plan_a_schedule])


@WRITES
async def test_what_is_kept_with_an_empty_chat_after_the_review_stops_its_delete(hub, write):
    await hub.chat("e", "")
    chat, = hub.review(empty_only=True)["chats"]
    write(hub, "e")
    refused = hub.prune([chat])
    assert refused.status_code == 409 and refused.json()["changed"][0]["reason"] == "changed"
    assert hub.ids() == {"e"} and not hub.copies()


@WRITES
async def test_an_imported_chat_that_was_added_to_is_not_undone(hub, write):
    raw = _portable("one", "first file")
    sha = hub.post("/sessions/import", {"transcript": raw}).json()["preview_sha256"]
    made = hub.post("/sessions/import", {"transcript": raw, "confirm_sha256": sha}).json()
    write(hub, made["session_id"])
    assert hub.prune([made]).status_code == 409 and hub.ids() == {made["session_id"]}


def _pin(hub, sid):
    assert hub.cp.set_pinned(sid, True)


def _rename(hub, sid):
    assert hub.cp.set_session_title(sid, "Never delete", "human", replace=("human",))


def _move_to_project(hub, sid):
    assert hub.cp.set_session_project(sid, "board-9")


def _start_a_task(hub, sid):
    with hub.cp._lock, hub.cp._conn as db:
        db.execute("UPDATE session_history_instances SET background_task=? WHERE session_id=?",
                   (json.dumps({"status": "queued"}), sid))


def _during_the_backup(hub, monkeypatch, write):
    real = session_archive._write_backup

    def meanwhile(record, target):
        done = real(record, target)
        write(hub, record["session_id"])
        return done

    monkeypatch.setattr(session_archive, "_write_backup", meanwhile)


def _last_moment(hub, monkeypatch, write):
    """After every check but the one in the delete's own transaction."""
    real = hub.orch.memory.forget_session_embeddings

    async def meanwhile(sid):
        gone = await real(sid)
        write(hub, sid)
        return gone

    monkeypatch.setattr(hub.orch.memory, "forget_session_embeddings", meanwhile)


def _remember(hub, sid):
    vector = [0.1] * hub.orch.memory.vectors.dimension
    hub.orch.memory.vectors.add("mem-1", vector, {"session": sid, "text": "x"})
    return vector


@pytest.mark.parametrize("when, write", [
    (when, write) for when in (_during_the_backup, _last_moment)
    for write in (_write_note, _write_checklist, _write_compacted_turns, _plan_a_schedule, _pin, _rename,
                  _move_to_project, _start_a_task)
    # Only a turn writes the file of compacted turns, and a turn waits for the locks a delete holds.
    if (when, write) != (_last_moment, _write_compacted_turns)])
async def test_a_change_made_while_the_chat_is_being_deleted_keeps_the_chat(hub, monkeypatch, when, write):
    await hub.chat("a", title="Trip")
    vector = _remember(hub, "a")
    chats, written = hub.review(session_ids=["a"])["chats"], []

    def once(hub, sid):
        write(hub, sid)
        written.append((hub.meta(sid), hub.cp.session_rows_for_backup(sid), hub.orch.notes.get(sid)))

    when(hub, monkeypatch, once)
    body = hub.prune(chats).json()
    assert not body["ok"] and body["set_id"] is None and not hub.copies()
    assert [(c["session_id"], c["reason"], c["sessions"]) for c in body["failed"]] == [("a", "changed", 0)]
    assert (hub.meta("a"), hub.cp.session_rows_for_backup("a"), hub.orch.notes.get("a")) == written[0]
    assert hub.turns("a")["turns"][0]["content"] == "hello"
    assert list(hub.orch.memory.vectors.get("mem-1").vector) == vector, "recall still finds the chat"


@pytest.mark.parametrize("backend", ["memory", "sqlite"])
async def test_a_chat_that_stays_keeps_what_other_embedding_models_remember_of_it(hub, monkeypatch, backend):
    memory = hub.orch.memory
    await hub.chat("a", title="Trip")
    await hub.chat("b")
    old = SQLiteVectorStore(memory._vector_path, "old-model", 3)
    if backend == "sqlite":
        memory.vectors, memory.vector_backend = SQLiteVectorStore(memory._vector_path, "in use", 3), "sqlite"
    waiting = SQLiteVectorStore(memory._waiting_path(), "old-model", 3)
    for store in (old, waiting):
        store.add("mem-1", [0.1, 0.2, 0.3], {"session": "a", "text": "x"})
        store.add("mem-2", [0.1, 0.2, 0.3], {"session": "b", "text": "y"})
    vector = _remember(hub, "a")

    def rows():
        found = {}
        for store in (old, waiting):
            with _connection(store.path, create=False) as conn:
                found[store.path.name] = sorted(tuple(row) for row in conn.execute("SELECT * FROM vectors"))
        return found

    before, chats = rows(), hub.review(session_ids=["a"])["chats"]
    with monkeypatch.context() as patch:
        _last_moment(hub, patch, _pin)
        assert [c["reason"] for c in hub.prune(chats).json()["failed"]] == ["changed"]
    after = rows()
    if backend == "sqlite":              # the store in use is told the time of the write again
        assert list(memory.vectors.get("mem-1").vector) == vector
        before, after = ({name: [row for row in found if row[0] != "in use"] for name, found in state.items()}
                         for state in (before, after))
    assert after == before
    # A chat that does go is gone from each of them, and nothing of another chat is.
    assert hub.prune(hub.review(session_ids=["a"])["chats"]).json()["ok"]
    assert all(store.get("mem-1") is None and store.get("mem-2") is not None for store in (old, waiting))


@pytest.mark.parametrize("when", [_during_the_backup, _last_moment])
async def test_a_single_delete_never_loses_a_pin_that_its_undo_could_not_bring_back(hub, monkeypatch, when):
    await hub.chat("a", title="Trip")
    when(hub, monkeypatch, _pin)
    refused = hub.http.delete("/sessions/a?confirm=DELETE", headers=OWNER)
    assert (refused.status_code, refused.json()["reason"]) == (409, "changed")
    assert hub.meta("a")["pinned_at"] and not hub.copies()


async def test_a_delete_that_deleted_nothing_takes_no_undo_slot(hub, monkeypatch):
    monkeypatch.setenv("JARVIS_SESSION_BACKUP_KEEP", "2")
    await hub.chat("real")
    real = hub.prune(hub.review(session_ids=["real"])["chats"]).json()
    await hub.chat("a")
    _remember(hub, "a")

    async def recall_down(sid):
        raise OSError("no answer")

    def rows_locked(*args, **kwargs):
        raise sqlite3.OperationalError("database is locked")

    for target, name, failing, reason in (
            (hub.orch.memory, "forget_session_embeddings", recall_down, "recall_unavailable"),
            (hub.cp, "delete_session_rows", rows_locked, "store_unavailable")):
        for _ in range(3):
            with monkeypatch.context() as patch:
                patch.setattr(target, name, failing)
                body = hub.prune(hub.review(session_ids=["a"])["chats"]).json()
            assert body["failed"][0]["reason"] == reason and body["set_id"] is None
            assert [s["set_id"] for s in hub.get("/sessions/deleted").json()["sets"]] == [real["set_id"]]
    assert hub.ids() == {"a"} and hub.orch.memory.vectors.get("mem-1") is not None
    await hub.chat("z")
    assert hub.prune(hub.review(session_ids=["z"])["chats"]).json()["ok"]
    assert hub.post(f"/sessions/deleted/{real['set_id']}/restore").json()["ok"]


async def test_undo_never_overwrites_a_chat_that_took_the_id_since(hub):
    await hub.chat("a", "the old one")
    await hub.chat("b", "the other")
    done = hub.prune(hub.review(session_ids=["a", "b"])["chats"]).json()
    await hub.chat("a", "a new one")
    back = hub.post(f"/sessions/deleted/{done['set_id']}/restore").json()
    assert not back["ok"] and [(c["session_id"], c["reason"]) for c in back["failed"]] == [("a", "id_in_use")]
    assert [c["session_id"] for c in back["restored"]] == ["b"]
    assert [t["content"] for t in hub.turns("a")["turns"]][0] == "a new one"


async def test_an_older_version_that_is_open_is_never_called_the_newer_one(hub):
    def words():
        return [t["content"] for t in hub.turns("a")["turns"]]

    def sets():
        return {s["set_id"]: (s["back"], s["other_version"]) for s in hub.get("/sessions/deleted").json()["sets"]}

    def undo(one):
        return hub.post(f"/sessions/deleted/{one['set_id']}/restore").json()

    await hub.chat("a", "v1")
    old = hub.prune(hub.review(session_ids=["a"])["chats"]).json()
    assert undo(old)["ok"]
    assert await hub.orch.memory.resume_session("a")
    await hub.orch.memory.add_turn("a", "user", "NEW WORDS")
    new = hub.prune(hub.review(session_ids=["a"])["chats"]).json()
    assert undo(old)["ok"] and words() == ["v1", "answer to v1"]
    assert sets() == {old["set_id"]: (True, False), new["set_id"]: (False, True)}
    refused = undo(new)
    assert not refused["ok"] and [(c["session_id"], c["reason"]) for c in refused["failed"]] == [("a", "other_version")]
    assert "a different version of this chat is open" in _cli(hub, "undelete", new["set_id"])[2]
    # the way out it names: delete the open one, then bring the newer one back
    assert hub.prune(hub.review(session_ids=["a"])["chats"]).json()["ok"]
    assert undo(new)["ok"] and words() == ["v1", "answer to v1", "NEW WORDS"]
    assert sets()[new["set_id"]] == (True, False)
    # deleted unchanged and brought back from the older of two equal copies: both are back
    same = hub.prune(hub.review(session_ids=["a"])["chats"]).json()
    assert undo(new)["ok"] and sets()[same["set_id"]] == (True, False)
    assert await hub.orch.memory.resume_session("a")
    await hub.orch.memory.add_turn("a", "user", "and more")       # used since: it did come back
    assert sets()[new["set_id"]] == (True, False) and undo(new)["restored"][0]["existing"] is True


async def test_an_undo_that_stops_half_way_can_be_run_again(hub, monkeypatch):
    await hub.chat("a", "half way")
    before = hub.turns("a")
    done = hub.prune(hub.review(session_ids=["a"])["chats"]).json()

    def no_store(*_args, **_kwargs):
        import sqlite3

        raise sqlite3.OperationalError("disk I/O error")

    with monkeypatch.context() as patch:
        patch.setattr(CheckpointManager, "restore_session_rows", no_store)
        first = hub.post(f"/sessions/deleted/{done['set_id']}/restore").json()
    assert not first["ok"] and first["failed"][0]["reason"] == "store_unavailable"
    assert hub.ids() == set() and not (hub.root / "a.json").exists(), "no transcript without its chat"
    (hub.root / "a.json").write_bytes(b"")                       # what a crash mid-write could leave
    assert not hub.post(f"/sessions/deleted/{done['set_id']}/restore").json()["ok"]
    (hub.root / "a.json").unlink()
    assert hub.post(f"/sessions/deleted/{done['set_id']}/restore").json()["ok"]
    hub.restart()
    assert hub.turns("a") == before


async def test_an_undone_chat_whose_title_was_taken_gets_a_number(hub):
    await hub.chat("a", title="Trip")
    done = hub.prune(hub.review(session_ids=["a"])["chats"]).json()
    await hub.chat("b", title="Trip")
    back = hub.post(f"/sessions/deleted/{done['set_id']}/restore").json()
    assert back["restored"][0]["title"] == "Trip (2)" == hub.cp.session_title("a")["title"]


async def test_retention_does_not_delete_a_restored_chat_again(hub):
    await hub.chat("a", days_old=400, archived=True)
    done = hub.prune(hub.review(session_ids=["a"])["chats"]).json()
    hub.post(f"/sessions/deleted/{done['set_id']}/restore")
    horizon = (datetime.now(UTC) - timedelta(days=90)).isoformat()
    assert hub.cp.expired_sessions(horizon, archived_before=datetime.now(UTC).isoformat()) == []


async def test_unattended_work_does_not_start_again_after_an_undo(hub):
    await hub.chat("a")
    instance = hub.cp.session_row("a")["instance_id"]
    with hub.cp._lock, hub.cp._conn as db:
        db.execute("INSERT INTO session_heartbeats VALUES ('a',?,?)", (instance, json.dumps(
            {"status": "active", "next_at": 1.0, "revision": "r", "instruction": "check the oven"})))
        db.execute("UPDATE session_history_instances SET background_task=? WHERE session_id='a'",
                   (json.dumps({"status": "queued", "revision": "r"}),))
    chat, = hub.review(session_ids=["a"])["chats"]
    assert chat["scheduled"] is True
    done = hub.prune([chat]).json()
    hub.post(f"/sessions/deleted/{done['set_id']}/restore")
    state = json.loads(hub.cp._conn.execute("SELECT state FROM session_heartbeats").fetchone()[0])
    assert (state["status"], state["next_at"], state["instruction"]) == ("paused", None, "check the oven")
    assert state["revision"] != "r"
    assert hub.cp._conn.execute("SELECT background_task FROM session_history_instances WHERE session_id='a'"
                                ).fetchone()[0] is None


async def test_recall_of_a_pruned_chat_comes_back_with_its_marks(hub):
    await hub.chat("a", "x")
    vector = [0.5] * hub.orch.memory.vectors.dimension
    hub.orch.memory.vectors.add("mem-1", vector, {"session": "a", "text": "x", "tainted": True})
    done = hub.prune(hub.review(session_ids=["a"])["chats"]).json()
    assert len(hub.orch.memory.vectors) == 0
    assert hub.post(f"/sessions/deleted/{done['set_id']}/restore").json()["ok"]
    record = hub.orch.memory.vectors.get("mem-1")
    assert record.metadata == {"session": "a", "text": "x", "tainted": True} and list(record.vector) == vector


def test_the_copy_of_a_chats_recall_does_not_load_the_whole_store(tmp_path):
    store = SQLiteVectorStore(tmp_path / "v" / "v.db", "ns", 4)
    store.add("mine", [1.0, 2.0, 3.0, 4.0], {"session": "a", "text": "t"})
    with _connection(store.path, create=True) as conn, conn:
        conn.executemany("INSERT INTO vectors VALUES ('ns', ?, ?, ?, 0)", (
            (f"x{n}", "[" + "0.25," * 4000 + "0]", json.dumps({"session": f"s{n}"})) for n in range(500)))
    tracemalloc.start()
    try:
        found = store.records_where("session", "a")
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    assert [(row["id"], row["vector"], row["metadata"]) for row in found] == [
        ("mine", [1.0, 2.0, 3.0, 4.0], {"session": "a", "text": "t"})]
    assert peak < 1_000_000, f"{peak} bytes for one entry; the store holds 10 MB of others"


async def test_forgetting_everything_also_removes_the_undo_copies(hub):
    await hub.chat("a", "a private matter")
    done = hub.prune(hub.review(session_ids=["a"])["chats"]).json()
    assert hub.copies()
    data_purge.purge_data(str(hub.root), backup_first=False, memory=True)
    assert not hub.copies()
    assert hub.post(f"/sessions/deleted/{done['set_id']}/restore").status_code == 404


@pytest.mark.parametrize("held", ["one copy", "the folder"])
async def test_a_copy_that_cannot_be_removed_does_not_stop_the_forget(hub, monkeypatch, held):
    for sid in ("a", "b"):
        await hub.chat(sid, "a private matter")
    assert hub.prune(hub.review(session_ids=["a", "b"])["chats"]).json()["ok"]
    (hub.root / "other_store.txt").write_text("private", encoding="utf-8")
    folder, unlink, listdir = session_archive.default_backup_dir(), Path.unlink, os.listdir
    kept = hub.copies()[0]

    def no_unlink(self, *args, **kwargs):
        if self.name == kept:
            raise PermissionError("another program has it open")
        return unlink(self, *args, **kwargs)

    def no_list(path="."):
        if Path(path) == folder:
            raise PermissionError("no access")
        return listdir(path)

    with monkeypatch.context() as patch:
        patch.setattr(Path, "unlink", no_unlink) if held == "one copy" else patch.setattr(os, "listdir", no_list)
        report = data_purge.purge_data(str(hub.root), backup_first=False, memory=True)
    assert report["ok"] is False and not (hub.root / "other_store.txt").exists()
    named, = report["not_erased"]
    assert (kept if held == "one copy" else str(folder)) in named
    assert len(hub.copies()) == (1 if held == "one copy" else 2)
    assert data_purge.purge_data(str(hub.root), backup_first=False, memory=True)["ok"] and not hub.copies()


async def test_an_unknown_or_unreadable_undo_says_so(hub):
    assert hub.post("/sessions/deleted/b-0000000000000000/restore").status_code == 404
    assert hub.post("/sessions/deleted/..%2Fx/restore").status_code in (404, 422)
    await hub.chat("a")
    done = hub.prune(hub.review(session_ids=["a"])["chats"]).json()
    copy = session_archive.default_backup_dir() / hub.copies()[0]
    copy.write_bytes(b"not a copy")
    listed, = hub.get("/sessions/deleted").json()["sets"]
    assert listed["readable"] is False
    back = hub.post(f"/sessions/deleted/{done['set_id']}/restore").json()
    assert not back["ok"] and back["failed"][0]["reason"] == "copy_unreadable" and hub.ids() == set()


async def test_a_busy_chat_is_left_and_named_while_the_others_go(hub):
    await hub.chat("a")
    await hub.chat("b")
    chats = hub.review(session_ids=["a", "b"])["chats"]
    held, free = asyncio.Event(), asyncio.Event()

    async def turn():
        async with hub.orch.turn_lease("a") as mine:
            assert mine
            held.set()
            await free.wait()

    task = asyncio.create_task(turn())
    await held.wait()
    from agents.core import session_prune

    result = await session_prune.prune(hub.orch, chats, str(uuid.uuid4()))
    free.set()
    await task
    assert [(c["session_id"], c["reason"]) for c in result["failed"]] == [("a", "session_busy")]
    assert [c["session_id"] for c in result["deleted"]] == ["b"] and hub.ids() == {"a"}


# ── import ───────────────────────────────────────────────────────────────────────

def _portable(sid, text):
    return json.dumps({"schema_version": 1, "session_id": sid, "scope": "retained_current_history", "redacted": True,
                       "turn_count": 1, "turns": [{"turn": 0, "role": "user", "content": text, "agent_id": None,
                                                    "timestamp": "2026-09-01T10:00:00+00:00"}]})


async def test_an_import_can_be_undone_until_the_chat_is_used(hub):
    raw = _portable("one", "first file")
    sha = hub.post("/sessions/import", {"transcript": raw}).json()["preview_sha256"]
    made = hub.post("/sessions/import", {"transcript": raw, "confirm_sha256": sha}).json()
    chat = {"session_id": made["session_id"], "revision": made["revision"]}
    hub.turns(made["session_id"])                       # looking at it is not using it
    undone = hub.prune([chat])
    assert undone.status_code == 200 and hub.ids() == set()
    again = hub.post("/sessions/import", {"transcript": raw, "confirm_sha256": sha}).json()
    assert again["existing"] is False
    blocked = hub.post(f"/sessions/deleted/{undone.json()['set_id']}/restore").json()
    assert blocked["failed"][0]["reason"] == "imported_again" and hub.ids() == {again["session_id"]}
    hub.cp.rename_session(again["session_id"], "Mine now")
    assert hub.prune([{"session_id": again["session_id"], "revision": again["revision"]}]).status_code == 409


async def test_undoing_imports_together_uses_one_undo_slot(hub, monkeypatch):
    monkeypatch.setenv("JARVIS_SESSION_BACKUP_KEEP", "3")
    await hub.chat("real", "worth keeping")
    real = hub.prune(hub.review(session_ids=["real"])["chats"]).json()
    request, undone = str(uuid.uuid4()), None
    for n in range(5):
        raw = _portable(f"file{n}", f"text {n}")
        sha = hub.post("/sessions/import", {"transcript": raw}).json()["preview_sha256"]
        made = hub.post("/sessions/import", {"transcript": raw, "confirm_sha256": sha}).json()
        undone = hub.prune([made], request).json()              # what the panel sends: one id for all its undos
        assert undone["ok"]
    assert len(hub.get("/sessions/deleted").json()["sets"]) == 2
    assert hub.post(f"/sessions/deleted/{real['set_id']}/restore").json()["ok"] and hub.ids() == {"real"}
    assert len(hub.post(f"/sessions/deleted/{undone['set_id']}/restore").json()["restored"]) == 5


def test_backup_names_group_a_run_and_older_names_still_read(tmp_path):
    batch = "b" * 16
    names = [session_archive.backup_name("x", "20261224T000000000000Z", "1" * 16, batch),
             session_archive.backup_name("y", "20261224T000001000000Z", "2" * 16, batch),
             session_archive.backup_name("z", "20261224T000002000000Z", "3" * 16)]
    for n, name in enumerate(names):
        (tmp_path / name).write_bytes(b"x")
        os.utime(tmp_path / name, (n + 1, n + 1))
    assert [sorted(p.name for p in files) for files in session_archive.backup_sets(tmp_path)] == [
        [names[2]], sorted(names[:2])]


# ── the terminal ─────────────────────────────────────────────────────────────────

def _cli(hub, *args, admin=True):
    import io

    from agents.cli.client import HubError
    from agents.cli.nerva import Context, main

    class Client:
        def _answer(self, answer):
            if answer.status_code >= 400:
                raise HubError(answer.status_code, answer.json().get("error", ""))
            return answer.json()

        def get(self, path):
            return self._answer(hub.get(path, OWNER if admin else GUEST))

        def post(self, path, body):
            return self._answer(hub.post(path, body, OWNER if admin else GUEST))

    out, err = io.StringIO(), io.StringIO()
    context = Context(environ={}, out=out, err=err, inp=io.StringIO(), client_factory=lambda _env: Client())
    return main(["sessions", *args], context=context), out.getvalue(), err.getvalue()


async def test_the_command_line_reviews_deletes_and_undeletes(hub):
    from agents.cli.nerva import EXIT_AUTH, EXIT_FAILED, EXIT_OK, EXIT_USAGE

    await hub.chat("a", title="Trip", days_old=40)
    await hub.chat("b", title="Bills", days_old=40, pinned=True)
    code, out, _ = _cli(hub, "prune", "--older-than", "30")
    assert code == EXIT_OK and "Trip" in out and "kept: b  Bills (pinned)" in out and hub.ids() == {"a", "b"}
    command = out.strip().splitlines()[-1].split()
    assert command[:3] == ["nerva", "sessions", "prune"]
    code, out, _ = _cli(hub, *command[2:])
    assert code == EXIT_OK and "Deleted 1 conversation." in out and hub.ids() == {"b"}
    undo = next(line for line in out.splitlines() if line.startswith("Undo:")).split()[4]
    code, out, _ = _cli(hub, "undelete")
    assert code == EXIT_OK and undo in out and "Trip" in out
    assert _cli(hub, "undelete", undo)[0] == EXIT_OK and hub.ids() == {"a", "b"}
    # the old confirmation does not delete the chat again: it was kept since
    code, _, err = _cli(hub, *command[2:])
    assert code == EXIT_FAILED and "Nothing was deleted" in err and hub.ids() == {"a", "b"}
    assert _cli(hub, "prune")[0] == EXIT_USAGE == _cli(hub, "prune", "a", "--empty")[0]
    assert _cli(hub, "prune", "a", admin=False)[0] == EXIT_AUTH


async def test_the_command_line_says_when_only_a_part_of_a_chat_went(hub, monkeypatch):
    from agents.cli.nerva import EXIT_FAILED, EXIT_OK

    child = await _novel(hub)
    command = _cli(hub, "prune", child)[1].strip().splitlines()[-1].split()[2:]
    room = _failing_backup(monkeypatch, "root")
    code, out, err = _cli(hub, *command)
    room()
    assert code == EXIT_FAILED and "partly deleted:" in err and "1 of 2 parts" in err and "not deleted" not in err
    assert "nerva sessions prune root" in err and "Undo: nerva sessions undelete b-" in out
    command = _cli(hub, "prune", "root")[1].strip().splitlines()[-1].split()[2:]
    assert _cli(hub, *command)[0] == EXIT_OK and hub.ids() == set()
