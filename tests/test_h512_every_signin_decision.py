"""H512 — every sign-in, session and socket decision leaves a bounded row, with no secret in it.

``tests/test_auth_audit_events.py`` and ``tests/test_auth_audit_dedup.py`` prove the header
guards. This file proves the browser side of the acceptance sentence through the real app and
the owner's own reader (``GET /api/admin/audit``):

* each way a sign-in is refused, and each way a session ends or is refused, is a row with a
  reason of its own, so "missing" no longer covers an expired session or a stolen cookie;
* the second browser sign-in the hub serves (Nerva Workspace) and the WebSocket upgrades
  write into the same chain, marked with a closed ``surface`` value;
* only a wrong secret is a row each time. Every other refusal can be repeated for nothing,
  so identical ones are one row a minute with a count: they can neither fill the chain nor
  hide, because the count is written even when nothing follows;
* no row, and no byte of the database, holds a secret, cookie, CSRF value or typed text.
"""
import itertools
import json
import sys
import threading
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

repo_root = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(repo_root))
sys.path.insert(0, str(repo_root / "agents"))

from agents import web  # noqa: E402
from agents.core.routers import admin, browser_auth, hermes_runtime, kanban  # noqa: E402
from agents.core.security import auth_audit  # noqa: E402
from agents.core.security import browser_session as bs  # noqa: E402
from agents.core.security.audit import AuditLogger  # noqa: E402
from tests.support.workspace_fixtures import (  # noqa: E402, F401  (ws is a fixture)
    DEFAULT_PASSWORD,
    SETUP_CODE,
    db,
    seed_company,
    ws,
)
from tests.test_h509_network_signin_transport import (  # noqa: E402, F401  (_isolated is a fixture)
    FORWARDED_TO_LAN,
    LAN_HTTP,
    LAN_HTTPS,
    LISTED,
    OWNER,
    PHONE,
    Arrival,
    _browser,
    _isolated,
    _login,
)

PHONE_IP = PHONE[0]
CANARY = "synthetic-h512-canary-" + "q" * 24
WS = "/api/workspace"
OWNER_HEADER = {"X-Admin-Token": OWNER}


class Clock:
    """A controllable monotonic clock for the merge window."""

    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


@pytest.fixture
def trail(tmp_path, monkeypatch):
    """The hub's audit chain in a private file, the owner's reader on it, a fake clock."""
    auth_audit.flush_pending()
    path = tmp_path / "security" / "audit.db"
    path.parent.mkdir(parents=True, exist_ok=True)
    audit = AuditLogger(db_path=str(path))
    clock = Clock()
    monkeypatch.setattr(auth_audit, "_active_sink", lambda: audit)
    monkeypatch.setattr(auth_audit, "_dedup_clock", clock)
    monkeypatch.setattr(admin, "data_path", lambda *parts: path)

    def rows(client=PHONE_IP):
        """What the owner reads, oldest first, without the reads' own admissions."""
        auth_audit.flush_pending()
        assert audit.verify_chain() == (True, None)
        reader = TestClient(web.app, base_url="https://localhost", client=("127.0.0.9", 1))
        answer = reader.get("/api/admin/audit?limit=200", headers=OWNER_HEADER)
        assert answer.status_code == 200, answer.text
        auth_audit.flush_pending()
        found = [(row["event_type"], json.loads(row["summary"])) for row in answer.json()["rows"]]
        return [(kind, row) for kind, row in reversed(found) if row.get("client") == client]

    def later():
        """The window is over. The writer has nothing left to take when the clock moves: with a row
        still queued it would write the counts before the test's next request, as rows of their own."""
        auth_audit.flush_pending()
        clock.now += auth_audit._DEDUP_WINDOW

    yield SimpleNamespace(audit=audit, clock=clock, path=path, rows=rows, later=later)
    auth_audit.flush_pending()


def _short(rows):
    return [(kind, row["tier"], row["reason"], row.get("surface", "")) for kind, row in rows]


def _bytes(path):
    return b"".join(p.read_bytes() for p in path.parent.glob(path.name + "*"))


# ── the owner's sign-in ──────────────────────────────────────────────────────────────

def _post_login(c, arrival=LAN_HTTPS, **kw):
    headers = {"Origin": arrival.origin, "Content-Type": "application/json", **kw.pop("headers", {})}
    return c.post("/api/auth/login", headers=headers, **kw)


REFUSED = {
    "another site": (403, "origin", lambda c: _post_login(
        c, json={"secret": CANARY}, headers={"Origin": "https://evil.example"})),
    "a form post": (415, "malformed", lambda c: _post_login(
        c, content=f"secret={CANARY}", headers={"Content-Type": "text/plain"})),
    "not JSON": (422, "malformed", lambda c: _post_login(c, content="{" + CANARY)),
    "no secret": (422, "malformed", lambda c: _post_login(c, json={"other": CANARY})),
    "too large": (413, "malformed", lambda c: _post_login(c, json={"secret": CANARY * 400})),
    "a wrong secret": (401, "invalid", lambda c: _post_login(c, json={"secret": CANARY})),
}


