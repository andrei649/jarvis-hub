#!/usr/bin/env python3
"""H264 — generate ``agents/core/env_registry.json``, the declared environment surface.

Every variable the hub reads, measured rather than remembered:

* the names: ``env_config.HUB_ENV_SUFFIXES`` (kept equal to the source by
  ``tests/test_rb2_env_alias_inventory.py``) plus every other name ``.env.example`` tells
  the owner to set (a provider key, ``PYTHON_DOTENV_DISABLED``);
* the type and default: read from the typed getter calls in ``agents/``, ``scripts/`` and
  ``serve.py`` (``env_flag("JARVIS_X", False)`` is a flag that defaults off); a name read
  without a typed getter is ``text`` (or ``path`` / ``credential`` from ``env_alias``);
* what it is for: the comment above the name in ``.env.example`` (its section heading and
  the first sentences), and whether that comment calls it REQUIRED for some setup.

Values are never read. ``--check`` exits 1 when the file on disk is not what this script
would write (``tests/test_h264_env_registry.py`` runs the same comparison).
"""

from __future__ import annotations

import argparse
import ast
import json
import re
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

OUT = REPO / "agents" / "core" / "env_registry.json"
GETTERS = {"env_flag": "flag", "env_str": "text", "env_list": "list", "env_int": "int",
           "env_float": "float", "env_json_object": "json", "env_int_map": "int_map"}
_HUB = re.compile(r"(?:JARVIS|NERVA)_([A-Z0-9_]+)\Z")
# ``NAME=value`` (commented out or not) with nothing after it but an inline comment: prose
# that merely mentions an assignment ("# NERVA_HARDENED=1 ignores the list.") is not one.
_NAME_LINE = re.compile(r"""^#?[ \t]*([A-Z][A-Z0-9_]+)=(?:'[^']*'|"[^"]*"|[^\s#'"]*)[ \t]*(?:#.*)?$""")
_INLINE_COMMENT = re.compile(r"^#?[ \t]*[A-Z][A-Z0-9_]+=[^\s'\"#]*[ \t]+#[ \t]*(\S.*)$")
_SECTION = re.compile(r"^#\s*[─━-]{2,}\s*(.+?)\s*[─━-]*\s*$")
PURPOSE_MAX = 240

