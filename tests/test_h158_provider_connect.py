"""H158: connect and revoke each supported provider from the desktop.

Through the routes the Integrations page calls: every provider the model setting offers can
be reached from the page, a key goes in and out for each row, and an account sign-in is
dropped everywhere it was held.
"""
import base64
import json
import os
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "agents")]

from agents.core import integration_keys, integrations_catalog, settings_db  # noqa: E402
from tests.google_side import HUB, asked_of, come_back, connect, provider_page  # noqa: E402
from tests.test_integrations_panel_routes import ADMIN, BASE, USER_TOKEN, hub  # noqa: E402,F401

VALUE = "synthetic-key-0123456789-abcd-QRST"


def codex_sign_in(expires_in=3600.0, account="synthetic"):
    claims = {"https://api.openai.com/auth": {"chatgpt_account_id": account}, "exp": int(time.time() + expires_in)}
    return f"h.{base64.urlsafe_b64encode(json.dumps(claims).encode()).decode().rstrip('=')}.synthetic-signature-ZZZZ"


def _rows(client):
    return client.get(BASE, headers=ADMIN).json()["integrations"]


def test_every_provider_the_model_setting_offers_can_be_connected_on_the_page(hub):  # noqa: F811
    offered, = [row["opts"] for row in settings_db.DEFAULTS
                if (row["category"], row["key"]) == ("llm", "compatible_provider")]
    rows = {row["name"]: row for row in _rows(hub.client) if row["kind"] == "model"}
    # The plan has its own sign-in card; "any OpenAI-compatible server" is the own-endpoint card.
    assert set(offered) - {"", "chatgpt-plan", "openai-compatible"} <= set(rows)
    assert {"gemini", "anthropic"} <= set(rows)
    assert "Custom OpenAI-Compatible" in rows["openai-responses"]["used"]
    assert {row["name"] for row in _rows(hub.client) if row["kind"] == "voice"} == {"elevenlabs", "fish-audio"}


def test_a_key_goes_in_and_out_for_every_row_of_the_page_and_every_image_provider(  # noqa: F811
        hub, tmp_path, monkeypatch):
    """The set of images is the running image service's own: a backend added there fails here until its
    key can be given and taken back on the page."""
    from agents.core.cloud_image_runtime import CloudImageRuntime

    images = CloudImageRuntime(SimpleNamespace(), kernel=None, redact=None, root=tmp_path)
    reads = {"openai": images.key, "fal": images.fal_key, "openrouter": images.openrouter_key, "krea": images.krea_key,
             "xai": images.xai_key, "deepinfra": images.deepinfra_key,
             "openai-codex": lambda: (images.codex_source() or {}).get("access_token")}
    assert set(reads) == set(images.status()["providers"])
    rows = [row for row in _rows(hub.client) if row["key"]["names"]]
    for name in {name for row in rows for name in row["key"]["names"]}:
        monkeypatch.setenv(name, "")
    codex = codex_sign_in()
    for row in rows:
        value = codex if row["id"] == "image.codex" else VALUE
        saved = hub.client.put(f"{BASE}/{row['id']}/key", headers=ADMIN, json={
            "value": value, "same_key": True, "acknowledge_training": True})
        assert saved.status_code == 200 and value not in saved.text, (row["id"], saved.text)
        assert saved.json()["integration"]["key"]["set"] is True, row["id"]
        assert os.environ[row["key"]["names"][0]] == value, row["id"]
    assert {name: read() for name, read in reads.items()} == {
        **dict.fromkeys(reads, VALUE), "openai-codex": codex}
    for row in rows:
        gone = hub.client.delete(f"{BASE}/{row['id']}/key", headers=ADMIN).json()
        # A name that several rows read goes with the last of them.
        assert gone["removed"] + gone["kept_for"] == [row["key"]["names"][0]], (row["id"], gone)
    assert not any(read() for read in reads.values())
    assert not any(os.environ.get(row["key"]["names"][0]) for row in rows)
    assert not any(row["key"]["set"] for row in _rows(hub.client))


