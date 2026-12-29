"""H159 — the owner signs in from another device with their account at an identity provider.

The provider is a small OpenID Connect server on loopback, so the discovery, the code exchange,
the PKCE check and the signatures run over real HTTP through the hub's own client.
"""
import base64
import hashlib
import json
import logging
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlsplit

import pytest
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec, padding, rsa
from cryptography.hazmat.primitives.asymmetric.utils import decode_dss_signature
from fastapi.testclient import TestClient

repo_root = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(repo_root))
sys.path.insert(0, str(repo_root / "agents"))

from agents import web  # noqa: E402
from agents.core.resilience import get_circuit_breaker  # noqa: E402
from agents.core.routers import browser_auth  # noqa: E402
from agents.core.security import browser_session as bs  # noqa: E402
from agents.core.security import oidc_sign_in as oidc  # noqa: E402
from agents.core.security import token_store as ts  # noqa: E402

OWNER = "synthetic-h159-owner-" + "x" * 40
CLIENT, CLIENT_PASS = "nerva-hub", "synthetic client/pass:word"
ORIGIN = "https://nerva.home.arpa"
PHONE, STRANGER = ("192.168.1.51", 50000), ("192.168.1.52", 50000)
WRITE = {"Origin": ORIGIN}
CALLBACK = ORIGIN + "/api/auth/oidc/callback"


