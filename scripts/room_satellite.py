#!/usr/bin/env python3
"""A room satellite of Nerva: a microphone and a loudspeaker in another room (H534).

One file, Python 3.9 or newer, nothing to install on Linux with alsa-utils (arecord, aplay); on Windows
and macOS the package pyaudio. Copy it to the computer in that room. On the hub's page Settings > Voice
support, Room satellites, pair a satellite with the address of that computer; it gives a key once. Then:

    python3 room_satellite.py --hub 192.168.1.20 --name kitchen

Press Enter, speak, press Enter: the answer is heard here. The first start asks for the key and keeps it
in a file only you can read. To try it without a microphone, or without a loudspeaker:

    python3 room_satellite.py --hub 192.168.1.20 --name kitchen --ask "what time is it" --save answer.wav

What you say and the answer cross your network unencrypted; use a private overlay such as Tailscale on a
network you share.
"""

from __future__ import annotations

import argparse
import getpass
import json
import os
import secrets
import shutil
import socket
import subprocess  # nosec B404 - arecord and aplay, see below
import sys
import threading
import time
import wave
from pathlib import Path

RATE, CHUNK = 16_000, 3_200                 # a tenth of a second of mono 16-bit sound
#: The hub stops taking a recording after about a minute.
MAX_SECONDS = 60
#: An answer may take a local model a while.
ANSWER_SECONDS = 600

REFUSED = {
    "unknown_satellite": "The hub knows no satellite of this name. Pair it on the hub's Voice support page.",
    "credential_refused": "The hub refused this key. Pair the satellite again and give the new key (--new-key).",
    "credential_expired": "The pairing is over. Pair the satellite again and give the new key (--new-key).",
    "peer_refused": "The hub expects this satellite at another address. Pair it again with this computer's address.",
    "stale_timestamp": "The clocks of this computer and of the hub differ by more than half a minute.",
    "other_install": "This satellite was paired with another installation of Nerva. Pair it again.",
    "pairing_revoked": "This satellite was unpaired.",
}
UNHEARD = {
    "recording_too_long": "that was too long; one question takes about a minute",
    "stt_not_installed": "the hub cannot turn speech into text: it needs faster-whisper",
    "no_sound": "the microphone gave no sound",
}
SILENT = {
    "text_only_room": "answers are not said aloud in this room; that is chosen when the satellite is paired",
    "tts_not_installed": "the hub has no voice",
    "voice_needs_ffmpeg": "the hub needs ffmpeg for the voice it uses",
    "private_agent_needs_a_local_voice": "a private agent answered, and the hub's voice is a service on the internet",
}


class Refused(Exception):
    """The hub said no; the text says why."""


