"""H290: each tool says which key or sign-in it needs and what that is worth now: not set, set, working,
expired, revoked or refused. The answer comes from what the service last said, survives a restart, is the
same on the page and in ``nerva config env --credentials``, and shows no value anywhere.

The services are fakes: one on a real loopback port (n8n), the others behind the hub's own HTTP clients."""
from __future__ import annotations

import base64
import io
import json
import logging
import threading
import time
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, HTTPServer
from types import SimpleNamespace

import httpx
import pytest

from agents.cli import nerva
from agents.core import (
    credential_catalog,
    credential_states,
    env_provenance,
    http_client,
    integration_keys,
    settings_db,
)
from agents.core.plugins import oauth
from agents.core.plugins.n8n import N8NPlugin
from tests.spotify_side import connect_fake_spotify
from tests.test_integrations_panel_routes import ADMIN, USER_TOKEN, hub  # noqa: F401

STATES = "/api/admin/credentials"
OLD, NEW = "n8n-h290-canary-0123456789-old", "n8n-h290-canary-0123456789-new"
NAMES = ("N8N_API_KEY", "EXA_API_KEY", "ELEVENLABS_API_KEY", "GITHUB_TOKEN", "META_ADS_ACCESS_TOKEN",
         "GMAIL_ACCESS_TOKEN", "DASHSCOPE_API_KEY", "TELEGRAM_BOT_TOKEN", "BRAVE_SEARCH_API_KEY",
         "DEEPSEEK_API_KEY", "SPOTIFY_ACCESS_TOKEN", "SPOTIFY_REFRESH_TOKEN", "SPOTIFY_CLIENT_ID", "SPOTIFY_CLIENT_SECRET")


@pytest.fixture
def owner(hub, tmp_path, monkeypatch):  # noqa: F811
    """The page and the terminal of one hub on a data folder of its own."""
    monkeypatch.setenv("JARVIS_HOME", str(tmp_path))
    monkeypatch.setattr(env_provenance, "REPO_ENV_FILE", tmp_path / "absent.env")
    monkeypatch.setattr(settings_db, "_field_cipher", None)
    monkeypatch.setattr(oauth, "TOKEN_DIR", tmp_path / "tokens")
    (tmp_path / "tokens").mkdir()
    (tmp_path / "home").mkdir()
    for name in NAMES:
        monkeypatch.setenv(name, "")
        monkeypatch.delenv(name)

    def page():
        answer = hub.client.get(STATES, headers=ADMIN)
        assert answer.status_code == 200, answer.text
        seen.append(answer.text)
        return {row["id"]: row for row in answer.json()["tools"]}

    def terminal(*views, **environ):
        env = {"JARVIS_HOME": str(tmp_path), "JARVIS_USER_HOME": str(tmp_path / "home"), "JARVIS_TESTING": "1", **environ}
        said = []
        for extra in (["--json", "--set"], *views):
            out, err = io.StringIO(), io.StringIO()
            context = nerva.Context(environ=env, out=out, err=err, client_factory=lambda _env: pytest.fail("asked a hub"))
            assert nerva.main(["config", "env", "--credentials", *extra], context=context) == 0, err.getvalue()
            said.append(out.getvalue())
        seen.extend(said)
        return {row["id"]: row for row in json.loads(said[0])["tools"]}, said[-1]

    seen: list[str] = []
    return SimpleNamespace(page=page, terminal=terminal, seen=seen, root=tmp_path, hub=hub,
                           state=lambda row: page()[row]["state"])


def _behind(monkeypatch, plugin, answer):
    """*answer* (a function of the request) behind the hub's own client of *plugin*."""
    monkeypatch.setitem(http_client._clients, plugin, http_client.PluginHTTPClient(
        plugin, resolver=lambda host, mode="public": (["93.184.216.34"], None),
        transport_factory=lambda _target: httpx.MockTransport(answer)))
    return http_client.PluginHTTPClient.for_plugin(plugin)


@pytest.fixture
def n8n(monkeypatch):
    """An n8n on this computer that takes the keys in ``good`` and refuses every other."""
    good: set[str] = set()

    class Side(BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            known = self.headers.get("X-N8N-API-KEY") in good
            body = b'{"data": []}' if known else b'{"message": "unauthorized"}'
            self.send_response(200 if known else 401)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_args):
            pass

    server = HTTPServer(("127.0.0.1", 0), Side)
    threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()
    monkeypatch.setattr(http_client, "_clients", {})
    monkeypatch.setattr("agents.core.resilience._circuit_breakers", {})
    yield SimpleNamespace(good=good, address=f"http://127.0.0.1:{server.server_port}")
    server.shutdown()
    server.server_close()


