"""H509 — every browser sign-in the hub serves refuses an insecure network, and the
capability flags each browser session is shown are what that browser can really do.

``tests/test_h509_network_signin_transport.py`` proves the transport rule for the owner's
sign-in. This file proves the rest of the acceptance sentence:

* the hub's other browser sign-in, Nerva Workspace (first-run setup, email and password,
  company SSO, invite and reset links), refuses the same ways in, before it reads a
  password, and stops honouring a cookie on them;
* ``GET /api/auth/session`` names three capabilities (``password``: the owner secret opens
  a session from here; ``session``: a session cookie counts here; ``token``: a header token,
  the owner's or a guest's, works), and each is compared with what the hub then does, for
  every way in, for each mix of owner and guest secret, and for several browsers at once;
* the flags hold for the headers a real browser sends. A browser marks a request with
  ``Sec-Fetch-Site`` only over HTTPS or on loopback, and sends no ``Origin`` on a
  same-origin read, so over plain HTTP the HUD states its own address in
  ``X-Nerva-Page-Origin`` (a header another site cannot add without a preflight the hub
  refuses). Every networked page states it, over HTTPS too, because it also gives away a
  proxy that changes the address: ``Host`` rewritten, or HTTPS the hub is not told about.
"""
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

repo_root = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(repo_root))
sys.path.insert(0, str(repo_root / "agents"))

from agents import web  # noqa: E402
from agents.core.security import browser_session as bs  # noqa: E402
from tests.support.workspace_fixtures import (  # noqa: E402, F401  (ws is a fixture)
    DEFAULT_PASSWORD,
    SETUP_CODE,
    db,
    make_user,
    seed_company,
    ws,
)
from tests.test_h509_network_signin_transport import (  # noqa: E402, F401  (_isolated is a fixture)
    ARRIVALS,
    BOX,
    FORWARDED_TO_LAN,
    LAN_HTTP,
    LAN_HTTPS,
    LAPTOP,
    LISTED,
    LOOPBACK,
    OWNER,
    PHONE,
    PROFILE,
    SAME_ORIGIN,
    STRANGER,
    THIS_MACHINE,
    _browser,
    _isolated,
    _login,
    _probe_app,
    _set_cookie,
)

WS = "/api/workspace"
PAGE = "X-Nerva-Page-Origin"
IDS = {"ids": lambda a: a.name}


@pytest.fixture
def company(ws, monkeypatch):  # noqa: F811
    """A Workspace with two departments, served by the real hub app, on the default rules."""
    monkeypatch.setenv("JARVIS_TRUSTED_PROXIES", "127.0.0.1")
    monkeypatch.delenv(bs.INSECURE_SIGNIN_ENV, raising=False)
    monkeypatch.setattr(web.app.state, "profile_host", PROFILE, raising=False)
    return seed_company(db())


def _ws_post(c, arrival, path, body, **headers):
    return c.post(f"{WS}{path}", json=body, headers={"Origin": arrival.origin, **headers})


def _count(sql: str) -> int:
    return db().execute(sql).fetchone()[0]


# ── the Workspace sign-in follows the owner sign-in's transport rule ──────────────────

def test_the_workspace_refuses_sign_in_over_plain_network_http(company):
    c = _browser(LAN_HTTP, app=web.app)
    body = {"email": company.admin.email, "password": DEFAULT_PASSWORD}
    refused = _ws_post(c, LAN_HTTP, "/login", body)
    assert refused.status_code == 403, refused.text
    assert refused.json()["error"] == "https_required"
    assert not _set_cookie(refused)
    # Refused before the password was looked at: no session, no attempt counted.
    assert _count("SELECT COUNT(*) FROM sessions") == 0
    assert _count("SELECT COUNT(*) FROM login_attempts") == 0
    secure = _browser(LAN_HTTPS, app=web.app)
    assert _ws_post(secure, LAN_HTTPS, "/login", body).status_code == 200


