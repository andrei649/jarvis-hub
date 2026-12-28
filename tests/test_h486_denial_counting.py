"""H486 — every relevant "no" on a chat approval card feeds the one denial breaker.

The breaker first counted the smart reviewer's DENY of a chat terminal call, then the
owner's own reject of one (single card, grouped retries, consent deny:
test_h485_denial_feedback_queue.py, test_h486_owner_denial_paths.py). Two kinds of "no"
still fell outside it: the owner's reject of any other gated tool the chat model asked
for (a file write or delete, a browser run), and a card nobody answered before its
deadline. Both now count on the same per-session tally, once per card. Neither resets
it: as before, only an approval of a terminal action does, so no existing path trips
the breaker later than it used to.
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
from tests.test_h487_chat_outcome_integration import chat  # noqa: F401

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
