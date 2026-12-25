"""H595 environment names allowed into an execute_code interpreter.

The host calls ``declare`` only after a successful owner-vouched SKILL.md view.
The registry stores names, never values. A fresh validator can bind a declaration
to the exact skill/catalog/trust snapshot that was viewed. The spawn path resolves
names in its trusted invocation scope and supplies a scoped value reader to
``prepare_code_env`` before starting the interpreter.

H342 (G20 review): the values the owner stores for a skill (``skills/skill_secrets``)
never enter this environment. An interpreter runs code the model wrote, and a
``skill_view`` that declares names can be the model's own call, so only the hub's
environment (the owner's ``.env``) is read here, as before.

H499: this module also holds the one denylist for PERSISTENT environment writes
(:func:`persistent_write_refusal`). A settings surface that stores a value and later puts it
in the hub's own process environment asks it before it stores anything and before a start
places a stored value: ``integration_keys`` (the Integrations panel's keys and choices, the
Channels panel's secrets) and ``channel_config`` (the Channels panel's plain settings). The
owner's ``.env`` line editor (``owner_config``, H268) asks it at the write
(:func:`check_env_file_write`), whatever its own table of names declares. Like
Hermes' ``.env`` writer, the rule applies to a write only: a value the operator sets outside
the hub keeps working.

H270: the same list decides which names a setting or a skill may have handed to a child
(:func:`grantable`): the passthrough setting, a skill's declared variables and the question
that asks the owner to type one. One of those names an older build stored is no longer
handed over, and the log names it once.
"""

from __future__ import annotations

import logging
import math
import re
import time
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from itertools import islice
from threading import RLock

from agents.core.llm.hermes_provider_table import ADOPTED_MODEL_PROVIDER_KEYS

logger = logging.getLogger("jarvis.code_env")

_NAME = re.compile(r"[A-Z_][A-Z0-9_]{0,127}\Z")
_MAX_ID_LENGTH = 256

# These are location/context hints already passed by Nerva's scrub_child_env and
# Hermes' _HERMES_CHILD_ALLOWED. A broad JARVIS_/HERMES_ prefix is never safe.
_OPERATIONAL_NAMES = frozenset({
    "JARVIS_HOME", "JARVIS_PROFILE", "JARVIS_ENV",
    "HERMES_HOME", "HERMES_PROFILE", "HERMES_CONFIG", "HERMES_ENV",
    "HERMES_DELEGATED_CHILD_CONTEXT",
})

