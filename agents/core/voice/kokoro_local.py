"""Kokoro on this machine, through the ``kokoro-onnx`` package: an English voice with no network.

It needs two things: the package (``pip install kokoro-onnx``) and two files that the package does not
download, a model and its voices, in ``<data>/voice/kokoro``. ``kokoro-tts`` and ``kokoro`` are other
packages; Nerva does not use them, and having one of them does not make Kokoro available.

Kokoro has no Romanian voice, so Romanian text is never handed to it (:func:`speaks`). Always import this
module as ``agents.core.voice.kokoro_local``: it holds the one loaded model of the process.
"""

from __future__ import annotations

import asyncio
import importlib.util
import io
import logging
import re
import sys
import threading
import time
import wave
from pathlib import Path
from typing import Any

from agents.core.archive_safe import ArchiveLimits, ArchiveRejected, ZipMemberReader

from .local_providers import timeout_for
from .sentence_stream import split_sentences
from .speech_text import voice_lang
from .voice_catalogue import KOKORO

logger = logging.getLogger("jarvis.voice.kokoro")

PACKAGE = "kokoro_onnx"
#: Packages with a similar name that cannot speak for Nerva.
OTHER_PACKAGES = ("kokoro_tts", "kokoro")
#: The model files the package's own release page offers, best first. One is enough.
MODEL_FILES = ("kokoro-v1.0.onnx", "kokoro-v1.0.fp16.onnx", "kokoro-v1.0.int8.onnx")
VOICES_FILE = "voices-v1.0.bin"
#: The real file holds 54 voices of half a megabyte each.
_VOICES_LIMITS = ArchiveLimits(max_members=2_000, max_bytes=1024 ** 3)
#: The folder as a person writes it. The real path stays out of reports: the capabilities route is open.
SHOWN_DIR = "<data>/voice/kokoro"
DEFAULT_BRITISH = "bm_george"
DEFAULT_AMERICAN = "am_michael"
#: Loading takes seconds and a processor speaks a long reply slowly, so more than Piper's limit.
TIMEOUT_S = 120
#: One piece of synthesis. Between two pieces an abandoned reply stops.
MAX_PIECE_CHARS = 300
#: Replies that may wait for the voice, the one being spoken included. Each holds a worker thread that the
#: rest of the hub also needs, so one more goes to the next engine at once.
MAX_AT_ONCE = 4

NOT_INSTALLED = "not_installed"
WRONG_PACKAGE = "wrong_package"
FILES_MISSING = "model_files_missing"
LOAD_FAILED = "load_failed"
ENGLISH_ONLY_TEXT = ("Kokoro speaks English only. For other languages install piper-tts and put a voice of that "
                     "language in <data>/voice/piper (docs/VOICE.md).")

#: A Kokoro voice by its own name: a or b (American, British), f or m, then the name.
_VOICE_NAME = re.compile(r"[ab][fm]_[a-z0-9]+\Z")


def installed() -> bool:
    """Whether ``kokoro-onnx`` is here (a module lookup, nothing imported)."""
    return _has_module(PACKAGE)


def _has_module(name: str) -> bool:
    if sys.modules.get(name) is not None:
        return True
    try:
        return importlib.util.find_spec(name) is not None
    except (ImportError, ValueError):
        return False


def model_dir() -> Path:
    from agents.core.paths import data_path

    return data_path("voice", "kokoro")


def _files() -> tuple[Path, Path] | None:
    """``(model, voices)`` when both are in the folder, else None."""
    folder = model_dir()
    voices = folder / VOICES_FILE
    model = next((folder / name for name in MODEL_FILES if (folder / name).is_file()), None)
    return (model, voices) if model is not None and voices.is_file() else None


def _key(files: tuple[Path, Path]) -> tuple:
    return tuple((str(path), path.stat().st_mtime_ns, path.stat().st_size) for path in files)


