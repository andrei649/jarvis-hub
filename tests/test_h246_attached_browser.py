"""H246 — an approved plan runs in a browser the owner attached, and every way it can end.

The browser tool, queue, worker, kernel, broker and routes are the product's; the browser is a
stand-in that answers what a test chooses (``tests/support/attached_browser.py``). The same with a
real Chromium is ``test_h246_attached_browser_chromium.py``.
"""
from __future__ import annotations

import asyncio
import io
import json
import time
import uuid
from pathlib import Path
from types import SimpleNamespace

import pytest

from agents.core import browser_attached
from tests.support.attached_browser import BROKER, HOST, USER, Controller, browser_hub

pytestmark = pytest.mark.asyncio

ORIGIN = f"http://{HOST}:45678"
READ = {"action": "extract", "selector": "#balance"}
OPEN = {"action": "navigate", "url": ORIGIN + "/account"}


@pytest.fixture
async def hub(tmp_path, monkeypatch):
    async with browser_hub(tmp_path, monkeypatch, ORIGIN, serve=False) as made:
        yield made


@pytest.fixture
async def browser(hub):
    async with Controller(hub) as attached:
        yield attached


async def ended(hub, running, reason):
    result = await asyncio.wait_for(running, 10)
    assert result["ok"] is False and result["reason"] == reason, result
    assert (await hub.browsers() or [{"plan": None}])[0]["plan"] is None
    return result


async def approved(hub, steps, **more):
    asked = await hub.ask(steps, browser="work", **more)
    assert asked["reason"] == "approval_required", asked
    return await hub.accept(asked["task_id"])


# ── what is offered, and what the owner approves ─────────────────────────────────

async def test_the_tool_names_a_browser_only_while_one_is_attached(hub):
    def offer():
        return next(row for row in hub.orch.tool_rpc.tools() if row["name"] == "browser_run")["input_schema"]["properties"]

    assert "browser" not in offer()
    refused = await hub.ask([OPEN], browser="work")
    assert refused["reason"] == "attached_browser_unavailable" and "nerva browser attach" in refused["detail"]
    async with Controller(hub) as browser:
        assert offer()["browser"]["enum"] == ["work"]
        await hub.owner("DELETE", browser.path)
        assert "browser" not in offer()
    assert hub.queue.pending_decisions() == []


async def test_a_plan_runs_step_by_step_and_each_step_crosses_the_kernel(hub, browser):
    crossed = []
    for gate in ("authorizer", "revalidator"):
        real = getattr(hub.runtime, gate)
        setattr(hub.runtime, gate, lambda action, *a, _real=real, **k: crossed.append(
            (action.kind, action.payload.get("action"))) or _real(action, *a, **k))
    steps = [READ, {"action": "type", "selector": "#note", "text": "hi"}, {"action": "click", "selector": "#go"}, OPEN]
    result = await (await approved(hub, steps))
    assert result["ok"] is True and result["browser"] == "work", result
    assert result["trace"][0]["result"] == {"text": "words of the page", "truncated": False, "url": browser.page}
    actions = [step["action"] for step in steps]
    assert browser.done == actions
    assert [action for kind, action in crossed if kind == "browser.step"] == actions
    assert browser.steps[1] == {"action": "type", "args": {"selector": "#note", "text": "hi"}}


async def test_the_card_names_the_browser_and_its_sign_ins_wherever_it_can_be_approved(hub, browser):
    from agents.core.acp.render import card_tool_call
    from agents.core.approval_commands import request_text
    from agents.core.autonomy import approval_contract
    from agents.core.autonomy.escalation import render_escalation
    from agents.core.autonomy.inbox import build_decision_card

    asked = await hub.ask([OPEN], browser="work")
    task = hub.queue.get(asked["task_id"])
    note = browser_attached.card_note("work")
    assert '"work"' in task.title and '"work"' in note and "signed in to your accounts" in note
    chat, _code = request_text(hub.orch, approval_contract.view(hub.orch, str(task.id)))
    shown = {"telegram": build_decision_card(task)["text"].replace("\\", ""), "chat": chat,
             "editor": str(card_tool_call(task.to_dict())), "escalation": render_escalation(task.to_dict())}
    assert [where for where, text in shown.items() if note.replace('"', "") not in text.replace('"', "")] == []


