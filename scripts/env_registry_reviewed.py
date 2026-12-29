"""H264 — what a scan of the source cannot say about an environment variable, reviewed.

``scripts/gen_env_registry.py`` measures the names, the types and the defaults it can read
from the typed reads (``env_int("JARVIS_X", 5)``). This file holds the rest, each entry read
against the code that reads the variable:

* :data:`DECLARED` — the type and default where the read does not show them. A default is
  either a literal or, when there is none, a sentence that says what happens instead. One
  that does not name the value a read falls back to stops the generator;
* :data:`AREAS` — what each variable applies to: the part of Nerva, the condition under
  which it does anything, the systems it works on and what has to restart. Every listed
  variable belongs to exactly one area;
* :data:`FAMILY_PURPOSES` — the members of the three families whose names are built at run
  time, with what each is for;
* :data:`NOT_PUBLIC` — the names the code reads that are nobody's configuration of Nerva
  (the system's own, a CI runner's, what the hub hands its own child process), with why.

Add a variable: give it a line in an area here, a type and default when the read shows
neither, and a purpose (``PURPOSES`` in the generator). The generator names what is missing.
"""

from __future__ import annotations

from typing import Any, NamedTuple

#: What a type means to the person who writes the value.
TYPES = {
    "flag": "1/true/yes/on or 0/false/no/off",
    "int": "a whole number",
    "float": "a number",
    "text": "free text",
    "choice": "one of a few words",
    "url": "an http(s) address",
    "path": "one file or folder",
    "paths": "several folders",
    "list": "several values in one line",
    "json": "JSON",
    "int_map": "name:number pairs",
    "credential": "a key, token or password (never shown)",
}
PLATFORMS = {"any", "linux", "macos", "windows"}

#: When a changed value takes effect. ``hub`` is refined by the generator:
#: a variable Nerva's own editor applies to a running hub (``owner_config``) says so.
EFFECTS = {
    "hub": "after a restart of the hub",
    "live": "at once when changed in Nerva or with `nerva config set`, else after a restart of the hub",
    "command": "the next time the command runs",
    "desktop": "after a restart of the desktop app",
    "service": "after a restart of the background service",
    "install": "the next time the installer or uninstaller runs",
    "container": "once the container is recreated",
    "launcher": "the next time the start script runs",
    "agent": "the next time that coding agent starts",
    "test": "in the next test run",
    "internal": "only when Nerva makes it: Nerva sets this for its own processes, not you",
}
#: Where a value can be written. ``env`` is refined by the generator: a variable the hub
#: reads before it opens a file (``env_provenance``) is ``process`` whatever is said here,
#: and one it reads both before and after is ``split`` or ``late`` (``SPLIT_NOTES`` and
#: ``OPTIONAL_SPLIT_NOTES`` there).
SET_IN = {
    "env": "a .env file or the process environment",
    "process": "the process environment only",
    "late": "the process environment (a value in a .env file can miss connections that were set up before it was read)",
    "split": "the process environment (a value in a .env file moves only part of the data)",
    "managed": "the process environment only (set by the service or package that installs Nerva)",
}


class Default(NamedTuple):
    """A reviewed type, and a literal default or the sentence that stands for one."""

    type: str
    value: Any = None
    rule: str = ""


class Area(NamedTuple):
    """Variables that apply to the same thing under the same condition."""

    feature: str
    when: str
    names: str
    effect: str = "hub"
    set_in: str = "env"
    platforms: tuple[str, ...] = ("any",)


def _rule(kind: str, text: str) -> Default:
    return Default(kind, None, text)


_AUX = "computed: the llm.auxiliary_models setting, then the active local model, then the shipped local model"
_KEY_UNSET = "none: the service stays off until a key is set"