#: ``<X>`` → a reviewed one-line purpose, for hub variables whose documentation is missing or
#: whose comment does not say what the variable does on its own line. Read against the
#: reader each names; a sentence here wins over one extracted from the docs.
PURPOSES = {
    "HOST": "Address the hub binds to (default 127.0.0.1, loopback; agents/web.py).",
    "PORT": "Port the hub listens on (default 8080; the CLI and the doctor use it to find the hub).",
    "HOME": "The hub's data root (settings, audit log, runtime state); keep it outside the git checkout.",
    "USER_HOME": "The owner's data folder (packaged installs); its .env is the second .env layer the hub loads.",
    "ALLOW_INSECURE_BIND": "Acknowledge a non-loopback bind the boot guard would refuse (agents/core/boot_guards.py); "
                           "loopback is always allowed.",
    "STRICT_MODELS": "Refuse a model outside an agent's approved_models (default on; 0 only logs the violation).",
    "STRICT_LOCAL": "Keep model calls on local backends: a cloud model or judge is refused while it is on.",
    "SAFE_MODE": "Safe mode (H275/H490): the hub starts with owner jobs and loosened settings left out.",
    "STRICT_EGRESS": "Strict egress (default on): outbound calls are limited to the egress allow-list; "
                     "NERVA_HARDENED forces it on.",
    "ACQUISITION_SANDBOX_IMAGE": "Pinned container image digest used to evaluate acquired skills in an isolated sandbox.",
    "ALLOW_INSECURE_SIGNIN": "Allow owner sign-in cookies over plain HTTP on non-loopback development setups.",
    "ANALYTICS_MAX_EVENTS": "Maximum number of analytics telemetry events retained in the local ring buffer.",
    "APP_ROOT": "Application checkout or bundle root directory when launched from outside the repo.",
    "BACKUP_QUICK_KEEP": "Maximum number of quick backup archives retained before automatic rotation.",
    "BINARY_ARTIFACTS": "Enable serving and storing binary artifact blobs alongside text session artifacts.",
    "BROWSER_ALLOWED_DOMAINS": "Comma-separated domain allowlist for the governed Playwright browser operator.",
    "BROWSER_BROKER_ALLOW_LOOPBACK_HTTP": "Permit loopback HTTP URLs for the remote browser broker during local testing.",
    "BUDGET_MAX_DEPTH": "Maximum sub-agent recursion depth allowed within a single governed turn.",
    "BUDGET_MAX_TOKENS": "Maximum total LLM tokens a single turn or autonomous run may spend.",
    "BUDGET_MAX_WALL_SECONDS": "Maximum wall-clock duration in seconds allowed for one turn's budget.",
    "CALL_CONFIG": "JSON configuration mapping outbound voice-call providers (Twilio/Telnyx) and caller IDs.",
    "CHANNEL_BACKFILL_MAX": "Maximum missed inbound channel messages replayed after a reconnect.",
    "CHANNEL_BACKFILL_WINDOW_S": "Time window in seconds within which missed channel messages qualify for backfill.",
    "CHANNEL_LATE_DELIVERY_S": "Maximum age in seconds before an inbound channel message is treated as stale.",
    "CHANNEL_SEND_RATE": "Global outbound channel message cap per minute (0 or unset disables the cap).",
    "CHANNEL_SEND_RATES": "Per-channel outbound message rate map (for example telegram:20).",
    "CHAT_HISTORY": "Enable persistent multi-turn chat session history on disk.",
    "COMFYUI_CHECKPOINT": "Default local ComfyUI diffusion checkpoint filename.",
    "COMFYUI_CHECKPOINTS": "Comma-separated list of allowed ComfyUI checkpoints.",
    "COMFYUI_URL": "Base URL of the local ComfyUI server for offline image generation.",
    "CONTAINER": "Marks that the hub is running inside a container environment.",
    "CSP": "Override Content-Security-Policy header directives served on HUD responses.",
    "DESKTOP_HOST": "Enable host desktop automation primitives behind the governed desktop allowlist.",
    "DESKTOP_ISOLATED": "Run desktop operator actions inside an isolated display/VM session.",
    "DEVICE_ID": "Stable identifier for this Nerva node in multi-device sync and mesh views.",
    "DEVICE_LABEL": "Human-readable display name for this Nerva device.",
    "DISABLE_CSP": "Disable Content-Security-Policy headers (development debugging only).",
    "E2E_SYNC": "Enable end-to-end encrypted device synchronization.",
    "E2E_SYNC_DIR": "Local staging directory for encrypted device-sync manifests and blobs.",
    "E2E_SYNC_KEY": "Symmetric encryption key protecting E2E device-sync payloads.",
    "ENV": "Deployment environment name (development, staging, production).",
    "ENVIRONMENT_HINT": "Short host environment hint surfaced to operator diagnostics.",
    "EVAL_STORE": "Directory or SQLite path storing offline evaluation benchmark runs.",
    "EXEC_TEMP_DIR": "Scratch directory used for bounded code-execution sandboxes.",
    "FILE_BROWSER_DIRS": "Comma-separated root directories exposed to the owner's HUD /v2 file browser.",
    "FILE_BROWSER_MAX_BYTES": "Maximum file size in bytes readable or previewable in the HUD file browser.",
    "FILE_WRITE_ROOTS": "Optional narrower root directories confining file_write, file_patch, and file_delete while keeping JARVIS_FILE_ROOTS readable.",
    "HERMES_BRIDGE_TOKEN": "Shared authentication secret for the Hermes runtime RPC bridge.",  # nosec B105
    "HERMES_BRIDGE_URL": "Endpoint URL of an external Hermes runtime bridge.",
    "HERMES_GENERATION": "Expected generation token binding active Hermes runtime leases.",
    "HOOKS": "Enable owner-approved lifecycle event hooks (tool.before, turn.after, etc.).",
    "HOOKS_MAX_TIMEOUT_S": "Upper bound in seconds for any owner-defined hook execution.",
    "HOST_ID": "Stable host identifier bound into runtime and checkpoint provenance records.",
    "HUD": "Select HUD shell generation ('v2' default Ledger HUD, or legacy 'v1').",
    "INBOUND_BATCH_MAX_MS": "Maximum coalescing delay in milliseconds for rapid inbound channel bursts.",
    "INBOUND_BATCH_MS": "Debounce window in milliseconds for batching consecutive inbound messages.",
    "LATEST_CI_COMMIT": "Commit SHA of the most recent green CI run reported on ops surfaces.",
    "LLM_WARMUP": "Pre-warm the configured local LLM backend during hub startup.",
    "LM_STUDIO_URL": "Base URL of the local LM Studio OpenAI-compatible inference server.",
    "LOCAL_IMAGE_BACKENDS": "Comma-separated enabled local image backends (comfyui, automatic1111, diffusers).",
    "LOCAL_IMAGE_DEFAULT_BACKEND": "Preferred local image generation backend when none is specified per call.",
    "LOCAL_IMAGE_GENERATION": "Enable local image generation tools and routes.",
    "LOCAL_IMAGE_PROVIDERS": "JSON or comma-separated local image provider definitions.",
    "LOG_BACKUPS": "Number of rotated log files kept on disk.",
    "LOG_FILE": "Filesystem path for the rotating structured hub log file.",
    "LOG_LEVEL": "Minimum Python logging level (DEBUG, INFO, WARNING, ERROR).",
    "LOG_MAX_MB": "Maximum size in megabytes of the active log file before rotation.",
    "LOG_REDACTION": "Secret and PII redaction mode applied to emitted log lines.",
    "LSP": "Enable Language Server Protocol post-edit diagnostics on governed file writes.",
    "LSP_DISABLED": "Comma-separated language server IDs explicitly disabled on this host.",
    "LSP_IDLE_SECONDS": "Idle timeout in seconds before a warm language server is stopped.",
    "LSP_MEMORY_MB": "Per-server RSS memory ceiling in megabytes for managed language servers.",
    "LSP_REQUIRE_SANDBOX": "Require OS sandbox isolation before spawning any language server.",
    "LSP_TIMEOUT_SECONDS": "Request timeout in seconds for language server diagnostics queries.",
    "LSP_TOOLS_DIR": "Directory where managed language server binaries are installed.",
    "MACHINE_ID": "Host machine identity override used for hardware-bound leases.",
    "MANAGED": "Enable enterprise/administrator managed configuration enforcement.",
    "MANAGED_DIR": "Directory holding administrator-pinned .env and policy files.",
    "MCP_MUTATING_TOOLS": "Allow governed execution of mutating tools exposed by connected MCP servers.",
    "MCP_ROUTE_TOOLS": "Expose allowlisted Nerva HTTP routes as internal MCP tools.",
    "MEDIA_CATALOG": "Path to the indexed local media catalog database.",
    "MEDIA_DELIVERY_DIRS": "Allowed source directories for outbound channel media attachments.",
    "MEDIA_DELIVERY_MAX_BYTES": "Maximum byte size of a media attachment sent over a channel.",
    "MEDIA_DIRECTOR": "Enable the governed Media Director capability facade.",
    "MEDIA_DRIVERS": "Configured playback drivers available to the Media Director.",
    "MEDIA_PRESENCE_ROOM": "Default room name targeted by presence-aware media playback.",
    "MEDIA_ROOTS": "Comma-separated directories scanned for local audio and video libraries.",
    "MEDIA_URL_ALLOWLIST": "Allowed remote origins for streaming media URLs.",
    "MEMORY_DIR": "Directory storing SQLite memory databases, logs, and FTS5 indexes.",
    "METRICS_ALLOW_ANY_HOST": "Allow Prometheus /metrics scrapes with an unlisted Host header (off by default).",
    "MIC_MUTED": "Hardware/software microphone mute posture flag enforced at voice ingress.",
    "MODEL_INFO": "JSON override supplying context window and capability metadata for custom models.",
    "MODEL_MANAGER": "Enable dynamic local model loading, unloading, and VRAM LRU management.",
    "OLLAMA_URL": "Base URL of the local Ollama server (default http://127.0.0.1:11434).",
    "OS_REPOSITORY_DOCS": "Index repository documentation into the Nerva OS knowledge graph.",
    "OS_VAULT_INBOX": "Subfolder inside the Obsidian/Markdown vault receiving quick captures.",
    "PASSIVE_CAPTURE": "Master switch for opt-in passive clipboard/context capture into the Capture Inbox.",
    "PLAYWRIGHT_BROWSER": "Browser engine used by Playwright ('chromium', 'firefox', or 'webkit').",
    "PLAYWRIGHT_DOWNLOAD_DIR": "Directory confining files downloaded by the governed browser.",
    "PLAYWRIGHT_HEADLESS": "Run the Playwright browser operator in headless mode (default true).",
    "PLUGIN_GRANTS": "Comma-separated initial plugin permissions granted at startup.",
    "PLUGIN_LEAST_PRIVILEGE": "Enforce per-agent plugin permission allowlists before plugin gather calls.",
    "PROFILE": "Named configuration profile selecting an isolated data subdirectory.",
    "PROVENANCE": "Record SHA-256 tamper-evident ingestion provenance across memory phases.",
    "REALITY_HARNESS": "Enable live integration reality-harness probes during verification runs.",
    "RESTORE_RUNTIME_WAIT_SECONDS": "Seconds to wait for the runtime coordinator during backup restore.",
    "RESTORE_STAGE_TTL_HOURS": "Hours before an unapplied staged backup restore directory expires.",
    "ROOM_AWARE_VOICE": "Route spoken replies and wake-word turns to the active room satellite.",
    "ROOM_FENCING_SECRET": "HMAC secret authenticating cross-room peer messages.",  # nosec B105
    "ROOM_PEERS": "Configured LAN peer endpoints participating in shared rooms.",
    "ROOM_PEERS_ALLOW_HTTP": "Allow plain HTTP transport to trusted LAN room peers.",
    "ROOT_PATH": "ASGI root_path prefix when serving Nerva behind a subpath reverse proxy.",
    "RUNTIME_CYCLE_SECONDS": "Heartbeat interval in seconds of the external runtime supervisor.",
    "RUNTIME_FAKE_LLM": "Use deterministic offline stub replies inside runtime supervisor tests.",
    "RUNTIME_LOG": "Path to the runtime coordinator's lifecycle log file.",
    "RUNTIME_RESPAWN_DELAY": "Backoff delay in seconds before respawning an exited hub worker.",
    "RUNTIME_RESTORE_GRACE_SECONDS": "Grace period in seconds given to in-flight requests before restore swap.",
    "RUNTIME_RESTORE_POLL": "Polling interval in seconds while awaiting staged restore readiness.",
    "RUNTIME_STATE": "Path to the runtime coordinator state JSON file.",
    "SCANNER_EXTRA_PATTERNS": "JSON object of custom regex patterns added to the SecretScanner.",
    "SECRET_KEY": "Master symmetric key encrypting secrets at rest in the local vault.",  # nosec B105
    "SELF_RESTART": "Allow admin-approved hub self-restart operations.",
    "SESSION_BACKUP_KEEP": "Number of automatic session backup snapshots retained per chat.",
    "SHUTDOWN_TIMEOUT": "Maximum seconds to drain in-flight tasks during graceful shutdown.",
    "SKILL_ENVIRONMENTS": "Allow isolated virtual environments per installed skill bundle.",
    "SKILL_HISTORY": "Persist versioned skill edit history for rollback and audit.",
    "SOUL_MAX_CHARS": "Maximum character budget loaded from an agent's SOUL.md instruction file.",
    "STT_BEAM_SIZE": "Whisper speech-to-text beam search width.",
    "STT_COMPUTE_TYPE": "CTranslate2/faster-whisper quantization compute type (int8, float16, float32).",
    "SUBAGENT_SPAWN_LOG": "Persist structured audit records of spawned sub-agent runs.",
    "SYSTEM_PROFILE": "Active usage profile ('personal', 'developer', 'family', or 'enterprise').",
    "TASK_MAX_SECONDS": "Hard wall-clock timeout in seconds for a single queued autonomy task.",
    "TASK_MEDIATION": "Persistence mode ('off', 'shadow', 'hold', 'enforce') for Ultron task mediation receipts.",
    "TERMINAL_CHECKPOINTS": "Capture H011 file checkpoints around governed local terminal commands.",
    "TESTING": "Test-suite isolation flag disabling background network pollers and timers.",
    "TRUSTED_PROXY": "Single trusted reverse-proxy IP allowed to supply X-Forwarded-For headers.",
    "TZ": "IANA timezone name used for schedules, digests, and prompt timestamps.",
    "VRAM_RESERVE_MB": "GPU VRAM headroom in megabytes kept free when scheduling local models.",
    "VRAM_TOTAL_MB": "Override detected total GPU VRAM in megabytes for model fit planning.",
    "WASM_PYTHON": "Run untrusted Python code snippets inside the WASM guest sandbox.",
    "WEB_BACKEND": "Preferred web search provider ('searxng', 'tavily', 'brave', 'ddg').",
    "WEB_BLOCKED_DOMAINS": "Comma-separated domains excluded from web search and page extraction.",
    "WEB_PROVIDER_TIER": "Allowed cost/privacy tier for web search backends ('local', 'free', 'paid').",
    "WEB_RESCUE": "Fallback web extraction rescue mode when primary reader parsing fails.",
    "WORKFLOW_PERSIST": "Persist workflow run history and durable pending-run queues on disk.",
}


