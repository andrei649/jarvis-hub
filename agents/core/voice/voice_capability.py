"""voice_capability.py — which engine speaks a voice, and whether that voice can be a person's (H525).

Every voice name belongs to one row of :data:`BACKENDS`, and ``TTSEngine.speak`` runs the engine that row
names: an engine without a row cannot be reached. The row says what the voice is:

``stock``
    A voice its engine publishes for everybody: an Edge voice, a Kokoro or Piper voice by its published name
    (``voice_catalogue.py``), or a command the owner declared so on its approval card.
``cloning``
    The engine speaks in whatever recording or voice id it is given (XTTS, ElevenLabs, Fish Audio), or the
    owner said that the command does, or the command names an engine that does.
``unclassified``
    Nobody said what it is: a Piper or Kokoro voice that is not published, a command without a declaration, a
    name no engine here has. It is treated like a copy of a person.

Everything that is not ``stock`` needs recorded consent (``voice_consent.py``). The consent is for one
voice: :func:`terms` names it with the digest of what makes it that voice (the recording, the model file, the
approved program and the files its command line names), so another recording under the same name needs its own.

A stock name is taken at its word: a file the owner puts in the model folder under a published name counts
as that voice.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import threading
from collections.abc import Callable
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from .voice_catalogue import KOKORO, PIPER

logger = logging.getLogger("jarvis.voice.capability")

STOCK, CLONING, UNCLASSIFIED = "stock", "cloning", "unclassified"
#: What the owner can say about a command when asking for it.
DECLARABLE = (STOCK, CLONING)

#: Engines that copy a voice, as a program or a file names them. One in an approved command makes it a
#: cloning one whatever was declared.
CLONING_ENGINES = ("xtts", "elevenlabs", "fish", "neutts", "chatterbox", "f5-tts", "f5_tts", "cosyvoice", "openvoice",
                   "zonos", "so-vits", "sovits", "tortoise", "index-tts", "index_tts", "indextts", "styletts", "vall-e",
                   "spark-tts", "yourtts", "vibevoice", "kokoclone")

#: The voices the Edge service publishes: ``en-GB-RyanNeural``, ``sr-Latn-RS-NicholasNeural``, or in full
#: ``Microsoft Server Speech Text to Speech Voice (en-GB, RyanNeural)``. It serves no other.
_EDGE = re.compile(r"[a-z]{2,3}(-[A-Za-z]{2,10}){1,3}-[A-Za-z0-9]+Neural"
                   r"|Microsoft Server Speech Text to Speech Voice \([A-Za-z-]{2,20}, [A-Za-z0-9]+Neural\)")
#: The default ids of the two hosted engines, when the voice does not name one.
ELEVENLABS_DEFAULT = "pNInz6obpgq5ok2wIBG1"
XTTS_DEFAULT_SPEAKER = "data/voice_clone/andrei.wav"
#: The voice of a new install: the first one this machine has for the language, else Edge (H524).
AUTO = "auto"


@dataclass(frozen=True)
class Capability:
    """One voice: ``voice`` is its name as a consent names it, ``why`` a sentence that says what it is."""

    voice: str
    backend: str | None
    capability: str
    why: str
    #: What makes it this voice, for the consent card; "" when there is nothing a consent could name.
    source: str = ""
    #: The digest of that thing, computed only when a consent is asked for or looked up.
    mark: Callable[[], str | None] = lambda: None
    #: The name it was asked for by. ``voice`` can say more: which reference a bare ``fish`` stands for.
    asked: str = ""

    @property
    def needs_consent(self) -> bool:
        return self.capability != STOCK


def _after(voice: str, kind: str) -> str:
    """What follows ``<kind>:``, or ""."""
    head, colon, rest = voice.partition(":")
    return rest.strip() if colon and head.strip().lower() == kind else ""


def _digest(*parts: Any) -> str:
    return hashlib.sha256(json.dumps(parts, sort_keys=True).encode("utf-8")).hexdigest()


_FILES: dict[str, tuple[tuple, str]] = {}
_files_lock = threading.Lock()


def _file_digest(path: Path) -> str | None:
    """The sha256 of a file, read again only when the file changed."""
    try:
        with open(path, "rb") as fh:
            info = os.fstat(fh.fileno())
            key = (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)
            with _files_lock:
                known = _FILES.get(str(path))
            if known is not None and known[0] == key:
                return known[1]
            digest = hashlib.file_digest(fh, "sha256").hexdigest()
    except OSError:
        return None
    with _files_lock:
        if len(_FILES) > 64:
            _FILES.clear()
        _FILES[str(path)] = (key, digest)
    return digest


# ── one classifier for each engine ───────────────────────────────────────────────────


def _edge(voice: str) -> Capability:
    return Capability(voice, "edge", STOCK, "a voice Microsoft Edge publishes")


def _kokoro(voice: str) -> Capability:
    from . import kokoro_local

    name = (_after(voice, "kokoro") or voice).strip().lower()
    if name in ("kokoro", "kokoro:") or name in KOKORO:
        return Capability(voice, "kokoro", STOCK, "a voice Kokoro publishes")
    return Capability(f"kokoro:{name}", "kokoro", UNCLASSIFIED, "Kokoro does not publish a voice by that name",
                      f"the voice {name} in Kokoro's file {kokoro_local.VOICES_FILE}",
                      lambda: _file_digest(kokoro_local.model_dir() / kokoro_local.VOICES_FILE))


def is_stock_piper(name: str) -> bool:
    return name in PIPER


def _piper(voice: str) -> Capability:
    from . import local_providers

    name = _after(voice, "piper")
    if not name:        # a model picked by language: the pick itself leaves out what has no consent
        return Capability("piper", "piper", STOCK, "a Piper model picked by language")
    if is_stock_piper(name):
        return Capability(f"piper:{name}", "piper", STOCK, "a voice Piper publishes")

    files = local_providers.resolve_piper_model(name)
    if files is None:
        return Capability(f"piper:{name}", "piper", UNCLASSIFIED, "there is no usable Piper model by that name")

    def mark() -> str | None:
        found = [_file_digest(path) for path in files]
        return None if None in found else _digest(*found)

    return Capability(f"piper:{name}", "piper", UNCLASSIFIED, "Piper does not publish a model by that name",
                      f"the model file {name}.onnx", mark)


def xtts_speaker() -> str:
    """The recording XTTS copies. Whatever follows ``xtts:`` in a voice changes nothing about it."""
    from agents.core.env_config import env_str

    return env_str("XTTS_SPEAKER_WAV") or XTTS_DEFAULT_SPEAKER


def _xtts(_voice: str) -> Capability:
    speaker = xtts_speaker()
    # The path is the XTTS server's own; when this machine has the file too, its content counts.
    return Capability("xtts", "xtts", CLONING, "XTTS speaks in the voice of the recording it is given",
                      f"the recording {speaker}", lambda: _digest(speaker, _file_digest(Path(speaker))))


def xtts_url() -> str:
    from agents.core.env_config import env_str

    return env_str("XTTS_SERVER_URL") or "http://localhost:8020/api/tts"


def _named_id(voice: str) -> str:
    """The id after the first colon (``elevenlabs:<id>``, ``fish:<id>``), or ""."""
    return voice.split(":", 1)[1].strip() if ":" in voice else ""


def elevenlabs_id(voice: Any) -> str:
    return (_named_id(voice).split(":", 1)[0] if isinstance(voice, str) else "") or ELEVENLABS_DEFAULT


def _elevenlabs(voice: str) -> Capability:
    ident = elevenlabs_id(voice)
    return Capability(f"elevenlabs:{ident}", "elevenlabs", CLONING, "an ElevenLabs voice can be a copy of a person's",
                      f"the ElevenLabs voice {ident}", lambda: _digest(ident))


def fish_reference(voice: Any) -> str:
    from agents.core.env_config import env_str

    return (_named_id(voice) if isinstance(voice, str) else "") or env_str("FISH_AUDIO_VOICE_ID")


def _fish(voice: str) -> Capability:
    ident = fish_reference(voice)
    return Capability(f"fish:{ident}" if ident else "fish", "fish", CLONING,
                      "Fish Audio speaks in the voice of a reference recording",
                      f"the Fish Audio reference {ident}" if ident else "Fish Audio without a reference",
                      lambda: _digest(ident))


def _openai(voice: str) -> Capability:
    """A voice of the owner's speech server (H524). OpenAI publishes the names of its own; Kokoro's names mean
    Kokoro's voices on any server. What another name stands for is up to the server."""
    from . import openai_speech

    found = openai_speech.server()
    name = openai_speech.voice_name(voice, found)
    if found is None or not name:
        why = "no speech server is set" if found is None else "it names no voice of the speech server"
        return Capability(voice, "openai", UNCLASSIFIED, why)
    if found.official and name in openai_speech.OPENAI_VOICES:
        return Capability(f"openai:{name}", "openai", STOCK, "a voice OpenAI publishes")
    if not found.official and name in KOKORO:
        return Capability(f"openai:{name}", "openai", STOCK, "a voice Kokoro publishes")
    return Capability(f"openai:{name}", "openai", UNCLASSIFIED, "the hub cannot tell what that server says it with",
                      f"the voice {name} of the speech server {found.host} (model {found.model})",
                      lambda: _digest(found.endpoint, found.model, name))