DECLARED: dict[str, Default] = {
    # ── the hub's own ──
    "NERVA_A2A_HOST": _rule("text", "none: only this computer is answered"),
    "NERVA_A2A_PORT": _rule("int", "none: A2A shares the hub's port"),
    "NERVA_ACP_MCP_TRUST": Default("choice", "read-only"),
    "NERVA_ACP_PERMISSION_TIMEOUT": Default("float", 300.0),
    "NERVA_ACQUISITION_SANDBOX_IMAGE": _rule("text", "none: without an image pinned by its sha256 no candidate is run"),
    "NERVA_ALLOWED_HOSTS": _rule("list", "none: loopback names, IP addresses and the bind address are accepted"),
    "NERVA_APP_ROOT": _rule("path", "computed: the checkout, or the bundle folder of a packaged build"),
    "NERVA_AUX_ACQUISITION_CAPABILITY_MODEL": _rule("text", "computed: the llm.auxiliary_models setting, then the active local model"),
    "NERVA_AUX_ACQUISITION_DRAFT_MODEL": _rule("text", "computed: the llm.auxiliary_models setting, then the active local model"),
    "NERVA_AUX_COMPRESSION_MODEL": _rule("text", _AUX),
    "NERVA_AUX_ONESHOT_MODEL": _rule("text", _AUX),
    "NERVA_AUX_QUERY_REWRITE_MODEL": _rule("text", _AUX),
    "NERVA_AUX_REVIEW_MODEL": _rule("text", "computed: the llm.auxiliary_models setting, then the active local model, then the agents' default model"),
    "NERVA_AUX_SESSION_TITLE_MODEL": _rule("text", "computed: the llm.auxiliary_models setting, then the shipped small local model"),
    "NERVA_AUX_SOUL_DESCRIPTION_MODEL": _rule("text", _AUX),
    "NERVA_BROWSER_ALLOWED_DOMAINS": _rule("list", "none: the browser operator refuses every site"),
    "NERVA_BUDGET_MAX_DEPTH": _rule("int", "none: no cap"),
    "NERVA_BUDGET_MAX_TOKENS": _rule("int", "none: no cap"),
    "NERVA_BUDGET_MAX_WALL_SECONDS": _rule("float", "none: no cap"),
    "NERVA_CALL_CONFIG": _rule("json", "none: no call provider is configured"),
    "NERVA_CA_BUNDLE": _rule("path", "computed: SSL_CERT_FILE when set, else the system's certificates"),
    "NERVA_CHANNEL_SEND_RATES": _rule("int_map", "none: NERVA_CHANNEL_SEND_RATE holds for every channel"),
    "NERVA_CHAT_EDITOR": _rule("text", "none: `nerva chat -i` runs its own line editor"),
    "NERVA_CHAT_HISTORY": Default("flag", True),
    "NERVA_COMFYUI_CHECKPOINT": _rule("text", "none: ComfyUI images are refused until one is named"),
    "NERVA_COMFYUI_CHECKPOINTS": _rule("list", "computed: NERVA_COMFYUI_CHECKPOINT alone"),
    "NERVA_COMFYUI_URL": Default("url", "http://127.0.0.1:8188"),
    "NERVA_CONTAINER": _rule("text", "computed: detected from the machine's marker files and process 1"),
    "NERVA_CORS_ORIGINS": _rule("list", "none: same origin only"),
    "NERVA_CSP": _rule("text", "computed: the hub's built-in policy"),
    "NERVA_DEEP_MODEL": Default("text", "deepseek-r1-distill-qwen-32b"),
    "NERVA_DEVICE_ID": _rule("text", "computed: \"device\" in device sync, the machine's host name for chat rooms"),
    "NERVA_DEVICE_LABEL": _rule("text", "computed: the name saved in Nerva, else the device id"),
    "NERVA_DRIVE_AI_DEST": _rule("path", "computed: <data root>/drive_ai"),
    "NERVA_DRIVE_AI_FLAGS": _rule("text", "computed: --fast-list --drive-acknowledge-abuse"),
    "NERVA_DRIVE_AI_MODE": Default("choice", "copy"),
    "NERVA_DRIVE_AI_REMOTE": _rule("text", "none: the import is off"),
    "NERVA_E2E_SYNC_DIR": _rule("path", "none: only paired hubs reached directly are synced"),
    "NERVA_ENV": _rule("text", "none: Nerva itself does not read it"),
    "NERVA_ENVIRONMENT_HINT": _rule("text", "none: the prompt holds only what Nerva detected"),
    "NERVA_EVAL_LIVE_MODEL": _rule("text", "none: the live lane refuses to run without one"),
    "NERVA_EVAL_LIVE_URL": Default("url", "http://127.0.0.1:1234/v1"),
    "NERVA_EVAL_STORE": _rule("path", "computed: <data root>/eval"),
    "NERVA_EXEC_TEMP_DIR": _rule("path", "computed: the security.sandbox_temp_dir setting, then TMPDIR, TMP or TEMP, then <data root>/cache/exec"),
    "NERVA_FILE_BROWSER_DIRS": _rule("paths", "computed: the workspace, outputs and reports folders of the data root"),
    "NERVA_FILE_ROOTS": _rule("paths", "computed: <data root>/workspace"),
    "NERVA_FILE_WRITE_ROOTS": _rule("paths", "none: writes may land wherever NERVA_FILE_ROOTS allows"),
    "NERVA_FORGET_ARCHIVE_DIR": _rule("path", "computed: <data root>-forget-archives, beside the data root"),
    "NERVA_FORGET_ARCHIVE_KEEP": Default("int", 1),
    "NERVA_HERMES_BRIDGE_URL": _rule("url", "computed: the hub's own address, given to the worker it starts"),
    "NERVA_HERMES_GENERATION": _rule("text", "computed: a new value for every worker the hub starts"),
    "NERVA_HOME": _rule("path", "computed: NERVA_MEMORY_DIR, then the memory folder of NERVA_USER_HOME, then memory_logs in the checkout"),
    "NERVA_HOST": Default("text", "127.0.0.1"),
    "NERVA_HOST_ID": _rule("text", "computed: NERVA_DEVICE_ID or the machine's host name, plus the profile"),
    "NERVA_HUD": Default("choice", "v2"),
    "NERVA_INBOUND_BATCH_MAX_MS": Default("int", 1000),
    "NERVA_INBOUND_BATCH_MS": Default("int", 350),
    "NERVA_KEY_DIR": _rule("path", "computed: ~/.config/jarvis"),
    "NERVA_LATEST_CI_COMMIT": _rule("text", "computed: the commit of the CI event, else the main branch as git knows it"),
    "NERVA_LM_STUDIO_API_KEY": _rule("credential", "none: the server is asked without a key"),
    "NERVA_LM_STUDIO_URL": _rule("url", "computed: the llm.lm_studio_url setting (shipped as http://localhost:1234)"),
    "NERVA_LOCAL_IMAGE_BACKENDS": _rule("json", "none: only the ComfyUI server of NERVA_COMFYUI_URL"),
    "NERVA_LOCAL_IMAGE_DEFAULT_BACKEND": Default("text", "comfyui"),
    "NERVA_LOCAL_IMAGE_GENERATION": Default("flag", False),
    "NERVA_LOCAL_IMAGE_PROVIDERS": _rule("json", "none: no OpenAI-compatible image server"),
    "NERVA_LOG_BACKUPS": _rule("int", "computed: the system.log_backups setting (shipped as 5)"),
    "NERVA_LOG_FILE": _rule("path", "computed: <data root>/logs/jarvis.log when the system.log_to_file setting is on, else no file"),
    "NERVA_LOG_LEVEL": Default("choice", "info"),
    "NERVA_LOG_MAX_MB": _rule("int", "computed: the system.log_max_mb setting (shipped as 10)"),
    "NERVA_LSP_DISABLED": _rule("list", "none: no language server is switched off"),
    "NERVA_LSP_TOOLS_DIR": _rule("path", "computed: <data root>/tools/lsp"),
    "NERVA_MACHINE_ID": _rule("text", "computed: the machine id of the operating system"),
    "NERVA_MANAGED": _rule("text", "none: the configuration is not managed"),
    "NERVA_MANAGED_DIR": _rule("path", "computed: /etc/nerva, or the Nerva folder under %PROGRAMDATA% on Windows, when it exists"),
    "NERVA_MCP_SAMPLING_DAILY_TOKENS": Default("int", 20000),
    "NERVA_MCP_STDIO_ALLOWED_ENV": _rule("list", "none: only the built-in allow-list"),
    "NERVA_MEDIA_DELIVERY_DIRS": _rule("paths", "none: only the hub's own outputs, workspace/outputs, media/generated and reports folders"),
    "NERVA_MEDIA_DRIVERS": _rule("list", "none: every device refuses playback"),
    "NERVA_MEDIA_PRESENCE_ROOM": _rule("text", "none: presence:auto is refused"),
    "NERVA_MEDIA_ROOTS": _rule("paths", "none: no local file may be played"),
    "NERVA_MEDIA_URL_ALLOWLIST": _rule("list", "none: no remote site may be streamed"),
    "NERVA_MEMORY_DIR": _rule("path", "computed: the memory folder of NERVA_USER_HOME, then memory_logs in the checkout"),
    "NERVA_MODEL_INFO": Default("flag", False),
    "NERVA_MODEL_PULL": Default("flag", False),
    "NERVA_NOUS_ANTHROPIC_WIRE": Default("choice", "chat"),
    "NERVA_NO_PROXY": _rule("list", "none: this computer, the home network and what NO_PROXY names go past the proxy"),
    "NERVA_NOUS_CLIENT_ID": _rule("text", "none: Nous sign-in is refused without one"),
    "NERVA_NOUS_INFERENCE_BASE_URL": _rule("url", "computed: the address your Nous account names"),
    "NERVA_NOUS_PORTAL_URL": Default("url", "https://portal.nousresearch.com"),
    "NERVA_NOUS_TOOL_GATEWAY_URL": _rule("url", "computed: the tool gateway of the default Nous portal"),
    "NERVA_OIDC_CLIENT_ID": _rule("text", "none: sign-in with an identity provider is off"),
    "NERVA_OIDC_CLIENT_SECRET": _rule("credential", "none: the hub is a public client there, with PKCE alone"),
    "NERVA_OIDC_ISSUER": _rule("url", "none: sign-in with an identity provider is off"),
    "NERVA_OIDC_NAME": _rule("text", "computed: the host name in NERVA_OIDC_ISSUER"),
    "NERVA_OIDC_OWNER": _rule("list", "none: sign-in with an identity provider is off"),
    "NERVA_OLLAMA_API_KEY": _rule("credential", "none: the server is asked without a key"),
    "NERVA_OLLAMA_URL": _rule("url", "computed: the llm.ollama_url setting (shipped as http://localhost:11434)"),
    "NERVA_OS_INBOX_SUBDIR": _rule("text", "computed: NERVA_OS_VAULT_INBOX"),
    "NERVA_OS_INDEX_DB": _rule("path", "computed: <data root>/vault_os_index.sqlite"),
    "NERVA_OS_PROJECT_INDEX_PATH": Default("path", "Projects/index.json"),
    "NERVA_OS_PROJECT_INDEX_SCHEMA": Default("text", "project-index/v1"),
    "NERVA_OS_PROJECT_REGISTER_DIR": Default("path", "Projects/Register"),
    "NERVA_OS_VAULT_EXCLUDE": _rule("list", "none: nothing is left out"),
    "NERVA_OS_VAULT_INBOX": Default("text", "08 Inbox"),
    "NERVA_OS_VAULT_INCLUDE": _rule("list", "none: the whole vault"),
    "NERVA_OS_VAULT_MAP_PATH": _rule("path", "none: the zones come from the folders"),
    "NERVA_OS_VAULT_MAP_SCHEMA": _rule("text", "none: a vault map is refused until its schema is named"),
    "NERVA_OS_VAULT_PATH": _rule("path", "computed: the vault folder of apps/jarvis-os"),
    "NERVA_PLAYWRIGHT_BROWSER": Default("choice", "chromium"),
    "NERVA_PLAYWRIGHT_DOWNLOAD_DIR": _rule("path", "none: the browser operator has no download folder"),
    "NERVA_PLUGIN_GRANTS": _rule("list", "none: no extra pair is granted"),
    "NERVA_PLUGIN_LEAST_PRIVILEGE": Default("flag", False),
    "NERVA_PORT": _rule("int", "computed: 8080 for the hub, 4719 for the standalone Jarvis OS app"),
    "NERVA_PROFILE": _rule("text", "none: the default profile"),
    "NERVA_PROVENANCE": Default("flag", False),
    "NERVA_PROXY": _rule("credential", "computed: HTTPS_PROXY, HTTP_PROXY and ALL_PROXY of this computer, else no proxy"),
    "NERVA_PROXY_RESOLVES": Default("flag", False),
    "NERVA_REALITY_HARNESS": Default("flag", False),
    "NERVA_RESTART_PREDECESSOR_WAIT_SECONDS": Default("float", 60.0),
    "NERVA_ROOT_PATH": _rule("text", "none: Nerva is served at /"),
    "NERVA_RUNTIME_CYCLE_SECONDS": Default("float", 20.0),
    "NERVA_RUNTIME_LOG": Default("path", "logs/runtime.jsonl"),
    "NERVA_RUNTIME_RESPAWN_DELAY": Default("float", 1.0),
    "NERVA_RUNTIME_RESTORE_POLL": Default("float", 2.0),
    "NERVA_RUNTIME_STATE": Default("path", "logs/runtime_state.json"),
    "NERVA_SCANNER_EXTRA_PATTERNS": _rule("json", "none: only the built-in patterns"),
    "NERVA_SESSION_BACKUP_KEEP": Default("int", 10),
    "NERVA_SKILL_ENVIRONMENTS": _rule("list", "none: only the tags Nerva detects"),
    "NERVA_SMART_APPROVALS": Default("flag", False),
    "NERVA_SMART_APPROVAL_DENY": _rule("json", "none: no command is refused by pattern"),
    "NERVA_SMART_APPROVAL_POLICY": _rule("text", "none: only the built-in review rules"),
    "NERVA_SMART_APPROVAL_TOOLS": Default("text", "terminal_run"),
    "NERVA_SMART_DENIAL_BREAKER_THRESHOLD": Default("int", 3),
    "NERVA_STT_COMPUTE_TYPE": _rule("choice", "computed: int8_float16 on an NVIDIA card, int8 on the processor"),
    "NERVA_SYSTEM_PROFILE": Default("choice", "balanced"),
    "NERVA_TASK_MEDIATION": Default("choice", "off"),
    "NERVA_TERMINAL_LOCAL_ROOTS": _rule("paths", "computed: <data root>/workspace"),
    "NERVA_TERMINAL_TIMEOUT_S": Default("int", 60),
    "NERVA_TLS_INSECURE_TARGETS": _rule("list", "none: every certificate is checked"),
    "NERVA_TRUSTED_PROXIES": _rule("list", "none: no proxy is believed"),
    "NERVA_TRUSTED_PROXY": Default("flag", False),
    "NERVA_TZ": _rule("text", "computed: the owner's time zone, the setting general.timezone"),
    "NERVA_USER_HOME": _rule("path", "none in a checkout; ~/Documents/Nerva in a packaged build"),
    "NERVA_VIDEO_PROVIDER": _rule("choice", "none: video generation stays off until a provider is chosen"),
    "NERVA_VOICE_COMMAND_TIMEOUT_S": _rule("int", "computed: 30 for speech, 120 for transcription"),
    "NERVA_VRAM_TOTAL_MB": _rule("int", "computed: what the graphics card reports, else 24576 for the model manager and 0 (no card) "
                                 "when a model is loaded"),
    "NERVA_WASM_PYTHON": _rule("path", "none: the WASM sandbox is not used"),
    "NERVA_WEB_BACKEND": Default("choice", "auto"),
    "NERVA_WEB_BLOCKED_DOMAINS": _rule("list", "none: no site is blocked"),
    "NERVA_WEB_PROVIDER_TIER": Default("choice", "any"),
    "NERVA_WEB_RESCUE": _rule("flag", "computed: on while the search provider is chosen for you, off when you name one"),
    # the hub's own keys
    "NERVA_A2A_KEY": _rule("credential", "none: the card is not signed"),
    "NERVA_ADMIN_TOKEN": _rule("credential", "none: admin works from this machine only"),
    "NERVA_AUDIT_KEY": _rule("credential", "none: the security log's chain is a plain hash; the intent log and the Workspace "
                                           "log make a key under NERVA_KEY_DIR"),
    "NERVA_BACKUP_KEY": _rule("credential", "computed: NERVA_SECRET_KEY, else a key generated under NERVA_KEY_DIR"),
    "NERVA_E2E_SYNC_KEY": _rule("credential", "none: device sync stays off"),
    "NERVA_HERMES_BRIDGE_TOKEN": _rule("credential", "computed: a new value for every worker the hub starts"),
    "NERVA_ROOM_FENCING_SECRET": _rule("credential", "none: the proofs are not signed"),
    "NERVA_SECRET_KEY": _rule("credential", "computed: a key generated beside the secret store on first use"),
    "NERVA_SKILL_SIGNING_KEY": _rule("credential", "none: a signature is a plain content hash"),
    "NERVA_TOKEN_KEY": _rule("credential", "computed: a key generated beside the stored tokens on first use"),
    "NERVA_USER_TOKEN": _rule("credential", "none: these routes work from this machine only"),
    # ── the families whose names are built at run time ──
    "NERVA_ROLE_APPROVAL_JUDGE_ALLOW_REMOTE": Default("flag", False),
    "NERVA_ROLE_APPROVAL_JUDGE_BASE_URL": _rule("url", "computed: the provider's own address"),
    "NERVA_ROLE_APPROVAL_JUDGE_KEY": _rule("credential", "none: a local judge is asked without a key"),
    "NERVA_ROLE_APPROVAL_JUDGE_MODEL": _rule("text", "none: no judge scores an approval"),
    "NERVA_ROLE_APPROVAL_JUDGE_PROVIDER": Default("choice", "lm-studio"),
    "NERVA_ROLE_APPROVAL_JUDGE_TIMEOUT": Default("float", 20.0),
    "NERVA_ROLE_DEEP_MODEL": _rule("text", "computed: NERVA_DEEP_MODEL"),
    "NERVA_ROLE_VIDEO_ALLOW_REMOTE": Default("flag", False),
    "NERVA_ROLE_VIDEO_BASE_URL": _rule("url", "computed: the provider's own address, else the vision route's"),
    "NERVA_ROLE_VIDEO_EMPTY_RETRIES": Default("int", 0),
    "NERVA_ROLE_VIDEO_FALLBACKS": _rule("json", "none: no second route is tried"),
    "NERVA_ROLE_VIDEO_FALLBACK_1_KEY": _rule("credential", "none: that route is asked without a key"),
    "NERVA_ROLE_VIDEO_FALLBACK_2_KEY": _rule("credential", "none: that route is asked without a key"),
    "NERVA_ROLE_VIDEO_FALLBACK_3_KEY": _rule("credential", "none: that route is asked without a key"),
    "NERVA_ROLE_VIDEO_FALLBACK_4_KEY": _rule("credential", "none: that route is asked without a key"),
    "NERVA_ROLE_VIDEO_KEY": _rule("credential", "computed: the vision key, only when the request address is the same"),
    "NERVA_ROLE_VIDEO_MODEL": _rule("text", "computed: the vision model when the route is the vision route"),
    "NERVA_ROLE_VIDEO_PROVIDER": _rule("choice", "computed: the vision route"),
    "NERVA_ROLE_VIDEO_TRANSIENT_RETRIES": Default("int", 0),
    "NERVA_ROLE_VISION_BASE_URL": _rule("url", "computed: NERVA_VLM_URL, else the provider's own address"),
    "NERVA_ROLE_VISION_EMPTY_RETRIES": Default("int", 0),
    "NERVA_ROLE_VISION_KEY": _rule("credential", "computed: the key of the chosen provider, only at that provider's own address"),
    "NERVA_ROLE_VISION_MODEL": _rule("text", "computed: NERVA_VLM_MODEL, else what the chosen provider offers"),
    "NERVA_ROLE_VISION_PROFILE": Default("text", "default"),
    "NERVA_ROLE_VISION_PROVIDER": _rule("choice", "computed: NERVA_VLM_BACKEND"),
    "NERVA_TERMINAL_SSH_CONNECT_TIMEOUT_S": Default("int", 10),
    "NERVA_TERMINAL_SSH_HOST": Default("flag", False),
    "NERVA_TERMINAL_SSH_HOSTS": _rule("json", "none: no SSH target exists"),
    "NERVA_TERMINAL_SSH_KNOWN_HOSTS": _rule("path", "none: no host is trusted, so no SSH command runs"),
    "NERVA_VLM_BACKEND": _rule("choice", "none: vision is off, unless NERVA_VLM_URL names a server"),
    "NERVA_VLM_KEY": _rule("credential", "none: a local server is asked without a key"),
    "NERVA_VLM_MODEL": _rule("text", "none: LM Studio vision is refused until one is named; a custom server gets qwen2-vl"),
    "NERVA_VLM_PRESET": _rule("choice", "none: coordinates are read as absolute pixels"),
    "NERVA_VLM_URL": _rule("url", "computed: http://localhost:1234/v1 for lmstudio; required for custom"),
    # ── names outside the hub's own namespace ──
    "AUTONOMY_OWNER_CHAT_ID": _rule("text", "computed: the autonomy.owner_chat_id setting"),
    "ANTHROPIC_API_KEY": _rule("credential", "none: Claude is not used"),
    "APPLE_HEALTH_BRIDGE_URL": _rule("url", "none: the health plugin is not configured; the optional health skill asks "
                                             "http://192.168.1.100:8081"),
    "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": _rule("flag", "none: that coding agent's own default"),
    "CURL_CA_BUNDLE": _rule("path", "none: those programs use their own certificates"),
    "DEEPINFRA_API_KEY": _rule("credential", _KEY_UNSET),
    "RAMP_ROUTER_API_KEY": _rule("credential", _KEY_UNSET),
    "ROUTER_API_KEY": _rule("credential", _KEY_UNSET),
    "TOKENPLAN_API_KEY": _rule("credential", _KEY_UNSET),
    "DEEPINFRA_BASE_URL": Default("url", "https://api.deepinfra.com/v1/openai"),
    "DEV_MODE": Default("flag", False),
    "DISABLE_TELEMETRY": _rule("flag", "none: that coding agent's own default"),
    "BACKUP_DIR": _rule("path", "computed: the backups folder of the checkout"),
    "BRAVE_SEARCH_API_KEY": _rule("credential", _KEY_UNSET),
    "ELEVENLABS_API_KEY": _rule("credential", _KEY_UNSET),
    "ELEVENLABS_VOICE_ID": _rule("text", "computed: the shipped voice onwK4e9ZLuTAKqWW03F9"),
    "EMBED_BACKEND": Default("choice", "lmstudio"),
    "EMBED_BASE_URL": Default("url", "http://localhost:1234"),
    "EMBED_CACHE_DIR": _rule("path", "computed: <data root>/embedding_cache/recall"),
    "EMBED_MODEL": _rule("text", "computed: text-embedding-nomic-embed-text-v1.5 on LM Studio, nomic-embed-text on Ollama"),
    "EXA_API_KEY": _rule("credential", _KEY_UNSET),
    "FAL_KEY": _rule("credential", _KEY_UNSET),
    "FISH_AUDIO_API_KEY": _rule("credential", _KEY_UNSET),
    "FISH_AUDIO_MODEL": Default("text", "s1"),
    "FISH_AUDIO_URL": Default("url", "https://api.fish.audio/v1/tts"),
    "FISH_AUDIO_VOICE_ID": _rule("text", "none: the service's own voice, unless the agent's voice names one"),
    "FORWARDED_ALLOW_IPS": Default("list", "127.0.0.1,::1"),
    "GEMINI_API_KEY": _rule("credential", "none: Gemini is not used"),
    "GH_TOKEN": _rule("credential", "none: GitHub is asked without signing in"),
    "GITHUB_TOKEN": _rule("credential", "none: GitHub is asked without signing in"),
    "GMAIL_ACCESS_TOKEN": _rule("credential", "computed: the one the Google sign-in stores"),
    "GOOGLE_CALENDAR_TOKEN": _rule("credential", "computed: the one the Google sign-in stores"),
    "GOOGLE_CLIENT_ID": _rule("credential", "none: Google sign-in cannot start"),
    "GOOGLE_CLIENT_SECRET": _rule("credential", "none: Google sign-in cannot start"),
    "HERMES_SKIN": _rule("text", "none: NERVA_SKIN decides"),
    "HOMEBRIDGE_TOKEN": _rule("credential", "none: Homebridge is asked without a token"),
    "HOMEBRIDGE_URL": Default("url", "http://192.168.1.100:8581"),
    "KNOWLEDGE_GRAPH_BACKEND": Default("choice", "memory"),
    "KREA_API_KEY": _rule("credential", _KEY_UNSET),
    "MEMORY_EMBED_TURNS": Default("flag", False),
    "META_ADS_ACCESS_TOKEN": _rule("credential", _KEY_UNSET),
    "META_ADS_ACCOUNT_ID": _rule("text", "none: the Meta Ads plugin is not configured"),
    "N8N_API_KEY": _rule("credential", _KEY_UNSET),
    "N8N_BASE_URL": _rule("url", "none: the n8n plugin is not configured"),
    "NEO4J_PASSWORD": _rule("credential", "computed: a development default; set your own"),
    "NEO4J_URL": Default("url", "http://localhost:7474"),
    "NEO4J_USER": Default("text", "neo4j"),
    "NERVA_AI_KB_FTS_DB": _rule("path", "none: that database is not searched"),
    "NERVA_AUTOSTART_MEMORY_COPILOT": Default("flag", False),
    "NERVA_AUTO_BUILD_VAULT_INDEX": Default("flag", False),
    "NERVA_BLENDER_EXECUTABLE": _rule("path", "computed: the usual install folders of the system"),
    "NERVA_CODEX_IMAGE_OAUTH_BASE_URL": _rule("url", "none: a sign-in from the environment needs one; one saved in Nerva uses https://chatgpt.com/backend-api/codex"),
    "NERVA_CODEX_IMAGE_OAUTH_ENABLED": Default("flag", False),
    "NERVA_CODEX_IMAGE_OAUTH_TOKEN": _rule("credential", _KEY_UNSET),
    "NERVA_DESKTOP_BACKGROUND_THROTTLING": Default("choice", "disabled"),
    "NERVA_DESKTOP_HUB": Default("choice", "spawn"),
    "NERVA_DESKTOP_HUB_DIR": _rule("path", "computed: the folder in the app's hub-dir.txt, else the checkout that holds the app"),
    "NERVA_DESKTOP_NOTIFICATIONS": Default("flag", True),
    "NERVA_DESKTOP_QUICK_ENTRY": Default("text", "CommandOrControl+Shift+Space"),
    "NERVA_DIR": _rule("path", "computed: ~/nerva"),
    "NERVA_GID": _rule("int", "computed: PGID, else 1000"),
    "NERVA_GODOT_EXECUTABLE": _rule("path", "computed: the usual install folders of the system"),
    "NERVA_HUB_URL": _rule("url", "computed: http:// plus NERVA_HOST and NERVA_PORT; http://127.0.0.1:8080 in the MCP bridge"),
    "NERVA_LANG": _rule("text", "computed: LC_ALL, else LANG"),
    "NERVA_MEMORY_COPILOT_SCRIPT": _rule("path", "computed: memory_copilot_server.py beside NERVA_SECOND_BRAIN_MCP_SCRIPT"),
    "NERVA_MEMORY_COPILOT_SERVICE": _rule("text", "none: any service name is accepted"),
    "NERVA_MEMORY_COPILOT_TOKEN": _rule("credential", "none: the copilot is asked without a token"),
    "NERVA_MEMORY_COPILOT_URL": _rule("url", "none: the copilot is not used"),
    "NERVA_NO_BROWSER": _rule("text", "none: a browser window opens"),
    "NERVA_PUBLIC_PROFILE": Default("flag", False),
    "NERVA_REPO_URL": _rule("url", "computed: this project's GitHub repository"),
    "NERVA_SAVE_TRAJECTORIES": Default("flag", False),
    "NERVA_SECOND_BRAIN_MCP_SCRIPT": _rule("path", "none: the second-brain search is not run"),
    "NERVA_SECOND_BRAIN_PYTHON": _rule("path", "computed: the interpreter that runs the hub"),
    "NERVA_SERVICE_WRAPPER": _rule("choice", "none: systemd, a container or no service"),
    "NERVA_SKIN": _rule("text", "computed: the skin saved in Nerva, else the shipped one"),
    "NERVA_SOURCE_REVISION": _rule("text", "computed: GITHUB_SHA; without either the report is refused"),
    "NERVA_UID": _rule("int", "computed: PUID, else 1000"),
    "NERVA_VAULT_BUILDER_ROOT_SETTING": Default("text", "VAULT_ROOT"),
    "NERVA_VAULT_BUILD_SOURCE_DIRS": _rule("list", "none: the vault itself is watched"),
    "NERVA_VAULT_FTS_BUILD_SCRIPT": _rule("path", "none: no vault database is built"),
    "NERVA_VAULT_FTS_DB": _rule("path", "none: no external database is reported"),
    "NERVA_VAULT_NODE": _rule("path", "none: the project-index generator is not run"),
    "NERVA_VAULT_PROJECTS_SCRIPT": _rule("path", "none: the project-index generator is not run"),
    "NERVA_WORKSPACE_COOKIE_SECURE": Default("choice", "auto"),
    "NERVA_WORKSPACE_OCR_LANG": _rule("text", "computed: eng+ron with the Windows reader, eng with Tesseract"),
    "NERVA_WORKSPACE_SETUP_CODE": _rule("credential", "computed: a code generated on first need, in <data root>/business/setup-code.txt"),
    "NERVA_WORKSPACE_SSO_HEADER": _rule("text", "none: no single sign-on"),
    "NERVA_WORKSPACE_SSO_SECRET": _rule("credential", "none: no single sign-on"),
    "NERVA_YES_PURGE": _rule("path", "none: the uninstaller asks before it deletes data"),
    "OLLAMA_HOST": _rule("url", "computed: the Ollama client's own default, http://127.0.0.1:11434"),
    "OPENAI_API_KEY": _rule("credential", "none: OpenAI is not used"),
    "OPENAI_BASE_URL": Default("url", "https://api.openai.com/v1"),
    "OPENROUTER_BASE_URL": Default("url", "https://openrouter.ai/api/v1"),
    "OPENROUTER_API_KEY": _rule("credential", "none: OpenRouter is not used"),
    "PARALLEL_API_KEY": _rule("credential", _KEY_UNSET),
    "PARALLEL_SEARCH_MODE": Default("choice", "agentic"),
    "PGID": Default("int", 1000),
    "POSTIZ_API_KEY": _rule("credential", _KEY_UNSET),
    "POSTIZ_URL": _rule("url", "none: the Postiz plugin is not configured"),
    "PUID": Default("int", 1000),
    "PYTHON_DOTENV_DISABLED": Default("flag", False),
    "QDRANT_COLLECTION": _rule("text", "computed: jarvis_memory for the default profile, jarvis_memory_<profile> for a named one"),
    "QDRANT_URL": Default("url", "http://localhost:6333"),
    "REQUESTS_CA_BUNDLE": _rule("path", "none: those programs use their own certificates"),
    "REVENUECAT_API_KEY": _rule("credential", _KEY_UNSET),
    "REVENUECAT_PROJECT_ID": _rule("text", "none: the RevenueCat plugin is not configured"),
    "SEARXNG_URL": _rule("url", "none: SearXNG is not used"),
    "SPOTIFY_ACCESS_TOKEN": _rule("credential", "computed: the one the Spotify sign-in stores"),
    "SPOTIFY_CLIENT_ID": _rule("credential", "none: Spotify sign-in cannot start"),
    "SPOTIFY_CLIENT_SECRET": _rule("credential", "none: Spotify sign-in cannot start"),
    "SPOTIFY_REFRESH_TOKEN": _rule("credential", "computed: the one the Spotify sign-in stores"),
    "SSL_CERT_DIR": _rule("path", "none: those programs use their own certificates"),
    "SSL_CERT_FILE": _rule("path", "none: the system's certificates"),
    "SUPERPOWERS_DISABLE_TELEMETRY": _rule("flag", "none: that plugin's own default"),
    "TAVILY_API_KEY": _rule("credential", _KEY_UNSET),
    "TELEGRAM_ALLOWED_CHAT_IDS": _rule("list", "none: any group the bot is in"),
    "TELEGRAM_ALLOWED_USER_IDS": _rule("list", "none: nobody is admitted without pairing"),
    "TELEGRAM_BOT_TOKEN": _rule("credential", "none: the Telegram channel is off"),
    "TELEGRAM_GROUP_ALLOWED_USER_IDS": _rule("list", "none: every admitted sender"),
    "TELEGRAM_GROUP_OBSERVE": Default("flag", False),
    "TELEGRAM_GROUP_REQUIRE_MENTION": Default("flag", True),
    "TELEGRAM_PROXY": _rule("credential", "none: the bot goes out like the rest of the hub (NERVA_PROXY)"),
    "VECTOR_BACKEND": Default("choice", "sqlite"),
    "VECTOR_DIMENSION": _rule("int", "computed: what the configured embedding model gives, else 768"),
    "XAI_API_KEY": _rule("credential", "none: xAI is not used"),
    "XTTS_SERVER_URL": Default("url", "http://localhost:8020/api/tts"),
    "XTTS_SPEAKER_WAV": _rule("path", "computed: a sample under data/voice_clone"),
}

