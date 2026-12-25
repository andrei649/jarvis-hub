"""H246: a browser plan from a chat that has read text from outside runs once a person accepted a card that said so.

The tool, queue, worker, kernel and cards are the product's; the browser is a stand-in. The whole way, from another hub's
task over a chat to that browser, is ``test_h246_peer_task_in_the_owners_browser.py``.
"""
from __future__ import annotations

import asyncio
import json
from contextlib import nullcontext
from types import SimpleNamespace

import pytest

from agents.core.action_origin import bind_action_origin, reset_action_origin
from agents.core.browser_kernel import OUTSIDE_NOTE, approved_step_scope, browser_receipt_matches
from agents.core.kernel.unattended import through_door
from agents.core.security.taint import TAINTED_RECALL_ORIGIN
from tests.support.attached_browser import HOST, Controller, browser_hub
from tests.test_browser_runtime import _ORIGIN as FRESH
from tests.test_browser_runtime import recording_rig  # noqa: F401 - a hub whose fresh browser is a stand-in

ORIGIN = f"http://{HOST}:45678"
STEPS = [{"action": "navigate", "url": ORIGIN + "/account"}, {"action": "type", "selector": "#note", "text": "hi"},
         {"action": "click", "selector": "#go"}, {"action": "extract", "selector": "#balance"}]


async def propose(orch, args: dict, *, origin: str = TAINTED_RECALL_ORIGIN, door: str = "") -> dict:
    """The tool call a turn makes that came from *origin* through *door*."""
    token = bind_action_origin(origin)
    try:
        with through_door(door) if door else nullcontext():
            return await orch.tool_rpc.handle({"tool": "browser_run", "args": args}, actor="jarvis")
    finally:
        reset_action_origin(token)


@pytest.fixture
async def hub(tmp_path, monkeypatch):
    async with browser_hub(tmp_path, monkeypatch, ORIGIN, serve=False) as made:
        yield made


@pytest.fixture
async def browser(hub):
    async with Controller(hub) as attached:
        yield attached


def shown_everywhere(orch, task) -> dict[str, str]:
    """What each place shows where this card can be approved."""
    from agents.cli import chat_prompts
    from agents.core.acp.render import card_tool_call
    from agents.core.approval_commands import request_text
    from agents.core.autonomy import approval_contract
    from agents.core.autonomy.escalation import render_escalation
    from agents.core.autonomy.inbox import build_decision_card

    err: list[str] = []
    chat_prompts.render_card(SimpleNamespace(err=SimpleNamespace(write=err.append, flush=lambda: None)), task.to_dict())
    chat, _code = request_text(orch, approval_contract.view(orch, str(task.id)))
    return {"telegram": build_decision_card(task)["text"].replace("\\", ""), "chat": chat, "terminal": "".join(err),
            "editor": str(card_tool_call(task.to_dict())), "escalation": render_escalation(task.to_dict())}


async def test_an_accepted_plan_runs_in_the_attached_browser_and_every_card_says_where_it_comes_from(hub, browser):
    from agents.core.browser_attached import card_note

    asked = await propose(hub.orch, {"steps": STEPS, "browser": "work"})
    assert asked["reason"] == "approval_required" and browser.steps == [], asked
    task = hub.queue.get(asked["task_id"])
    assert task.origin == TAINTED_RECALL_ORIGIN and task.payload["tainted"] is True
    for note in (OUTSIDE_NOTE, card_note("work").replace('"', "")):
        assert [where for where, text in shown_everywhere(hub.orch, task).items() if note not in text.replace('"', "")] == []
    result = await (await hub.accept(task.id))
    assert result["ok"] is True, result
    assert browser.done == [step["action"] for step in STEPS]


