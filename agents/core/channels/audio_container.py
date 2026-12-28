"""audio_container.py — what an audio clip really is, and making it a voice note (H528, G16).

A chat platform plays a clip as a native voice note only in some containers: Telegram's
``sendVoice`` wants Ogg/Opus (it also takes MP3 and M4A, without a waveform). The TTS
engines Nerva drives produce WAV, MP3 or Ogg, and the file's suffix or the engine's MIME
is not proof of what the bytes are. So:

* :func:`sniff` reads the magic bytes: ``ogg_opus``, ``ogg_vorbis``, ``ogg`` (other),
  ``mp3``, ``wav``, ``flac``, ``m4a``, or ``unknown``.
* :func:`prepare_voice` returns what to send. Ogg/Opus goes as it is, and so do MP3 and
  M4A, the two other containers Telegram documents for ``sendVoice``. Anything else (WAV,
  FLAC, Ogg/Vorbis, an unrecognised body) is converted to Ogg/Opus with ``ffmpeg`` (stdin to stdout, no shell, no temporary file,
  bounded time and output) when ffmpeg is installed. When it is not, or the conversion
  fails, the clip is sent as a plain audio file (``mode="audio"``) with a one-line note
  saying why it is not a voice note — never dropped, never mislabelled. An Ogg/Opus stream whose
  pages do not follow each other (cut short, damaged, or several streams in one file) is written
  anew the same way when ffmpeg can read it.
* :func:`pack_voice` puts the sound of a reply that was spoken in parts into as few clips as fit
  under the channel's upload limit, in order. Without ffmpeg every part is a clip of its own.

Adapted from the shape of Hermes ``tools/audio_container.py`` (MIT, reference only);
Nerva keeps one conversion path (to Opus), and joins through plain samples.
"""

from __future__ import annotations

import logging
import shutil
import struct
import subprocess  # nosec B404 — fixed argv, no shell, see _convert
from collections.abc import Sequence
from dataclasses import dataclass, replace

logger = logging.getLogger("jarvis.channels.audio_container")

#: The longest a conversion may take, and the largest output it may produce.
CONVERT_TIMEOUT_S = 30.0
MAX_OUTPUT_BYTES = 20 * 1024 * 1024

MIME = {"ogg_opus": "audio/ogg", "ogg_vorbis": "audio/ogg", "ogg": "audio/ogg",
        "mp3": "audio/mpeg", "wav": "audio/wav", "flac": "audio/flac", "m4a": "audio/mp4"}
SUFFIX = {"ogg_opus": "ogg", "ogg_vorbis": "ogg", "ogg": "ogg", "mp3": "mp3", "wav": "wav",
          "flac": "flac", "m4a": "m4a"}

#: Containers a voice message takes as they are (Telegram Bot API, ``sendVoice``).
VOICE_READY = frozenset({"ogg_opus", "mp3", "m4a"})

NOTE_NO_FFMPEG = ("Sent as an audio file, not a voice note: this hub has no ffmpeg to "
                  "convert it.")
NOTE_CONVERT_FAILED = "Sent as an audio file, not a voice note: it could not be converted."


def sniff(data: bytes) -> str:
    """The container (and, for Ogg, the codec) the bytes really are."""
    if not isinstance(data, (bytes, bytearray)) or len(data) < 4:
        return "unknown"
    head = bytes(data[:4096])
    if head.startswith(b"OggS"):
        if b"OpusHead" in head[:256]:
            return "ogg_opus"
        if b"\x01vorbis" in head[:256]:
            return "ogg_vorbis"
        return "ogg"
    if head.startswith(b"RIFF") and head[8:12] == b"WAVE":
        return "wav"
    if head.startswith(b"fLaC"):
        return "flac"
    if len(head) >= 12 and head[4:8] == b"ftyp" and head[8:12] in (b"M4A ", b"M4B ", b"mp42", b"isom", b"mp41", b"dash"):
        return "m4a"
    if head.startswith(b"ID3") or (head[0] == 0xFF and head[1] & 0xE0 == 0xE0):
        return "mp3"
    return "unknown"


#: A longer reading is a broken or invented header, not a clip.
MAX_DURATION_S = 24 * 3600


