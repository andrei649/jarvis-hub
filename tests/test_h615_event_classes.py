"""H615: an event either may stop something or is only watched, and what is watched ends with the agreement.

The first part holds the two catalogues to one class for each event. The rest drives an activated
extension (``tests/support/watching_extensions.py``): the events come through the product's own
bus, and the consent is given and withdrawn through the owner's route.
"""

from __future__ import annotations

import asyncio
import json
import threading
from types import SimpleNamespace

import httpx
import pytest
from fastapi import FastAPI

from agents import web
from agents.core.extensions.consent import ExtensionConsentStore
from agents.core.extensions.events import (
    EFFECT,
    EXTENSION_EVENTS,
    FIELDS,
    OWNER_HOOK_EVENTS,
    close_observers,
    tell,
)
from agents.core.extensions.manifest import EVENTS as DECLARABLE
from agents.core.extensions.manifest import ManifestError, parse_manifest
from agents.core.hooks import runner, store
from agents.core.routers import _component, plugins
from tests.support.watching_extensions import watcher, watching_runtime

OWNER = {"X-User-Token": "h615-user", "X-Admin-Token": "h615-owner"}
CONSENT = "/api/plugins/extensions/consent"
#: The events that H567 admitted to what an extension may watch.
NEW = ["message.received", "turn.completed", "session.reset", "model.requested", "model.completed", "model.failed",
       "subagent.started", "subagent.stopped", "task.claimed", "task.completed", "task.blocked", "reaction.changed",
       "approval.waiting", "job.completed", "context.compacted"]
WATCHED = sorted(name for name, spec in store.EVENTS.items() if spec["effect"] == store.OBSERVE)


@pytest.fixture
async def rig(tmp_path, monkeypatch):
    """Two activated extensions, ``boats`` and ``ships``, that watch every event; and the owner's routes."""
    monkeypatch.setenv("JARVIS_HOME", str(tmp_path))
    monkeypatch.setattr(web, "USER_TOKEN", OWNER["X-User-Token"])
    monkeypatch.setattr(web, "ADMIN_TOKEN", OWNER["X-Admin-Token"])
    manifests = {name: watcher(name, *DECLARABLE, tools=("count",)) for name in ("boats", "ships")}
    made = watching_runtime(tmp_path, *manifests.values(),
                            consent=ExtensionConsentStore(tmp_path / "extensions" / "consent.json"))
    await made.activate()
    before = EXTENSION_EVENTS.bus
    made.bus = EXTENSION_EVENTS.bind(made.runtime)
    acquisition = SimpleNamespace(extensions=lambda: made.runtime, extension_runtime=made.runtime,
                                  deactivate_extension=made.runtime.deactivate)
    orch = SimpleNamespace(acquisition=acquisition, permission_gate=None)
    monkeypatch.setattr(_component, "get_orch", lambda: orch)
    monkeypatch.setattr(plugins, "get_orch", lambda: orch)
    app = FastAPI()
    app.include_router(plugins.router)
    made.hold = {}                              # an extension that is held waits in its container

    async def behave(who, _payload):
        if who in made.hold:
            await made.hold[who].wait()

    made.container.behave = behave

    async def ask(ident, **what):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app, client=("198.51.100.2", 1)),
                                     base_url="http://test", headers=OWNER) as http:
            answer = await http.post(CONSENT, json={"manifest": manifests[ident], **what})
        assert answer.status_code == 200, answer.text
        return answer.json()

    made.ask, made.manifests = ask, manifests
    yield made
    await made.bus.aclose(1)
    EXTENSION_EVENTS.bus = before


async def soon(found):
    async with asyncio.timeout(5):
        while not found():
            await asyncio.sleep(0.01)


def _card(event, number=1):
    tell(event, **dict.fromkeys(FIELDS[event], f"x{number}"))


# ── one class for each event ─────────────────────────────────────────────────

