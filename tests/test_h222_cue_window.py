"""H222: the hub shows its own sign while a microphone is open, whatever its windows do.

Every earlier sign lived in a page or in the desktop app: hidden, closed or put to sleep, it said nothing
or something old. The hub is the real app with its lifespan; the sound library is a stand-in; the sign is
the real program, on a screen of its own (Xvfb) where the test needs to see it, and a script elsewhere.
"""
from __future__ import annotations

import asyncio
import ctypes
import json
import os
import shutil
import subprocess
import sys
import threading
import time
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from agents.core.voice import cue, cue_window, listening, mic, wake_word
from tests.test_h100_loss_per_adapter import Microphone

ADMIN = {"X-Admin-Token": "adm-cue"}
needs_a_screen = pytest.mark.skipif(shutil.which("Xvfb") is None, reason="a test screen needs Xvfb, a program of X11")


def until(told, what: str, seconds: float = 15.0):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if (found := told()):
            return found
        time.sleep(0.02)
    pytest.fail(what)


@pytest.fixture(scope="module")
def booted(tmp_path_factory):
    """One real hub, with the test's own settings store."""
    from agents import web
    from agents.core import settings_db

    patch = pytest.MonkeyPatch()
    patch.setattr(settings_db, "DB_PATH", tmp_path_factory.mktemp("h222") / "settings.db")
    patch.setattr(settings_db, "_initialized", False)
    patch.setattr(settings_db, "_wal_set", False)
    patch.setattr(web, "ADMIN_TOKEN", "adm-cue")
    with TestClient(web.app) as client:
        yield SimpleNamespace(client=client, web=web)
    assert cue.CUE._thread is None, "the sign ends with the hub"
    patch.undo()


@pytest.fixture
def hub(booted, monkeypatch):
    """The hub with a microphone the owner lets it open, and nothing open yet."""
    from agents.core import settings_db

    sound = Microphone()
    monkeypatch.setattr(wake_word, "HAS_OWW", True)
    monkeypatch.setattr(wake_word, "HAS_PYAUDIO", True)
    monkeypatch.setattr(wake_word, "pyaudio", sound, raising=False)
    heard = SimpleNamespace(word=False)

    def predict(_frame):
        said, heard.word = heard.word, False
        return {"hey_jarvis": 0.9 if said else 0.0}

    monkeypatch.setattr(wake_word, "openwakeword", SimpleNamespace(Model=lambda: SimpleNamespace(predict=predict)),
                        raising=False)
    for name, value in (("TICK_S", 0.05), ("PING_S", 0.1), ("RETRY_S", (0.2,))):
        monkeypatch.setattr(cue, name, value)
    settings_db.put_category("voice", {"mic_surfaces": ["host", "hud"], "mic_cue": True})
    settings_db.put_category("general", {"wake_words": ["jarvis"]})

    def ask(method, path, **body):
        reply = booted.client.request(method, path, headers=ADMIN, json=body if method == "POST" else None)
        assert reply.status_code == 200, (path, reply.status_code, reply.text)
        return reply.json()

    def listen():
        assert ask("POST", "/api/admin/channels/voice/activate")["ok"]
        return booted.web.orch.channels["voice"]

    yield SimpleNamespace(ask=ask, listen=listen, heard=heard, sound=sound, web=booted.web, monkeypatch=monkeypatch,
                          cue=lambda: ask("GET", "/api/voice/listening")["cue"])
    ask("POST", "/api/admin/channels/voice/deactivate")
    mic.ARBITER.stop("hud:tab1")
    until(lambda: cue.CUE._window is None, "the sign stayed after the microphone was closed")
    settings_db.put_category("channels", {"voice_enabled": True})


# ── the real window on a real screen ────────────────────────────────────────────


