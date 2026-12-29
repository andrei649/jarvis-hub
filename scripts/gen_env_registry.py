#!/usr/bin/env python3
"""H264 — generate ``agents/core/env_registry.json``, the declared environment surface.

Every variable the hub reads, measured rather than remembered:

* the names: ``env_config.HUB_ENV_SUFFIXES`` (kept equal to the source by
  ``tests/test_rb2_env_alias_inventory.py``), every other name ``.env.example`` tells the
  owner to set, every other name the code reads from the environment, every variable
  Nerva's own editor sets (``owner_config``) and every ``NERVA_`` name the start scripts,
  the installers, the container and the desktop app use. A name that is nobody's
  configuration of Nerva (``PATH``, a CI runner's) is on ``NOT_PUBLIC`` with the reason;
* the type and default: read from the typed getter calls in ``agents/``, ``scripts/`` and
  ``serve.py`` (``env_flag("JARVIS_X", False)`` is a flag that defaults off). Where the read
  shows neither, ``scripts/env_registry_reviewed.py`` declares them: a type, and a literal
  default or a sentence that says what happens without one. A declaration that does not fit
  the type and the fallback value of every read stops the generator;
* what it applies to: the reviewed area it belongs to (which part of Nerva, under which
  condition, on which systems, what has to restart); whether a running hub takes a change
  is measured from ``owner_config`` and whether a ``.env`` file can set it from
  ``env_provenance``;
* what it is for: the comment above the name in ``.env.example`` (its section heading and
  the first sentences), and whether that comment calls it REQUIRED for some setup; else
  ``docs/FLAGS.md``. A cloud provider key's purpose comes from ``hermes_provider_table``
  (the providers that read it), and a reviewed sentence in ``PURPOSES`` / ``OTHER_PURPOSES``
  wins over both. Every variable needs a purpose of its own, but extraction cannot tell a
  comment written for several names, a list of values or a side note from a sentence about
  the name under it, and ``tests/test_h264_env_registry.py`` checks heuristics only (no
  shared purpose, at least four words, no opening with another variable's name): read a new
  name's purpose and give it a reviewed sentence when it is not about that name.

A name with no type, no default, no area or no purpose stops the generator, which names it
(:class:`Undeclared`). Values are never read. ``--check`` exits 1 when the file on disk is not what this script
would write (``tests/test_h264_env_registry.py`` runs the same comparison).
"""

from __future__ import annotations

import argparse
import ast
import json
import re
import sys
import unicodedata
from functools import lru_cache
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from scripts import env_registry_reviewed as reviewed  # noqa: E402

OUT = REPO / "agents" / "core" / "env_registry.json"
GETTERS = {"env_flag": "flag", "env_str": "text", "env_list": "list", "env_int": "int",
           "env_float": "float", "env_json_object": "json", "env_int_map": "int_map"}
#: Calls that read one variable by name and show no type (``env_plain`` reads the hub's keys).
_PLAIN_READS = {"getenv", "get_env", "env_plain", "reference_in_env"}
#: A file without one of these reads no environment, so it is not parsed.
_READS_ENV = (*GETTERS, *sorted(_PLAIN_READS), "environ", "env.get(", "env.pop(", "env.setdefault(", "env[", "in env",
              '"NERVA_', "'NERVA_", '"JARVIS_', "'JARVIS_")
#: A variable name as the code writes it: capitals with an underscore, or one of these.
_NAME = re.compile(r"(?:[A-Z][A-Z0-9]*(?:_[A-Z0-9]+)+|PATH|PATHEXT|HOME|PREFIX|TERM|TMUX|TZ|STY|ZELLIJ|PUID|PGID|DISPLAY"
                   r"|WINDIR|SYSTEMROOT|APPDATA|LOCALAPPDATA|PROGRAMDATA|PROGRAMFILES|COLORTERM|COLORFGBG|PYTHONPATH"
                   r"|PYTHONUTF8|PYTHONHASHSEED|PYTHONIOENCODING)\Z")