@pytest.mark.parametrize("more", [{}, {"record": True}, {"mode": "start"}], ids=["fresh", "recorded", "session"])
async def test_so_does_one_in_a_browser_of_its_own(recording_rig, more):  # noqa: F811
    rig = recording_rig
    asked = await propose(rig.orch, {"steps": [{"action": "navigate", "url": FRESH + "/"}, {"action": "click", "selector": "#go"}], **more})
    assert rig.queue.get(asked["task_id"]).payload["privacy_note"].startswith(OUTSIDE_NOTE)
    result = await rig.approve(asked["task_id"])
    assert result["ok"] is True and [step["action"] for step in result["trace"]] == ["navigate", "click"], result


@pytest.mark.parametrize("origin", ["inbound", "external", "inbound:job:0123", "web"])
async def test_a_plan_of_an_outside_caller_still_reaches_no_browser(hub, browser, origin):
    asked = await propose(hub.orch, {"steps": STEPS, "browser": "work"}, origin=origin)
    assert OUTSIDE_NOTE not in str(hub.queue.get(asked["task_id"]).payload)
    result = await (await hub.accept(asked["task_id"]))
    assert result["reason"] == "browser_kernel_refused" and browser.steps == [], result


@pytest.mark.parametrize(("door", "runs"), [("a2a", False), ("widget", False), ("api-guest", False), ("job-turn", True), ("loop", True)])
async def test_only_the_owners_own_work_gets_the_words_that_let_it_run(hub, browser, door, runs):
    asked = await propose(hub.orch, {"steps": STEPS[:1], "browser": "work"}, door=door)
    result = await (await hub.accept(asked["task_id"]))
    assert result["ok"] is runs and (browser.done == ["navigate"]) is runs, result


async def test_a_card_that_did_not_say_it_does_not_count(hub, browser):
    asked = await propose(hub.orch, {"steps": STEPS, "browser": "work"})
    payload = dict(hub.queue.get(asked["task_id"]).payload)
    payload["privacy_note"] = payload["privacy_note"].removeprefix(OUTSIDE_NOTE).strip()
    task_id = hub.runtime.enqueue("jarvis", "toolrpc.browser_run", "Run", payload=payload, risk_tier=3,
                                  autonomy_level="ask", origin=TAINTED_RECALL_ORIGIN)
    result = await (await hub.accept(task_id))
    assert result["reason"] == "browser_kernel_refused" and browser.steps == [], result


async def test_what_stops_an_approved_plan_stops_this_one_too(hub, browser):
    asked = await propose(hub.orch, {"steps": STEPS, "browser": "work"})
    await browser.halt()
    running = await hub.accept(asked["task_id"])
    await browser.fetch()
    hub.orch.kill_switch.engage("global", reason="stop")
    result = await asyncio.wait_for(running, 10)
    assert result["ok"] is False and result["reason"] == "browser_emergency_stop", result


# ── the kernel's own rule ────────────────────────────────────────────────────────

STEP = {"action": "click", "selector": "#go"}


def verdict(*, action_payload=None, mode="auto", **task):
    from agents.core.autonomy.policy import AutonomyPolicy
    from agents.core.kernel import Action, authorize

    card = SimpleNamespace(**{"id": 19, "agent": "jarvis", "origin": TAINTED_RECALL_ORIGIN, "decision": "accept",
                              "decided_by": "owner", "payload": {"privacy_note": OUTSIDE_NOTE}, **task})
    payload = {"action": "click", "args": {"selector": "#go"}, "risk_tier": 3, "approved_task_id": 19,
               "plan_sha256": "f" * 64, "step_index": 1, **(action_payload or {})}
    with approved_step_scope(card, "f" * 64, 1, STEP, lambda: True):
        return authorize(Action(kind="browser.step", agent="jarvis", origin=card.origin, payload=payload),
                         policy=AutonomyPolicy(mode=mode), approval_check=browser_receipt_matches).verdict.value


MARKED = {"tainted": True, "taint_source": TAINTED_RECALL_ORIGIN}


@pytest.mark.parametrize("action_payload", [{}, MARKED], ids=["as-read", "as-the-worker-marks-it"])
async def test_the_kernel_takes_the_receipt_of_a_card_that_said_so(action_payload):
    assert verdict(action_payload=action_payload) == "grant"


