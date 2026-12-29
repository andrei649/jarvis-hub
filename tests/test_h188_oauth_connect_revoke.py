"""H188: the owner connects a provider through the browser of the computer (PKCE, a loopback
return address) and ends that sign-in again.

The hub is the real app on a real port that is not the usual one; the browser is an HTTP client
with its own cookies; the terminal is ``nerva`` itself. Only Google is a fake
(``tests/google_side.py``): it redeems a code once, for the page it was given on, when the PKCE
verifier fits the challenge."""
import contextlib
import io
import logging
import os
import re
import threading
import time
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
import uvicorn

from agents import web
from agents.cli import accounts_cmd
from agents.cli.client import HubClient
from agents.cli.nerva import Context, main
from agents.core import app_state, estop
from agents.core.plugins import oauth
from agents.core.plugins.gmail_plugin import GmailPlugin
from agents.core.plugins.google_calendar import GoogleCalendarPlugin
from agents.core.routers import oauth as routes
from tests.google_side import BOTH, MAIL, asked_of, connect_fake_google
from tests.test_integrations_panel_routes import ADMIN, USER_TOKEN, hub  # noqa: F401

CONNECT, STATUS, CALLBACK = "/api/oauth/calendar/connect", "/api/oauth/status", "/api/oauth/callback"


@pytest.fixture(scope="module")
def served():
    """The hub's app on a free port of this computer."""
    server = uvicorn.Server(uvicorn.Config(web.app, host="127.0.0.1", port=0, lifespan="off", log_config=None))
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(server, "capture_signals", contextlib.nullcontext)      # the test runner owns the signals
        thread = threading.Thread(target=server.run, daemon=True)
        thread.start()
        until = time.monotonic() + 20
        while not server.started:
            assert thread.is_alive() and time.monotonic() < until
            time.sleep(0.02)
        yield f"http://127.0.0.1:{server.servers[0].sockets[0].getsockname()[1]}"
        server.should_exit = True
        thread.join(10)


class Browser(httpx.Client):
    """Follows the hub to the provider's page, and from there back."""

    def to_the_provider(self, address: str) -> str:
        while address.startswith("http://127.0.0.1"):
            answer = self.get(address)
            assert answer.status_code == 303, answer.text
            address = answer.headers["location"]
        return address


@pytest.fixture
def owner(hub, served, monkeypatch, tmp_path):  # noqa: F811
    folder = tmp_path / "tokens"
    folder.mkdir()
    google = connect_fake_google(monkeypatch, folder)
    monkeypatch.setattr(estop, "is_engaged", lambda: False)
    hub.orch.plugins.update({"gmail": GmailPlugin(), "google-calendar": GoogleCalendarPlugin()})
    monkeypatch.setattr(routes, "get_orch", lambda: hub.orch)
    monkeypatch.setattr(app_state, "get_orch", lambda: hub.orch)
    with httpx.Client(base_url=served, headers=ADMIN) as page, Browser() as browser, Browser() as other:

        def begin(service="calendar", **body):
            answer = page.post(f"/api/oauth/{service}/connect", json=body)
            assert answer.status_code == 200, answer.text
            return answer.json()

        def sign_in(service="calendar"):
            back = browser.get(google.approve(browser.to_the_provider(begin(service)["url"])))
            assert back.status_code == 200, back.text
            return back

        yield SimpleNamespace(
            base=served, page=page, browser=browser, other=other, google=google, folder=folder, begin=begin,
            sign_in=sign_in, plugins=hub.orch.plugins, audit=lambda: [row[0] for row in hub.orch.audit.rows],
            rows=hub.orch.audit.rows, row=lambda service="calendar": page.get(STATUS).json()[service])


# ── connect, use, revoke ─────────────────────────────────────────────────────

