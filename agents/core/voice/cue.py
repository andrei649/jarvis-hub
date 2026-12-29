"""H222 — the hub's own sign that a microphone is open, on the screen of the computer it runs on.

Every other sign lives in a page or in the desktop app, and is gone when that is closed, hidden or put to
sleep. The hub is the program that has the microphone, so it shows one itself: a small window that stays
in front (:mod:`agents.core.voice.cue_window`), a program of its own that ends with the hub.

- **When.** While the hub or a satellite listens or waits for the wake word (:mod:`.listening`), and while a
  page on this computer holds the computer's microphone (:mod:`.mic`). A page or a phone elsewhere has a
  microphone and a screen of its own.
- **Believed only when answered.** ``shown`` is true after the window has said that it is on the screen, and
  it is asked again every :data:`PING_S`. One that ended or hangs is replaced, after 1, 5 and 15 seconds and
  then every minute for as long as the microphone is open.
- **Never silent about a failure.** :func:`status` names the reason (:data:`REASONS`): it is in
  ``GET /api/voice/listening``, beside the microphones in the voice settings, and in the log once.
- The setting ``voice.mic_cue`` turns the window off.
"""
from __future__ import annotations

import json
import logging
import subprocess  # nosec B404 - this file's own window program and systemctl, fixed argv, no shell
import sys
import threading
import time
from collections.abc import Callable
from pathlib import Path

from agents.core.env_config import env_flag, env_str

from . import listening, mic

logger = logging.getLogger("jarvis.voice.cue")

SCRIPT = Path(__file__).with_name("cue_window.py")
TICK_S = 0.5
PING_S = 5.0
ANSWER_S = 5.0
#: The first answer comes after the program has started, which a busy computer takes long for.
START_S = 30.0
RETRY_S = (1.0, 5.0, 15.0, 60.0)
#: A window that stayed this long was a good one: the next loss is a first one again.
STEADY_S = 60.0
#: What the window's program is given of the hub's environment: the way to a screen, and nothing else.
_SCREEN = ("DISPLAY", "XAUTHORITY", "WAYLAND_DISPLAY", "XDG_RUNTIME_DIR")
_SYSTEM = ("PATH", "HOME", "LANG", "LC_ALL", "SYSTEMROOT", "WINDIR", "TEMP", "TMP", "USERPROFILE", "APPDATA", "LOCALAPPDATA")
#: code -> what it means, and what to do.
REASONS = {
    "starting": "the sign is being put on the screen",
    "turned_off": "the sign is switched off (voice.mic_cue)",
    "no_display": "Nerva's hub has no screen here: it runs without a desktop, or as a service of the system",
    "no_tkinter": "this Python cannot draw a window: install tkinter (on Debian and Ubuntu the package python3-tk)",
    "not_visible": "the system does not show the sign",
    "not_answering": "the sign stopped answering and is started again",
    "exited": "the sign ended and is started again",
    "not_started": "this hub does not show the sign: it has not finished starting, or it is closing",
    "testing": "tests open no windows",
}


class CannotShow(Exception):
    """No window can be started; the text is a code of :data:`REASONS`."""


def open_microphone() -> tuple[str, str] | None:
    """``(state, who)`` while a microphone that this computer should show is open, else None."""
    snap = listening.snapshot()
    if snap["state"] == "listening":
        heard = sorted(source for source, state in snap["sources"].items() if state == "listening")
        return "listening", "" if listening.HUB in heard else heard[0].partition(":")[2]
    if snap["mic_open"]:
        return "armed", ""
    holder = mic.ARBITER.holder(mic.HOST_DEVICE)
    # the hub's own lease says that it may open the microphone, not that it has: that is said above
    return ("page", "") if holder and holder["kind"] != "host" else None


def _screen_of_the_session() -> dict[str, str]:
    """Where the owner's desktop is, for a hub that started before anyone signed in (a user service)."""
    from agents.core.service_status import systemctl_path

    if (binary := systemctl_path()) is None:
        return {}
    try:
        out = subprocess.run([binary, "--user", "show-environment"], stdin=subprocess.DEVNULL,  # nosec B603
                             capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=3, check=False).stdout
    except (OSError, subprocess.SubprocessError):
        return {}
    pairs = (line.partition("=") for line in out.splitlines())
    return {name: value for name, _, value in pairs if name in _SCREEN and value}


def window_env() -> dict[str, str]:
    """The environment of the window's program. :class:`CannotShow` where there is no screen."""
    env = {name: value for name in (*_SYSTEM, *_SCREEN) if (value := env_str(name))}
    if sys.platform.startswith("linux") and not env.get("DISPLAY"):
        env.update(_screen_of_the_session())
        if not env.get("DISPLAY"):
            raise CannotShow("no_display")
    return env


def _command() -> list[str]:
    """The packaged app is no Python that takes a file: its launcher (serve.py) knows the switch."""
    return [sys.executable, "--nerva-mic-cue"] if getattr(sys, "frozen", False) else [sys.executable, "-I", str(SCRIPT)]


def start_window() -> subprocess.Popen:
    env = window_env()
    return subprocess.Popen(  # nosec B603 - this Python and a file beside this one
        [*_command(), env.get("LC_ALL") or env.get("LANG") or ""], env=env,
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, close_fds=True,
        # a Ctrl+C in the hub's terminal is for the hub: the sign stays until the microphone is closed
        start_new_session=True, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))


def _launch() -> subprocess.Popen:
    if env_flag("JARVIS_TESTING"):
        raise CannotShow("testing")
    return start_window()