# Exact Hermes-managed provider, tool and gateway values from the pinned donor's
# local_env_policy.py, with Nerva provider-registry additions. A declared skill
# cannot re-grant one of these (GHSA-rhgp-j443-p4rf). Keep this exact-name set:
# an unrelated third-party key such as MY_CUSTOM_KEY remains declarable.
_MANAGED_NAMES = frozenset({
    "OPENAI_BASE_URL", "OPENAI_API_KEY", "OPENAI_API_BASE", "OPENAI_ORG_ID",
    "OPENAI_ORGANIZATION", "OPENROUTER_API_KEY", "ANTHROPIC_BASE_URL",
    "ANTHROPIC_API_KEY", "ANTHROPIC_TOKEN", "LLM_MODEL", "GOOGLE_API_KEY",
    "VERTEX_CREDENTIALS_PATH", "GOOGLE_APPLICATION_CREDENTIALS", "DEEPSEEK_API_KEY",
    "MISTRAL_API_KEY", "GROQ_API_KEY", "TOGETHER_API_KEY", "PERPLEXITY_API_KEY",
    "COHERE_API_KEY", "FIREWORKS_API_KEY", "XAI_API_KEY", "HELICONE_API_KEY",
    "JARVIS_LM_STUDIO_API_KEY", "JARVIS_OLLAMA_API_KEY",
    "PARALLEL_API_KEY", "EXA_API_KEY", "BRAVE_SEARCH_API_KEY", "FIRECRAWL_API_KEY",
    "FIRECRAWL_API_URL",
    "TELEGRAM_HOME_CHANNEL", "TELEGRAM_HOME_CHANNEL_NAME", "DISCORD_HOME_CHANNEL",
    "DISCORD_HOME_CHANNEL_NAME", "DISCORD_REQUIRE_MENTION",
    "DISCORD_FREE_RESPONSE_CHANNELS", "DISCORD_AUTO_THREAD", "SLACK_HOME_CHANNEL",
    "SLACK_HOME_CHANNEL_NAME", "SLACK_ALLOWED_USERS", "WHATSAPP_ENABLED",
    "WHATSAPP_MODE", "WHATSAPP_ALLOWED_USERS", "SIGNAL_HTTP_URL", "SIGNAL_ACCOUNT",
    "SIGNAL_ALLOWED_USERS", "SIGNAL_GROUP_ALLOWED_USERS", "SIGNAL_HOME_CHANNEL",
    "SIGNAL_HOME_CHANNEL_NAME", "SIGNAL_IGNORE_STORIES", "HASS_TOKEN", "HASS_URL",
    "EMAIL_ADDRESS", "EMAIL_PASSWORD", "EMAIL_IMAP_HOST", "EMAIL_SMTP_HOST",
    "EMAIL_HOME_ADDRESS", "EMAIL_HOME_ADDRESS_NAME", "HERMES_DASHBOARD_SESSION_TOKEN",
    "GATEWAY_ALLOWED_USERS", "GH_TOKEN", "GITHUB_APP_ID", "GITHUB_APP_PRIVATE_KEY_PATH",
    "GITHUB_APP_INSTALLATION_ID", "MODAL_TOKEN_ID", "MODAL_TOKEN_SECRET",
    "DAYTONA_API_KEY", "GATEWAY_RELAY_ID", "GATEWAY_RELAY_SECRET",
    "GATEWAY_RELAY_DELIVERY_KEY", "VERCEL_OIDC_TOKEN", "VERCEL_TOKEN",
    "VERCEL_PROJECT_ID", "VERCEL_TEAM_ID", "AWS_BEARER_TOKEN_BEDROCK",
    # Nerva's builtin provider registry and host controls.
    "GEMINI_API_KEY", "DEEPINFRA_API_KEY", "OPENROUTER_BASE_URL",
    "RAMP_ROUTER_API_KEY", "ROUTER_API_KEY", "TOKENPLAN_API_KEY",      # H680
    "DEEPINFRA_BASE_URL", "JARVIS_NOUS_INFERENCE_BASE_URL",
    "JARVIS_LM_STUDIO_URL", "JARVIS_OLLAMA_URL", "GITHUB_TOKEN",
    # Nerva's native search key (the HUD's Integrations panel can set it).
    "TAVILY_API_KEY",
    # H158: the image and voice services whose keys the panel sets.
    "KREA_API_KEY", "ELEVENLABS_API_KEY", "FISH_AUDIO_API_KEY", "NERVA_CODEX_IMAGE_OAUTH_TOKEN",
    # H158: the owner's own app at an account provider, set on the same page.
    "GOOGLE_CLIENT_ID", "GOOGLE_CLIENT_SECRET", "SPOTIFY_CLIENT_ID", "SPOTIFY_CLIENT_SECRET",
    "JARVIS_NOUS_CLIENT_ID",
    # G19: the FAL key (cloud images and the adopted FAL video provider; the panel sets it).
    "FAL_KEY",
    # G21: the channel secrets the HUD's Channels panel can set (channel_config.secret_names),
    # and the secrets of the messaging platforms removed on 2026-11-25: a host that still
    # exports one must not hand it to a sandboxed child.
    "JARVIS_SMS_AUTH_TOKEN", "NERVA_SMS_AUTH_TOKEN",
    "TELEGRAM_PROXY",              # H101: the address can hold the proxy's password
    "TELEGRAM_BOT_TOKEN", "DISCORD_BOT_TOKEN", "SLACK_BOT_TOKEN", "SLACK_APP_TOKEN", "SMTP_PASS",
    "IMAP_PASS", "NTFY_TOKEN", "NTFY_TOPIC", "NTFY_PUBLISH_TOPIC",
}) | ADOPTED_MODEL_PROVIDER_KEYS  # the model providers adopted from Hermes (Adopt lane, slice 2)

# These names either load code, alter the host's controlled child base, or carry
# private RPC/control authority. They cannot be supplied by a skill or config.
_CONTROL_NAMES = frozenset({
    "PATH", "HOME", "USER", "LOGNAME", "SHELL", "TERM", "TMP", "TEMP", "TMPDIR",
    "TZ", "LANG", "ENV", "BASH_ENV", "PROMPT_COMMAND", "NODE_OPTIONS", "RUBYOPT",
    "PERL5OPT", "JAVA_TOOL_OPTIONS", "ELECTRON_RUN_AS_NODE", "SSL_CERT_FILE",
    "SSL_CERT_DIR", "REQUESTS_CA_BUNDLE", "CURL_CA_BUNDLE", "VIRTUAL_ENV",
    "SYSTEMROOT", "SYSTEMDRIVE", "WINDIR", "COMSPEC", "PATHEXT", "APPDATA",
    "LOCALAPPDATA", "USERPROFILE", "USERNAME", "HOMEDRIVE", "HOMEPATH",
    # RB-2: the hub's own notes of which variables were spelled NERVA_ (env_alias)
    "_NERVA_ENV_PREFERRED", "_NERVA_ENV_PREFERRED_PID",
})
_CONTROL_PREFIXES = (
    "PYTHON", "LD_", "DYLD_", "GIT_CONFIG", "JARVIS_RPC_", "HERMES_RPC_",
    "JARVIS_TOOL_RPC_", "HERMES_TOOL_RPC_", "GATEWAY_RELAY_", "CODEX_",
    "LC_", "XDG_", "CONDA_",
)