async def test_a_plan_for_another_browser_or_a_fresh_one_is_another_plan(hub, browser):
    from agents.core.browser_runtime import validate_browser_plan

    hashes = {validate_browser_plan({"steps": [OPEN], **more}).sha256 for more in ({}, {"browser": "work"}, {"browser": "home"})}
    assert len(hashes) == 3


@pytest.mark.parametrize(("more", "reason"), [
    ({"mode": "start"}, "attached_browser_one_run_only"),
    ({"record": True}, "attached_browser_no_recording"),
    ({"browser": "home"}, "attached_browser_unavailable"),
    ({"browser": "../work"}, "attached_browser_unavailable"),
    ({"browser": ""}, "attached_browser_unavailable"),
    ({"browser": ["work"]}, "attached_browser_unavailable"),
])
async def test_what_an_attached_browser_does_not_take_is_refused_by_name_before_a_card(hub, browser, more, reason):
    refused = await hub.ask([OPEN], **{"browser": "work", **more})
    assert refused["reason"] == reason, refused
    assert hub.queue.pending_decisions() == []


async def test_a_fresh_browser_still_begins_with_navigate_and_ignores_the_attached_one(hub, browser):
    assert (await hub.ask([READ]))["reason"] == "browser_navigation_required"
    task = hub.queue.get((await hub.ask([OPEN]))["task_id"])
    assert "browser" not in task.payload["args"] and "privacy_note" not in task.payload


@pytest.mark.parametrize(("again", "reason"), [(False, "attached_browser_unavailable"), (True, "attached_browser_changed")])
async def test_a_card_does_not_fit_a_browser_that_is_gone_or_was_attached_anew(hub, again, reason):
    async with Controller(hub) as first:
        asked = await hub.ask([OPEN], browser="work")
        await hub.owner("DELETE", first.path)
    async with Controller(hub) as second:
        if not again:
            await hub.owner("DELETE", second.path)
        result = await (await hub.accept(asked["task_id"]))
        assert result["reason"] == reason and result["detail"], result
        assert second.steps == []


async def test_a_card_that_lost_the_words_about_the_browser_does_not_run(hub, browser):
    asked = await hub.ask([OPEN], browser="work")
    payload = dict(hub.queue.get(asked["task_id"]).payload)
    payload.pop("privacy_note")
    task_id = hub.runtime.enqueue("jarvis", "toolrpc.browser_run", "Run", payload=payload, risk_tier=3,
                                  autonomy_level="ask", origin="user")
    assert (await (await hub.accept(task_id)))["reason"] == "browser_approval_invalid"
    assert browser.steps == []


# ── the owner takes the browser over ─────────────────────────────────────────────

async def held_at_the_first_step(hub, browser, steps=(READ, {"action": "click", "selector": "#go"}), ttl=60):
    """A plan whose first step is with the browser when the owner takes it."""
    await browser.halt()
    running = await approved(hub, list(steps))
    command = await browser.fetch()
    await hub.owner("POST", f"{browser.path}/takeover", {"ttl_s": ttl})
    assert await browser.go(command) == {"ok": True, "go": False, "wait": True}
    return running, command


async def test_a_plan_waits_while_the_owner_has_the_browser_and_goes_on_after_the_hand_back(hub, browser):
    running, command = await held_at_the_first_step(hub, browser)
    row = (await hub.browsers())[0]
    assert row["plan"]["state"] == "waiting_for_owner" and (row["plan"]["step"], row["plan"]["steps"]) == (1, 2)
    await asyncio.sleep(0.4)
    assert not running.done() and (await browser.go(command, ready=False))["wait"] is True
    await hub.owner("POST", f"{browser.path}/handback", {"note": "signed in, captcha done"})
    assert (await browser.go(command))["go"] is True
    await browser.answer(command, {"text": "words"})
    browser._worker = asyncio.create_task(browser._work())
    result = await running
    assert result["ok"] is True and len(result["trace"]) == 2, result
    assert result["handback_notes"] == ["signed in, captcha done"]


