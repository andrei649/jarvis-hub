"""H003 — in the terminal chat a running turn can be stopped without leaving, and its tools are seen as they run.

The program, the terminal, the hub, its tool loop and the tools are real; only the model is a stand-in.
"""
from __future__ import annotations

import io
import os
import time
from types import SimpleNamespace

import pytest

from agents.cli.repl import Outgoing, Repl, ToolTrail
from agents.core.observability.tool_events import ToolEventLog, turn_listener
from tests.terminal_chat_rig import Chat, Model, served, tool

HOLD = Model.HOLD


@pytest.fixture(scope="module")
def hub(tmp_path_factory):
    with served(tmp_path_factory.mktemp("h003")) as hub:
        (hub.folder / "note.txt").write_text("the old words", encoding="utf-8")
        yield hub


def test_the_tools_of_a_turn_are_on_the_screen_while_it_runs_and_ctrl_c_ends_the_turn_not_the_chat(hub, tmp_path):
    hub.model.play(tool("file_read", path=str(hub.folder / "note.txt")),
                   tool("file_read", "call-2", path=str(hub.folder / "gone.txt")),
                   ["It says ", HOLD, "never said"])
    with Chat(hub, tmp_path) as chat:
        chat.send("what does the note say?")
        assert hub.model.held.wait(20), chat.screen                       # the answer is only half written
        screen = chat.shows("✗ file_read (not_found)")
        assert screen.index("⋯ file_read") < screen.index("✓ file_read (ok)") < screen.rindex("⋯ file_read") \
            < screen.index("✗ file_read (not_found)")
        assert screen.count("file_read") == 4                             # a start and an end for each call
        assert "the old words" not in screen and "note.txt" not in screen

        chat.type("\x03")
        chat.shows("(stopping the turn")
        chat.shows("Interrupted. Nothing more was done for this message.")
        hub.model.play(["Still here."])
        chat.send("/queue resume")
        chat.send("are you there?")
        assert "never said" not in chat.shows("Still here.")
        assert "are you there?" in hub.model.asked[-1]
        chat.send("/exit")
        assert chat.leaves() == 0


def loop_of(hub):
    return next(agent for agent in hub.orch.agents.values() if getattr(agent, "tool_runtime", None)).tool_runtime


def test_a_call_that_needs_the_owner_says_so_and_a_guarded_loop_says_that_it_was_stopped(hub, tmp_path, monkeypatch):
    monkeypatch.setattr(loop_of(hub), "_stall_halt_enabled", True)        # llm.tool_loop_stall_halt_enabled
    same = [tool("file_read", f"again-{n}", path=str(hub.folder / "gone.txt")) for n in range(8)]
    with Chat(hub, tmp_path) as chat:
        hub.model.play(*same)
        chat.send("read it again and again")
        chat.shows("■ file_read (stopped: it kept failing)")
        hub.model.play(tool("file_write", path=str(hub.folder / "new.txt"), content="x"))
        chat.send("write it")
        chat.shows("the turn waits for your approval of an action")
        chat.send("")
        chat.shows("Enter to leave it queued>")
        chat.send("")
        chat.shows("! file_write (needs your approval)")
        assert not (hub.folder / "new.txt").exists()
        chat.send("/exit")
        assert chat.leaves() == 0


def test_what_is_typed_while_a_turn_draws_stays_on_the_screen_and_is_sent_whole(hub, tmp_path):
    hub.model.play([HOLD, "First answer.\n"], ["Second answer."])
    with Chat(hub, tmp_path) as chat:
        chat.send("one")
        assert hub.model.held.wait(20), chat.screen
        chat.type("half of a ")
        chat.shows("half of a")
        hub.model.go.set()
        after = chat.shows("First answer.").split("First answer.")
        if os.name != "nt":                                               # its console shows no program the open line
            chat.shows("> half of a", times=2)                       # as typed, and under the answer
        assert len(after) == 2
        chat.send("sentence")
        chat.shows("Second answer.")
        assert "half of a sentence" in hub.model.asked[-1]
        chat.send("/exit")
        assert chat.leaves() == 0


