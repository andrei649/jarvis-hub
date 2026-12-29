"""
spotify_plugin.py — Spotify control plugin with OAuth refresh.

Playback control and playlist management for Jerome.
Uses the Spotify Web API with OAuth token.
"""

import logging
from typing import Optional

import httpx

from .. import estop
from ..connector_failures import (
    ACTION_DENIED,
    OTHER,
    ConnectorRefused,
    clear_failures,
    connector_io,
    describe,
    log_failure,
)
from ..http_client import PluginHTTPClient
from ..secret_refs import Configured
from .oauth import (
    SPOTIFY_RENEWAL,
    NotAuthenticated,
    follow_spotify_sign_in,
    load_token,
    may_ask_again,
    record,
    refresh_spotify_token,
    renew_spotify,
)
from ..resilience import resilient_call

logger = logging.getLogger("jarvis.plugins.spotify")

#: The refusals of Spotify that have their own way out: the HTTP status, what its error says
#: (lower case), a name, the class and what the owner does now.
_OWN_REASONS = (
    (404, ("no_active_device", "no active device", "device not found"), "no_active_device", OTHER,
     "No Spotify device is active. Open Spotify on a phone or computer, play something there for a "
     "second, then ask again."),
    (403, ("premium",), "premium_required", ACTION_DENIED,
     "Spotify lets other apps control playback only for a Premium account."),
    (403, ("not registered", "developer dashboard"), "not_registered", ACTION_DENIED,
     "This Spotify account is not a user of your Spotify app. Add it in the Spotify developer "
     "dashboard, under User Management."),
    (403, ("restriction violated",), "not_possible_now", ACTION_DENIED,
     "Spotify does not allow that now: it may be paused already, or nothing may follow this track."),
)
_STOPPED = "The emergency stop is on, so Spotify was not asked. Resume first, then ask again."


class SpotifyRefused(ConnectorRefused):
    """A refusal from :data:`_OWN_REASONS`; :meth:`public` names it in ``reason``."""

    reason = ""

    def public(self) -> dict:
        return {**super().public(), "reason": self.reason}


def _own_refusal(resp) -> Optional[SpotifyRefused]:
    if resp.status_code not in (403, 404):
        return None
    said = resp.text[:4096].lower()
    for status, words, reason, failure_class, sentence in _OWN_REASONS:
        if status == resp.status_code and any(word in said for word in words):
            refused = SpotifyRefused(failure_class, service="spotify", status=status, next_step=sentence)
            refused.reason = reason
            return refused
    return None


