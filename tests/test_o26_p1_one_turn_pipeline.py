"""O26-P1.1 — chat and stream share the same LLM-turn pipeline seams."""

import asyncio
import contextvars
import os
import re
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
import pytest_asyncio

repo_root = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(repo_root))
sys.path.insert(0, str(repo_root / "agents"))
sys.path.insert(0, str(repo_root / "tests"))

from golden_harness import make_golden_orchestrator  # noqa: E402

from agents.core import orchestrator as orchestrator_module  # noqa: E402
from agents.core import session_commands, session_runtime, turn_runtime  # noqa: E402
from agents.core.commands import Principal  # noqa: E402
from agents.core.conversation_clock import CompactionClockRefused  # noqa: E402
from agents.core.foreign_history import ForeignHistoryRefused  # noqa: E402
from agents.core.llm.data_handling import DataHandlingRefused  # noqa: E402
from agents.core.llm.hybrid_router import RuntimeChoiceRefused  # noqa: E402
from agents.core.orchestrator import (  # noqa: E402
    Orchestrator,
    bind_turn_principal,
    reset_turn_principal,
)
from agents.core.security.recall_taint import mark_turn_recall_tainted  # noqa: E402
from agents.core.session_continuation import ContinuationRefused  # noqa: E402
from agents.core.turn_outcome import open_turn_outcome, reset_turn_outcome  # noqa: E402
from agents.core.turn_stops import turn_stops_scope  # noqa: E402

TURN = "Andrei Popescu lives in Bucharest and works at Innoveo."


def _enable_affect(orch) -> None:
    orch._runtime_settings.update({
        "cognition.enabled": True,
        "cognition.affect_enabled": True,
    })


@pytest.mark.parametrize("mode", ["plain", "stream"])
async def test_prompt_blocks_match_across_chat_modes(monkeypatch, tmp_path, mode):
    """Persona + runtime truth belong to the one turn prompt, not one surface."""
    orch, fake = await make_golden_orchestrator(monkeypatch, tmp_path)
    _enable_affect(orch)
    sid = await orch.memory.new_session(f"o26_p1_prompt_{mode}")

    if mode == "plain":
        await orch.handle_input(TURN, channel="web", session_id=sid)
    else:
        await orch.handle_input_stream(
            TURN, channel="web", on_token=lambda _t: None, session_id=sid)

    prompt = fake.calls[-1]["prompt"]
    assert "[persona]" in prompt
    assert "System runtime (ground truth" in prompt
    assert "LLM backend: fake-local" in prompt


async def test_completed_llm_turn_nudges_persona_affect(monkeypatch, tmp_path):
    orch, _fake = await make_golden_orchestrator(monkeypatch, tmp_path)
    _enable_affect(orch)
    sid = await orch.memory.new_session("o26_p1_persona_nudge")
    persona = orch.cognition.module("persona")

    before = persona.affect("jarvis")
    await orch.handle_input(TURN, channel="web", session_id=sid)
    after = persona.affect("jarvis")

    assert after != before
    assert after["arousal"] > before["arousal"]


async def _both_chats(orch, fake):
    """What the model was asked by one plain and one streamed turn."""
    asked = {}
    for mode in ("plain", "stream"):
        sid = await orch.memory.new_session(f"aud13_{mode}")
        if mode == "plain":
            await orch.handle_input(TURN, channel="web", session_id=sid)
        else:
            await orch.handle_input_stream(TURN, channel="web", on_token=lambda _t: None, session_id=sid)
        asked[mode] = fake.calls[-1]
    return asked