def _valid_name(name: object) -> bool:
    return isinstance(name, str) and _NAME.fullmatch(name) is not None


def _passable_name(name: object) -> bool:
    if not _valid_name(name):
        return False
    upper = name.upper()
    if upper in _MANAGED_NAMES or upper in _CONTROL_NAMES:
        return False
    if upper.startswith(_CONTROL_PREFIXES):
        return False
    if upper.startswith(("AUXILIARY_", "JARVIS_", "HERMES_")):
        return False
    if upper.startswith("NERVA_"):
        return not _refused_nerva_name(upper)
    return True


#: NERVA_* variables that are credentials although their names do not say so.
_NERVA_CREDENTIALS = frozenset({"NERVA_WORKSPACE_SETUP_CODE", "NERVA_WORKSPACE_JOB_NONCE",
                                "NERVA_WS_SESSION", "NERVA_WS_ADMIN_SESSION"})


def _refused_nerva_name(upper: str) -> bool:
    """RB-2 — which ``NERVA_*`` names a skill or a config may not hand a child. A hub
    variable's other spelling (``NERVA_<X>`` is ``JARVIS_<X>``) and the child's control
    channel are refused like their ``JARVIS_`` names; a variable that was always
    ``NERVA_*`` is refused only when it is a credential, by its name (the workspace's SSO
    secret and setup code) — every other one stays passable, as it was."""
    from .env_config import other_spelling
    from .env_provenance import masked
    from .environments import SECRET_ENV_SUBSTRINGS

    if other_spelling(upper) is not None or upper.startswith(("NERVA_RPC_", "NERVA_TOOL_RPC_")):
        return True
    return (upper in _NERVA_CREDENTIALS or masked(upper)
            or any(part in upper for part in SECRET_ENV_SUBSTRINGS))


# ── H499: the denylist for persistent environment writes ─────────────────────────
#
# What a settings surface may never store as an environment value. A stored value lands in
# the hub's own process environment, which every program the hub starts afterwards inherits,
# so this list is wider than what a child may be handed above (``_passable_name``, where the
# value is the owner's own): the control names above, every name Nerva's other environment
# boundaries refuse (``mcp.catalog._REFUSED_ENV``, ``mcp.guard._LOADER_ENV``), the names
# Hermes' ``.env`` writer refuses (``_ENV_VAR_NAME_DENYLIST``), where traffic and packages
# come from, and the hub's own configuration. A provider key (``_MANAGED_NAMES``) is not on
# it: storing those is what the Integrations panel is for, and its own list says which.

