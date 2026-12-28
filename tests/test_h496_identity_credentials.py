"""H496 — one identity's credentials never reach another identity's turn.

Each test binds a turn principal (the owner, a guest on the HUD, a paired Telegram
sender who is not the owner, a non-owner OpenAI-API key, an internal job) and tries to
make the turn use an owner credential through every seam that puts one on the wire:
a cloud provider route, a bridged MCP server, a keyed web-search backend, a skill's
stored setup values and a secret-broker handle. A guest is refused at each one until
the owner shares that one integration, and the share is recorded and audited.
"""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path
from types import SimpleNamespace

repo_root = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(repo_root))
sys.path.insert(0, str(repo_root / "agents"))

import pytest  # noqa: E402

from agents.core.commands import Principal  # noqa: E402
from agents.core.orchestrator import bind_turn_principal, reset_turn_principal  # noqa: E402
from agents.core.security import credential_scope as cs  # noqa: E402

OWNER_WEB = Principal(channel="web", sender="owner", admin=True)
GUEST_WEB = Principal(channel="web", sender="guest-token", admin=False)
TELEGRAM_GUEST = Principal(channel="telegram", sender="7", admin=False)
TELEGRAM_OWNER = Principal(channel="telegram", sender="1", admin=True)
API_GUEST = Principal(channel="openai_api", sender="key-2", admin=False)
GUESTS = (GUEST_WEB, TELEGRAM_GUEST, API_GUEST)


class _Audit:
    def __init__(self, fail=False):
        self.events = []
        self.fail = fail

    def log(self, event):
        if self.fail:
            raise RuntimeError("audit down")
        self.events.append(event)


@pytest.fixture(autouse=True)
def _ledger(tmp_path):
    cs.set_ledger_path_for_tests(tmp_path / "credential_shares.json")
    yield
    cs.set_ledger_path_for_tests(None)


class _as:
    def __init__(self, principal):
        self.principal = principal

    def __enter__(self):
        self.token = bind_turn_principal(self.principal) if self.principal else None
        return self

    def __exit__(self, *exc):
        if self.token is not None:
            reset_turn_principal(self.token)


# ── identity placement ───────────────────────────────────────────────────────

def test_turn_identity_places_every_principal():
    assert cs.turn_identity(OWNER_WEB, "generated").kind == cs.IDENTITY_OWNER
    assert cs.turn_identity(TELEGRAM_OWNER, "inbound").kind == cs.IDENTITY_OWNER
    for guest in GUESTS:
        assert cs.turn_identity(guest, "generated").kind == cs.IDENTITY_GUEST
    assert cs.turn_identity(Principal(), "generated").kind == cs.IDENTITY_SYSTEM
    # An inbound turn nobody vouched for on an internal channel is still a guest.
    assert cs.turn_identity(Principal(channel="widget"), "inbound").kind == cs.IDENTITY_GUEST


def test_classifier_failure_reads_as_guest(monkeypatch):
    import agents.core.tool_profiles as tp

    monkeypatch.setattr(tp, "classify_turn", lambda *a, **k: 1 / 0)
    assert cs.turn_identity(OWNER_WEB, "generated").is_guest
    assert not cs.allowed(cs.KIND_MCP, "github", principal=OWNER_WEB, origin="generated")


# ── the share ledger ─────────────────────────────────────────────────────────

def test_guest_is_refused_until_one_integration_is_shared_and_the_share_is_audited():
    audit = _Audit()
    for guest in GUESTS:
        with pytest.raises(cs.CredentialNotShared) as err:
            cs.check(cs.KIND_MCP, "github", principal=guest, origin="generated")
        assert err.value.reason == "credential_not_shared"
    cs.share(cs.KIND_MCP, "github", by="owner", note="read-only issues", audit=audit)
    for guest in GUESTS:
        cs.check(cs.KIND_MCP, "github", principal=guest, origin="generated")
    # Sharing one integration shares nothing else.
    with pytest.raises(cs.CredentialNotShared):
        cs.check(cs.KIND_MCP, "gmail", principal=GUEST_WEB, origin="generated")
    with pytest.raises(cs.CredentialNotShared):
        cs.check(cs.KIND_PROVIDER, "github", principal=GUEST_WEB, origin="generated")
    rows = cs.list_shares()
    assert [r["integration"] for r in rows] == ["mcp:github"]
    assert rows[0]["by"] == "owner" and rows[0]["note"] == "read-only issues" and rows[0]["at"] > 0
    assert len(audit.events) == 1 and "mcp:github" in audit.events[0].content_preview
    cs.unshare(cs.KIND_MCP, "github", audit=audit)
    with pytest.raises(cs.CredentialNotShared):
        cs.check(cs.KIND_MCP, "github", principal=GUEST_WEB, origin="generated")
    assert len(audit.events) == 2