@pytest.mark.parametrize("case", REFUSED)
def test_each_refused_sign_in_is_a_row_the_owner_can_read(trail, case):
    status, reason, send = REFUSED[case]
    answer = send(_browser(LAN_HTTPS, app=web.app))
    assert answer.status_code == status, answer.text
    assert trail.rows() == [("auth_failure", {
        "tier": "admin", "outcome": "failure", "reason": reason, "client": PHONE_IP})]
    assert CANARY.encode() not in _bytes(trail.path)


def test_a_sign_in_refused_for_its_network_is_a_row(trail):
    assert _login(_browser(LAN_HTTP, app=web.app), LAN_HTTP).status_code == 403
    assert _short(trail.rows()) == [("auth_failure", "admin", "https_required", "")]
    assert OWNER.encode() not in _bytes(trail.path)


def test_a_sign_in_to_a_hub_with_no_owner_secret_is_a_row(trail, monkeypatch):
    with monkeypatch.context() as patched:      # the reader below needs the owner again
        patched.setattr(web, "ADMIN_TOKEN", "")
        answer = _post_login(_browser(LAN_HTTPS, app=web.app), json={"secret": CANARY})
    assert answer.status_code == 409
    assert _short(trail.rows()) == [("auth_failure", "admin", "no_credential", "")]


def test_the_row_names_the_browser_a_listed_proxy_vouches_for(trail):
    behind = Arrival("listed TLS proxy", ("127.0.0.1", 50000), f"http://{LISTED}",
                     f"https://{LISTED}",
                     {"X-Forwarded-For": PHONE_IP, "X-Forwarded-Proto": "https"}, True)
    c = _browser(behind, app=web.app)
    assert _login(c, behind, secret=CANARY).status_code == 401
    assert c.get("/api/admin/audit", headers={"X-Admin-Token": CANARY}).status_code == 401
    assert _short(trail.rows()) == [("auth_failure", "admin", "invalid", "")] * 2


def test_every_tested_wrong_secret_is_a_row_past_the_hub_wide_limit(trail, monkeypatch):
    """Past the limit a wrong secret is answered 429, but it was still compared: a brute force
    leaves one row a guess. Only a refusal that compared nothing is merged as throttled."""
    monkeypatch.setenv(bs.INSECURE_SIGNIN_ENV, "1")
    guesses = bs.LOGIN_GLOBAL_LIMIT + 12
    relayed = _browser(FORWARDED_TO_LAN, app=web.app)   # its browsers share one address
    statuses = [_login(relayed, FORWARDED_TO_LAN, f"{CANARY}-{i}").status_code
                for i in range(guesses)]
    assert statuses == [401] * bs.LOGIN_GLOBAL_LIMIT + [429] * 12
    assert _login(relayed, FORWARDED_TO_LAN).status_code == 200   # so each one was tested
    assert _short(trail.rows("127.0.0.1")) == [
        ("auth_failure", "admin", "invalid", "")] * guesses + [("auth_success", "admin", "sign_in", "")]
    assert CANARY.encode() not in _bytes(trail.path)


#: What a person can type or paste that ASCII cannot hold, and half of a character pair,
#: which only an escape can send.
OTHER_LETTERS = ("parol\u0103-gre\u0219it\u0103", "p\u2014dash", "caf\u00e9", "\U0001f511", "\ud800")


def test_a_wrong_secret_in_any_letters_is_a_row_and_counts(trail):
    c = _browser(LAN_HTTPS, app=web.app)
    answers = [_post_login(c, content=json.dumps({"secret": secret})) for secret in OTHER_LETTERS]
    assert [(a.status_code, a.json()["error"]) for a in answers] == [(401, "invalid_secret")] * 5
    assert _post_login(c, json={"secret": "sixth"}).status_code == 429
    assert [row["reason"] for _kind, row in trail.rows()] == ["invalid"] * 5 + ["throttled"]


@pytest.mark.parametrize(("path", "header", "tier"), [
    ("/api/admin/audit", "X-Admin-Token", "admin"), ("/api/toolrpc/tools", "X-Admin-Token", "user"),
    ("/api/toolrpc/tools", "X-User-Token", "user")])
def test_a_wrong_header_in_any_letters_is_a_row_each_time(trail, path, header, tier, monkeypatch):
    monkeypatch.setattr(web, "USER_TOKEN", "synthetic-h512-guest")
    monkeypatch.setattr(web, "RATE_LIMIT_PER_MIN", 100)   # its middleware reads the header too
    c = _browser(LAN_HTTPS, app=web.app)
    for wrong in ("caf\u00e9", "parol\u0103"):
        assert c.get(path, headers={header.encode(): wrong.encode()}).status_code == 401
    assert _short(trail.rows()) == [("auth_failure", tier, "invalid", "")] * 2


def test_a_sign_in_nested_past_the_parsers_stack_is_a_malformed_one(trail, monkeypatch):
    def too_deep(_raw):
        raise RecursionError
    monkeypatch.setattr(browser_auth, "json", SimpleNamespace(loads=too_deep))
    assert _post_login(_browser(LAN_HTTPS, app=web.app), content="[" * 8000).status_code == 422
    assert _short(trail.rows()) == [("auth_failure", "admin", "malformed", "")]