class Hub:
    """One question to the hub on one connection."""

    def __init__(self, host: str, port: int, name: str, key: str) -> None:
        self._socket = socket.create_connection((host, port), timeout=10)
        self._socket.settimeout(ANSWER_SECONDS)
        self._lines = self._socket.makefile("rb")
        self.send("satellite-auth", {"satellite_id": name, "credential": key, "nonce": secrets.token_hex(16),
                                     "timestamp": time.time()})
        kind, data, _payload = self.read()
        if kind != "satellite-auth-ok":
            reason = str(data.get("reason", ""))
            raise Refused(REFUSED.get(reason, f"The hub refused this satellite ({reason or kind})."))

    def send(self, kind: str, data: dict | None = None, payload: bytes = b"") -> None:
        header = {"type": kind, "data": data or {}}
        if payload:
            header["payload_length"] = len(payload)
        self._socket.sendall(json.dumps(header).encode("utf-8") + b"\n" + payload)

    def read(self) -> tuple[str, dict, bytes]:
        line = self._lines.readline(70_000)
        if not line.endswith(b"\n"):
            raise Refused("The hub closed the connection. Is the satellite still paired, and room satellites on?")
        header = json.loads(line)
        length = int(header.get("payload_length") or 0)
        payload = self._lines.read(length) if length else b""
        return str(header.get("type", "")), header.get("data") or {}, payload

    def answer(self, play) -> str:
        """Read one answer, giving its sound to *play* (rate, channels) as it arrives. Its text."""
        text = ""
        while True:
            kind, data, payload = self.read()
            if kind == "transcript":
                heard = str(data.get("text", ""))
                reason = str(data.get("reason", ""))
                print("You:   ", heard or f"({UNHEARD.get(reason, 'nothing was understood')})", flush=True)
                if not heard:
                    return ""
            elif kind == "synthesize":
                text = str(data.get("text", ""))
                if not text:
                    return ""
                print("Nerva: ", text, flush=True)
            elif kind == "voice-context-refused":
                reason = str(data.get("reason", ""))
                raise Refused(REFUSED.get(reason, f"The hub does not answer this room ({reason})."))
            elif kind == "reply-not-spoken":
                reason = str(data.get("reason", ""))
                print(f"        (not said aloud: {SILENT.get(reason, reason)})", flush=True)
                return text
            elif kind == "audio-start":
                play.begin(int(data["rate"]), int(data["channels"]))
            elif kind == "audio-chunk":
                play.write(payload)
            elif kind == "audio-stop":
                play.end()
                if not data.get("more"):
                    return text

    def close(self) -> None:
        self._socket.close()


class SavedSound:
    """The answer in a file instead of a loudspeaker."""

    def __init__(self, path: str) -> None:
        self.path, self._file = path, None

    def begin(self, rate: int, channels: int) -> None:
        if self._file is None:
            self._file = wave.open(self.path, "wb")  # noqa: SIM115 - closed in close(), after the last part
            self._file.setnchannels(channels)
            self._file.setsampwidth(2)
            self._file.setframerate(rate)

    def write(self, pcm: bytes) -> None:
        self._file.writeframes(pcm)

    def end(self) -> None:
        """The next part of the same answer goes behind this one."""

    def close(self) -> None:
        if self._file is not None:
            self._file.close()


class Loudspeaker:
    """aplay, or pyaudio where there is none."""

    def __init__(self) -> None:
        self._aplay, self._process, self._stream = shutil.which("aplay"), None, None

    def begin(self, rate: int, channels: int) -> None:
        if self._aplay:
            self._process = subprocess.Popen(
                [self._aplay, "-q", "-t", "raw", "-f", "S16_LE", "-r", str(rate), "-c", str(channels), "-"],
                stdin=subprocess.PIPE)  # nosec B603 - aplay from PATH, fixed arguments, no shell
        else:
            audio = _pyaudio()
            self._stream = audio.PyAudio().open(format=audio.paInt16, channels=channels, rate=rate, output=True)

    def write(self, pcm: bytes) -> None:
        if self._process is not None:
            self._process.stdin.write(pcm)
        else:
            self._stream.write(pcm)

    def end(self) -> None:
        if self._process is not None:
            self._process.stdin.close()
            self._process.wait()
            self._process = None
        elif self._stream is not None:
            self._stream.stop_stream()
            self._stream.close()
            self._stream = None

    def close(self) -> None:
        self.end()


def _pyaudio():
    try:
        import pyaudio
    except ImportError:
        raise Refused("This computer cannot record or play yet. Linux: install alsa-utils. Windows and macOS: "
                      "python -m pip install pyaudio.") from None
    return pyaudio