def status(has_package: bool) -> dict[str, Any]:
    """Whether Kokoro can speak and, when it cannot, why: a code and a sentence. *has_package* is what
    the hub found when it started. A model that failed stays refused until its files change."""
    def no(reason: str, message: str) -> dict[str, Any]:
        return {"available": False, "reason": reason, "message": message, "voices": []}

    if not has_package:
        other = next((name for name in OTHER_PACKAGES if _has_module(name)), None)
        if other:
            return no(WRONG_PACKAGE, f"the package {other.replace('_', '-')} is not the one Nerva uses: "
                                     "pip install kokoro-onnx, then restart the hub")
        return no(NOT_INSTALLED, "not installed: pip install kokoro-onnx")
    try:
        files = _files()
        key = _key(files) if files else None
    except OSError:
        files = key = None
    if files is None:
        return no(FILES_MISSING, f"put {MODEL_FILES[0]} and {VOICES_FILE} in {SHOWN_DIR} (docs/VOICE.md)")
    failed_key, failed_name = _failed
    if failed_key == key:
        return no(LOAD_FAILED, f"its model did not load ({failed_name}). The hub log says why")
    return {"available": True, "reason": None, "message": None,
            "voices": [f"kokoro:{name}" for name in _names(files[1]) if _VOICE_NAME.match(name)]}


def ready(has_package: bool) -> bool:
    return bool(has_package) and status(True)["available"]


def _names(voices: Path) -> list[str]:
    """The voices in the file, read from its table of contents (it is a zip of arrays)."""
    try:
        with ZipMemberReader(voices, limits=_VOICES_LIMITS) as archive:
            return [name[: -len(".npy")] for name in archive.names() if name.endswith(".npy")]
    except ArchiveRejected:
        return []


def names_a_voice(voice: Any) -> bool:
    """``kokoro``, ``kokoro:<name>`` or a Kokoro name such as ``bm_george``."""
    if not isinstance(voice, str):
        return False
    lowered = voice.strip().lower()
    return lowered == "kokoro" or lowered.startswith("kokoro:") or bool(_VOICE_NAME.match(lowered))


# ── which text it can say ────────────────────────────────────────────────────────────────

_WORD = re.compile(r"[^\W\d_]+")
_ROMANIAN_LETTERS = re.compile(r"[ăâîșțşţ]", re.IGNORECASE)
#: Common words of one language that are not words of the other ("are" and "or" are in both).
_ROMANIAN_WORDS = (
    "si nu este sunt esti suntem pentru din cu la pe ce mai bine buna salut multumesc te rog iti imi vor fi "
    "fost avem aveti ziua azi maine ieri acum aici unde cum cand acest aceasta sau foarte tot toate despre "
    "pana dupa am ai au de un o e sa da ia lui gata doar inca nici nicio niciun imediat sigur vrei doresti "
    "poti trebuie trimit pornesc opresc caut deschid inchid ora orele zilei seara dimineata afara doua trei "
    "patru cinci sase sapte opt zece mesajul mesaje emailul alarma muzica lumina luminile vremea ploua")
#: English that holds one of those words: "I am", "8 am", "o'clock", "e-mail", "Da Vinci", and capitals
#: such as AI, UN or LA.
_NOT_ROMANIAN = re.compile(r"\b(?i:i\s+am|am\s+i|o['’](?=\w)|e-(?=mail)|e\.g|da\s+vinci)\b|\d\s*(?i:am)\b|\b[A-Z]{2,3}\b")
_ENGLISH_WORDS = (
    "the and is was were be been it its this that these those you your we our they their he she his her of "
    "to for with from at by on not have has had will would can could should do does did there what when "
    "where which who how my if but hello good today tomorrow yesterday")
_ROMANIAN, _ENGLISH = frozenset(_ROMANIAN_WORDS.split()), frozenset(_ENGLISH_WORDS.split())


def speaks(text: str, lang: Any = None, voice: Any = None, *, default: str = "en") -> bool:
    """Whether *text* is English as far as anyone can tell. The words decide when they lean one way: the
    HUD sends its own language with a reply, and the reply can be in the other. When they do not, the
    request's language does, then the voice's, then *default*."""
    english = sum(word.lower() in _ENGLISH for word in _WORD.findall(text))
    romanian = sum(bool(_ROMANIAN_LETTERS.search(word)) or word.lower() in _ROMANIAN
                   for word in _WORD.findall(_NOT_ROMANIAN.sub(" ", text)))
    if romanian != english:
        return english > romanian
    for hint in (lang, voice_lang(voice), default):
        if isinstance(hint, str) and hint.strip():
            return hint.strip().lower().startswith("en")
    return True


# ── synthesis ────────────────────────────────────────────────────────────────────────────

_LOCK = threading.Lock()                        # one synthesis at a time: it uses every core
_PLACES = threading.BoundedSemaphore(MAX_AT_ONCE)
_loaded: tuple[Any, Any] = (None, None)         # (key of the files, the loaded model)
_failed: tuple[Any, str] = (None, "")           # (key of the files, the exception's name)


