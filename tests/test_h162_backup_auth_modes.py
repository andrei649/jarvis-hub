"""H162 — a backup can be created, downloaded and restored in every supported sign-in mode.

The owner reaches the hub in one of four ways: with the owner token as a header (from any
device), with a browser session (a cookie plus its CSRF token on writes), with that session
over plain HTTP where the owner allowed it (JARVIS_ALLOW_INSECURE_SIGNIN=1), or from a browser
on the hub's own machine while no owner credential exists. Each mode runs the whole journey
through the hub's routes: create, list, download, compare, ask to restore, accept, and the
staged restore applied to the data root as the next start does.

A browser that holds only a header token cannot put it on a download it saves itself, so the
page asks for a one-use download ticket and submits it in a form. The second half of the file
is what that ticket cannot do: be used twice, late, for another archive, from another site,
or after the credential it was issued to stopped being valid.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace

import pytest
from cryptography.fernet import Fernet

from agents.core import backup as bk
from agents.core import hub_restart
from agents.core.security import auth_audit
from agents.core.security import browser_session as bs
from agents.core.security import token_store as ts
from agents.core.security.audit import AuditLogger

OWNER = "owner-h162-" + "x" * 40
HEADER = {"X-Admin-Token": OWNER}
LAN = ("192.168.1.50", 50000)
LOOP = ("127.0.0.1", 50000)
PROXY = ("10.0.0.9", 50000)
TICKET = "/api/admin/backup/download-ticket"
REDEEM = "/api/backup/download"
# What a browser sends for a form the page itself submits (Referrer-Policy: no-referrer).
FORM = {"Origin": "null", "Sec-Fetch-Site": "same-origin"}


def _write(path: Path, note: str) -> None:
    conn = sqlite3.connect(str(path))
    with conn:
        conn.execute("CREATE TABLE IF NOT EXISTS notes (body TEXT)")
        conn.execute("DELETE FROM notes")
        conn.execute("INSERT INTO notes VALUES (?)", (note,))
    conn.close()


def _read(path: Path) -> list[str]:
    conn = sqlite3.connect(str(path))
    try:
        return [row[0] for row in conn.execute("SELECT body FROM notes")]
    finally:
        conn.close()


@pytest.fixture
def hub(tmp_path, monkeypatch):
    from agents import web
    from agents.core.autonomy.policy import AutonomyPolicy
    from agents.core.autonomy.queue import TaskQueue
    from agents.core.autonomy.worker import AutonomyWorker, InterruptBudget
    from agents.core.routers import autonomy as autonomy_router
    from agents.core.routers import backup as backup_router

    # The sign-in audit opens lazily: keep it out of the data root this process restores over
    # (a real start holds nothing there yet).
    audit = AuditLogger(str(tmp_path / "audit.db"))
    monkeypatch.setattr(auth_audit, "_sink", audit)
    for merged in ("_dedup", "_refusals"):    # what an earlier test wrote merges nothing here
        monkeypatch.setattr(auth_audit, merged, {})
    root = tmp_path / "data"
    root.mkdir()
    _write(root / "notes.db", "as backed up")
    monkeypatch.setenv("JARVIS_HOME", str(root))
    monkeypatch.setenv("JARVIS_BACKUP_KEY", Fernet.generate_key().decode())
    monkeypatch.setenv("JARVIS_KEY_DIR", str(tmp_path / "keys"))
    monkeypatch.setattr(web, "_rate_hits", {})
    for name in ("JARVIS_ADMIN_TOKEN", "JARVIS_USER_TOKEN", "JARVIS_TRUSTED_PROXIES",
                 "JARVIS_TASK_MEDIATION", bs.INSECURE_SIGNIN_ENV):
        monkeypatch.setenv(name, "")
        monkeypatch.delenv(name)
    store = ts.TokenStore(str(tmp_path / "tokens.db"))
    monkeypatch.setattr(ts, "_store", store)
    bs.reset_session_store(bs.BrowserSessionStore(str(tmp_path / "sessions.db")))
    monkeypatch.setattr(web, "ADMIN_TOKEN", OWNER)
    monkeypatch.setattr(web, "USER_TOKEN", "")
    queue = TaskQueue(db_path=str(tmp_path / "queue.db")).initialize()
    worker = AutonomyWorker(queue, policy=AutonomyPolicy(cap_per_action=50, daily_ceiling=200),
                            budget=InterruptBudget(per_day=4))
    orch = SimpleNamespace(autonomy=worker)
    monkeypatch.setattr(backup_router, "get_orch", lambda: orch)
    monkeypatch.setattr(autonomy_router, "get_orch", lambda: orch)
    hub_restart.reset()
    backup_router.DOWNLOAD_TICKETS.clear()
    yield SimpleNamespace(root=root, queue=queue, orch=orch, tokens=store, web=web, audit=audit,
                          tickets=backup_router.DOWNLOAD_TICKETS)
    backup_router.DOWNLOAD_TICKETS.clear()
    hub_restart.reset()
    queue.close()
    bs.reset_session_store(None)
    store.close()
    auth_audit.wait_pending(5)
    audit.close()


def _client(hub, client=LAN, base="https://testserver", headers=None):
    from fastapi.testclient import TestClient
    return TestClient(hub.web.app, base_url=base, client=client, headers=headers or {})


def _sign_in(hub) -> tuple:
    c = _client(hub, headers={"Sec-Fetch-Site": "same-origin"})
    answer = c.post("/api/auth/login", json={"secret": OWNER}, headers={"Origin": "https://testserver"})
    assert answer.status_code == 200, answer.text
    return c, {"X-CSRF-Token": answer.json()["csrf"]}


def _plain_http_page(hub) -> tuple:
    """A signed-in page at a plain http:// network address, with the headers a browser really
    sends there: never Sec-Fetch-Site, an Origin only on a write, and on a read the address
    the page's own script states."""
    base = "http://testserver"
    c = _client(hub, base=base)

    def as_browser(request):
        if "origin" not in request.headers:
            request.headers["Origin" if request.method != "GET" else bs.PAGE_ORIGIN_HEADER] = base
    c.event_hooks = {"request": [as_browser], "response": []}
    answer = c.post("/api/auth/login", json={"secret": OWNER})
    assert answer.status_code == 200, answer.text
    return c, {"X-CSRF-Token": answer.json()["csrf"]}


