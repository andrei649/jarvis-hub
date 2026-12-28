"""Voice endpoints — TTS, sentence-level streaming TTS, STT, capabilities (extracted from web.py, CLN-3).

Covers the browser-facing voice loop's server side:
- `POST /tts` — synthesize a whole reply to MP3 (edge-tts).
- `POST /tts/stream` — H5.16 sentence-level streaming (opt-in `voice.sentence_streaming`,
  default off → 409); frames one sentence's audio at a time so playback starts after #1.
- `POST /api/voice/stt` — transcribe a raw browser MediaRecorder blob via local Whisper; `?detail=1` adds who said
  what and when (H529).
- `GET /api/voice/config` — H532: the stop phrases, tones, talk key and thresholds that every voice client uses.
- `GET /api/voice/capabilities` — honest report of what the host's voice engines can do.
- `GET /api/voice/listening` + `/stream` — H222: whether a mic path is open, read-only.
- `GET|POST /api/admin/voice/commands` — H613: the TTS/STT command providers (admin-only;
  a set waits for a human in the Decision Inbox, a clear applies at once).

The `_STT_ENGINE` singleton + `_stt_engine()` accessor and the `TTSRequest` model /
`_tts_stream_enabled()` helper are voice-only (no external use, no test rebinds them),
so they move here with the domain. No orchestrator dependency.
"""

import asyncio
import contextlib
import json
import logging
import os
import threading
from pathlib import Path
from typing import Literal, Optional

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import JSONResponse, Response, StreamingResponse
from pydantic import BaseModel, ConfigDict, Field, StrictStr

from agents.core.app_state import get_orch
from agents.core.env_config import env_str
from agents.core.routers._deps import admin_guard, user_guard
from agents.core.web_helpers import nocache_json, read_bounded_body

logger = logging.getLogger("jarvis.web")

router = APIRouter(tags=["voice"])


# ── TTS endpoint ─────────────────────────────────────────────────

class TTSRequest(BaseModel):
    text: str = Field(..., max_length=4096)
    lang: str = "ro"
    # "auto", "xtts" (cloned), "elevenlabs", "piper:<model>", "openai:<voice>", "command", or an edge voice;
    # None = the voice in Settings
    voice: Optional[str] = None


#: The ``X-Nerva-Speech`` value of a 204 from ``/tts``: the text normalised to nothing.
NOTHING_TO_SAY = "nothing_to_say"
#: What ``/tts`` answers when no server-side TTS path exists at all.
NO_TTS = ("no TTS engine: edge-tts not installed. Run: pip install edge-tts — or, for Piper, pip install "
          "piper-tts and put a voice's <name>.onnx with its <name>.onnx.json in <data>/voice/piper (or the "
          "directory voice.piper_model_dir names); or, for Kokoro (English), pip install kokoro-onnx and put "
          "kokoro-v1.0.onnx with voices-v1.0.bin in <data>/voice/kokoro. With voice.local_only on, only Piper, Kokoro, "
          "XTTS or a speech server on this computer speak.")
_MEDIA_TYPES = {".wav": "audio/wav", ".ogg": "audio/ogg", ".flac": "audio/flac", ".mp3": "audio/mpeg"}


def _media_type(path: str) -> str:
    """The audio type of a synthesized file, by its suffix (Piper and commands write wav)."""
    return _MEDIA_TYPES.get(Path(str(path)).suffix.lower(), "audio/mpeg")


@router.post("/tts", dependencies=[Depends(user_guard)])
async def tts_endpoint(req: TTSRequest):
    """Synthesize text to speech and return MP3 audio."""
    try:
        # Warm the optional voice stack off the event loop first (see
        # `_voice_engines`). After it, this import is a sys.modules hit.
        await _voice_engines()
        from core.voice.tts import TTSEngine, local_voice_kind, take_clip, tts_available
        if not await asyncio.to_thread(tts_available):
            return JSONResponse({"error": NO_TTS}, status_code=503)
        from agents.core.settings_db import get_value
        engine = TTSEngine(default_voice=get_value("voice", "tts_voice", "auto"))
        # H526: a reply with nothing worth saying (all code, emoji or reasoning) is an
        # answer — 204 with the reason — not a synthesis failure for the client to retry.
        if not engine.speech_for(req.text, voice=req.voice, lang=req.lang):
            return Response(status_code=204, headers={"X-Nerva-Speech": NOTHING_TO_SAY,
                                                      "Cache-Control": "no-cache"})
        audio_path = await engine.speak(req.text, voice=req.voice, lang=req.lang)
        if not audio_path:
            selected_voice = req.voice or engine.default_voice
            if local_voice_kind(selected_voice) == "provider":
                from agents.core.voice.local_providers import command_ready

                # The named approval may disappear before or during synthesis.
                # Recheck full authority before classifying a failed send: an
                # unavailable provider is 503, while a still-approved provider
                # with a runtime synthesis failure remains 500.
                provider_id = selected_voice[len("provider:"):]
                ready = await asyncio.to_thread(command_ready, "tts", provider_id=provider_id)
                if not ready.ok:
                    return JSONResponse({"error": "named TTS provider unavailable"}, status_code=503)
            if engine.last_consent_status.get("allowed") is False:
                # H525: the voice needs a consent it does not have, and no stock voice could speak instead.
                return JSONResponse({"error": engine.last_consent_status["message"], "reason": "voice_consent_required"},
                                    status_code=503)
            if engine.last_refusal:
                # No engine here speaks the reply's language: a setup answer, not a crash.
                return JSONResponse({"error": engine.last_refusal, "reason": "language_not_supported"},
                                    status_code=503)
            return JSONResponse({"error": "TTS synthesis failed"}, status_code=500)
        # Read whole and deleted before the answer starts, so a client that leaves
        # mid-download cannot leave the clip behind.
        return Response(
            await take_clip(audio_path),
            media_type=_media_type(audio_path),
            headers={"Cache-Control": "no-cache"},
        )
    except Exception:
        logger.exception("TTS error")
        return JSONResponse({"error": "internal error", "code": 500}, status_code=500)