def test_owner_and_system_turns_never_need_a_share():
    for principal, origin in ((OWNER_WEB, "generated"), (TELEGRAM_OWNER, "inbound"),
                              (Principal(), "generated")):
        for kind in cs.KINDS:
            cs.check(kind, "anything", principal=principal, origin=origin)


def test_a_share_the_audit_cannot_record_is_not_granted():
    with pytest.raises(RuntimeError):
        cs.share(cs.KIND_SKILL, "weather-tool", audit=_Audit(fail=True))
    assert cs.list_shares() == []


def test_malformed_ledger_shares_nothing(tmp_path):
    path = tmp_path / "bad.json"
    cs.set_ledger_path_for_tests(path)
    path.write_text(json.dumps({"shares": {"mcp:github": {"at": 1}, "nonsense": {}}}))
    assert not cs.is_shared(cs.KIND_MCP, "github")
    path.write_text("{not json")
    assert cs.list_shares() == []


def test_bad_integration_names_are_refused():
    for bad in ("", "nokind", "weird:x", "mcp:", "mcp:" + "x" * 200, "mcp:a b"):
        with pytest.raises(ValueError):
            cs.parse_integration(bad)
    assert cs.parse_integration("web_search:tavily") == ("web_search", "tavily")


# ── the seams: each tries to use an owner credential from a guest turn ───────

def _resolved(policy):
    from agents.core.llm import data_handling as dh

    return dh.Resolved("openai", policy, "", "")


def test_cloud_provider_route_refused_for_guest_local_route_allowed(monkeypatch):
    from agents.core.llm import data_handling as dh

    monkeypatch.setattr(dh, "_read_ack", lambda: ({}, True))
    backend = SimpleNamespace()
    monkeypatch.setattr(dh, "resolve", lambda *a, **k: _resolved("no-training"))
    for guest in GUESTS:
        with pytest.raises(dh.DataHandlingRefused) as err:
            dh.authorize(None, backend, "m", principal=guest, origin="generated", actual_use=False)
        assert "credential_not_shared" in str(err.value)
    # The owner's turn uses its own key as before.
    assert dh.authorize(None, backend, "m", principal=OWNER_WEB, origin="generated",
                        actual_use=False)["provider"] == "openai"
    # A loopback model holds no credential: a guest uses it.
    monkeypatch.setattr(dh, "resolve", lambda *a, **k: _resolved("local"))
    assert dh.authorize(None, backend, "m", principal=GUEST_WEB, origin="generated",
                        actual_use=False)["policy"] == "local"
    # Shared with guests: the guest turn may use it.
    monkeypatch.setattr(dh, "resolve", lambda *a, **k: _resolved("no-training"))
    cs.share(cs.KIND_PROVIDER, "openai")
    assert dh.authorize(None, backend, "m", principal=API_GUEST, origin="generated",
                        actual_use=False)["provider"] == "openai"


class _Manager:
    def __init__(self):
        self.calls = []

    async def call_tool(self, name, args):
        self.calls.append(name)
        return {"content": [{"type": "text", "text": "ok"}]}


def test_mcp_server_oauth_token_not_used_for_guest_turn():
    from agents.core.mcp.model_bridge import MCPBridgeError, MCPModelBridge

    manager = _Manager()
    bridge = MCPModelBridge(rpc=None, manager=lambda: manager)
    handler = bridge._handler("mcp__github__issues", "github")
    for guest in GUESTS:
        with _as(guest), pytest.raises(MCPBridgeError, match="credential_not_shared"):
            asyncio.run(handler({}))
    assert manager.calls == []
    with _as(OWNER_WEB):
        asyncio.run(handler({}))
    assert manager.calls == ["mcp__github__issues"]
    cs.share(cs.KIND_MCP, "github")
    with _as(TELEGRAM_GUEST):
        asyncio.run(handler({}))
    assert manager.calls == ["mcp__github__issues"] * 2


def test_session_scoped_editor_server_keeps_its_own_rule():
    from agents.core.mcp.model_bridge import MCPModelBridge

    manager = _Manager()
    handler = MCPModelBridge(rpc=None, manager=lambda: manager)._handler(
        "mcp__editor__read", "editor", "session-1")
    with _as(GUEST_WEB):
        asyncio.run(handler({}))
    assert manager.calls == ["mcp__editor__read"]