def _behind_a_tls_proxy(hub, monkeypatch) -> tuple:
    """A signed-in browser whose HTTPS ends at a proxy the owner listed: the hub's own socket
    is plain HTTP, and only the proxy's X-Forwarded-Proto says otherwise."""
    monkeypatch.setenv("JARVIS_TRUSTED_PROXIES", PROXY[0])
    c = _client(hub, client=PROXY, base="http://testserver", headers={
        "X-Forwarded-For": LAN[0], "X-Forwarded-Proto": "https", "Sec-Fetch-Site": "same-origin"})
    answer = c.post("/api/auth/login", json={"secret": OWNER}, headers={"Origin": "https://testserver"})
    assert answer.status_code == 200, answer.text
    kept = answer.headers["set-cookie"].split(";")[0]
    assert kept.startswith("__Host-") and "Secure" in answer.headers["set-cookie"]
    c.headers["Cookie"] = kept      # the browser's side is HTTPS; this client only sees http
    return c, {"X-CSRF-Token": answer.json()["csrf"]}


def _mode(hub, monkeypatch, name):
    """(client, the headers its writes carry) as the desktop sends them in this mode."""
    if name == "owner token header":
        return _client(hub, headers=HEADER), {}
    if name == "browser session":
        return _sign_in(hub)
    if name == TLS_PROXY:
        return _behind_a_tls_proxy(hub, monkeypatch)
    if name == PLAIN_HTTP:
        monkeypatch.setenv(bs.INSECURE_SIGNIN_ENV, "1")
        return _plain_http_page(hub)
    monkeypatch.setattr(hub.web, "ADMIN_TOKEN", "")
    return _client(hub, client=LOOP, base="http://127.0.0.1",
                   headers={"Sec-Fetch-Site": "same-origin"}), {}


def _ticket(c, name, **headers):
    return c.post(TICKET, json={"name": name}, headers=headers)


def _made() -> tuple[str, bytes]:
    archive = Path(bk.create_backup()["archive"])
    return archive.name, archive.read_bytes()


