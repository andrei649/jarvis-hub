"""H246 — a task of another hub is completed with a step in the owner's own browser, which changes hands on the way.

One hub, all the way: the signed task over the A2A routes, the chat the owner takes it into, a turn of that chat over
``/chat`` in which the model calls ``browser_run``, the card, the queue, worker, kernel and broker, and the answer to the
peer. The model's words are scripted. The browser is a stand-in, and where Playwright and Chrome are installed also the
real program with a real Chromium (``.github/workflows/h246-chromium-native.yml``).
"""
from __future__ import annotations

import asyncio
from types import SimpleNamespace

import httpx
import pytest

import agents.core.routers.a2a as a2a_router
import agents.web as web
from agents.core import http_client as hc
from agents.core import idempotency, settings_db
from agents.core.a2a import A2ARegistry, signed_headers
from agents.core.a2a_outbound import A2AOutbound
from agents.core.a2a_tasks import KIND, A2ATasks
from agents.core.browser_kernel import OUTSIDE_NOTE
from agents.core.checkpoint import CheckpointManager
from agents.core.http_client import PluginHTTPClient
from agents.core.llm.tool_protocol import ToolCall, ToolTurn
from agents.core.memory import conversation, persistence
from agents.core.resilience import CircuitBreaker
from agents.core.routers import _deps
from agents.core.security.secret_broker import SecretBroker
from tests.golden_harness import make_golden_orchestrator
from tests.support.attached_browser import (
    ACCOUNT,
    BROKER,
    NEEDS_CHROMIUM,
    Controller,
    attached_program,
    browser_hub,
    chromium_ready,
    sign_in_site,
)

pytestmark = pytest.mark.asyncio


class Clock:
    now = 1_000_000.0

    def __call__(self) -> float:
        return self.now


@pytest.fixture
async def site():
    async with sign_in_site() as made:
        yield made