@pytest.mark.parametrize("opt_in", (False, True), ids=("default", "opt-in"))
@pytest.mark.parametrize("arrival", ARRIVALS, **IDS)
def test_the_workspace_shows_each_way_in_the_sign_in_it_gets(company, arrival, opt_in, monkeypatch):
    if opt_in:
        monkeypatch.setenv(bs.INSECURE_SIGNIN_ENV, "1")
    allowed = arrival.secure or opt_in
    c = _browser(arrival, app=web.app)
    flags = c.get(f"{WS}/session").json()
    assert flags["sign_in_available"] is allowed
    assert flags.get("reason") == (None if allowed else "https_required")
    login = _ws_post(c, arrival, "/login",
                     {"email": company.admin.email, "password": DEFAULT_PASSWORD})
    assert login.status_code == (200 if allowed else 403), login.text
    assert bool(_set_cookie(login)) is allowed


def test_first_run_setup_is_refused_over_plain_network_http_and_the_code_survives(ws, monkeypatch):  # noqa: F811
    monkeypatch.setenv("JARVIS_TRUSTED_PROXIES", "127.0.0.1")
    monkeypatch.delenv(bs.INSECURE_SIGNIN_ENV, raising=False)
    body = {"setup_code": SETUP_CODE, "org_name": "Example SRL", "name": "Ana",
            "email": "ana@example.com", "password": DEFAULT_PASSWORD, "locale": "ro"}
    refused = _ws_post(_browser(LAN_HTTP, app=web.app), LAN_HTTP, "/setup", body)
    assert refused.status_code == 403 and refused.json()["error"] == "https_required"
    assert not _set_cookie(refused)
    assert _count("SELECT COUNT(*) FROM users") == 0
    done = _ws_post(_browser(LAN_HTTPS, app=web.app), LAN_HTTPS, "/setup", body)
    assert done.status_code == 201, done.text


def test_invite_links_are_refused_over_plain_network_http_and_stay_usable(company):
    from agents.core.workspace import auth as ws_auth
    from agents.core.workspace.db import tx
    conn = db()
    invited = make_user(conn, role="member", department_ids=[], status="invited")
    with tx(conn):
        token, _ = ws_auth.issue_invite(conn, invited.id, purpose="invite", created_by=None)
    plain = _browser(LAN_HTTP, app=web.app)
    for path, body in (("/invites/lookup", {"token": token}),
                       ("/invites/accept", {"token": token, "password": DEFAULT_PASSWORD, "name": "Ion"})):
        refused = _ws_post(plain, LAN_HTTP, path, body)
        assert refused.status_code == 403 and refused.json()["error"] == "https_required", path
        assert not _set_cookie(refused), path
    secure = _browser(LAN_HTTPS, app=web.app)
    done = _ws_post(secure, LAN_HTTPS, "/invites/accept",
                    {"token": token, "password": DEFAULT_PASSWORD, "name": "Ion"})
    assert done.status_code == 200, done.text


def test_company_sso_needs_https_between_the_browser_and_the_proxy(company, monkeypatch):
    """The proxy is trusted for who the person is and for the scheme they used: when it
    says they came over plain HTTP, no session cookie is issued."""
    monkeypatch.setenv("NERVA_WORKSPACE_SSO_HEADER", "X-Forwarded-Email")
    monkeypatch.setenv("NERVA_WORKSPACE_SSO_SECRET", "proxy-shared-value-0123456789")
    by_proto = {a.forwarded.get("X-Forwarded-Proto"): a for a in ARRIVALS if a.client == LOOPBACK}
    vouch = {"X-Forwarded-Email": company.member_a.email,
             "X-Nerva-Proxy-Secret": "proxy-shared-value-0123456789"}
    plain, tls = by_proto["http"], by_proto["https"]
    c = _browser(plain, app=web.app)
    assert c.get(f"{WS}/session").json()["sso_available"] is False
    refused = _ws_post(c, plain, "/login/sso", {}, **vouch)
    assert refused.status_code == 403 and refused.json()["error"] == "https_required"
    c = _browser(tls, app=web.app)
    assert c.get(f"{WS}/session").json()["sso_available"] is True
    assert _ws_post(c, tls, "/login/sso", {}, **vouch).status_code == 200