def test_a_slow_tool_says_now_and_then_that_it_is_still_out(hub, tmp_path, monkeypatch):
    """The hub's own heartbeats, drawn after ten seconds, then after twice as long each time."""
    from agents.cli import repl as module
    from agents.cli.client import HubClient
    from agents.cli.nerva import Context
    from tests.terminal_chat_rig import TOKEN

    monkeypatch.setattr(loop_of(hub), "_heartbeat_seconds", 0.02)
    monkeypatch.setattr(module, "TOOL_STILL_SECONDS", 0.1)
    row = hub.orch.tool_rpc._tools["file_read"]
    real = row["handler"]

    async def slow(*args, **kwargs):
        import asyncio

        await asyncio.sleep(0.5)
        found = real(*args, **kwargs)
        return await found if asyncio.iscoroutine(found) else found

    monkeypatch.setitem(row, "handler", slow)
    hub.model.play(tool("file_read", path=str(hub.folder / "note.txt")), ["Read."])
    out, err = io.StringIO(), io.StringIO()
    ctx = Context(environ={"XDG_CONFIG_HOME": str(tmp_path)}, out=out, err=err, inp=io.StringIO(),
                  client_factory=lambda env: HubClient(hub.url, admin_token=TOKEN))
    Repl(ctx).run_turn(Outgoing("read it slowly"))
    trail = [line.strip() for line in err.getvalue().splitlines() if "file_read" in line]
    assert trail[0] == "⋯ file_read" and trail[-1].startswith("✓ file_read (ok, 0 s)"), trail
    assert 1 <= sum("no result yet" in line for line in trail) <= 4, trail     # about 25 beats came
    assert out.getvalue() == "Read.\n"


def shown(*events, clock=None):
    """What a person sees of *events* recorded in the hub's own trail and cut as a client gets them."""
    trail, lines = ToolTrail(clock or time.monotonic), []
    with turn_listener(lambda row: lines.append(trail.line(row))):
        log = ToolEventLog()
        for event in events:
            log.record(event)
    return [line for line in lines if line]


def call(event, status="", ident="c1", name="web.search"):
    return {"event": event, "tool": name, "call_id": ident, "status": status, "args": {"q": "private"}}


def test_a_name_that_could_drive_the_terminal_is_drawn_harmless():
    line, = shown(call("tool_started", "running", name="\x1b[2Jx\u202ey" + "z" * 300))
    assert line.startswith("  ⋯ [2Jx yzzz") and len(line) <= 64


def test_a_call_id_used_again_is_a_new_call_and_a_late_word_about_an_ended_one_is_not():
    assert shown(call("tool_requested"), call("tool_started"), call("tool_result", "ok"), call("tool_heartbeat"),
                 call("tool_result", "ok"), call("tool_started"), call("tool_failed", "tool_timeout")) == [
        "  ⋯ web.search", "  ✓ web.search (ok)", "  ⋯ web.search", "  ✗ web.search (tool_timeout)"]
    assert shown({"event": "tool_result_untrusted", "tool": "x"}, {"event": "tool_started"}, "not a dict") == []
    assert ToolTrail().line({"event": ["tool_started"], "tool": "x"}) is ToolTrail().line(None) is None


def test_a_long_call_names_its_time():
    now = SimpleNamespace(at=0.0)
    trail, lines = ToolTrail(lambda: now.at), []
    lines.append(trail.line(call("tool_started")))
    for now.at in range(5, 95, 5):
        lines.append(trail.line(call("tool_heartbeat", "gated_in_flight")))
    lines.append(trail.line(call("tool_result", "ok")))
    assert [line for line in lines if line] == [
        "  ⋯ web.search", "  ⋯ web.search (no result yet, 10 s)", "  ⋯ web.search (no result yet, 20 s)",
        "  ⋯ web.search (no result yet, 40 s)", "  ⋯ web.search (no result yet, 1 min 20 s)",
        "  ✓ web.search (ok, 1 min 30 s)"]
