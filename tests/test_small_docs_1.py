"""Small faults that reviews had left: a microphone that was given away and taken back while an answer was still
on its way, a card whose worker is refused at every tick, and a ledger row that waited for a decision already made.
"""
from __future__ import annotations

import asyncio
import json
import re
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from agents.core.autonomy.queue import TaskQueueError
from agents.core.channels import voice as voice_channel
from agents.core.kanban import dispatch_store
from agents.core.voice import listening, mic, pipeline, wake_word
from tests.test_h037_h075_kanban_watch_wake import House
from tests.test_h100_loss_per_adapter import Microphone

# ── the hub's microphone, given away and taken back during an answer ─────────


async def until(told, what: str):
    for _ in range(1000):
        if (found := told()):
            return found
        await asyncio.sleep(0.005)
    pytest.fail(what)


@pytest.fixture
def host(tmp_path, monkeypatch):
    """The hub's voice channel on a fake sound device; the words, the voice and the model are stand-ins."""
    device, heard, spoken = Microphone(), SimpleNamespace(word=False), []

    models = []

    def model():
        def predict(_frame):
            if models[-1] is not mine:                     # the last read of a microphone that was given away
                return {"hey_jarvis": 0.0}
            said, heard.word = heard.word, False
            return {"hey_jarvis": 0.9 if said else 0.0}

        mine = SimpleNamespace(predict=predict)
        models.append(mine)
        return mine

    monkeypatch.setattr(wake_word, "HAS_OWW", True)
    monkeypatch.setattr(wake_word, "HAS_PYAUDIO", True)
    monkeypatch.setattr(wake_word, "pyaudio", device, raising=False)
    monkeypatch.setattr(wake_word, "openwakeword", SimpleNamespace(Model=model), raising=False)
    monkeypatch.setattr(pipeline, "TEMP_DIR", tmp_path)
    monkeypatch.setattr(pipeline.client_config, "cues", lambda: False)
    monkeypatch.setattr(mic, "ARBITER", mic.MicArbiter(allowed=lambda: ["host", "hud"], audit=lambda *_: None))
    listening.STATE.reset()
    channel = voice_channel.VoiceChannel()

    async def speak(text, **_kwargs):
        spoken.append(text)
        return str(tmp_path / "clip.wav")

    async def transcribe(_clip, **_kwargs):
        return "what is new"

    async def open_microphone(old=None):
        """The pipeline that listens now, with what a test decides: when words are heard, when the answer comes."""
        await until(lambda: channel.pipeline not in (None, old) and channel.pipeline.detector.running,
                    "the microphone was not opened")
        now = channel.pipeline
        now.words, now.answer, now.sound = asyncio.Event(), asyncio.Event(), asyncio.Event()
        now.speaks = asyncio.Event()

        async def record():
            await now.words.wait()
            return str(tmp_path / "input.wav")

        async def answer(_text):
            await now.answer.wait()
            return "nothing much"

        async def play(_clip):
            now.speaks.set()
            await now.sound.wait()
            return True

        now.stt, now.tts = SimpleNamespace(transcribe_async=transcribe), SimpleNamespace(speak=speak)
        now._record_audio, now.on_transcription, now._play_audio = record, answer, play
        return now

    async def say_the_wake_word():
        heard.word = True
        await until(lambda: hub_state() == "listening", "the wake word was not heard")

    yield SimpleNamespace(device=device, channel=channel, spoken=spoken, open_microphone=open_microphone,
                          say_the_wake_word=say_the_wake_word)
    listening.STATE.reset()


def hub_state():
    return listening.snapshot()["sources"].get("hub", "off")


def give_away_and_take_back(take_back=True):
    """Another page takes the microphone, and hands it back."""
    mic.ARBITER.arm("hud", "tab1", device=mic.HOST_DEVICE, take_over=True)
    mic.ARBITER.stop("hud:tab1")
    if take_back:
        mic.ARBITER.resume("host:hub")


