"""H436 - one owner rule for searching native and imported conversations, page by page,
through the hub's route, the terminal and the model's tool."""

import asyncio
import io
import json
import time
from contextlib import contextmanager
from urllib.error import HTTPError
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from agents.cli.client import HubClient
from agents.cli.nerva import EXIT_AUTH, EXIT_FAILED, EXIT_NO_HUB, EXIT_OK, EXIT_USAGE, Context, main
from agents.core.checkpoint import CheckpointManager
from agents.core.commands import Principal
from agents.core.llm.base import OllamaBackend
from agents.core.llm.physical_local import physical_local_scope
from agents.core.memory import conversation, persistence, second_brain, turn_tools
from agents.core.memory.manager import MemoryManager
from agents.core.memory.session_search import register_session_search
from agents.core.orchestrator import Orchestrator, bind_turn_principal, reset_turn_principal
from agents.core.routers import sessions
from agents.core.session_import import import_turns
from agents.core.tool_rpc import ToolRPCServer

OWNER = {"X-Admin-Token": "owner-secret"}
GUEST = {"X-User-Token": "guest-secret"}


@pytest.fixture
def hub(tmp_path, monkeypatch):
    monkeypatch.setattr(persistence, "MEMORY_DIR", tmp_path)
    monkeypatch.setattr(conversation, "MEMORY_DIR", tmp_path)
    cp = CheckpointManager(str(tmp_path / "cp.db"))
    cp.initialize()
    orch = Orchestrator.__new__(Orchestrator)
    orch.checkpoints, orch.memory = cp, MemoryManager()
    orch.memory.set_checkpoint_manager(cp)
    orch._session_id_default = "existing-default"
    monkeypatch.setattr(sessions, "get_orch", lambda: orch)
    monkeypatch.setenv("JARVIS_ADMIN_TOKEN", "owner-secret")
    monkeypatch.setenv("JARVIS_USER_TOKEN", "guest-secret")
    app = FastAPI()
    app.include_router(sessions.router)
    http = TestClient(app, client=("192.0.2.10", 4000))
    yield orch, http
    http.close()
    cp.close()


async def native(orch, sid, *texts):
    orch.checkpoints.create_session_record(sid)
    await orch.memory.new_session(sid)
    for text in texts:
        await orch.memory.add_turn(sid, "user", text)
    return sid


def imported(orch, *texts, source="claude"):
    return import_turns(orch.checkpoints, source=source, external_id=str(uuid4()), request_id=str(uuid4()),
                        turns=[{"role": "user", "content": text, "timestamp": f"2026-01-01T00:00:{i:02d}+00:00"}
                               for i, text in enumerate(texts)])["session_id"]


async def library(orch):
    """A live chat, an archived chat, one unopened import and one the owner has continued."""
    await native(orch, "live", *(f"orchard live {i}" for i in range(9)))
    await native(orch, "shelved", *(f"orchard shelved {i}" for i in range(4)))
    orch.checkpoints.set_archived("shelved", True)
    unopened = imported(orch, *(f"orchard unopened {i}" for i in range(7)))
    opened = imported(orch, *(f"orchard opened {i}" for i in range(3)), source="hermes")
    from agents.core.session_continuation import prepare_session

    await prepare_session(orch, opened)
    await orch.memory.add_turn(opened, "user", "orchard opened 3")
    assert not (persistence.memory_dir() / f"{unopened}.json").exists()
    assert (persistence.memory_dir() / f"{opened}.json").exists()
    return ({("live", f"orchard live {i}") for i in range(9)}
            | {("shelved", f"orchard shelved {i}") for i in range(4)}
            | {(unopened, f"orchard unopened {i}") for i in range(7)}
            | {(opened, f"orchard opened {i}") for i in range(4)})


def terminal(http, *args, guest=False, opener=None):
    def through_app(request, **_):
        reply = http.request(request.method, request.full_url, headers=dict(request.header_items()),
                             content=request.data)
        if reply.status_code >= 400:
            raise HTTPError(request.full_url, reply.status_code, "refused", {}, io.BytesIO(reply.content))
        return io.BytesIO(reply.content)

    out, err = io.StringIO(), io.StringIO()
    environ = {"NERVA_HUB_URL": "http://127.0.0.1:8765", "JARVIS_USER_TOKEN": "guest-secret",
               "JARVIS_ADMIN_TOKEN": "" if guest else "owner-secret"}
    code = main(["sessions", "search", *args], context=Context(
        environ=environ, out=out, err=err, inp=io.StringIO(),
        client_factory=lambda env: HubClient.from_env(env, opener=opener or through_app)))
    return code, out.getvalue(), err.getvalue()