def test_a_workspace_cookie_stops_counting_when_the_opt_in_is_removed(company, monkeypatch):
    monkeypatch.setenv(bs.INSECURE_SIGNIN_ENV, "1")
    c = _browser(LAN_HTTP, app=web.app)
    login = _ws_post(c, LAN_HTTP, "/login",
                     {"email": company.admin.email, "password": DEFAULT_PASSWORD})
    csrf = login.json()["csrf_token"]
    assert c.get(f"{WS}/me").status_code == 200
    monkeypatch.delenv(bs.INSECURE_SIGNIN_ENV)
    seen = _count("SELECT MAX(last_seen_at) FROM sessions")
    assert c.get(f"{WS}/me").status_code == 401
    assert _ws_post(c, LAN_HTTP, "/logout", {}, **{"X-CSRF-Token": csrf}).status_code == 401
    flags = c.get(f"{WS}/session").json()
    assert flags["authenticated"] is False and "csrf_token" not in flags
    assert flags["reason"] == "https_required"
    assert _count("SELECT MAX(last_seen_at) FROM sessions") == seen


def test_a_malformed_proxy_list_never_opens_the_workspace_to_plain_http(company, monkeypatch):
    """Forwarding headers with an unreadable allowlist name nobody: not this machine."""
    monkeypatch.setenv("JARVIS_TRUSTED_PROXIES", "not-a-network/99")
    claims = THIS_MACHINE._replace(forwarded={"X-Forwarded-For": "127.0.0.1"})
    refused = _ws_post(_browser(claims, app=web.app), claims, "/login",
                       {"email": company.admin.email, "password": DEFAULT_PASSWORD})
    assert refused.status_code == 403 and refused.json()["error"] == "https_required"


# ── the owner's capability flags are what the hub then does ───────────────────────────

GUEST = "synthetic-h509-guest-" + "g" * 32
HUBS = {"owner and guest secret": (OWNER, GUEST), "owner secret only": (OWNER, ""),
        "guest secret only": ("", GUEST), "no secret": ("", "")}
#: The reason shown before a sign-in, by the error the sign-in answers.
WHY = {"csrf_failed": "origin_mismatch", "https_required": "https_required",
       "no_owner_credential": "no_owner_credential"}


def _header(name: str, value: str) -> dict | None:
    """The header as a browser sends it, ``None`` for a value ``fetch`` refuses to send."""
    try:
        return {name: value.encode("latin-1")}
    except UnicodeEncodeError:
        return None


def _opens(arrival, path: str, headers: dict | None) -> bool:
    """Whether these headers open a route that is closed to the same browser without them."""
    if headers is None:
        return False
    sent = [(name.lower().encode(), value if isinstance(value, bytes) else value.encode())
            for name, value in headers.items()]

    async def with_headers(scope, receive, send):
        # Added here, byte for byte: the test client turns Latin-1 into UTF-8 on the way.
        if scope["type"] == "http":
            scope["headers"] = [*scope["headers"], *sent]
        await _probe_app()(scope, receive, send)

    return (_browser(arrival, app=with_headers).get(path).status_code == 200
            and _browser(arrival).get(path).status_code != 200)


def _cookie_counts(arrival, cookie: str) -> bool:
    """Whether an owner session cookie opens an owner route for this way in."""
    # Set by hand: the cookie name follows the transport, and httpx drops Secure ones on http.
    secure = arrival.origin.startswith("https")
    name = bs.HOST_SESSION_COOKIE if secure else bs.SESSION_COOKIE
    return _opens(arrival, "/probe/admin", {"Cookie": f"{name}={cookie}"})


@pytest.mark.parametrize("hub", HUBS)
@pytest.mark.parametrize("opt_in", (False, True), ids=("default", "opt-in"))
@pytest.mark.parametrize("arrival", ARRIVALS, **IDS)
def test_each_capability_flag_is_what_the_hub_does(arrival, opt_in, hub, monkeypatch):
    if opt_in:
        monkeypatch.setenv(bs.INSECURE_SIGNIN_ENV, "1")
    owner, guest = HUBS[hub]
    monkeypatch.setattr(web, "ADMIN_TOKEN", owner)
    monkeypatch.setattr(web, "USER_TOKEN", guest)
    _flags_are_what_the_hub_does(arrival, OWNER, GUEST)


