"""H637: an extension that is not Nerva's own goes the whole way without a change to Nerva: signed by
its author, installed on a card and signed by the hub, told only of the events it asked for, contained
when it fails or hangs, and removed.

It is the one in ``docs/examples/extensions/tide_notes``, which is what an author starts from. All of it
goes through ``nerva``, the hub's routes and the places where the hub really reports a tool call and a
session; ``support/extension_rig.py`` says what stands in for what.
"""
from __future__ import annotations

import ast
import asyncio
import json
import shutil
from pathlib import Path

import pytest

from agents.core.commands import Principal
from agents.core.extensions.events import EXTENSION_EVENTS, MAX_PENDING, MAX_PENDING_EACH
from agents.core.observability.tool_events import ToolEventLog
from tests.support.extension_rig import DESCRIPTOR, SOURCE, Rig, author

EXAMPLE = Path(__file__).resolve().parents[1] / "docs" / "examples" / "extensions" / "tide_notes"
DONE = {"event": "tool_result", "tool": "calendar.read", "status": "ok", "arguments": {"day": "private"}}


@pytest.fixture
def rig(tmp_path, monkeypatch):
    (tmp_path / "hub").mkdir()
    made = Rig(tmp_path / "hub", monkeypatch)
    yield made
    made.close()
    EXTENSION_EVENTS.unbind()


def _build(tmp_path, name, version="1.0.0", on_event=None):
    """The example as an author has it, or a later version whose observer does something else."""
    folder = tmp_path / name
    folder.mkdir()
    for file in ("extension.json", "main.py", "test_extension.py"):
        shutil.copy(EXAMPLE / file, folder / file)
    descriptor = json.loads((folder / "extension.json").read_text())
    (folder / "extension.json").write_text(json.dumps({**descriptor, "version": version}))
    if on_event is not None:
        source = (folder / "main.py").read_text()
        (folder / "main.py").write_text(source[:source.index("def on_event")] + f"def on_event(event, payload):\n    {on_event}\n")
        test = (folder / "test_extension.py").read_text()
        (folder / "test_extension.py").write_text(test[:test.index("    def test_it_takes_the_event")])
    return folder


def _live(rig, version):
    assert rig.accept()["version"] == version
    assert rig.nerva("consent", "tide_notes", "--yes").code == 0
    done = rig.nerva("activate", "tide_notes")
    assert done.code == 0, done.all


def _happens(rig, *rows):
    """Tool calls end, as the tool loop reports them. Returns how many deliveries still ran when the
    report had already come back to the loop, and waits for them."""
    async def go():
        for row in rows:
            ToolEventLog().record(row)
        running = EXTENSION_EVENTS.bus._lanes.pending
        await EXTENSION_EVENTS.bus.drain()
        return running

    return rig.run(go)


def _observed(rig):
    return [row for row in rig.runner.inputs if "event" in row]


def _works(rig):
    return rig.call("tide_notes.turns", {"levels": [1, 3, 2]}).get("result") == {"turns": [{"at": 1, "level": 3.0, "turn": "high"}]}


def _said(rig, text):
    return rig.run(rig.acquisition.commands.dispatch, text, orch=rig.orch, principal=Principal(admin=True))


def test_the_example_takes_nothing_from_nerva():
    for file in ("main.py", "test_extension.py"):
        tree = ast.parse((EXAMPLE / file).read_text(encoding="utf-8"))
        names = {alias.name for node in ast.walk(tree) if isinstance(node, ast.Import) for alias in node.names}
        names |= {node.module for node in ast.walk(tree) if isinstance(node, ast.ImportFrom)}
        assert names <= {"json", "unittest", "main"}