def test_a_sign_in_refused_before_its_secret_is_compared_is_merged(trail):
    c = _browser(LAN_HTTPS, app=web.app)
    for _ in range(bs.LOGIN_IP_LIMIT):
        assert _login(c, LAN_HTTPS, CANARY).status_code == 401
    for _ in range(4):
        assert _login(c, LAN_HTTPS).status_code == 429   # the right secret too
    assert _short(trail.rows()) == [("auth_failure", "admin", "invalid", "")] * bs.LOGIN_IP_LIMIT + [
        ("auth_failure", "admin", "throttled", "")]


# ── the owner's session ──────────────────────────────────────────────────────────────

def _signed_in():
    c = _browser(LAN_HTTPS, app=web.app)
    login = _login(c, LAN_HTTPS)
    assert login.status_code == 200, login.text
    return c, login.json()["csrf"]


def _read(c):
    return c.get("/api/admin/audit?limit=1")


def _age_sessions(seconds):
    store = bs.get_session_store()
    store._conn.execute("UPDATE sessions SET last_seen_at = last_seen_at - ?", (seconds,))
    store._conn.commit()
    store._cache.clear()


def test_a_session_is_followed_from_sign_in_to_sign_out(trail):
    c, csrf = _signed_in()
    assert _read(c).status_code == 200
    _age_sessions(bs.TOUCH_INTERVAL_SECONDS + 1)
    assert c.get("/api/auth/session").json()["signed_in"] is True   # extends the idle clock
    assert c.get("/api/auth/session").json()["signed_in"] is True   # too soon: extends nothing
    assert c.post("/api/auth/logout", headers={"Origin": LAN_HTTPS.origin}).status_code == 200
    rows = trail.rows()
    assert _short(rows) == [
        ("auth_success", "admin", "sign_in", ""), ("auth_success", "admin", "session", ""),
        ("auth_success", "admin", "session_refresh", ""), ("auth_success", "admin", "sign_out", "")]
    assert csrf.encode() not in _bytes(trail.path)


def _expire(c):
    _age_sessions(bs.IDLE_SECONDS + 1)


def _sign_out_everywhere(c):
    bs.get_session_store().revoke_all()


def _rotate_owner_secret(c):
    web.ADMIN_TOKEN = "synthetic-h512-new-owner-" + "z" * 32


def _invent_a_cookie(c):
    c.cookies.clear()
    c.cookies.set(bs.HOST_SESSION_COOKIE, "A" * 43)


@pytest.mark.parametrize("end", [_expire, _sign_out_everywhere, _rotate_owner_secret,
                                 _invent_a_cookie], ids=lambda f: f.__name__.strip("_"))
def test_a_cookie_with_no_live_session_is_told_apart_from_no_credential(trail, end, monkeypatch):
    c, _csrf = _signed_in()
    end(c)
    cookie = c.cookies.get(bs.HOST_SESSION_COOKIE)
    refused = _read(c)
    monkeypatch.setattr(web, "ADMIN_TOKEN", OWNER)   # the owner reads the trail again
    assert refused.status_code == 401
    trail.later()
    assert c.get("/api/auth/session").json()["signed_in"] is False
    c.cookies.clear()
    assert _read(c).status_code == 401
    assert _short(trail.rows())[1:] == [
        ("auth_failure", "admin", "session_invalid", ""),
        ("auth_failure", "admin", "session_invalid", ""),
        ("auth_failure", "admin", "missing", "")]
    assert cookie.encode() not in _bytes(trail.path)
    assert bs.token_hash(cookie).encode() not in _bytes(trail.path)


def test_a_live_cookie_used_wrongly_says_how(trail, monkeypatch):
    monkeypatch.setenv(bs.INSECURE_SIGNIN_ENV, "1")
    c = _browser(LAN_HTTP, app=web.app)
    assert _login(c, LAN_HTTP).status_code == 200
    # A write without the session's CSRF value, a replay without browser evidence, and the
    # same cookie once the owner's plain-HTTP opt-in is gone.
    assert c.post("/api/auth/logout-all", headers={"Origin": LAN_HTTP.origin}).status_code == 403
    c.headers.pop("Sec-Fetch-Site")
    assert _read(c).status_code == 401
    monkeypatch.delenv(bs.INSECURE_SIGNIN_ENV)
    assert _read(c).status_code == 401
    assert _short(trail.rows())[1:] == [
        ("auth_failure", "admin", "csrf", ""), ("auth_failure", "admin", "origin", ""),
        ("auth_failure", "admin", "https_required", "")]


def test_reading_or_ending_a_session_with_a_dead_cookie_is_a_row(trail):
    c, _csrf = _signed_in()
    assert c.get("/api/auth/session").json()["signed_in"] is True
    bs.get_session_store().revoke_all()
    gone = c.post("/api/auth/logout", headers={"Origin": LAN_HTTPS.origin})
    assert gone.json() == {"signed_in": False, "revoked": False}
    assert _short(trail.rows())[1:] == [("auth_success", "admin", "session", ""),
                                        ("auth_failure", "admin", "session_invalid", "")]


def test_another_site_trying_to_sign_the_owner_out_is_a_row(trail):
    c, _csrf = _signed_in()
    assert c.post("/api/auth/logout", headers={"Origin": "https://evil.example"}).status_code == 403
    assert _short(trail.rows())[1:] == [("auth_failure", "admin", "origin", "")]


