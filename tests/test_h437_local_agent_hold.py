"""H437 - what a real turn said to or by a strictly local agent is not shown to a model that
may answer from elsewhere. The turns run through a real orchestrator with a scripted model, so
the hub, not the test, decides under which name and with which record a message is saved."""

import asyncio
import json
import os
import sys
from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from agents.core import session_loops, turn_runtime
from agents.core.ingestion import pipeline
from agents.core.llm.physical_local import physical_local_scope
from agents.core.memory import turn_tools
from agents.core.memory.history_search import HELD_LOCAL as HELD
from agents.core.memory.manager import MemoryManager
from agents.core.memory.session_search import register_session_search
from agents.core.session_continuation import create_continuation, prepare_session
from agents.core.tool_rpc import ToolRPCServer
from tests.golden_harness import make_golden_orchestrator
from tests.test_h437_session_scroll import call, pages, turn

#: Routed by the hub to Howard alone, and to Howard together with Jarvis.
TO_HOWARD, TO_BOTH = "remember what did i decide about the zebraclinic", "who is doctor zebraclinic"
STREAMED = pytest.mark.parametrize("streamed", [False, True], ids=["whole reply", "streamed"])


class Hub:
    def __init__(self, runner, orch, fake):
        self.run, self.orch, self.fake = runner.run, orch, fake
        self.server = ToolRPCServer()
        register_session_search(self.server, orch=orch, trust=lambda _: "clean")

    def say(self, sid, text, reply="noted", *, streamed=False, agent=None, observed=False):
        """One Telegram turn of the owner through the hub's own entry point."""
        self.fake.reply = reply

        async def turn_of_the_hub():
            if sid not in self.orch.memory.conversation.sessions:
                self.orch.checkpoints.create_session_record(sid)
                await self.orch.memory.new_session(sid)
            with turn("telegram"):
                if observed:
                    async with self.orch.turn_lease(sid):
                        return await self.orch._run_channel_session_turn(
                            sid, text, "telegram", observe_only=True, draft=None)
                turn_tools.end()
                entry = self.orch.handle_input_stream if streamed else self.orch.handle_input
                return await entry(text, channel="telegram", agent_override=agent, session_id=sid)

        return self.run(turn_of_the_hub())

    def look(self, local=False, **args):
        """What the model gets on a Telegram turn; *local* is one that cannot leave the machine."""
        async def ask():
            with turn("telegram", agent="howard" if local else None), \
                    physical_local_scope() if local else nullcontext():
                return await call(self.server, **args)
        return self.run(ask())

    def follow(self, key, **args):
        async def ask():
            with turn("telegram"):
                return await pages(self.server, key, **args)
        return self.run(ask())

    def texts(self, sid):
        return [row["text"] for row in self.look(session_id=sid, limit=20)["messages"]]

    def saved(self, sid):
        return [(row["role"], row["agent_id"]) for row in self.run(self.orch.memory.get_history(sid))]

    def hides(self, sid, *words):
        """No shape of the tool shows any of *words* from *sid*, and a local turn finds them."""
        for word in words:
            assert self.look(query=word, session_id=sid)["hits"] == [], word
            assert self.look(local=True, query=word, session_id=sid)["hits"], word
        shown = json.dumps([self.look(session_id=sid, limit=20), self.look(limit=20)]).lower()
        assert not [word for word in words if word in shown]
        return True


@pytest.fixture(scope="module")
def hub(tmp_path_factory):
    before = dict(os.environ)       # booting a hub loads its .env files into the process
    with asyncio.Runner() as runner, pytest.MonkeyPatch.context() as patch:
        home = tmp_path_factory.mktemp("hold")
        orch, fake = runner.run(make_golden_orchestrator(patch, home))
        patch.setattr(orch, "_session_titler", lambda: None)
        # Howard's imported archive is empty, and is not asked for embeddings.
        patch.setattr(pipeline, "get_shared_pipeline",
                      lambda: SimpleNamespace(messages=[], search_similar=lambda *_, **__: []))
        yield Hub(runner, orch, fake)
    os.environ.clear()
    os.environ.update(before)