AREAS: tuple[Area, ...] = (
    # ── the front door ──
    Area("Web server", "always",
         "NERVA_HOST NERVA_PORT NERVA_SHUTDOWN_TIMEOUT NERVA_ROOT_PATH NERVA_HUD NERVA_RATE_LIMIT "
         "NERVA_CORS_ORIGINS NERVA_CSP NERVA_DISABLE_CSP NERVA_ALLOWED_HOSTS NERVA_METRICS_ALLOW_ANY_HOST"),
    Area("Web server behind a reverse proxy", "a proxy forwards requests to the hub",
         "NERVA_TRUSTED_PROXIES NERVA_TRUSTED_PROXY"),
    Area("Web server behind a reverse proxy",
         "the hub is started with the uvicorn command instead of serve.py, which leaves this layer off",
         "FORWARDED_ALLOW_IPS", set_in="process"),
    Area("Sign-in to the hub", "always", "NERVA_ADMIN_TOKEN NERVA_USER_TOKEN"),
    Area("Sign-in to the hub", "the hub is reached from another machine",
         "NERVA_ALLOW_INSECURE_BIND NERVA_ALLOW_INSECURE_SIGNIN"),
    Area("Sign-in to the hub", "you sign in from another device with an account at an identity provider",
         "NERVA_OIDC_ISSUER NERVA_OIDC_CLIENT_ID NERVA_OIDC_CLIENT_SECRET NERVA_OIDC_OWNER NERVA_OIDC_NAME"),
    Area("Developer routes", "you develop Nerva itself", "DEV_MODE"),
    # ── where things are, and which configuration holds ──
    Area("Data folders", "always", "NERVA_HOME NERVA_MEMORY_DIR NERVA_USER_HOME NERVA_APP_ROOT NERVA_PROFILE NERVA_KEY_DIR"),
    Area("Data folders", "always", "PYTHON_DOTENV_DISABLED", set_in="process"),
    Area("Administrator-managed configuration", "an administrator manages this machine's Nerva",
         "NERVA_MANAGED NERVA_MANAGED_DIR"),
    Area("Public demo install", "you show Nerva without your own agents and memory", "NERVA_PUBLIC_PROFILE"),
    Area("Facts about this machine", "always",
         "NERVA_CONTAINER NERVA_MACHINE_ID NERVA_ENVIRONMENT_HINT NERVA_SYSTEM_PROFILE NERVA_KEEP_AWAKE"),
    Area("Calendar skill", "the optional calendar skill is installed", "NERVA_TZ"),
    # ── protections ──
    Area("Safety posture", "always",
         "NERVA_HARDENED NERVA_STRICT_EGRESS NERVA_STRICT_LOCAL NERVA_STRICT_MODELS NERVA_SAFE_MODE "
         "NERVA_PERMISSION_LEDGER NERVA_SCANNER_EXTRA_PATTERNS NERVA_CA_BUNDLE NERVA_TLS_INSECURE_TARGETS"),
    Area("The way out", "always", "NERVA_PROXY"),
    Area("The way out", "a proxy is declared", "NERVA_NO_PROXY NERVA_PROXY_RESOLVES"),
    Area("Safety posture", "NERVA_CA_BUNDLE is not set", "SSL_CERT_FILE"),
    Area("Programs Nerva starts", "such a program makes https calls", "CURL_CA_BUNDLE REQUESTS_CA_BUNDLE SSL_CERT_DIR"),
    Area("Audit log", "always", "NERVA_AUDIT_KEY"),
    Area("Secret store", "always", "NERVA_SECRET_KEY NERVA_TOKEN_KEY"),
    Area("Action Kernel and approvals", "always", "NERVA_ACTION_KERNEL NERVA_SMART_DENIAL_BREAKER_THRESHOLD"),
    Area("Action Kernel and approvals", "the Action Kernel is on (NERVA_ACTION_KERNEL)",
         "NERVA_UNIFIED_ACTION_API NERVA_TASK_MEDIATION"),
    Area("Smart guardian for terminal commands", "terminal_run is on (NERVA_TERMINAL_TARGETS)",
         "NERVA_SMART_APPROVALS NERVA_SMART_APPROVAL_DENY NERVA_SMART_APPROVAL_POLICY NERVA_SMART_APPROVAL_TOOLS"),
    Area("Spending limits of a run", "always", "NERVA_BUDGET_MAX_DEPTH NERVA_BUDGET_MAX_TOKENS NERVA_BUDGET_MAX_WALL_SECONDS"),
    Area("Plugins", "always", "NERVA_PLUGIN_LEAST_PRIVILEGE"),
    Area("Plugins", "least privilege is on (NERVA_PLUGIN_LEAST_PRIVILEGE or NERVA_HARDENED)", "NERVA_PLUGIN_GRANTS"),
    # ── models ──
    Area("Local models", "a local model server is used",
         "NERVA_LM_STUDIO_URL NERVA_LM_STUDIO_API_KEY NERVA_OLLAMA_URL NERVA_OLLAMA_API_KEY NERVA_LLM_WARMUP NERVA_AUTO_DEEP NERVA_DEEP_MODEL NERVA_ROLE_DEEP_MODEL "
         "NERVA_LMSTUDIO_CONTROL"),
    Area("Local models", "model control is on (NERVA_LMSTUDIO_CONTROL)", "NERVA_LMSTUDIO_CHAT_CONTROL"),
    Area("Local models", "always", "NERVA_MODEL_MANAGER NERVA_MODEL_INFO NERVA_VRAM_TOTAL_MB"),
    Area("Local models", "the model manager is on (NERVA_MODEL_MANAGER)", "NERVA_VRAM_RESERVE_MB"),
    Area("Model downloads during setup", "NERVA_UNIFIED_ACTION_API and NERVA_ACTION_KERNEL are on too", "NERVA_MODEL_PULL"),
    Area("Models for side jobs", "that job runs and a local model server is used",
         "NERVA_AUX_COMPRESSION_MODEL NERVA_AUX_ONESHOT_MODEL NERVA_AUX_QUERY_REWRITE_MODEL NERVA_AUX_REVIEW_MODEL "
         "NERVA_AUX_SESSION_TITLE_MODEL NERVA_AUX_SOUL_DESCRIPTION_MODEL"),
    Area("Skill acquisition", "you ask Nerva to acquire a new skill",
         "NERVA_AUX_ACQUISITION_CAPABILITY_MODEL NERVA_AUX_ACQUISITION_DRAFT_MODEL NERVA_ACQUISITION_SANDBOX_IMAGE"),
    Area("Cloud models", "strict local mode is off (NERVA_STRICT_LOCAL) and the provider is chosen",
         "ANTHROPIC_API_KEY GEMINI_API_KEY OPENAI_API_KEY OPENROUTER_API_KEY XAI_API_KEY DEEPINFRA_API_KEY DEEPINFRA_BASE_URL "
         "OPENAI_BASE_URL OPENROUTER_BASE_URL RAMP_ROUTER_API_KEY ROUTER_API_KEY TOKENPLAN_API_KEY"),
    Area("Signed model-provider packages", "always", "NERVA_PROVIDER_PLUGINS"),
    Area("Nous account", "you sign in to Nous", "NERVA_NOUS_CLIENT_ID NERVA_NOUS_PORTAL_URL NERVA_NOUS_INFERENCE_BASE_URL NERVA_NOUS_TOOL_GATEWAY_URL"),
    Area("Nous account", "Nous is the vision provider", "NERVA_NOUS_ANTHROPIC_WIRE NERVA_ROLE_VISION_PROFILE"),
    Area("Vision", "Nerva reads an image or a screen",
         "NERVA_VLM_BACKEND NERVA_VLM_URL NERVA_VLM_MODEL NERVA_VLM_KEY NERVA_VLM_PRESET NERVA_ROLE_VISION_PROVIDER "
         "NERVA_ROLE_VISION_MODEL NERVA_ROLE_VISION_BASE_URL NERVA_ROLE_VISION_KEY NERVA_ROLE_VISION_EMPTY_RETRIES"),
    Area("Video understanding", "signed task mediation is on (NERVA_TASK_MEDIATION=enforce)", "NERVA_VIDEO_ANALYSIS"),
    Area("Video understanding", "video analysis is on (NERVA_VIDEO_ANALYSIS)",
         "NERVA_ROLE_VIDEO_PROVIDER NERVA_ROLE_VIDEO_MODEL NERVA_ROLE_VIDEO_BASE_URL NERVA_ROLE_VIDEO_KEY "
         "NERVA_ROLE_VIDEO_ALLOW_REMOTE NERVA_ROLE_VIDEO_FALLBACKS NERVA_ROLE_VIDEO_TRANSIENT_RETRIES "
         "NERVA_ROLE_VIDEO_EMPTY_RETRIES"),
    Area("Video understanding", "that place in NERVA_ROLE_VIDEO_FALLBACKS is used",
         "NERVA_ROLE_VIDEO_FALLBACK_1_KEY NERVA_ROLE_VIDEO_FALLBACK_2_KEY NERVA_ROLE_VIDEO_FALLBACK_3_KEY "
         "NERVA_ROLE_VIDEO_FALLBACK_4_KEY"),
    Area("Video understanding", "video analysis is on and ffmpeg is on PATH", "NERVA_VIDEO_AUTO_PROXY"),
    Area("Approval judge", "a judge model is named (NERVA_ROLE_APPROVAL_JUDGE_MODEL)",
         "NERVA_ROLE_APPROVAL_JUDGE_PROVIDER NERVA_ROLE_APPROVAL_JUDGE_BASE_URL NERVA_ROLE_APPROVAL_JUDGE_KEY "
         "NERVA_ROLE_APPROVAL_JUDGE_ALLOW_REMOTE NERVA_ROLE_APPROVAL_JUDGE_TIMEOUT"),
    Area("Approval judge", "tool calls wait for approval", "NERVA_ROLE_APPROVAL_JUDGE_MODEL"),
    # ── images and video ──
    Area("Local image generation", "always", "NERVA_LOCAL_IMAGE_GENERATION"),
    Area("Local image generation", "local images are on (NERVA_LOCAL_IMAGE_GENERATION)",
         "NERVA_COMFYUI_CHECKPOINT NERVA_COMFYUI_CHECKPOINTS NERVA_COMFYUI_URL NERVA_LOCAL_IMAGE_BACKENDS "
         "NERVA_LOCAL_IMAGE_DEFAULT_BACKEND NERVA_LOCAL_IMAGE_PROVIDERS"),
    Area("Cloud image generation", "the Krea image plugin is on", "KREA_API_KEY"),
    Area("Cloud image generation", "the Codex image plugin is on",
         "NERVA_CODEX_IMAGE_OAUTH_BASE_URL NERVA_CODEX_IMAGE_OAUTH_ENABLED NERVA_CODEX_IMAGE_OAUTH_TOKEN"),
    Area("Cloud video generation", "you make a video in the cloud", "NERVA_VIDEO_PROVIDER FAL_KEY"),
    Area("Media catalog and artifacts", "always", "NERVA_MEDIA_CATALOG NERVA_BINARY_ARTIFACTS"),
    Area("Previews of Blender files", "a .blend file is attached and Blender is installed", "NERVA_BLENDER_EXECUTABLE"),
    # ── memory ──
    Area("Memory search", "always", "VECTOR_DIMENSION EMBED_BACKEND EMBED_BASE_URL EMBED_CACHE_DIR EMBED_MODEL"),
    Area("Memory search", "the memory.vector_backend setting is environment", "VECTOR_BACKEND"),
    Area("Memory search", "search memory is not off", "MEMORY_EMBED_TURNS"),
    Area("Memory search", "the embedding engine is Ollama (EMBED_BACKEND=ollama), or in the standalone Jarvis OS app",
         "OLLAMA_HOST"),
    Area("Memory search", "search memory is kept in Qdrant, or you move it there", "QDRANT_COLLECTION QDRANT_URL"),
    Area("Knowledge graph", "always", "KNOWLEDGE_GRAPH_BACKEND"),
    Area("Knowledge graph", "the graph is kept in Neo4j (KNOWLEDGE_GRAPH_BACKEND=neo4j)", "NEO4J_URL NEO4J_USER NEO4J_PASSWORD"),
    Area("Memory import and capture", "always", "NERVA_PASSIVE_CAPTURE NERVA_PROVENANCE"),
    Area("Personal Drive import", "rclone is on PATH", "NERVA_DRIVE_AI_REMOTE"),
    Area("Personal Drive import", "a remote is named (NERVA_DRIVE_AI_REMOTE)",
         "NERVA_DRIVE_AI_DEST NERVA_DRIVE_AI_FLAGS NERVA_DRIVE_AI_MODE NERVA_DRIVE_AI_SYNC"),
    Area("Personal Drive import", "the import runs at start (NERVA_DRIVE_AI_SYNC)", "NERVA_DRIVE_AI_INDEX"),
    Area("Vault interface at /os/", "you open /os/",
         "NERVA_OS_ALLOW_HARDLINKS NERVA_OS_INBOX_SUBDIR NERVA_OS_INDEX_DB NERVA_OS_MASK_VAULT_PATH "
         "NERVA_OS_REPOSITORY_DOCS NERVA_OS_VAULT_EXCLUDE NERVA_OS_VAULT_INBOX "
         "NERVA_OS_VAULT_INCLUDE NERVA_OS_VAULT_PATH NERVA_OS_PROJECT_INDEX"),
    Area("Vault interface at /os/", "a vault map is used", "NERVA_OS_VAULT_MAP_PATH NERVA_OS_VAULT_MAP_SCHEMA"),
    Area("Vault interface at /os/", "the project index is on (NERVA_OS_PROJECT_INDEX)",
         "NERVA_OS_PROJECT_INDEX_PATH NERVA_OS_PROJECT_INDEX_SCHEMA NERVA_OS_PROJECT_REGISTER_DIR"),
    Area("Vault index built by your own script", "a builder script is named (NERVA_VAULT_FTS_BUILD_SCRIPT)",
         "NERVA_AUTO_BUILD_VAULT_INDEX NERVA_VAULT_BUILDER_ROOT_SETTING NERVA_VAULT_BUILD_SOURCE_DIRS NERVA_VAULT_NODE "
         "NERVA_VAULT_PROJECTS_SCRIPT"),
    Area("Vault index built by your own script", "NERVA_AUTO_BUILD_VAULT_INDEX is on", "NERVA_VAULT_FTS_BUILD_SCRIPT"),
    Area("Second-brain search", "you keep an external second brain on this machine",
         "NERVA_SECOND_BRAIN_MCP_SCRIPT NERVA_SECOND_BRAIN_PYTHON NERVA_AI_KB_FTS_DB NERVA_VAULT_FTS_DB "
         "NERVA_MEMORY_COPILOT_URL"),
    Area("Second-brain search", "the memory copilot is used (NERVA_MEMORY_COPILOT_URL)",
         "NERVA_AUTOSTART_MEMORY_COPILOT NERVA_MEMORY_COPILOT_SCRIPT NERVA_MEMORY_COPILOT_SERVICE NERVA_MEMORY_COPILOT_TOKEN"),
    # ── agents, skills, automation ──
    Area("Agents", "always", "NERVA_SOUL_MAX_CHARS NERVA_SAVE_TRAJECTORIES NERVA_SUBAGENT_SPAWN_LOG"),
    Area("Skills", "a skill is installed or loaded",
         "NERVA_REQUIRE_REVIEWED_SKILLS NERVA_REQUIRE_SIGNED_SKILLS NERVA_SKILL_ENVIRONMENTS NERVA_SKILL_HISTORY "
         "NERVA_SKILL_SIGNING_KEY"),
    Area("Hooks", "a hook you approved exists", "NERVA_HOOKS NERVA_HOOKS_MAX_TIMEOUT_S"),
    Area("Background work", "always", "NERVA_TASK_MAX_SECONDS NERVA_WORKFLOW_PERSIST NERVA_COMPANY_MODE"),
    Area("Background work", "you approve such an action",
         "NERVA_SOCIAL_LIVE NERVA_WRITEBACK_LIVE"),
    Area("Phone calls", "NERVA_CALL_CONFIG names a provider", "NERVA_CALL_LIVE"),
    Area("Phone calls", "live calls are on (NERVA_CALL_LIVE)", "NERVA_CALL_CONFIG"),
    Area("Background work", "a GitHub repository is watched", "NERVA_ORACLE_WATCH"),
    Area("Hermes runtime", "the runtime was installed with scripts/hermes_runtime.py", "NERVA_HERMES_ENABLED"),
    Area("Hermes runtime", "the hub starts its Hermes worker",
         "NERVA_HERMES_BRIDGE_TOKEN NERVA_HERMES_BRIDGE_URL NERVA_HERMES_GENERATION", effect="internal", set_in="process"),
    # ── tools on this machine ──
    Area("File tools", "always", "NERVA_FILE_TOOLS"),
    Area("File tools", "the file tools are on (NERVA_FILE_TOOLS)", "NERVA_FILE_WRITE_ROOTS NERVA_FILE_MAX_BYTES"),
    Area("File tools", "the file tools or video analysis are on", "NERVA_FILE_ROOTS"),
    Area("File browser", "you open Files in the HUD", "NERVA_FILE_BROWSER_DIRS NERVA_FILE_BROWSER_MAX_BYTES"),
    Area("Terminal commands", "the Action Kernel is on (NERVA_ACTION_KERNEL); Docker targets work without it", "NERVA_TERMINAL_TARGETS"),
    Area("Terminal commands", "terminal_run is on (NERVA_TERMINAL_TARGETS)",
         "NERVA_TERMINAL_LOCAL_HOST NERVA_TERMINAL_SSH_HOST NERVA_TERMINAL_TIMEOUT_S"),
    Area("Terminal commands", "commands may run on this machine (NERVA_TERMINAL_LOCAL_HOST)",
         "NERVA_TERMINAL_LOCAL_ROOTS NERVA_TERMINAL_CHECKPOINTS"),
    Area("Terminal commands", "commands may run over SSH (NERVA_TERMINAL_SSH_HOST)",
         "NERVA_TERMINAL_SSH_HOSTS NERVA_TERMINAL_SSH_KNOWN_HOSTS NERVA_TERMINAL_SSH_CONNECT_TIMEOUT_S"),
    Area("Code execution", "the hub runs code for you", "NERVA_EXEC_TEMP_DIR"),
    Area("Code execution", "wasmtime is installed", "NERVA_WASM_PYTHON"),
    Area("Language servers", "a file in a trusted project is changed", "NERVA_LSP"),
    Area("Language servers", "language servers are on (NERVA_LSP)",
         "NERVA_LSP_DISABLED NERVA_LSP_IDLE_SECONDS NERVA_LSP_REQUIRE_SANDBOX NERVA_LSP_TIMEOUT_SECONDS NERVA_LSP_TOOLS_DIR"),
    Area("Language servers", "language servers are on (NERVA_LSP)", "NERVA_LSP_MEMORY_MB", platforms=("linux", "macos")),
    Area("Browser operator", "NERVA_UNIFIED_ACTION_API and NERVA_ACTION_KERNEL are on and NERVA_TASK_MEDIATION is enforce",
         "NERVA_PLAYWRIGHT_HOST"),
    Area("Browser operator", "the browser operator is on (NERVA_PLAYWRIGHT_HOST)",
         "NERVA_BROWSER_ALLOWED_DOMAINS NERVA_BROWSER_ALLOW_PRIVATE_URLS NERVA_PLAYWRIGHT_BROWSER NERVA_PLAYWRIGHT_DOWNLOAD_DIR "
         "NERVA_PLAYWRIGHT_HEADLESS"),
    Area("Browser operator", "a remote browser is used", "NERVA_BROWSER_BROKER_ALLOW_LOOPBACK_HTTP"),
    Area("Desktop operator", "NERVA_DESKTOP_HOST and NERVA_DESKTOP_ISOLATED are both on", "NERVA_DESKTOP_HOST NERVA_DESKTOP_ISOLATED"),
    Area("Web search", "always",
         "NERVA_WEB_BACKEND NERVA_WEB_PROVIDER_TIER NERVA_WEB_RESCUE NERVA_WEB_BLOCKED_DOMAINS SEARXNG_URL TAVILY_API_KEY "
         "BRAVE_SEARCH_API_KEY EXA_API_KEY PARALLEL_API_KEY"),
    Area("Web search", "Parallel answers the search (PARALLEL_API_KEY)", "PARALLEL_SEARCH_MODE"),
    Area("MCP servers", "an MCP server is saved",
         "NERVA_MCP_AUTOCONNECT NERVA_MCP_HTTP_CLIENT NERVA_MCP_STDIO_ENV_BASELINE NERVA_MCP_SAMPLING_DAILY_TOKENS"),
    Area("MCP servers", "the baseline is on (NERVA_MCP_STDIO_ENV_BASELINE)", "NERVA_MCP_STDIO_ALLOWED_ENV"),
    Area("Nerva as an MCP server", "an MCP client connects to the hub", "NERVA_MCP_ROUTE_TOOLS"),
    Area("Nerva as an MCP server", "route tools are on (NERVA_MCP_ROUTE_TOOLS) and NERVA_HARDENED is off", "NERVA_MCP_MUTATING_TOOLS"),
    Area("Editors over ACP", "an editor is connected with nerva acp", "NERVA_ACP_MCP_TRUST"),
    Area("Editors over ACP", "an editor is connected with nerva acp", "NERVA_ACP_PERMISSION_TIMEOUT",
         effect="command", set_in="process"),
    # ── people and channels ──
    Area("Chat channels", "a chat channel is connected",
         "NERVA_CHANNEL_BACKFILL_MAX NERVA_CHANNEL_BACKFILL_WINDOW_S NERVA_CHANNEL_LATE_DELIVERY_S NERVA_CHANNEL_OPEN "
         "NERVA_CHANNEL_PAIRING NERVA_CHANNEL_SEND_RATE NERVA_CHANNEL_SEND_RATES NERVA_INBOUND_BATCH_MAX_MS "
         "NERVA_INBOUND_BATCH_MS NERVA_MEDIA_DELIVERY_DIRS NERVA_MEDIA_DELIVERY_MAX_BYTES"),
    Area("Telegram", "always", "TELEGRAM_BOT_TOKEN"),
    Area("Telegram", "the bot is connected (TELEGRAM_BOT_TOKEN)", "TELEGRAM_ALLOWED_USER_IDS TELEGRAM_PROXY AUTONOMY_OWNER_CHAT_ID"),
    Area("Telegram groups", "the bot is in a group",
         "TELEGRAM_ALLOWED_CHAT_IDS TELEGRAM_GROUP_ALLOWED_USER_IDS TELEGRAM_GROUP_OBSERVE TELEGRAM_GROUP_REQUIRE_MENTION"),
    Area("Chat rooms", "you use rooms", "NERVA_HOST_ID NERVA_ROOM_PEERS"),
    Area("Chat rooms", "rooms span machines (NERVA_ROOM_PEERS)", "NERVA_ROOM_PEERS_ALLOW_HTTP NERVA_ROOM_FENCING_SECRET"),
    Area("Agent-to-agent endpoint", "always", "NERVA_A2A_ENABLED"),
    Area("Agent-to-agent endpoint", "the endpoint is on (NERVA_A2A_ENABLED)", "NERVA_A2A_HOST NERVA_A2A_KEY NERVA_A2A_PORT"),
    Area("Sync between your devices", "a key is set (NERVA_E2E_SYNC_KEY)", "NERVA_E2E_SYNC"),
    Area("Sync between your devices", "sync is on (NERVA_E2E_SYNC)",
         "NERVA_E2E_SYNC_DIR NERVA_E2E_SYNC_KEY NERVA_DEVICE_LABEL"),
    Area("Sync between your devices", "sync is on (NERVA_E2E_SYNC), or you use chat rooms", "NERVA_DEVICE_ID"),
    # ── voice and media ──
    Area("Voice", "you speak to Nerva", "NERVA_STT_BEAM_SIZE NERVA_STT_COMPUTE_TYPE NERVA_MIC_MUTED"),
    Area("Voice", "always", "NERVA_VOICE_COMMANDS"),
    Area("Voice", "voice commands are on (NERVA_VOICE_COMMANDS)", "NERVA_VOICE_COMMAND_TIMEOUT_S"),
    Area("Voice", "a program of yours builds the room voice server", "NERVA_ROOM_AWARE_VOICE"),
    Area("Voice", "an agent's voice is set to ElevenLabs, or in the standalone Jarvis OS app", "ELEVENLABS_API_KEY"),
    Area("Standalone Jarvis OS app", "you run apps/jarvis-os/server.py", "ELEVENLABS_VOICE_ID", effect="command", set_in="process"),
    Area("Voice", "an agent's voice is set to Fish Audio",
         "FISH_AUDIO_API_KEY FISH_AUDIO_MODEL FISH_AUDIO_URL FISH_AUDIO_VOICE_ID"),
    Area("Voice", "an agent's voice is set to XTTS", "XTTS_SERVER_URL XTTS_SPEAKER_WAV"),
    Area("Media director", "always", "NERVA_MEDIA_DIRECTOR"),
    Area("Media director", "the media director is on (NERVA_MEDIA_DIRECTOR)",
         "NERVA_MEDIA_DRIVERS NERVA_MEDIA_PRESENCE_ROOM NERVA_MEDIA_ROOTS NERVA_MEDIA_URL_ALLOWLIST"),
    # ── connected accounts and services ──
    Area("Google account", "you connect Gmail or Calendar",
         "GMAIL_ACCESS_TOKEN GOOGLE_CALENDAR_TOKEN GOOGLE_CLIENT_ID GOOGLE_CLIENT_SECRET"),
    Area("Spotify account", "you connect Spotify",
         "SPOTIFY_ACCESS_TOKEN SPOTIFY_CLIENT_ID SPOTIFY_CLIENT_SECRET SPOTIFY_REFRESH_TOKEN"),
    Area("Apple Health plugin", "you run the bridge on your network", "APPLE_HEALTH_BRIDGE_URL"),
    Area("Homebridge plugin", "you run Homebridge", "HOMEBRIDGE_URL HOMEBRIDGE_TOKEN"),
    Area("n8n plugin", "you run n8n", "N8N_BASE_URL N8N_API_KEY"),
    Area("Meta Ads plugin", "you connect Meta Ads", "META_ADS_ACCESS_TOKEN META_ADS_ACCOUNT_ID"),
    Area("Postiz plugin", "you run Postiz", "POSTIZ_URL POSTIZ_API_KEY"),
    Area("RevenueCat plugin", "you connect RevenueCat", "REVENUECAT_API_KEY REVENUECAT_PROJECT_ID"),
    Area("GitHub", "the Oracle bridge reads a repository, or a maintenance script runs", "GITHUB_TOKEN"),
    Area("GitHub", "a maintenance script under scripts/ runs and GITHUB_TOKEN is not set", "GH_TOKEN",
         effect="command", set_in="process"),
    # ── Nerva Workspace ──
    Area("Nerva Workspace", "always", "NERVA_WORKSPACE"),
    Area("Nerva Workspace", "the workspace is on (NERVA_WORKSPACE)",
         "NERVA_WORKSPACE_COOKIE_SECURE NERVA_WORKSPACE_KILLABLE_EXTRACTION NERVA_WORKSPACE_MAX_CONCURRENT_LLM "
         "NERVA_WORKSPACE_MAX_UPLOAD_MB NERVA_WORKSPACE_SCHEDULER NERVA_WORKSPACE_SESSION_IDLE_HOURS "
         "NERVA_WORKSPACE_SESSION_MAX_DAYS NERVA_WORKSPACE_SETUP_CODE"),
    Area("Nerva Workspace", "NERVA_WORKSPACE and NERVA_WORKSPACE_KILLABLE_EXTRACTION are on", "NERVA_WORKSPACE_OCR"),
    Area("Nerva Workspace", "scanned pages are read (NERVA_WORKSPACE_OCR)", "NERVA_WORKSPACE_OCR_LANG"),
    Area("Nerva Workspace", "a proxy signs people in; the header and the shared secret are both needed",
         "NERVA_WORKSPACE_SSO_HEADER NERVA_WORKSPACE_SSO_SECRET"),
    # ── logs, backups, updates, the runtime beside the hub ──
    Area("Logs", "always", "NERVA_LOG_FILE NERVA_LOG_LEVEL NERVA_LOG_REDACTION"),
    Area("Logs", "the log is written to a file", "NERVA_LOG_BACKUPS NERVA_LOG_MAX_MB"),
    Area("Usage statistics kept on this machine", "always", "NERVA_ANALYTICS_MAX_EVENTS"),
    Area("Backup and restore", "a backup is made, checked or restored",
         "NERVA_BACKUP_KEY NERVA_BACKUP_MAX_BYTES NERVA_BACKUP_MAX_MEMBERS NERVA_BACKUP_QUICK_KEEP "
         "NERVA_RESTORE_RUNTIME_WAIT_SECONDS NERVA_RESTORE_STAGE_TTL_HOURS"),
    Area("Backup and restore", "you run scripts/backup-data.sh, or backup-data.ps1 on Windows", "BACKUP_DIR",
         effect="command", set_in="process"),
    Area("Forget me and deleted chats", "you delete a chat or everything",
         "NERVA_FORGET_ARCHIVE_DIR NERVA_FORGET_ARCHIVE_KEEP NERVA_SESSION_BACKUP_KEEP"),
    Area("Updates", "the hub updates itself", "NERVA_UPDATE_VERIFY_SECONDS"),
    Area("Updates", "an updated hub has not proved itself yet", "NERVA_UPDATE_MAX_BOOTS", set_in="process"),
    Area("Updates", "the hub restarts itself in an interactive Windows session", "NERVA_RESTART_PREDECESSOR_WAIT_SECONDS",
         set_in="process", platforms=("windows",)),
    Area("Updates", "the hub restarts itself under systemd", "NERVA_SELF_RESTART", effect="internal", set_in="process",
         platforms=("linux",)),
    Area("Runtime coordinator", "scripts/coordinator.py runs beside the hub",
         "NERVA_RUNTIME_COORDINATOR NERVA_RUNTIME_CYCLE_SECONDS NERVA_RUNTIME_LOG NERVA_RUNTIME_RESTORE_GRACE_SECONDS "
         "NERVA_RUNTIME_RESTORE_POLL NERVA_RUNTIME_STATE", effect="service"),
    Area("Runtime coordinator", "scripts/runtime_supervisor.py keeps it running", "NERVA_RUNTIME_RESPAWN_DELAY",
         effect="service", set_in="process"),
    Area("Background service", "a service or package starts the hub", "NERVA_SERVICE_WRAPPER", effect="internal",
         set_in="managed", platforms=("macos", "windows")),
    # ── the command line, the desktop app, the installers ──
    Area("Command line", "you use nerva", "NERVA_HUB_URL NERVA_CHAT_EDITOR NERVA_CHAT_HISTORY NERVA_SKIN HERMES_SKIN", effect="command", set_in="process"),
    Area("Desktop app", "you use the desktop app",
         "NERVA_DESKTOP_HUB NERVA_DESKTOP_HUB_DIR NERVA_LANG NERVA_DESKTOP_NOTIFICATIONS NERVA_DESKTOP_QUICK_ENTRY",
         effect="desktop", set_in="process"),
    Area("Desktop app", "you use the desktop app (macOS 14 or later)", "NERVA_DESKTOP_BACKGROUND_THROTTLING",
         effect="desktop", set_in="process", platforms=("macos",)),
    Area("Start script", "you start Nerva with start.sh or START.bat", "NERVA_NO_BROWSER", effect="launcher", set_in="process"),
    Area("Installer", "install.sh is run on its own, outside a checkout", "NERVA_DIR NERVA_REPO_URL", effect="install",
         set_in="process", platforms=("linux", "macos")),
    Area("Uninstaller", "UNINSTALL.bat is told to delete data", "NERVA_YES_PURGE", effect="install", set_in="process",
         platforms=("windows",)),
    Area("Docker image", "Nerva runs in its container", "NERVA_UID NERVA_GID", effect="container"),
    Area("Docker image", "Nerva runs in its container and NERVA_UID or NERVA_GID is not set", "PUID PGID", effect="container"),
    # ── development and evidence ──
    Area("Godot bridge", "an MCP client starts scripts/mcp_godot_bridge.py", "NERVA_GODOT_EXECUTABLE", effect="command", set_in="process"),
    Area("Evaluation", "you run the companion eval gate",
         "NERVA_EVAL_LIVE NERVA_EVAL_LIVE_MIN_SCORE NERVA_EVAL_LIVE_MODEL NERVA_EVAL_LIVE_URL NERVA_EVAL_STORE",
         effect="command", set_in="process"),
    Area("Evaluation", "you run the reality harness", "NERVA_REALITY_HARNESS", effect="command"),
    Area("Evaluation", "a scheduled or continuity report is made", "NERVA_SOURCE_REVISION", effect="command", set_in="process"),
    Area("Project maintenance", "scripts/status_sync.py runs", "NERVA_LATEST_CI_COMMIT", effect="command", set_in="process"),
    Area("Tests", "Nerva's own tests run", "NERVA_TESTING NERVA_FAULT_INJECT NERVA_RUNTIME_FAKE_LLM", effect="test"),
    Area("Programs Nerva starts", "a skill or script of yours reads it", "NERVA_ENV"),
    Area("Coding agents on this machine", "such an agent runs in this checkout",
         "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC DISABLE_TELEMETRY SUPERPOWERS_DISABLE_TELEMETRY", effect="agent"),
)

