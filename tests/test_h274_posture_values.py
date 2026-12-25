"""H274 — the posture settings that are not on/off switches: lists, numbers and modes.

``boot_guards.POSTURE_VALUES`` lists every one, with what unset means, what is at stake and
what a value Nerva cannot read does. Each entry is tried here through the reader the product
uses, with values nobody could mean: it must stop the start, allow less, or keep the default,
exactly as the list and ``docs/FLAGS.md`` say.
"""

from __future__ import annotations

import importlib.util
import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

repo_root = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(repo_root))
sys.path.insert(0, str(repo_root / "agents"))

from agents.core import boot_guards, env_alias, env_config  # noqa: E402

VALUES = {entry.name: entry for entry in boot_guards.POSTURE_VALUES}

#: What each checked setting must refuse. A value is refused whole when one entry is unreadable:
#: the readable rest would run without the limit the owner believes is there.
UNREADABLE = {
    "JARVIS_WEB_BLOCKED_DOMAINS": ("???", "ok.example,qzx yv", "user@qzxyv.example", ",", "http://"),
    "JARVIS_SCANNER_EXTRA_PATTERNS": ("qzxyv", '["qzxyv"]', '{"qzxyv": "("}', '{"qzxyv": 7}', '{"": "a"}',
                                      '{"qzxyv": ""}', "{", "[" * 100_000),
    "JARVIS_LSP_DISABLED": ("pyrihgt", "gopls,qzxyv", "Pyright", ","),
    "JARVIS_CHANNEL_SEND_RATE": ("twenty", "20/min", "-5", "2.5"),
    "JARVIS_CHANNEL_SEND_RATES": ("telegram", "telegram:x", "telegram=20", "telegram:20,voice:-1", ":4", ","),
    "JARVIS_BUDGET_MAX_TOKENS": ("lots", "10k", "1e6", "-1"),
    "JARVIS_BUDGET_MAX_WALL_SECONDS": ("5min", "nan", "inf", "-2"),
    "JARVIS_BUDGET_MAX_DEPTH": ("deep", "1.5"),
    "JARVIS_CSP": ("???", "default_src 'self'", ";", "default-src 'self'; qzxyv-src x", "default-src \u00e9"),
    "JARVIS_FILE_WRITE_ROOTS": (",", " , ,", "qzxyv", "../qzxyv"),
    "JARVIS_TERMINAL_LOCAL_ROOTS": (".", "qzxyv", ",", "~qzxyv-nobody/x"),
    "TELEGRAM_ALLOWED_CHAT_IDS": (",", " , "),
    "TELEGRAM_GROUP_ALLOWED_USER_IDS": (",",),
}

#: Values that are fine and must keep starting, blank (a template line) included.
READABLE = {
    "JARVIS_WEB_BLOCKED_DOMAINS": ("a.com,b.org", "*.a.com, .b.org", "http://a.com:80/x", "::1", "167838211",
                                   "m\u00fcnchen.de", "ads*.example.com"),
    "JARVIS_SCANNER_EXTRA_PATTERNS": ('{"ticket": "ACME-[0-9]{6}"}', "{}"),
    "JARVIS_LSP_DISABLED": ("gopls,clangd", "pyright"),
    "JARVIS_CHANNEL_SEND_RATE": ("0", " 20 "),
    "JARVIS_CHANNEL_SEND_RATES": ("telegram:20, voice:0",),
    "JARVIS_BUDGET_MAX_TOKENS": ("0", "100000"),
    "JARVIS_BUDGET_MAX_WALL_SECONDS": ("900", "1.5"),
    "JARVIS_BUDGET_MAX_DEPTH": ("3",),
    "JARVIS_CSP": ("default-src 'self'; frame-ancestors 'none'", "default-src 'self';",
                   "default-src 'self'; webrtc 'block'", "default-src 'self'; plugin-types application/pdf"),
    "JARVIS_FILE_WRITE_ROOTS": (str(repo_root), "~/x"),
    "JARVIS_TERMINAL_LOCAL_ROOTS": (str(repo_root),),
    "TELEGRAM_ALLOWED_CHAT_IDS": ("-100123", "-100123:7,5"),
    "TELEGRAM_GROUP_ALLOWED_USER_IDS": ("42",),
}