def test_a_codex_sign_in_is_used_as_saved_and_a_wrong_one_is_refused_with_the_reason(hub, monkeypatch):  # noqa: F811
    from agents.core.media_backends import codex_image

    for name in ("NERVA_CODEX_IMAGE_OAUTH_TOKEN", "NERVA_CODEX_IMAGE_OAUTH_ENABLED", "NERVA_CODEX_IMAGE_OAUTH_BASE_URL"):
        monkeypatch.setenv(name, "")

    def put(value):
        return hub.client.put(f"{BASE}/image.codex/key", headers=ADMIN, json={"value": value})

    def row():
        return next(row for row in _rows(hub.client) if row["id"] == "image.codex")

    for wrong in ("sk-an-ordinary-key-0123456789", codex_sign_in(-5)):
        answer = put(wrong)
        assert answer.status_code == 422 and "codex login" in answer.json()["detail"] and wrong not in answer.text
    assert codex_image.configured_source() is None and row()["status"] == "not_set_up"
    good = codex_sign_in()
    saved = put(good)
    assert saved.status_code == 200 and good not in saved.text
    # Saving it is the switch: the image service has a sign-in and its one address now.
    credential = codex_image.resolve_credential()
    assert (credential.access_token, credential.base_url) == (good, codex_image.BASE_URL)
    assert row()["status"] == "key_set" and row()["problem"] == ""
    asked = []

    async def service(check, key, extra):
        asked.append((key, extra["ChatGPT-Account-ID"]))
        return {"verdict": "ok", "status_code": 200}

    monkeypatch.setattr("agents.core.llm.provider_report._ask_service", service)
    tested = hub.client.post(f"{BASE}/image.codex/test", headers=ADMIN, json={}).json()["test"]
    assert tested["ok"] is True and asked == [(good, "synthetic")]
    # It runs out later: the page says so instead of "key set".
    later = time.time() + 7200
    with monkeypatch.context() as patch:
        patch.setattr(codex_image.time, "time", lambda: later)
        assert row()["status"] == "error" and "run out" in row()["problem"]
    # The hub's own switch still decides, before and after the sign-in is saved.
    monkeypatch.setenv("NERVA_CODEX_IMAGE_OAUTH_ENABLED", "false")
    assert codex_image.configured_source() is None and "switched off" in row()["problem"]
    assert "switched off" in put(good).json()["detail"]
    monkeypatch.setenv("NERVA_CODEX_IMAGE_OAUTH_ENABLED", "")
    assert hub.client.delete(f"{BASE}/image.codex/key", headers=ADMIN).json()["removed"]
    assert codex_image.configured_source() is None
    # One set in the environment still needs the switch there, as before.
    monkeypatch.setenv("NERVA_CODEX_IMAGE_OAUTH_TOKEN", good)
    assert codex_image.configured_source() is None and "ENABLED=true" in row()["problem"]


def test_each_row_links_the_page_where_its_key_is_made_and_ended(hub):  # noqa: F811
    rows = {row["name"]: row for row in _rows(hub.client) if row["key"]["names"]}
    for name, page in integrations_catalog.KEY_PAGES.items():
        assert rows[name]["key_page"] == page
    assert {name for name, row in rows.items() if not row["key_page"].startswith("https://")} == set()


def test_a_voice_key_is_tested_with_the_service_and_is_not_a_choice(hub, monkeypatch):  # noqa: F811
    from agents.core.llm import provider_report

    asked = []

    async def service(check, key, extra):
        asked.append(key)
        return {"verdict": "auth_failed", "status_code": 401}

    monkeypatch.setattr(provider_report, "_ask_service", service)
    monkeypatch.setenv("ELEVENLABS_API_KEY", "")
    empty = hub.client.post(f"{BASE}/voice.elevenlabs/test", headers=ADMIN, json={}).json()["test"]
    assert empty["verdict"] == "not_configured" and asked == []
    hub.client.put(f"{BASE}/voice.elevenlabs/key", headers=ADMIN, json={"value": VALUE})
    result = hub.client.post(f"{BASE}/voice.elevenlabs/test", headers=ADMIN, json={}).json()["test"]
    assert asked == [VALUE] and result["ok"] is False and "rejected the key" in result["message"]
    used = hub.client.post(f"{BASE}/voice.elevenlabs/use", headers=ADMIN, json={})
    assert (used.status_code, used.json()["error"]) == (409, "not_selectable")


