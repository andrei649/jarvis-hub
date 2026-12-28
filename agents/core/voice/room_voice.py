"""Room satellites (H534): a small computer with a microphone and a loudspeaker in another room asks
Nerva, and the answer is heard there.

The owner switches it on (``voice.wyoming_enabled``) and pairs each satellite: its room, its address and
a key that is shown once. From then on the hub keeps one Wyoming port open for them
(:class:`~agents.core.voice.wyoming.WyomingServer`).

* **No consent, no port.** It listens only while the setting is on, a paired satellite could use it and
  neither the emergency stop nor safe mode is on; it looks every :data:`LOOK_SECONDS`. It listens on this
  computer alone until ``voice.wyoming_host`` names another address of it, a private one.
* **The answer goes back the way the question came**: on the connection of the satellite that asked, as
  text and, where the owner allowed it for that room, as sound. No other device is involved.
* **A room is a room.** Whoever stands there can speak, and everybody there hears the answer, so such a
  turn has a guest's rights and none of the owner's private things (:mod:`agents.core.principal`).
  What asks for an approval waits in the Decision Inbox (the door ``satellite``).
* The room somebody spoke in last is where ``presence:auto`` of the Media Director points, for
  :data:`SPOKEN_SECONDS`.
"""

from __future__ import annotations

import asyncio
import contextlib
import contextvars
import hashlib
import ipaddress
import logging
import re
import secrets
import threading
import time
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

from agents.core.paths import data_path
from agents.core.persistence.json_store import JsonStore
from agents.core.satellite_hub import SatelliteHub, SatellitePairing, SatellitePrincipal
from agents.core.voice.wyoming import (
    NotHeard,
    RoomContextError,
    Sound,
    VoiceRequestContext,
    WyomingServer,
)

logger = logging.getLogger("jarvis.voice.rooms")

