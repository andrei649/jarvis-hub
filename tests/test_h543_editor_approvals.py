"""H543: a file edit and a dangerous command are answered in the editor, and an editor can only narrow.

A real hub with a scripted model. The ACP agent runs in this process over real pipes, with the
backend ``nerva acp`` uses, and speaks to the hub over the network with the owner's credential. What is
checked is the file on the disk and the request in the hub's queue, not what a fake was told.
"""
from __future__ import annotations

import asyncio
import contextlib
import sys
from pathlib import Path

import pytest

from agents.cli.acp_hub import HubBackend
from agents.cli.client import HubClient
from agents.core.acp.jsonrpc import INVALID_PARAMS, METHOD_NOT_FOUND, RpcError
from agents.core.kernel import plan_mode
from tests.terminal_chat_rig import OWNER, TOKEN, served, tool
from tests.test_g11_acp import Editor, FakeBackend, _wire
from tests.test_h056_editor_lifecycle import _until

pytestmark = pytest.mark.timeout(180)

BEFORE = "\ufeffa = 1\r\nprice = 5\r\n".encode()
AFTER = "\ufeffa = 1\r\nprice = 9\r\n".encode()


@pytest.fixture(scope="module")
def hub(tmp_path_factory):
    home = tmp_path_factory.mktemp("h543")
    with pytest.MonkeyPatch.context() as patch:
        for name, value in {"TARGETS": "1", "LOCAL_HOST": "1", "LOCAL_ROOTS": str(home / "files")}.items():
            patch.setenv(f"JARVIS_TERMINAL_{name}", value)
        with served(home) as running:
            running.project = running.folder / "shop"
            running.project.mkdir()
            yield running


class Desk(Editor):
    """The editor at the other end, and the person at it."""

    def __init__(self, hub, answer="accept"):
        super().__init__(answer)
        self.hub, self.cwd, self.pick = hub, str(hub.project), None

    async def on_request(self, method, params):
        if self.pick is not None:
            self.answer = await self.pick(params)
        return await super().on_request(method, params)

    async def ask(self, method, **params):
        return await self.conn.request(method, params, timeout=60)

    async def new(self) -> str:
        self.opened = await self.ask("session/new", cwd=self.cwd, mcpServers=[])
        return self.opened["sessionId"]

    async def prompt(self, sid, text, *steps):
        if steps:
            self.hub.model.play(*steps)
        return await self.ask("session/prompt", sessionId=sid, prompt=[{"type": "text", "text": text}])

    async def held(self, sid, text, *steps):
        """A prompt that runs, once the model has come to the HOLD in *steps*."""
        self.hub.model.play(*steps)
        running = asyncio.ensure_future(self.prompt(sid, text))
        await _until(self.hub.model.held.is_set)
        return running

    @property
    def said(self) -> str:
        return "".join(u["content"]["text"] for u in self.kinds("agent_message_chunk"))

    @property
    def modes(self) -> list[str]:
        return [u["currentModeId"] for u in self.kinds("current_mode_update")]


@contextlib.asynccontextmanager
async def desk(hub, answer="accept", *, kind=Desk, **opts):
    editor = kind(hub, answer)
    client = HubClient(hub.url, admin_token=TOKEN)
    editor.server, close = await _wire(HubBackend(client), editor, **opts)
    try:
        await editor.ask("initialize", protocolVersion=1, clientCapabilities={})
        yield editor
    finally:
        await close()


def price(hub, name="price.txt"):
    file = hub.project / name
    file.write_bytes(BEFORE)
    return file


def passage(file):
    return tool("file_patch", path=str(file), old_text="price = 5", new_text="price = 9")


async def waiting(hub) -> list[dict]:
    return (await _get(hub, "/autonomy/approvals"))["pending"]


async def status(hub, task: int) -> str:
    return next(row["status"] for row in (await _get(hub, "/autonomy/tasks"))["tasks"] if row["id"] == task)


async def _get(hub, path):
    return await asyncio.to_thread(HubClient(hub.url, admin_token=TOKEN).get, path)


async def run(hub, task: int) -> None:
    """What was accepted runs now: this hub's own timers stand still."""
    await asyncio.to_thread(hub.client.portal.call, lambda: hub.orch.autonomy.tick(limit=5, task_id=task))


def asked_of(editor) -> int:
    return int(editor.permissions[-1]["toolCall"]["toolCallId"].removeprefix("approval-"))


# ── an edit, a no and no answer ──────────────────────────────────────────────