#: The area of a cloud provider key ``hermes_provider_table`` lists: measured, not repeated here.
PROVIDER_AREA = Area("Cloud models", "the provider is chosen with llm.compatible_provider and strict local mode is off", "")
KEY_UNSET = _rule("credential", _KEY_UNSET)

#: The members of the families whose names are built at run time, by full name: what each is
#: for. (The other variables' purposes are in ``scripts/gen_env_registry.py``.)
FAMILY_PURPOSES = {
    "NERVA_ROLE_APPROVAL_JUDGE_ALLOW_REMOTE": "Allow the approval judge to be a model that is not on this machine: the tool call it "
                                              "scores, with its arguments, is sent there.",
    "NERVA_ROLE_APPROVAL_JUDGE_BASE_URL": "Address of the server that runs the approval judge.",
    "NERVA_ROLE_APPROVAL_JUDGE_KEY": "The only key a judge address ever receives.",  # nosec B105 - what it is, not a value
    "NERVA_ROLE_APPROVAL_JUDGE_MODEL": "Model that scores a queued tool call from 0 to 100 as advice on its approval card; active "
                                       "means the model already loaded.",
    "NERVA_ROLE_APPROVAL_JUDGE_PROVIDER": "Who serves the approval judge: lm-studio, ollama or openai-compatible.",
    "NERVA_ROLE_APPROVAL_JUDGE_TIMEOUT": "Seconds the approval judge may take, at most 60; the card is shown without a score after that.",
    "NERVA_ROLE_DEEP_MODEL": "Model of the deep slot that heavy requests go to on the local backend.",
    "NERVA_ROLE_VIDEO_ALLOW_REMOTE": "Allow video_analyze to send a video to a model that is not on this machine; the call and the "
                                     "Video analysis consent must allow it too.",
    "NERVA_ROLE_VIDEO_BASE_URL": "Address of the server that runs the video model.",
    "NERVA_ROLE_VIDEO_EMPTY_RETRIES": "How often an empty video answer restarts the approved routes (0 or 1).",
    "NERVA_ROLE_VIDEO_FALLBACKS": "Up to four further provider, model and address records video_analyze may try, in order.",
    "NERVA_ROLE_VIDEO_FALLBACK_1_KEY": "Key of the first record in NERVA_ROLE_VIDEO_FALLBACKS.",  # nosec B105 - what it is, not a value
    "NERVA_ROLE_VIDEO_FALLBACK_2_KEY": "Key of the second record in NERVA_ROLE_VIDEO_FALLBACKS.",  # nosec B105 - what it is, not a value
    "NERVA_ROLE_VIDEO_FALLBACK_3_KEY": "Key of the third record in NERVA_ROLE_VIDEO_FALLBACKS.",  # nosec B105 - what it is, not a value
    "NERVA_ROLE_VIDEO_FALLBACK_4_KEY": "Key of the fourth record in NERVA_ROLE_VIDEO_FALLBACKS.",  # nosec B105 - what it is, not a value
    "NERVA_ROLE_VIDEO_KEY": "Key sent to the video model's address.",  # nosec B105 - what it is, not a value
    "NERVA_ROLE_VIDEO_MODEL": "Model that reads a video for video_analyze.",
    "NERVA_ROLE_VIDEO_PROVIDER": "Who serves the video model: lm-studio, openai-compatible, gemini or openrouter.",
    "NERVA_ROLE_VIDEO_TRANSIENT_RETRIES": "How often the first video route is asked again after a dropped connection or a server "
                                          "error (0 or 1).",
    "NERVA_ROLE_VISION_BASE_URL": "Address of the server that runs the vision model.",
    "NERVA_ROLE_VISION_EMPTY_RETRIES": "How often the same vision model is asked again after an empty answer (0 or 1).",
    "NERVA_ROLE_VISION_KEY": "Key sent to NERVA_ROLE_VISION_BASE_URL when that is not the provider's own address.",  # nosec B105 - what it is, not a value
    "NERVA_ROLE_VISION_MODEL": "Model that reads screenshots, documents and images.",
    "NERVA_ROLE_VISION_PROFILE": "Signed-in Nous account profile the vision model is asked through.",
    "NERVA_ROLE_VISION_PROVIDER": "Who serves the vision model: lm-studio, openai-compatible, openrouter, deepinfra, nous or auto. "
                                  "A cloud provider receives the pictures you ask about.",
    "NERVA_TERMINAL_SSH_CONNECT_TIMEOUT_S": "Seconds an SSH connection for terminal_run may take to open, at most 120.",
    "NERVA_TERMINAL_SSH_HOST": "Let approved terminal_run commands run on the SSH machines of NERVA_TERMINAL_SSH_HOSTS.",
    "NERVA_TERMINAL_SSH_HOSTS": "The SSH machines terminal_run may use: a JSON object of target name to user, hostname, port, "
                                "identity_file and roots.",
    "NERVA_TERMINAL_SSH_KNOWN_HOSTS": "OpenSSH known_hosts file that says which SSH machines are genuine.",
    "NERVA_VLM_BACKEND": "Local vision server: lmstudio or custom (vLLM, llama.cpp); NERVA_ROLE_VISION_PROVIDER wins when set.",
    "NERVA_VLM_KEY": "Key sent to NERVA_VLM_URL.",  # nosec B105 - what it is, not a value
    "NERVA_VLM_MODEL": "Vision model id as the local server lists it; NERVA_ROLE_VISION_MODEL wins when set.",
    "NERVA_VLM_PRESET": "Known screen-reading model whose way of giving coordinates Nerva should expect: qwen3-vl-4b, qwen3-vl-8b, "
                        "ui-tars-1.5-7b, holo-3.1-35b-a3b or qwen3.8-27b.",
    "NERVA_VLM_URL": "Address of the local vision server; NERVA_ROLE_VISION_BASE_URL wins when set.",
}

