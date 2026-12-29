"""
tts.py — Text-to-speech via edge-tts (Microsoft Edge, online, high quality).
Falls back to Kokoro (English only, ``kokoro_local``), then Piper, when they are installed.

H525 — ``voice_capability.BACKENDS`` says which engine a voice belongs to and whether it is a
stock voice, and :meth:`TTSEngine.speak` runs only the engine that row names. A voice that is not
stock (a cloning engine, a Piper model nobody published, a command nobody classified) is spoken
only with the owner's recorded consent for that voice (``voice_consent``); otherwise a stock voice
speaks. A voice that would have stayed on this machine is then answered by a local stock voice
before Edge.

H613 — two local paths (``local_providers``): ``piper:<model>`` (and bare ``piper``)
voices run Piper, and ``command`` voices run the owner's approved TTS command provider.
Bare ``piper`` (a model picked by language) never picks a model that needs a consent it
does not have.

When ``voice.tts_voice`` is a Piper or command voice, it is the voice a request with only
a language gets too (the HUD, spoken replies, the voice channel); bare ``piper`` picks the
model for that language. A failed synthesis can use the built-in safe default for the
language. A changed approval for the selected named provider stops the send.

A Kokoro voice (``kokoro``, ``kokoro:<name>`` or a name such as ``bm_george``) is a local voice too:
it speaks before edge. Kokoro never gets Romanian text; a reply it refuses or fails goes to Piper.

``voice.local_only`` keeps speech on this machine: Piper, Kokoro, XTTS or a speech server on this
computer. Edge, ElevenLabs, Fish and the TTS command are never called then (the hub cannot check where
a command sends the text), and availability reports say so.

H524 — ``auto``, the voice of a new install, is the first voice this machine has for the language: Piper, then
Kokoro, then Edge. ``openai`` and ``openai:<voice>`` are the owner's speech server (``openai_speech``).
"""

import asyncio
import contextlib
import logging
import re
import sys
import tempfile
import uuid
from pathlib import Path
from typing import AsyncIterator, Callable, Collection, Iterator, Optional

from agents.core.voice import kokoro_local          # one name: it holds the loaded model
from agents.core.voice import openai_speech, voice_capability, voice_consent

from . import local_providers
from .sentence_stream import split_sentences
from .speech_text import for_speech, speech_lang

logger = logging.getLogger("jarvis.voice.tts")

try:
    import edge_tts
    HAS_EDGE = True
except ImportError:
    HAS_EDGE = False

#: Whether the ``kokoro-onnx`` package is installed. It can speak only with its model files as well:
#: that is :func:`kokoro_ready`. (The unrelated ``kokoro_tts`` module does not count.)
HAS_KOKORO = kokoro_local.installed()

TEMP_DIR = Path(tempfile.gettempdir()) / "cabinet_tts"


@contextlib.contextmanager
def _new_clip(engine: str, suffix: str) -> Iterator[Path]:
    """The path one synthesis writes its clip to. The name is never shared: whoever plays
    a clip deletes it, and two requests for the same sentence can run at once. A synthesis
    that fails or is cancelled part-way leaves no half-written clip."""
    path = TEMP_DIR / f"response_{engine}_{uuid.uuid4().hex}{suffix}"
    try:
        yield path
    except BaseException:
        discard_clip(path)
        raise


def discard_clip(path) -> None:
    """Delete a clip from :meth:`TTSEngine.speak`; one that is already gone is fine."""
    with contextlib.suppress(OSError):
        Path(path).unlink()


def _read_and_discard(path) -> bytes:
    try:
        return Path(path).read_bytes()
    finally:
        discard_clip(path)


async def take_clip(path) -> bytes:
    """The bytes of a clip from :meth:`TTSEngine.speak`, whose file is deleted with the read
    (off the event loop), also when the read fails or the caller goes away during it."""
    try:
        return await asyncio.to_thread(_read_and_discard, path)
    except asyncio.CancelledError:
        # The worker may never have started; if it did, it deletes the file itself.
        discard_clip(path)
        raise