@pytest.fixture
def accounts(hub, monkeypatch, tmp_path):  # noqa: F811
    from agents.core.plugins import oauth
    from agents.core.routers import oauth as routes

    for client_id, client_secret, _account in APPS.values():      # the owner's own apps are set
        monkeypatch.setenv(client_id, "app-id")
        monkeypatch.setenv(client_secret, "app-key")
    monkeypatch.setattr(oauth, "TOKEN_DIR", tmp_path)
    monkeypatch.setattr(oauth, "_fernet", None)
    for name in ("GMAIL_ACCESS_TOKEN", "GOOGLE_CALENDAR_TOKEN", "SPOTIFY_ACCESS_TOKEN", "SPOTIFY_REFRESH_TOKEN"):
        monkeypatch.setenv(name, "")
    asked, answer = [], SimpleNamespace(ok=True)

    class Client:
        async def post(self, url, *, data, **_kwargs):
            asked.append((url, data))
            return SimpleNamespace(is_success=answer.ok)

    monkeypatch.setattr(oauth.PluginHTTPClient, "for_plugin", classmethod(lambda cls, name: Client()))
    hub.orch.plugins.update({
        "gmail": SimpleNamespace(access_token="g-live"), "google-calendar": SimpleNamespace(access_token="g-live"),
        "spotify": SimpleNamespace(access_token="s-live", refresh_token="s-refresh")})
    monkeypatch.setattr(routes, "get_orch", lambda: hub.orch)
    oauth.save_token("google", {"access_token": "g-live", "refresh_token": "g-refresh"})
    oauth.save_token("spotify", {"access_token": "s-live", "refresh_token": "s-refresh"})
    return SimpleNamespace(client=hub.client, orch=hub.orch, asked=asked, answer=answer, oauth=oauth)


def _status(client):
    return {name: row["connected"] for name, row in client.get("/api/oauth/status", headers=ADMIN).json().items()}


def test_disconnecting_google_ends_mail_and_calendar_here_and_at_google(accounts):
    assert _status(accounts.client) == {"gmail": True, "calendar": True, "spotify": True}
    body = accounts.client.post("/api/oauth/gmail/disconnect", headers=ADMIN, json={}).json()
    assert body == {"ok": True, "was_connected": True, "services": ["gmail", "calendar"],
                    "ended_at_provider": True, "env_still_set": []}
    assert _status(accounts.client) == {"gmail": False, "calendar": False, "spotify": True}
    # The running plugins let go too: nothing works on until the next restart.
    assert not accounts.orch.plugins["gmail"].access_token and not accounts.orch.plugins["google-calendar"].access_token
    assert accounts.asked == [("https://oauth2.googleapis.com/revoke", {"token": "g-refresh"})]
    assert ("account_disconnected" in [row[0] for row in accounts.orch.audit.rows]
            and "g-refresh" not in str(accounts.orch.audit.rows))
    again = accounts.client.post("/api/oauth/calendar/disconnect", headers=ADMIN, json={}).json()
    assert again["was_connected"] is False and len(accounts.asked) == 1


GOOGLE_LABELS = {"gmail": "Gmail", "calendar": "Google Calendar"}


@pytest.fixture
def google(accounts, monkeypatch):
    """Google's own side: it grants what the sign-in address asked for, less what the owner
    leaves unticked, and the token it returns names exactly that."""
    accounts.oauth.forget_token("google")
    side = SimpleNamespace(unticked=(), granted="", works=True, count=0)

    class Client:
        async def post(self, url, *, data, **_kwargs):
            side.count += 1
            return SimpleNamespace(is_success=side.works, text="", json=lambda: {
                "access_token": f"g-{side.count}", "refresh_token": "g-refresh", "scope": side.granted})

    monkeypatch.setattr(accounts.oauth.PluginHTTPClient, "for_plugin", classmethod(lambda cls, name: Client()))

    def row(service):
        return accounts.client.get("/api/oauth/status", headers=ADMIN).json()[service]

    def sign_in(service):
        page = provider_page(accounts.client, service, headers=ADMIN)
        side.granted = " ".join(s for s in asked_of(page)["scope"].split() if not s.endswith(side.unticked or ("//",)))
        return come_back(accounts.client, page)

    side.row, side.sign_in, side.live = row, sign_in, accounts.orch.plugins
    return side