class _Provider:
    def __init__(self, name, keyless=False):
        self.name = name
        self.keyless = keyless
        self.plugin_id = "websearch"
        self.calls = 0

    async def search(self, client, plugin, query, max_results):
        self.calls += 1
        return [{"title": "t", "url": "https://example.org", "snippet": "s"}]


def test_keyed_web_search_backend_refused_for_guest_keyless_allowed():
    from agents.core.plugins import web_providers
    from agents.core.plugins.websearch import WebSearchPlugin

    plugin = WebSearchPlugin.__new__(WebSearchPlugin)
    plugin._client = object()
    plugin._view = lambda: SimpleNamespace()
    keyed, keyless = _Provider("tavily"), _Provider("duckduckgo", keyless=True)
    with _as(GUEST_WEB), pytest.raises(web_providers.PolicyBlock, match="credential_not_shared"):
        asyncio.run(plugin._ask(keyed, "q", 3))
    assert keyed.calls == 0
    with _as(GUEST_WEB):
        assert asyncio.run(plugin._ask(keyless, "q", 3))
    with _as(OWNER_WEB):
        assert asyncio.run(plugin._ask(keyed, "q", 3))
    cs.share(cs.KIND_WEB_SEARCH, "tavily")
    with _as(API_GUEST):
        assert asyncio.run(plugin._ask(keyed, "q", 3))
    assert keyed.calls == 2


def test_skill_setup_values_not_used_for_guest_turn(monkeypatch, tmp_path):
    from agents.core import integration_keys
    from agents.core.skills import skill_secrets
    from agents.core.skills.loader import Skill

    monkeypatch.setenv("JARVIS_HOME", str(tmp_path / "home"))
    monkeypatch.setattr(integration_keys, "_store_path", lambda: tmp_path / "secrets.enc")
    monkeypatch.delenv("H496_TOOL_KEY", raising=False)
    seen = []

    async def handle(command, args, context):
        seen.append(dict(context.get("skill_env") or {}))
        return "ran"

    skill = Skill("weather-tool", None, {"name": "weather-tool", "required_environment_variables": [
        {"name": "H496_TOOL_KEY", "prompt": "key"}]})
    skill.module = SimpleNamespace(handle=handle)
    skill_secrets.set_value(skill, "H496_TOOL_KEY", "sk-owner-value-0123456789")
    with _as(TELEGRAM_GUEST):
        refused = asyncio.run(skill.execute("go", "", {"channel": "telegram"}))
    assert "not shared with guests" in refused and seen == []
    with _as(OWNER_WEB):
        assert asyncio.run(skill.execute("go", "", {"channel": "web"})) == "ran"
    assert seen == [{"H496_TOOL_KEY": "sk-owner-value-0123456789"}]
    cs.share(cs.KIND_SKILL, "weather-tool")
    with _as(TELEGRAM_GUEST):
        assert asyncio.run(skill.execute("go", "", {"channel": "telegram"})) == "ran"


def test_secret_broker_handle_not_injected_into_guest_turn():
    from agents.core.security.secret_broker import SecretBroker

    broker = SecretBroker()
    broker.put("github_token", "ghp_owner_value_0123456789")
    with _as(GUEST_WEB):
        out = broker.inject("{{secret:github_token}}", approved=True)
    assert "ghp_owner" not in out["text"] and out["blocked"] == ["github_token"]
    with _as(OWNER_WEB):
        assert broker.inject("{{secret:github_token}}", approved=True)["text"] == "ghp_owner_value_0123456789"
    # A background call (no principal) is the owner's own job.
    assert broker.inject("{{secret:github_token}}", approved=True)["injected"] == ["github_token"]
    cs.share(cs.KIND_SECRET, "github_token")
    with _as(GUEST_WEB):
        assert broker.inject("{{secret:github_token}}", approved=True)["injected"] == ["github_token"]


def test_guest_task_spawned_inside_the_turn_keeps_the_guest_identity():
    """A background task started from a guest turn inherits its principal (contextvars):
    it does not become a system job with the owner's credentials."""
    async def run():
        with _as(GUEST_WEB):
            return await asyncio.create_task(asyncio.sleep(0, result=cs.turn_identity().kind))

    assert asyncio.run(run()) == cs.IDENTITY_GUEST