def _flags_are_what_the_hub_does(arrival, owner: str, guest: str) -> dict:
    """The session read, then a sign-in, a header and a cookie with these two secrets."""
    flags = _browser(arrival).get("/api/auth/session").json()
    can = flags["capabilities"]
    assert set(can) == {"password", "token", "session"}
    assert flags["sign_in_available"] is can["password"]
    login = _login(_browser(arrival), arrival, owner)
    assert (login.status_code == 200 and bool(_set_cookie(login))) is can["password"]
    assert flags.get("reason") == WHY.get(login.json().get("error")), login.text
    guest_works = _opens(arrival, "/probe/user", _header("X-User-Token", guest))
    assert flags["guest_token_available"] is guest_works
    assert can["token"] is (
        guest_works or _opens(arrival, "/probe/admin", _header("X-Admin-Token", owner)))
    opened = bs.get_session_store().create(cred_hash=bs.token_hash(owner))
    assert _cookie_counts(arrival, opened["token"]) is can["session"]
    return flags


#: How a managed credential stands: what is done to the hub's token store, and does it work.
STANDINGS = {"live": True, "expired": False, "revoked": False, "expired beside a live one": True}


def _stand(store, scope: str, standing: str) -> str:
    """Bring one tier's managed credentials to *standing*; the secret its holder has."""
    if standing.startswith("expired"):
        old = store.issue(scope, ttl_days=1e-9)
        return store.issue(scope, ttl_days=1) if standing != "expired" else old
    secret = store.rotate(scope, ttl_days=1)
    if standing == "revoked":
        store.revoke_all(scope, revoke_env=True)
    return secret


@pytest.mark.parametrize("guest", STANDINGS)
@pytest.mark.parametrize("owner", STANDINGS)
def test_a_flag_is_off_once_every_credential_behind_it_expired_or_was_revoked(
        _isolated, owner, guest, monkeypatch):  # noqa: F811
    monkeypatch.setattr(web, "ADMIN_TOKEN", "")
    flags = _flags_are_what_the_hub_does(
        LAN_HTTPS, _stand(_isolated, "admin", owner), _stand(_isolated, "user", guest))
    assert flags["sign_in_available"] is STANDINGS[owner]
    assert flags["guest_token_available"] is STANDINGS[guest]
    assert flags.get("reason") == (None if STANDINGS[owner] else "no_owner_credential")


def test_a_hub_whose_owner_secret_expired_is_still_not_open_to_its_own_machine(
        _isolated, monkeypatch):  # noqa: F811
    monkeypatch.setattr(web, "ADMIN_TOKEN", "")
    _stand(_isolated, "admin", "expired")
    assert _browser(THIS_MACHINE).get("/probe/admin").status_code == 401
    refused = _login(_browser(THIS_MACHINE), THIS_MACHINE)
    assert refused.status_code == 409
    assert "token_recover.py rotate admin" in refused.json()["message"]


@pytest.mark.parametrize(("owner", "guest", "by_header"), [
    ("parol\u0103-lung\u0103", "oaspete-\u021b", False), ("caf\u00e9-owner", "", True),
    ("", "caf\u00e9-guest", True), ("long\u2014dash", "", False)])
def test_a_secret_with_other_letters_works_wherever_the_flags_say_so(owner, guest, by_header,
                                                                     monkeypatch):
    """A page can send a header only in Latin-1; the sign-in form sends any character."""
    monkeypatch.setattr(web, "ADMIN_TOKEN", owner)
    monkeypatch.setattr(web, "USER_TOKEN", guest)
    flags = _flags_are_what_the_hub_does(LAN_HTTPS, owner or OWNER, guest or GUEST)
    assert flags["sign_in_available"] is bool(owner)
    assert flags["capabilities"]["token"] is by_header


def test_capability_flags_stay_with_each_browser_session(monkeypatch):
    """Four browsers at once: the flags follow how each one reaches the hub, not who else
    is signed in, and signing out or removing the credential changes only what it should."""
    phone, laptop = _browser(LAN_HTTPS, client=PHONE), _browser(LAN_HTTPS, client=LAPTOP)
    plain, local = _browser(LAN_HTTP, client=STRANGER), _browser(THIS_MACHINE)
    assert _login(phone, LAN_HTTPS).status_code == 200
    everything = {"password": True, "token": True, "session": True}
    header_only = {"password": False, "token": True, "session": False}

    def shown():
        rows = [c.get("/api/auth/session").json() for c in (phone, laptop, plain, local)]
        return [(r["signed_in"], r["capabilities"]) for r in rows]

    assert shown() == [(True, everything), (False, everything), (False, header_only),
                       (False, everything)]
    assert phone.post("/api/auth/logout", headers={"Origin": LAN_HTTPS.origin}).status_code == 200
    assert shown()[0] == (False, everything)
    monkeypatch.setattr(web, "ADMIN_TOKEN", "")
    none_left = {"password": False, "token": False, "session": False}
    assert shown()[:2] == [(False, none_left)] * 2