class Screen:
    """What a person at this X screen sees, asked through a connection of its own."""

    def __init__(self, name: str) -> None:
        self.name = name
        x = self.x = ctypes.CDLL("libX11.so.6")
        for call, result in (("XOpenDisplay", ctypes.c_void_p), ("XDefaultRootWindow", ctypes.c_ulong),
                             ("XCreateSimpleWindow", ctypes.c_ulong)):
            getattr(x, call).restype = result
        self.display = ctypes.c_void_p(x.XOpenDisplay(name.encode()))
        self.root = ctypes.c_ulong(x.XDefaultRootWindow(self.display))

    def windows(self) -> list[tuple[int, str]]:
        """Every window that is visible, the one in front last, with its title."""
        none, children, count = ctypes.c_ulong(), ctypes.POINTER(ctypes.c_ulong)(), ctypes.c_uint()
        # nobody may close a window between the list and the look at it
        self.x.XGrabServer(self.display)
        try:
            self.x.XQueryTree(self.display, self.root, ctypes.byref(none), ctypes.byref(none), ctypes.byref(children),
                              ctypes.byref(count))
            found = []
            for at in range(count.value):
                window, seen, title = ctypes.c_ulong(children[at]), cue_window._Seen(), ctypes.c_char_p()
                self.x.XGetWindowAttributes(self.display, window, ctypes.byref(seen))
                if seen.map_state == 2:
                    self.x.XFetchName(self.display, window, ctypes.byref(title))
                    found.append((window.value, (title.value or b"").decode("latin-1")))
            return found
        finally:
            self.x.XUngrabServer(self.display)
            self.x.XSync(self.display, 0)

    def cover(self) -> int:
        """Another program's window over the whole screen, in front of everything."""
        window = self.x.XCreateSimpleWindow(self.display, self.root, 0, 0, 1280, 800, 0, ctypes.c_ulong(0), ctypes.c_ulong(0))
        self.x.XMapRaised(self.display, ctypes.c_ulong(window))
        self.x.XSync(self.display, 0)
        return window

    def pixel(self, at_x: int, at_y: int) -> int:
        self.x.XGetImage.restype = ctypes.c_void_p
        self.x.XGetPixel.restype = ctypes.c_ulong
        image = ctypes.c_void_p(self.x.XGetImage(self.display, self.root, at_x, at_y, 1, 1, ctypes.c_ulong(0xFFFFFF), 2))
        return self.x.XGetPixel(image, 0, 0) & 0xFFFFFF


@pytest.fixture(scope="module")
def screen():
    read, write = os.pipe()
    server = subprocess.Popen(["Xvfb", "-displayfd", str(write), "-screen", "0", "1280x800x24", "-nolisten", "tcp"],
                              pass_fds=(write,), stderr=subprocess.DEVNULL)
    os.close(write)
    with os.fdopen(read) as said:
        number = said.readline().strip()
    seen = Screen(f":{number}")
    yield seen
    server.terminate()
    server.wait(10)


def signs(screen) -> list[str]:
    return [title.partition(": ")[2] for _, title in screen.windows() if title.startswith(cue_window.TITLE)]


@needs_a_screen
def test_the_hub_shows_a_sign_in_front_of_every_window_with_no_page_open(hub, screen, monkeypatch):
    monkeypatch.setenv("DISPLAY", screen.name)
    monkeypatch.setenv("LANG", "C.UTF-8")
    monkeypatch.setattr(cue.CUE, "_launch", cue.start_window)
    recording, answering = threading.Event(), threading.Event()

    async def record(_self):
        await asyncio.to_thread(recording.wait, 10)
        return "said.wav"

    async def transcribe(_self, _path):
        await asyncio.to_thread(answering.wait, 10)
        return ""

    monkeypatch.setattr("agents.core.voice.pipeline.VoicePipeline._record_audio", record)
    monkeypatch.setattr("agents.core.voice.stt.STTEngine.transcribe_async", transcribe)
    assert signs(screen) == []

    hub.listen()
    until(lambda: signs(screen) == ["Microphone open: Nerva waits for its wake word"], "no sign for the open microphone")
    until(lambda: hub.cue()["shown"], "the hub does not know that its sign is on the screen")

    over = screen.cover()
    assert over in [window for window, _title in screen.windows()]   # mapped in front; the sign may be back already
    until(lambda: screen.windows()[-1][0] != over and signs(screen), "another program's window hides the sign")
    # what is drawn over that window is the sign itself, its red mark included
    reds = {screen.pixel(x, 800 - cue_window.MARGIN_BOTTOM - 16) for x in range(700, 1264, 4)}
    assert any(c >> 16 > 200 and (c & 0xFF) < 120 for c in reds), "the sign has no red mark"

    hub.heard.word = True
    until(lambda: signs(screen) == ["Nerva is listening"], "the sign does not say that a sentence is recorded")
    recording.set()                    # the wake-word detector keeps the microphone while the answer is made
    until(lambda: signs(screen) == ["Microphone open: Nerva waits for its wake word"], "the sign is late")
    said = hub.ask("GET", "/api/voice/listening")
    assert said["sources"] == {"hub": "thinking"} and said["mic_open"] is True and said["state"] == "armed"
    answering.set()

    hub.ask("POST", "/api/admin/channels/voice/deactivate")
    until(lambda: signs(screen) == [], "the sign stayed after the microphone was closed")
    assert hub.ask("GET", "/api/voice/listening") | {"seq": 0} == {
        "state": "off", "mic_open": False, "sources": {}, "seq": 0, "cue": {"shown": False, "reason": None, "message": ""}}