async def test_a_key_that_worked_and_is_now_refused_reads_revoked(owner, n8n, monkeypatch, caplog):
    caplog.set_level(logging.DEBUG)
    row = owner.page()["plugin.n8n"]
    assert row["state"] == "missing" and row["plugin"] == "n8n" and row["keys"][0]["name"] == "N8N_API_KEY"
    assert "N8N_API_KEY" in row["next"]

    monkeypatch.setenv("N8N_API_KEY", OLD)
    assert owner.state("plugin.n8n") == "set"                       # nobody has asked n8n yet
    n8n.good.add(OLD)
    plugin = N8NPlugin(n8n.address)
    assert (await plugin.list_workflows())["ok"]
    working = owner.page()["plugin.n8n"]
    assert working["state"] == "working" and working["checked_at"] == pytest.approx(time.time(), abs=60)

    n8n.good.clear()                                                # deleted over there
    assert not (await plugin.list_workflows())["ok"]
    revoked = owner.page()["plugin.n8n"]                            # read from the file: a restart changes nothing
    assert revoked["state"] == "revoked" and "worked" in revoked["means"] and "N8N_API_KEY" in revoked["next"]
    rows, text = owner.terminal([], N8N_API_KEY=OLD)
    assert rows["plugin.n8n"]["state"] == "revoked" and rows["plugin.n8n"]["status"] == "present"
    assert "N8N_API_KEY" in rows["plugin.n8n"]["setup"] and "revoked  n8n" in text

    monkeypatch.setenv("N8N_API_KEY", NEW)
    assert owner.state("plugin.n8n") == "set"                       # what was said is about the other key
    assert owner.terminal(N8N_API_KEY=NEW)[0]["plugin.n8n"]["state"] == "set"
    assert not (await N8NPlugin(n8n.address).list_workflows())["ok"]
    refused = owner.page()["plugin.n8n"]
    assert refused["state"] == "refused" and "never" in refused["means"]      # nothing says that it was revoked

    kept = b"".join(path.read_bytes() for path in owner.root.rglob("*") if path.is_file())
    shown = "\n".join([*owner.seen, *(record.getMessage() for record in caplog.records)])
    for value in (OLD, NEW):
        for shape in (value, value[-4:], base64.b64encode(value.encode()).decode()):
            assert shape not in shown
        assert value.encode() not in kept


def test_only_the_admin_reads_the_states(owner):
    assert owner.hub.client.get(STATES, headers={"X-User-Token": USER_TOKEN}).status_code in (401, 403)


async def test_the_same_answer_again_writes_nothing(owner, n8n, monkeypatch):
    monkeypatch.setenv("N8N_API_KEY", OLD)
    plugin = N8NPlugin(n8n.address)
    for accepted in (True, False):
        n8n.good.update([OLD] if accepted else [])
        n8n.good.intersection_update([OLD] if accepted else [])
        await plugin.list_workflows()
        files = {p: p.stat().st_mtime_ns for p in (owner.root / "security").rglob("*") if p.is_file()}
        assert files
        for _ in range(3):
            await plugin.list_workflows()
        assert {p: p.stat().st_mtime_ns for p in (owner.root / "security").rglob("*") if p.is_file()} == files


async def test_a_damaged_record_says_nothing_and_does_not_stop_the_tool(owner, n8n, monkeypatch):
    monkeypatch.setenv("N8N_API_KEY", OLD)
    n8n.good.add(OLD)
    plugin = N8NPlugin(n8n.address)
    await plugin.list_workflows()
    record = next(p for p in (owner.root / "security").iterdir() if "credential" in p.name)
    for damage in (b"{", b"[]", b'{"salt": 1, "seen": []}', b'{"salt": "00", "seen": {"plugin.n8n|N8N_API_KEY": 7}}', b"\xff",
                   b"[" * 100_000):
        record.write_bytes(damage)
        assert owner.state("plugin.n8n") == "set"
        assert owner.terminal([], N8N_API_KEY=OLD)[0]["plugin.n8n"]["state"] == "set"
        assert (await plugin.list_workflows())["ok"]
        assert owner.state("plugin.n8n") == "working"
    for field, damage in (("mark", "\u00e9"), ("held", "\u00e9"), ("at", float("nan")), ("at", 5e11), ("worked_at", float("inf")), ("ends_at", 1e300)):
        held = json.loads(record.read_text(encoding="utf-8"))
        held["seen"]["plugin.n8n|N8N_API_KEY"][field] = damage          # one line of it, and the rest is whole
        record.write_text(json.dumps(held), encoding="utf-8")
        assert owner.state("plugin.n8n") == "set"
        assert owner.terminal([], N8N_API_KEY=OLD)[0]["plugin.n8n"]["state"] == "set"
        assert (await plugin.list_workflows())["ok"]
        assert owner.state("plugin.n8n") == "working"


