"""H182 — the machine is kept awake while an answer is written, and let go once it is stopped.

A question goes through the hub itself: ``POST /chat/stream``, the real orchestrator with its real
permission, kernel and audit row, and ``POST /chat/interrupt``. Only the model is a stand-in; it says a
word and then thinks until it is stopped. With each OS's mechanism faked this runs everywhere.

The last test asks the machine's own power service what it sees, so it needs a machine that has one.
``.github/workflows/h182-power-native.yml`` runs it on macOS, Linux and Windows.
"""
from __future__ import annotations

import asyncio
import json
import os
import re
import subprocess
import sys
import threading
from pathlib import Path

import httpx
import pytest

from agents import web
from agents.core import power
from tests.golden_harness import make_golden_orchestrator

TURN = "d" * 32
WORD = "Certainly. "


class Thinking:
    """The model: one word, then nothing until the turn is stopped."""

    def __init__(self, fake):
        self.spoke = asyncio.Event()
        self.stopped = asyncio.Event()
        fake.generate_stream = self.generate_stream

    async def generate_stream(self, model, prompt, system="", max_tokens=0, temperature=0.7, on_token=None, **_kw):
        said = on_token(WORD)
        if asyncio.iscoroutine(said):
            await said
        self.spoke.set()
        try:
            await asyncio.sleep(3600)
        finally:
            self.stopped.set()


async def ask_and_stop(monkeypatch, tmp_path, during):
    """Ask, call *during* while the answer is being written, stop it, and wait for the end."""
    monkeypatch.setenv("JARVIS_KEEP_AWAKE", "1")
    monkeypatch.setenv("JARVIS_ACTION_KERNEL", "1")
    orch, fake = await make_golden_orchestrator(monkeypatch, tmp_path)
    monkeypatch.setattr(web, "orch", orch)
    model = Thinking(fake)
    transport = httpx.ASGITransport(app=web.app, client=("127.0.0.1", 1))
    async with httpx.AsyncClient(transport=transport, base_url="http://localhost") as client:
        turn = asyncio.create_task(client.post(
            "/chat/stream", json={"message": "How are you today?"},
            headers={"X-Nerva-Turn-Id": TURN}))
        try:
            spoke = asyncio.create_task(model.spoke.wait())
            await asyncio.wait({spoke, turn}, timeout=30, return_when=asyncio.FIRST_COMPLETED)
            assert model.spoke.is_set(), turn.result().text if turn.done() else "no answer began"
            seen = await asyncio.to_thread(during)
            stopped = await client.post("/chat/interrupt", json={"turn_id": TURN})
            assert stopped.status_code == 200 and stopped.json()["interrupted"] == 1
            answer = await asyncio.wait_for(turn, 30)
        finally:
            turn.cancel()
    assert model.stopped.is_set()
    events = [json.loads(line[6:]) for line in answer.text.splitlines() if line.startswith("data: ")]
    assert any(note["code"] == "turn_interrupted" for e in events for note in e.get("notices", []))
    return seen


class Spawned:
    """What Popen gives back, for the helper program that holds the assertion."""

    def __init__(self, argv, **_kw):
        self.argv, self.pid, self.code = argv, 4242, None

    def poll(self):
        return self.code

    def terminate(self):
        self.code = -15

    kill = terminate

    def wait(self, timeout=None):
        return self.code


@pytest.mark.parametrize("platform, backend", [("darwin", "caffeinate"), ("linux", "systemd-inhibit"),
                                               ("win32", "windows")])
async def test_an_answer_holds_the_machine_awake_and_stopping_it_lets_go(monkeypatch, tmp_path, platform, backend):
    helpers, states = [], []

    def spawn(argv, **kw):
        helpers.append(Spawned(argv, **kw))
        return helpers[-1]

    def let_go(_pid, _signal):
        helpers[-1].terminate()

    def set_state(flags):
        states.append((flags, threading.get_ident()))
        return 1

    keeper = power.KeepAwake(spawn=spawn, platform=platform, which=lambda name: f"/usr/bin/{name}",
                             set_state=set_state, killpg=let_go)
    monkeypatch.setattr(power, "KEEP_AWAKE", keeper)
    during = await ask_and_stop(monkeypatch, tmp_path, keeper.status)
    assert during == {"enabled": True, "active": True, "holders": 1, "backend": backend,
                      "refused": None, "error": None}
    after = keeper.status()
    assert after["active"] is False and after["holders"] == 0 and after["error"] is None
    if platform == "win32":
        assert [flags for flags, _ in states] == [power._ES_CONTINUOUS | power._ES_SYSTEM_REQUIRED,
                                                  power._ES_CONTINUOUS]
        assert len({thread for _, thread in states}) == 1, "Windows keeps the state per thread"
    else:
        assert [helper.argv[0] for helper in helpers] == [backend] and helpers[0].code is not None