async def test_connect_in_a_browser_then_revoke_ends_the_session(owner):
    started = owner.begin()
    assert started["url"].startswith(owner.base) and owner.row()["sign_in"]["state"] == "waiting"
    page = owner.browser.to_the_provider(started["url"])
    asked = asked_of(page)
    assert page.startswith("https://accounts.google.com/") and asked["code_challenge_method"] == "S256"
    assert asked["redirect_uri"] == owner.base + CALLBACK != oauth.REDIRECT_URI       # the port in use
    back = owner.browser.get(owner.google.approve(page))
    assert back.status_code == 200 and "Gmail and Google Calendar are connected." in back.text
    row = owner.row()
    assert (row["connected"], row["state"], row["sign_in"]["state"]) == (True, "connected", "connected")
    assert row["sign_in"]["id"] == started["id"]

    calendar = owner.plugins["google-calendar"]
    assert await calendar.list_events() == [] and owner.google.used() == ["at-1"]
    ended = owner.page.post("/api/oauth/calendar/disconnect", json={}).json()
    assert ended["ended_at_provider"] is True and owner.google.revoked == [f"rt {BOTH}"]
    assert list(owner.folder.glob("google*")) == [] and owner.row()["state"] == "not_connected"
    owner.google.asked.clear()
    assert "not authenticated" in (await calendar.list_events())[0]["error"]
    assert owner.google.asked == []                                    # it does not even ask Google
    assert owner.audit() == ["account_connected", "account_disconnected"]
    assert not re.search(r"at-1|rt http|code-1", str(owner.rows))
    owner.sign_in()                                                    # and it can be connected again
    assert owner.row()["connected"] and await calendar.list_events() == []


def test_the_code_and_the_ticket_do_not_reach_the_log_of_the_hub(owner, caplog, monkeypatch):
    # A server another test started in this process may have taken this log off the root, or down to errors.
    monkeypatch.setattr(logging.getLogger("uvicorn.access"), "propagate", True)
    caplog.set_level("INFO", logger="uvicorn.access")
    with caplog.at_level("INFO"):
        started = owner.begin()
        back = owner.google.approve(owner.browser.to_the_provider(started["url"]))
        owner.browser.get(back)
        time.sleep(0.05)
    said = [record.getMessage() for record in caplog.records if record.name == "uvicorn.access"]
    assert any(CALLBACK in line for line in said) and any("/api/oauth/start" in line for line in said)
    for secret in (parse_qs(urlsplit(back).query)["code"][0], started["binding"], started["url"].split("=")[1]):
        assert secret not in "\n".join(record.getMessage() for record in caplog.records if record.name != "httpx")


def test_the_address_the_browser_returns_to_is_the_one_shown_for_the_owners_app(owner):
    shown = owner.page.get("/api/admin/integrations").json()["apps"]["google"]["redirect_uri"]
    assert shown == owner.row()["redirect_uri"] == owner.base + CALLBACK


@pytest.mark.parametrize("host, returns", [("localhost", True), ("[::1]", True), ("192.168.1.20", False),
                                           ("nerva.example", False), ("127.0.0.1.evil.test", False)])
def test_a_page_opened_under_another_name_is_sent_to_the_loopback_address(owner, host, returns):
    port = urlsplit(owner.base).port
    started = owner.page.post(CONNECT, json={}, headers={"Host": f"{host}:{port}"})
    if started.status_code != 200:                 # a name the hub does not answer to at all
        assert started.status_code in (400, 403, 421)
        return
    started = started.json()
    assert started["redirect_uri"] == owner.base + CALLBACK and started["returns_here"] is returns
    assert started["url"].startswith(f"{owner.base}/api/oauth/start?" if returns else "https://accounts.google.com/")


# ── only the owner, only the browser that began it, only once, only for ten minutes ──────────

def test_nobody_but_the_owner_begins_a_sign_in_and_looking_begins_none(owner):
    guest = {"X-User-Token": USER_TOKEN}
    assert owner.page.get(STATUS).status_code == 200 and oauth._flows == {}
    for asked in (httpx.post(owner.base + CONNECT, json={}, headers=guest),
                  httpx.get(owner.base + "/api/oauth/auth-url?service=gmail", headers=guest),
                  httpx.post(owner.base + "/api/oauth/spotify/check", json={"step": "devices"}, headers=guest)):
        assert asked.status_code in (401, 403), asked.text
    assert oauth._flows == {} and "accounts.google.com" not in owner.page.get(STATUS).text


def test_another_browser_cannot_finish_it_and_the_owners_still_can(owner):
    started = owner.begin()
    page = owner.browser.to_the_provider(started["url"])
    assert owner.other.get(started["url"]).status_code == 403             # its link is taken
    back = owner.google.approve(page)
    refused = owner.other.get(back)
    assert refused.status_code == 403 and "not started in this browser" in refused.text
    forged = httpx.post(owner.base + CALLBACK, json={
        "code": "code-1", "state": asked_of(page)["state"], "binding": "guessed"})
    assert forged.status_code == 400 and not owner.row()["connected"]
    assert owner.browser.get(back).status_code == 200 and owner.row()["connected"]


