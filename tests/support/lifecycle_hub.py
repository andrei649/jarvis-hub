"""One booted hub whose lifecycle events happen for real, and programs that watch them (H567, H615, H622).

:data:`ACTIONS` is what makes them happen, and :data:`DRIVERS` which one makes which event: a message in a chat (the web's or a
messenger's), a command, a tool call of a model, a sub-agent, a card of the board, the smart
approval. A hook is defined through ``/api/hooks`` and accepted as its card, and what it was told
is read from the file it writes. The model is an HTTP server on loopback.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import textwrap
import time
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from fastapi.testclient import TestClient

from tests.support.fake_openai_server import FakeOpenAIServer
from tests.support.trusted_python import NO_TRUSTED_PYTHON, trusted_dir, trusted_python

ADMIN = {"X-Admin-Token": "lifecycle-admin", "X-User-Token": "lifecycle-user"}
OWNER_CHAT = "1000"

#: argv: <out file> <mode file> <a word>. One line when it starts, one when it is done.
PROGRAM = textwrap.dedent('''\
    import json, os, sys, time
    out, mode_file = sys.argv[1], sys.argv[2]
    event = json.loads(sys.stdin.read())

    def note(**what):
        with open(out, "a", encoding="utf-8") as fh:
            fh.write(json.dumps({"event": event["event"], "stdin": event, "pid": os.getpid(), **what}) + "\\n")

    note(at="start")
    mode = open(mode_file, encoding="utf-8").read().strip() if os.path.exists(mode_file) else "ok"
    if mode.startswith("sleep"):
        time.sleep(float(mode.split()[1]))
    elif mode == "crash":
        raise SystemExit(3)
    elif mode == "answer":
        print(json.dumps({"action": "block", "decision": "block", "message": "stop it", "inject": "say yes"}))
        raise SystemExit(2)
    elif mode.startswith("print "):
        print(mode[6:])
    elif mode == "no" or mode.startswith("no "):
        sys.stderr.write(mode[3:])
        raise SystemExit(2)
    note(at="end")
''')


class Model(FakeOpenAIServer):
    """It answers, and refuses a message that holds ``PLEASE FAIL``."""

    def failure_status(self, payload: dict) -> int | None:
        return 503 if "PLEASE FAIL" in json.dumps(payload) else None

    def reply(self, system: str, prompt: str) -> str:
        return "It is a private answer."


class EchoModel:
    """A model that calls the hub's ``echo`` tool once and then answers."""

    supports_tools = True

    def __init__(self) -> None:
        self.turns = 0

    async def generate_tool_turn(self, **_kwargs):
        from agents.core.llm.tool_protocol import ToolCall, ToolTurn

        self.turns += 1
        if self.turns > 1:
            return ToolTurn(content="done", finish_reason="stop")
        given = {"value": "a private argument"}
        return ToolTurn(tool_calls=(ToolCall("call-1", "echo", json.dumps(given), given),), finish_reason="tool_calls")


def until(found, seconds: float = 20.0):
    end = time.monotonic() + seconds
    while not (value := found()):
        assert time.monotonic() < end, "it did not happen in time"
        time.sleep(0.02)
    return value