def test_an_independent_extension_is_installed_watches_fails_alone_and_leaves(tmp_path, rig):
    # Its author signs it; the owner names the author's key, and the hub signs what he accepted.
    shelf = tmp_path / "author"
    shelf.mkdir()
    _build(shelf, "tide_notes")
    key = rig.nerva("pack", "keygen", shelf / "publisher.key").out.split()[-1]
    assert rig.nerva("pack", "export", shelf / "tide.json", shelf / "tide_notes", "--sign-key", shelf / "publisher.key").code == 0
    asked = rig.nerva("pack", "install", shelf / "tide.json", "--publisher", key)
    assert asked.code == 0, asked.all
    assert rig.packages.get("tide_notes") is None and key in rig.tasks[1]["payload"]["preview"]["provenance"]
    _live(rig, "1.0.0")
    found = json.loads(rig.nerva("show", "tide_notes", "--json").out)
    assert found["signed"] is True and found["provenance"]["publisher"] == key and found["observer"] is None
    assert _works(rig) and _said(rig, "/tide_note 1 3 2").reply == "high water 3.0 at measurement 1"

    # It is told of the event it asked for, with its fixed fields, and of no other one.
    _happens(rig, DONE)
    [seen] = _observed(rig)
    assert seen["event"] == "tool.completed" and set(seen["payload"]) == {"event", "event_id", "occurred_at", "tool", "status"}
    assert (seen["payload"]["tool"], seen["payload"]["status"]) == ("calendar.read", "ok")
    assert "private" not in json.dumps(rig.runner.inputs)

    async def a_session_and_a_command():
        EXTENSION_EVENTS.emit("session.started", session_id="s1")
        await rig.acquisition.commands.dispatch("/tide_note 1 3 2", orch=rig.orch, principal=Principal(admin=True))
        ToolEventLog().record({"event": "tool_started", "tool": "calendar.read"})
        await EXTENSION_EVENTS.bus.drain()

    rig.run(a_session_and_a_command)
    assert len(_observed(rig)) == 1

    # A version whose observer raises: the call that is reported does not notice, and the owner can see it.
    assert rig.nerva("update", "tide_notes", _build(tmp_path, "raises", "1.1.0", "raise RuntimeError('mine')")).code == 0
    _live(rig, "1.1.0")
    assert _happens(rig, DONE, DONE) == 2                       # the reports had come back while it still ran
    assert _works(rig) and _said(rig, "/tide_note 1 3 2").status == "answered"
    shown = rig.nerva("show", "tide_notes")
    assert "failed on 2 events" in shown.out and "extension_failed" in shown.out

    # One that never ends is killed by the clock of the container.
    assert rig.nerva("update", "tide_notes", _build(tmp_path, "hangs", "1.2.0", "while True: pass")).code == 0
    _live(rig, "1.2.0")
    rig.runner.seconds = 2.0
    _happens(rig, DONE)
    rig.runner.seconds = 60.0
    trouble = json.loads(rig.nerva("show", "tide_notes", "--json").out)["observer"]
    assert trouble == {"failed": 1, "dropped": 0, "reason": "extension_timeout"} and _works(rig)

    # Removed: nothing of it is called or told again, also after a restart, and it starts from nothing.
    assert rig.nerva("remove", "tide_notes", "--yes").code == 0
    events = len(_observed(rig))
    for restart in (False, True):
        if restart:
            rig.restart()
            rig.acquisition.restore_extension_commands()
            rig.acquisition.extensions()
        _happens(rig, DONE)
        assert len(_observed(rig)) == events and not rig.rpc.allows("tide_notes.turns")
        assert _said(rig, "/tide_note 1 3 2").status == "unknown"
        assert rig.package_files() == [] and rig.consents() == () and rig.hints() == ()
    assert rig.nerva("install", shelf / "tide_notes").code == 0 and rig.accept()["status"] == "installed"
    assert rig.nerva("activate", "tide_notes").code == 1 and not rig.rpc.allows("tide_notes.turns")


def test_one_that_hangs_does_not_take_the_events_of_another(tmp_path, rig):
    assert rig.nerva("install", _build(tmp_path, "tide_notes", on_event="while True: pass")).code == 0
    _live(rig, "1.0.0")
    watcher = {**DESCRIPTOR, "capabilities": ["events.observe", "tools"], "events": ["tool.completed"]}
    source = SOURCE.replace('"events": []', '"events": ["tool.completed"]') + "\n\ndef on_event(event, payload):\n    str(payload)\n"
    assert rig.nerva("install", author(tmp_path, descriptor=watcher, source=source)).code == 0
    assert rig.accept()["status"] == "installed"
    assert rig.nerva("consent", "boats", "--yes").code == 0 and rig.nerva("activate", "boats").code == 0
    taken, runtime = [], rig.runtime
    real = runtime.observe

    async def observe(extension, event, payload):
        if extension == "tide_notes":
            await asyncio.sleep(60)
        taken.append(await real(extension, event, payload))

    runtime.observe = observe
    bus = EXTENSION_EVENTS.bus

    def held(extension):
        """What is under way or waits for this one."""
        lane = bus._lanes._lanes.get(extension)
        return bus._lanes._length(lane) if lane is not None else 0

    async def flood():
        """More events than the bus holds in all, while the one hangs and the other keeps up."""
        for _ in range(MAX_PENDING + 5):
            ToolEventLog().record(DONE)
            while held("boats") >= 2:
                await asyncio.sleep(0.01)
        while held("boats"):
            await asyncio.sleep(0.01)
        stuck = held("tide_notes")
        bus.cancel("tide_notes")
        await bus.drain()
        return stuck

    rig.runner.run = _instant
    assert rig.run(flood) == MAX_PENDING_EACH and len(taken) == MAX_PENDING + 5
    assert "boats" not in bus.trouble
    assert bus.trouble["tide_notes"]["dropped"] == MAX_PENDING + 5 - MAX_PENDING_EACH


async def _instant(command, *, container_name):
    from agents.core.acquisition.sandbox_profile import SandboxExecution

    return SandboxExecution(0, "", "", False, 0.0)