def _scan_sources(root: Path) -> dict[str, dict]:
    """``{<X>: {"type", "default", "sites"}}`` from the typed getter calls."""
    found: dict[str, dict] = {}
    files = [*sorted((root / "agents").rglob("*.py")), *sorted((root / "scripts").rglob("*.py")), root / "serve.py"]
    for path in files:
        if "vendor" in path.parts or not path.is_file():
            continue
        try:
            tree = ast.parse(path.read_text(encoding="utf-8"))
        except (SyntaxError, UnicodeDecodeError, OSError):
            continue
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call) or not node.args:
                continue
            func = node.func
            name = func.id if isinstance(func, ast.Name) else func.attr if isinstance(func, ast.Attribute) else ""
            if name not in GETTERS:
                continue
            first = node.args[0]
            if not (isinstance(first, ast.Constant) and isinstance(first.value, str)):
                continue
            match = _HUB.match(first.value)
            if not match:
                continue
            default_node = node.args[1] if len(node.args) > 1 else next(
                (kw.value for kw in node.keywords if kw.arg == "default"), None)
            if default_node is None:
                default = {"env_flag": False, "env_str": "", "env_list": [], "env_json_object": {},
                           "env_int_map": {}}.get(name)
            else:
                try:
                    default = ast.literal_eval(default_node)
                except (ValueError, SyntaxError, TypeError):
                    default = "(computed)"
            suffix = match.group(1)
            entry = found.setdefault(suffix, {"type": GETTERS[name], "default": default, "sites": 0,
                                              "varies": False})
            entry["sites"] += 1
            if (entry["type"], entry["default"]) != (GETTERS[name], default):
                entry["varies"] = True
    return found


