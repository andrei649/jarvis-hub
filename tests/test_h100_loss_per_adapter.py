"""H100: a lost connection is seen, waited out and healed on every channel, and ``GET /status`` says so meanwhile.

The hub is the real app. Telegram is the stand-in on loopback, which goes away and comes back; the microphone is a
fake sound library whose device fails; the browser window is the web channel's own event stream.
"""
from __future__ import annotations

import asyncio
import threading
import time
from types import SimpleNamespace

import pytest

from agents.core.channels import telegram as telegram_module
from agents.core.channels import voice as voice_module
from agents.core.channels.reconnect import JITTER, LADDER, Backoff
from agents.core.voice import listening, mic, wake_word
from tests import test_h018_h070_telegram_delivery_proof as proof
from tests.support.telegram_live import OWNER, SPEED, Phone, hurry
from tests.support.telegram_setup import nerva

world = proof.world


@pytest.fixture(scope="module", autouse=True)
def _phone():
    patch = pytest.MonkeyPatch()
    patch.setattr(proof, "BotApi", Phone)
    yield
    patch.undo()


@pytest.fixture
def hub(_phone, world, monkeypatch):
    world.api.calm()
    world.waits = hurry(monkeypatch, world.adapter, SPEED * 5)
    yield world


def seen(hub, channel: str) -> tuple[dict, list[str]]:
    """The channel's health on ``GET /status``, and the channels its summary says are in trouble."""
    body = hub.client.get("/status").json()
    return (next(row["health"] for row in body["channels"] if row["id"] == channel),
            [row["id"] for row in body["gateway"].get("trouble", [])])


def until(done, seconds: float = 10.0):
    end = time.monotonic() + seconds
    while not (found := done()):
        assert time.monotonic() < end, "it did not happen in time"
        time.sleep(0.01)
    return found


def climbs(waits) -> bool:
    return all(rung * (1 - JITTER) <= wait <= rung * (1 + JITTER) for rung, wait in zip(LADDER, waits, strict=False))


class Microphone:
    """The sound library: *plugged* says whether the device opens and gives sound."""

    paInt16 = 8

    def __init__(self) -> None:
        self.plugged, self.opened, self.closed, self.overflows, self.reads = True, 0, 0, 0, 0
        self.opening = threading.Event()
        self.opening.set()

    def PyAudio(self):
        return self

    def terminate(self) -> None:
        pass

    def open(self, **_options):
        self.opening.wait(5)
        if not self.plugged:
            raise OSError(-9996, "Invalid input device")
        self.opened += 1
        return SimpleNamespace(read=self.read, stop_stream=lambda: None, close=self.close)

    def close(self) -> None:
        self.closed += 1

    def read(self, frames: int) -> bytes:
        self.reads += 1
        time.sleep(0.002)
        if not self.plugged:
            raise OSError(-9999, "Unanticipated host error")
        if self.overflows:
            self.overflows -= 1
            raise OSError(-9981, "Input overflowed")
        return b"\0\0" * frames


@pytest.fixture
def voice(hub, monkeypatch):
    """The hub's voice channel, listening to a fake microphone the owner allowed."""
    device, channel = Microphone(), hub.orch.channels["voice"]
    monkeypatch.setattr(wake_word, "pyaudio", device, raising=False)
    monkeypatch.setattr(wake_word, "openwakeword", SimpleNamespace(
        Model=lambda: SimpleNamespace(predict=lambda _frame: {})), raising=False)
    monkeypatch.setattr(wake_word, "HAS_OWW", True)
    monkeypatch.setattr(wake_word, "HAS_PYAUDIO", True)
    monkeypatch.setattr(mic, "ARBITER", mic.MicArbiter(allowed=lambda: ["host", "hud"], audit=lambda *_: None))
    waits, pause = [], wake_word._pause

    async def quicker(stopped, seconds):
        waits.append(seconds)
        await pause(stopped, seconds / (SPEED * 5))

    monkeypatch.setattr(wake_word, "_pause", quicker)
    call = hub.client.portal.call
    call(channel.stop)
    yield SimpleNamespace(device=device, channel=channel, waits=waits, call=call)
    device.plugged = True
    device.opening.set()
    call(channel.stop)


# ── one loss on each channel ─────────────────────────────────────────────────