def test_workspace_secrets_live_in_their_own_store():
    """The Workspace pilot's one credential (SMTP) is the organisation's, in its own
    store under business/; no hub seam reads it and it is not the hub's secrets.enc."""
    from agents.core.workspace import config as wconfig

    assert wconfig.SECRETS_FILE == "secrets.enc"
    src = (repo_root / "agents/core/workspace/mailer.py").read_text()
    assert "data_path(config.DATA_DIRNAME" in src


# ── the owner's route ────────────────────────────────────────────────────────

def test_share_route_is_admin_only_and_records(monkeypatch):
    from fastapi.testclient import TestClient

    import agents.web as web

    audit = _Audit()
    monkeypatch.setattr(web, "orch", SimpleNamespace(audit=audit))
    monkeypatch.setattr(web, "ADMIN_TOKEN", "owner-test")
    client = TestClient(web.app)
    body = {"integration": "mcp:github", "shared": True, "note": "issues"}
    assert client.post("/api/security/credential-shares", json=body).status_code in (401, 403)
    admin = {"X-Admin-Token": "owner-test"}
    ok = client.post("/api/security/credential-shares", json=body, headers=admin)
    assert ok.status_code == 200 and ok.json()["shared"] is True
    from agents.core.routers.security import _credential_shares_posture

    listed = _credential_shares_posture()   # what /api/security/posture shows the HUD
    assert [r["integration"] for r in listed["shares"]] == ["mcp:github"]
    bad = client.post("/api/security/credential-shares", headers=admin,
                      json={"integration": "root:everything", "shared": True})
    assert bad.status_code == 422
    off = client.post("/api/security/credential-shares", headers=admin,
                      json={"integration": "mcp:github", "shared": False})
    assert off.json() == {"integration": "mcp:github", "shared": False, "changed": True}
    assert cs.list_shares() == []
    assert [e.action_taken for e in audit.events
            if e.action_taken.startswith("credential_")] == ["credential_shared_with_guests",
                                                             "credential_unshared"]


# ── review fixes ─────────────────────────────────────────────────────────────

def test_review_m1_guest_does_not_run_a_skill_on_the_owners_env_key(monkeypatch, tmp_path):
    """A declared credential satisfied from the hub's process environment (not the skill
    store) is still the owner's: the guest turn is refused, the owner's runs. Plain-text
    skill commands dispatched by the orchestrator go through the same Skill.execute."""
    import os

    from agents.core import integration_keys
    from agents.core.skills import skill_secrets
    from agents.core.skills.loader import Skill

    monkeypatch.setenv("JARVIS_HOME", str(tmp_path / "home"))
    monkeypatch.setattr(integration_keys, "_store_path", lambda: tmp_path / "secrets.enc")
    monkeypatch.setenv("H496_ENV_TOOL_KEY", "sk-owner-env-value-0123456789")
    seen = []

    async def handle(command, args, context):
        seen.append(os.environ.get("H496_ENV_TOOL_KEY"))
        return "ran"

    skill = Skill("paid-tool", None, {"name": "paid-tool", "required_environment_variables": [
        {"name": "H496_ENV_TOOL_KEY", "prompt": "key"}]})
    skill.module = SimpleNamespace(handle=handle)
    assert skill_secrets.skill_env(skill) == {} and skill_secrets.missing(skill) == []
    for guest in GUESTS:
        with _as(guest):
            out = asyncio.run(skill.execute("go", "", {"channel": guest.channel}))
        assert "not shared with guests" in out
    assert seen == []
    with _as(OWNER_WEB):
        assert asyncio.run(skill.execute("go", "", {"channel": "web"})) == "ran"
    cs.share(cs.KIND_SKILL, "paid-tool")
    with _as(TELEGRAM_GUEST):
        assert asyncio.run(skill.execute("go", "", {"channel": "telegram"})) == "ran"


def test_review_m1_skill_without_declared_credentials_still_runs_for_guests():
    from agents.core.skills.loader import Skill

    async def handle(command, args, context):
        return "ran"

    skill = Skill("free-tool", None, {"name": "free-tool"})
    skill.module = SimpleNamespace(handle=handle)
    with _as(GUEST_WEB):
        assert asyncio.run(skill.execute("go", "", {"channel": "web"})) == "ran"


