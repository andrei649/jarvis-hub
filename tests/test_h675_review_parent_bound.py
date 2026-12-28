"""H675 — the background review can do only what the turn it reviews could do.

Hermes's review fork runs under a runtime whitelist that can admit a tool only when the
parent agent already had it ("admit, never advertise"). Here the review is not a tool
loop: it has two legs, each standing for a tool (``review_policy.LEG_TOOLS``: memory
facts for ``memory``, skill proposals for ``skill_propose``). H443 bound each leg to what
the turn's posture was offered. This file pins the rest of the parent: the agents that
answered the turn. An agent's own ``tools:`` list (``agents.yaml``) narrows what its turn
is offered, so it narrows the review of that turn too:

* the review gets only the legs it has AND every answering agent was offered;
* a leg whose tool is absent from any answering agent is refused: the skill leg proposes
  nothing (and says why), the memory leg writes nothing on its own (the facts wait for
  the owner, ``memory_tool_withheld``);
* an agent's list only narrows: it never gives the review a leg the turn's posture or
  the job toolset scope withheld;
* a parent that cannot be read is nobody's: the turn is not reviewed.

Turns are completed through the orchestrator's own seam (``_complete_llm_turn``) on the
``hub`` fixture of tests/test_h443_review_loop.py (real orchestrator, reviewer, rings,
ledger, approval queue). Only the seam's bookkeeping that has nothing to do with the
review (checkpoints, logs, persona, cognition) is stubbed.
"""

from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

repo_root = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(repo_root))
sys.path.insert(0, str(repo_root / "agents"))

from agents.core.config import AgentConfig  # noqa: E402
from agents.core.job_toolsets import toolset_scope  # noqa: E402
from tests.test_h443_review_loop import (  # noqa: E402,F401
    OWNER_TELEGRAM,
    OWNER_WEB,
    _reply,
    _turn_context,
    hub,
)

NEW_SKILL = [{"kind": "new", "task": "deploy a static site", "steps": ["build", "ship"]}]
NOT_OFFERED_SKILLS = {"count": 1, "why": "the turn was not offered the skill tools"}


def _agents(hub, monkeypatch, **lists):
    """The hub's agents.yaml: one agent per keyword, its ``tools:`` list as given (None:
    no list, the posture alone)."""
    table = {}
    for agent_id, tools in lists.items():
        data = {"id": agent_id, "name": agent_id}
        if tools is not None:
            data["tools"] = tools
        table[agent_id] = AgentConfig(data)
    monkeypatch.setattr(hub.orch, "config", SimpleNamespace(agents=table), raising=False)


def _skill_loader(hub):
    made = []
    hub.orch.reviewer._skills = SimpleNamespace(
        skills={}, generate_skill=lambda *a, **k: made.append((a, k)) or "new-skill")
    return made


async def _answered_turn(hub, monkeypatch, user, assistant, *, responder, responses=None,
                         principal=OWNER_WEB, channel="web", session):
    """One turn answered by *responder* (and every agent in *responses*), completed through
    ``Orchestrator._complete_llm_turn`` in the turn's own context. Returns the review task,
    awaited, or None when no review was spawned."""
    orch = hub.orch

    async def _nothing(*args, **kwargs):
        return None

    for name in ("_maybe_micro_compact", "_maybe_checkpoint", "_record_living_memory_after_turn"):
        monkeypatch.setattr(orch, name, _nothing, raising=False)
    for name in ("_log_session", "_record_interactions", "_nudge_persona_after_turn", "_update_cognition"):
        monkeypatch.setattr(orch, name, lambda *a, **k: None, raising=False)
    monkeypatch.setattr(orch, "audit", SimpleNamespace(preview=lambda text, n: "", log=lambda event: None),
                        raising=False)
    with _turn_context(principal, channel, session):
        await orch._settle_background_review(session)               # the turn's first step
        await hub.conv.add_turn(session, "user", user)
        await orch._complete_llm_turn(
            text=user, intent=SimpleNamespace(context={}), plugin_data={},
            responses=responses if responses is not None else {responder: assistant},
            synthesized=assistant, responder_id=responder, route_name="", channel=channel,
            action_taken="h675", t_classify=0, t_route=0, t_plugin=0, t_synthesize=0)
        task = orch.__dict__.get("_review_tasks", {}).get(session)
    if task is not None:
        await task
    return task


def _last(hub):
    return hub.orch.reviewer.last_result


async def test_a_tool_absent_from_the_answering_agents_own_list_is_absent_from_its_review(hub, monkeypatch):
    _agents(hub, monkeypatch, researcher=["web_*", "session_search"])
    made = _skill_loader(hub)
    hub.model.replies.append(_reply(user=["prefers green tea"], skills=NEW_SKILL))

    task = await _answered_turn(hub, monkeypatch, "I only drink green tea; how do I deploy?", "Like this.",
                                responder="researcher", session="web-h675-a")

    assert task is not None and len(hub.model.prompts) == 1           # the turn was reviewed
    result = _last(hub)
    assert result["scope"]["memory_offered"] is False and result["scope"]["skills_offered"] is False
    # The skill leg is refused, and the pass says why.
    assert made == []
    assert NOT_OFFERED_SKILLS in result["details"]["skipped"]
    # The memory leg writes nothing on its own: the fact waits for the owner, marked.
    assert hub.living.user_core.list() == [] and hub.living.core.list() == []
    (record,) = hub.store.list()
    assert record["reason"] == "memory_tool_withheld" and record["session_id"] == "web-h675-a"
    assert [op["text"] for op in record["operations"]] == ["prefers green tea"]
    assert len(hub.queue.list("pending")) == 1
    # The owner's note names the withheld leg.
    assert result["actions"] == ["1 memory write proposed (pending approval: the turn was not offered the memory tool)"]