def test_telegram_shows_a_lost_service_waits_longer_each_time_and_is_back_by_itself(hub):
    until(lambda: seen(hub, "telegram")[0]["state"] == "healthy")
    hub.api.refuse_tunnel = 502
    health, trouble = until(lambda: (now := seen(hub, "telegram"))[0]["failures"] >= 3 and now)
    assert (health["state"], trouble) == ("retrying", ["telegram"]) and health["error"] in ("network", "proxy_error")
    assert health["retry_in_s"] is not None and climbs(hub.waits[:3])
    assert "  connection:  telegram lost it (" in nerva(hub.client, "status")[1]
    hub.api.refuse_tunnel = 0
    until(lambda: seen(hub, "telegram")[0]["state"] == "healthy")
    health, trouble = seen(hub, "telegram")
    assert (health["failures"], health["error"], trouble) == (0, None, [])
    assert "connection:" not in nerva(hub.client, "status")[1]


def test_a_microphone_that_fails_is_shown_opened_again_on_the_ladder_and_heard_again(hub, voice):
    voice.call(voice.channel.start)
    until(lambda: seen(hub, "voice")[0]["state"] == "healthy")
    voice.device.plugged = False
    health, trouble = until(lambda: (now := seen(hub, "voice"))[0]["failures"] >= 3 and now)
    assert (health["state"], health["error"], trouble) == ("retrying", "device", ["voice"])
    assert climbs(voice.waits[:3]) and voice.device.closed == voice.device.opened == 1
    voice.device.plugged = True
    until(lambda: seen(hub, "voice")[0]["state"] == "healthy")
    assert seen(hub, "voice")[0]["failures"] == 0 and voice.device.opened == 2


def test_a_browser_window_that_goes_away_is_shown_and_the_next_one_too(hub):
    web, call = hub.orch.channels["web"], hub.client.portal.call

    async def window():
        stream = web.event_stream(web.connect())
        reading = asyncio.ensure_future(anext(stream))
        await asyncio.sleep(0)
        return stream, reading

    assert seen(hub, "web")[0]["state"] == "idle"
    _stream, reading = call(window)
    assert (seen(hub, "web")[0]["state"], seen(hub, "web")[0]["windows"]) == ("healthy", 1)
    call(reading.cancel)                             # the connection broke while the hub waited to write
    until(lambda: seen(hub, "web")[0]["state"] == "idle")
    health, trouble = seen(hub, "web")
    assert (health["error"], health["windows"], trouble) == ("window_lost", 0, [])
    _stream, reading = call(window)                  # the browser opens it again
    assert (seen(hub, "web")[0]["state"], seen(hub, "web")[0]["error"]) == ("healthy", None)
    call(reading.cancel)
    until(lambda: seen(hub, "web")[0]["windows"] == 0)


# ── the losses that looked healthy ───────────────────────────────────────────


def test_a_poll_loop_that_dies_is_shown_and_begins_again_and_answers(hub, monkeypatch):
    until(lambda: seen(hub, "telegram")[0]["state"] == "healthy")
    adapter, flush = hub.adapter, hub.adapter._flush_all_turns
    before, release = adapter._poll_task, threading.Event()

    async def dies():
        raise RuntimeError("a fault while the loss was handled")

    async def wait(seconds):
        while not release.is_set():
            await asyncio.sleep(0.01)

    monkeypatch.setattr(telegram_module, "_backoff_sleep", wait)
    adapter._flush_all_turns = dies
    hub.api.refuse_tunnel = 502
    try:
        health, trouble = until(lambda: (now := seen(hub, "telegram"))[0]["error"] == "poller_exited" and now)
    finally:
        adapter._flush_all_turns = flush
        hub.api.refuse_tunnel = 0
    assert (health["state"], trouble) == ("retrying", ["telegram"]) and before.done()
    release.set()
    until(lambda: seen(hub, "telegram")[0]["state"] == "healthy")
    hub.api.sent.clear()
    hub.api.say(OWNER, "/status")
    hub.api.until(lambda sent: any(method == "sendMessage" for method, _body, _files in sent))