@STREAMED
@pytest.mark.parametrize("question", [TO_HOWARD, TO_BOTH], ids=["alone", "with Jarvis"])
def test_an_answer_the_hub_saved_under_jarvis_is_held_when_a_local_agent_took_part(hub, streamed, question):
    sid = f"routed-{streamed}-{len(question)}"
    hub.say(sid, question, "biopsyresult is clear", streamed=streamed)
    assert hub.saved(sid)[0] == ("user", None) and len(hub.saved(sid)) == 2
    if not streamed or question == TO_BOTH:
        assert hub.saved(sid)[1] == ("assistant", "jarvis")       # the saved name does not tell
    assert hub.hides(sid, "zebraclinic", "biopsyresult")
    assert hub.texts(sid) == [HELD, HELD]


@STREAMED
def test_a_jarvis_answer_is_still_searched_and_read(hub, streamed):
    sid = f"plain-{streamed}"
    hub.say(sid, "Giraffeplan starts in Bucharest", "the giraffeplan is set", streamed=streamed, agent="jarvis")
    hub.say(sid, "The garden is near the giraffeplan", "a second giraffeplan", streamed=streamed)
    assert len(hub.look(query="giraffeplan", session_id=sid)["hits"]) == 4
    assert HELD not in hub.texts(sid)
    titles = {row["session_id"]: row["title"] for row in hub.follow("sessions", limit=20)}
    assert "Giraffeplan" in titles[sid]


def test_an_answer_jarvis_handed_to_a_local_agent_is_held(hub):
    sid = "handoff"
    hub.say(sid, "Okapiplan starts in Bucharest", "[handoff:howard]", agent=None)
    assert hub.saved(sid) == [("user", None), ("assistant", "jarvis")]
    assert hub.hides(sid, "okapiplan")


@STREAMED
@pytest.mark.parametrize("ending", ["no model", "stopped"])
def test_a_question_a_local_agent_never_answered_is_held(hub, monkeypatch, streamed, ending):
    sid = f"orphan-{streamed}-{ending}".replace(" ", "-")
    howard = hub.orch.agents["howard"]
    with monkeypatch.context() as patch:
        if ending == "no model":
            patch.setattr(hub.orch.llm_router, "_local_available", False)
            patch.setattr(hub.orch.llm_router, "_backend", None)
            hub.say(sid, "my zebraclinic visit is private", streamed=streamed, agent="howard")
        else:
            def stop(*_, **__):
                raise asyncio.CancelledError
            patch.setattr(howard, "generate_response", stop)
            patch.setattr(howard, "process", stop)
            with pytest.raises(asyncio.CancelledError):
                hub.say(sid, "my zebraclinic visit is private", streamed=streamed, agent="howard")
    assert hub.saved(sid)[0] == ("user", None)
    assert hub.hides(sid, "zebraclinic")
    # A notice of the hub is not the answer, and neither is the next agent's reply.
    hub.run(session_loops._notify(hub.orch, sid, "the loop has ended"))
    assert hub.hides(sid, "zebraclinic")
    hub.say(sid, "Giraffeplan starts in Bucharest", "the giraffeplan is set", agent="jarvis")
    assert hub.hides(sid, "zebraclinic")
    assert len(hub.look(query="giraffeplan", session_id=sid)["hits"]) == 2


def test_a_message_the_hub_only_watched_was_put_to_no_agent_and_is_found(hub):
    hub.say("watched", "the lemurplan is on Friday", observed=True)
    hub.say("watched", "the lemurplan is on Monday", observed=True)
    assert len(hub.look(query="lemurplan", session_id="watched")["hits"]) == 2


@pytest.mark.parametrize("agent", ["jarvis", "commands", "scout", None])
def test_a_reply_that_does_not_say_who_took_part_is_held(hub, agent):
    """Replies saved before the hub recorded it, and command output, which may be a recap."""
    sid = f"unmarked-{agent}"

    async def older():
        await hub.orch.memory.new_session(sid)
        hub.orch.checkpoints.create_session_record(sid)
        await hub.orch.memory.add_turn(sid, "user", "zebraclinic question")
        await hub.orch.memory.add_turn(sid, "assistant", "zebraclinic answer", agent)
    hub.run(older())
    assert hub.hides(sid, "zebraclinic")


