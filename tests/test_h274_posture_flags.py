"""H274 — safety-posture flags: one parser, declared defaults, refusal on garbage.

Acceptance: enumerate the posture-changing flags, document their risk, and test that a
malformed value ends in safe behaviour.

``boot_guards.POSTURE_FLAGS`` is the enumeration: every boolean environment switch that
changes what Nerva may do without asking, who can reach it, what leaves the machine, or
which protection applies — each with its declared default and its *safe* position (the one
that keeps the narrower posture). These tests hold it to the code and to the docs:

1. A malformed value ends safe. ``env_config`` sends an unreadable value to the flag's
   declared default (the AUD-14 rule, unchanged). Where that default *is* the safe position,
   that is enough, and every read site is checked to pass that default. Where it is *not* —
   a protection you switch on (``JARVIS_HARDENED``, ``JARVIS_STRICT_LOCAL``, …) or a kill
   switch that ships on (``JARVIS_HOOKS``, ``JARVIS_LSP``, …) — an unreadable value would
   silently leave the wider posture, so the boot refuses instead, naming the variable and
   never the value.
2. Declared defaults are the code's defaults: every ``env_flag`` / ``truthy`` read of an
   enumerated flag in ``agents/`` and ``serve.py`` passes the declared default.
3. The enumeration is complete: every boolean environment flag the runtime reads is either
   enumerated or listed in ``NOT_POSTURE`` below, with the reason it is not.
4. It is documented: every enumerated flag has a row in ``docs/FLAGS.md``'s posture table
   with its default, its safe position and what an unreadable value does.
"""

from __future__ import annotations

import ast
import sys
from functools import cache
from pathlib import Path

import pytest

repo_root = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(repo_root))
sys.path.insert(0, str(repo_root / "agents"))

from agents.core import boot_guards, env_alias, env_config  # noqa: E402

#: Values nobody would mean as a spelling, and that cannot occur as a word of the refusal.
GARBAGE = ("ture", "0ff", "yess", "enabeld", "on!", "2")
RECOGNIZED = ("1", "true", "Yes", " on ", "0", "false", "NO", "off", "disable", "disabled")

#: Protections that must never be lost to a typo. Pinned by name, independently of the
#: registry, so an entry cannot quietly leave the refusal set by being edited out of it.
MUST_REFUSE_GARBAGE = {
    "JARVIS_HARDENED", "JARVIS_STRICT_LOCAL", "JARVIS_REQUIRE_SIGNED_SKILLS",
    "JARVIS_REQUIRE_REVIEWED_SKILLS", "JARVIS_PLUGIN_LEAST_PRIVILEGE", "JARVIS_SAFE_MODE",
    "JARVIS_PERMISSION_LEDGER", "JARVIS_HOOKS", "NERVA_PUBLIC_PROFILE",
    "JARVIS_CHANNEL_PAIRING", "JARVIS_CHANNEL_OPEN",
}