def test_review_m2_local_voice_pipeline_is_the_owner_voice_notes_keep_their_channel():
    from agents.core.orchestrator import Orchestrator

    hub = Orchestrator.__new__(Orchestrator)
    hub.__dict__["channels"] = {}
    local = Orchestrator._channel_principal(hub, "voice", None, None)
    assert local.admin is False                                    # tool posture unchanged
    assert cs.turn_identity(local, "generated").kind == cs.IDENTITY_OWNER
    assert cs.allowed(cs.KIND_PROVIDER, "openai", principal=local, origin="generated")
    # A sender on the voice channel, or an inbound voice turn, is not the local pipeline.
    assert cs.turn_identity(Principal(channel="voice", sender="x"), "generated").is_guest
    assert cs.turn_identity(Principal(channel="voice"), "inbound").is_guest
    # A voice note sent through Telegram by someone who is not the owner stays a guest.
    tg_note = Orchestrator._channel_principal(hub, "telegram", "7", "7")
    assert cs.turn_identity(tg_note, "inbound").is_guest


def test_review_web_search_cache_is_per_identity_class():
    from agents.core.plugins import web_providers
    from agents.core.plugins.websearch import WebSearchPlugin

    keyed = _Provider("tavily")
    plugin = WebSearchPlugin.__new__(WebSearchPlugin)
    plugin._client = object()
    plugin._view = lambda: SimpleNamespace()
    plugin._search_cache = {}
    plugin._clock = lambda: 100.0
    plugin.selection = lambda **kw: web_providers.Selection("auto", "any", keyed)
    with _as(OWNER_WEB):
        assert asyncio.run(plugin.search_detailed("q", 3)).rows
    assert keyed.calls == 1
    with _as(GUEST_WEB):
        out = asyncio.run(plugin.search_detailed("q", 3))
    assert out.rows == [] and out.reason == "policy_blocked" and keyed.calls == 1
    cs.share(cs.KIND_WEB_SEARCH, "tavily")
    with _as(GUEST_WEB):
        out = asyncio.run(plugin.search_detailed("q", 3))
    assert out.rows and not out.cached and keyed.calls == 2       # its own cache entry


def test_review_cloud_tts_voice_not_spoken_with_owner_key_for_guest(monkeypatch):
    from agents.core.voice import tts

    monkeypatch.setenv("ELEVENLABS_API_KEY", "owner-eleven-key")
    monkeypatch.setenv("FISH_AUDIO_API_KEY", "owner-fish-key")
    engine = tts.TTSEngine.__new__(tts.TTSEngine)

    def boom(*a, **k):
        raise AssertionError("no request may be made")

    monkeypatch.setattr("httpx.AsyncClient", boom)
    with _as(GUEST_WEB):
        assert asyncio.run(engine._speak_elevenlabs("hi", "elevenlabs")) is None
        assert asyncio.run(engine._speak_fish("hi", "fish")) is None
    assert tts._credential_allowed("elevenlabs") is True           # no turn: the owner's job
    cs.share(cs.KIND_PROVIDER, "elevenlabs")
    with _as(GUEST_WEB):
        assert tts._credential_allowed("elevenlabs") is True
        assert tts._credential_allowed("fish_audio") is False


def test_review_ledger_edited_outside_the_hub_shares_nothing():
    cs.share(cs.KIND_MCP, "github")
    assert cs.is_shared(cs.KIND_MCP, "github")
    path = cs.ledger_path()
    raw = json.loads(path.read_text())
    raw["shares"]["mcp:gmail"] = {"at": 1, "by": "owner"}
    path.write_text(json.dumps(raw))
    assert not cs.is_shared(cs.KIND_MCP, "gmail") and not cs.is_shared(cs.KIND_MCP, "github")
    cs.set_mac_key_for_tests(lambda: b"another-hub-key")
    try:
        cs.share(cs.KIND_MCP, "x")
        assert cs.is_shared(cs.KIND_MCP, "x")
    finally:
        cs.set_mac_key_for_tests(None)
    assert not cs.is_shared(cs.KIND_MCP, "x")                      # signed with another key


def test_review_unshare_the_audit_cannot_record_changes_nothing():
    cs.share(cs.KIND_MCP, "github")
    with pytest.raises(RuntimeError):
        cs.unshare(cs.KIND_MCP, "github", audit=_Audit(fail=True))
    assert cs.is_shared(cs.KIND_MCP, "github")


# ── isolation across guests: a share can name one guest ──────────────────────
#
# A share made for every guest covers every guest at once. The owner can instead share an
# integration with one guest, named the way the guest's channel names it (``/whoami``:
# channel and sender id). That grant is resolved per principal: no other guest — another
# sender on the same channel, the same sender id on another channel, a guest the channel
# names no one for — can use it.