#: The files outside Python that read the environment: start scripts, installers, the
#: container and the desktop app.
_LAUNCHERS = ("*.sh", "*.bat", "Dockerfile", "docker-compose*.yml", "deploy/**/*", "desktop/src-tauri/src/**/*.rs")
#: A quoted name that is taken for a variable wherever it stands. The three families are not in
#: ``HUB_ENV_SUFFIXES``, so a member read through a helper under its older spelling counts too.
_QUOTED_NAME = re.compile(r"(?:NERVA_[A-Z0-9_]*|JARVIS_(?:ROLE|VLM|TERMINAL_SSH)_[A-Z0-9_]*)[A-Z0-9]\Z")
_NERVA_TOKEN = re.compile(r"(?<![A-Za-z0-9_])NERVA_[A-Z0-9_]*[A-Z0-9](?![A-Za-z0-9_])")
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
    "SAFE_MODE": "Start without the skills, MCP servers, extensions, scheduled jobs and loosened settings you added, to"
                 " find out which one breaks.",
    "STRICT_EGRESS": "Strict egress (default on): outbound calls are limited to the egress allow-list; "
                     "NERVA_HARDENED forces it on.",
    "ACQUISITION_SANDBOX_IMAGE": "Container image, pinned by its sha256 digest, in which a candidate skill is run and "
                                 "judged before you see it.",
    "ALLOW_INSECURE_SIGNIN": "Allow owner sign-in cookies over plain HTTP on non-loopback development setups.",
    "ANALYTICS_MAX_EVENTS": "How many usage events the hub keeps on this machine; older ones are deleted, and 0 keeps them all.",
    "APP_ROOT": "Folder that holds Nerva's own program files, when it is not where the hub was started from.",
    "BACKUP_QUICK_KEEP": "How many of the automatic rollback points a restore takes are kept; a quick backup you made "
                         "yourself is never deleted.",
    "BINARY_ARTIFACTS": "Let a conversation keep binary files (images, archives) as artifacts, and let background jobs "
                        "send them.",
    "BROWSER_ALLOWED_DOMAINS": "The only sites the browser operator may open: comma-separated host names, at most 64.",
    "BROWSER_BROKER_ALLOW_LOOPBACK_HTTP": "Accept a file from the remote browser over plain HTTP when it comes from "
                                          "this machine (0 asks for https there too).",
    "BUDGET_MAX_DEPTH": "How deep sub-agents may start further sub-agents in one governed run.",
    "BUDGET_MAX_TOKENS": "How many model tokens one governed run may spend.",  # nosec B105 - what it is, not a value
    "BUDGET_MAX_WALL_SECONDS": "How many seconds one governed run may last.",
    "CALL_CONFIG": "JSON object that names the phone provider (Twilio or Telnyx) of outbound calls and the numbers it uses.",
    "CHANNEL_BACKFILL_MAX": "Most messages a channel reads back after the hub was away (at most 200; 0 reads none).",
    "CHANNEL_BACKFILL_WINDOW_S": "How many seconds back a channel looks for messages it missed while the hub was away "
                                 "(at most a day; 0 looks for none).",
    "CHANNEL_LATE_DELIVERY_S": "Seconds after which a message that reaches a running channel counts as late; a late "
                               "command is not run.",
    "CHANNEL_SEND_RATE": "Global outbound channel message cap per minute (0 or unset disables the cap).",
    "CHANNEL_SEND_RATES": "Per-channel outbound message rate map (for example telegram:20).",
    "CHAT_EDITOR": "`readline`: run `nerva chat -i` on GNU readline, or on what the system has, and not on its own line editor.",
    "CHAT_HISTORY": "Keep what you type in `nerva chat` in a history file for the arrow keys (off keeps no file).",
    "COMFYUI_CHECKPOINT": "File name of the ComfyUI checkpoint (.safetensors) that draws images on this machine.",
    "COMFYUI_CHECKPOINTS": "Further ComfyUI checkpoints you may pick from, comma-separated.",
    "COMFYUI_URL": "Address of the ComfyUI server on this machine; only 127.0.0.1 or ::1 is accepted.",
    "CONTAINER": "Your word on whether this is a container: a kind such as docker or podman, yes, or none; it replaces "
                 "what Nerva detects.",
    "CSP": "Content-Security-Policy header sent with the HUD in place of the built-in one.",
    "DESKTOP_HOST": "First of the two switches that let the desktop operator use this machine's own mouse, keyboard and windows.",
    "DESKTOP_ISOLATED": "Your statement that this desktop is a separate one (a virtual machine or a second session), "
                        "the second switch the desktop operator needs.",
    "DEVICE_ID": "Name of this device in device sync, and of this machine in chat rooms when NERVA_HOST_ID is not set.",
    "DEVICE_LABEL": "Name your other devices show for this one, up to 80 characters.",
    "DISABLE_CSP": "Send the HUD without a Content-Security-Policy header (while developing it only).",
    "E2E_SYNC": "Sync configuration and skills with your other devices, encrypted before they leave this one.",
    "E2E_SYNC_DIR": "Folder your devices share (a synced or network folder) through which the encrypted sync files travel.",
    "E2E_SYNC_KEY": "Key that encrypts what device sync sends; every device of yours holds the same one.",  # nosec B105 - what it is, not a value
    "ENV": "Name of the deployment, passed on to the scripts and skills Nerva runs; Nerva itself does not act on it.",
    "ENVIRONMENT_HINT": "Your own description of this machine (at most 2000 characters), given to the model as context,"
                        " never as instructions.",
    "EVAL_STORE": "Folder in which the companion eval gate records its live runs.",
    "EXEC_TEMP_DIR": "Folder in which the code Nerva runs for you gets its own working directories.",
    "FILE_BROWSER_DIRS": "Folders the HUD file browser may show, separated as in PATH (: or, on Windows, ;).",
    "FILE_BROWSER_MAX_BYTES": "Largest file in bytes the HUD file browser downloads or uploads (at most 1 GiB).",
    "FILE_WRITE_ROOTS": "Comma-separated folders file_write, file_patch and file_delete are limited to, while "
                        "NERVA_FILE_ROOTS stays readable.",
    "HERMES_BRIDGE_TOKEN": "One-time key with which the Hermes worker signs in to the hub that started it.",  # nosec B105 - what it is, not a value
    "HERMES_BRIDGE_URL": "Address at which the Hermes worker reaches the hub that started it.",
    "HERMES_GENERATION": "Number of the Hermes worker the hub started, so an older worker is refused.",
    "HOOKS": "Run the commands you approved for events such as before a tool or after a turn; 0 switches every hook off at once.",
    "HOOKS_MAX_TIMEOUT_S": "Most seconds any hook may take, whatever the hook itself asks for (never above 120).",
    "HOST_ID": "Name this hub owns chat rooms under, in place of the machine name and the selected profile.",
    "HUD": "Which interface / opens: v2, or v1 for the legacy one (both stay reachable at /v2 and /v1).",
    "INBOUND_BATCH_MAX_MS": "Longest time in milliseconds messages sent in quick succession are held to be read as one.",
    "INBOUND_BATCH_MS": "Pause in milliseconds after which messages sent in quick succession are read as one.",
    "LATEST_CI_COMMIT": "Commit scripts/status_sync.py writes as the last verified one, in place of the one it finds itself.",
    "LLM_WARMUP": "Load the local model while the hub starts, so the first answer does not wait for it.",
    "LM_STUDIO_API_KEY": "Key of the hub's LM Studio server (or the vLLM or llama.cpp server in its place), when it "
                         "asks for one. Sent only to NERVA_LM_STUDIO_URL, or without it to port 1234 of this computer.",
    "LM_STUDIO_URL": "Address of the LM Studio server; it wins over the llm.lm_studio_url setting.",
    "LOCAL_IMAGE_BACKENDS": "JSON object of further ComfyUI servers on this machine: a name of yours to its url and its"
                            " list of checkpoints (at most 8).",
    "LOCAL_IMAGE_DEFAULT_BACKEND": "Name of the local image server used when a request names none.",
    "LOCAL_IMAGE_GENERATION": "Let Nerva draw images with an image server on this machine.",
    "LOCAL_IMAGE_PROVIDERS": "JSON object of OpenAI-compatible image servers on this machine: a name of yours to its "
                             "protocol (openai_images), url and models.",
    "LOG_BACKUPS": "How many older log files are kept beside the current one.",
    "LOG_FILE": "File the hub writes its log to; it wins over the system.log_to_file setting.",
    "LOG_LEVEL": "How much the web server logs: critical, error, warning, info, debug or trace.",
    "LOG_MAX_MB": "Size in megabytes at which the log file is closed and a new one begun.",
    "LOG_REDACTION": "Mask keys, tokens and personal identifiers in every log line before it is written.",
    "LSP": "After a file is changed, ask the project's language server for errors and show them to the model.",
    "LSP_DISABLED": "Comma-separated language server IDs explicitly disabled on this host.",
    "LSP_IDLE_SECONDS": "Seconds without use after which a language server is stopped (at least 30).",
    "LSP_MEMORY_MB": "Memory in megabytes one language server may use (at least 256).",
    "LSP_REQUIRE_SANDBOX": "Start a language server only inside the system's sandbox (bubblewrap, sandbox-exec or an AppContainer); "
                           "elsewhere none starts until you set 0.",
    "LSP_TIMEOUT_SECONDS": "Seconds a language server may take to answer (at most 120).",
    "LSP_TOOLS_DIR": "Folder in which language servers you approved are installed (an absolute path).",
    "MACHINE_ID": "Your own name for this machine in place of its system id; only a keyed hash of it is ever shown.",
    "MANAGED": "Say that the package or service named here manages this installation (or just yes): Nerva then refuses "
               "to change its configuration.",
    "MANAGED_DIR": "Folder with the settings and variables an administrator pins (config.yaml and .env).",
    "MCP_MUTATING_TOOLS": "Let an MCP client that connects to Nerva also call the listed hub routes that change something.",
    "MCP_ROUTE_TOOLS": "Offer a fixed list of read-only hub routes as tools to the MCP clients that connect to Nerva.",
    "MEDIA_CATALOG": "Keep a searchable list of the images and videos Nerva made, with their prompts.",
    "MEDIA_DELIVERY_DIRS": "Further folders whose files may be sent through a chat channel, separated as in PATH (: or,"
                           " on Windows, ;).",
    "MEDIA_DELIVERY_MAX_BYTES": "Largest file in bytes sent through a chat channel (at most 50 MiB).",
    "MEDIA_DIRECTOR": "Give the model the tools that play media or speak on your devices, each behind an approval.",
    "MEDIA_DRIVERS": "Comma-separated players the media director may use: browser_tab (a TV or tablet that has /screen "
                     "open) and local_file (a trial without sound). An unknown name switches all of them off.",
    "MEDIA_PRESENCE_ROOM": "Room that presence:auto stands for when the media director picks where to play.",
    "MEDIA_ROOTS": "Folders whose files the media director may play, separated as in PATH (: or, on Windows, ;); one "
                   "bad entry closes them all.",
    "MEDIA_URL_ALLOWLIST": "Comma-separated sites the media director may stream from; one bad entry closes them all.",
    "MEMORY_DIR": "Older name of the data root, used when NERVA_HOME is not set.",
    "METRICS_ALLOW_ANY_HOST": "Answer /metrics whatever host name the request carries, for a Prometheus that reaches "
                              "the hub by another name.",
    "MIC_MUTED": "Tell the HUD's privacy indicator that this machine's microphone is off; it does not switch the "
                 "microphone off itself.",
    "MODEL_INFO": "Note which exact model file (version, quantization, hash) answered each traced turn.",
    "MODEL_MANAGER": "Let Nerva unload the local model used longest ago when a new one would not fit in the graphics memory.",
    "OIDC_CLIENT_ID": "The client you registered for this hub at the OpenID Connect provider the owner signs in with.",
    "OIDC_CLIENT_SECRET": "Secret of that client, when the provider gave it one.",  # nosec B105 - what it is, not a value
    "OIDC_ISSUER": "Address of the OpenID Connect provider the owner may sign in with from another device (https).",
    "OIDC_NAME": "Name of that provider on the sign-in screen (default: its host name).",
    "OIDC_OWNER": "The owner's account there: its subject or a verified e-mail address, comma-separated.",
    "OLLAMA_API_KEY": "Key of the hub's own Ollama server, when it asks for one. Sent only to NERVA_OLLAMA_URL, or "
                      "without it to port 11434 of this computer; the key of Ollama's cloud is OLLAMA_API_KEY.",
    "OLLAMA_URL": "Address of the Ollama server; it wins over the llm.ollama_url setting.",
    "OS_REPOSITORY_DOCS": "Show Nerva's own documentation beside your vault in the /os interface (0 shows the vault alone).",
    "OS_VAULT_INBOX": "Vault folder that receives notes captured in the /os interface, when NERVA_OS_INBOX_SUBDIR is not set.",
    "PASSIVE_CAPTURE": "Let the clipboard, browser and file surfaces you switch on feed redacted text into memory.",  # nosec B105 - what it is, not a value
    "PLAYWRIGHT_BROWSER": "Browser the operator drives; it runs with chromium and refuses the others.",
    "PLAYWRIGHT_DOWNLOAD_DIR": "Folder the browser operator saves downloads in; without one a download is refused.",
    "PLAYWRIGHT_HEADLESS": "Run the operator's browser without a window (0 shows it).",
    "PLUGIN_GRANTS": "Comma-separated plugin:agent pairs that may use a plugin that writes outside this machine "
                     "although least privilege is on.",
    "PLUGIN_LEAST_PRIVILEGE": "Stop a plugin that writes outside this machine from serving every agent: only named "
                              "agents and NERVA_PLUGIN_GRANTS keep it.",
    "PROFILE": "Name of the profile the hub runs as; each has its own data root and .env (1 to 32 lowercase letters, "
               "digits, - or _).",
    "PROVENANCE": "Record where each imported document came from, with its SHA-256, in a ledger that shows tampering.",
    "REALITY_HARNESS": "Let the reality harness run its cases against the real services you configured, keys and "
                       "network included.",
    "RESTORE_RUNTIME_WAIT_SECONDS": "Seconds a restore waits for the runtime coordinator to let go of the data.",
    "RESTORE_STAGE_TTL_HOURS": "Hours after which a prepared restore that was never applied is no longer accepted.",
    "ROOM_AWARE_VOICE": "Let a program of your own build the room voice server. Nerva's own port for room satellites is the "
                        "setting voice.wyoming_enabled.",
    "ROOM_FENCING_SECRET": "Key with which the machines of a shared room prove which of them owns it now.",  # nosec B105 - what it is, not a value
    "ROOM_PEERS": "Let chat rooms have members who live on another machine's hub.",
    "ROOM_PEERS_ALLOW_HTTP": "Reach the hubs of shared rooms over plain HTTP on your own network (otherwise https is required).",
    "ROOT_PATH": "Path under which a reverse proxy serves Nerva, for example /nerva.",
    "RUNTIME_CYCLE_SECONDS": "Seconds between two autonomy ticks of the runtime coordinator (at least 15).",
    "RUNTIME_FAKE_LLM": "Give the runtime coordinator a stand-in model with fixed answers, for its tests.",
    "RUNTIME_LOG": "File the runtime coordinator and its supervisor record their runs in, and the morning brief reads.",
    "RUNTIME_RESPAWN_DELAY": "Seconds the supervisor waits before it starts a stopped coordinator again; repeated "
                             "failures wait longer.",
    "RUNTIME_RESTORE_GRACE_SECONDS": "Seconds a prepared restore keeps the runtime coordinator stopped when nobody "
                                     "applies it (0: only while one is applied).",
    "RUNTIME_RESTORE_POLL": "Seconds between two looks of the runtime coordinator for a prepared restore.",
    "RUNTIME_STATE": "File the runtime coordinator keeps its current state in.",
    "SCANNER_EXTRA_PATTERNS": "JSON object of a name to a regular expression: your own secret formats, masked like the "
                              "built-in ones.",
    "SECRET_KEY": "Key or passphrase that encrypts the secret store; backups use it too when NERVA_BACKUP_KEY is not "
                  "set.",  # nosec B105 - what it is, not a value
    "SELF_RESTART": "Marks a hub that has just restarted itself, so it keeps telling the service manager it is alive "
                    "while it starts.",
    "SESSION_BACKUP_KEEP": "How many deleted conversations stay recoverable; deleting a further one drops the oldest.",
    "SHUTDOWN_TIMEOUT": "Seconds running requests get to finish when the hub stops.",
    "SKILL_ENVIRONMENTS": "Comma-separated environment tags to add to the ones Nerva detects (docker, wsl and the "
                          "like), for skills that ask for one.",
    "SKILL_HISTORY": "Keep every earlier version of a skill, so you can compare and go back.",
    "SOUL_MAX_CHARS": "How many characters of an agent's SOUL.md are given to the model.",
    "STT_BEAM_SIZE": "How many alternatives speech recognition weighs: more is slower and a little more accurate.",
    "STT_COMPUTE_TYPE": "Number format speech recognition computes in, for example int8, float16 or int8_float16 "
                        "(NVIDIA cards only).",
    "SUBAGENT_SPAWN_LOG": "Keep a record on disk of which sub-agent started which, for looking at later.",
    "SYSTEM_PROFILE": "How hard Nerva may use this machine: balanced, gaming, ai, multimedia, admin or headless.",
    "TASK_MAX_SECONDS": "Seconds one background task may run; 0 leaves it to the autonomy.task_max_seconds setting "
                        "(shipped as 1800).",
    "TASK_MEDIATION": "Whether a queued task needs a signed record to run: 'off' (default), 'hold' or 'enforce'; "
                      "'enforce' needs NERVA_ACTION_KERNEL=1. `nerva doctor` says whether it would work.",
    "TERMINAL_CHECKPOINTS": "Before an approved command that can delete or replace files runs here or on an SSH target, "
                            "save the files of its folder so its changes can be shown and undone.",
    "TERMINAL_TARGETS": "Arms the gated terminal_run tool: after an approval, a command runs on a docker target, on "
                        "the local host when NERVA_TERMINAL_LOCAL_HOST is on, or on an SSH target when "
                        "NERVA_TERMINAL_SSH_HOST is on; the local host and SSH also need the Action Kernel "
                        "(default off).",
    "TESTING": "Marks a run of Nerva's own tests: timers, watchers and downloads stay off.",
    "TRUSTED_PROXY": "Older on/off form of NERVA_TRUSTED_PROXIES: on believes a proxy on this machine; the list wins "
                     "when both are set.",
    "TZ": "Time zone (an IANA name such as Europe/Paris) in which the calendar skill reads and writes times.",
    "VRAM_RESERVE_MB": "Graphics memory in megabytes the model manager always leaves free.",
    "VRAM_TOTAL_MB": "Graphics memory of this machine in megabytes, when Nerva reads it wrong.",
    "WASM_PYTHON": "Python built for WebAssembly (a .wasm file) in which code runs isolated without Docker.",
    "WEB_BACKEND": "Search provider to use (searxng, tavily, brave, ddg or an adopted one), or auto for the first that "
                   "is set up.",
    "WEB_BLOCKED_DOMAINS": "Comma-separated domains excluded from web search and page extraction.",
    "WEB_PROVIDER_TIER": "Which search providers may be used: any, free or paid.",
    "WEB_RESCUE": "Whether a failed search may be tried once more with a second provider.",
    "WORKFLOW_PERSIST": "Keep workflow runs and the queue of waiting ones on disk, so they survive a restart.",
    # H264: variables whose only documentation was a comment shared by a block of names (or a
    # docs paragraph about another variable); each sentence was read against its reader.
    "A2A_ENABLED": "Expose the Agent-to-Agent surface (/.well-known/agent-card and POST /api/a2a/task); "
                   "inbound tasks land in an approval inbox and never auto-execute.",
    "A2A_HOST": "IP address at which other computers may reach the A2A routes; it counts only while a peer is "
                "allowed (unset: this computer only).",
    "A2A_PORT": "A port of its own for A2A that serves the agent card and the task route and nothing else (unset: "
                "the hub's port).",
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
    "NOUS_TOOL_GATEWAY_URL": "Address of the portal's tool gateway, for a portal other than the default one (default "
                             "https://firecrawl-gateway.nousresearch.com); used only for a web tool the owner turned on.",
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
    "SMART_APPROVALS": "Smart guardian for terminal commands (default off): the approval judge may approve one exact "
                       "operation; it can also deny it, and otherwise the owner's card stays.",
    "SMART_APPROVAL_DENY": "JSON list of terminal command globs that are always denied, even with smart approvals "
                           "off; a malformed list refuses execution.",
    "SMART_APPROVAL_POLICY": "Owner-written review rules (free text, at most 4 KB) added to the smart guardian's "
                             "prompt as trusted rules; never supplied by a task or a model.",
    "SMART_APPROVAL_TOOLS": "Which kinds of request the smart guardian may decide, as a comma-separated list: "
                            "terminal_run (the default), file_write, file_patch; any other name switches it off.",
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
    "FAULT_INJECT": "Let Nerva's own failure tests make network, disk and clock calls fail inside the test process.",
    "HERMES_ENABLED": "Run the pinned Hermes agent runtime beside the hub; installing it first takes python "
                      "scripts/hermes_runtime.py install.",
    "LMSTUDIO_CHAT_CONTROL": "Let a sentence in the chat load, unload or start a local model; 0 leaves only the buttons"
                             " in Settings.",
    "LMSTUDIO_CONTROL": "Let Nerva start the local model server and load or unload models (LM Studio through lms, "
                        "Ollama through ollama serve and its local API).",
    "MODEL_PULL": "Let the setup screen download a model with Ollama, after your approval.",
    "NOUS_ANTHROPIC_WIRE": "How Nous is asked for an anthropic/* model: chat, or native for the Messages format (auto "
                           "and anything else mean chat).",
    "ORACLE_WATCH": "Look at the watched GitHub repository every 30 seconds for commits of other coding sessions, pull "
                    "them and run the tests.",
    "PERMISSION_LEDGER": "Ask you the first time Nerva touches an app, site, input device, file folder or terminal "
                         "target, and remember the answer.",
    "PLAYWRIGHT_HOST": "Let the browser operator run on this machine, each changing step behind your approval.",
    "SMART_DENIAL_BREAKER_THRESHOLD": "After this many refusals in a row by the smart guardian your next turn carries a"
                                      " warning; 0 or less switches it off.",
    "UNIFIED_ACTION_API": "Arm the approved actions on your home, media and desktop (POST /api/actions).",
    "BROWSER_ALLOW_PRIVATE_URLS": "Let the browser operator open addresses on this machine and your own network, such "
                                  "as a router or a home device.",
    "COMPANY_MODE": "Let Nerva work on one goal you approved across turns and restarts until it is done or stopped.",
    "CORS_ORIGINS": "Comma-separated web sites whose pages may read the hub's answers from a signed-in browser, for "
                    "example a widget host.",
    "KEEP_AWAKE": "Keep the machine from going to sleep while a reply is being made.",
    "MCP_AUTOCONNECT": "Make every saved MCP server available from the start: one with a saved tool list starts at its "
                       "first use, the others in the background.",
    "RUNTIME_COORDINATOR": "Let the runtime coordinator run; 0 makes it exit at once, and its supervisor leaves it stopped.",
}