@needs_a_screen
def test_a_page_on_this_computer_that_holds_its_microphone_has_the_sign_too(hub, screen, monkeypatch):
    """The page may be hidden, or put to sleep by its browser: its lease is what the hub goes by."""
    monkeypatch.setenv("DISPLAY", screen.name)
    monkeypatch.setattr(cue.CUE, "_launch", cue.start_window)
    mic.ARBITER.arm("hud", "tab2", device="remote:hud:tab2")          # a page elsewhere has a screen of its own
    mic.ARBITER.arm("hud", "tab1", device=mic.HOST_DEVICE)
    until(lambda: signs(screen) == ["Microphone open: a Nerva page uses it"], "no sign for the page's microphone")
    mic.ARBITER.stop("hud:tab1")
    until(lambda: signs(screen) == [], "the page let go and the sign stayed")
    mic.ARBITER.stop("hud:tab2")


#: Many a Python on Linux comes without tkinter; the sign is then drawn with the X library.
WITHOUT_TKINTER = "import runpy, sys; sys.modules['tkinter'] = None; sys.argv = sys.argv[1:]; runpy.run_path(sys.argv[0], run_name='__main__')"


@needs_a_screen
@pytest.mark.parametrize("how", [(), ("-c", WITHOUT_TKINTER)], ids=["as this Python is", "without tkinter"])
def test_the_sign_ends_when_the_hub_is_killed(screen, how):
    """A hub that is killed closes nothing, and the system then closes the pipe it wrote to."""
    program = subprocess.Popen([sys.executable, "-I", *how, str(cue.SCRIPT), "ro_RO.UTF-8"], stdin=subprocess.PIPE,
                               stdout=subprocess.PIPE, env={"DISPLAY": screen.name, "PATH": os.environ["PATH"]})
    program.stdin.write(b'not a state\n{"n": 1, "state": "listening", "who": "bucatarie"}\n')
    program.stdin.flush()
    assert json.loads(program.stdout.readline()) == {"n": 1, "shown": True}
    [sign] = signs(screen)
    assert sign.startswith("Nerva ascult") and sign.endswith("(bucatarie)")
    program.stdin.close()
    assert program.wait(5) == 0 and signs(screen) == []


@needs_a_screen
def test_a_screen_that_is_gone_is_a_reason_and_not_a_sign():
    program = subprocess.run([sys.executable, "-I", str(cue.SCRIPT)], input=b'{"n": 1, "state": "armed"}\n',
                             capture_output=True, env={"DISPLAY": ":59999", "PATH": os.environ["PATH"]}, timeout=20)
    assert program.returncode == 3 and json.loads(program.stdout) == {"failed": "no_display"}


@needs_a_screen
def test_the_packaged_app_starts_the_sign_and_not_another_hub(hub, screen, tmp_path, monkeypatch):
    """There ``sys.executable`` is Nerva's own launcher, which takes no Python file."""
    launcher = tmp_path / "nerva"
    launcher.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{cue.SCRIPT.parents[3] / "serve.py"}" "$@"\n', encoding="utf-8")
    launcher.chmod(0o755)
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", str(launcher))
    monkeypatch.setenv("DISPLAY", screen.name)
    monkeypatch.setenv("LC_ALL", "ro_RO.UTF-8")
    program = cue.start_window()
    try:
        program.stdin.write(b'{"n": 1, "state": "listening", "who": ""}\n')
        program.stdin.flush()
        answer = []
        reader = threading.Thread(target=lambda: answer.append(program.stdout.readline()), daemon=True)
        reader.start()
        reader.join(20)
        assert answer and json.loads(answer[0]) == {"n": 1, "shown": True}
        assert [sign[:12] for sign in signs(screen)] == ["Nerva ascult"]
    finally:
        program.kill()
        program.wait()
    until(lambda: signs(screen) == [], "the sign stayed")