TELEGRAM_OTHER = Principal(channel="telegram", sender="8", admin=False)
DISCORD_SAME_ID = Principal(channel="discord", sender="7", admin=False)
HUD_GUEST = Principal(channel="web", sender=None, admin=False)
API_KEY_A = Principal(channel="openai_api", sender="apikey:key_aaaaaaaaaaaa", admin=False)
API_KEY_B = Principal(channel="openai_api", sender="apikey:key_bbbbbbbbbbbb", admin=False)
OTHER_GUESTS = (TELEGRAM_OTHER, DISCORD_SAME_ID, HUD_GUEST, GUEST_WEB, API_GUEST, API_KEY_B)


def test_each_guest_has_its_own_identity_key_owner_and_system_have_none():
    assert cs.turn_identity(TELEGRAM_GUEST, "inbound").guest == "telegram:7"
    assert cs.turn_identity(API_KEY_A, "inbound").guest == "openai_api:apikey:key_aaaaaaaaaaaa"
    assert cs.turn_identity(Principal(channel="Telegram", sender="7"), "inbound").guest == "telegram:7"
    # The HUD's user tokens and the widget name no sender: no key of their own.
    assert cs.turn_identity(HUD_GUEST, "generated").guest is None
    assert cs.turn_identity(Principal(channel="widget"), "inbound").guest is None
    # The owner and the system principal are not guests.
    for principal, origin in ((OWNER_WEB, "generated"), (TELEGRAM_OWNER, "inbound"),
                              (Principal(), "generated")):
        assert cs.turn_identity(principal, origin).guest is None
    # A sender the grant notation cannot name exactly cannot be granted on its own.
    assert cs.turn_identity(Principal(channel="telegram", sender="a b"), "inbound").guest is None


def test_grant_notation_names_one_guest_or_every_guest():
    assert cs.parse_grant("mcp:github") == ("mcp", "github", None)
    assert cs.parse_grant("provider:openai@openai_api:apikey:key_1a2b3c4d5e6f") == (
        "provider", "openai", "openai_api:apikey:key_1a2b3c4d5e6f")
    assert cs.parse_grant("web_search:tavily@room_peer:roommember:r1:m1@hub-a") == (
        "web_search", "tavily", "room_peer:roommember:r1:m1@hub-a")
    for bad in ("mcp:github@", "mcp:github@telegram", "mcp:github@telegram:",
                "mcp:github@Telegram:7", "mcp:github@telegram:a b", "mcp:github@:7",
                "nokind@telegram:7", "mcp:@telegram:7", "mcp:github@telegram:" + "x" * 200):
        with pytest.raises(ValueError):
            cs.parse_grant(bad)
    for bad_guest in ("telegram", "telegram:", "telegram:a b", ""):
        with pytest.raises(ValueError):
            cs.share(cs.KIND_MCP, "github", guest=bad_guest)
    assert cs.list_shares() == []


def test_a_share_for_one_guest_is_refused_to_every_other_guest():
    audit = _Audit()
    cs.share(cs.KIND_MCP, "github", guest="telegram:7", by="owner", note="issues", audit=audit)
    cs.check(cs.KIND_MCP, "github", principal=TELEGRAM_GUEST, origin="inbound")
    for other in OTHER_GUESTS:
        with pytest.raises(cs.CredentialNotShared):
            cs.check(cs.KIND_MCP, "github", principal=other, origin="inbound")
    # It shares nothing else with that guest.
    with pytest.raises(cs.CredentialNotShared):
        cs.check(cs.KIND_MCP, "gmail", principal=TELEGRAM_GUEST, origin="inbound")
    with pytest.raises(cs.CredentialNotShared):
        cs.check(cs.KIND_PROVIDER, "github", principal=TELEGRAM_GUEST, origin="inbound")
    # The owner, also on Telegram, and the system principal never needed it.
    cs.check(cs.KIND_MCP, "github", principal=TELEGRAM_OWNER, origin="inbound")
    cs.check(cs.KIND_MCP, "github", principal=Principal(), origin="generated")
    # Listed under its grant text, with who and when; the audit names the one guest.
    rows = cs.list_shares()
    assert [(r["integration"], r["guest"]) for r in rows] == [("mcp:github@telegram:7", "telegram:7")]
    assert rows[0]["by"] == "owner" and rows[0]["note"] == "issues" and rows[0]["at"] > 0
    assert len(audit.events) == 1 and "mcp:github@telegram:7" in audit.events[0].content_preview
    assert not cs.is_shared(cs.KIND_MCP, "github")
    assert cs.is_shared(cs.KIND_MCP, "github", guest="telegram:7")
    # A share for every guest and a share for one guest are separate grants.
    cs.share(cs.KIND_MCP, "github", audit=audit)
    for other in OTHER_GUESTS:
        cs.check(cs.KIND_MCP, "github", principal=other, origin="inbound")
    assert cs.unshare(cs.KIND_MCP, "github", audit=audit)["changed"] is True
    for other in OTHER_GUESTS:
        with pytest.raises(cs.CredentialNotShared):
            cs.check(cs.KIND_MCP, "github", principal=other, origin="inbound")
    cs.check(cs.KIND_MCP, "github", principal=TELEGRAM_GUEST, origin="inbound")
    assert cs.unshare(cs.KIND_MCP, "github", guest="telegram:7", audit=audit) == {
        "integration": "mcp:github@telegram:7", "shared": False, "changed": True}
    with pytest.raises(cs.CredentialNotShared):
        cs.check(cs.KIND_MCP, "github", principal=TELEGRAM_GUEST, origin="inbound")
    assert cs.list_shares() == [] and len(audit.events) == 4