def test_a_return_counts_once(owner):
    page = owner.browser.to_the_provider(owner.begin()["url"])
    back = owner.google.approve(page)
    assert owner.browser.get(back).status_code == 200
    asked = len(owner.google.asked)
    assert owner.browser.get(back).status_code == 400 and len(owner.google.asked) == asked
    assert owner.row()["connected"]


def test_a_sign_in_left_open_for_eleven_minutes_is_over(owner, monkeypatch):
    first, second = owner.begin(), owner.begin("gmail")
    page = owner.browser.to_the_provider(first["url"])
    now = time.time()
    monkeypatch.setattr(oauth.time, "time", lambda: now + 660)
    assert owner.row()["sign_in"]["state"] == "expired"
    assert owner.other.get(second["url"]).status_code == 410
    late = owner.browser.get(owner.google.approve(page))
    assert late.status_code == 400 and owner.google.asked == [] and not owner.row()["connected"]
    owner.begin()
    assert len(oauth._flows) == 1                                         # the old ones do not pile up


def test_sign_ins_that_are_never_finished_do_not_pile_up(owner):
    for _ in range(oauth.MAX_FLOWS + 5):
        owner.begin()
    assert len(oauth._flows) == oauth.MAX_FLOWS


def test_the_owner_who_says_no_at_the_provider_is_told_so(owner):
    page = owner.browser.to_the_provider(owner.begin()["url"])
    said = owner.browser.get(f"{owner.base}{CALLBACK}?error=access_denied&state={asked_of(page)['state']}")
    assert said.status_code == 400 and "Google did not allow the sign-in" in said.text
    assert owner.row()["sign_in"]["state"] == "failed" and owner.google.asked == []


def test_after_google_failed_to_answer_connect_opens_a_new_sign_in_that_works(owner):
    first = owner.begin()
    page = owner.browser.to_the_provider(first["url"])
    owner.google.down = httpx.ConnectError("no route")
    back = owner.google.approve(page)
    failed = owner.browser.get(back)
    assert failed.status_code == 400 and "Token exchange failed" in failed.text
    assert owner.row()["sign_in"]["state"] == "failed"
    owner.google.down = None
    assert "Invalid or expired state" in owner.browser.get(back).text      # the used address stays used
    second = owner.begin()
    page_again = owner.browser.to_the_provider(second["url"])
    assert second["url"] != first["url"] and asked_of(page_again)["state"] != asked_of(page)["state"]
    assert owner.browser.get(owner.google.approve(page_again)).status_code == 200
    assert owner.row()["connected"] is True


# ── a disconnect holds ───────────────────────────────────────────────────────

def test_a_disconnect_ends_a_sign_in_that_was_still_open(owner):
    owner.sign_in()
    page = owner.browser.to_the_provider(owner.begin("gmail")["url"])
    owner.page.post("/api/oauth/calendar/disconnect", json={})
    assert owner.browser.get(owner.google.approve(page)).status_code == 400
    assert owner.row("gmail")["state"] == "not_connected"


def test_a_disconnect_while_google_answers_keeps_nothing_and_ends_the_new_sign_in_there(owner):
    page = owner.browser.to_the_provider(owner.begin()["url"])

    def disconnected():
        owner.google.on_answer = None
        oauth.forget_token("google")

    owner.google.on_answer = disconnected
    assert owner.browser.get(owner.google.approve(page)).status_code == 400
    assert owner.row()["state"] == "not_connected" and owner.google.revoked == [f"rt {BOTH}"]


def test_google_that_cannot_be_reached_does_not_keep_the_sign_in_here(owner):
    owner.sign_in()
    owner.google.down = httpx.ConnectError("no route")
    ended = owner.page.post("/api/oauth/gmail/disconnect", json={}).json()
    assert (ended["was_connected"], ended["ended_at_provider"]) == (True, False)
    assert owner.row()["state"] == "not_connected" and not owner.plugins["gmail"].access_token


