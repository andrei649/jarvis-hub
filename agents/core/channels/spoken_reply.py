"""A reply becomes a voice note — bounded, plain, and never a reason to lose the text.

The outbound half of H071, the mirror of :mod:`inbound_voice`. A chat channel
that can carry audio can answer in it; this turns the text the channel is
already delivering into one bounded audio clip over the host's text-to-speech
engine, and turns every failure into a named reason so the adapter can send
the words anyway and say nothing false.

What is deliberately *not* here:

* **No decision about whether to speak.** That is :mod:`voice_mode`, per chat,
  off by default. This module only answers "given this text, what audio".
* **No second copy of the reply.** The text goes out first, on the ordinary
  path with the ordinary delivery decision; the audio is an addition to a reply
  that was already allowed. A failure here costs the voice note and nothing else.
* **No code, links or markup read aloud.** Fenced code is dropped (it is not
  prose), links become the word "link", and inline markers are stripped with
  the same renderer the plain channels use.
* **No silent cut.** A long answer is spoken in parts that end at a sentence
  (:meth:`SpokenReply.speech`), up to the owner's ``voice.spoken_reply_max_chars``.
  Where the reading ends before the text does, :class:`Reading` says so and why.
* **Nothing is logged but a digest.** The reply text is the owner's
  conversation; log lines carry lengths, reasons and a hash.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import logging
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from agents.core.voice.sentence_stream import split_sentences
from agents.core.voice.speech_text import for_speech

logger = logging.getLogger("jarvis.channels.spoken_reply")

REASON_NO_TTS = "tts_not_installed"
REASON_EMPTY = "nothing_to_say"
REASON_FAILED = "tts_failed"
#: The only engine here does not speak the reply's language (Kokoro: English only).
REASON_LANGUAGE = "tts_language_not_supported"
REASON_TOO_LARGE = "audio_too_large"
#: Not raised here: the adapter owns the transport, so it owns this failure.
REASON_SEND = "send_failed"
#: Some clips arrived, a later one did not (the adapter's too).
REASON_PARTIAL = "partly_sent"
#: Why a reading ends before the text does: the owner's limit, or speaking it took too long.
ENDED_LIMIT = "spoken_limit"
ENDED_TIME = "spoken_time"

#: What a speech engine is given at once. A longer reply is spoken in several such parts.
MAX_SPOKEN_CHARS = 1500
#: ``voice.spoken_reply_max_chars``: how much of one reply is read aloud, about seven minutes as shipped.
LIMIT_KEY = "spoken_reply_max_chars"
DEFAULT_REPLY_CHARS = 6000
MIN_REPLY_CHARS, MAX_REPLY_CHARS = 200, 20_000
#: No further part is begun after this long: the chat's next message waits behind this one.
SPEAK_BUDGET_S = 180.0
#: The sound of all parts of one reply held at once.
MAX_SPEECH_BYTES = 64 * 1024 * 1024
#: What may be handed to a chat transport as one clip.
MAX_AUDIO_BYTES = 8 * 1024 * 1024

_MIME = {
    ".mp3": "audio/mpeg",
    ".ogg": "audio/ogg",
    ".oga": "audio/ogg",
    ".opus": "audio/ogg",
    ".wav": "audio/wav",
    ".m4a": "audio/mp4",
    ".flac": "audio/flac",                  # a TTS command may write FLAC (H613)
}

#: ``(text, lang)`` → path of the synthesized file, or ``None`` when the engine
#: could not. Injectable so the adapter is testable without a speech stack.
Synthesizer = Callable[[str, str], Awaitable[str | None]]


class SpeechRefused(Exception):
    """A synthesizer's refusal with a reason of its own (anything else it raises is ``tts_failed``)."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


#: What the engines call themselves at the start of a clip's file name (``response_<engine>_…``).
_CLIP_BACKENDS = {"kokoro": "kokoro (local)", "piper": "piper (local)", "edge": "edge-tts (Microsoft, cloud)",
                  "command": "your TTS command (locality not checked)", "xtts": "xtts (your XTTS server)",
                  "eleven": "elevenlabs (cloud)", "fish": "fish audio (cloud)"}