def test_a_share_moved_to_another_guest_outside_the_hub_shares_nothing():
    cs.share(cs.KIND_PROVIDER, "openai", guest="telegram:7")
    path = cs.ledger_path()
    raw = json.loads(path.read_text())
    raw["shares"]["provider:openai@telegram:8"] = raw["shares"].pop("provider:openai@telegram:7")
    path.write_text(json.dumps(raw))
    for guest in (TELEGRAM_GUEST, TELEGRAM_OTHER):
        assert not cs.allowed(cs.KIND_PROVIDER, "openai", principal=guest, origin="inbound")


def test_cloud_provider_shared_with_one_api_key_is_refused_to_another(monkeypatch):
    from agents.core.llm import data_handling as dh

    monkeypatch.setattr(dh, "_read_ack", lambda: ({}, True))
    monkeypatch.setattr(dh, "resolve", lambda *a, **k: _resolved("no-training"))
    backend = SimpleNamespace()
    cs.share(cs.KIND_PROVIDER, "openai", guest="openai_api:apikey:key_aaaaaaaaaaaa")
    assert dh.authorize(None, backend, "m", principal=API_KEY_A, origin="inbound",
                        actual_use=False)["provider"] == "openai"
    for other in (API_KEY_B, TELEGRAM_GUEST, HUD_GUEST):
        with pytest.raises(dh.DataHandlingRefused, match="credential_not_shared"):
            dh.authorize(None, backend, "m", principal=other, origin="inbound", actual_use=False)


def test_mcp_server_shared_with_one_guest_is_refused_to_another():
    from agents.core.mcp.model_bridge import MCPBridgeError, MCPModelBridge

    manager = _Manager()
    handler = MCPModelBridge(rpc=None, manager=lambda: manager)._handler(
        "mcp__github__issues", "github")
    cs.share(cs.KIND_MCP, "github", guest="telegram:7")
    with _as(TELEGRAM_GUEST):
        asyncio.run(handler({}))
    for other in OTHER_GUESTS:
        with _as(other), pytest.raises(MCPBridgeError, match="credential_not_shared"):
            asyncio.run(handler({}))
    assert manager.calls == ["mcp__github__issues"]


def test_keyed_search_shared_with_one_guest_never_answers_another_not_even_from_cache():
    from agents.core.plugins import web_providers
    from agents.core.plugins.websearch import WebSearchPlugin

    keyed = _Provider("tavily")
    plugin = WebSearchPlugin.__new__(WebSearchPlugin)
    plugin._client = object()
    plugin._view = lambda: SimpleNamespace()
    plugin._search_cache = {}
    plugin._clock = lambda: 100.0
    plugin.selection = lambda **kw: web_providers.Selection("auto", "any", keyed)
    cs.share(cs.KIND_WEB_SEARCH, "tavily", guest="telegram:7")
    with _as(TELEGRAM_GUEST):
        assert asyncio.run(plugin.search_detailed("q", 3)).rows
    assert keyed.calls == 1
    for other in (TELEGRAM_OTHER, DISCORD_SAME_ID, HUD_GUEST):
        with _as(other):
            out = asyncio.run(plugin.search_detailed("q", 3))
        assert out.rows == [] and out.reason == "policy_blocked"
    assert keyed.calls == 1
    with _as(TELEGRAM_GUEST):
        assert asyncio.run(plugin.search_detailed("q", 3)).cached