PLAIN_HTTP = "browser session over allowed plain HTTP"
TLS_PROXY = "browser session behind a TLS proxy"
MODES = ["owner token header", "browser session", "hub machine without a credential", PLAIN_HTTP,
         TLS_PROXY]


# ── the whole journey, per sign-in mode ───────────────────────────────────────

@pytest.mark.parametrize("mode", MODES)
def test_every_sign_in_mode_creates_downloads_and_restores(hub, monkeypatch, mode):
    from agents.core.autonomy import irreversible

    c, write = _mode(hub, monkeypatch, mode)
    made = c.post("/api/admin/backup", json={}, headers=write)
    assert made.status_code == 200, made.text
    archive = Path(made.json()["archive"])
    # The page itself: its list, its checkpoints and, after a reload, its session.
    assert archive.name in [row["name"] for row in c.get("/api/admin/backup").json()["backups"]]
    assert c.get("/api/admin/backup/checkpoints", params={"limit": 10}).status_code == 200
    if write:
        assert c.get("/api/auth/session").json()["csrf"] == write["X-CSRF-Token"]
    digest = hashlib.sha256(archive.read_bytes()).hexdigest()

    direct = c.get("/api/admin/backup/download", params={"name": archive.name})
    assert direct.status_code == 200, direct.text
    assert hashlib.sha256(direct.content).hexdigest() == digest
    # The browser saves it with a form that carries the ticket and no hub header.
    ticket = _ticket(c, archive.name, **write)
    assert ticket.status_code == 200, ticket.text
    c.headers.pop("X-Admin-Token", None)
    saved = c.post(REDEEM, data={"ticket": ticket.json()["ticket"]},
                   headers={"Origin": "null"} if mode == PLAIN_HTTP else FORM)
    assert saved.status_code == 200, saved.text
    assert hashlib.sha256(saved.content).hexdigest() == digest
    assert archive.name in saved.headers["content-disposition"]
    assert saved.headers["content-disposition"].startswith("attachment")
    assert saved.headers["cache-control"] == "no-store"
    if mode == "owner token header":
        c.headers.update(HEADER)

    _write(hub.root / "notes.db", "written after the backup")
    asked = c.post("/api/admin/backup/restore", json={"name": archive.name}, headers=write)
    assert asked.status_code == 202, asked.text
    task = asked.json()["pending"]
    assert bk.pending_restore(hub.root) is None               # a request alone stages nothing
    accepted = c.post(f"/autonomy/tasks/{task}/decision", json={"action": "accept"}, headers=write)
    assert accepted.status_code == 200, accepted.text
    result = asyncio.run(irreversible.execute(hub.queue.get(task), orch=hub.orch))   # the worker's tick
    assert result["status"] == "ok" and result["staged"] == archive.name
    assert c.get("/api/admin/backup").json()["pending_restore"]["name"] == archive.name
    assert _read(hub.root / "notes.db") == ["written after the backup"]
    outcome = bk.apply_pending_restore()                                             # the next start
    assert outcome["status"] == "restored", outcome
    assert _read(hub.root / "notes.db") == ["as backed up"]


@pytest.mark.parametrize("mode", MODES)
def test_every_sign_in_mode_can_bring_an_archive_from_elsewhere_back(hub, monkeypatch, mode):
    name, data = _made()
    c, write = _mode(hub, monkeypatch, mode)
    sent = c.put("/api/admin/backup/upload", content=data,
                 headers={**write, "Content-Type": "application/octet-stream"})
    assert sent.status_code == 201, sent.text
    asked = c.post("/api/admin/backup/restore", json={"name": sent.json()["name"]}, headers=write)
    assert asked.status_code == 202, asked.text


def test_a_session_write_without_its_csrf_token_changes_nothing(hub):
    name, data = _made()
    c, _ = _sign_in(hub)
    for answer in (c.post("/api/admin/backup", json={}),
                   _ticket(c, name),
                   c.post("/api/admin/backup/restore", json={"name": name}),
                   c.put("/api/admin/backup/upload", content=data)):
        assert answer.status_code == 403, answer.text
    assert [row["name"] for row in bk.list_backups()] == [name]
    assert hub.queue.list() == []


