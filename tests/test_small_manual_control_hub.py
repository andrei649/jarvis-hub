"""Faults the writers of the manual met in the hub itself: repeated requests, two stops, a name that
was somebody's, what the user token opens, and a help text that made a database."""
from __future__ import annotations

import io
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from agents.core import estop
from agents.core.autonomy import observer
from agents.core.autonomy.policy import AutonomyPolicy
from agents.core.autonomy.queue import TaskQueue
from agents.core.autonomy.worker import AutonomyWorker
from tests import test_h435_transcript_surfaces as doors
from tests.test_h435_transcript_surfaces import hub, settings  # noqa: F401 — fixtures

ROOT = Path(__file__).resolve().parent.parent


# ── one request for one state ────────────────────────────────────────────────

@pytest.fixture
def ollama(tmp_path, monkeypatch):
    """Ollama on this computer, as the hub's watcher finds it. Each :meth:`start` is a new hub over one queue."""
    world = SimpleNamespace(up=False, installed=True, router=SimpleNamespace(
        backend_type="auto", _backend_name="none", lm_studio_url="http://localhost:1234", ollama_url="http://localhost:11434"))
    monkeypatch.setattr(shutil, "which", lambda name: f"/usr/bin/{name}" if world.installed else None)
    from agents.core.llm import local_model_inventory

    monkeypatch.setattr(local_model_inventory, "get_orch", lambda: SimpleNamespace(llm_router=world.router))
    world.queue = TaskQueue(str(tmp_path / "queue.db")).initialize()
    world.worker = AutonomyWorker(world.queue, policy=AutonomyPolicy())

    def start():
        services = [spec for probe in observer.default_probes() if isinstance(probe, observer.ServiceProbe)
                    for spec in probe.services if spec.name == "ollama"]
        return observer.ProactiveObserver(world.worker, [observer.ServiceProbe(services, checker=lambda _h, _p: world.up)])

    world.start = start
    world.waiting = lambda: [task.title for task in world.queue.pending_decisions(postponed=True)]
    yield world
    world.queue.close()


@pytest.mark.asyncio
async def test_three_starts_without_an_answer_leave_one_request_and_it_goes_when_ollama_is_back(ollama):
    for _start in range(3):
        await ollama.start().observe()
    assert ollama.waiting() == ["⚠️ ollama not responding on localhost:11434. Restart ollama?"]
    ollama.up = True
    await ollama.start().observe()                    # a new hub never saw it down
    assert ollama.waiting() == []
    [task] = [task for task in ollama.queue.list() if task.kind == "restart_service"]
    assert (task.status, task.result["status"], task.human_decision) == ("rejected", "withdrawn", None)
    ollama.up = False
    await ollama.start().observe()                    # a new state is a new question
    assert len(ollama.waiting()) == 1


@pytest.mark.asyncio
async def test_requests_that_earlier_versions_piled_up_shrink_to_one(ollama):
    for _start in range(3):
        await ollama.worker.submit("steve", "restart_service", "Restart ollama?", origin="generated", payload={
            "service": "ollama", "key": "service.ollama", "risk_tier": 3, "reversible": False})
    first = ollama.queue.pending_decisions()[0].id
    ollama.queue.transition(first, observer_status("DEFERRED"), decided_by="owner", decision="defer")
    await ollama.start().observe()
    assert [task.id for task in ollama.queue.pending_decisions(postponed=True)] == [first]


def observer_status(name):
    from agents.core.autonomy.queue import TaskStatus

    return TaskStatus[name]


@pytest.mark.asyncio
@pytest.mark.parametrize("what, asks", [
    ({"installed": False}, False),                             # not on this computer
    ({"router": {"_backend_name": "lm-studio"}}, False),       # another server answers
    ({"router": {"backend_type": "lm-studio"}}, False),        # the owner chose another
    ({"router": {"backend_type": "ollama"}}, True),
    ({"router": {"backend_type": "ollama"}, "installed": False}, False),   # nothing here to start
])
async def test_a_program_that_is_not_here_or_not_used_asks_for_nothing(ollama, what, asks):
    await ollama.start().observe()
    assert len(ollama.waiting()) == 1
    for name, value in what.pop("router", {}).items():
        setattr(ollama.router, name, value)
    for name, value in what.items():
        setattr(ollama, name, value)
    await ollama.start().observe()
    if what == {"installed": False} and ollama.router.backend_type == "ollama":
        assert [task.kind for task in ollama.queue.list()].count("monitor.alert") == 1   # said, not asked
    else:
        assert bool(ollama.waiting()) is asks


# ── two stops, each told about the other ─────────────────────────────────────

@pytest.fixture
def stops(hub, monkeypatch):  # noqa: F811
    estop.disengage()
    yield hub
    estop.disengage()
    hub.orch.kill_switch.disengage()


def _terminal(answers):
    from agents.cli.nerva import Context, main

    def run(*argv):
        out = io.StringIO()
        client = SimpleNamespace(base_url="http://127.0.0.1:1", get=lambda _path: answers, post=lambda *_a: answers)
        assert main(list(argv), context=Context(environ={}, out=out, err=out, client_factory=lambda _env: client)) == 0
        return out.getvalue()
    return run


