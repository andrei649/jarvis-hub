"""H486 — every relevant "no" on a chat approval card feeds the one denial breaker.

The breaker first counted the smart reviewer's DENY of a chat terminal call, then the
owner's own reject of one (single card, grouped retries, consent deny:
test_h485_denial_feedback_queue.py, test_h486_owner_denial_paths.py). Two kinds of "no"
still fell outside it: the owner's reject of any other gated tool the chat model asked
for (a file write or delete, a browser run), and a card nobody answered before its
deadline. Both now count on the same per-session tally, once per card. Neither resets
it: as before, only an approval of a terminal action does, so no existing path trips
the breaker later than it used to.

The cards of the media and speech tools, which have an intake of their own, and the tool
cards of the second store count too. And the count holds something: in the first turn after
the breaker trips nothing gated is queued, however the model rewords it; the owner's next
message lifts that for one more request.
"""
from __future__ import annotations

import hashlib
import hmac
import json
from datetime import UTC, datetime
from itertools import count

import pytest

from agents.core.approval_outcomes import (
    DENIAL_BREAKER_NOTICE,
    bind_approval_turn,
    close_approval_turn,
    open_approval_turn,
    render_chat_outcomes,
    tool_approval_scope,
)
from agents.core.autonomy import queue as module
from agents.core.autonomy.mediation import DetachedHMACSigner
from agents.core.autonomy.queue import TaskApprovalExpired, TaskQueue, TaskQueueError, TaskStatus
from agents.core.autonomy.smart_approvals import SmartApprovalResult
from agents.core.commands import Principal
from agents.core.llm.tool_protocol import ToolCall, ToolTurn
from agents.core.orchestrator import bind_turn_principal, reset_turn_principal
from tests.test_cloud_image import cloud  # noqa: F401
from tests.test_cloud_image_tool import tool as image_hub  # noqa: F401
from tests.test_h277_video_analysis import rig as video_analysis  # noqa: F401
from tests.test_h300_tool_outcome_reconcile import rig as speech  # noqa: F401
from tests.test_h487_chat_outcome_integration import chat  # noqa: F401
from tests.test_hermes_video_generation import video as video_studio  # noqa: F401
from tests.test_interrupted_reply import hub  # noqa: F401

DEADLINE = datetime(2030, 1, 2, 12, tzinfo=UTC)
_ARGS = {
    "terminal_run": lambda n: {"target": "dev", "command": f"printf {n}"},
    "file_write": lambda n: {"path": f"notes/{n}.md", "content": "synthetic"},
    "file_delete": lambda n: {"path": f"notes/{n}.md"},
    "browser_run": lambda n: {"url": f"https://example.invalid/{n}"},
}
_SERIAL = count(1)


def _deny(count_, breaker=False):
    return {"decision": "deny", "consecutive_denials": count_, "breaker": breaker}


def _signer():
    key = b"h486-denial-counting-test-key"
    return DetachedHMACSigner(lambda payload: hmac.new(key, payload, hashlib.sha256).hexdigest())


@pytest.fixture
def queue(tmp_path, monkeypatch):
    monkeypatch.delenv("JARVIS_SMART_DENIAL_BREAKER_THRESHOLD", raising=False)
    value = TaskQueue(str(tmp_path / "tasks.db"), mediation_signer=_signer()).initialize()
    yield value
    value.close()


def _turn(session="s"):
    return open_approval_turn(
        session_id=session, session_instance="i", principal=Principal(channel="web", admin=True),
        session_is_live=lambda _session, _instance: True,
    )


def _ask(queue, tool="terminal_run", *, deadline=None, session="s", bound=True, block=True):
    """One gated call a chat model made: a waiting card, optionally with a deadline."""
    def create():
        task_id = queue.enqueue(
            "jarvis", f"toolrpc.{tool}", f"Tool '{tool}' via RPC",
            payload={"tool": tool, "target": tool, "args": _ARGS[tool](next(_SERIAL))},
            risk_tier=3, autonomy_level="ask",
            approval_deadline_at=deadline.isoformat() if deadline else None,
        )
        if block:
            queue.transition(task_id, TaskStatus.BLOCKED, decided_by="policy",
                             decision="needs-approval")
        return task_id

    if not bound:
        return create()
    context = _turn(session)
    token = bind_approval_turn(context)
    try:
        with tool_approval_scope(tool):
            return create()
    finally:
        close_approval_turn(context, token)