def test_a_reply_that_could_use_held_messages_is_held_itself(hub, monkeypatch):
    """Jarvis bound to this machine reads what Howard said; its reply is then saved as Jarvis's."""
    hub.say("source", TO_HOWARD, "biopsyresult is clear")
    agent = hub.orch.agents["jarvis"]
    seen = []

    async def reads(*_, **__):
        with physical_local_scope():
            found = await call(hub.server, query="biopsyresult", session_id="source")
        seen.append(len(found["hits"]))
        return "you noted: biopsyresult is clear"

    monkeypatch.setattr(agent, "process", reads)
    hub.say("relay", "The garden is in Bucharest", agent="jarvis")
    assert seen == [1] and hub.saved("relay")[1] == ("assistant", "jarvis")
    assert hub.hides("relay", "biopsyresult")


def test_what_was_said_while_the_hub_was_strictly_local_stays_held_after_that(hub, monkeypatch):
    with monkeypatch.context() as patch:
        patch.setenv("JARVIS_STRICT_LOCAL", "1")
        hub.say("strict", "Bongoplan starts in Bucharest", "the bongoplan is set", agent="jarvis")
    assert hub.hides("strict", "bongoplan")


def continued(hub, sid, request):
    """The owner continues *sid* in a new chat, and says one more thing there."""
    async def copy():
        child = (await create_continuation(hub.orch, sid, request))["session_id"]
        await prepare_session(hub.orch, child)
        return child
    child = hub.run(copy())
    hub.say(child, "The garden is in Bucharest", "noted", agent="jarvis")
    return child


def test_the_hold_survives_a_restart_an_undo_and_a_continued_chat(hub):
    orch = hub.orch
    sid = "kept"
    hub.say(sid, TO_HOWARD, "biopsyresult is clear")
    hub.say(sid, "Giraffeplan starts in Bucharest", "the giraffeplan is set", agent="jarvis")
    hub.say(sid, "The garden is in Bucharest", "last", agent="jarvis")

    async def undo():
        with turn("web"):
            token = orch._session_id_default
            try:
                orch._session_id_default = orch.session_id = sid
                await orch._direct_session_command("/undo", "web", None)
                return orch._session_id_default
            finally:
                orch._session_id_default = orch.session_id = token

    copies = [sid, hub.run(undo()), continued(hub, sid, "8d6f0a52-3f6e-4c44-9a39-6f6f0f1b2c3d")]
    assert len(set(copies)) == 3
    for cold in (False, True):
        if cold:
            orch.memory.conversation.sessions.clear()
        for copy in copies:
            assert hub.hides(copy, "zebraclinic", "biopsyresult")
            assert len(hub.look(query="giraffeplan", session_id=copy)["hits"]) == 2, copy


def _older_messages_are_lost(hub, monkeypatch, newest):
    """A chat keeps every message (H640), so one is gone only from a chat whose older messages were
    never written down: those of the versions before that."""
    from agents.core.memory import earlier_turns

    monkeypatch.setattr(hub.orch.memory.conversation, "max_turns", newest)
    for step in ("keep", "settle", "settle_saved", "settle_one"):
        monkeypatch.setattr(earlier_turns, step, lambda *_a, **_k: None)


def test_a_title_made_from_a_held_question_stays_held_after_the_question_is_gone(hub, monkeypatch):
    def titles():
        return {row["session_id"]: row["title"] for row in hub.follow("sessions", limit=20)}

    _older_messages_are_lost(hub, monkeypatch, 4)
    hub.say("titled", "Zebraclinic diagnosis", "noted", agent="howard")
    hub.say("renamed", "Zebraclinic follow-up", "noted", agent="howard")
    hub.say("open", "Giraffeplan in Bucharest", "noted", agent="jarvis")
    # A name the owner typed is held while the chat keeps a held message, and only then.
    assert hub.orch.checkpoints.rename_session("renamed", "Doctor visits") is True
    assert titles()["renamed"] == HELD
    for sid in ("titled", "renamed", "open"):
        for n in range(3):
            hub.say(sid, f"The garden is in Bucharest {n}", "noted", agent="jarvis")
    assert HELD not in hub.texts("titled")                       # only the title could tell now
    shown = titles()
    assert [shown[sid] for sid in ("titled", "renamed", "open")] == [HELD, "Doctor visits", "Giraffeplan in Bucharest"]
    # A continued chat is named after the first one, and its name is held or shown with it.
    parts = [continued(hub, sid, f"8d6f0a52-3f6e-4c44-9a39-6f6f0f1b2c{n}")
             for n, sid in ((51, "titled"), (52, "open"))]
    shown = titles()
    assert [shown[part] for part in parts] == [HELD, "Giraffeplan in Bucharest #2"]


