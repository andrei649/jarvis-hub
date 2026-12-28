"""openai_speech.py — one speech server that speaks the OpenAI API (H524).

``POST <address>/audio/speech`` is what OpenAI answers and what many local speech programs answer too
(Kokoro-FastAPI, LocalAI, openedai-speech), so one adapter covers them. The owner names the server in
``voice.speech_server_url``, its model in ``voice.speech_server_model`` and its voice in
``voice.speech_server_voice``; the voice ``openai`` speaks with that one, ``openai:<voice>`` with another of
the same server.

* **Where the text may go.** The address is this computer, the home network (by its name or number alone,
  :func:`agents.core.outbound.at_home`) or ``https://api.openai.com``. Any other is refused, so a mistyped
  address never sends a reply to a stranger. ``voice.local_only`` leaves only a server on this computer.
* **The key.** OpenAI's own service gets the owner's OpenAI key. No other server is sent a key.
* **The answer.** Read in pieces and given up past :data:`MAX_AUDIO_BYTES`; what does not start like a sound
  file is not used. :func:`post_audio` does the same for the other speech services called over HTTP.
"""

from __future__ import annotations

import asyncio
import logging
import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit

from agents.core.outbound import at_home, client_options

from .local_providers import MAX_AUDIO_OUT_BYTES, sniff_audio

logger = logging.getLogger("jarvis.voice.openai_speech")

OFFICIAL_HOST = "api.openai.com"
#: The key pool and the guest shares know OpenAI by this name.
KEY_PROVIDER, KEY_ENV = "openai-responses", "OPENAI_API_KEY"
#: The voices OpenAI publishes. Any other id there can be a custom voice, made from a person's recording.
OPENAI_VOICES = frozenset({"alloy", "ash", "ballad", "cedar", "coral", "echo", "fable", "marin", "nova", "onyx",
                           "sage", "shimmer", "verse"})
MAX_AUDIO_BYTES = MAX_AUDIO_OUT_BYTES
TIMEOUT_S = 60.0
_DEFAULTS = {True: ("gpt-4o-mini-tts", "alloy"), False: ("tts-1", "")}
_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.()+/-]{0,99}")
_PATH = re.compile(r"[A-Za-z0-9_./-]*")
SUFFIX = "/audio/speech"


@dataclass(frozen=True)
class Server:
    endpoint: str
    host: str
    model: str
    voice: str
    #: OpenAI's own service; else a server of the owner's.
    official: bool
    #: It runs on this computer, so the text does not leave it.
    here: bool


def endpoint_of(address: str, suffix: str = SUFFIX) -> tuple[str, str, bool]:
    """``(the address to post to, host, OpenAI's own)`` of *address* for the call *suffix*, or ``ValueError`` with why not."""
    text = address.strip()
    try:
        parts = urlsplit(text)
        host, port = (parts.hostname or "").rstrip("."), parts.port
    except ValueError:
        raise ValueError("the address of the speech server cannot be read") from None
    if parts.scheme not in ("http", "https") or not host:
        raise ValueError("the speech server is an address such as http://127.0.0.1:8880/v1")
    if parts.username is not None or parts.password is not None or parts.query or parts.fragment:
        raise ValueError("the address of the speech server holds no user name, password, ? or #")
    if len(text) > 300 or not _PATH.fullmatch(parts.path) or ".." in parts.path:
        raise ValueError("the address of the speech server has a path that cannot be used")
    official = host == OFFICIAL_HOST
    if official and (parts.scheme != "https" or port not in (None, 443)):
        raise ValueError(f"OpenAI's own service is https://{OFFICIAL_HOST}/v1")
    if not official and not at_home(host):
        raise ValueError("the speech server must be on this computer, on your home network, or "
                         f"https://{OFFICIAL_HOST}/v1")
    path = parts.path.rstrip("/") or "/v1"
    return f"{parts.scheme}://{parts.netloc}{path.removesuffix(suffix)}{suffix}", host, official


def setting_problem(key: str, value: Any) -> str | None:
    """Why ``voice.<key>`` cannot be saved as *value*, or None. Empty is always fine: it is not set."""
    text = str(value or "").strip()
    if not text:
        return None
    if key == "speech_server_url":
        try:
            endpoint_of(text)
        except ValueError as exc:
            return f"{key}: {exc}"
    elif not _NAME.fullmatch(text):
        return f"{key}: a name of letters, digits and _ . ( ) + / -, at most 100 characters"
    return None