def _reject(queue, task_id):
    queue.transition(task_id, TaskStatus.REJECTED, decided_by="web", decision="reject",
                     human_reason="not this")


def _approve(queue, task_id):
    queue.transition(task_id, TaskStatus.APPROVED, decided_by="web", decision="accept",
                     human_reason=None)


def _expire(queue):
    return [task.id for task in queue.expire_pending_approvals(now=DEADLINE).tasks]


def _tally(queue, session="s"):
    return [row[0] for row in queue._conn.execute(
        "SELECT consecutive_denials FROM chat_guardian_denial_tallies WHERE session_id=?",
        (session,))]


def _observed(queue, session="s"):
    return sorted(queue.chat_outcome_snapshot(_turn(session)), key=lambda item: item["task_id"])


def _guardians(queue):
    return [item.get("guardian") for item in _observed(queue)]


# ── the owner's reject of any gated tool the chat model asked for ──────────────

@pytest.mark.parametrize("tool", ["file_write", "file_delete", "browser_run"])
def test_an_owner_reject_of_any_chat_gated_tool_counts_and_trips_the_breaker(queue, tool):
    for expected in (1, 2, 3):
        _reject(queue, _ask(queue, tool))
        assert _tally(queue) == [expected]
    items = _observed(queue)
    assert [(item["tool"], item["outcome"]) for item in items] == [(tool, "rejected")] * 3
    assert [item["guardian"] for item in items] == [_deny(1), _deny(2), _deny(3, True)]
    assert DENIAL_BREAKER_NOTICE in render_chat_outcomes(items)[0]


# ── a card nobody answered before its deadline ─────────────────────────────────

def test_a_card_that_expires_unanswered_counts_once(queue):
    task_id = _ask(queue, "terminal_run", deadline=DEADLINE)
    assert _tally(queue) == []
    assert _expire(queue) == [task_id]
    assert _tally(queue) == [1]
    # Expiry is terminal: a later scan finds nothing to expire and counts nothing.
    assert _expire(queue) == []
    assert _tally(queue) == [1]
    item, = _observed(queue)
    assert item["outcome"] == "expired_unanswered" and "decision" not in item
    assert item["guardian"] == _deny(1)


def test_cards_expiring_in_one_scan_count_once_each_and_the_notice_names_silence(queue):
    ids = [_ask(queue, tool, deadline=DEADLINE)
           for tool in ("terminal_run", "file_write", "browser_run")]
    assert _expire(queue) == ids
    assert _tally(queue) == [3]
    items = _observed(queue)
    assert [item["guardian"] for item in items] == [_deny(1), _deny(2), _deny(3, True)]
    block = render_chat_outcomes(items)[0]
    assert DENIAL_BREAKER_NOTICE in block and "unanswered" in DENIAL_BREAKER_NOTICE


@pytest.mark.parametrize("status,decision", [(TaskStatus.REJECTED, "reject"),
                                             (TaskStatus.APPROVED, "accept")])
def test_a_decision_after_the_deadline_counts_the_expiry_once_and_never_resets(
        queue, monkeypatch, status, decision):
    _reject(queue, _ask(queue, "terminal_run"))
    late = _ask(queue, "file_write", deadline=DEADLINE)
    monkeypatch.setattr(module, "_approval_now",
                        lambda now=None: now if now is not None else DEADLINE)
    with pytest.raises(TaskApprovalExpired):
        queue.transition(late, status, decided_by="web", decision=decision, human_reason=None)
    assert queue.get(late).status == "expired"
    assert _tally(queue) == [2]
    with pytest.raises(TaskQueueError):
        queue.transition(late, status, decided_by="web", decision=decision, human_reason=None)
    assert _tally(queue) == [2]
    assert _guardians(queue) == [_deny(1), _deny(2)]


def test_a_reviewer_denial_that_then_expires_is_one_event(queue):
    task_id = _ask(queue, "terminal_run", deadline=DEADLINE)
    digest = queue.approval_snapshot_digest(queue.get(task_id))
    verdict = SmartApprovalResult(verdict="deny", policy_revision="a" * 64,
                                  judge_revision="b" * 64, judge={"model": "test-guardian"},
                                  at=1_000_000.0)
    assert queue.store_smart_terminal_judgement(
        task_id, digest, verdict, check=lambda: True)[0]["decision"] == "deny"
    assert _tally(queue) == [1]
    assert _expire(queue) == [task_id]
    assert _tally(queue) == [1]
    # The counted event stays visible on the expired card instead of vanishing.
    item, = _observed(queue)
    assert item["outcome"] == "expired_unanswered" and item["guardian"] == _deny(1)