def test_windows_a_hold_that_lands_after_its_turn_gave_up_is_cleared(monkeypatch):
    """The call hangs past the wait: the turn goes on without the hold, and nothing keeps it later."""
    monkeypatch.setattr(power, "_WINDOWS_TIMEOUT", 0.05)
    states, answer, cleared = [], threading.Event(), threading.Event()

    def set_state(flags):
        if not states:
            states.append(flags)
            answer.wait(10)
            return 1
        states.append(flags)
        cleared.set()
        return 1

    keeper = power.KeepAwake(enabled=lambda: True, platform="win32", set_state=set_state)
    assert keeper.acquire(lambda: None) is True                    # the turn itself goes on
    assert keeper.status()["active"] is False and "TimeoutError" in keeper.status()["error"]
    answer.set()
    assert cleared.wait(10), "the late hold stayed"
    assert states == [power._ES_CONTINUOUS | power._ES_SYSTEM_REQUIRED, power._ES_CONTINUOUS]
    keeper.release()
    monkeypatch.setattr(power, "_WINDOWS_TIMEOUT", 5.0)
    assert keeper.acquire(lambda: None) is True and keeper.status()["active"] is True
    keeper.release()
    assert keeper.status()["active"] is False and states[2:] == states[:2]


# ── the machine itself ───────────────────────────────────────────────────────────────────────

NATIVE = "NERVA_POWER_NATIVE"


def _run(*argv):
    done = subprocess.run(argv, capture_output=True, text=True, timeout=60, check=False)
    assert done.returncode == 0, f"{argv}: {done.stdout}{done.stderr}"
    return done.stdout


def what_the_system_holds() -> set[str]:
    """Who keeps this machine awake through the mechanism the product uses, as its power service tells it."""
    if sys.platform == "darwin":
        return set(re.findall(r"^\s*(pid \d+\(caffeinate\)): .*PreventUserIdleSystemSleep",
                              _run("pmset", "-g", "assertions"), re.M))
    if sys.platform == "win32":
        system = re.search(r"^SYSTEM:\s*$(.*?)^\w+:\s*$", _run("powercfg", "/requests"), re.M | re.S)
        assert system, "powercfg lists no SYSTEM section"
        name = Path(sys.executable).name.lower()
        return {line.strip() for line in system.group(1).splitlines() if line.strip().lower().endswith(name)}
    return {" ".join(line.split()) for line in
            _run("systemd-inhibit", "--list", "--no-legend", "--no-pager").splitlines()
            if line.split()[:1] == ["Nerva"]}


@pytest.mark.skipif(os.environ.get(NATIVE) != "1",
                    reason=f"asks this machine's own power service; set {NATIVE}=1 where there is one "
                           "(.github/workflows/h182-power-native.yml)")
async def test_this_machine_itself_lists_the_hold_during_an_answer_and_not_after_it(monkeypatch, tmp_path):
    """No fake but the model: the hold is the product's own, and the reader is the system's own tool."""
    before = what_the_system_holds()          # the machine may be kept awake by somebody else
    during, status, helper = await ask_and_stop(monkeypatch, tmp_path, lambda: (
        what_the_system_holds() - before, power.KEEP_AWAKE.status(), getattr(power.KEEP_AWAKE._proc, "pid", None)))
    print(f"{sys.platform}: {during} by {helper}")
    assert status["active"] is True and status["error"] is None and status["refused"] is None
    [mine] = during                           # the system lists one hold more
    if sys.platform == "darwin":
        assert mine == f"pid {helper}(caffeinate)"
    elif sys.platform.startswith("linux"):
        assert "a turn is running" in mine and mine.endswith("block")
        assert "sleep" in mine and "idle" in mine
    assert power.KEEP_AWAKE.status()["active"] is False
    assert what_the_system_holds() == before, "stopping the answer left the machine held awake"