# ── repeats are merged, counted and never lost ───────────────────────────────────────

def _forge(n, client="10.0.0.9", reason="origin"):
    for _ in range(n):
        auth_audit.submit_auth_event("auth_failure", tier="admin", reason=reason, client=client,
                                     secret=CANARY)


def _chain(trail):
    auth_audit.flush_pending()
    assert trail.audit.verify_chain() == (True, None)
    found = [json.loads(e.content_preview) for e in reversed(trail.audit.query(limit=500))]
    return [(r["reason"], r["client"], r.get("repeated", 0)) for r in found]


def test_twenty_forged_sign_ins_are_two_rows_and_a_count(trail):
    c = _browser(LAN_HTTPS, app=web.app)
    for _ in range(20):
        assert REFUSED["another site"][2](c).status_code == 403
    trail.later()
    assert REFUSED["another site"][2](c).status_code == 403
    rows = trail.rows()
    assert [row.get("repeated") for _kind, row in rows] == [None, 19]
    assert _short(rows) == [("auth_failure", "admin", "origin", "")] * 2


def _refuse_again(trail, send, status, times):
    """*times* identical refusals inside one window, then one more after it."""
    for _ in range(times):
        assert send().status_code == status
    trail.later()
    assert send().status_code == status
    return trail.rows()


@pytest.mark.parametrize("kind", ["owner route", "guest route", "no owner secret", "csrf"])
def test_a_flood_that_tests_no_secret_costs_the_chain_two_rows(trail, kind, monkeypatch):
    """Anonymous requests, a hub closed to the network, and a cookie write without its CSRF
    value: whoever repeats them gets a count, not a row each."""
    c, skip = _browser(LAN_HTTPS, app=web.app), 0
    status, reason, tier, path = 401, "missing", "admin", "/api/admin/audit"
    if kind == "guest route":
        monkeypatch.setattr(web, "USER_TOKEN", "synthetic-h512-guest-" + "g" * 24)
        tier, path = "user", "/api/toolrpc/tools"
    elif kind == "no owner secret":
        status, reason, tier, path = 403, "network_disabled", "user", "/api/toolrpc/tools"
    elif kind == "csrf":
        (c, _csrf), skip, status, reason = _signed_in(), 1, 403, "csrf"

    def send():
        if kind == "csrf":
            return c.post("/api/auth/logout-all", headers={"Origin": LAN_HTTPS.origin})
        return c.get(path)

    rows = _refuse_again(trail, send, status, 20)[skip:]
    assert _short(rows) == [("auth_failure", tier, reason, "")] * 2
    assert [row.get("repeated") for _kind, row in rows] == [None, 19]


def test_only_a_wrong_secret_is_a_row_each_time():
    """A reason added later is merged too, unless this list says otherwise on purpose."""
    admissions = {"credential", "admin_credential", "session", "session_refresh", "local_bypass",
                  "sign_in", "sign_out"}
    changes = {"issue", "rotate", "revoke"}
    assert auth_audit._REASONS - admissions - changes - auth_audit._REPEATABLE_REASONS == {"invalid"}


def test_the_count_is_written_even_when_that_client_never_returns(trail):
    _forge(5)
    trail.later()
    _forge(1, client="10.0.0.10")   # anyone's next event is enough
    assert _chain(trail) == [("origin", "10.0.0.9", 0), ("origin", "10.0.0.9", 3),
                             ("origin", "10.0.0.10", 0)]
    trail.later()
    _forge(1, client="10.0.0.11")
    assert len(_chain(trail)) == 4          # written once
    assert set(auth_audit._refusals) == {k for k in auth_audit._refusals if k[2] == "10.0.0.11"}


def test_the_count_is_written_with_no_later_event_at_all(trail, monkeypatch):
    written = threading.Event()
    log = trail.audit.log

    def log_and_tell(event):
        log(event)
        if "repeated" in event.content_preview:
            written.set()

    monkeypatch.setattr(trail.audit, "log", log_and_tell)
    monkeypatch.setattr(auth_audit, "_SWEEP_SECONDS", 0.05)
    _forge(3)
    auth_audit.flush_pending()
    trail.later()
    assert written.wait(timeout=5)
    assert _chain(trail) == [("origin", "10.0.0.9", 0), ("origin", "10.0.0.9", 1)]


def test_a_guessed_secret_is_never_merged_and_a_merged_refusal_hides_no_admission(trail):
    _forge(4, reason="invalid")
    _forge(2)
    for _ in range(2):
        auth_audit.submit_auth_event("auth_success", tier="user", reason="credential",
                                     client="10.0.0.9")
    _forge(3)
    auth_audit.submit_auth_event("auth_success", tier="user", reason="credential", client="10.0.0.9")
    assert _chain(trail) == [("invalid", "10.0.0.9", 0)] * 4 + [
        ("origin", "10.0.0.9", 0), ("credential", "10.0.0.9", 0)]