async def test_an_accepted_edit_leaves_exactly_the_bytes_of_the_diff(hub):
    file = price(hub)
    async with desk(hub) as editor:
        await editor.prompt(await editor.new(), "raise the price", passage(file), ["I asked."])
        [request] = editor.permissions
        diff = request["toolCall"]["content"][0]
        assert (diff["type"], diff["path"]) == ("diff", str(file))
        assert (diff["oldText"].encode(), diff["newText"].encode()) == (BEFORE, AFTER)
        assert file.read_bytes() == BEFORE                      # an answer approves; the hub's queue writes
        await run(hub, asked_of(editor))
        assert file.read_bytes() == AFTER
        assert await status(hub, asked_of(editor)) == "done"


class Late(Desk):
    """Says yes after the time to answer is over."""

    async def on_request(self, method, params):
        self.permissions.append(params)
        await _until(lambda: "Rejected" in str(self.updates))
        return {"outcome": {"outcome": "selected", "optionId": "accept"}}


@pytest.mark.parametrize("kind, answer, reason", [
    (Desk, "reject", "rejected in the editor"), (Desk, None, "no answer from the editor"),
    (Desk, "hang", "no answer from the editor"), (Late, "accept", "no answer from the editor"),
], ids=["reject", "cancelled", "timeout", "a yes that comes too late"])
async def test_without_a_yes_in_time_the_file_stays_and_the_request_is_over(hub, kind, answer, reason):
    file = price(hub)
    async with desk(hub, answer, kind=kind, permission_timeout=0.3 if answer != "reject" else 30) as editor:
        sid = await editor.new()
        assert (await editor.prompt(sid, "raise the price", passage(file), ["I asked."]))["stopReason"] == "end_turn"
        task = asked_of(editor)
        assert await waiting(hub) == [] and await status(hub, task) == "rejected"
        await run(hub, task)
        assert file.read_bytes() == BEFORE
        assert reason in str(editor.kinds("tool_call_update")[-1]).lower()
        if kind is Late:                                        # and the conversation is not confused by it
            await editor.prompt(sid, "hello?", ["Hello."])
            assert editor.said.endswith("Hello.") and await status(hub, task) == "rejected"


# ── modes ────────────────────────────────────────────────────────────────────


@pytest.mark.parametrize("by_option", [False, True], ids=["set_mode", "set_config_option"])
async def test_read_only_mode_refuses_the_next_change_and_default_asks_again(hub, by_option):
    async def choose(mode):
        if not by_option:
            return await editor.ask("session/set_mode", sessionId=sid, modeId=mode) == {}
        [option] = (await editor.ask("session/set_config_option", sessionId=sid, configId="mode", value=mode))["configOptions"]
        return (option["id"], option["category"], option["currentValue"]) == ("mode", "mode", mode)

    file = price(hub)
    before = await _get(hub, "/autonomy/mode")
    async with desk(hub, "reject") as editor:
        sid = await editor.new()
        modes = editor.opened["modes"]
        assert modes["currentModeId"] == "default" and [m["id"] for m in modes["availableModes"]] == ["default", "plan"]
        assert [[o["value"] for o in option["options"]] for option in editor.opened["configOptions"]] == [["default", "plan"]]
        assert await choose("plan")
        assert plan_mode.default_store().is_active(sid)          # the hub holds it, not the editor's process

        await editor.prompt(sid, "raise the price", tool("file_read", path=str(file)), passage(file), ["I cannot."])
        assert "price = 5" in hub.model.asked[1]                 # it still reads
        assert "plan_mode" in hub.model.asked[2]                 # the change was refused, and nobody was asked
        assert editor.permissions == [] and await waiting(hub) == [] and file.read_bytes() == BEFORE

        assert await choose("default")
        await editor.prompt(sid, "raise the price", passage(file), ["I asked."])
        assert len(editor.permissions) == 1 and file.read_bytes() == BEFORE
        assert not plan_mode.default_store().is_active(sid)
        assert editor.modes == []                                # the editor chose them itself
    assert await _get(hub, "/autonomy/mode") == before
    rows = [(row["actor"], row["action"]) for row in hub.orch.intent_log.list(60)
            if (row.get("metadata") or {}).get("session_id") == sid]
    assert ("editor", "plan_mode.enter") in rows and ("editor", "plan_mode.exit") in rows


