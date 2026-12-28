"""H224 — push-to-talk in the terminal chat: what the microphone of this computer hears, as text.

A terminal does not say when a key is let go, so one press begins and the next ends. The sound is
recorded by a program that this computer has (a fixed argv, no shell), kept in memory only, and
sent to the hub the chat already talks to (``POST /api/voice/stt``), which turns it into words. The
words go into the draft; nothing is sent by itself. The microphone is asked for as every page does
(``POST /api/voice/mic/arm``): one that has it keeps it, and the owner's list of allowed surfaces
holds here too.
"""
from __future__ import annotations

import contextlib
import io
import secrets
import subprocess  # nosec B404 - fixed argv, never a shell
import threading
import wave
from collections.abc import Callable
from typing import Any

RATE = 16_000
#: A recording ends by itself after this many seconds; what was said until then is used.
LONGEST = 60
#: What the hub's speech engines answer in the place of words.
_NOTHING = ("[silence]", "[stt")

_RECORDERS: tuple[tuple[str, ...], ...] = (
    ("arecord", "-q", "-t", "raw", "-f", "S16_LE", "-r", str(RATE), "-c", "1"),
    ("parec", "--raw", "--format=s16le", f"--rate={RATE}", "--channels=1"),
    ("rec", "-q", "-t", "raw", "-r", str(RATE), "-e", "signed-integer", "-b", "16", "-c", "1", "-"),
)
_MAC = ("ffmpeg", "-loglevel", "error", "-f", "avfoundation", "-i", ":default", "-ac", "1", "-ar", str(RATE),
        "-f", "s16le", "-")
_WINDOWS = ("sox", "-q", "-t", "waveaudio", "default", "-t", "raw", "-r", str(RATE), "-e", "signed-integer",
            "-b", "16", "-c", "1", "-")


def recorder(platform: str, which: Callable[[str], str | None]) -> list[str] | None:
    """The argv that writes what the microphone hears to its standard output, or None."""
    wanted = {"darwin": (_RECORDERS[2], _MAC), "win32": (_WINDOWS,)}.get(platform, _RECORDERS)
    for argv in wanted:
        found = which(argv[0])
        if found:
            return [found, *argv[1:]]
    return None


def what_records(platform: str) -> str:
    return {"darwin": "SoX (`brew install sox`)", "win32": "SoX on the path"}.get(
        platform, "arecord (package alsa-utils) or SoX")


