"""H675 — the review may use the intersection of what the owner grants it and what its
parents were offered.

tests/test_h675_review_parent_bound.py bounds a per-turn review by the agents that answered
the turn. This file pins the other operand and the other entrance:

* ``learning.review_tools`` is the owner's grant to the review. It can only admit a tool the
  parents had; taking a tool out refuses that leg; a name the review has no use for is
  refused where it is written and gives nothing where it is read;
* ``/refine`` has parents too: the agents that answered the conversation it reads.

Same hub as the first file (real orchestrator, reviewer, rings, ledger and approval queue);
the setting is written through the admin settings route and ``/refine`` runs as the command.
"""

from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

repo_root = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(repo_root))
sys.path.insert(0, str(repo_root / "agents"))

from agents.core import settings_db  # noqa: E402
from agents.core.commands import _refine  # noqa: E402
from agents.core.learning.review_policy import LEG_TOOLS  # noqa: E402
from tests.test_h443_review_loop import ADMIN, OWNER_WEB, _reply, _turn_context, hub  # noqa: E402,F401
from tests.test_h675_review_parent_bound import (  # noqa: E402
    NEW_SKILL,
    _agents,
    _answered_turn,
    _last,
    _skill_loader,
)

BOTH = sorted(LEG_TOOLS.values())


def _put(hub, value):
    return hub.client.put("/api/admin/settings/learning", json={"values": {"review_tools": value}}, headers=ADMIN)


def _grant(hub, value):
    reply = _put(hub, value)
    assert reply.status_code == 200, reply.text
    hub.orch.load_runtime_settings()


async def _command(hub, session, focus=""):
    """``/refine`` as the owner sends it: the reply the chat shows."""
    with _turn_context(OWNER_WEB, "web", session):
        return await _refine(SimpleNamespace(orch=hub.orch, args=focus, principal=OWNER_WEB))


async def _conversation(hub, session, *answers):
    """A watched conversation: one question per ``(agent id, contributors)`` answer."""
    with _turn_context(OWNER_WEB, "web", session):
        for number, (agent_id, contributors) in enumerate(answers):
            await hub.orch._settle_background_review(session)
            await hub.conv.add_turn(session, "user", f"question {number}", channel="web")
            await hub.conv.add_turn(session, "assistant", f"answer {number}", agent_id=agent_id,
                                    contributors=contributors)


# ── the owner's grant ─────────────────────────────────────────────────────────


@pytest.mark.parametrize("granted, parent, memory, skill", [
    (["memory", "skill_propose"], None, True, True),
    ([" memory ", "memory"], None, True, False),                    # stripped, named once
    (["skill_propose"], None, False, True),
    (["memory", "skill_propose"], ["memory"], True, False),         # the grant adds nothing
    (["skill_propose"], ["memory"], False, False),                  # nothing in common
])
async def test_a_review_uses_only_the_tools_both_the_owner_and_the_answering_agent_grant(
        hub, monkeypatch, granted, parent, memory, skill):
    _agents(hub, monkeypatch, helper=parent)
    made = _skill_loader(hub)
    _grant(hub, granted)
    hub.model.replies.append(_reply(user=["prefers green tea"], skills=NEW_SKILL))

    await _answered_turn(hub, monkeypatch, "I only drink green tea", "Noted.", responder="helper",
                         session="web-h675-grant")

    assert hub.living.user_core.list() == (["prefers green tea"] if memory else [])
    assert len(made) == (1 if skill else 0)
    refused = _last(hub)["scope"]["refused"]
    assert set(refused) == set(BOTH) - ({"memory"} if memory else set()) - ({"skill_propose"} if skill else set())


async def test_a_tool_the_owner_took_from_the_review_is_not_even_proposed_and_the_note_says_why(hub, monkeypatch):
    _agents(hub, monkeypatch, helper=None)
    _grant(hub, ["skill_propose"])
    _skill_loader(hub)
    hub.model.replies.append(_reply(user=["prefers green tea"], corrections=[{"original": "a", "corrected": "b"}]))

    await _answered_turn(hub, monkeypatch, "I only drink green tea", "Noted.", responder="helper",
                         session="web-h675-taken")

    assert hub.living.user_core.list() == [] and hub.store.list() == [] and hub.queue.list("pending") == []
    assert {"count": 2, "why": "learning.review_tools does not name memory; this review may use skill_propose"} \
        in _last(hub)["details"]["skipped"]


async def test_a_review_granted_no_tool_does_not_run(hub, monkeypatch):
    _agents(hub, monkeypatch, helper=None)
    _grant(hub, [])
    task = await _answered_turn(hub, monkeypatch, "I only drink green tea", "Noted.", responder="helper",
                                session="web-h675-none")
    assert task is None and hub.model.prompts == []

    reply = await _command(hub, "web-h675-none")
    assert hub.model.prompts == []
    assert "learning.review_tools" in reply and "memory" in reply and "skill_propose" in reply


@pytest.mark.parametrize("value", [["memory", "terminal_run"], ["*"], ["memory "], "memory", [7]])
def test_the_setting_refuses_a_tool_the_review_has_no_use_for(hub, value):
    if value == ["memory "]:                                          # a space is no other tool
        assert _put(hub, value).status_code == 200
        return
    before = settings_db.read_setting("learning", "review_tools")
    reply = _put(hub, value)
    assert reply.status_code in (400, 422) and "review_tools" in reply.text
    assert settings_db.read_setting("learning", "review_tools") == before == (True, ["memory", "skill_propose"])