async def test_the_prompt_context_and_default_model_have_one_copy_that_both_chat_modes_use(
        monkeypatch, tmp_path):
    """AUD-13: what PromptBuilder answers is what the orchestrator, the agent, the plain chat
    and the streamed chat all use."""
    from agents.core.prompt_builder import PromptBuilder

    orch, fake = await make_golden_orchestrator(monkeypatch, tmp_path)
    context = {"skills": [{"skill": "marker", "command": "/marker", "description": "one copy only"}]}
    monkeypatch.setattr(PromptBuilder, "prompt_context", lambda *_a: context)
    monkeypatch.setattr(PromptBuilder, "agent_default_model", lambda *_a: "marker-model")
    # A router that names no model leaves the agent's default standing.
    monkeypatch.setattr(orch.llm_router, "select_backend", lambda *_a, **_k: (fake, "", "local"))

    jarvis = orch.agents["jarvis"]
    assert orch._prompt_context(jarvis, {}) is context
    assert orch._agent_default_model("jarvis", jarvis) == "marker-model"
    assert jarvis.default_model() == "marker-model"
    asked = await _both_chats(orch, fake)
    for mode, call in asked.items():
        assert "/marker: one copy only" in call["prompt"], mode
        assert call["model"] == "marker-model", mode


async def test_the_default_model_follows_the_row_the_shared_default_and_howards_own_rule():
    from types import SimpleNamespace

    from agents.core.llm.model_config import DEFAULT_AGENT_MODEL
    from agents.core.prompt_builder import PromptBuilder

    router = SimpleNamespace(get_howard_model=lambda: "howards-own")
    orch = SimpleNamespace(llm_router=router)
    model = PromptBuilder.agent_default_model
    assert model(orch, "friday", SimpleNamespace(config={"model": "named-in-the-row"})) == "named-in-the-row"
    assert model(orch, "friday", SimpleNamespace(config=None)) == DEFAULT_AGENT_MODEL
    assert model(orch, "friday", None) == DEFAULT_AGENT_MODEL
    assert model(orch, "howard", SimpleNamespace(config={"model": "named-in-the-row"})) == "howards-own"
    # The router the agent was built with goes before the caller's.
    own = SimpleNamespace(config={}, llm_router=SimpleNamespace(get_howard_model=lambda: "agents-router"))
    assert model(orch, "howard", own) == "agents-router"


# ── AUD-13: a reply that needs no model, and the per-turn scopes, in both chat modes ─────

OWNER = Principal(channel="web", sender="owner", admin=True)
GUEST = Principal(channel="web", sender="guest", admin=False)
MODES = ("plain", "stream")


@pytest_asyncio.fixture(scope="module", loop_scope="module")
async def booted(tmp_path_factory):
    """One hub for the cases below; what booting it loads into the environment is taken back."""
    before = dict(os.environ)
    with pytest.MonkeyPatch.context() as patch:
        orch, fake = await make_golden_orchestrator(patch, tmp_path_factory.mktemp("one_path"))
        yield orch, fake
    os.environ.clear()
    os.environ.update(before)


@pytest.fixture
def hub(booted, monkeypatch):
    orch, fake = booted
    fake.calls.clear()
    monkeypatch.setattr(orch, "_runtime_settings", dict(orch._runtime_settings))
    monkeypatch.setattr(orch, "last_cognition", None)
    monkeypatch.setattr(orch, "_session_id_default", orch._session_id_default)
    monkeypatch.setattr(orch, "_start_title_upgrades", lambda _titles: None)      # a title asks the model, later
    return SimpleNamespace(orch=orch, fake=fake, patch=monkeypatch)


async def _turn(hub, mode, text, *, who=OWNER, agent=None, skills=(), session=None, on_token="collect"):
    """One turn through the public entry of *mode*: what it answered, and what it left behind."""
    orch, sent = hub.orch, []
    sid = session
    if sid is None:
        sid = await orch.memory.new_session(f"one_path_{mode}")
        await orch.memory.clear(sid)
    orch.last_cognition = None

    async def collect(token):
        sent.append(token)

    principal = bind_turn_principal(who)
    outcome, outcome_token = open_turn_outcome()
    try:
        with turn_stops_scope() as stops:
            kwargs = {"channel": who.channel, "agent_override": agent, "session_id": sid, "preload_skills": skills}
            if mode == "plain":
                reply = await orch.handle_input(text, **kwargs)
            else:
                reply = await orch.handle_input_stream(
                    text, on_token=collect if on_token == "collect" else on_token, **kwargs)
            measured = outcome.close() or {}
            stopped = stops.snapshot()
    finally:
        reset_turn_outcome(outcome_token)
        reset_turn_principal(principal)
    reply = re.sub(r"session_[0-9a-f]{32}", "session_<new>", reply)      # /new names a fresh one each time
    sent = [re.sub(r"session_[0-9a-f]{32}", "session_<new>", token) for token in sent]
    turns = [(t["role"], t["content"], t.get("agent_id")) for t in await orch.memory.get_history(sid)]
    record = {"turns": turns, "completion": measured.get("completion"), "stops": stopped,
              "cognition": orch.last_cognition}
    return SimpleNamespace(reply=reply, record=record, sent=sent, sid=sid)