class _Monitor(ctypes.Structure):                   # XRRMonitorInfo
    _fields_ = [("name", ctypes.c_ulong), ("primary", ctypes.c_int), ("automatic", ctypes.c_int), ("outputs", ctypes.c_int),
                ("x", ctypes.c_int), ("y", ctypes.c_int), ("width", ctypes.c_int), ("height", ctypes.c_int),
                ("mm_width", ctypes.c_int), ("mm_height", ctypes.c_int), ("output", ctypes.POINTER(ctypes.c_ulong))]


@needs_a_screen
def test_with_two_monitors_of_different_heights_the_sign_is_on_one_and_follows_a_change(screen):
    """X counts the smallest rectangle around all monitors as its screen: its corner may be on none of them."""
    randr, x = ctypes.CDLL("libXrandr.so.2"), screen.x
    x.XInternAtom.restype, randr.XRRGetMonitors.restype = ctypes.c_ulong, ctypes.POINTER(_Monitor)
    count = ctypes.c_int()
    [output] = randr.XRRGetMonitors(screen.display, screen.root, 1, ctypes.byref(count))[0].output[:1]

    def monitor(name: bytes, primary: int, left: int, width: int, height: int, *outputs: int) -> ctypes.c_ulong:
        atom = ctypes.c_ulong(x.XInternAtom(screen.display, name, 0))
        about = _Monitor(name=atom, primary=primary, outputs=len(outputs), x=left, width=width, height=height,
                         mm_width=100, mm_height=100, output=(ctypes.c_ulong * 1)(*outputs))
        randr.XRRSetMonitor(screen.display, screen.root, ctypes.byref(about))
        x.XSync(screen.display, 0)
        return atom

    def place() -> tuple[int, int]:
        """Where the sign ends, to the right and below."""
        [window] = [window for window, title in screen.windows() if title.startswith(cue_window.TITLE)]
        seen = cue_window._Seen()
        x.XGetWindowAttributes(screen.display, ctypes.c_ulong(window), ctypes.byref(seen))
        return seen.x + seen.width + cue_window.MARGIN_RIGHT, seen.y + seen.height + cue_window.MARGIN_BOTTOM

    program = subprocess.Popen([sys.executable, "-I", str(cue.SCRIPT)], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                               env={"DISPLAY": screen.name, "PATH": os.environ["PATH"]})
    names = []

    def shown(number: int) -> tuple[int, int]:
        program.stdin.write(json.dumps({"n": number, "state": "armed"}).encode() + b"\n")
        program.stdin.flush()
        assert json.loads(program.stdout.readline()) == {"n": number, "shown": True}
        return place()

    try:
        assert shown(1) == (1280, 800)
        names += [monitor(b"tall", 0, 0, 640, 800), monitor(b"low", 1, 640, 640, 480, output)]
        assert shown(2) == (1280, 480)
    finally:
        for name in names:
            randr.XRRDeleteMonitor(screen.display, screen.root, name)
        x.XSync(screen.display, 0)
        program.stdin.close()
        program.wait(5)


# ── when no sign can be shown ───────────────────────────────────────────────────

WINDOW = """
import json, os, sys
with open(os.path.join({folder!r}, "ran"), "a") as log:
    log.write(json.dumps(dict(os.environ)) + "\\n")
for line in sys.stdin:
    if os.path.exists(os.path.join({folder!r}, "hang")):
        continue
    print(json.dumps({{"n": json.loads(line)["n"], "shown": not os.path.exists(os.path.join({folder!r}, "unseen"))}}), flush=True)
"""


@pytest.fixture
def stand_in(hub, tmp_path, monkeypatch):
    """The sign as a script that writes down its environment, hangs, or is not seen, as told."""
    script = tmp_path / "window.py"
    script.write_text(WINDOW.format(folder=str(tmp_path)), encoding="utf-8")
    monkeypatch.setattr(cue, "SCRIPT", script)
    monkeypatch.setattr(cue.CUE, "_launch", cue.start_window)
    monkeypatch.setenv("DISPLAY", ":7")
    return tmp_path