def _ogg_seconds(data: bytes) -> float | None:
    """The last page's position over the sample rate, for one Opus or Vorbis stream."""
    at, serial, rate, skip, last = 0, None, 0, 0, None
    while at < len(data):
        if data[at:at + 4] != b"OggS" or at + 27 > len(data):
            return None
        granule, stream = struct.unpack_from("<qI", data, at + 6)
        table = data[at + 27:at + 27 + data[at + 26]]
        body = at + 27 + data[at + 26]
        end = body + sum(table)
        if len(table) != data[at + 26] or end > len(data):
            return None
        if serial is None:
            serial, head = stream, data[body:end]
            if head.startswith(b"OpusHead") and len(head) >= 12:
                rate, skip = 48000, struct.unpack_from("<H", head, 10)[0]
            elif head.startswith(b"\x01vorbis") and len(head) >= 16:
                rate = struct.unpack_from("<I", head, 12)[0]
        elif stream != serial:      # several streams: no single length to read
            return None
        if granule >= 0:            # -1: no packet ends on this page
            last = granule
        at = end
    return (last - skip) / rate if rate and last is not None else None


def _wav_seconds(data: bytes) -> float | None:
    at, byte_rate = 12, 0
    while at + 8 <= len(data):
        name, size = data[at:at + 4], struct.unpack_from("<I", data, at + 4)[0]
        if name == b"fmt " and size >= 16 and at + 24 <= len(data):
            byte_rate = struct.unpack_from("<I", data, at + 16)[0]
        elif name == b"data":       # a streamed WAV declares more than it holds
            return min(size, len(data) - at - 8) / byte_rate if byte_rate else None
        at += 8 + size + size % 2
    return None


def _flac_seconds(data: bytes) -> float | None:
    if len(data) < 26 or data[4] & 0x7F != 0:      # STREAMINFO comes first
        return None
    bits = int.from_bytes(data[18:26], "big")
    rate, samples = bits >> 44, bits & ((1 << 36) - 1)
    return samples / rate if rate and samples else None


_MP3_KBPS = {   # (MPEG-1?, layer) → bit rate by index 1..14
    (True, 1): (32, 64, 96, 128, 160, 192, 224, 256, 288, 320, 352, 384, 416, 448),
    (True, 2): (32, 48, 56, 64, 80, 96, 112, 128, 160, 192, 224, 256, 320, 384),
    (True, 3): (32, 40, 48, 56, 64, 80, 96, 112, 128, 160, 192, 224, 256, 320),
    (False, 1): (32, 48, 56, 64, 80, 96, 112, 128, 144, 160, 176, 192, 224, 256),
    (False, 2): (8, 16, 24, 32, 40, 48, 56, 64, 80, 96, 112, 128, 144, 160),
    (False, 3): (8, 16, 24, 32, 40, 48, 56, 64, 80, 96, 112, 128, 144, 160)}
_MP3_RATES = {3: (44100, 48000, 32000), 2: (22050, 24000, 16000), 0: (11025, 12000, 8000)}