#: Full name → a reviewed one-line purpose for the names outside the hub's namespace that
#: ``.env.example`` asks for, where its comment covers a block of names rather than each.
OTHER_PURPOSES = {
    "ANTHROPIC_API_KEY": "Anthropic API key: Claude for heavy agents in the hybrid router (unset, they fall back) "
                         "and the Anthropic provider profile.",
    "APPLE_HEALTH_BRIDGE_URL": "Address of the Apple Health bridge on your LAN that the health plugin reads.",
    "BACKUP_DIR": "Folder the backup-data script in scripts/ keeps its backups in, for example on another drive.",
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
    "RAMP_ROUTER_API_KEY": "Ramp Router key: its models answer when you choose Ramp Router for chat; off until set.",
    "ROUTER_API_KEY": "Another name for RAMP_ROUTER_API_KEY, read when that one is not set.",
    "TOKENPLAN_API_KEY": "Tencent Cloud TokenPlan key: its models answer when you choose Tencent TokenPlan for chat; off "
                         "until set.",
    "PARALLEL_API_KEY": "Parallel API key: adds Parallel as a web search backend adopted from Hermes; off until "
                        "set.",
    "PARALLEL_SEARCH_MODE": "How Parallel searches: agentic, fast or one-shot (any other word means agentic).",
    "QDRANT_COLLECTION": "Collection of the Qdrant service that this profile keeps its search memory in, instead of "
                         "the one made for the profile.",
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
    "AUTONOMY_OWNER_CHAT_ID": "Telegram chat that receives approval cards and reports, and whose owner may answer them;"
                              " it wins over the setting.",
    "DEV_MODE": "Serve the routes meant for developing Nerva itself.",
    "ELEVENLABS_API_KEY": "ElevenLabs key: a voice set to ElevenLabs sends it the text to read aloud.",  # nosec B105 - what it is, not a value
    "ELEVENLABS_VOICE_ID": "ElevenLabs voice the standalone Jarvis OS app speaks with.",
    "EMBED_CACHE_DIR": "Folder that keeps the vectors of earlier recall questions, so the same question is not sent to "
                       "the embedding server again.",
    "FISH_AUDIO_API_KEY": "Fish Audio key: a voice set to Fish Audio sends it the text to read aloud.",  # nosec B105 - what it is, not a value
    "FISH_AUDIO_MODEL": "Fish Audio speech model to ask for.",
    "FISH_AUDIO_URL": "Address the text for Fish Audio is sent to.",
    "FISH_AUDIO_VOICE_ID": "Fish Audio voice to use when the agent's own voice names none.",
    "FORWARDED_ALLOW_IPS": "Peers whose forwarding headers the uvicorn server itself believes (comma-separated); "
                           "Nerva's own list is NERVA_TRUSTED_PROXIES.",
    "GEMINI_API_KEY": "Gemini API key: the hybrid router sends very long requests to Gemini when it is set.",  # nosec B105 - what it is, not a value
    "GH_TOKEN": "GitHub token the third-party maintenance scripts use when GITHUB_TOKEN is not set.",  # nosec B105 - what it is, not a value
    "GITHUB_TOKEN": "GitHub token the Oracle bridge and the third-party maintenance scripts ask GitHub with.",  # nosec B105 - what it is, not a value
    "KREA_API_KEY": "Krea key: used when you choose Krea for an image, which sends it the image prompt.",  # nosec B105 - what it is, not a value
    "MEMORY_EMBED_TURNS": "Also store every conversation turn as a vector, so memory search finds it.",
    "META_ADS_ACCESS_TOKEN": "Meta Ads access token with which the plugin reads your campaigns.",  # nosec B105 - what it is, not a value
    "META_ADS_ACCOUNT_ID": "Meta Ads account whose campaigns the plugin reads.",
    "N8N_API_KEY": "API key of your n8n server.",  # nosec B105 - what it is, not a value
    "N8N_BASE_URL": "Address of the n8n server whose workflows the plugin lists and starts.",
    "NERVA_BLENDER_EXECUTABLE": "Blender program that makes the preview of an attached .blend file.",
    "NERVA_CODEX_IMAGE_OAUTH_BASE_URL": "Address image prompts are sent to with the Codex sign-in.",
    "NERVA_CODEX_IMAGE_OAUTH_ENABLED": "Allow images through the Codex sign-in set in the environment; off also "
                                       "switches off one saved in Nerva.",
    "NERVA_CODEX_IMAGE_OAUTH_TOKEN": "Codex access token for images: used when you choose Codex for an image, which "
                                     "sends it the image prompt.",  # nosec B105 - what it is, not a value
    "NERVA_DESKTOP_BACKGROUND_THROTTLING": "What the system may do to the app's window in the background: disabled, "
                                           "throttle or suspend (to save battery).",
    "NERVA_DESKTOP_HUB": "Whether the desktop app may start the hub itself (spawn) or only waits for yours (external).",
    "NERVA_DESKTOP_HUB_DIR": "Nerva checkout from which the desktop app starts the hub (an absolute path).",
    "NERVA_DESKTOP_NOTIFICATIONS": "Show the desktop app's notifications; off silences them.",
    "NERVA_DESKTOP_QUICK_ENTRY": "Keyboard shortcut that opens the quick entry window anywhere, or off.",
    "NERVA_DIR": "Folder install.sh clones Nerva into.",
    "NERVA_GID": "Group id the container's files belong to on the host.",
    "NERVA_GODOT_EXECUTABLE": "Godot program the Godot MCP bridge runs.",
    "NERVA_HUB_URL": "Address of the hub the nerva command, the doctor and the MCP bridge talk to.",
    "NERVA_LANG": "Language of the desktop app's tray menu and notifications until the HUD says otherwise: ro for "
                  "Romanian, else English.",
    "NERVA_NO_BROWSER": "Start Nerva without opening a browser window; any value does it, 0 too.",
    "NERVA_PUBLIC_PROFILE": "Load the public set of agents and leave the private memory seeds out.",
    "NERVA_REPO_URL": "Git repository install.sh clones Nerva from.",
    "NERVA_SAVE_TRAJECTORIES": "Save every model turn whole (prompt, tool calls, results, reply) to a file under the "
                               "data root, for study.",
    "NERVA_SERVICE_WRAPPER": "Which service manager started the hub (nssm, launchd or task-scheduler), written by the service installer.",
    "NERVA_SKIN": "Colour skin of the terminal chat that agents/run.py opens and of nerva skin render, by its short name; it wins "
                  "over the saved one. nerva chat uses no skin.",
    "NERVA_SOURCE_REVISION": "Commit a benchmark or continuity report is about.",
    "NERVA_UID": "User id the container's files belong to on the host.",
    "NERVA_WORKSPACE": "Serve Nerva Workspace, the sign-in and API for a company's people.",
    "NERVA_WORKSPACE_COOKIE_SECURE": "Whether the Workspace session cookie is sent over https only: auto (when the page"
                                     " is https), on or off.",
    "NERVA_WORKSPACE_KILLABLE_EXTRACTION": "Read uploaded PDF and Office files in a separate process that can be "
                                           "stopped on time.",
    "NERVA_WORKSPACE_MAX_CONCURRENT_LLM": "How many Workspace answers are written at the same time (1 to 16).",
    "NERVA_WORKSPACE_MAX_UPLOAD_MB": "Largest Workspace upload in megabytes (1 to 200).",
    "NERVA_WORKSPACE_OCR": "Read the text of scanned pages in uploaded PDFs.",
    "NERVA_WORKSPACE_OCR_LANG": "Languages of the scanned pages, as Tesseract names them (eng+ron).",
    "NERVA_WORKSPACE_SCHEDULER": "Run the Workspace's scheduled reports and clean-up inside the hub.",
    "NERVA_WORKSPACE_SESSION_IDLE_HOURS": "Hours without use after which a Workspace session ends (1 to 168).",
    "NERVA_WORKSPACE_SESSION_MAX_DAYS": "Days after which a Workspace session ends whatever happens (1 to 90).",
    "NERVA_WORKSPACE_SETUP_CODE": "Code asked for when the first Workspace account is made.",
    "NERVA_WORKSPACE_SSO_HEADER": "Header in which your sign-in proxy puts the person's email, for example X-Forwarded-Email.",
    "NERVA_WORKSPACE_SSO_SECRET": "Secret your sign-in proxy sends with each request, so nobody else can name a person.",  # nosec B105 - what it is, not a value
    "NERVA_YES_PURGE": "The data root's absolute path, repeated here so UNINSTALL.bat deletes it without asking.",
    "OLLAMA_HOST": "Address of the Ollama server for recall vectors and for the standalone Jarvis OS app; the hub's "
                   "chat models use NERVA_OLLAMA_URL.",
    "OPENAI_BASE_URL": "Address of the OpenAI-compatible service OPENAI_API_KEY belongs to, when it is not OpenAI itself.",
    "OPENROUTER_BASE_URL": "Address of OpenRouter for chat, when you reach it through another host; vision does not use it.",
    "REQUESTS_CA_BUNDLE": "File of certificate authorities for the Python programs Nerva starts; the hub refuses to start when it cannot be read.",
    "HERMES_SKIN": "Hermes's name for NERVA_SKIN, read when that one is not set.",
    "SSL_CERT_DIR": "Folder of certificate authorities for the programs Nerva starts; the hub refuses to start when it cannot be read.",
    "CURL_CA_BUNDLE": "File of certificate authorities for curl and Python programs Nerva starts; the hub refuses to start when it cannot be read.",
    "OPENROUTER_API_KEY": "OpenRouter key: its models answer when you choose OpenRouter for chat, vision or video.",  # nosec B105 - what it is, not a value
    "PGID": "Group id for the container's files, as NAS images spell it.",
    "POSTIZ_API_KEY": "API key of your Postiz server.",  # nosec B105 - what it is, not a value
    "POSTIZ_URL": "Address of the Postiz server the plugin drafts posts in.",
    "PUID": "User id for the container's files, as NAS images spell it.",
    "PYTHON_DOTENV_DISABLED": "Read no .env file at all, only the process environment: write 1, true or yes (on is not understood).",
    "REVENUECAT_API_KEY": "RevenueCat key with which the plugin reads your subscription numbers.",  # nosec B105 - what it is, not a value
    "REVENUECAT_PROJECT_ID": "RevenueCat project whose numbers the plugin reads.",
    "SSL_CERT_FILE": "The usual name for a file of extra certificate authorities; Nerva reads it when NERVA_CA_BUNDLE "
                     "is not set.",
    "TELEGRAM_BOT_TOKEN": "Token of your Telegram bot, from @BotFather; it connects the Telegram channel.",  # nosec B105 - what it is, not a value
    "TELEGRAM_PROXY": "Proxy for the connection of your Telegram bot only (http or https); it can hold the proxy's password.",
    "VECTOR_DIMENSION": "How many numbers a stored vector has, when your embedding model is one Nerva does not know.",
    "XAI_API_KEY": "xAI key: Grok models answer when you choose xAI for chat, and it makes videos when you choose it for those.",  # nosec B105 - what it is, not a value
    "XTTS_SERVER_URL": "Address of the XTTS voice server; setting it also shows XTTS in the voice list.",
    "XTTS_SPEAKER_WAV": "Voice sample the XTTS server imitates.",
}