def test_a_name_the_owner_typed_is_held_on_every_continued_copy_that_keeps_a_held_message(hub, monkeypatch):
    def titles():
        return {row["session_id"]: row["title"] for row in hub.follow("sessions", limit=20)}

    rename = hub.orch.checkpoints.rename_session
    for sid in ("typed", "typed-open"):          # the first question, and so its title, is open
        hub.say(sid, f"Tapirplan {sid} in Bucharest", "noted", agent="jarvis")
    hub.say("typed", "my zebraclinic visit", "noted", agent="howard")
    assert HELD not in (titles()["typed"], titles()["typed-open"])
    assert rename("typed", "Zebraclinic visits") is True and rename("typed-open", "Garden plans") is True
    assert [titles()[sid] for sid in ("typed", "typed-open")] == [HELD, "Garden plans"]
    assert "title_open" not in json.loads(hub.orch.checkpoints.session_row("typed")["metadata"])
    # The list shows only the last part of a continued chat.
    first = continued(hub, "typed", "8d6f0a52-3f6e-4c44-9a39-6f6f0f1b2c61")
    plain = continued(hub, "typed-open", "8d6f0a52-3f6e-4c44-9a39-6f6f0f1b2c62")
    assert HELD in hub.texts(first)
    assert [titles()[sid] for sid in (first, plain)] == [HELD, "Garden plans #2"]
    second = continued(hub, first, "8d6f0a52-3f6e-4c44-9a39-6f6f0f1b2c63")
    assert HELD in hub.texts(second) and titles()[second] == HELD
    # The rule is the one for the original: the name is shown once no kept message is held.
    _older_messages_are_lost(hub, monkeypatch, 4)
    for _ in range(5):
        hub.say(second, "The garden is in Bucharest", "noted", agent="jarvis")
    assert HELD not in hub.texts(second) and titles()[second] == "Zebraclinic visits #3"


def test_a_name_typed_while_the_first_answer_is_still_coming_is_not_opened_by_that_answer(hub, monkeypatch):
    agent = hub.orch.agents["jarvis"]

    async def renamed_meanwhile(*_, **__):
        assert hub.orch.checkpoints.rename_session("race", "Zebraclinic race") is True
        return "noted"

    with monkeypatch.context() as patch:
        patch.setattr(agent, "process", renamed_meanwhile)
        hub.say("race", "Okapi in Bucharest", agent="jarvis")
    meta = json.loads(hub.orch.checkpoints.session_row("race")["metadata"])
    assert (meta["title"], meta["title_source"], "title_open" in meta) == ("Zebraclinic race", "human", False)


def step(sid, agent, prompt, **more):
    return {"id": sid, "agent_id": agent, "prompt_template": prompt, **more}


MED, SUM = step("med", "howard", "my zebraclinic visit"), step("sum", "jarvis", "Sum up: {med}")
WORKFLOWS = {
    "two steps": [MED, SUM],
    "a step between": [MED, step("cut", "", "{med}", kind="transform", transform={"op": "formatter", "mode": "strip"}),
                       step("sum", "jarvis", "Sum up: {cut}")],
    "a nested workflow": [step("sub", "", "go", kind="subflow", subflow={"steps": [MED]}),
                          step("sum", "jarvis", "Sum up: {sub}")],
    "a loop": [step("again", "", "go", kind="loop", loop={"steps": [MED, SUM], "max_iterations": 2})],
    "a routed step": [step("med", "jarvis", "who?", kind="router",
                           router={"routes": {}, "default": "howard", "dispatch_template": "{_input}"}), SUM],
    "a chain": [MED, SUM, step("end", "jarvis", "Finish: {sum}")],
    "a crew": None,
}


