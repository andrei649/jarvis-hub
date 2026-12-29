"""mic_environment.py — whether this computer can record at all, and what to do when it cannot (H532).

The hub's own microphone goes through PortAudio (the package ``pyaudio``). What is missing differs: the package,
the library beneath it, a sound service for the user that runs Nerva, or a microphone. Each has its own way out,
and it depends on the system. Asking opens no microphone and records nothing.
"""
from __future__ import annotations

import importlib.util
import os
import platform
import sys
from pathlib import Path
from typing import NamedTuple


class Environment(NamedTuple):
    #: ``ok``, ``termux``, ``no_pyaudio``, ``no_portaudio``, ``no_sound_service`` or ``no_microphone``.
    reason: str
    #: What is wrong and what helps, in sentences for the owner; empty when nothing is wrong.
    message: str

    @property
    def ok(self) -> bool:
        return self.reason == "ok"


def _distribution() -> set[str]:
    try:
        found = platform.freedesktop_os_release()
    except OSError:
        return set()
    return {found.get("ID", ""), *found.get("ID_LIKE", "").split()}


def _portaudio() -> str:
    """The command that installs PortAudio here; empty where pyaudio brings it along."""
    if sys.platform == "win32":
        return ""
    if sys.platform == "darwin":
        return "brew install portaudio"
    like = _distribution()
    for names, command in ((("debian", "ubuntu"), "sudo apt install portaudio19-dev python3-dev"),
                           (("fedora", "rhel"), "sudo dnf install portaudio-devel"),
                           (("arch",), "sudo pacman -S portaudio"),
                           (("suse", "opensuse"), "sudo zypper install portaudio-devel")):
        if like.intersection(names):
            return command
    return "install PortAudio and its headers with the package manager of your system"


def _pip() -> str:
    return (r".venv\Scripts\python" if sys.platform == "win32" else ".venv/bin/python") + " -m pip install"


def _sound_service() -> bool:
    """Whether PulseAudio or PipeWire answers for this user."""
    return Path(f"/run/user/{os.getuid()}/pulse/native").exists()


def check() -> Environment:
    """What keeps this computer from recording. Asks the sound system, so call it off the event loop."""
    if hasattr(sys, "getandroidapilevel"):
        return Environment("termux", "In Termux a program cannot use the phone's microphone through PortAudio. Open Nerva's page "
                                     "in the phone's browser and talk there.")
    first = _portaudio()
    try:
        import pyaudio
    except ImportError:
        library = importlib.util.find_spec("pyaudio") is not None
        steps = ", then ".join(step for step in (first, f"{_pip()} {'--force-reinstall ' if library else ''}pyaudio") if step)
        what = "PortAudio, the library that pyaudio needs, does not load" if library else "The package pyaudio is not installed"
        return Environment("no_portaudio" if library else "no_pyaudio", f"{what}. In Nerva's folder: {steps}.")
    try:
        audio = pyaudio.PyAudio()
        try:
            audio.get_default_input_device_info()
        finally:
            audio.terminate()
    except OSError:
        if sys.platform.startswith("linux") and not _sound_service():
            return Environment("no_sound_service", "No sound service (PulseAudio or PipeWire) runs for the user that Nerva runs as. "
                               "A system service and a container have none of their own: start Nerva from your desktop session.")
        where = {"darwin": "System Settings, Privacy & Security, Microphone", "win32": "Settings, Privacy & security, Microphone"}
        return Environment("no_microphone", "This computer has no microphone that a program can use. Plug one in, or choose it as the input "
                           + (f"and allow it under {where[sys.platform]}." if sys.platform in where else "in the sound settings."))
    return Environment("ok", "")


__all__ = ["Environment", "check"]