#: Boolean environment flags the runtime reads that do NOT change the safety posture, with
#: the reason. A new boolean flag fails ``test_every_boolean_env_flag_is_classified`` until it
#: is either enumerated in ``boot_guards.POSTURE_FLAGS`` or listed here.
NOT_POSTURE = {
    "JARVIS_AUTO_DEEP": "picks the deeper of the models the router may already use",
    "JARVIS_BINARY_ARTIFACTS": "lets scheduled jobs attach binary files to the owner's own messages",
    "JARVIS_DRIVE_AI_INDEX": "ingests an already-imported Drive folder into local memory",
    "JARVIS_DRIVE_AI_SYNC": "imports the owner's own Drive folder into a local directory",
    "JARVIS_EVAL_LIVE": "only reported in the companion-eval summary",
    "JARVIS_KEEP_AWAKE": "keeps the machine from sleeping",
    "JARVIS_LLM_WARMUP": "loads the local model at start",
    "JARVIS_LMSTUDIO_CHAT_CONTROL": "lets chat load or unload models in the local LM Studio",
    "JARVIS_LMSTUDIO_CONTROL": "lets the hub load or unload models in the local LM Studio",
    "JARVIS_LOCAL_IMAGE_GENERATION": "turns on the local image backends",
    "JARVIS_MEDIA_CATALOG": "lets scheduled jobs attach catalogued media to the owner's own messages",
    "JARVIS_MIC_MUTED": "reported in the trust status; set by an external mute switch, enforces nothing",
    "JARVIS_MODEL_INFO": "notes which model file answered a traced turn, on this machine",
    "JARVIS_MODEL_MANAGER": "local model loading and VRAM bookkeeping",
    "JARVIS_OS_MASK_VAULT_PATH": "hides the vault path in the owner's own Jarvis OS status",
    "JARVIS_OS_PROJECT_INDEX": "indexes the owner's project register for Jarvis OS",
    "JARVIS_OS_REPOSITORY_DOCS": "shows the hub's own docs in Jarvis OS",
    "JARVIS_PLAYWRIGHT_HEADLESS": "shows or hides the browser window",
    "JARVIS_PROVENANCE": "keeps a local record of where each remembered item came from",
    "JARVIS_REALITY_HARNESS": "test lane: lets the reality harness run its live cases",
    "JARVIS_ROOM_AWARE_VOICE": "routes voice replies to the room that spoke",
    "JARVIS_SELF_RESTART": "set and cleared by the hub itself around a self-restart",
    "JARVIS_SKILL_HISTORY": "keeps a version history of skills",
    "JARVIS_SUBAGENT_SPAWN_LOG": "logs sub-agent spawns",
    "JARVIS_TERMINAL_CHECKPOINTS": "lists terminal restore points",
    "JARVIS_TESTING": "test lane: holds background schedulers back",
    "JARVIS_VIDEO_ANALYSIS": "local video analysis (remote use is JARVIS_ROLE_VIDEO_ALLOW_REMOTE)",
    "JARVIS_VIDEO_AUTO_PROXY": "makes a smaller proxy copy of a video before analysis",
    "JARVIS_WORKFLOW_PERSIST": "keeps workflow state on disk",
    "MEMORY_EMBED_TURNS": "embeds conversation turns into the local vector store",
    "NERVA_AUTOSTART_MEMORY_COPILOT": "starts the local memory copilot",
    "NERVA_AUTO_BUILD_VAULT_INDEX": "builds the local vault index at start",
    "NERVA_SAVE_TRAJECTORIES": "keeps conversation trajectories in a private local folder",
    "NERVA_WORKSPACE_KILLABLE_EXTRACTION": "runs Workspace document extraction in child processes",
    "NERVA_WORKSPACE_OCR": "local OCR for Workspace documents",
    "NERVA_WORKSPACE_SCHEDULER": "Workspace report and expiry sweeps (Workspace itself is NERVA_WORKSPACE)",
    "UVICORN_PROXY_HEADERS": "uvicorn's own switch, not the hub's: read only so the boot can refuse a "
                             "proxy layer wider than JARVIS_TRUSTED_PROXIES (H691)",
}

_ENV_TOUCHED = ("JARVIS_USER_TOKEN", "JARVIS_ADMIN_TOKEN", "JARVIS_HOST", "JARVIS_AUDIT_KEY",
                "JARVIS_TASK_MEDIATION", "TELEGRAM_BOT_TOKEN")


@pytest.fixture
def clean(monkeypatch):
    """No posture flag set under either spelling, nothing folded, nothing pinned."""
    names = MUST_REFUSE_GARBAGE | {flag.name for flag in getattr(boot_guards, "POSTURE_FLAGS", ())}
    for name in names:
        monkeypatch.delenv(name, raising=False)
        other = env_config.other_spelling(name)
        if other:
            monkeypatch.delenv(other, raising=False)
    for name in _ENV_TOUCHED:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.delenv(env_alias.MARKER, raising=False)
    monkeypatch.setattr(env_config, "_PINNED", {})
    return monkeypatch


def _registry():
    return {flag.name: flag for flag in boot_guards.POSTURE_FLAGS}


def _refuses_garbage(flag) -> bool:
    return flag.name in boot_guards._PARSE_CRITICAL_BOOL_FLAGS


def _no_echo(message: str, value: str) -> None:
    assert value.strip() not in message.replace(".", " ").split()
    assert repr(value) not in message


# ── 0. the enumeration is well formed ──────────────────────────────────────────