@pytest.mark.parametrize("service", ["gmail", "calendar"])
def test_one_google_sign_in_connects_mail_and_calendar(google, service):
    assert not google.row("gmail")["connected"] and not google.row("calendar")["connected"]
    page = google.sign_in(service)
    assert page.status_code == 200 and "Gmail and Google Calendar are connected." in page.text
    assert google.row("gmail")["connected"] and google.row("calendar")["connected"]
    # The running plugins use it now, with no restart.
    assert google.live["gmail"].access_token == google.live["google-calendar"].access_token == "g-1"


@pytest.mark.parametrize("unticked, lacks, has", [
    ("auth/calendar", "calendar", "gmail"), ("gmail.modify", "gmail", "calendar")])
async def test_a_service_google_gave_no_permission_for_is_not_connected_and_can_be(google, accounts, unticked, lacks, has):
    google.unticked = (unticked,)
    page = google.sign_in(has)
    assert f"{GOOGLE_LABELS[has]} is connected. Google gave no permission for {GOOGLE_LABELS[lacks]}" in page.text
    row = google.row(lacks)
    assert (row["connected"], row["missing_permission"], row["damaged"]) == (False, True, False)
    assert google.row(has)["connected"] is True
    plugin = {"gmail": "gmail", "calendar": "google-calendar"}
    assert google.live[plugin[has]].access_token == "g-1" and not google.live[plugin[lacks]].access_token
    # Neither does the plugin pick it up from the store later.
    from agents.core.plugins import gmail_plugin, google_calendar

    real = {"gmail": gmail_plugin.GmailPlugin, "calendar": google_calendar.GoogleCalendarPlugin}[lacks]()
    await real._ensure_token()
    assert real.access_token == ""
    # A renewed sign-in keeps what it had; connecting the other one gives it both.
    assert await accounts.oauth.refresh_google_token() and google.row(lacks)["missing_permission"] is True
    google.unticked = ()
    google.sign_in(lacks)
    assert google.row("gmail")["connected"] and google.row("calendar")["connected"]


def test_a_sign_in_that_failed_can_be_started_again(google):
    google.works = False
    assert google.sign_in("gmail").status_code == 400 and google.row("gmail")["connected"] is False
    google.works = True
    assert google.sign_in("gmail").status_code == 200 and google.row("gmail")["connected"] is True


def test_a_disconnect_holds_when_the_provider_cannot_be_asked(accounts, monkeypatch):
    accounts.answer.ok = False
    monkeypatch.setenv("SPOTIFY_ACCESS_TOKEN", "from-the-env-file")
    google = accounts.client.post("/api/oauth/calendar/disconnect", headers=ADMIN, json={}).json()
    assert google["was_connected"] and google["ended_at_provider"] is False
    spotify = accounts.client.post("/api/oauth/spotify/disconnect", headers=ADMIN, json={}).json()
    assert spotify["ended_at_provider"] is False and spotify["env_still_set"] == ["SPOTIFY_ACCESS_TOKEN"]
    assert not any(_status(accounts.client).values()) and len(accounts.asked) == 1
    assert not accounts.orch.plugins["spotify"].refresh_token


async def test_a_refresh_that_was_under_way_does_not_bring_a_disconnected_account_back(accounts, monkeypatch):
    class Slow:
        async def post(self, url, **_kwargs):
            accounts.oauth.forget_token("google")
            return SimpleNamespace(is_success=True, json=lambda: {"access_token": "g-new"}, text="")

    monkeypatch.setattr(accounts.oauth.PluginHTTPClient, "for_plugin", classmethod(lambda cls, name: Slow()))
    assert await accounts.oauth.refresh_google_token() is None
    assert accounts.oauth.load_token("google") is None