#: Variables whose name reads like a limit or a permission and that are neither. A new
#: variable with such a name fails ``test_no_limit_or_allowlist_is_left_out``
#: until it is in ``POSTURE_FLAGS``, in ``POSTURE_VALUES`` or here, with the reason.
NOT_POSTURE = {
    "JARVIS_ANALYTICS_MAX_EVENTS": "how much local telemetry is kept",
    "JARVIS_BACKUP_MAX_BYTES": "a safety stop while unpacking; junk keeps the default",
    "JARVIS_BACKUP_MAX_MEMBERS": "a safety stop while unpacking; junk keeps the default",
    "JARVIS_CHANNEL_BACKFILL_MAX": "how many missed messages are replayed",
    "JARVIS_FILE_BROWSER_MAX_BYTES": "a size the reader clamps",
    "JARVIS_FILE_MAX_BYTES": "a size; junk keeps the default",
    "JARVIS_HOOKS_MAX_TIMEOUT_S": "a time the reader clamps",
    "JARVIS_HOST_ID": "names the machine in records",
    "JARVIS_INBOUND_BATCH_MAX_MS": "how long a burst of messages is gathered",
    "JARVIS_LOG_MAX_MB": "log rotation",
    "JARVIS_LSP_IDLE_SECONDS": "when an idle language server stops",
    "JARVIS_MANAGED_DIR": "a location; an unusable one is reported and the default is used (G1)",
    "JARVIS_MEDIA_DELIVERY_MAX_BYTES": "a size the reader clamps",
    "JARVIS_RESTART_PREDECESSOR_WAIT_SECONDS": "a wait during a restart",
    "JARVIS_SOUL_MAX_CHARS": "how much of a persona file is read",
    "JARVIS_TASK_MAX_SECONDS": "junk falls back to autonomy.task_max_seconds, which is always finite",
    "JARVIS_UPDATE_MAX_BOOTS": "when an update is rolled back",
    "JARVIS_VRAM_RESERVE_MB": "model fit planning",
    "CURL_CA_BUNDLE": "another program's own setting; the hub refuses to start on an unreadable file",
    "REQUESTS_CA_BUNDLE": "another program's own setting; the hub refuses to start on an unreadable file",
    "FORWARDED_ALLOW_IPS": "uvicorn's own list for a hub started without serve.py, which switches that layer off",
    "PYTHON_DOTENV_DISABLED": "whether .env files are read at all; every protection keeps its own default",
    "NERVA_DESKTOP_BACKGROUND_THROTTLING": "how much power the desktop window uses in the background",
    "JARVIS_RESTORE_STAGE_TTL_HOURS": "when a staged restore expires",
    "JARVIS_VAULT_BUILD_SOURCE_DIRS": "which folders a local index build watches",
    "NERVA_VAULT_BUILD_SOURCE_DIRS": "which folders a local index build watches",
    "NERVA_WORKSPACE_MAX_CONCURRENT_LLM": "how many model calls run at once; junk keeps the default",
    "NERVA_WORKSPACE_MAX_UPLOAD_MB": "a size; junk keeps the default",
    "TELEGRAM_PROXY": "the way to Telegram only, inside an encrypted tunnel; an unusable one stops the bot (H101)",
}
_LIMIT_NAME = re.compile(
    r"ALLOW|BLOCK|DENY|DENIAL|ROOTS|DIRS\b|DOMAIN|HOSTS?\b|HOST_ID|ORIGIN|TRUST|INSECURE|LIMIT|_RATES?\b|BUDGET|GRANT"
    r"|POLICY|TARGETS|PROX|CA_BUNDLE|CSP|MEDIATION|MANAGED|REQUIRE|DISABLED|PATTERNS|EXCLUDE|INCLUDE"
    r"|OBSERVE|TIER|RESCUE|DAILY|RESERVE|TTL|IDLE|MAX_|OWNER|COOKIE|SSO_HEADER")