def test_the_enumeration_is_well_formed():
    names = [flag.name for flag in boot_guards.POSTURE_FLAGS]
    assert len(names) == len(set(names)), "a flag is enumerated twice"
    for flag in boot_guards.POSTURE_FLAGS:
        assert isinstance(flag.default, bool) and isinstance(flag.safe, bool), flag.name
        assert flag.risk.strip() and len(flag.risk) <= 160, flag.name
        # the hub's own variables are enumerated under their canonical JARVIS_ name (RB-2)
        assert not (flag.name.startswith("NERVA_") and env_config.other_spelling(flag.name)), flag.name
        assert flag.name not in NOT_POSTURE, f"{flag.name} is both posture and not posture"


def test_every_flag_whose_default_is_not_its_safe_position_refuses_garbage():
    """The rule, from the registry: an unreadable value falls back to the default, so a
    flag whose default is the wider posture must stop the boot instead."""
    for flag in boot_guards.POSTURE_FLAGS:
        if flag.default != flag.safe:
            assert _refuses_garbage(flag), f"{flag.name}: a typo would leave the wider posture"


def test_no_settings_screen_can_write_a_posture_flag():
    """Step 14: a posture flag is set outside the hub (the process environment or ``.env``),
    never by a settings surface that persists environment values (the H499 denylist) — so
    neither a widening nor a refused typo can come from the HUD."""
    from agents.core.code_env import persistent_write_refusal

    for flag in boot_guards.POSTURE_FLAGS:
        for name in filter(None, (flag.name, env_config.other_spelling(flag.name))):
            assert persistent_write_refusal(name) is not None, name


def test_the_protections_that_must_never_be_lost_to_a_typo_are_refused():
    assert MUST_REFUSE_GARBAGE.issubset(boot_guards._PARSE_CRITICAL_BOOL_FLAGS)
    assert MUST_REFUSE_GARBAGE.issubset(_registry()), "pinned flags must stay enumerated"


# ── 1. malformed values end safe ────────────────────────────────────────────────

def _refusal_flags():
    return [flag.name for flag in boot_guards.POSTURE_FLAGS if _refuses_garbage(flag)]


@pytest.mark.parametrize("name", sorted(MUST_REFUSE_GARBAGE))
@pytest.mark.parametrize("garbage", GARBAGE)
def test_a_protection_set_to_garbage_refuses_the_boot(clean, name, garbage):
    clean.setenv(name, garbage)
    with pytest.raises(SystemExit) as refused:
        boot_guards.assert_parseable_posture_flags()
    message = str(refused.value)
    assert name in message
    assert "1/true/yes/on" in message and "0/false/no/off" in message
    _no_echo(message, garbage)


def test_every_refusal_flag_refuses_from_the_process_and_from_a_mapping(clean):
    for name in _refusal_flags():
        with pytest.raises(SystemExit) as refused:
            boot_guards.assert_parseable_posture_flags({name: "yess"})
        assert name in str(refused.value), name
        clean.setenv(name, "enabeld")
        with pytest.raises(SystemExit) as refused:
            boot_guards.assert_parseable_posture_flags()
        assert name in str(refused.value), name
        _no_echo(str(refused.value), "enabeld")
        clean.delenv(name)


def test_the_preferred_spelling_is_refused_under_its_own_name(clean):
    """RB-2: a typo in NERVA_HARDENED names NERVA_HARDENED, the line the operator wrote."""
    for name in _refusal_flags():
        other = env_config.other_spelling(name)
        if not other:
            continue
        with pytest.raises(SystemExit) as refused:
            boot_guards.assert_parseable_posture_flags({other: "ture"})
        assert other in str(refused.value), other


def test_every_refusal_names_what_the_fallback_would_have_cost(clean):
    flags = _registry()
    for name in _refusal_flags():
        with pytest.raises(SystemExit) as refused:
            boot_guards.assert_parseable_posture_flags({name: "0ff"})
        assert flags[name].risk in str(refused.value), name


@pytest.mark.parametrize("spelling", RECOGNIZED)
def test_every_recognized_spelling_and_unset_boot(clean, spelling):
    boot_guards.assert_parseable_posture_flags()                     # nothing set
    env = dict.fromkeys(_refusal_flags(), spelling)
    env["JARVIS_CHANNEL_PAIRING"] = "1"                              # keep the front door shut
    boot_guards.assert_parseable_posture_flags(env)
    for name in _refusal_flags():
        clean.setenv(name, spelling)
    clean.setenv("JARVIS_CHANNEL_PAIRING", "1")
    boot_guards.assert_parseable_posture_flags()