TRANSPORT = "wyoming"
CHANNEL = "satellite"
DEFAULT_HOST, DEFAULT_PORT = "127.0.0.1", 10700
LOOK_SECONDS = 2.0
SPOKEN_SECONDS = 600.0
MAX_SATELLITES = 32
MAX_CONNECTIONS = 40
MAX_DAYS = 3650
#: The rate a reply that is not plain samples already is turned into.
SPEECH_RATE = 22_050
_ID = re.compile(r"[a-z0-9][a-z0-9_-]{0,39}")
#: This computer, a home network, and a private overlay such as Tailscale's.
_PRIVATE = tuple(ipaddress.ip_network(net) for net in (
    "127.0.0.0/8", "::1/128", "10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "100.64.0.0/10", "fc00::/7"))

#: Why nobody can reach Nerva from a room now, by :attr:`RoomVoice.state`.
SAYS = {
    "off": "Room satellites are off.",
    "nothing_paired": "Room satellites are on, and no satellite is paired yet, so no port is open.",
    "emergency_stop": "The emergency stop is on, so no satellite is heard until you resume.",
    "safe_mode": "The hub runs in safe mode, which leaves room satellites out.",
    "bad_address": "voice.wyoming_host is no private address of this computer, so no port is open.",
    "port_in_use": "Another program already listens on this address and port, so no port was opened. "
                   "Choose another voice.wyoming_port.",
    "failed": "The port could not be opened. The hub's log says why.",
}


class PairingRefused(ValueError):
    """What is wrong with a request to pair, in one sentence."""


def private_address(value: object) -> str:
    """*value* as a plain private address, or "" for anything else: a name, a public or an open one."""
    try:
        address = ipaddress.ip_address(str(value).strip())
    except ValueError:
        return ""
    mapped = getattr(address, "ipv4_mapped", None)
    address = mapped or address
    return str(address) if any(address in network for network in _PRIVATE) else ""


def host_problem(value: object) -> str | None:
    """Why ``voice.wyoming_host`` cannot be *value*, or None."""
    return None if isinstance(value, str) and private_address(value) else (
        "wyoming_host: expected one address of this computer in your own network, such as 192.168.1.20, or 127.0.0.1")


# ── where somebody spoke last ────────────────────────────────────────────────


class _LastSpoken:
    def __init__(self) -> None:
        self._lock, self._room, self._at = threading.Lock(), "", 0.0

    def note(self, room: str) -> None:
        with self._lock:
            self._room, self._at = room, time.monotonic()

    def room(self) -> str:
        with self._lock:
            return self._room if self._room and time.monotonic() - self._at < SPOKEN_SECONDS else ""

    def forget(self, room: str | None = None) -> None:
        with self._lock:
            if room is None or room == self._room:
                self._room = ""


LAST_SPOKEN = _LastSpoken()
#: Who worked on the answer that this connection is about to say. Not kept by satellite: two questions
#: of one satellite can be on their way at once.
_ANSWERED_BY: contextvars.ContextVar[frozenset[str]] = contextvars.ContextVar("nerva-room-answered-by",
                                                                              default=frozenset())


def spoken_room() -> str:
    """The room somebody asked Nerva something in during the last ten minutes, or ""."""
    return LAST_SPOKEN.room()


# ── the paired satellites ────────────────────────────────────────────────────


class PairedSatellites(JsonStore):
    """Who is paired, on disk: the room, the address, whether answers are said there, the digest of the key."""

    def __init__(self, path: Path | None) -> None:
        self._rows: dict[str, dict] = {}
        super().__init__(path)

    def _serialize(self) -> dict:
        return self._rows

    def _deserialize(self, raw: Any) -> None:
        self._rows = {}
        for key, row in (raw.items() if isinstance(raw, dict) else ()):
            if isinstance(row, dict):
                with contextlib.suppress(TypeError, ValueError, KeyError):
                    _pairing(key, row)                          # one that cannot be read opens nothing
                    self._rows[key] = {**row, "speaks": row.get("speaks") is True}

    def rows(self) -> dict[str, dict]:
        with self._lock:
            return {key: dict(row) for key, row in self._rows.items()}

    def keep(self, satellite_id: str, row: dict | None) -> None:
        """Write one row, or drop it with None; on a failed write nothing has changed."""
        with self._lock:
            before = dict(self._rows)
            if row is None:
                self._rows.pop(satellite_id, None)
            else:
                self._rows[satellite_id] = row
            try:
                self._save()
            except OSError:
                self._rows = before
                raise


def _pairing(satellite_id: str, row: dict) -> SatellitePairing:
    return SatellitePairing(
        satellite_id=satellite_id, room_id=row["room"], credential_digest=row["digest"],
        allowed_peer=row["peer"], allowed_transport=TRANSPORT, expires_at=row["expires_at"], hub_id=row["hub_id"])


# ── the sound of a reply ─────────────────────────────────────────────────────


def samples_of(clip: bytes) -> Sound | None:
    """A spoken clip as plain samples: a wav as it is, anything else through ffmpeg or PyAV. None when
    neither is here or the clip cannot be read."""
    import io
    import wave

    with contextlib.suppress(wave.Error, EOFError), wave.open(io.BytesIO(clip)) as sound:
        if sound.getsampwidth() == 2 and sound.getnchannels() in (1, 2):
            return Sound(sound.readframes(sound.getnframes()), sound.getframerate(), 2, sound.getnchannels())
    from agents.core.channels.audio_container import speech_samples

    pcm = speech_samples(clip, SPEECH_RATE)
    if pcm:
        return Sound(pcm, SPEECH_RATE)
    try:
        import numpy as np

        from agents.core.voice import whisper_audio

        heard = whisper_audio.decode(clip)
        return Sound((np.clip(heard, -1.0, 1.0) * 32767).astype("<i2").tobytes(), whisper_audio.SAMPLE_RATE)
    except Exception as exc:  # noqa: BLE001 — an optional library, or a clip it cannot read
        logger.info("a spoken clip could not be turned into samples (%s)", type(exc).__name__)
        return None


def _wav(sound: Sound) -> bytes:
    import io
    import wave

    out = io.BytesIO()
    with wave.Wave_write(out) as clip:
        clip.setnchannels(sound.channels)
        clip.setsampwidth(sound.width)
        clip.setframerate(sound.rate)
        clip.writeframes(sound.pcm)
    return out.getvalue()


# ── the service ──────────────────────────────────────────────────────────────


class RoomVoice:
    """The hub's port for room satellites: opened, closed and answered here."""

    def __init__(self, hub: SatelliteHub, route: Callable[..., Awaitable[str | None]], *,
                 store: PairedSatellites | None = None, reader: Any = None, speaker: Any = None) -> None:
        self._hub, self._route = hub, route
        self._store = store if store is not None else PairedSatellites(Path(data_path("voice")) / "satellites.json")
        self._reader, self._spoken = reader, speaker
        self._server: asyncio.AbstractServer | None = None
        self._wyoming: WyomingServer | None = None
        self._address: tuple[str, int] | None = None
        self._watching: asyncio.Task | None = None
        self._turn = asyncio.Lock()
        self._answered: dict[str, dict] = {}
        self.state = "off"
        for satellite_id, row in self._store.rows().items():
            hub.pair(_pairing(satellite_id, row))

    # ── pairing ─────────────────────────────────────────────────────────────

    def pair(self, *, satellite_id: str, room: str, peer: str, days: int, speaks: bool) -> str:
        """Pair a satellite, or pair it again; answers its key, which is kept nowhere."""
        from agents.core.install_identity import install_id

        room, address = room.strip(), private_address(peer)
        if not _ID.fullmatch(satellite_id):
            raise PairingRefused("The name takes small letters, digits, - and _, 40 at most.")
        if not room or len(room) > 64 or not room.isprintable():
            raise PairingRefused("Name the room, in 64 letters at most.")
        if not address:
            raise PairingRefused("The satellite's own address in your network is needed, such as 192.168.1.41.")
        if type(days) is not int or not 1 <= days <= MAX_DAYS:
            raise PairingRefused(f"The pairing lasts from 1 to {MAX_DAYS} days.")
        rows = self._store.rows()
        if satellite_id not in rows and len(rows) >= MAX_SATELLITES:
            raise PairingRefused(f"At most {MAX_SATELLITES} satellites can be paired. Unpair one first.")
        owner = install_id()
        if not owner:
            raise PairingRefused("This hub cannot read its own identity, so it cannot pair. Its log says why.")
        key = secrets.token_urlsafe(32)
        row = {"room": room, "peer": address, "speaks": speaks is True, "hub_id": owner,
               "digest": hashlib.sha256(key.encode("utf-8")).hexdigest(),
               "paired_at": time.time(), "expires_at": time.time() + days * 86_400}
        self._store.keep(satellite_id, row)
        self._hub.pair(_pairing(satellite_id, row))
        self._end(satellite_id)
        return key

    def unpair(self, satellite_id: str) -> bool:
        row = self._store.rows().get(satellite_id)
        if row is None:
            return False
        self._hub.unregister(satellite_id)                     # first: whatever the disk does, it is out now
        self._end(satellite_id)
        LAST_SPOKEN.forget(row["room"])
        self._store.keep(satellite_id, None)
        self._answered.pop(satellite_id, None)
        return True

    def is_paired(self, satellite_id: str) -> bool:
        return satellite_id in self._store.rows()

    def _end(self, satellite_id: str) -> None:
        if self._wyoming is not None:
            self._wyoming.drop(satellite_id)

    def satellites(self) -> list[dict]:
        """Each paired satellite for the owner's page: no key and no digest."""
        now = time.time()
        return [{"id": key, "room": row["room"], "address": row["peer"], "speaks": row["speaks"],
                 "expires_at": row["expires_at"], "expired": row["expires_at"] < now,
                 "last": self._answered.get(key)} for key, row in sorted(self._store.rows().items())]

    def says(self) -> str:
        if self.state != "listening" or self._address is None:
            return SAYS.get(self.state, SAYS["failed"])
        host, port = self._address
        only = " Only programs on this computer reach it." if ipaddress.ip_address(host).is_loopback else ""
        return f"Nerva listens for its satellites on {host}, port {port}.{only}"

    # ── open or closed ───────────────────────────────────────────────────────

    def _wanted(self) -> tuple[str, tuple[str, int] | None]:
        """``(state, address)``: the address to listen on, or None with the reason not to."""
        from agents.core import estop, safe_mode
        from agents.core.settings_db import get_value

        if get_value("voice", "wyoming_enabled", False) is not True:
            return "off", None
        if safe_mode.enabled():
            return "safe_mode", None
        if estop.is_engaged():
            return "emergency_stop", None
        now = time.time()
        if not any(row["expires_at"] >= now for row in self._store.rows().values()):
            return "nothing_paired", None
        host, port = private_address(get_value("voice", "wyoming_host", DEFAULT_HOST)), get_value(
            "voice", "wyoming_port", DEFAULT_PORT)
        if not host or type(port) is not int or not 1 <= port <= 65_535:
            return "bad_address", None
        return "listening", (host, port)

    async def look(self) -> None:
        """Open, move or close the port so that it is as the settings say now."""
        async with self._turn:
            state, address = await asyncio.to_thread(self._wanted)
            if address is not None and address == self._address and self._server is not None:
                return
            await self._close()
            if address is not None:
                state = await self._listen(address)
            if state != self.state:
                self.state = state
                logger.info("Room satellites: %s", self.says())

    async def _listen(self, address: tuple[str, int]) -> str:
        wyoming = WyomingServer.room_aware(
            satellite_hub=self._hub, context_resolver=self, handler=self._answer, enabled=True,
            listener=self._hear, speaker=self._speak, max_connections=MAX_CONNECTIONS)
        try:
            self._server = await wyoming.serve(*address)
        except OSError as exc:
            import errno

            if self.state not in ("port_in_use", "bad_address", "failed"):    # said once, not every two seconds
                logger.warning("Room satellites: no port was opened: %s", exc)
            return {errno.EADDRINUSE: "port_in_use", errno.EADDRNOTAVAIL: "bad_address"}.get(exc.errno, "failed")
        self._wyoming, self._address = wyoming, address
        return "listening"

    async def _close(self) -> None:
        server, wyoming = self._server, self._wyoming
        self._server = self._wyoming = self._address = None
        if server is not None:
            server.close()
        if wyoming is not None:
            wyoming.drop()

    def start(self) -> None:
        self._watching = asyncio.create_task(self._watch(), name="room-satellites")

    async def _watch(self) -> None:
        while True:
            try:
                await self.look()
            except Exception:  # noqa: BLE001 — the next look tries again; a port left open would be worse than closed
                logger.exception("Room satellites could not be looked after; the port is closed")
                await self._close()
                self.state = "failed"
            await asyncio.sleep(LOOK_SECONDS)

    async def stop(self) -> None:
        if self._watching is not None:
            self._watching.cancel()
            await asyncio.wait({self._watching})
            self._watching = None
        await self._close()
        self.state = "off"

    # ── one question ─────────────────────────────────────────────────────────

    def resolve(self, principal: SatellitePrincipal) -> VoiceRequestContext:
        """The room of a paired satellite, as :class:`~.wyoming.RoomVoiceContextResolver` answers it. The
        satellite is its own loudspeaker, so no media device is looked up."""
        row = self._store.rows().get(principal.satellite_id)
        if row is None or row["room"] != principal.room_id:
            raise RoomContextError("pairing_revoked")
        return VoiceRequestContext(principal, "", "household" if row["speaks"] else "text_only")

    async def _hear(self, sound: Sound) -> str:
        from agents.core.settings_db import get_value

        if self._reader is None:
            from agents.core.channels.inbound_voice import InboundVoiceReader

            self._reader = InboundVoiceReader()
        heard = await self._reader(_wav(sound), language=str(get_value("voice", "stt_language", "ro") or "ro"))
        if not heard.ok:
            raise NotHeard(heard.reason)
        return heard.text

    async def _answer(self, text: str, context: VoiceRequestContext) -> str:
        from agents.core.channels.outbound_safety import FAILED_TURN_REPLY
        from agents.core.turn_outcome import open_turn_outcome, reset_turn_outcome

        who = context.principal
        LAST_SPOKEN.note(who.room_id)
        outcome, token = open_turn_outcome()
        try:
            reply = await self._route(text, channel=CHANNEL, client_id=who.satellite_id)
        finally:
            reset_turn_outcome(token)
        _ANSWERED_BY.set(outcome.agents())
        self._answered[who.satellite_id] = {"at": time.time(), "said": ""}
        return FAILED_TURN_REPLY if reply is None else reply

    async def _speak(self, text: str, context: VoiceRequestContext) -> list[Sound] | str:
        """The reply as sound for the satellite that asked, or why it stays text."""
        said = await self._sound(text, context)
        if self.is_paired(context.principal.satellite_id):
            self._answered[context.principal.satellite_id] = {
                "at": time.time(), "said": said if isinstance(said, str) else "spoken"}
        return said

    async def _sound(self, text: str, context: VoiceRequestContext) -> list[Sound] | str:
        from agents.core.llm.hybrid_router import LOCAL_ONLY_AGENTS
        from agents.core.settings_db import get_value
        from agents.core.voice import local_providers

        if context.privacy_context != "household":
            return "text_only_room"
        if LOCAL_ONLY_AGENTS & _ANSWERED_BY.get() and not await asyncio.to_thread(local_providers.local_only):
            return "private_agent_needs_a_local_voice"          # its words would go to a speech service
        if self._spoken is None:
            from agents.core.channels.spoken_reply import SpokenReply

            self._spoken = SpokenReply()
        reading = await self._spoken.speech(text, lang=str(get_value("voice", "stt_language", "ro") or "ro"))
        if not reading.parts:
            return reading.reason or "speech_failed"
        sounds = [await asyncio.to_thread(samples_of, part.data) for part in reading.parts]
        whole = [sound for sound in sounds if sound is not None]
        return whole if len(whole) == len(sounds) else "voice_needs_ffmpeg"


__all__ = [
    "CHANNEL", "LAST_SPOKEN", "PairedSatellites", "PairingRefused", "RoomVoice", "SAYS", "host_problem",
    "private_address", "samples_of", "spoken_room",
]