# ── a key kept in the hub's own stores ───────────────────────────────────────

def test_a_key_saved_on_the_page_goes_from_working_to_revoked_and_a_new_one_starts_again(owner, monkeypatch):
    accepts = {OLD}

    def exa(request):
        if request.headers.get("x-api-key") not in accepts:
            return httpx.Response(401, json={"error": "Invalid API key"})
        return httpx.Response(200, json={"results": [{"title": "t", "url": "https://example.org", "text": "x"}]})

    from agents.core.plugins.websearch import WebSearchPlugin

    _behind(monkeypatch, "websearch", exa)
    page = owner.hub.client
    owner.hub.orch.plugins["websearch"] = WebSearchPlugin(tavily_api_key="", rescue=False)
    base = "/api/admin/integrations/search.exa"

    def save(value):
        assert page.put(f"{base}/key", json={"value": value}, headers=ADMIN).status_code == 200

    save(OLD)
    assert owner.state("search.exa") == "set"
    page.post(f"{base}/test", json={}, headers=ADMIN)
    assert owner.state("search.exa") == "working"
    assert owner.terminal()[0]["search.exa"]["state"] == "working"          # read without opening the store
    accepts.clear()
    integration = page.post(f"{base}/test", json={}, headers=ADMIN).json()["integration"]
    assert integration["status"] == "error" and "revoked" in integration["problem"]
    row = owner.page()["search.exa"]
    assert row["state"] == "revoked" and row["tools"] == ["web_search"]
    assert owner.terminal()[0]["search.exa"]["state"] == "revoked"
    save(NEW)
    assert owner.state("search.exa") == "set" and owner.terminal()[0]["search.exa"]["state"] == "set"
    assert OLD not in "".join(owner.seen) and NEW not in "".join(owner.seen)


async def test_a_key_kept_in_the_settings_has_the_same_states(owner, monkeypatch):
    from agents.core.plugins.crm_sync import CRMSyncPlugin

    answers = [httpx.Response(200, json={"id": "1"}), httpx.Response(401, json={"code": "unauthorized"})]
    _behind(monkeypatch, "crm-sync", lambda _request: answers[0])
    monkeypatch.setattr("agents.core.resilience._circuit_breakers", {})
    assert owner.state("plugin.crm-sync") == "missing"
    settings_db.put_category("plugins", {"notion_integration_token": OLD, "notion_database_id": "db"})
    plugin = CRMSyncPlugin(settings_db.get_value("plugins", "notion_integration_token"), "db")
    for expected in ("working", "revoked"):
        await plugin.client.post("https://api.notion.com/v1/pages", headers={"Authorization": f"Bearer {OLD}"}, json={})
        assert owner.state("plugin.crm-sync") == expected
        assert owner.terminal()[0]["plugin.crm-sync"]["state"] == expected
        answers.pop(0)
    settings_db.put_category("plugins", {"notion_integration_token": NEW})
    assert owner.state("plugin.crm-sync") == owner.terminal()[0]["plugin.crm-sync"]["state"] == "set"


async def test_a_connector_key_stored_by_name_has_the_same_states(owner, monkeypatch):
    from agents.core.connector_failures import GraphQLRefusal
    from agents.core.writeback import HttpWriteBackClient

    ended = {"errors": [{"message": "Authentication required", "extensions": {"code": "AUTHENTICATION_ERROR"}}]}
    said = {"data": {"issueCreate": {"success": True}}}
    _behind(monkeypatch, "writeback_linear", lambda _request: httpx.Response(200, json=said))     # Linear refuses with a 200 too
    row = owner.page()["connector.linear"]
    assert row["state"] == "missing" and row["keys"][0]["name"] == "linear_token" and "Secrets" in row["next"]
    store = integration_keys._store()
    store.set("linear_token", OLD)
    assert owner.state("connector.linear") == "set"

    async def write():
        await HttpWriteBackClient().write("linear", "create_issue", {"team_id": "t", "title": "x"}, {"token": OLD})

    await write()
    assert owner.state("connector.linear") == owner.terminal()[0]["connector.linear"]["state"] == "working"
    said = {"errors": [{"message": "Team not found"}]}                              # about the request
    with pytest.raises(GraphQLRefusal):
        await write()
    assert owner.state("connector.linear") == "working"
    said = ended
    with pytest.raises(GraphQLRefusal):
        await write()
    assert owner.state("connector.linear") == owner.terminal()[0]["connector.linear"]["state"] == "revoked"
    store.set("linear_token", NEW)
    assert owner.state("connector.linear") == owner.terminal()[0]["connector.linear"]["state"] == "set"
    assert not any(value in "".join(owner.seen) for value in (OLD, NEW))


