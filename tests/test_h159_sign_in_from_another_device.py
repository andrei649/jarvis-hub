"""H159 — sign in from another device and open a live connection without a long-lived token.

The other device here is a phone on the network that never holds the owner secret. It gets
in with a one-time code that a signed-in browser shows, or with the owner's own account at
an identity provider (``tests/test_h159_identity_provider.py``), and opens the hub's owner
WebSockets with a ticket that works once.
"""
import json
import sys
import threading
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

repo_root = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(repo_root))
sys.path.insert(0, str(repo_root / "agents"))

from agents import web  # noqa: E402
from agents.core.kanban import dashboard_api  # noqa: E402
from agents.core.routers import browser_auth, hermes_runtime, kanban  # noqa: E402
from agents.core.security import browser_session as bs  # noqa: E402
from agents.core.security import sign_in_code, socket_tickets  # noqa: E402
from agents.core.security import token_store as ts  # noqa: E402

OWNER = "synthetic-h159-owner-" + "x" * 40
GUEST = "synthetic-h159-guest-" + "y" * 40
ORIGIN = "https://nerva.home.arpa"
LAPTOP, PHONE, STRANGER = (("192.168.1.50", 50000), ("192.168.1.51", 50000), ("192.168.1.52", 50000))
WRITE = {"Origin": ORIGIN}
SOCKETS = {"kanban": ("/api/kanban/events", "nerva-kanban"),
           "hermes": ("/api/hermes/ws", hermes_runtime.PROTOCOL)}


class _Tail:
    def __init__(self, _board):
        pass

    async def latest(self):
        return 0

    async def poll(self, cursor):
        return cursor, []

    async def shutdown(self):
        return None


class _Runtime:
    async def status(self):
        return {"ready": True}

    async def events(self):
        import asyncio
        await asyncio.Event().wait()
        yield {}

    async def rpc(self, method, _params):
        return {"method": method}


@pytest.fixture(autouse=True)
def hub(tmp_path, monkeypatch):
    """The real hub application with its own stores, an owner and a guest token, over HTTPS."""
    web.app.dependency_overrides.clear()
    store = ts.TokenStore(str(tmp_path / "tokens.db"))
    monkeypatch.setattr(ts, "_store", store)
    sessions = bs.BrowserSessionStore(str(tmp_path / "sessions.db"))
    bs.reset_session_store(sessions)
    for name, value in (("JARVIS_ALLOWED_HOSTS", "nerva.home.arpa"), (bs.INSECURE_SIGNIN_ENV, ""),
                        ("JARVIS_ADMIN_TOKEN", ""), ("JARVIS_USER_TOKEN", ""), ("JARVIS_TRUSTED_PROXIES", "")):
        monkeypatch.setenv(name, value)
    monkeypatch.setattr(web, "ADMIN_TOKEN", OWNER)
    monkeypatch.setattr(web, "USER_TOKEN", GUEST)
    monkeypatch.setattr(web, "RATE_LIMIT_PER_MIN", 0)
    monkeypatch.setattr(bs, "GLOBAL_BACKOFF_SECONDS", 0.0)
    monkeypatch.setattr(sign_in_code, "_codes", sign_in_code.SignInCodes())
    monkeypatch.setattr(socket_tickets, "_tickets", {})
    monkeypatch.setattr(kanban, "_enabled", lambda: True)
    monkeypatch.setattr(dashboard_api, "_EventTail", _Tail)
    monkeypatch.setattr(hermes_runtime, "_service", _Runtime)
    yield store
    bs.reset_session_store(None)
    sessions.close()
    store.close()


def _browser(client, **headers) -> TestClient:
    return TestClient(web.app, base_url=ORIGIN, client=client, headers={"Sec-Fetch-Site": "same-origin", **headers})


def _signed_in(client=LAPTOP) -> tuple[TestClient, dict]:
    c = _browser(client)
    answer = c.post("/api/auth/login", json={"secret": OWNER}, headers=WRITE)
    assert answer.status_code == 200, answer.text
    return c, {**WRITE, "X-CSRF-Token": answer.json()["csrf"]}