def _b64(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


def _number(value: int) -> str:
    return _b64(value.to_bytes((value.bit_length() + 7) // 8, "big"))


RSA_KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
OTHER_KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
EC_KEY = ec.generate_private_key(ec.SECP256R1())


def _jwk(key, kid):
    if isinstance(key, ec.EllipticCurvePrivateKey):
        point = key.public_key().public_numbers()
        return {"kty": "EC", "crv": "P-256", "alg": "ES256", "use": "sig", "kid": kid,
                "x": _b64(point.x.to_bytes(32, "big")), "y": _b64(point.y.to_bytes(32, "big"))}
    numbers = key.public_key().public_numbers()
    return {"kty": "RSA", "alg": "RS256", "use": "sig", "kid": kid, "n": _number(numbers.n), "e": _number(numbers.e)}


def _sign(claims, key=RSA_KEY, header=None):
    alg = "ES256" if isinstance(key, ec.EllipticCurvePrivateKey) else "RS256"
    kid = "ec" if alg == "ES256" else "rsa"
    signed = ".".join(_b64(json.dumps(part).encode()) for part in ({"alg": alg, "kid": kid, **(header or {})}, claims))
    if alg == "ES256":
        signature = b"".join(n.to_bytes(32, "big") for n in decode_dss_signature(
            key.sign(signed.encode(), ec.ECDSA(hashes.SHA256()))))
    else:
        signature = key.sign(signed.encode(), padding.PKCS1v15(), hashes.SHA256())
    return f"{signed}.{_b64(signature)}"


class Provider:
    """What the owner's provider would do; a test changes one thing about it."""

    def __init__(self):
        self.codes, self.asked, self.sub, self.extra = {}, [], "owner-subject", {}
        self.key, self.header, self.discovery, self.token, self.down = RSA_KEY, None, {}, None, False
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_args):
                pass

            def _say(self, status, body, **headers):
                raw = json.dumps(body).encode()
                self.send_response(status)
                for name, value in {"Content-Type": "application/json", "Content-Length": str(len(raw)), **headers}.items():
                    self.send_header(name, value)
                self.end_headers()
                self.wfile.write(raw)

            def do_GET(self):
                outer.asked.append(self.path)
                if outer.down:
                    self._say(503, {})
                elif self.path == "/realm/.well-known/openid-configuration":
                    self._say(200, {"issuer": outer.issuer, "authorization_endpoint": outer.issuer + "/authorize?kc=1",
                                    "token_endpoint": outer.issuer + "/token", "jwks_uri": outer.issuer + "/keys",
                                    **outer.discovery})
                elif self.path == "/realm/keys":
                    self._say(200, {"keys": [_jwk(RSA_KEY, "rsa"), _jwk(EC_KEY, "ec")]})
                else:
                    self._say(404, {})

            def do_POST(self):
                outer.asked.append(self.path)
                form = {k: v[0] for k, v in parse_qs(self.rfile.read(int(self.headers["Content-Length"])).decode()).items()}
                self._say(*outer.exchange(form, self.headers.get("Authorization", "")))

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.issuer = f"http://127.0.0.1:{self.server.server_port}/realm"
        threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True).start()

    def exchange(self, form, authorization):
        pair = base64.b64decode(authorization.removeprefix("Basic ")).decode().split(":") if authorization else []
        granted = self.codes.pop(form.get("code"), None)
        if [unquote(part) for part in pair] != [CLIENT, CLIENT_PASS]:
            return 401, {"error": "invalid_client"}
        if (granted is None or form["redirect_uri"] != granted["redirect_uri"] or form["grant_type"] != "authorization_code"
                or _b64(hashlib.sha256(form["code_verifier"].encode()).digest()) != granted["code_challenge"]):
            return 400, {"error": "invalid_grant"}
        now = int(time.time())
        claims = {"iss": self.issuer, "aud": CLIENT, "sub": self.sub, "iat": now, "exp": now + 300,
                  "nonce": granted["nonce"], **self.extra}
        return 200, {"access_token": "unused", "token_type": "Bearer",
                     "id_token": self.token or _sign(claims, self.key, self.header)}

    def sign_in(self, address):
        """The person signs in at the provider: the address it sends their browser back to."""
        parts = urlsplit(address)
        asked = {k: v[0] for k, v in parse_qs(parts.query).items()}
        assert address.startswith(self.issuer + "/authorize?") and asked["kc"] == "1"
        assert (asked["response_type"], asked["client_id"], asked["redirect_uri"], asked["code_challenge_method"]) == (
            "code", CLIENT, CALLBACK, "S256")
        code = f"code-{len(self.asked)}-{len(self.codes)}"
        self.codes[code] = asked
        return f"/api/auth/oidc/callback?code={code}&state={asked['state']}"


@pytest.fixture
def idp():
    provider = Provider()
    yield provider
    provider.server.shutdown()
    provider.server.server_close()


@pytest.fixture(autouse=True)
def hub(tmp_path, monkeypatch, idp):
    web.app.dependency_overrides.clear()
    store = ts.TokenStore(str(tmp_path / "tokens.db"))
    monkeypatch.setattr(ts, "_store", store)
    sessions = bs.BrowserSessionStore(str(tmp_path / "sessions.db"))
    bs.reset_session_store(sessions)
    for name, value in (("JARVIS_ALLOWED_HOSTS", "nerva.home.arpa"), (bs.INSECURE_SIGNIN_ENV, ""),
                        ("JARVIS_ADMIN_TOKEN", ""), ("JARVIS_USER_TOKEN", ""), ("JARVIS_TRUSTED_PROXIES", ""),
                        ("JARVIS_OIDC_ISSUER", idp.issuer), ("JARVIS_OIDC_CLIENT_ID", CLIENT),
                        ("JARVIS_OIDC_CLIENT_SECRET", CLIENT_PASS), ("JARVIS_OIDC_NAME", "Home login"),
                        ("JARVIS_OIDC_OWNER", "owner-subject, Owner@Example.com")):
        monkeypatch.setenv(name, value)
    monkeypatch.setattr(web, "ADMIN_TOKEN", OWNER)
    monkeypatch.setattr(web, "USER_TOKEN", "")
    monkeypatch.setattr(web, "RATE_LIMIT_PER_MIN", 0)
    monkeypatch.setattr(oidc, "_documents", {})
    monkeypatch.setattr(oidc, "_spent", {})
    monkeypatch.setattr(oidc, "_said", set())
    get_circuit_breaker("http_client:oidc-sign-in").record_success()
    yield store
    bs.reset_session_store(None)
    sessions.close()
    store.close()


def _browser(client=PHONE) -> TestClient:
    return TestClient(web.app, base_url=ORIGIN, client=client, headers={"Sec-Fetch-Site": "same-origin"},
                      follow_redirects=False)


def _start(c) -> str:
    answer = c.post("/api/auth/oidc/start", headers=WRITE)
    assert answer.status_code == 200, answer.text
    cookie = answer.headers["set-cookie"].lower()
    assert cookie.startswith("__host-nerva_signin=") and "httponly" in cookie and "secure" in cookie
    assert "samesite=lax" in cookie and "no-store" in answer.headers["cache-control"]
    return answer.json()["url"]


def _back(c, address):
    """The provider's page sends the browser back: a navigation from another site."""
    return c.get(address, headers={"Sec-Fetch-Site": "cross-site", "Sec-Fetch-Mode": "navigate"})


def _refused(answer, status, words, c):
    assert answer.status_code == status and words in answer.text, (answer.status_code, answer.text)
    assert "nerva_session" not in str(answer.headers) and c.get("/api/auth/session").json()["signed_in"] is False


def test_the_owner_signs_in_with_their_account_and_uses_the_hub(idp):
    c = _browser()
    assert c.get("/api/auth/providers").json()["providers"][-1] == {"id": "oidc", "name": "Home login"}
    done = _back(c, idp.sign_in(_start(c)))
    assert done.status_code == 303 and done.headers["location"] == "/v2/", done.text
    session = c.get("/api/auth/session").json()
    assert session["signed_in"] is True
    write = {**WRITE, "X-CSRF-Token": session["csrf"]}
    assert c.post("/api/kanban/events/ticket", headers=write).status_code == 200
    assert c.post("/api/auth/code", headers=write).status_code == 200       # and may sign in a further device
    assert c.post("/api/auth/logout", headers=write).json()["revoked"] is True


@pytest.mark.parametrize("extra", [{"email": "owner@example.com", "email_verified": True},
                                   {"aud": [CLIENT, "other"], "azp": CLIENT, "sub": "owner-subject"}])
def test_a_verified_address_or_a_shared_audience_names_the_owner_too(idp, extra):
    idp.sub, idp.extra, idp.key = "somebody", extra, EC_KEY
    c = _browser()
    assert _back(c, idp.sign_in(_start(c))).status_code == 303


@pytest.mark.parametrize("extra", [
    {}, {"email": "owner@example.com"}, {"email": "owner@example.com", "email_verified": "true"},
    {"email": "other@example.com", "email_verified": True}, {"sub": "owner@example.com"},
    {"sub": "Owner@Example.com"}, {"sub": "OWNER-SUBJECT"}, {"sub": "<b>x</b>"}])
def test_nobody_else_at_the_provider_becomes_the_owner(idp, extra):
    idp.sub, idp.extra = "somebody", extra
    c = _browser()
    answer = _back(c, idp.sign_in(_start(c)))
    _refused(answer, 403, "not the owner", c)
    assert "<b>x" not in answer.text


def test_an_address_that_only_looks_like_the_owners_is_another_account(idp, monkeypatch):
    """Unicode folds the long s and the sharp s onto plain letters; a mailbox does not."""
    monkeypatch.setenv("JARVIS_OIDC_OWNER", "Boss@example.com")
    idp.sub = "somebody"
    for address, status in (("bo\u017fs@example.com", 403), ("bo\u00df@example.com", 403), ("BOSS@example.com", 303)):
        idp.extra = {"email": address, "email_verified": True}
        c = _browser()
        assert _back(c, idp.sign_in(_start(c))).status_code == status, address


def test_the_refusal_does_not_send_the_owner_after_a_setting_that_cannot_work(idp, monkeypatch):
    """Some providers use the address as the subject, which a person there may have chosen."""
    idp.sub = "me@corp.example"
    monkeypatch.setenv("JARVIS_OIDC_OWNER", "me@corp.example")
    c = _browser()
    answer = _back(c, idp.sign_in(_start(c)))
    _refused(answer, 403, "not the owner", c)
    assert "add that" not in answer.text and "email_verified" in answer.text


def test_rotating_the_owner_token_leaves_these_sessions_and_signing_out_everywhere_ends_them(idp, hub):
    """docs/PHONE_ACCESS.md says so: they stand on the provider's account, not on the token."""
    c = _browser()
    assert _back(c, idp.sign_in(_start(c))).status_code == 303
    fresh = hub.rotate("admin")
    assert c.get("/api/auth/session").json()["signed_in"] is True
    assert _browser(STRANGER).post("/api/auth/logout-all", headers={"X-Admin-Token": fresh}).status_code == 200
    assert c.get("/api/auth/session").json()["signed_in"] is False


@pytest.mark.parametrize("change", [
    {"key": OTHER_KEY}, {"header": {"alg": "none"}}, {"header": {"alg": "HS256"}}, {"header": {"kid": "ec"}},
    {"header": {"crit": ["x"]}}, {"token": "a.b"}, {"token": "ă.b.c"}, {"extra": {"iss": "https://evil.example"}},
    {"extra": {"aud": "another-client"}}, {"extra": {"aud": [CLIENT, "another-client"]}}, {"extra": {"azp": "x"}},
    {"extra": {"exp": int(time.time()) - 3600}}, {"extra": {"exp": float("nan")}}, {"extra": {"iat": 9e12}},
    {"extra": {"nonce": "another"}}, {"extra": {"nonce": None}}, {"extra": {"sub": ""}}, {"extra": {"sub": 7}}],
    # The names are collected by each test worker on its own, so none may hold the time it was collected at.
    ids=lambda change: "an expired token" if type(change.get("extra", {}).get("exp")) is int
    else json.dumps(change, default=lambda _key: "another key", skipkeys=True)[:60])
def test_an_id_token_that_is_not_the_providers_word_for_this_sign_in_opens_nothing(idp, change):
    vars(idp).update(change)
    c = _browser()
    _refused(_back(c, idp.sign_in(_start(c))), 403, "could not be verified", c)


def test_the_answer_counts_only_in_the_browser_that_asked_and_only_once(idp, monkeypatch):
    mine, theirs = _browser(), _browser(STRANGER)
    address = idp.sign_in(_start(mine))
    _refused(_back(theirs, address), 400, "another browser", theirs)          # no cookie
    _start(theirs)
    _refused(_back(theirs, address), 400, "another browser", theirs)          # its own cookie, my state
    kept = dict(mine.cookies)
    assert _back(mine, address).status_code == 303
    assert "/realm/token" in idp.asked
    asked = len(idp.asked)
    mine.cookies.clear()
    mine.cookies.update(kept)                                                 # the same answer again
    _refused(_back(mine, address), 400, "already used", mine)
    late = _browser()
    address = idp.sign_in(_start(late))
    real = time.time
    monkeypatch.setattr(oidc, "_now", lambda: real() + oidc.FLOW_SECONDS + 1)
    _refused(_back(late, address), 400, "too long", late)
    assert len(idp.asked) == asked                                            # the provider was not asked


def test_a_cancelled_sign_in_and_another_providers_answer_open_nothing(idp):
    c = _browser()
    state = parse_qs(urlsplit(idp.sign_in(_start(c))).query)["state"][0]
    _refused(_back(c, f"/api/auth/oidc/callback?error=access_denied&state={state}"), 400, "not completed", c)
    _refused(_back(c, idp.sign_in(_start(c)) + "&iss=https%3A%2F%2Fevil.example"), 403, "another identity provider", c)


def test_the_session_ends_when_the_setting_or_the_owner_credential_that_let_it_in_does(idp, monkeypatch, hub):
    def signed_in(c):
        return c.get("/api/auth/session").json()["signed_in"]

    for change in (lambda: monkeypatch.setenv("JARVIS_OIDC_OWNER", "somebody-else"),
                   lambda: monkeypatch.setenv("JARVIS_OIDC_ISSUER", ""),
                   lambda: hub.revoke_all("admin", revoke_env=True)):
        monkeypatch.setenv("JARVIS_OIDC_OWNER", "owner-subject")
        monkeypatch.setenv("JARVIS_OIDC_ISSUER", idp.issuer)
        c = _browser()
        assert _back(c, idp.sign_in(_start(c))).status_code == 303 and signed_in(c)
        change()
        assert c.get("/api/admin/retention").status_code == 401
        assert not signed_in(c)


def test_the_provider_is_offered_only_where_the_owner_secret_would_be_taken(idp, monkeypatch):
    plain = TestClient(web.app, base_url="http://nerva.home.arpa", client=PHONE, follow_redirects=False)
    assert plain.post("/api/auth/oidc/start").json()["error"] == "https_required"
    assert plain.get("/api/auth/oidc/callback?code=x&state=y").status_code == 403
    assert _browser().post("/api/auth/oidc/start", headers={"Origin": "https://evil.example"}).status_code == 403
    monkeypatch.setattr(web, "ADMIN_TOKEN", "")
    assert _browser().post("/api/auth/oidc/start", headers=WRITE).json()["error"] == "no_owner_credential"
    assert _browser().get("/api/auth/oidc/callback?code=x&state=y").status_code == 409
    assert idp.asked == []


@pytest.mark.parametrize("setting", [
    {"JARVIS_OIDC_OWNER": " , "}, {"JARVIS_OIDC_CLIENT_ID": ""}, {"JARVIS_OIDC_ISSUER": "http://idp.example"},
    {"JARVIS_OIDC_ISSUER": "https://user:pw@idp.example"}, {"JARVIS_OIDC_ISSUER": "idp.example"},
    {"JARVIS_OIDC_ISSUER": "https://idp.example/?x=1"}, {"JARVIS_OIDC_ISSUER": ""}])
def test_an_incomplete_or_unsafe_setting_keeps_it_off(setting, monkeypatch, caplog):
    for name, value in setting.items():
        monkeypatch.setenv(name, value)
    c = _browser()
    assert [p["id"] for p in c.get("/api/auth/providers").json()["providers"]] == ["password", "code"]
    assert c.post("/api/auth/oidc/start", headers=WRITE).status_code == 409
    assert ("is off" in caplog.text) == (setting != {"JARVIS_OIDC_ISSUER": ""})


@pytest.mark.parametrize("wrong", [
    {"issuer": "https://evil.example"}, {"token_endpoint": "http://idp.example/token"}, {"jwks_uri": None}])
def test_a_discovery_document_of_somebody_else_or_with_an_open_endpoint_is_not_used(idp, wrong):
    idp.discovery = wrong
    c = _browser()
    assert [c.post("/api/auth/oidc/start", headers=WRITE).status_code for _ in range(5)] == [502] * 5
    assert len(idp.asked) == 1                     # and a stranger cannot make the hub ask again and again


def test_an_endpoint_the_document_names_may_not_lead_into_the_owners_network(idp):
    """It answers there too: only the host the owner typed is asked at a private address."""
    idp.discovery = {"token_endpoint": idp.issuer.replace("127.0.0.1", "localhost") + "/token"}
    c = _browser()
    _refused(_back(c, idp.sign_in(_start(c))), 502, "could not be reached", c)
    assert "/realm/token" not in idp.asked


def test_failed_sign_ins_are_counted_but_an_outage_is_not(idp):
    c = _browser(STRANGER)

    def bogus():
        address = _start(c)
        state = parse_qs(urlsplit(address).query)["state"][0]
        return _back(c, f"/api/auth/oidc/callback?code=guess&state={state}").status_code
    assert [bogus() for _ in range(4)] == [403] * 4
    address = idp.sign_in(_start(c))
    idp.down = True                                # the keys cannot be read
    assert _back(c, address).status_code == 502
    idp.down = False
    assert bogus() == 403
    asked = len(idp.asked)
    assert bogus() == 429 and len(idp.asked) == asked
    assert c.post("/api/auth/login", json={"secret": OWNER}, headers=WRITE).status_code == 429
    phone = _browser()
    assert _back(phone, idp.sign_in(_start(phone))).status_code == 303


def test_nothing_the_provider_sent_reaches_the_audit_or_the_log(idp, monkeypatch, caplog):
    rows = []
    monkeypatch.setattr(browser_auth, "submit_auth_event", lambda kind, **row: rows.append((kind, row)))
    caplog.set_level(logging.INFO)                 # what a hub writes, whatever an earlier test left
    c = _browser()
    address = idp.sign_in(_start(c))
    assert _back(c, address).status_code == 303
    idp.sub = "somebody"
    c = _browser()
    _back(c, idp.sign_in(_start(c)))
    assert [(kind, row["reason"], row["surface"]) for kind, row in rows] == [
        ("auth_success", "sign_in", "sign_in_provider"), ("auth_failure", "refused", "sign_in_provider")]
    # The browser of this test writes down the addresses it opens too; the hub asks nobody at ORIGIN.
    lines = [record.getMessage() for record in caplog.records
             if not (record.name == "httpx" and f" {ORIGIN}/" in record.getMessage())]
    assert any("/realm/token" in line for line in lines)      # the hub's own lines are read
    said = "\n".join(lines) + json.dumps(rows)
    query = parse_qs(urlsplit(address).query)
    assert not any(word in said for word in (CLIENT_PASS, "owner-subject", "somebody", "id_token", address,
                                             query["code"][0], query["state"][0]))