# ── one tally, and what stays off it ───────────────────────────────────────────

def test_every_kind_of_no_shares_one_tally_in_order(queue):
    _reject(queue, _ask(queue, "terminal_run"))
    _reject(queue, _ask(queue, "file_write"))
    _ask(queue, "browser_run", deadline=DEADLINE)
    assert len(_expire(queue)) == 1
    assert _tally(queue) == [3]
    items = _observed(queue)
    assert [(item["tool"], item["outcome"]) for item in items] == [
        ("terminal_run", "rejected"), ("file_write", "rejected"),
        ("browser_run", "expired_unanswered")]
    assert [item["guardian"] for item in items] == [_deny(1), _deny(2), _deny(3, True)]


def test_unbound_unshown_and_deferred_cards_stay_off_and_sessions_stay_apart(queue):
    _reject(queue, _ask(queue, "file_write", bound=False))
    _ask(queue, "file_write", bound=False, deadline=DEADLINE)
    _ask(queue, "file_write", deadline=DEADLINE, block=False)   # never reached the owner
    deferred = _ask(queue, "file_write")
    queue.transition(deferred, TaskStatus.DEFERRED, decided_by="web", decision="defer",
                     human_reason=None)
    assert len(_expire(queue)) == 2
    assert _tally(queue) == []
    _ask(queue, "file_write", deadline=DEADLINE, session="other")
    assert len(_expire(queue)) == 1
    assert _tally(queue) == [] and _tally(queue, "other") == [1]
    assert all("guardian" not in item for item in _observed(queue))


def test_only_a_terminal_approval_resets_the_tally(queue):
    _reject(queue, _ask(queue, "file_write"))
    _ask(queue, "terminal_run", deadline=DEADLINE)
    _expire(queue)
    assert _tally(queue) == [2]
    # Approving another tool's card is not a reset: the breaker never trips later
    # than it did before these denials were counted.
    _approve(queue, _ask(queue, "file_write"))
    assert _tally(queue) == [2]
    _reject(queue, _ask(queue, "browser_run"))
    assert _tally(queue) == [3]
    assert [guardian for guardian in _guardians(queue) if guardian] == [
        _deny(1), _deny(2), _deny(3, True)]
    _approve(queue, _ask(queue, "terminal_run"))
    assert _tally(queue) == []
    _reject(queue, _ask(queue, "file_delete"))
    assert _tally(queue) == [1]


def test_the_threshold_setting_governs_the_new_counts(queue, monkeypatch):
    monkeypatch.setenv("JARVIS_SMART_DENIAL_BREAKER_THRESHOLD", "2")
    _reject(queue, _ask(queue, "file_write"))
    _ask(queue, "file_write", deadline=DEADLINE)
    _expire(queue)
    assert _guardians(queue) == [_deny(1), _deny(2, True)]
    monkeypatch.setenv("JARVIS_SMART_DENIAL_BREAKER_THRESHOLD", "0")
    assert _guardians(queue) == [_deny(1), _deny(2)]


# ── the real chat turn: a non-terminal gated tool the owner keeps refusing ─────

async def test_three_owner_rejections_of_a_non_terminal_tool_warn_the_next_turn(  # noqa: F811
        chat, monkeypatch):
    monkeypatch.delenv("JARVIS_SMART_DENIAL_BREAKER_THRESHOLD", raising=False)
    principal = bind_turn_principal(Principal(channel="web", admin=True))
    try:
        for n in range(3):
            args = {"to": "synthetic@example.invalid", "body": f"attempt {n}"}
            chat.backend.turns.append(ToolTurn(tool_calls=(ToolCall(
                id=f"mail-{n}", name="send_mail", raw_arguments=json.dumps(args),
                arguments=args),)))
            await chat.orch.handle_input("send the mail", channel="web", session_id="s")
            blocked = [task for task in chat.q.list() if task.status == "blocked"]
            assert len(blocked) == 1
            await chat.worker.apply_decision(blocked[0].id, "reject", decided_by="owner",
                                             reason="do not send this")
        chat.backend.turns.append(ToolTurn(content="The owner refused; I will stop."))
        await chat.orch.handle_input("what happened?", channel="web", session_id="s")
        prompt = str(chat.backend.calls[-1]["messages"])
        assert "STOP attempting variations" in prompt
        assert '"consecutive_denials":3' in prompt and '"breaker":true' in prompt
        assert "do not send this" in prompt and "Do not replay" in prompt
        assert len(chat.q.list()) == 3 and chat.executed == []
    finally:
        reset_turn_principal(principal)