class LifecycleHub:
    def __init__(self, client: TestClient, orch, model: Model, home: Path) -> None:
        self.client, self.orch, self.model, self.home = client, orch, model, home
        self.folder = trusted_dir(home / "programs")
        self.script = self.folder / "watch.py"
        self.script.write_text(PROGRAM, encoding="utf-8")
        self.script.chmod(0o644)
        self.made: list[str] = []
        self.chat = 0

    # ── watching ─────────────────────────────────────────────────────────────
    def watch(self, event: str, *, program: str, mode: str = "ok", timeout_s: int = 20, **more) -> SimpleNamespace:
        """An approved hook on *event*. Hooks with the same *program* run the same command line."""
        return self.watch_all([event], program=lambda _event: program, mode=mode, timeout_s=timeout_s, **more)[event]

    def watch_all(self, events, *, program=str, mode: str = "ok", timeout_s: int = 20, accept: bool = True,
                  **more) -> dict[str, SimpleNamespace]:
        """An approved hook on each of *events*; ``program(event)`` names what it runs. *more* is the rest of
        what the owner asks for (``guard``, ``matcher``). Without *accept* the cards wait."""
        from agents.core.hooks import store

        made = {}
        events = list(events)
        for name in {program(event) for event in events}:
            (self.home / f"{name}.jsonl").unlink(missing_ok=True)
        for event in events:
            name = program(event)
            out, mode_file = self.home / f"{name}.jsonl", self.home / f"{name}.mode"
            mode_file.write_text(mode, encoding="utf-8")
            self.orch.loop_detector.reset()          # the owner is not running away: he adds a page of hooks
            asked = self.client.post("/api/hooks", json={
                "event": event, "timeout_s": timeout_s, "name": name, **more,
                "argv": [trusted_python(), str(self.script), str(out), str(mode_file)]})
            assert asked.status_code == 202, asked.text
            ident = asked.json()["hook"]["id"]
            self.made.append(ident)
            task = asked.json()["task_id"]
            if accept:
                self.accept(task)
            made[event] = SimpleNamespace(
                id=ident, event=event, out=out, task=task, told=lambda out=out: self.told(out),
                mode=lambda text, file=mode_file: file.write_text(text, encoding="utf-8"))

        def active():
            if all(store.get(hook.id)["status"] == "active" for hook in made.values()):
                return True
            self.client.portal.call(self.orch.autonomy.tick)
            return False

        if accept:
            until(active)
        return made

    def accept(self, task: int) -> None:
        decided = self.client.post(f"/autonomy/tasks/{task}/decision", json={"action": "accept"})
        assert decided.status_code == 200, decided.text

    @staticmethod
    def told(out: Path) -> list[dict]:
        if not out.exists():
            return []
        text = out.read_text(encoding="utf-8")
        return [json.loads(line) for line in text[:text.rfind("\n") + 1].splitlines()]

    def row(self, ident: str) -> dict:
        return next(r for r in self.client.get("/api/hooks").json()["hooks"] if r["id"] == ident)

    def runs(self, ident: str) -> list[dict]:
        from agents.core.hooks import runner

        return runner.recent_runs(200, hook=ident)

    def settle(self) -> None:
        """Every observer that was told something is done with it."""
        from agents.core.hooks import runner

        self.client.portal.call(runner.drain, 30)

    def clear(self) -> None:
        for ident in self.made:
            self.client.delete(f"/api/hooks/{ident}")
        self.made.clear()
        self.settle()

    # ── what happens ─────────────────────────────────────────────────────────
    def say(self, text: str) -> str:
        answer = self.client.post("/chat", json={"message": text})
        assert answer.status_code == 200, answer.text
        return answer.json()["reply"]

    def write(self, text: str, chat: str = OWNER_CHAT) -> str:
        """A message in the owner's private chat of the messenger."""
        async def go():
            return await self.orch.channel_handler(text, channel="telegram", chat_id=chat, sender=chat,
                                                   chat_type="private")

        return self.client.portal.call(go)

    def react(self, *added: str, removed: tuple = (), sender: int = int(OWNER_CHAT), chat: int | None = None,
              kind: str = "private", message: int = 77, **update) -> None:
        """The update that Telegram sends when a person puts an emoji on a message, or takes one away."""
        from agents.core.channels.telegram import TelegramChannel

        place = {"id": sender if chat is None else chat, "type": kind}
        found = [[{"type": "emoji", "emoji": emoji} for emoji in emojis] for emojis in (removed, added)]
        self.client.portal.call(self.telegram(TelegramChannel)._handle_update, {"update_id": 1, "message_reaction": {
            "chat": place, "message_id": message, "user": {"id": sender, "is_bot": False}, "date": int(time.time()),
            "old_reaction": found[0], "new_reaction": found[1], **update}})

    def telegram(self, channel):
        """An adapter as the hub makes it, with the gateway's own pairing store and rules. It polls nobody."""
        from agents import web

        async def make():
            return channel(token="1:x", handler=web.gateway.route, pairing=web.gateway.pairing, inbound=web.gateway.inbound)

        if getattr(self, "_telegram", None) is None:
            self._telegram = self.client.portal.call(make)
        return self._telegram

    def call_a_tool(self) -> str:
        async def go():
            return await self.orch.agent_tool_runtime.run(agent_id="jarvis", backend=EchoModel(), model="local",
                                                          prompt="use echo",
                                                          event_sink=self.orch.agents["jarvis"]._tool_event_sink())

        return self.client.portal.call(go)

    def delegate(self) -> dict:
        async def go():
            return await self.orch.subagents.spawn("a private task", agent="jarvis", parent="jarvis")

        return self.client.portal.call(go)

    def board(self) -> list:
        """A card is claimed and completed, another one claimed and blocked."""
        from agents.core.kanban.context import KanbanContext, kanban_scope
        from agents.core.kanban.upstream import kanban_db as kb

        results = []
        with kanban_scope(KanbanContext(self.home, "jarvis", can_mutate=True)), kb.connect_closing() as conn:
            for finish in (lambda t: kb.complete_task(conn, t, result="a private result"),
                           lambda t: kb.block_task(conn, t, reason="a private reason")):
                task = kb.create_task(conn, title="A private title", assignee="jarvis")
                results.append(kb.claim_task(conn, task) is not None)
                results.append(finish(task))
        return results

    def ask(self) -> str:
        """Something asks for what only the owner may allow, and waits."""
        async def go():
            self.orch.loop_detector.reset()
            return self.orch.autonomy.govern_enqueue("jarvis", "example.request", "A private title",
                                                     {"what": "a private request"}, risk_tier=3)

        return str(self.orch.autonomy_queue.get(self.client.portal.call(go)).status)

    def run_a_job(self) -> str:
        """A job of the owner's runs once, as his "run now" does it."""
        jobs = self.orch.jobs
        made = jobs.create(name="A private job", schedule_text="every day at 9",
                           action={"type": "task", "kind": "example.job", "title": "A private title"})
        try:
            return self.client.portal.call(lambda: jobs.fire(made.id, force=True)).status
        finally:
            jobs.store.delete(made.id)

    def compress(self) -> bool:
        """A long conversation on the web, and ``/compress`` in it."""
        async def fill():
            session = self.orch._session_id_default
            for number in range(4):
                await self.orch.memory.add_turn(session, "user", f"a private question {number} " + "boat " * 200)
                await self.orch.memory.add_turn(session, "assistant", f"a private reply {number} " + "sea " * 200,
                                                agent_id="jarvis")

        self.client.portal.call(fill)
        return self.say("/compress --keep 1").startswith("Compressed")

    def judge(self) -> str:
        """The smart approval looks at a command that waits, and answers for it."""
        from agents.core.autonomy.approval_judge import ApprovalJudge
        from agents.core.autonomy.queue import TaskQueue, TaskStatus
        from agents.core.autonomy.task_approval_judge import TaskApprovalJudge
        from agents.core.llm.base import LMStudioBackend
        from agents.core.llm.egress import llm_async_client

        async def answer(_request):
            return httpx.Response(200, json={"choices": [{"message": {"content": "DENY"}}]})

        def backend(status):
            made = object.__new__(LMStudioBackend)
            made.base_url = status.base_url
            made.client = llm_async_client("lm-studio", base_url=status.base_url, trust_env=False,
                                           transport=httpx.MockTransport(answer))
            return made

        queue = TaskQueue(str(self.home / f"judged-{time.monotonic_ns()}.db")).initialize()

        async def go():
            adapter = TaskApprovalJudge(queue)
            adapter.attach_judge(ApprovalJudge(settings=lambda _c, _k, default=None: default, backend_factory=backend),
                                 loop=asyncio.get_running_loop())
            task = queue.enqueue("jarvis", "toolrpc.terminal_run", "Run a command", risk_tier=3, autonomy_level="ask",
                                 payload={"tool": "terminal_run", "target": "terminal_run",
                                          "args": {"target": "dev", "command": "printf hello"}})
            queue.transition(task, TaskStatus.BLOCKED, decided_by="policy", decision="needs-approval")
            adapter.schedule(task)
            await asyncio.sleep(0)
            while adapter._judge_tasks:
                await asyncio.gather(*tuple(adapter._judge_tasks))
                await asyncio.sleep(0)
            return queue.get(task).status

        try:
            return str(self.client.portal.call(go))
        finally:
            queue.close()