async def test_a_renewal_under_way_does_not_put_an_older_sign_in_over_a_new_one(owner):
    owner.google.granted = MAIL
    owner.sign_in("gmail")

    def signed_in_again():
        owner.google.on_answer = None
        oauth.save_token("google", {"access_token": "at-new", "refresh_token": "rt-new", "scope": BOTH})

    owner.google.on_answer = signed_in_again
    assert await oauth.refresh_google_token() == "at-new"
    assert oauth.load_token("google")["refresh_token"] == "rt-new" and owner.row("calendar")["connected"]


# ── what a stored sign-in is worth ───────────────────────────────────────────

async def test_a_sign_in_withdrawn_at_google_stops_being_shown_as_connected(owner):
    owner.sign_in()
    owner.google.expire()
    owner.google.dead.add(f"rt {BOTH}")                                   # removed in the Google account
    for _ in range(3):                                                    # as the hub asks every minute
        assert (await owner.plugins["google-calendar"].list_events())[0]["failure"]["class"] == "sign_in_expired"
    row = owner.row()
    assert (row["connected"], row["state"], row["damaged"]) == (False, "revoked", False)
    assert owner.audit() == ["account_connected", "account_sign_in_ended"]            # one row, not one a minute
    owner.sign_in("gmail")
    assert owner.row()["state"] == "connected" and await owner.plugins["google-calendar"].list_events() == []


async def test_a_google_that_is_only_busy_ends_nothing(owner):
    owner.sign_in()
    for answer in (httpx.Response(503), httpx.Response(400, json={"error": "invalid_client"}),
                   httpx.Response(400, text="<html>")):
        owner.google.down = answer
        owner.page.post("/api/oauth/refresh?service=gmail", json={})
        assert owner.row()["state"] == "connected"
    owner.google.down = None
    assert owner.page.post("/api/oauth/refresh?service=gmail", json={}).json()["ok"] is True
    assert owner.audit()[-1] == "account_renewed"


@pytest.mark.parametrize("kept, state", [({}, "expired"), ({"refresh_token": "r"}, "connected"),
                                         ({"expires_in": "soon"}, "connected"), ({"expires_in": 9999}, "connected")])
def test_a_sign_in_past_its_hour_counts_only_when_it_can_be_renewed(owner, monkeypatch, kept, state):
    oauth.save_token("google", {"access_token": "a", "expires_in": 3599, **kept})
    now = time.time()
    monkeypatch.setattr(oauth.time, "time", lambda: now + 3700)
    assert owner.row()["state"] == state


@pytest.mark.skipif(os.name == "nt", reason="Windows has no owner-only mode bits; the data folder carries its own ACL")
def test_only_the_owner_of_this_computer_account_can_read_a_stored_sign_in(owner):
    old = os.umask(0)
    try:
        owner.sign_in()
    finally:
        os.umask(old)
    [stored] = owner.folder.glob("google*")
    assert stored.stat().st_mode & 0o777 == 0o600 and "at-1" not in stored.read_text()


def test_the_emergency_stop_refuses_to_connect_and_never_to_disconnect(owner, monkeypatch):
    owner.sign_in()
    page = owner.browser.to_the_provider(owner.begin("gmail")["url"])
    monkeypatch.setattr(estop, "is_engaged", lambda: True)
    refused = owner.page.post(CONNECT, json={})
    assert refused.status_code == 409 and "emergency stop" in refused.json()["error"]
    owner.google.asked.clear()
    assert owner.browser.get(owner.google.approve(page)).status_code == 400 and owner.google.asked == []
    assert owner.page.post("/api/oauth/gmail/disconnect", json={}).json()["ended_at_provider"] is True


# ── from the terminal ────────────────────────────────────────────────────────

def terminal(owner, *args, typed="", opens=None, monkeypatch=None):
    """``nerva …`` in this process; *opens* is the computer's browser."""
    opened = []

    def open_browser(address):
        opened.append(address)
        if opens is not None:
            threading.Thread(target=opens, args=(address,), daemon=True).start()
        return True

    monkeypatch.setattr(accounts_cmd.webbrowser, "open", open_browser)
    out, err = io.StringIO(), io.StringIO()
    context = Context(environ={}, out=out, err=err, inp=io.StringIO(typed),
                      client_factory=lambda _env: HubClient(owner.base, admin_token=ADMIN["X-Admin-Token"]))
    return SimpleNamespace(code=main(list(args), context=context), out=out.getvalue(), err=err.getvalue(), opened=opened)