async def test_nothing_is_sent_between_two_steps_while_the_owner_has_the_browser(hub, browser):
    async with asyncio.timeout(10):
        await hub.owner("POST", f"{browser.path}/takeover", {"ttl_s": 60})
        running = await approved(hub, [READ, OPEN])
        await asyncio.sleep(0.4)
        assert browser.steps == [] and not running.done()
        assert (await hub.browsers())[0]["plan"]["state"] == "waiting_for_owner"
        await hub.owner("POST", f"{browser.path}/handback")
        result = await running
    assert result["ok"] is True and "handback_notes" not in result
    assert browser.done == ["extract", "navigate"]


async def test_a_plan_whose_owner_does_not_hand_back_in_time_ends_by_name(hub, browser, monkeypatch):
    running, command = await held_at_the_first_step(hub, browser)
    hub.broker._sessions[browser.id].takeover_expires_at = time.time() - 1      # nobody handed it back
    result = await ended(hub, running, "browser_handback_expired")
    assert "did not hand it back" in result["detail"]
    assert (await browser.go(command))["error"] == "plan_ended"

    await hub.owner("POST", f"{browser.path}/takeover", {"ttl_s": 3600})        # nor longer than the limit in all
    monkeypatch.setattr(browser_attached, "MAX_WAIT_SECONDS", 0.2)
    await ended(hub, await approved(hub, [READ]), "browser_handback_expired")


# ── what ends a plan ─────────────────────────────────────────────────────────────

async def _estop(hub, browser):
    from agents.core import estop

    estop.engage("test")


async def _kill(hub, browser):
    hub.kill.engage("global")


async def _mode_off(hub, browser):
    hub.worker.policy.mode = "off"


async def _stop(hub, browser):
    await hub.owner("POST", f"{browser.path}/plan/stop")


async def _detach(hub, browser):
    await hub.owner("DELETE", browser.path)


async def _program_ends(hub, browser):
    assert (await browser.say("detach")).status_code == 200


async def _lease(hub, browser):
    hub.broker._sessions[browser.id].expires_at = time.time() - 1


async def _withdrawn(hub, browser):
    from agents.core.autonomy.queue import TaskStatus

    task = hub.queue.list(status="running", kind="toolrpc.browser_run")[0]
    hub.queue.transition(task.id, TaskStatus.FAILED, result={"error": "stopped"})


ENDINGS = [(_estop, "browser_emergency_stop"), (_kill, "browser_emergency_stop"),
           (_mode_off, "browser_approval_invalid"), (_stop, "browser_plan_stopped"),
           (_detach, "attached_browser_detached"), (_program_ends, "attached_browser_detached"),
           (_lease, "attached_browser_lease_expired")]


@pytest.mark.parametrize("waiting", [False, True], ids=["running", "waiting for the owner"])
@pytest.mark.parametrize(("end", "reason"), ENDINGS, ids=[end.__name__.strip("_") for end, _ in ENDINGS])
async def test_a_plan_ends_by_name_and_nothing_after_it_reaches_the_browser(hub, browser, end, reason, waiting):
    if waiting:
        running, command = await held_at_the_first_step(hub, browser)
    else:
        await browser.halt()
        running = await approved(hub, [READ, OPEN])
        command = await browser.fetch()
    began = time.monotonic()
    await end(hub, browser)
    result = await ended(hub, running, reason)
    assert time.monotonic() - began < 2 and (result.get("detail") or reason == "browser_approval_invalid")
    # The step that was out: the browser is told no, and its answer does not count.
    assert (await browser.go(command)).get("go") is not True
    assert (await browser.answer(command, {"text": "late words"})).status_code in (409, 410)
    assert hub.broker._default_queue.waiting(browser.id) is False
    assert [step["action"] for step in browser.steps] == ["extract"]
    assert "late words" not in str([task.to_dict() for task in hub.queue.list(limit=50)])


