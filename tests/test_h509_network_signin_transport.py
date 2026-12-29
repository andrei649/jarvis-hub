"""H509 — an insecure network sign-in is refused on every way a browser reaches the hub,
and the sign-in flags each browser session is shown match what that browser can do.

``GET /api/auth/session`` tells the HUD, browser by browser, whether the owner may sign
in from here (``sign_in_available``) and, when the transport rules a session cookie out,
why (``reason: https_required``). ``POST /api/auth/login`` must then do exactly that. The
transport rule: a session cookie is issued and honoured over HTTPS (directly or through
a TLS proxy listed in ``JARVIS_TRUSTED_PROXIES``), for a browser on the hub's own
machine, or anywhere once the owner sets ``JARVIS_ALLOW_INSECURE_SIGNIN=1``. Over plain
HTTP a browser sends a cookie to every port of the host, so any other service there
could read and replay it.

The way in that ``tests/test_g13_browser_signin.py`` does not reach: a local forwarder
that adds no forwarding headers (an SSH or ``socat`` port forward, Windows ``netsh
interface portproxy``) relays every network browser from ``127.0.0.1``. What gives it
away is the address the browser opened: the hub's LAN address or a listed name, not a
loopback name. Such a browser gets the network rules — HTTPS or the opt-in, for sign-in
and for cookie use — and its failed sign-ins count hub-wide, because all of its browsers
share one address and a per-address lockout would let any of them lock the owner out.

The name is the ``Host`` the client sends, so the rule needs both halves: a browser on
the hub's own machine also arrives from a loopback address. A client elsewhere on the
network that sends ``localhost`` or ``127.0.0.1`` (no browser there does; it resolves
those names to its own device) keeps the network rules for sign-in, cookie use and the
per-address throttle. What the ``Host`` cannot expose is a client behind such a forwarder
that sends a loopback name itself: browsers send the name they opened, so this covers
them, while any other client relayed that way is still treated as on this machine.

The admin header keeps working on every way in, so the transport rule never locks the
owner out: a token typed into the HUD still authenticates each request.
"""
import functools
import sys
from pathlib import Path
from typing import NamedTuple

import pytest
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient

repo_root = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(repo_root))
sys.path.insert(0, str(repo_root / "agents"))

from agents import web  # noqa: E402
from agents.core.routers import browser_auth  # noqa: E402
from agents.core.security import browser_session as bs  # noqa: E402
from agents.core.security import token_store as ts  # noqa: E402

OWNER = "synthetic-h509-owner-secret-" + "x" * 32
BOX = "192.168.1.5"                       # the hub's LAN address
LISTED = "nerva.home.arpa"                # a name the owner listed in JARVIS_ALLOWED_HOSTS
PROFILE = "nerva-" + "0" * 32 + ".localhost"   # the per-profile origin the HUD may use
PHONE = ("192.168.1.50", 50000)           # the owner's phone on the LAN
LAPTOP = ("192.168.1.51", 50000)
STRANGER = ("192.168.1.52", 50000)
LOOPBACK = ("127.0.0.1", 50000)           # this machine — or whatever a local forwarder relays
LOOPBACK6 = ("::1", 50000)
UNLISTED_PROXY = ("10.0.0.9", 50000)      # a proxy nobody put in JARVIS_TRUSTED_PROXIES
SAME_ORIGIN = {"Sec-Fetch-Site": "same-origin"}   # what a browser sends on the HUD's fetches


class Arrival(NamedTuple):
    """One way a browser — or, for the last two, another client — reaches the hub."""

    name: str
    client: tuple[str, int]   # the socket peer the hub sees
    base: str                 # the socket scheme and the Host the browser opened
    origin: str               # the browser's origin, as the hub works it out
    forwarded: dict           # headers a proxy on the way adds
    secure: bool              # a session cookie is allowed here without the opt-in


THIS_MACHINE = Arrival("this machine by 127.0.0.1", LOOPBACK, "http://127.0.0.1:8080",
                       "http://127.0.0.1:8080", {}, True)
