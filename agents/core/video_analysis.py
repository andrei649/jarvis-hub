"""Owner-approved video understanding from scoped files or public HTTP(S) URLs.

This is a ToolRPC consumer, not the inbound-media or video-generation pipeline.
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import os
import re
import shutil
import stat
import subprocess  # nosec B404 - fixed ffmpeg/ffprobe argv only, shell=False
import tempfile
import time
from pathlib import Path
from urllib.parse import parse_qsl, urljoin, urlsplit

import httpx

from .env_config import env_flag
from .file_tools import FileScope, FileScopeError
from .http_client import PluginHTTPClient, PluginTimeouts
from .llm import cloud_ledger
from .llm.data_handling import authorize_role_target
from .llm.egress import llm_async_client
from .llm.native_response import compatible_empty_success, compatible_vision_answer
from .llm.tool_dialects import compatible_usage, gemini_usage
from .llm.video_failures import provider_failure_category, transport_failure_category
from .llm.video_native import (
    VIDEO_MIME,
    VideoNativeEmpty,
    VideoNativeRefused,
    gemini_video_answer,
    gemini_video_body,
    gemini_video_mime,
)
from .llm.video_policy import (
    VideoPolicyRefused,
    authorization_check,
    chain_class_binding,
    describe_video_route_set,
    native_video_request_scope,
)
from .llm.video_retry import (
    native_retryable_status,
    resolve_video_empty_retry_count,
    resolve_video_retry_count,
)
from .local_media import LOCAL_INPUT
from .tool_rpc import ToolRPCValidationError

# A 37.5 MiB binary becomes at most 50 MiB in the native base64 payload.
MAX_VIDEO_BYTES = 37_500_000
MAX_PROXY_SOURCE_BYTES = 2 * 1024 * 1024 * 1024
GEMINI_SAFE_VIDEO_BYTES = 13_500_000
PROXY_TARGET_BYTES = 12_000_000
MAX_OLLAMA_FRAMES = 6
MAX_LOCAL_AUDIO_SECONDS = 600
MAX_LOCAL_AUDIO_WAV_BYTES = 20_000_000
MAX_LOCAL_TRANSCRIPT_CHARS = 4_000
OFFER_SECONDS = 5.0
MAX_URL_CHARS = 2048
MAX_QUESTION_CHARS = 4000
MAX_ANSWER_CHARS = 16_000
MAX_MODEL_RESPONSE_BYTES = 512_000
VIDEO_EXECUTION_TIMEOUT = 180
VIDEO_MODEL_ATTEMPT_TIMEOUT = 65
VIDEO_NATIVE_CLIENT_TIMEOUT = 60
INPUT_SCHEMA = {
    "type": "object",
    "properties": {
        "video_url": {"type": "string", "description": "Public HTTP(S) URL or file path inside the configured workspace roots."},
        "question": {"type": "string", "description": "Question about the video."},
        "allow_remote": {"type": "boolean", "description": "Approve sending the video to the configured remote video model."},
        "confirm_expensive": {"type": "boolean", "description": "Confirm a known expensive video model for this call."},
    },
    "required": ["video_url", "question"],
    "additionalProperties": False,
}


class _EligibleModelFailure(Exception):
    """A fixed category established by one native model request."""

    def __init__(self, category: str):
        self.category = category
        super().__init__(category)


class _TransientModelFailure(_EligibleModelFailure):
    """An owned primary retry candidate; fallback remains a separate decision."""


class _EmptyModelResponse(Exception):
    """A successful native response had no usable visible answer."""


def _short_notice_value(value: str, limit: int) -> str:
    value = re.sub(r"[\x00-\x1f\x7f]", "?", value)
    if len(value) <= limit:
        return value
    digest = hashlib.sha256(value.encode()).hexdigest()[:6]
    return value[:limit - 7] + "~" + digest


def is_video_task(task) -> bool:
    payload = getattr(task, "payload", None)
    return (getattr(task, "kind", None) == "tool.rpc" and isinstance(payload, dict)
            and payload.get("tool") == payload.get("target") == "video_analyze"
            and isinstance(payload.get("args"), dict)
            and isinstance(payload.get("class"), str)
            and payload["class"].startswith("video."))


def _source(source: str, scope: FileScope):
    if not isinstance(source, str) or not source or len(source) > MAX_URL_CHARS or source != source.strip():
        raise ToolRPCValidationError("bad_video_source")
    native_drive = os.name == "nt" and re.match(r"^[A-Za-z]:[\\/]", source) is not None
    parts = urlsplit(source)
    if parts.scheme in {"http", "https"}:
        if (not parts.hostname or parts.username or parts.password or parts.fragment
                or any(key.lower() in {"token", "key", "api_key", "access_token", "authorization", "password", "secret"}
                       for key, _ in parse_qsl(parts.query, keep_blank_values=True))):
            raise ToolRPCValidationError("bad_video_url")
        from .security.ssrf import is_private_ip
        if parts.hostname.lower().rstrip(".") in {"localhost", "localhost.localdomain"} or is_private_ip(parts.hostname):
            raise ToolRPCValidationError("private_video_url")
        suffix = Path(parts.path).suffix.lower()
        if suffix not in VIDEO_MIME:
            raise ToolRPCValidationError("unsupported_video_format")
        return "url", source, VIDEO_MIME[suffix]
    if parts.scheme and not native_drive:
        raise ToolRPCValidationError("bad_video_url")
    try:
        path = scope.resolve(source)
    except FileScopeError as exc:
        raise ToolRPCValidationError(str(exc)) from exc
    suffix = path.suffix.lower()
    if suffix not in VIDEO_MIME:
        raise ToolRPCValidationError("unsupported_video_format")
    return "file", path, VIDEO_MIME[suffix]


def _open_scoped_posix(root: Path, relative: Path) -> int:
    """Walk the owner root through O_NOFOLLOW descriptors down to the file."""
    fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        for part in relative.parts[:-1]:
            child = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
            os.close(fd)
            fd = child
        return os.open(relative.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
    finally:
        os.close(fd)


def _open_scoped_windows(path: Path) -> int:
    """Open the file itself, never a link to it, and require it to be where the scope resolved it.

    The handle is opened without following a final reparse point. Its final path name describes
    the object actually opened, so a link swapped into any component after resolution shows up
    as a different name and is refused.
    """
    import msvcrt

    from .code_context import ProjectSnapshotError, _windows_project_handle

    try:
        handle, final, close = _windows_project_handle(path)
    except ProjectSnapshotError as exc:
        raise VideoPolicyRefused("video source must be a regular file") from exc
    try:
        if final != os.path.normcase(os.path.normpath(str(path))):
            raise VideoPolicyRefused("video source left the workspace")
        return msvcrt.open_osfhandle(handle, os.O_RDONLY)
    except BaseException:
        close(handle)
        raise


def _auto_proxy_enabled() -> bool:
    return env_flag("JARVIS_VIDEO_AUTO_PROXY", False) and shutil.which("ffmpeg") is not None


def _scrubbed_media_env() -> dict[str, str]:
    keep = {"SYSTEMROOT", "WINDIR", "TEMP", "TMP", "PATH", "HOME", "USERPROFILE", "LOCALAPPDATA"}
    return {k: v for k, v in os.environ.items() if k.upper() in keep}


def _open_scoped_descriptor(path: Path, scope: FileScope) -> int:
    if os.name not in {"posix", "nt"}:
        raise VideoPolicyRefused("scoped video reads are unavailable on this platform")
    root = scope.root_for(path)
    if root is None:
        raise VideoPolicyRefused("video source left the workspace")
    relative = path.relative_to(root)
    if not relative.parts:
        raise VideoPolicyRefused("video source must be a regular file")
    return _open_scoped_windows(path) if os.name == "nt" else _open_scoped_posix(root, relative)


def _read_scoped(path: Path, scope: FileScope) -> bytes:
    """Open the source without following a link on the way, then bound the read."""
    child = _open_scoped_descriptor(path, scope)
    with os.fdopen(child, "rb") as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_size > MAX_VIDEO_BYTES:
            raise VideoPolicyRefused("video source must be a bounded regular file")
        data = stream.read(MAX_VIDEO_BYTES + 1)
    if not data or len(data) > MAX_VIDEO_BYTES:
        raise VideoPolicyRefused("video source is empty or too large")
    return data


def _scoped_sha256(path: Path, scope: FileScope, *, stat_cache: dict | None = None) -> str:
    """Digest a scoped regular file, allowing up to 2 GiB when local ffmpeg auto-proxy is enabled."""
    if not _auto_proxy_enabled():
        return hashlib.sha256(_read_scoped(path, scope)).hexdigest()
    child = _open_scoped_descriptor(path, scope)
    with os.fdopen(child, "rb") as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_size <= 0 or info.st_size > MAX_PROXY_SOURCE_BYTES:
            raise VideoPolicyRefused("video source must be a bounded regular file")
        if info.st_size <= MAX_VIDEO_BYTES:
            data = stream.read(MAX_VIDEO_BYTES + 1)
            if not data or len(data) > MAX_VIDEO_BYTES:
                raise VideoPolicyRefused("video source is empty or too large")
            return hashlib.sha256(data).hexdigest()
        sig = (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns)
        if stat_cache is not None and stat_cache.get("sig") == sig:
            return stat_cache["sha256"]
        hasher = hashlib.sha256()
        total = 0
        while True:
            chunk = stream.read(1024 * 1024)
            if not chunk:
                break
            total += len(chunk)
            if total > MAX_PROXY_SOURCE_BYTES:
                raise VideoPolicyRefused("video source is empty or too large")
            hasher.update(chunk)
        if total <= 0:
            raise VideoPolicyRefused("video source is empty or too large")
        digest = hasher.hexdigest()
        if stat_cache is not None:
            stat_cache["sig"] = sig
            stat_cache["sha256"] = digest
        return digest


def _prepare_scoped_video(path: Path, scope: FileScope, mime: str, *, inline_cap: int) -> tuple[bytes, str, str, dict]:
    """Read raw video bytes when within inline_cap, else transcode a bounded MP4 proxy via ffmpeg."""
    if not _auto_proxy_enabled():
        raw = _read_scoped(path, scope)
        return raw, hashlib.sha256(raw).hexdigest(), mime, {}
    ffmpeg = shutil.which("ffmpeg")
    if ffmpeg is None:
        raw = _read_scoped(path, scope)
        return raw, hashlib.sha256(raw).hexdigest(), mime, {}
    child = _open_scoped_descriptor(path, scope)
    with os.fdopen(child, "rb") as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_size <= 0 or info.st_size > MAX_PROXY_SOURCE_BYTES:
            raise VideoPolicyRefused("video source must be a bounded regular file")
        if info.st_size <= inline_cap:
            raw = stream.read(inline_cap + 1)
            if not raw or len(raw) > inline_cap:
                raise VideoPolicyRefused("video source is empty or too large")
            return raw, hashlib.sha256(raw).hexdigest(), mime, {}
        sig = (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns)
        with tempfile.TemporaryDirectory(prefix="nerva-video-proxy-") as tmp_dir:
            tmp_root = Path(tmp_dir)
            src_copy = tmp_root / ("source" + (path.suffix.lower() or ".mp4"))
            proxy_out = tmp_root / "proxy.mp4"
            hasher = hashlib.sha256()
            total = 0
            with src_copy.open("wb") as out_fh:
                while True:
                    chunk = stream.read(1024 * 1024)
                    if not chunk:
                        break
                    total += len(chunk)
                    if total > MAX_PROXY_SOURCE_BYTES:
                        raise VideoPolicyRefused("video source is empty or too large")
                    hasher.update(chunk)
                    out_fh.write(chunk)
            if total <= 0:
                raise VideoPolicyRefused("video source is empty or too large")
            digest = hasher.hexdigest()
            target = min(PROXY_TARGET_BYTES, inline_cap)
            env = _scrubbed_media_env()
            for vf, crf, audio_args in (
                ("scale='min(720,iw)':-2,fps=2", "32", ["-c:a", "aac", "-ac", "1", "-b:a", "32k"]),
                ("scale='min(480,iw)':-2,fps=1", "36", ["-an"]),
            ):
                cmd = [
                    ffmpeg, "-y", "-nostdin", "-loglevel", "error", *LOCAL_INPUT, "-i", str(src_copy),
                    "-vf", vf, "-c:v", "libx264", "-preset", "veryfast", "-crf", crf,
                    "-pix_fmt", "yuv420p", *audio_args, "-fs", str(target - 65_536),
                    "-movflags", "+faststart", str(proxy_out),
                ]
                run = subprocess.run(cmd, stdin=subprocess.DEVNULL, capture_output=True,  # nosec B603
                                     shell=False, timeout=120, check=False, env=env)
                if run.returncode == 0 and proxy_out.is_file():
                    proxy_bytes = proxy_out.read_bytes()
                    if 0 < len(proxy_bytes) <= inline_cap:
                        return proxy_bytes, digest, "video/mp4", {"sig": sig, "sha256": digest}
            raise VideoPolicyRefused("video auto-proxy transcode failed")


_LOCAL_WHISPER_CACHE: dict[str, object] = {}


def _format_mmss(seconds: float) -> str:
    whole = max(0, int(seconds))
    mins, secs = divmod(whole, 60)
    return f"{mins:02d}:{secs:02d}"


def _clean_transcript_text(text: str) -> str:
    cleaned = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]", " ", text or "")
    cleaned = "\n".join(line.strip() for line in cleaned.splitlines() if line.strip())
    return cleaned[:MAX_LOCAL_TRANSCRIPT_CHARS].strip()


def _transcribe_whisper_segments(model, wav_path: Path, *, beam_size: int = 1) -> str:
    from .voice import whisper_audio
    from .voice.hallucination import is_hallucination

    segments_iter, info = whisper_audio.transcribe(
        model,
        str(wav_path),
        beam_size=max(1, int(beam_size)),
        vad_filter=True,
    )
    seg_list = [(float(getattr(seg, "start", 0.0)), float(getattr(seg, "end", 0.0)), (seg.text or "").strip())
                for seg in segments_iter if (seg.text or "").strip()]
    if not seg_list:
        return ""
    joined = " ".join(text for _, _, text in seg_list).strip()
    duration = getattr(info, "duration", None)
    if not joined or is_hallucination(joined, audio_seconds=duration):
        return ""
    lines = [f"[{_format_mmss(start)}-{_format_mmss(end)}] {text}" for start, end, text in seg_list]
    return _clean_transcript_text("\n".join(lines))


def make_stt_audio_transcriber(stt):
    """Build a bounded local-only audio transcriber from an STTEngine (or return None)."""
    if stt is None:
        return None

    def _transcribe(wav_path: Path) -> str:
        model = getattr(stt, "_model", None)
        if model is not None:
            try:
                return _transcribe_whisper_segments(
                    model, wav_path, beam_size=getattr(stt, "beam_size", 1) or 1,
                )
            except Exception:
                return ""
        transcribe_fn = getattr(stt, "transcribe", None)
        if callable(transcribe_fn):
            try:
                from .voice import local_providers

                raw = transcribe_fn(str(wav_path))
                if not isinstance(raw, str) or local_providers.is_stt_sentinel(raw):
                    return ""
                return _clean_transcript_text(raw)
            except Exception:
                return ""
        return ""

    return _transcribe


def _default_local_whisper_transcriber(wav_path: Path) -> str:
    """Offline-only faster-whisper fallback (never downloads over the network)."""
    if env_flag("JARVIS_TESTING", False):
        return ""
    model = _LOCAL_WHISPER_CACHE.get("model")
    if model is False:
        return ""
    if model is None:
        try:
            from faster_whisper import WhisperModel

            device = "cpu"
            compute_type = "int8"
            try:
                import torch

                if torch.cuda.is_available():
                    device = "cuda"
                    compute_type = "int8_float16"
            except Exception:
                device = "cpu"
            model = WhisperModel("medium", device=device, compute_type=compute_type, local_files_only=True)
            _LOCAL_WHISPER_CACHE["model"] = model
        except Exception:
            _LOCAL_WHISPER_CACHE["model"] = False
            return ""
    try:
        return _transcribe_whisper_segments(model, wav_path, beam_size=1)
    except Exception:
        return ""


def _extract_local_audio_wav(ffmpeg: str, clip_path: Path, wav_path: Path, env: dict[str, str]) -> bool:
    """Extract bounded 16 kHz mono PCM WAV from a video clip; False when silent/absent."""
    run = subprocess.run(  # nosec B603
        [ffmpeg, "-y", "-nostdin", "-loglevel", "error", *LOCAL_INPUT, "-i", str(clip_path),
         "-vn", "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le",
         "-t", str(MAX_LOCAL_AUDIO_SECONDS), str(wav_path)],
        stdin=subprocess.DEVNULL, capture_output=True, shell=False, timeout=45, check=False, env=env,
    )
    if run.returncode != 0 or not wav_path.is_file():
        return False
    size = wav_path.stat().st_size
    # Minimal WAV header is 44 bytes; reject empty or oversized outputs.
    return 44 < size <= MAX_LOCAL_AUDIO_WAV_BYTES


def _ollama_frame_messages(prompt: str, data_url: str, *, audio_transcriber=None) -> list[dict] | None:
    """Sample bounded JPEG frames and fuse optional local audio transcript for local Ollama (:11434)."""
    ffmpeg = shutil.which("ffmpeg")
    if ffmpeg is None:
        return None
    _, marker, encoded = data_url.partition(";base64,")
    if not marker or not encoded:
        return None
    raw = base64.b64decode(encoded)
    env = _scrubbed_media_env()
    with tempfile.TemporaryDirectory(prefix="nerva-video-frames-") as tmp_dir:
        tmp_root = Path(tmp_dir)
        clip = tmp_root / "clip.mp4"
        clip.write_bytes(raw)
        fps_expr = "fps=1"
        ffprobe = shutil.which("ffprobe")
        if ffprobe is not None:
            probe = subprocess.run(  # nosec B603
                [ffprobe, "-v", "error", *LOCAL_INPUT, "-show_entries", "format=duration",
                 "-of", "default=noprint_wrappers=1:nokey=1", str(clip)],
                stdin=subprocess.DEVNULL, capture_output=True, text=True,
                shell=False, timeout=15, check=False, env=env,
            )
            try:
                dur = float((probe.stdout or "").strip())
                if dur > 0:
                    rate = min(2.0, max(0.05, MAX_OLLAMA_FRAMES / max(dur, 1.0)))
                    fps_expr = f"fps={rate:.4f}"
            except ValueError:
                pass
        pattern = str(tmp_root / "frame_%02d.jpg")
        run = subprocess.run(  # nosec B603
            [ffmpeg, "-y", "-nostdin", "-loglevel", "error", *LOCAL_INPUT, "-i", str(clip),
             "-vf", f"{fps_expr},scale='min(720,iw)':-2", "-frames:v", str(MAX_OLLAMA_FRAMES),
             "-q:v", "5", pattern],
            stdin=subprocess.DEVNULL, capture_output=True, shell=False, timeout=60, check=False, env=env,
        )
        frames = sorted(tmp_root.glob("frame_*.jpg"))
        if run.returncode != 0 or not frames:
            return None
        transcript = ""
        wav_path = tmp_root / "audio_16k.wav"
        transcriber = audio_transcriber or _default_local_whisper_transcriber
        if callable(transcriber) and _extract_local_audio_wav(ffmpeg, clip, wav_path, env):
            try:
                transcript = _clean_transcript_text(transcriber(wav_path) or "")
            except Exception:
                transcript = ""
        parts: list[dict] = [{"type": "text", "text": prompt}]
        if transcript:
            parts.append({"type": "text", "text": f"[Audio transcript (local STT)]\n{transcript}"})
        for idx, frame_path in enumerate(frames[:MAX_OLLAMA_FRAMES], 1):
            b64 = base64.b64encode(frame_path.read_bytes()).decode("ascii")
            parts.append({"type": "text", "text": f"[Video frame {idx}/{len(frames)}]"})
            parts.append({"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{b64}"}})
        return parts


class VideoHTTPClient(PluginHTTPClient):
    """Plugin egress/DNS guard plus current approval at the physical GET hook."""

    def __init__(self, *args, check, **kwargs):
        super().__init__(*args, **kwargs)
        self._video_check = check
        self._checked_clients = set()

    def _pinned_client(self, target):
        client = super()._pinned_client(target)
        if client not in self._checked_clients:
            async def request_check(request):
                self._video_check()
                if request.headers.get("Authorization") or request.headers.get("Cookie"):
                    raise VideoPolicyRefused("video source request gained credentials")

            client.event_hooks["request"].append(request_check)
            self._checked_clients.add(client)
        return client


async def _read_url(source: str, check, *, client_factory=VideoHTTPClient) -> bytes:
    current = source
    client = client_factory("video_analysis", check=check,
                            timeouts=PluginTimeouts(connect=5, read=10, total=30))
    try:
        async with asyncio.timeout(35):
            for _ in range(5):
                check()
                # One hop per call: validate the next URL and current authority before
                # every new DNS resolution and physical GET, including redirects.
                async with client.stream("GET", current, follow_redirects=False,
                                         headers={"Accept": "video/*"}) as response:
                    check()
                    if response.status_code in {301, 302, 303, 307, 308}:
                        location = response.headers.get("location")
                        if not location:
                            raise VideoPolicyRefused("video redirect has no location")
                        current = urljoin(current, location)
                        _source(current, FileScope.from_env())
                        continue
                    response.raise_for_status()
                    size = response.headers.get("content-length", "")
                    if size.isdecimal() and int(size) > MAX_VIDEO_BYTES:
                        raise VideoPolicyRefused("video source too large")
                    data = bytearray()
                    async for chunk in response.aiter_bytes():
                        check()
                        data.extend(chunk)
                        if len(data) > MAX_VIDEO_BYTES:
                            raise VideoPolicyRefused("video source too large")
                    check()
                    if not data:
                        raise VideoPolicyRefused("video source is empty")
                    return bytes(data)
        raise VideoPolicyRefused("video redirect limit exceeded")
    finally:
        await client.close()


class VideoAnalysisTool:
    """Registered gated ToolRPC handler with its own persisted-task proof."""

    def __init__(self, *, approved_task, execution_check, kernel_check, enqueue, queue, router=None,
                 stt=None, audio_transcriber=None,
                 source_client_factory=VideoHTTPClient, model_client_factory=llm_async_client):
        self.approved_task = approved_task
        self.execution_check = execution_check
        self.kernel_check = kernel_check
        self.enqueue = enqueue
        self.queue = queue
        self.router = router
        self.audio_transcriber = audio_transcriber or make_stt_audio_transcriber(stt)
        self.source_client_factory = source_client_factory
        self.model_client_factory = model_client_factory
        self._offered = None                 # H296: when the schema below was read, and it

    def preflight(self, args):
        if (set(args) - {"video_url", "question", "allow_remote", "confirm_expensive"}
                or not isinstance(args.get("question"), str)
                or not 0 < len(args["question"].strip()) <= MAX_QUESTION_CHARS
                or type(args.get("allow_remote", False)) is not bool
                or type(args.get("confirm_expensive", False)) is not bool):
            raise ToolRPCValidationError("bad_video_args")
        scope = FileScope.from_env()
        _source(args.get("video_url"), scope)
        return {"video_url": args["video_url"], "question": args["question"].strip(),
                "allow_remote": args.get("allow_remote", False),
                "confirm_expensive": args.get("confirm_expensive", False)}

    def schema_overrides(self):
        """H296 — whether the owner's video model is set, and whether it is on this computer.
        Reading the whole route takes tens of settings, and a turn builds its tool list several
        times, so an answer stands for :data:`OFFER_SECONDS`."""
        if self._offered is None or time.monotonic() - self._offered[0] >= OFFER_SECONDS:
            self._offered = (time.monotonic(), self._offer())
        return self._offered[1]

    @staticmethod
    def _offer():
        try:
            identities = describe_video_route_set()
        except VideoPolicyRefused:
            identities = ()
        if not identities:
            return {"description": "No video model is set up on this hub, so every call is refused.",
                    "omit": ["allow_remote", "confirm_expensive"]}
        if all(identity.local for identity in identities):
            return {"description": "Analyze one scoped workspace video or public video URL with the video model on "
                                   "this computer; owner approval required.", "omit": ["allow_remote"]}
        if not env_flag("JARVIS_ROLE_VIDEO_ALLOW_REMOTE") or env_flag("JARVIS_STRICT_LOCAL"):
            return {"description": "The configured video model is remote and the owner has not allowed videos to be "
                                   "sent to it, so every call is refused.",
                    "omit": ["allow_remote", "confirm_expensive"]}
        return {"properties": {"allow_remote": {"description": (
                    "Must be true here: the configured video model is remote, so the video is sent to it.")}},
                "required": ["video_url", "question", "allow_remote"]}

    def _binding(self, args, *, source_data=None, source_sha256=None, stat_cache=None, actor="", retry_policy=None):
        retry_count, empty_count = (retry_policy if retry_policy is not None else
                                    (resolve_video_retry_count(), resolve_video_empty_retry_count()))
        scope = FileScope.from_env()
        kind, source, mime = _source(args["video_url"], scope)
        identities = describe_video_route_set()
        if not identities:
            raise VideoPolicyRefused("video role model is not configured")
        if any(identity.provider == "gemini" for identity in identities):
            try:
                gemini_video_mime(mime)
            except VideoNativeRefused as exc:
                raise VideoPolicyRefused("video format is unavailable for this route") from exc
        for identity in identities:
            authorization_check(identity, allow_remote=args["allow_remote"],
                                confirm_expensive=args["confirm_expensive"], router=self.router,
                                actor=actor)
        source_key = args["video_url"]
        if kind == "file":
            if source_sha256 is not None:
                digest = source_sha256
            elif source_data is not None:
                digest = hashlib.sha256(source_data).hexdigest()
            else:
                digest = _scoped_sha256(source, scope, stat_cache=stat_cache)
            source_key = [str(source), digest]
        material = {**args, "video_url": source_key}
        if retry_count:
            material = {**material, "_internal_video_retry_policy": "primary-once:v1"}
        if empty_count:
            material = {**material, "_internal_video_empty_policy": "consumer-once:v1"}
        cls = chain_class_binding(identities, material, tuple(map(str, scope.roots)))
        return cls, identities, (retry_count, empty_count)

    def classifier(self, args):
        cls, identities, (retry_count, empty_count) = self._binding(args)
        if retry_count or empty_count:
            legend = ("lm=LM Studio,oc=OpenAI-compatible,g=Gemini" if any(
                identity.provider == "gemini" for identity in identities)
                else "lm=LM Studio,oc=OpenAI-compatible")
            if any(identity.provider == "openrouter" for identity in identities):
                legend += ",or=OpenRouter"
            if retry_count and empty_count:
                prefix = "Video full-chain empty restart once; primary transient retry once: "
            elif empty_count:
                prefix = "Video full-chain empty restart once: "
            else:
                prefix = f"Video primary retry once ({legend}): "
            per_lane = (200 - len(prefix) - 2 * (len(identities) - 1)) // len(identities)
            lanes = []
            for index, identity in enumerate(identities, 1):
                origin = urlsplit(identity.request_url)
                code = {"lm-studio": "lm", "openai-compatible": "oc", "gemini": "g",
                        "openrouter": "or"}[identity.provider]
                label = f"{index}{'L' if identity.local else 'R'}:{code}/"
                available = per_lane - len(label) - 1
                model_budget = max(7, available // 2)
                lanes.append(f"{label}{_short_notice_value(identity.model, model_budget)}@"
                             f"{_short_notice_value(f'{origin.scheme}://{origin.netloc}', available - model_budget)}")
            return {"class": cls, "notice": prefix + "; ".join(lanes)}
        if len(identities) == 1:
            identity = identities[0]
            destination = "local" if identity.local else "remote"
            notice = f"Analyze video on {destination} {identity.provider}/{identity.model}"
        else:
            lanes = []
            for identity in identities:
                origin = urlsplit(identity.request_url)
                provider = re.sub(r"[\x00-\x1f\x7f]", "?", identity.provider)[:64]
                model = re.sub(r"[\x00-\x1f\x7f]", "?", identity.model)[:256]
                lanes.append(f"{len(lanes) + 1}. {'local' if identity.local else 'remote'} "
                             f"{provider}/{model} at {origin.scheme}://{origin.netloc}")
            notice = "Analyze video with approved routes: " + "; ".join(lanes)
            if len(notice) > 200:
                legend = ("lm=LM Studio,oc=OpenAI-compatible,g=Gemini"
                          if any(item.provider == "gemini" for item in identities) else
                          "lm=LM Studio,oc=OpenAI-compatible")
                if any(item.provider == "openrouter" for item in identities):
                    legend += ",or=OpenRouter"
                prefix = f"Video routes ({legend}): "
                per_lane = (200 - len(prefix) - 2 * (len(identities) - 1)) // len(identities)
                compact = []
                for index, identity in enumerate(identities, 1):
                    origin = urlsplit(identity.request_url)
                    origin_text = f"{origin.scheme}://{origin.netloc}"
                    code = {"lm-studio": "lm", "openai-compatible": "oc", "gemini": "g",
                            "openrouter": "or"}[identity.provider]
                    label = f"{index}{'L' if identity.local else 'R'}:{code}/"
                    available = per_lane - len(label) - 1  # one separator before origin
                    model_budget = max(7, available // 3)
                    compact.append(f"{label}{_short_notice_value(identity.model, model_budget)}@"
                                   f"{_short_notice_value(origin_text, available - model_budget)}")
                notice = prefix + "; ".join(compact)
        return {"class": cls, "notice": notice}

    def intake(self, actor, args):
        """Submit the exact classed payload under the canonical signed tool.rpc kind."""
        from .action_origin import current_action_origin

        if (self.queue is None or self.queue.mediation_mode != "enforce"
                or self.queue.classify_mediation("tool.rpc") is not True):
            raise ToolRPCValidationError("signed_video_mediation_required")
        labels = self.classifier(args)
        self._binding(args, actor=actor)
        payload = {"tool": "video_analyze", "target": "video_analyze", "args": args,
                   "class": labels["class"], "notice": labels["notice"]}
        title = "Tool 'video_analyze' via RPC — " + labels["notice"]
        try:
            task_id = self.enqueue(actor, "tool.rpc", title, payload=payload, risk_tier=3,
                                   autonomy_level="ask", origin=current_action_origin())
            task = self.queue.get(task_id)
            if not is_video_task(task) or task.payload.get("args") != args or task.payload.get("class") != labels["class"]:
                raise ToolRPCValidationError("video_proposal_binding_failed")
            return task_id
        except ToolRPCValidationError:
            raise
        except Exception as exc:
            raise ToolRPCValidationError("video_proposal_refused") from exc

    async def _attempt(self, identity, prompt, data_url, check):
        """Send once on one frozen lane; close before returning or selecting another."""
        if identity.provider == "gemini":
            body = gemini_video_body(prompt, data_url)
        else:
            content = None
            if (_auto_proxy_enabled() and identity.provider == "openai-compatible"
                    and identity.local and urlsplit(identity.request_url).port == 11434):
                content = await asyncio.to_thread(
                    _ollama_frame_messages, prompt, data_url,
                    audio_transcriber=self.audio_transcriber,
                )
            if content is None:
                content = [{"type": "text", "text": prompt}, {"type": "video_url", "video_url": {"url": data_url}}]
            body = {"model": identity.model, "messages": [{"role": "user", "content": content}], "stream": False}
        if identity.provider_block:
            body["provider"] = json.loads(identity.provider_block)
        physical_send = False

        def record_use():
            authorize_role_target(self.router, identity, actual_use=True)

        def mark_dispatch():
            nonlocal physical_send
            if physical_send:
                raise VideoPolicyRefused("video lane already sent")
            physical_send = True

        # Factory failures have no transport-origin proof and must not switch lanes.
        client = self.model_client_factory(
            identity.provider, trust_env=False, follow_redirects=False,
            timeout=httpx.Timeout(VIDEO_NATIVE_CLIENT_TIMEOUT))
        attempt_timeout = asyncio.timeout(VIDEO_MODEL_ATTEMPT_TIMEOUT)
        request_timeout = False
        try:
            async with attempt_timeout:
                try:
                    async with client:
                        with native_video_request_scope(identity, client, expected_body=body,
                                                        check=check, record_use=record_use,
                                                        mark_dispatch=mark_dispatch):
                            try:
                                async with client.stream(
                                        "POST", identity.request_url, json=body,
                                        headers=identity.request_headers) as response:
                                    result = bytearray()
                                    async for chunk in response.aiter_bytes():
                                        check()
                                        result.extend(chunk)
                                        if len(result) > MAX_MODEL_RESPONSE_BYTES:
                                            raise VideoPolicyRefused("video model response too large")
                                    check()
                                    if not 200 <= response.status_code < 300:
                                        category = provider_failure_category(response.status_code, bytes(result))
                                        if category is not None:
                                            raise _EligibleModelFailure(category)
                                        if native_retryable_status(response.status_code):
                                            raise _TransientModelFailure("transient_http")
                                        raise VideoPolicyRefused("video model status refused")
                                    parsed = json.loads(result)
                                    cloud_ledger.settle((gemini_usage if identity.provider == "gemini"
                                                         else compatible_usage)(parsed), parsed)
                                    if identity.provider == "gemini":
                                        try:
                                            answer = gemini_video_answer(parsed)
                                        except VideoNativeEmpty:
                                            raise _EmptyModelResponse from None
                                    else:
                                        answer = compatible_vision_answer(parsed)
                                        if not answer and compatible_empty_success(parsed):
                                            raise _EmptyModelResponse
                            except asyncio.CancelledError:
                                request_timeout = attempt_timeout.expired()
                                raise
                            except httpx.HTTPError as exc:
                                category = transport_failure_category(exc) if physical_send else None
                                if category is not None:
                                    failure_type = _TransientModelFailure if category == "connection" else _EligibleModelFailure
                                    raise failure_type(category) from None
                                raise
                finally:
                    check()  # Includes cleanup, revocation, and complete chain freshness.
        except TimeoutError:
            if attempt_timeout.expired() and request_timeout and physical_send:
                raise _EligibleModelFailure("timeout") from None
            raise
        if not isinstance(answer, str) or not answer.strip():
            raise VideoPolicyRefused("video model returned no text")
        return answer

    async def execute(self, args):
        loop = asyncio.get_running_loop()
        deadline = loop.time() + VIDEO_EXECUTION_TIMEOUT
        try:
            task = self.approved_task()
            if not is_video_task(task) or not self.execution_check(task):
                return {"ok": False, "reason": "trusted_execution_required"}
        except Exception:
            return {"ok": False, "reason": "video_analysis_refused"}

        stat_cache: dict = {}

        def check():
            try:
                if loop.time() >= deadline:
                    raise VideoPolicyRefused("video execution deadline expired")
                if (self.queue is None or self.queue.mediation_mode != "enforce"
                        or self.queue.classify_mediation("tool.rpc") is not True):
                    raise VideoPolicyRefused("signed video mediation is unavailable")
                if not self.execution_check(task):
                    raise VideoPolicyRefused("video approval was revoked")
                if self.kernel_check(args, task):
                    raise VideoPolicyRefused("video kernel denied the action")
                cls, current, retry_policy = self._binding(args, stat_cache=stat_cache, actor=task.agent)
                if cls != task.payload.get("class"):
                    raise VideoPolicyRefused("video source or role changed after approval")
                if loop.time() >= deadline:
                    raise VideoPolicyRefused("video execution deadline expired")
                return current, retry_policy
            except VideoPolicyRefused:
                raise
            except Exception as exc:
                raise VideoPolicyRefused("video authority check refused") from exc

        try:
            async with asyncio.timeout_at(deadline):
                identities, (retry_count, empty_count) = check()
                scope = FileScope.from_env()
                kind, source, mime = _source(args["video_url"], scope)
                if kind == "file":
                    inline_cap = (GEMINI_SAFE_VIDEO_BYTES
                                  if any(identity.provider == "gemini" for identity in identities)
                                  else MAX_VIDEO_BYTES)
                    data, actual_sha, mime, cached = await asyncio.to_thread(
                        _prepare_scoped_video, source, scope, mime, inline_cap=inline_cap)
                    if cached:
                        stat_cache.update(cached)
                    actual_class, _, _ = self._binding(args, source_sha256=actual_sha, actor=task.agent)
                    if actual_class != task.payload.get("class"):
                        raise VideoPolicyRefused("video bytes changed after approval")
                else:
                    data = await _read_url(source, check, client_factory=self.source_client_factory)
                check()
                data_url = "data:" + mime + ";base64," + base64.b64encode(data).decode("ascii")
                prompt = ("Fully describe and explain everything happening in this video, including visual "
                          "content, motion, audio cues, text overlays, and scene transitions. "
                          "Then answer the following question:\n\n" + args["question"])
                if any(identity.provider == "gemini" for identity in identities):
                    gemini_video_body(prompt, data_url)
                failures = []
                for consumer_call in range(1, 2 + empty_count):
                    restart = False
                    for route_index, identity in enumerate(identities):
                        max_attempts = 1 + retry_count if route_index == 0 else 1
                        for attempt in range(1, max_attempts + 1):
                            check()
                            try:
                                answer = await self._attempt(identity, prompt, data_url, check)
                            except _EmptyModelResponse:
                                if not empty_count:
                                    raise
                                failures.append({"target_id": identity.target_id,
                                                 "category": "empty_output",
                                                 "consumer_call": consumer_call, "attempt": attempt})
                                if consumer_call > empty_count:
                                    check()
                                    return {"ok": False, "reason": "video_analysis_refused",
                                            "attempts": failures}
                                restart = True
                                break
                            except _EligibleModelFailure as exc:
                                failure = {"target_id": identity.target_id, "category": exc.category}
                                if empty_count:
                                    failure.update({"consumer_call": consumer_call, "attempt": attempt})
                                elif retry_count:
                                    failure["attempt"] = attempt
                                failures.append(failure)
                                transient = isinstance(exc, _TransientModelFailure)
                                if transient and route_index == 0 and attempt < max_attempts:
                                    continue
                                if exc.category == "transient_http":
                                    check()
                                    result = {"ok": False, "reason": "video_analysis_refused"}
                                    if retry_count or empty_count:
                                        result["attempts"] = failures
                                    return result
                                break
                            check()
                            result = {"ok": True, "analysis": answer[:MAX_ANSWER_CHARS]}
                            if retry_count or empty_count or len(identities) > 1:
                                result.update({"attempts": failures, "chosen_route": identity.target_id,
                                               "chosen_provider": identity.provider, "chosen_model": identity.model})
                                if retry_count or empty_count:
                                    result["chosen_attempt"] = attempt
                                if empty_count:
                                    result["chosen_call"] = consumer_call
                            return result
                        if restart:
                            break
                    if not restart:
                        break
                    check()
                check()
                result = {"ok": False, "reason": "video_analysis_refused"}
                if retry_count or empty_count or len(identities) > 1:
                    result["attempts"] = failures
                return result
        except Exception:
            # Never disclose provider bodies, credentials, guard text, or traceback.
            return {"ok": False, "reason": "video_analysis_refused"}