def _header_secrets(trail, monkeypatch, wrong):
    """The failures on the trail after ten requests with *wrong* for one header secret beside the other,
    right one, and an eleventh a window later."""
    guest = "synthetic-h512-guest-" + "g" * 24
    monkeypatch.setattr(web, "USER_TOKEN", guest)
    c, sent = _browser(LAN_HTTPS, app=web.app), itertools.count()

    def send():
        stale = f"synthetic-h512-wrong-{next(sent)}"
        return c.get("/api/toolrpc/tools", headers={**OWNER_HEADER, "X-User-Token": stale} if wrong == "guest"
                     else {"X-Admin-Token": stale, "X-User-Token": guest})

    rows = [row for kind, row in _refuse_again(trail, send, 200, 10) if kind == "auth_failure"]
    assert {(row["tier"], row["reason"]) for row in rows} == {("user" if wrong == "guest" else "admin", "invalid")}
    return [row.get("repeated") for row in rows]


def test_a_wrong_owner_secret_beside_the_right_guest_token_is_a_row_each_time(trail, monkeypatch):
    assert _header_secrets(trail, monkeypatch, "owner") == [None] * 11


@pytest.mark.parametrize("writer", ["as it comes", "first"])
def test_a_wrong_guest_token_beside_the_right_owner_secret_is_counted(trail, monkeypatch, writer):
    """The one header secret whose refusals are merged although each differs: it gains nothing.

    The owner's own admission is a row just before the refusal in the same request. The writer that
    takes it writes a count whose window is over at once, as a row of its own; when the refusal is
    quicker, its row carries the count. Either way eleven refusals are counted, in at most three rows."""
    if writer == "first":
        submit = web.submit_auth_event

        def written_at_once(*args, **fields):
            submit(*args, **fields)
            auth_audit.flush_pending()

        monkeypatch.setattr(web, "submit_auth_event", written_at_once)
    carried, on_its_own = [None, 9], [None, 8, None]
    assert _header_secrets(trail, monkeypatch, "guest") in ([on_its_own] if writer == "first" else [carried, on_its_own])


def test_racing_refusals_are_one_row_and_an_exact_count(trail):
    barrier = threading.Barrier(8)

    def refuse():
        barrier.wait(timeout=5)
        _forge(10)

    threads = [threading.Thread(target=refuse) for _ in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=5)
    trail.later()
    _forge(1)
    assert _chain(trail) == [("origin", "10.0.0.9", 0), ("origin", "10.0.0.9", 79)]


def test_a_full_table_costs_rows_and_never_loses_a_count(trail):
    _forge(3, client="10.9.9.9")
    for i in range(auth_audit._DEDUP_MAX + 20):
        _forge(1, client=f"10.1.{i // 200}.{i % 200 + 1}")
        if i % 32 == 31:
            auth_audit.flush_pending()
    assert len(auth_audit._refusals) == auth_audit._DEDUP_MAX
    assert CANARY not in repr(auth_audit._refusals)
    trail.later()
    _forge(1, client="10.2.0.1")
    chain = _chain(trail)
    assert chain.count(("origin", "10.9.9.9", 1)) == 1
    assert len(chain) == auth_audit._DEDUP_MAX + 20 + 3
    assert auth_audit._refusals == {}


def test_a_count_waits_when_the_queue_is_full(trail, monkeypatch):
    _forge(4)
    auth_audit.flush_pending()
    entered, release = threading.Event(), threading.Event()
    log = trail.audit.log

    def slow(event):
        entered.set()
        release.wait(timeout=5)
        log(event)

    monkeypatch.setattr(trail.audit, "log", slow)
    try:
        _forge(1, client="10.0.0.7", reason="invalid")
        assert entered.wait(timeout=5)
        _forge(63, client="10.0.0.7", reason="invalid")
        trail.clock.now += auth_audit._DEDUP_WINDOW   # the writer is held in slow()
        _forge(1)      # no slot: the refusal joins the count instead of being lost
    finally:
        release.set()
    auth_audit.flush_pending()
    _forge(1)
    assert [row for row in _chain(trail) if row[1] == "10.0.0.9"] == [
        ("origin", "10.0.0.9", 0), ("origin", "10.0.0.9", 3), ("origin", "10.0.0.9", 0)]


def test_refusals_merged_behind_a_first_row_that_found_no_slot_are_still_counted(trail, monkeypatch):
    """The first refusal claims the key, then finds the queue full; the ones that merged into
    it in between must not vanish with it."""
    real, taken = auth_audit._slots.acquire, []

    def full(blocking=True):
        if taken:
            return real(blocking=blocking)
        taken.append(1)
        _forge(5)          # other threads' refusals, merged behind the row being queued
        return False

    monkeypatch.setattr(auth_audit._slots, "acquire", full)
    _forge(1)
    assert _chain(trail) == []
    _forge(1, client="10.0.0.77")      # anyone's next event writes the count
    assert _chain(trail) == [("origin", "10.0.0.9", 5), ("origin", "10.0.0.77", 0)]
    _forge(1)
    assert _chain(trail)[2:] == [("origin", "10.0.0.9", 0)]


def test_an_audit_that_cannot_write_changes_no_decision(trail, monkeypatch):
    def broken(event):
        raise OSError("disk full")

    monkeypatch.setattr(trail.audit, "log", broken)
    c, _csrf = _signed_in()
    assert _read(c).status_code == 200
    for send in (REFUSED["another site"], REFUSED["a wrong secret"]):
        assert send[2](c).status_code == send[0]
    auth_audit.flush_pending()