def names_a_cloning_engine(argv: Any) -> str | None:
    """The cloning engine an approved argv names in its program, script, options or models, or None.
    Of a path only the last two parts count: a home folder says nothing about the engine."""
    for item in argv if isinstance(argv, list) else ():
        if not isinstance(item, str):
            continue
        shown = "/".join(re.split(r"[\\/]", item)[-2:]).lower()
        for engine in CLONING_ENGINES:
            if engine in shown:
                return engine
    return None


def command_capability(argv: Any, declared: Any, *, name: str = "") -> tuple[str, str]:
    """``(capability, why)`` of a TTS command: what the owner declared, unless it names a cloning engine."""
    engine = names_a_cloning_engine([name, *argv] if isinstance(argv, list) else [name])
    if engine:
        return CLONING, f"it names {engine}, an engine that copies voices"
    if declared == CLONING:
        return CLONING, "you declared that it speaks in a cloned or persona voice"
    if declared == STOCK:
        return STOCK, "you declared that it speaks in a stock voice"
    return UNCLASSIFIED, "nobody has said whether it speaks in a stock voice or copies a person"


def _files_named(argv: list[Any], bound: list[Any]) -> list[Path]:
    """The files an approved argv names (``/x/me.wav``, ``--speaker=/x/me.wav``) besides the program and its
    script: a recording, a model. A command runs in an empty folder of its own, so only whole paths count."""
    seen = {str(item.get("path")) for item in bound if isinstance(item, dict)}
    named = [Path(part) for item in argv[1:] if isinstance(item, str)
             for part in (item, item.partition("=")[2]) if os.path.isabs(part) and os.path.isfile(part)]
    return [path for path in named if os.path.realpath(path) not in seen]


