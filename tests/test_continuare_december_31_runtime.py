"""Regression tests for December 31 runtime repairs (Stop all agents, Kanban reason, guest isolation)."""

from __future__ import annotations

import asyncio
import subprocess
import sys
from types import SimpleNamespace

import pytest

from agents.core import estop
from agents.core.action_origin import bind_turn_action_origin, reset_action_origin
from agents.core.commands import Principal
from agents.core.environments.processes import Processes
from agents.core.kanban.cli import execute_command
from agents.core.kanban.context import KanbanContext, kanban_scope
from agents.core.kanban.dispatcher import NO_TERMINAL_TRANSITION, _error_name
from agents.core.kernel.budget import LoopDetector
from agents.core.orchestrator import bind_turn_principal, reset_turn_principal
from agents.core.routers import media_backends
from agents.core.security.capability import KillSwitch
from agents.core.session_access import kept_apart
from tests.test_hermes_kanban_dispatcher import OWNER, create, fixture_runtime


@pytest.mark.asyncio
async def test_stop_all_agents_ends_running_background_program(tmp_path, monkeypatch):
    monkeypatch.setenv("JARVIS_HOME", str(tmp_path))
    estop.disengage()
    kill = KillSwitch(tmp_path / "kill_switch.json")

    def _process_stop(row) -> str:
        if estop.is_engaged():
            return "estop"
        agent = str((row.get("agent") if isinstance(row, dict) else "") or "").strip()
        return "kill_switch" if kill.is_halted(agent or "global") else ""

    processes = Processes(tmp_path / "processes", estop=_process_stop)
    kwargs = {"stdout": subprocess.PIPE, "stderr": subprocess.STDOUT}
    if sys.platform != "win32":
        kwargs["start_new_session"] = True
    proc = await asyncio.create_subprocess_exec(
        sys.executable,
        "-c",
        "import time; print('ready', flush=True); time.sleep(60)",
        **kwargs,
    )
    try:
        started = await processes.adopt(
            proc,
            command="python sleep",
            cwd=str(tmp_path),
            target="local-host",
            minutes=5,
            agent="friday",
        )
        assert started["status"] == "running"

        kill.engage("global", "operator clicked Stop all agents")
        processes.wake_all()

        ended = await processes.wait(started["id"], 15)
        assert ended["status"] == "stopped"
        assert ended["why"] == "kill_switch"
        assert '"Stop all agents" ended it' in ended["said"]
        assert proc.returncode is not None
    finally:
        kill.disengage("global")
        await processes.shutdown()


@pytest.mark.asyncio
async def test_kanban_worker_without_terminal_transition_reports_human_reason_in_cli(
    tmp_path, monkeypatch
):
    from agents.core.autonomy.queue import TaskStatus

    controller, orch, _, _, _ = fixture_runtime(tmp_path, monkeypatch)
    tid = create(controller, title="Unfinished card")

    async def forgetful_runner(_orch, *, prompt, agent_id, session_id):
        return "I looked at the files and stopped without updating the board."

    controller.runner = forgetful_runner
    qid = (await controller.request(OWNER))["queued"][0]["queue_id"]
    orch.autonomy_queue.transition(
        qid, TaskStatus.APPROVED, decided_by="owner", decision="approve"
    )
    outcome = await orch.autonomy.tick()
    assert outcome["failed"] == 1

    with kanban_scope(KanbanContext(controller.home, "owner", can_mutate=True)):
        shown = await execute_command(orch, ["show", tid], OWNER)
    assert shown["ok"], shown
    assert NO_TERMINAL_TRANSITION in shown["output"]
    # Generic internal exceptions stay scrubbed to their class name.
    assert _error_name(ValueError("internal secret path /etc/shadow")) == "ValueError"


def test_telegram_guest_turn_hides_owner_browsers_and_isolates_loop_breaker(monkeypatch):
    from agents.core.browser_broker import BrowserControlBroker
    from agents.core.channels.telegram import TelegramChannel

    broker = BrowserControlBroker.__new__(BrowserControlBroker)
    monkeypatch.setattr(broker, "attached", lambda: ["work-laptop"])
    monkeypatch.setattr(
        media_backends,
        "get_orch",
        lambda: SimpleNamespace(browser_broker=broker),
    )

    owner = Principal(channel="telegram", sender="42", chat="42", admin=True)
    guest = Principal(channel="telegram", sender="777", chat="777", admin=False)

    origin_tok = bind_turn_action_origin("telegram")
    owner_tok = bind_turn_principal(owner)
    try:
        assert kept_apart() is False
        assert [b["name"] for b in media_backends._browsers()] == ["work-laptop"]
    finally:
        reset_turn_principal(owner_tok)
        reset_action_origin(origin_tok)

    channel = TelegramChannel.__new__(TelegramChannel)
    channel.channel_id = "telegram"
    channel.token = "123456:synthetic"
    detector = LoopDetector(max_repeats=3, window_seconds=60.0)

    with channel.turn_of(guest, inbound=101):
        assert kept_apart() is True
        assert media_backends._browsers() == []
        assert [detector.record("tool:web_search") for _ in range(4)] == [
            True,
            True,
            True,
            False,
        ]

    # The guest hit their own caller limit without tripping the hub-wide loop breaker.
    assert detector.tripped is False
    assert detector.record("tool:web_search") is True
