"""
stt.py — Speech-to-text via faster-whisper (GPU-accelerated on CUDA).
Falls back to a simple placeholder if not installed.

``pip install faster-whisper`` is enough to transcribe on the CPU. The graphics card is used only when
torch is installed and sees CUDA: torch brings the CUDA maths libraries, and without them CTranslate2
finds the card, loads the model and fails at the first word. A card that turns out to be unusable is
given up for the CPU once, with a line in the log.

Tuned for the live browser-HUD loop (short, clear utterances), where latency
matters more than squeezing out the last fraction of accuracy:
  * beam_size defaults to 1 (greedy) — beam search (the old default of 5) is the
    single costliest decode knob and buys little on short commands.
  * compute_type defaults to int8_float16 on CUDA (≈ same speed as float16 but
    frees VRAM for the LLM slots — order of ~0.5-0.8GB on the default `medium`
    model; the ~1.5GB figure in the faster-whisper README is for large-v3) and
    int8 on CPU.
Both are overridable per instance or via env (JARVIS_STT_BEAM_SIZE,
JARVIS_STT_COMPUTE_TYPE) so a transcription-quality job can opt back into
beam search without a code change.

H613 — the owner's approved STT command provider (``voice.stt_command``, see
``local_providers``) transcribes instead when ``voice.stt_engine`` is ``command``, or is
``auto`` and faster-whisper is absent or failed to load. ``whisper`` never uses it.
"""

import asyncio
import logging
import os
import re
import tempfile
import threading
from contextvars import ContextVar
from pathlib import Path
from typing import Optional

from agents.core.env_config import env_int
from agents.core.voice import local_providers, whisper_audio
from agents.core.voice.hallucination import is_hallucination

logger = logging.getLogger("jarvis.voice.stt")

#: Set when faster-whisper is there but does not import: a sentence a person can read.
IMPORT_ERROR: Optional[str] = None
try:
    from faster_whisper import WhisperModel
    HAS_WHISPER = True
except Exception as exc:  # noqa: BLE001 — a broken install (a library that does not load) is not a crash
    HAS_WHISPER = False
    if not (isinstance(exc, ModuleNotFoundError) and exc.name == "faster_whisper"):
        logger.warning("faster-whisper is installed but does not import: %s", exc)
        IMPORT_ERROR = f"faster-whisper is installed but does not import ({type(exc).__name__}). The hub log says why."
        local_providers.note_whisper_load(IMPORT_ERROR)

# Greedy decode by default for the live loop; override with JARVIS_STT_BEAM_SIZE.
DEFAULT_BEAM_SIZE = 1
#: Where an STT command's private run directories live (the TTS temp dir, H613).
TEMP_DIR = Path(tempfile.gettempdir()) / "cabinet_tts"
_UNPINNED_PROVIDER = object()
_COMMAND_PROVIDER = ContextVar("stt_command_provider", default=_UNPINNED_PROVIDER)
#: How CTranslate2 names a graphics card, or a CUDA library, that it cannot use.
_CUDA_FAULT = re.compile(r"cuda|cublas|cudnn|cudart", re.IGNORECASE)
#: Compute types CTranslate2 has only on the graphics card.
_GPU_ONLY_COMPUTE = frozenset({"float16", "int8_float16", "bfloat16", "int8_bfloat16"})
#: Two recordings that fail on the card together load one CPU model, not two.
_SWITCH_LOCK = threading.Lock()


def _resolve_beam_size(override: Optional[int]) -> int:
    if override is not None:
        return override
    return env_int("JARVIS_STT_BEAM_SIZE", DEFAULT_BEAM_SIZE, minimum=1)


def _resolve_compute_type(device: str, override: Optional[str]) -> str:
    """Pick a CTranslate2 compute type. int8_float16 is a CUDA-only combo, so
    fall back to plain int8 on CPU. Env/explicit override wins, except a type the CPU
    does not have: there it would only stop the model from loading."""
    env = override or os.environ.get("JARVIS_STT_COMPUTE_TYPE")
    if env and not (device == "cpu" and env in _GPU_ONLY_COMPUTE):
        return env
    return "int8_float16" if device == "cuda" else "int8"