async def test_a_task_that_is_no_longer_running_ends_its_plan(hub, browser):
    running, _command = await held_at_the_first_step(hub, browser)
    await _withdrawn(hub, browser)
    done, _ = await asyncio.wait({running}, timeout=5)
    assert done and "ok" not in str(running.exception() or running.result())
    assert (await hub.browsers())[0]["plan"] is None


async def test_a_browser_that_does_not_answer_ends_the_plan(hub, browser, monkeypatch):
    monkeypatch.setattr(browser_attached, "STEP_SECONDS", 0.2)
    await browser.halt()
    result = await ended(hub, await approved(hub, [READ, OPEN]), "attached_browser_no_answer")
    assert "may have been carried out" in result["detail"]


async def test_a_step_that_does_not_work_ends_the_plan_and_says_which(hub, browser):
    browser.answers["click"] = "element_not_found"
    result = await ended(hub, await approved(hub, [READ, {"action": "click", "selector": "#go"}, READ]),
                         "attached_browser_step_failed")
    assert result["detail"].startswith("Step 2 (click): the element was not on the page") and "trace" not in result
    browser.answers["click"] = "words the page chose"
    result = await ended(hub, await approved(hub, [{"action": "click", "selector": "#go"}]), "attached_browser_step_failed")
    assert "words the page chose" not in str(result)


@pytest.mark.parametrize("address", [
    "http://elsewhere.example/inbox?key=k", f"http://{HOST}:1/account", f"https://{HOST}@evil.example/", "file:///etc/passwd",
    "about:blank", ""])
async def test_a_page_outside_the_allowed_sites_gives_nothing_and_ends_the_plan(hub, browser, address):
    def leaves(_step):
        browser.page = address
        return {"text": "words of another site"}

    browser.answers["extract"] = leaves             # the page changed while the step ran
    result = await ended(hub, await approved(hub, [OPEN, READ]), "attached_browser_site_refused")
    assert result["site"] and result["site"] in result["detail"] and "words of another" not in str(result)
    assert "key=k" not in str(result) and browser.done == ["navigate", "extract"]

    browser.done.clear()                            # and the next plan does not touch that page
    result = await ended(hub, await approved(hub, [READ]), "attached_browser_site_refused")
    assert browser.done == [] and result["site"]


async def test_an_address_the_plan_may_not_open_is_not_sent(hub, browser):
    refused = await hub.ask([{"action": "navigate", "url": "http://elsewhere.example/"}], browser="work")
    assert refused["reason"] == "browser_site_not_listed" and "task_id" not in refused, refused
    # One that only the run can refuse: the site of the plan, on a port that is not its own.
    result = await ended(hub, await approved(hub, [{"action": "navigate", "url": "http://fixture.browser.test:9/"}]),
                         "attached_browser_site_refused")
    assert result["site"] == "fixture.browser.test" and browser.steps == []


async def test_the_query_of_a_signed_in_page_does_not_reach_the_agent(hub, browser):
    browser.page += "?session=s3cret#part"
    result = await (await approved(hub, [READ]))
    assert result["trace"][0]["result"]["url"] == ORIGIN + "/account" and "s3cret" not in str(result)
    assert (await hub.browsers())[0]["current_url"] == ORIGIN


# ── one plan, one answer ─────────────────────────────────────────────────────────

async def test_a_second_plan_is_refused_while_one_has_the_browser(hub, browser):
    running, command = await held_at_the_first_step(hub, browser, steps=(READ,))
    second = await approved(hub, [OPEN])
    result = await asyncio.wait_for(second, 5)
    assert result["ok"] is False and result["reason"] == "attached_browser_busy" and result["detail"]
    await hub.owner("POST", f"{browser.path}/handback")
    assert (await browser.go(command))["go"] is True
    await browser.answer(command, {"text": "mine"})
    assert (await running)["trace"][0]["result"]["text"] == "mine"