LAN_HTTP = Arrival("LAN over plain HTTP", PHONE, f"http://{BOX}:8080",
                   f"http://{BOX}:8080", {}, False)
LAN_HTTPS = Arrival("LAN over HTTPS", PHONE, f"https://{BOX}:8443",
                    f"https://{BOX}:8443", {}, True)
FORWARDED_TO_LAN = Arrival("local forwarder, LAN address", LOOPBACK, f"http://{BOX}:8080",
                           f"http://{BOX}:8080", {}, False)
FORWARDED_TO_NAME = Arrival("local forwarder, listed name", LOOPBACK, f"http://{LISTED}:8080",
                            f"http://{LISTED}:8080", {}, False)
# A peer on the LAN that sends a loopback name as its Host. The Host guard accepts a
# loopback name from any peer, so only the loopback-peer half of the rule keeps it on the
# network rules.
CLAIMS_LOCALHOST = Arrival("network peer sending Host localhost", PHONE,
                           "http://localhost:8080", "http://localhost:8080", {}, False)
CLAIMS_LOOPBACK_IP = Arrival("network peer sending Host 127.0.0.1", PHONE,
                             "http://127.0.0.1:8080", "http://127.0.0.1:8080", {}, False)

ARRIVALS = (
    THIS_MACHINE,
    Arrival("this machine by localhost", LOOPBACK, "http://localhost:8080",
            "http://localhost:8080", {}, True),
    Arrival("this machine by [::1]", LOOPBACK6, "http://[::1]:8080",
            "http://[::1]:8080", {}, True),
    Arrival("this machine by its profile name", LOOPBACK, f"http://{PROFILE}:8080",
            f"http://{PROFILE}:8080", {}, True),
    LAN_HTTP,
    LAN_HTTPS,
    Arrival("listed TLS proxy", LOOPBACK, f"http://{LISTED}", f"https://{LISTED}",
            {"X-Forwarded-For": PHONE[0], "X-Forwarded-Proto": "https"}, True),
    Arrival("listed proxy over plain HTTP", LOOPBACK, f"http://{LISTED}", f"http://{LISTED}",
            {"X-Forwarded-For": PHONE[0], "X-Forwarded-Proto": "http"}, False),
    Arrival("unlisted proxy claiming HTTPS for loopback", UNLISTED_PROXY, f"http://{BOX}:8080",
            f"http://{BOX}:8080", {"X-Forwarded-For": "127.0.0.1", "X-Forwarded-Proto": "https"},
            False),
    FORWARDED_TO_LAN,
    FORWARDED_TO_NAME,
    CLAIMS_LOCALHOST,
    CLAIMS_LOOPBACK_IP,
)


@pytest.fixture(autouse=True)
def _isolated(tmp_path, monkeypatch):
    """Real guards, private stores, the owner secret set, the opt-in off.

    The TLS proxy is on this machine and listed; the owner listed one extra name."""
    web.app.dependency_overrides.clear()
    store = ts.TokenStore(str(tmp_path / "tokens.db"))
    monkeypatch.setattr(ts, "_store", store)
    bs.reset_session_store(bs.BrowserSessionStore(str(tmp_path / "sessions.db")))
    monkeypatch.setattr(web, "ADMIN_TOKEN", OWNER)
    monkeypatch.setattr(web, "USER_TOKEN", "")
    for suffix in ("ADMIN_TOKEN", "USER_TOKEN", "TRUSTED_PROXY", "HOST", "ALLOW_INSECURE_SIGNIN"):
        monkeypatch.delenv(f"JARVIS_{suffix}", raising=False)
        monkeypatch.delenv(f"NERVA_{suffix}", raising=False)
    monkeypatch.setenv("JARVIS_TRUSTED_PROXIES", "127.0.0.1")
    monkeypatch.delenv("NERVA_TRUSTED_PROXIES", raising=False)
    monkeypatch.setenv("JARVIS_ALLOWED_HOSTS", LISTED)
    monkeypatch.delenv("NERVA_ALLOWED_HOSTS", raising=False)
    monkeypatch.setattr(web, "RATE_LIMIT_PER_MIN", 0)
    monkeypatch.setattr(bs, "GLOBAL_BACKOFF_SECONDS", 0.0)
    yield store
    bs.reset_session_store(None)
    store.close()