@contextmanager
def desktop_owner():
    backend = object.__new__(OllamaBackend)
    backend.base_url = "http://127.0.0.1:11434"
    principal = bind_turn_principal(Principal(channel="web", admin=True))
    bound = second_brain.bind_tool_backend("frigga", backend)
    turn_tools.begin()
    try:
        with physical_local_scope():
            yield
    finally:
        turn_tools.end()
        second_brain.reset_tool_backend(bound)
        reset_turn_principal(principal)


def follow(fetch):
    """Every hit over all pages; no hit may repeat and every page is bounded."""
    seen, cursor, pages = [], None, 0
    while True:
        page = fetch(cursor)
        assert len(page["hits"]) <= 4
        seen.extend((hit["session_id"], hit["snippet"]) for hit in page["hits"])
        pages += 1
        cursor = page.get("next_cursor")
        if not cursor:
            assert page["truncated"] is False and page["stopped_by"] is None
            break
    assert len(seen) == len(set(seen)) and pages >= 6
    return set(seen)


@pytest.mark.asyncio
async def test_route_terminal_and_model_page_the_same_native_and_imported_messages(hub):
    orch, http = hub
    expected = await library(orch)

    def route(cursor):
        reply = http.post("/sessions/search", headers=OWNER,
                          json={"query": "orchard", "limit": 4, **({"cursor": cursor} if cursor else {})})
        assert reply.status_code == 200, reply.text
        return reply.json()

    def shell(cursor):
        code, out, err = terminal(http, "orchard", "--limit", "4", "--json",
                                  *(("--cursor", cursor) if cursor else ()))
        assert code == EXIT_OK, err
        return json.loads(out)

    assert follow(route) == expected
    assert follow(shell) == expected

    server, seen, cursor = ToolRPCServer(), set(), None
    register_session_search(server, orch=orch, trust=lambda _: "clean")
    with desktop_owner():
        while True:
            page = (await server.handle({"tool": "session_search", "args": {
                "query": "orchard", "limit": 4, **({"cursor": cursor} if cursor else {})}}))["result"]
            assert page["ok"] and page["private"]
            seen |= {(hit["session_id"], hit["snippet"]) for hit in page["hits"]}
            cursor = page.get("next_cursor")
            if not cursor:
                break
    assert seen == expected


@pytest.mark.asyncio
async def test_a_guest_is_refused_on_every_page_from_the_route_and_the_terminal(hub):
    orch, http = hub
    await library(orch)
    body = {"query": "orchard", "limit": 4}
    cursor = http.post("/sessions/search", headers=OWNER, json=body).json()["next_cursor"]
    for headers in (GUEST, {}):
        for extra in ({}, {"cursor": cursor}):
            reply = http.post("/sessions/search", headers=headers, json={**body, **extra})
            assert reply.status_code in (401, 403) and "orchard" not in reply.text
    for extra in ((), ("--cursor", cursor)):
        code, out, err = terminal(http, "orchard", "--limit", "4", *extra, guest=True)
        assert code == EXIT_AUTH and not out and "orchard" not in err


@pytest.mark.asyncio
async def test_the_owner_pages_through_a_chat_kept_longer_than_a_hundred_messages(hub):
    orch, http = hub
    orch.memory.conversation.max_turns = 300
    await native(orch, "long", *(f"orchard long {i}" for i in range(130)))
    code, out, err = terminal(http, "orchard", "--all", "--json")
    document = json.loads(out)
    assert code == EXIT_OK and document["truncated"] is False
    assert sorted(hit["turn"] for hit in document["hits"]) == list(range(130))