PERSONA_VOICE_CONSENT_CATEGORY = "voice"
PERSONA_VOICE_CONSENT_KEY = "persona_voice_consent"
PERSONA_VOICE_CONSENT_MESSAGE = (
    "Cloned/persona voice playback requires recorded owner consent; using default voice."
)
PERSONA_VOICE_MARKERS = ("xtts", "elevenlabs", "fish")
CLONED_ENGINE_MARKERS = voice_capability.CLONING_ENGINES


def local_voice_kind(voice: object) -> str | None:
    """``"piper"`` for ``piper`` / ``piper:<model>``, ``"command"`` for ``command`` /
    ``command:…`` (the part after the colon is ignored), ``"kokoro"`` for a Kokoro voice, else None
    (H613)."""
    if not isinstance(voice, str):
        return None
    lowered = voice.strip().lower()
    for kind in ("piper", "command", "provider"):
        if lowered == kind or lowered.startswith(kind + ":"):
            return kind
    return "kokoro" if kokoro_local.names_a_voice(voice) else None


def is_auto(voice: object) -> bool:
    """Whether *voice* is ``auto``: the first voice this machine has for the language."""
    return isinstance(voice, str) and voice.strip().lower() == voice_capability.AUTO


def kokoro_ready() -> bool:
    """Whether Kokoro can speak now: the package and its model files are here."""
    return kokoro_local.ready(HAS_KOKORO)


def tts_available() -> bool:
    """Whether a server-side TTS path exists for the owner's settings (H613): edge, Kokoro,
    Piper with a model, a ready command provider, or a configured XTTS / ElevenLabs / Fish.
    With ``voice.local_only`` only Piper, Kokoro, XTTS or a speech server on this computer count."""
    from agents.core.env_config import env_str

    if local_providers.local_only():
        return bool(kokoro_ready() or env_str("XTTS_SERVER_URL") or local_providers.piper_status()["available"]
                    or openai_speech.speaks_for_the_owner(True))
    if HAS_EDGE or kokoro_ready() or openai_speech.speaks_for_the_owner():
        return True
    if any(env_str(name) for name in ("XTTS_SERVER_URL", "ELEVENLABS_API_KEY", "FISH_AUDIO_API_KEY")):
        return True
    try:
        named = any(row["ready"] for row in local_providers.named_command_status("tts"))
    except Exception:
        named = False
    return bool(local_providers.piper_status()["available"] or local_providers.command_ready("tts").ok or named)

# Fish Audio S-series models understand inline square-bracket emotion tags
# ([calm], [amused], …). Every other backend would read them aloud, so the
# known tags are stripped before synthesis everywhere except the Fish path.
EMOTION_TAGS = (
    "calm", "amused", "excited", "cheerful", "serious", "sad", "angry",
    "surprised", "delighted", "whisper", "confident", "warm",
)
_EMOTION_TAG_RE = re.compile(r"\[(?:" + "|".join(EMOTION_TAGS) + r")\]\s*", re.IGNORECASE)


def strip_emotion_tags(text: str) -> str:
    """Remove known ``[emotion]`` tags; unknown bracketed text is left alone."""
    if not isinstance(text, str) or "[" not in text:
        return text
    return _EMOTION_TAG_RE.sub("", text).strip()


def is_persona_or_cloned_voice(voice: str | None) -> bool:
    """Whether a voice names an engine that copies voices. A hint by name only: what decides is
    :func:`voice_capability.classify`."""
    if not isinstance(voice, str):
        return False
    normalized = voice.lower()
    return any(marker in normalized for marker in CLONED_ENGINE_MARKERS)


def voice_persona_consent_granted(consent_getter: Optional[Callable[[], bool]] = None) -> bool:
    """The owner's switch for every voice that is not stock; off when settings are unavailable. The switch
    alone lets no voice speak: each one also needs its own record (:mod:`voice_consent`)."""
    if consent_getter is not None:
        return bool(consent_getter())
    try:
        from agents.core.settings_db import get_value
        return bool(get_value(PERSONA_VOICE_CONSENT_CATEGORY, PERSONA_VOICE_CONSENT_KEY, False))
    except Exception:
        logger.warning("Could not read voice persona consent; defaulting to off", exc_info=True)
        return False