@functools.cache   # it keeps no state of its own: every store and setting is read per request
def _probe_app() -> FastAPI:
    """The sign-in router, an owner-only and a guest probe behind the hub's real guards, with the
    hub's own forwarded-scheme layer (a listed proxy's X-Forwarded-Proto counts)."""
    app = FastAPI()
    app.add_middleware(web._ForwardedProtoMiddleware)
    app.include_router(browser_auth.router)

    @app.get("/probe/admin", dependencies=[Depends(web._admin_guard)])
    async def admin_read():
        return {"ok": True}

    @app.post("/probe/admin", dependencies=[Depends(web._admin_guard)])
    async def admin_write():
        return {"ok": True}

    @app.get("/probe/user", dependencies=[Depends(web._user_guard)])
    async def user_read():
        return {"ok": True}

    return app


def _browser(arrival: Arrival, app=None, client=None) -> TestClient:
    headers = {**SAME_ORIGIN, **arrival.forwarded}
    return TestClient(app or _probe_app(), base_url=arrival.base,
                      client=client or arrival.client, headers=headers)


def _login(c: TestClient, arrival: Arrival, secret: str = OWNER):
    return c.post("/api/auth/login", json={"secret": secret},
                  headers={"Origin": arrival.origin, "Content-Type": "application/json"})


def _signed_out(can_sign_in: bool) -> dict:
    """What an anonymous browser is shown where it can, or cannot, sign in as the owner."""
    shown = {"signed_in": False, "sign_in_available": can_sign_in, "guest_token_available": False,
             "capabilities": {"password": can_sign_in, "token": True, "session": can_sign_in}}
    return shown if can_sign_in else {**shown, "reason": "https_required"}


def _set_cookie(resp) -> str:
    return "; ".join(v for k, v in resp.headers.multi_items() if k.lower() == "set-cookie")


# ── the flags a browser is shown are what sign-in does ────────────────────────────────

@pytest.mark.parametrize("opt_in", (False, True), ids=("default", "opt-in"))
@pytest.mark.parametrize("arrival", ARRIVALS, ids=lambda a: a.name)
def test_each_way_in_is_shown_the_sign_in_it_gets(arrival, opt_in, monkeypatch):
    """``sign_in_available`` true → sign-in issues a cookie; ``https_required`` → sign-in
    answers 403 with no cookie. The admin header authenticates either way."""
    if opt_in:
        monkeypatch.setenv(bs.INSECURE_SIGNIN_ENV, "1")
    allowed = arrival.secure or opt_in
    c = _browser(arrival)
    flags = c.get("/api/auth/session").json()
    login = _login(c, arrival)
    if allowed:
        assert flags == _signed_out(True)
        assert login.status_code == 200, login.text
        assert login.json()["signed_in"] is True and _set_cookie(login)
    else:
        assert flags == _signed_out(False)
        assert login.status_code == 403 and login.json()["error"] == "https_required"
        assert not _set_cookie(login)
    assert c.get("/probe/admin", headers={"X-Admin-Token": OWNER}).status_code == 200


def test_the_mounted_hub_refuses_sign_in_through_a_local_forwarder():
    """Through the real app (Host guard and forwarded-scheme layer included): the same
    loopback peer signs in when it opened a loopback name, and is refused when it opened
    the LAN address or a listed name."""
    for arrival in (THIS_MACHINE, FORWARDED_TO_LAN, FORWARDED_TO_NAME):
        c = _browser(arrival, app=web.app)
        flags = c.get("/api/auth/session").json()
        assert flags["sign_in_available"] is arrival.secure, arrival.name
        login = _login(c, arrival)
        assert login.status_code == (200 if arrival.secure else 403), arrival.name
        assert bool(_set_cookie(login)) is arrival.secure, arrival.name