#: A hub variable named in the source: the generated list holds only the aliased ones and those
#: ``.env.example`` tells the owner to set.
_NAMED = re.compile(r"""["']((?:JARVIS|NERVA|TELEGRAM|AUTONOMY)_[A-Z0-9_]*[A-Z0-9])["']""")


@pytest.fixture
def clean(monkeypatch):
    for name in [*VALUES, *(flag.name for flag in boot_guards.POSTURE_FLAGS), "TELEGRAM_BOT_TOKEN",
                 "JARVIS_USER_TOKEN", "JARVIS_ADMIN_TOKEN"]:
        monkeypatch.delenv(name, raising=False)
        if env_config.other_spelling(name):
            monkeypatch.delenv(env_config.other_spelling(name), raising=False)
    monkeypatch.delenv(env_alias.MARKER, raising=False)
    monkeypatch.setattr(env_config, "_PINNED", {})
    return monkeypatch


# ── the list itself ──────────────────────────────────────────────────────────

def test_the_list_is_well_formed():
    assert len(VALUES) == len(boot_guards.POSTURE_VALUES)
    flags = {flag.name for flag in boot_guards.POSTURE_FLAGS}
    for entry in boot_guards.POSTURE_VALUES:
        assert entry.malformed in {boot_guards.REFUSES, boot_guards.NARROWS, boot_guards.KEEPS_DEFAULT}
        assert entry.default.strip(), entry.name
        assert 0 < len(entry.risk) <= 170, entry.name
        assert entry.name not in flags and entry.name not in NOT_POSTURE, entry.name
        assert not (entry.name.startswith("NERVA_") and env_config.other_spelling(entry.name)), entry.name
    assert set(boot_guards._VALUE_CHECKS) == set(UNREADABLE) == set(READABLE)
    for name in boot_guards._VALUE_CHECKS:
        assert VALUES[name].malformed == boot_guards.REFUSES, name


def test_no_limit_or_allowlist_is_left_out():
    """Measured over the generated list of variables and over the names in the source."""
    registry = json.loads((repo_root / "agents" / "core" / "env_registry.json").read_text(encoding="utf-8"))
    named = set(registry["entries"])
    for path in [repo_root / "serve.py", *(repo_root / "agents").rglob("*.py")]:
        if "vendor" not in path.relative_to(repo_root).parts:
            named.update(_NAMED.findall(path.read_text(encoding="utf-8")))
    names = {env_config.other_spelling(name) or name if name.startswith("NERVA_") else name
             for name in named} | {"JARVIS_" + suffix for suffix in env_config.HUB_ENV_SUFFIXES}
    assert len(names) > 250
    flags = {flag.name for flag in boot_guards.POSTURE_FLAGS}
    from tests.test_h274_posture_flags import NOT_POSTURE as PLAIN_SWITCHES

    suspects = {name for name in names if _LIMIT_NAME.search(name)}
    left_out = sorted(suspects - flags - set(VALUES) - set(NOT_POSTURE) - set(PLAIN_SWITCHES))
    assert not left_out, (
        f"{left_out}: a variable that limits, allows or trusts something is enumerated in "
        "boot_guards.POSTURE_VALUES (with its row in docs/FLAGS.md) or listed here with a reason")


def test_every_setting_has_its_row_in_the_guide():
    text = (repo_root / "docs" / "FLAGS.md").read_text(encoding="utf-8")
    section = text.split("\n### Lists, numbers and modes\n", 1)[1].split("\n### ", 1)[0]
    rows = {}
    for line in section.splitlines():
        # bold, so scripts/gen_env_registry.py does not take the risk as what the variable is for
        if line.startswith("| **`"):
            cells = [cell.strip() for cell in line.strip().strip("|").split("|")]
            rows[cells[0].strip("*`")] = cells[1:]
    assert set(rows) == set(VALUES)
    for name, entry in VALUES.items():
        risk, default, malformed = rows[name]
        assert (risk.lower(), default.lower(), malformed) == (
            entry.risk.lower(), entry.default.lower(), entry.malformed), name


# ── a value that cannot be read stops the start ──────────────────────────────