def test_the_typo_is_refused_before_any_guard_reasons_about_the_posture(clean):
    """JARVIS_HARDENED=ture must not get as far as the hardened check, which would pass
    (the profile reads off) — nor as far as the bind guard."""
    clean.setenv("JARVIS_HARDENED", "ture")
    clean.setenv("JARVIS_HOST", "0.0.0.0")
    clean.setenv("JARVIS_USER_TOKEN", "h274-canary-token")
    with pytest.raises(SystemExit) as refused:
        boot_guards.enforce_boot_posture()
    assert "JARVIS_HARDENED" in str(refused.value)
    assert "h274-canary-token" not in str(refused.value)


@pytest.mark.parametrize("garbage", GARBAGE)
def test_garbage_in_a_flag_whose_default_is_safe_reads_as_the_safe_position(clean, garbage):
    """End to end through the real getters, for the switches that keep their safe default."""
    from agents.core import a2a, app_state
    from agents.core.autonomy.smart_approvals import smart_policy
    from agents.core.channels import pairing
    from agents.core.channels.group_policy import GroupPolicy
    from agents.core.codeintel.lsp import confine
    from agents.core.http_client import strict_egress_enabled
    from agents.core.kernel.flags import kernel_enabled
    from agents.core.llm.hybrid_router import HybridRouter
    from agents.core.mcp import route_tools
    from agents.core.mcp.client import stdio_env_baseline_enabled
    from agents.core.room_peers import room_peers_enabled
    from agents.core.security.browser_session import insecure_signin_allowed

    getters = {
        "JARVIS_STRICT_EGRESS": (strict_egress_enabled, True),
        "JARVIS_STRICT_MODELS": (HybridRouter._models_strict, True),
        "JARVIS_LSP_REQUIRE_SANDBOX": (confine.require_sandbox, True),
        "JARVIS_MCP_STDIO_ENV_BASELINE": (stdio_env_baseline_enabled, True),
        "TELEGRAM_GROUP_REQUIRE_MENTION": (lambda: GroupPolicy.from_env().require_mention, True),
        "TELEGRAM_GROUP_OBSERVE": (lambda: GroupPolicy.from_env().observe_mode, False),
        "JARVIS_CHANNEL_PAIRING": (pairing.pairing_enabled, True),
        "JARVIS_CHANNEL_OPEN": (pairing.channel_open_acknowledged, False),
        "DEV_MODE": (app_state.dev_mode, False),
        "JARVIS_ACTION_KERNEL": (kernel_enabled, False),
        "JARVIS_A2A_ENABLED": (a2a.a2a_enabled, False),
        "JARVIS_ALLOW_INSECURE_SIGNIN": (insecure_signin_allowed, False),
        "JARVIS_MCP_MUTATING_TOOLS": (route_tools.mutating_tools_enabled, False),
        "JARVIS_MCP_ROUTE_TOOLS": (route_tools.route_tools_enabled, False),
        "JARVIS_ROOM_PEERS": (room_peers_enabled, False),
    }
    flags = _registry()
    for name, (getter, safe) in getters.items():
        assert flags[name].safe is safe and flags[name].default is safe, name
        clean.setenv(name, garbage)
        assert getter() is safe, name
        clean.delenv(name)
    assert smart_policy({"JARVIS_SMART_APPROVALS": garbage}).enabled is False
    # the bind acknowledgement: unreadable means "not acknowledged", so an open bind refuses
    clean.setenv("JARVIS_ALLOW_INSECURE_BIND", garbage)
    with pytest.raises(SystemExit):
        boot_guards.assert_safe_bind("0.0.0.0")


# ── 2. declared defaults are the code's defaults (measured, not remembered) ─────

_SCAN_ROOTS = ("agents", "serve.py")
_ENV_NAME_CHARS = set("ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_")


def _looks_like_env_name(value: object) -> bool:
    return (isinstance(value, str) and len(value) > 2 and value[0].isalpha()
            and set(value) <= _ENV_NAME_CHARS)


def _runtime_files():
    for root in _SCAN_ROOTS:
        path = repo_root / root
        if path.is_file():
            yield path
            continue
        for found in sorted(path.rglob("*.py")):
            rel = found.relative_to(repo_root).as_posix()
            # vendored Hermes reads the environment only through the compat allowlist
            if not rel.startswith("agents/vendor/hermes/"):
                yield found


