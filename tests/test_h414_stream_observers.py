"""H414: a built-in plugin hears an answer begin, go on and end, and the chat neither waits for it nor listens to it."""
from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

from agents.core import stream_observers as so
from agents.core.plugin_gate import DataScope, NetworkAccess, PluginManifest
from agents.core.plugin_manager import PluginManager
from agents.core.plugins.reply_pace import KEPT, ReplyPacePlugin
from tests.test_h374_provider_chain import CLAUDE, GEMINI, booted, gemini_row, hub, order  # noqa: F401 - the hub fixtures
from tests.test_h606_fallback_chain import claude_answers, clock, gemini_answers  # noqa: F401


class Listener:
    def __init__(self, take=None):
        self.heard, self.take = [], take

    def on_stream(self, event):
        self.heard.append(event)
        return self.take(event) if self.take else None


class Hub:
    """A plugin manager with a gate, and the plugins that listen."""

    def __init__(self, **listeners):
        self.manager = PluginManager()
        manifests = {}
        for name, (plugin, access, extra) in listeners.items():
            self.manager.plugins[name] = plugin
            manifests[name] = PluginManifest(id=name, name=name, version="1", description="", **{
                "network_access": NetworkAccess.NONE, "data_scope": DataScope.LOCAL_ONLY, "stream_access": access, **extra})
        self.manager.bind_llm(SimpleNamespace(permission_gate=SimpleNamespace(plugins=manifests)))
        self.manifests, self.observers = manifests, so.StreamObservers(self.manager.stream_observers)

    def begin(self, turn="turn-1", surface="web"):
        return self.observers.begin(turn=lambda: turn, session=lambda: "chat-1", surface=surface)


async def settled():
    for _ in range(200):
        await asyncio.sleep(0)


async def test_one_answer_is_a_start_deltas_and_an_end(monkeypatch):
    monkeypatch.setattr(so, "GATHER_SECONDS", 0.0)
    reader, counter = Listener(), Listener()
    hub = Hub(reader=(reader, "text", {}), counter=(counter, "counts", {}))
    stream = hub.begin()
    stream.words("not yet a model's words")                      # a command's answer is no stream
    stream.answering("jarvis", "gemma")
    for word in ("Um", "brellas", ", always."):
        stream.words(word)
    stream.answered("qwen")                                      # a fallback finished it
    stream.end("done")
    await settled()
    kinds = [(event.kind, event.index, event.chars) for event in reader.heard]
    assert kinds == [("start", 0, 0), ("delta", 1, 2), ("delta", 2, 7), ("delta", 3, 9), ("end", 0, 18)]
    assert "".join(event.text for event in reader.heard) == "Umbrellas, always."
    assert kinds == [(event.kind, event.index, event.chars) for event in counter.heard] and not any(event.text for event in counter.heard)
    first, last = reader.heard[0], reader.heard[-1]
    assert (first.turn_id, first.session_id, first.surface, first.agent, first.model) == ("turn-1", "chat-1", "web", "jarvis", "gemma")
    assert (last.status, last.model, last.dropped, last.waited_ms) == ("done", "qwen", 0, first.waited_ms)
    stream.end("done")
    await settled()
    assert len(reader.heard) == 5


async def test_the_words_go_to_no_plugin_with_a_network_and_never_when_a_strictly_local_agent_speaks():
    online, reader = Listener(), Listener()
    hub = Hub(online=(online, "text", {"network_access": NetworkAccess.RESTRICTED}), reader=(reader, "text", {}))
    stream = hub.begin()
    stream.answering("frigga", "gemma")
    stream.words("a family matter")
    stream.answering("jarvis", "gemma")                          # the next agent: a stream of its own
    stream.words("hello")
    stream.end("done")
    await settled()
    assert [(event.kind, event.agent, event.chars, event.text) for event in reader.heard if event.kind != "start"] == [
        ("delta", "frigga", 15, ""), ("end", "frigga", 15, ""), ("delta", "jarvis", 5, "hello"), ("end", "jarvis", 5, "")]
    assert not any(event.text for event in online.heard) and len(online.heard) == 6


async def test_an_answer_is_bounded_and_a_slow_plugin_loses_deltas_only(monkeypatch):
    monkeypatch.setattr(so, "GATHER_SECONDS", 0.0)
    gate = asyncio.Event()
    slow, quick = Listener(lambda event: gate.wait()), Listener()
    hub = Hub(slow=(slow, "text", {}), quick=(quick, "text", {}))
    stream = hub.begin()
    stream.answering("jarvis", "gemma")
    for _ in range(so.MAX_DELTAS + 50):
        stream.words("x" * 10)
        await asyncio.sleep(0)
    stream.end("done")
    await settled()
    deltas = [event for event in quick.heard if event.kind == "delta"]
    assert len(deltas) == so.MAX_DELTAS and quick.heard[-1].chars == 10 * (so.MAX_DELTAS + 50)
    assert len(slow.heard) == 1                                  # it still takes the first one, and nobody waited
    gate.set()
    await settled()
    assert slow.heard[0].kind == "start" and slow.heard[-1].kind == "end"
    assert slow.heard[-1].dropped == so.MAX_DELTAS + 2 - so.MAX_QUEUED - 1 and len(slow.heard) == so.MAX_QUEUED + 1
    stream = hub.begin("turn-2")
    stream.answering("jarvis", "gemma")
    stream.words("y" * (so.MAX_DELTA_CHARS + 7))
    stream.end("done")
    await settled()
    (long,) = [event for event in quick.heard if event.turn_id == "turn-2" and event.kind == "delta"]
    assert (len(long.text), long.chars) == (so.MAX_DELTA_CHARS, so.MAX_DELTA_CHARS + 7)


