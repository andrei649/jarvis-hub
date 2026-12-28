"""H640 - every message of a chat is found, read and exported however long it grew, and every
way of taking a chat up again works for long, heavy, old, imported, undone and compacted ones."""

import asyncio
import io
import json
import os
import re
from pathlib import Path
from urllib.error import HTTPError
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from agents.cli.client import HubClient
from agents.cli.nerva import EXIT_OK, EXIT_USAGE, Context, main
from agents.core import acp, data_purge, session_archive, session_commands
from agents.core.checkpoint import CheckpointManager
from agents.core.commands import Principal
from agents.core.memory import conversation, earlier_turns, persistence, turn_tools
from agents.core.memory.manager import MemoryManager
from agents.core.memory.session_search import register_session_search
from agents.core.orchestrator import Orchestrator, bind_turn_principal, reset_turn_principal
from agents.core.routers import acp as acp_routes
from agents.core.routers import sessions
from agents.core.session_continuation import create_continuation, prepare_session
from agents.core.session_import import import_turns
from agents.core.tool_rpc import ToolRPCServer
from tests.test_h141_prune_selected import hub as prune_hub  # noqa: F401 - a fixture

OWNER = {"X-Admin-Token": "owner-secret"}
WINDOW = 6


@pytest.fixture
def hub(tmp_path, monkeypatch):
    monkeypatch.setattr(persistence, "MEMORY_DIR", tmp_path)
    monkeypatch.setattr(conversation, "MEMORY_DIR", tmp_path)
    cp = CheckpointManager(str(tmp_path / "cp.db"))
    cp.initialize()
    orch = Orchestrator.__new__(Orchestrator)
    orch._runtime_settings = {}
    orch.checkpoints = cp
    restart(orch)
    orch.memory.conversation.max_turns = WINDOW
    orch._session_id_default = "existing-default"
    for module in (sessions, acp_routes):
        monkeypatch.setattr(module, "get_orch", lambda: orch)
    monkeypatch.setenv("JARVIS_ADMIN_TOKEN", "owner-secret")
    monkeypatch.setenv("JARVIS_USER_TOKEN", "guest-secret")
    app = FastAPI()
    app.include_router(sessions.router)
    orch.asked = []

    @app.post("/chat")
    async def chat(body: dict):
        orch.asked.append(body)
        return {"reply": "answer", "session_id": body["session_id"]}

    http = TestClient(app, client=("192.0.2.10", 4000))
    yield orch, http
    http.close()
    cp.close()


def restart(orch):
    """The hub stops and starts: only what is on disk is left."""
    limit = orch.memory.conversation.max_turns if hasattr(orch, "memory") else 100
    orch.memory = MemoryManager()
    orch.memory.set_checkpoint_manager(orch.checkpoints)
    orch.memory.conversation.max_turns = limit


def cli(http, *args):
    def through_app(request, **_):
        reply = http.request(request.method, request.full_url, headers=dict(request.header_items()),
                             content=request.data)
        if reply.status_code >= 400:
            raise HTTPError(request.full_url, reply.status_code, "refused", {}, io.BytesIO(reply.content))
        return io.BytesIO(reply.content)

    out, err = io.StringIO(), io.StringIO()
    code = main(list(args), context=Context(
        environ={"NERVA_HUB_URL": "http://127.0.0.1:8765", "JARVIS_USER_TOKEN": "guest-secret",
                 "JARVIS_ADMIN_TOKEN": "owner-secret"}, out=out, err=err, inp=io.StringIO(),
        client_factory=lambda env: HubClient.from_env(env, opener=through_app)))
    return code, out.getvalue(), err.getvalue()


async def say(orch, sid, *texts):
    for text in texts:
        await orch.memory.add_turn(sid, "user", text)


async def chat(orch, sid, count, text="orchard {}"):
    orch.checkpoints.create_session_record(sid)
    await orch.memory.new_session(sid)
    await say(orch, sid, *(text.format(i) for i in range(count)))
    return sid