class _Module:
    """A module's string constants, its tuple-of-strings constants, its ``A = B`` aliases,
    its ``from x import y`` bindings and its comprehension loop variables over literal
    names — enough to resolve the first argument of a flag read to the variable name."""

    def __init__(self, path: Path):
        self.path = path
        self.tree = ast.parse(path.read_text(encoding="utf-8"))
        self.strings: dict[str, str] = {}
        self.tuples: dict[str, tuple[str, ...]] = {}
        self.aliases: dict[str, str] = {}
        self.imports: dict[str, tuple[Path | None, str]] = {}
        self.loop_names: dict[str, tuple[str, ...]] = {}
        for node in self.tree.body:
            targets = node.targets if isinstance(node, ast.Assign) else (
                [node.target] if isinstance(node, ast.AnnAssign) and node.value is not None else [])
            for target in targets:
                if not isinstance(target, ast.Name):
                    continue
                value = node.value
                if isinstance(value, ast.Constant) and isinstance(value.value, str):
                    self.strings.setdefault(target.id, value.value)
                elif isinstance(value, (ast.Tuple, ast.List)) and value.elts and all(
                        isinstance(e, ast.Constant) and isinstance(e.value, str) for e in value.elts):
                    self.tuples.setdefault(target.id, tuple(e.value for e in value.elts))
                elif isinstance(value, ast.Name):
                    self.aliases.setdefault(target.id, value.id)
        for node in ast.walk(self.tree):
            if isinstance(node, ast.ImportFrom):
                source = self._module_path(node.module, node.level)
                for alias in node.names:
                    self.imports.setdefault(alias.asname or alias.name, (source, alias.name))
            elif isinstance(node, ast.comprehension) and isinstance(node.target, ast.Name):
                names = self._literal_names(node.iter)
                if names:
                    self.loop_names.setdefault(node.target.id, names)

    def _literal_names(self, node) -> tuple[str, ...]:
        if isinstance(node, (ast.Tuple, ast.List)) and all(
                isinstance(e, ast.Constant) and isinstance(e.value, str) for e in node.elts):
            return tuple(e.value for e in node.elts)
        if isinstance(node, ast.Name):
            return self.tuples.get(node.id, ())
        return ()

    def _module_path(self, module: str | None, level: int) -> Path | None:
        parts = (module or "").split(".") if module else []
        if level:
            base = self.path.parent
            for _ in range(level - 1):
                base = base.parent
            candidates = [base.joinpath(*parts)]
        else:
            candidates = [repo_root.joinpath(*parts), repo_root.joinpath("agents", *parts)]
        for candidate in candidates:
            for path in (candidate.with_suffix(".py"), candidate / "__init__.py"):
                if path.is_file():
                    return path
        return None


@cache
def _module(path: Path) -> _Module:
    return _Module(path)


def _resolve(module: _Module, node, depth: int = 0) -> tuple[str, ...]:
    """The variable name(s) a flag read's first argument denotes, or () when unknown."""
    if depth > 4:
        return ()
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return (node.value,)
    if not isinstance(node, ast.Name):
        return ()
    name = node.id
    if name in module.strings:
        return (module.strings[name],)
    if name in module.aliases:
        return _resolve(module, ast.Name(id=module.aliases[name]), depth + 1)
    if name in module.loop_names:
        return module.loop_names[name]
    if name in module.imports:
        source, original = module.imports[name]
        if source is not None:
            return _resolve(_module(source), ast.Name(id=original), depth + 1)
    return ()


def _constant_default(call: ast.Call, fallback: bool):
    """The default a read passes: its second positional argument or ``default=``."""
    node = call.args[1] if len(call.args) > 1 else next(
        (kw.value for kw in call.keywords if kw.arg == "default"), None)
    if node is None:
        return fallback
    if isinstance(node, ast.Constant) and isinstance(node.value, bool):
        return node.value
    return "non-constant"


def _canonical(name: str) -> str:
    other = env_config.other_spelling(name)
    return other if other and name.startswith("NERVA_") else name


def _wrappers(module: _Module) -> set[str]:
    """Functions of this module that hand their first parameter to ``truthy`` (a reader that
    takes the raw value, such as the Telegram group policy's ``_flag``)."""
    found = set()
    for node in ast.walk(module.tree):
        if not isinstance(node, ast.FunctionDef) or not node.args.args:
            continue
        first = node.args.args[0].arg
        for call in ast.walk(node):
            if (isinstance(call, ast.Call) and isinstance(call.func, ast.Name) and call.func.id == "truthy"
                    and call.args and isinstance(call.args[0], ast.Name) and call.args[0].id == first):
                found.add(node.name)
    return found