@pytest.mark.parametrize("name", sorted(UNREADABLE))
def test_an_unreadable_limit_stops_the_start(clean, name):
    for raw in UNREADABLE[name]:
        clean.setenv(name, raw)
        with pytest.raises(SystemExit) as refused:
            boot_guards.enforce_boot_posture()          # what the web app and serve.py run
        message = str(refused.value)
        assert name in message and VALUES[name].risk in message, (name, raw)
        assert "qzx" not in message, (name, raw)        # the value is never repeated
        # the owner's own spelling is the line to correct
        other = env_config.other_spelling(name)
        if other:
            with pytest.raises(SystemExit, match=other):
                boot_guards.assert_parseable_posture_flags({other: raw})


@pytest.mark.parametrize("name", sorted(READABLE))
def test_a_readable_or_blank_limit_starts(clean, name):
    for raw in ("", "  ", *READABLE[name]):
        boot_guards.assert_parseable_posture_flags({name: raw})


def test_every_unreadable_limit_is_named_at_once(clean):
    with pytest.raises(SystemExit) as refused:
        boot_guards.assert_parseable_posture_flags({"JARVIS_CSP": "???", "JARVIS_BUDGET_MAX_TOKENS": "lots"})
    assert "JARVIS_CSP" in str(refused.value) and "JARVIS_BUDGET_MAX_TOKENS" in str(refused.value)
    assert refused.value is boot_guards.last_refusal()  # serve.py ends with the permanent status


def test_the_command_people_run_does_not_start(tmp_path):
    env = {key: value for key, value in os.environ.items() if not key.startswith(("JARVIS_", "NERVA_"))}
    env.update(NERVA_HOME=str(tmp_path / "home"), NERVA_WEB_BLOCKED_DOMAINS="ok.example,qzx yv",
               PYTHON_DOTENV_DISABLED="1", PYTHONIOENCODING="utf-8")
    done = subprocess.run([sys.executable, str(repo_root / "serve.py")], cwd=tmp_path, env=env,
                          capture_output=True, text=True, encoding="utf-8", timeout=60)
    said = done.stdout + done.stderr
    assert done.returncode == 78, said
    assert "NERVA_WEB_BLOCKED_DOMAINS: entry 2 cannot be read" in said and "qzx" not in said


def test_the_two_blocklist_readers_agree_on_what_starts(clean):
    """What the boot accepts, the policy blocks: no accepted entry is skipped at use."""
    from agents.core.security import website_policy

    for raw, blocked in (("*.a.com", "https://a.com/"), (".b.org", "https://x.b.org/"),
                         ("ads*.example.com", "https://ads7.example.com/"), ("http://c.com:80/x", "https://c.com/")):
        clean.setenv("JARVIS_WEB_BLOCKED_DOMAINS", raw)
        assert len(website_policy._env_rules()) == 1, raw
        assert website_policy.website_refusal(blocked) == "website_blocked", raw


def test_the_settings_with_guards_of_their_own_stop_the_start_too(clean, tmp_path):
    from agents.core.tls_trust import enforce_ca_environment

    probes = {
        "JARVIS_TASK_MEDIATION": lambda: (clean.setenv("JARVIS_TASK_MEDIATION", "enfroce"),
                                          boot_guards.enforce_boot_posture()),
        "JARVIS_TRUSTED_PROXIES": lambda: boot_guards.assert_front_door({"JARVIS_TRUSTED_PROXIES": "qzxyv"}),
        "JARVIS_ALLOWED_HOSTS": lambda: boot_guards.assert_front_door({"JARVIS_ALLOWED_HOSTS": "*"}),
        "JARVIS_CA_BUNDLE": lambda: enforce_ca_environment({"JARVIS_CA_BUNDLE": str(tmp_path / "none.pem")}),
        "JARVIS_HOST": lambda: boot_guards.assert_safe_bind("qzxyv"),
    }
    expected = {name for name, entry in VALUES.items() if entry.malformed == boot_guards.REFUSES}
    assert set(probes) | set(UNREADABLE) == expected, "a refusing setting has no proof here"
    for name, probe in probes.items():
        with pytest.raises(SystemExit) as refused:
            probe()
        assert name.removeprefix("JARVIS_") in str(refused.value) or name == "JARVIS_HOST", name
        clean.delenv(name, raising=False)