#: Programs another tool launches or loads, beyond the control names above, and the files that
#: say so (an interpreter's, a build tool's, a client's own configuration). A list cannot name
#: every tool's variables: the prefixes and endings below catch the common shapes, and every
#: surface that stores a name still shows it to the owner first.
_LAUNCH_NAMES = frozenset({
    "EDITOR", "VISUAL", "PAGER", "MANPAGER", "BROWSER", "LESSOPEN", "LESSCLOSE", "SSH_ASKPASS",
    "SUDO_ASKPASS", "NODE_PATH", "NODE_EXTRA_CA_CERTS", "RUBYLIB", "PERL5LIB", "PERL5DB",
    "GCONV_PATH", "CLASSPATH", "_JAVA_OPTIONS", "JDK_JAVA_OPTIONS", "LUA_PATH", "LUA_CPATH",
    "TCLLIBPATH", "PSMODULEPATH", "ZDOTDIR", "SHELLOPTS", "BASHOPTS", "PS4", "IFS", "MALLOC_CONF",
    # shells, pagers, editors and small tools
    "CDPATH", "FPATH", "FCEDIT", "HISTFILE", "INPUTRC", "EXINIT", "VIMINIT", "VIMRUNTIME", "SCREENRC",
    "LESS", "LESSKEY", "LESSKEYIN", "MANOPT", "MANROFFOPT", "TERMCAP", "TERMINFO", "TERMINFO_DIRS",
    "GH_BROWSER", "HGEDITOR", "HGMERGE", "HGRCPATH", "SVN_SSH", "CVS_RSH", "RSYNC_RSH", "RSYNC_CONNECT_PROG",
    "SSH_AUTH_SOCK", "SSH_SK_PROVIDER", "GNUPGHOME", "DBUS_SESSION_BUS_ADDRESS",
    "DBUS_SYSTEM_BUS_ADDRESS", "XZ_OPT", "XZ_DEFAULTS", "ZIPOPT", "GZIP", "BZIP2",
    # the C library and the desktop libraries
    "GLIBC_TUNABLES", "LOCPATH", "NLSPATH", "LIBPATH", "SHLIB_PATH", "HOSTALIASES", "RESOLV_HOST_CONF",
    "GI_TYPELIB_PATH", "GIO_EXTRA_MODULES", "GIO_MODULE_DIR", "VK_ICD_FILENAMES", "VK_DRIVER_FILES",
    "VK_ADD_DRIVER_FILES", "VK_LAYER_PATH", "VK_INSTANCE_LAYERS", "OCL_ICD_VENDORS", "OCL_ICD_FILENAMES",
    "DISPLAY", "WAYLAND_DISPLAY", "XAUTHORITY", "FONTCONFIG_FILE", "WINEPREFIX",
    # compilers and build tools
    "CC", "CXX", "CPP", "LD", "AR", "AS", "FC", "CFLAGS", "CPPFLAGS", "CXXFLAGS", "LDFLAGS", "CPATH",
    "C_INCLUDE_PATH", "CPLUS_INCLUDE_PATH", "LIBRARY_PATH", "COMPILER_PATH", "MAKEFLAGS", "GNUMAKEFLAGS", "MFLAGS",
    "MAKEFILES", "ACLOCAL_PATH", "CCACHE_PREFIX", "CCACHE_COMPILER",
    # language runtimes
    "JAVA_HOME", "JRE_HOME", "JDK_HOME", "M2_HOME", "RUBYPATH", "RUBYSHELL", "GEMRC", "PHPRC",
    "PHP_INI_SCAN_DIR", "NODE_TLS_REJECT_UNAUTHORIZED", "NODE_REPL_EXTERNAL_MODULE", "NVM_DIR",
    "COMPOSER_HOME", "STACK_ROOT", "STACK_YAML", "GHCRTS", "GHC_PACKAGE_PATH", "OCAMLLIB", "OCAMLPATH",
    "CAML_LD_LIBRARY_PATH", "EMACSLOADPATH", "GUILE_LOAD_PATH", "GUILE_LOAD_COMPILED_PATH", "TCL_LIBRARY",
    "TK_LIBRARY", "MATLABPATH", "OCTAVE_PATH", "IPYTHONDIR", "JUPYTER_CONFIG_DIR", "JUPYTER_CONFIG_PATH",
    "JUPYTER_PATH", "MPLBACKEND", "MPLCONFIGDIR", "DJANGO_SETTINGS_MODULE", "FLASK_APP",
    "COVERAGE_PROCESS_START", "GOFLAGS", "GOROOT", "GOPATH", "GOBIN", "GOENV", "GOTOOLDIR", "GOMODCACHE",
    # clients that load plugins, run a credential helper or read a program from their configuration
    "KUBECONFIG", "HELM_PLUGINS", "HELM_CONFIG_HOME", "DOCKER_CONFIG", "CONTAINERS_CONF",
    "AWS_CONFIG_FILE", "AWS_SHARED_CREDENTIALS_FILE", "BOTO_CONFIG", "CLOUDSDK_CONFIG", "CLOUDSDK_PYTHON",
    "AZURE_CONFIG_DIR", "AZURE_EXTENSION_DIR", "TF_DATA_DIR", "TF_REATTACH_PROVIDERS", "PGSYSCONFDIR",
    "PGSERVICEFILE", "PSQLRC", "ODBCINI", "ODBCSYSINI", "ODBCINSTINI", "LIBMYSQL_PLUGINS",
    "LIBMYSQL_PLUGIN_DIR", "KRB5_CONFIG", "SASL_PATH", "CURL_HOME", "WGETRC", "NETRC", "APT_CONFIG",
    "RIPGREP_CONFIG_PATH", "LLVM_CONFIG", "TERMINAL", "PROGRAMDATA", "PSEXECUTIONPOLICYPREFERENCE", "__PYVENV_LAUNCHER__",
    "CHROME_PATH", "PLAYWRIGHT_BROWSERS_PATH", "CONDARC", "NMAPDIR", "GS_LIB", "TEXINPUTS",
    "GOCACHEPROG", "LEIN_JAVA_CMD", "KSH_ENV", "BASH_LOADABLES_PATH", "LESS_SHELL_ESCAPE_HOOK",
    "WINEDLLOVERRIDES", "WINEDLLPATH", "MIX_HOME", "DIRENV_CONFIG", "ASDF_DIR", "VOLTA_HOME", "FNM_DIR",
    # libraries the hub itself uses: plugins they load, a file ffmpeg writes in every run
    "LADSPA_PATH", "OTEL_PYTHON_CONFIGURATOR", "OTEL_PYTHON_DISTRO", "FFREPORT",
})
#: Where the hub's traffic goes and where its tools fetch packages from.
_ROUTE_NAMES = frozenset({
    "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY", "FTP_PROXY", "WS_PROXY", "WSS_PROXY",
    "PIP_INDEX_URL", "PIP_EXTRA_INDEX_URL", "UV_INDEX_URL", "UV_EXTRA_INDEX_URL",
    "BUN_INSTALL", "DENO_DIR",
    "DENO_CERT", "DENO_INSTALL_ROOT", "DENO_TLS_CA_STORE", "GOPROXY", "GOSUMDB", "GONOSUMDB",
    "GONOSUMCHECK", "GOINSECURE", "GOPRIVATE", "GONOPROXY", "GOTOOLCHAIN",
    "DOCKER_HOST", "DOCKER_CONTEXT", "DOCKER_CERT_PATH", "DOCKER_TLS_VERIFY", "CONTAINER_HOST",
    "PLAYWRIGHT_DOWNLOAD_HOST", "PUPPETEER_DOWNLOAD_BASE_URL", "SOCKS_SERVER", "SOCKS5_SERVER", "HEX_MIRROR",
    "RUBYGEMS_HOST", "HF_ENDPOINT",
    # a file every TLS session's keys are written to
    "SSLKEYLOGFILE",
})
#: H101 — the one proxy a settings surface may store: Nerva's own Telegram client reads it, no
#: program the hub starts does (it is withheld from every child, :data:`_MANAGED_NAMES`), and
#: it carries only an encrypted tunnel to ``api.telegram.org``.
CHANNEL_PROXY_NAMES = frozenset({"TELEGRAM_PROXY"})
#: git reads every ``GIT_*`` name (several launch a program), npm every ``npm_config_*``, and
#: bash imports a function from a ``BASH_FUNC_*`` name.
_LAUNCH_PREFIXES = ("GIT_", "NPM_CONFIG_", "BASH_FUNC_")
#: Prefixes that belong as a whole to one runtime, package manager or build tool, whose
#: variables change what it loads or fetches. Its access keys do not (``CARGO_REGISTRY_TOKEN``).
_TOOL_PREFIXES = (
    "PIP_", "PIPX_", "PIPENV_", "POETRY_", "UV_", "PYENV_", "PDM_", "HATCH_", "TOX_", "NOX_", "PYTEST_",
    "VIRTUALENV", "VAGRANT_", "YARN_", "PNPM_", "COREPACK_", "BUN_CONFIG_",
    "BUNDLE_", "GEM_", "RBENV_", "PERL5", "PERL_", "PERLLIB", "PERLDB", "LUA_PATH", "LUA_CPATH", "LUA_INIT",
    "R_HOME", "R_LIBS", "R_PROFILE", "R_ENVIRON", "TEXMF", "TS_NODE_", "MAGICK_", "MAMBA_", "JULIA_", "ERL_",
    "CARGO_", "RUSTC", "RUSTDOC", "RUSTUP_", "RUSTFLAGS", "MAVEN_", "GRADLE_",
    "DOTNET_", "COR_", "CORECLR_", "COMPLUS_", "ELECTRON_", "OPENSSL_", "NIX_", "HOMEBREW_", "GCC_", "CGO_", "CMAKE_",
    "PKG_CONFIG", "ANSIBLE_", "TF_CLI_", "TF_PLUGIN_", "QT_", "GTK_", "GST_PLUGIN", "MALLOC_", "AWS_ENDPOINT_URL",
)
_ACCESS_KEY_SUFFIXES = ("_TOKEN", "_API_KEY", "_PASSWORD")
#: Endings that mean the same for any tool: extra options for a program it starts, the program
#: itself, a library or plugin folder, a proxy, a package index or the certificates it trusts.
_LAUNCH_SUFFIXES = (
    "_COMMAND", "_BIN", "_EXE", "_BINARY", "_PYTHON", "_OPTS", "_OPTIONS", "_CMD_ARGS", "_EDITOR", "_PAGER", "_ASKPASS", "_SHELL", "_WRAPPER",
    "_LAUNCHER", "_PRELOAD", "_EXECUTABLE", "_EXECUTABLE_PATH", "_LIBRARY_PATH", "_PLUGIN_PATH", "_LOAD_PATH",
    "_MODULE_PATH", "_MODULE_FILE", "_DRIVERS_PATH", "_PROXY", "_INDEX_URL", "_CA_BUNDLE", "_CA_CERT", "_CA_CERTS", "_CA_FILE",
)
#: The hub's own configuration (its security policy, credentials and locations) under either
#: spelling, and the Hermes names the adopted code reads. Refused as a whole (fail closed): a
#: new hub variable is never writable from a settings surface by accident.
_HUB_PREFIXES = ("JARVIS_", "NERVA_", "HERMES_", "AUXILIARY_")
#: Hub policy names without a hub prefix: the developer switch, whose word the web server takes
#: for a caller's address, and who the Telegram bot hears and records in a room (H274). The
#: owner's own id list is the Channels panel's to write.
_HUB_POLICY_NAMES = frozenset({
    "DEV_MODE", "FORWARDED_ALLOW_IPS", "TELEGRAM_GROUP_REQUIRE_MENTION", "TELEGRAM_GROUP_OBSERVE",
    "TELEGRAM_ALLOWED_CHAT_IDS", "TELEGRAM_GROUP_ALLOWED_USER_IDS",
})
#: The only hub variables a settings surface may persist, under the spelling it writes: the
#: Integrations panel's two non-secret choices (``integrations_catalog.WEB_BACKEND`` /
#: ``VIDEO_CHOICE``; a start applies each only with a value the panel offers,
#: ``integration_keys.apply_stored``), and the two sign-in values of providers that carry a hub
#: prefix (H158: the Codex image sign-in, which goes to its one fixed address only, and the
#: public Nous client id), and the keys of the hub's own two local model servers (H382, each
#: sent to the one address it was given for). None of them widens what the hub may do.
WRITABLE_HUB_NAMES = frozenset({"JARVIS_WEB_BACKEND", "JARVIS_VIDEO_PROVIDER",
                                "NERVA_CODEX_IMAGE_OAUTH_TOKEN", "JARVIS_NOUS_CLIENT_ID",
                                "JARVIS_LM_STUDIO_API_KEY", "JARVIS_OLLAMA_API_KEY"})