def runs(folder) -> list[dict]:
    log = folder / "ran"
    return [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()] if log.exists() else []


def test_a_sign_that_is_killed_is_said_to_be_gone_and_comes_back(hub, stand_in, monkeypatch):
    monkeypatch.setattr(cue, "RETRY_S", (1.0,))
    hub.listen()
    until(lambda: hub.cue()["shown"], "no sign")
    cue.CUE._window.process.kill()
    gone = until(lambda: (now := hub.cue())["shown"] is False and now["reason"] == "exited" and now, "a dead sign counts as shown")
    assert gone["message"] == "the sign ended and is started again"
    until(lambda: hub.cue() == {"shown": True, "reason": None, "message": ""}, "the sign did not come back")
    assert len(runs(stand_in)) == 2


def test_a_sign_that_hangs_is_replaced(hub, stand_in, monkeypatch):
    monkeypatch.setattr(cue, "ANSWER_S", 0.3)
    hub.listen()
    until(lambda: hub.cue()["shown"], "no sign")
    first = cue.CUE._window.process
    (stand_in / "hang").touch()
    until(lambda: hub.cue()["reason"] == "not_answering", "a sign that hangs counts as shown")
    assert first.poll() is not None, "two signs would stay on the screen"
    (stand_in / "hang").unlink()
    until(lambda: hub.cue()["shown"], "the sign did not come back")


def test_a_sign_that_the_system_does_not_show_is_not_called_shown(hub, stand_in):
    (stand_in / "unseen").touch()
    hub.listen()
    until(lambda: hub.cue()["reason"] == "not_visible", "an unseen sign has no reason")
    assert hub.cue()["shown"] is False and len(runs(stand_in)) == 1


def test_the_program_of_the_sign_gets_the_way_to_the_screen_and_no_key(hub, stand_in, monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "sk-not-for-a-window")
    monkeypatch.setenv("NERVA_USER_TOKEN", "not-for-a-window")
    hub.listen()
    [environment] = until(lambda: runs(stand_in), "no sign")
    assert environment["DISPLAY"] == ":7" and "not-for-a-window" not in json.dumps(environment)
    assert set(environment) - {"LC_CTYPE", "SYSTEMDRIVE"} <= {*cue._SYSTEM, *cue._SCREEN}


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="only Linux names its screen in the environment")
def test_without_a_screen_the_hub_says_so_beside_its_microphones_and_looks_again(hub, stand_in, monkeypatch, caplog):
    monkeypatch.delenv("DISPLAY")
    session = stand_in / "session"
    session.write_text("LANG=C.UTF-8\nSOME_KEY=not-for-a-window\n", encoding="utf-8")
    systemctl = stand_in / "systemctl"
    systemctl.write_text(f'#!/bin/sh\n[ "$1 $2" = "--user show-environment" ] && cat "{session}"\n', encoding="utf-8")
    systemctl.chmod(0o755)
    monkeypatch.setattr("agents.core.service_status.systemctl_path", lambda: str(systemctl))
    hub.listen()
    until(lambda: hub.cue()["reason"] == "no_display", "no reason is given")
    shown = hub.ask("GET", "/api/voice/mic")
    assert shown["devices"][0]["holder"]["surface"] == "host:hub"
    assert shown["cue"]["shown"] is False and "has no screen here" in shown["cue"]["message"]
    time.sleep(0.5)                                     # it looks again, and does not say it again
    assert sum("no sign of it is on this screen" in line for line in caplog.messages) == 1
    # the owner signed in after the hub had started, as a service of theirs
    session.write_text("DISPLAY=:8\nSOME_KEY=not-for-a-window\n", encoding="utf-8")
    until(lambda: hub.cue()["shown"], "the sign does not come when a screen does")
    assert runs(stand_in)[-1]["DISPLAY"] == ":8" and "not-for-a-window" not in json.dumps(runs(stand_in))


def test_the_sign_can_be_switched_off_and_on_while_the_microphone_is_open(hub, stand_in):
    from agents.core import settings_db

    hub.listen()
    until(lambda: hub.cue()["shown"], "no sign")
    settings_db.put_category("voice", {"mic_cue": False})
    until(lambda: hub.cue()["reason"] == "turned_off", "the switch does nothing")
    settings_db.put_category("voice", {"mic_cue": True})
    until(lambda: hub.cue()["shown"], "the switch does not turn it on again")