# ── a value that cannot be read allows less, or keeps the default ─────────────

def _raises(call, *kinds) -> bool:
    try:
        call()
    except kinds:
        return True
    return False


def _narrow_probes(tmp_path, folder_policy):
    """name -> (garbage, what must be true with it set)."""
    import httpx

    from agents.core import (
        a2a_listener,
        browser_runtime,
        file_browser,
        managed_scope,
        plugin_gate,
        proxy_trust,
        tls_trust,
    )
    from agents.core import outbound as way_out
    from agents.core.autonomy.smart_approvals import smart_policy
    from agents.core.channels import media_delivery, outbound, pairing
    from agents.core.cors_policy import normalize_cors_origins
    from agents.core.environments import ssh_transport, targets
    from agents.core.file_tools import FileScope
    from agents.core.llm import model_roles, vlm
    from agents.core.llm.providers import get_profile
    from agents.core.mcp.client import stdio_env_baseline
    from agents.core.plugins import web_providers
    from agents.core.routers import media_director
    from agents.core.telegram_owner import is_telegram_owner_sender

    def elsewhere(provider):               # not taken for this computer, so nothing private goes there
        return lambda: model_roles.public_local_origin(get_profile(provider).resolve_base_url(os.environ)) == ""

    return {
        "AUTONOMY_OWNER_CHAT_ID": ("qzxyv", lambda: not is_telegram_owner_sender(
            42, chat_id=42, owner_chat_id=outbound._owner_chat_id(None, configured_owner="42"), allowed_user_ids=None)),
        "NERVA_WORKSPACE_SSO_HEADER": ("???", _sso_names_nobody),
        "JARVIS_OLLAMA_URL": ("qzxyv", elsewhere("ollama")),
        "JARVIS_LM_STUDIO_URL": ("qzxyv", elsewhere("lm-studio")),
        "EMBED_BASE_URL": ("qzxyv", lambda: _raises(
            lambda: _embedding_target(tmp_path), httpx.UnsupportedProtocol)),
        "OLLAMA_HOST": ("http://[qzxyv", lambda: _embeds_on_this_machine(tmp_path)),
        "JARVIS_ROLE_VISION_PROVIDER": ("openruoter", lambda: _raises(vlm.resolve_vlm_config, vlm.VLMNotConfigured)),
        "JARVIS_A2A_HOST": ("0.0.0.0/0", lambda: a2a_listener.resolve_a2a_bind(
            env_config.env_str("JARVIS_A2A_HOST"), usable_peer=True)[:2] == ("127.0.0.1", False)),
        "JARVIS_A2A_PORT": ("80800", lambda: a2a_listener.own_port() == 0),      # closed, not the hub's port
        "JARVIS_TRUSTED_PROXY": ("ture", lambda: proxy_trust.resolve_trusted_proxies() == ()),
        "JARVIS_CORS_ORIGINS": ("qzxyv,*", lambda: normalize_cors_origins(
            env_config.env_list("JARVIS_CORS_ORIGINS"), allow_credentials=True)[0] == []),
        "JARVIS_TLS_INSECURE_TARGETS": ("*", lambda: tls_trust.verify_for(
            "lmstudio", "https://192.0.2.7:1234/v1") is not False),
        "JARVIS_PROXY": ("qzxyv", lambda: _raises(
            lambda: way_out.policy().way("api.example.com", look_up=False), way_out.InvalidProxy)),     # nothing goes out
        "JARVIS_NO_PROXY": ("ht!p://qzxyv", lambda: way_out.policy(
            {**os.environ, "JARVIS_PROXY": "http://p.example:3128"}).way("api.example.com", look_up=False) != ""),
        "JARVIS_FILE_ROOTS": ("qzxyv", lambda: _raises(FileScope.from_env, ValueError)),
        "JARVIS_FILE_BROWSER_DIRS": ("qzxyv", lambda: file_browser.roots() == []),
        "JARVIS_TERMINAL_SSH_HOSTS": ('{"box": "qzxyv"}', lambda: targets.operator_ssh_targets() == ()),
        "JARVIS_TERMINAL_SSH_KNOWN_HOSTS": ("qzxyv", lambda: _raises(
            lambda: ssh_transport.SshTransport.from_env(), ValueError)),
        "JARVIS_BROWSER_ALLOWED_DOMAINS": ("ok.example,???", lambda: _raises(
            browser_runtime._server_domains, browser_runtime.BrowserPlanRefused)),
        "JARVIS_MEDIA_ROOTS": (f"{tmp_path}{os.pathsep}qzxyv", lambda: media_director._configured_media_roots() == ()),
        "JARVIS_MEDIA_URL_ALLOWLIST": ("ok.example,???", lambda: media_director._configured_url_allowlist() == []),
        "JARVIS_MEDIA_DELIVERY_DIRS": ("qzxyv", lambda: not [
            root for root in media_delivery.allowed_roots() if "qzxyv" in str(root)]),
        "JARVIS_OS_VAULT_INCLUDE": ("../qzxyv", lambda: _raises(folder_policy, ValueError)),
        "JARVIS_OS_VAULT_EXCLUDE": ("Private;;x", lambda: _raises(folder_policy, ValueError)),
        "JARVIS_OIDC_OWNER": (" , ,", lambda: _no_account_is_the_owner()),
        "TELEGRAM_ALLOWED_USER_IDS": ("qzxyv", lambda: not pairing.allowlisted_sender_ids("telegram")),
        "JARVIS_PLUGIN_GRANTS": ("social_x,:veronica", lambda: plugin_gate.grants_from_env() == {}),
        "JARVIS_MCP_STDIO_ALLOWED_ENV": ("*", lambda: "H274_CANARY" not in stdio_env_baseline(
            {**os.environ, "H274_CANARY": "x"})),
        "JARVIS_SMART_APPROVAL_DENY": ("rm *", lambda: smart_policy(
            {**os.environ, "JARVIS_SMART_APPROVALS": "1"}).enabled is False),
        "JARVIS_SMART_APPROVAL_POLICY": ("x" * 5000, lambda: smart_policy(
            {**os.environ, "JARVIS_SMART_APPROVALS": "1"}).enabled is False),
        "JARVIS_SMART_APPROVAL_TOOLS": ("terminal_run,file_wrote", lambda: smart_policy(
            {**os.environ, "JARVIS_SMART_APPROVALS": "1"}).enabled is False),
        "JARVIS_WEB_PROVIDER_TIER": ("fre", lambda: web_providers.resolve(None).primary is None),
        "JARVIS_WEB_RESCUE": ("ture", lambda: web_providers.rescue_setting() is False),
        "JARVIS_MANAGED": ("ture", lambda: managed_scope._env_lock(os.environ)[0] is not None),
    }