def test_a_session_cookie_does_not_count_through_a_local_forwarder(monkeypatch):
    """A cookie from a period the opt-in allowed, sent by a browser that reaches the hub
    through a local forwarder, opens nothing and gets no CSRF token; the same cookie
    still works for a browser on this machine. The address the browser opened decides."""
    monkeypatch.setenv(bs.INSECURE_SIGNIN_ENV, "1")
    phone = _browser(LAN_HTTP)
    assert _login(phone, LAN_HTTP).status_code == 200
    cookie = phone.cookies.get(bs.SESSION_COOKIE)
    monkeypatch.delenv(bs.INSECURE_SIGNIN_ENV)
    relayed = _browser(FORWARDED_TO_LAN)
    relayed.cookies.set(bs.SESSION_COOKIE, cookie)
    assert relayed.get("/probe/admin").status_code == 401
    flags = relayed.get("/api/auth/session").json()
    assert flags == _signed_out(False)
    local = _browser(THIS_MACHINE)
    local.cookies.set(bs.SESSION_COOKIE, cookie)
    assert local.get("/probe/admin").status_code == 200


@pytest.mark.parametrize("body", ["{", '{"secret": "  "}', '{"secret": "' + "x" * 9000 + '"}',
                                  '{"secret": "' + OWNER + '"}'],
                         ids=("not JSON", "blank", "too large", "the right secret"))
def test_plain_network_http_is_refused_whatever_the_body_holds(body):
    """The refusal comes before the body is read, so it is the same for every body and it
    is the reason the browser was shown."""
    c = _browser(LAN_HTTP)
    refused = c.post("/api/auth/login", content=body,
                     headers={"Origin": LAN_HTTP.origin, "Content-Type": "application/json"})
    assert refused.status_code == 403, refused.text
    assert refused.json()["error"] == "https_required" and not _set_cookie(refused)


def test_failures_through_a_local_forwarder_count_hub_wide_and_never_lock_the_owner_out(monkeypatch):
    """Every browser behind a local forwarder arrives from 127.0.0.1, so a per-address
    lockout there would let any of them lock the owner out (review M1). Their failures
    are counted hub-wide instead: none is refused for the shared address, the right
    secret always passes, and past the hub-wide limit a wrong guess from anywhere is
    slowed and refused."""
    monkeypatch.setenv(bs.INSECURE_SIGNIN_ENV, "1")      # plain HTTP through the forwarder
    relayed = _browser(FORWARDED_TO_LAN)
    for _ in range(bs.LOGIN_GLOBAL_LIMIT):
        assert _login(relayed, FORWARDED_TO_LAN, "wrong").status_code == 401
    assert _login(relayed, FORWARDED_TO_LAN).status_code == 200
    late = _login(_browser(LAN_HTTP), LAN_HTTP, "wrong")
    assert late.status_code == 429 and int(late.headers["Retry-After"]) > 0


def test_a_browser_on_this_machine_stays_exempt_from_the_sign_in_throttle():
    """The exemption the owner relies on at the hub itself is unchanged: wrong secrets
    from a browser that opened a loopback name are neither locked out nor counted, even
    past the hub-wide limit."""
    c = _browser(THIS_MACHINE)
    for _ in range(bs.LOGIN_GLOBAL_LIMIT):
        assert _login(c, THIS_MACHINE, "wrong").status_code == 401
    assert _login(c, THIS_MACHINE).status_code == 200
    assert _login(_browser(LAN_HTTPS), LAN_HTTPS, "wrong").status_code == 401


# ── a network peer that sends a loopback name ─────────────────────────────────────────