async def test_the_same_refused_value_saved_again_reads_the_same_in_the_terminal(owner, monkeypatch):
    """A store encrypts it anew, and nothing new is said about it."""
    client = _behind(monkeypatch, "crm-sync", lambda _request: httpx.Response(401, json={"code": "unauthorized"}))
    exa = _behind(monkeypatch, "websearch", lambda _request: httpx.Response(401, json={}))
    monkeypatch.setenv("EXA_API_KEY", OLD)

    async def ask():
        await client.post("https://api.notion.com/v1/pages", headers={"Authorization": f"Bearer {OLD}"}, json={})
        await exa.post("https://api.exa.ai/search", headers={"x-api-key": OLD}, json={})

    for database in ("db", "db-2"):
        settings_db.put_category("plugins", {"notion_integration_token": OLD, "notion_database_id": database})
        await ask()
        assert owner.state("plugin.crm-sync") == owner.terminal()[0]["plugin.crm-sync"]["state"] == "refused"
    monkeypatch.delenv("EXA_API_KEY")                               # moved from .env into the hub's store
    assert owner.hub.client.put("/api/admin/integrations/search.exa/key", json={"value": OLD}, headers=ADMIN).status_code == 200
    await ask()
    assert owner.state("search.exa") == owner.terminal()[0]["search.exa"]["state"] == "refused"


async def test_trello_says_which_of_its_two_keys_is_wrong(owner, monkeypatch):
    integration_keys._store().update({"trello_token": OLD, "trello_api_key": NEW}, ())
    client = _behind(monkeypatch, "writeback_trello", lambda _request: httpx.Response(401, text="invalid key"))
    await client.post("https://api.trello.com/1/cards", params={"key": NEW, "token": OLD})
    row = owner.page()["connector.trello"]
    assert row["state"] == "refused" and [key["state"] for key in row["keys"]] == ["set", "refused"]
    assert "trello_api_key" in row["next"]


def test_a_stored_key_that_does_not_open_is_unreadable_not_missing(owner):
    from cryptography.fernet import Fernet

    integration_keys._store().set("linear_token", OLD)
    integration_keys._store().set(integration_keys.KEY_PREFIX + "EXA_API_KEY", OLD)
    settings_db.put_category("plugins", {"notion_integration_token": OLD})
    (owner.root / "security" / "secrets.enc.key").write_bytes(Fernet.generate_key())
    settings_db._field_cipher = None                # as after a restart
    rows = owner.page()
    assert rows["connector.linear"]["state"] == rows["search.exa"]["state"] == "unreadable"
    assert rows["plugin.crm-sync"]["state"] == "unreadable" and rows["plugin.crm-sync"]["source"] == "the settings store"
    assert rows["connector.linear"]["next"] and rows["search.exa"]["next"]


# ── what an answer means ─────────────────────────────────────────────────────

META = "https://graph.facebook.com/v19.0/act_1/campaigns"


@pytest.mark.parametrize("status, body, state", [
    (400, {"error": {"code": 190, "type": "OAuthException", "error_subcode": 463,
                     "message": "Error validating access token: Session has expired on Tuesday."}}, "expired"),
    (400, {"error": {"code": 190, "type": "OAuthException", "message": "Invalid OAuth access token"}}, "refused"),
    (401, {"error": {"message": "This token was revoked."}}, "revoked"),
    (401, {"error": {"message": "The token is invalid or expired"}}, "refused"),        # it does not say which
    (401, {"error": {"message": "invalid, expired, or revoked token"}}, "refused"),
    (401, {"error": "invalid_or_expired_token"}, "refused"),
    (401, {"error": {"message": "The key is not valid. Check that it has not expired."}}, "refused"),
    (401, {"error": {"message": "Invalid token. It may have been revoked."}}, "refused"),
    (400, {"error": {"code": 100, "message": "Unknown field"}}, "set"),                 # about the request
    (403, {"error": {"code": 200, "message": "Missing permission ads_read"}}, "set"),   # it knows the key
    (429, {"error": {"message": "slow down"}}, "set"), (500, {}, "set"), (302, {}, "set"),
])
async def test_an_answer_is_read_for_what_it_says_about_the_key(owner, monkeypatch, status, body, state):
    monkeypatch.setenv("META_ADS_ACCESS_TOKEN", OLD)
    client = _behind(monkeypatch, "meta-ads", lambda _request: httpx.Response(status, json=body))
    answer = await client.get(META, params={"access_token": OLD})
    assert answer.json() == body                                    # the plugin still reads it whole
    assert owner.state("plugin.meta-ads") == state