def test_a_microphone_that_is_lost_has_no_sign_until_it_is_open_again(hub, stand_in, monkeypatch):
    monkeypatch.setattr(wake_word.Backoff, "failure", lambda _self: 0.2)
    hub.listen()
    until(lambda: hub.cue()["shown"], "no sign")
    hub.sound.plugged = False
    until(lambda: hub.ask("GET", "/api/voice/listening")["mic_open"] is False and cue.CUE._window is None, "a sign without a microphone")
    hub.sound.plugged = True
    until(lambda: hub.cue()["shown"], "no sign for the microphone that came back")


# ── what decides whether a sign is due ──────────────────────────────────────────


def test_a_satellite_that_listens_is_named_and_a_stuck_one_does_not_stay():
    now = [0.0]
    state = listening.ListeningState(clock=lambda: now[0])
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(listening, "STATE", state)
        assert cue.open_microphone() is None
        state.set_state("satellite:kitchen", "listening")
        assert cue.open_microphone() == ("listening", "kitchen")
        state.set_held(listening.HUB, True)
        now[0] += listening.STALE_SECONDS + 1
        assert cue.open_microphone() == ("armed", "")
        state.set_state(listening.HUB, "listening")
        assert cue.open_microphone() == ("listening", "")
        state.set_state(listening.HUB, "speaking")
        assert cue.open_microphone() == ("armed", ""), "the wake word is still waited for"
        state.set_held(listening.HUB, False)
        assert cue.open_microphone() is None


def test_a_sentence_that_is_still_recorded_when_voice_is_switched_off_keeps_its_sign(monkeypatch):
    """The recording holds the microphone by itself, up to 15 seconds, whatever becomes of the wake-word listener."""
    from agents.core.voice.pipeline import VoicePipeline

    monkeypatch.setattr(listening, "STATE", listening.ListeningState())
    pipeline = VoicePipeline()
    recording, spoken = threading.Event(), threading.Event()

    def record(_self):
        recording.set()
        spoken.wait(10)

    monkeypatch.setattr(VoicePipeline, "_record_audio_blocking", record)

    async def scenario():
        turn = asyncio.create_task(pipeline._record_audio())
        await asyncio.to_thread(recording.wait, 10)
        pipeline.detector.stop()
        during = cue.open_microphone()
        turn.cancel()                         # the thread, and the microphone with it, does not end by that
        await asyncio.gather(turn, return_exceptions=True)
        cancelled = cue.open_microphone()
        spoken.set()
        await asyncio.to_thread(until, lambda: cue.open_microphone() is None, "a sign without a microphone")
        return during, cancelled

    assert asyncio.run(scenario()) == (("armed", ""), ("armed", ""))


def test_a_microphone_that_is_only_allowed_and_not_open_has_no_sign():
    from agents.core.voice import mic as leases

    board = leases.MicArbiter(allowed=lambda: ["host", "hud"], audit=lambda *_: None)
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(listening, "STATE", listening.ListeningState())
        patch.setattr(leases, "ARBITER", board)
        board.arm("host", "hub", device="host")          # its device may be missing: the detector says when it is open
        assert cue.open_microphone() is None


def test_a_page_whose_timers_run_once_a_minute_keeps_its_microphone_and_its_sign():
    """That is how a browser treats a page that was hidden for five minutes, and it may still record."""
    now = [0.0]
    board = mic.MicArbiter(clock=lambda: now[0], allowed=lambda: ["hud"], audit=lambda *_: None)
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(listening, "STATE", listening.ListeningState())
        patch.setattr(mic, "ARBITER", board)
        for _ in range(3):
            board.arm("hud", "tab1", device="host")
            now[0] += 60
            assert cue.open_microphone() == ("page", "")
        now[0] += 60                                      # the page is gone
        assert cue.open_microphone() is None


def test_the_words_follow_the_language_of_the_system():
    assert cue_window.language("ro_RO.UTF-8") == cue_window.language("ro") == "ro"
    assert cue_window.text_for("listening", "", "ro") == "Nerva ascultă"
    assert set(cue_window.TEXTS["ro"]) == set(cue_window.TEXTS["en"]) == {"listening", "armed", "page"}