def _auto_device() -> str:
    """``cuda`` when torch is there and sees a card, else ``cpu``. CTranslate2's own count is not
    asked: it counts a card whose CUDA libraries are missing."""
    try:
        import torch

        return "cuda" if torch.cuda.is_available() else "cpu"
    except Exception as exc:  # noqa: BLE001 — torch is optional, and a broken one is no torch
        if not isinstance(exc, ImportError):
            logger.info("torch does not load (%s): Whisper uses the CPU", type(exc).__name__)
        return "cpu"


class STTEngine:
    #: Why the model is not there, in a sentence a person can read, or None.
    load_error: Optional[str] = None

    def __init__(
        self,
        model_size: str = "medium",
        device: str = "auto",
        beam_size: Optional[int] = None,
        compute_type: Optional[str] = None,
    ):
        self.model_size = model_size
        self.device = device
        self.beam_size = _resolve_beam_size(beam_size)
        self._compute_type_override = compute_type
        self._model = None
        if HAS_WHISPER:
            self._init_model()
        else:
            self.load_error = IMPORT_ERROR

    def _init_model(self):
        if self.device == "auto":
            self.device = _auto_device()
        try:
            self._open_model()
        except Exception as e:
            if self.device == "cuda" and _CUDA_FAULT.search(str(e)):
                self._leave_the_card(e)
            else:
                self._load_failed(e)

    def _open_model(self) -> None:
        compute = _resolve_compute_type(self.device, self._compute_type_override)
        self.compute_type = compute
        self._model = WhisperModel(self.model_size, device=self.device, compute_type=compute)
        self.load_error = None
        local_providers.note_whisper_load(None)
        logger.info(
            f"Whisper loaded: {self.model_size} on {self.device} "
            f"(compute={compute}, beam_size={self.beam_size})"
        )

    def _leave_the_card(self, why: Exception) -> None:
        """Load the model on the CPU instead. It happens once: the engine stays on the CPU."""
        logger.warning("Whisper cannot use the graphics card (%s); it uses the CPU until the hub restarts", why)
        self.device = "cpu"
        try:
            self._open_model()
        except Exception as e:
            self._load_failed(e)

    def _load_failed(self, why: Exception) -> None:
        # The message can carry paths of this machine, and the capabilities report is open: it stays in the log.
        logger.warning(f"Whisper init failed: {why}")
        self._model = None
        self.load_error = (f"faster-whisper is installed but its model did not load ({type(why).__name__}). "
                           "The hub log says why; restart the hub to try again.")
        local_providers.note_whisper_load(self.load_error)

    def _heard(self, model, audio, language: str) -> tuple[str, object]:
        segments, info = whisper_audio.transcribe(
            model, audio, language=language, beam_size=self.beam_size, vad_filter=True)
        return " ".join(seg.text for seg in segments).strip(), info      # the work happens in this loop

    def _listen(self, audio, language: str) -> tuple[str, object]:
        """The words and Whisper's info. A card that fails for want of a CUDA library is given up
        here, at the first recording: that is when CTranslate2 opens the library."""
        model, device = self._model, getattr(self, "device", "cpu")
        try:
            return self._heard(model, audio, language)
        except Exception as e:
            fault = str(e)
            if (device != "cuda" or not _CUDA_FAULT.search(fault)
                    or "out of memory" in fault.lower()):       # a full card is a passing state
                raise
            with _SWITCH_LOCK:
                if self._model is model:
                    self._leave_the_card(e)
        if self._model is None:
            raise RuntimeError(self.load_error)
        whisper_audio.rewind(audio)
        return self._heard(self._model, audio, language)

    def transcribe(self, audio, language: str = "ro") -> str:
        """Transcribe *audio* — a path, raw bytes, or any binary file object.

        Bytes are accepted so a caller holding a recording in memory (an inbound
        voice note off a chat channel) never has to write someone's speech to
        disk to have it read. faster-whisper decodes a file object the same way
        it decodes a path.

        A transcript that is only Whisper talking to itself comes back as
        ``[silence]`` — see :mod:`agents.core.voice.hallucination`. That is the
        sentinel this method already returned for genuinely empty audio, and
        every caller treats the exact sentinels (``local_providers.is_stt_sentinel``:
        ``[silence]``, ``[STT error…]``, ``[STT unavailable…]``) as "nothing was said"
        (`routers/voice.py` skips dictation cleanup on them, `frontend/src/voice.ts`
        drops them); other bracketed text is speech (H613 review).
        """
        provider_id = _COMMAND_PROVIDER.get()
        if provider_id is _UNPINNED_PROVIDER:
            provider_id = local_providers.selected_stt_provider()
        choice = self._choice()
        if choice == "command":
            try:
                asyncio.get_running_loop()
            except RuntimeError:
                return asyncio.run(self._transcribe_selected(audio, language, provider_id))
            return "[STT error: command STT needs an async caller]"
        if choice is None or not self._model:
            return "[STT unavailable]"

        try:
            text, info = self._listen(audio, language)
            if not text:
                return "[silence]"
            # The duration comes from the decoded audio, not from whoever sent
            # it: it is what actually reached the decoder, so a short-recording
            # rule cannot be steered by a number in an envelope.
            seconds = getattr(info, "duration", None)
            if is_hallucination(text, audio_seconds=seconds):
                logger.info("STT: discarded a silence hallucination (%.2fs)",
                            float(seconds) if isinstance(seconds, (int, float)) else -1.0)
                return "[silence]"
            return text
        except Exception as e:
            logger.error(f"Transcription error: {e}")
            return f"[STT error: {e}]"

    def _choice(self) -> Optional[str]:
        """Which engine transcribes now (H613): ``"whisper"``, ``"command"`` or None.
        ``voice.stt_engine`` ``whisper`` is only Whisper; ``command`` is only the approved
        command (None when it is not ready — never Whisper instead); ``auto`` is Whisper
        when its model loaded, else the command when it is ready. The spawn checks the
        command again, digests included; this is the cheap check."""
        mode = local_providers.stt_mode()
        if mode == "whisper" or (mode == "auto" and self._model is not None):
            return "whisper"
        provider_id = local_providers.selected_stt_provider()
        kwargs = {} if provider_id is None else {"provider_id": provider_id}
        if local_providers.command_ready("stt", verify_content=False, **kwargs).ok:
            return "command"
        return None if mode == "command" else "whisper"

    def _use_command(self) -> bool:
        """Whether the approved STT command transcribes (H613); see :meth:`_choice`."""
        return self._choice() == "command"

    async def _transcribe_command(self, audio, language) -> str:
        from agents.core.settings_db import get_value

        default = get_value("voice", "stt_language", "en")
        return await local_providers.transcribe_command(audio, language, temp_dir=TEMP_DIR,
                                                        default_lang=default if isinstance(default, str) else "en")

    async def transcribe_async(self, audio, language: str = "ro") -> str:
        provider_id = local_providers.selected_stt_provider()
        choice = await asyncio.to_thread(self._choice)
        if choice == "command":
            return await self._transcribe_selected(audio, language, provider_id)
        if choice is None:
            return "[STT unavailable]"
        loop = asyncio.get_running_loop()
        def transcribe_pinned():
            token = _COMMAND_PROVIDER.set(provider_id)
            try:
                return self.transcribe(audio, language)
            finally:
                _COMMAND_PROVIDER.reset(token)
        return await loop.run_in_executor(None, transcribe_pinned)

    async def _transcribe_selected(self, audio, language, provider_id):
        if provider_id is None:
            return await self._transcribe_command(audio, language)
        from .provider_registry import speech_registry
        try:
            registry = await asyncio.to_thread(speech_registry, "stt")
            provider = registry.get("stt", provider_id)
        except Exception:
            return "[STT unavailable]"
        if provider is None:
            return "[STT unavailable]"
        from agents.core.settings_db import get_value
        default = get_value("voice", "stt_language", "en")
        return await provider.transcribe(audio, language, temp_dir=TEMP_DIR,
                                         default_lang=default if isinstance(default, str) else "en")