def imported(orch, count):
    return import_turns(orch.checkpoints, source="claude", external_id=str(uuid4()), request_id=str(uuid4()),
                        turns=[{"role": "user", "content": f"orchard {i}",
                                "timestamp": f"2026-01-01T00:{i // 60:02d}:{i % 60:02d}+00:00"}
                               for i in range(count)])["session_id"]


async def undo(orch, sid):
    clock = orch.checkpoints.clock_snapshot(sid)
    ticket = await orch.memory.prepare_rollback_rewind(sid, clock.instance_id, clock)
    await orch.memory.commit_rollback_rewind(ticket)


def found(http, query="orchard"):
    """``({(chat, number, text)}, why it stopped early)`` over every page of a search."""
    seen, cursor = set(), None
    while True:
        reply = http.post("/sessions/search", headers=OWNER,
                          json={"query": query, "limit": 100, **({"cursor": cursor} if cursor else {})})
        assert reply.status_code == 200, reply.text
        page = reply.json()
        seen |= {(hit["session_id"], hit["turn"], hit["snippet"]) for hit in page["hits"]}
        cursor = page.get("next_cursor")
        if not cursor:
            return seen, page["stopped_by"]


def whole(http, sid):
    code, out, err = cli(http, "sessions", "transcript", sid, "--all")
    assert code == EXIT_OK, err
    return [(row["turn"], row["content"]) for row in json.loads(out)["turns"]]


def numbered(count, start=0):
    return [(i, f"orchard {i}") for i in range(start, count)]


async def model_reads(orch, sid, **args):
    server = ToolRPCServer()
    register_session_search(server, orch=orch, trust=lambda _sid: "clean")
    principal = bind_turn_principal(Principal(channel="web", admin=True))
    turn_tools.begin()
    try:
        reply = await server.handle({"tool": "session_search", "args": {"session_id": sid, "limit": 20, **args}})
    finally:
        turn_tools.end()
        reset_turn_principal(principal)
    assert reply["ok"], reply
    return reply["result"]


@pytest.mark.asyncio
async def test_messages_that_left_a_full_chat_are_still_found_read_and_exported(hub):
    orch, http = hub
    sid = await chat(orch, "long", 20)
    assert len(orch.memory.conversation.sessions[sid]) == WINDOW      # what a model is sent is unchanged
    for _ in range(2):
        hits, stopped = found(http)
        assert hits == {(sid, i, text) for i, text in numbered(20)} and stopped is None
        assert whole(http, sid) == numbered(20)
        restart(orch)
    read = await model_reads(orch, sid)
    assert [(row["turn"], row["role"]) for row in read["messages"]] == [(i, "user") for i in range(20)]
    assert read["total_messages"] == 20


@pytest.mark.asyncio
async def test_the_numbers_and_pages_of_a_full_chat_stay_put_while_it_grows(hub):
    orch, http = hub
    sid = await chat(orch, "long", 12)
    [(_, number, _)] = found(http, "orchard 9")[0]
    first = await model_reads(orch, sid, limit=5)
    await say(orch, sid, "orchard 12", "orchard 13")
    assert found(http, "orchard 9")[0] == {(sid, number, "orchard 9")}
    following = await model_reads(orch, sid, limit=5, cursor=first["next_cursor"])
    assert [row["turn"] for row in following["messages"]] == [5, 6, 7, 8, 9]


@pytest.mark.asyncio
async def test_a_transcript_says_what_it_leaves_out_and_pages_to_both_ends(hub):
    orch, http = hub
    orch.memory.conversation.max_turns = 150
    sid = await chat(orch, "long", 260)

    def page(query=""):
        reply = http.get(f"/sessions/{sid}/transcript{query}", headers=OWNER)
        assert reply.status_code == 200, reply.text
        return reply.json()

    newest = page()
    assert [row["turn"] for row in newest["turns"]] == list(range(160, 260))
    assert newest["earlier_turns"] == 160 and "next_turn" not in newest
    first = page("?from_turn=0")
    assert first["next_turn"] == 100 and "earlier_turns" not in first
    middle = page("?from_turn=100")
    assert (middle["turns"][0]["turn"], middle["earlier_turns"], middle["next_turn"]) == (100, 100, 200)
    code, _out, err = cli(http, "sessions", "transcript", sid)
    assert code == EXIT_OK and "160 earlier messages are not included" in err and "--all" in err
    assert whole(http, sid) == numbered(260)
    assert cli(http, "sessions", "transcript", sid, "--all", "--transfer")[0] == EXIT_USAGE
    assert http.get(f"/sessions/{sid}/transcript?from_turn=0&transfer=true", headers=OWNER).status_code == 422
    # A file for another profile holds at most a copy's worth: it is refused, not cut.
    assert http.get(f"/sessions/{sid}/transcript?transfer=true", headers=OWNER).status_code == 413