_PEER_TTS_MODULE = sys.modules.get(
    "core.voice.tts" if __name__ == "agents.core.voice.tts" else "agents.core.voice.tts"
)
_CONSENT_STATE: dict[str, Optional[dict[str, object]]] = (
    getattr(_PEER_TTS_MODULE, "_CONSENT_STATE", None) or {"last": None}
)


def _record_last_consent_status(status: Optional[dict[str, object]]) -> None:
    _CONSENT_STATE["last"] = dict(status) if isinstance(status, dict) else None


def last_persona_consent_status() -> Optional[dict[str, object]]:
    """Return a copy of the most recent persona/cloned-voice check on this process, if any."""
    last = _CONSENT_STATE.get("last")
    return dict(last) if isinstance(last, dict) else None


def voice_persona_consent_status(
    consent_getter: Optional[Callable[[], bool]] = None,
) -> dict[str, object]:
    granted = voice_persona_consent_granted(consent_getter)
    return {
        "required": True,
        "granted": granted,
        "allowed": granted,
        "setting": f"{PERSONA_VOICE_CONSENT_CATEGORY}.{PERSONA_VOICE_CONSENT_KEY}",
        "message": None if granted else PERSONA_VOICE_CONSENT_MESSAGE,
    }


def _credential_allowed(provider: str) -> bool:
    """H496: a cloud voice is spoken with the owner's key; a guest turn uses it only when the
    owner shared ``provider:<name>`` with guests (otherwise the next voice answers)."""
    try:
        from agents.core.security.credential_scope import KIND_PROVIDER, allowed

        if allowed(KIND_PROVIDER, provider):
            return True
    except Exception:
        logger.debug("credential scope unavailable; cloud voice not used", exc_info=True)
    logger.info("cloud voice %s skipped: not shared with this turn's identity", provider)
    return False


def _cloud_voice_key(provider: str, env_name: str) -> str:
    """The key a cloud voice is spoken with in this turn, or ``""``: the guest's own (H496), else
    the owner's when this turn may use it."""
    from agents.core.env_config import env_str
    from agents.core.security.credential_scope import KIND_PROVIDER, own_value

    try:
        own = own_value(KIND_PROVIDER, provider)
    except PermissionError:             # the hub cannot read what this guest holds: no cloud voice
        return ""
    if own is not None:
        return own
    if not _credential_allowed(provider):
        return ""
    held = env_str(env_name)
    if not held:
        logger.warning("%s not configured. Falling back to edge-tts.", env_name)
    return held