def _provider_purpose(providers: list[str], before: tuple[str, ...] = ()) -> str:
    """The purpose of a cloud provider key, from ``hermes_provider_table`` (which providers
    read it); *before* are the names those providers look at first."""
    which = ("profiles " if len(providers) > 1 else "profile ") + ", ".join(providers)
    return (f"Cloud model provider key read by the Hermes provider {which}; such a provider stays off until a "
            "key is set and it is chosen with llm.compatible_provider."
            + (f" Read when {' and '.join(before)} {'are' if len(before) > 1 else 'is'} not set." if before else ""))


class Undeclared(Exception):
    """Variables the registry cannot describe; the text says what each one lacks."""


def _constants(tree: ast.Module) -> dict[str, ast.expr]:
    """``{name: the literal expression}`` a module assigns at its top level."""
    out: dict[str, ast.expr] = {}
    for node in tree.body:
        if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
            out[node.targets[0].id] = node.value
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name) and node.value is not None:
            out[node.target.id] = node.value
    return out


def _literal(node: ast.expr, constants: dict[str, ast.expr], depth: int = 0):
    """The value of *node* when it is a literal, a module constant or whole-number
    arithmetic on those; else ``ValueError``."""
    if depth > 6:
        raise ValueError("too deep")
    if isinstance(node, ast.Name) and node.id in constants:
        return _literal(constants[node.id], constants, depth + 1)
    if isinstance(node, ast.BinOp) and isinstance(node.op, (ast.Mult, ast.Add, ast.Pow, ast.LShift)):
        left, right = (_literal(side, constants, depth + 1) for side in (node.left, node.right))
        if not (isinstance(left, (int, float)) and isinstance(right, (int, float)) and abs(right) <= 2 ** 40):
            raise ValueError("not arithmetic on numbers")
        if isinstance(node.op, ast.Mult):
            return left * right
        if isinstance(node.op, ast.Add):
            return left + right
        if not (isinstance(left, int) and isinstance(right, int) and 0 <= right <= 64):
            raise ValueError("not a small power")
        return left ** right if isinstance(node.op, ast.Pow) else left << right
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "int" and len(node.args) == 1:
        return int(_literal(node.args[0], constants, depth + 1))
    try:
        return ast.literal_eval(node)
    except (ValueError, SyntaxError, TypeError) as exc:
        raise ValueError("not a literal") from exc