def _code(c, headers) -> str:
    answer = c.post("/api/auth/code", headers=headers)
    assert answer.status_code == 200, answer.text
    assert "no-store" in answer.headers["cache-control"]
    return answer.json()["code"]


def _use(c, code):
    return c.post("/api/auth/login", json={"code": code}, headers=WRITE)


def _ticket(c, name, headers) -> str:
    answer = c.post(f"{SOCKETS[name][0]}/ticket", headers=headers)
    assert answer.status_code == 200, answer.text
    assert "no-store" in answer.headers["cache-control"]
    return answer.json()["ticket"]


def _opens(c, name, protocols, **headers) -> bool:
    try:
        with c.websocket_connect("wss://nerva.home.arpa" + SOCKETS[name][0], subprotocols=protocols, headers={**WRITE, **headers}) as ws:
            assert ws.accepted_subprotocol == SOCKETS[name][1]
            return True
    except WebSocketDisconnect as closed:
        assert closed.code == 1008
        return False


def _with(name, ticket):
    return [SOCKETS[name][1], "nerva-ticket." + ticket]


# ── the whole way in ─────────────────────────────────────────────────────────────────

def test_a_phone_signs_in_with_a_code_and_opens_every_owner_socket_without_the_owner_secret(monkeypatch):
    seen: list[bytes] = []
    served = web.app

    async def wire(scope, receive, send):
        if scope["type"] in ("http", "websocket") and scope["client"][0] == PHONE[0]:
            seen.append(repr((scope["path"], scope["query_string"], scope["headers"],
                              scope.get("subprotocols"))).encode())

            async def heard():
                message = await receive()
                seen.append(repr(message).encode())
                return message

            async def said(message):
                seen.append(repr(message).encode())
                await send(message)
            await served(scope, heard, said)
        else:
            await served(scope, receive, send)

    laptop, write = _signed_in()
    phone = TestClient(wire, base_url=ORIGIN, client=PHONE, headers={"Sec-Fetch-Site": "same-origin"})
    assert phone.get("/api/auth/session").json()["signed_in"] is False
    assert phone.post("/api/kanban/events/ticket", headers=WRITE).status_code == 401
    entered = _use(phone, _code(laptop, write).lower().replace("-", " "))     # as somebody types it
    assert entered.status_code == 200, entered.text
    own = {**WRITE, "X-CSRF-Token": entered.json()["csrf"]}
    assert phone.get("/api/auth/session").json()["signed_in"] is True
    for name in SOCKETS:
        assert _opens(phone, name, _with(name, _ticket(phone, name, own))), name
    assert seen and not any(OWNER.encode() in part or GUEST.encode() in part for part in seen)


# ── one-time codes ───────────────────────────────────────────────────────────────────

def test_a_code_works_once_and_for_five_minutes(monkeypatch):
    laptop, write = _signed_in()
    code = _code(laptop, write)
    assert _use(_browser(PHONE), code).status_code == 200
    again = _use(_browser(STRANGER), code)
    assert again.status_code == 401 and again.json()["error"] == "invalid_code"
    assert "set-cookie" not in again.headers
    late = _code(laptop, write)
    clock = sign_in_code._codes.clock
    monkeypatch.setattr(sign_in_code._codes, "clock", lambda: clock() + sign_in_code.CODE_SECONDS + 1)
    assert _use(_browser(PHONE), late).status_code == 401