@pytest.mark.asyncio
@pytest.mark.parametrize("open_now", [True, False])
async def test_an_mcp_client_counts_and_reads_past_the_messages_a_chat_loads(hub, monkeypatch, open_now):
    from agents.core.mcp import inbox_tools

    orch, _http = hub
    monkeypatch.setattr(inbox_tools, "owner_conversation", lambda *_a: True)
    sid = await _undone(orch)
    if not open_now:
        restart(orch)
        orch.memory.conversation.sessions.pop(sid, None)
    read = await inbox_tools.build_orch_backend(lambda: orch).read_conversation(sid, 12)
    assert read["total_turns"] == 20
    assert [row["content"] for row in read["turns"]] == [text for _, text in numbered(20, 8)]


@pytest.mark.asyncio
async def test_a_guest_reads_no_page_of_a_transcript(hub):
    orch, http = hub
    await chat(orch, "long", 12)
    for query in ("", "?from_turn=0"):
        reply = http.get(f"/sessions/long/transcript{query}", headers={"X-User-Token": "guest-secret"})
        assert reply.status_code in (401, 403) and "orchard" not in reply.text


@pytest.mark.asyncio
async def test_undone_messages_never_come_back_once_the_chat_is_full(hub):
    orch, http = hub
    sid = await chat(orch, "undone", 4)
    await say(orch, sid, "orchard regretted")
    await undo(orch, sid)
    await say(orch, sid, *(f"orchard {i}" for i in range(4, 15)))
    await say(orch, sid, "orchard regretted too")
    await undo(orch, sid)
    restart(orch)
    await prepare_session(orch, sid)
    await say(orch, sid, "orchard 15")
    assert whole(http, sid) == numbered(16)
    assert found(http)[0] == {(sid, i, text) for i, text in numbered(16)}


def forget_earlier(orch):
    """The state of a hub from before these messages were kept: only the append log has them."""
    for path in persistence.memory_dir().glob("*.earlier.jsonl"):
        path.unlink()
    orch.checkpoints._conn.execute("DROP TABLE IF EXISTS session_earlier_settled")
    orch.checkpoints._conn.commit()
    orch.checkpoints._earlier_settled = False
    earlier_turns._written.clear()


@pytest.mark.asyncio
@pytest.mark.parametrize("first", ["search", "read", "write"])
async def test_a_chat_that_was_full_before_the_upgrade_gets_its_older_messages_back(hub, first):
    orch, http = hub
    sid = await chat(orch, "old", 20)
    opened = imported(orch, 4)
    await prepare_session(orch, opened)
    await say(orch, opened, *(f"orchard {i}" for i in range(4, 15)))
    forget_earlier(orch)
    restart(orch)
    if first == "write":
        for each, number in ((sid, 20), (opened, 15)):
            await prepare_session(orch, each)
            await say(orch, each, f"orchard {number}")
    counts = {sid: 21, opened: 16} if first == "write" else {sid: 20, opened: 15}
    if first == "search":
        assert found(http) == ({(each, i, text) for each, n in counts.items() for i, text in numbered(n)}, None)
    for each, count in counts.items():
        assert whole(http, each) == numbered(count)
    assert found(http)[1] is None


@pytest.mark.asyncio
async def test_an_old_chat_whose_log_mixes_undone_messages_is_reported_as_not_complete(hub, monkeypatch):
    from agents.core import settings_db

    orch, http = hub
    monkeypatch.setattr(settings_db, "get_value", lambda *_a, **_k: WINDOW)
    sid = await chat(orch, "old", 4)
    await say(orch, sid, "orchard regretted")
    await undo(orch, sid)
    await say(orch, sid, *(f"orchard {i}" for i in range(4, 15)))
    forget_earlier(orch)
    hits, stopped = found(http)
    assert {text for _, _, text in hits} == {f"orchard {i}" for i in range(9, 15)}
    assert stopped == "history_unavailable"