# ── Nerva Workspace ──────────────────────────────────────────────────────────────────

@pytest.fixture
def company(ws, monkeypatch):  # noqa: F811
    monkeypatch.setenv("JARVIS_TRUSTED_PROXIES", "127.0.0.1")
    monkeypatch.delenv(bs.INSECURE_SIGNIN_ENV, raising=False)
    return seed_company(db())


def _ws_login(c, email, password=DEFAULT_PASSWORD, arrival=LAN_HTTPS, **headers):
    return c.post(f"{WS}/login", json={"email": email, "password": password},
                  headers={"Origin": arrival.origin, **headers})


def test_workspace_sign_in_decisions_are_in_the_hubs_trail(company, trail):
    c = _browser(LAN_HTTPS, app=web.app)
    email = company.admin.email
    assert _ws_login(c, email, CANARY).status_code == 401
    assert _ws_login(c, CANARY, CANARY).status_code == 401
    assert _ws_login(c, email, **{"Origin": "https://evil.example",
                                  "Sec-Fetch-Site": "cross-site"}).status_code == 403
    assert c.post(f"{WS}/login", json={"email": email},
                  headers={"Origin": LAN_HTTPS.origin}).status_code == 422
    assert _ws_login(_browser(LAN_HTTP, app=web.app), email, arrival=LAN_HTTP).status_code == 403
    signed_in = _ws_login(c, email)
    assert signed_in.status_code == 200
    csrf = signed_in.json()["csrf_token"]
    for _ in range(3):
        assert c.get(f"{WS}/me").status_code == 200
    assert c.post(f"{WS}/logout", headers={"Origin": LAN_HTTPS.origin}).status_code == 403
    cookie = c.cookies.get("nerva_ws_session")
    assert c.post(f"{WS}/logout", headers={"Origin": LAN_HTTPS.origin,
                                          "X-CSRF-Token": csrf}).status_code == 204
    assert c.get(f"{WS}/me").status_code == 401
    c.cookies.set("nerva_ws_session", cookie, path=WS)
    assert c.get(f"{WS}/me").status_code == 401
    rows = trail.rows()
    assert {(row["tier"], row["surface"]) for _kind, row in rows} == {("user", "workspace")}
    assert [(row["outcome"], row["reason"]) for _kind, row in rows] == [
        ("failure", "invalid"), ("failure", "invalid"), ("failure", "origin"),
        ("failure", "malformed"), ("failure", "https_required"), ("success", "sign_in"),
        ("success", "session"), ("failure", "csrf"), ("success", "session"),
        ("success", "sign_out"), ("failure", "missing"), ("failure", "session_invalid")]
    stored = _bytes(trail.path)
    for private in (CANARY, email, DEFAULT_PASSWORD, csrf, cookie):
        assert private.encode() not in stored


def test_anonymous_workspace_requests_cannot_fill_the_trail(company, trail):
    c = _browser(LAN_HTTPS, app=web.app)
    rows = _refuse_again(trail, lambda: c.get(f"{WS}/me"), 401, 20)
    assert _short(rows) == [("auth_failure", "user", "missing", "workspace")] * 2
    assert [row.get("repeated") for _kind, row in rows] == [None, 19]


def _workspace_session(company):
    c = _browser(LAN_HTTPS, app=web.app)
    assert _ws_login(c, company.admin.email).status_code == 200
    return c


def test_reopening_the_workspace_is_a_session_use_and_a_refresh(company, trail):
    """The page's first call is GET /session: what it finds is a decision like any other."""
    c = _workspace_session(company)
    conn = db()
    conn.execute("UPDATE sessions SET last_seen_at = last_seen_at - 600")
    conn.commit()
    for _ in range(3):
        assert c.get(f"{WS}/session").json()["authenticated"] is True
    assert _short(trail.rows())[1:] == [
        ("auth_success", "user", "session_refresh", "workspace"),
        ("auth_success", "user", "session", "workspace")]


def _ws_expire(company):
    db().execute("UPDATE sessions SET expires_at = 1")


def _ws_revoke(company):
    db().execute("UPDATE sessions SET revoked_at = 1")


def _ws_disable(company):
    db().execute("UPDATE users SET status = 'disabled' WHERE id = ?", (company.admin.id,))


@pytest.mark.parametrize("end", [_ws_expire, _ws_revoke, _ws_disable],
                         ids=lambda f: f.__name__[4:])
def test_reopening_the_workspace_with_a_dead_cookie_is_a_row(company, trail, end):
    c = _workspace_session(company)
    end(company)
    db().commit()
    cookie = c.cookies.get("nerva_ws_session")
    assert c.get(f"{WS}/session").json()["authenticated"] is False
    assert _short(trail.rows())[1:] == [("auth_failure", "user", "session_invalid", "workspace")]
    assert cookie.encode() not in _bytes(trail.path)
    c.cookies.clear()
    trail.later()
    assert c.get(f"{WS}/session").json()["authenticated"] is False   # nobody claimed anything
    assert len(trail.rows()) == 2