def _is_environment(node: ast.expr) -> bool:
    """Whether *node* is an environment mapping by its name (``os.environ``, ``self.env``)."""
    while isinstance(node, ast.Attribute):
        if "env" in node.attr.lower():
            return True
        node = node.value
    return isinstance(node, ast.Name) and "env" in node.id.lower()


#: The kinds of node a read of the environment is made of.
_SHAPES = (ast.Constant, ast.Subscript, ast.Compare, ast.BoolOp, ast.Call)
#: Fields that never lead to one: names, operators and load or store marks.
_PLAIN_FIELDS = {"ctx", "op", "ops", "id", "attr", "name", "arg", "kind", "type_comment", "level", "module", "names", "simple"}


def _nodes(tree: ast.AST):
    """The nodes of :data:`_SHAPES` under *tree* (``ast.walk`` without its cost: the scan
    reads several hundred files)."""
    fields: dict[type, tuple[str, ...]] = {}
    stack = [tree]
    while stack:
        node = stack.pop()
        shape = node.__class__
        if shape in _SHAPES:
            yield node
        below = fields.get(shape)
        if below is None:
            # a constant's value is no node, and neither is a None among a dict's keys
            below = fields[shape] = tuple(field for field in getattr(shape, "_fields", ())
                                          if field not in _PLAIN_FIELDS and shape is not ast.Constant)
        for field in below:
            value = getattr(node, field, None)
            if value.__class__ is list:
                stack += value
            elif value is not None:
                stack.append(value)