def _mp3_frame(data: bytes, at: int) -> tuple[int, int, int] | None:
    """``(bytes, samples, sample rate)`` of the frame at *at*, or None when none starts there."""
    if at + 4 > len(data) or data[at] != 0xFF or data[at + 1] & 0xE0 != 0xE0:
        return None
    version, layer = data[at + 1] >> 3 & 3, 4 - (data[at + 1] >> 1 & 3)
    index, rate_index, padding = data[at + 2] >> 4, data[at + 2] >> 2 & 3, data[at + 2] >> 1 & 1
    if version == 1 or layer == 4 or not 1 <= index <= 14 or rate_index == 3:
        return None
    first, rate = version == 3, _MP3_RATES[version][rate_index]
    bits = _MP3_KBPS[first, layer][index - 1] * 1000
    if layer == 1:
        return (12 * bits // rate + padding) * 4, 384, rate
    samples = 1152 if layer == 2 or first else 576
    return samples // 8 * bits // rate + padding, samples, rate


def _mp3_seconds(data: bytes) -> float | None:
    """Every frame counted, so a variable bit rate reads as well as a constant one."""
    at = 0
    if data.startswith(b"ID3"):
        if len(data) < 10 or max(data[6:10]) > 0x7F:
            return None
        at = 10 + (data[6] << 21 | data[7] << 14 | data[8] << 7 | data[9]) + (10 if data[5] & 0x10 else 0)
    seconds, frames = 0.0, 0
    while at < len(data):
        frame = _mp3_frame(data, at)
        if frame is None:
            if data[at:at + 3] == b"TAG" or data[at:at + 8] == b"APETAGEX" or not any(data[at:]):
                break               # tags or padding after the sound
            return None
        size, samples, rate = frame
        if not frames and any(mark in data[at:at + min(size, 200)] for mark in (b"Xing", b"Info", b"VBRI")):
            samples = 0             # the first frame describes the others and holds no sound
        frames, seconds, at = frames + 1, seconds + samples / rate, at + size
    return seconds or None


def _m4a_seconds(data: bytes) -> float | None:
    """``moov/mvhd``: the movie's length in its own time scale."""
    at, end, wanted = 0, len(data), [b"moov", b"mvhd"]
    while at + 8 <= end:
        size, name = struct.unpack_from(">I", data, at)[0], data[at + 4:at + 8]
        header = 8
        if size == 1 and at + 16 <= end:
            size, header = struct.unpack_from(">Q", data, at + 8)[0], 16
        elif size == 0:
            size = end - at
        if size < header or at + size > end:
            return None
        if name != wanted[0]:
            at += size
            continue
        if len(wanted) > 1:
            at, end = at + header, at + size
            wanted.pop(0)
            continue
        body = data[at + header:at + size]
        shape, start = (">IQ", 20) if body[:1] == b"\x01" else (">II", 12)
        if len(body) < start + struct.calcsize(shape):
            return None
        scale, length = struct.unpack_from(shape, body, start)
        return length / scale if scale and length else None
    return None


_SECONDS = {"ogg_opus": _ogg_seconds, "ogg_vorbis": _ogg_seconds, "wav": _wav_seconds, "flac": _flac_seconds,
            "mp3": _mp3_seconds, "m4a": _m4a_seconds}


def duration_seconds(data: bytes) -> int | None:
    """How long the clip plays, in whole seconds (at least 1), or None when its bytes do not say.

    Read from the container alone, whoever made the clip: a damaged or mixed stream has no length
    here rather than a guessed one."""
    read = _SECONDS.get(sniff(data))
    if read is None:
        return None
    try:
        seconds = read(bytes(data))
    except (struct.error, IndexError, OverflowError):
        return None
    return max(1, round(seconds)) if seconds and 0 < seconds <= MAX_DURATION_S else None


@dataclass(frozen=True)
class VoiceClip:
    data: bytes
    mime: str
    filename: str
    #: ``voice`` — a native voice note; ``audio`` — an audio file; ``document`` — not
    #: audio by its bytes, sent as a plain file.
    mode: str
    note: str = ""
    converted: bool = False
    #: How long it plays, when the bytes that are sent say so.
    duration: int | None = None
    #: Shown under the clip in whatever form it goes: which part it is, or that more was written.
    caption: str = ""


def ffmpeg_path() -> str | None:
    return shutil.which("ffmpeg")


#: The ffmpeg demuxer forced for each container Nerva converts. Nothing else is ever
#: handed to ffmpeg: its format probing would otherwise open playlists and manifests
#: (HLS, DASH, concat) that fetch from the network or read local files.
DEMUXER = {"wav": "wav", "flac": "flac", "ogg": "ogg", "ogg_vorbis": "ogg"}

#: What can be read back into samples to be joined: the same demuxers, and the two formats that
#: usually go as they are.
JOINABLE = {**DEMUXER, "mp3": "mp3", "ogg_opus": "ogg"}

NOTE_NOT_AUDIO = "Sent as a file: its bytes are not a recognised audio format."


def _run(ffmpeg: str, demuxer: str, target: list[str], data: bytes, most: int,
         shape: Sequence[str] = ()) -> bytes | None:
    """One bounded ffmpeg run from pipe to pipe: fixed argv, no shell, the *demuxer* always named, the
    pipe the only protocol, stdin never read as commands. *shape*: rate and channels of input that has no
    header. More than *most* bytes is a failure, never a shortened answer."""
    argv = [ffmpeg, "-hide_banner", "-nostdin", "-loglevel", "error", "-y",
            "-protocol_whitelist", "pipe", *shape, "-f", demuxer, "-i", "pipe:0",
            "-vn", "-sn", "-dn", *target, "pipe:1"]
    try:
        proc = subprocess.run(  # nosec B603 — argv list, no shell; ffmpeg from PATH lookup
            argv, input=data, capture_output=True, timeout=CONVERT_TIMEOUT_S, check=False)
    except (OSError, subprocess.SubprocessError) as exc:
        logger.info("Voice conversion did not run (%s)", type(exc).__name__)
        return None
    out = proc.stdout or b""
    if proc.returncode != 0 or not out or len(out) > most:
        logger.info("Voice conversion failed (exit %s, %s bytes)", proc.returncode, len(out))
        return None
    return out


_TO_OPUS = ["-ac", "1", "-ar", "48000", "-c:a", "libopus", "-b:a", "32k", "-f", "ogg"]


def _convert(data: bytes, ffmpeg: str, container: str) -> bytes | None:
    """Re-encode to Ogg/Opus mono 48 kHz. The input demuxer is forced from the sniffed container."""
    demuxer = JOINABLE.get(container)
    out = None if demuxer is None else _run(ffmpeg, demuxer, _TO_OPUS, data, MAX_OUTPUT_BYTES)
    return out if out is not None and sniff(out) == "ogg_opus" else None


def _whole_stream(data: bytes) -> bool:
    """Whether an Ogg file is one stream of pages that follow each other to its end."""
    try:
        return _ogg_seconds(data) is not None
    except (struct.error, IndexError):
        return False


def prepare_voice(data: bytes, *, declared_mime: str = "", stem: str = "reply",
                  convert=None, ffmpeg: str | None | bool = None) -> VoiceClip:
    """What to post for *data* as a voice message.

    Only bytes recognised as audio are ever converted (``DEMUXER``); anything else —
    whatever its name or declared type — is sent as a plain document (``mode="document"``).
    ``ffmpeg``: ``None`` looks it up on PATH; ``False`` behaves as if it were missing
    (tests); a string is used as the binary. ``convert(data, binary, container)`` replaces
    the converter (tests).
    """
    container = sniff(data)
    if container == "ogg_opus" and not _whole_stream(bytes(data)):
        mender = ffmpeg_path() if ffmpeg is None else (ffmpeg or None)
        mended = (convert or _convert)(bytes(data), mender, container) if mender else None
        if mended is not None:
            return VoiceClip(mended, "audio/ogg", f"{stem}.ogg", "voice", converted=True,
                             duration=duration_seconds(mended))
    if container in VOICE_READY:
        return VoiceClip(bytes(data), MIME[container], f"{stem}.{SUFFIX[container]}", "voice",
                         duration=duration_seconds(data))
    if container not in DEMUXER:
        return VoiceClip(bytes(data), "application/octet-stream", f"{stem}.bin", "document",
                         NOTE_NOT_AUDIO)
    binary = ffmpeg_path() if ffmpeg is None else (ffmpeg or None)
    mime = MIME[container]
    suffix = SUFFIX[container]
    if binary is None:
        return VoiceClip(bytes(data), mime, f"{stem}.{suffix}", "audio", NOTE_NO_FFMPEG,
                         duration=duration_seconds(data))
    converted = (convert or _convert)(bytes(data), binary, container)
    if converted is None:
        return VoiceClip(bytes(data), mime, f"{stem}.{suffix}", "audio", NOTE_CONVERT_FAILED,
                         duration=duration_seconds(data))
    return VoiceClip(converted, "audio/ogg", f"{stem}.ogg", "voice", converted=True,
                     duration=duration_seconds(converted))


#: Joined sound is held as mono 16-bit samples at this rate before it is encoded once.
_RATE = 48000
_BYTES_PER_S = _RATE * 2
#: The longest joined clip. It bounds the samples held at once (about 55 MB).
MAX_CLIP_SECONDS = 600
#: What a second of Opus at 32 kbit/s weighs, with its pages, rounded up.
_OPUS_BYTES_PER_S = 4600
#: Silence put between two parts, so that the last word of one does not run into the next.
_GAP = bytes(_BYTES_PER_S // 4)


def _samples(data: bytes, ffmpeg: str) -> bytes | None:
    demuxer = JOINABLE.get(sniff(data))
    out = None if demuxer is None else _run(
        ffmpeg, demuxer, ["-ac", "1", "-ar", str(_RATE), "-f", "s16le"], data, MAX_CLIP_SECONDS * _BYTES_PER_S)
    return out[:len(out) // 2 * 2] if out else None


def speech_samples(data: bytes, rate: int) -> bytes | None:
    """A spoken clip as mono 16-bit samples at *rate*, by ffmpeg; None without it or for another
    container than :data:`JOINABLE` (H534)."""
    binary, demuxer = ffmpeg_path(), JOINABLE.get(sniff(data))
    out = None if binary is None or demuxer is None else _run(
        binary, demuxer, ["-ac", "1", "-ar", str(rate), "-f", "s16le"], data, MAX_CLIP_SECONDS * rate * 2)
    return out[:len(out) // 2 * 2] if out else None


def _encoded(sounds: list[bytes], ffmpeg: str, room: int) -> list[bytes] | None:
    """*sounds* as Ogg/Opus files of at most *room* bytes, in order: one when it fits, else split
    between two sounds, else inside one. None when it cannot be done."""
    sound = _GAP.join(sounds)
    if len(sound) / _BYTES_PER_S <= MAX_CLIP_SECONDS:
        out = _run(ffmpeg, "s16le", _TO_OPUS, sound, MAX_OUTPUT_BYTES, ["-ar", str(_RATE), "-ac", "1"])
        if out is None or sniff(out) != "ogg_opus":
            return None
        if len(out) <= room:
            return [out]
        if len(sound) <= _BYTES_PER_S:
            return None
    if len(sounds) > 1:
        halves = sounds[:len(sounds) // 2], sounds[len(sounds) // 2:]
    else:
        middle = len(sound) // 4 * 2
        halves = [sound[:middle]], [sound[middle:]]
    first = _encoded(halves[0], ffmpeg, room)
    second = _encoded(halves[1], ffmpeg, room) if first is not None else None
    return first + second if first is not None and second is not None else None


def pack_voice(parts: Sequence[bytes], *, limit: int, stem: str = "reply",
               ffmpeg: str | None | bool = None) -> tuple[list[VoiceClip], bool]:
    """``(the clips to post, whether they hold every part)`` for a reply spoken in *parts*.

    No clip is larger than *limit* bytes (less a fiftieth, for the form it is posted in). One part
    goes as :func:`prepare_voice` has it. Several are joined, in order, into as few clips as the
    limit and :data:`MAX_CLIP_SECONDS` allow. A part that cannot be joined is a clip of its own; one
    that is too large and cannot be made smaller ends the reading there, so that nobody hears an
    answer with a hole in it.
    """
    room = limit - limit // 50
    binary = ffmpeg_path() if ffmpeg is None else (ffmpeg or None)
    most = min(MAX_CLIP_SECONDS, room / _OPUS_BYTES_PER_S)
    clips: list[VoiceClip] = []
    held: list[tuple[bytes, bytes]] = []        # (the part as it was made, its samples)

    def alone(part: bytes) -> bool:
        clip = prepare_voice(part, stem=stem, ffmpeg=binary or False)
        if len(clip.data) > room:
            sound = _samples(part, binary) if binary else None
            smaller = _encoded([sound], binary, room) if sound and binary else None
            if smaller is None:
                return False
            clips.extend(_opus_clip(data, stem) for data in smaller)
            return True
        clips.append(clip)
        return True

    def close() -> bool:
        group, held[:] = list(held), []
        if len(group) == 1:
            return alone(group[0][0])
        files = _encoded([sound for _part, sound in group], binary, room) if group and binary else []
        if files is None:
            return all(alone(part) for part, _sound in group)
        clips.extend(_opus_clip(data, stem) for data in files)
        return True

    whole = True
    for part in parts:
        sound = _samples(part, binary) if binary and len(parts) > 1 else None
        if sound is None:
            whole = close() and alone(part)
        else:
            seconds = sum(len(other) + len(_GAP) for _part, other in held) / _BYTES_PER_S
            whole = seconds + len(sound) / _BYTES_PER_S <= most or close()
            held.append((part, sound))
        if not whole:
            break
    whole = whole and close()
    if len(clips) > 1:
        clips = [replace(clip, caption=f"{at} of {len(clips)}",
                         filename=f"{stem}-{at}-of-{len(clips)}.{clip.filename.rsplit('.', 1)[-1]}")
                 for at, clip in enumerate(clips, 1)]
    return clips, whole


def _opus_clip(data: bytes, stem: str) -> VoiceClip:
    return VoiceClip(data, "audio/ogg", f"{stem}.ogg", "voice", converted=True, duration=duration_seconds(data))


__all__ = ["DEMUXER", "JOINABLE", "MAX_CLIP_SECONDS", "NOTE_CONVERT_FAILED", "NOTE_NOT_AUDIO", "NOTE_NO_FFMPEG",
           "VoiceClip", "duration_seconds", "ffmpeg_path", "pack_voice", "prepare_voice", "sniff"]