@pytest.mark.asyncio
@pytest.mark.parametrize("ends_while", ["listening", "armed", "off"])
async def test_an_answer_that_outlives_its_microphone_says_nothing_about_the_next_one(host, ends_while):
    await host.channel.start()
    old = await host.open_microphone()
    await host.say_the_wake_word()
    old.words.set()
    await until(lambda: hub_state() == "thinking", "the question was not taken")
    give_away_and_take_back(take_back=ends_while != "off")
    if ends_while == "off":
        await until(lambda: hub_state() == "off", "the microphone stayed open")
    else:
        new = await host.open_microphone(old)
        assert hub_state() == "armed"
    old.answer.set()
    await until(old.speaks.is_set, "the answer was not spoken")
    assert hub_state() == ("speaking" if ends_while == "off" else "armed")
    if ends_while == "listening":
        await host.say_the_wake_word()                     # somebody asks the next thing over it
    old.sound.set()
    await until(lambda: not old._exchanges, "the old answer did not end")
    assert host.spoken == ["nothing much"]
    now = listening.snapshot()
    assert (now["state"], now["mic_open"], hub_state()) == (ends_while, ends_while != "off", ends_while)
    if ends_while == "listening":
        for step in (new.words, new.answer, new.sound):
            step.set()
        await until(lambda: hub_state() == "armed", "the new pipeline did not go back to its wake word")
    await host.channel.stop()
    assert (listening.snapshot()["state"], hub_state()) == ("off", "off")


@pytest.mark.asyncio
@pytest.mark.parametrize("does", ["listening", "thinking", "speaking"])
async def test_an_old_answer_that_comes_late_does_not_talk_over_what_the_new_pipeline_does(host, does):
    await host.channel.start()
    old = await host.open_microphone()
    await host.say_the_wake_word()
    old.words.set()
    await until(lambda: hub_state() == "thinking", "the question was not taken")
    give_away_and_take_back()
    new = await host.open_microphone(old)
    await host.say_the_wake_word()                         # the next question, before the old one is answered
    if does != "listening":
        new.words.set()
    if does == "speaking":
        new.answer.set()
    await until(lambda: hub_state() == does, "the new pipeline did not come so far")
    said = []
    listening.subscribe(lambda now: said.append((now["state"], now["sources"].get("hub"))))
    old.answer.set()
    await until(old.speaks.is_set, "the old answer was not spoken")
    old.sound.set()
    await until(lambda: not old._exchanges, "the old answer did not end")
    assert (said, hub_state()) == ([], does)
    await host.channel.stop()


@pytest.mark.asyncio
async def test_the_last_frame_of_the_old_microphone_does_not_say_that_the_new_one_is_closed(host, monkeypatch):
    """The read that is under way when the microphone is given away ends later, and is reported."""
    await host.channel.start()
    old = await host.open_microphone()
    late, reading, read = threading.Event(), threading.Event(), old.detector._frame

    def slow(stream):
        reading.set()
        late.wait(5)
        return read(stream)

    monkeypatch.setattr(old.detector, "_frame", slow)
    old._rings_until = float("inf")                        # the room still rings from what Nerva said
    await until(reading.is_set, "the old microphone was not read")
    first = host.channel._listening
    give_away_and_take_back()
    await host.open_microphone(old)
    late.set()
    await asyncio.wait_for(first, 5)
    now = listening.snapshot()
    assert (now["state"], now["mic_open"], hub_state()) == ("armed", True, "armed")
    await host.channel.stop()
    assert listening.snapshot()["mic_open"] is False


# ── a card whose worker is refused ───────────────────────────────────────────


@pytest.fixture
def house(tmp_path, monkeypatch):
    return House(tmp_path, monkeypatch)


def records(house, tid):
    return [tuple(row.values()) for row in house.rows(
        "SELECT state, queue_id IS NOT NULL, error FROM nerva_dispatches WHERE task_id = ? ORDER BY rowid", tid)]