def microphone(stop: threading.Event):
    """The microphone in pieces of a tenth of a second, until *stop* or a minute is over."""
    arecord, until = shutil.which("arecord"), time.monotonic() + MAX_SECONDS
    if arecord:
        process = subprocess.Popen(
            [arecord, "-q", "-t", "raw", "-f", "S16_LE", "-r", str(RATE), "-c", "1"], stdout=subprocess.PIPE)  # nosec B603 - as above
        try:
            while not stop.is_set() and time.monotonic() < until:
                piece = process.stdout.read(CHUNK)
                if not piece:
                    raise Refused("The microphone gave no sound. `arecord -l` lists the ones there are.")
                yield piece
        finally:
            process.terminate()
            process.wait()
        return
    audio = _pyaudio()
    stream = audio.PyAudio().open(format=audio.paInt16, channels=1, rate=RATE, input=True, frames_per_buffer=CHUNK // 2)
    try:
        while not stop.is_set() and time.monotonic() < until:
            yield stream.read(CHUNK // 2, exception_on_overflow=False)
    finally:
        stream.stop_stream()
        stream.close()


def recorded(path: str):
    """A wav file as a question: ``(its shape, its pieces)``."""
    with wave.open(path, "rb") as sound:
        if sound.getsampwidth() != 2 or sound.getnchannels() not in (1, 2):
            raise Refused("The recording has to be a 16-bit wav file with one or two channels.")
        shape = {"rate": sound.getframerate(), "width": 2, "channels": sound.getnchannels()}
        pcm = sound.readframes(sound.getnframes())
    return shape, (pcm[at:at + CHUNK] for at in range(0, len(pcm), CHUNK))


def say(hub: Hub, shape: dict, pieces) -> None:
    hub.send("voice-started")
    hub.send("audio-start", shape)
    for piece in pieces:
        hub.send("audio-chunk", shape, piece)
    hub.send("audio-stop")


def key_of(args) -> str:
    """The key of this satellite: from its file, or asked for once and kept there."""
    path = Path(args.key_file).expanduser() if args.key_file else (
        Path.home() / ".config" / "nerva" / f"satellite-{args.name}.key")
    if not args.new_key:
        try:
            return path.read_text(encoding="utf-8").strip()
        except FileNotFoundError:
            pass
    key = getpass.getpass(f"Key of the satellite {args.name} (the hub showed it once): ").strip()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.unlink(missing_ok=True)
    with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w", encoding="utf-8") as kept:
        kept.write(key + "\n")
    return key


def ask(args, key: str, *, live: bool = False) -> None:
    """One question and its answer."""
    hub = Hub(args.hub, args.port, args.name, key)
    play = SavedSound(args.save) if args.save else Loudspeaker()
    try:
        if live:
            stop = threading.Event()
            threading.Thread(target=lambda: (input("Speak, then press Enter. "), stop.set()), daemon=True).start()
            say(hub, {"rate": RATE, "width": 2, "channels": 1}, microphone(stop))
        elif args.wav:
            say(hub, *recorded(args.wav))
        else:
            hub.send("transcript", {"text": args.ask})
        hub.answer(play)
    finally:
        play.close()
        hub.close()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="A microphone and a loudspeaker for Nerva in another room.")
    parser.add_argument("--hub", required=True, help="address of the computer that Nerva runs on")
    parser.add_argument("--port", type=int, default=10700)
    parser.add_argument("--name", required=True, help="the name it was paired with")
    parser.add_argument("--key-file", help="where its key is kept (default: ~/.config/nerva/satellite-<name>.key)")
    parser.add_argument("--new-key", action="store_true", help="ask for the key again")
    parser.add_argument("--ask", metavar="TEXT", help="ask this in writing, once")
    parser.add_argument("--wav", metavar="FILE", help="ask with this recording, once")
    parser.add_argument("--save", metavar="FILE", help="write the answer's sound to this wav file; play nothing")
    args = parser.parse_args(argv)
    try:
        key = key_of(args)
        if args.ask or args.wav:
            ask(args, key)
            return 0
        while True:
            input("Press Enter and speak; Ctrl+C ends. ")
            try:
                ask(args, key, live=True)
            except (Refused, OSError) as exc:
                print(exc, file=sys.stderr)
    except KeyboardInterrupt:
        print()
        return 0
    except (Refused, OSError, wave.Error) as exc:
        print(exc, file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