@pytest.mark.parametrize("damage", ["{bad", "[1]", "\x00", "other key"])
def test_a_damaged_sign_in_is_shown_as_damaged_and_can_be_removed(accounts, tmp_path, damage):
    stored = tmp_path / "google_token.json"
    if damage == "other key":          # whole, but encrypted with a key this hub no longer has
        from cryptography.fernet import Fernet

        accounts.oauth._fernet = Fernet(Fernet.generate_key())
    else:
        stored.write_text(damage, encoding="utf-8")
    row = accounts.client.get("/api/oauth/status", headers=ADMIN).json()["gmail"]
    assert (row["connected"], row["damaged"]) == (False, True)
    body = accounts.client.post("/api/oauth/gmail/disconnect", headers=ADMIN, json={}).json()
    assert body["was_connected"] is True and not stored.exists()
    # Google is not asked with something that is no sign-in, and the answer does not say it was.
    assert body["ended_at_provider"] is False and accounts.asked == []
    assert accounts.client.get("/api/oauth/status", headers=ADMIN).json()["gmail"]["damaged"] is False


APPS = {"google": ("GOOGLE_CLIENT_ID", "GOOGLE_CLIENT_SECRET", "gmail"),
        "spotify": ("SPOTIFY_CLIENT_ID", "SPOTIFY_CLIENT_SECRET", "spotify")}


@pytest.mark.parametrize("service", list(APPS))
def test_a_sign_in_starts_from_the_page_alone_with_the_owners_own_app(accounts, monkeypatch, service):
    client_id, client_secret, account = APPS[service]
    for name in (client_id, client_secret):
        monkeypatch.setenv(name, "")
    accounts.oauth.forget_token(service)
    accounts.oauth.init_from_env()
    path = f"{BASE}/apps/{service}"

    def status():
        return accounts.client.get("/api/oauth/status", headers=ADMIN).json()[account]

    assert status()["needs"] == [client_id, client_secret]
    assert connect(accounts.client, account, headers=ADMIN).status_code == 409
    half = accounts.client.put(path, headers=ADMIN, json={"client_id": "the-app-id"})
    assert half.status_code == 422 and client_secret in half.json()["detail"] and status()["configured"] is False
    broken = accounts.client.put(path, headers=ADMIN, json={"client_id": "the-app-id", "client_secret": "a\u2026b"})
    assert broken.status_code == 422 and not os.environ.get(client_id)          # both, or neither
    saved = accounts.client.put(path, headers=ADMIN, json={"client_id": "the-app-id", "client_secret": "the-app-secret"})
    assert saved.status_code == 200 and "the-app-" not in saved.text
    assert all(value["set"] and value["source"] == "hub" for value in saved.json()["app"]["values"])
    # At once, with no restart: the address to sign in at is the new app's.
    assert status()["configured"] is True
    page = provider_page(accounts.client, account, headers=ADMIN)
    assert asked_of(page)["client_id"] == "the-app-id"
    assert "the-app-secret" not in str(accounts.orch.audit.rows)
    if service == "spotify":
        assert accounts.orch.plugins["spotify"].client_secret == "the-app-secret"
    listed = accounts.client.get(BASE, headers=ADMIN)
    assert "the-app-" not in listed.text and listed.json()["apps"][service]["redirect_uri"].endswith("/api/oauth/callback")
    # The address to enter at the provider is the one this browser will be sent back to.
    there = accounts.client.get(f"{HUB}{BASE}", headers=ADMIN).json()["apps"][service]["redirect_uri"]
    assert there == asked_of(page)["redirect_uri"] == f"{HUB}/api/oauth/callback"
    # The next start reads it back from the store.
    integration_keys.reset_for_tests()
    assert {client_id, client_secret} <= set(integration_keys.apply_stored())
    gone = accounts.client.delete(path, headers=ADMIN).json()
    assert gone["removed"] == [client_id, client_secret] and status()["configured"] is False
    assert connect(accounts.client, account, headers=ADMIN).status_code == 409
    # A sign-in that was under way was for the app that is gone.
    assert come_back(accounts.client, page).status_code == 400
    # What the hub's environment sets is edited there.
    monkeypatch.setenv(client_id, "from-the-env-file")
    owned = accounts.client.put(path, headers=ADMIN, json={"client_id": "x", "client_secret": "y"})
    assert (owned.status_code, owned.json()["error"]) == (409, "env_managed")