async def test_the_date_a_service_names_for_a_key_ends_it_without_another_request(owner, monkeypatch):
    monkeypatch.setenv("GITHUB_TOKEN", OLD)
    ends = [datetime.now(UTC) + timedelta(days=3)]
    client = _behind(monkeypatch, "oracle-bridge", lambda _request: httpx.Response(200, json=[], headers={
        "github-authentication-token-expiration": f"{ends[0]:%Y-%m-%d %H:%M:%S} UTC"}))
    ask = lambda: client.get("https://api.github.com/repos/o/r/pulls", headers={"Authorization": f"token {OLD}"})  # noqa: E731
    await ask()
    row = owner.page()["plugin.oracle-bridge"]
    assert row["state"] == "working" and row["ends_at"] == pytest.approx(ends[0].timestamp(), abs=2)
    ends[0] = datetime.now(UTC) + timedelta(hours=1)            # shortened over there
    await ask()
    later = time.time() + 3601
    monkeypatch.setattr(credential_states, "_now", lambda: later)
    assert owner.state("plugin.oracle-bridge") == "expired"
    assert owner.terminal(GITHUB_TOKEN=OLD)[0]["plugin.oracle-bridge"]["state"] == "expired"


def test_a_key_that_carries_its_own_end_reads_expired_before_it_is_sent(owner, monkeypatch):
    def key(ends):
        part = lambda data: base64.urlsafe_b64encode(json.dumps(data).encode()).decode().rstrip("=")  # noqa: E731
        return ".".join((part({"alg": "HS256"}), part({"aud": "public-api", "exp": int(ends)}), "c2lnbmF0dXJl"))

    monkeypatch.setenv("N8N_API_KEY", key(time.time() + 3600))
    assert owner.state("plugin.n8n") == "set"
    monkeypatch.setenv("N8N_API_KEY", key(time.time() - 5))
    assert owner.state("plugin.n8n") == "expired"
    assert owner.terminal(N8N_API_KEY=key(time.time() - 5))[0]["plugin.n8n"]["state"] == "expired"
    monkeypatch.setenv("N8N_API_KEY", key(10 ** 300))               # no page can show such a date
    row = owner.page()["plugin.n8n"]
    assert row["state"] == "set" and row["ends_at"] is None


async def test_an_hourly_sign_in_token_that_stops_after_its_hour_has_expired(owner, monkeypatch):
    monkeypatch.setenv("GMAIL_ACCESS_TOKEN", OLD)
    ok, no = httpx.Response(200, json={}), httpx.Response(401, json={"error": {"code": 401}})
    answers = [ok, no, httpx.Response(200, json={}), httpx.Response(401, json={})]
    client = _behind(monkeypatch, "gmail", lambda _request: answers.pop(0))
    ask = lambda: client.get("https://gmail.googleapis.com/gmail/v1/users/me/profile",  # noqa: E731
                             headers={"Authorization": f"Bearer {OLD}"})
    await ask()
    assert owner.state("account.gmail") == "working"
    await ask()                                                 # it was made well before it was first used
    row = owner.page()["account.gmail"]
    assert row["state"] == "expired" and "hour" in row["means"]
    await ask()
    assert owner.state("account.gmail") == "working"
    later = time.time() + 3700
    monkeypatch.setattr(credential_states, "_now", lambda: later)
    assert owner.state("account.gmail") == "expired"
    await ask()
    assert owner.state("account.gmail") == "expired"


@pytest.mark.parametrize("row, sender, name, address, lives", [
    ("connector.m365", "writeback_m365", "m365_token", "https://graph.microsoft.com/v1.0/me/messages", 3600),
    ("connector.x", "social_x", "x_api_token", "https://api.x.com/2/tweets", 7200)])
async def test_a_short_lived_token_reads_expired_after_its_time_unless_it_still_works(owner, monkeypatch, row, sender, name, address, lives):
    integration_keys._store().set(name, OLD)
    status, start, passed = 200, time.time(), 0.0
    monkeypatch.setattr(credential_states, "_now", lambda: start + passed)
    client = _behind(monkeypatch, sender, lambda _request: httpx.Response(status, json={}))
    ask = lambda: client.post(address, headers={"Authorization": f"Bearer {OLD}"}, json={})  # noqa: E731
    await ask()
    passed = lives - 100.0
    await ask()
    assert owner.state(row) == "working"
    passed = lives + 100.0
    assert owner.state(row) == "expired"
    await ask()                                                     # some are given longer
    assert owner.state(row) == owner.terminal()[0][row]["state"] == "working"
    status = 401
    await ask()
    assert owner.state(row) == "expired"