@pytest.mark.parametrize("arrival", (CLAIMS_LOCALHOST, CLAIMS_LOOPBACK_IP), ids=lambda a: a.name)
def test_the_mounted_hub_keeps_a_network_peer_sending_a_loopback_name_on_the_network_rules(
        arrival, monkeypatch):
    """Through the real app, whose Host guard accepts a loopback name from any peer: a
    LAN peer that sends ``localhost`` or ``127.0.0.1`` is shown that sign-in needs HTTPS
    and is refused one, with no cookie. With the opt-in its failures are throttled per
    address like any network browser's: the 6th within the window is refused before the
    secret is checked, even the right one, while another address still signs in."""
    c = _browser(arrival, app=web.app)
    assert c.get("/api/auth/session").json() == _signed_out(False)
    refused = _login(c, arrival)
    assert refused.status_code == 403 and refused.json()["error"] == "https_required"
    assert not _set_cookie(refused)

    monkeypatch.setenv(bs.INSECURE_SIGNIN_ENV, "1")
    for _ in range(bs.LOGIN_IP_LIMIT):
        assert _login(c, arrival, "wrong").status_code == 401
    locked = _login(c, arrival, "wrong")
    assert locked.status_code == 429 and int(locked.headers["Retry-After"]) > 0
    right = _login(c, arrival)
    assert right.status_code == 429 and not _set_cookie(right)
    assert _login(_browser(LAN_HTTP, app=web.app, client=LAPTOP), LAN_HTTP).status_code == 200


def test_a_session_cookie_does_not_count_for_a_network_peer_sending_a_loopback_name(monkeypatch):
    """A cookie from a period the opt-in allowed, sent over plain HTTP by a LAN peer that
    sends a loopback name, opens nothing and gets no CSRF token. Turning the opt-in back
    on shows the cookie did reach the hub: the transport rule is what refused it."""
    monkeypatch.setenv(bs.INSECURE_SIGNIN_ENV, "1")
    phone = _browser(LAN_HTTP)
    assert _login(phone, LAN_HTTP).status_code == 200
    cookie = phone.cookies.get(bs.SESSION_COOKIE)
    for arrival in (CLAIMS_LOCALHOST, CLAIMS_LOOPBACK_IP):
        monkeypatch.delenv(bs.INSECURE_SIGNIN_ENV)
        claimed = _browser(arrival)
        claimed.cookies.set(bs.SESSION_COOKIE, cookie)
        assert claimed.get("/probe/admin").status_code == 401, arrival.name
        assert claimed.get("/api/auth/session").json() == _signed_out(False), arrival.name
        monkeypatch.setenv(bs.INSECURE_SIGNIN_ENV, "1")
        assert claimed.get("/probe/admin").status_code == 200, arrival.name


# ── flags across concurrent browser sessions ──────────────────────────────────────────

def test_each_browser_session_is_shown_only_its_own_flags_and_csrf():
    """Two of the owner's browsers signed in at once (a phone and a laptop, both over
    HTTPS) and a third that is not: each is shown its own state, a CSRF token works only
    with the session it came from, and signing one out leaves the other signed in."""
    phone, laptop, stranger = (_browser(LAN_HTTPS, client=who) for who in (PHONE, LAPTOP, STRANGER))
    csrf_phone = _login(phone, LAN_HTTPS).json()["csrf"]
    csrf_laptop = _login(laptop, LAN_HTTPS).json()["csrf"]
    assert csrf_phone != csrf_laptop
    assert stranger.get("/api/auth/session").json() == _signed_out(True)
    assert phone.get("/api/auth/session").json()["csrf"] == csrf_phone
    assert laptop.get("/api/auth/session").json()["csrf"] == csrf_laptop

    write = {"Origin": LAN_HTTPS.origin}
    assert phone.post("/probe/admin", headers={**write, "X-CSRF-Token": csrf_laptop}).status_code == 403
    assert phone.post("/probe/admin", headers={**write, "X-CSRF-Token": csrf_phone}).status_code == 200
    assert stranger.post("/probe/admin", headers={**write, "X-CSRF-Token": csrf_phone}).status_code == 401

    assert laptop.post("/api/auth/logout", headers=write).json()["revoked"] is True
    assert laptop.get("/api/auth/session").json()["signed_in"] is False
    assert laptop.post("/probe/admin", headers={**write, "X-CSRF-Token": csrf_laptop}).status_code == 401
    still = phone.get("/api/auth/session").json()
    assert still["signed_in"] is True and still["csrf"] == csrf_phone
    assert phone.post("/probe/admin", headers={**write, "X-CSRF-Token": csrf_phone}).status_code == 200
