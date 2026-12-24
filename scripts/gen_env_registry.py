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
  the first sentences), and whether that comment calls it REQUIRED for some setup; else
  ``docs/FLAGS.md``. A cloud provider key's purpose comes from ``hermes_provider_table``
  (the providers that read it), and a reviewed sentence in ``PURPOSES`` / ``OTHER_PURPOSES``
  wins over both. Every variable needs a purpose of its own, but extraction cannot tell a
  comment written for several names, a list of values or a side note from a sentence about
  the name under it, and ``tests/test_h264_env_registry.py`` checks heuristics only (no
  shared purpose, at least four words, no opening with another variable's name): read a new
  name's purpose and give it a reviewed sentence when it is not about that name.

Values are never read. ``--check`` exits 1 when the file on disk is not what this script
would write (``tests/test_h264_env_registry.py`` runs the same comparison).
"""

from __future__ import annotations

import argparse
import ast
import json
import re
import sys
import unicodedata
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

OUT = REPO / "agents" / "core" / "env_registry.json"
GETTERS = {"env_flag": "flag", "env_str": "text", "env_list": "list", "env_int": "int",
           "env_float": "float", "env_json_object": "json", "env_int_map": "int_map"}
_GETTER = re.compile("|".join(GETTERS))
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
    "HOST_ID": "Name this hub owns chat rooms under, in place of the machine name and the selected profile.",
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
    "TASK_MEDIATION": "Whether a queued task needs a signed record to run: 'off' (default), 'hold' or 'enforce'; "
                      "'enforce' needs NERVA_ACTION_KERNEL=1. `nerva doctor` says whether it would work.",
    "TERMINAL_CHECKPOINTS": "Capture H011 file checkpoints around governed local terminal commands.",
    "TERMINAL_TARGETS": "Arms the gated terminal_run tool: after an approval, a command runs on a docker target, on "
                        "the local host when NERVA_TERMINAL_LOCAL_HOST is on, or on an SSH target when "
                        "NERVA_TERMINAL_SSH_HOST is on; the local host and SSH also need the Action Kernel "
                        "(default off).",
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
    # H264: variables whose only documentation was a comment shared by a block of names (or a
    # docs paragraph about another variable); each sentence was read against its reader.
    "A2A_ENABLED": "Expose the Agent-to-Agent surface (/.well-known/agent-card and POST /api/a2a/task); "
                   "inbound tasks land in an approval inbox and never auto-execute.",
    "A2A_KEY": "Secret that HMAC-signs the hub's advertised A2A Agent Card; without it the card is advisory.",
    "ACP_PERMISSION_TIMEOUT": "Seconds an ACP editor has to answer one permission request (default 300); "
                              "no answer rejects the approval card.",
    "AUTO_DEEP": "Complexity-based escalation: heavy requests (long context or reasoning cues) go to the deep "
                 "model slot; 0 keeps every request on the fast model.",
    "AUX_ACQUISITION_CAPABILITY_MODEL": "Local model for governed capability generation in acquisition (unset: "
                                        "the active local model); captured once for both JSON attempts.",
    "AUX_ACQUISITION_DRAFT_MODEL": "Local model that drafts grounded acquisition plans (unset: the active local "
                                   "model); captured once for both JSON attempts.",
    "AUX_COMPRESSION_MODEL": "Local model that writes the context-compression summary (unset: the active local "
                             "model, then qwen3:7b).",
    "AUX_ONESHOT_MODEL": "Local model for run_oneshot side calls such as /btw and the plugin LLM facade (unset: "
                         "the active local model, then qwen3:7b).",
    "AUX_QUERY_REWRITE_MODEL": "Local model that rewrites recall queries (unset: the active local model, then "
                               "qwen3:7b).",
    "AUX_REVIEW_MODEL": "Local model for the background or on-demand conversation review (unset: the active local "
                        "model, then the default model of the agents).",
    "AUX_SESSION_TITLE_MODEL": "Local model that generates session titles (unset: a dedicated qwen3:7b; an "
                               "unavailable model keeps the instant title).",
    "BACKUP_KEY": "Key that encrypts backups and the pre-forget archive (else NERVA_SECRET_KEY, else a key "
                  "generated under NERVA_KEY_DIR, outside the data root).",
    "BACKUP_MAX_BYTES": "Archive-bomb cap: the most uncompressed bytes a backup may unpack during a verify drill or "
                        "restore (default 64 GiB).",
    "CALL_LIVE": "Live phone-call rail: approved calls are really dialled through Twilio or Telnyx within the "
                 "interrupt budget (needs NERVA_CALL_CONFIG); off, a Null client defers them.",
    "CHANNEL_OPEN": "Acknowledge an open chat bot (pairing off, no allowlist) so the hub starts anyway, with a "
                    "[SECURITY] line in the boot log.",
    "CHANNEL_PAIRING": "Inbound pairing (default on): a sender the bot does not know is held until you pair them; "
                       "0 admits every sender.",
    "DEEP_MODEL": "Model name of the deep slot that heavy requests escalate to (NERVA_ROLE_DEEP_MODEL wins when "
                  "set).",
    "EVAL_LIVE": "Also run the golden eval suite through your real local backend in the companion eval gate; it "
                 "fails closed if the lane cannot run.",
    "EVAL_LIVE_MIN_SCORE": "Mean score a live eval run needs to pass, from 0 to 1 (default 0.5).",
    "EVAL_LIVE_MODEL": "Model id the live eval lane runs (no default on purpose: the recorded baseline is per "
                       "model).",
    "FILE_MAX_BYTES": "Largest file in bytes the file tools read or write (default 2000000, minimum 1).",
    "FILE_ROOTS": "Comma-separated absolute roots the file tools may touch (default <data root>/workspace); a root "
                  "that overlaps the Workspace's company data is dropped.",
    "FILE_TOOLS": "Register the file tools: file_read, file_list and file_search inside NERVA_FILE_ROOTS, plus "
                  "approval-gated file_write and file_delete (default off).",
    "FORGET_ARCHIVE_KEEP": "How many encrypted 'forget me' archives are kept (default 1, the newest; 0 keeps "
                           "none).",
    "MCP_HTTP_CLIENT": "Let MCP servers configured with transport streamable-http connect over HTTP (default off: "
                       "connect refuses them); unsetting it revokes a saved HTTP server at its next call.",
    "MCP_STDIO_ENV_BASELINE": "Hand stdio MCP servers only a baseline of host variables (plus "
                              "NERVA_MCP_STDIO_ALLOWED_ENV and the server's own env), never the hub's API keys, "
                              "tokens or proxies (default on; 0 hands them the full environment).",
    "KEY_DIR": "Directory for generated keys such as the backup key and the Workspace audit key; keep it outside "
               "the data root (default ~/.config/jarvis).",
    "NOUS_CLIENT_ID": "Registered public OAuth client ID for Nous account login (nerva auth nous login); no Nerva "
                      "client registration is assumed.",
    "NOUS_PORTAL_URL": "Nous Portal address for account login (default https://portal.nousresearch.com).",
    "OS_ALLOW_HARDLINKS": "Index vault files that have more than one hard link in the /os interface (off by "
                          "default; useful for folders synced by Google Drive).",
    "OS_INBOX_SUBDIR": "Vault folder that receives notes captured in the /os interface (wins over "
                       "NERVA_OS_VAULT_INBOX; default '08 Inbox').",
    "OS_INDEX_DB": "SQLite file of the /os vault index (in the hub, default <data root>/vault_os_index.sqlite).",
    "OS_MASK_VAULT_PATH": "Hide the vault's and the checkout's absolute paths in /os answers (only a folder name "
                          "is shown).",
    "OS_PROJECT_INDEX": "Read project records from the vault's compact project index in the /os interface "
                        "(default off).",
    "OS_PROJECT_INDEX_PATH": "Vault-relative path of the compact project index (default Projects/index.json).",
    "OS_PROJECT_INDEX_SCHEMA": "Schema id the vault's project index must declare (default project-index/v1).",
    "OS_PROJECT_REGISTER_DIR": "Vault-relative folder of the project register notes (default Projects/Register).",
    "OS_VAULT_EXCLUDE": "Semicolon-separated vault-relative folders the /os index leaves out.",
    "OS_VAULT_INCLUDE": "Semicolon-separated vault-relative folders the /os index is limited to (empty: the whole "
                        "vault).",
    "OS_VAULT_MAP_PATH": "Vault-relative path of an optional JSON map that places notes in /os galaxy zones; it "
                         "must declare NERVA_OS_VAULT_MAP_SCHEMA.",
    "OS_VAULT_MAP_SCHEMA": "Schema id the /os vault map must declare; a map with any other schema is refused.",
    "OS_VAULT_PATH": "Obsidian or Markdown vault the /os interface indexes (unset: auto-detected); setting it also "
                     "counts as a configured second-brain source.",
    "REQUIRE_REVIEWED_SKILLS": "Install only marketplace skills moderated to 'approved' (publish, then pending, "
                               "then your approval).",
    "REQUIRE_SIGNED_SKILLS": "Refuse installing or loading an unsigned or tampered skill package; without "
                             "NERVA_SKILL_SIGNING_KEY the gate fails closed.",
    "RESTART_PREDECESSOR_WAIT_SECONDS": "Seconds a self-restart's successor waits for the old hub process to exit "
                                        "in an interactive Windows session (default 60).",
    "SKILL_SIGNING_KEY": "HMAC key for skill package signatures (without it a signature is a plain content hash); "
                         "keep it off the published machine.",
    "SMART_APPROVALS": "Smart guardian for terminal_run tasks (default off): the approval judge may approve one "
                       "exact operation; DENY or ESCALATE keeps the owner's card.",
    "SMART_APPROVAL_DENY": "JSON list of terminal command globs that are always denied, even with smart approvals "
                           "off; a malformed list refuses execution.",
    "SMART_APPROVAL_POLICY": "Owner-written review rules (free text, at most 4 KB) added to the smart guardian's "
                             "prompt as trusted rules; never supplied by a task or a model.",
    "SOCIAL_LIVE": "Live social rail: approved posts, replies and DMs on X are really sent (needs the x_api_token "
                   "secret); off, a Null client defers them.",
    "TERMINAL_LOCAL_HOST": "Make the local host a terminal_run target: argv-only, working directory jailed to "
                           "NERVA_TERMINAL_LOCAL_ROOTS, output capped, killed on timeout (default off).",
    "TERMINAL_LOCAL_ROOTS": "Directories the local-host terminal target may use as its working directory "
                            "(default <data root>/workspace); absolute paths in an approved command are not jailed.",
    "TERMINAL_TIMEOUT_S": "Default timeout in seconds of a terminal_run command on the local host or an SSH target "
                          "(60, capped at 600).",
    "VIDEO_PROVIDER": "Video provider of the video_generate tool (for example fal), normally set by the HUD's "
                      "consented choice; off until chosen and its key is set.",
    "VOICE_COMMANDS": "Let the TTS/STT command provider a human approved under Settings, Voice, Command providers "
                      "run (argv only, never a shell).",
    "VOICE_COMMAND_TIMEOUT_S": "Timeout in seconds for an approved voice command provider, clamped to 1-600 "
                               "(defaults: 30 s TTS, 120 s STT).",
    "WRITEBACK_LIVE": "Live write-back rail: an approved writeback.* task really writes to Notion, GitHub, "
                      "Calendar and the other connectors; off, a Null client defers it.",
    # H264 review: the extracted text was a value or a list of values, a table label, a side
    # note, a pointer ("see below") or a comment written for several names; each sentence was
    # read against its reader. tests/test_h264_env_registry.py keeps them.
    "ACTION_KERNEL": "The Action Kernel (default off): privileged actions cross kernel.authorize, and a GRANT lets "
                     "a broker task run instead of waiting in your decision inbox (money, taint and owner floors "
                     "still ask).",
    "AUX_SOUL_DESCRIPTION_MODEL": "Local model that proposes an assistant's one-line description from its SOUL "
                                  "persona (unset: the active local model, then qwen3:7b); never a cloud call.",
    "BACKUP_MAX_MEMBERS": "Archive-bomb cap: the most members (files and folders) a backup may hold when a verify "
                          "drill or restore unpacks it (default 1000000).",
    "DRIVE_AI_DEST": "Local folder the personal Drive import writes into (default <data root>/drive_ai); keep it "
                     "out of git.",
    "DRIVE_AI_FLAGS": "Flags the personal Drive import passes to rclone, space-separated; set, they replace the "
                      "defaults --fast-list --drive-acknowledge-abuse.",
    "DRIVE_AI_INDEX": "After the Drive import a hub start runs, also index the imported files into memory (default "
                      "on; 0 imports the files only).",
    "DRIVE_AI_MODE": "How the personal Drive import runs rclone: copy (the default, never deletes) or sync (a "
                     "mirror that deletes local files the Drive folder no longer has); any other value means copy.",
    "DRIVE_AI_REMOTE": "The rclone remote:folder the personal Drive import copies from (for example gdrive:AI; "
                       "empty turns the import off); the Drive sign-in stays in your own rclone.conf.",
    "DRIVE_AI_SYNC": "Run the personal Drive import in the background at every hub start (default off; needs "
                     "NERVA_DRIVE_AI_REMOTE and rclone on PATH).",
    "EVAL_LIVE_URL": "OpenAI-compatible base URL the live eval lane sends chat completions to (default "
                     "http://127.0.0.1:1234/v1, LM Studio; Ollama is http://127.0.0.1:11434/v1).",
    "FORGET_ARCHIVE_DIR": "Folder for the encrypted 'forget me' archives and a permanent delete's session backups "
                          "(default: a folder beside the data root, never inside it).",
    "HARDENED": "Hardened preset for design-partner boxes (default off): forces strict egress and plugin "
                "least-privilege, keeps mutating MCP tools off, defaults guardrails to REDACT and refuses to start "
                "without NERVA_AUDIT_KEY.",
    "NOUS_INFERENCE_BASE_URL": "Nous inference address that replaces the one your Nous account names (an invalid "
                               "URL is refused as a configuration error).",
    "PROVIDER_PLUGINS": "Signed model-provider package installation (default off): on, the owner may stage, review, "
                        "promote or revoke a signed provider package (promotion also needs the Action Kernel); off, "
                        "every lifecycle call is refused.",
    "VIDEO_ANALYSIS": "Register the video_analyze tool (default off): each run needs owner approval and signed task "
                      "mediation (NERVA_TASK_MEDIATION=enforce); remote video models also need role opt-in, per-call "
                      "allow_remote and the Video analysis consent.",
}

#: Full name → a reviewed one-line purpose for the names outside the hub's namespace that
#: ``.env.example`` asks for, where its comment covers a block of names rather than each.
OTHER_PURPOSES = {
    "ANTHROPIC_API_KEY": "Anthropic API key: Claude for heavy agents in the hybrid router (unset, they fall back) "
                         "and the Anthropic provider profile.",
    "APPLE_HEALTH_BRIDGE_URL": "Address of the Apple Health bridge on your LAN that the health plugin reads.",
    "BRAVE_SEARCH_API_KEY": "Brave Search API key: adds Brave as a web search backend adopted from Hermes (free "
                            "tier 2,000 queries a month); off until set.",
    "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "Stops Claude Code's non-essential traffic when it runs here as a "
                                                "local coding agent; the hub does not read it.",
    "DEEPINFRA_API_KEY": "DeepInfra API key for its vision role, video generation and provider profile; the ambient "
                         "key is sent only to https://api.deepinfra.com.",
    "DEEPINFRA_BASE_URL": "Custom DeepInfra API address; a vision role on it needs NERVA_ROLE_VISION_KEY (the "
                          "ambient DeepInfra key is not sent there).",
    "DISABLE_TELEMETRY": "Generic telemetry opt-out honoured by local coding-agent harnesses; the hub does not "
                         "read it.",
    "EMBED_BACKEND": "Engine that turns text into recall vectors: lmstudio (the default; LM Studio /v1/embeddings "
                     "at EMBED_BASE_URL) or ollama (a dedicated Ollama embedding model).",
    "EMBED_BASE_URL": "Address of the embedding server for recall (default http://localhost:1234, LM Studio).",
    "EMBED_MODEL": "Embedding model that turns text into recall vectors (keep its output at 768 dimensions or set "
                   "VECTOR_DIMENSION).",
    "EXA_API_KEY": "Exa API key: adds Exa as a web search backend adopted from Hermes; off until set.",
    "FAL_KEY": "FAL API key for the video_generate tool, used once FAL is the chosen video provider.",
    "GMAIL_ACCESS_TOKEN": "OAuth 2.0 access token for Gmail, used at start instead of the Google sign-in; it is not "  # nosec B105
                          "renewed, so leave it empty and sign in from the Integrations page.",
    "GOOGLE_CALENDAR_TOKEN": "OAuth 2.0 access token for Google Calendar, used at start instead of the Google "  # nosec B105
                             "sign-in; it is not renewed, so leave it empty and sign in from the Integrations page.",
    "GOOGLE_CLIENT_ID": "OAuth 2.0 client ID of your Google Cloud project, used to authorize and refresh Gmail and "
                        "Calendar access.",
    "GOOGLE_CLIENT_SECRET": "OAuth 2.0 client secret of your Google Cloud project, paired with GOOGLE_CLIENT_ID.",  # nosec B105
    "HOMEBRIDGE_TOKEN": "API token for the Homebridge server at HOMEBRIDGE_URL.",  # nosec B105
    "HOMEBRIDGE_URL": "Address of the Homebridge server on your LAN that the home-control plugin talks to.",
    "KNOWLEDGE_GRAPH_BACKEND": "Knowledge graph store: memory (in-process, the default) or neo4j (the server at "
                               "NEO4J_URL).",
    "NEO4J_PASSWORD": "Password of the Neo4j user NEO4J_USER for the knowledge graph.",  # nosec B105
    "NEO4J_URL": "Address of the Neo4j server the knowledge graph uses when KNOWLEDGE_GRAPH_BACKEND=neo4j (point "
                 "it at a database Nerva owns).",
    "NEO4J_USER": "User name the knowledge graph signs in to Neo4j with.",
    "NERVA_AI_KB_FTS_DB": "Path of the AI knowledge-base FTS5 database the second-brain search reads read-only.",
    "NERVA_AUTO_BUILD_VAULT_INDEX": "Rebuild the verified vault full-text database with the external builder when "
                                    "the vault changes (default off).",
    "NERVA_AUTOSTART_MEMORY_COPILOT": "Start the local memory copilot when it is not running (only for the URL "
                                      "http://127.0.0.1:8765 or localhost:8765).",
    "NERVA_MEMORY_COPILOT_SCRIPT": "Path to the memory_copilot_server.py that autostart launches (default: next to "
                                   "NERVA_SECOND_BRAIN_MCP_SCRIPT).",
    "NERVA_MEMORY_COPILOT_SERVICE": "Service name the memory copilot must report on /api/health before the hub "
                                    "counts it as connected.",
    "NERVA_MEMORY_COPILOT_TOKEN": "Bearer token for the local memory copilot; when set, the copilot must report "  # nosec B105
                                  "that it enforces auth.",
    "NERVA_MEMORY_COPILOT_URL": "Loopback address (http://127.0.0.1:<port>) of the local read-only memory "
                                "copilot; any other address is refused.",
    "NERVA_SECOND_BRAIN_MCP_SCRIPT": "Path to the local memory_mcp_server.py the second-brain search runs (any "
                                     "other file name is refused).",
    "NERVA_SECOND_BRAIN_PYTHON": "Python interpreter for the second-brain scripts and the vault index builder "
                                 "(default: the hub's own).",
    "NERVA_VAULT_BUILD_SOURCE_DIRS": "Semicolon-separated vault-relative folders the vault index watches as the "
                                     "external builder's sources.",
    "NERVA_VAULT_BUILDER_ROOT_SETTING": "Setting name through which the external vault builder receives the vault "
                                        "root (default VAULT_ROOT).",
    "NERVA_VAULT_FTS_BUILD_SCRIPT": "Path to the external builder that writes the verified vault full-text "
                                    "database (nothing is built without it).",
    "NERVA_VAULT_FTS_DB": "Path of an external vault full-text database; the hub only reports it as configured "
                          "and never searches it.",
    "NERVA_VAULT_NODE": "Node.js executable that runs NERVA_VAULT_PROJECTS_SCRIPT before a vault index build.",
    "NERVA_VAULT_PROJECTS_SCRIPT": "Path to the external project-index generator run with NERVA_VAULT_NODE before "
                                   "a vault index build.",
    "OPENAI_API_KEY": "OpenAI API key for the OpenAI provider profiles and the hybrid router's OpenAI Responses "
                      "route.",
    "PARALLEL_API_KEY": "Parallel API key: adds Parallel as a web search backend adopted from Hermes; off until "
                        "set.",
    "QDRANT_URL": "Address of the Qdrant service used when the vector backend is qdrant (default "
                  "http://localhost:6333).",
    "SEARXNG_URL": "Address of a SearXNG instance for web search (self-hosted keeps queries on the LAN).",
    "SPOTIFY_ACCESS_TOKEN": "Spotify OAuth access token (else the one stored by the Spotify sign-in).",  # nosec B105
    "SPOTIFY_CLIENT_ID": "Client ID of your Spotify Developer app.",
    "SPOTIFY_CLIENT_SECRET": "Client secret of your Spotify Developer app.",  # nosec B105
    "SPOTIFY_REFRESH_TOKEN": "Spotify OAuth refresh token that renews the access token (else the stored one).",  # nosec B105
    "SUPERPOWERS_DISABLE_TELEMETRY": "Turns off telemetry of the Superpowers methodology plugin in local "
                                     "coding-agent harnesses; the hub does not read it.",
    "TAVILY_API_KEY": "Tavily API key: web search through Tavily instead of the DuckDuckGo fallback.",
    "TELEGRAM_ALLOWED_CHAT_IDS": "Groups the Telegram bot answers in: comma-separated chat ids, or "
                                 "chat_id:thread_id for one forum topic (empty: any group it is in).",
    "TELEGRAM_GROUP_ALLOWED_USER_IDS": "People the Telegram bot hears in groups: comma-separated user ids. "
                                       "Each still has to be paired or allowlisted (empty: every admitted "
                                       "sender).",
    "TELEGRAM_GROUP_OBSERVE": "Record unaddressed messages in allowed Telegram groups as context without "
                              "answering (1), or drop them (0).",
    "TELEGRAM_GROUP_REQUIRE_MENTION": "In a Telegram group, answer only when @mentioned or replied to (1, the "
                                      "default).",
    "VECTOR_BACKEND": "Search-memory vector store when memory.vector_backend is environment: memory, sqlite, off "
                      "or qdrant (restart after a change).",
}


def _provider_purpose(providers: list[str]) -> str:
    """The purpose of a cloud provider key, from ``hermes_provider_table`` (which providers read it)."""
    which = ("profiles " if len(providers) > 1 else "profile ") + ", ".join(providers)
    return (f"Cloud model provider key read by the Hermes provider {which}; such a provider stays off until a "
            "key is set and it is chosen with llm.compatible_provider.")


def _scan_sources(root: Path) -> dict[str, dict]:
    """``{<X>: {"type", "default", "sites"}}`` from the typed getter calls."""
    found: dict[str, dict] = {}
    files = [*sorted((root / "agents").rglob("*.py")), *sorted((root / "scripts").rglob("*.py")), root / "serve.py"]
    for path in files:
        if "vendor" in path.parts or not path.is_file():
            continue
        try:
            text = path.read_text(encoding="utf-8")
            # Python compares identifiers after NFKC, so a getter that is called is spelled in
            # the normalized text; a file without one has nothing to walk.
            if not _GETTER.search(text if text.isascii() else unicodedata.normalize("NFKC", text)):
                continue
            tree = ast.parse(text)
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
_TABLE_RULE = re.compile(r"^\|(?:\s*:?-{3,}:?\s*\|)+\s*$")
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
    gives the first of them the first paragraph under it (under a heading that names several,
    that paragraph is about the first, never a sentence about each: the others are listed as
    documented there, with no purpose); a table row that starts with one gives it the row's
    first cell after the name whose column is not the default."""
    try:
        lines = (root / "docs" / "FLAGS.md").read_text(encoding="utf-8").splitlines()
    except OSError:
        return {}
    out: dict[str, dict] = {}
    header: list[str] = []

    def note(suffix: str, purpose: str) -> None:
        if purpose and not out.get(suffix, {}).get("purpose"):
            out[suffix] = {"purpose": purpose, "doc": "docs/FLAGS.md"}
        else:
            out.setdefault(suffix, {"purpose": "", "doc": "docs/FLAGS.md"})

    i = 0
    while i < len(lines):
        line = lines[i]
        heading = _FLAG_HEADING.match(line)
        if heading:
            names = list(dict.fromkeys(_HUB.match(n).group(1) for n in _BACKTICKED.findall(heading.group(1))))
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
            for position, suffix in enumerate(names):
                note(suffix, purpose if position == 0 else "")
        elif line.startswith("|") and i + 1 < len(lines) and _TABLE_RULE.match(lines[i + 1].strip()):
            header = [c.strip().lower() for c in line.strip().strip("|").split("|")]
        elif line.startswith("| `"):
            cells = [c.strip() for c in line.strip().strip("|").split("|")]
            first = _BACKTICKED.findall(cells[0]) if cells else []
            # "| Variable | Default | What it changes |": the default is not what it is for
            column = next((k for k in range(1, len(cells)) if k >= len(header) or "default" not in header[k]), 0)
            if len(first) == 1 and column:
                purpose = _purpose([_clean_markdown(cells[column])])
                if purpose:
                    note(_HUB.match(first[0]).group(1), purpose)
        i += 1
    return out


def build(root: Path = REPO) -> dict:
    from agents.core import env_alias, env_config, env_provenance
    from agents.core.llm.hermes_provider_table import ADOPTED_MODEL_PROVIDERS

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
    readers: dict[str, list[str]] = {}               # a cloud provider key → the profiles that read it
    for provider, _directory, keys, display in ADOPTED_MODEL_PROVIDERS:
        label = f"{provider} ({display.replace('(', '').replace(')', '')})" if display else provider
        for key in keys:
            readers.setdefault(key, []).append(label)
    for name in sorted(example):
        if name in entries or env_config.other_spelling(name) is not None or name.startswith(hub_family_prefixes):
            continue                         # a hub name: listed above under its preferred spelling
        doc = dict(example[name], doc=".env.example")
        if name in readers:                  # measured from the provider table, not the id in a comment
            doc["purpose"] = _provider_purpose(readers[name])
        if name in OTHER_PURPOSES:           # a reviewed sentence beats an extracted one
            doc["purpose"] = OTHER_PURPOSES[name]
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