@pytest.mark.asyncio
async def test_a_settling_that_runs_out_of_time_says_so_and_goes_on_at_the_next_search(hub, monkeypatch):
    from agents.core.memory import history_search

    orch, http = hub
    for sid in ("a", "b"):
        await chat(orch, sid, 10)
    forget_earlier(orch)
    monkeypatch.setattr(history_search, "_SETTLE_SECONDS", -1)
    assert found(http)[1] == "indexing"
    monkeypatch.setattr(history_search, "_SETTLE_SECONDS", 2)
    hits, stopped = found(http)
    assert len(hits) == 20 and stopped is None


@pytest.mark.asyncio
async def test_a_deleted_chat_leaves_no_older_message_and_a_reused_id_inherits_none(hub):
    orch, http = hub
    sid = await chat(orch, "reused", 15, "orchard private {}")
    kept = persistence.memory_dir() / "reused.earlier.jsonl"
    assert "orchard private 0" in kept.read_text(encoding="utf-8")
    if os.name != "nt":
        assert kept.stat().st_mode & 0o077 == 0
    backups = persistence.memory_dir() / "backups"
    await session_archive.delete_session(sid, checkpoints=orch.checkpoints, memory=orch.memory, backup_root=backups)
    assert not kept.exists() and found(http)[0] == set()
    [backup] = backups.glob("*")
    assert "orchard private 0" in json.dumps(session_archive.read_backup(backup))
    # Even a leftover file is not read into the conversation that has the id now.
    kept.write_text(json.dumps({"earlier_of": "another", "complete": True}) + "\n"
                    + json.dumps({"role": "user", "content": "orchard private 0", "timestamp": "2026-01-01T00:00:00Z"})
                    + "\n", encoding="utf-8")
    await chat(orch, "reused", 9)
    assert whole(http, "reused") == numbered(9)
    assert data_purge._purge_memory_at_rest(persistence.memory_dir()) is not False
    assert not kept.exists()


@pytest.mark.asyncio
async def test_a_deleted_long_chat_comes_back_whole_from_its_backup(prune_hub):
    prune_hub.orch.memory.conversation.max_turns = WINDOW
    sid = await chat(prune_hub.orch, "long", 15)
    kept = (prune_hub.root / "long.earlier.jsonl").read_bytes()
    review = prune_hub.review(session_ids=[sid])
    done = prune_hub.prune(review["chats"]).json()
    assert done["ok"] and not (prune_hub.root / "long.earlier.jsonl").exists()
    back = prune_hub.post(f"/sessions/deleted/{done['set_id']}/restore")
    assert back.status_code == 200 and back.json()["ok"], back.text
    assert (prune_hub.root / "long.earlier.jsonl").read_bytes() == kept
    assert whole(prune_hub.http, sid) == numbered(15)


@pytest.mark.asyncio
async def test_an_old_full_chat_deleted_before_the_upgrade_comes_back_with_its_older_messages(prune_hub):
    prune_hub.orch.memory.conversation.max_turns = WINDOW
    sid = await chat(prune_hub.orch, "long", 15)
    forget_earlier(prune_hub.orch)
    done = prune_hub.prune(prune_hub.review(session_ids=[sid])["chats"]).json()
    assert found(prune_hub.http) == (set(), None)       # every chat that is there has been gathered
    back = prune_hub.post(f"/sessions/deleted/{done['set_id']}/restore")
    assert back.json()["ok"], back.text
    assert found(prune_hub.http) == ({(sid, i, text) for i, text in numbered(15)}, None)
    assert whole(prune_hub.http, sid) == numbered(15)


@pytest.mark.asyncio
async def test_a_backup_from_before_the_older_messages_were_kept_still_names_the_same_chat(hub):
    orch, _http = hub
    sid = await chat(orch, "short", 2)
    record = session_archive.collect(sid, checkpoints=orch.checkpoints, todos=None)
    before = {key: value for key, value in record.items() if key != "earlier"}
    assert "earlier" in record and session_archive.record_digest(record) == session_archive.record_digest(before)