def _clip_backend(file: Path) -> str | None:
    """The engine that wrote the clip, when its name says so. The prediction
    (:meth:`SpokenReply.backend_label`) is wrong when the first engine failed and a later one spoke."""
    engine = clip_engine(file)
    return _speech_server() if engine == "openai" else _CLIP_BACKENDS.get(engine)


def clip_engine(file: Path) -> str:
    """The name the engine gave its clip (``response_<engine>_…``), or ""."""
    parts = file.name.split("_", 2)
    return parts[1] if len(parts) == 3 and parts[0] == "response" else ""


def _speech_server() -> str:
    from agents.core.voice import openai_speech

    return openai_speech.label(openai_speech.server())


def _speech_server_ready(local_only: bool) -> bool:
    """Whether the owner's voice is the speech server's and it may be called now (H524)."""
    try:
        from agents.core.voice import openai_speech

        return openai_speech.speaks_for_the_owner(local_only)
    except Exception:  # noqa: BLE001 — a probe that fails reports no engine
        return False


def speakable(text: object, *, max_chars: int = MAX_SPOKEN_CHARS, lang: object = None) -> str:
    """The prose worth reading aloud, or ``""`` when there is none.

    The hub's one speech normaliser (H526, :func:`agents.core.voice.speech_text.
    for_speech`: reasoning, code, links, markers, emoji and symbols), then cut at a
    sentence boundary inside ``max_chars`` with an ellipsis marking the cut.
    """
    if isinstance(max_chars, bool) or not isinstance(max_chars, int) or max_chars < 16:
        raise ValueError("max_chars must be an integer of at least 16")
    plain = for_speech(text, lang=lang)
    if len(plain) <= max_chars:
        return plain
    kept = ""
    for sentence in split_sentences(plain):
        candidate = f"{kept} {sentence}".strip()
        if len(candidate) + 1 > max_chars:
            break
        kept = candidate
    if not kept:
        kept = plain[: max_chars - 1].rstrip()
    return kept.rstrip(" .,;:") + "…"


def limit_problem(value: object) -> str | None:
    """Why ``voice.spoken_reply_max_chars`` cannot be saved as *value*, or None."""
    if type(value) is not int or not MIN_REPLY_CHARS <= value <= MAX_REPLY_CHARS:
        return f"{LIMIT_KEY}: expected a whole number of characters between {MIN_REPLY_CHARS} and {MAX_REPLY_CHARS}"
    return None


def current_reply_chars() -> int:
    """The owner's limit now; the shipped one when the stored value cannot be used."""
    from agents.core.settings_db import get_value

    try:
        value = get_value("voice", LIMIT_KEY, DEFAULT_REPLY_CHARS)
    except Exception:  # noqa: BLE001 — no settings: the shipped limit
        return DEFAULT_REPLY_CHARS
    return value if limit_problem(value) is None else DEFAULT_REPLY_CHARS


def _bounded(sentence: str, size: int) -> list[str]:
    """One sentence in pieces of at most *size*, broken between words; a longer word is broken itself."""
    pieces = []
    while len(sentence) > size:
        at = sentence.rfind(" ", 1, size + 1)
        at = at if at > 0 else size
        pieces.append(sentence[:at].rstrip())
        sentence = sentence[at:].lstrip()
    return [*pieces, sentence] if sentence else pieces


def speech_parts(text: object, *, lang: object = None, part_chars: int = MAX_SPOKEN_CHARS,
                 max_chars: int = DEFAULT_REPLY_CHARS) -> tuple[list[str], bool]:
    """``(what is read aloud, in parts of at most part_chars, whether that is all of it)``.

    Parts end at a sentence. Together they are the whole prose of *text*, or its beginning, cut
    at a sentence with an ellipsis, when it is longer than *max_chars*."""
    plain = for_speech(text, lang=lang)
    whole = len(plain) <= max_chars
    if not whole:
        plain = speakable(text, max_chars=max_chars, lang=lang)
    parts: list[str] = []
    for sentence in split_sentences(plain):
        for piece in _bounded(sentence, part_chars):
            if parts and len(parts[-1]) + 1 + len(piece) <= part_chars:
                parts[-1] += f" {piece}"
            else:
                parts.append(piece)
    return parts, whole


