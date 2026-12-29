"""Wyoming protocol core plus H30.6 authenticated room-aware voice context."""

from __future__ import annotations

import asyncio
import json
import logging
from contextlib import suppress
from dataclasses import dataclass, field
from typing import Awaitable, Callable, Optional

from agents.core.env_config import env_flag
from agents.core.media_director import MediaError
from agents.core.satellite_hub import SatelliteHub, SatellitePrincipal
from agents.core.voice import client_config, listening

logger = logging.getLogger("jarvis.voice.wyoming")

PROTOCOL_VERSION = "1.0.0"
ROOM_AWARE_VOICE_ENV = "JARVIS_ROOM_AWARE_VOICE"
_MAX_HEADER_BYTES = 16_384
_MAX_PAYLOAD_BYTES = 1_000_000
_MAX_EVENT_TYPE = 64
#: An unpaired peer has this long to say who it is; a paired one that is silent this long is gone
#: (a client says ``ping`` in between); one that does not take what it is sent is dropped.
AUTH_SECONDS, IDLE_SECONDS, WRITE_SECONDS = 15.0, 300.0, 30.0
#: One question: about a minute of 16 kHz mono 16-bit sound.
MAX_HEARD_BYTES = 2_000_000
_CHUNK_BYTES = 4096

TextHandler = Callable[[str], Awaitable[str]]
RoomTextHandler = Callable[[str, "VoiceRequestContext"], Awaitable[str]]


@dataclass(frozen=True)
class Sound:
    """Plain samples: what the ``audio-start``, ``audio-chunk`` and ``audio-stop`` events carry."""

    pcm: bytes
    rate: int
    width: int = 2
    channels: int = 1


#: What a satellite recorded, as text; :class:`NotHeard` when there is none.
RoomListener = Callable[[Sound], Awaitable[str]]
#: A reply as sound, in parts; or the reason why it stays text.
RoomSpeaker = Callable[[str, "VoiceRequestContext"], Awaitable["list[Sound] | str"]]


#: H222 — Wyoming events a satellite sends while it captures, and the state they mean.
LISTEN_EVENTS = {"detection": "listening", "voice-started": "listening", "voice-stopped": "thinking"}


def room_aware_voice_enabled() -> bool:
    return env_flag(ROOM_AWARE_VOICE_ENV, default=False)


@dataclass
class WyomingEvent:
    type: str
    data: dict = field(default_factory=dict)
    payload: Optional[bytes] = None


@dataclass(frozen=True)
class VoiceRequestContext:
    principal: SatellitePrincipal
    default_media_target: str
    privacy_context: str


class RoomContextError(Exception):
    def __init__(self, reason: str) -> None:
        self.reason = str(reason)[:128]
        super().__init__(self.reason)


class NotHeard(Exception):
    """A recording that gave no words; ``reason`` is told to the satellite."""

    def __init__(self, reason: str) -> None:
        self.reason = str(reason)[:64]
        super().__init__(self.reason)


class WyomingProtocolError(Exception):
    """Malformed or resource-unbounded Wyoming frame."""


class RoomVoiceContextResolver:
    """Pure room/privacy/target lookup; intentionally has no media driver."""

    def __init__(self, device_registry, *, privacy_provider) -> None:
        if not callable(privacy_provider):
            raise ValueError("privacy_provider must be callable")
        self._registry = device_registry
        self._privacy_provider = privacy_provider

    def resolve(self, principal: SatellitePrincipal) -> VoiceRequestContext:
        if not isinstance(principal, SatellitePrincipal):
            raise RoomContextError("satellite_identity_refused")
        try:
            privacy = self._privacy_provider(principal.room_id)
        except Exception as exc:
            raise RoomContextError("room_privacy_unavailable") from exc
        if not isinstance(privacy, str) or privacy.strip().lower() not in {"normal", "household"}:
            raise RoomContextError("room_privacy_refused")
        try:
            target = self._registry.resolve_room_default(principal.room_id, mode="announce")
        except MediaError as exc:
            raise RoomContextError(exc.reason) from exc
        return VoiceRequestContext(
            principal=principal,
            default_media_target=target.id,
            privacy_context=privacy.strip().lower(),
        )


def encode_event(event: WyomingEvent) -> bytes:
    """Serialize an event to the Wyoming wire format."""
    header: dict = {"type": event.type}
    if event.data:
        header["data"] = event.data
    if event.payload:
        header["payload_length"] = len(event.payload)
    output = (json.dumps(header, ensure_ascii=False) + "\n").encode("utf-8")
    if event.payload:
        output += event.payload
    return output