#: The hub's own plain variables the owner's edit path may write to the ``.env`` file
#: (``owner_config.ENV_KEYS``, H268), each reviewed: no credential, no location, nothing
#: that widens what the hub may do (the Telegram group names only narrow who is heard: a
#: sender still has to be paired or on the owner's list). One declared there and not named here is refused at the write.
ENV_FILE_HUB_NAMES = frozenset({
    "JARVIS_PORT", "JARVIS_SHUTDOWN_TIMEOUT", "JARVIS_LOG_LEVEL", "JARVIS_LOG_MAX_MB", "JARVIS_LOG_BACKUPS",
    "JARVIS_DEVICE_LABEL", "JARVIS_ANALYTICS_MAX_EVENTS", "JARVIS_LLM_WARMUP", "JARVIS_VRAM_RESERVE_MB",
    "JARVIS_VRAM_TOTAL_MB", "JARVIS_STT_COMPUTE_TYPE", "JARVIS_STT_BEAM_SIZE", "JARVIS_KEEP_AWAKE",
    "JARVIS_LSP_IDLE_SECONDS", "JARVIS_LSP_TIMEOUT_SECONDS", "JARVIS_TERMINAL_TIMEOUT_S",
    "JARVIS_VOICE_COMMAND_TIMEOUT_S", "JARVIS_MEDIA_PRESENCE_ROOM",
    "TELEGRAM_GROUP_REQUIRE_MENTION", "TELEGRAM_GROUP_OBSERVE", "TELEGRAM_ALLOWED_CHAT_IDS",
    "TELEGRAM_GROUP_ALLOWED_USER_IDS",
})