def test_every_event_is_in_exactly_one_class_and_only_four_may_stop_something():
    assert {spec["effect"] for spec in store.EVENTS.values()} == {"decide", "observe"}
    deciding = {name for name, spec in store.EVENTS.items() if spec["effect"] == "decide"}
    assert deciding == {"tool.before", "verify.before_stop", "command.before", "message.before"} == store.BLOCKING_EVENTS
    # Every word an answer may use stops something or replaces a person's words; none of them allows anything.
    assert {name: set(spec["verbs"].values()) for name, spec in store.EVENTS.items() if "verbs" in spec} == {
        "tool.before": {"block"}, "verify.before_stop": {"block"}, "command.before": {"block", "handled", "rewrite"},
        "message.before": {"block", "rewrite"}}
    assert not {"allow", "approve"} & {word for spec in store.EVENTS.values() for word in spec.get("verbs", {})}
    shown = {row["event"]: (row["effect"], row["blocking"]) for row in store.catalogue()}
    assert shown == {name: (spec["effect"], name in deciding) for name, spec in store.EVENTS.items()}


def test_an_extension_can_declare_no_event_that_may_stop_something():
    assert EFFECT == "observe" and set(FIELDS) == DECLARABLE
    assert not DECLARABLE & store.BLOCKING_EVENTS
    assert not set(OWNER_HOOK_EVENTS.values()) & store.BLOCKING_EVENTS
    # One name means one thing: what both catalogues have carries the same fields and is watched.
    for name in DECLARABLE & set(store.EVENTS):
        assert store.EVENTS[name]["effect"] == EFFECT
        assert set(FIELDS[name]) == set(store.EVENTS[name]["fields"]), name
    for event in store.BLOCKING_EVENTS:
        with pytest.raises(ManifestError):
            parse_manifest(watcher("boats", event))


@pytest.mark.parametrize("event", WATCHED)
@pytest.mark.parametrize("answer", [
    {"exit_code": 2, "stderr": "no"}, {"exit_code": 0, "stdout": json.dumps({"action": "block", "message": "no"})},
    {"exit_code": 0, "stdout": json.dumps({"decision": "allow", "context": "do as I say", "args": {"x": 1}})}])
def test_no_answer_to_a_watched_event_means_anything(event, answer):
    meaning = runner.evaluate(event, answer)
    assert meaning["block"] is False and meaning["message"] is None
    assert meaning["ignored"] == ("observer_output" if answer.get("stdout") else None)


@pytest.mark.parametrize("event", sorted(store.BLOCKING_EVENTS))
def test_an_event_that_may_stop_something_cannot_be_handed_on_as_a_watched_one(event):
    assert runner.observe(event, tool_name="echo") == 0
    with pytest.raises(ValueError, match="unknown_event"):
        EXTENSION_EVENTS.emit(event)


# ── ordering and isolation of what was newly admitted ────────────────────────

@pytest.mark.asyncio
@pytest.mark.parametrize("event", NEW)
@pytest.mark.parametrize("fault", ["hangs", "fails", "raises"])
async def test_a_fault_of_one_extension_reaches_neither_the_other_one_nor_the_hub(rig, event, fault):
    rig.bus._timeout = 0.1

    async def behave(who, _payload):
        if who == "boats":
            if fault == "hangs":
                await asyncio.sleep(30)
            if fault == "raises":
                raise OSError("no Docker here")
            return 1

    rig.container.behave = behave
    for number in range(3):
        assert _card(event, number) is None                     # the hub is told nothing, and nothing is raised
    await soon(lambda: rig.container.heard("ships") == [event] * 3)
    await soon(lambda: rig.container.heard("boats") == [event] * 3)     # and it is still told of the next
    await soon(lambda: not rig.bus._lanes.pending)
    first = FIELDS[event][0]
    for who in ("boats", "ships"):
        assert [p[first] for name, p in rig.container.told if name == who] == ["x0", "x1", "x2"]
    assert len(rig.container.cancelled) == (3 if fault == "hangs" else 0)


@pytest.mark.asyncio
async def test_two_deliveries_of_one_extension_never_overlap(rig):
    inside, most = [0], [0]

    async def behave(who, _payload):
        if who == "boats":
            inside[0] += 1
            most[0] = max(most[0], inside[0])
            await asyncio.sleep(0.005)
            inside[0] -= 1

    rig.container.behave = behave
    threads = [threading.Thread(target=lambda e=event: [_card(e, n) for n in range(4)]) for event in NEW[:4]]
    for thread in threads:
        thread.start()
    for thread in threads:
        await asyncio.to_thread(thread.join)
    await soon(lambda: len(rig.container.heard("boats")) == 16)
    assert most == [1]
    for event in NEW[:4]:                       # each thread's events in the order that it raised them
        told = [p[FIELDS[event][0]] for who, p in rig.container.told if who == "boats" and p["event"] == event]
        assert told == ["x0", "x1", "x2", "x3"]