async def read_event(reader: asyncio.StreamReader) -> Optional[WyomingEvent]:
    """Read one event from a stream reader; None at EOF."""
    try:
        line = await reader.readline()
    except ValueError as exc:                    # longer than the stream reader's own limit
        raise WyomingProtocolError("header_too_large") from exc
    if not line:
        return None
    if len(line) > _MAX_HEADER_BYTES:
        raise WyomingProtocolError("header_too_large")
    try:
        header = json.loads(line.decode("utf-8"))
    except (UnicodeDecodeError, ValueError, RecursionError) as exc:       # the last: nested too deep
        raise WyomingProtocolError("invalid_header") from exc
    if not isinstance(header, dict):
        raise WyomingProtocolError("header_must_be_object")
    event_type = header.get("type", "")
    if not isinstance(event_type, str) or len(event_type) > _MAX_EVENT_TYPE:
        raise WyomingProtocolError("invalid_event_type")
    data = header.get("data")
    if data is None:
        data = {}
    elif not isinstance(data, dict):
        raise WyomingProtocolError("data_must_be_object")
    payload = None
    length = header.get("payload_length")
    if length is not None:
        if isinstance(length, bool) or not isinstance(length, int) or not 0 <= length <= _MAX_PAYLOAD_BYTES:
            raise WyomingProtocolError("invalid_payload_length")
        if length:
            payload = await reader.readexactly(length)
    return WyomingEvent(
        type=event_type,
        data=data,
        payload=payload,
    )


def _info_payload() -> dict:
    return {
        "asr": [],
        "tts": [],
        "handle": [
            {
                "name": "jarvis-hub",
                "description": "Nerva assistant — handles transcripts, returns speech.",
                "installed": True,
                "version": PROTOCOL_VERSION,
                "models": [],
            }
        ],
        "wake": [],
        "intent": [],
    }


_RECORDING_EVENTS = frozenset({"audio-start", "audio-chunk", "audio-stop"})


class _Recording:
    """What a satellite says between ``audio-start`` and ``audio-stop``, up to :data:`MAX_HEARD_BYTES`."""

    def __init__(self, rate: int, width: int, channels: int, refused: str = "") -> None:
        self.rate, self.width, self.channels, self.refused = rate, width, channels, refused
        self._pcm = bytearray()

    @classmethod
    def begin(cls, data: dict) -> _Recording:
        rate, width, channels = (data.get(name) for name in ("rate", "width", "channels"))
        known = (type(rate) is int and 8000 <= rate <= 48000 and width == 2 and channels in (1, 2))
        return cls(rate, 2, channels) if known else cls(16000, 2, 1, refused="unsupported_audio")

    def add(self, payload: bytes | None) -> None:
        if self.refused or not payload:
            return
        if len(self._pcm) + len(payload) > MAX_HEARD_BYTES:
            self.refused = "recording_too_long"
            self._pcm.clear()
        else:
            self._pcm += payload

    def sound(self) -> Sound | None:
        whole = len(self._pcm) - len(self._pcm) % (self.width * self.channels)
        return Sound(bytes(self._pcm[:whole]), self.rate, self.width, self.channels) if whole else None


def _peer_host(writer: asyncio.StreamWriter) -> str:
    try:
        peer = writer.get_extra_info("peername")
    except Exception:
        return ""
    if isinstance(peer, (tuple, list)) and peer:
        return str(peer[0])
    return str(peer or "")