def test_the_nous_client_id_is_entered_on_the_page_and_the_sign_in_uses_it(accounts, monkeypatch):
    from agents.core.llm.nous_auth import NousAuthError, NousAuthService

    monkeypatch.setenv("JARVIS_NOUS_CLIENT_ID", "")
    with pytest.raises(NousAuthError, match="client_id_required"):
        NousAuthService()._client_id()
    wrong = accounts.client.put(f"{BASE}/apps/nous", headers=ADMIN, json={"client_id": "nerva-app", "client_secret": "x"})
    assert wrong.status_code == 422
    assert accounts.client.put(f"{BASE}/apps/nous", headers=ADMIN, json={"client_id": "nerva-app"}).status_code == 200
    assert NousAuthService()._client_id() == "nerva-app"
    assert accounts.client.delete(f"{BASE}/apps/nous", headers=ADMIN).json()["removed"] == ["JARVIS_NOUS_CLIENT_ID"]
    with pytest.raises(NousAuthError):
        NousAuthService()._client_id()


def test_only_the_owner_on_this_page_may_set_or_remove_an_app(accounts):
    for method in ("PUT", "DELETE"):
        body = {"client_id": "x", "client_secret": "y"} if method == "PUT" else None
        user = accounts.client.request(method, f"{BASE}/apps/google", headers={"X-User-Token": USER_TOKEN}, json=body)
        assert user.status_code in (401, 403)
        elsewhere = accounts.client.request(method, f"{BASE}/apps/google", json=body, headers={
            **ADMIN, "Origin": "https://other.example", "Sec-Fetch-Site": "cross-site"})
        assert elsewhere.status_code == 403
    odd = accounts.client.put(f"{BASE}/apps/google", headers=ADMIN, json={"client_id": ["the-app-secret"]})
    assert odd.status_code == 422 and "the-app-secret" not in odd.text


def test_only_the_owner_on_this_page_may_disconnect_an_account(accounts):
    user = accounts.client.post("/api/oauth/gmail/disconnect", headers={"X-User-Token": USER_TOKEN}, json={})
    assert user.status_code in (401, 403)
    elsewhere = accounts.client.post("/api/oauth/gmail/disconnect", json={}, headers={
        **ADMIN, "Origin": "https://other.example", "Sec-Fetch-Site": "cross-site"})
    assert elsewhere.status_code == 403
    assert accounts.client.post("/api/oauth/nothing/disconnect", headers=ADMIN, json={}).status_code == 422
    assert _status(accounts.client)["gmail"] is True and accounts.asked == []


def test_disconnecting_the_chatgpt_plan_makes_the_running_router_let_go(hub, monkeypatch):  # noqa: F811
    from agents import web
    from agents.core import chatgpt_connection
    from agents.core.routers import _deps, chatgpt_plan

    web.app.dependency_overrides[_deps.owner_web_principal] = lambda: SimpleNamespace(admin=True, channel="web")
    web.app.dependency_overrides[chatgpt_plan._same_page] = lambda: None
    monkeypatch.setattr(chatgpt_connection, "disconnect", lambda: None)
    before = hub.orch.llm_router.detects
    response = hub.client.post("/api/admin/chatgpt-plan/disconnect", headers=ADMIN, json={})
    assert response.json() == {"connected": False} and hub.orch.llm_router.detects == before + 1


def test_the_keys_the_page_sets_are_never_handed_to_a_sandboxed_child():
    from agents.core import code_env

    assert integrations_catalog.managed_keys() <= code_env._MANAGED_NAMES
    assert integration_keys.HINT_MIN_LENGTH >= 20
