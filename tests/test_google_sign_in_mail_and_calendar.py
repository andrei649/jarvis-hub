"""One Google sign-in gives Nerva mail and calendar, and each is "connected" only for what
Google granted. Driven through the hub's own OAuth routes with the real Gmail and Calendar
plugins; only Google itself is a fake (``tests/google_side.py``)."""
from types import SimpleNamespace

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from agents.core.plugins import oauth
from agents.core.plugins.gmail_plugin import GmailPlugin
from agents.core.plugins.google_calendar import GoogleCalendarPlugin
from agents.core.routers import oauth as routes
from agents.core.routers._deps import admin_guard
from tests.google_side import BOTH, CALENDAR, MAIL, connect_fake_google, state_of


@pytest.fixture
def hub(monkeypatch, tmp_path):
    google = connect_fake_google(monkeypatch, tmp_path)
    plugins = {"gmail": GmailPlugin(), "google-calendar": GoogleCalendarPlugin()}
    monkeypatch.setattr(routes, "get_orch", lambda: SimpleNamespace(plugins=plugins))
    monkeypatch.setattr(routes, "_cached_auth_urls", {})
    app = FastAPI()
    app.include_router(routes.router)
    app.dependency_overrides[admin_guard] = lambda: None       # the guard itself: tests/test_route_auth_matrix.py
    client = TestClient(app)

    def row(service):
        return client.get("/api/oauth/status").json()[service]

    def sign_in(service, scope=BOTH):
        google.granted = scope
        return client.get("/api/oauth/callback", params={"code": "c", "state": state_of(row(service)["auth_url"])})

    return SimpleNamespace(google=google, plugins=plugins, client=client, row=row, sign_in=sign_in)


# ── connected only for what Google granted ──────────────────────────────────

def test_a_gmail_sign_in_without_the_calendar_permission_leaves_calendar_to_connect(hub):
    assert hub.sign_in("gmail", MAIL).status_code == 200
    gmail, calendar = hub.row("gmail"), hub.row("calendar")
    assert (gmail["connected"], gmail["auth_url"]) == (True, None)
    assert (calendar["connected"], calendar["missing_permission"]) == (False, True)
    # Connecting the calendar asks for both, so it does not take mail away.
    assert CALENDAR.replace("/", "%2F") in calendar["auth_url"] or CALENDAR in calendar["auth_url"]
    assert MAIL in calendar["auth_url"]
    hub.sign_in("calendar", BOTH)
    assert hub.row("gmail")["connected"] and hub.row("calendar")["connected"]


# ── a failed exchange can be tried again ─────────────────────────────────────

@pytest.mark.parametrize("fault", [
    httpx.Response(400, json={"error": "invalid_grant"}), httpx.ConnectError("no route"),
    httpx.Response(200, text="<html>a captive portal</html>"), httpx.Response(200, json={"scope": BOTH})],
    ids=["refused", "unreachable", "not JSON", "no sign-in in it"])
def test_a_failed_exchange_says_so_keeps_the_old_sign_in_and_the_next_status_offers_one_that_works(hub, fault):
    hub.sign_in("gmail", MAIL)
    first = hub.row("calendar")["auth_url"]
    hub.google.down = fault
    failed = hub.sign_in("calendar")
    assert failed.status_code == 400 and "Sign-in failed" in failed.text
    assert hub.row("gmail")["connected"] is True              # what was there still is
    again = hub.row("calendar")["auth_url"]
    assert state_of(again) != state_of(first)
    hub.google.down = None
    assert hub.sign_in("calendar").status_code == 200 and hub.row("calendar")["connected"] is True


# ── no app at Google yet ─────────────────────────────────────────────────────

@pytest.mark.parametrize("unset", [("GOOGLE_CLIENT_ID",), ("GOOGLE_CLIENT_SECRET",),
                                   ("GOOGLE_CLIENT_ID", "GOOGLE_CLIENT_SECRET")])
def test_without_the_owners_app_there_is_no_address_and_the_missing_setting_is_named(hub, monkeypatch, unset):
    assert hub.row("gmail")["auth_url"]                       # offered, and kept, while the app was set
    made = set(oauth._expected_states)
    for name in unset:
        monkeypatch.setenv(name, "")
    oauth.init_from_env()
    for service in ("gmail", "calendar"):
        row = hub.row(service)
        assert (row["auth_url"], row["needs"], row["configured"]) == (None, list(unset), False)
        asked = hub.client.get("/api/oauth/auth-url", params={"service": service})
        assert asked.status_code == 409 and all(name in asked.json()["error"] for name in unset)
    assert {s for s in oauth._expected_states - made if s.startswith("google:")} == set()    # none for a dead end
    renewed = hub.client.post("/api/oauth/refresh?service=gmail").json()
    assert renewed["ok"] is False and all(name in renewed["error"] for name in unset)