@pytest.mark.parametrize("stored, memory", [
    (["memory", "terminal_run", "*"], True),       # restored or edited by hand: the rest gives nothing
    (["mem*", "skill_*"], None),                   # a pattern is not a name
    ("memory", None), ({"memory": True}, None), (["memory", 7], None),
])
async def test_a_stored_grant_introduces_nothing_and_a_malformed_one_grants_nothing(
        hub, monkeypatch, stored, memory):
    _agents(hub, monkeypatch, helper=None)
    made = _skill_loader(hub)
    hub.orch._runtime_settings["learning.review_tools"] = stored
    hub.model.replies.append(_reply(user=["prefers green tea"], skills=NEW_SKILL))
    task = await _answered_turn(hub, monkeypatch, "I only drink green tea", "Noted.", responder="helper",
                                session="web-h675-stored")
    assert made == []
    assert (task is not None) is bool(memory)
    assert hub.living.user_core.list() == (["prefers green tea"] if memory else [])
    if memory:
        refused = _last(hub)["scope"]["refused"]
        assert refused["terminal_run"] == refused["*"] == "the review has no use for it"


# ── /refine ───────────────────────────────────────────────────────────────────


@pytest.mark.parametrize("answers, memory, skill", [
    ([("jarvis", ["jarvis"])], True, True),
    ([("jarvis", ["jarvis"]), ("researcher", ["researcher"])], False, False),
    ([("jarvis", ["jarvis", "keeper"])], True, False),              # a synthesized reply
    ([("keeper", ["keeper"]), ("author", ["author"])], False, False),
    ([("jarvis", None)], False, False),       # who took part is not known: any agent may have
    ([("gone", ["gone"])], False, False),     # an agent that has since been removed
    ([("commands", None)], True, True),       # a command's reply is not in the review
])
async def test_refine_uses_only_what_every_agent_that_answered_was_offered(
        hub, monkeypatch, answers, memory, skill):
    _agents(hub, monkeypatch, jarvis=None, researcher=["web_*"], keeper=["memory"], author=["skill_*"])
    made = _skill_loader(hub)
    session = "web-h675-refine"
    if answers == [("commands", None)]:
        answers = [("jarvis", ["jarvis"]), *answers]
    await _conversation(hub, session, *answers)
    hub.model.replies.append(_reply(user=["prefers green tea"], skills=NEW_SKILL))

    reply = await _command(hub, session)

    assert hub.living.user_core.list() == (["prefers green tea"] if memory else [])
    assert [r["reason"] for r in hub.store.list()] == ([] if memory else ["memory_tool_withheld"])
    assert len(made) == (1 if skill else 0)
    assert ("1 skill change(s) found but not proposed" in reply) is not skill
    if not skill:
        assert "skill_propose" in reply and "nothing worth keeping" not in reply


async def test_refine_with_no_agent_lists_works_as_before_even_when_who_answered_is_not_recorded(hub, monkeypatch):
    _agents(hub, monkeypatch, jarvis=None, researcher=None)
    made = _skill_loader(hub)
    await _conversation(hub, "web-h675-plain", ("jarvis", None), ("gone", ["gone"]))
    hub.model.replies.append(_reply(user=["prefers green tea"], skills=NEW_SKILL))
    await _command(hub, "web-h675-plain")
    assert hub.living.user_core.list() == ["prefers green tea"] and len(made) == 1


async def test_refine_tells_the_owner_which_tool_they_took_from_the_review(hub, monkeypatch):
    _agents(hub, monkeypatch, jarvis=None)
    _grant(hub, ["skill_propose"])
    await _conversation(hub, "web-h675-told", ("jarvis", ["jarvis"]))
    hub.model.replies.append(_reply(user=["prefers green tea"]))
    reply = await _command(hub, "web-h675-told")
    assert "1 fact(s) or correction(s) found but not kept: learning.review_tools does not name memory" in reply
    assert hub.living.user_core.list() == [] and hub.store.list() == []


async def test_an_agent_whose_answers_the_review_does_not_read_does_not_bound_it(hub, monkeypatch):
    _agents(hub, monkeypatch, jarvis=None, researcher=["web_*"])
    session = "web-h675-old"
    await _conversation(hub, session, ("researcher", ["researcher"]))
    with _turn_context(OWNER_WEB, "web", session):
        for _ in range(8):                                            # past the snapshot's bound
            await hub.conv.add_turn(session, "user", "q" * 3000, channel="web")
            await hub.conv.add_turn(session, "assistant", "a" * 3000, agent_id="jarvis", contributors=["jarvis"])
    hub.model.replies.append(_reply(user=["prefers green tea"]))
    await _command(hub, session)
    assert "answer 0" not in hub.model.prompts[-1]
    assert hub.living.user_core.list() == ["prefers green tea"]


def test_the_grants_default_is_the_reviews_two_tools():
    row = next(r for r in settings_db.DEFAULTS if (r["category"], r["key"]) == ("learning", "review_tools"))
    assert sorted(row["value"]) == BOTH and row["kind"] == "tags"