@pytest.mark.parametrize("mode", MODES)
def test_no_sign_in_mode_is_refused_when_its_address_has_used_up_the_request_limit(hub, monkeypatch, mode):
    """The limit is for clients without a sign-in. Opening the sign-in page uses some of it, and
    other people behind the same address the rest; the owner's own work is never refused for it."""
    monkeypatch.setattr(hub.web, "RATE_LIMIT_PER_MIN", 5)
    c, write = _mode(hub, monkeypatch, mode)
    stranger = _client(hub, client=c._transport.client, base=str(c.base_url), headers={
        name: c.headers[name] for name in ("X-Forwarded-For", "X-Forwarded-Proto") if name in c.headers})
    used_up = [stranger.get("/api/admin/backup").status_code for _ in range(8)]
    # A browser on the hub's own machine is never counted.
    assert used_up[-1] == (200 if mode == MODES[2] else 429), used_up
    made = c.post("/api/admin/backup", json={}, headers=write)
    assert made.status_code == 200, made.text
    archive = Path(made.json()["archive"])
    assert [c.get("/api/admin/backup").status_code for _ in range(8)] == [200] * 8
    assert c.get("/api/admin/backup/download", params={"name": archive.name}).status_code == 200
    ticket = _ticket(c, archive.name, **write)
    assert ticket.status_code == 200, ticket.text
    c.headers.pop("X-Admin-Token", None)
    if mode != MODES[2]:             # a waiting ticket lets no guess at the owner's token past the limit
        guess = stranger.post(REDEEM, data={"ticket": "a" * 43}, headers={**FORM, "X-Admin-Token": "wrong"})
        assert guess.status_code == 429
    form = {"Origin": "null"} if mode == PLAIN_HTTP else FORM
    saved = c.post(REDEEM, data={"ticket": ticket.json()["ticket"]}, headers=form)
    assert saved.status_code == 200, saved.text
    assert saved.content == archive.read_bytes()
    auth_audit.flush_pending()
    rows = [json.loads(event.content_preview) for event in hub.audit.query(limit=200)]
    assert [(r["outcome"], r["tier"]) for r in rows if r.get("surface") == "backup"] == [("success", "service")]
    if mode != MODES[2]:             # guessing a ticket stays limited once none is waiting
        assert stranger.post(REDEEM, data={"ticket": "a" * 43}, headers=FORM).status_code == 429


# ── the ticket ────────────────────────────────────────────────────────────────

def test_a_ticket_downloads_its_archive_once_and_no_header_is_needed(hub):
    name, data = _made()
    issued = _ticket(_client(hub, headers=HEADER), name)
    assert issued.status_code == 200, issued.text
    assert issued.json()["expires_in"] == 60 and "no-store" in issued.headers["cache-control"]
    ticket = issued.json()["ticket"]
    browser = _client(hub)
    assert browser.get("/api/admin/backup/download", params={"name": name}).status_code == 401
    first = browser.post(REDEEM, data={"ticket": ticket}, headers=FORM)
    assert first.status_code == 200 and first.content == data
    again = browser.post(REDEEM, data={"ticket": ticket}, headers=FORM)
    assert again.status_code == 404 and data not in again.content


def test_a_ticket_opens_only_the_archive_it_was_issued_for(hub):
    first, first_bytes = _made()
    second, _ = _made()
    ticket = _ticket(_client(hub, headers=HEADER), first).json()["ticket"]
    got = _client(hub).post(REDEEM, params={"name": second},
                            data={"ticket": ticket, "name": second}, headers=FORM)
    assert got.status_code == 404                     # anything besides the ticket is malformed
    got = _client(hub).post(REDEEM, params={"name": second}, data={"ticket": ticket}, headers=FORM)
    assert got.status_code == 200 and got.content == first_bytes


def test_two_uses_at_the_same_moment_download_once(hub):
    name, _ = _made()
    ticket = _ticket(_client(hub, headers=HEADER), name).json()["ticket"]
    with ThreadPoolExecutor(8) as pool:
        got = list(pool.map(lambda _: hub.tickets.redeem(ticket), range(8)))
    assert [g.name for g in got if g is not None] == [name]


