"""Spotify's own side for tests: it signs in, renews, and answers search and player requests in
the shapes the Web API returns. Nothing leaves this process."""
import asyncio
import json
from types import SimpleNamespace
from urllib.parse import parse_qs

import httpx

from agents.core import connector_failures, http_client, resilience
from agents.core.plugins import oauth
from tests.google_side import fresh_flows

TRACK = {"type": "track", "name": "Weightless", "uri": "spotify:track:1", "duration_ms": 480000,
         "artists": [{"name": "Marconi Union"}]}
NO_DEVICE = httpx.Response(404, json={"error": {
    "status": 404, "message": "Player command failed: No active device found", "reason": "NO_ACTIVE_DEVICE"}})
NO_PREMIUM = httpx.Response(403, json={"error": {
    "status": 403, "message": "Player command failed: Premium required", "reason": "PREMIUM_REQUIRED"}})


def refusal(status, message, reason="UNKNOWN"):
    return httpx.Response(status, json={"error": {"status": status, "message": message, "reason": reason}})


class SpotifySide:
    def __init__(self):
        self.good = set()                       # access values it accepts now
        self.renews = {"rt-hud", "rt-env"}      # renewal values it accepts
        self.minted = 0
        self.down = None                        # an httpx error, or an answer, for every sign-in request
        self.answer = None                      # an answer, or an httpx error, for every player request
        self.playing = None                     # what /me/player answers; None: nothing (204)
        self.devices = []                       # with one in it, the player keeps its own state
        self.deaf = False                       # it takes requests, and the device does nothing
        self.found = {"track": [TRACK],
                      "album": [None, {"type": "album", "name": "Rumours", "uri": "spotify:album:2",
                                       "artists": [{"name": "Fleetwood Mac"}]}],
                      "playlist": [None, {"type": "playlist", "name": "Deep Focus", "uri": "spotify:playlist:3",
                                          "owner": {"display_name": "Spotify"}}]}
        self.asked = []                         # (host, method, path, access value)
        self.sent = []                          # the body of each play request
        self.searched = []                      # (q, type)
        self.renewed_with = []

    def mint(self):
        self.minted += 1
        value = f"at-{self.minted}"
        self.good.add(value)
        return {"access_token": value, "token_type": "Bearer", "expires_in": 3600}

    def __call__(self, request):
        host, path = request.headers["host"], request.url.path
        bearer = request.headers.get("authorization", "").removeprefix("Bearer ")
        self.asked.append((host, request.method, path, bearer))
        if host == "accounts.spotify.com":
            if isinstance(self.down, Exception):
                raise self.down
            if self.down is not None:
                return self.down
            form = {k: v[0] for k, v in parse_qs(request.content.decode()).items()}
            if form["grant_type"] == "authorization_code":
                return httpx.Response(200, json={**self.mint(), "refresh_token": "rt-hud"})
            self.renewed_with.append(form["refresh_token"])
            if form["refresh_token"] not in self.renews:
                return httpx.Response(400, json={"error": "invalid_grant"})
            return httpx.Response(200, json=self.mint())
        assert host == "api.spotify.com"
        if bearer not in self.good:
            return httpx.Response(401, json={"error": {"status": 401, "message": "The access token expired"}})
        if isinstance(self.answer, Exception):
            raise self.answer
        if self.answer is not None:
            return self.answer
        if path == "/v1/search":
            kind = request.url.params["type"]
            self.searched.append((request.url.params["q"], kind))
            return httpx.Response(200, json={f"{kind}s": {"items": self.found[kind]}})
        if self.devices:
            return self._room(request, path.removeprefix("/v1/me/player"))
        if path == "/v1/me/player" and request.method == "GET":
            return httpx.Response(200, json=self.playing) if self.playing else httpx.Response(204)
        if path == "/v1/me/player/play":
            self.sent.append(json.loads(request.content or b"{}"))
        return httpx.Response(204)

    def _room(self, request, what):
        """The devices of a room: a play starts the named one, and its position moves on."""
        if what == "/devices":
            return httpx.Response(200, json={"devices": self.devices})
        if request.method == "GET":
            if self.playing is None:
                return httpx.Response(204)
            if self.playing["is_playing"] and not self.playing.get("frozen"):
                self.playing["progress_ms"] += 400
            return httpx.Response(200, json=self.playing)
        chosen = request.url.params.get("device_id") or ((self.playing or {}).get("device") or {}).get("id")
        device = next((row for row in self.devices if row["id"] == chosen), None)
        if device is None:
            return NO_DEVICE
        if what == "/play":
            self.sent.append(json.loads(request.content or b"{}"))
        if not self.deaf:
            self.playing = {"is_playing": what == "/play", "device": device, "item": TRACK, "progress_ms": 0,
                            "currently_playing_type": "track"}
        return httpx.Response(204)

    def player(self):
        """The player commands it carried out or refused, in order."""
        return [(method, path.rsplit("/", 1)[1]) for host, method, path, _ in self.asked
                if "/me/player/" in path]


def connect_fake_spotify(monkeypatch, tmp_path) -> SpotifySide:
    """An empty sign-in folder, nothing in the environment but the owner's app, and
    :class:`SpotifySide` behind the hub's own http client."""
    from cryptography.fernet import Fernet

    side = SpotifySide()
    monkeypatch.setattr(oauth, "TOKEN_DIR", tmp_path)
    monkeypatch.setattr(oauth, "_fernet", Fernet(Fernet.generate_key()))
    fresh_flows(monkeypatch)
    for name, value in (("SPOTIFY_ACCESS_TOKEN", ""), ("SPOTIFY_REFRESH_TOKEN", ""),
                        ("SPOTIFY_CLIENT_ID", "the-app"), ("SPOTIFY_CLIENT_SECRET", "the-app-key")):
        monkeypatch.setenv(name, value)
    for name in ("GOOGLE_CLIENT_ID", "GOOGLE_CLIENT_SECRET", "SPOTIFY_CLIENT_ID", "SPOTIFY_CLIENT_SECRET"):
        monkeypatch.setattr(oauth, name, getattr(oauth, name))
    oauth.init_from_env()
    monkeypatch.setattr(resilience, "_circuit_breakers", {})
    monkeypatch.setattr(connector_failures, "_reported", set())

    async def at_once(_seconds):
        return None

    monkeypatch.setattr(resilience, "asyncio", SimpleNamespace(
        wait_for=asyncio.wait_for, TimeoutError=asyncio.TimeoutError, sleep=at_once))
    monkeypatch.setitem(http_client._clients, "spotify", http_client.PluginHTTPClient(
        "spotify", resolver=lambda host, mode="public": (["93.184.216.34"], None),
        transport_factory=lambda _target: httpx.MockTransport(side)))
    return side