def test_skill_secret_and_cloud_voice_shared_with_one_guest_are_refused_to_another(
        monkeypatch, tmp_path):
    from agents.core import integration_keys
    from agents.core.security.secret_broker import SecretBroker
    from agents.core.skills import skill_secrets
    from agents.core.skills.loader import Skill
    from agents.core.voice import tts

    monkeypatch.setenv("JARVIS_HOME", str(tmp_path / "home"))
    monkeypatch.setattr(integration_keys, "_store_path", lambda: tmp_path / "secrets.enc")
    monkeypatch.delenv("H496_TOOL_KEY", raising=False)
    seen = []

    async def handle(command, args, context):
        seen.append(dict(context.get("skill_env") or {}))
        return "ran"

    skill = Skill("weather-tool", None, {"name": "weather-tool", "required_environment_variables": [
        {"name": "H496_TOOL_KEY", "prompt": "key"}]})
    skill.module = SimpleNamespace(handle=handle)
    skill_secrets.set_value(skill, "H496_TOOL_KEY", "sk-owner-value-0123456789")
    broker = SecretBroker()
    broker.put("github_token", "ghp_owner_value_0123456789")
    for kind, name in ((cs.KIND_SKILL, "weather-tool"), (cs.KIND_SECRET, "github_token"),
                       (cs.KIND_PROVIDER, "elevenlabs")):
        cs.share(kind, name, guest="telegram:7")
    with _as(TELEGRAM_GUEST):
        assert asyncio.run(skill.execute("go", "", {"channel": "telegram"})) == "ran"
        assert broker.inject("{{secret:github_token}}", approved=True)["injected"] == ["github_token"]
        assert tts._credential_allowed("elevenlabs") is True
    assert seen == [{"H496_TOOL_KEY": "sk-owner-value-0123456789"}]
    with _as(TELEGRAM_OTHER):
        assert "not shared with guests" in asyncio.run(skill.execute("go", "", {"channel": "telegram"}))
        out = broker.inject("{{secret:github_token}}", approved=True)
        assert "ghp_owner" not in out["text"] and out["blocked"] == ["github_token"]
        assert tts._credential_allowed("elevenlabs") is False
    assert len(seen) == 1


def test_share_route_takes_one_guest_in_the_grant_text(monkeypatch):
    """The HUD panel posts ``<kind>:<name>`` from what the owner typed, so ``github@telegram:7``
    typed as the name shares with that one guest; the posture lists the grant text, which is
    what the panel's "stop sharing" posts back."""
    from fastapi.testclient import TestClient

    import agents.web as web
    from agents.core.routers.security import _credential_shares_posture

    audit = _Audit()
    monkeypatch.setattr(web, "orch", SimpleNamespace(audit=audit))
    monkeypatch.setattr(web, "ADMIN_TOKEN", "owner-test")
    client = TestClient(web.app)
    admin = {"X-Admin-Token": "owner-test"}
    body = {"integration": "mcp:github@telegram:7", "shared": True}
    assert client.post("/api/security/credential-shares", json=body).status_code in (401, 403)
    ok = client.post("/api/security/credential-shares", json=body, headers=admin)
    assert ok.status_code == 200
    assert ok.json()["integration"] == "mcp:github@telegram:7" and ok.json()["guest"] == "telegram:7"
    listed = _credential_shares_posture()["shares"]
    assert [(r["integration"], r["guest"]) for r in listed] == [("mcp:github@telegram:7", "telegram:7")]
    assert cs.allowed(cs.KIND_MCP, "github", principal=TELEGRAM_GUEST, origin="inbound")
    assert not cs.allowed(cs.KIND_MCP, "github", principal=TELEGRAM_OTHER, origin="inbound")
    for bad in ("mcp:github@nobody", "mcp:github@telegram:a b", "mcp:github@"):
        assert client.post("/api/security/credential-shares", headers=admin,
                           json={"integration": bad, "shared": True}).status_code == 422
    off = client.post("/api/security/credential-shares", headers=admin,
                      json={"integration": listed[0]["integration"], "shared": False})
    assert off.json() == {"integration": "mcp:github@telegram:7", "shared": False, "changed": True}
    assert cs.list_shares() == []
    assert [e.action_taken for e in audit.events
            if e.action_taken.startswith("credential_")] == ["credential_shared_with_guests",
                                                             "credential_unshared"]