def test_asking_for_a_ticket_needs_the_owner_this_origin_and_a_listed_archive(hub):
    name, _ = _made()
    owner = _client(hub, headers=HEADER)
    assert _ticket(_client(hub), name).status_code == 401
    assert _ticket(_client(hub, headers={"X-Admin-Token": "wrong"}), name).status_code == 401
    assert _ticket(_client(hub, headers={"X-User-Token": "guest"}), name).status_code == 401
    assert _ticket(owner, name, **{"Sec-Fetch-Site": "cross-site"}).status_code == 403
    assert owner.post(TICKET, content='{"name": "x"}',
                      headers={"Content-Type": "text/plain"}).status_code == 415
    for bad in ("../notes.db", "notes.db", str(hub.root / "notes.db"), "jarvis-backup-x.tar.gz"):
        assert _ticket(owner, bad).status_code == 404
    for body in ({}, {"name": 5}, {"name": ""}, [], "x"):
        assert owner.post(TICKET, json=body).status_code == 400
    assert owner.post(TICKET, content="{", headers={"Content-Type": "application/json"}).status_code == 400
    assert len(hub.tickets) == 0


@pytest.mark.parametrize("body", [
    b"", b"ticket=", b"ticket=" + b"a" * 43, b"ticket=" + b"a" * 5_000_000, b"ticket=%ff%00",
    b"\xff\xfe", b"name=jarvis-backup-x.tar.gz"])
def test_a_malformed_or_invented_ticket_is_one_plain_not_found(hub, body):
    name, data = _made()
    _ticket(_client(hub, headers=HEADER), name)
    got = _client(hub).post(REDEEM, content=body,
                            headers={**FORM, "Content-Type": "application/x-www-form-urlencoded"})
    assert got.status_code == 404
    assert got.json() == {"error": "this download link has expired or was already used"}
    assert len(hub.tickets) == 1                      # the real one is untouched


def test_a_form_on_another_site_cannot_use_a_ticket_and_does_not_burn_it(hub):
    name, data = _made()
    ticket = _ticket(_client(hub, headers=HEADER), name).json()["ticket"]
    other = _client(hub).post(REDEEM, data={"ticket": ticket},
                              headers={"Origin": "https://evil.example", "Sec-Fetch-Site": "cross-site"})
    assert other.status_code == 403
    assert _client(hub).post(REDEEM, data={"ticket": ticket}, headers=FORM).content == data


def test_a_ticket_expires_after_a_minute(hub, monkeypatch):
    name, _ = _made()
    now = [1000.0]
    monkeypatch.setattr(hub.tickets, "clock", lambda: now[0])
    ticket = _ticket(_client(hub, headers=HEADER), name).json()["ticket"]
    now[0] += 60
    assert _client(hub).post(REDEEM, data={"ticket": ticket}, headers=FORM).status_code == 404
    assert len(hub.tickets) == 0


def test_revoking_the_owner_token_ends_its_waiting_tickets(hub):
    name, _ = _made()
    token = hub.tokens.issue("admin", ttl_days=1)
    ticket = _ticket(_client(hub, headers={"X-Admin-Token": token}), name).json()["ticket"]
    hub.tokens.revoke_all("admin")
    assert _client(hub).post(REDEEM, data={"ticket": ticket}, headers=FORM).status_code == 404


def test_a_session_ticket_works_only_in_that_signed_in_browser(hub):
    name, data = _made()
    c, csrf = _sign_in(hub)
    stolen = _ticket(c, name, **csrf).json()["ticket"]
    assert _client(hub).post(REDEEM, data={"ticket": stolen}, headers=FORM).status_code == 404
    kept = _ticket(c, name, **csrf).json()["ticket"]
    assert c.post(REDEEM, data={"ticket": kept}, headers=FORM).content == data
    late = _ticket(c, name, **csrf).json()["ticket"]
    cookie = dict(c.cookies)
    assert c.post("/api/auth/logout", headers={"Origin": "https://testserver"}).status_code == 200
    replay = _client(hub)
    replay.cookies.update(cookie)
    assert replay.post(REDEEM, data={"ticket": late}, headers=FORM).status_code == 404