async def test_a_mode_that_would_ask_less_does_not_exist(hub):
    file = price(hub)
    async with desk(hub, "reject") as editor:
        sid = await editor.new()
        for mode in ("accept_edits", "acceptEdits", "dont_ask", "bypassPermissions", "auto", "off", "PLAN", "", 1, None, ["plan"]):
            with pytest.raises(RpcError) as refused:
                await editor.ask("session/set_mode", sessionId=sid, modeId=mode)
            assert refused.value.code == INVALID_PARAMS and "default" in refused.value.message
        for option, value in (("mode", "dont_ask"), ("mode", True), ("model", "plan"), ("approvals", "off"), (None, "plan")):
            with pytest.raises(RpcError) as refused:
                await editor.ask("session/set_config_option", sessionId=sid, configId=option, value=value)
            assert refused.value.code == INVALID_PARAMS
        with pytest.raises(RpcError) as refused:
            await editor.ask("session/set_model", sessionId=sid, modelId="other")
        assert refused.value.code == METHOD_NOT_FOUND
        with pytest.raises(RpcError):
            await editor.ask("session/set_mode", sessionId="acp_" + "0" * 24, modeId="plan")
        await editor.prompt(sid, "raise the price", passage(file), ["I asked."])
        assert len(editor.permissions) == 1 and file.read_bytes() == BEFORE


async def test_read_only_mode_holds_from_the_next_step_of_an_answer_that_already_runs(hub):
    file = price(hub)
    async with desk(hub) as editor:
        sid = await editor.new()
        running = await editor.held(sid, "raise the price", tool("file_read", path=str(file)), hub.model.HOLD,
                                    passage(file), ["I cannot."])
        await editor.ask("session/set_mode", sessionId=sid, modeId="plan")
        hub.model.go.set()
        assert (await running)["stopReason"] == "end_turn"
        assert editor.permissions == [] and "plan_mode" in hub.model.asked[-1] and file.read_bytes() == BEFORE


async def test_a_request_that_waited_before_is_still_the_persons_to_answer(hub):
    """Read only is about what comes next; a yes to a change that is on the screen counts."""
    file = price(hub)
    async with desk(hub) as editor:
        sid = await editor.new()

        async def pick(params):
            await editor.ask("session/set_mode", sessionId=sid, modeId="plan")
            return "accept"

        editor.pick = pick
        await editor.prompt(sid, "raise the price", passage(file), ["I asked."])
        await run(hub, asked_of(editor))
        assert file.read_bytes() == AFTER
        await editor.prompt(sid, "and back", tool("file_write", path=str(file), content="x"), ["I cannot."])
        assert len(editor.permissions) == 1 and file.read_bytes() == AFTER


async def test_a_mode_changed_elsewhere_is_told_to_the_editor(hub):
    async with desk(hub, lease_interval=0.05) as editor:
        sid = await editor.new()
        await editor.prompt(sid, "/plan a smaller shop", ["1. Fewer shelves."])
        assert editor.modes == ["plan"]
        await editor.prompt(sid, "/plan off")
        assert editor.modes == ["plan", "default"]
        assert [u["configOptions"][0]["currentValue"] for u in editor.kinds("config_option_update")] == editor.modes
        await asyncio.to_thread(plan_mode.default_store().enter, sid, owner=True, by="the desktop app")
        await _until(lambda: editor.modes == ["plan", "default", "plan"])      # no message was needed


async def test_an_earlier_a_copied_and_a_reopened_conversation_stay_read_only(hub):
    from agents.core.acp import sessions

    file = price(hub)
    async with desk(hub) as editor:
        sid = await editor.new()
        await editor.prompt(sid, "hello", ["Hello."])
        await editor.ask("session/set_mode", sessionId=sid, modeId="plan")
        await editor.ask("session/close", sessionId=sid)
        for how in ("load", "resume"):
            back = await editor.ask(f"session/{how}", sessionId=sid, cwd=editor.cwd, mcpServers=[])
            assert back["modes"]["currentModeId"] == "plan"
            await editor.ask("session/close", sessionId=sid)
        copy = await editor.ask("session/fork", sessionId=sid, cwd=editor.cwd, mcpServers=[])
        assert copy["modes"]["currentModeId"] == "plan"
        await editor.prompt(copy["sessionId"], "raise the price", passage(file), ["I cannot."])
        assert editor.permissions == [] and file.read_bytes() == BEFORE

        # The hub lets go of a conversation (it restarted): the thread goes on in a new one of the hub.
        sessions.pop(copy["sessionId"])
        await editor.prompt(copy["sessionId"], "raise the price", passage(file), ["I cannot."])
        assert editor.server.sessions[copy["sessionId"]].hub != copy["sessionId"]
        assert "new Nerva conversation" in editor.said
        assert editor.permissions == [] and "plan_mode" in hub.model.asked[-1] and file.read_bytes() == BEFORE