def test_the_terminal_opens_the_browser_and_says_when_it_is_connected(owner, monkeypatch):
    def approve(address):
        owner.browser.get(owner.google.approve(owner.browser.to_the_provider(address)))

    done = terminal(owner, "accounts", "connect", "calendar", opens=approve, monkeypatch=monkeypatch)
    assert done.code == 0 and "Connected: Gmail and Google Calendar." in done.out, done.err
    assert len(done.opened) == 1 and owner.row()["connected"]
    assert "calendar  connected" in terminal(owner, "accounts", "list", monkeypatch=monkeypatch).out
    left = terminal(owner, "accounts", "disconnect", "gmail", monkeypatch=monkeypatch)
    assert left.code == 0 and "Google ended it too." in left.out and owner.google.revoked == [f"rt {BOTH}"]
    assert "calendar  not connected" in terminal(owner, "accounts", "list", monkeypatch=monkeypatch).out


def test_the_terminal_takes_the_return_itself_when_the_hub_is_on_another_computer(owner, monkeypatch, free_port):
    seen = []

    def approve(address):
        # Not through the hub: the provider's page, and back to the listener of the terminal.
        back = owner.google.approve(address)
        assert urlsplit(back).port == free_port
        seen.append(httpx.get(f"http://127.0.0.1:{free_port}{CALLBACK}?code=x&state=forged").status_code)
        seen.append(httpx.get(back).status_code)

    done = terminal(owner, "accounts", "connect", "gmail", "--port", str(free_port), opens=approve, monkeypatch=monkeypatch)
    assert done.code == 0 and "Connected: Gmail and Google Calendar." in done.out, done.err
    assert seen == [400, 200] and owner.row("gmail")["connected"]
    with pytest.raises(httpx.ConnectError):                               # it listened for one sign-in only
        httpx.get(f"http://127.0.0.1:{free_port}{CALLBACK}")


@pytest.fixture
def free_port():
    import socket

    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


def test_a_computer_without_a_browser_takes_the_pasted_address(owner, monkeypatch):
    class Owner(io.StringIO):
        """Reads the address the terminal printed, approves elsewhere, pastes what came of it."""
        def readline(self, *_):
            [flow] = oauth._flows.values()
            return owner.google.approve(flow.url) + "\n"

    out = io.StringIO()
    context = Context(environ={}, out=out, err=out, inp=Owner(),
                      client_factory=lambda _env: HubClient(owner.base, admin_token=ADMIN["X-Admin-Token"]))
    monkeypatch.setattr(accounts_cmd.webbrowser, "open", lambda _address: pytest.fail("there is no browser here"))
    assert main(["accounts", "connect", "gmail", "--no-browser"], context=context) == 0, out.getvalue()
    assert "https://accounts.google.com/" in out.getvalue() and owner.row("gmail")["connected"]


@pytest.mark.parametrize("typed, why", [("", "not the address"), ("nonsense\n", "not the address"),
                                        ("http://127.0.0.1/api/oauth/callback?code=c&state=s\n", "expired state")])
def test_a_wrong_address_signs_in_nothing(owner, monkeypatch, typed, why):
    done = terminal(owner, "accounts", "connect", "gmail", "--no-browser", typed=typed, monkeypatch=monkeypatch)
    assert done.code == 1 and why in done.err and not owner.row("gmail")["connected"]


def test_a_no_at_the_provider_ends_the_command_with_the_reason(owner, monkeypatch):
    def refuse(address):
        page = owner.browser.to_the_provider(address)
        owner.browser.get(f"{owner.base}{CALLBACK}?error=access_denied&state={asked_of(page)['state']}")

    done = terminal(owner, "accounts", "connect", "gmail", opens=refuse, monkeypatch=monkeypatch)
    assert done.code == 1 and "Google did not allow the sign-in" in done.err


def test_a_hub_that_restarts_while_the_terminal_waits_is_named_as_the_reason(owner, monkeypatch):
    def restart(_address):
        oauth._flows.clear()
        oauth._outcomes.clear()

    done = terminal(owner, "accounts", "connect", "gmail", opens=restart, monkeypatch=monkeypatch)
    assert done.code == 1 and "restarted" in done.err and "another sign-in" not in done.err