@pytest.mark.asyncio
async def test_a_crash_or_a_failed_write_neither_loses_nor_repeats_a_message(hub, monkeypatch):
    orch, http = hub
    sid = await chat(orch, "crash", 9)
    saved = (persistence.memory_dir() / "crash.json").read_bytes()
    await say(orch, sid, "orchard 9")
    # The power went after the older message was kept and before the chat was saved.
    (persistence.memory_dir() / "crash.json").write_bytes(saved)
    earlier_turns._written.clear()
    restart(orch)
    assert whole(http, sid) == numbered(9)
    await prepare_session(orch, sid)
    await say(orch, sid, "orchard 9")
    assert whole(http, sid) == numbered(10)

    real = earlier_turns._append
    monkeypatch.setattr(earlier_turns, "_append", lambda *_a: (_ for _ in ()).throw(OSError("disk full")))
    await say(orch, sid, "orchard 10", "orchard 11")
    monkeypatch.setattr(earlier_turns, "_append", real)
    await say(orch, sid, "orchard 12")
    assert whole(http, sid) == numbered(13)


@pytest.mark.asyncio
async def test_a_message_that_cannot_be_encoded_does_not_stop_the_later_ones_from_being_kept(hub):
    orch, http = hub
    sid = await chat(orch, "torn", 3)
    await say(orch, sid, "orchard \ud83d")       # half of an emoji, as a model's stream can leave it
    await say(orch, sid, *(f"orchard {i}" for i in range(4, 20)))
    restart(orch)
    assert whole(http, sid) == [*numbered(3), (3, "orchard ?"), *numbered(20, 4)]


@pytest.mark.asyncio
async def test_saying_the_same_thing_twice_is_two_messages(hub, monkeypatch):
    orch, http = hub
    sid = imported(orch, 1)
    await prepare_session(orch, sid)
    await say(orch, sid, *(["orchard again"] * 14))
    assert [turn for turn, _ in whole(http, sid)] == list(range(15))


def twins(orch, pairs):
    """An import whose file gave whole seconds: each message is there twice in the same one."""
    return import_turns(orch.checkpoints, source="claude", external_id=str(uuid4()), request_id=str(uuid4()),
                        turns=[{"role": "user", "content": f"orchard {i // 2}", "timestamp": "2026-01-01T00:00:00+00:00"}
                               for i in range(pairs)])["session_id"]


@pytest.mark.asyncio
@pytest.mark.parametrize("count", [WINDOW + 2, WINDOW + 3, 2 * WINDOW + 1])
async def test_equal_messages_of_one_second_stay_two_wherever_the_window_parts_them(hub, count):
    orch, http = hub
    orch.memory.conversation.max_turns = WINDOW
    sid = twins(orch, count)
    told = [f"orchard {i // 2}" for i in range(count)]
    await prepare_session(orch, sid)
    for i in range(WINDOW + 3):                       # each of these takes one of the pairs over the edge
        await say(orch, sid, f"later {i}")
        told.append(f"later {i}")
        assert whole(http, sid) == list(enumerate(told)), i
        if i % 2:                                       # another process goes on with it
            earlier_turns._written.clear()
            restart(orch)
            await prepare_session(orch, sid)


@pytest.mark.asyncio
async def test_a_crash_between_the_two_files_still_repeats_neither_of_two_equal_messages(hub):
    orch, http = hub
    orch.memory.conversation.max_turns = WINDOW
    sid = twins(orch, WINDOW)
    told = [f"orchard {i // 2}" for i in range(WINDOW)]
    await prepare_session(orch, sid)
    await say(orch, sid, "later 0")
    file, told = persistence.memory_dir() / f"{sid}.json", [*told, "later 0"]
    for i in range(1, WINDOW + 1):
        saved = file.read_bytes()
        await say(orch, sid, f"later {i}")
        file.write_bytes(saved)                         # the power went before the chat was saved
        earlier_turns._written.clear()
        restart(orch)
        assert whole(http, sid) == list(enumerate(told)), i
        await prepare_session(orch, sid)
        await say(orch, sid, f"later {i}")
        told.append(f"later {i}")
        assert whole(http, sid) == list(enumerate(told)), i