# ── with the headers a real browser sends over plain HTTP ─────────────────────────────

def _plain_browser(arrival, page: str | None) -> TestClient:
    """A browser on a plain-HTTP network page: no Sec-Fetch-Site at all, Origin only on
    writes, and the HUD's own page address on its reads."""
    headers = dict(arrival.forwarded)
    if page:
        headers[PAGE] = page
    return TestClient(_probe_app(), base_url=arrival.base, client=arrival.client, headers=headers)


def test_the_opted_in_plain_http_session_works_for_a_real_browser(monkeypatch):
    """With the opt-in the HUD signs in over plain HTTP and stays signed in on its reads."""
    monkeypatch.setenv(bs.INSECURE_SIGNIN_ENV, "1")
    c = _plain_browser(LAN_HTTP, LAN_HTTP.origin)
    csrf = _login(c, LAN_HTTP).json()["csrf"]
    flags = c.get("/api/auth/session").json()
    assert flags["signed_in"] is True and flags["csrf"] == csrf
    assert c.get("/probe/admin").status_code == 200
    # A write still needs the browser's own Origin: the page address alone is not enough.
    assert c.post("/probe/admin", headers={"X-CSRF-Token": csrf}).status_code == 401
    assert c.post("/probe/admin", headers={"X-CSRF-Token": csrf, "Origin": LAN_HTTP.origin}
                  ).status_code == 200


@pytest.mark.parametrize("headers", [
    {},                                                     # curl with a copied cookie
    {PAGE: "http://evil.example"},
    {PAGE: f"http://{BOX}:9999"},                           # another service on this host
    {PAGE: LAN_HTTP.origin, "Origin": f"http://{BOX}:9999"},
    {PAGE: LAN_HTTP.origin, "Sec-Fetch-Site": "same-site"},
    {PAGE: LAN_HTTP.origin, "Sec-Fetch-Site": "cross-site"},
    {PAGE: ""}, {PAGE: "null"}, {PAGE: "x" * 5000},
], ids=("none", "other site", "other port", "other Origin", "same-site", "cross-site", "empty",
        "null", "huge"))
def test_the_page_address_is_no_evidence_when_anything_else_disagrees(headers, monkeypatch):
    monkeypatch.setenv(bs.INSECURE_SIGNIN_ENV, "1")
    c = _plain_browser(LAN_HTTP, None)
    assert _login(c, LAN_HTTP).status_code == 200
    assert c.get("/probe/admin", headers=headers).status_code == 401
    shown = c.get("/api/auth/session", headers=headers).json()
    assert shown["signed_in"] is False and "csrf" not in shown


def test_https_still_needs_the_browsers_own_evidence():
    """Every browser marks an HTTPS request itself, so there the page address adds nothing."""
    c = _browser(LAN_HTTPS)
    assert _login(c, LAN_HTTPS).status_code == 200
    bare = c.get("/probe/admin", headers={"Sec-Fetch-Site": "", PAGE: LAN_HTTPS.origin})
    assert bare.status_code == 401


# ── a proxy on this machine that rewrites Host to loopback ────────────────────────────

REWRITTEN = THIS_MACHINE._replace(name="proxy rewriting Host", origin=f"http://{BOX}:8081")


def test_a_proxy_that_rewrites_host_to_loopback_is_not_this_machine():
    """The page address the HUD states and the Origin the browser adds both name the LAN,
    so the browser is shown what it gets: no sign-in, no cookie."""
    c = _plain_browser(REWRITTEN, REWRITTEN.origin)
    flags = c.get("/api/auth/session").json()
    assert flags["capabilities"] == {"password": False, "token": True, "session": False}
    assert flags["sign_in_available"] is False and flags["reason"] == "origin_mismatch"
    refused = _login(c, REWRITTEN)
    assert refused.status_code == 403 and not _set_cookie(refused)
    assert bs.get_session_store().live_count() == 0