class SpotifyPlugin:
    # H272: written as a reference to a stored secret, it is read there at each use.
    access_token = Configured(env="SPOTIFY_ACCESS_TOKEN")
    refresh_token = Configured(env="SPOTIFY_REFRESH_TOKEN")
    client_id = Configured(env="SPOTIFY_CLIENT_ID")
    client_secret = Configured(env="SPOTIFY_CLIENT_SECRET")

    # What follow_spotify_sign_in took from the stored sign-in, and when.
    from_sign_in = ""
    sign_in_mark: Optional[tuple] = None
    #: How many requests this copy sent to Spotify's player and catalogue.
    player_requests = 0

    def __init__(self, access_token: str = "", refresh_token: str = "",  # nosec B107 - empty is "not given"
                 client_id: str = "", client_secret: str = ""):
        self.access_token = access_token
        self.refresh_token = refresh_token
        self.client_id = client_id
        self.client_secret = client_secret
        self.api_base = "https://api.spotify.com/v1"
        self.client = PluginHTTPClient.for_plugin("spotify")

    @property
    def configured(self) -> bool:
        """Whether playback calls have a usable token or refresh path."""
        return bool(
            self.access_token
            or (self.refresh_token and self.client_id and self.client_secret)
        )

    def _headers(self) -> dict:
        return {"Authorization": f"Bearer {self.access_token}"}

    async def connected(self) -> bool:
        """Take up the stored sign-in, or renew with what ``.env`` gives; False without either."""
        if follow_spotify_sign_in(self):
            logger.info("Spotify: using the stored sign-in")
        return bool(self.access_token) or await self._renew()

    async def _renew(self) -> bool:
        """Take the next sign-in that can work, after Spotify refused the one held or when none
        is. Where that one came from is asked first: a value in ``.env`` goes before the stored
        sign-in, and a dead one does not stand in its way."""
        ways = [self._renew_given, self._renew_stored]
        if self.access_token and self.access_token == self.from_sign_in:
            ways.reverse()
        for way in ways:
            renewed = await way()
            if renewed:
                self.access_token = renewed
                return True
        return False

    async def _renew_stored(self) -> Optional[str]:
        data = load_token("spotify") or {}
        stored = "" if data.get("_unreadable") else data.get("access_token") or ""
        if stored and stored == self.access_token:
            stored = await refresh_spotify_token()
        if stored:                     # one that differs was renewed by another copy, or never tried
            self.from_sign_in = stored
        return stored or None

    async def _renew_given(self) -> Optional[str]:
        data = load_token("spotify") or {}
        if not self.refresh_token or self.refresh_token == data.get("refresh_token"):
            return None
        renewed = await renew_spotify(self.refresh_token)
        if not renewed:
            return None
        # Kept here only: the stored sign-in is the one made in the HUD.
        self.refresh_token = renewed.get("refresh_token") or self.refresh_token
        await record("account sign-in renewed: spotify (given in the environment)", "account_renewed")
        return renewed["access_token"]

    async def _request(self, method: str, path: str, **kwargs) -> dict:
        """The answer of a read, ``{}`` when there is none; a change answers ``{}``. Raises
        :class:`ConnectorFailure` when Spotify did not do it, :class:`NotAuthenticated` without a
        sign-in. Under the emergency stop no change is sent."""
        if method != "GET" and estop.is_engaged():
            refused = SpotifyRefused(ACTION_DENIED, service="spotify", next_step=_STOPPED)
            refused.reason = "emergency_stop"
            raise refused
        try:
            if not await self.connected():
                raise NotAuthenticated("Spotify is not connected: connect it in Connect, OAuth sign-ins")
            with connector_io():
                resp = await self._do_request(method, path, **kwargs)
            data = resp.json() if method == "GET" and resp.status_code != 204 else {}
            if not isinstance(data, dict):
                raise ValueError("not an object")
        except NotAuthenticated:
            raise
        except Exception as exc:  # noqa: BLE001 - every fault becomes a class (D24)
            fault = httpx.DecodingError("unreadable") if isinstance(exc, ValueError) else exc
            failure = describe(fault, service="spotify", renew=SPOTIFY_RENEWAL, writes=method != "GET")
            log_failure(logger, failure)
            raise failure from None
        clear_failures("spotify")
        return data

    @resilient_call(
        max_retries=2,
        timeout=15.0,
        backoff_base=1.0,
        backoff_max=3.0,
        circuit_breaker_key="plugin:spotify",
        circuit_breaker_threshold=3,
        metrics_agent_id="spotify",
        metrics_backend="spotify-api",
        final=(ConnectorRefused,),
        may_repeat=may_ask_again,
    )
    async def _do_request(self, method: str, path: str, **kwargs):
        # A dead value in .env, then a stored sign-in that has ended, then the renewed one.
        for last in (False, False, True):
            self.player_requests += 1
            resp = await self.client.request(method, f"{self.api_base}{path}", headers=self._headers(), **kwargs)
            if resp.status_code != 401 or last or not await self._renew():
                break
        refused = _own_refusal(resp)
        if refused:
            raise refused
        try:
            resp.raise_for_status()
        except httpx.HTTPStatusError as exc:
            raise describe(exc, service="spotify", renew=SPOTIFY_RENEWAL, writes=method != "GET") from None
        return resp

    async def get_playback(self) -> dict:
        """What the active device plays: ``track`` is empty when nothing is, or when Spotify does
        not name it (``is_playing`` tells which)."""
        data = await self._request("GET", "/me/player", params={"additional_types": "track,episode"})
        item = data.get("item") or {}
        artists = [a.get("name") or "" for a in item.get("artists") or []] or [(item.get("show") or {}).get("name") or ""]
        return {
            "is_playing": bool(data.get("is_playing")),
            "device": (data.get("device") or {}).get("name"),
            "device_id": (data.get("device") or {}).get("id") or "",
            "track": item.get("name") or "",
            "artist": ", ".join(name for name in artists if name),
            "progress_ms": data.get("progress_ms") or 0,
            "duration_ms": item.get("duration_ms") or 0,
        }

    async def play(self, device_id: str = "", context_uri: str = "") -> bool:
        """Play what the address *context_uri* names, or go on with what was playing. Spotify takes
        an album, an artist or a playlist as a context, and a track or an episode only in a list."""
        body: dict = {}
        if context_uri.startswith(("spotify:track:", "spotify:episode:")):
            body["uris"] = [context_uri]
        elif context_uri:
            body["context_uri"] = context_uri
        await self._request("PUT", "/me/player/play", params={"device_id": device_id} if device_id else {}, json=body)
        return True

    async def pause(self, device_id: str = "") -> bool:
        await self._request("PUT", "/me/player/pause", params={"device_id": device_id} if device_id else {})
        return True

    async def next_track(self) -> bool:
        await self._request("POST", "/me/player/next")
        return True

    async def search(self, query: str, limit: int = 5, kind: str = "track") -> list[dict]:
        """The best matches of one *kind*: ``track``, ``album`` or ``playlist``."""
        data = await self._request("GET", "/search", params={"q": query, "type": kind, "limit": limit})
        # Spotify leaves an empty place in the list for a result it does not show.
        found = [item for item in (data.get(f"{kind}s") or {}).get("items") or [] if item and item.get("uri")]
        return [
            {
                "name": item.get("name") or "",
                "artist": ", ".join(a.get("name") or "" for a in item.get("artists") or []),
                "uri": item["uri"],
                "duration_ms": item.get("duration_ms") or 0,
            }
            for item in found
        ]

    async def get_devices(self) -> list[dict]:
        return (await self._request("GET", "/me/player/devices")).get("devices") or []

    async def close(self):
        await self.client.close()