async def test_a_conversation_continued_in_the_app_stays_read_only_too(hub, monkeypatch):
    """The same copy, by the door the desktop app uses."""
    from agents.core.session_continuation import (
        ContinuationRefused,
        ContinuationStore,
        create_continuation,
    )

    with hub.client.stream("POST", "/chat/stream", headers=OWNER, json={"message": "hello"}) as answer:
        answer.read()
    store = plan_mode.default_store()
    source = hub.orch.session_id
    store.enter(source, owner=True, by="owner")
    try:
        made = await asyncio.to_thread(hub.client.portal.call, create_continuation, hub.orch, source,
                                       "7d9f3a50-6f4e-4c43-9f0e-0d6f0a1b2c3d")
        assert store.is_active(made["session_id"])
        held = set(store.active_sessions())

        def refuse(*_a, **_k):
            raise ContinuationRefused("source_changed")

        monkeypatch.setattr(ContinuationStore, "create", refuse)
        with pytest.raises(ContinuationRefused):                # a copy that is refused leaves nothing behind
            await asyncio.to_thread(hub.client.portal.call, create_continuation, hub.orch, source,
                                    "8d9f3a50-6f4e-4c43-9f0e-0d6f0a1b2c3d")
        assert set(store.active_sessions()) == held
    finally:
        store.exit(source, owner=True, by="owner")


async def test_when_the_new_conversation_cannot_be_made_read_only_nothing_is_sent(hub, monkeypatch):
    from agents.core.acp import sessions

    async with desk(hub) as editor:
        sid = await editor.new()
        await editor.ask("session/set_mode", sessionId=sid, modeId="plan")
        sessions.pop(sid)
        held = set(sessions._SESSIONS)                            # what earlier files of this run left open
        monkeypatch.setattr(plan_mode.PlanModeStore, "enter", lambda *_a, **_k: (_ for _ in ()).throw(OSError("full")))
        hub.model.play(["never sent"])
        await editor.prompt(sid, "raise the price")
        assert hub.model.asked == [] and "read-only" in editor.said
        assert set(sessions._SESSIONS) == held                    # the one it had opened was let go


def test_the_mode_route_is_the_owners_and_the_editors_that_holds_the_conversation(hub, tmp_path):
    opened = hub.client.post("/api/acp/sessions", headers=OWNER, json={"cwd": str(hub.project)}).json()
    url = f"/api/acp/sessions/{opened['session_id']}/mode"
    mine = {**OWNER, "X-ACP-Holder": opened["holder"]}
    assert opened["mode"] == "default"

    def post(headers=mine, to=url, **body):
        return hub.client.post(to, headers=headers, json=body or {"mode": "plan"})

    store = plan_mode.default_store()
    assert post(headers={"X-ACP-Holder": opened["holder"]}).status_code in (401, 403)
    assert post(headers=OWNER).status_code == 409 and post(headers={**mine, "X-ACP-Holder": "x"}).status_code == 409
    assert post(to="/api/acp/sessions/acp_" + "0" * 24 + "/mode").status_code == 410
    assert post(to="/api/acp/sessions/web/mode").status_code == 400
    for body in ({"mode": "accept_edits"}, {"mode": "plan", "owner": True}, {"mode": None}):
        assert post(**body).status_code == 422
    assert not store.is_active(opened["session_id"])

    assert post().json()["mode"] == "plan"
    since = store.state(opened["session_id"])
    assert post().json()["mode"] == "plan" and store.state(opened["session_id"]) == since      # nothing new
    lease = hub.client.post(url.replace("/mode", "/lease"), headers=mine).json()
    assert lease["mode"] == "plan"

    # A state file that cannot be read holds every conversation; an editor's switch does not let them go.
    broken = plan_mode.PlanModeStore(tmp_path / "plan.json")
    broken.path.write_text("{", encoding="utf-8")
    kept = plan_mode.set_default_store(broken)
    try:
        for mode in ("plan", "default"):
            answer = post(mode=mode)
            assert answer.status_code == 409 and answer.json()["error"] == "plan_mode_unreadable"
        assert broken.path.read_text(encoding="utf-8") == "{"
    finally:
        plan_mode.set_default_store(kept)
    assert post(mode="default").json()["mode"] == "default" and not store.is_active(opened["session_id"])
    hub.client.delete(url.removesuffix("/mode"), headers=mine)