def _setting(key: str) -> str:
    from .local_providers import _setting as read

    value = read(key, "")
    return value.strip() if isinstance(value, str) else ""


def server() -> Server | None:
    """The owner's speech server as the settings stand now, or None when none is set or it cannot be used."""
    address = _setting("speech_server_url")
    if not address:
        return None
    try:
        endpoint, host, official = endpoint_of(address)
    except ValueError as exc:
        logger.warning("voice: the speech server is not used: %s", exc)
        return None
    from agents.core.llm.model_setup import is_loopback_url

    model, voice = _DEFAULTS[official]
    return Server(endpoint, host, _setting("speech_server_model") or model, _setting("speech_server_voice") or voice,
                  official, is_loopback_url(endpoint))


def voice_name(voice: Any, found: Server | None = None) -> str:
    """The voice ``openai:<voice>`` names, else the one in the settings; "" when there is none."""
    asked = voice.partition(":")[2].strip() if isinstance(voice, str) else ""
    name = asked or (found.voice if found is not None else "")
    return name if _NAME.fullmatch(name) else ""


def available() -> bool:
    """Whether a server is set and, for OpenAI's own, a key is too."""
    from agents.core.env_config import env_str

    found = server()
    return found is not None and (not found.official or bool(env_str(KEY_ENV)))


def speaks_for_the_owner(local_only: bool = False) -> bool:
    """Whether ``voice.tts_voice`` names this server and it may be called now. It speaks for no other voice."""
    from .voice_capability import backend_of

    if backend_of(_setting("tts_voice")) != "openai" or not available():
        return False
    found = server()
    return found is not None and (found.here or not local_only)


def label(found: Server | None) -> str:
    """The server in words that say where the text goes."""
    if found is None:
        return "your speech server"
    if found.official:
        return "OpenAI (cloud)"
    return "your speech server (this computer)" if found.here else f"your speech server at {found.host} (your network)"


async def post_audio(url: str, *, body: Mapping[str, Any], headers: Mapping[str, str] | None = None, name: str,
                     timeout: float = 30.0, sender: str = "") -> tuple[bytes, str] | None:
    """``(the sound, its file suffix)`` a speech service answers, or None with a line in the log. The answer is
    read in pieces and given up past :data:`MAX_AUDIO_BYTES`. *sender*: the voice in ``credential_catalog`` whose
    key the request carries."""
    import httpx

    async def note_key(response: httpx.Response) -> None:           # H290: what the answer says about that key
        from agents.core.credential_states import watch

        await watch(sender, response)

    data = bytearray()
    async with (asyncio.timeout(4 * timeout),          # also of an answer that drips
                httpx.AsyncClient(timeout=timeout, event_hooks={"response": [note_key]}, **client_options(base_url=url)) as client,
                client.stream("POST", url, json=dict(body), headers=dict(headers or {})) as answer):
        if answer.status_code != 200:
            logger.warning("%s answered with status code %s", name, answer.status_code)
            return None
        async for piece in answer.aiter_bytes():
            data += piece
            if len(data) > MAX_AUDIO_BYTES:
                logger.warning("%s answered with more than %s MiB; its sound is not used", name,
                               MAX_AUDIO_BYTES // (1024 * 1024))
                return None
    suffix = sniff_audio(bytes(data[:16]))
    if suffix is None:
        logger.warning("%s answered with something that is not a sound file", name)
        return None
    return bytes(data), suffix


async def synthesize(text: str, voice: str, key: str = "") -> tuple[bytes, str] | None:
    """*text* spoken by the owner's server with *voice*, or None."""
    found = server()
    name = voice_name(voice, found)
    if found is None or not name:
        logger.warning("voice: no speech server and voice are set (voice.speech_server_url, voice.speech_server_voice)")
        return None
    headers = {"Authorization": f"Bearer {key}"} if found.official else {}
    return await post_audio(found.endpoint, headers=headers, name=label(found), timeout=TIMEOUT_S, sender="voice.openai",
                            body={"model": found.model, "input": text, "voice": name, "response_format": "mp3"})


__all__ = ["KEY_ENV", "KEY_PROVIDER", "MAX_AUDIO_BYTES", "OPENAI_VOICES", "Server", "available", "endpoint_of", "label", "post_audio",
           "server", "setting_problem", "speaks_for_the_owner", "synthesize", "voice_name"]