def speaking(patch, orch, answers):
    """Every agent in *answers* gives that text, or (seconds, text) when it takes that long."""
    def speaks(answer):
        after, text = answer if isinstance(answer, tuple) else (0, answer)

        async def process(*_, **__):
            await asyncio.sleep(after)
            return text
        return process
    for name, answer in answers.items():
        patch.setattr(orch.agents[name], "process", speaks(answer))


def workflow(hub, sid, steps, crew=("howard",), answers=None):
    """The owner runs a workflow; its turns are saved in the hub's default conversation, *sid*.
    A step waits for the one before it unless it says what it depends on."""
    from agents.core.workflows.hierarchical import HierarchicalManager
    from agents.core.workflows.pipeline import Pipeline

    orch = hub.orch

    async def run():
        orch.checkpoints.create_session_record(sid)
        before = orch._session_id_default
        try:
            await orch.memory.new_session(sid)
            orch._session_id_default = orch.session_id = sid
            with turn("web"):
                if steps is None:
                    return await HierarchicalManager(orch).run(
                        "sum up my health", [{"id": name, "agent": name} for name in crew])
                chain = [{"depends_on": [steps[n - 1]["id"]] if n else [], **one} for n, one in enumerate(steps)]
                return await orch.workflow_engine.run(
                    Pipeline.from_dict({"id": "w", "name": "w", "steps": chain}), "biopsy")
        finally:
            orch._session_id_default = orch.session_id = before

    with pytest.MonkeyPatch.context() as patch:
        speaking(patch, orch, answers or {"howard": "biopsyresult is clear", "jarvis": "all is well"})
        return hub.run(run())


@pytest.mark.parametrize("shape", WORKFLOWS)
def test_what_a_workflow_passes_on_from_a_local_agent_is_held(hub, shape):
    sid = f"flow-{shape}".replace(" ", "-")
    workflow(hub, sid, WORKFLOWS[shape])
    asked = [row for row in hub.look(local=True, session_id=sid, limit=20)["messages"] if row["role"] == "user"]
    assert any("biopsyresult" in row["text"] for row in asked), "the hub put Howard's reply into a later question"
    assert hub.hides(sid, "biopsyresult")
    assert hub.texts(sid)[-2:] == [HELD, HELD]          # what Jarvis made of it too


def test_what_a_workflow_passes_on_from_a_command_is_held(hub):
    hub.say("flow-recap", TO_HOWARD, "biopsyresult is clear")
    workflow(hub, "flow-recap", [step("old", "jarvis", "/recap"), step("sum", "jarvis", "Sum up: {old}")],
             answers={"jarvis": "summed up"})
    assert hub.saved("flow-recap")[3] == ("assistant", "commands")
    assert hub.texts("flow-recap") == [HELD] * 6


def test_a_workflow_without_a_local_agent_is_still_read_also_after_one_with(hub):
    for number, crew in enumerate((("jarvis",), ("howard",), ("jarvis",))):
        workflow(hub, f"flow-plain-{number}", None, crew, {"howard": "lynxplan", "jarvis": "lynxplan"})
    assert [HELD in hub.texts(f"flow-plain-{number}") for number in range(3)] == [False, True, False]


SIDE_BY_SIDE = [step("garden", "jarvis", "Plan the lynxgarden", depends_on=[]),
                step("med", "howard", "my ibexclinic visit", depends_on=[])]


SAYS = {"jarvis": "the lynxgarden is planned", "howard": "biopsyresult is clear"}


def answered(first):
    """The two answers, the one of *first* well before the other."""
    return {name: (0.05 if name == first else 0.4, text) for name, text in SAYS.items()}


def two_turns(hub, sid, first):
    """A webhook or a room speaks in a conversation while the owner's own turn is under way."""
    orch = hub.orch

    async def both():
        orch.checkpoints.create_session_record(sid)
        await orch.memory.new_session(sid)
        with turn("telegram"):
            await asyncio.gather(*(
                orch.handle_input(one["prompt_template"], channel="telegram", agent_override=one["agent_id"],
                                  session_id=sid) for one in SIDE_BY_SIDE))

    with pytest.MonkeyPatch.context() as patch:
        speaking(patch, orch, answered(first))
        hub.run(both())