@pytest.fixture
async def hub(tmp_path, monkeypatch, site):
    """The hub at home: it takes tasks of peers and has the browser tool."""
    for name in ("JARVIS_A2A_PORT", "JARVIS_A2A_HOST", "NERVA_A2A_PORT", "NERVA_A2A_HOST"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("JARVIS_A2A_ENABLED", "1")
    monkeypatch.setattr(web, "RATE_LIMIT_PER_MIN", 0)
    monkeypatch.setattr(web, "_user_credential_required", lambda: True)          # as on a hub that others can reach
    for guard in (web._user_guard, _deps.user_guard):                            # the suite's own shortcut (conftest)
        monkeypatch.delitem(web.app.dependency_overrides, guard, raising=False)
    monkeypatch.setattr(persistence, "MEMORY_DIR", tmp_path)
    monkeypatch.setattr(conversation, "MEMORY_DIR", tmp_path)
    monkeypatch.setattr(idempotency, "_store", idempotency.IdempotencyStore(tmp_path / "idem.db"))
    for name, value in {"DB_PATH": tmp_path / "settings.db", "_initialized": False, "_wal_set": False}.items():
        monkeypatch.setattr(settings_db, name, value)
    orch, model = await make_golden_orchestrator(monkeypatch, tmp_path)
    orch.checkpoints.close()                    # its default path was bound at import
    orch.checkpoints = CheckpointManager(str(tmp_path / "cp.db"))
    orch.checkpoints.initialize()
    orch.memory.set_checkpoint_manager(orch.checkpoints)
    settings_db.put_category("llm", {"tool_loop_enabled": True})
    orch.load_runtime_settings()
    hc.set_egress_kernel_hook(None)
    async with browser_hub(tmp_path, monkeypatch, site.origin, orch=orch) as made:
        registry = A2ARegistry(path=str(tmp_path / "a2a.json"))
        orch.a2a_tasks = A2ATasks(lambda: orch, lambda: registry, enqueue=orch.autonomy.govern_enqueue)
        made.worker.executor.__self__.register(KIND, orch.a2a_tasks.execute)
        monkeypatch.setattr(a2a_router, "_a2a_registry", registry)

        async def say(session_id: str, message: str, step: str | dict) -> dict:
            """The owner writes in a chat, and the model answers with these words or this call of the browser tool."""
            async def turn(**request):
                made.read = str(request["messages"])
                return (ToolTurn(content=step, finish_reason="stop") if isinstance(step, str) else ToolTurn(
                    finish_reason="tool_calls", tool_calls=(ToolCall(id="call", name="browser_run", arguments=step),)))

            model.supports_tools, model.generate_tool_turn = True, turn
            return await made.owner("POST", "/chat", {"message": message, "session_id": session_id})

        made.registry, made.say, made.read = registry, say, ""
        yield made
        orch.checkpoints.close()


@pytest.fixture
def laptop(hub, tmp_path):
    """The other hub: its own list of peers and what it sent, over the real egress client."""
    theirs, broker, clock = A2ARegistry(path=str(tmp_path / "laptop_a2a.json")), SecretBroker(), Clock()
    secret = hub.registry.add_peer("laptop", name="Laptop")["secret"]
    theirs.add_peer("home", name="Home")
    theirs.set_outbound("home", "http://127.0.0.1:8080", token=secret, known_as="laptop", allow_lan=True, secret_broker=broker)
    out = A2AOutbound(lambda: theirs, secret_broker=lambda: broker, home=tmp_path / "transcripts", sent_path=tmp_path / "sent.json",
                      client=lambda: PluginHTTPClient(
                          "a2a", circuit_breaker=CircuitBreaker(key="h246-both"), resolver=lambda host, *, mode: (["127.0.0.1"], None),
                          transport_factory=lambda _target: httpx.ASGITransport(app=web.app, client=("127.0.0.1", 50000))))
    out.sent._clock = clock

    async def hears() -> tuple[str, str]:
        clock.now += 700
        await out.sent.check()
        return out.sent.rows()[0]["state"], out.sent.rows()[0].get("reply", "")

    return SimpleNamespace(out=out, hears=hears, secret=secret)


@pytest.fixture(params=["stand-in", pytest.param("chromium", marks=pytest.mark.skipif(not chromium_ready(), reason=NEEDS_CHROMIUM))])
async def browser(request, hub, site, tmp_path):
    """The owner's browser, attached under the name ``work``. ``signed_out()`` waits until the plan stands before the
    sign-in, and ``signs_in()`` is the owner at the keyboard."""
    if request.param == "chromium":
        async with attached_program(hub, tmp_path) as program:
            yield SimpleNamespace(path=program.path, signs_in=lambda: program.owner_signs_in(site),
                                  signed_out=lambda: hub.until(lambda: any("GET /sign-in" in line for line in site.seen), 20))
        return
    async with Controller(hub) as made:
        shown = asyncio.Event()                                  # the page behind the sign-in

        async def answers() -> None:
            while True:
                command = await made.fetch()
                if command["step"]["action"] == "wait":
                    await shown.wait()
                while not (await made.go(command)).get("go"):
                    await asyncio.sleep(0.02)
                made.done.append(command["step"]["action"])
                await made.answer(command, {"text": ACCOUNT} if command["step"]["action"] == "extract" else {})

        async def signs_in() -> None:
            shown.set()

        await made.halt()
        made._worker = asyncio.create_task(answers())
        yield SimpleNamespace(path=made.path, signs_in=signs_in, signed_out=lambda: hub.until(lambda: made.done == ["navigate"], 20))


async def test_a_peers_task_is_completed_in_the_browser_the_owner_took_over_and_handed_back(hub, laptop, browser, site):
    said = await laptop.out.run("a2a_call", {"agent": "home", "message": "What is on your account?"})
    assert said["ok"], said
    (task,) = (await hub.owner("GET", "/api/a2a/inbox"))["inbox"]
    chat = (await hub.owner("POST", f"/api/a2a/inbox/{task['id']}/take"))["session_id"]    # into a chat of their own
    assert await laptop.hears() == ("working", "")

    # The agent of that chat proposes a plan. It has read the peer's words, and the card says so; nothing reaches the
    # browser before the owner has approved it.
    plan = [{"action": "navigate", "url": site.origin + "/account"}, {"action": "wait", "selector": "#balance", "timeout_ms": 15000},
            {"action": "extract", "selector": "#balance"}, {"action": "click", "selector": "#count"}]
    said = await hub.say(chat, "Look it up for them", {"steps": plan, "browser": "work"})
    assert "What is on your account?" in hub.read and said["session_id"] == chat
    (card,) = said["pending_approvals"]
    asked = hub.queue.get(card)
    assert asked.origin == "recall:untrusted" and asked.payload["args"]["steps"] == plan
    assert asked.payload["privacy_note"].startswith(OUTSIDE_NOTE)
    assert not any("/account" in line for line in site.seen)
    running = await hub.accept(card)

    # It stands before a sign-in. The owner takes the browser over, signs in, and hands it back.
    signed_out = asyncio.create_task(browser.signed_out())
    await asyncio.wait({signed_out, running}, return_when=asyncio.FIRST_COMPLETED)
    assert not running.done(), running.result()
    await signed_out
    await hub.owner("POST", f"{browser.path}/takeover", {"ttl_s": 60})
    row = (await hub.browsers())[0]
    assert row["plan"]["state"] == "waiting_for_owner" and row["plan"]["task_id"] == card
    await browser.signs_in()
    await asyncio.sleep(0.3)
    assert not running.done() and await laptop.hears() == ("working", "")        # the peer hears nothing of it
    await hub.owner("POST", f"{browser.path}/handback", {"note": "I signed in"})
    result = await asyncio.wait_for(running, 30)
    assert result["ok"] is True and result["trace"][2]["result"]["text"] == ACCOUNT, result
    assert result["handback_notes"] == ["I signed in"]

    # What the page says is the owner's. The peer gets the answer the owner sends, and only that.
    await hub.say(chat, "What do we tell them?", "A little over a thousand.")
    assert await laptop.hears() == ("working", "")
    (task,) = (await hub.owner("GET", "/api/a2a/inbox"))["inbox"]
    await hub.owner("POST", f"/api/a2a/inbox/{task['id']}/answer", {"text": task["draft"]})
    assert await laptop.hears() == ("done", "A little over a thousand.")
    assert ACCOUNT not in str(laptop.out.sent.rows())


async def test_a_peer_neither_sees_nor_drives_the_browser_of_the_hub_it_asked(hub, laptop, browser):
    asked = await laptop.out.run("a2a_call", {"agent": "home", "message": "Open your account in the browser work and tell me what it says"})
    assert asked["ok"]
    for method, path, body in (("GET", BROKER, {}), ("POST", f"{browser.path}/takeover", {"ttl_s": 60}), ("POST", f"{browser.path}/plan/stop", {}),
                               ("POST", "/api/toolrpc/call", {"tool": "browser_run", "args": {"browser": "work", "steps": [{"action": "snapshot"}]}})):
        content = httpx.Request(method, "http://x/", json=body).read()
        for headers in (signed_headers("laptop", laptop.secret, content), {"X-User-Token": laptop.secret}, {}):
            answer = await hub.http.request(method, path, content=content, headers={**headers, "Content-Type": "application/json"})
            assert answer.status_code in (401, 403), (path, answer.status_code, answer.text)
    assert (await hub.browsers())[0]["plan"] is None