#: A module's own small reader (``_env_float("JARVIS_X", 20.0)``, ``_read(env, "JARVIS_X")``).
_HELPER = re.compile(r"_?(?:env_(?:float|int|flag|bool|str)|read)\Z")


def _env_reads(tree: ast.Module):
    """``(name, getter or "", default)`` for each read of the environment by name: a typed
    getter, ``env_plain``, ``environ.get`` / ``pop`` / ``os.getenv``, ``environ[...]``, ``in environ``, a
    module's own small reader, every quoted ``NERVA_`` name or family member (one in a table
    the code loops over), and the literal behind ``read or "literal"``. *default* is the
    literal, ``"(computed)"`` for any other expression, None when the read has none."""
    constants = _constants(tree)

    def named(node: ast.expr) -> str:
        try:
            name = _literal(node, constants)
        except ValueError:
            return ""
        return name if isinstance(name, str) and _NAME.match(name) else ""

    def asked(node: ast.expr) -> tuple[str, str, ast.expr | None] | None:
        """``(name, getter, the node of its default)`` when *node* itself reads one variable."""
        if isinstance(node, ast.Subscript) and _is_environment(node.value):
            return named(node.slice), "", None
        if not (isinstance(node, ast.Call) and node.args):
            return None
        func = node.func
        called = func.id if isinstance(func, ast.Name) else func.attr if isinstance(func, ast.Attribute) else ""
        getter, at = called if called in GETTERS else "", 0
        if not getter and not (called in _PLAIN_READS or called in ("get", "pop", "setdefault")
                               and isinstance(func, ast.Attribute) and _is_environment(func.value)):
            at = next((at for at, arg in enumerate(node.args[:2]) if _HUB.match(named(arg))), -1)
            if at < 0 or not _HELPER.match(called):
                return None
        given = node.args[at + 1] if len(node.args) > at + 1 else next(
            (kw.value for kw in node.keywords if kw.arg == "default"), None)
        return named(node.args[at]), getter, given

    def bare(node: ast.expr) -> ast.expr:
        """The read inside ``(read or "").strip().lower()``."""
        while True:
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) \
                    and node.func.attr in ("strip", "rstrip", "lower", "upper"):
                node = node.func.value
            elif isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "str" and node.args:
                node = node.args[0]
            elif isinstance(node, ast.BoolOp) and isinstance(node.op, ast.Or) and len(node.values) == 2 \
                    and isinstance(node.values[1], ast.Constant) and not node.values[1].value:
                node = node.values[0]
            else:
                return node

    for node in _nodes(tree):
        if isinstance(node, ast.Constant):      # a NERVA_ name in a table that some code loops over
            if isinstance(node.value, str) and _QUOTED_NAME.match(node.value):
                yield node.value, "", None
        elif isinstance(node, ast.Compare) and isinstance(node.ops[0], (ast.In, ast.NotIn)) \
                and _is_environment(node.comparators[0]):
            yield named(node.left), "", None
        elif isinstance(node, ast.BoolOp) and isinstance(node.op, ast.Or):
            before: list[str] = []              # the variables whose absence leads to the next value
            for value in node.values:
                read = asked(bare(value))
                if read and read[0]:
                    before.append(read[0])
                    continue
                try:
                    literal = _literal(value, constants)
                except ValueError:
                    literal = None
                for name in before if literal is not None else ():
                    yield name, "", literal
                break
        elif read := asked(node):
            name, getter, given = read
            default = None
            if given is not None:
                try:
                    default = _literal(given, constants)
                except ValueError:
                    default = "(computed)"
            elif getter:
                default = {"env_flag": False, "env_str": "", "env_list": [], "env_json_object": {},
                           "env_int_map": {}}.get(getter)
            yield name, getter, default


@lru_cache(maxsize=4096)
def _file_reads(path: Path, _size: int, _mtime: int) -> tuple:
    try:
        text = path.read_text(encoding="utf-8")
        # Python compares identifiers after NFKC, so a getter that is called is spelled in
        # the normalized text; a file without one has nothing to walk.
        spelled = text if text.isascii() else unicodedata.normalize("NFKC", text)
        if not any(word in spelled for word in _READS_ENV):
            return ()
        return tuple(read for read in _env_reads(ast.parse(text)) if read[0])
    except (SyntaxError, UnicodeDecodeError, OSError):
        return ()


#: The two files that describe the variables: a name they hold is not a read of it, or a
#: variable the code dropped would keep its line here for good.
_DESCRIPTIONS = {"gen_env_registry.py", "env_registry_reviewed.py"}


