"""transcribe_server.py — one transcription server that speaks the OpenAI API (H529).

``POST <address>/audio/transcriptions`` is what many local speech programs answer (LocalAI, Speaches,
whisper.cpp's server under that path), so one adapter covers them. The owner names the server in ``voice.stt_server_url`` and
chooses it with ``voice.stt_engine`` = ``server``; nothing chooses it for them, and when it fails nothing takes its
place.

* **Where a recording may go.** This computer or the home network, by its name and by every address that name leads
  to. No service of the internet: what is recorded is a person's voice, said before anybody knows which agent it is
  for, and some agents never use a cloud. ``voice.local_only`` and strict local mode leave only a server on this
  computer. A redirect is not followed, and no key is sent.
* **What is asked for.** ``verbose_json`` with word times and, when a caller wants speakers, ``diarize``. A server
  that refuses that is asked once more for the words alone.
* **What comes back** is read in pieces up to :data:`MAX_ANSWER_BYTES` and checked by :mod:`.transcript`.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
from dataclasses import dataclass
from typing import Any

from agents.core.outbound import client_options, leads_home

from . import transcript
from .local_providers import _read_audio, sniff_input_audio
from .openai_speech import endpoint_of

logger = logging.getLogger("jarvis.voice.transcribe_server")

SUFFIX = "/audio/transcriptions"
DEFAULT_MODEL = "whisper-1"
#: A long recording on a slow computer takes minutes.
TIMEOUT_S = 600.0
MAX_ANSWER_BYTES = 8 * 1024 * 1024
ENGINE = "speech server"
UNAVAILABLE = "[STT unavailable]"
_MODEL = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:()+/-]{0,199}")
_MIME = {".wav": "audio/wav", ".mp3": "audio/mpeg", ".ogg": "audio/ogg", ".flac": "audio/flac", ".webm": "audio/webm"}


@dataclass(frozen=True)
class Server:
    endpoint: str
    host: str
    model: str
    #: It runs on this computer, so the recording does not leave it.
    here: bool


def _checked(address: str) -> tuple[str, str]:
    endpoint, host, official = endpoint_of(address, SUFFIX)
    if official:
        raise ValueError("a recording goes only to a server on this computer or on your home network")
    return endpoint, host


def setting_problem(key: str, value: Any) -> str | None:
    """Why ``voice.<key>`` cannot be saved as *value*, or None. Empty is always fine: it is not set."""
    text = str(value or "").strip()
    if key == "stt_server_url" and text:
        try:
            _checked(text)
        except ValueError as exc:
            return f"{key}: {exc}"
    elif key == "stt_server_model" and text and not _MODEL.fullmatch(text):
        return f"{key}: a name of letters, digits and _ . : ( ) + / -, at most 200 characters"
    return None


def server() -> Server | None:
    """The owner's transcription server as the settings stand now, or None when it may not be used."""
    from agents.core.llm.local_turn import strict_local
    from agents.core.llm.model_setup import is_loopback_url

    from .local_providers import _setting, local_only

    address = _setting("stt_server_url", "")
    if not isinstance(address, str) or not address.strip():
        return None
    try:
        endpoint, host = _checked(address)
    except ValueError as exc:
        logger.warning("voice: the transcription server is not used: %s", exc)
        return None
    model = _setting("stt_server_model", "")
    here = is_loopback_url(endpoint)
    if not here and (local_only() or strict_local()):
        return None
    return Server(endpoint, host, model.strip() if isinstance(model, str) and model.strip() else DEFAULT_MODEL, here)


def label(found: Server | None) -> str:
    if found is None:
        return "your transcription server"
    return "your transcription server (this computer)" if found.here else f"your transcription server at {found.host} (your network)"


async def transcribe(audio: Any, language: str, *, speakers: bool = False) -> transcript.Heard:
    """What the owner's server hears in *audio*; a failure is one of the STT sentinels, never an exception."""
    found = await asyncio.to_thread(server)
    if found is None:
        return transcript.Heard(UNAVAILABLE)
    data = await asyncio.to_thread(_read_audio, audio)
    if data is None:
        return transcript.Heard("[STT error: no audio]")
    if not await asyncio.to_thread(leads_home, found.host):
        logger.warning("voice: the name of the transcription server leads to no address of the home network; nothing was sent")
        return transcript.Heard("[STT error: the transcription server was not found on your network]")
    asked = {"model": found.model, "response_format": "verbose_json", "timestamp_granularities[]": ["word", "segment"],
             **({"language": language.split("-")[0]} if language else {}), **({"diarize": "true"} if speakers else {})}
    try:
        async with asyncio.timeout(TIMEOUT_S):
            status, answer = await _post(found, data, asked)
            if status in (400, 422):
                plain = {key: value for key, value in asked.items() if key in ("model", "language")}
                status, answer = await _post(found, data, {**plain, "response_format": "json"})
    except Exception as exc:  # noqa: BLE001 — a server that does not answer is one failure, whatever its name
        logger.warning("%s did not transcribe (%s)", label(found), type(exc).__name__)
        return transcript.Heard("[STT error: the transcription server did not answer]")
    if status != 200 or answer is None:
        logger.warning("%s answered with status code %s", label(found), status)
        return transcript.Heard("[STT error: the transcription server refused the recording]")
    try:
        payload = json.loads(answer)
    except (ValueError, RecursionError):
        payload = None
    heard = await asyncio.to_thread(transcript.read, payload, engine=ENGINE)
    return heard or transcript.Heard("[STT error: the transcription server's answer cannot be read]")


async def _post(found: Server, data: bytes, fields: dict[str, Any]) -> tuple[int, bytes | None]:
    """``(status, the answer)``; the answer is None unless it is a 200 of a size that is read."""
    import httpx

    suffix = sniff_input_audio(data[:16])
    file = (f"recording{suffix}", data, _MIME.get(suffix, "application/octet-stream"))
    async with (httpx.AsyncClient(timeout=TIMEOUT_S, follow_redirects=False, **client_options(base_url=found.endpoint)) as client,
                client.stream("POST", found.endpoint, data=fields, files={"file": file}) as answer):
        if answer.status_code != 200:
            return answer.status_code, None
        body = bytearray()
        async for piece in answer.aiter_bytes():
            body += piece
            if len(body) > MAX_ANSWER_BYTES:
                logger.warning("%s answered with more than %s MiB; it is not used", label(found), MAX_ANSWER_BYTES // (1024 * 1024))
                return 200, None
    return 200, bytes(body)


__all__ = ["DEFAULT_MODEL", "ENGINE", "Server", "label", "server", "setting_problem", "transcribe"]