class _Job:
    """One reply. ``abandoned`` is set when nobody waits for it any more."""

    def __init__(self, text: str, voice: Any, limit: float) -> None:
        self.text, self.voice = text, voice
        self.limit = limit
        self.until = time.monotonic() + limit
        self.abandoned = False


def _model(files: tuple[Path, Path]) -> Any:
    global _loaded, _failed
    key = _key(files)
    if _loaded[0] == key:
        return _loaded[1]
    try:
        from kokoro_onnx import Kokoro  # type: ignore[import-not-found]

        model = Kokoro(str(files[0]), str(files[1]))
    except Exception as exc:
        logger.warning("Kokoro did not load: %s", exc)
        _failed = (key, type(exc).__name__)
        raise
    _loaded, _failed = (key, model), (None, "")
    return model


def _pick_voice(model: Any, requested: Any) -> str:
    """The voice asked for when Kokoro has it, else a default English one (an edge voice's name, a
    Piper one, a typo)."""
    known = list(model.get_voices())
    name = requested.strip() if isinstance(requested, str) else ""
    if name.lower().startswith("kokoro:"):
        name = name[len("kokoro:"):].strip()
    if name.lower() in known:
        return name.lower()
    preferred = DEFAULT_AMERICAN if name.lower().startswith("en-us") else DEFAULT_BRITISH
    if preferred in known:
        return preferred
    # Only a published one: another may be a copy of a person, and nobody asked for it by name (H525).
    english = next((voice for voice in known if _VOICE_NAME.match(voice) and voice in KOKORO), None)
    if english is None:
        raise ValueError("the voices file has no published English voice")
    return english


def _pieces(text: str) -> list[str]:
    pieces: list[str] = []
    for sentence in split_sentences(text) or [text]:
        if pieces and len(pieces[-1]) + len(sentence) < MAX_PIECE_CHARS:
            pieces[-1] += " " + sentence
        else:
            pieces.append(sentence)
    return pieces


def _synthesize(job: _Job) -> bytes:
    """The reply as a WAV file's bytes. Runs in a worker thread."""
    while not _LOCK.acquire(timeout=0.5):
        if job.abandoned or time.monotonic() > job.until:
            raise TimeoutError("another reply is still being spoken")
    try:
        files = _files()
        if files is None:
            raise FileNotFoundError("the model files are gone")
        model = _model(files)
        voice = _pick_voice(model, job.voice)
        import numpy as np

        parts, rate = [], 0
        for piece in _pieces(job.text):
            if job.abandoned or time.monotonic() > job.until:
                raise TimeoutError("the reply took too long")
            samples, rate = model.create(piece, voice=voice, speed=1.0,
                                         lang="en-gb" if voice.startswith("b") else "en-us")
            if parts:
                parts.append(np.zeros(int(rate * 0.25), dtype=np.float32))      # the breath between sentences
            parts.append(np.asarray(samples, dtype=np.float32).reshape(-1))
        audio = np.concatenate(parts) if parts else np.zeros(0, dtype=np.float32)
    finally:
        _LOCK.release()
    if not audio.size:
        raise ValueError("no sound came out")
    pcm = (np.clip(np.nan_to_num(audio), -1.0, 1.0) * 32767.0).astype("<i2").tobytes()
    out = io.BytesIO()
    with wave.open(out, "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(int(rate))
        wav.writeframes(pcm)
    return out.getvalue()


async def synthesize(text: str, voice: Any = None) -> bytes:
    """*text* spoken, as the bytes of a WAV file; raises when it cannot. The import, the load and the
    synthesis run in a worker thread."""
    job = _Job(text, voice, timeout_for(TIMEOUT_S))
    if not _PLACES.acquire(blocking=False):
        raise TimeoutError("too many replies wait for this voice")
    try:
        return await asyncio.wait_for(asyncio.to_thread(_synthesize, job), timeout=job.limit)
    finally:
        job.abandoned = True                    # finished, or nobody waits: a running one stops at the next piece
        _PLACES.release()


__all__ = [
    "ENGLISH_ONLY_TEXT", "FILES_MISSING", "LOAD_FAILED", "MODEL_FILES", "NOT_INSTALLED",
    "VOICES_FILE", "WRONG_PACKAGE", "installed", "model_dir", "names_a_voice", "ready", "speaks", "status",
    "synthesize",
]
