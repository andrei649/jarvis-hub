"""windows_system.py: sound, brightness, media keys, the lock and the display on Windows.

These steps act on the computer itself, so they name no window and no control. The sound goes
through Core Audio and the rest through user32, both from the standard library. The brightness of
a built-in screen is only offered by WMI, which PowerShell asks here with a fixed command. Importable
anywhere: a library is loaded by the first call that needs it.
"""

from __future__ import annotations

import contextlib
import ctypes
import functools
import ntpath
import os
import subprocess  # nosec B404 - one fixed question to Windows, never a shell
import uuid
from collections.abc import Iterator
from typing import Any

from agents.core.desktop_drivers import windows_input
from agents.core.desktop_drivers.contract import DriverError

_HRESULT = ctypes.c_int32
_POINTER = ctypes.c_void_p
#: How Windows calls a method of a COM object. Elsewhere, where only tests get here, the C way.
_PROTOTYPE = getattr(ctypes, "WINFUNCTYPE", ctypes.CFUNCTYPE)
_Guid = ctypes.c_ubyte * 16

_ENUMERATOR_CLASS = "bcde0395-e52f-467c-8e3d-c4579291692e"
_ENUMERATOR = "a95664d2-9614-4f35-a746-de8db63617e6"
_ENDPOINT_VOLUME = "5cdf2c82-841e-4546-9722-0cf74078229a"
_ANY_CONTEXT, _MULTITHREADED = 23, 0
_PLAYS, _FOR_MEDIA = 0, 1
# The place of each method in its interface (mmdeviceapi.h, endpointvolume.h).
_RELEASE = 2
_GET_DEFAULT_ENDPOINT = 4
_ACTIVATE = 3
_SET_LEVEL, _GET_LEVEL, _SET_MUTE, _GET_MUTE = 7, 9, 14, 15

#: How far the volume may end from the level asked for: a device that only has steps rounds a little.
ROUNDS_BY = 2

_KEY_EXTENDED, _KEY_UP = 0x0001, 0x0002
_NEXT, _PREVIOUS, _PLAY_PAUSE = 0xB0, 0xB1, 0xB3
_EVERY_WINDOW, _SYSTEM_COMMAND, _MONITOR_POWER, _POWER_OFF = 0xFFFF, 0x0112, 0xF170, 2

_BRIGHTNESS_WITHIN = 30.0
#: ``%d`` is the only thing that changes, and it is a whole number from 0 to 100.
_SET_BRIGHTNESS = (
    "$ErrorActionPreference='Stop';"
    "$screens=@(Get-CimInstance -Namespace root/WMI -ClassName WmiMonitorBrightnessMethods);"
    "if($screens.Count -eq 0){exit 1};"
    "foreach($one in $screens){Invoke-CimMethod -InputObject $one -MethodName WmiSetBrightness"
    " -Arguments @{Timeout=[uint32]0;Brightness=[byte]%d}|Out-Null}"
)


@functools.cache
def _ole32() -> Any:
    library = ctypes.WinDLL("ole32")                                    # type: ignore[attr-defined]
    guid = ctypes.POINTER(_Guid)
    library.CoInitializeEx.restype, library.CoInitializeEx.argtypes = _HRESULT, (_POINTER, ctypes.c_uint32)
    library.CoUninitialize.restype, library.CoUninitialize.argtypes = None, ()
    library.CoCreateInstance.restype = _HRESULT
    library.CoCreateInstance.argtypes = (guid, _POINTER, ctypes.c_uint32, guid, ctypes.POINTER(_POINTER))
    return library


def _guid(text: str) -> Any:
    return _Guid.from_buffer_copy(uuid.UUID(text).bytes_le)


def _call(this: Any, place: int, types: tuple, *args: Any) -> int:
    """One method of a COM object. A failure is a DriverError without its number."""
    table = ctypes.cast(this, ctypes.POINTER(ctypes.POINTER(_POINTER)))[0]
    answer = _PROTOTYPE(_HRESULT, _POINTER, *types)(table[place])(this, *args)
    if answer < 0:
        raise DriverError("sound_not_changed")
    return int(answer)