async def test_a_plugin_that_fails_or_hangs_or_is_switched_off_hears_no_more_and_the_others_do(monkeypatch, caplog):
    monkeypatch.setattr(so, "CALL_SECONDS", 0.01)
    monkeypatch.setattr(so, "MAX_FAILURES", 2)

    def breaks(_event):
        raise RuntimeError("secret detail")

    broken, hangs, fine = Listener(breaks), Listener(lambda _event: asyncio.sleep(60)), Listener()
    hub = Hub(broken=(broken, "counts", {}), hangs=(hangs, "counts", {}), fine=(fine, "counts", {}))
    for turn in range(3):
        stream = hub.begin(f"turn-{turn}")
        stream.answering("jarvis", "gemma")
        stream.words("hello")
        stream.end("done")
        await asyncio.sleep(0.05)
    assert (len(broken.heard), len(hangs.heard), len(fine.heard)) == (2, 2, 9)
    assert "secret detail" not in caplog.text and "until the hub starts again" in caplog.text
    hub.manifests["fine"] = PluginManifest(**{**hub.manifests["fine"].__dict__, "enabled": False})
    hub.manifests["broken"] = hub.manifests["hangs"] = PluginManifest(**{**hub.manifests["fine"].__dict__, "stream_access": ""})
    assert hub.begin() is None                                   # nobody listens: a turn costs nothing


async def test_the_chat_of_the_page_is_heard_and_the_shipped_plugin_measures_it(hub, clock, monkeypatch, tmp_path):  # noqa: F811
    """The real routes, orchestrator and adapters of ``test_h374_provider_chain``."""
    listener, pace = Listener(), ReplyPacePlugin(tmp_path / "pace.json")
    orch = hub.orch
    for name, plugin in (("reply-pace", pace), ("listener", listener)):
        monkeypatch.setitem(orch.plugin_manager.plugins, name, plugin)
        monkeypatch.setitem(orch.permission_gate.plugins, name, PluginManifest(
            id=name, name=name, version="1", description="", network_access=NetworkAccess.NONE,
            data_scope=DataScope.LOCAL_ONLY, stream_access="counts"))
    monkeypatch.setattr(orch.plugin_manager, "_llm_orch", orch)
    order(gemini_row())
    hub.answers = {"anthropic": claude_answers, "gemini": gemini_answers}

    async def heard(path="/chat/stream", text="Do I need an umbrella?") -> list:
        listener.heard.clear()
        await hub.ask(path=path, message=text)
        await settled()
        await asyncio.sleep(0.05)                                # the file is written beside the loop
        return listener.heard

    events = await heard()
    assert [event.kind for event in events][0] == "start" and [event.kind for event in events][-1] == "end"
    assert (events[0].surface, events[0].agent, events[-1].model, events[-1].status) == ("web", "steve", CLAUDE, "done")
    assert events[-1].chars == len("claude answer") and events[0].turn_id == events[-1].turn_id != ""
    assert await heard(path="/chat") == []                       # nothing is written while it is asked
    assert await heard(text="/help") == []                       # a command is no model
    # Another model finishes the answer: the pace is that model's.
    hub.answers["anthropic"] = 503
    assert (await heard())[-1].model == GEMINI
    clock.pass_(4000)
    hub.answers["gemini"] = 503
    failed = await heard()
    assert not failed or failed[-1].status == "failed"
    monkeypatch.setattr(hub.web, "orch", orch)
    from agents.core.routers import models_llm

    monkeypatch.setattr(models_llm, "get_orch", lambda: orch)
    shown = json.loads((await models_llm.models_pace()).body)
    assert shown["enabled"] is True and {row["model"]: row["answers"] for row in shown["models"]} == {CLAUDE: 1, GEMINI: 1}
    assert "umbrella" not in (tmp_path / "pace.json").read_text(encoding="utf-8")


async def test_the_pace_is_the_middle_of_the_newest_answers(tmp_path):
    plugin = ReplyPacePlugin(tmp_path / "pace.json")

    async def answered(model, waited, ms, chars, status="done"):
        await plugin.on_stream(so.StreamEvent("end", "t", "s", "web", "jarvis", model, 5.0, waited_ms=waited, ms=ms, chars=chars, status=status))

    for waited in (900, 100, 500):
        await answered("a", waited, 1000, 200)
    await answered("a", 60_000, 10, 5, status="stopped")
    await answered("b", 40, 0, 12)
    assert plugin.summary() == [
        {"model": "b", "answers": 1, "last_at": 5, "first_words_ms": 40, "slow_ms": 40, "chars_per_second": None},
        {"model": "a", "answers": 3, "last_at": 5, "first_words_ms": 500, "slow_ms": 900, "chars_per_second": 200}]
    for _ in range(KEPT + 5):
        await answered("a", 10, 1000, 100)
    assert plugin.summary()[0]["answers"] == KEPT
    assert ReplyPacePlugin(tmp_path / "pace.json").summary() == plugin.summary()
    (tmp_path / "pace.json").write_text(json.dumps({"x": "nonsense", "y": [[1, 2]]}))
    assert ReplyPacePlugin(tmp_path / "pace.json").summary() == []