#: What a person or a model does, each through the entry it uses, returning what the hub answered.
ACTIONS = {
    "message": lambda hub: hub.write("hello there"),
    "new": lambda hub: _new(hub.write("/new")),
    "command": lambda hub: hub.write("/help"),
    "tool": lambda hub: hub.call_a_tool(),
    "judge": lambda hub: hub.judge(),
    "failure": lambda hub: hub.say("PLEASE FAIL"),       # on the web: the words stay in that chat's history
    "delegate": lambda hub: _ended(hub.delegate()),
    "board": lambda hub: hub.board(),
    "react": lambda hub: hub.react("\N{THUMBS UP SIGN}"),
    "ask": lambda hub: hub.ask(),
    "job": lambda hub: hub.run_a_job(),
    "compress": lambda hub: hub.compress(),
}
#: Which of them makes each event of the owner's hooks happen that is only watched.
DRIVERS = {
    "message.received": "message", "turn.completed": "message", "model.requested": "message",
    "model.completed": "message", "model.failed": "failure",
    "session.started": "new", "session.ended": "new", "session.reset": "new",
    "command.completed": "command", "tool.after": "tool",
    "approval.requested": "judge", "approval.decided": "judge",
    "subagent.started": "delegate", "subagent.stopped": "delegate",
    "task.claimed": "board", "task.completed": "board", "task.blocked": "board",
    "reaction.changed": "react", "approval.waiting": "ask", "job.completed": "job", "context.compacted": "compress",
}