# ── tools whose card comes from an intake of their own ─────────────────────────

def _image(request):
    made, tools = request.getfixturevalue("cloud"), request.getfixturevalue("image_hub")
    return (tools.server, made.queue, made.worker, made.requests, "image_generate",
            lambda n: {"cloud": True, "prompt": f"square {n}", "backend": "openai", "quality": "low"})


def _video(request):
    from agents.core.creative.video_generation import register_video_tool
    from agents.core.tool_rpc import ToolRPCServer

    made = request.getfixturevalue("video_studio")
    server = ToolRPCServer(enqueue=made.worker.govern_enqueue)
    register_video_tool(server, lambda: made.runtime, lambda: None)
    return server, made.queue, made.worker, made.requests, "video_generate", lambda n: {"prompt": f"a cat {n}"}


def _video_analysis(request):
    made = request.getfixturevalue("video_analysis")
    return (made.orch.tool_rpc, made.queue, made.worker, made.requests, "video_analyze",
            lambda n: {"video_url": str(made.source), "question": f"What happens at {n}?"})


@pytest.mark.parametrize("built", [_image, _video, _video_analysis],
                         ids=["image_generate", "video_generate", "video_analyze"])
async def test_a_rejected_media_card_counts_like_any_other(built, request, monkeypatch):
    monkeypatch.delenv("JARVIS_SMART_DENIAL_BREAKER_THRESHOLD", raising=False)
    await _three_rejections_count(*built(request))


async def test_a_rejected_speech_card_counts_like_any_other(speech, monkeypatch):  # noqa: F811
    monkeypatch.delenv("JARVIS_SMART_DENIAL_BREAKER_THRESHOLD", raising=False)
    await _three_rejections_count(speech.server, speech.orch.autonomy_queue, speech.worker, speech.executed,
                                  "speak", lambda n: {"text": f"Dinner {n}", "target": "kitchen"})


async def _three_rejections_count(server, tasks, worker, sent, name, args):
    for n in (1, 2, 3):
        context = _turn()
        token = bind_approval_turn(context)
        try:
            answer = await server.handle({"tool": name, "args": args(n)}, actor="jarvis")
        finally:
            close_approval_turn(context, token)
        assert answer["reason"] == "approval_required", answer
        await worker.apply_decision(answer["task_id"], "reject", decided_by="owner")
        assert _tally(tasks) == [n]
        with pytest.raises(TaskQueueError):          # a second no to the same card is no second event
            await worker.apply_decision(answer["task_id"], "reject", decided_by="owner")
        assert _tally(tasks) == [n]
    assert [(item["tool"], item["guardian"]) for item in _observed(tasks)] == [
        (name, _deny(1)), (name, _deny(2)), (name, _deny(3, True))]
    assert list(sent) == []                          # and nothing was paid for, watched or said


def test_a_refused_or_unanswered_tool_card_counts_once_and_a_servers_question_does_not(queue, tmp_path):
    from types import SimpleNamespace

    from agents.core.autonomy.action_approvals import ActionApprovalQueue
    from agents.core.autonomy.approval_contract import wire_denial_count

    cards = ActionApprovalQueue(tmp_path / "cards.json")
    wire_denial_count(SimpleNamespace(action_approvals=cards, autonomy_queue=queue))

    def ask(tool="skill.create", agent="jarvis", *, bound=True):
        context = _turn() if bound else None
        token = bind_approval_turn(context)
        try:
            return cards.request({"tool": tool, "args": {"n": next(_SERIAL)}, "agent": agent})["id"]
        finally:
            close_approval_turn(context, token)

    refused = ask()
    cards.decide(refused, False, by="owner")
    cards.decide(refused, False, by="owner")
    assert _tally(queue) == [1]
    late = ask("browser.click")
    cards._items[late]["expires_at"] = 0.0
    assert cards.expire_due() == [late] and cards.expire_due() == []
    cards.decide(late, False, by="owner")
    assert _tally(queue) == [2]
    # None of these is a "no" to something this conversation's model asked for.
    cards.decide(ask("mcp.elicitation", "mcp:notes"), False, by="owner")
    cards.decide(ask(bound=False), False, by="owner")
    cards.decide(ask(), False, by="system")
    cards.decide(ask(), True, by="owner")
    assert _tally(queue) == [2]
    _reject(queue, _ask(queue, "file_write"))        # one tally over both stores
    assert _tally(queue) == [3]