@pytest.mark.asyncio
async def test_a_word_deep_inside_a_long_message_is_found(hub):
    orch, http = hub
    await chat(orch, "deep", 1, "orchard ledger " * 4000 + "quincunx")
    assert {(sid, turn) for sid, turn, _ in found(http, "quincunx")[0]} == {("deep", 0)}


# Every kind of conversation, by every way of taking it up again.

async def _long(orch):
    orch.memory.conversation.max_turns = 150
    return await chat(orch, "long", 130)


async def _heavy(orch):
    orch.memory.conversation.max_turns = 100
    return await chat(orch, "heavy", 20, "orchard {} " + "x" * 32_000)


async def _aged(orch):
    return await chat(orch, "aged", 20)


async def _archived(orch):
    sid = await chat(orch, "shelved", 20)
    orch.checkpoints.set_archived(sid, True)
    return sid


async def _continued(orch):
    parent = await chat(orch, "parent", 5)
    sid = (await create_continuation(orch, parent, str(uuid4())))["session_id"]
    await prepare_session(orch, sid)
    orch.memory.conversation.max_turns = 100
    await say(orch, sid, *(f"orchard {i} " + "x" * 32_000 for i in range(5, 25)))
    return sid


async def _outgrown_import(orch):
    sid = imported(orch, 100)
    orch.memory.conversation.max_turns = 150
    await prepare_session(orch, sid)
    await say(orch, sid, *(f"orchard {i}" for i in range(100, 120)))
    return sid


async def _undone(orch):
    sid = await chat(orch, "undone", 20)
    await say(orch, sid, "orchard regretted")
    await undo(orch, sid)
    return sid


async def _compact(orch):
    """What ``/compress --keep 2`` does: the chat goes on in a shorter copy of it."""
    source = await chat(orch, "original", 20, "orchard {} " + "with a long story about apples " * 20)
    turns = await orch.memory.get_history(source)
    prepared = await session_commands.prepare(orch, source, session_commands.SessionChange("compress", count=2))
    assert len(prepared.turns) < len(turns)
    orch.checkpoints.create_session_record("compacted")
    await orch.memory.new_session("compacted")
    await session_commands.fill(orch, source, "compacted", prepared)
    return source, "compacted"


async def _compacted(orch):
    return (await _compact(orch))[1]


async def _before_compaction(orch):
    return (await _compact(orch))[0]


KINDS = {"long": _long, "heavy": _heavy, "full": _aged, "archived": _archived, "continued": _continued,
         "import": _outgrown_import, "undone": _undone, "compacted": _compacted,
         "before-compaction": _before_compaction}


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", KINDS)
async def test_every_way_back_opens_every_kind_of_conversation(hub, kind):
    orch, http = hub
    sid = await KINDS[kind](orch)
    texts = [turn.content for turn in orch.memory.conversation.sessions[sid]]
    orch.checkpoints.rename_session(sid, f"Trees {kind}")

    def loaded():
        assert [turn.content for turn in orch.memory.conversation.sessions[sid]] == texts
        restart(orch)

    restart(orch)
    # The desktop and the phone: by id, by name, and the page they draw it from.
    for body in ({"session_id": sid}, {"title": f"Trees {kind}"}):
        reply = http.post("/sessions/resume", headers=OWNER, json=body)
        assert reply.status_code == 200, reply.text
        assert reply.json()["session"] == sid and reply.json()["turns"][-1]["content"] == texts[-1]
        loaded()
    assert http.get(f"/sessions/{sid}/view", headers=OWNER).status_code == 200
    restart(orch)
    # The terminal: --resume by id, start of an id and title, --continue and -c.
    for flags in (["--resume", sid], ["-r", f"trees {kind}"], ["--continue"], ["-c"]):
        if flags[0] in ("--continue", "-c") and kind in ("archived", "before-compaction"):
            continue        # the newest open conversation is another one
        code, out, err = cli(http, "chat", "-z", *flags, "hello")
        assert (code, out) == (EXIT_OK, "answer\n"), err
        assert orch.asked.pop()["session_id"] == sid
        loaded()
    # The editor's next turn, Telegram and the OpenAI API.
    await prepare_session(orch, sid)
    loaded()
    assert await orch.memory.resume_session(sid)
    # It takes the next message, and keeps it over a restart.
    await say(orch, sid, "orchard next")
    texts = [*texts, "orchard next"][-orch.memory.conversation.max_turns:]
    restart(orch)
    await prepare_session(orch, sid)
    loaded()
    # A continuation and a branch start from its newest messages; it loses none itself.
    reply = http.post("/sessions/continue", headers=OWNER,
                      json={"source_session_id": sid, "request_id": str(uuid4())})
    assert reply.status_code == 201, reply.text
    child = reply.json()["session_id"]
    await prepare_session(orch, child)
    carried = [turn.content for turn in orch.memory.conversation.sessions[child]]
    assert carried and carried == texts[-len(carried):]
    # What stays behind is counted over the whole chat, not over the messages it still loads.
    assert reply.json().get("earlier_turns", 0) == len(whole(http, sid)) - len(carried)
    page = http.get(f"/sessions/{sid}/transcript", headers=OWNER)
    assert page.status_code == 200 and page.json()["turns"][-1]["content"] == "orchard next"