def _sso_names_nobody() -> bool:
    """A request that carries an identity under the usual header: the garbage name finds none."""
    from starlette.requests import Request

    from agents.core.workspace import config

    request = Request({"type": "http", "headers": [(b"x-forwarded-email", b"a@example.test")]})
    return config.sso_header() == "???" and request.headers.getlist(config.sso_header()) == []


def _embeds_on_this_machine(tmp_path) -> bool:
    """An Ollama address nobody can read: the text is hashed here and sent nowhere."""
    from agents.core.ingestion.embedder import Embedder

    return Embedder(backend="ollama", model="any", cache_dir=str(tmp_path)).backend == "hash"


def _embedding_target(tmp_path):
    from agents.core.ingestion.embedder import Embedder

    return Embedder.from_env(cache_dir=str(tmp_path))._embed_primary("x")


def _no_account_is_the_owner() -> bool:
    from agents.core.security import oidc_sign_in

    with pytest.MonkeyPatch.context() as on:
        on.setenv("JARVIS_OIDC_ISSUER", "https://id.example.test")
        on.setenv("JARVIS_OIDC_CLIENT_ID", "nerva")
        nobody = oidc_sign_in.provider()
        on.setenv("JARVIS_OIDC_OWNER", "boss@example.test")
        return nobody is None and oidc_sign_in.provider().owners == ("boss@example.test",)