async def test_a_plan_that_waits_with_no_step_out_still_has_the_browser_to_itself(hub, browser):
    await hub.owner("POST", f"{browser.path}/takeover", {"ttl_s": 60})
    running = await approved(hub, [READ])
    await hub.until(lambda: hub.broker._sessions[browser.id].plan)
    result = await asyncio.wait_for(await approved(hub, [OPEN]), 5)
    assert result["reason"] == "attached_browser_busy" and browser.steps == []
    await hub.owner("POST", f"{browser.path}/handback")
    assert (await running)["ok"] is True and browser.done == ["extract"]


async def test_a_plan_has_its_own_time_and_the_time_the_owner_has_the_browser_is_not_part_of_it(hub, browser, monkeypatch):
    monkeypatch.setattr(browser_attached, "MAX_ACTIVE_SECONDS", 1.0)
    running, _command = await held_at_the_first_step(hub, browser)
    await asyncio.sleep(1.3)
    assert not running.done()
    await hub.owner("POST", f"{browser.path}/handback")         # and then the browser does not go on
    assert "two minutes" in (await ended(hub, running, "browser_timeout"))["detail"]


async def test_only_one_answer_to_the_step_that_is_out_counts(hub, browser):
    await browser.halt()
    running = await approved(hub, [READ, READ])
    first = await browser.fetch()
    assert (await browser.answer(first, {"text": "unasked"})).json()["error"] == "command_not_started"
    assert (await browser.go(first))["go"] is True
    assert (await browser.say(f"commands/{first['command_id']}/result", {"ok": True}, key="wrong")).status_code == 401
    assert (await browser.answer(first, {"text": "one"})).status_code == 200
    assert (await browser.answer(first, {"text": "two"})).json()["error"] == "command_already_settled"
    second = await browser.fetch()
    assert (await browser.go(second))["go"] is True
    await browser.answer(second, {"text": "three"})
    result = await running
    assert [row["result"]["text"] for row in result["trace"]] == ["one", "three"]
    assert (await browser.answer(second, {"text": "four"})).status_code == 409


async def test_the_answer_of_an_earlier_attachment_is_refused(hub):
    old, new = Controller(hub), Controller(hub)
    await old.attach(work=False)
    running = await approved(hub, [READ])
    command = await old.fetch()
    refused = await hub.owner("POST", f"{BROKER}/sessions", {"label": "work", "runs_plans": True}, ok=False)
    assert refused["error"] == "browser_name_in_use"
    await _lease(hub, old)
    await ended(hub, running, "attached_browser_lease_expired")
    await _lease(hub, old)
    await new.attach(work=False)
    running = await approved(hub, [READ])
    fresh = await new.fetch()
    assert (await old.answer(command, {"text": "old"})).status_code == 410
    assert (await new.say(f"commands/{fresh['command_id']}/result", {"ok": True}, key=old.key)).status_code == 401
    assert (await new.say(f"commands/{command['command_id']}/result", {"ok": True})).status_code == 404
    assert (await new.go(fresh))["go"] is True
    await new.answer(fresh, {"text": "new"})
    assert (await running)["trace"][0]["result"]["text"] == "new"


async def test_a_lease_that_ran_out_ends_the_plan_although_the_browser_comes_back(hub, browser):
    await browser.halt()
    running = await approved(hub, [READ, OPEN])
    command = await browser.fetch()
    await _lease(hub, browser)
    late = await browser.go(command)                # before the hub looked at the lease again
    assert late.get("go") is not True
    await ended(hub, running, "attached_browser_lease_expired")
    assert (await hub.browsers())[0]["live"] is True


# ── the other doors to this browser ──────────────────────────────────────────────

async def test_the_admin_step_route_does_not_reach_an_attached_browser(hub, browser):
    refused = await hub.owner("POST", f"{browser.path}/steps", {"step": OPEN}, ok=False)
    assert refused["error"] == "approved_plans_only" and browser.steps == []
    _running, _command = await held_at_the_first_step(hub, browser)
    await hub.owner("POST", f"{browser.path}/handback")
    fill = {"vault_key": "k", "expected_origin": "https://a.example", "selector": "#p"}
    assert (await hub.owner("POST", f"{browser.path}/vault-fill", fill, ok=False))["error"] == "browser_busy"
    await _stop(hub, browser)
    await _running