def _command(voice: str, provider_id: str | None = None) -> Capability:
    from . import local_providers

    label = f"provider:{provider_id}" if provider_id is not None else "command"
    backend = "provider" if provider_id is not None else "command"
    try:
        record = local_providers.stored_command("tts", provider_id=provider_id)
    except Exception:       # an approval that cannot be read says nothing about the voice
        logger.warning("voice: the approval of %s cannot be read; its voice is not used", label)
        return Capability(label, backend, UNCLASSIFIED, "its approval cannot be read")
    argv = record.get("argv") if isinstance(record, dict) else None
    if not argv:
        return Capability(label, backend, UNCLASSIFIED, "no approved command has that name")
    kind, why = command_capability(argv, record.get("voice_capability"), name=provider_id or "")
    bound = [item.get("sha256") for item in record.get("bound") or [] if isinstance(item, dict)]
    exe = record.get("exe") if isinstance(record.get("exe"), dict) else {}
    program = str(bound and (record["bound"][-1].get("path")) or exe.get("path") or argv[0])
    named = _files_named(argv, record.get("bound") or [])
    given = f" with the file {named[0].name}" if len(named) == 1 else f" with {len(named)} files" if named else ""
    return Capability(label, backend, kind, why, f"the approved program {program}{given}",
                      lambda: _digest(argv, bound, [_file_digest(path) for path in named])
                      if bound and None not in bound else None)