def _raises(name, error):
    def arrange(hub):
        async def refuse(*_a, **_k):
            raise error
        hub.patch.setattr(hub.orch, name, refuse)
    return arrange


def _skill(hub):
    async def execute(command, args, context):
        return f"{command} says {args} on {context['channel']}"
    hub.patch.setattr(hub.orch.skills, "parse_command",
                      lambda text: ("echo", "echo", "hello") if text == "echo hello" else None)
    hub.patch.setattr(hub.orch.skills, "get_skill", lambda name: SimpleNamespace(execute=execute))


def _control(hub):
    async def run(_orch, action, model, *, channel):
        return f"LM Studio: {action}"
    hub.patch.setattr(hub.orch, "_chat_control_enabled", lambda: True)
    hub.patch.setattr(orchestrator_module.llm_control, "run_llm_control", run)


def _project(hub):
    from agents.core.memory import second_brain

    hub.patch.setattr(second_brain, "project_reply", lambda _text: "Two projects are open.")


def _chosen_model_down(hub):
    def begin(*_a, **_k):
        raise RuntimeChoiceRefused("\u26a0\ufe0f Nothing was sent: the chosen model is down.")
    hub.patch.setattr(session_runtime, "begin", begin)


def _friday_off(hub):
    hub.orch._runtime_settings["llm.agent_overrides"] = {"friday": {"enabled": False}}


def _continuation_gone(hub):
    from agents.core import session_continuation

    async def refuse(*_a):
        raise ContinuationRefused()
    hub.patch.setattr(session_continuation, "prepare_continuation_turn", refuse)


def _hub_full(hub):
    hub.patch.setattr(turn_runtime, "place", _no_place)


def _no_place(*_a, **_k):
    from contextlib import asynccontextmanager

    @asynccontextmanager
    async def refused():
        yield False
    return refused()


def _busy_retry(hub):
    from contextlib import asynccontextmanager

    @asynccontextmanager
    async def busy(*_a, **_k):
        yield False

    async def change(_self, _text, _channel, session_id):
        return session_commands.RetryTurn(session_id, TURN, "")
    hub.patch.setattr(Orchestrator, "_change_direct_session", change)
    hub.patch.setattr(hub.orch, "turn_lease", busy)


# name: (what is arranged, the message, how it is sent, how the reply is kept, words of the reply)
# kept: "outside" (neither message nor reply enters the conversation), "both", "message" only.
EARLY = {
    "a change of conversation": (None, "/new", {}, "outside", "Started a new conversation"),
    "a guest's owner command": (None, "/new", {"who": GUEST}, "outside", "owner"),
    "a retry with nothing to retry": (None, "/retry", {}, "outside", ""),
    "a retry of a busy conversation": (_busy_retry, "/retry", {}, "outside", "still working"),
    "a command that is not a turn": (None, "/checkpoints", {}, "outside", ""),
    "a command": (None, "/help", {}, "both", "/help"),
    "an unknown bundle": (None, "/bundle nope", {}, "both", "No skill bundle named"),
    "a skill that cannot load": (None, "use it", {"skills": ("no-such-skill",)}, "both", ""),
    "a skill": (_skill, "echo hello", {}, "both", "echo says hello on web"),
    "a control phrase": (_control, "llm status", {}, "both", "LM Studio: status"),
    "a project question": (_project, "today", {}, "both", "Two projects are open."),
    "a chosen model that is down": (_chosen_model_down, TURN, {}, "both", "the chosen model is down"),
    "a named agent that is off": (_friday_off, TURN, {"agent": "friday"}, "both", "friday is turned off"),
    "a called agent that is off": (_friday_off, "hey friday what is next", {}, "both", "friday is turned off"),
    "a retired agent": (None, TURN, {"agent": "retired_agent"}, "message", "no longer available"),
    "an imported conversation": (_raises("_guard_foreign_turn", ForeignHistoryRefused()), TURN, {}, "outside", ""),
    "a continuation that is gone": (_continuation_gone, TURN, {}, "outside", ""),
    "a context that does not fit": (_raises("_gather_plugin_data", CompactionClockRefused("x")), TURN, {},
                                    "message", ""),
    "a route without consent": (_raises("_gather_plugin_data", DataHandlingRefused("no consent")), TURN, {},
                                "message", "no consent"),
    "a full hub": (_hub_full, TURN, {}, "outside", "as many conversations"),
}