@pytest.mark.parametrize("indexed", [True, False], ids=["indexed", "scanned"])
@pytest.mark.parametrize("first", ["jarvis", "howard"])
@pytest.mark.parametrize("way", ["steps", "turns"])
def test_a_question_is_judged_by_its_own_answer_when_two_are_asked_at_once(hub, monkeypatch, way, first, indexed):
    """Both questions are saved first, then the answers as they come: the message right after
    Howard's question is then Jarvis's answer to something else."""
    sid = f"side-{way}-{first}-{indexed}"
    if way == "steps":
        workflow(hub, sid, SIDE_BY_SIDE, answers=answered(first))
    else:
        two_turns(hub, sid, first)
    assert [who for _, who in hub.saved(sid)] == [None, None, *sorted(SAYS, key=lambda name: name != first)]
    if not indexed:
        from agents.core.memory import session_search

        monkeypatch.setattr(session_search, "_search_index", lambda *_, **__: (None, "unavailable"))
    assert hub.hides(sid, "ibexclinic", "biopsyresult")
    # Jarvis's own exchange is read, except after Howard's answer in one run: what a run says next is held.
    read = [] if (way, first) == ("steps", "howard") else ["Plan the lynxgarden", SAYS["jarvis"]]
    assert len(hub.look(query="lynxgarden", session_id=sid)["hits"]) == len(read)
    assert sorted(hub.texts(sid)) == sorted([HELD] * (4 - len(read)) + read)


def test_what_is_made_of_two_answers_given_at_once_is_held_with_the_local_one(hub):
    sid = "side-sum"
    workflow(hub, sid, [*SIDE_BY_SIDE, step("sum", "jarvis", "Sum up: {garden} {med}", depends_on=["garden", "med"])],
             answers=answered("jarvis"))
    assert hub.hides(sid, "ibexclinic", "biopsyresult")
    assert hub.texts(sid)[-2:] == [HELD, HELD]


def test_a_copy_of_questions_asked_at_once_keeps_which_answer_is_whose(hub):
    """/branch, /undo, a continued chat and a restart write the messages again, in the same order."""
    from agents.core.session_copy import copy_turns

    sid = "side-copied"
    workflow(hub, sid, SIDE_BY_SIDE, answers=answered("jarvis"))

    async def copied():
        hub.orch.checkpoints.create_session_record("side-branch")
        await hub.orch.memory.new_session("side-branch")
        await copy_turns(hub.orch, sid, "side-branch", await hub.orch.memory.get_history(sid))
    hub.run(copied())
    for copy in ("side-branch", continued(hub, sid, "8d6f0a52-3f6e-4c44-9a39-6f6f0f1b2c45")):
        assert hub.hides(copy, "ibexclinic", "biopsyresult"), copy
        assert len(hub.look(query="lynxgarden", session_id=copy)["hits"]) == 2, copy


def test_nothing_in_a_page_tells_that_held_messages_contain_the_word(hub, monkeypatch):
    hub.say("quagga", "The quagga lives in Bucharest", "a quagga", agent="jarvis")
    before = hub.look(query="quagga", limit=1)

    async def fill():
        await hub.orch.memory.new_session("quagga-held")
        for n in range(130):
            await hub.orch.memory.add_turn("quagga-held", "user", f"quagga {n} secretquagga")
    monkeypatch.setattr(hub.orch.memory.conversation, "max_turns", 300)
    hub.run(fill())
    assert hub.look(query="quagga", limit=1) == before
    assert hub.look(query="secretquagga") == hub.look(query="neversaidquagga")
    assert len(hub.look(local=True, query="secretquagga", limit=20)["hits"]) == 20
    # The same without the search index.
    from agents.core.memory import session_search

    monkeypatch.setattr(session_search, "_search_index", lambda *_, **__: (None, "unavailable"))
    slow = hub.look(query="quagga", limit=1)
    assert slow.pop("index") == "unavailable" and slow == before     # H693: said of every word alike
    assert hub.look(query="secretquagga") == hub.look(query="neversaidquagga")