@dataclass(frozen=True)
class Audio:
    """One synthesized clip, or the reason there is none."""

    ok: bool
    data: bytes = b""
    mime: str = "audio/mpeg"
    sha256: str = ""
    reason: str = ""
    chars: int = 0
    backend: str = ""

    def to_dict(self) -> dict[str, Any]:
        """A loggable view: sizes, reason, digest — never the audio or the text."""
        return {
            "ok": self.ok,
            "bytes": len(self.data),
            "mime": self.mime,
            "sha256": self.sha256,
            "reason": self.reason,
            "chars": self.chars,
            "backend": self.backend,
        }


@dataclass(frozen=True)
class Reading:
    """One reply spoken in parts, in order; or the reason there is none (``reason``)."""

    parts: tuple[Audio, ...] = ()
    reason: str = ""
    #: Why the parts end before the text does ("": they do not).
    ended: str = ""

    @classmethod
    def of(cls, audio: Audio) -> Reading:
        return cls((audio,)) if audio.ok else cls(reason=audio.reason)

    def to_dict(self) -> dict[str, Any]:
        """A loggable view of the whole, in the words of :meth:`Audio.to_dict`."""
        digests = [part.sha256 for part in self.parts]
        return {
            "ok": bool(self.parts),
            "bytes": sum(len(part.data) for part in self.parts),
            "mime": self.parts[0].mime if self.parts else "",
            "sha256": digests[0] if len(digests) == 1 else hashlib.sha256("".join(digests).encode()).hexdigest() if digests else "",
            "reason": self.reason,
            "chars": sum(part.chars for part in self.parts),
            "backend": ", ".join(dict.fromkeys(part.backend for part in self.parts)),
            "parts": len(self.parts),
            "ended": self.ended,
        }