# ── the running plugins follow the sign-in, with no restart ──────────────────

async def _read_both(plugins):
    return await plugins["gmail"].list_messages(), await plugins["google-calendar"].list_events()


async def test_after_a_sign_in_every_running_plugin_uses_it_even_one_that_held_an_older_narrower_one(hub):
    # The hub's own two, and the copies the mail and calendar skills keep for themselves.
    skills = {"gmail": GmailPlugin(), "google-calendar": GoogleCalendarPlugin()}
    hub.sign_in("gmail", MAIL)
    for plugins in (hub.plugins, skills):
        mail, events = await _read_both(plugins)
        assert mail == [] and events[0]["failure"]["class"] == "scope_missing"
    old = hub.plugins["gmail"].access_token
    hub.sign_in("calendar", BOTH)
    hub.google.asked.clear()
    for plugins in (hub.plugins, skills):
        assert await _read_both(plugins) == ([], [])
    new = oauth.load_token("google")["access_token"]
    assert new != old
    assert hub.google.used() == [new, new] and hub.google.used(host="gmail.googleapis.com") == [new, new]


async def test_a_plugin_started_with_a_narrower_token_from_the_env_file_uses_the_new_sign_in(hub, monkeypatch):
    narrow = hub.google.mint(MAIL)["access_token"]
    monkeypatch.setenv("GOOGLE_CALENDAR_TOKEN", narrow)
    hub.plugins["google-calendar"] = GoogleCalendarPlugin(access_token=narrow)
    [refused] = await hub.plugins["google-calendar"].list_events()
    assert refused["failure"]["class"] == "scope_missing"
    hub.sign_in("calendar")
    assert await hub.plugins["google-calendar"].list_events() == []


async def test_a_disconnect_reaches_the_copy_a_skill_holds_and_a_given_token_is_left_alone(hub):
    skill, given = GmailPlugin(), GmailPlugin(access_token=hub.google.mint(MAIL)["access_token"])
    hub.sign_in("gmail")
    assert await skill.list_messages() == [] and await given.list_messages() == []
    oauth.forget_token("google")
    hub.google.asked.clear()
    assert "not authenticated" in (await skill.list_messages())[0]["error"]
    assert hub.google.asked == []
    assert await given.list_messages() == []


# ── renewing from the panel ──────────────────────────────────────────────────

async def test_a_renewed_sign_in_is_used_by_the_running_plugins_at_once(hub):
    hub.sign_in("gmail")
    assert await _read_both(hub.plugins) == ([], [])
    hub.google.expire()
    assert hub.client.post("/api/oauth/refresh?service=calendar").json() == {"ok": True, "service": "calendar"}
    hub.google.asked.clear()
    assert await _read_both(hub.plugins) == ([], [])
    assert len(hub.google.asked) == 2                         # no refused request first


@pytest.mark.parametrize("fault, why", [
    (httpx.Response(400, json={"error": "invalid_grant"}), "connect again"), (httpx.ConnectError("x"), "could not be asked"),
    (httpx.Response(200, json={}), "connect again"), (httpx.Response(503), "ry again in a moment"),
    (httpx.Response(429), "ry again in a moment")])
def test_a_sign_in_that_is_not_renewed_says_why_and_is_kept(hub, fault, why):
    hub.sign_in("gmail")
    before = oauth.load_token("google")["access_token"]
    hub.google.down = fault
    answer = hub.client.post("/api/oauth/refresh?service=gmail")
    assert answer.status_code == 200 and answer.json()["ok"] is False and why in answer.json()["error"]
    assert oauth.load_token("google")["access_token"] == before


@pytest.mark.parametrize("answer", [httpx.Response(200, json={}), httpx.Response(200, text="<html>"), httpx.Response(503)],
                         ids=["no sign-in in it", "not JSON", "busy"])
def test_spotify_that_did_not_renew_is_not_called_renewed(hub, monkeypatch, answer):
    from agents.core import http_client

    monkeypatch.setenv("SPOTIFY_CLIENT_ID", "the-app")
    monkeypatch.setenv("SPOTIFY_CLIENT_SECRET", "the-app-key")
    monkeypatch.setitem(http_client._clients, "spotify", http_client.PluginHTTPClient(
        "spotify", resolver=lambda host, mode="public": (["93.184.216.34"], None),
        transport_factory=lambda _target: httpx.MockTransport(lambda _request: answer)))
    oauth.save_token("spotify", {"access_token": "held", "refresh_token": "r"})
    said = hub.client.post("/api/oauth/refresh?service=spotify").json()
    assert said["ok"] is False and "ry again in a moment" in said["error"]
    assert oauth.load_token("spotify")["access_token"] == "held"