# ── Sentence-level streaming TTS (H5.16) ─────────────────────────
#
# `/tts` synthesizes the whole reply before any audio comes back, so the user waits
# for the full message. `/tts/stream` splits the reply into sentences and streams each
# one's audio as soon as it's synthesized, so playback can start after sentence #1.
# Opt-in: gated by the `voice.sentence_streaming` setting (default off — back-compat).
#
# Wire framing (one frame per sentence, in order):
#   <json-header>\n<raw-audio-bytes>
# where the header is a single-line JSON object
#   {"idx": int, "text": str, "lang": str, "bytes": int, "done": bool}
# and exactly `bytes` audio bytes follow. A terminal frame {"done": true, "bytes": 0}
# (no audio) closes the stream. A sentence that failed to synthesize gets bytes:0 and
# is skipped by the client. This is multipart-free (no python-multipart) like /tts.

def _tts_stream_enabled() -> bool:
    """Whether sentence-level streaming TTS is turned on (default off)."""
    from agents.core.settings_db import get_value
    return bool(get_value("voice", "sentence_streaming", False))


@router.post("/tts/stream", dependencies=[Depends(user_guard)])
async def tts_stream_endpoint(req: TTSRequest):
    """Stream sentence-by-sentence TTS audio frames (opt-in). See module comment."""
    import json as _json

    await _voice_engines()  # heavy import off the loop; see `_voice_engines`
    from core.voice.tts import TTSEngine, take_clip, tts_available

    if not _tts_stream_enabled():
        return JSONResponse(
            {"error": "sentence streaming disabled. Enable voice.sentence_streaming.",
             "enabled": False},
            status_code=409,
        )
    if not await asyncio.to_thread(tts_available):
        return JSONResponse({"error": NO_TTS}, status_code=503)
    from agents.core.settings_db import get_value
    engine = TTSEngine(default_voice=get_value("voice", "tts_voice", "auto"))

    async def _gen():
        try:
            async for idx, sentence, path in engine.speak_stream(
                req.text, voice=req.voice, lang=req.lang,
            ):
                audio = b""
                if path:
                    try:
                        # Read off the event loop (audit A4) and deleted before the
                        # frame is sent: a client can leave at any frame.
                        audio = await take_clip(path)
                    except Exception:
                        logger.warning("tts/stream: cannot read chunk %s", path)
                        audio = b""
                head = {
                    "idx": idx, "text": sentence, "lang": req.lang,
                    "bytes": len(audio), "done": False,
                }
                refused = engine.last_refusal or (
                    engine.last_consent_status["message"] if engine.last_consent_status.get("allowed") is False else None)
                if not audio and refused:
                    head["error"] = refused
                header = _json.dumps(head)
                yield header.encode("utf-8") + b"\n" + audio
        except Exception:
            logger.exception("tts/stream error")
        # Terminal frame.
        yield _json.dumps({"idx": -1, "text": "", "lang": req.lang, "bytes": 0,
                           "done": True}).encode("utf-8") + b"\n"

    return StreamingResponse(
        _gen(),
        media_type="application/octet-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


# ── STT endpoint (browser mic → local Whisper) ───────────────────
#
# The voice engines (Whisper/edge-tts/XTTS) were built for Howard — a mic wired to
# the server. The HUD runs in a browser, so the loop is: browser captures audio
# (getUserMedia/MediaRecorder) → POSTs the blob here → local Whisper transcribes →
# normal /chat/stream. Honest degradation: if faster-whisper isn't installed we 503
# with an install hint — never a fabricated transcript.

_STT_ENGINE = None
# Guards the lazy build below. While `_stt_engine()` was called directly from an
# async handler, the check-then-act was accidentally safe: nothing between the
# `is None` test and the assignment awaits, so the event loop could not interleave
# another request. Moving the call to `asyncio.to_thread` — which is what stops it
# freezing the loop — made it genuinely concurrent, and two simultaneous STT
# requests would each see None and load a SECOND Whisper model onto the GPU.
_STT_ENGINE_LOCK = threading.Lock()


def _stt_engine():
    """Lazily build and cache one Whisper engine (model load is expensive).

    BLOCKING, and expensively so: `STTEngine.__init__` calls `_init_model()`,
    which imports torch, probes CUDA, and loads the whole Whisper model onto the
    GPU. Call it through `asyncio.to_thread` from async code — never directly, or
    the first spoken word freezes every other request for the length of a model
    load. Stays synchronous so the existing `patch.object(..., "_stt_engine")`
    test seams keep working unchanged.

    Exactly one engine is ever built: the double-checked lock means concurrent
    callers pay for one model load, not one each.
    """
    global _STT_ENGINE
    if _STT_ENGINE is not None:
        return _STT_ENGINE
    with _STT_ENGINE_LOCK:
        if _STT_ENGINE is None:
            from core.voice.stt import STTEngine

            from agents.core.settings_db import get_value
            _STT_ENGINE = STTEngine(model_size=get_value("voice", "stt_model_size", "medium"))
    return _STT_ENGINE


def whisper_load_error() -> Optional[str]:
    """Why Whisper did not load, or None (it did, or nobody has spoken yet). The engine of these routes
    answers for itself; before it is built, the last attempt of another one (the hub's own microphone,
    `VoicePipeline`) or a package that does not import answers."""
    if _STT_ENGINE is None:
        from agents.core.voice import local_providers

        return local_providers.whisper_load_error()
    error = getattr(_STT_ENGINE, "load_error", None)
    return error if isinstance(error, str) else None


@router.post("/api/voice/stt", dependencies=[Depends(user_guard)])
async def stt_endpoint(request: Request, lang: Optional[str] = Query(None),
                       detail: bool = Query(False, description="Also the time of each word and part, and the speaker")):
    """Transcribe a raw audio body (browser MediaRecorder blob) via local Whisper.

    Raw body (not multipart) keeps this dependency-free — no python-multipart needed.
    Language falls back to the /admin `voice.stt_language` setting when the caller
    doesn't pass ?lang=. ``"stop": true`` says that a stop phrase was all that was said (H532): the
    client ends the conversation and sends no message.

    ``?detail=1`` adds ``engine``, ``duration``, ``words``, ``segments`` (each with its ``speaker``),
    ``speakers`` and ``problems``. A field is null when the engine does not give it: Whisper tells no
    speakers apart. They hold the words as heard, before the dictation cleanup.
    """
    import tempfile

    await _voice_engines()  # heavy import off the loop; see `_voice_engines`
    from core.voice.stt import HAS_WHISPER

    from agents.core.voice import local_providers
    # H613: the approved STT command transcribes when Whisper is absent — as
    # voice.stt_engine allows (whisper: only Whisper; command: only the command).
    # A model that did not load is retried only by a restart; a failure of the hub's own microphone is
    # not this engine's, so this one still tries.
    failed = whisper_load_error() if _STT_ENGINE is not None or not HAS_WHISPER else None
    if not await asyncio.to_thread(local_providers.stt_available, bool(HAS_WHISPER) and not failed):
        return _no_stt(failed)
    from agents.core.settings_db import get_value
    lang = lang or get_value("voice", "stt_language", "ro")
    tmp = None
    try:
        data = await request.body()
        if not data:
            return JSONResponse({"error": "empty audio"}, status_code=400)
        # Off the loop: the first call here loads Whisper onto the GPU.
        engine = await asyncio.to_thread(_stt_engine)
        if await asyncio.to_thread(engine._use_command):
            # The command path copies the bytes into its own private run directory; the server is posted them.
            text, more = await _heard(engine, data, lang, detail)
            if local_providers.stt_mode() == "server" and text.startswith("[STT error: "):
                # The owner chose this server and can start it: say so instead of "nothing was said".
                why = text.removeprefix("[STT error: ").removesuffix("]")
                return nocache_json({"error": f"Not transcribed: {why}."}, status_code=502)
        else:
            with tempfile.NamedTemporaryFile(suffix=".webm", delete=False) as f:
                f.write(data)
                tmp = f.name
            text, more = await _heard(engine, tmp, lang, detail)
            # The first recording is what loads the model (and what opens the CUDA libraries).
            failed = getattr(engine, "load_error", None)
            if isinstance(failed, str) and text != "[silence]" and local_providers.is_stt_sentinel(text):
                return _no_stt(failed)
        # 0.24 — opt-in dictation cleanup: strip fillers/stutters + apply spoken
        # punctuation. Sentinel transcripts ([silence], [STT unavailable]) pass
        # through untouched, and the removal counts stay inspectable.
        if get_value("voice", "dictation_cleanup", False) and text and not local_providers.is_stt_sentinel(text):
            from core.voice.dictation import clean_dictation
            cleaned = clean_dictation(text, lang=lang)
            return nocache_json({"text": cleaned["text"], "lang": lang, **_stop_flag(text, cleaned["text"]),
                                 "dictation": {"cleaned": True, "removed": cleaned["removed"]}, **more})
        return nocache_json({"text": text, "lang": lang, **_stop_flag(text), **more})
    except Exception:
        logger.exception("STT error")
        return JSONResponse({"error": "internal error", "code": 500}, status_code=500)
    finally:
        if tmp:
            with contextlib.suppress(OSError):
                os.unlink(tmp)


async def _heard(engine, audio, lang: str, detail: bool) -> tuple[str, dict]:
    """The words, and with *detail* the fields that say when and by whom."""
    if not detail:
        return await engine.transcribe_async(audio, language=lang), {}
    heard = await engine.hear(audio, lang, words=True, speakers=True)
    return heard.text, heard.details()


def _stop_flag(*heard: str) -> dict:
    """``{"stop": True}`` when one form of what was heard is a stop phrase and nothing else."""
    from agents.core.voice.client_config import is_stop_phrase

    return {"stop": True} if any(is_stop_phrase(text) for text in heard) else {}


@router.get("/api/voice/config", dependencies=[Depends(user_guard)])
async def voice_client_config():
    """H532 — how a voice client behaves: the phrases that end a conversation, whether tones are played, the
    talk key and the thresholds, from the owner's ``voice`` settings, checked and in one spelling."""
    from agents.core.voice import client_config

    return nocache_json(await asyncio.to_thread(client_config.read))


#: ``voice.stt_engine`` is ``server`` and there is none to ask (H529).
NO_SERVER = ("The speech engine is set to your own transcription server, and none can be used. Set voice.stt_server_url. "
             "With voice.local_only or strict local mode it has to run on this computer.")


def _no_stt(failed: Optional[str]) -> JSONResponse:
    """503: nothing here can transcribe, because the model did not load or nothing is installed."""
    from agents.core.voice import local_providers

    if local_providers.stt_mode() == "server":
        return JSONResponse({"stt": False, "error": NO_SERVER, "stt_error": NO_SERVER}, status_code=503)
    body: dict = {"error": failed or "faster-whisper not installed. Run: pip install faster-whisper", "stt": False}
    if failed:
        body["stt_error"] = failed
    return JSONResponse(body, status_code=503)


# Which server-side voice engines this process has. Derived purely from module
# imports, so it cannot change while the process runs — probe once, then serve
# from here.
#
# It used to be probed inline, per request. `core.voice.stt` does
# `from faster_whisper import WhisperModel` at module scope, which drags in
# ctranslate2 and the CUDA runtime; `core.voice.tts` similarly pulls edge-tts and
# kokoro. On a box where those ARE installed (the GPU host this ships for — not
# CI, where the ImportError returns in milliseconds and hides the cost) that
# import is seconds of synchronous work executed directly on the event loop.
# Nothing else can run during it: a single first hit on this route stalls every
# other in-flight request, which is why routes with no I/O of their own were
# observed hanging alongside it.
_caps_cache: dict | None = None
_caps_lock = asyncio.Lock()


def _probe_voice_engines() -> dict:
    """Import the optional voice stacks and report what is present. BLOCKING."""
    from core.voice.stt import HAS_WHISPER
    try:
        from core.voice.tts import (
            HAS_EDGE,
            last_persona_consent_status,
            voice_persona_consent_status,
        )
    except Exception:
        HAS_EDGE = False
        voice_persona_consent_status = None
        last_persona_consent_status = None
    try:
        from core.voice.tts import HAS_KOKORO
    except Exception:
        HAS_KOKORO = False
    return {
        "has_whisper": bool(HAS_WHISPER),
        "has_edge": bool(HAS_EDGE),
        "has_kokoro": bool(HAS_KOKORO),
        # Kept as a callable, not a value: consent is revocable, so it must be
        # read fresh on every request even though the import result is cached.
        "consent_fn": voice_persona_consent_status,
        "last_consent_fn": last_persona_consent_status,
    }


async def _voice_engines() -> dict:
    """`_probe_voice_engines()` off the event loop, once per process."""
    global _caps_cache
    if _caps_cache is None:
        async with _caps_lock:  # concurrent first hits pay for one import, not N
            if _caps_cache is None:
                _caps_cache = await asyncio.to_thread(_probe_voice_engines)
    return _caps_cache


@router.get("/api/voice/capabilities")
async def voice_capabilities():
    """What the voice loop can ACTUALLY do on this host — drives the HUD honestly.

    (The browser always has a fully-local `speechSynthesis` fallback for TTS, which the
    HUD knows about; this reports only the server-side engines.)
    """
    engines = await _voice_engines()
    stt_error = whisper_load_error()
    has_whisper = engines["has_whisper"] and not stt_error
    has_edge = engines["has_edge"]
    kokoro = await asyncio.to_thread(_kokoro_status, engines["has_kokoro"])        # its files, read per request
    has_kokoro = kokoro["available"]
    consent_fn = engines["consent_fn"]
    last_consent_fn = engines.get("last_consent_fn")
    xtts = bool(os.getenv("XTTS_SERVER_URL"))
    eleven = bool(env_str("ELEVENLABS_API_KEY"))
    fish = bool(env_str("FISH_AUDIO_API_KEY"))
    local = await asyncio.to_thread(_local_providers_state, bool(has_whisper))     # H613: read per request
    piper, command = local["piper"], local["command"]
    tts_command = command['tts']['ready']
    stt_command = local['selected_stt_ready']
    named_tts = [row['selector'] for row in local['named']['tts'] if row['ready']]
    stt_selector = local['selected_stt_provider'] or 'command'
    local_only = local["local_only"]
    server = local["speech_server"]                     # H524: the voice "openai"
    # voice.local_only: only Piper, Kokoro, XTTS or a speech server on this computer speak (never edge,
    # ElevenLabs, Fish or the TTS command, whose locality the hub cannot check).
    tts = (bool(xtts or has_kokoro or piper["available"] or server["speaks"]) if local_only
           else bool(server["speaks"] or has_edge or has_kokoro or xtts or eleven or fish or piper["available"] or tts_command or named_tts))
    return nocache_json({
        "stt": local["stt"],                           # as voice.stt_engine allows: Whisper and/or the command
        # why Whisper is not used although it is installed: its model did not load (known after the first try)
        "stt_error": (NO_SERVER if not local["stt"] else None) if local["stt_mode"] == "server"
                     else stt_error if local["stt_mode"] != "command" else None,
        "tts": tts,
        # an on-device TTS path exists (the command is not counted: its locality is not checked)
        "tts_local": bool(xtts or has_kokoro or piper["available"] or (server["speaks"] and server["here"])),
        "local_only": local_only,
        "persona_voice": (
            consent_fn()
            if consent_fn else
            {"required": True, "granted": False, "allowed": False, "message": "voice consent status unavailable"}
        ),
        # H525: the voice in Settings, what it is and whether it may be spoken now
        "configured_voice": local["configured_voice"],
        "last_consent_status": last_consent_fn() if callable(last_consent_fn) else None,
        "providers": {
            "stt": local["stt_server"] if local["stt_mode"] == "server" else
                   ("faster-whisper" if has_whisper and local["stt_mode"] != "command"
                    else (stt_selector if stt_command and local["stt_mode"] != "whisper" else None)),
            "xtts": xtts, "elevenlabs": eleven, "fish_audio": fish,
            "edge_tts": has_edge, "kokoro": has_kokoro, "speech_server": server,
            "kokoro_status": {key: kokoro[key] for key in ("available", "reason", "message")},
            "piper": piper, "command": command, "named": local["named"],
            "named_error": local["provider_store_error"],
        },
        # the voice picker: the first local voice, the Piper models, Kokoro's English voices, the owner's speech
        # server, and the command provider when it is ready
        "voices": ["auto"] + (["openai"] if server["set"] else []) + piper["voices"] + kokoro["voices"] + (["command"] if tts_command else []) + named_tts,
    })


def _kokoro_status(has_package: bool) -> dict:
    from agents.core.voice import kokoro_local

    return kokoro_local.status(bool(has_package))


def _local_providers_state(has_whisper: bool = False) -> dict:
    """H613 — Piper (package or binary, and its models), the command providers, the
    owner's selectors (voice.local_only, voice.stt_engine) and whether STT is available
    under them, now."""
    from agents.core.voice import local_providers

    selected = local_providers.selected_stt_provider()
    if selected is None:
        selected_status = local_providers.command_status('stt')
    else:
        # Named metadata readiness catches store failures and avoids content hashing;
        # actual transcription retains the full-content runtime rechecks.
        ready = local_providers.command_ready('stt', provider_id=selected, verify_content=False)
        selected_status = {'ready': ready.ok, 'reason': ready.reason}
    from agents.core.voice.provider_store import ProviderStoreError
    try:
        named = {side: local_providers.named_command_status(side) for side in local_providers.SIDES}
        store_error = None
    except ProviderStoreError:
        named = {side: [] for side in local_providers.SIDES}
        store_error = 'provider_store_unavailable'
    mode = local_providers.stt_mode()
    stt = (local_providers.stt_available(has_whisper) if selected is None or mode == "server" else
           bool((has_whisper and mode != 'command') or (selected_status['ready'] and mode != 'whisper')))
    return {'provider_store_error': store_error, 'named': named, 'selected_stt_provider': selected, 'selected_stt_ready': selected_status['ready'],
            "piper": local_providers.piper_status(),
            "command": {side: local_providers.command_status(side) for side in local_providers.SIDES},
            "configured_voice": _configured_voice(),
            "speech_server": _speech_server(),
            "stt_server": _transcription_server() if mode == "server" else None,
            "local_only": local_providers.local_only(), "stt_mode": mode, "stt": stt}


def _transcription_server() -> Optional[str]:
    """The owner's transcription server (H529) in words. This read is open, so it names no address."""
    from agents.core.voice import transcribe_server

    found = transcribe_server.server()
    if found is None:
        return None
    return f"your transcription server ({'this computer' if found.here else 'your network'})"


def _speech_server() -> dict:
    """The owner's speech server (H524). This read is open, so it names no address."""
    from agents.core.voice import local_providers, openai_speech

    found = openai_speech.server()
    return {"set": openai_speech.available(), "here": bool(found and found.here), "official": bool(found and found.official),
            "speaks": openai_speech.speaks_for_the_owner(local_providers.local_only())}


def _configured_voice() -> dict:
    """What ``voice.tts_voice`` is and whether it may be spoken now (H525). This read is open: it names
    no file, program or reference."""
    from agents.core.voice import voice_consent

    voice, found, answer = voice_consent.configured()
    return {"voice": voice, "capability": found.capability, "allowed": answer.allowed, "reason": answer.reason or None,
            "message": answer.message}


# ── H613: the TTS / STT command providers (admin-only) ───────────

#: A command is at most 64 elements of at most 4000 characters: a body past this is not one.
VOICE_COMMAND_MAX_BODY = 300_000


class VoiceCommandBody(BaseModel):
    """``{side, argv}`` asks for a command; ``{side, clear: true}`` clears one. Nothing
    else: a missing or empty argv without ``clear`` (a typo, a bare dry run) is a 422, not
    a clear, and an unknown key is refused."""
    model_config = ConfigDict(extra="forbid")

    side: str = Field(..., max_length=8)                   # "tts" or "stt"
    argv: Optional[list[str]] = Field(None, max_length=64)
    provider_id: Optional[StrictStr] = None
    voice_capability: Optional[Literal["stock", "cloning"]] = None    # H525: what the TTS command's voice is
    clear: bool = False                                    # the only way to clear a side
    dry_run: bool = False                                  # validate / preview; never writes


@router.get("/api/admin/voice/commands", dependencies=[Depends(admin_guard)])
async def voice_commands_status():
    """Per side: configured, armed (``JARVIS_VOICE_COMMANDS``), safe mode, ready (and why
    not), the approved program and fingerprint, and the request waiting for a decision."""
    from agents.core.voice import command_settings

    return nocache_json(await asyncio.to_thread(command_settings.status, get_orch()))


@router.post("/api/admin/voice/commands", dependencies=[Depends(admin_guard)])
async def voice_commands_write(request: Request):
    """Ask for a TTS or STT command provider, or clear one. A set or a change is never
    written here: it goes to the Decision Inbox as an irreversible-tier card naming the
    program and its argv (202), and a human's accept writes it. A clear applies at once
    and is audited. Same-origin JSON only (the admin guard trusts loopback)."""
    from agents.core.routers.admin import _refuse_cross_site_write
    from agents.core.voice import command_settings

    refused = _refuse_cross_site_write(request)
    if refused is not None:
        return refused
    raw = await read_bounded_body(request, VOICE_COMMAND_MAX_BODY)
    if raw is None:
        return nocache_json({"error": "request body too large"}, status_code=413)
    try:
        body = VoiceCommandBody.model_validate(json.loads(raw or b"null"))
    except Exception:  # noqa: BLE001 — malformed JSON or a body that is not this shape
        return nocache_json({"error": "expected {side: tts|stt, argv: [strings], voice_capability?: "
                                      "stock|cloning (tts), dry_run?} or "
                                      "{side: tts|stt, clear: true, dry_run?}"}, status_code=422)
    if body.side not in command_settings.KEYS:
        return nocache_json({"error": "side: tts or stt"}, status_code=422)
    from agents.core.voice.provider_store import valid_provider_id
    if body.provider_id is not None and not valid_provider_id(body.provider_id):
        return nocache_json({'error': 'invalid_provider_id'}, status_code=422)
    orch = get_orch()
    named_kwargs = {} if body.provider_id is None else {'provider_id': body.provider_id}
    if body.clear:
        if body.argv:
            return nocache_json({"error": "clear takes no argv: send {side, clear: true}"}, status_code=422)
        if body.dry_run:                                   # a dry run never writes
            return nocache_json({"ok": True, "dry_run": True, "side": body.side, "would_clear": True, **named_kwargs})
        status, answer = await command_settings.clear(orch, body.side, **named_kwargs)
    elif not body.argv:
        return nocache_json({"error": "argv: a list of strings, the program first — to clear the command, "
                                      "send {side, clear: true}"}, status_code=422)
    else:
        status, answer = await command_settings.request(orch, body.side, list(body.argv), dry_run=body.dry_run,
                                                        voice_capability=body.voice_capability, **named_kwargs)
    return nocache_json(answer, status_code=status)


# ── H222: listening state (read-only) ────────────────────────────

LISTENING_TICK = 0.25          # seconds between reads of the in-process state
LISTENING_KEEPALIVE = 60       # idle ticks between keepalive comments (15 s)


@router.get("/api/voice/listening", dependencies=[Depends(user_guard)])
async def voice_listening():
    """Whether the hub or a satellite is listening now: each source's state, the loudest
    one and ``mic_open``. ``cue`` says whether the hub's own sign for it is on this computer's
    screen, and why not. Nothing here can open or close a mic."""
    from agents.core.voice import cue, listening

    return nocache_json({**listening.snapshot(), "cue": cue.status()})


async def listening_events(read=None, *, sleep=asyncio.sleep, tick: float = LISTENING_TICK,
                           keepalive_every: int = LISTENING_KEEPALIVE, max_iterations: Optional[int] = None):
    """SSE frames: the state once, then again every time ``seq`` moves; keepalives between."""
    if read is None:
        from agents.core.voice import listening

        read = listening.snapshot
    last = None
    idle = 0
    i = 0
    while max_iterations is None or i < max_iterations:
        i += 1
        snap = read()
        if snap.get("seq") != last:
            last = snap.get("seq")
            idle = 0
            yield f"data: {json.dumps({'type': 'listening', **snap})}\n\n"
        else:
            idle += 1
            if keepalive_every and idle % keepalive_every == 0:
                yield ": keepalive\n\n"
        await sleep(tick)


@router.get("/api/voice/listening/stream", dependencies=[Depends(user_guard)])
async def voice_listening_stream():
    """Every change of the listening state, as server-sent events (read-only)."""
    return StreamingResponse(
        listening_events(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


# ── H247: who holds the microphone ───────────────────────────────

class MicArmBody(BaseModel):
    surface: str = Field(..., max_length=16)      # "hud" or "mobile"; the host pipeline arms itself
    client: str = Field(..., max_length=64)
    take_over: bool = False
    renew: bool = False                           # nobody asked anew: 409 after a stop from another place


class MicSurfaceBody(BaseModel):
    surface: str = Field(..., max_length=81)      # "<kind>:<client>", as a lease names it
    take_over: bool = False


_LOOPBACK = {"127.0.0.1", "::1"}


def _mic_device(request: Request, kind: str, client: str) -> str:
    """The microphone a surface would open. A browser the hub sees on loopback runs on
    the hub's own machine and shares its microphone; one elsewhere, and every phone,
    has its own. The client address is the one a trusted proxy vouches for."""
    if kind == "mobile":
        return f"mobile:{client}"
    from agents.core.routers._deps import _web

    host = _web()._real_client_host(request)
    return "host" if host in _LOOPBACK else f"remote:hud:{client}"


def _mic_refusal(refused) -> JSONResponse:
    status = {"not_consented": 403, "mic_busy": 409, "mic_stopped": 409}.get(refused.code, 429)
    body = {"error": refused.code, "detail": refused.message}
    if refused.holder:
        body["holder"] = refused.holder
    return nocache_json(body, status_code=status)


@router.get("/api/voice/mic", dependencies=[Depends(user_guard)])
async def voice_mic_status():
    """H247 — which surface holds each device's microphone, the paused leases and the
    kinds the owner allows to arm (``voice.mic_surfaces``), and whether the hub's sign for an
    open microphone is on this computer's screen (``cue``, H222)."""
    from agents.core.voice import cue, mic

    return nocache_json({**mic.ARBITER.status(), "cue": cue.status()})


@router.post("/api/voice/mic/arm", dependencies=[Depends(user_guard)])
async def voice_mic_arm(body: MicArmBody, request: Request):
    """Arm (or renew) a HUD's or a phone's microphone lease. 403 when the owner has not
    allowed the kind, 409 naming the holder when the device's microphone is held (unless
    ``take_over``). A browser or phone renews within 75 s, or its lease lapses. With ``renew`` a lease that was
    stopped from another place is refused (409 ``mic_stopped``)."""
    from agents.core.voice import mic

    if body.surface not in ("hud", "mobile"):
        return nocache_json({"error": "only a hud or mobile surface arms here"}, status_code=422)
    try:
        lease = mic.ARBITER.arm(body.surface, body.client, device=_mic_device(request, body.surface, body.client),
                                take_over=body.take_over, renew=body.renew)
    except ValueError as err:
        return nocache_json({"error": str(err)}, status_code=422)
    except mic.MicRefused as refused:
        return _mic_refusal(refused)
    return nocache_json({"ok": True, "lease": lease})


@router.post("/api/voice/mic/pause", dependencies=[Depends(user_guard)])
async def voice_mic_pause(body: MicSurfaceBody):
    """Close a surface's microphone but keep its lease (the host pipeline too)."""
    from agents.core.voice import mic

    lease = mic.ARBITER.pause(body.surface)
    if lease is None:
        return nocache_json({"error": "no such lease"}, status_code=404)
    return nocache_json({"ok": True, "lease": lease})


@router.post("/api/voice/mic/resume", dependencies=[Depends(user_guard)])
async def voice_mic_resume(body: MicSurfaceBody):
    """Arm a paused lease again; consent and the device's holder are asked again."""
    from agents.core.voice import mic

    try:
        lease = mic.ARBITER.resume(body.surface, take_over=body.take_over)
    except mic.MicRefused as refused:
        return _mic_refusal(refused)
    if lease is None:
        return nocache_json({"error": "no such lease"}, status_code=404)
    return nocache_json({"ok": True, "lease": lease})


@router.post("/api/voice/mic/stop", dependencies=[Depends(user_guard)])
async def voice_mic_stop(body: MicSurfaceBody):
    """End a surface's lease. The hub's own listener closes its microphone at once and keeps it closed until it is
    started again (``POST /api/voice/wake/listen``) or the hub is; a page or a phone closes its own at its next renewal."""
    from agents.core.voice import mic

    return nocache_json({"ok": True, "stopped": mic.ARBITER.stop(body.surface)})


# ── H602, H533: the wake word ────────────────────────────────────

def _voice_channel():
    return (getattr(get_orch(), "channels", None) or {}).get("voice")


@router.get("/api/voice/wake", dependencies=[Depends(user_guard)])
async def voice_wake_status():
    """Whether a wake word can start a conversation at the hub's computer: ``checks`` with what is missing and what helps,
    ``words`` with who hears each of ``general.wake_words`` and what to say, ``models`` that can be set up, and whether it
    listens now. Asks this computer only: no address is contacted and no microphone is opened."""
    from agents.core.voice import wake_setup

    return nocache_json(await asyncio.to_thread(wake_setup.readiness, _voice_channel()))


@router.post("/api/voice/wake/listen", dependencies=[Depends(user_guard)])
async def voice_wake_listen():
    """Start the hub's own listener again after a stop. Consent (``voice.mic_surfaces``) and the holder of the microphone
    are asked again."""
    from agents.core.voice import mic

    channel = _voice_channel()
    if channel is None or not channel._running:
        return nocache_json({"error": "off", "detail": "The voice channel is off. Turn it on in Settings, Channels."}, status_code=409)
    if "host" not in mic.ARBITER.allowed():
        return nocache_json({"error": "not_consented", "detail": "You have not allowed this computer to listen: add host to who may "
                                                                 "open a microphone."}, status_code=403)
    holder = mic.ARBITER.holder(mic.HOST_DEVICE)
    if holder and holder["surface"] != channel.SURFACE:
        return nocache_json({"error": "mic_busy", "detail": f"The microphone is used by {holder['surface']}. Stop it there first.",
                             "holder": holder}, status_code=409)
    if mic.ARBITER.lease(channel.SURFACE):            # paused by somebody who has let go of it since
        mic.ARBITER.resume(channel.SURFACE)
    channel.listen_again()
    return nocache_json({"ok": True})


def _setup_refusal(refused) -> JSONResponse:
    status = {"unknown_model": 404, "busy": 409, "network_refused": 403}.get(refused.code, 500)
    return nocache_json({"error": refused.code, "detail": refused.message}, status_code=status)


def _wake_models_changed() -> None:
    from agents.core.voice import wake_ears, wake_feed

    wake_ears.forget_model()
    wake_feed.PAGES.forget()
    channel = _voice_channel()
    if channel is not None:
        channel.models_changed()


@router.post("/api/voice/wake/models/{model_id}", dependencies=[Depends(admin_guard)])
async def voice_wake_model_set_up(model_id: str):
    """Download one of the ``models`` of ``GET /api/voice/wake``, which also says how far it is. Each file must have the
    size and SHA-256 that this version of Nerva names, or nothing is kept."""
    from agents.core.voice import wake_setup

    try:
        state = await asyncio.to_thread(wake_setup.begin, model_id, done=_wake_models_changed)
    except wake_setup.SetupRefused as refused:
        return _setup_refusal(refused)
    return nocache_json({"ok": True, "model": state}, status_code=202)


@router.delete("/api/voice/wake/models/{model_id}", dependencies=[Depends(admin_guard)])
async def voice_wake_model_remove(model_id: str):
    """Delete a wake word model that was set up."""
    from agents.core.voice import wake_setup

    try:
        removed = await asyncio.to_thread(wake_setup.remove, model_id)
    except wake_setup.SetupRefused as refused:
        return _setup_refusal(refused)
    if removed:
        _wake_models_changed()
    return nocache_json({"ok": True, "removed": removed})


@router.post("/api/voice/wake/feed", dependencies=[Depends(user_guard)])
async def voice_wake_feed(request: Request, client: str = Query(..., max_length=64)):
    """Sound of a page that waits for the wake word: up to two seconds of 16-bit samples, one channel, 16 kHz. The page
    ``client`` must hold its microphone lease. ``heard`` is the wake word once it was said, and ``said`` what came
    after it, once that is over ("" when nothing did). The sound is not kept."""
    from agents.core.settings_db import get_value
    from agents.core.voice import mic, wake_feed

    pcm = await read_bounded_body(request, wake_feed.MAX_BYTES)
    if pcm is None or len(pcm) % 2:
        return nocache_json({"error": "send at most two seconds of 16-bit samples"}, status_code=413 if pcm is None else 422)
    surface = f"hud:{client}"
    lease = mic.ARBITER.lease(surface)
    if lease is None or lease["state"] != "armed":
        return nocache_json({"error": "no_lease", "detail": "This page does not hold a microphone."}, status_code=409)
    words = [word for word in get_value("general", "wake_words", ["jarvis", "hub"]) or [] if isinstance(word, str)]
    try:
        heard, sound = await asyncio.to_thread(wake_feed.PAGES.feed, surface, words, pcm)
    except OverflowError:
        return nocache_json({"error": "too_many", "detail": "Too many pages wait for the wake word."}, status_code=429)
    if sound is None:
        return nocache_json({"heard": heard})

    async def write_down(wav: bytes) -> str:
        engine = await asyncio.to_thread(_stt_engine)
        return await engine.transcribe_async(wav, language=get_value("voice", "stt_language", "ro"))

    said = await wake_feed.question(sound, heard, write_down)
    return nocache_json({"heard": heard, "said": get_orch().router.addressed_by(heard, said) if said else ""})