@pytest.mark.asyncio(loop_scope="module")
@pytest.mark.parametrize("case", EARLY)
async def test_a_reply_without_a_model_is_the_same_in_both_modes_and_sent_once(hub, case):
    arrange, text, how, kept, words = EARLY[case]
    if arrange:
        arrange(hub)
    plain, stream = [await _turn(hub, mode, text, **how) for mode in MODES]

    assert plain.reply and words in plain.reply
    assert stream.reply == plain.reply
    assert stream.record == plain.record
    assert (stream.sent, plain.sent) == ([plain.reply], [])
    expected = {"outside": [], "message": ["user"], "both": ["user", "assistant"]}[kept]
    turns = plain.record["turns"]
    assert [role for role, *_ in turns] == expected
    if kept == "both":
        assert turns[-1][1] == plain.reply
    assert hub.fake.calls == []                                 # no model was asked


@pytest.mark.asyncio(loop_scope="module")
async def test_a_refusal_after_the_first_words_is_not_added_to_them(hub):
    """The bubble already holds part of an answer; the returned reply replaces it."""
    async def half(*_a, on_token, **_k):
        await on_token("Half an ")
        raise DataHandlingRefused("no consent")
    hub.patch.setattr(hub.orch.agents["jarvis"], "generate_response", half)
    turn = await _turn(hub, "stream", TURN)
    assert "no consent" in turn.reply and turn.sent == ["Half an "]


@pytest.mark.asyncio(loop_scope="module")
async def test_the_model_still_gets_the_kind_of_listener_the_caller_gave(hub):
    """A backend awaits a coroutine function and only calls anything else."""
    heard = []
    plain_callable = await _turn(hub, "stream", TURN, on_token=heard.append)
    assert "".join(heard) == plain_callable.reply
    coroutine = await _turn(hub, "stream", TURN)
    assert "".join(coroutine.sent) == coroutine.reply
    assert (await _turn(hub, "stream", TURN, on_token=None)).reply == coroutine.reply


@pytest.mark.asyncio(loop_scope="module")
async def test_both_modes_prepare_a_turn_in_one_place_and_ask_the_model_the_same(hub):
    prepared, real = [], Orchestrator._preprocess_turn

    async def spy(self, *args):
        prepared.append(await real(self, *args))
        return prepared[-1]
    hub.patch.setattr(Orchestrator, "_preprocess_turn", spy)
    for mode in MODES:
        await _turn(hub, mode, TURN)
    plain, stream = prepared
    assert (plain.text, plain.agent_override, plain.plugin_data) == (
        stream.text, stream.agent_override, stream.plugin_data)
    assert plain.intent.target_agents == stream.intent.target_agents
    assert len(hub.fake.calls) == 2


@pytest.mark.asyncio(loop_scope="module")
@pytest.mark.parametrize("case", ["a change of conversation", "a retired agent", "a continuation that is gone",
                                  "a context that does not fit"])