async def test_the_key_of_a_cloud_voice_is_judged_by_what_the_voice_answers(owner, monkeypatch, tmp_path):
    """Each voice sends its key through the one client of the speech services; OpenAI's sends the models' key."""
    from agents.core.voice import openai_speech, tts

    settings = {"speech_server_url": "https://api.openai.com/v1"}
    monkeypatch.setattr(openai_speech, "_setting", lambda key: settings.get(key, ""))
    monkeypatch.setattr(tts, "_cloud_voice_key", lambda _provider, name: OLD)
    said = {}
    monkeypatch.setattr(openai_speech, "client_options", lambda **_kw: {"transport": httpx.MockTransport(lambda _r: said["now"])})
    monkeypatch.setattr(tts, "TEMP_DIR", tmp_path / "clips")
    engine = tts.TTSEngine()
    for speak, name, row, refusal in (
            (engine._speak_elevenlabs, "ELEVENLABS_API_KEY", "voice.elevenlabs", {"detail": {"status": "invalid_api_key"}}),
            (engine._speak_fish, "FISH_AUDIO_API_KEY", "voice.fish-audio", {"message": "Invalid token", "status": 401}),
            (engine._speak_openai, "OPENAI_API_KEY", "model.openai-responses", {"error": {"code": "invalid_api_key"}})):
        monkeypatch.setenv(name, OLD)
        assert owner.state(row) == "set"
        said["now"] = httpx.Response(200, content=b"ID3" + bytes(64))
        assert await speak("hello", "")
        assert owner.state(row) == "working"
        said["now"] = httpx.Response(401, json=refusal)
        assert await speak("hello", "") is None
        assert owner.state(row) == "revoked"


async def test_a_refusal_about_a_plan_or_a_limit_is_not_a_revoked_key(owner, monkeypatch, tmp_path):
    """ElevenLabs answers 401 for an empty quota too; Brave answers 422 for a wrong key."""
    from agents.core.voice import openai_speech, tts

    monkeypatch.setenv("ELEVENLABS_API_KEY", OLD)
    monkeypatch.setattr(tts, "_cloud_voice_key", lambda _provider, name: OLD)
    said = {"now": httpx.Response(200, content=b"mp3")}
    monkeypatch.setattr(openai_speech, "client_options", lambda **_kw: {"transport": httpx.MockTransport(lambda _r: said["now"])})
    monkeypatch.setattr(tts, "TEMP_DIR", tmp_path / "clips")
    engine = tts.TTSEngine()
    for answer, expected in ((said["now"], "working"),
                             (httpx.Response(401, json={"detail": {"status": "quota_exceeded"}}), "working"),
                             (httpx.Response(401, json={"detail": {"status": "invalid_api_key"}}), "revoked")):
        said["now"] = answer
        await engine._speak_elevenlabs("hello", "elevenlabs")
        assert owner.state("voice.elevenlabs") == expected

    monkeypatch.setenv("BRAVE_SEARCH_API_KEY", OLD)
    client = _behind(monkeypatch, "websearch", lambda _r: httpx.Response(
        422, json={"error": {"code": "SUBSCRIPTION_TOKEN_INVALID"}}))
    await client.get("https://api.search.brave.com/res/v1/web/search", headers={"X-Subscription-Token": OLD})
    assert owner.state("search.brave-free") == "refused"


def test_the_checks_the_owner_starts_are_noted_too(owner, monkeypatch):
    """"Test" of a model provider reads its list, "Test" of a voice asks the provider doctor's question."""
    from agents.core.llm import provider_probe, provider_report

    provider_probe.reset()
    said = {"now": httpx.Response(200, json={"data": []})}
    real = httpx.AsyncClient
    monkeypatch.setattr("agents.core.llm.egress.httpx.AsyncClient", lambda **kw: real(
        **{**kw, "transport": httpx.MockTransport(lambda _r: said["now"])}))
    monkeypatch.setattr(provider_report, "_service_client", lambda: http_client.PluginHTTPClient(
        provider_report.CHECK_PLUGIN, resolver=lambda host, mode="public": (["93.184.216.34"], None),
        transport_factory=lambda _target: httpx.MockTransport(lambda _r: said["now"])))
    monkeypatch.setenv("DEEPSEEK_API_KEY", OLD)
    monkeypatch.setenv("ELEVENLABS_API_KEY", OLD)
    test = lambda row: owner.hub.client.post(f"/api/admin/integrations/{row}/test", json={}, headers=ADMIN)  # noqa: E731
    test("model.deepseek")
    test("voice.elevenlabs")
    rows = owner.page()
    assert rows["model.deepseek"]["state"] == rows["voice.elevenlabs"]["state"] == "working"
    said["now"] = httpx.Response(401, json={"detail": {"status": "invalid_api_key"}})
    provider_probe.reset()
    test("model.deepseek")
    test("voice.elevenlabs")
    rows = owner.page()
    assert rows["model.deepseek"]["state"] == rows["voice.elevenlabs"]["state"] == "revoked"