class TTSEngine:
    VOICE_MAP = {
        "ro": "ro-RO-EmilNeural",
        "en": "en-GB-RyanNeural",
        "en-us": "en-US-GuyNeural",
    }

    def __init__(
        self,
        default_voice: str = "en-GB-RyanNeural",
        default_lang: str = "en",
        consent_getter: Optional[Callable[[], bool]] = None,
    ):
        self.default_voice = default_voice
        self.default_lang = default_lang
        self._consent_getter = consent_getter
        self.last_consent_status: dict[str, object] = {
            "required": False,
            "granted": True,
            "allowed": True,
            "message": None,
        }
        #: Why the last reply was not spoken, when the reason is the text's language: a sentence, or None.
        self.last_refusal: Optional[str] = None
        TEMP_DIR.mkdir(parents=True, exist_ok=True)
        logger.info(f"TTS Engine ready (edge={HAS_EDGE}, kokoro={HAS_KOKORO})")

    def _safe_default_voice(self, lang: str = None) -> str:
        """The built-in voice a failure (or a blocked voice) falls back to: the configured
        default when it is an edge / Kokoro voice, else the edge voice for the language
        (the request's, else the default Piper model's, else the default language's).
        Never a persona/cloned voice and never a Piper or command voice (H613): those are
        what just failed, and edge / Kokoro cannot speak them."""
        candidate = self.VOICE_MAP.get(lang) or self.default_voice
        if voice_capability.backend_of(candidate) == "edge":
            return candidate
        fallback = (self.VOICE_MAP.get(lang) or self.VOICE_MAP.get(local_providers.model_lang(self.default_voice))
                    or self.VOICE_MAP.get(self.default_lang))
        return fallback or "en-GB-RyanNeural"

    def _voice_for(self, voice: str = None, lang: str = None) -> str:
        """The voice a request speaks with: the one it names, else the owner's Piper,
        command, speech server or ``auto`` voice (``voice.tts_voice``) whatever the language,
        else the edge voice for the language, else the default (H613, H524)."""
        if voice:
            return voice
        if (local_voice_kind(self.default_voice) or is_auto(self.default_voice)
                or voice_capability.backend_of(self.default_voice) == "openai"):
            return self.default_voice
        return self.VOICE_MAP.get(lang, self.default_voice)

    def _consent(self, found: "voice_capability.Capability") -> "voice_consent.Answer":
        """Whether *found* may be spoken now. *consent_getter*, when given, answers for every voice."""
        if self._consent_getter is None or not found.needs_consent:
            return voice_consent.check(found)
        if self._consent_getter():
            return voice_consent.Answer(True)
        return voice_consent.Answer(False, "not_recorded", PERSONA_VOICE_CONSENT_MESSAGE)

    def _may_speak(self, voice: str) -> bool:
        """The same question for a voice by name, asked again right before it is used. Blocking."""
        return self._consent(voice_capability.classify(voice)).allowed

    def _classified(self, voice: str) -> tuple["voice_capability.Capability", "voice_consent.Answer"]:
        found = voice_capability.classify(voice)
        return found, self._consent(found)

    async def _checked(self, voice: str, lang: str = None) -> tuple["voice_capability.Capability", "voice_consent.Answer"]:
        """What *voice* is and whether it may be spoken, written down for the owner to read."""
        found, answer = await asyncio.to_thread(self._classified, voice)
        self.last_consent_status = {
            "required": found.needs_consent,
            "granted": answer.allowed,
            "allowed": answer.allowed,
            "requested_voice": voice,
            "fallback_voice": self._safe_default_voice(lang) if found.needs_consent else None,
            "capability": found.capability,
            "reason": answer.reason or None,
            "message": answer.message,
        }
        if found.needs_consent:
            self.last_consent_status["setting"] = f"{PERSONA_VOICE_CONSENT_CATEGORY}.{PERSONA_VOICE_CONSENT_KEY}"
        _record_last_consent_status(self.last_consent_status)
        if not answer.allowed:
            logger.warning("Blocked cloned/persona voice %r (%s, %s); using %r", voice, found.capability,
                           answer.reason, self.last_consent_status["fallback_voice"])
        return found, answer

    def speech_for(self, text: str, voice: str = None, lang: str = None) -> str:
        """*text* as it should be heard with this voice and language (H526)."""
        v = self._voice_for(voice, lang)
        return for_speech(text, lang=speech_lang(lang, v, default=self.default_lang))

    async def speak(self, text: str, voice: str = None, lang: str = None, *,
                    away: Optional[Collection[str]] = None) -> Optional[str]:
        """Synthesize speech, return path to audio file, or None. The file is the caller's
        to delete (:func:`take_clip`, :func:`discard_clip`).

        *away* names the only engines that may get the text off this computer, for a caller whose
        owner said which (H524); None leaves it to the settings.

        Every caller's text is normalised first (H526, :func:`speech_text.for_speech`:
        no reasoning, code, markup, emoji or unread symbols); nothing left to say is no
        synthesis at all."""
        self.last_refusal = None
        v = self._voice_for(voice, lang)
        named = None
        if local_voice_kind(v) == "provider":
            from .provider_registry import speech_registry
            try:
                named = speech_registry("tts").get("tts", v[len("provider:"):])
            except Exception:
                return None
            if named is None:
                return None
        text = for_speech(text, lang=speech_lang(lang, v, default=self.default_lang))
        if not text:
            logger.info("TTS: nothing to say after normalising the reply")
            return None
        found, consent = await self._checked(v, lang)
        backend, unheard = found.backend, None
        # H613 — read now: the owner can flip it at any time.
        local_only = local_providers.local_only()

        def may(engine: str) -> bool:
            """Whether *engine* may have the text."""
            if voice_capability.on_this_machine(engine):
                return True
            if away is not None and engine not in away:
                return False
            return not local_only or engine == "xtts"

        # H524 — a voice of this machine is answered for by another one of it before edge.
        local_first = is_auto(v) or (backend == "openai" and voice_capability.on_this_machine("openai"))
        if is_auto(v):
            backend, v = "edge", self._safe_default_voice(lang)
        elif not consent.allowed:
            # "unusable" is no such voice at all, which is a failed voice as before.
            unheard = found.backend if consent.reason != "unusable" else None
            backend, v = "edge", self._safe_default_voice(lang)

        tried_piper = None
        tried_kokoro = False
        # H613 — Piper, Kokoro and command voices, before Fish.
        if backend in {"command", "provider"} and not may(backend):
            # The hub cannot check where a command sends the text: local_only never runs it.
            logger.info("voice: the TTS command is not used, because the text is to stay on this computer")
            backend, v = "edge", self._safe_default_voice(lang)
        if backend in {"piper", "command", "provider", "kokoro"}:
            spoken = strip_emotion_tags(text)
            if not spoken:
                return None
            if backend == "provider":
                try:
                    res = await named.synthesize(spoken, lang, temp_dir=TEMP_DIR, default_lang=self.default_lang,
                                                 still_allowed=lambda: self._may_speak(found.voice))
                except local_providers.SpeechApprovalChanged:
                    await self._checked(v, lang)        # when it was the consent that ended, say so
                    return None
            elif backend == "kokoro":
                tried_kokoro = True
                res = await self._try_kokoro(spoken, v, lang)
            else:
                res = await (self._speak_piper(spoken, v, lang) if backend == "piper" else self._speak_command(spoken, lang))
            if res:
                return res
            tried_piper = v if backend == "piper" else None
            backend, v = "edge", self._safe_default_voice(lang)

        # Fish Audio (cloned voice + inline [emotion] tags) runs first so the
        # tags survive; every backend below gets tag-stripped text.
        if backend == "fish":
            res = await self._speak_fish(text, v) if may("fish") else None
            if res:
                return res
            backend, v = "edge", self._safe_default_voice(lang)

        text = strip_emotion_tags(text)
        if not text:                    # the reply was only emotion tags: nothing to say
            return None

        # H5.1 Local XTTS / ElevenLabs voice cloning integrations
        if backend == "xtts":
            res = await self._speak_xtts(text, v) if may("xtts") else None
            if res:
                return res
            backend, v = "edge", self._safe_default_voice(lang)

        if backend == "elevenlabs":
            res = await self._speak_elevenlabs(text, v) if may("elevenlabs") else None
            if res:
                return res
            v = self._safe_default_voice(lang)

        if backend == "openai":
            res = await self._speak_openai(text, v) if may("openai") else None
            if res:
                return res
            v = self._safe_default_voice(lang)

        async def piper() -> Optional[str]:
            # The Piper model that already failed above is not run again (verify round, N3).
            again = tried_piper is None or not await asyncio.to_thread(self._same_piper_pick, tried_piper, lang)
            return await self._speak_piper(text, "piper", lang) if again else None

        async def kokoro() -> Optional[str]:
            return None if tried_kokoro else await self._try_kokoro(text, v, lang)

        async def edge() -> Optional[str]:
            return await self._speak_edge(text, v) if HAS_EDGE and may("edge") else None

        # Each engine that fails leaves the reply to the next one. local_only (H613): never a cloud voice.
        # An owner who chose Kokoro chose a voice on this machine: Piper answers for it before edge.
        # The same when a voice of this machine, or a command, was not spoken for want of consent (H525).
        order = ((piper, kokoro) if local_only else (piper, edge) if tried_kokoro
                 else (kokoro, piper, edge) if unheard == "kokoro"
                 else (piper, kokoro, edge) if local_first or unheard in {"piper", "command", "provider", "xtts"}
                 else (edge, kokoro, piper))
        for engine in order:
            res = await engine()
            if res:
                self.last_refusal = None
                return res
        logger.warning("No TTS engine spoke the reply%s. Install one: docs/VOICE.md",
                       " (voice.local_only: only Piper, Kokoro, XTTS or a speech server on this computer may)"
                       if local_only else "")
        return None

    async def speak_stream(
        self, text: str, voice: str = None, lang: str = None,
    ) -> AsyncIterator[tuple[int, str, Optional[str]]]:
        """Sentence-level streaming synthesis (H5.16).

        Splits `text` into sentences and synthesizes them one at a time, yielding
        ``(index, sentence, audio_path)`` as each chunk is ready — so a caller can
        start playback after the first sentence instead of waiting for the whole
        reply. `audio_path` is None for a sentence that failed to synthesize (the
        stream continues; the caller decides whether to skip or fall back).

        The segmentation is the pure `split_sentences`; only the per-chunk synthesis
        here touches a backend. Falls back to a single chunk if there's no boundary.
        """
        # Normalised whole first (H526), so a code block or a reasoning block that spans
        # sentences is dropped whole instead of being read a line at a time.
        sentences = split_sentences(self.speech_for(text, voice=voice, lang=lang))
        for idx, sentence in enumerate(sentences):
            try:
                path = await self.speak(sentence, voice=voice, lang=lang)
            except Exception as e:  # pragma: no cover - defensive; per-chunk isolation
                logger.warning(f"sentence {idx} TTS failed ({e}); continuing")
                path = None
            yield idx, sentence, path

    def _same_piper_pick(self, tried: str, lang: str = None) -> bool:
        """Whether bare ``piper`` would pick the model the voice *tried* named (verify round, N3)."""
        if ":" not in tried:
            return True
        pick_lang = lang or local_providers.model_lang(self.default_voice) or self.default_lang
        return local_providers.pick_piper_model(pick_lang, allow_persona=self._piper_allowed) == tried.split(":", 1)[1]

    def _piper_allowed(self, name: str) -> bool:
        """Whether the pick by language may choose this model, one Piper does not publish."""
        return self._may_speak(f"piper:{name}")

    async def _speak_piper(self, text: str, voice: str, lang: str = None) -> Optional[str]:
        """Piper (H613): ``piper:<model>``, or bare ``piper`` (a model picked by language:
        the request's, else the default Piper model's, else the default language). Bare
        ``piper`` never picks a model that needs a consent it does not have."""
        pick_lang = lang or local_providers.model_lang(self.default_voice) or self.default_lang
        return await local_providers.speak_piper(text, voice, pick_lang, temp_dir=TEMP_DIR,
                                                 allow_persona=self._piper_allowed)

    async def _speak_command(self, text: str, lang: str = None) -> Optional[str]:
        """The owner's approved TTS command provider (H613). The voice's ``command:…``
        suffix is never used: the argv is exactly the approved one."""
        return await local_providers.speak_command(text, lang, temp_dir=TEMP_DIR, default_lang=self.default_lang,
                                                   still_allowed=lambda: self._may_speak("command"))

    async def _hosted(self, engine: str, title: str, url: str, body: dict, headers: Optional[dict] = None,
                      sender: str = "") -> Optional[str]:
        """A clip of a speech service called over HTTP; None when it does not answer with one."""
        try:
            answer = await openai_speech.post_audio(url, body=body, headers=headers, name=title, sender=sender)
        except Exception as e:
            logger.warning("%s did not answer (%s); another voice speaks", title, type(e).__name__)
            return None
        return self._written(engine, answer)

    def _written(self, engine: str, answer: Optional[tuple[bytes, str]]) -> Optional[str]:
        if answer is None:
            return None
        data, suffix = answer
        with _new_clip(engine, suffix) as out_path:
            out_path.write_bytes(data)
        return str(out_path)

    async def _speak_openai(self, text: str, voice: str) -> Optional[str]:
        """The owner's speech server that speaks the OpenAI API (H524); only OpenAI's own gets a key."""
        found = openai_speech.server()
        key = ""
        if found is not None and found.official:
            key = _cloud_voice_key(openai_speech.KEY_PROVIDER, openai_speech.KEY_ENV)
            if not key:
                return None
        try:
            return self._written("openai", await openai_speech.synthesize(text, voice, key))
        except Exception as e:
            logger.warning("the speech server did not answer (%s); another voice speaks", type(e).__name__)
            return None

    async def _speak_xtts(self, text: str, voice: str) -> Optional[str]:
        return await self._hosted("xtts", "The XTTS server", voice_capability.xtts_url(), {
            "text": text,
            "speaker_wav": voice_capability.xtts_speaker(),       # the recording the consent names
            "language": "ro" if "ro" in voice.lower() else "en",
        })

    async def _speak_elevenlabs(self, text: str, voice: str) -> Optional[str]:
        api_key = _cloud_voice_key("elevenlabs", "ELEVENLABS_API_KEY")
        if not api_key:
            return None
        voice_id = voice_capability.elevenlabs_id(voice)
        return await self._hosted("eleven", "ElevenLabs", f"https://api.elevenlabs.io/v1/text-to-speech/{voice_id}", {
            "text": text,
            "model_id": "eleven_monolingual_v1",
            "voice_settings": {"stability": 0.75, "similarity_boost": 0.75},
        }, {"xi-api-key": api_key}, sender="voice.elevenlabs")

    async def _speak_fish(self, text: str, voice: str) -> Optional[str]:
        """Fish Audio TTS (https://fish.audio) — cloned voices + inline [emotion] tags.

        Voice forms: ``fish`` (reference voice from FISH_AUDIO_VOICE_ID) or
        ``fish:<reference_id>``. The model header is FISH_AUDIO_MODEL (default
        ``s1``); S-series models honor square-bracket emotion tags, so the text
        is passed through unstripped.
        """
        import os

        api_key = _cloud_voice_key("fish_audio", "FISH_AUDIO_API_KEY")
        if not api_key:
            return None

        reference_id = voice_capability.fish_reference(voice)
        payload: dict = {"text": text, "format": "mp3"}
        if reference_id:
            payload["reference_id"] = reference_id
        return await self._hosted(
            "fish", "Fish Audio", os.environ.get("FISH_AUDIO_URL", "https://api.fish.audio/v1/tts"), payload,
            {"Authorization": f"Bearer {api_key}", "model": os.environ.get("FISH_AUDIO_MODEL", "s1")},
            sender="voice.fish-audio")

    async def _speak_edge(self, text: str, voice: str) -> str:
        try:
            with _new_clip("edge", ".mp3") as out_path:
                communicate = edge_tts.Communicate(text, voice)
                await communicate.save(str(out_path))
            logger.info(f"TTS saved: {out_path}")
            return str(out_path)
        except Exception as e:
            logger.error(f"Edge TTS error: {e}")
            return None

    async def _try_kokoro(self, text: str, voice: str, lang: str = None) -> Optional[str]:
        """Kokoro, when it can speak and the text is English; else None, and the next engine answers."""
        if not await asyncio.to_thread(kokoro_ready):
            return None
        if not kokoro_local.speaks(text, lang, voice, default=self.default_lang):
            logger.info("Kokoro speaks English only: this reply is left to another engine")
            self.last_refusal = kokoro_local.ENGLISH_ONLY_TEXT
            return None
        return await self._speak_kokoro(text, voice)

    async def _speak_kokoro(self, text: str, voice: str) -> Optional[str]:
        try:
            clip = await kokoro_local.synthesize(text, voice)
            with _new_clip("kokoro", ".wav") as out_path:
                out_path.write_bytes(clip)
            return str(out_path)
        except Exception as e:
            # The name only: the package quotes the reply in its messages.
            logger.error("Kokoro TTS error: %s", type(e).__name__)
            return None