def test_two_devices_that_enter_the_same_code_at_once_do_not_both_get_in():
    laptop, write = _signed_in()
    code, answers, start = _code(laptop, write), [], threading.Barrier(4)

    def enter(n):
        c = _browser((f"192.168.1.{60 + n}", 50000))
        start.wait()
        answers.append(_use(c, code).status_code)
    threads = [threading.Thread(target=enter, args=(n,)) for n in range(4)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert sorted(answers) == [200, 401, 401, 401]


def test_only_the_owner_can_ask_for_a_code_and_a_page_needs_its_csrf_value():
    assert _browser(PHONE).post("/api/auth/code", headers=WRITE).status_code == 401
    assert _browser(PHONE).post("/api/auth/code", headers={**WRITE, "X-User-Token": GUEST}).status_code == 401
    laptop, write = _signed_in()
    assert laptop.post("/api/auth/code", headers=WRITE).status_code == 403
    assert _browser(LAPTOP).post("/api/auth/code", headers={"X-Admin-Token": OWNER}).status_code == 200


@pytest.mark.parametrize("body", [
    {"code": ""}, {"code": 7}, {"code": None}, {"code": "ABCDE"}, {"code": "A" * 5000}, {"code": "ăăăăă-ăăăăă"},
    {"code": "ABCDE-FGHJK", "secret": OWNER}, {}])
def test_a_code_that_cannot_be_read_is_refused_and_opens_nothing(body):
    answer = _browser(PHONE).post("/api/auth/login", json=body, headers=WRITE)
    assert answer.status_code == 422 and "set-cookie" not in answer.headers


def test_guessed_codes_lock_the_guesser_and_nobody_else():
    laptop, write = _signed_in()
    code = _code(laptop, write)
    stranger = _browser(STRANGER)
    assert [_use(stranger, "00000-0000" + str(n)).status_code for n in range(6)] == [401] * 5 + [429]
    assert _use(stranger, code).status_code == 429        # not even with the right one
    assert _use(_browser(PHONE), code).status_code == 200


def test_a_code_is_held_to_the_same_transport_and_page_as_the_owner_secret():
    laptop, write = _signed_in()
    code = _code(laptop, write)
    plain = TestClient(web.app, base_url="http://nerva.home.arpa", client=PHONE)
    refused = plain.post("/api/auth/login", json={"code": code})
    assert refused.status_code == 403 and refused.json()["error"] == "https_required"
    elsewhere = _browser(PHONE).post("/api/auth/login", json={"code": code}, headers={"Origin": "https://evil.example"})
    assert elsewhere.status_code == 403
    assert _use(_browser(PHONE), code).status_code == 200     # a refusal before the check spends nothing


def test_a_code_and_its_session_end_with_the_owner_credential_behind_them(hub):
    managed = hub.issue("admin", label="laptop")
    c = _browser(LAPTOP)
    first, second = (_code(c, {"X-Admin-Token": managed}) for _ in range(2))
    phone = _browser(PHONE)
    assert _use(phone, first).status_code == 200
    hub.rotate("admin")
    assert phone.get("/api/auth/session").json()["signed_in"] is False
    assert _use(_browser(STRANGER), second).status_code == 401


def test_signing_out_ends_the_codes_that_browser_asked_for():
    laptop, write = _signed_in()
    code = _code(laptop, write)
    assert laptop.post("/api/auth/logout", headers=write).status_code == 200
    assert _use(_browser(PHONE), code).status_code == 401
    laptop, write = _signed_in()
    code = _code(_browser(STRANGER), {"X-Admin-Token": OWNER})
    assert laptop.post("/api/auth/logout-all", headers=write).status_code == 200
    assert _use(_browser(PHONE), code).status_code == 401


@pytest.mark.parametrize("everywhere", [False, True])
def test_a_code_given_out_while_the_owner_signs_out_does_not_work_either(monkeypatch, everywhere):
    laptop, write = _signed_in()
    store, late = bs.get_session_store(), []
    name = "revoke_all" if everywhere else "revoke"
    real = getattr(store, name)

    def meanwhile(*args):       # another request of this browser, let in just before the session ends
        late.append(_code(laptop, write))
        return real(*args)
    monkeypatch.setattr(store, name, meanwhile)
    path = "/api/auth/logout-all" if everywhere else "/api/auth/logout"
    assert laptop.post(path, headers=write).status_code == 200
    assert len(late) == 1 and _use(_browser(PHONE), late[0]).status_code == 401


def test_a_code_never_makes_a_session_outlive_the_one_it_came_from():
    laptop, write = _signed_in()
    ends = laptop.get("/api/auth/session").json()["expires_at"]
    phone = _browser(PHONE)
    entered = _use(phone, _code(laptop, write)).json()
    assert entered["expires_at"] <= ends
    assert phone.get("/api/auth/session").json()["expires_at"] <= ends


def test_waiting_codes_are_bounded_and_kept_only_as_digests():
    c = _browser(LAPTOP)
    codes = [_code(c, {"X-Admin-Token": OWNER}) for _ in range(sign_in_code.MAX_WAITING + 1)]
    kept = repr(vars(sign_in_code._codes))
    assert len(sign_in_code._codes) == sign_in_code.MAX_WAITING
    assert not any(code in kept or code.replace("-", "") in kept for code in codes)
    assert _use(_browser(PHONE), codes[0]).status_code == 401         # the oldest made room
    assert _use(_browser(PHONE), codes[-1]).status_code == 200


def test_the_hub_lists_the_ways_to_sign_in_that_work_from_here():
    listed = _browser(PHONE).get("/api/auth/providers").json()
    assert [p["id"] for p in listed["providers"]] == ["password", "code"]
    plain = TestClient(web.app, base_url="http://nerva.home.arpa", client=PHONE).get("/api/auth/providers").json()
    assert plain == {"providers": [], "reason": "https_required"}


# ── socket tickets ───────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("name", SOCKETS)
def test_a_ticket_opens_its_own_socket_once_and_for_half_a_minute(name, monkeypatch):
    c, write = _signed_in()
    other = next(n for n in SOCKETS if n != name)
    ticket = _ticket(c, name, write)
    assert _opens(c, name, _with(name, ticket)) and not _opens(c, name, _with(name, ticket))
    assert not _opens(c, other, _with(other, _ticket(c, name, write)))
    spent = _ticket(c, name, write)
    assert not _opens(c, other, _with(other, spent)) and not _opens(c, name, _with(name, spent))
    late = _ticket(c, name, write)
    monkeypatch.setattr(socket_tickets, "_now", lambda: 1e12)
    assert not _opens(c, name, _with(name, late))


@pytest.mark.parametrize("name", SOCKETS)
def test_a_socket_refuses_the_owner_token_as_a_protocol_name(name):
    """A proxy writes that header to its log, so the hub takes no lasting token there."""
    c, _write = _signed_in()
    protocol = SOCKETS[name][1]
    assert not _opens(c, name, [protocol, "nerva-admin." + OWNER])
    assert not _opens(_browser(PHONE), name, [protocol, "nerva-admin." + OWNER])
    assert _opens(_browser(PHONE), name, [protocol], **{"X-Admin-Token": OWNER})   # a program's header still counts


@pytest.mark.parametrize("name", SOCKETS)
def test_a_ticket_is_the_owners_and_ends_with_the_sign_in_behind_it(name, monkeypatch):
    path = SOCKETS[name][0] + "/ticket"
    assert _browser(PHONE).post(path, headers={**WRITE, "X-User-Token": GUEST}).status_code == 401
    c, write = _signed_in()
    assert c.post(path, headers=WRITE).status_code == 403                   # no CSRF value
    assert not _opens(_browser(STRANGER), name, _with(name, _ticket(c, name, write)))   # its cookie is not in it
    ticket = _ticket(c, name, write)
    assert c.post("/api/auth/logout", headers=write).status_code == 200
    assert not _opens(c, name, _with(name, ticket))
    by_header = _ticket(_browser(LAPTOP), name, {"X-Admin-Token": OWNER})
    monkeypatch.setattr(web, "ADMIN_TOKEN", OWNER + "-rotated")
    assert not _opens(_browser(LAPTOP), name, _with(name, by_header))


@pytest.mark.parametrize("name", SOCKETS)
def test_an_upgrade_with_two_tickets_or_a_ticket_and_a_token_is_refused(name):
    c = _browser(LAPTOP)
    owner = {"X-Admin-Token": OWNER}
    protocol = SOCKETS[name][1]
    assert not _opens(c, name, [protocol, *(f"nerva-ticket.{_ticket(c, name, owner)}" for _ in range(2))])
    assert not _opens(c, name, _with(name, _ticket(c, name, owner)), **owner)
    assert not _opens(c, name, ["nerva-ticket." + _ticket(c, name, owner)])     # without the socket's protocol
    for rubbish in ("", "x", "f" * 64, "f" * 5000):
        assert not _opens(c, name, _with(name, rubbish))


@pytest.mark.parametrize("name", SOCKETS)
def test_an_idle_page_that_opens_its_socket_again_does_not_keep_the_session_alive(name):
    """The page asks for a ticket at every reconnect, with nobody there; a click still counts."""
    c, write = _signed_in()
    store = bs.get_session_store()
    with store._lock:
        store._conn.execute("UPDATE sessions SET last_seen_at = last_seen_at - 7200")
        store._cache.clear()

    def seen():
        return store._conn.execute("SELECT last_seen_at FROM sessions").fetchone()[0]
    idle_since = seen()
    assert _opens(c, name, _with(name, _ticket(c, name, write)))
    assert seen() == idle_since
    _code(c, write)
    assert seen() > idle_since


def test_a_box_without_any_token_keeps_working_on_its_own_machine_and_has_no_code_to_give(monkeypatch):
    monkeypatch.setattr(web, "ADMIN_TOKEN", "")
    monkeypatch.setattr(web, "USER_TOKEN", "")
    c = TestClient(web.app, base_url="http://127.0.0.1:8080", client=("127.0.0.1", 50000))
    ticket = _ticket(c, "kanban", {"Origin": "http://127.0.0.1:8080"})
    with c.websocket_connect("ws://127.0.0.1:8080/api/kanban/events", subprotocols=_with("kanban", ticket),
                             headers={"Origin": "http://127.0.0.1:8080"}) as ws:
        assert ws.accepted_subprotocol == "nerva-kanban"
    assert c.post("/api/auth/code").json()["error"] == "no_owner_credential"
    assert _browser(PHONE).post("/api/kanban/events/ticket", headers=WRITE).status_code == 403


def test_a_chat_ticket_opens_no_owner_socket_and_a_guests_never_does():
    guest = _browser(PHONE).post("/chat/wire/ticket", headers={**WRITE, "X-User-Token": GUEST})
    assert guest.status_code == 200
    for name in SOCKETS:
        assert not _opens(_browser(PHONE), name, _with(name, guest.json()["ticket"]))


def test_waiting_tickets_are_bounded_and_kept_only_as_digests():
    c = _browser(LAPTOP)
    tickets = [_ticket(c, "kanban", {"X-Admin-Token": OWNER}) for _ in range(socket_tickets.MAX_EACH + 1)]
    assert len(socket_tickets._tickets) == socket_tickets.MAX_EACH
    assert not any(t in repr(socket_tickets._tickets) for t in tickets)
    assert not _opens(c, "kanban", _with("kanban", tickets[0]))
    assert _opens(c, "kanban", _with("kanban", tickets[-1]))


def test_the_audit_says_which_way_a_device_came_in(monkeypatch):
    rows = []
    monkeypatch.setattr(browser_auth, "submit_auth_event", lambda kind, **row: rows.append((kind, row)))
    laptop, write = _signed_in()
    code = _code(laptop, write)
    assert _use(_browser(STRANGER), "00000-00000").status_code == 401
    assert _use(_browser(PHONE), code).status_code == 200
    kept = [(k, r["reason"], r.get("surface")) for k, r in rows]
    assert kept == [("auth_success", "sign_in", None), ("token_issued", "issue", "sign_in_code"),
                    ("auth_failure", "invalid", "sign_in_code"), ("auth_success", "sign_in", "sign_in_code")]
    assert code not in json.dumps(rows)