_WRITE_REFUSALS = {
    "invalid_name": "an environment variable name is capital letters, digits and underscores, "
                    "at most 128 characters, not starting with a digit",
    "process_control": "it decides what programs on this machine load, launch or trust, or where "
                       "their traffic and packages come from",
    "hub_configuration": "it is part of the hub's own configuration (its security policy, "
                         "credentials and locations)",
}


def persistent_write_refusal(name: object) -> str | None:
    """Why *name* may not be stored as an environment value, or None when it may.

    ``invalid_name`` (not a string, or not ``[A-Z_][A-Z0-9_]{0,127}``), ``process_control``
    (a loader, interpreter, shell, launched-program, certificate, proxy or package-source
    variable, except :data:`CHANNEL_PROXY_NAMES`) or ``hub_configuration`` (the hub's own variables, except
    :data:`WRITABLE_HUB_NAMES`). The answer depends on the name alone."""
    if not _valid_name(name):
        return "invalid_name"
    if name in CHANNEL_PROXY_NAMES:
        return None
    if (name in _CONTROL_NAMES or name in _LAUNCH_NAMES or name in _ROUTE_NAMES
            or name.startswith(_CONTROL_PREFIXES) or name.startswith(_LAUNCH_PREFIXES)
            or (name.startswith(_TOOL_PREFIXES) and not name.endswith(_ACCESS_KEY_SUFFIXES))
            or (name.endswith(_LAUNCH_SUFFIXES) and not name.startswith(_HUB_PREFIXES))):
        return "process_control"
    if name in WRITABLE_HUB_NAMES:
        return None
    if name in _HUB_POLICY_NAMES or name.startswith(_HUB_PREFIXES):
        return "hub_configuration"
    return None


def env_file_write_refusal(name: object) -> str | None:
    """:func:`persistent_write_refusal` for a line of the owner's ``.env`` file: the same
    list, less the hub's own reviewed plain variables (:data:`ENV_FILE_HUB_NAMES`)."""
    reason = persistent_write_refusal(name)
    return None if reason == "hub_configuration" and name in ENV_FILE_HUB_NAMES else reason


def grantable(name: object) -> bool:
    """H270 — whether a setting or a skill may name *name* for the hub to hand to a child:
    a name the child boundary passes (:func:`_passable_name`) that does not decide what
    programs load, launch or trust. The hub's own non-secret ``NERVA_*`` names stay."""
    return _passable_name(name) and persistent_write_refusal(name) != "process_control"


#: Stored passthrough names already reported as withheld, so a script's every run is not a line.
_REPORTED: set[str] = set()


