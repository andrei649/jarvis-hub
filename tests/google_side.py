"""Google's own side for tests: it signs in, renews, and answers mail and calendar requests
only for a sign-in that carries the permission. Nothing leaves this process."""
import asyncio
import base64
import hashlib
import json
from datetime import datetime, timedelta
from types import SimpleNamespace
from urllib.parse import parse_qs, urlencode, urlsplit

import httpx

from agents.core import connector_failures, http_client, resilience
from agents.core.plugins import oauth

MAIL, CALENDAR = oauth.GOOGLE_SCOPES["gmail"], oauth.GOOGLE_SCOPES["calendar"]
BOTH = f"{MAIL} {CALENDAR}"


class GoogleSide:
    def __init__(self):
        self.scopes = {}            # access value -> what it may do
        self.granted = BOTH         # what the owner ticks at the next sign-in
        self.down = None            # an httpx error, or an answer, for every sign-in request
        self.events, self.mails, self.made, self.asked = [], [], [], []
        self.answer = None          # an answer for every calendar request
        self.approved = {}          # code -> the page it was given on, until it is redeemed
        self.revoked = []           # what the hub asked it to end
        self.dead = set()           # renewal values it no longer takes
        self.on_answer = None       # called while it answers a sign-in request

    def mint(self, scope):
        value = f"at-{len(self.scopes) + 1}"
        self.scopes[value] = scope
        return {"access_token": value, "refresh_token": f"rt {scope}", "scope": scope, "expires_in": 3599}

    def approve(self, page):
        """The owner presses "allow" on *page*; the address the browser is sent back to."""
        asked, code = asked_of(page), f"code-{len(self.approved) + 1}"
        self.approved[code] = asked
        return f"{asked['redirect_uri']}?{urlencode({'code': code, 'state': asked['state']})}"

    def _redeems(self, form) -> bool:
        """The code is good once, for the app, the address and the PKCE verifier of its page."""
        asked = self.approved.pop(form["code"], None)
        return asked is not None and (form["client_id"], form["redirect_uri"]) == (
            asked["client_id"], asked["redirect_uri"]) and asked["code_challenge_method"] == "S256" and asked[
            "code_challenge"] == base64.urlsafe_b64encode(
                hashlib.sha256(form["code_verifier"].encode()).digest()).rstrip(b"=").decode()

    def expire(self):
        self.scopes = {f"ended-{k}": v for k, v in self.scopes.items()}

    def __call__(self, request):
        host, path = request.headers["host"], request.url.path
        self.asked.append((host, request.method, path, request.headers.get("authorization", "").removeprefix("Bearer ")))
        if host == "oauth2.googleapis.com":
            if isinstance(self.down, Exception):
                raise self.down
            if self.down is not None:
                return self.down
            if self.on_answer is not None:
                self.on_answer()
            form = {k: v[0] for k, v in parse_qs(request.content.decode()).items()}
            if path == "/revoke":
                self.revoked.append(form["token"])
                self.dead.add(form["token"])
                self.expire()
                return httpx.Response(200)
            if form["grant_type"] == "refresh_token":
                if form["refresh_token"] in self.dead:
                    return httpx.Response(400, json={"error": "invalid_grant"})
                return httpx.Response(200, json=self.mint(form["refresh_token"].removeprefix("rt ")))
            if form["code"].startswith("code-") and not self._redeems(form):
                return httpx.Response(400, json={"error": "invalid_grant"})
            self.dead.clear()
            return httpx.Response(200, json=self.mint(self.granted))
        scope = self.scopes.get(self.asked[-1][3])
        needed = CALENDAR if "/calendar/" in path else MAIL
        if scope is None:
            return httpx.Response(401, json={"error": {"code": 401, "errors": [{"reason": "authError"}]}})
        if needed not in scope.split():
            return httpx.Response(403, json={"error": {"code": 403, "message": "Insufficient Permission",
                                                       "errors": [{"reason": "insufficientPermissions"}]}})
        if needed == CALENDAR:
            if self.answer is not None:
                return self.answer
            if request.method == "POST":
                self.made.append(json.loads(request.content))
                return httpx.Response(200, json={"id": "made-1"})
            return httpx.Response(200, json={"items": self.events})
        if path.endswith("/messages"):
            return httpx.Response(200, json={"messages": [{"id": m["id"]} for m in self.mails]})
        mail = next(m for m in self.mails if path.endswith(m["id"]))
        return httpx.Response(200, json={"snippet": "", "payload": {"headers": [
            {"name": name, "value": mail[name]} for name in ("From", "Subject")]}})

    def used(self, *, host="www.googleapis.com"):
        """The access value of each request to *host*, in order."""
        return [bearer for name, _method, _path, bearer in self.asked if name == host]


def connect_fake_google(monkeypatch, tmp_path) -> GoogleSide:
    """An empty sign-in folder, no token in the environment, the owner's app set, and
    :class:`GoogleSide` behind the hub's own http clients."""
    from cryptography.fernet import Fernet

    side = GoogleSide()
    monkeypatch.setattr(oauth, "TOKEN_DIR", tmp_path)
    monkeypatch.setattr(oauth, "_fernet", Fernet(Fernet.generate_key()))
    fresh_flows(monkeypatch)
    for name, value in (("GMAIL_ACCESS_TOKEN", ""), ("GOOGLE_CALENDAR_TOKEN", ""),
                        ("GOOGLE_CLIENT_ID", "the-app"), ("GOOGLE_CLIENT_SECRET", "the-app-key")):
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
    for name in ("gmail", "google-calendar"):
        monkeypatch.setitem(http_client._clients, name, http_client.PluginHTTPClient(
            name, resolver=lambda host, mode="public": (["93.184.216.34"], None),
            transport_factory=lambda _target: httpx.MockTransport(side)))
    return side


def event(title: str, start: datetime, minutes: int = 60, *, all_day: bool = False) -> dict:
    """One event as the calendar API returns it."""
    if all_day:
        return {"summary": title, "start": {"date": start.date().isoformat()},
                "end": {"date": (start.date() + timedelta(days=1)).isoformat()}}
    return {"summary": title, "start": {"dateTime": start.isoformat()},
            "end": {"dateTime": (start + timedelta(minutes=minutes)).isoformat()}}


#: The hub as the browser on its own computer sees it, on a port that is not the usual one.
HUB = "http://127.0.0.1:8099"


def fresh_flows(monkeypatch) -> None:
    for name in ("_flows", "_outcomes", "_changes", "_removals"):
        monkeypatch.setattr(oauth, name, {})


def connect(client, service: str, **kwargs):
    """The owner presses connect; the hub's answer."""
    return client.post(f"{HUB}/api/oauth/{service}/connect", json={}, **kwargs)


def provider_page(client, service: str, **kwargs) -> str:
    """The provider's page the owner's browser is sent to, once it was marked by the hub."""
    started = connect(client, service, **kwargs)
    assert started.status_code == 200, started.text
    opened = client.get(started.json()["url"], follow_redirects=False)
    assert opened.status_code == 303, opened.text
    return opened.headers["location"]


def come_back(client, page: str, **more):
    """The browser returns from *page* as the owner approved there."""
    return client.get(asked_of(page)["redirect_uri"], params={"code": "c", "state": state_of(page), **more})


def asked_of(page: str) -> dict:
    return {key: value[0] for key, value in parse_qs(urlsplit(page).query).items()}


def state_of(page: str) -> str:
    return asked_of(page)["state"]
