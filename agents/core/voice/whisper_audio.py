"""Hand a recording to a faster-whisper model, whatever PyAV release came with it.

``pip install faster-whisper`` takes the newest PyAV. From release 19 PyAV refuses an argument that
faster-whisper 1.2.1 still passes (``metadata_errors``), so every recording failed to open. When that
is the failure, the recording is decoded here and the model gets the samples instead of the file.
"""

from __future__ import annotations

import contextlib
import io
import os
from typing import Any

#: What Whisper listens at.
SAMPLE_RATE = 16000


def as_source(audio: Any) -> Any:
    """Bytes become an in-memory stream; a path or file object passes through."""
    if isinstance(audio, (bytes, bytearray, memoryview)):
        return io.BytesIO(bytes(audio))
    return audio


def rewind(audio: Any) -> None:
    """Back to the start of a file object that an earlier attempt read (a path or bytes need nothing)."""
    if callable(getattr(audio, "seek", None)):
        with contextlib.suppress(OSError, ValueError):
            audio.seek(0)


def transcribe(model: Any, audio: Any, **options: Any) -> tuple[Any, Any]:
    """``model.transcribe(audio, **options)``, decoding the recording here when PyAV and
    faster-whisper do not agree."""
    try:
        return model.transcribe(as_source(audio), **options)
    except TypeError as exc:
        if "metadata_errors" not in str(exc):
            raise
    rewind(audio)
    return model.transcribe(decode(audio), **options)


def decode(audio: Any):
    """The recording's first audio track as mono 32-bit float samples at 16 kHz."""
    if isinstance(audio, (str, os.PathLike)):
        # A file object, never the name: FFmpeg reads a name such as "http:..." as an address.
        with open(audio, "rb") as handle:
            return _samples(handle)
    return _samples(as_source(audio))


def _samples(handle: Any):
    import av
    import numpy as np

    resampler = av.AudioResampler(format="flt", layout="mono", rate=SAMPLE_RATE)
    parts = []
    # No protocol is allowed: a playlist sent as a voice note must not open another file or an address.
    with av.open(handle, mode="r", options={"protocol_whitelist": "none"}) as container:
        frames = container.decode(audio=0)
        while True:
            try:
                frame = next(frames)
            except StopIteration:
                break
            except av.error.InvalidDataError:
                continue                        # a damaged piece of the recording: read on
            frame.pts = None
            parts += [out.to_ndarray().reshape(-1) for out in resampler.resample(frame)]
        parts += [out.to_ndarray().reshape(-1) for out in resampler.resample(None)]
    return np.concatenate(parts).astype(np.float32) if parts else np.zeros(0, dtype=np.float32)


__all__ = ["SAMPLE_RATE", "as_source", "decode", "rewind", "transcribe"]