def _configured_grants(names: Iterable[object]) -> set[str]:
    """The passthrough setting's names a child may have. One stored by an older build that
    the rule now refuses is left out and named in the log once."""
    granted = {name for name in names if grantable(name)}
    for name in names:
        if _passable_name(name) and name not in granted and name not in _REPORTED and len(_REPORTED) < 256:
            _REPORTED.add(name)
            logger.warning("%s is listed in llm.execute_code_env_passthrough but is not handed to scripts: "
                           "%s. Remove it from the setting", name, _WRITE_REFUSALS["process_control"])
    return granted


class EnvWriteRefused(ValueError):
    """A persistent environment write named a variable on the denylist (H499).

    ``name`` is the variable (empty for a malformed name, which is never echoed) and
    ``reason`` is :func:`persistent_write_refusal`'s answer. The message names the variable
    and never a value. A ``ValueError``, as Hermes' ``.env`` writer raises, so a caller that
    already refuses a bad value refuses this too."""

    def __init__(self, name: object, reason: str) -> None:
        self.name = name if reason != "invalid_name" and isinstance(name, str) else ""
        self.reason = reason
        why = _WRITE_REFUSALS.get(reason, reason)
        if self.name:
            text = (f"{self.name} cannot be set from a settings screen: {why}. If it is really "
                    "needed, set it outside the hub (the process environment or .env); a value set "
                    "there keeps working")
        else:
            text = f"this name cannot be stored as an environment variable: {why}"
        super().__init__(text)

    def payload(self) -> dict:
        """The refusal as an HTTP body: the variable's name and the reason, no value."""
        return {"error": "env_write_refused", "name": self.name, "reason": self.reason, "detail": str(self)}


def check_persistent_write(name: object) -> None:
    """Raise :class:`EnvWriteRefused` when *name* may not be stored as an environment value."""
    reason = persistent_write_refusal(name)
    if reason is not None:
        raise EnvWriteRefused(name, reason)


def check_env_file_write(name: object) -> None:
    """Raise :class:`EnvWriteRefused` when the hub may not write *name* to the ``.env`` file."""
    reason = env_file_write_refusal(name)
    if reason is not None:
        raise EnvWriteRefused(name, reason)


#: How long a skill view's declaration lasts unless the host sizes it otherwise (the
#: coordinator does not); ``skills.tools.VIEW_ROLLBACK`` states it to the capability board.
DECLARATION_TTL_SECONDS = 3600


@dataclass(frozen=True, repr=False)
class _Declaration:
    names: frozenset[str]
    expires_at: float
    validator: Callable[[], bool] | None