def test_a_rewritten_host_is_named_as_the_reason_once_plain_http_is_allowed(monkeypatch):
    monkeypatch.setenv(bs.INSECURE_SIGNIN_ENV, "1")
    c = _plain_browser(REWRITTEN, REWRITTEN.origin)
    flags = c.get("/api/auth/session").json()
    assert flags["capabilities"]["password"] is False and flags["reason"] == "origin_mismatch"
    refused = _login(c, REWRITTEN)
    assert refused.status_code == 403 and refused.json()["error"] == "csrf_failed"
    assert not _set_cookie(refused)


def test_the_workspace_refuses_a_browser_behind_a_host_rewriting_proxy(company):
    c = _browser(REWRITTEN, app=web.app)
    refused = _ws_post(c, REWRITTEN, "/login",
                       {"email": company.admin.email, "password": DEFAULT_PASSWORD})
    assert refused.status_code == 403 and refused.json()["error"] == "https_required"
    assert not _set_cookie(refused) and _count("SELECT COUNT(*) FROM sessions") == 0


# ── a proxy that changes the address, seen from the page the browser opened ───────────

TOLD = {"X-Forwarded-For": PHONE[0], "X-Forwarded-Proto": "https"}
CHANGED = {   # the page's address, the Host the hub gets, what the listed proxy adds
    "HTTPS page, Host rewritten": (f"https://{LISTED}", "http://127.0.0.1:8080", TOLD),
    "HTTPS page, Host rewritten, bare proxy": (f"https://{LISTED}", "http://127.0.0.1:8080", {}),
    "HTTPS page, Host rewritten, scheme not told": (
        f"https://{LISTED}", "http://127.0.0.1:8080", {"X-Forwarded-For": PHONE[0]}),
    "HTTPS page, Host kept, bare proxy": (f"https://{LISTED}", f"http://{LISTED}", {}),
    "HTTP page, Host rewritten": (f"http://{BOX}:8081", "http://127.0.0.1:8080", {}),
}


def _page(case, marks=True, app=None):
    """The client and the headers its page's reads and writes carry, as a browser sends them:
    Sec-Fetch-Site on HTTPS only (an old browser has none), Origin on writes only."""
    page, base, forwarded = CHANGED[case]
    site = dict(SAME_ORIGIN) if marks and page.startswith("https") else {}
    c = TestClient(app or _probe_app(), base_url=base, client=LOOPBACK, headers={**forwarded, **site})
    return c, {PAGE: page}, {PAGE: page, "Origin": page}


@pytest.mark.parametrize("marks", (True, False), ids=("current browser", "old browser"))
@pytest.mark.parametrize("opt_in", (False, True), ids=("default", "opt-in"))
@pytest.mark.parametrize("case", CHANGED)
def test_the_owner_is_told_when_a_proxy_changes_the_address(case, opt_in, marks, monkeypatch):
    if opt_in:
        monkeypatch.setenv(bs.INSECURE_SIGNIN_ENV, "1")
    c, read, write = _page(case, marks)
    flags = c.get("/api/auth/session", headers=read).json()
    login = c.post("/api/auth/login", json={"secret": OWNER}, headers=write)
    assert login.status_code == 403 and not _set_cookie(login)
    assert flags["reason"] == WHY[login.json()["error"]] == "origin_mismatch"
    assert flags["capabilities"] == {"password": False, "token": True, "session": False}
    # ``session`` false is what a cookie gets too, on reads and writes.
    opened = bs.get_session_store().create(cred_hash=bs.token_hash(OWNER))
    cookie = {"Cookie": "; ".join(f"{name}={opened['token']}" for name in bs.COOKIE_NAMES)}
    assert c.get("/probe/admin", headers={**read, **cookie}).status_code == 401
    assert c.post("/probe/admin", headers={**write, **cookie, "X-CSRF-Token": opened["csrf"]}
                  ).status_code == 401
    shown = c.get("/api/auth/session", headers={**read, **cookie}).json()
    assert shown["signed_in"] is False and "csrf" not in shown