async def test_whoever_asks_about_one_stop_is_told_of_the_other_and_how_it_is_lifted(stops):
    app = "Lift it in the app: Trust, Emergency stop"
    async with doors.http(doors.OWNER) as client:
        assert (await client.get("/api/ops/estop")).json().get("other_stop") is None
        assert (await client.post("/api/security/kill-switch", json={"engage": True})).status_code == 200
        state = (await client.get("/api/ops/estop")).json()
        assert state["engaged"] is False and app in state["other_stop"]
        assert app in _terminal(state)("estop", "status")
        # Lifting this one lifts this one: the answer says what still stands.
        lifted = (await client.post("/api/ops/estop/resume")).json()
        assert app in lifted["other_stop"] and stops.orch.kill_switch.is_halted()
        for words in ("/resume", "/pause", "/status"):
            said = (await client.post("/chat", json={"message": words})).json()
            assert app in json.dumps(said, ensure_ascii=False), words
        assert estop.is_engaged()
        details = (await client.get("/api/security/kill-switch/details")).json()
        assert details["global"] is True and "nerva estop resume" in details["other_stop"]
        released = (await client.post("/api/security/kill-switch", json={"engage": False})).json()
        assert released["disengaged"] is True and "/resume in a chat" in released["other_stop"]
        assert estop.is_engaged()
        said = (await client.post("/chat", json={"message": "/resume"})).json()
        assert app not in json.dumps(said, ensure_ascii=False) and not estop.is_engaged()
        assert (await client.get("/api/security/kill-switch/details")).json().get("other_stop") is None
    # The answer anybody may read says nothing new.
    assert set((await doors.get({}, "/api/security/kill-switch")).json()) == {"global", "any_halted", "halted_count"}


def test_a_stop_that_cannot_be_read_is_not_taken_for_off():
    from agents.core.two_stops import UNKNOWN, agents_stopped

    assert agents_stopped(SimpleNamespace(kill_switch=object())) == UNKNOWN
    assert agents_stopped(SimpleNamespace()) == ""


# ── what the user token opens (docs/PHONE_ACCESS.md) ─────────────────────────

async def test_the_user_token_alone_opens_the_owners_conversations_and_an_owner_token_closes_them(hub):  # noqa: F811
    await doors.say(doors.OWNER, doors.SECRET)
    page = f"/sessions/{doors.HOME}/view"
    assert (await doors.get(doors.GUEST, page)).status_code == 403
    hub.monkeypatch.setattr(hub.web, "ADMIN_TOKEN", "")
    hub.monkeypatch.delenv("JARVIS_ADMIN_TOKEN")
    opened = await doors.get(doors.GUEST, page)
    assert opened.status_code == 200 and doors.SECRET in opened.text
    assert doors.HOME in [row["id"] for row in (await doors.get(doors.GUEST, "/sessions")).json()["sessions"]]
    guide = " ".join((ROOT / "docs" / "PHONE_ACCESS.md").read_text(encoding="utf-8").split())
    assert "Whoever has it sees the list of all conversations, reads yours and writes in them." in guide
    assert "keeps to conversations of their own" in guide and "memory.guest_conversations" in guide


# ── a shipped name ───────────────────────────────────────────────────────────

def test_no_name_ships_as_a_priority_sender_and_a_stored_one_stays(settings):  # noqa: F811
    from agents.core import settings_db

    settings_db.init_db()
    assert settings_db.get_value("autonomy", "priority_senders") == []
    settings_db.put_category("autonomy", {"priority_senders": ["mihai"]})
    settings_db._initialized = False
    settings_db.init_db()                             # an update of the same installation
    assert settings_db.get_value("autonomy", "priority_senders") == ["mihai"]


@pytest.mark.asyncio
@pytest.mark.parametrize("senders, warned", [([], 0), ([""], 0), (["ana"], 1)])
async def test_an_empty_list_or_an_empty_name_makes_no_sender_important(senders, warned):
    from agents.core.autonomy.watchers import EmailProbe

    async def messages(max_results):
        return [{"id": "1", "from": "ana@example.org", "subject": "hello", "snippet": ""}]

    probe = EmailProbe(gmail_plugin=SimpleNamespace(list_messages=messages), priority_senders=senders)
    assert sum(not signal.healthy for signal in await probe()) == warned


# ── a help text writes nothing ───────────────────────────────────────────────

@pytest.mark.parametrize("argv, code", [(["--help"], 0), (["rotate", "--help"], 0), (["rotate", "root"], 2), ([], 2)])
def test_help_and_a_mistyped_word_of_token_recovery_write_nothing(tmp_path, argv, code):
    home = tmp_path / "home"
    environ = {key: value for key, value in os.environ.items() if not key.startswith(("JARVIS_", "NERVA_"))}
    done = subprocess.run([sys.executable, str(ROOT / "scripts" / "token_recover.py"), *argv], capture_output=True,
                          text=True, encoding="utf-8", timeout=60, cwd=tmp_path,
                          env={**environ, "JARVIS_USER_HOME": str(home), "HOME": str(tmp_path / "user")})
    assert done.returncode == code and "usage: token_recover.py" in done.stdout + done.stderr
    assert not home.exists() and list(tmp_path.iterdir()) == []