class CodeEnvRegistry:
    """Bounded host-owned permissions for one exact owner/agent/session scope."""

    def __init__(
        self,
        *,
        clock: Callable[[], float] = time.monotonic,
        ttl_seconds: float = DECLARATION_TTL_SECONDS,
        max_scopes: int = 256,
        max_variables: int = 64,
    ) -> None:
        if not callable(clock) or not 0 < ttl_seconds <= 86_400:
            raise ValueError("invalid code environment clock or lifetime")
        if not 1 <= max_scopes <= 4096 or not 1 <= max_variables <= 256:
            raise ValueError("invalid code environment capacity")
        self._clock = clock
        self._ttl = float(ttl_seconds)
        self._max_scopes = max_scopes
        self._max_variables = max_variables
        self._entries: dict[tuple[str, str, str], dict[str, _Declaration]] = {}
        self._lock = RLock()

    def __repr__(self) -> str:
        return "CodeEnvRegistry()"

    @staticmethod
    def _scope(agent: str, principal: str, session_id: str) -> tuple[str, str, str]:
        if principal != "owner":
            raise ValueError("code environment declarations require owner principal")
        if any(not isinstance(part, str) or not part or len(part) > _MAX_ID_LENGTH
               for part in (agent, session_id)):
            raise ValueError("invalid code environment scope")
        return agent, principal, session_id

    def _now(self) -> float:
        now = float(self._clock())
        if not math.isfinite(now):
            raise ValueError("invalid code environment clock")
        return now

    @staticmethod
    def _valid_declaration(entry: _Declaration, now: float) -> bool:
        if now >= entry.expires_at:
            return False
        if entry.validator is None:
            return True
        try:
            return entry.validator() is True
        except Exception:
            return False

    def _sweep(self, now: float) -> None:
        for scope, entries in tuple(self._entries.items()):
            for skill_id, entry in tuple(entries.items()):
                if not self._valid_declaration(entry, now):
                    del entries[skill_id]
            if not entries:
                del self._entries[scope]

    def declare(
        self,
        *,
        agent: str,
        principal: str,
        session_id: str,
        skill_id: str,
        names: Iterable[str],
        validator: Callable[[], bool] | None = None,
    ) -> None:
        """Record a successful host-verified skill view; no values are accepted.

        ``validator`` should compare the original viewed snapshot and its current
        catalog/trust standing. It runs on registration and on every resolution.
        A missing or unreadable validator result grants nothing.
        """
        scope = self._scope(agent, principal, session_id)
        if not isinstance(skill_id, str) or not skill_id or len(skill_id) > _MAX_ID_LENGTH:
            raise ValueError("invalid skill identity")
        if validator is not None and not callable(validator):
            raise ValueError("invalid skill validator")
        try:
            if isinstance(names, str):
                raise ValueError("invalid environment names")
            proposed = tuple(islice(names, self._max_variables + 1))
        except TypeError as exc:
            raise ValueError("invalid environment names") from exc
        if len(proposed) > self._max_variables or any(
            not _valid_name(name) for name in proposed
        ):
            raise ValueError("invalid environment names")
        accepted = frozenset(name for name in proposed if grantable(name))
        with self._lock:
            now = self._now()
            self._sweep(now)
            if validator is not None and not self._valid_declaration(
                _Declaration(accepted, now + self._ttl, validator), now
            ):
                self._entries.get(scope, {}).pop(skill_id, None)
                return
            current = self._entries.get(scope, {})
            total = set(accepted)
            for old_skill_id, entry in current.items():
                if old_skill_id != skill_id:
                    total.update(entry.names)
            if len(total) > self._max_variables:
                raise ValueError("code environment scope capacity exceeded")
            if not accepted:
                if current:
                    current.pop(skill_id, None)
                    if not current:
                        self._entries.pop(scope, None)
                return
            if scope not in self._entries:
                if len(self._entries) >= self._max_scopes:
                    raise ValueError("code environment registry capacity exceeded")
                self._entries[scope] = {}
            self._entries[scope][skill_id] = _Declaration(
                accepted, now + self._ttl, validator
            )

    def revoke(
        self,
        *,
        agent: str,
        principal: str,
        session_id: str,
        skill_id: str | None = None,
    ) -> None:
        """Revoke a skill or the whole exact scope (for reset/end of session)."""
        if principal != "owner":
            return
        scope = self._scope(agent, principal, session_id)
        with self._lock:
            if skill_id is None:
                self._entries.pop(scope, None)
            else:
                entries = self._entries.get(scope)
                if entries is not None:
                    entries.pop(skill_id, None)
                    if not entries:
                        self._entries.pop(scope, None)

    def resolve_names(
        self,
        *,
        agent: str,
        principal: str,
        session_id: str,
        machine_allowlist: Iterable[str] | Callable[[], Iterable[str]] = (),
    ) -> frozenset[str]:
        """Return declared names plus owner-only machine config, never values."""
        if principal != "owner":
            return frozenset()
        scope = self._scope(agent, principal, session_id)
        with self._lock:
            try:
                now = self._now()
            except (TypeError, ValueError, OverflowError):
                self._entries.clear()
                return frozenset()
            self._sweep(now)
            result = set().union(*(e.names for e in self._entries.get(scope, {}).values()))
        try:
            configured = machine_allowlist() if callable(machine_allowlist) else machine_allowlist
            if isinstance(configured, str):
                return frozenset(result)
            config_names = tuple(islice(configured, self._max_variables + 1))
            if len(config_names) > self._max_variables:
                return frozenset(result)
            configured_names = _configured_grants(config_names)
            if len(result | configured_names) <= self._max_variables:
                result.update(configured_names)
        except Exception:
            return frozenset(result)  # Unreadable config grants no configured names.
        return frozenset(result)


def prepare_code_env(
    source_env: Mapping[str, str] | Callable[[str], str | None],
    *,
    allowed_names: Iterable[str] = (),
) -> dict[str, str]:
    """Read only approved names for one interpreter's immutable startup env.

    ``source_env`` may be a trusted scope-aware resolver. A missing value or
    resolver failure never falls back to process-global ``os.environ``. The caller
    merges this result into its controlled backend base and sends the snapshot to
    the child at process startup; later namespace revocation is parent-side.
    """
    try:
        if isinstance(allowed_names, str):
            raise ValueError("invalid environment names")
        proposed = tuple(islice(allowed_names, 257))
        names = set(proposed) if len(proposed) <= 256 else set()
    except (TypeError, ValueError):
        names = set()
    names = _OPERATIONAL_NAMES | frozenset(name for name in names if grantable(name))
    result: dict[str, str] = {}
    for name in sorted(names):
        try:
            value = source_env(name) if callable(source_env) else source_env.get(name)
        except Exception:
            value = None
        if isinstance(value, str) and "\x00" not in value:
            result[name] = value
    return result


__all__ = ["DECLARATION_TTL_SECONDS", "ENV_FILE_HUB_NAMES", "WRITABLE_HUB_NAMES", "CodeEnvRegistry",
           "EnvWriteRefused", "check_env_file_write", "check_persistent_write", "env_file_write_refusal", "grantable", "persistent_write_refusal", "prepare_code_env"]