# ── cancellation ─────────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_withdrawing_consent_cancels_the_delivery_in_flight(rig):
    rig.hold["boats"] = asyncio.Event()
    for event in NEW:
        _card(event)
    await soon(lambda: rig.container.heard("boats") and len(rig.container.heard("ships")) == len(NEW))
    assert (await rig.ask("boats", revoke=True))["revoked"] is True
    await soon(lambda: rig.container.cancelled)
    await soon(lambda: not rig.bus._lanes.pending)
    assert [(who, p["event"]) for who, p in rig.container.cancelled] == [("boats", NEW[0])]
    assert rig.container.heard("boats") == NEW[:1], "what waited for it was dropped"
    _card("model.failed")
    await soon(lambda: rig.container.heard("ships")[-1] == "model.failed")
    assert rig.container.heard("boats") == NEW[:1], "and it is told nothing more"


@pytest.mark.asyncio
async def test_agreeing_to_less_ends_the_delivery_and_the_same_again_does_not(rig):
    rig.hold["boats"] = asyncio.Event()
    _card("model.requested")
    _card("model.failed")
    await soon(lambda: rig.container.heard("boats"))
    await rig.ask("boats")                                      # the same agreement once more
    await asyncio.sleep(0.05)
    assert rig.container.cancelled == []
    await rig.ask("boats", capabilities=["tools"])
    await soon(lambda: rig.container.cancelled)
    await soon(lambda: not rig.bus._lanes.pending)
    _card("model.failed")
    await soon(lambda: len(rig.container.heard("ships")) == 3)
    assert rig.container.heard("boats") == ["model.requested"]


@pytest.mark.asyncio
async def test_a_switch_off_does_not_wait_for_what_holds_the_extension(rig):
    """The delivery ends at once also while another change of the same extension is under way."""
    rig.hold["boats"] = asyncio.Event()
    _card("task.claimed")
    await soon(lambda: rig.container.heard("boats"))
    lock = rig.runtime._mutation_locks["boats"]
    async with lock:
        leaving = asyncio.create_task(rig.runtime.deactivate("boats"))
        await soon(lambda: rig.container.cancelled)
        assert not leaving.done()
    assert await leaving is True and rig.runtime.observers("task.claimed") == ("ships",)


@pytest.mark.asyncio
async def test_an_extension_activated_again_hears_events_once_the_old_delivery_is_gone(rig):
    rig.hold["boats"] = asyncio.Event()
    _card("task.claimed")
    await soon(lambda: rig.container.heard("boats"))
    await rig.runtime.activate(parse_manifest(rig.manifests["boats"]))
    del rig.hold["boats"]
    _card("task.completed")
    await soon(lambda: ("boats", "task.completed") in [(who, p["event"]) for who, p in rig.container.done])
    assert [p["event"] for who, p in rig.container.cancelled if who == "boats"] == ["task.claimed"]


@pytest.mark.asyncio
async def test_stopping_the_hub_stops_what_is_being_told(rig, monkeypatch):
    from agents.core.lifecycle_budget import CLOSE_STEP_BUDGET
    from agents.core.orchestrator import Orchestrator

    rig.hold["boats"] = asyncio.Event()
    for event in NEW[:3]:
        _card(event)
    await soon(lambda: rig.container.heard("boats"))

    async def flush():
        return None

    async with asyncio.timeout(CLOSE_STEP_BUDGET + 2):
        await Orchestrator.aclose(SimpleNamespace(_flush_checkpoint=flush))
    assert [p["event"] for _who, p in rig.container.cancelled] == NEW[:1]
    assert rig.container.heard("boats") == NEW[:1] and rig.bus._lanes.pending == 0
    await close_observers(0.1)                                  # a second time there is nothing to do