@cache
def _boolean_reads():
    """``(name, default, site)`` for every boolean environment read in the runtime, and the
    sites whose name could not be resolved. Three shapes are reads: ``env_flag(NAME, d)``,
    ``truthy(<mapping>.get(NAME) | _get(<mapping>, NAME), d)`` and the same over a local
    function that passes its first parameter to ``truthy`` — the one parser every way."""
    reads, unresolved = [], []
    for path in _runtime_files():
        # Only a file that can hold a read is parsed (the modules its names come from are
        # parsed on demand by ``_resolve``): parsing the whole tree costs most of the timeout.
        text = path.read_text(encoding="utf-8")
        if "env_flag(" not in text and "truthy(" not in text:
            continue
        module = _module(path)
        rel = path.relative_to(repo_root).as_posix()
        parsers = {"truthy"} | (_wrappers(module) if "truthy(" in text else set())
        for node in ast.walk(module.tree):
            if not isinstance(node, ast.Call):
                continue
            func = node.func
            called = func.id if isinstance(func, ast.Name) else (
                func.attr if isinstance(func, ast.Attribute) else None)
            if called == "env_flag" and node.args and rel != "agents/core/env_config.py":
                names = _resolve(module, node.args[0])
                default = _constant_default(node, False)
            elif called in parsers and node.args and isinstance(node.args[0], ast.Call):
                inner = node.args[0]
                inner_name = inner.func.attr if isinstance(inner.func, ast.Attribute) else (
                    inner.func.id if isinstance(inner.func, ast.Name) else None)
                if inner_name not in ("get", "_get") or not inner.args:
                    continue
                names = _resolve(module, inner.args[-1] if inner_name == "_get" else inner.args[0])
                if not names or not all(_looks_like_env_name(n) for n in names):
                    continue
                default = _constant_default(node, False)
            else:
                continue
            site = f"{rel}:{node.lineno}"
            if not names:
                unresolved.append(site)
            for name in names:
                reads.append((_canonical(name), default, site))
    return tuple(reads), tuple(unresolved)


def test_the_scan_sees_every_shape_of_read():
    """The scan is only evidence if it reaches the reads that matter, in every shape the
    tree uses: a literal, a module constant, a constant imported at the top or inside a
    function, a re-exported constant, a loop over literal names, and truthy() over a
    mapping's ``get``/``_get``."""
    found = {(name, site.rsplit(":", 1)[0]) for name, _, site in _boolean_reads()[0]}
    for expected in (
        ("JARVIS_HARDENED", "agents/core/security/hardened.py"),                    # literal
        ("JARVIS_SAFE_MODE", "agents/core/safe_mode.py"),                           # module constant
        ("JARVIS_COMPANY_MODE", "agents/core/autonomy/company_runtime.py"),         # imported constant
        ("JARVIS_MODEL_PULL", "agents/core/routers/model_setup.py"),                # imported in a function
        ("JARVIS_COMPANY_MODE", "agents/core/autonomy/worker.py"),                  # re-exported constant
        ("JARVIS_PLUGIN_LEAST_PRIVILEGE", "agents/core/plugin_gate.py"),            # loop over names
        ("JARVIS_SMART_APPROVALS", "agents/core/autonomy/smart_approvals.py"),      # truthy(env.get(..))
        ("TELEGRAM_GROUP_OBSERVE", "agents/core/channels/group_policy.py"),         # a local wrapper
        ("JARVIS_CHANNEL_PAIRING", "agents/core/boot_guards.py"),                   # truthy(_get(env, ..))
    ):
        assert expected in found, expected
    assert len(_boolean_reads()[0]) > 150


def test_every_boolean_flag_read_resolves_to_a_variable_name():
    """A read hidden behind an expression the scan cannot follow could escape both the
    classification and the default check, so it fails here until the scan can see it."""
    assert not _boolean_reads()[1], f"unresolved flag reads: {_boolean_reads()[1]}"