def _provider(voice: str) -> Capability:
    return _command(voice, _after(voice, "provider").lower())


#: Every engine that can speak, and how a voice of it is classified. ``TTSEngine._speak_<name>`` runs it.
BACKENDS: dict[str, Callable[[str], Capability]] = {
    "piper": _piper, "command": _command, "provider": _provider, "kokoro": _kokoro,
    "fish": _fish, "xtts": _xtts, "elevenlabs": _elevenlabs, "edge": _edge, "openai": _openai,
}


def on_this_machine(backend: str | None) -> bool:
    """Whether what *backend* speaks stays on this computer, as far as the hub can tell. Of a command it cannot."""
    if backend in ("piper", "kokoro"):
        return True
    if backend == "xtts":
        from agents.core.llm.model_setup import is_loopback_url

        return is_loopback_url(xtts_url())
    if backend == "openai":
        from . import openai_speech

        found = openai_speech.server()
        return found is not None and found.here
    return False


def backend_of(voice: Any) -> str | None:
    """The engine a voice name belongs to, or None. A prefix (``piper:…``) decides; then a published Edge
    name; then an older name that holds a hosted engine's (``my-xtts``)."""
    if not isinstance(voice, str):
        return None
    from . import kokoro_local

    text = voice.strip()
    head = text.partition(":")[0].strip().lower()
    if head in BACKENDS and head != "edge":
        return head
    if _EDGE.fullmatch(text):
        return "edge"
    if kokoro_local.names_a_voice(text):
        return "kokoro"
    return next((engine for engine in ("fish", "xtts", "elevenlabs") if engine in text.lower()), None)


def classify(voice: Any) -> Capability:
    """What *voice* is. Reads the approved command of a command voice, so call it off the event loop."""
    backend = backend_of(voice)
    text = voice.strip() if isinstance(voice, str) else ""
    if text.lower() == AUTO:
        return Capability(AUTO, None, STOCK, "the first voice this computer has for the language", asked=text)
    if backend is None:
        return Capability(text, None, UNCLASSIFIED, "no engine here has a voice by that name", asked=text)
    return replace(BACKENDS[backend](text), asked=text)


def terms(found: Capability) -> dict[str, str] | None:
    """What a consent for this voice is bound to, or None when there is nothing to bind it to (its file is
    missing, its approval cannot be read). Reads the file: call it off the event loop."""
    mark = found.mark() if found.source and found.needs_consent else None
    if mark is None or found.backend is None:
        return None
    return {"voice": found.voice, "backend": found.backend, "capability": found.capability,
            "source": found.source, "mark": mark}


__all__ = ["AUTO", "BACKENDS", "CLONING", "CLONING_ENGINES", "Capability", "DECLARABLE", "STOCK", "UNCLASSIFIED",
           "backend_of", "classify", "command_capability", "elevenlabs_id", "fish_reference", "is_stock_piper",
           "names_a_cloning_engine", "on_this_machine", "terms", "xtts_speaker", "xtts_url"]