@pytest.mark.parametrize("marks", (True, False), ids=("current browser", "old browser"))
@pytest.mark.parametrize("opt_in", (False, True), ids=("default", "opt-in"))
@pytest.mark.parametrize("case", CHANGED)
def test_the_workspace_flag_is_right_when_a_proxy_changes_the_address(company, case, opt_in, marks,
                                                                      monkeypatch):
    """The Workspace trusts Sec-Fetch-Site over Origin, so behind a listed TLS proxy that
    rewrites Host a current browser signs in, and is told so."""
    if opt_in:
        monkeypatch.setenv(bs.INSECURE_SIGNIN_ENV, "1")
    c, read, write = _page(case, marks, app=web.app)
    flags = c.get(f"{WS}/session", headers=read).json()
    login = c.post(f"{WS}/login", headers=write,
                   json={"email": company.admin.email, "password": DEFAULT_PASSWORD})
    assert flags["sign_in_available"] is (login.status_code == 200), login.text
    assert flags.get("reason") == WHY.get(login.json().get("error"))
    assert bool(_set_cookie(login)) is (login.status_code == 200)
    marked = marks and case.startswith("HTTPS")
    assert (login.status_code == 200) is (marked and (opt_in or CHANGED[case][2] == TOLD))


def _troubleshooting(reason: str) -> str:
    text = (repo_root / "docs" / "TROUBLESHOOTING.md").read_text(encoding="utf-8")
    [row] = [line for line in text.splitlines() if line.startswith("|") and f"(`{reason}`" in line]
    return row


@pytest.mark.parametrize("case", [name for name in CHANGED if "rewritten" in name])
def test_following_the_origin_mismatch_row_signs_in_at_a_name_never_listed(company, case,
                                                                           monkeypatch):
    """Behind a proxy that sends its own Host, the hub never saw the name the page was opened
    by. Passing it on is only half the fix: the Host guard refuses a name nobody listed, so the
    row, and both screens, name every setting that is needed."""
    monkeypatch.setenv("JARVIS_ALLOWED_HOSTS", "")
    monkeypatch.setenv("JARVIS_TRUSTED_PROXIES", "")
    c, read, _write = _page(case, app=web.app)
    assert c.get("/api/auth/session", headers=read).json()["reason"] == "origin_mismatch"
    assert c.get(f"{WS}/session", headers=read).json()["sign_in_available"] is False

    row = _troubleshooting("origin_mismatch")
    for step in ("`Host`", "X-Forwarded-Proto", "X-Forwarded-For", "JARVIS_TRUSTED_PROXIES",
                 "JARVIS_ALLOWED_HOSTS"):
        assert step in row, step
    page = CHANGED[case][0]
    secure = page.startswith("https")
    monkeypatch.setenv("JARVIS_TRUSTED_PROXIES", "127.0.0.1")
    # The proxy still connects to 127.0.0.1 and now passes on the Host the browser sent.
    fixed = TestClient(web.app, base_url="http://127.0.0.1:8080", client=LOOPBACK, headers={
        "Host": page.split("//")[1], "X-Forwarded-For": PHONE[0],
        "X-Forwarded-Proto": page.split(":")[0], **(SAME_ORIGIN if secure else {})})
    if secure:   # the proxy alone is not enough: the name is refused before any page is served
        for path in ("/v2/", "/workspace/", "/api/auth/session"):
            assert fixed.get(path, headers=read).status_code == 400, path
    monkeypatch.setenv("JARVIS_ALLOWED_HOSTS", LISTED)
    write = {PAGE: page, "Origin": page}
    owner = fixed.post("/api/auth/login", json={"secret": OWNER}, headers=write)
    person = fixed.post(f"{WS}/login", headers=write,
                        json={"email": company.admin.email, "password": DEFAULT_PASSWORD})
    if secure:
        assert (owner.status_code, person.status_code) == (200, 200), owner.text + person.text
    else:   # a plain-HTTP page is past this row, and the next one applies, as the row says
        assert owner.json()["error"] == person.json()["error"] == "https_required"
        assert "https_required" in row


def test_the_https_required_row_says_to_list_the_new_name():
    assert "JARVIS_ALLOWED_HOSTS" in _troubleshooting("https_required")


def test_a_forwarder_client_that_lies_about_its_host_still_cannot_read_a_session():
    """The residual: a client that is not a browser, relayed from loopback, may send any
    header. It gains the exemption a local process has, never a session it was not given."""
    c = _browser(FORWARDED_TO_LAN._replace(base="http://127.0.0.1:8080"))
    assert c.get("/api/auth/session").json()["signed_in"] is False
    assert c.get("/probe/admin").status_code == 401