def test_reopening_the_workspace_over_plain_http_with_a_cookie_says_why(company, trail, monkeypatch):
    monkeypatch.setenv(bs.INSECURE_SIGNIN_ENV, "1")
    c = _browser(LAN_HTTP, app=web.app)
    assert _ws_login(c, company.admin.email, arrival=LAN_HTTP).status_code == 200
    monkeypatch.delenv(bs.INSECURE_SIGNIN_ENV)
    assert c.get(f"{WS}/session").json()["authenticated"] is False
    assert _short(trail.rows())[1:] == [("auth_failure", "user", "https_required", "workspace")]


def test_signing_out_another_device_is_a_row(company, trail):
    first, second = _workspace_session(company), _workspace_session(company)
    third = _workspace_session(company)
    write = {"Origin": LAN_HTTPS.origin,
             "X-CSRF-Token": third.get(f"{WS}/session").json()["csrf_token"]}
    others = [s["id"] for s in third.get(f"{WS}/me/sessions").json()["sessions"] if not s["current"]]
    assert third.delete(f"{WS}/me/sessions/{others[0]}", headers=write).status_code == 204
    assert third.post(f"{WS}/me/sessions/revoke-others", json={}, headers=write
                      ).json() == {"revoked": 1}
    assert third.post(f"{WS}/me/sessions/revoke-others", json={}, headers=write
                      ).json() == {"revoked": 0}   # nobody was signed out: no row
    for gone in (first, second):
        assert gone.get(f"{WS}/session").json()["authenticated"] is False
    assert [r for r in _short(trail.rows()) if r[2] in ("sign_out", "session_invalid")] == [
        ("auth_success", "user", "sign_out", "workspace")] * 2 + [
        ("auth_failure", "user", "session_invalid", "workspace")]


def test_a_guessed_link_is_a_row_and_a_real_one_opens_nothing_yet(company, trail):
    from agents.core.workspace import auth as ws_auth
    from agents.core.workspace.db import tx
    conn = db()
    with tx(conn):
        token, _ = ws_auth.issue_invite(conn, company.admin.id, purpose="reset", created_by=None)
    origin = {"Origin": LAN_HTTPS.origin}
    c = _browser(LAN_HTTPS, app=web.app)
    lookup = f"{WS}/invites/lookup"
    for _ in range(2):
        assert c.post(lookup, json={"token": CANARY}, headers=origin).status_code == 404
    assert c.post(lookup, json={"token": token}, headers=origin).status_code == 200
    assert c.post(lookup, json={"token": token}, headers={
        "Origin": "https://evil.example", "Sec-Fetch-Site": "cross-site"}).status_code == 403
    assert _browser(LAN_HTTP, app=web.app).post(
        lookup, json={"token": token}, headers={"Origin": LAN_HTTP.origin}).status_code == 403
    assert _short(trail.rows()) == [
        ("auth_failure", "user", reason, "workspace")
        for reason in ("invalid", "invalid", "origin", "https_required")]
    assert CANARY.encode() not in _bytes(trail.path) and token.encode() not in _bytes(trail.path)


def test_workspace_setup_and_links_are_decisions_too(ws, trail, monkeypatch):  # noqa: F811
    c = _browser(LAN_HTTPS, app=web.app)
    body = {"setup_code": CANARY, "org_name": "Example SRL", "name": "Ana",
            "email": "ana@example.com", "password": DEFAULT_PASSWORD, "locale": "ro"}
    origin = {"Origin": LAN_HTTPS.origin}
    assert c.post(f"{WS}/setup", json=body, headers=origin).status_code == 403
    assert c.post(f"{WS}/setup", json={**body, "setup_code": SETUP_CODE},
                  headers=origin).status_code == 201
    assert c.post(f"{WS}/invites/accept", json={"token": CANARY, "password": DEFAULT_PASSWORD},
                  headers=origin).status_code == 404
    # Company SSO is off: there was nothing to decide, so there is no row.
    assert c.post(f"{WS}/login/sso", json={}, headers=origin).status_code == 404
    assert _short(trail.rows()) == [
        ("auth_failure", "user", "invalid", "workspace"),
        ("auth_success", "user", "sign_in", "workspace"),
        ("auth_failure", "user", "invalid", "workspace")]
    assert CANARY.encode() not in _bytes(trail.path)


def test_a_caller_that_is_not_the_sso_proxy_cannot_fill_the_trail(company, trail, monkeypatch):
    monkeypatch.setenv("NERVA_WORKSPACE_SSO_HEADER", "X-Example-Email")
    monkeypatch.setenv("NERVA_WORKSPACE_SSO_SECRET", "synthetic-proxy-key-" + "p" * 24)
    c = _browser(LAN_HTTPS, app=web.app)
    for _ in range(20):
        answer = c.post(f"{WS}/login/sso", json={}, headers={
            "Origin": LAN_HTTPS.origin, "X-Example-Email": company.admin.email})
        assert answer.status_code == 401
    assert _short(trail.rows()) == [("auth_failure", "user", "no_identity", "workspace")]