def _purpose(lines: list[str]) -> str:
    text = " ".join(line.strip() for line in lines if line.strip())
    text = re.sub(r"\s+", " ", text).strip()
    if len(text) <= PURPOSE_MAX:
        return text
    cut = text[:PURPOSE_MAX]
    stop = max(cut.rfind(". "), cut.rfind("; "))
    return (cut[:stop + 1] if stop > 80 else cut.rstrip() + "…").strip()


def _scan_example(root: Path) -> dict[str, dict]:
    """``{NAME as written: {"section", "purpose", "required_when"}}`` from ``.env.example``."""
    try:
        text = (root / ".env.example").read_text(encoding="utf-8")
    except OSError:
        return {}
    out: dict[str, dict] = {}
    section, comment, block_names = "", [], False
    for raw in text.splitlines():
        line = raw.rstrip()
        heading = _SECTION.match(line)
        if heading:
            section, comment, block_names = heading.group(1).strip(" ─━-"), [], False
            continue
        name = _NAME_LINE.match(line)
        if name:
            inline = _INLINE_COMMENT.match(line)
            # the paragraph nearest the name (a bare "#" line separates paragraphs)
            paragraphs = [[]]
            for text_line in comment:
                if text_line.strip():
                    paragraphs[-1].append(text_line)
                elif paragraphs[-1]:
                    paragraphs.append([])
            nearest = next((p for p in reversed(paragraphs) if p), [])
            purpose = _purpose([inline.group(1)]) if inline else _purpose(nearest)
            required = next((c.strip(" -#") for c in comment if "REQUIRED" in c), "")
            out.setdefault(name.group(1), {"section": section, "purpose": purpose,
                                           "required_when": _purpose([required]) if required else ""})
            block_names = True
            continue
        if not line.strip():
            comment, block_names = [], False
            continue
        if line.lstrip().startswith("#"):
            if block_names:                 # a new comment after a run of names starts a new block
                comment, block_names = [], False
            comment.append(line.lstrip()[1:])
    return out


