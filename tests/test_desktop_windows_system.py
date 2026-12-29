"""What the Windows driver asks of Windows for the sound, the brightness, the media keys, the lock
and the display. Core Audio is a pretend one built as Windows builds it, a table of functions
behind a pointer, so the calls themselves are the real ones. The same on a real Windows:
``scripts/desktop_acceptance.py``.
"""
from __future__ import annotations

import ctypes
import subprocess
import uuid
from types import SimpleNamespace

import pytest

from agents.core.desktop_drivers import DriverError, windows_input, windows_system

OUT = ctypes.POINTER(ctypes.c_void_p)
SPEAKER_CLASS = uuid.UUID("bcde0395-e52f-467c-8e3d-c4579291692e")      # MMDeviceEnumerator
VOLUME = uuid.UUID("5cdf2c82-841e-4546-9722-0cf74078229a")             # IAudioEndpointVolume


def _id(pointer) -> uuid.UUID:
    return uuid.UUID(bytes_le=bytes(pointer.contents))


class Audio:
    """One sound output. ``open`` counts the objects that were handed out and not given back."""

    def __init__(self) -> None:
        self.level, self.muted, self.open, self.set_up = 0.7, False, 0, 0
        self.output, self.deaf, self.begun = True, False, 0
        self.steps = 0                                       # a device that has only so many levels
        self._kept = []
        self.volume = self._object({
            7: ((ctypes.c_float, ctypes.c_void_p), self._set_level), 9: ((ctypes.POINTER(ctypes.c_float),), self._get_level),
            14: ((ctypes.c_int, ctypes.c_void_p), self._set_mute), 15: ((ctypes.POINTER(ctypes.c_int),), self._get_mute)})
        self.device = self._object({
            3: ((ctypes.POINTER(ctypes.c_ubyte * 16), ctypes.c_uint32, ctypes.c_void_p, OUT), self._activate)})
        self.devices = self._object({4: ((ctypes.c_int, ctypes.c_int, OUT), self._default)})

    def _object(self, methods):
        table = (ctypes.c_void_p * 32)()
        for place, (types, function) in {**methods, 2: ((), self._release)}.items():
            call = windows_system._PROTOTYPE(ctypes.c_int32, ctypes.c_void_p, *types)(lambda _this, *a, f=function: f(*a))
            table[place] = ctypes.cast(call, ctypes.c_void_p).value
            self._kept.append(call)
        this = ctypes.pointer(ctypes.cast(table, ctypes.c_void_p))
        self._kept += [table, this]
        return ctypes.cast(this, ctypes.c_void_p).value

    def _hand_out(self, out, what):
        out[0], self.open = what, self.open + 1
        return 0

    def _release(self):
        self.open -= 1
        return self.open

    def _default(self, flow, _role, out):
        return self._hand_out(out, self.device) if self.output and flow == 0 else -2147023728      # E_NOTFOUND

    def _activate(self, wanted, _context, _options, out):
        return self._hand_out(out, self.volume) if _id(wanted) == VOLUME else -2147467262           # E_NOINTERFACE

    def _set_level(self, level, _by):
        level = round(level * self.steps) / self.steps if self.steps else level
        self.level = self.level if self.deaf else level
        return 0

    def _get_level(self, out):
        out[0] = self.level
        return 0

    def _set_mute(self, on, _by):
        self.muted = self.muted if self.deaf else bool(on)
        return 0

    def _get_mute(self, out):
        out[0] = self.muted
        return 0

    # ── ole32 ────────────────────────────────────────────────────────────
    def CoInitializeEx(self, _reserved, _how):
        self.set_up += self.begun >= 0
        return self.begun

    def CoUninitialize(self):
        self.set_up -= 1

    def CoCreateInstance(self, wanted, _outer, _context, _interface, out):
        assert uuid.UUID(bytes_le=bytes(wanted._obj)) == SPEAKER_CLASS
        return self._hand_out(ctypes.cast(out, OUT), self.devices)


@pytest.fixture
def audio(monkeypatch):
    made = Audio()
    monkeypatch.setattr(windows_system, "_ole32", lambda: made)
    yield made
    assert (made.open, made.set_up) == (0, 0), "something was kept open"


@pytest.fixture
def user32(monkeypatch):
    """The user32 and kernel32 of a pretend Windows. ``says`` is what each call answers."""
    log, says = [], {"LockWorkStation": 1, "PostMessageW": 1}

    def function(name):
        return lambda *args: log.append((name, *args)) or says.get(name)

    def folder(buffer, _size):
        buffer.value = "C:\\Windows\\system32"
        return len(buffer.value)

    monkeypatch.setattr(windows_input, "_api", lambda: SimpleNamespace(
        user32=SimpleNamespace(**{name: function(name) for name in ("keybd_event", "LockWorkStation", "PostMessageW")}),
        kernel32=SimpleNamespace(GetSystemDirectoryW=folder)))
    return SimpleNamespace(log=log, says=says)


@pytest.mark.parametrize("level", [0, 1, 29, 30, 58, 100])
def test_the_volume_is_set_to_exactly_the_level_asked_for(audio, level):
    assert windows_system.volume_set(level) == {"level": level, "muted": False}
    assert audio.level == pytest.approx(level / 100)
    assert windows_system.sound_now() == {"level": level, "muted": False}


def test_mute_goes_on_and_off_and_the_volume_does_not_switch_the_sound_on(audio):
    assert windows_system.volume_mute(True) == {"level": 70, "muted": True}
    assert windows_system.volume_set(30) == {"level": 30, "muted": True}
    assert windows_system.volume_mute(False) == {"level": 30, "muted": False}