def test_garbage_in_an_allowlist_allows_less(clean, tmp_path):
    app = repo_root / "apps" / "jarvis-os"
    clean.syspath_prepend(str(app))
    spec = importlib.util.spec_from_file_location("h274_jarvis_os_server", app / "server.py")
    server = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(server)
    clean.setenv("JARVIS_TERMINAL_SSH_HOST", "1")
    probes = _narrow_probes(tmp_path, server._folder_policy)
    assert set(probes) == {name for name, entry in VALUES.items() if entry.malformed == boot_guards.NARROWS}
    wrong = []
    for name, (raw, narrow) in probes.items():
        clean.setenv(name, raw)
        try:
            if not narrow():
                wrong.append(name)
        finally:
            clean.delenv(name)
    assert not wrong, f"an unreadable value did not end in the narrower position: {wrong}"


def test_garbage_in_a_number_or_a_tier_keeps_the_default(clean):
    from agents.core.autonomy import queue
    from agents.core.mcp import host_requests
    from agents.core.mcp.client import TRUST_READ_ONLY, normalize_trust
    from agents.core.workspace import config as workspace

    probes = {
        "NERVA_WORKSPACE_COOKIE_SECURE": (("ture", "never"), lambda: workspace.cookie_secure_mode() == "auto"),
        "NERVA_WORKSPACE_SESSION_IDLE_HOURS": (("qzxyv", "-1", "0", "1.5"),
                                               lambda: workspace.session_idle_seconds() == 12 * 3600),
        "NERVA_WORKSPACE_SESSION_MAX_DAYS": (("qzxyv", "-1", "0"),
                                             lambda: workspace.session_max_seconds() == 7 * 86400),
        "JARVIS_RATE_LIMIT": (("qzxyv", "-5", "1.5"),
                              lambda: env_config.env_int("JARVIS_RATE_LIMIT", 120, minimum=0) == 120),
        "JARVIS_ACP_MCP_TRUST": (("ful", "yes"), lambda: (normalize_trust(
            env_config.env_str("JARVIS_ACP_MCP_TRUST")) or TRUST_READ_ONLY) == TRUST_READ_ONLY),
        "JARVIS_SMART_DENIAL_BREAKER_THRESHOLD": (("qzxyv", "3.5"),
                                                  lambda: queue._guardian_denial_threshold() == 3),
        "JARVIS_MCP_SAMPLING_DAILY_TOKENS": (("qzxyv", "1e9"), lambda: _sampling_limit(host_requests) == 20_000),
    }
    assert set(probes) == {name for name, e in VALUES.items() if e.malformed == boot_guards.KEEPS_DEFAULT}
    for name, (raws, held) in probes.items():
        for raw in raws:
            clean.setenv(name, raw)
            assert held(), (name, raw)
        clean.delenv(name)


def _sampling_limit(host_requests) -> int:
    budget = next(cls for cls in vars(host_requests).values()
                  if isinstance(cls, type) and cls.__module__ == host_requests.__name__ and "limit" in vars(cls))
    return budget().limit()


def test_the_running_app_reads_the_two_values_the_probe_copies():
    """The rate limit and the policy header are read once, when the web app loads."""
    source = (repo_root / "agents" / "web.py").read_text(encoding="utf-8")
    assert 'RATE_LIMIT_PER_MIN = env_int("JARVIS_RATE_LIMIT", 120, minimum=0)' in source
    assert '_CSP_POLICY = (os.environ.get("JARVIS_CSP") or "").strip() or _DEFAULT_CSP' in source
    acp = (repo_root / "agents" / "core" / "routers" / "acp.py").read_text(encoding="utf-8")
    assert "trust = trust or TRUST_READ_ONLY" in acp


def test_a_write_to_a_runtime_policy_setting_is_checked():
    """`security.*` and `llm.*` are settings, not variables: the store refuses a value it cannot
    use, so none can lie there waiting to be read as something else."""
    from agents.core import settings_db

    for category, key, bad in (("security", "website_blocklist", {"enabled": "ture"}),
                               ("llm", "execute_code_mode", "projcet"),
                               ("llm", "project_context_files", "ture")):
        assert settings_db.validate_category(category, {key: bad}), (category, key)