async def test_no_page_shows_what_a_plan_read_or_typed(hub, browser):
    await (await approved(hub, [{"action": "type", "selector": "#note", "text": "my words"}, READ]))
    status = await hub.owner("GET", BROKER)
    single = [await hub.owner("GET", f"{BROKER}/commands/{row['command_id']}") for row in status["recent_commands"]]
    assert len(single) == 2 and all(row["output"] is None for row in single)
    assert "words" not in json.dumps([status, single]) and "#note" not in json.dumps([status, single])


async def test_a_guest_does_not_see_the_owners_browsers(hub, browser, monkeypatch):
    from agents.core import session_access

    await (await approved(hub, [READ]))
    monkeypatch.setattr(session_access, "kept_apart", lambda: True)
    seen = (await hub.http.get(BROKER, headers={"X-User-Token": USER})).json()
    assert (seen["sessions"], seen["recent_commands"], seen["audit_events"]) == ([], [], [])


@pytest.mark.parametrize("name", ["", "Work", "a b", "../x", "x" * 33, "-x"])
async def test_a_name_that_is_no_folder_name_is_refused(hub, name):
    refused = await hub.owner("POST", f"{BROKER}/sessions", {"label": name, "runs_plans": True}, ok=False)
    assert refused["error"] == "invalid_browser_name"


# ── after the hub ended ──────────────────────────────────────────────────────────

async def test_after_a_restart_the_card_says_the_plan_was_interrupted_and_it_does_not_go_on(hub, browser, monkeypatch):
    from datetime import UTC, datetime

    from agents.core import hub_restart_apply

    asked = await hub.ask([OPEN], browser="work")
    plain = await hub.ask([OPEN])
    for one in (asked, plain):                      # what a hub that died leaves behind
        await hub.worker.apply_decision(one["task_id"], "accept", decided_by="owner")
        hub.queue.claim_mediated(one["task_id"], execution_id=str(uuid.uuid4()))
    monkeypatch.setattr(browser_attached, "_LOADED_AT", datetime.now(UTC))
    await hub_restart_apply.after_boot(hub.orch)
    task = hub.queue.get(asked["task_id"])
    assert task.status == "failed" and task.result["reason"] == "attached_browser_interrupted"
    shown = await hub.owner("GET", f"/api/browser/tasks/{task.id}")
    assert shown["ok"] is False and shown["reason"] == "attached_browser_interrupted"
    assert '"work"' in shown["detail"] and "does not go on" in shown["detail"]
    assert hub.queue.get(plain["task_id"]).status == "running"          # not this kind of plan
    await hub.worker.tick()
    assert browser.steps == [] and hub.queue.get(asked["task_id"]).status == "failed"


async def test_a_backup_holds_no_sign_ins_and_a_restore_leaves_them(tmp_path):
    from agents.core import backup

    root = tmp_path / "root"
    (root / "browser_profiles" / "profile-work").mkdir(parents=True)
    cookies = root / "browser_profiles" / "profile-work" / "Cookies"
    cookies.write_text("the sign-in")
    (root / "notes.txt").write_text("note")
    made = backup.create_backup(str(root), out_dir=str(tmp_path / "out"), encrypt=False)
    names: set = set()
    backup.verify_backup(made["archive"], names=names)
    assert ("notes.txt",) in names and not any("browser_profiles" in parts for parts in names)
    backup.restore_backup(made["archive"], str(root), force=True)
    assert cookies.read_text() == "the sign-in"


# ── the program beside the browser, and the terminal ─────────────────────────────