# ── what the tripped breaker holds ─────────────────────────────────────────────

def _wants(n):
    args = {"to": "synthetic@example.invalid", "body": f"attempt {n}"}
    return ToolTurn(tool_calls=(ToolCall(id=f"mail-{n}", name="send_mail", raw_arguments=json.dumps(args),
                                         arguments=args),))


async def _refuse_the_one_card(chat):  # noqa: F811
    blocked, = (task for task in chat.q.list() if task.status == "blocked")
    await chat.worker.apply_decision(blocked.id, "reject", decided_by="owner")


@pytest.mark.parametrize("stream", [False, True])
async def test_a_tripped_breaker_queues_no_more_cards_until_the_owner_speaks_again(  # noqa: F811
        chat, monkeypatch, stream):
    monkeypatch.delenv("JARVIS_SMART_DENIAL_BREAKER_THRESHOLD", raising=False)
    say = chat.orch.handle_input_stream if stream else chat.orch.handle_input
    principal = bind_turn_principal(Principal(channel="web", admin=True))
    try:
        for n in range(3):
            chat.backend.turns.append(_wants(n))
            await say("send the mail", channel="web", session_id="s")
            await _refuse_the_one_card(chat)
        # The model ignores the notice and asks for the same thing in other words.
        chat.backend.turns += [_wants(3), ToolTurn(content="You refused this three times. What should I do?")]
        reply = await say("continue", channel="web", session_id="s")
        assert "What should I do?" in reply
        assert len(chat.q.list()) == 3 and _tally(chat.q) == [3]
        answer = json.loads(chat.backend.calls[-1]["messages"][-1]["content"])
        assert (answer["reason"], answer["guardian"]) == ("guardian_denied", _deny(3, True))
        assert "Nothing was queued" in answer["notice"] and "next message lets you ask again" in answer["notice"]
        assert chat.backend.calls[-1]["tools"] == []      # and no other wording can be tried this turn
        # The owner answers: one more request may be put to them, and only one.
        chat.backend.turns.append(_wants(4))
        await say("yes, try once more", channel="web", session_id="s")
        assert len(chat.q.list()) == 4
        await _refuse_the_one_card(chat)
        chat.backend.turns += [_wants(5), ToolTurn(content="Refused again. I will wait for you.")]
        await say("and?", channel="web", session_id="s")
        assert len(chat.q.list()) == 4 and _tally(chat.q) == [4]
        assert chat.executed == []
    finally:
        reset_turn_principal(principal)


async def test_a_command_the_owner_types_is_not_held_and_a_turn_that_heard_the_notice_took_the_hold(  # noqa: F811
        chat, monkeypatch):
    from types import SimpleNamespace

    from agents.core import settings_db
    from agents.core.commands import build_default_registry

    monkeypatch.setattr(settings_db, "get_value", lambda category, key, default=None: (
        {"up": {"type": "exec", "command": "uptime"}} if key == "quick_commands" else default))
    monkeypatch.delenv("JARVIS_SMART_DENIAL_BREAKER_THRESHOLD", raising=False)
    principal = bind_turn_principal(Principal(channel="web", admin=True))
    try:
        for n in range(3):
            chat.backend.turns.append(_wants(n))
            await chat.orch.handle_input("send the mail", channel="web", session_id="s")
            await _refuse_the_one_card(chat)
        chat.server.register_tool("terminal_run", lambda args: pytest.fail("nothing was approved"), gated=True)
        context = open_approval_turn(
            session_id="s", session_instance=chat.cp.clock_snapshot("s").instance_id,
            principal=Principal(channel="web", admin=True), session_is_live=lambda *_: True,
            denial_stop=chat.q.chat_denial_stop)
        token = bind_approval_turn(context)
        try:
            answer = await chat.server.handle({"tool": "terminal_run", "args": {"command": "ls"}}, actor="jarvis")
            assert answer["reason"] == "guardian_denied"
            typed = await build_default_registry().dispatch(
                "/up", orch=SimpleNamespace(tool_rpc=chat.server), principal=Principal(channel="web", admin=True))
        finally:
            close_approval_turn(context, token)
        assert typed.status == "queued", typed        # the owner typed it; the model did not ask
        card, = chat.q.list(status="blocked")
        chat.q.transition(card.id, TaskStatus.DEFERRED, decided_by="web", decision="defer", human_reason=None)
        # The model heard the notice and only spoke; the owner's next message has its one request.
        chat.q._denial_holds.clear()
        chat.backend.turns.append(ToolTurn(content="You refused this. What should I do?"))
        await chat.orch.handle_input("hm", channel="web", session_id="s")
        chat.backend.turns.append(_wants(7))
        reply = await chat.orch.handle_input("send it to me instead", channel="web", session_id="s")
        assert "approval" in reply and len(chat.q.list(status="blocked")) == 1
    finally:
        reset_turn_principal(principal)