_FLAG_HEADING = re.compile(r"^#{2,4}\s+(.*)$")
_BACKTICKED = re.compile(r"`((?:JARVIS|NERVA)_[A-Z0-9_]+)`")
_CODE_REF = re.compile(r"\(?`?[\w./-]+\.(?:py|tsx?|md|json|ya?ml):\d+(?:-\d+)?`?\)?")


def _clean_markdown(text: str) -> str:
    text = _CODE_REF.sub("", text)
    text = re.sub(r"\*\*|`", "", text)
    text = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", text)
    text = re.sub(r"\s+([,.;:])", r"\1", text)
    return re.sub(r"\s+", " ", text).strip()


def _scan_flags(root: Path) -> dict[str, dict]:
    """``{<X>: {"purpose", "doc"}}`` from ``docs/FLAGS.md``: a heading that names variables
    gives each the first paragraph under it; a table row that starts with one gives it the
    row's second cell."""
    try:
        lines = (root / "docs" / "FLAGS.md").read_text(encoding="utf-8").splitlines()
    except OSError:
        return {}
    out: dict[str, dict] = {}
    i = 0
    while i < len(lines):
        line = lines[i]
        heading = _FLAG_HEADING.match(line)
        if heading:
            names = [_HUB.match(n).group(1) for n in _BACKTICKED.findall(heading.group(1))]
            j, para = i + 1, []
            while j < len(lines) and not lines[j].strip():
                j += 1
            while True:
                para = []
                while j < len(lines) and lines[j].strip() and not _FLAG_HEADING.match(lines[j]):
                    para.append(lines[j])
                    j += 1
                if not (para and para[0].lstrip().startswith("**Default")):
                    break
                while j < len(lines) and not lines[j].strip():    # a defaults line: take the next paragraph
                    j += 1
            purpose = _purpose([_clean_markdown(" ".join(para))])
            for suffix in names:
                if purpose:
                    out.setdefault(suffix, {"purpose": purpose, "doc": "docs/FLAGS.md"})
        elif line.startswith("| `"):
            cells = [c.strip() for c in line.strip().strip("|").split("|")]
            first = _BACKTICKED.findall(cells[0]) if cells else []
            if len(first) == 1 and len(cells) > 1:
                purpose = _purpose([_clean_markdown(cells[1])])
                if purpose:
                    out.setdefault(_HUB.match(first[0]).group(1), {"purpose": purpose, "doc": "docs/FLAGS.md"})
        i += 1
    return out