@pytest.mark.parametrize("tools, memory, skills", [
    (None, True, True),                                     # no list: the posture alone
    (["memory"], True, False),
    (["skill_*"], False, True),
    (["memory", "skill_propose", "file_write", "terminal_run"], True, True),
    ([], False, False),                                     # an empty list offers nothing
])
async def test_the_review_gets_only_the_legs_it_has_and_the_answering_agent_was_offered(
        hub, monkeypatch, tools, memory, skills):
    _agents(hub, monkeypatch, helper=tools)
    made = _skill_loader(hub)
    hub.model.replies.append(_reply(user=["prefers green tea"], skills=NEW_SKILL))

    await _answered_turn(hub, monkeypatch, "I only drink green tea", "Noted.", responder="helper",
                         session="web-h675-b")

    result = _last(hub)
    assert (result["scope"]["memory_offered"], result["scope"]["skills_offered"]) == (memory, skills)
    assert hub.living.user_core.list() == (["prefers green tea"] if memory else [])
    assert [r["reason"] for r in hub.store.list()] == ([] if memory else ["memory_tool_withheld"])
    assert len(made) == (1 if skills else 0)
    assert (NOT_OFFERED_SKILLS in result["details"]["skipped"]) is not skills


async def test_every_agent_that_answered_bounds_the_review(hub, monkeypatch):
    """A routed turn Jarvis synthesizes from several agents' answers: the review gets
    only what every one of them was offered."""
    _agents(hub, monkeypatch, jarvis=None, coder=["memory", "skill_*", "file_*"], researcher=["web_*"])
    made = _skill_loader(hub)
    hub.model.replies.append(_reply(user=["prefers green tea"], skills=NEW_SKILL))

    await _answered_turn(hub, monkeypatch, "compare these", "Combined answer.", responder="jarvis",
                         responses={"coder": "a", "researcher": "b"}, session="web-h675-c")

    result = _last(hub)
    assert result["scope"]["memory_offered"] is False and result["scope"]["skills_offered"] is False
    assert made == [] and hub.living.user_core.list() == []
    assert [r["reason"] for r in hub.store.list()] == ["memory_tool_withheld"]

    # Both answering agents offered both tools: both legs.
    hub.model.replies.append(_reply(user=["lives in Cluj"], skills=NEW_SKILL))
    await _answered_turn(hub, monkeypatch, "compare again", "Combined again.", responder="jarvis",
                         responses={"coder": "a", "jarvis": "b"}, session="web-h675-d")
    result = _last(hub)
    assert result["scope"]["memory_offered"] is True and result["scope"]["skills_offered"] is True
    assert hub.living.user_core.list() == ["lives in Cluj"] and len(made) == 1


async def test_an_agents_list_never_gives_the_review_what_the_turn_was_not_offered(hub, monkeypatch):
    _agents(hub, monkeypatch, wide=["*"])
    made = _skill_loader(hub)

    # A turn run inside a narrowed job toolset scope: the agent's "*" does not reopen it.
    hub.model.replies.append(_reply(user=["prefers green tea"], skills=NEW_SKILL))
    with toolset_scope(frozenset({"echo", "time"})):
        await _answered_turn(hub, monkeypatch, "again", "ok", responder="wide", session="web-h675-e")
    result = _last(hub)
    assert result["scope"]["memory_offered"] is False and result["scope"]["skills_offered"] is False
    assert made == [] and hub.living.user_core.list() == []

    # An owner message on an inbound channel: its posture withholds the memory tool.
    hub.model.replies.append(_reply(user=["lives in Cluj"]))
    await _answered_turn(hub, monkeypatch, "I live in Cluj", "Noted.", responder="wide",
                         principal=OWNER_TELEGRAM, channel="telegram", session="tg-h675")
    result = _last(hub)
    assert result["scope"]["memory_offered"] is False
    assert hub.living.user_core.list() == []
    assert all(r["reason"] != "write" for r in hub.store.list())


async def test_a_parent_that_cannot_be_read_is_not_reviewed(hub, monkeypatch):
    class _Unreadable:
        def get(self, agent_id):
            raise RuntimeError("agents.yaml could not be read")

    monkeypatch.setattr(hub.orch, "config", SimpleNamespace(agents=_Unreadable()), raising=False)
    hub.model.replies.append(_reply(user=["prefers green tea"]))

    task = await _answered_turn(hub, monkeypatch, "I only drink green tea", "Noted.", responder="jarvis",
                                session="web-h675-f")

    assert task is None and hub.model.prompts == []                    # no model call, no budget
    assert hub.orch.reviewer.status()["reviews_today"] == 0
    assert hub.living.user_core.list() == [] and hub.store.list() == []