def _held(queue, context):
    return queue.chat_denial_stop(context)


def test_the_hold_is_one_turn_of_one_conversation_and_follows_the_tally(queue, monkeypatch):
    for tool in ("file_write", "browser_run", "terminal_run"):
        assert _held(queue, _turn()) is None
        _reject(queue, _ask(queue, tool))
    first = _turn()
    assert _held(queue, _turn("other")) is None
    assert _held(queue, first) == _held(queue, first) == _deny(3, True)
    second = _turn()
    assert _held(queue, second) is None and _held(queue, first) == _deny(3, True)
    # A "no" that lands while a later turn runs holds that turn from then on.
    _reject(queue, _ask(queue, "file_delete"))
    assert _held(queue, second) == _deny(4, True) and _held(queue, _turn()) is None
    # A terminal approval still resets the tally, and with it the hold.
    _reject(queue, _ask(queue, "file_delete"))
    _approve(queue, _ask(queue, "terminal_run"))
    assert _held(queue, _turn()) is None
    monkeypatch.setenv("JARVIS_SMART_DENIAL_BREAKER_THRESHOLD", "1")
    _reject(queue, _ask(queue, "file_write"))
    monkeypatch.setenv("JARVIS_SMART_DENIAL_BREAKER_THRESHOLD", "0")
    assert _held(queue, _turn()) is None              # the owner's off switch
    monkeypatch.setenv("JARVIS_SMART_DENIAL_BREAKER_THRESHOLD", "1")
    closed = _turn()
    closed._lifetime.closed = True
    assert _held(queue, closed) is None and _held(queue, _turn()) == _deny(1, True)


@pytest.mark.parametrize("tool", ["skill_propose", "propose_job"])
async def test_a_held_turn_cannot_put_a_proposal_to_the_owner_either(chat, monkeypatch, tool):  # noqa: F811
    """These run ungated because they only propose, and what they propose waits for the owner."""
    from agents.core import job_proposal_tool
    from agents.core.skills import tools as skill_tools

    assert tool in (skill_tools.TOOL_PROPOSE, job_proposal_tool.TOOL_NAME)
    monkeypatch.delenv("JARVIS_SMART_DENIAL_BREAKER_THRESHOLD", raising=False)
    proposed = []
    chat.server.register_tool(tool, lambda args: proposed.append(args) or {"ok": True}, gated=False)
    chat.server.register_tool("look", lambda args: {"seen": True}, gated=False)
    for _ in range(3):
        _reject(chat.q, _ask(chat.q, "file_write"))
    answers = []
    for _turn_number in range(2):
        context = open_approval_turn(
            session_id="s", session_instance="i", principal=Principal(channel="web", admin=True),
            session_is_live=lambda *_: True, denial_stop=chat.q.chat_denial_stop)
        token = bind_approval_turn(context)
        try:
            answers.append(await chat.server.handle({"tool": tool, "args": {}}, actor="jarvis"))
            assert (await chat.server.handle({"tool": "look", "args": {}}, actor="jarvis"))["ok"] is True
        finally:
            close_approval_turn(context, token)
    held, after = answers
    assert (held["ok"], held["reason"], held["guardian"]) == (False, "guardian_denied", _deny(3, True))
    assert after["ok"] is True and proposed == [{}]      # the owner's next message lifts it