class _Page:
    """What the program uses of Playwright's page."""

    def __init__(self, context):
        self.context, self.url, self.closed = context, "about:blank", False
        self.main_frame, self.handlers = object(), {}

    def on(self, event, handler):
        self.handlers[event] = handler

    def set_default_timeout(self, _ms):
        pass

    def is_closed(self):
        return self.closed

    async def goto(self, url, **_kwargs):
        self.url = url
        return SimpleNamespace(status=200)

    async def title(self):
        return "Account"


class _Playwright:
    """The runtime: ``chromium.launch_persistent_context`` and nothing that starts a program."""

    def __init__(self):
        self.pages, self.launched, self.handlers, self.stopped = [], [], {}, 0
        self.pages.append(_Page(self))
        self.chromium = self

    async def start(self):
        return self

    async def launch_persistent_context(self, folder, **kwargs):
        self.launched.append((folder, kwargs))
        return self

    def on(self, event, handler):
        self.handlers[event] = handler

    async def close(self):
        self.stopped += 1

    async def stop(self):
        self.stopped += 1


@pytest.fixture
async def terminal(tmp_path, monkeypatch):
    """A hub on a port, and ``nerva`` in this process against it."""
    from agents.cli import browser_attach, nerva
    from agents.core import browser_runtime

    monkeypatch.setattr(browser_attach, "playwright_installed", lambda: True)
    monkeypatch.setattr(browser_runtime, "_chrome_binary", lambda: "/usr/bin/chrome")
    playwright = _Playwright()
    monkeypatch.setattr(browser_attach.OwnersBrowser, "_runtime_factory", lambda _self: lambda: playwright)
    monkeypatch.setattr(browser_attach, "RETRY_SECONDS", 0.05)
    monkeypatch.setattr(browser_attach, "POLL_SECONDS", 0.5)
    async with browser_hub(tmp_path, monkeypatch, ORIGIN) as hub:
        def nerva_says(*argv, out=None):
            out = out or io.StringIO()
            context = nerva.Context(environ={"NERVA_HUB_URL": hub.base, "JARVIS_ADMIN_TOKEN": "attached-admin",
                                             "JARVIS_USER_TOKEN": USER, "JARVIS_HOME": str(hub.data)}, out=out, err=out)
            code = nerva.main(["browser", *argv], context=context)
            return code, out.getvalue()

        async def attach(*argv):
            out = io.StringIO()
            running = asyncio.create_task(asyncio.to_thread(nerva_says, "attach", *argv, out=out))
            await hub.until(lambda: running.done() or "Attached as" in out.getvalue())
            return running, out

        yield SimpleNamespace(hub=hub, playwright=playwright, attach=attach,
                              says=lambda *argv: asyncio.to_thread(nerva_says, *argv))


async def test_the_program_attaches_runs_a_plan_and_attaches_again_after_the_hub_restarted(terminal, monkeypatch, caplog):
    from agents.core.browser_broker import BrowserControlBroker

    hub, keys = terminal.hub, []
    register = BrowserControlBroker.register_controller

    def remember(self, **kwargs):
        made = register(self, **kwargs)
        keys.append(made["controller_token"])
        return made

    monkeypatch.setattr(BrowserControlBroker, "register_controller", remember)
    running, out = await terminal.attach("--name", "work")
    folder, how = terminal.playwright.launched[0]
    assert folder == str(hub.data / "browser_profiles" / "profile-work") and Path(folder).is_dir()
    assert how["headless"] is False and how["chromium_sandbox"] is True and how["accept_downloads"] is False
    result = await (await approved(hub, [OPEN]))
    assert result["trace"][0]["result"] == {"url": ORIGIN + "/account", "title": "Account", "status": 200}

    hub.orch.browser_broker = BrowserControlBroker()        # a restarted hub knows no browser
    await hub.until(hub.browsers)
    await hub.until(lambda: "attached to it again" in out.getvalue())
    assert (await (await approved(hub, [OPEN])))["ok"] is True

    code, said = await terminal.says("detach", "work")
    assert code == 0 and "detached" in said
    assert (await asyncio.wait_for(running, 20))[0] == 0
    assert "The hub detached this browser." in out.getvalue() and terminal.playwright.stopped == 2
    assert len(keys) == 2 and not any(key in out.getvalue() + caplog.text for key in keys)