def test_a_guessed_proxy_secret_is_a_row_each_time(company, trail, monkeypatch):
    """The value the company proxy proves itself with is a secret like any other: a wrong one
    is never merged, a request that carries none is."""
    key = "synthetic-proxy-key-" + "p" * 24
    monkeypatch.setenv("NERVA_WORKSPACE_SSO_HEADER", "X-Example-Email")
    monkeypatch.setenv("NERVA_WORKSPACE_SSO_SECRET", key)
    behind = Arrival("listed TLS proxy", ("127.0.0.1", 50000), f"http://{LISTED}",
                     f"https://{LISTED}",
                     {"X-Forwarded-For": PHONE_IP, "X-Forwarded-Proto": "https"}, True)
    c = _browser(behind, app=web.app)
    for sent in (CANARY, CANARY, None, None, key):
        headers = {"Origin": behind.origin, "X-Example-Email": "" if sent == key else "a@example.com"}
        if sent:
            headers["X-Nerva-Proxy-Secret"] = sent
        assert c.post(f"{WS}/login/sso", json={}, headers=headers).status_code == 401
    assert [row["reason"] for _kind, row in trail.rows()] == ["invalid", "invalid", "no_identity"]
    assert CANARY.encode() not in _bytes(trail.path)


def test_a_password_change_refused_for_too_many_guesses_is_a_row(company, trail):
    c = _workspace_session(company)
    csrf = c.get(f"{WS}/session").json()["csrf_token"]
    answers = [c.post(f"{WS}/me/password", headers={"Origin": LAN_HTTPS.origin, "X-CSRF-Token": csrf},
                      json={"current_password": CANARY, "new_password": DEFAULT_PASSWORD + "2"}
                      ).status_code for _ in range(7)]
    assert answers == [403] * 5 + [429] * 2
    assert [row["reason"] for _kind, row in trail.rows() if row["outcome"] == "failure"] == [
        "invalid"] * 5 + ["throttled"]


# ── WebSocket upgrades ───────────────────────────────────────────────────────────────

SOCKETS = {"kanban": (kanban.router, "/api/kanban/events", "nerva-kanban"),
           "hermes": (hermes_runtime.router, "/api/hermes/ws", hermes_runtime.PROTOCOL)}


@pytest.mark.parametrize("name", SOCKETS)
def test_a_refused_socket_is_a_row_marked_websocket(trail, name):
    router, path, protocol = SOCKETS[name]
    app = FastAPI()
    app.include_router(router)
    c = TestClient(app, base_url="http://127.0.0.1:8080", client=PHONE)
    own = {"Host": "127.0.0.1:8080", "Origin": "http://127.0.0.1:8080"}
    attempts = (
        ({**own, "Origin": "https://evil.example"}, [protocol]),
        (own, [f"nerva-admin.{CANARY}"]),                      # without the socket's protocol
        (own, [protocol, f"nerva-ticket.{CANARY}"]),
        (own, [protocol]),
        ({**own, "Host": "rebound.attacker.example"}, [protocol]),
    )
    for headers, protocols in attempts:
        with (pytest.raises(WebSocketDisconnect) as closed,
              c.websocket_connect(path, headers={**headers}, subprotocols=protocols)):
            pass
        assert closed.value.code == 1008
    assert _short(trail.rows()) == [
        ("auth_failure", "admin", "origin", "websocket"),
        ("auth_failure", "admin", "malformed", "websocket"),
        ("auth_failure", "admin", "invalid", "websocket"),
        ("auth_failure", "admin", "missing", "websocket")]
    assert CANARY.encode() not in _bytes(trail.path)


@pytest.mark.parametrize("name", SOCKETS)
def test_a_socket_secret_in_other_letters_is_a_row_too(trail, name):
    """As a header it is compared; as a subprotocol, which is ASCII, it is malformed."""
    router, path, protocol = SOCKETS[name]
    app = FastAPI()
    app.include_router(router)

    async def as_the_server_hands_it_over(scope, receive, send):
        if scope["type"] == "websocket" and "x-as-protocol" in dict(scope["headers"]).get(b"cookie", b"").decode():
            scope["subprotocols"] = [protocol, "nerva-admin.caf\u00e9"]
        await app(scope, receive, send)

    c = TestClient(as_the_server_hands_it_over, base_url="http://127.0.0.1:8080", client=PHONE)
    for extra in ({b"x-admin-token": b"caf\xe9"}, {b"cookie": b"x-as-protocol=1"}):
        with (pytest.raises(WebSocketDisconnect) as closed,
              c.websocket_connect(path, headers=httpx.Headers({b"host": b"127.0.0.1:8080", **extra}),
                                  subprotocols=[protocol])):
            pass
        assert closed.value.code == 1008
    assert _short(trail.rows()) == [("auth_failure", "admin", reason, "websocket")
                                    for reason in ("invalid", "malformed")]


def test_the_surface_is_one_of_a_closed_set(trail):
    for surface in ("mcp", "workspace", "websocket", CANARY, ["mcp"], None):
        auth_audit.submit_auth_event("auth_failure", tier="user", reason="invalid",
                                     client="10.0.0.9", surface=surface)
    auth_audit.submit_auth_event("auth_failure", tier="user", reason=CANARY, client=CANARY)
    auth_audit.flush_pending()
    rows = [json.loads(e.content_preview) for e in reversed(trail.audit.query(limit=50))]
    assert [r.get("surface") for r in rows] == ["mcp", "workspace", "websocket"] + [None] * 4
    assert (rows[-1]["reason"], rows[-1]["client"]) == ("unknown", "unknown")