async def test_a_key_two_services_share_is_judged_for_each_of_them(owner, monkeypatch):
    from agents.core.llm.egress import llm_async_client

    monkeypatch.setenv("DASHSCOPE_API_KEY", OLD)
    said = {"alibaba": httpx.Response(200, json={}), "alibaba-cn": httpx.Response(401, json={})}
    for backend, answer in said.items():
        async with llm_async_client(backend, transport=httpx.MockTransport(lambda _r, a=answer: a)) as client:
            await client.post("https://dashscope.example/v1/chat/completions", json={},
                              headers={"Authorization": f"Bearer {OLD}"})
    rows = owner.page()
    assert (rows["model.alibaba"]["state"], rows["model.alibaba-cn"]["state"]) == ("working", "refused")


async def test_another_plugins_request_or_another_key_says_nothing_about_a_credential(owner, monkeypatch):
    monkeypatch.setenv("N8N_API_KEY", OLD)
    refuse = lambda _request: httpx.Response(401, json={})  # noqa: E731
    for plugin, address, value in (("webread", "https://elsewhere.example/", OLD), ("weather", "https://wttr.in/", OLD),
                                   ("n8n", "https://n8n.example/api/v1/workflows", "a-guests-own-key-0123")):
        from agents.core.plugin_gate import register_dynamic_domain

        register_dynamic_domain("n8n", "https://n8n.example")
        client = _behind(monkeypatch, plugin, refuse)
        await client.get(address, headers={"X-N8N-API-KEY": value})
    assert owner.state("plugin.n8n") == "set"


async def test_the_telegram_token_is_judged_by_the_channel_that_uses_it(owner, monkeypatch):
    from agents.core.channels import setup_check, transport
    from agents.core.channels.telegram import TelegramChannel

    token = "123456789:" + "A" * 35
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", token)
    said = [httpx.Response(200, json={"ok": True, "result": {"id": 1, "username": "b_bot"}}),
            httpx.Response(401, json={"ok": False, "description": "Unauthorized"})]
    monkeypatch.setattr(transport, "client_options", lambda *_a, **_k: {
        "transport": httpx.MockTransport(lambda _request: said[0])})
    channel = TelegramChannel(token=token, handler=None)
    for ask, expected in ((lambda: setup_check.check("telegram"), "working"), (channel._get_me, "revoked")):
        await ask()
        assert owner.state("channel.telegram") == expected
        said.pop(0)
    await channel.client.aclose()
    assert token not in "".join(owner.seen)


# ── sign-ins ─────────────────────────────────────────────────────────────────

async def test_a_sign_in_that_ran_out_is_expired_and_one_the_provider_ended_is_revoked(owner, monkeypatch, tmp_path):
    side = connect_fake_spotify(monkeypatch, tmp_path / "tokens")
    assert owner.state("account.spotify") == "missing"
    oauth.save_token("spotify", {"access_token": "at-0", "expires_in": 3600})
    row = owner.page()["account.spotify"]
    assert row["state"] == "set" and row["source"] == "the saved sign-in"
    stored = tmp_path / "tokens" / "spotify_token.json"
    data = json.loads(stored.read_text(encoding="utf-8"))
    stored.write_text(json.dumps({**data, "_saved_at": time.time() - 4000}), encoding="utf-8")
    assert owner.state("account.spotify") == "expired"
    rows, _text = owner.terminal()
    assert rows["account.spotify"]["state"] == "expired" and "sign" in rows["account.spotify"]["setup"].lower()

    oauth.save_token("spotify", {"access_token": "at-0", "refresh_token": "rt-gone", "expires_in": 3600})
    assert owner.state("account.spotify") == "set"
    side.renews.clear()
    assert await oauth.refresh_spotify_token() is None                              # invalid_grant
    row = owner.page()["account.spotify"]
    assert row["state"] == "revoked" and "connect" in row["next"].lower()
    assert owner.terminal()[0]["account.spotify"]["state"] == "revoked"
    assert owner.page()["app.spotify"]["state"] == "set"                            # the owner's app was not at fault
    assert not any(value in "".join(owner.seen) for value in ("at-0", "rt-gone", "the-app-key"))