async def test_a_slow_look_at_the_mode_does_not_undo_a_newer_choice(tmp_path):
    class Slow(FakeBackend):
        asked = asyncio.Event()
        now = "default"

        async def renew(self, session_id):
            seen = self.now
            if self.asked.is_set():
                await asyncio.sleep(0.05)
            self.asked.set()
            return seen

        async def set_mode(self, session_id, mode):
            self.now = mode

    backend, editor = Slow(), Editor()
    server, close = await _wire(backend, editor)
    try:
        await editor.conn.request("initialize", {"protocolVersion": 1})
        sid = (await editor.conn.request("session/new", {"cwd": str(tmp_path)}))["sessionId"]
        looking = asyncio.ensure_future(server._sync_mode(server.sessions[sid]))
        await asyncio.sleep(0)
        await editor.conn.request("session/set_mode", {"sessionId": sid, "modeId": "plan"})
        await looking
        assert editor.kinds("current_mode_update") == [] and server.sessions[sid].mode == "plan"
    finally:
        await close()


async def test_quick_choices_reach_the_hub_in_their_order_and_before_the_next_message(tmp_path):
    """An editor's key walks through the modes; its last choice is the one that counts."""
    class Slow(FakeBackend):
        now, waits, ran = "default", [0, 0.05, 0, 0.05], []

        async def set_mode(self, session_id, mode):
            await asyncio.sleep(self.waits.pop(0))
            self.now = mode

        async def stream_turn(self, session_id, message, on_event, cancel, *, attachments=None):
            self.ran.append(self.now)
            return {"type": "end", "text": ""}

    backend, editor = Slow(), Editor()
    _server, close = await _wire(backend, editor)
    try:
        await editor.conn.request("initialize", {"protocolVersion": 1})
        sid = (await editor.conn.request("session/new", {"cwd": str(tmp_path)}))["sessionId"]
        await asyncio.gather(*[editor.conn.request("session/set_mode", {"sessionId": sid, "modeId": mode})
                               for mode in ("plan", "default", "plan")])
        assert backend.now == "plan"
        backend.now = "default"
        await asyncio.gather(
            editor.conn.request("session/set_mode", {"sessionId": sid, "modeId": "plan"}),
            editor.conn.request("session/prompt", {"sessionId": sid, "prompt": [{"type": "text", "text": "tidy up"}]}))
        assert backend.ran == ["plan"]
    finally:
        await close()


async def test_read_only_chosen_after_the_hub_let_go_holds_for_the_conversation_that_follows(hub):
    """The computer slept or the hub restarted: the thread has no conversation of the hub until its next message."""
    from agents.core.acp import sessions

    file = price(hub)
    async with desk(hub) as editor:
        sid = await editor.new()
        sessions.pop(sid)
        assert await editor.ask("session/set_mode", sessionId=sid, modeId="plan") == {}
        await editor.prompt(sid, "raise the price", passage(file), ["I cannot."])
        assert editor.server.sessions[sid].hub != sid and "new Nerva conversation" in editor.said
        assert editor.permissions == [] and "plan_mode" in hub.model.asked[-1] and file.read_bytes() == BEFORE


# ── a command, and the standing yes that an editor does not offer ────────────


async def test_a_command_runs_once_for_one_yes_and_the_editor_offers_no_standing_one(hub):
    """The desktop app offers to allow such a command for a session or always. A command cannot be
    taken back, so an editor has no key for that."""
    made = hub.project / "made.txt"
    command = f"""{Path(sys.executable).as_posix()} -c "open('made.txt', 'a').write('x')\""""
    step = tool("terminal_run", command=command, cwd=str(hub.project))
    async with desk(hub, "reject") as editor:
        sid = await editor.new()
        for answer, there in (("reject", ""), ("consent_always", ""), ("accept", "x"), ("reject", "x")):
            seen = []

            async def pick(params, answer=answer, seen=seen):
                seen.extend(await waiting(hub))
                return answer

            editor.pick = pick
            await editor.prompt(sid, "make it", step, ["I asked."])
            assert seen[-1]["consent_offer"]["choices"][:2] == ["session", "always"]       # the hub has one
            request = editor.permissions[-1]
            assert [o["optionId"] for o in request["options"]] == ["accept", "reject"]
            assert command in request["toolCall"]["title"] and "IRREVERSIBLE" in request["toolCall"]["title"]
            await run(hub, asked_of(editor))
            assert (made.read_text(encoding="utf-8") if made.exists() else "") == there
        assert len(editor.permissions) == 4                       # each one was asked about