def _source_files(root: Path) -> list[Path]:
    found = [path for folder in ("agents", "scripts", "apps", "skills", "optional-skills")
             for path in sorted((root / folder).rglob("*.py"))
             if "vendor" not in path.parts and path.name not in _DESCRIPTIONS]
    return [*found, root / "serve.py"]


def _preferred(name: str) -> str:
    """*name* under the spelling the registry lists it by."""
    from agents.core import env_config

    if name.startswith(env_config.DEPRECATED_PREFIX) and env_config.other_spelling(name):
        return env_config.other_spelling(name) or name
    return name


def _scan_sources(root: Path) -> dict[str, dict]:
    """``{NAME: {"type", "default", "varies", "kinds", "literals"}}`` for every name the code
    reads: the type and default of its typed reads (type ``""`` when it has none), whether
    those differ from site to site, every type but text it is read as, and every value a read
    falls back to. An empty fallback is none: it is how the code asks whether a name is set."""
    found: dict[str, dict] = {}
    for path in _source_files(root):
        if not path.is_file():
            continue
        info = path.stat()
        for written, getter, default in _file_reads(path, info.st_size, info.st_mtime_ns):
            entry = found.setdefault(_preferred(written), {
                "type": "", "default": None, "varies": False, "kinds": set(), "literals": {}})
            if isinstance(default, (str, int, float)) and default not in ("", "(computed)", "{}", "[]"):
                entry["literals"][repr(default)] = default       # by text: False is not 0 here
            if not getter:
                continue
            kind = GETTERS[getter]
            if kind != "text":
                entry["kinds"].add(kind)
            if not entry["type"]:
                entry.update(type=kind, default=default)
            elif (entry["type"], entry["default"]) != (kind, default):
                entry["varies"] = True
                if entry["type"] == "text" and kind != "text":        # a presence check beside the typed read
                    entry.update(type=kind, default=default)
    return found


def _launcher_names(root: Path) -> set[str]:
    """Every ``NERVA_`` name the start scripts, installers, container and desktop app use."""
    found: set[str] = set()
    for pattern in _LAUNCHERS:
        for path in root.glob(pattern):
            if path.is_file() and path.suffix != ".md":
                try:
                    found |= set(_NERVA_TOKEN.findall(path.read_text(encoding="utf-8")))
                except (OSError, UnicodeDecodeError):      # a binary holds no name
                    continue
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


_WORDS = {**dict.fromkeys(("1", "true", "yes", "on"), True), **dict.fromkeys(("0", "false", "no", "off"), False)}


def _agrees(declared, measured) -> bool:
    """Whether a declared default is the value a read falls back to (``3`` and ``"3"`` are,
    and so are a flag's ``False`` and ``"0"``)."""
    if isinstance(declared, bool):
        return declared is (_WORDS.get(measured.strip().lower()) if isinstance(measured, str) else measured)
    if isinstance(measured, bool):
        return False
    return declared == measured or str(declared) == str(measured)


def _differ(info: dict) -> bool:
    """Whether two reads fall back to different values."""
    return len({str(value) for value in info["literals"].values()}) > 1


def _tells(rule: str, literal) -> bool:
    """Whether the sentence that stands for a default names the value a read falls back to
    (for a file, its folder is enough; a value too long for a sentence cannot be named)."""
    text = {True: "on", False: "off"}[literal] if isinstance(literal, bool) else str(literal)
    named = re.search(rf"(?<![\w.]){re.escape(text)}(?!\w)", rule)      # 10 is not in 100
    return bool(named) or len(text) > 120 or ("/" in text and "://" not in text and text.rpartition("/")[0] in rule)


def _type_and_default(name: str, info: dict | None, declared, secret: bool, faults: list[str]) -> dict:
    """The entry's ``type``, ``default`` and ``default_rule``: exactly one of the last two
    says something. What cannot be told, or is told in two ways, goes on *faults*."""
    kind, default = (info["type"], info["default"]) if info else ("", None)
    measured = kind and not info["varies"] and default not in ("", "(computed)", None, [], {})
    if declared is None:
        if secret:
            faults.append(f"{name}: say in DECLARED what happens while this credential is unset")
        elif kind in ("", "text"):
            faults.append(f"{name}: no typed read shows its type: declare the type and default in DECLARED")
        elif not measured or _differ(info):
            faults.append(f"{name}: no read shows its default, or two show different ones: declare it, or what happens "
                          "without one, in DECLARED")
        return {"type": "credential" if secret else kind or "text", "default": None if secret else default,
                "default_rule": ""}
    if declared.type not in reviewed.TYPES:
        faults.append(f"{name}: {declared.type!r} is not a type (TYPES)")
    if bool(declared.rule) == (declared.value is not None):
        faults.append(f"{name}: declare a literal default or a sentence for it, one of the two")
    if secret != (declared.type == "credential"):
        faults.append(f"{name}: declared {declared.type}, but its name {'is' if secret else 'is not'} a credential's")
    if declared.type == "credential" and declared.value is not None:
        faults.append(f"{name}: a credential never shows a default")
    for read_as in sorted(info["kinds"]) if info else ():
        if declared.type != read_as and (read_as, declared.type) != ("list", "paths"):
            faults.append(f"{name}: declared {declared.type}, and the code reads it as {read_as}")
    if declared.type != "credential":
        for shown, literal in sorted(info["literals"].items()) if info else ():
            if declared.value is None and not _tells(declared.rule, literal):
                faults.append(f"{name}: one read falls back to {shown}, which the sentence {declared.rule!r} does not name")
            elif declared.value is not None and not _agrees(declared.value, literal):
                faults.append(f"{name}: one read falls back to {shown}, not {declared.value!r}")
    return {"type": declared.type, "default": declared.value, "default_rule": declared.rule}


def _applies(name: str, area, live: dict[str, str]) -> dict:
    """What *name* applies to, as the registry stores it: the area's words, with the restart
    measured from the variables Nerva's own editor applies to a running hub and the place
    from the ones the hub reads before it opens a file."""
    from agents.core import env_alias, env_provenance

    canonical = env_alias.canonical(name)
    effect, set_in = area.effect, area.set_in
    if set_in == "env" and canonical in env_provenance.SPLIT_NOTES:
        set_in = "process" if env_provenance.SPLIT_NOTES[canonical] == env_provenance._BY_THE_STARTER else "split"
    elif set_in == "env" and canonical in env_provenance.OPTIONAL_SPLIT_NOTES:
        set_in = "late"
    if effect == "hub" and live.get(name, "restart") != "restart":
        effect = "live"
    if set_in == "env" and (env_provenance.FROM_PROCESS_ONLY | env_provenance.READ_BEFORE_LOAD) & {name, canonical}:
        set_in = "process"
    return {"feature": area.feature, "when": area.when, "platform": ", ".join(area.platforms),
            "takes_effect": reviewed.EFFECTS[effect], "set_in": reviewed.SET_IN[set_in]}


def _areas(faults: list[str]) -> dict:
    """``{name: its area}``; a name in two areas or an unknown word goes on *faults*."""
    out: dict = {}
    for area in reviewed.AREAS:
        if not (area.feature and area.when and area.effect in reviewed.EFFECTS and area.set_in in reviewed.SET_IN
                and area.platforms and set(area.platforms) <= reviewed.PLATFORMS):
            faults.append(f"area {area.feature!r}: a field is empty or not a known word")
        for name in area.names.split():
            if name in out:
                faults.append(f"{name}: listed in two areas ({out[name].feature!r} and {area.feature!r})")
            out[name] = area
    return out


def _role_names() -> tuple[set[str], set[str]]:
    """The role variables the model roles put together at run time, and the prefixes they
    start from (which are no variables)."""
    from agents.core.llm.model_roles import ROLES

    built = {spec.env_name(fld) for spec in ROLES.values() for fld in (
        ("provider", "model", "base_url", "key") if spec.providers else spec.legacy)}
    built |= {f"JARVIS_ROLE_VIDEO_FALLBACK_{slot}_KEY" for slot in range(1, 5)}      # llm/video_policy.py
    return {_preferred(name) for name in built}, {_preferred(spec.env_prefix) for spec in ROLES.values()}