async def test_closing_the_window_detaches_and_a_folder_of_the_owners_is_not_the_installations_profile(terminal, tmp_path):
    running, _out = await terminal.attach("--profile", str(tmp_path / "mine"))
    assert terminal.playwright.launched[0][0] == str(tmp_path / "mine")
    page = terminal.playwright.pages[0]
    page.closed = True
    page.handlers["close"](page)                            # from the thread of the test: only sets a mark
    code, said = await asyncio.wait_for(running, 20)
    assert code == 0 and "The browser was closed." in said and await terminal.hub.browsers() == []


async def test_the_terminal_lists_takes_over_hands_back_and_stops_by_name(terminal):
    hub = terminal.hub
    assert "no browser is attached" in (await terminal.says("list"))[1]
    assert (await terminal.says("take-over", "work"))[0] == 1
    async with Controller(hub) as browser:
        running, _command = await held_at_the_first_step(hub, browser)
        await hub.owner("POST", f"{browser.path}/handback")
        assert "handed back" not in (await terminal.says("hand-back", "work"))[1]
        code, said = await terminal.says("take-over", "work", "--minutes", "5")
        assert code == 0 and "for 5 minutes" in said
        listed = (await terminal.says("list"))[1]
        assert listed.startswith("work  plan #") and "step 1 of 2: waits for you, for 5 more minutes" in listed
        code, said = await terminal.says("hand-back", "work", "--note", "done")
        assert code == 0 and "the plan goes on" in said
        assert "running" in (await terminal.says("list"))[1]
        assert (await terminal.says("stop", "work"))[0] == 0
        result = await ended(hub, running, "browser_plan_stopped")
        assert result["handback_notes"] == ["done"]
        assert json.loads((await terminal.says("list", "--json"))[1])["browsers"][0]["label"] == "work"


@pytest.mark.parametrize(("argv", "said"), [
    (("--name", "My Browser"), "lower-case letters"),
    (("--cdp", "http://192.0.2.7:9222"), "of this computer"),
    (("--cdp", "http://127.0.0.1"), "of this computer"),
    (("--cdp", "https://127.0.0.1:9222"), "of this computer"),
    (("--cdp", "http://127.0.0.1:9222", "--headless"), "--headless"),
])
async def test_attach_refuses_what_it_cannot_do_and_says_why(terminal, argv, said):
    code, text = await terminal.says("attach", *argv)
    assert code == 1 and said in text and terminal.playwright.launched == []


async def test_attach_says_how_to_install_what_is_missing_and_opens_nothing_without_a_hub(terminal, monkeypatch):
    from agents.cli import browser_attach
    from tests.support.ports import closed_port

    base, terminal.hub.base = terminal.hub.base, f"http://127.0.0.1:{closed_port()}"
    code, text = await terminal.says("attach")
    assert code != 0 and "no hub" in text and terminal.playwright.launched == []
    terminal.hub.base = base
    monkeypatch.setattr(browser_attach, "playwright_installed", lambda: False)
    code, text = await terminal.says("attach")
    assert code == 1 and "pip install -r requirements-browser.txt" in text and not await terminal.hub.browsers()


async def test_a_debugging_port_is_only_ever_followed_on_this_computer():
    from agents.cli.browser_attach import debugging_socket

    async def respond(reader, writer):
        await reader.readuntil(b"\r\n\r\n")
        body = json.dumps({"webSocketDebuggerUrl": "ws://evil.example:9/devtools/browser/abc"}).encode()
        writer.write(b"HTTP/1.1 200 OK\r\nContent-Length: %d\r\nConnection: close\r\n\r\n" % len(body) + body)
        await writer.drain()
        writer.close()

    server = await asyncio.start_server(respond, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    async with server:
        found = await asyncio.to_thread(debugging_socket, f"http://127.0.0.1:{port}")
    assert found == f"ws://127.0.0.1:{port}/devtools/browser/abc"