def build(root: Path = REPO) -> dict:
    from agents.core import env_alias, env_config, env_provenance

    scanned = _scan_sources(root)
    example = _scan_example(root)
    flags = _scan_flags(root)
    entries: dict[str, dict] = {}

    def described(*names: str) -> dict:
        for candidate in names:
            if candidate in example:
                return example[candidate]
        return {"section": "", "purpose": "", "required_when": ""}

    for suffix in sorted(env_config.HUB_ENV_SUFFIXES):
        preferred, deprecated = env_config.PREFERRED_PREFIX + suffix, env_config.DEPRECATED_PREFIX + suffix
        info = scanned.get(suffix)
        kind = ("credential" if suffix in env_alias.CREDENTIALS else
                "path" if suffix in env_alias.PATH_TYPED else
                info["type"] if info else "text")
        default = info["default"] if info else None
        if kind == "credential":
            default = None                  # never a value, not even a shipped one
        doc = dict(described(preferred, deprecated), doc=".env.example")
        if not doc["purpose"]:
            documented = flags.get(suffix)
            doc.update(documented if documented else {"doc": ""})
        elif suffix in flags:
            doc["doc"] = ".env.example, docs/FLAGS.md"
        if suffix in PURPOSES:              # a reviewed sentence beats an extracted one
            doc.update(purpose=PURPOSES[suffix], doc=doc["doc"] or "scripts/gen_env_registry.py")
        entries[preferred] = {"aliases": [deprecated], "namespace": "hub", "type": kind,
                              "default": default, "default_varies": bool(info and info["varies"]),
                              **doc}
    hub_family_prefixes = tuple(
        prefix + family
        for prefix in (env_config.PREFERRED_PREFIX, env_config.DEPRECATED_PREFIX)
        for family in env_config.HUB_ENV_FAMILIES
    )
    for name in sorted(example):
        if name in entries or env_config.other_spelling(name) is not None or name.startswith(hub_family_prefixes):
            continue                         # a hub name: listed above under its preferred spelling
        doc = dict(example[name], doc=".env.example")
        secret = env_provenance.masked(name)          # the same name test the env views mask by
        entries[name] = {"aliases": [], "namespace": "other", "type": "credential" if secret else "text",
                         "default": None, "default_varies": False, **doc}
    families = [env_config.PREFERRED_PREFIX + family + "*" for family in env_config.HUB_ENV_FAMILIES]
    return {"schema": 1,
            "generated_by": "scripts/gen_env_registry.py",
            "families": families,
            "entries": entries}


def render(doc: dict) -> str:
    return json.dumps(doc, indent=1, ensure_ascii=False, sort_keys=False) + "\n"


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--check", action="store_true", help="exit 1 when the committed file is stale")
    ns = parser.parse_args(argv)
    text = render(build())
    if ns.check:
        current = OUT.read_text(encoding="utf-8") if OUT.exists() else ""
        if current != text:
            print(f"{OUT.relative_to(REPO)} is stale: run python scripts/gen_env_registry.py", file=sys.stderr)
            return 1
        return 0
    OUT.write_text(text, encoding="utf-8", newline="\n")
    print(f"wrote {OUT.relative_to(REPO)} ({len(json.loads(text)['entries'])} variables)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