class SpokenReply:
    """``(reply_text, lang=)`` → :class:`Audio`, over the host's own TTS engine.

    ``synthesize`` injects the engine call for tests; in production it builds
    the same :class:`TTSEngine` the ``/tts`` route uses, with the owner's
    configured voice. ``available`` and ``backend`` pin the gate for tests.
    """

    def __init__(
        self,
        *,
        synthesize: Synthesizer | None = None,
        available: bool | None = None,
        backend: str | None = None,
        max_chars: int = MAX_SPOKEN_CHARS,
        max_bytes: int = MAX_AUDIO_BYTES,
    ) -> None:
        if isinstance(max_chars, bool) or not isinstance(max_chars, int) or max_chars < 16:
            raise ValueError("max_chars must be an integer of at least 16")
        if isinstance(max_bytes, bool) or not isinstance(max_bytes, int) or max_bytes <= 0:
            raise ValueError("max_bytes must be a positive integer")
        self._synthesize = synthesize
        self._available = available
        self._backend = backend
        self.max_chars = max_chars
        self.max_bytes = max_bytes

    @staticmethod
    def _engines() -> tuple[bool, bool]:
        try:
            from agents.core.voice.tts import HAS_EDGE, kokoro_ready
        except Exception:  # pragma: no cover - import guard, not a code path
            return False, False
        return bool(HAS_EDGE), kokoro_ready()

    @staticmethod
    def _local_engine() -> tuple[str | None, bool]:
        """H613 — ``(the program on this host that would speak: "piper", "command" or
        None, whether voice.local_only keeps speech on this machine)``. Under local_only
        the TTS command never counts (its locality is not checked). A cheap probe: the
        piper package is looked up, not imported, and the command's files are compared by
        stat (the spawn checks their digests)."""
        try:
            from agents.core.voice import local_providers
        except Exception:  # pragma: no cover - import guard, not a code path
            return None, False
        try:
            local_only = local_providers.local_only()
            chosen, named = _owner_voice()
            command = not local_only and local_providers.command_ready(
                "tts", verify_content=False, provider_id=named if chosen == "provider" else None).ok
            if command and chosen in ("command", "provider"):
                return "command", local_only
            if local_providers.piper_status(load=False)["available"]:
                return "piper", local_only
            return ("command" if command else None), local_only
        except Exception:  # noqa: BLE001 — a probe that fails reports no local engine
            return None, False

    @property
    def is_available(self) -> bool:
        """True only when this host has a text-to-speech backend to call."""
        if self._available is not None:
            return bool(self._available)
        has_edge, has_kokoro = self._engines()
        local, local_only = self._local_engine()
        if local_only:                      # edge is never called then
            return bool(local or has_kokoro or _speech_server_ready(True))
        return has_edge or has_kokoro or local is not None or _speech_server_ready(False)

    def backend_label(self) -> str:
        """Which engine would speak, named honestly — cloud is called cloud."""
        if self._backend is not None:
            return self._backend
        has_edge, has_kokoro = self._engines()
        local, local_only = self._local_engine()
        # Kokoro never gets another language: those go to Piper when it is here.
        kokoro = "kokoro (local, English only)" + (", else piper (local)" if local == "piper" else "")
        if has_kokoro and _owner_chose_kokoro():
            return kokoro
        chosen, _name = _owner_voice()
        if chosen in ("piper", "auto") and local == "piper":
            return "piper (local)"
        if chosen == "openai" and _speech_server_ready(local_only):
            return _speech_server()
        if chosen == "auto" and has_kokoro:
            return kokoro
        if chosen in ("command", "provider") and local == "command":
            return "your TTS command (locality not checked)"
        if has_edge and not local_only:
            return "edge-tts (Microsoft, cloud)"
        if local_only and local:            # voice.local_only: Piper, then Kokoro
            return "piper (local)"
        if has_kokoro:
            return kokoro
        if local == "piper":
            return "piper (local)"
        if local == "command":              # the hub cannot check where a command sends the text
            return "your TTS command (locality not checked)"
        return "none"

    def refusal(self) -> Audio | None:
        """Why nothing can be spoken right now, or ``None`` to proceed.

        Answerable before any synthesis, so the adapter can skip the work and
        the sender can be told the truth by ``/voice``.
        """
        if not self.is_available:
            return Audio(False, reason=REASON_NO_TTS)
        return None

    async def __call__(self, text: object, *, lang: str = "ro") -> Audio:
        """Synthesize the speakable part of *text*; refusals are reasons, not raises."""
        # The gate's first answer imports the optional speech stack; that is paid in
        # a worker thread, never on the event loop (the bounded-request-path rule).
        refused = await asyncio.to_thread(self.refusal)
        if refused is not None:
            return refused
        spoken = speakable(text, max_chars=self.max_chars, lang=lang)
        return await self._clip(spoken, lang) if spoken else Audio(False, reason=REASON_EMPTY)

    async def speech(self, text: object, *, lang: str = "ro", budget_s: float = SPEAK_BUDGET_S) -> Reading:
        """All of *text* that the owner lets be read aloud, part after part (H528).

        The first part that cannot be made ends the reading: what was made before it stands, and
        ``ended`` says why there is no more."""
        refused = await asyncio.to_thread(self.refusal)
        if refused is not None:
            return Reading.of(refused)
        limit = await asyncio.to_thread(current_reply_chars)
        texts, whole = await asyncio.to_thread(speech_parts, text, lang=lang, part_chars=self.max_chars, max_chars=limit)
        if not texts:
            return Reading(reason=REASON_EMPTY)
        until = time.monotonic() + budget_s
        speech, held = Reading(ended="" if whole else ENDED_LIMIT), 0
        for spoken in texts:
            if speech.parts and time.monotonic() >= until:
                return replace(speech, ended=ENDED_TIME)
            audio = await self._clip(spoken, lang)
            held += len(audio.data)
            if speech.parts and held > MAX_SPEECH_BYTES:
                return replace(speech, ended=REASON_TOO_LARGE)
            if not audio.ok:
                return replace(speech, ended=audio.reason) if speech.parts else Reading.of(audio)
            speech = replace(speech, parts=(*speech.parts, audio))
        return speech

    async def _clip(self, spoken: str, lang: str) -> Audio:
        """One engine call: the sound of *spoken*, which is speakable already."""
        digest = hashlib.sha256(spoken.encode("utf-8")).hexdigest()
        synthesize = self._synthesize or self._engine_call
        try:
            path = await synthesize(spoken, lang)
        except SpeechRefused as refusal:
            return Audio(False, sha256=digest, reason=refusal.reason, chars=len(spoken))
        except Exception:
            # Never carry engine or transport exception text upward.
            logger.info("spoken reply synthesis failed (sha256=%s)", digest[:12])
            return Audio(False, sha256=digest, reason=REASON_FAILED, chars=len(spoken))
        if not path:
            return Audio(False, sha256=digest, reason=REASON_FAILED, chars=len(spoken))
        file = Path(str(path))
        try:
            data = file.read_bytes()
        except OSError:
            return Audio(False, sha256=digest, reason=REASON_FAILED, chars=len(spoken))
        finally:
            # The clip lives in the message it is sent with, not on the host.
            with contextlib.suppress(OSError):
                file.unlink()
        if not data:
            return Audio(False, sha256=digest, reason=REASON_FAILED, chars=len(spoken))
        if len(data) > self.max_bytes:
            return Audio(False, sha256=digest, reason=REASON_TOO_LARGE, chars=len(spoken))
        mime = _MIME.get(file.suffix.lower(), "application/octet-stream")
        return Audio(True, data=data, mime=mime, sha256=digest, chars=len(spoken),
                     backend=_clip_backend(file) or self.backend_label())

    async def _engine_call(self, text: str, lang: str) -> str | None:
        """Speak on the same engine and voice setting the ``/tts`` route uses.

        The engine module pulls the optional speech backends at import, so the
        import and the construction happen in a worker thread; only the
        synthesis itself, which is already async, runs on the loop.
        """
        engine = await asyncio.to_thread(_load_engine)
        path = await engine.speak(text, lang=lang)
        if not path and engine.last_refusal:
            raise SpeechRefused(REASON_LANGUAGE)
        return path