def test_every_read_site_passes_the_declared_default():
    sites_by_name: dict[str, list[tuple[object, str]]] = {}
    for name, default, site in _boolean_reads()[0]:
        sites_by_name.setdefault(name, []).append((default, site))
    wrong = []
    for flag in boot_guards.POSTURE_FLAGS:
        sites = sites_by_name.get(flag.name)
        assert sites, f"{flag.name} is enumerated but nothing in agents/ or serve.py reads it"
        wrong += [f"{site}: {flag.name} read with default {default!r}, declared {flag.default!r}"
                  for default, site in sites if default != flag.default]
    assert not wrong, "\n".join(wrong)


# ── 3. the enumeration is complete ──────────────────────────────────────────────

def test_every_boolean_env_flag_is_classified():
    read = {name for name, _, _ in _boolean_reads()[0]}
    unclassified = sorted(read - set(_registry()) - set(NOT_POSTURE))
    assert not unclassified, (
        "boolean environment flags that are neither in boot_guards.POSTURE_FLAGS nor in "
        f"NOT_POSTURE here: {unclassified}. A flag that widens what Nerva may do without "
        "asking, who can reach it, what leaves the machine, or which protection applies is "
        "a posture flag: enumerate it (with its default, safe position and risk) and add its "
        "row to docs/FLAGS.md.")
    stale = sorted(set(NOT_POSTURE) - read)
    assert not stale, f"NOT_POSTURE names nothing reads any more: {stale}"


# ── 4. documented ───────────────────────────────────────────────────────────────

_DOC_HEADING = "## Safety-posture flags: what a value Nerva cannot read does (H274)"


def _doc_rows() -> dict[str, list[str]]:
    text = (repo_root / "docs" / "FLAGS.md").read_text(encoding="utf-8")
    assert _DOC_HEADING in text, "docs/FLAGS.md lost its posture table"
    # the on/off table; the settings that are not switches have their own, under a ### heading
    section = text.split(_DOC_HEADING, 1)[1].split("\n## ", 1)[0].split("\n### ", 1)[0]
    rows = {}
    for line in section.splitlines():
        if line.startswith("| `"):
            cells = [cell.strip() for cell in line.strip().strip("|").split("|")]
            rows[cells[0].strip("`")] = cells
    return rows


def test_every_posture_flag_is_documented_with_its_default_and_its_safe_position():
    rows = _doc_rows()
    assert set(rows) == set(_registry()), (
        f"missing rows: {sorted(set(_registry()) - set(rows))}; "
        f"rows for flags not enumerated: {sorted(set(rows) - set(_registry()))}")
    for name, flag in _registry().items():
        _, risk, default, safe, malformed = rows[name]
        assert default.lower().startswith("on" if flag.default else "off"), name
        assert safe.lower().startswith("on" if flag.safe else "off"), name
        assert risk, name
        if _refuses_garbage(flag):
            assert "refuses to start" in malformed, name
        else:
            assert f"stays {'on' if flag.safe else 'off'}" in malformed, name


def test_the_posture_table_never_takes_over_a_purpose_in_the_env_registry(tmp_path):
    """``scripts/gen_env_registry.py`` describes a variable with the first ``docs/FLAGS.md``
    entry that names it: a heading's first paragraph, or a table row's second cell. The
    posture table only adds rows, so every flag another section describes keeps that
    description (the table comes after it), and a flag only this table describes gets a
    sentence from it, never a bare ``on``/``off``."""
    from scripts import gen_env_registry

    text = (repo_root / "docs" / "FLAGS.md").read_text(encoding="utf-8")
    before, after = text.split(_DOC_HEADING, 1)
    later = after.split("\n## ", 1)
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs" / "FLAGS.md").write_text(before + ("## " + later[1] if len(later) == 2 else ""),
                                                encoding="utf-8", newline="\n")
    without_table = gen_env_registry._scan_flags(tmp_path)
    with_table = gen_env_registry._scan_flags(repo_root)
    taken_over = sorted(suffix for suffix, entry in without_table.items() if with_table.get(suffix) != entry)
    assert not taken_over, (
        f"the posture table replaces what docs/FLAGS.md says elsewhere about {taken_over}: keep the "
        "table after every section that describes one of its flags")
    matches = [gen_env_registry._HUB.match(name) for name in _registry()]
    bare = sorted(match.group(0) for match in matches
                  if match and with_table.get(match.group(1), {}).get("purpose", "").lower() in {"on", "off"})
    assert not bare, (f"scripts/gen_env_registry.py would read a bare position as what {bare} is for: "
                      "keep a sentence in the posture table's second column")