@pytest.mark.asyncio
async def test_a_card_whose_worker_is_refused_at_every_tick_keeps_one_record_until_it_can_start(house, monkeypatch):
    house.settings.update({"llm.kanban_max_workers": 4, "llm.kanban_max_workers_per_agent": 4})
    cards = [await house.add("sweep"), await house.add("mop")]
    allowed = house.orch.autonomy.govern_enqueue

    def refuse(**_kwargs):
        raise TaskQueueError("kernel denied classified task: not this agent")

    monkeypatch.setattr(house.orch.autonomy, "govern_enqueue", refuse)
    for _ in range(4):
        await house.controller.tick()
    house.restart()
    await house.controller.tick()
    refused = ("refused", 0, "kernel_or_policy_refused")
    assert {tid: records(house, tid) for tid in cards} == {tid: [refused] for tid in cards}
    assert house.queue.list() == []

    await house.says("comment", cards[1], "the bucket is in the hall")
    await house.controller.tick()
    changed = len(records(house, cards[1]))
    await house.controller.tick()
    assert (len(records(house, cards[0])), len(records(house, cards[1]))) == (1, changed), "a change is one more at most"

    monkeypatch.setattr(house.orch.autonomy, "govern_enqueue", allowed)
    await house.controller.tick()
    asked = {task.payload["task_id"]: task for task in house.queue.list()}
    assert sorted(asked) == sorted(cards) and records(house, cards[0]) == [("queued", 1, None)]
    house.approve(asked[cards[0]].id)
    await house.controller.approved_tick()
    assert house.status(cards[0]) == "done" and records(house, cards[0]) == [("finished", 1, None)]


@pytest.mark.asyncio
async def test_a_no_to_a_card_that_was_refused_before_is_remembered(house, monkeypatch):
    """The card is refused, changed and declined, then changed back: the old record is asked for again, once."""
    tid = await house.add("sweep")
    allowed = house.orch.autonomy.govern_enqueue
    monkeypatch.setattr(house.orch.autonomy, "govern_enqueue",
                        lambda **_kw: (_ for _ in ()).throw(TaskQueueError("refused")))
    await house.controller.tick()
    monkeypatch.setattr(house.orch.autonomy, "govern_enqueue", allowed)
    for title, ahead in (("sweep the yard", 60), ("sweep", 120)):
        monkeypatch.setattr(dispatch_store, "time", SimpleNamespace(time=lambda ahead=ahead: time.time() + ahead))
        house.rows("UPDATE tasks SET title = ? WHERE id = ? RETURNING id", title, tid)
        await house.controller.tick()
        waiting = [task for task in house.queue.list() if task.status == "blocked"]
        assert [task.payload["task_id"] for task in waiting] == [tid]
        await house.orch.autonomy.apply_decision(waiting[0].id, "reject", "owner")
    asked = len(house.queue.list())
    for _ in range(3):
        await house.controller.tick()
    assert len(house.queue.list()) == asked == 2, json.dumps([task.title for task in house.queue.list()])


@pytest.mark.asyncio
async def test_a_card_that_was_refused_before_is_found_again_after_a_crash_while_it_is_asked(house, monkeypatch):
    """The question is in the owner's queue and the board does not know it yet, when the hub ends."""
    tid = await house.add("sweep")
    with monkeypatch.context() as refusing:
        refusing.setattr(house.orch.autonomy, "govern_enqueue",
                         lambda **_kw: (_ for _ in ()).throw(TaskQueueError("refused")))
        await house.controller.tick()
    with monkeypatch.context() as crashing:
        crashing.setattr(dispatch_store, "bind", lambda *_: (_ for _ in ()).throw(ValueError("the hub ended")))
        await house.controller.tick()
    house.restart()
    await house.controller.tick()
    asked, = house.queue.list()
    assert records(house, tid) == [("queued", 1, None)]
    house.approve(asked.id)
    await house.controller.approved_tick()
    assert house.status(tid) == "done" and len(house.queue.list()) == 1


# ── the ledger ───────────────────────────────────────────────────────────────


def test_the_ledger_waits_for_no_owner_about_the_figma_sync_that_the_owner_ruled_out():
    docs = Path(__file__).resolve().parents[1] / "docs"
    row, = [line for line in (docs / "BACKLOG_ZERO_LEDGER.md").read_text(encoding="utf-8").splitlines()
            if line.startswith("| T-0.53 |")]
    assert "OWNER" not in row and "owner-gated" not in row and row.endswith("| **CLOSED** |")
    decision = docs / re.search(r"\]\((decisions/[^)]+)\)", row)[1]
    rule, = [line for line in decision.read_text(encoding="utf-8").splitlines() if "Figma" in line]
    assert "through Nerva's own MCP client: optional" in rule