def test_a_poll_loop_ended_by_something_else_that_was_cancelled_begins_again_and_answers(hub):
    until(lambda: seen(hub, "telegram")[0]["state"] == "healthy")
    adapter, handle, before = hub.adapter, hub.adapter._handle_update, hub.adapter._poll_task

    async def cancelled_inside(*_args):
        adapter._handle_update = handle
        waited_for = asyncio.get_running_loop().create_future()
        waited_for.cancel()
        await waited_for

    adapter._handle_update = cancelled_inside
    hub.api.say(OWNER, "/status")
    until(before.done)
    assert before.cancelled() and not before.cancelling()             # nobody asked the loop itself to end
    until(lambda: seen(hub, "telegram")[0]["state"] == "healthy")
    hub.api.sent.clear()
    hub.api.say(OWNER, "/status")
    hub.api.until(lambda sent: any(method == "sendMessage" for method, _body, _files in sent))


def test_a_poll_that_never_ends_is_a_loss(hub, monkeypatch):
    until(lambda: seen(hub, "telegram")[0]["state"] == "healthy")
    hang, updates = threading.Event(), hub.api.updates
    monkeypatch.setattr(telegram_module, "POLL_GRACE_S", -40.0)        # 25 s asked, and 15 s to connect
    monkeypatch.setattr(hub.api, "updates", lambda *_args: hang.wait(5) and [] or [])
    try:
        health, _trouble = until(lambda: (now := seen(hub, "telegram"))[0]["state"] == "retrying" and now)
        assert health["error"] == "timeout"
    finally:
        hang.set()
        monkeypatch.setattr(hub.api, "updates", updates)
        monkeypatch.setattr(telegram_module, "POLL_GRACE_S", 45.0)
    until(lambda: seen(hub, "telegram")[0]["state"] == "healthy")


def test_a_hub_that_started_without_a_network_learns_its_name_and_shows_the_menu_later(hub, monkeypatch):
    call, adapter = hub.client.portal.call, hub.adapter
    call(adapter.stop)
    hub.api.menus.clear()
    hub.api.refuse_tunnel = 502
    call(adapter.start)
    try:
        until(lambda: seen(hub, "telegram")[1] == ["telegram"])
        assert adapter._bot_username is None and not hub.api.menus
    finally:
        hub.api.refuse_tunnel = 0
    until(lambda: adapter._bot_username == "rehearsal_bot" and len(hub.api.menus) == 2)


# ── a microphone that is closed on purpose ───────────────────────────────────


def test_a_closed_microphone_is_not_called_running_and_says_why(hub, voice, monkeypatch):
    # The hub's own start, as it was: nobody allowed the host's microphone.
    voice.channel.health.starting()
    monkeypatch.setattr(mic.ARBITER, "_allowed", lambda: ["hud"])
    voice.call(voice.channel.start)
    assert seen(hub, "voice")[0]["state"] == "stopped" and seen(hub, "voice")[0]["error"] == "not_consented"
    assert seen(hub, "voice")[1] == [] and voice.device.opened == 0
    voice.call(voice.channel.stop)

    monkeypatch.setattr(mic.ARBITER, "_allowed", lambda: ["host", "hud"])
    monkeypatch.setattr(wake_word, "HAS_PYAUDIO", False)
    voice.call(voice.channel.start)
    assert (seen(hub, "voice")[0]["state"], seen(hub, "voice")[0]["error"]) == ("stopped", "not_installed")
    assert voice.channel.delivery_state() == (True, None)             # speaking needs no microphone


def test_a_lost_microphone_is_never_opened_again_after_somebody_took_it(hub, voice):
    voice.call(voice.channel.start)
    until(lambda: seen(hub, "voice")[0]["state"] == "healthy")
    voice.device.plugged = False
    until(lambda: seen(hub, "voice")[0]["failures"] >= 1)
    voice.device.opening.clear()                                      # it is just being opened again
    voice.device.plugged = True
    time.sleep(0.1)
    voice.call(lambda: mic.ARBITER.arm("hud", "tab", device=mic.HOST_DEVICE, take_over=True))
    reads = voice.device.reads
    voice.device.opening.set()
    time.sleep(0.1)
    assert voice.device.reads == reads and not listening.snapshot()["mic_open"]     # it heard nothing meanwhile
    assert (seen(hub, "voice")[0]["state"], seen(hub, "voice")[0]["error"]) == ("stopped", "mic_paused")
    assert voice.device.closed == voice.device.opened                 # what opened too late was closed again
    voice.call(lambda: mic.ARBITER.stop("hud:tab"))
    voice.call(lambda: mic.ARBITER.resume(voice.channel.SURFACE))
    until(lambda: seen(hub, "voice")[0]["state"] == "healthy")