def test_over_plain_http_a_read_needs_the_owners_opt_in_and_this_hubs_own_address(hub, monkeypatch):
    """The page's address is evidence for a read from its own script and for nothing else."""
    name, _ = _made()
    monkeypatch.setenv(bs.INSECURE_SIGNIN_ENV, "1")
    page, csrf = _plain_http_page(hub)
    own = {bs.PAGE_ORIGIN_HEADER: "http://testserver"}

    def as_sent(method, path, headers, **kw):
        c = _client(hub, base="http://testserver")
        c.cookies.update(dict(page.cookies))
        return c.request(method, path, headers=headers, **kw).status_code

    read = "/api/admin/backup"
    assert as_sent("GET", read, own) == 200
    # a link states no address, so the page saves with a ticket instead
    assert as_sent("GET", "/api/admin/backup/download", {}, params={"name": name}) == 401
    for wrong in ({bs.PAGE_ORIGIN_HEADER: "http://testserver:9999"}, {bs.PAGE_ORIGIN_HEADER: "null"},
                  {bs.PAGE_ORIGIN_HEADER: ""}, {**own, "Origin": "http://testserver:9999"},
                  {**own, "Sec-Fetch-Site": "same-site"}, {**own, "Sec-Fetch-Site": "cross-site"}):
        assert as_sent("GET", read, wrong) == 401, wrong
    assert as_sent("POST", TICKET, {**own, **csrf}, json={"name": name}) == 401   # not for a write
    over_tls, _ = _sign_in(hub)
    assert over_tls.get(read).status_code == 200
    over_tls.headers.pop("Sec-Fetch-Site")
    assert over_tls.get(read, headers={bs.PAGE_ORIGIN_HEADER: "https://testserver"}).status_code == 401
    monkeypatch.setenv(bs.INSECURE_SIGNIN_ENV, "")
    assert as_sent("GET", read, own) == 401


@pytest.mark.parametrize("when", ["before the ticket", "after the ticket"])
def test_a_ticket_never_takes_a_plain_archive_off_the_machine(hub, when):
    """H253: a plain archive holds readable credentials. The direct download refuses it, and
    so does the ticket, also when the listed file becomes a plain one in between."""
    name, _ = _made()
    owner = _client(hub, headers=HEADER)
    plain = b"\x1f\x8b" + b"plain" * 10
    if when == "before the ticket":
        (bk.default_backup_dir() / name).write_bytes(plain)
        assert owner.get("/api/admin/backup/download", params={"name": name}).status_code == 409
        refused = _ticket(owner, name)
        assert refused.status_code == 409 and refused.json()["error"] == "backup_not_encrypted"
        assert len(hub.tickets) == 0
        return
    ticket = _ticket(owner, name).json()["ticket"]
    (bk.default_backup_dir() / name).write_bytes(plain)
    got = _client(hub).post(REDEEM, data={"ticket": ticket}, headers=FORM)
    assert got.status_code == 404 and plain not in got.content


def test_a_ticket_from_a_hub_without_a_credential_stays_on_the_hub_machine(hub, monkeypatch):
    name, data = _made()
    local, _ = _mode(hub, monkeypatch, MODES[2])
    away = _ticket(local, name).json()["ticket"]
    assert _client(hub).post(REDEEM, data={"ticket": away}, headers=FORM).status_code == 404
    before = _ticket(local, name).json()["ticket"]
    monkeypatch.setattr(hub.web, "ADMIN_TOKEN", OWNER)      # the owner sets a credential now
    assert local.post(REDEEM, data={"ticket": before}, headers=FORM).status_code == 404


def test_an_archive_deleted_or_relinked_after_the_ticket_is_not_served(hub, tmp_path):
    name, _ = _made()
    ticket = _ticket(_client(hub, headers=HEADER), name).json()["ticket"]
    (bk.default_backup_dir() / name).unlink()
    assert _client(hub).post(REDEEM, data={"ticket": ticket}, headers=FORM).status_code == 404


def test_waiting_tickets_are_bounded_and_kept_only_as_digests(hub, caplog):
    name, data = _made()
    owner = _client(hub, headers=HEADER)
    with caplog.at_level("DEBUG"):
        tickets = [_ticket(owner, name).json()["ticket"] for _ in range(20)]
        assert len(hub.tickets) == 16
        assert _client(hub).post(REDEEM, data={"ticket": tickets[0]}, headers=FORM).status_code == 404
        assert _client(hub).post(REDEEM, data={"ticket": tickets[-1]}, headers=FORM).content == data
    assert not any(t in repr(vars(hub.tickets)) or t in caplog.text for t in tickets)