async def test_a_finished_reply_is_never_kept_as_an_interrupted_answer(hub, case, tmp_path):
    """The desktop keeps a copy of what streams, to show an answer that was cut off."""
    import sqlite3

    from agents.core.checkpoint import CheckpointManager
    from agents.core.memory import interrupted
    from agents.core.session_continuation import current_instance
    from agents.core.turn_notices import open_turn_notices, reset_turn_notices

    arrange, text, how, _kept, _words = EARLY[case]
    if arrange:
        arrange(hub)
    checkpoints = CheckpointManager(str(tmp_path / "checkpoints.db"))
    checkpoints.initialize()
    own = hub.orch.checkpoints
    hub.patch.setattr(hub.orch, "checkpoints", checkpoints)
    hub.orch.memory.set_checkpoint_manager(checkpoints)
    notices, token = open_turn_notices()
    try:
        sid = await hub.orch.memory.new_session("kept_copy")
        hub.orch.memory.conversation._save_snapshot(sid)
        draft = interrupted.Capture(checkpoints, sid, current_instance(checkpoints, sid))
        assert draft.instance
        with draft:
            turn = await _turn(hub, "stream", text, session=sid, on_token=draft.push, **how)
        refused = ["context_refused"] if case == "a context that does not fit" else []         # H390: said beside it
        assert turn.reply and draft.size == 0 and [notice["code"] for notice in notices] == refused
        with sqlite3.connect(tmp_path / "checkpoints.db") as db:
            assert db.execute("SELECT body FROM session_reply_fragments WHERE body != ''").fetchall() == []
    finally:
        reset_turn_notices(token)
        hub.orch.memory.set_checkpoint_manager(own)
        checkpoints.close()


def _values(context):
    return {var.name: value for var, value in context.items()}


#: Not scopes: a turn selects its conversation for the caller too (BUG-5), and leaves seven notes
#: that the next turn replaces. Anything else still set after a turn is a scope left open.
SELECTION = {orchestrator_module._active_session.name, orchestrator_module._session_is_shared.name}
NOTES = {"jarvis_turn_named", "jarvis_turn_agents", "jarvis_turn_sources", "prompt_clock",
         "nerva_history_exchange", "nerva_turn_refused_for_capacity", "nerva_prompt_parts"}


@pytest.mark.asyncio(loop_scope="module")
@pytest.mark.parametrize("ends", ["tainted", "refused", "raised", "failed"])
async def test_both_modes_open_the_same_scopes_and_leave_none_open(hub, ends):
    orch, opened, marked, left = hub.orch, {}, {}, {}
    real_guard, real_note = Orchestrator._guard_foreign_turn, Orchestrator._note_turn_taint

    async def read_the_web(*_a):
        mark_turn_recall_tainted()
        if ends == "raised":
            raise DataHandlingRefused("no consent")
        if ends == "failed":
            raise ValueError("broken plugin")
        return {}

    async def one_turn(mode):
        sid = await orch.memory.new_session(f"scopes_{ends}_{mode}")
        before = _values(contextvars.copy_context())

        def changed():                       # a scope never opened and one put back to None are both closed
            now = _values(contextvars.copy_context())
            return {name for name, value in now.items() if value is not before.get(name)}

        async def guard(session):                               # the first step inside the scopes
            opened[mode] = changed()
            await real_guard(orch, session)

        async def note(self, session, reason=None):
            marked.setdefault(mode, []).append(reason)
            await real_note(self, session, reason)

        hub.patch.setattr(orch, "_guard_foreign_turn", guard)
        hub.patch.setattr(Orchestrator, "_note_turn_taint", note)
        send = orch.handle_input if mode == "plain" else orch.handle_input_stream
        agent = "retired_agent" if ends == "refused" else None
        if ends == "failed":
            with pytest.raises(ValueError, match="broken plugin"):
                await send(TURN, channel="web", session_id=sid, agent_override=agent)
        else:
            assert await send(TURN, channel="web", session_id=sid, agent_override=agent)
        left[mode] = changed() - SELECTION - NOTES

    hub.patch.setattr(orch, "_gather_plugin_data", read_the_web)
    for mode in MODES:
        await asyncio.create_task(one_turn(mode))               # each in a context of its own

    assert left == {"plain": set(), "stream": set()}
    assert opened["plain"] == opened["stream"]
    assert len(opened["plain"] - SELECTION) >= 10
    assert marked["plain"] == marked["stream"] and marked["plain"][-1]      # the conversation is marked untrusted