def test_a_thread_that_was_set_up_in_another_way_is_used_and_left_as_it_is(audio):
    audio.begun = -2147417850                                                                         # RPC_E_CHANGED_MODE
    assert windows_system.volume_set(30)["level"] == 30


def test_no_output_and_a_sound_that_stays_as_it_was_are_not_called_done(audio):
    audio.deaf = True
    for change in (lambda: windows_system.volume_set(30), lambda: windows_system.volume_mute(True)):
        with pytest.raises(DriverError, match="sound_not_changed"):
            change()
    audio.output = False
    with pytest.raises(DriverError, match="no_sound_output"):
        windows_system.volume_set(30)


def test_a_media_key_is_pressed_and_let_go(user32):
    for press, key in ((windows_system.media_playpause, 0xB3), (windows_system.media_next, 0xB0),
                       (windows_system.media_prev, 0xB1)):
        user32.log.clear()
        press()
        assert user32.log == [("keybd_event", key, 0, 1, 0), ("keybd_event", key, 0, 3, 0)]


def test_the_lock_and_the_display_are_asked_once_and_a_no_is_a_refusal(user32):
    windows_system.lock_screen()
    windows_system.sleep_display()
    assert user32.log == [("LockWorkStation",), ("PostMessageW", 0xFFFF, 0x0112, 0xF170, 2)]
    user32.says.update(LockWorkStation=0, PostMessageW=0)
    for ask, reason in ((windows_system.lock_screen, "lock_refused"), (windows_system.sleep_display, "display_sleep_refused")):
        with pytest.raises(DriverError, match=reason):
            ask()


def test_the_brightness_goes_to_windows_own_powershell_as_one_number_without_the_hubs_keys(user32, monkeypatch):
    monkeypatch.setenv("OPENROUTER_API_KEY", "hub-only")
    ran, answer = [], SimpleNamespace(returncode=0)
    monkeypatch.setattr(windows_system.subprocess, "run", lambda argv, **how: ran.append((argv, how)) or answer)
    windows_system.brightness_set(55)
    [(argv, how)] = ran
    assert argv[0] == "C:\\Windows\\system32\\WindowsPowerShell\\v1.0\\powershell.exe"
    assert argv[1:4] == ["-NoProfile", "-NonInteractive", "-Command"] and "Brightness=[byte]55}" in argv[4]
    assert "OPENROUTER_API_KEY" not in how["env"] and not how.get("shell")
    answer.returncode = 1                                                 # a desk screen has no such setting
    with pytest.raises(DriverError, match="brightness_unsupported"):
        windows_system.brightness_set(55)


@pytest.mark.parametrize("problem, reason", [
    (FileNotFoundError(), "brightness_unsupported"), (subprocess.TimeoutExpired("x", 1), "no_answer_in_time")])
def test_a_powershell_that_is_missing_or_hangs_is_a_named_refusal(user32, monkeypatch, problem, reason):
    def fails(*_args, **_how):
        raise problem

    monkeypatch.setattr(windows_system.subprocess, "run", fails)
    with pytest.raises(DriverError, match=reason):
        windows_system.brightness_set(55)


@pytest.mark.parametrize("output, steps", [(True, 0), (True, 24), (False, 0)])
async def test_the_trial_on_a_real_screen_puts_the_volume_back(audio, monkeypatch, tmp_path, output, steps):
    """The check of ``scripts/desktop_acceptance.py``, over the driver and the pretend sound."""
    from agents.core import desktop_session
    from agents.core.autonomy.policy import AutonomyPolicy
    from agents.core.desktop_drivers import DriverChoice
    from agents.core.desktop_host import WindowsDesktopDriver
    from agents.core.kernel import authorize
    from agents.core.routers import multimodal
    from scripts.desktop_acceptance import Trial
    from tests.support.pretend_desktop import PretendDesktop

    for flag in ("JARVIS_DESKTOP_HOST", "JARVIS_DESKTOP_ISOLATED", "JARVIS_UNIFIED_ACTION_API", "JARVIS_ACTION_KERNEL"):
        monkeypatch.setenv(flag, "1")
    desktop, levels = PretendDesktop(), []
    desktop.volume_set = lambda level: levels.append(level) or windows_system.volume_set(level)
    desktop.volume_mute = windows_system.volume_mute
    monkeypatch.setattr(desktop_session, "_session", desktop_session.DesktopSession(tmp_path / "taken.json"))
    monkeypatch.setattr(multimodal, "driver_for_host", lambda *_a, **_k: DriverChoice(
        True, "windows", driver=WindowsDesktopDriver(host_enabled=True, isolated=True, backend_factory=lambda: desktop)))
    trial = object.__new__(Trial)                                # without the two real windows
    trial._policy, trial._authorize, trial.rows = AutonomyPolicy(), authorize, []
    trial.one = trial.two = SimpleNamespace(title="Nerva test")
    audio.output, audio.steps = output, steps
    if steps:
        audio.level = 17 / steps                             # 71 percent, and 30 becomes 29
    was = round(audio.level * 100)
    await trial.check("the volume", trial.sets_the_volume_and_puts_it_back)
    [row] = trial.rows
    assert row["holds"] is True, row
    assert ("no sound output" in row.get("note", "")) is not output
    assert levels == ([30, was] if output else [30]) and round(audio.level * 100) == was