class _Window:
    """One run of the window's program, and what it answered."""

    def __init__(self, process: subprocess.Popen, heard: Callable[[], None]) -> None:
        self.process, self._heard = process, heard
        self.asked = self.answered = 0
        self.asked_at = 0.0
        self.shown_since: float | None = None
        self.waits_since: float | None = None
        self.told: tuple[str, str] | None = None
        self.shown = False
        self.failed: str | None = None
        self._reader = threading.Thread(target=self._listen, name="mic-cue-answers", daemon=True)
        self._reader.start()

    def _listen(self) -> None:
        for line in self.process.stdout:
            try:
                answer = json.loads(line)
            except ValueError:
                continue
            if answer.get("failed"):
                self.failed = str(answer["failed"])
            elif isinstance(answer.get("n"), int):
                self.answered, self.shown = answer["n"], answer.get("shown") is True
            self._heard()
        self._heard()

    def tell(self, state: tuple[str, str], now: float) -> None:
        self.asked += 1
        self.asked_at, self.told = now, state
        if self.waits_since is None:
            self.waits_since = now
        line = json.dumps({"n": self.asked, "state": state[0], "who": state[1]}) + "\n"
        try:
            self.process.stdin.write(line.encode())
            self.process.stdin.flush()
        except (OSError, ValueError):
            pass                             # it ended: the next look at it says so

    def close(self) -> None:
        for end in (self.process.stdin.close, lambda: self.process.wait(1)):
            try:
                end()
            except (OSError, ValueError, subprocess.TimeoutExpired):
                self.process.kill()
        self.process.wait()
        self._reader.join(1)
        self.process.stdout.close()


class Cue:
    """Keeps the window on the screen while a microphone is open, from a thread of its own: the voice
    paths only wake it, and nothing of them waits for a window."""

    def __init__(self, *, launch: Callable[[], subprocess.Popen] = _launch,
                 wanted: Callable[[], tuple[str, str] | None] = open_microphone,
                 clock: Callable[[], float] = time.monotonic) -> None:
        self._launch, self._wanted, self._clock = launch, wanted, clock
        self._thread: threading.Thread | None = None
        self._wake, self._stop = threading.Event(), threading.Event()
        self._window: _Window | None = None
        self._tries, self._retry_at = 0, 0.0
        self._reason: str | None = None
        self._logged: str | None = None
        self._on, self._asked_on = True, float("-inf")

    def start(self) -> None:
        if self._thread is not None:
            return
        self._stop.clear()
        listening.subscribe(self._changed)
        self._thread = threading.Thread(target=self._run, name="mic-cue", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        listening.unsubscribe(self._changed)
        self._stop.set()
        self._wake.set()
        thread, self._thread = self._thread, None
        if thread is not None:
            thread.join(5)

    def status(self) -> dict:
        """``shown`` and, while a microphone is open and no sign is on the screen, ``reason`` and ``message``."""
        window = self._window
        shown = bool(window and window.shown and window.process.poll() is None and self._thread is not None)
        reason = None
        if not shown and self._wanted() is not None:
            reason = "not_started" if self._thread is None else self._reason or "starting"
        return {"shown": shown, "reason": reason, "message": REASONS.get(reason, "") if reason else ""}

    def _changed(self, _snapshot: dict) -> None:
        self._wake.set()

    def _run(self) -> None:
        try:
            while not self._stop.is_set():
                try:
                    self._step()
                except Exception:
                    logger.exception("the sign for an open microphone failed")
                    self._lost("exited")
                self._wake.wait(TICK_S)
                self._wake.clear()
        finally:
            self._close()

    def _step(self) -> None:
        state, now = self._wanted(), self._clock()
        if state is None or not self._switched_on(now):
            self._close()
            self._tries, self._retry_at = 0, 0.0
            self._reason = None if state is None else "turned_off"
            return
        if self._window is None:
            if now < self._retry_at:
                return
            try:
                self._window = _Window(self._launch(), self._wake.set)
            except (CannotShow, OSError) as why:
                self._lost(str(why) if isinstance(why, CannotShow) else "exited")
                return
        window = self._window
        if window.process.poll() is not None:
            window.close()                   # its last words are read before it is judged
            self._lost(window.failed or "exited")
            return
        if window.answered >= window.asked:
            window.waits_since = None
            if window.asked:
                self._answered(window, now)
        elif window.waits_since is not None and now - window.waits_since > (ANSWER_S if window.answered else START_S):
            self._lost("not_answering")
            return
        if window.told != state or now - window.asked_at >= PING_S:
            window.tell(state, now)

    def _switched_on(self, now: float) -> bool:
        """The setting, read again as often as the window is asked."""
        if now - self._asked_on >= PING_S:
            from agents.core import settings_db

            self._on, self._asked_on = settings_db.get_value("voice", "mic_cue", True) is not False, now
        return self._on

    def _answered(self, window: _Window, now: float) -> None:
        self._reason = None if window.shown else "not_visible"
        if not window.shown:
            window.shown_since = None
            self._say_once("not_visible")
        elif window.shown_since is None:
            window.shown_since = now
        elif now - window.shown_since >= STEADY_S:
            self._tries, self._logged = 0, None

    def _lost(self, reason: str) -> None:
        self._close()
        self._retry_at = self._clock() + RETRY_S[min(self._tries, len(RETRY_S) - 1)]
        self._tries += 1
        self._reason = reason
        self._say_once(reason)

    def _say_once(self, reason: str) -> None:
        if reason != self._logged and reason != "testing":
            logger.warning("A microphone is open and no sign of it is on this screen: %s", REASONS.get(reason, reason))
        self._logged = reason

    def _close(self) -> None:
        window, self._window = self._window, None
        if window is not None:
            window.close()


#: The hub's one sign: started and stopped with the hub (``agents/web.py``).
CUE = Cue()


def status() -> dict:
    return CUE.status()