def test_sound_nobody_read_in_time_does_not_lose_the_microphone(hub, voice):
    voice.call(voice.channel.start)
    until(lambda: seen(hub, "voice")[0]["state"] == "healthy")
    voice.device.overflows = 20
    until(lambda: voice.device.overflows == 0)
    assert seen(hub, "voice")[0]["state"] == "healthy" and voice.device.opened == 1 and voice.waits == []


def test_the_listener_outlives_the_time_a_channel_has_to_start(hub, voice, monkeypatch):
    from agents.core import lifecycle_budget

    monkeypatch.setattr(lifecycle_budget, "CHANNEL_START_BUDGET", 0.5)
    manager = hub.orch.channel_manager
    assert voice.call(manager._bounded_platform_start, "voice", voice.channel) == "resumed"
    time.sleep(0.6)
    assert seen(hub, "voice")[0]["state"] == "healthy" and voice.device.closed == 0


def test_the_ladder_of_the_microphone_is_the_one_of_every_channel():
    assert wake_word.WakeWordDetector()._backoff.ladder == Backoff().ladder == LADDER


def test_a_lost_device_that_closes_slowly_does_not_hold_the_hub(hub, voice):
    voice.call(voice.channel.start)
    until(lambda: seen(hub, "voice")[0]["state"] == "healthy")
    release, closing = threading.Event(), []

    def closes_slowly():
        closing.append(threading.get_ident())
        release.wait(5)

    voice.channel.pipeline.detector._stream.stop_stream = closes_slowly
    voice.device.plugged = False
    try:
        until(lambda: closing)
        assert closing[0] != voice.call(threading.get_ident)          # not on the loop every chat uses
        assert (seen(hub, "voice")[0]["state"], seen(hub, "voice")[0]["error"]) == ("retrying", "device")
    finally:
        voice.device.plugged = True
        release.set()
    until(lambda: seen(hub, "voice")[0]["state"] == "healthy")


def test_a_microphone_is_not_opened_again_while_its_last_read_still_hangs(hub, voice, monkeypatch):
    monkeypatch.setattr(wake_word, "READ_TIMEOUT_S", 0.05)
    voice.call(voice.channel.start)
    until(lambda: seen(hub, "voice")[0]["state"] == "healthy")
    release = threading.Event()
    voice.channel.pipeline.detector._stream.read = lambda _frames: release.wait(20) and b""
    try:
        until(lambda: seen(hub, "voice")[0]["failures"] >= 3)
        # One lost thread, however often it is tried: more would use up the threads the whole hub shares.
        assert voice.device.opened == 1 and climbs(voice.waits[:3])
    finally:
        release.set()
    until(lambda: seen(hub, "voice")[0]["state"] == "healthy")
    assert voice.device.opened == 2


# ── what fails while the channel starts ──────────────────────────────────────


def test_a_microphone_that_is_missing_at_the_start_is_said_and_heard_once_it_is_plugged_in(hub, voice):
    from agents.core.channels import local_check

    voice.device.plugged = False
    manager = hub.orch.channel_manager
    status = voice.call(manager._bounded_platform_start, "voice", voice.channel)
    health = seen(hub, "voice")[0]
    assert (status, health["state"], health["error"]) == ("resumed", "retrying", "device")
    ok, detail = local_check.verdict("voice", status, health)
    assert not ok and "cannot be opened" in detail and "keeps trying" in detail       # what the card answers
    voice.device.plugged = True
    until(lambda: seen(hub, "voice")[0]["state"] == "healthy")
    assert local_check.verdict("voice", status, seen(hub, "voice")[0])[0]


def test_a_listener_that_breaks_at_once_fails_the_start_and_keeps_its_reason(hub, voice, monkeypatch):
    class Broken:
        def __init__(self, on_transcription=None):
            self.detector = self.tts = None

        async def start(self):
            raise RuntimeError("no listener")

        def stop(self):
            pass

    monkeypatch.setattr(voice_module, "VoicePipeline", Broken)
    manager = hub.orch.channel_manager
    assert voice.call(manager._bounded_platform_start, "voice", voice.channel) == "start_failed"
    assert (seen(hub, "voice")[0]["state"], seen(hub, "voice")[0]["error"]) == ("fatal", "listener_failed")
    assert not voice.channel._running and mic.ARBITER.lease(voice.channel.SURFACE) is None