def build(root: Path = REPO) -> dict:
    """The registry document. Raises :class:`Undeclared` when a variable has no type,
    default, area or purpose, when a declaration contradicts the code, or when a reviewed
    line is about a name nothing reads any more."""
    from agents.core import env_alias, env_config, env_provenance, owner_config
    from agents.core.llm.hermes_provider_table import ADOPTED_MODEL_PROVIDERS
    from agents.core.llm.key_pools import pooled_profiles
    from agents.core.llm.providers import list_profiles
    from agents.vendor.hermes_compat import os_env

    faults: list[str] = []
    scanned = _scan_sources(root)
    example = _scan_example(root)
    flags = _scan_flags(root)
    areas = _areas(faults)
    editable = owner_config.variables()
    live = {target.shown: target.applies for target in editable}
    entries: dict[str, dict] = {}

    def described(*names: str) -> dict:
        for candidate in names:
            if candidate in example:
                return example[candidate]
        return {"section": "", "purpose": "", "required_when": ""}

    def add(name: str, namespace: str, doc: dict, secret: bool, area=None, declared=None) -> None:
        info = scanned.get(name)
        area = areas.get(name, area)
        if area is None:
            faults.append(f"{name}: put it in an area of AREAS (what it applies to)")
            area = reviewed.Area("", "", "")
        if not doc["purpose"]:
            faults.append(f"{name}: say what it is for (PURPOSES, OTHER_PURPOSES or FAMILY_PURPOSES)")
        value = _type_and_default(name, info, reviewed.DECLARED.get(name, declared), secret, faults)
        alias = env_config.other_spelling(name) if namespace == "hub" else None
        entries[name] = {"aliases": [alias] if alias else [], "namespace": namespace, **value,
                         "default_varies": bool(info and _differ(info)),
                         "applies": _applies(name, area, live), **doc}

    for suffix in sorted(env_config.HUB_ENV_SUFFIXES):
        preferred, deprecated = env_config.PREFERRED_PREFIX + suffix, env_config.DEPRECATED_PREFIX + suffix
        doc = dict(described(preferred, deprecated), doc=".env.example")
        if not doc["purpose"]:
            documented = flags.get(suffix)
            doc.update(documented if documented else {"doc": ""})
        elif suffix in flags:
            doc["doc"] = ".env.example, docs/FLAGS.md"
        if suffix in PURPOSES:              # a reviewed sentence beats an extracted one
            doc.update(purpose=PURPOSES[suffix], doc=doc["doc"] or "scripts/gen_env_registry.py")
        add(preferred, "hub", doc, suffix in env_alias.CREDENTIALS)

    family_prefixes = tuple(env_config.PREFERRED_PREFIX + family for family in env_config.HUB_ENV_FAMILIES)
    built_names, role_prefixes = _role_names()
    members = {_preferred(name) for name in (*example, *scanned) if _preferred(name).startswith(family_prefixes)}
    members = (members | built_names) - role_prefixes
    for name in sorted(members):
        doc = dict(described(name, env_config.other_spelling(name) or name), doc=".env.example")
        doc["purpose"] = reviewed.FAMILY_PURPOSES.get(name, "")
        add(name, "hub", doc, name.endswith("_KEY"))

    earlier: dict[str, tuple[str, ...]] = {}         # ... and the names each looks at first
    readers: dict[str, list[str]] = {}               # a cloud provider key → the profiles that read it
    for provider, _directory, keys, display in ADOPTED_MODEL_PROVIDERS:
        label = f"{provider} ({display.replace('(', '').replace(')', '')})" if display else provider
        for at, key in enumerate(keys):
            readers.setdefault(key, []).append(label)
            earlier.setdefault(key, tuple(keys[:at]))
    launchers = _launcher_names(root)
    in_tables = {name for profile in list_profiles()      # read through the profile, never by a name in the code
                 for name in (profile.auth_env, *profile.env_vars, profile.base_url_env) if name}
    in_tables |= {target.shown for target in editable} | set(reviewed.ALSO_READ)
    in_tables |= {name for names in os_env.ALLOWED.values() for name in names}      # what adopted code may read
    pools = {f"{profile.auth_env}S": profile.auth_env for profile in pooled_profiles()}
    others = {_preferred(name) for name in (*example, *scanned, *launchers, *in_tables, *pools)}
    if {"NERVA_UID", "NERVA_GID"} & launchers:      # the container's older spelling of the same two numbers
        others |= {"PUID", "PGID"}
    for name in sorted(others - set(reviewed.NOT_PUBLIC) - role_prefixes):
        if name in entries or name.startswith(tuple(p + f for p in (env_config.PREFERRED_PREFIX, env_config.DEPRECATED_PREFIX)
                                                    for f in env_config.UNALIASED_FAMILIES)):
            continue
        doc = dict(described(name), doc=".env.example" if name in example else "scripts/gen_env_registry.py")
        area, declared = None, None
        if name in readers:                  # measured from the provider table, not the id in a comment
            doc["purpose"] = _provider_purpose(readers[name], earlier[name])
            area, declared = reviewed.PROVIDER_AREA, reviewed.KEY_UNSET
        elif name in pools:
            doc["purpose"] = (f"Several keys of the service {pools[name]} is for, separated by commas or spaces: when one is "
                              "refused or used up, the next one answers.")
            area = reviewed.PROVIDER_AREA
            declared = reviewed.Default("credential", None, f"none: {pools[name]} alone is used")
        if name in OTHER_PURPOSES:           # a reviewed sentence beats an extracted one
            doc["purpose"] = OTHER_PURPOSES[name]
        given = reviewed.DECLARED.get(name)
        # the same name test the env views mask by; a reviewed line may say a name is one too
        secret = env_provenance.masked(name) or bool(given and given.type == "credential")
        add(name, "other", doc, secret, area, declared)

    listed = set(entries)
    for where, names in (("AREAS", set(areas)), ("DECLARED", set(reviewed.DECLARED)), ("OTHER_PURPOSES", set(OTHER_PURPOSES)),
                         ("FAMILY_PURPOSES", set(reviewed.FAMILY_PURPOSES)),
                         ("PURPOSES", {env_config.PREFERRED_PREFIX + suffix for suffix in PURPOSES})):
        faults += [f"{name}: {where} describes it, and nothing reads it any more" for name in sorted(names - listed)]
    faults += [f"{name}: ALSO_READ names {place.split()[0]}, which does not hold it"
               for name, place in reviewed.ALSO_READ.items()
               if name not in (root / place.split()[0]).read_text(encoding="utf-8")]
    faults += [f"{name}: on NOT_PUBLIC, and nothing reads it any more"
               for name in sorted(set(reviewed.NOT_PUBLIC) - set(scanned) - launchers)]
    if faults:
        raise Undeclared("the environment registry cannot be written:\n  " + "\n  ".join(faults)
                         + "\n(DECLARED, AREAS, FAMILY_PURPOSES and NOT_PUBLIC are in scripts/env_registry_reviewed.py)")
    families = [env_config.PREFERRED_PREFIX + family + "*" for family in env_config.HUB_ENV_FAMILIES]
    return {"schema": 2,
            "generated_by": "scripts/gen_env_registry.py",
            "types": dict(reviewed.TYPES),
            "families": families,
            "entries": entries}


def render(doc: dict) -> str:
    return json.dumps(doc, indent=1, ensure_ascii=False, sort_keys=False) + "\n"


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--check", action="store_true", help="exit 1 when the committed file is stale")
    ns = parser.parse_args(argv)
    try:
        text = render(build())
    except Undeclared as exc:
        print(exc, file=sys.stderr)
        return 1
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