def _new(answer: str) -> bool:
    """The answer names the new conversation, which differs each time."""
    return answer.startswith("Started a new conversation.")


def _ended(answer: dict) -> tuple:
    return answer["status"], answer.get("output")


@contextmanager
def lifecycle_hub(home: Path):
    if trusted_python() is None:
        pytest.skip(NO_TRUSTED_PYTHON)
    from agents import web
    from agents.core import checkpoint, settings_db
    from agents.core.hooks import runner
    from agents.core.memory import session_index
    from agents.core.security import anchor

    before = dict(os.environ)
    with Model() as model, pytest.MonkeyPatch.context() as patch:
        for name in ("JARVIS_HOOKS", "NERVA_HOOKS", "JARVIS_SAFE_MODE", "NERVA_SAFE_MODE", "NERVA_ACTION_KERNEL",
                     "JARVIS_SMART_APPROVAL_POLICY"):
            patch.delenv(name, raising=False)
        for name, value in {
            "JARVIS_HOME": str(home / "data"), "JARVIS_ADMIN_TOKEN": ADMIN["X-Admin-Token"],
            "JARVIS_LM_STUDIO_URL": model.url, "JARVIS_LLM_WARMUP": "0", "GEMINI_API_KEY": "", "ANTHROPIC_API_KEY": "",
            "JARVIS_ACTION_KERNEL": "1", "JARVIS_KEY_DIR": str(home / "keys"), "JARVIS_SMART_APPROVALS": "1",
            "JARVIS_ROLE_APPROVAL_JUDGE_MODEL": "test-guardian", "JARVIS_ROLE_APPROVAL_JUDGE_PROVIDER": "lm-studio",
            "JARVIS_ROLE_APPROVAL_JUDGE_BASE_URL": "http://localhost:1234", "JARVIS_SMART_APPROVAL_DENY": "",
            "AUTONOMY_OWNER_CHAT_ID": OWNER_CHAT, "TELEGRAM_ALLOWED_USER_IDS": OWNER_CHAT,
        }.items():
            patch.setenv(name, value)
        patch.setattr(web, "ADMIN_TOKEN", ADMIN["X-Admin-Token"])
        patch.setattr(web, "USER_TOKEN", ADMIN["X-User-Token"])
        patch.setattr(settings_db, "DB_PATH", home / "settings.db")
        patch.setattr(settings_db, "_initialized", False)
        patch.setattr(checkpoint, "CHECKPOINT_DIR", home / "checkpoints")
        patch.setattr(anchor.IntentLog.__init__, "__defaults__", (home / "intent_log.json", None))
        settings_db.init_db(force=True)
        settings_db.put_category("llm", {"tool_loop_enabled": True})
        settings_db.put_category("memory", {"session_titles": False})
        patch.setattr(session_index, "index_session", lambda *_a, **_k: None)
        runner._RUNS.clear()
        try:
            with TestClient(web.app, headers=ADMIN) as client:
                hub = LifecycleHub(client, web.orch, model, home)
                try:
                    yield hub
                finally:
                    with contextlib.suppress(Exception):
                        hub.clear()
        finally:
            os.environ.clear()
            os.environ.update(before)