def _owner_voice() -> tuple[str | None, str]:
    """The engine ``voice.tts_voice`` names, and what follows its colon (a named command)."""
    try:
        from agents.core.settings_db import get_value
        from agents.core.voice.voice_capability import AUTO, backend_of

        voice = get_value("voice", "tts_voice", "")
        if str(voice).strip().lower() == AUTO:
            return AUTO, ""
        return backend_of(voice), str(voice).partition(":")[2].strip()
    except Exception:  # noqa: BLE001 — no settings: the default voice
        return None, ""


def _owner_chose_kokoro() -> bool:
    """Whether ``voice.tts_voice`` names a Kokoro voice: it speaks before edge then."""
    try:
        from agents.core.settings_db import get_value
        from agents.core.voice import kokoro_local

        return kokoro_local.names_a_voice(get_value("voice", "tts_voice", ""))
    except Exception:  # noqa: BLE001 — no settings: the default voice, which is not Kokoro's
        return False


def _load_engine():
    """Import and build the TTS engine off the event loop (see ``_engine_call``)."""
    from agents.core.settings_db import get_value
    from agents.core.voice.tts import TTSEngine

    return TTSEngine(default_voice=get_value("voice", "tts_voice", "auto"))


__all__ = [
    "DEFAULT_REPLY_CHARS",
    "ENDED_LIMIT",
    "ENDED_TIME",
    "MAX_AUDIO_BYTES",
    "MAX_REPLY_CHARS",
    "MAX_SPOKEN_CHARS",
    "MIN_REPLY_CHARS",
    "REASON_EMPTY",
    "REASON_FAILED",
    "REASON_LANGUAGE",
    "REASON_NO_TTS",
    "REASON_PARTIAL",
    "REASON_SEND",
    "REASON_TOO_LARGE",
    "Audio",
    "Reading",
    "SpeechRefused",
    "SpokenReply",
    "clip_engine",
    "current_reply_chars",
    "limit_problem",
    "speakable",
    "speech_parts",
]