class Recording:
    """A microphone that is open until :meth:`stop` or for :data:`LONGEST` seconds."""

    def __init__(self, argv: list[str], *, longest: float = LONGEST) -> None:
        self._sound, self._limit = bytearray(), int(longest * RATE * 2)
        self._program = subprocess.Popen(  # noqa: S603  # nosec B603
            argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        self._reading = threading.Thread(target=self._read, name="nerva-chat-microphone", daemon=True)
        self._reading.start()

    def _read(self) -> None:
        pipe: Any = self._program.stdout
        with contextlib.suppress(OSError, ValueError):
            while len(self._sound) < self._limit:
                piece = pipe.read1(4096)
                if not piece:
                    break
                self._sound += piece
        self._close()                                  # the limit too closes the microphone

    def _close(self) -> None:
        with contextlib.suppress(OSError):
            self._program.terminate()
        try:
            self._program.wait(2)
        except subprocess.TimeoutExpired:
            with contextlib.suppress(OSError):
                self._program.kill()
            self._program.wait(2)

    @property
    def open(self) -> bool:
        return self._program.poll() is None

    def stop(self) -> bytes:
        """Close the microphone; what it heard, as a WAV file in memory (empty when nothing came)."""
        self._close()
        self._reading.join(2)
        if not self._sound:
            return b""
        file = io.BytesIO()
        with wave.open(file, "wb") as out:
            out.setnchannels(1)
            out.setsampwidth(2)
            out.setframerate(RATE)
            out.writeframes(bytes(self._sound[:len(self._sound) // 2 * 2]))
        return file.getvalue()


class Talk:
    """One key: begin, end. *heard* gets the words, *say* a line when there are none."""

    def __init__(self, client: Callable[[], Any], say: Callable[[str], None], heard: Callable[[str], None], *,
                 changed: Callable[[], None] = lambda: None) -> None:
        self._client, self._say, self._heard, self._changed = client, say, heard, changed
        self._name = f"terminal-{secrets.token_hex(4)}"
        self._recording: Recording | None = None
        self.busy = False                              # the hub is turning the last recording into words

    @property
    def status(self) -> str:
        if self._recording is not None:
            return ("● the microphone is open: Ctrl+X Ctrl+B ends it, Ctrl+C throws it away" if self._recording.open
                    else "the recording ended: Ctrl+X Ctrl+B turns it into words, Ctrl+C throws it away")
        return "… turning what you said into words" if self.busy else ""

    def press(self, platform: str, which: Callable[[str], str | None]) -> None:
        if self._recording is not None:
            self._end(self._recording)
        elif self.busy:
            self._say("(what you said last is still being turned into words)")
        else:
            self._begin(platform, which)

    def _begin(self, platform: str, which: Callable[[str], str | None]) -> None:
        from .client import HubError

        argv = recorder(platform, which)
        if argv is None:
            self._say(f"this computer has no program that records here: install {what_records(platform)}")
            return
        client = self._client()
        try:
            can = client.get("/api/voice/capabilities")
            if not (isinstance(can, dict) and can.get("stt") is True):
                self._say("the hub has nothing that turns speech into text, so nothing was recorded; "
                          "`nerva channels test voice` says what is missing")
                return
            client.post("/api/voice/mic/arm", {"surface": "hud", "client": self._name})
        except HubError as exc:
            self._say({403: "nothing was recorded: the owner's list voice.mic_surfaces has no hud, or this credential may not",
                       409: "nothing was recorded: another page or program has the microphone "
                            "(Voice settings in the app names it)"}.get(
                                exc.status, f"nothing was recorded: the hub did not give the microphone (HTTP {exc.status})"))
            return
        try:
            self._recording = Recording(argv)
        except OSError as exc:
            self._release()
            self._say(f"the program that records did not start ({type(exc).__name__})")

    def _release(self) -> None:
        from .client import HubError

        with contextlib.suppress(HubError):
            self._client().post("/api/voice/mic/stop", {"surface": f"hud:{self._name}"}, timeout=3.0)

    def _end(self, recording: Recording) -> None:
        self._recording = None
        sound = recording.stop()
        self.busy = True
        threading.Thread(target=self._words, args=(sound,), name="nerva-chat-words", daemon=True).start()

    def _words(self, sound: bytes) -> None:
        from .client import HubError
        from .nerva import _plain

        said, why = "", ""
        try:
            self._release()
            if not sound:
                why = "the microphone gave nothing; check that this computer has one and that the terminal may use it"
            else:
                answer = self._client().send("/api/voice/stt", sound, kind="audio/wav", timeout=180.0)
                text = answer.get("text") if isinstance(answer, dict) else None
                said = text.strip() if isinstance(text, str) else ""
                if not said or said.lower().startswith(_NOTHING):
                    said, why = "", "nothing was understood; your draft is as it was"
                elif answer.get("stop") is True:
                    said = ""
        except HubError as exc:
            why = f"what you said was not turned into words: {_plain(exc, 200)}"
        finally:
            self.busy = False
            if said:
                self._heard(said)
            elif why:
                self._say(why)
            self._changed()

    def drop(self) -> bool:
        """Close the microphone and forget what it heard. Whether it was open."""
        recording, self._recording = self._recording, None
        if recording is None:
            return False
        recording.stop()
        threading.Thread(target=self._release, name="nerva-chat-microphone-back", daemon=True).start()
        return True

    def close(self) -> None:
        """The chat ends: no program of it keeps listening."""
        recording, self._recording = self._recording, None
        if recording is not None:
            recording.stop()
            self._release()