@pytest.mark.asyncio
async def test_an_editor_loads_a_long_conversation_whole_and_forks_it(hub, tmp_path, monkeypatch):
    from agents.cli.acp_hub import HubBackend

    orch, http = hub
    sid = await chat(orch, acp.sessions.new_session_id(), 130)
    acp.sessions.register(sid, tmp_path)
    client = HubBackend.__new__(HubBackend)

    async def call(method, path, *_a, **_k):
        reply = await asyncio.to_thread(http.request, method, path, headers=OWNER)
        assert reply.status_code == 200, reply.text
        return reply.json()

    monkeypatch.setattr(client, "_call", call)
    assert [row["content"] for row in await client.transcript(sid)] == [text for _, text in numbered(130)]
    forked = await acp_routes._fork(orch, sid, tmp_path)
    assert forked.status_code == 200, forked.body
    for opened in (sid, json.loads(forked.body)["session_id"]):
        acp.sessions.pop(opened)


@pytest.mark.asyncio
async def test_a_compacted_conversation_keeps_its_original_searchable(hub):
    orch, http = hub
    source, _copy = await _compact(orch)
    # What goes on in a copy holds what the chat loads, and says what it leaves behind.
    undone = await session_commands.prepare(orch, source, session_commands.SessionChange("undo", 1))
    assert f"The 14 oldest messages of this long conversation are not in the new session; the original ({source})" in undone.lead
    # A branch leaves nothing behind (H195).
    copy = await session_commands.prepare(orch, source, session_commands.SessionChange("branch"))
    assert copy.branch_from["through_turn"] == 19 and len(copy.turns) == 20 and "oldest" not in copy.lead
    assert {(sid, i) for sid, i, _ in found(http)[0] if sid == source} == {(source, i) for i in range(20)}


@pytest.mark.asyncio
async def test_a_copy_made_first_thing_after_the_upgrade_says_what_it_leaves_behind(hub):
    orch, _http = hub
    sid = await chat(orch, "old", 20)
    forget_earlier(orch)
    restart(orch)
    await prepare_session(orch, sid)
    copy = await session_commands.prepare(orch, sid, session_commands.SessionChange("undo", 1))
    assert "The 14 oldest messages" in copy.lead
    forget_earlier(orch)
    branch = await session_commands.prepare(orch, sid, session_commands.SessionChange("branch"))
    assert branch.branch_from["through_turn"] == 19 and len(branch.turns) == 20


def test_the_guide_no_longer_says_a_long_chat_is_refused():
    text = (Path(__file__).parents[1] / "docs/hermes-preview.md").read_text(encoding="utf-8")
    section = re.split(r"\n#+ ", text.split("Find an older message", 1)[1])[0]
    assert "sessions transcript" in section and "--all" in section