#: Names no scan finds, because the code takes them from a table or a script reads them under
#: another name than ``NERVA_``: each with the file that holds the name (the generator looks)
#: and the place in it. Everything else is found: leave it out here.
ALSO_READ = {
    "BACKUP_DIR": "scripts/backup-data.sh DEST",
    "HERMES_SKIN": "agents/core/skins.py active_skin_name",
    "SSL_CERT_DIR": "agents/core/tls_trust.py CA_DIR_VARIABLE",
    "CURL_CA_BUNDLE": "agents/core/tls_trust.py CA_FILE_VARIABLES",
    "REQUESTS_CA_BUNDLE": "agents/core/tls_trust.py CA_FILE_VARIABLES",
}

_SYSTEM = "set by the operating system or the terminal"
_CI = "set by the CI runner"
_CHILD = "Nerva hands it to a process it starts; an owner's value is not read"
_WORKER = "the task context of an upstream Kanban worker, set by the dispatcher that starts it"

#: Names the code reads that are not configuration of Nerva, each with why it is not listed.
NOT_PUBLIC: dict[str, str] = {
    **dict.fromkeys((
        "APPDATA", "COLORFGBG", "COLORTERM", "DBUS_SESSION_BUS_ADDRESS", "DISPLAY", "HOME", "INIT_CWD", "INVOCATION_ID",
        "JOURNAL_STREAM", "KITTY_WINDOW_ID", "KUBERNETES_SERVICE_HOST", "LAUNCHD_SOCKET", "LC_ALL", "LC_TERMINAL",
        "LD_PRELOAD",
        "LOCALAPPDATA", "NOTIFY_SOCKET", "NO_COLOR", "PATH", "PATHEXT", "PREFIX", "PROGRAMDATA", "PROGRAMFILES", "S6_CMD_ARG0",
        "S6_VERSION", "STY", "SYSTEMD_EXEC_PID", "SYSTEMROOT", "TERM", "TERMUX_VERSION", "TERM_PROGRAM", "TMUX", "VTE_VERSION",
        "WATCHDOG_PID", "WATCHDOG_USEC", "WAYLAND_DISPLAY", "WINDIR", "WSL_DISTRO_NAME", "WSL_INTEROP", "XDG_CACHE_HOME",
        "XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_RUNTIME_DIR", "XDG_SESSION_TYPE", "XPC_SERVICE_NAME", "ZELLIJ"), _SYSTEM),
    **dict.fromkeys(("PLAYWRIGHT_BROWSERS_PATH", "UVICORN_FORWARDED_ALLOW_IPS", "UVICORN_PROXY_HEADERS"),
                    "another program's own setting, which Nerva only looks at to describe what that program does"),
    **dict.fromkeys((
        "GITHUB_EVENT_PATH", "GITHUB_REPOSITORY", "GITHUB_RUN_ATTEMPT", "GITHUB_RUN_ID", "GITHUB_SERVER_URL",
        "GITHUB_STEP_SUMMARY", "PR_BODY", "PR_TITLE", "PYTEST_CURRENT_TEST", "RUNNER_TRACKING_ID"), _CI),
    **dict.fromkeys((
        "DOCKER_API_VERSION", "GIT_ALLOW_PROTOCOL", "GIT_OPTIONAL_LOCKS", "HERMES_DASHBOARD_SESSION_TOKEN", "HERMES_HOME", "NODE_EXTRA_CA_CERTS",
        "OP_BIOMETRIC_UNLOCK_ENABLED", "OP_CACHE", "PIP_CERT", "PYTHONHASHSEED", "PYTHONIOENCODING", "PYTHONPATH", "PYTHONUTF8",
        "NERVA_BACKGROUND_PROGRAM", "NERVA_CREDENTIAL_GATEWAY", "NERVA_DESKTOP_SHELL_PID", "NERVA_RESTART_PREDECESSOR",
        "NERVA_SKILL_CREDENTIALS",
        "NERVA_WORKSPACE_JOB_NONCE"), _CHILD),
    **dict.fromkeys(("NERVA_SESSION_ID", "NERVA_SKILL_DIR"), "a placeholder a skill's text may hold, filled in by Nerva"),
    "NERVA_SMS_AUTH_TOKEN": "a retired name, kept so its value never reaches a program Nerva starts",  # nosec B105 - what it is, not a value
    **dict.fromkeys(("NERVA_TEXT", "NERVA_WS_ADMIN_SESSION", "NERVA_WS_SESSION"),
                    "a word in Nerva's own code or in a shell snippet, not a variable"),
    **dict.fromkeys(("HERMES_KANBAN_CLAIM_LOCK", "HERMES_KANBAN_RUN_ID", "HERMES_KANBAN_TASK", "HERMES_TENANT"), _WORKER),
}