@contextlib.contextmanager
def _sound() -> Iterator[Any]:
    """The volume control of the output that Windows plays media on."""
    ole32, held = _ole32(), []
    out = ctypes.POINTER(_POINTER)
    # This may be any thread. When it was set up in another way before, that way serves too
    # and is not ours to end.
    begun = ole32.CoInitializeEx(None, _MULTITHREADED)
    try:
        devices, device, volume = _POINTER(), _POINTER(), _POINTER()
        if ole32.CoCreateInstance(ctypes.byref(_guid(_ENUMERATOR_CLASS)), None, _ANY_CONTEXT,
                                  ctypes.byref(_guid(_ENUMERATOR)), ctypes.byref(devices)) < 0:
            raise DriverError("no_sound_output")
        held.append(devices)
        try:
            _call(devices, _GET_DEFAULT_ENDPOINT, (ctypes.c_int, ctypes.c_int, out),
                  _PLAYS, _FOR_MEDIA, ctypes.byref(device))
            held.append(device)
            _call(device, _ACTIVATE, (ctypes.POINTER(_Guid), ctypes.c_uint32, _POINTER, out),
                  ctypes.byref(_guid(_ENDPOINT_VOLUME)), _ANY_CONTEXT, None, ctypes.byref(volume))
            held.append(volume)
        except DriverError:
            raise DriverError("no_sound_output") from None
        yield volume
    finally:
        for one in reversed(held):
            _call(one, _RELEASE, ())
        if begun >= 0:
            ole32.CoUninitialize()


def _level(volume: Any) -> int:
    now = ctypes.c_float()
    _call(volume, _GET_LEVEL, (ctypes.POINTER(ctypes.c_float),), ctypes.byref(now))
    return round(now.value * 100)


def _muted(volume: Any) -> bool:
    now = ctypes.c_int()
    _call(volume, _GET_MUTE, (ctypes.POINTER(ctypes.c_int),), ctypes.byref(now))
    return bool(now.value)


def sound_now() -> dict[str, Any]:
    """The volume and whether the sound is off, without changing either."""
    with _sound() as volume:
        return {"level": _level(volume), "muted": _muted(volume)}


def volume_set(level: int) -> dict[str, Any]:
    """Set the volume and say what Windows reports after it. It does not switch the sound on."""
    with _sound() as volume:
        _call(volume, _SET_LEVEL, (ctypes.c_float, _POINTER), level / 100, None)
        now = _level(volume)
        if abs(now - level) > ROUNDS_BY:
            raise DriverError("sound_not_changed")
        return {"level": now, "muted": _muted(volume)}


def volume_mute(on: bool) -> dict[str, Any]:
    with _sound() as volume:
        _call(volume, _SET_MUTE, (ctypes.c_int, _POINTER), int(on), None)
        if _muted(volume) is not on:
            raise DriverError("sound_not_changed")
        return {"level": _level(volume), "muted": on}


def _system_folder() -> str:
    """Asked of Windows itself: a variable or PATH could name another program."""
    buffer = ctypes.create_unicode_buffer(260)
    length = windows_input._api().kernel32.GetSystemDirectoryW(buffer, len(buffer))
    if not 0 < length < len(buffer):
        raise DriverError("brightness_unsupported")
    return buffer.value


def brightness_set(level: int) -> None:
    from agents.core.environments import scrub_child_env

    program = ntpath.join(_system_folder(), "WindowsPowerShell", "v1.0", "powershell.exe")
    try:
        done = subprocess.run(  # nosec B603 - a fixed program and command with one whole number in it
            [program, "-NoProfile", "-NonInteractive", "-Command", _SET_BRIGHTNESS % int(level)],
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False,
            timeout=_BRIGHTNESS_WITHIN, env=scrub_child_env(os.environ),
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except subprocess.TimeoutExpired:
        raise DriverError("no_answer_in_time") from None
    except OSError:
        raise DriverError("brightness_unsupported") from None
    if done.returncode != 0:
        raise DriverError("brightness_unsupported")


def _tap(key: int) -> None:
    press = windows_input._api().user32.keybd_event
    press(key, 0, _KEY_EXTENDED, 0)
    press(key, 0, _KEY_EXTENDED | _KEY_UP, 0)


def media_playpause() -> None:
    _tap(_PLAY_PAUSE)


def media_next() -> None:
    _tap(_NEXT)


def media_prev() -> None:
    _tap(_PREVIOUS)


def lock_screen() -> None:
    if not windows_input._api().user32.LockWorkStation():
        raise DriverError("lock_refused")


def sleep_display() -> None:
    # Posted, not sent: a program that hangs would hold up a message that waits for it.
    if not windows_input._api().user32.PostMessageW(_EVERY_WINDOW, _SYSTEM_COMMAND, _MONITOR_POWER, _POWER_OFF):
        raise DriverError("display_sleep_refused")


__all__ = ["ROUNDS_BY", "brightness_set", "lock_screen", "media_next", "media_playpause", "media_prev", "sleep_display",
           "sound_now", "volume_mute", "volume_set"]