class WyomingServer:
    """Routes legacy Wyoming events or a paired H30 room-aware voice session."""

    def __init__(
        self,
        handler: TextHandler | None,
        *,
        satellite_hub: SatelliteHub | None = None,
        context_resolver: RoomVoiceContextResolver | None = None,
        room_handler: RoomTextHandler | None = None,
        require_authenticated_satellite: bool = False,
        listener: RoomListener | None = None,
        speaker: RoomSpeaker | None = None,
        max_connections: int = 0,
    ) -> None:
        self.handler = handler
        self._listener, self._speaker = listener, speaker
        self._max_connections = max_connections              # 0: as many as come
        self._open: dict[asyncio.StreamWriter, SatellitePrincipal | None] = {}
        self._satellite_hub = satellite_hub
        self._context_resolver = context_resolver
        self._room_handler = room_handler
        self._require_auth = bool(require_authenticated_satellite)
        if self._require_auth and not all((satellite_hub, context_resolver, room_handler)):
            raise ValueError("room-aware Wyoming requires hub, context resolver and handler")

    @classmethod
    def room_aware(
        cls,
        *,
        satellite_hub: SatelliteHub,
        context_resolver: RoomVoiceContextResolver,
        handler: RoomTextHandler,
        enabled: bool | None = None,
        listener: RoomListener | None = None,
        speaker: RoomSpeaker | None = None,
        max_connections: int = 0,
    ) -> WyomingServer:
        """Build the paired rail only after owner opt-in or explicit test enablement."""
        active = room_aware_voice_enabled() if enabled is None else enabled
        if active is not True:
            raise ValueError(f"room-aware voice disabled; set {ROOM_AWARE_VOICE_ENV}=1")
        return cls(
            None,
            satellite_hub=satellite_hub,
            context_resolver=context_resolver,
            room_handler=handler,
            require_authenticated_satellite=True,
            listener=listener,
            speaker=speaker,
            max_connections=max_connections,
        )

    async def dispatch(
        self,
        event: WyomingEvent,
        *,
        context: VoiceRequestContext | None = None,
    ) -> Optional[WyomingEvent]:
        if event.type == "describe":
            return WyomingEvent(type="info", data=_info_payload())
        if event.type == "transcript":
            text = (event.data or {}).get("text", "")
            if not isinstance(text, str) or not text.strip():
                return None
            if self._require_auth and context is None:
                return WyomingEvent("voice-context-refused", {"reason": "authentication_required"})
            if client_config.is_stop_phrase(text):
                return WyomingEvent(type="synthesize", data={"text": ""})     # H532: it ends, and asks nothing
            try:
                if context is not None and self._room_handler is not None:
                    reply = await self._room_handler(text, context)
                elif self.handler is not None:
                    reply = await self.handler(text)
                else:
                    reply = ""
            except Exception as exc:
                logger.warning("wyoming handler error: %s", exc)
                reply = ""
            return WyomingEvent(type="synthesize", data={"text": str(reply)})
        if event.type == "ping":
            return WyomingEvent(type="pong", data=(event.data or {}))
        return None

    def _authenticate(self, event: WyomingEvent, writer) -> dict:
        data = event.data if isinstance(event.data, dict) else {}
        return self._satellite_hub.authenticate(
            satellite_id=data.get("satellite_id"),
            credential=data.get("credential"),
            nonce=data.get("nonce"),
            timestamp=data.get("timestamp"),
            peer=_peer_host(writer),
            transport="wyoming",
        )

    @staticmethod
    async def _write(writer, event: WyomingEvent) -> None:
        writer.write(encode_event(event))
        await asyncio.wait_for(writer.drain(), WRITE_SECONDS)

    def drop(self, satellite_id: str | None = None) -> None:
        """End the open connections of one satellite, or all of them."""
        for writer, principal in list(self._open.items()):
            if satellite_id is None or (principal is not None and principal.satellite_id == satellite_id):
                with suppress(Exception):
                    writer.close()

    async def _next_event(self, reader, principal: SatellitePrincipal | None,
                          auth_until: float) -> Optional[WyomingEvent]:
        if not self._require_auth:
            return await read_event(reader)
        left = auth_until - asyncio.get_running_loop().time() if principal is None else IDLE_SECONDS
        return await asyncio.wait_for(read_event(reader), left)

    async def _context_for(self, principal: SatellitePrincipal | None, writer) -> VoiceRequestContext | None:
        """The room of a satellite that is still paired; None once it has been told why not."""
        if principal is None:
            reason = "authentication_required"
        else:
            validity = self._satellite_hub.validate_principal(principal)
            if validity.get("ok"):
                try:
                    return self._context_resolver.resolve(principal)
                except RoomContextError as exc:
                    reason = exc.reason
            else:
                reason = validity.get("reason", "satellite_identity_refused")
        await self._write(writer, WyomingEvent("voice-context-refused", {"reason": reason}))
        return None

    async def _heard(self, recording: _Recording, writer) -> str:
        """What a paired satellite recorded, as text, told back to it; "" when there is nothing to answer."""
        text, why = "", recording.refused or "no_sound"
        try:
            sound = recording.sound()
            if sound is not None:
                text = (await self._listener(sound)).strip()
        except NotHeard as exc:
            why = exc.reason
        except Exception as exc:
            logger.warning("a satellite's recording could not be read (%s)", type(exc).__name__)
            why = "transcription_failed"
        await self._write(writer, WyomingEvent("transcript", {"text": text, **({} if text else {"reason": why})}))
        return text

    async def _say(self, text: str, context: VoiceRequestContext, writer) -> None:
        """The reply as sound, on the connection the question came in on: the room it was asked in."""
        try:
            spoken = await self._speaker(text, context)
        except Exception as exc:
            logger.warning("a reply for a satellite could not be spoken (%s)", type(exc).__name__)
            spoken = "speech_failed"
        # Making the sound takes a while, and the owner may have unpaired the room meanwhile.
        if not self._satellite_hub.validate_principal(context.principal).get("ok"):
            return
        if isinstance(spoken, str):
            await self._write(writer, WyomingEvent("reply-not-spoken", {"reason": spoken}))
            return
        for number, sound in enumerate(spoken, 1):
            shape = {"rate": sound.rate, "width": sound.width, "channels": sound.channels}
            await self._write(writer, WyomingEvent("audio-start", shape))
            for at in range(0, len(sound.pcm), _CHUNK_BYTES):
                await self._write(writer, WyomingEvent("audio-chunk", shape, sound.pcm[at:at + _CHUNK_BYTES]))
            # A long reply comes in parts: "more" tells the satellite to keep listening for the next.
            await self._write(writer, WyomingEvent("audio-stop", {"more": number < len(spoken)}))

    def _listening_source(self, principal: SatellitePrincipal | None) -> str | None:
        """H222: whose listening state an event may set — an authenticated satellite,
        or (with authentication off) the one anonymous ``satellite``; never an
        unauthenticated peer when authentication is required."""
        if principal is not None:
            return listening.satellite_source(principal.satellite_id)
        return None if self._require_auth else listening.satellite_source(None)

    async def handle_connection(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        if self._max_connections and len(self._open) >= self._max_connections:
            with suppress(Exception):
                writer.close()
            return
        principal: SatellitePrincipal | None = None
        heard: str | None = None                      # H222: the source this connection lit up
        recording: _Recording | None = None
        self._open[writer] = None
        auth_until = asyncio.get_running_loop().time() + AUTH_SECONDS      # whatever it says until then
        try:
            while True:
                event = await self._next_event(reader, principal, auth_until)
                if event is None:
                    break
                if event.type in LISTEN_EVENTS:
                    source = self._listening_source(principal)
                    if source is not None and listening.set_state(source, LISTEN_EVENTS[event.type]):
                        heard = source
                    continue
                if self._require_auth and event.type == "satellite-auth":
                    if principal is not None:
                        result = {"ok": False, "reason": "already_authenticated"}
                    else:
                        result = self._authenticate(event, writer)
                    if not result.get("ok"):
                        await self._write(
                            writer,
                            WyomingEvent(
                                "satellite-auth-refused",
                                {"reason": result.get("reason", "authentication_refused")},
                            ),
                        )
                        continue
                    principal = self._open[writer] = result["principal"]
                    await self._write(
                        writer,
                        WyomingEvent("satellite-auth-ok", {"satellite_id": principal.satellite_id}),
                    )
                    continue

                context = None
                if self._require_auth and self._listener is not None and event.type in _RECORDING_EVENTS:
                    if event.type == "audio-start":
                        recording = _Recording.begin(event.data) if principal is not None else None
                        if principal is None:
                            await self._context_for(None, writer)
                    elif recording is not None and event.type == "audio-chunk":
                        recording.add(event.payload)
                    elif recording is not None:
                        ended, recording = recording, None
                        context = await self._context_for(principal, writer)
                        text = await self._heard(ended, writer) if context is not None else ""
                        if text:
                            event = WyomingEvent("transcript", {"text": text})
                    if event.type != "transcript":
                        continue
                elif self._require_auth and event.type == "transcript":
                    context = await self._context_for(principal, writer)
                    if context is None:
                        continue

                source = self._listening_source(principal) if event.type == "transcript" else None
                if source is not None and listening.set_state(source, "thinking"):
                    heard = source
                try:
                    response = await self.dispatch(event, context=context)
                    if response is not None:
                        await self._write(writer, response)
                        said = response.data.get("text") if response.type == "synthesize" else ""
                        if said and context is not None and self._speaker is not None:
                            await self._say(said, context, writer)
                finally:
                    if source is not None:
                        listening.set_state(source, "off")
        except (asyncio.IncompleteReadError, ConnectionError, TimeoutError, WyomingProtocolError):
            pass
        finally:
            self._open.pop(writer, None)
            if heard is not None:
                listening.set_state(heard, "off")
            with suppress(Exception):
                writer.close()

    async def serve(
        self,
        host: str = "127.0.0.1",
        port: int = 10700,
    ) -> asyncio.AbstractServer:
        server = await asyncio.start_server(self.handle_connection, host, port)
        logger.info("Wyoming server listening on %s:%d", host, port)
        return server