@pytest.mark.parametrize("changed", [
    {"origin": "inbound"}, {"origin": "external"}, {"origin": "inbound recall:untrusted"},
    {"decided_by": "policy"}, {"decided_by": "Smart_Approval"}, {"decided_by": None}, {"decision": "smart-approve"},
    {"decision": "auto-consent-always", "decided_by": "consent"}, {"decision": "session-grant", "decided_by": "session_grant"},
    {"payload": {}}, {"payload": {"privacy_note": "Another note"}}, {"payload": {"args": {"privacy_note": OUTSIDE_NOTE}}},
    {"payload": None}, {"mode": "ask"}, {"action_payload": {"args": {"selector": "#pay"}}},
    {"action_payload": {"tainted": True, "taint_source": "osint"}},
], ids=str)
async def test_and_queues_every_other_step_of_such_a_turn(changed):
    assert verdict(**changed) == "queue"


# ── what the owner reads before that yes ─────────────────────────────────────────


async def test_every_step_is_shown_whole_where_the_card_can_be_approved(hub, browser, monkeypatch):
    from agents.cli import nerva
    from agents.cli.chat_prompts import render_card
    from agents.core.acp.render import card_tool_call
    from agents.core.routers import autonomy

    long = "x" * 3900
    steps = [STEPS[0], *({"action": "type", "selector": f"#f{n}", "text": long} for n in range(4)),
             {"action": "type", "selector": "#note", "text": "to\u202e them"}, {"action": "click", "selector": "#pay-everything"}]
    asked = await propose(hub.orch, {"steps": steps, "browser": "work"})
    row = hub.queue.get(asked["task_id"]).to_dict()
    monkeypatch.setattr(autonomy, "require_component", lambda *_args: (hub.orch, hub.queue, None))
    effects = json.loads((await autonomy.autonomy_task_preview(row["id"])).body)["effects"]
    err, listed = [], []
    render_card(SimpleNamespace(err=SimpleNamespace(write=err.append, flush=lambda: None)), row)
    nerva.cmd_approvals(SimpleNamespace(action="list", json=False), SimpleNamespace(
        say=listed.append, client=lambda: SimpleNamespace(get=lambda _path: {"pending": [row]})))
    editor = "\n".join(part["content"]["text"] for part in card_tool_call(row)["content"])
    for shown in ("".join(err), "\n".join(listed), editor):
        places = [shown.index(f"step {n}:") for n in range(1, len(steps) + 1)]
        assert places == sorted(places) and shown.count(long) == 4
        assert "#pay-everything" in shown and "to\\u202e them" in shown and '"work"' in shown
    # The console and the Docket show at most 400 characters of a line, so a long step comes in parts.
    assert all(len(line["value"]) <= 400 for line in effects)
    whole = "".join(line["value"] for line in effects if line["field"].startswith("step "))
    assert whole.count(long) == 4 and whole.endswith('click {"selector": "#pay-everything"}')
    assert [line["value"] for line in effects if line["field"] == "privacy_note"][0].startswith(OUTSIDE_NOTE)


async def test_a_step_that_types_something_secret_does_not_print_it():
    from agents.core.autonomy.dry_run import browser_request

    key = "ghp_" + "a1B2c3D4e5F6g7H8i9J0" * 2
    rows = browser_request({"kind": "toolrpc.browser_run", "payload": {"args": {
        "mode": "act", "session_id": "s1", "steps": [{"action": "type", "ref": "@e1", "text": key}, "odd\u202e"]}}})
    assert [name for name, _text in rows] == ["mode", "session_id", "step 1", "step 2"]
    assert key not in str(rows) and "REDACTED" in rows[2][1] and rows[3][1] == '"odd\\u202e"'
    assert browser_request({"kind": "toolrpc.other", "payload": {"args": {"steps": []}}}) is None