@pytest.mark.asyncio
@pytest.mark.parametrize("source", ["claude", "hermes"])
async def test_an_import_goes_on_past_a_hundred_messages_when_the_owner_keeps_more(hub, source):
    from agents.core.session_continuation import prepare_session

    orch, _http = hub
    orch.memory.conversation.max_turns = 300
    turns = [{"role": "user", "content": f"old {i}", "timestamp": f"2026-01-01T00:{i // 60:02d}:{i % 60:02d}+00:00"}
             for i in range(90)]
    sid = import_turns(orch.checkpoints, source=source, external_id=str(uuid4()), request_id=str(uuid4()),
                       turns=turns)["session_id"]
    await prepare_session(orch, sid)
    for i in range(40):
        await orch.memory.add_turn(sid, "user", f"new {i}")
    orch.memory = MemoryManager()                                       # the hub starts again
    orch.memory.conversation.max_turns = 300
    orch.memory.set_checkpoint_manager(orch.checkpoints)
    await prepare_session(orch, sid)
    await orch.memory.add_turn(sid, "user", "after the restart")
    said = [turn["content"] for turn in await orch.memory.get_history(sid)]
    assert len(said) == 131 and said[0] == "old 0" and said[-1] == "after the restart"


@pytest.mark.asyncio
async def test_a_conversation_that_is_answering_does_not_hold_up_the_search(hub):
    orch, http = hub
    await native(orch, "quiet", "orchard quiet")
    await native(orch, "busy", "orchard busy 0", "orchard busy 1")
    from agents.core.memory.history_search import search_page

    holding, release = asyncio.Event(), asyncio.Event()

    async def answer():
        async with orch.turn_lease("busy") as held:
            assert held
            holding.set()
            await release.wait()

    turn = asyncio.create_task(answer())
    await holding.wait()
    started = time.monotonic()
    try:
        page = await asyncio.wait_for(search_page(orch, "orchard", limit=5), 10)
    finally:
        release.set()
        await turn
    assert time.monotonic() - started < 5
    assert [hit["session_id"] for hit in page["hits"]] == ["quiet"]
    assert page["stopped_by"] == "history_unavailable"      # says the busy chat is missing
    page = await search_page(orch, "orchard", limit=5)
    assert len(page["hits"]) == 3 and page["truncated"] is False


@pytest.mark.asyncio
async def test_the_terminal_collects_all_pages_and_prints_where_to_continue(hub):
    orch, http = hub
    expected = await library(orch)
    code, out, err = terminal(http, "orchard", "--limit", "4", "--all", "--json")
    document = json.loads(out)
    assert code == EXIT_OK and document["truncated"] is False
    assert {(hit["session_id"], hit["snippet"]) for hit in document["hits"]} == expected
    code, out, err = terminal(http, "orchard", "--limit", "4")
    assert code == EXIT_OK and len(out.splitlines()) == 4 and "--cursor " in err
    code, out, err = terminal(http, "nowhere-to-be-found")
    assert code == EXIT_OK and "No matching messages" in out


@pytest.mark.asyncio
async def test_the_terminal_refuses_bad_input_and_says_when_the_order_changed(hub):
    orch, http = hub
    await native(orch, "live", *(f"orchard {i}" for i in range(6)))
    for args in (("",), ("orchard", "--limit", "0"), ("orchard", "--limit", "21"), ("orchard", "--cursor", "x")):
        code, out, _ = terminal(http, *args)
        assert code == EXIT_USAGE and not out
    cursor = json.loads(terminal(http, "orchard", "--limit", "2", "--json")[1])["next_cursor"]
    await orch.memory.add_turn("live", "user", "orchard " * 5)
    code, out, err = terminal(http, "orchard", "--limit", "2", "--cursor", cursor)
    assert code == EXIT_FAILED and not out and "without --cursor" in err


@pytest.mark.parametrize("body", [
    b"[]", b'{"hits":[{"session_id":"../x","turn":0,"role":"user","snippet":"x"}],"truncated":false,"stopped_by":null}',
    b'{"hits":[],"truncated":true,"stopped_by":"limit","next_cursor":"junk"}',
])
def test_the_terminal_refuses_a_malformed_page(body):
    code, out, _ = terminal(None, "orchard", opener=lambda request, **_: io.BytesIO(body))
    assert code == EXIT_FAILED and not out


def test_the_terminal_stops_on_a_repeating_cursor_and_reports_a_missing_hub():
    loop = json.dumps({"hits": [], "truncated": True, "stopped_by": "page_budget",
                       "next_cursor": "4." + "a" * 64}).encode()
    code, out, _ = terminal(None, "orchard", "--all", opener=lambda request, **_: io.BytesIO(loop))
    assert code == EXIT_FAILED and not out

    def gone(request, **_):
        raise OSError("connection refused")

    assert terminal(None, "orchard", opener=gone)[0] == EXIT_NO_HUB