def test_an_import_from_another_nerva_is_held_and_one_from_another_product_is_not(hub):
    from agents.core.session_import import _canonical, _commit

    async def opened(source, number):
        rows = [{"role": role, "content": f"tapirplan {source}", "timestamp": "2026-01-01T00:00:00Z"}
                for role in ("user", "assistant")]
        sid = _commit(hub.orch.checkpoints, source=source, external_id=source,
                      request_id=f"8d6f0a52-3f6e-4c44-9a39-6f6f0f1b2c{number}", source_sha256=None,
                      value=_canonical(source, rows), count=2, placement={
                          "title": f"Tapirs from {source}", "archived": False, "pinned": False})["session_id"]
        await prepare_session(hub.orch, sid)
        return sid

    ours, theirs = hub.run(opened("nerva", 41)), hub.run(opened("hermes", 42))
    for sid in (ours, theirs):
        hub.say(sid, "The garden is in Bucharest", "noted", agent="jarvis")
    assert hub.hides(ours, "tapirplan")
    assert len(hub.look(query="tapirplan", session_id=theirs)["hits"]) == 2
    # The imported name, and the name a continued copy has from it, go the same way.
    for before in (True, False):
        titles = {row["session_id"]: row["title"] for row in hub.follow("sessions", limit=20)}
        assert titles[ours] == HELD and titles[theirs].startswith("Tapirs from hermes")
        if before:
            ours = continued(hub, ours, "8d6f0a52-3f6e-4c44-9a39-6f6f0f1b2c43")
            theirs = continued(hub, theirs, "8d6f0a52-3f6e-4c44-9a39-6f6f0f1b2c44")


def test_a_restarted_hub_reads_the_mark_from_the_snapshot(hub):
    hub.say("cold", TO_HOWARD, "biopsyresult is clear")
    hub.say("cold", "Giraffeplan starts in Bucharest", "the giraffeplan is set", agent="jarvis")
    fresh = MemoryManager()
    assert hub.run(fresh.conversation.resume_session("cold"))
    rows = [turn_.to_dict() for turn_ in fresh.conversation.sessions["cold"]]
    assert [row.get("contributors") for row in rows] == [None, ["howard", "jarvis"], None, ["jarvis"]]


def test_a_chat_that_left_memory_is_paged_from_disk_and_keeps_its_marks(hub):
    """An idle chat leaves memory when that is short (H061). A page reads it where it lies, and
    the chat keeps on record which answer was whose once a turn opens it again."""
    sid, conversation = "resting", hub.orch.memory.conversation
    plan = ["Numbatplan starts in Bucharest", "the numbatplan is set"]
    hub.say(sid, *plan, agent="jarvis")
    hub.say(sid, "my ibexclinic visit is private", "biopsyresult is clear", agent="howard")
    before = hub.run(hub.orch.memory.get_history(sid))
    hub.say("in-use", "hello", agent="jarvis")
    hub.run(hub.orch.memory.resume_session("in-use"))
    assert hub.run(conversation.evict(sid))
    assert hub.texts(sid) == [*plan, HELD, HELD]
    assert hub.hides(sid, "ibexclinic", "biopsyresult")
    assert len(hub.look(query="numbatplan", session_id=sid)["hits"]) == 2
    assert sid not in conversation.sessions and sid in conversation.evicted

    async def next_turn():
        async with hub.orch.turn_lease(sid) as held:
            return held and await hub.orch.memory.get_history(sid)

    assert hub.run(next_turn()) == before and sid in conversation.sessions
    assert hub.texts(sid) == [*plan, HELD, HELD]


def test_a_page_of_history_needs_no_place_among_the_running_turns(hub):
    """H061 caps the turns that run at once. A page answers nothing, so a full hub shows it."""
    hub.say("while-full", "Quokkaplan starts in Bucharest", "the quokkaplan is set", agent="jarvis")
    gate = turn_runtime.gate_for(hub.orch)
    taken = turn_runtime.cap(hub.orch) - gate.running
    gate.running += taken
    try:
        found = hub.look(query="quokkaplan")
        assert len(found["hits"]) == 2 and found["stopped_by"] is None, found
        assert len(hub.texts("while-full")) == 2
    finally:
        gate.running -= taken
        gate.hand_over()