def test_a_google_sign_in_without_the_calendar_box_is_missing_for_the_calendar_on_both(owner):
    oauth.save_token("google", {"access_token": "at-0", "refresh_token": "rt-0", "expires_in": 3600,
                                "scope": oauth.GOOGLE_SCOPES["gmail"]})
    rows, _text = owner.terminal(["--json"])
    everything = {row["id"]: row for row in json.loads(_text)["tools"]}
    for account, expected in (("account.gmail", "set"), ("account.google-calendar", "missing")):
        assert owner.state(account) == everything[account]["state"] == expected
    assert "account.google-calendar" not in rows and everything["account.google-calendar"]["setup"]


async def test_the_owners_app_is_refused_apart_from_the_sign_in(owner, monkeypatch, tmp_path):
    side = connect_fake_spotify(monkeypatch, tmp_path / "tokens")
    monkeypatch.setenv("SPOTIFY_CLIENT_SECRET", "the-app-key")
    monkeypatch.setenv("SPOTIFY_CLIENT_ID", "the-app-id")
    oauth.init_from_env()
    oauth.save_token("spotify", {"access_token": "at-0", "refresh_token": "rt-hud", "expires_in": 3600})
    await oauth.refresh_spotify_token()
    assert owner.state("app.spotify") == "working"
    side.down = httpx.Response(400, json={"error": "invalid_client"})
    await oauth.refresh_spotify_token()
    rows = owner.page()
    assert (rows["app.spotify"]["state"], rows["account.spotify"]["state"]) == ("revoked", "set")
    assert "SPOTIFY_CLIENT_ID" in rows["app.spotify"]["next"] and "SPOTIFY_CLIENT_SECRET" in rows["app.spotify"]["next"]


# ── where else it shows ──────────────────────────────────────────────────────

async def test_a_plugin_whose_key_was_revoked_is_not_called_live(owner, n8n, monkeypatch):
    from agents.core.plugin_gate import BUILTIN_PLUGINS
    from agents.core.routers import plugins as routes

    monkeypatch.setenv("N8N_API_KEY", OLD)
    n8n.good.add(OLD)
    plugin = N8NPlugin(n8n.address)
    orch = SimpleNamespace(plugins={"n8n": plugin}, plugin_manager=None, permission_gate=SimpleNamespace(
        plugins={"n8n": BUILTIN_PLUGINS["n8n"]}, least_privilege=False, grants=lambda _i: [], wildcard_restricted=lambda _i: False))
    monkeypatch.setattr(routes, "get_orch", lambda: orch)

    def shown():
        return owner.hub.client.get("/plugins", headers=ADMIN).json()["plugins"][0]["honesty"]

    await plugin.list_workflows()
    assert shown()["status"] == "live"
    n8n.good.clear()
    await plugin.list_workflows()
    verdict = shown()
    assert verdict["status"] == "needs_config" and "revoked" in verdict["reason"] and "N8N_API_KEY" in verdict["needs"][0]


def test_every_credential_names_who_sends_it_or_why_its_answers_are_not_read():
    """A new tool credential has to say whose requests carry it, or it would read "set" for ever."""
    from agents.core.llm.providers import list_profiles
    from agents.core.plugin_gate import BUILTIN_PLUGINS

    governed = tuple(f"{rail}_" for rail in ("writeback", "social", "call"))
    known = set(BUILTIN_PLUGINS) | {"skill-publish", "git-review"} | {profile.id for profile in list_profiles()} | set(credential_catalog.OWN_CLIENTS)
    for row in credential_catalog.tools():
        assert bool(row.sent_by) != bool(row.not_read), row.id
        assert not {who for who in row.sent_by if who not in known and not who.startswith(governed)}, row.id
        assert not (row.plugin and row.sent_by) or row.plugin in row.sent_by, row.id


def test_every_credential_a_governed_write_post_or_call_needs_is_declared():
    from agents.core import social, writeback, writeback_connectors
    from agents.core.autonomy import call_broker

    declared = {(who, name.removeprefix("secret:")) for row in credential_catalog.tools()
                for who in row.sent_by for name in row.names if name.startswith("secret:")}
    needed = {(f"writeback_{target}", name) for target, name in writeback._CREDENTIAL.items()}
    needed |= {(f"writeback_{target}", name) for target, _action in writeback_connectors.CATALOG
               for name in writeback_connectors.credential_names(target).values()}
    needed |= {(f"social_{platform}", name) for platform, name in social._CREDENTIAL.items()}
    needed |= {(f"call_{provider}", name) for provider, name in call_broker._CREDENTIAL.items()}
    assert not needed - declared


def test_what_a_plugin_needs_is_what_its_credentials_declare():
    from agents.core.plugins.honesty import _NEEDS

    for row in credential_catalog.tools():
        if row.plugin in _NEEDS and not row.unset and not row.sign_in and not row.id.startswith("app."):
            assert any(name in " ".join(_NEEDS[row.plugin]) for name in row.names), row.id
