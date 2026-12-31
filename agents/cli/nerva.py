"""`nerva` — the command tree. See the package docstring for why it exists.

Exit codes: 0 ok · 1 the verb failed (the hub said no, or a check is red) · 2 usage ·
3 no hub is reachable · 4 a credential is required · 5 the check could not run at all ·
130 interrupted.
"""

from __future__ import annotations

import argparse
import contextlib
import copy
import json
import os
import re
import shlex
import sqlite3
import stat
import sys
import time
import uuid
from collections.abc import Callable, Mapping
from contextlib import ExitStack
from contextvars import ContextVar
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlencode

from agents.core import profile_endpoint
from agents.core.extensions.manifest import MAX_DECLARATIONS

# settings a running hub does not pick up (review-H667 nit 6); the routes report the same list (H268)
from agents.core.owner_config import RESTART_SETTINGS as _RESTART_SETTINGS  # noqa: F401
from agents.core.owner_config import typed as _coerce

from . import (
    desktop_guide,
    desktop_launch,
    extension_packages,
    owner_time,
    plugins_cmd,
    service_install,
    skill_documents,
    skill_learn,
    skill_projects,
    skill_publish,
    skill_sources,
)
from .accounts_cmd import run as cmd_accounts
from .client import (
    HubClient,
    HubError,
    HubUnavailable,
    ProfileHubNotFound,
    hub_url,
    is_loopback_url,
)
from .custom_endpoints import run as cmd_custom_provider
from .mcp_catalog import run as cmd_mcp
from .model_picker import run as cmd_model
from .outside import run as cmd_outside
from .peers import run as cmd_peers
from .rooms import run as cmd_rooms

REPO_ROOT = Path(__file__).resolve().parents[2]

EXIT_OK = 0
EXIT_FAILED = 1
EXIT_USAGE = 2
EXIT_NO_HUB = 3
EXIT_AUTH = 4
#: The check could not run at all — a database that was not consulted, a probe that
#: could not be made. Distinct from EXIT_FAILED on purpose: a script must never read
#: "we could not look" as either "clean" or "findings". Nothing is claimed.
EXIT_UNAVAILABLE = 5
#: Ctrl-C. Not a new rung — 130 is what a shell reports for SIGINT (128 + 2) and what
#: this process already exited with, just via an uncaught traceback. The value is kept
#: so `nerva` agrees with every other command a script wraps.
EXIT_INTERRUPTED = 130

_OSV_DEFAULT = "https://api.osv.dev"
_PARSER_ENVIRON: ContextVar[Mapping[str, str] | None] = ContextVar("nerva_parser_environ", default=None)

_SECRET_KINDS = frozenset({"secret", "password"})
_SECRET_HINTS = ("token", "secret", "password", "api_key", "apikey", "private")
#: Kinds that hold no credential whatever their name: ``llm.max_tokens`` and
#: ``learning.review_max_tokens`` are budgets, and /refine tells the owner to raise one.
#: A model id (``model-select``) is not listed, so a hinted name would be masked; the one
#: model row, ``llm.default_model``, has no hint and shows as typed (review-H465e nit 1).
_PLAIN_KINDS = frozenset({"number", "toggle", "select", "slider"})
_TIER_NAMES = {0: "READ_ONLY", 1: "REVERSIBLE", 2: "EXTERNAL", 3: "IRREVERSIBLE_OR_MONEY"}


@dataclass
class Context:
    environ: Mapping[str, str]
    out: Any = field(default_factory=lambda: sys.stdout)
    err: Any = field(default_factory=lambda: sys.stderr)
    inp: Any = field(default_factory=lambda: sys.stdin)
    client_factory: Callable[[Mapping[str, str]], HubClient] = HubClient.from_env
    #: Reads a secret without echo when a `nerva chat` turn asks for one (H226);
    #: ``None`` is ``getpass``. Tests inject a reader.
    secret_reader: Callable[[str], str] | None = None
    _client: HubClient | None = None
    _said_profile: bool = False

    def client(self) -> HubClient:
        if self._client is None:
            self._client = self.client_factory(self.environ)
            if isinstance(self._client, HubClient):
                self._client.before_edit = self._say_hub_profile
        return self._client

    def _say_scope(self, line: str) -> None:
        if not self._said_profile:
            self._said_profile = True
            self.err.write(line + "\n")

    def say_profile(self) -> str | None:
        """H203 — name the profile an edit on this computer writes to, before it writes, once
        this installation has more than one. On stderr: the command's own output is unchanged."""
        from agents.core.local_profiles import list_profiles

        try:
            found = list_profiles(self.environ)
        except (OSError, RuntimeError, ValueError) as exc:
            self._say_scope(f"applies to: the selected profile (the others could not be listed: {exc})")
            return None
        if len(found["profiles"]) > 1:
            self._say_scope(f"applies to profile: {found['active']}")
        return found["active"]

    def _say_hub_profile(self) -> str | None:
        """The same before an edit that goes to a hub. A selected profile is the hub's, which
        the client checks on every request. Without one the hub that answers is asked: it may
        run another profile than this shell would, or be on another computer."""
        client = self.client()
        from agents.core.env_config import resolve_spellings

        if (resolve_spellings(self.environ, "JARVIS_PROFILE")[0] or "").strip():
            return self.say_profile()
        if not (self.environ.get("NERVA_HUB_URL") or "").strip():
            from agents.core.local_profiles import list_profiles

            try:
                if len(list_profiles(self.environ)["profiles"]) == 1:
                    return None
            except (OSError, RuntimeError, ValueError):
                pass                                   # not one for certain: ask
        try:
            found = client.get("/api/profile-scope")
            name, others = found["profile"], found["others"]
        except HubUnavailable:
            return None                                # nothing will be written either
        except (HubError, KeyError, TypeError) as exc:
            why = exc.reason if isinstance(exc, HubError) else "its answer was not understood"
            self._say_scope(f"applies to: the profile of the hub at {client.base_url} (it did not say which: {why})")
            return None
        if not isinstance(name, str) or not name:
            self._say_scope(f"applies to: the profile of the hub at {client.base_url} (it did not say which)")
            return None
        if others is not False:
            self._say_scope(f"applies to profile: {name}")
        return name

    def say(self, text: str = "") -> None:
        self.out.write(text + "\n")

    def dump(self, payload: Any) -> None:
        self.out.write(json.dumps(payload, indent=2, ensure_ascii=False, default=str) + "\n")



def _selection_flags(parser: argparse.ArgumentParser) -> None:
    """H378 — the owner's clearance for a model choice a selection guard asks about."""
    parser.add_argument("--confirm-expensive", action="store_true",
                        help="choose a model whose output costs at least llm.cost_confirm_usd_per_mtok anyway")
    parser.add_argument("--acknowledge-training", action="store_true",
                        help="choose a model or route whose vendor may train on your prompts anyway "
                             "(written to the audit log as your consent)")


def _selection_body(ns: argparse.Namespace, body: dict) -> dict:
    for flag in ("confirm_expensive", "acknowledge_training"):
        if getattr(ns, flag, False):
            body[flag] = True
    return body


def _audit_log():
    """The hub's audit log, opened from this process: a consent row a choice made here needs."""
    try:
        from agents.core.security.audit import AuditKeyMissing, open_offline

        log = open_offline()
        if log.needs_key():
            log.close()
            print(f"This is not on the audit log: {AuditKeyMissing()}.", file=sys.stderr)
            return None
        return log
    except Exception:  # noqa: BLE001 — no audit log, no consent, no choice
        return None


def _guarded_job_call(ctx: Context, call) -> dict | None:
    """A job create/edit; a model pin the hub's selection guards refused (409) is named with
    the flags that clear it, and answers None."""
    try:
        return call() or {}
    except HubError as exc:
        if exc.status != 409:
            raise
        ctx.err.write(f"{exc.reason}\nnot changed — rerun with --confirm-expensive / --acknowledge-training "
                      f"to choose that model anyway\n")
        return None


# ── parser ────────────────────────────────────────────────────────────────────


def _profile_arg(value: str) -> str:
    """A profile name ``agents.core.paths`` accepts, else a usage error (exit 2)."""
    from agents.core.paths import PROFILE_ENV, profile_error

    if value != value.strip():
        raise argparse.ArgumentTypeError("profile name must not have surrounding spaces")
    refused = profile_error({PROFILE_ENV: value})
    if refused:
        raise argparse.ArgumentTypeError(refused)
    return value


def _verb_index(raw: list[str]) -> int:
    """Where the verb sits in *raw*: after any leading ``-p NAME`` / ``--profile[=]NAME``."""
    i = 0
    while i < len(raw):
        word = raw[i]
        if word in ("-p", "--profile"):
            i += 2
        elif word.startswith("--profile=") or (word.startswith("-p") and not word.startswith("--")):
            i += 1
        else:
            break
    return i


def _leading_profile(raw: list[str]) -> str | None:
    """The last ``-p NAME`` / ``-pNAME`` / ``--profile[=]NAME`` before the verb (argparse
    keeps the last one too), or None."""
    name = None
    i = 0
    while i < _verb_index(raw):
        word = raw[i]
        if word in ("-p", "--profile"):
            name = raw[i + 1] if i + 1 < len(raw) else None
            i += 2
            continue
        name = word.split("=", 1)[1] if word.startswith("--profile=") else word[2:]
        i += 1
    return name


def _apply_profile_early(raw: list[str]) -> None:
    """H574 review — set ``JARVIS_PROFILE`` from a leading ``-p NAME`` *before* the parser
    is built. :func:`build_parser` imports verb modules, and several of those fix a path
    in the data root at import (``agents.core.secrets.DEFAULT_STORE``, the kanban stores),
    so setting the profile after parsing sent ``nerva -p work secrets op set …`` into the
    default profile's store. An invalid name is left for argparse to refuse (exit 2)."""
    from agents.core.paths import PROFILE_ENV, profile_error

    name = _leading_profile(raw)
    if name is not None and name == name.strip() and not profile_error({PROFILE_ENV: name}):
        os.environ.update({PROFILE_ENV: name})


def _unusable_profile() -> str | None:
    """Why the selected profile has no data root to work on (deleted, renamed or linked).
    Asked before the parser is built, whose verb modules resolve paths in that root. A
    malformed name is left for argparse and the verbs to refuse in their own words."""
    from agents.core.paths import (
        data_root,
        install_root,
        profile_error,
        profile_name,
        profile_retired,
        profiles_root,
    )

    if profile_error():
        return None
    try:
        data_root()
    except RuntimeError as exc:
        name = profile_name()
        if name and profile_retired(profiles_root(install_root()) / name):
            # `nerva profile ...` typed as it stands would select the closed name again.
            return (f"{exc}. This command selects {name!r} with -p, JARVIS_PROFILE or NERVA_PROFILE: "
                    "run `nerva profile` commands without them")
        return str(exc)
    return None


def build_parser(environ: Mapping[str, str] | None = None) -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="nerva",
        # `--prof work` must not pass for `--profile work`: the verb's own argv
        # (kanban, project) is sliced after the profile by `_verb_index`, which only knows
        # the spelled-out forms.
        allow_abbrev=False,
        description="One command for the whole product. Online verbs talk to the running hub "
        "over the same routes the HUD uses; offline verbs read the same data root.",
    )
    # H574 — the H689 profile for this invocation, before the verb (`nerva -p work doctor`).
    parser.add_argument("-p", "--profile", metavar="NAME", type=_profile_arg,
                        help="use this profile's data root, as JARVIS_PROFILE=NAME would "
                             "('default' is the main one); online verbs discover and verify its local hub "
                             "(an explicit NERVA_HUB_URL must match)")
    verbs = parser.add_subparsers(dest="verb", required=True, metavar="verb")

    profile_cmd = verbs.add_parser("profile", help="create, inspect, start, rename, move and delete isolated local profiles")
    profile_verbs = profile_cmd.add_subparsers(dest="action", required=True, metavar="action")
    profile_verbs.add_parser("list", help="list local named profiles").add_argument("--json", action="store_true")
    profile_verbs.add_parser("status", help="show the profile selected for this command").add_argument("--json", action="store_true")
    profile_create = profile_verbs.add_parser("create", help="create an empty named profile")
    profile_create.add_argument("name", type=_profile_arg)
    profile_create.add_argument("--json", action="store_true")
    from .profiles import register_management, valid_port
    register_management(profile_verbs, _profile_arg)
    profile_start = profile_verbs.add_parser("start", help="run an existing named profile on loopback")
    profile_start.add_argument("name", type=_profile_arg)
    profile_start.add_argument("--port", type=valid_port, required=True)
    profile_start.add_argument("--safe-mode", action="store_true")
    profile_start.add_argument("--check", action="store_true", help="show the launch target without starting it")

    from .nous_auth import configure_parser as configure_nous_auth
    configure_nous_auth(verbs)
    from .secrets import register_parser as configure_secrets
    configure_secrets(verbs)
    from .custom_endpoints import register_parser as configure_custom_endpoints
    configure_custom_endpoints(verbs)
    model = verbs.add_parser("model", help="list local, custom, signed and built-in cloud choices on the running hub")
    mode = model.add_mutually_exclusive_group()
    mode.add_argument("--pick", action="store_true", help="review and select one model interactively")
    mode.add_argument("--json", action="store_true", help="list choices as JSON without changing anything")
    mode.add_argument("--find", metavar="NAME", help="search the hub's model list: which providers serve a model, with "
                      "its limits and list price; start with a provider to search only there, as in openrouter:glm")
    mode.add_argument("--refresh-catalog", action="store_true",
                      help="let the hub read the public list at models.dev once; the list that came with Nerva is used until then")
    mode.add_argument("--measure", metavar="MODEL", help="measure an installed local model on the hub's computer: the "
                      "context that works, memory and speed (minutes; it loads the model). Write ollama:NAME or "
                      "lm-studio:NAME when both servers have it")
    mode.add_argument("--try", dest="try_model", nargs=2, metavar=("PROVIDER", "MODEL"),
                      help="show whose chats a cloud provider and model would answer, without choosing them")
    model.add_argument("--send", action="store_true",
                       help="with --try: send one short fixed test message through it (billed like any message)")
    from .mcp_catalog import register_parser as configure_mcp_catalog
    configure_mcp_catalog(verbs)
    from .accounts_cmd import register_parser as configure_accounts
    configure_accounts(verbs)
    from .rooms import register_parser as configure_rooms
    configure_rooms(verbs)
    from .peers import register_parser as configure_peers
    configure_peers(verbs)
    from .outside import register_parser as configure_outside
    configure_outside(verbs)
    from .moa import register_parser as configure_moa
    configure_moa(verbs)
    from .sync_cmd import register_parser as configure_sync
    configure_sync(verbs)
    from .processes_cmd import register_parser as configure_processes
    configure_processes(verbs)
    from .usage_cmd import register_parser as configure_usage
    configure_usage(verbs)
    from .insights_cmd import register_parser as configure_insights
    configure_insights(verbs)
    from .limits_cmd import register_parser as configure_limits
    configure_limits(verbs)
    from .backends_cmd import register_parser as configure_backends
    configure_backends(verbs)
    from .insights_cmd import register_monitoring as configure_monitoring
    configure_monitoring(verbs)
    from .traces_cmd import register_parser as configure_traces
    configure_traces(verbs)
    from .portal import register_parser as configure_portal
    configure_portal(verbs)
    from .browser_cmd import register_parser as configure_browser
    configure_browser(verbs)
    from .pets import register_parser as configure_pets
    configure_pets(verbs)
    from .skins import register_parser as configure_skins
    configure_skins(verbs)
    from .import_cmd import register_parser as configure_import
    configure_import(verbs)
    from .trial import register_parser as configure_trial
    configure_trial(verbs)

    from agents.core.kanban.cli_parser import build_parser as configure_kanban
    configure_kanban(verbs)
    from agents.core.kanban.cli_upstream.projects_commands import build_parser as configure_projects
    configure_projects(verbs)

    doctor = verbs.add_parser("doctor", help="install check-up, one named reason per check (offline)")
    doctor.add_argument("--json", action="store_true")
    doctor_mode = doctor.add_mutually_exclusive_group()
    doctor_mode.add_argument("--smoke", action="store_true", help="also run the install smoke (~30 s)")
    doctor_mode.add_argument("--local-pilot", action="store_true",
                             help="read-only local model and MCP memory prerequisite check")
    doctor_mode.add_argument("--providers", action="store_true",
                             help="also ask each configured provider, through the running hub, whether its key "
                                  "works: one free request per key, nothing generated")
    doctor_mode.add_argument("--fix-acl", action="store_true",
                             help="restrict the runtime-data root DACL on Windows (directory only)")
    doctor_mode.add_argument("--ack", metavar="ADVISORY_ID",
                             help="stop the start-up warning for a known-compromised release still "
                                  "installed here (the doctor keeps listing it)")

    support = verbs.add_parser("support", help="a pasteable, non-sensitive diagnostic report")
    support_verbs = support.add_subparsers(dest="action", required=True, metavar="action")
    bundle = support_verbs.add_parser(
        "bundle", help="version, model, which key names are set, changed settings, posture (admin)")
    bundle.add_argument("--json", action="store_true", help="the full allow-listed bundle as JSON")
    bundle.add_argument("--offline", action="store_true",
                        help="build it from the data root without the hub (no audit or route count)")
    bundle.add_argument("--out", metavar="FILE", help="also write it to FILE (owner-only permissions)")
    bundle.add_argument("--logs", type=int, default=0, metavar="N",
                        help="also include the newest N redacted warning/error log records (max 500)")

    prompt_size = verbs.add_parser(
        "prompt-size",
        help="what a fresh turn costs before anybody has said anything (offline)",
    )
    prompt_size.add_argument("--json", action="store_true")
    prompt_size.add_argument("--agent", default="",
                             help="cost the named agent's soul instead of the heaviest")
    prompt_size.add_argument("--window", type=int, default=0,
                             help="compare the floor against a context window of this many tokens")

    extensions = verbs.add_parser("extensions", help="inspect declarative extensions without executing them")
    extension_verbs = extensions.add_subparsers(dest="action", required=True, metavar="action")
    extension_doctor = extension_verbs.add_parser("doctor", help="validate named JSON descriptors and dependency metadata (offline)")
    extension_doctor.add_argument("paths", nargs="*", metavar="MANIFEST")
    extension_doctor.add_argument("--installed", action="store_true",
                                  help="check descriptors installed distributions declare (nerva.extensions entry points; never imported)")
    extension_doctor.add_argument("--json", action="store_true")
    extension_list = extension_verbs.add_parser("list", help="inspect already-composed acquired packages (user)")
    extension_list.add_argument("--json", action="store_true")
    extension_consent = extension_verbs.add_parser("consent", help="agree to exactly what a descriptor declares, or withdraw it (owner)")
    extension_consent.add_argument("path", metavar="MANIFEST|ID", help="its extension.json, or the id of an installed extension")
    extension_consent.add_argument("--revoke", action="store_true", help="withdraw consent and take its tools off the surface")
    extension_consent.add_argument("--preview", action="store_true",
                                   help="show the consent screen (risks and what changed) and record nothing")
    extension_consent.add_argument("--yes", action="store_true",
                                   help="agree after the screen without the interactive question")
    extension_consent.add_argument("--decline", action="append", default=[], metavar="CAPABILITY",
                                   help="leave this declared capability off and grant the rest (repeatable)")
    extension_consent.add_argument("--json", action="store_true")
    extension_activate = extension_verbs.add_parser("activate", help="prove a consented descriptor in the sandbox and expose its tools and commands (owner)")
    extension_activate.add_argument("path", metavar="MANIFEST|ID", help="its extension.json, or the id of an installed extension")
    extension_activate.add_argument("--json", action="store_true")
    extension_install = extension_verbs.add_parser(
        "install", help="verify an author's extension in the sandbox and queue its install card (owner)")
    extension_install.add_argument("directory", nargs="?", metavar="DIR",
                                   help="a folder with extension.json, main.py and test_extension.py")
    extension_install.add_argument("--installed", metavar="ID",
                                   help="an extension an installed Python distribution declares (never imported)")
    extension_packages.from_git(extension_install)
    extension_pack = extension_verbs.add_parser("pack", help="pin a set of extensions, or install a pinned set one card each")
    pack_verbs = extension_pack.add_subparsers(dest="pack_action", required=True, metavar="action")
    pack_export = pack_verbs.add_parser("export", help="write a pack pinning these author folders (offline)")
    pack_export.add_argument("pack", metavar="PACK")
    pack_export.add_argument("directories", nargs="*", metavar="DIR")
    pack_export.add_argument("--installed", action="append", default=[], metavar="ID",
                             help="pin this installed extension by the commit or distribution it came from (repeatable; asks the hub)")
    pack_export.add_argument("--files", action="store_true",
                             help="with --installed: write the files of each one into a folder beside the pack, so that the set installs without a network")
    pack_export.add_argument("--sign-key", metavar="KEYFILE", help="sign the pack as its publisher (make the key with: pack keygen)")
    pack_export.add_argument("--json", action="store_true")
    pack_install = pack_verbs.add_parser("install", help="verify every pin, then queue one install card per extension (owner)")
    pack_install.add_argument("pack", metavar="PACK")
    pack_install.add_argument("--publisher", metavar="KEY",
                              help="the publisher's public key, as he gave it to you; a pack signed with another key, or not signed, is refused")
    pack_install.add_argument("--json", action="store_true")
    extension_packages.register_pack(pack_verbs)
    extension_packages.register(extension_verbs)
    plugins_cmd.register(verbs)

    status = verbs.add_parser("status", help="what the hub is doing right now")
    status.add_argument("--json", action="store_true")

    config = verbs.add_parser("config", help="read, change and check settings (offline, same data root)")
    config_verbs = config.add_subparsers(dest="action", required=True, metavar="action")
    config_list = config_verbs.add_parser("list", help="list settings, optionally one category")
    config_list.add_argument("category", nargs="?")
    config_list.add_argument("--json", action="store_true")
    config_list.add_argument("--reveal", action="store_true", help="print secret values instead of masking them")
    # H688 — a name may go on below the key into a json value; `\\.` or "quotes" keep a dot
    # inside one key (agents/core/settings_path.py has the grammar).
    path_help = 'category.key[.path] — escape a dot inside a key as \\. or quote the key: "a.b"'
    config_get = config_verbs.add_parser("get", help="print one setting: category.key[.path]")
    config_get.add_argument("name", help=path_help + "; also NERVA_X (an environment variable) or "
                            "agents.<id>.<field> with --explain")
    config_get.add_argument("--reveal", action="store_true")
    config_get.add_argument("--explain", action="store_true",
                            help="H248: the value in effect and every plane that has a say (default, store, "
                                 "environment, posture, managed pin), the one in effect marked")
    config_get.add_argument("--json", action="store_true", help="with --explain: the view as JSON")
    config_set = config_verbs.add_parser(
        "set", help="change one value by name: a setting, a provider key, a channel's setting, a .env variable")
    config_set.add_argument("name", help=path_help + "; or a variable's name (EXA_API_KEY, NERVA_PORT): a secret "
                            "goes to the encrypted store, a plain one to the .env file (H268)")
    config_set.add_argument("value", nargs="?",
                            help="leave it out for a secret to be asked without echo; - reads a variable or a secret from "
                                 "stdin; put -- before a list that starts with a minus sign")
    config_set.add_argument("--same-key", action="store_true",
                            help="for a key several providers read: it is the same key for all of them")
    config_set.add_argument("--force", action="store_true",
                            help="replace a whole section (an object) with a value that is not one")
    _selection_flags(config_set)
    config_unset = config_verbs.add_parser(
        "unset", help="put a setting back to its declared value, remove one key inside a json setting, or take "
                      "a variable out of the store and the .env file")
    config_unset.add_argument("name", help=path_help + "; or a variable's name")
    _selection_flags(config_unset)
    config_verbs.add_parser("check", help="validate every stored value against its declared schema")
    task_models = config_verbs.add_parser(
        "task-models", help="show local task model choices and overrides for this profile (offline)")
    task_mode = task_models.add_mutually_exclusive_group()
    task_mode.add_argument("--json", action="store_true")
    task_mode.add_argument("--edit", action="store_true", help="choose a task and enter or clear its local model ID")
    fallbacks = config_verbs.add_parser("fallbacks", help="ordered, opt-in fallback models for this profile, local or cloud")
    fallbacks.add_argument("--task", default="", metavar="TASK",
                           help="the list of one background task (see task-models) instead of the conversation's")
    fallback_verbs = fallbacks.add_subparsers(dest="fallback_action", required=True, metavar="action")
    fallback_list = fallback_verbs.add_parser("list", help="show fallback order and eligibility limits")
    fallback_list.add_argument("--json", action="store_true")
    fallback_add = fallback_verbs.add_parser("add", help="append one fallback (maximum 4)")
    fallback_add.add_argument("provider", help="lm-studio, ollama or a cloud provider ID such as anthropic")
    fallback_add.add_argument("target", nargs="+", metavar="[ORIGIN] MODEL",
                              help="the model ID; a local model takes its loopback HTTP(S) origin first")
    fallback_add.add_argument("--accept-cloud", action="store_true",
                              help="accept that this cloud provider can receive the conversation and tool results")
    _selection_flags(fallback_add)
    fallback_verbs.add_parser("edit", help="reorder, add and remove fallbacks in one reviewed change")
    fallback_remove = fallback_verbs.add_parser("remove", help="remove a fallback by its 1-based position")
    fallback_remove.add_argument("position", type=int)
    fallback_move = fallback_verbs.add_parser("move", help="move a fallback to a 1-based final position")
    fallback_move.add_argument("from_position", type=int, metavar="FROM")
    fallback_move.add_argument("to_position", type=int, metavar="TO")
    fallback_move.add_argument("--dry-run", action="store_true", help="preview the new order without saving")
    fallback_verbs.add_parser("clear", help="disable all configured fallbacks")
    fallback_verbs.add_parser("retry", help="ask every model again now, those resting after a failure too")
    # H006 — the rest of `hermes config`: an editor over the declared settings, the files,
    # and a migration an operator can read before a boot applies it.
    config_edit = config_verbs.add_parser(
        "edit", help="open every editable setting in $VISUAL/$EDITOR, then write back only what changed")
    _selection_flags(config_edit)
    config_path = config_verbs.add_parser(
        "path", help="the data root and the settings store these verbs use (the hub's, in the same environment)")
    config_path.add_argument("--json", action="store_true")
    config_env_path = config_verbs.add_parser(
        "env-path", help="the .env files and the secret store the hub reads — names only, never a value")
    config_env_path.add_argument("--json", action="store_true")
    config_migrate = config_verbs.add_parser(
        "migrate", help="write this build's new defaults and retired-model replacements into an existing store")
    config_migrate.add_argument("--dry-run", action="store_true", help="print what would change; change nothing")
    config_migrate.add_argument("--json", action="store_true")
    # H264 — the declared environment surface: set or unset per variable, what each is for,
    # and the .env names nothing reads. Names and layers only, never a value.
    config_env = config_verbs.add_parser(
        "env", help="every environment variable the hub reads: set or unset, where from, what it is for")
    config_env.add_argument("--set", action="store_true", help="only the variables that are set")
    config_env.add_argument("--credentials", action="store_true",
                            help="offline: each credential, what stops without it, its source and how to set it (names only)")
    config_env.add_argument("--json", action="store_true")
    # H258 review m6 — the values a migration step could not carry, kept aside (masked).
    config_retired = config_verbs.add_parser(
        "retired", help="values a settings migration kept aside (masked); --purge deletes them")
    config_retired.add_argument("ids", nargs="*", type=int, help="with --purge: only these ids")
    config_retired.add_argument("--restore", type=int, metavar="ID",
                                help="put a kept-aside MCP server entry back into mcp.servers (the copy stays)")
    config_retired.add_argument("--purge", action="store_true", help="delete the kept-aside values")
    config_retired.add_argument("--yes", action="store_true", help="confirm --purge")
    config_retired.add_argument("--json", action="store_true")
    config_reload = config_verbs.add_parser(
        "reload", help="have the running hub take the keys and .env values written since it started")
    config_reload.add_argument("--json", action="store_true")
    # H632 — the reader's page, and what is in force in this profile.
    config_map_verb = config_verbs.add_parser(
        "map", help="where every setting, secret, persona and memory file lives, which source wins, when it is read")
    config_map_verb.add_argument("--json", action="store_true")
    config_effective = config_verbs.add_parser(
        "effective", help="what differs from the defaults in this profile, and the source of each value (secrets never "
                          "shown)")
    config_effective.add_argument("--json", action="store_true")
    # G1 (H249/H267/H629) — what an administrator pinned, and whether writes are refused.
    config_managed = config_verbs.add_parser(
        "managed", help="the settings and environment values your administrator pinned (names, never a value)")
    config_managed.add_argument("--json", action="store_true")

    approvals = verbs.add_parser("approvals", help="the approval queue (admin)")
    approvals_verbs = approvals.add_subparsers(dest="action", required=True, metavar="action")
    approvals_list = approvals_verbs.add_parser("list", help="pending decisions")
    approvals_list.add_argument("--json", action="store_true")
    for decision in ("accept", "reject", "defer", "edit"):
        decide = approvals_verbs.add_parser(decision, help=f"{decision} one pending task")
        # H487: a tool card (an MCP server's question, a client's request) is named by its
        # twelve-character id; accept and reject answer it, defer and edit are for tasks.
        decide.add_argument("task_id", type=_approval_ref if decision in ("accept", "reject") else int)
        decide.add_argument("--payload", help="JSON object attached to the decision")
        decide.add_argument("--reason", help="optional human decision reason (at most 280 characters)")
        decide.add_argument("--json", action="store_true")
    consent = approvals_verbs.add_parser("consent", help="decide an exact reusable terminal offer (owner)")
    consent.add_argument("task_id", type=int, metavar="TASK_ID")
    consent.add_argument("--choice", required=True, choices=("session", "always", "deny"))
    consent.add_argument("--revision", required=True, help="the exact 64-character offer revision from approvals list")
    consent.add_argument("--reason", help="optional human decision reason (at most 280 characters)")
    consent.add_argument("--json", action="store_true")
    # H484 — the approval dial. No `choices=`: Hermes' words (manual, smart) are read too,
    # and an unknown word is refused before the hub is asked.
    approvals_mode = approvals_verbs.add_parser(
        "mode", help="show or set how much runs without asking: auto|ask|off (owner)")
    approvals_mode.add_argument("value", nargs="?", metavar="auto|ask|off")
    approvals_mode.add_argument("--json", action="store_true")
    # H020 — what the checks would do with one command. Nothing runs, is filed or is kept.
    approvals_test = approvals_verbs.add_parser(
        "test", help="how the checks read a terminal command, what they answer, and which rule covers it (never run)")
    approvals_test.add_argument("command", metavar="COMMAND", help="one command line, in quotes")
    approvals_test.add_argument("--json", action="store_true")
    # H482 — terminal commands that run without asking, one narrow class at a time.
    approvals_suggest = approvals_verbs.add_parser(
        "suggest", help="command rules your own approvals suggest; --apply files cards for you to answer (owner)")
    approvals_suggest.add_argument("--apply", metavar="N[,M]", help="file a card for these suggestions; nothing is "
                                                                    "allowed until you accept the card")
    approvals_suggest.add_argument("--json", action="store_true")
    approvals_rules = approvals_verbs.add_parser(
        "rules", help="terminal commands that run without asking, and the ones waiting for your answer (owner)")
    approvals_rules.add_argument("--json", action="store_true")
    approvals_allow = approvals_verbs.add_parser(
        "allow", help="file a card for one command rule, for example 'cargo test *' (owner)")
    approvals_allow.add_argument("pattern", metavar="COMMAND", help="one plain command; a last * stands for further "
                                                                    "words that are not options")
    approvals_allow.add_argument("--target", default="local-host", metavar="NAME")
    approvals_allow.add_argument("--agent", default="jarvis", metavar="NAME")
    approvals_allow.add_argument("--folder", default="", metavar="PATH", help="on that target; without it, the "
                                                                              "terminal's first folder")
    approvals_allow.add_argument("--json", action="store_true")
    approvals_revoke = approvals_verbs.add_parser("revoke", help="end a command rule now (owner)")
    approvals_revoke.add_argument("rule_id", metavar="RULE_ID", help="from approvals rules; its first characters do")
    approvals_revoke.add_argument("--json", action="store_true")

    curator = verbs.add_parser("curator", help="review and request owner-governed skill curation")
    curator_verbs = curator.add_subparsers(dest="action", required=True, metavar="action")
    for action in ("status", "usage", "list-unmanaged", "list-archived", "ledger", "reports"):
        read = curator_verbs.add_parser(action, help=f"read curator {action}")
        read.add_argument("--json", action="store_true")
        if action == "reports":
            read.add_argument("report_id", nargs="?", metavar="ID", help="read one pass's report")
        if action in {"usage", "list-unmanaged", "list-archived", "ledger", "reports"}:
            read.add_argument("--limit", type=int, metavar="N")
        if action == "usage":
            read.add_argument("--origin", choices=("agent", "import", "bundled", "unknown"))
            read.add_argument("--sort", choices=("activity", "recent", "name"))
        if action == "ledger":
            read.add_argument("--name", metavar="SKILL")
    for action in ("run", "pause", "resume", "pin", "unpin", "adopt", "restore",
                   "archive", "prune", "backup", "rollback", "purge"):
        change = curator_verbs.add_parser(action, help=f"preview or request curator {action}")
        change.add_argument("--json", action="store_true")
        change.add_argument("--dry-run", action="store_true", help="preview only; create no approval card")
        change.add_argument("--preview-fingerprint", metavar="SHA256",
                            help="refuse if the current preview differs from an earlier review")
        change.add_argument("--yes", action="store_true",
                            help="acknowledge the request; owner approval and kernel checks still apply")
        if action in {"pin", "unpin", "archive", "restore"}:
            change.add_argument("name" if action != "restore" else "archive_id")
            if action == "archive":
                change.add_argument("--reason", metavar="TEXT", help="why, kept in the journal and the archive")
        elif action == "adopt":
            change.add_argument("name", nargs="?")
            change.add_argument("--all-unmanaged", action="store_true")
        elif action in {"prune", "purge"}:
            change.add_argument("--days", type=int, metavar="DAYS")
            if action == "purge":
                change.add_argument("--archive-id", action="append", dest="archive_ids", metavar="ID")
        elif action == "backup":
            change.add_argument("--reason", metavar="TEXT")
        elif action == "rollback":
            select = change.add_mutually_exclusive_group()
            select.add_argument("--ledger-id", metavar="ID")
            select.add_argument("--backup-id", metavar="ID")
            select.add_argument("--list", action="store_true", help="show available verified backups")
        elif action == "run":
            change.add_argument("--consolidate", action="store_true",
                                help="apply already owner-approved skill proposals after the run")
            change.add_argument("--background", action="store_true",
                                help="return after queuing the owner review card")

    checkpoints = verbs.add_parser("checkpoints", help="owner checkpoint inventory and maintenance")
    checkpoint_verbs = checkpoints.add_subparsers(dest="action", metavar="action")
    for action in ("status", "list"):
        query = checkpoint_verbs.add_parser(action, help="show checkpoint storage and projects")
        query.add_argument("--project", metavar="ROOT")
        query.add_argument("--limit", type=int, metavar="N")
    diff = checkpoint_verbs.add_parser("diff", help="preview one checkpoint's bounded diff")
    diff.add_argument("identifier", metavar="ID")
    diff.add_argument("--project", metavar="ROOT")
    restore = checkpoint_verbs.add_parser("restore", help="preview or request an approved restore")
    restore.add_argument("identifier", metavar="ID")
    restore.add_argument("--project", metavar="ROOT")
    restore.add_argument("--path", dest="paths", action="append", metavar="REL")
    restore_mode = restore.add_mutually_exclusive_group()
    restore_mode.add_argument("--dry-run", action="store_true", help="preview only (default)")
    restore_mode.add_argument("--execute", action="store_true", help="request governed approval")
    restore.add_argument("--force", action="store_true",
                         help="preview or request an owner overwrite; never bypass approval")
    for action in ("prune", "clear", "clear-legacy"):
        change = checkpoint_verbs.add_parser(
            action, help=("obsolete: Nerva has no older checkpoint layout, so it removes nothing"
                          if action == "clear-legacy" else "preview or request owner approval"))
        if action == "prune":
            change.add_argument("--project", metavar="ROOT")
            change.add_argument("--keep-last", type=int, metavar="N")
            change.add_argument("--max-bytes", type=int, metavar="BYTES")
            change.add_argument("--include-orphans", action="store_true")
        mode = change.add_mutually_exclusive_group()
        mode.add_argument("--dry-run", action="store_true", help="preview only (default)")
        mode.add_argument("--execute", action="store_true", help="request governed approval")
        change.add_argument("--force", action="store_true",
                            help="bind the legacy owner intent; does not change selection or approval")

    backup = verbs.add_parser("backup", help="back up and restore the whole install (H010)")
    backup_verbs = backup.add_subparsers(dest="action", required=True, metavar="action")
    backup_create = backup_verbs.add_parser("create", help="snapshot the data root (offline, same data root)")
    backup_create.add_argument("--quick", action="store_true",
                               help="only the state DBs: a small, fast rollback point")
    backup_how = backup_create.add_mutually_exclusive_group()
    backup_how.add_argument("--encrypt", action="store_true",
                            help="encrypt at rest, the default ($JARVIS_BACKUP_KEY, else $JARVIS_SECRET_KEY, "
                                 "else a generated key in $JARVIS_KEY_DIR)")
    backup_how.add_argument("--plain", action="store_true",
                            help="write a readable .tar.gz: whoever holds the file can read every stored credential")
    backup_create.add_argument("--label", default="")
    backup_create.add_argument("--json", action="store_true")
    backup_list = backup_verbs.add_parser("list", help="snapshots, a staged restore and the last one applied (offline)")
    backup_list.add_argument("--json", action="store_true")
    backup_verify = backup_verbs.add_parser("verify", help="restore-drill a snapshot without touching live data (offline)")
    backup_verify.add_argument("name", nargs="?", help="backup file name (default: the newest)")
    backup_verify.add_argument("--json", action="store_true")
    backup_restore = backup_verbs.add_parser(
        "restore", help="restore a snapshot over the live data root (irreversible tier)")
    backup_restore.add_argument("name", help="backup file name (see `nerva backup list`)")
    backup_restore.add_argument("--confirm", metavar="RESTORE", default="",
                                help="with no hub running: type RESTORE to restore in place now")
    backup_restore.add_argument("--exact", action="store_true",
                                help="also remove the files made since the snapshot, such as imported skills and facts "
                                     "(they stay in the rollback point; needs a full snapshot)")
    backup_restore.add_argument("--json", action="store_true")
    backup_clone = backup_verbs.add_parser(
        "restore-clone", help="unpack a snapshot as a new profile to try things on, with every job paused (offline)",
        description="The profile the snapshot was made from is not changed. In the new one every job is paused, "
                    "and the channels' keys and the owner's chat are left out. The command says what it left out.")
    backup_clone.add_argument("name", metavar="ARCHIVE", help="backup file name, or the path of an encrypted one")
    backup_clone.add_argument("--profile", dest="clone", metavar="NAME", type=_profile_arg, required=True,
                              help="the new profile's name")
    backup_clone.add_argument("--json", action="store_true")
    backup_cancel = backup_verbs.add_parser(
        "cancel", help="withdraw a staged restore before it is applied (offline, same data root)")
    backup_cancel.add_argument("--json", action="store_true")

    kernel = verbs.add_parser("kernel", help="the Action Kernel")
    kernel_verbs = kernel.add_subparsers(dest="action", required=True, metavar="action")
    explain = kernel_verbs.add_parser(
        "explain",
        help="replay the real gates for an action without executing it (offline)",
    )
    explain.add_argument("kind", help="action kind, e.g. writeback.notion.page or payment.send")
    explain.add_argument("--title", default="")
    explain.add_argument("--payload", help="JSON object: target, amount, url, …")
    explain.add_argument("--tier", type=int, help="explicit risk tier 0-3 (else classified)")
    explain.add_argument("--command", metavar="TEXT",
                         help="terminal.exec, or toolrpc.terminal_run as a chat asks for it: the shell "
                              "command to screen (never run)")
    explain.add_argument("--json", action="store_true")
    evidence = kernel_verbs.add_parser(
        "evidence", help="the days that count towards making the kernel the default, and every denial (offline)")
    evidence.add_argument("--json", action="store_true")
    mark = kernel_verbs.add_parser("mark", help="say whether a denial of the evidence was right (offline)")
    mark.add_argument("mark", choices=("expected", "wrong"))
    mark.add_argument("ids", nargs="+", type=int, metavar="ID", help="the number in `nerva kernel evidence`")

    tools = verbs.add_parser("tools", help="what the tool loop just did (admin)")
    tools.add_argument("-n", "--lines", type=int, default=20, help="how many events")
    tools.add_argument("--agent", help="only this agent's events")
    tools.add_argument("--untrusted", action="store_true",
                       help="only the results that were fenced as untrusted data")
    tools.add_argument("--json", action="store_true")

    # H227 — what an agent can do right now, as a principal sees it (admin, read-only).
    inspect = verbs.add_parser("inspect", help="what an agent can do right now: status, tools, "
                               "skills, MCP servers and its resolved prompt (admin)")
    inspect.add_argument("agent", nargs="?", default="jarvis")
    inspect.add_argument("--session", metavar="CONVERSATION",
                         help="what the next message of this saved conversation would find: its id, its title, "
                              "the start of either, or 'latest'")
    inspect.add_argument("--as", dest="view", choices=INSPECT_VIEWS, default=None,
                         help="whose turn: the owner or a guest on the HUD, the owner or a "
                              "stranger on an external channel, the owner in a group whose "
                              "members read the answer, or no human (internal); without it, the owner, "
                              "on the channel of the --session if it has one")
    inspect.add_argument("--section", choices=tuple(INSPECT_SECTIONS), help="only this section")
    # H030 — any named channel, not only the one a view stands for (Telegram, the HUD).
    inspect.add_argument("--channel", help="look at this channel (whatsapp, email, voice, ...): "
                         "its own llm.channel_tools list and why each withheld tool is withheld")
    inspect.add_argument("--json", action="store_true")

    logs = verbs.add_parser("logs", help="the newest records of the hub log, read from the end "
                            "and redacted (offline; -n counts records, a traceback is one)")
    logs.add_argument("name", nargs="?", help="exact configured log basename or numbered rotation; "
                      "'list' shows available files (use --name to read a file named 'list')")
    logs.add_argument("--name", dest="exact_name", help="exact configured log basename, including 'list'")
    logs.add_argument("-n", "--lines", type=int, default=50)

    skills = verbs.add_parser("skills", help="skill authoring tools (offline)")
    skills_verbs = skills.add_subparsers(dest="action", required=True, metavar="action")
    skills_lint = skills_verbs.add_parser(
        "lint", help="check SKILL.md files: an error is what every write refuses, advice is not enforced")
    skills_lint.add_argument("paths", nargs="+", metavar="path",
                             help="a SKILL.md, a skill folder, or a folder of skill folders")
    skills_lint.add_argument("--strict", action="store_true", help="advice fails the run too")
    skills_lint.add_argument("--json", action="store_true")
    # H329 — switched off, not uninstalled; enabling waits for approval.
    skills_verbs.add_parser("list", help="installed skills and where each is switched off").add_argument(
        "--json", action="store_true")
    skills_verbs.add_parser("config", help="interactively switch a skill or category on/off")
    for verb, text in (("off", "switch a skill off without uninstalling it (admin)"),
                       ("on", "request owner approval to switch a skill back on (admin)")):
        switch = skills_verbs.add_parser(verb, help=text)
        switch.add_argument("name", nargs="?", help="the skill's name or folder")
        switch.add_argument("--category", help="every skill of this category instead of one skill")
        switch.add_argument("--bundle", help="every installed skill of this bundle instead of one skill")
        switch.add_argument("--toolset", metavar="GROUP",
                            help="a tool group (web, files, terminal, ...) instead of a skill (H204)")
        scope = switch.add_mutually_exclusive_group()
        scope.add_argument("--channel", help="only on this channel (telegram, voice, web, ...)")
        scope.add_argument("--agent", help="only for this agent (H204)")
        switch.add_argument("--json", action="store_true")
    # H349 — the owner's pin: the curator leaves a pinned skill alone, and an agent's batch
    # and the journey's forget refuse to delete it; the owner's own removals are not blocked.
    for verb, text in (("pin", "pin a skill: never aged out by the curator, never deleted by an agent's "
                               "batch or the journey's forget (admin)"),
                       ("unpin", "remove a skill's pin (admin)")):
        pin = skills_verbs.add_parser(verb, help=text)
        pin.add_argument("name", help="the skill's name or folder, as `nerva skills list` shows it")
        pin.add_argument("--json", action="store_true")
    # H026 — named groups of skills, switched off/on as one unit with --bundle.
    bundles = skills_verbs.add_parser(
        "bundles", help="named groups of skills, switched as one unit (`nerva skills off|on --bundle`) "
                        "or loaded into a chat turn with /<bundle>; with no action, the list")
    bundle_verbs = bundles.add_subparsers(dest="bundle_action", required=False, metavar="action")
    bundle_verbs.add_parser("list", help="every bundle, its skills and which are not installed").add_argument(
        "--json", action="store_true")
    bundle_show = bundle_verbs.add_parser("show", help="one bundle's skills")
    bundle_show.add_argument("name", help="the bundle's name (any casing; spaces and _ read as -)")
    bundle_show.add_argument("--json", action="store_true")
    bundle_create = bundle_verbs.add_parser(
        "create", help="create a bundle of installed skills; it switches nothing (admin). Skills come "
                       "from --skill, or are asked for one a line on a terminal when there is none")
    bundle_create.add_argument("name", help="the bundle's name (/<its slug> loads it in chat)")
    bundle_create.add_argument("--skill", "-s", action="append", default=[], metavar="SKILL",
                               help="an installed skill's name or folder, or its path below the skills "
                                    "folder as Hermes writes one (productivity/maps); repeat for each")
    bundle_create.add_argument("--description", "-d", default="")
    bundle_create.add_argument("--instruction", "-i", default=None,
                               help="extra guidance put before the skills when the bundle is loaded; "
                                    "omitted, a replaced bundle keeps its own (\"\" drops it)")
    bundle_create.add_argument("--force", "-f", action="store_true",
                               help="replace the bundle of that name (only its own file is replaced)")
    bundle_create.add_argument("--json", action="store_true")
    bundle_delete = bundle_verbs.add_parser(
        "delete", help="delete a bundle; its skills and their switches are untouched (admin)")
    bundle_delete.add_argument("name", help="the bundle's name")
    bundle_delete.add_argument("--json", action="store_true")
    bundle_verbs.add_parser(
        "reload", help="re-read the bundle files and report what changed (admin)").add_argument(
        "--json", action="store_true")
    # H336 — Hermes's optional-skills catalog, vendored inert: browse, install, repair.
    catalog = skills_verbs.add_parser(
        "catalog", help="the vendored Hermes skill catalog: with no action, browse it (at most 100 rows, "
                        "like `hermes skills browse`); install or repair one skill (admin)")
    catalog.add_argument("--search", "-q", default="", help="text in the slug, name, category, description or tags")
    catalog.add_argument("--category", "-c", default="", help="only this category (mlops, creative, ...)")
    catalog.add_argument("--kind", choices=("instruction", "upstream_only", "excluded"), default="",
                         help="instruction (text only), upstream_only (carries code) or excluded (not offered)")
    catalog.add_argument("--recommended", action="store_true", help="only what Nerva recommends (H337)")
    catalog.add_argument("--limit", "-n", type=int, default=100, help="at most this many rows (1-100)")
    catalog.add_argument("--json", action="store_true")
    catalog_verbs = catalog.add_subparsers(dest="catalog_action", required=False, metavar="action")
    catalog_install = catalog_verbs.add_parser(
        "install", help="install one skill from the catalog; one that carries code is fetched, scanned and waits "
                        "for your review (admin)")
    catalog_install.add_argument("skill", help="<category>/<skill>, official/<category>/<skill> or the slug")
    catalog_install.add_argument("--json", action="store_true")
    catalog_repair = catalog_verbs.add_parser(
        "repair", help="restore an installed catalog skill's deleted or edited files to the catalog's "
                       "bytes (admin)")
    catalog_repair.add_argument("skill", help="<category>/<skill> or the slug")
    catalog_repair.add_argument("--force", "-f", action="store_true",
                                help="also replace files you edited (a copy of each is kept on the hub)")
    catalog_repair.add_argument("--json", action="store_true")
    # H354 — the owner's trigger for one skill's reality-harness case.
    verify = skills_verbs.add_parser(
        "verify", help="run the reality harness's case for one loaded skill on the hub, now (admin)")
    verify.add_argument("name", help="the skill's name as `nerva skills list` shows it")
    verify.add_argument("--json", action="store_true")
    # H346 — what every change to a skill replaced, and undoing one of them.
    skill_history = skills_verbs.add_parser(
        "history", help="every recorded change to an installed skill, newest first (admin)")
    skill_history.add_argument("name", nargs="?", default="", help="only this skill's, by its name or folder")
    skill_history.add_argument("--limit", "-n", type=int, default=20, help="at most this many entries (1-200)")
    skill_history.add_argument("--json", action="store_true")
    skill_restore = skills_verbs.add_parser(
        "restore", help="undo one recorded change: put back the files as they were before it (admin)")
    skill_restore.add_argument("entry", help="the entry's id, as `nerva skills history` shows it")
    skill_restore.add_argument("--yes", "-y", action="store_true", help="skip the typed confirmation")
    skill_restore.add_argument("--json", action="store_true")
    # H025 — extra skill sources (taps), a portable skill set (snapshot), and the diff of an
    # edited stock skill against its stock copy.
    skill_sources.register(skills_verbs)
    skill_projects.register(skills_verbs)     # H343
    skill_publish.register(skills_verbs)      # H352
    skill_documents.register(skills_verbs)    # H619
    skill_learn.register(skills_verbs)        # H417

    estop = verbs.add_parser("estop", help="the global emergency stop")
    estop_verbs = estop.add_subparsers(dest="action", required=True, metavar="action")
    estop_verbs.add_parser("status", help="is it engaged, since when, why")
    engage = estop_verbs.add_parser("engage", help="pause new autonomous work (admin)")
    engage.add_argument("--reason", default="")
    estop_verbs.add_parser("resume", help="lift the emergency stop (admin)")

    update = verbs.add_parser(
        "update", help="update this install to a trusted commit, verify it, roll it back (admin, H624)")
    update_verbs = update.add_subparsers(dest="action", required=True, metavar="action")
    update_status = update_verbs.add_parser("status", help="trust, the update in flight and the last receipts")
    update_status.add_argument("--json", action="store_true")
    update_plan = update_verbs.add_parser(
        "plan", help="what an update would change (commits, files, lock, migrations) and why it is refused")
    update_plan.add_argument("--ref", default=None, help="a tag, branch or full commit (default: the pinned "
                             "commit, else the tracked upstream)")
    update_plan.add_argument("--json", action="store_true")
    update_apply = update_verbs.add_parser(
        "apply", help="queue an approval card for the update; a person accepts it in the approval queue")
    update_apply.add_argument("--ref", default=None)
    update_apply.add_argument("--stash", action="store_true",
                              help="stash uncommitted changes first instead of refusing (never discards them)")
    update_apply.add_argument("--offline", action="store_true",
                              help="update here, with no hub running, to the newest commit of the branch updates "
                                   "come from, `nerva update channel` (what UPDATE.bat does)")
    update_apply.add_argument("--yes", action="store_true", help="confirm an --offline update")
    update_repair = update_verbs.add_parser(
        "repair", help="find what an update that was cut off left damaged (git, pip, packages, code) and put it "
                       "right; your data is not touched (the hub is not running)")
    update_repair.add_argument("--check", action="store_true", help="only name what is damaged")
    update_repair.add_argument("--files", action="store_true", help="also put back code files that are missing")
    update_repair.add_argument("--json", action="store_true")
    update_rollback = update_verbs.add_parser(
        "rollback", help="queue a card to roll the last update back (--offline: the hub is not running)")
    update_rollback.add_argument("--restore-data", choices=("yes", "no"), default=None,
                                 help="restore the pre-update backup (default: when a migration may have run)")
    update_rollback.add_argument("--offline", action="store_true",
                                 help="roll back here, with no hub running (the owner at the machine)")
    update_rollback.add_argument("--yes", action="store_true", help="confirm an --offline rollback")
    update_channel = update_verbs.add_parser(
        "channel", help="show which branch updates come from, or queue a card to change it (H173)")
    update_channel.add_argument("operation", nargs="?", choices=("show", "set", "clear"), default="show",
                                help="clear: from the branch the checkout follows again")
    update_channel.add_argument("branch", nargs="?", metavar="REMOTE/BRANCH", help="with set, such as origin/main")
    update_channel.add_argument("--json", action="store_true", help="with show")
    update_trust = update_verbs.add_parser(
        "trust", help="queue a card pinning which signing keys or commit an update may apply")
    trust_how = update_trust.add_mutually_exclusive_group(required=True)
    trust_how.add_argument("--ssh-key", action="append", metavar="FILE", help="an SSH public key file (repeatable)")
    trust_how.add_argument("--gpg-key", metavar="FILE", help="an ASCII-armored OpenPGP public key block")
    trust_how.add_argument("--pin", metavar="COMMIT", help="one exact commit (40 hex)")
    update_trust.add_argument("--fingerprint", action="append", default=[],
                              help="with --gpg-key: each primary key fingerprint, declared explicitly")
    update_trust.add_argument("--principal", default="owner", help="with --ssh-key: the signer's name")

    lsp = verbs.add_parser("lsp", help="language servers for code diagnostics (H055)")
    lsp_verbs = lsp.add_subparsers(dest="action", required=True, metavar="action")
    lsp_verbs.add_parser("status", help="isolation, running servers and the broken set").add_argument(
        "--json", action="store_true")
    lsp_verbs.add_parser("list", help="every known server, its pinned recipe and where it was found")
    lsp_which = lsp_verbs.add_parser("which", help="the binary a server would run, and its source")
    lsp_which.add_argument("server")
    lsp_install = lsp_verbs.add_parser("install", help="queue an approval card for a pinned install (admin)")
    lsp_install.add_argument("server")
    lsp_verbs.add_parser("install-all", help="queue a card for every installable server not yet found (admin)")
    lsp_restart = lsp_verbs.add_parser("restart", help="stop then start a server for a workspace (admin)")
    lsp_restart.add_argument("server")
    lsp_restart.add_argument("--root", default=None)
    lsp_start =lsp_verbs.add_parser("start", help="start a server for a workspace in the file roots (admin)")
    lsp_start.add_argument("server")
    lsp_start.add_argument("--root", default=None, help="workspace directory (default: the first file root)")
    lsp_stop = lsp_verbs.add_parser("stop", help="stop running servers (admin)")
    lsp_stop.add_argument("server", nargs="?", default=None)
    lsp_stop.add_argument("--root", default=None)
    lsp_trust = lsp_verbs.add_parser("trust", help="allow language servers in one git workspace (admin)")
    lsp_trust.add_argument("root")
    lsp_untrust = lsp_verbs.add_parser("untrust", help="stop allowing them there, and stop its servers (admin)")
    lsp_untrust.add_argument("root")
    lsp_definition = lsp_verbs.add_parser("definition", help="where the name at a line and column is defined (admin)")
    lsp_definition.add_argument("path", help="a file in the file roots")
    lsp_definition.add_argument("line", type=int)
    lsp_definition.add_argument("column", type=int, help="counted in characters, from 1")
    lsp_clear = lsp_verbs.add_parser("clear", help="forget a failed install (admin)")
    lsp_clear.add_argument("server")

    company = verbs.add_parser("company", help="company-mode work runs (user)")
    company_verbs = company.add_subparsers(dest="action", required=True, metavar="action")
    company_list = company_verbs.add_parser("list", help="every run and its honest headline")
    company_list.add_argument("--json", action="store_true")
    clear_wait = company_verbs.add_parser(
        "clear-wait", help="let a parked run go: clear what it is waiting on (H464)")
    clear_wait.add_argument("run_id")
    clear_wait.add_argument("--json", action="store_true")

    goal = verbs.add_parser("goal", help="propose a goal for a work run, or add a criterion to one (H462)")
    goal_verbs = goal.add_subparsers(dest="action", required=True, metavar="action")
    goal_propose = goal_verbs.add_parser(
        "propose", help="send a goal to the decision inbox; nothing runs until you approve it (admin)")
    goal_propose.add_argument(
        "lines", nargs="+", metavar="line",
        help="the goal: a headline, then optional 'verify: ...', 'scope: ...', 'step: <kind>: ...', "
             "'must not: ...', 'stop when: ...' lines, one per argument; '-' reads them from stdin")
    goal_propose.add_argument("--json", action="store_true")
    goal_subgoal = goal_verbs.add_parser(
        "subgoal", help="add an acceptance criterion to a running goal; it resets nothing (user)")
    goal_subgoal.add_argument("run_id")
    goal_subgoal.add_argument("criterion", nargs="+")
    goal_subgoal.add_argument("--json", action="store_true")

    from .channels import register as register_channels
    register_channels(verbs)
    from .setup_cmd import register as register_setup
    register_setup(verbs)

    pairing = verbs.add_parser("pairing", help="who may talk to the agent over a DM channel (admin, H051)")
    pairing_verbs = pairing.add_subparsers(dest="action", required=True, metavar="action")
    pairing_list = pairing_verbs.add_parser("list", help="every sender the pairing store knows, and its status")
    pairing_list.add_argument("--status", choices=_PAIRING_STATUSES, help="only senders with this status")
    pairing_list.add_argument("--json", action="store_true")
    pairing_approve = pairing_verbs.add_parser("approve", help="let one sender through (pending, blocked or new)")
    pairing_approve.add_argument("channel")
    pairing_approve.add_argument("sender_id")
    pairing_approve.add_argument("--name", default="", help="a label for the sender")
    pairing_approve.add_argument("--json", action="store_true")
    pairing_revoke = pairing_verbs.add_parser(
        "revoke", help="forget one sender: an approved one loses access, a blocked one may ask again")
    pairing_revoke.add_argument("channel")
    pairing_revoke.add_argument("sender_id")
    pairing_revoke.add_argument("--json", action="store_true")
    pairing_clear = pairing_verbs.add_parser(
        "clear-pending", help="drop every pending request (nobody is blocked); a preview without --confirm")
    pairing_clear.add_argument("--confirm", action="store_true", help="actually drop them")
    pairing_clear.add_argument("--json", action="store_true")

    hooks = verbs.add_parser(
        "hooks", help="owner event hooks: programs that run on agent events, each behind an approval card (admin, G17)")
    hooks_verbs = hooks.add_subparsers(dest="action", required=True, metavar="action")
    hooks_list = hooks_verbs.add_parser(
        "list", aliases=["ls"], help="every hook with its event, state and last run, and whether hooks can run here")
    hooks_list.add_argument("--json", action="store_true")
    hooks_add = hooks_verbs.add_parser(
        "add", help="define a hook: queues an approval card showing the exact command; nothing runs until accepted")
    hooks_add.add_argument("event", help="when it runs: tool.before, turn.completed, model.failed … "
                                         "(`nerva hooks events` lists every one)")
    hooks_add.add_argument("argv", nargs="+",
                           help="the program (absolute path) and its fixed arguments; put -- before them")
    hooks_add.add_argument("--matcher", help="a name or glob: of the tool for a tool event (terminal_*), of the command for "
                                              "command.before, of the channel for message.before")
    hooks_add.add_argument("--guard", action="store_true",
                           help="only where a hook may stop something: if it fails, stop the call, the command or the "
                                "message, or hold the answer (fail closed)")
    hooks_add.add_argument("--timeout", type=int, help="seconds before the hook is killed")
    hooks_add.add_argument("--name", help="a label")
    hooks_add.add_argument("--replaces", help="the id of a hook this one replaces once accepted")
    hooks_add.add_argument("--json", action="store_true")
    for verb, text in (("disable", "switch a hook off now (no card)"),
                       ("enable", "turn a switched-off hook back on, or re-approve changed files (queues an approval card)"),
                       ("remove", "delete a hook now (no card)")):
        sub = hooks_verbs.add_parser(verb, aliases=["rm"] if verb == "remove" else [], help=text)
        sub.add_argument("hook_id")
        sub.add_argument("--json", action="store_true")
    hooks_test = hooks_verbs.add_parser(
        "test", help="run one active hook once against a synthetic event (audited as a test)")
    hooks_test.add_argument("hook_id")
    hooks_test.add_argument("--tool", default="terminal_run", help="the tool name in the synthetic event")
    hooks_test.add_argument("--payload-file", help="a JSON object used as the synthetic tool_input")
    hooks_test.add_argument("--json", action="store_true")
    hooks_verbs.add_parser("doctor", help="check every hook: files unchanged since approval, and the blockers")
    hooks_events = hooks_verbs.add_parser(
        "events", help="every event a hook can run on, what a hook may do there, and where Hermes's events are (H567)")
    hooks_events.add_argument("--json", action="store_true")
    hooks_verbs.add_parser("review", help="go through the hooks that wait for approval: each is shown whole and "
                                          "gets its own answer (H021)")

    memory = verbs.add_parser(
        "memory", help="the long-term memory every prompt carries: what it holds, reset it, switch it off (H422)")
    memory_verbs = memory.add_subparsers(dest="action", metavar="action")
    memory_status = memory_verbs.add_parser(
        "status", help="is memory on, and what the agent notes and the user profile hold (the default)")
    memory_status.add_argument("--json", action="store_true")
    memory_reset = memory_verbs.add_parser(
        "reset", help="erase the agent notes, the user profile or both, for good (admin)")
    memory_reset.add_argument("--target", choices=_MEMORY_RESET_TARGETS, default="all",
                              help="which store to erase: all (default), memory (the agent notes) or user")
    memory_reset.add_argument("--yes", "-y", action="store_true", help="skip the typed confirmation")
    memory_reset.add_argument("--json", action="store_true")
    memory_off = memory_verbs.add_parser(
        "off", help="take the curated memory out of every prompt, whatever the posture; nothing is erased (admin)")
    memory_off.add_argument("--json", action="store_true")
    memory_on = memory_verbs.add_parser(
        "on", help="bring the curated memory back into the prompt after `nerva memory off` (admin)")
    memory_on.add_argument("--json", action="store_true")
    memory_pending = memory_verbs.add_parser(
        "pending", help="the memory writes that wait for your decision, in full (admin, H488)")
    memory_pending.add_argument("--json", action="store_true")
    for verb, does in (("approve", "write one held memory change now"),
                       ("reject", "drop one held memory change; nothing is written")):
        decide = memory_verbs.add_parser(verb, help=f"{does} (admin, H488)")
        decide.add_argument("proposal", help="the id `nerva memory pending` shows")
        decide.add_argument("--json", action="store_true")
    memory_approval = memory_verbs.add_parser(
        "approval", help="whether every memory write waits for you; on or off changes it (admin, H424)")
    memory_approval.add_argument("value", nargs="?", choices=("on", "off"), help="omit to read it")
    memory_approval.add_argument("--json", action="store_true")
    memory_provider = memory_verbs.add_parser(
        "provider", help="which store search memory uses now and after a restart; name one to check and save it, "
                         "off to use none (H045)")
    memory_provider.add_argument("choice", nargs="?", choices=("environment", "memory", "sqlite", "qdrant", "off"),
                                 help="omit to read it")
    memory_provider.add_argument("--force", action="store_true", help="save it although the check failed")
    memory_provider.add_argument("--allow", metavar="HOST:PORT",
                                 help="agree that a service on another computer gets the texts, by its address (H600)")
    memory_provider.add_argument("--revoke", action="store_true",
                                 help="take that yes back: a running hub sends nothing more there, at once (H600)")
    memory_provider.add_argument("--gone", metavar="HOST:PORT",
                                 help="say that a service you no longer use is gone for good: deletions stop waiting for "
                                      "it (admin; asks first)")
    memory_provider.add_argument("--yes", action="store_true", help="with --gone: do not ask")
    memory_provider.add_argument("--json", action="store_true")
    memory_move = memory_verbs.add_parser(
        "move", help="take search memory to another store now: copy it, check that it answers the same, use it and "
                     "erase the old one (admin, H432)")
    memory_move.add_argument("to", choices=("sqlite", "qdrant"))
    memory_move.add_argument("--allow", metavar="HOST:PORT",
                             help="agree that a service on another computer gets the texts, by its address")
    memory_move.add_argument("--yes", action="store_true", help="do not ask")
    memory_move.add_argument("--json", action="store_true")

    agents = verbs.add_parser(
        "agents", help="the owner's roster: create, rename, retire and restore agents, and set one's "
                       "model or turn it off (admin, H202, H260)")
    agent_verbs = agents.add_subparsers(dest="action", metavar="action")
    agents_list = agent_verbs.add_parser(
        "list", help="every agent, active and retired, and what the owner changed (the default)")
    agents_list.add_argument("--json", action="store_true")
    agents_create = agent_verbs.add_parser(
        "create", help="create an agent from a template or blank, kept across restarts")
    agents_create.add_argument("name", help="the display name")
    agents_create.add_argument("--template", default="",
                               help="a template key (nerva agents list shows them); default: blank")
    agents_create.add_argument("--id", dest="agent_id", default="", help="the agent id; default: from the name")
    agents_create.add_argument("--tier", default="", choices=("", *_AGENT_TIERS),
                               help="the roster tier; default: the template's")
    agents_create.add_argument("--json", action="store_true")
    agents_rename = agent_verbs.add_parser("rename", help="give an agent a new display name for good; the id stays")
    agents_rename.add_argument("agent_id")
    agents_rename.add_argument("name")
    agents_rename.add_argument("--json", action="store_true")
    agents_retire = agent_verbs.add_parser(
        "retire", help="take an agent out of the hub; nothing is deleted and restore brings it back")
    agents_retire.add_argument("agent_id")
    agents_retire.add_argument("--reason", default="", help="why, kept with the roster entry")
    agents_retire.add_argument("--yes", "-y", action="store_true", help="skip the typed confirmation")
    agents_retire.add_argument("--json", action="store_true")
    agents_restore = agent_verbs.add_parser("restore", help="bring a retired agent back as it was")
    agents_restore.add_argument("agent_id")
    agents_restore.add_argument("--json", action="store_true")
    agents_config = agent_verbs.add_parser(
        "config", help="what an agent runs with on every surface and who set it; with a flag, change it (H260)")
    agents_config.add_argument("agent_id")
    agents_config.add_argument("--surface", default="",
                               help="change this surface only (web, telegram, job, ...); default: every surface")
    agents_config.add_argument("--model", default=None, metavar="PROVIDER:MODEL",
                               help="the model this agent answers with, or 'inherit' to take its own away")
    agents_switch = agents_config.add_mutually_exclusive_group()
    agents_switch.add_argument("--enable", action="store_const", const=True, dest="enabled", default=None,
                               help="turn the agent on")
    agents_switch.add_argument("--disable", action="store_const", const=False, dest="enabled",
                               help="turn the agent off: messages and jobs that name it are refused")
    agents_switch.add_argument("--inherit-enabled", action="store_true",
                               help="take the switch away, so the wider value applies again")
    agents_config.add_argument("--json", action="store_true")


    # H046 — Hermes's `hermes journey` (aliases `learning`, `memory-graph`): the learning
    # timeline the HUD's TODAY card reads, every learned entry with its id, and one of them
    # edited or forgotten by that id.
    journey = verbs.add_parser(
        "journey", aliases=list(_JOURNEY_ALIASES),
        help="look back at what the assistant did and learned: the timeline (the default), every "
             "learned entry with its id, and one edited or forgotten by its id (reads: user; writes: admin)")
    journey.add_argument("--days", type=_bounded_int(1, 30), metavar="1-30", default=_JOURNEY_DAYS,
                         help=f"how far back the timeline looks (default {_JOURNEY_DAYS}, the most it serves)")
    journey.add_argument("--kind", choices=("action", "learning", "followup"),
                         help="only one kind of timeline entry (learning: only what it learned)")
    journey.add_argument("--limit", type=_bounded_int(1, 500), metavar="1-500", default=_JOURNEY_LIMIT,
                         help=f"at most this many timeline entries, newest first (default {_JOURNEY_LIMIT})")
    journey.add_argument("--json", action="store_true")
    journey_verbs = journey.add_subparsers(dest="action", metavar="action")
    # A sub-verb's --json must not reset the verb's own (`nerva journey --json list`).
    journey_list = journey_verbs.add_parser(
        "list", help="every learned entry, whatever its age, oldest first, each with the id show/edit/"
                     "delete take: the agent's notes, the user profile, the skills it learned, stored facts")
    journey_list.add_argument("--store", choices=_JOURNEY_STORES, help="only one store")
    journey_list.add_argument("--limit", dest="list_limit", type=_bounded_int(1, 5000), metavar="1-5000",
                              default=None, help="only the newest this many (default: every one, up to 5000)")
    journey_list.add_argument("--json", action="store_true", default=argparse.SUPPRESS)
    journey_show = journey_verbs.add_parser("show", help="one learned entry, whatever its age (a skill: its SKILL.md)")
    journey_show.add_argument("entry", help=_JOURNEY_ENTRY_HELP)
    journey_show.add_argument("--json", action="store_true", default=argparse.SUPPRESS)
    journey_delete = journey_verbs.add_parser(
        "delete", help="forget one learned entry (a skill is archived, recoverable; one awaiting review is "
                       "discarded); admin, crosses kg.write")
    journey_delete.add_argument("entry", help=_JOURNEY_ENTRY_HELP)
    journey_delete.add_argument("--yes", "-y", action="store_true", help="skip the typed confirmation")
    journey_delete.add_argument("--json", action="store_true", default=argparse.SUPPRESS)
    journey_edit = journey_verbs.add_parser(
        "edit", help="change what one learned entry says (a skill: its SKILL.md) in $VISUAL/$EDITOR, or "
                     "--text; admin, crosses kg.write")
    journey_edit.add_argument("entry", help=_JOURNEY_ENTRY_HELP)
    journey_edit.add_argument("--text", metavar="TEXT",
                              help="the new text, without opening an editor ('-' reads it from stdin)")
    journey_edit.add_argument("--json", action="store_true", default=argparse.SUPPRESS)

    webhook = verbs.add_parser("webhook", help="webhooks: subscribe an external system's events to an agent, or send Nerva's own (outbound) (admin)")
    webhook_verbs = webhook.add_subparsers(dest="action", required=True, metavar="action")
    webhook_subscribe = webhook_verbs.add_parser(
        "subscribe", help="create a hook that runs an agent or workflow on each delivery; its credential is shown once")
    webhook_subscribe.add_argument("target", help="the agent or workflow id the hook runs")
    webhook_subscribe.add_argument("--type", dest="target_type", choices=("agent", "workflow"), default="agent")
    webhook_subscribe.add_argument("--name", default="", help="a label for the hook (default: the target)")
    webhook_subscribe.add_argument("--signed", action="store_true",
                                   help="HMAC-signed deliveries (X-Signature-256, or GitHub's X-Hub-Signature-256, over the raw body) "
                                        "instead of a token")
    webhook_subscribe.add_argument("--events", default="",
                                   help="comma-separated event names the hook runs, e.g. push,issues (empty: every event)")
    webhook_subscribe.add_argument("--prompt", default="",
                                   help="prompt template over the payload, e.g. '{event} on {repository.full_name}'; "
                                        "with github_review, what the reviewer should look at, sent as written")
    webhook_subscribe.add_argument("--deliver", choices=_WEBHOOK_DESTINATIONS, default="log",
                                   help="where the reply goes: the log, one of your own channels, or github_review: "
                                        "a review of each pull request, drafted for your approval (needs --signed and --repo)")
    webhook_subscribe.add_argument("--repo", default="", metavar="OWNER/NAME",
                                   help="the GitHub repository a github_review hook reviews")
    webhook_subscribe.add_argument("--deliver-only", action="store_true",
                                   help="skip the agent: the rendered text goes straight to the channel")
    webhook_subscribe.add_argument("--description", default="")
    webhook_subscribe.add_argument("--filter", default=None,
                                   help='JSON list of rules every delivery must satisfy, e.g. \'[{"path": "ref", "op": "eq", '
                                        '"value": "refs/heads/main"}]\'; ops: eq ne contains startswith endswith glob in exists missing')
    webhook_subscribe.add_argument("--transform", default=None, metavar="FILE",
                                   help="a Python script that reads each delivery ({event, payload, text} as JSON on stdin) "
                                        "and prints the text to pass on; no output, [SILENT] or a nonzero exit drops it "
                                        "(runs in a Docker container without network)")
    webhook_subscribe.add_argument("--json", action="store_true")
    webhook_list = webhook_verbs.add_parser("list", help="every hook, its credential kind, switch, calls and filter")
    webhook_list.add_argument("--json", action="store_true")
    webhook_remove = webhook_verbs.add_parser("remove", help="delete a hook: the sender's token or secret dies with it")
    webhook_remove.add_argument("hook_id")
    webhook_remove.add_argument("--json", action="store_true")
    webhook_test = webhook_verbs.add_parser(
        "test", help="send a correctly signed sample delivery through the hook's receive path, dry, and show the outcome")
    webhook_test.add_argument("hook_id")
    webhook_test.add_argument("--event", default="", help="the event the sample names (default: the hook's first subscribed event)")
    webhook_test.add_argument("--payload", default=None, help="a JSON object to send instead of the built-in sample")
    webhook_test.add_argument("--json", action="store_true")
    from .outbound_webhooks import register_parser as configure_outbound
    configure_outbound(webhook_verbs)

    jobs = verbs.add_parser("jobs", help="your scheduled jobs (admin)")
    jobs_verbs = jobs.add_subparsers(dest="action", required=True, metavar="action")
    jobs_list = jobs_verbs.add_parser("list", help="every job and whether the scheduler is alive")
    jobs_list.add_argument("--json", action="store_true")
    jobs_verbs.add_parser("blueprints", help="one-tap job templates")
    jobs_suggestions = jobs_verbs.add_parser(
        "suggestions", help="automations Nerva suggests: list them, accept one or dismiss it for good")
    jobs_suggestions.add_argument("decision", nargs="?", choices=("accept", "dismiss"))
    jobs_suggestions.add_argument("key", nargs="?", metavar="NAME")
    jobs_create = jobs_verbs.add_parser("create", help="arm a job from a blueprint or from parts")
    jobs_create.add_argument("--blueprint", help="blueprint id (see `nerva jobs blueprints`)")
    jobs_create.add_argument("--param", action="append", default=[], metavar="KEY=VALUE", help="blueprint parameter")
    jobs_create.add_argument("--name")
    jobs_create.add_argument("--when", help="plain words ('every weekday at 7') or a five-field cron")
    # dest differs from the subparser's own `action` dest, which an option default would clobber.
    jobs_create.add_argument("--action", dest="action_json", help='JSON, e.g. {"type":"remind","message":"stand up"}')
    jobs_create.add_argument("--first-run", dest="first_run", action=argparse.BooleanOptionalAction, default=None,
                             help="fire once now whatever the schedule (--no-first-run: never); by default only an "
                                  "interval job fires at once")
    jobs_create.add_argument("--json", action="store_true")
    jobs_create.add_argument("--toolsets", help="model ask: default, none, or comma-separated installed IDs from jobs doctor; requires complete --options")
    jobs_create.add_argument("--reasoning-effort", choices=("default", "none", "minimal", "low", "medium", "high", "xhigh", "max", "ultra"),
                             help="model ask: one canonical reasoning effort or default; requires complete --options")
    jobs_create.add_argument("--workdir", help="script-only cwd; requires complete --options with script and no_agent true")
    jobs_create.add_argument("--media-id", action="append", help="opaque artifact ID for an explicit reminder action; repeat up to 8 times")
    jobs_create.add_argument("--options", help='JSON options: repeat, deliver ([] disables delivery); ask jobs accept model/provider pins (configured route only; deterministic compression, no embedding recall)')
    jobs_create.add_argument("--deliver", metavar="CHANNELS",
                             help="where results go: channel names or '#names' from jobs doctor separated by commas, "
                                  "origin (the chat it was scheduled from), all (every connected channel), "
                                  "none (run history only) or default (your owner channel)")
    create_continuity = jobs_create.add_mutually_exclusive_group()
    create_continuity.add_argument("--continuity", dest="continuity", action="store_true", default=None,
                                   help="include previous model output on later runs")
    create_continuity.add_argument("--no-continuity", dest="continuity", action="store_false",
                                   help="omit previous model output on later runs")
    jobs_create.add_argument("--context-from", action="append", metavar="ID",
                             help="include the latest eligible output of this job; repeat for up to eight IDs or self")
    _selection_flags(jobs_create)
    jobs_edit = jobs_verbs.add_parser("edit", help="change an existing job's name, schedule or action")
    jobs_edit.add_argument("job_id")
    jobs_edit.add_argument("--name")
    jobs_edit.add_argument("--when", help="plain words ('every weekday at 7') or a five-field cron")
    jobs_edit.add_argument("--action", dest="action_json", help='JSON, e.g. {"type":"remind","message":"stand up"}')
    jobs_edit.add_argument("--json", action="store_true")
    jobs_edit.add_argument("--toolsets", help="model ask: default, none, or comma-separated installed IDs from jobs doctor; requires complete --options")
    jobs_edit.add_argument("--reasoning-effort", choices=("default", "none", "minimal", "low", "medium", "high", "xhigh", "max", "ultra"),
                           help="model ask: one canonical reasoning effort or default; requires complete --options")
    jobs_edit.add_argument("--workdir", help="script-only cwd; requires complete --options; empty clears the field")
    jobs_edit.add_argument("--media-id", action="append", help="replace reminder attachments; requires --action and explicitly reauthorizes content/owner")
    jobs_edit.add_argument("--options", help="replace advanced options as JSON; model/provider pins use deterministic compression and omit embedding recall")
    jobs_edit.add_argument("--deliver", metavar="CHANNELS",
                           help="replace where results go and keep the other options: channel names or '#names' from jobs "
                                "doctor separated by commas, origin (the chat it was scheduled from), "
                                "all (every connected channel), none (run history only) or default (your owner channel)")
    edit_continuity = jobs_edit.add_mutually_exclusive_group()
    edit_continuity.add_argument("--continuity", dest="continuity", action="store_true", default=None,
                                 help="include previous model output on later runs")
    edit_continuity.add_argument("--no-continuity", dest="continuity", action="store_false",
                                 help="omit previous model output on later runs")
    edit_context = jobs_edit.add_mutually_exclusive_group()
    edit_context.add_argument("--context-from", action="append", metavar="ID",
                              help="replace external context sources; repeat for up to eight IDs or self")
    edit_context.add_argument("--clear-context-from", action="store_true",
                              help="clear external context sources without replacing other options")
    _selection_flags(jobs_edit)
    for verb, help_text in (("doctor", "scheduler health; exit 1 when it reports a problem"),
                            ("tick", "run one scheduler pass now")):
        sub = jobs_verbs.add_parser(verb, help=help_text)
        sub.add_argument("--json", action="store_true")
    wake = jobs_verbs.add_parser("wake", help="start the hub for the job that is due, and let it end when the jobs are done "
                                              "(what the setting jobs.wake has the computer run)")
    wake.add_argument("--file", default="", help="the wake.json to go by (default: this data folder's)")
    wake.add_argument("--now", action="store_true", help="also when nothing is due yet")
    incidents = jobs_verbs.add_parser("incidents", help="list or acknowledge durable job failures")
    incidents.add_argument("operation", nargs="?", choices=("list", "ack"), default="list")
    incidents.add_argument("incident_id", nargs="?", type=int)
    incidents.add_argument("--state", choices=("detected", "alerted", "closed"))
    incidents.add_argument("--job-id")
    incidents.add_argument("--limit", type=int)
    incidents.add_argument("--json", action="store_true")
    deliveries = jobs_verbs.add_parser("deliveries", help="review scheduled output deliveries or recover one")
    delivery_verbs = deliveries.add_subparsers(dest="delivery_action", required=True)
    delivery_list = delivery_verbs.add_parser("list", help="unresolved deliveries including held, newest first")
    delivery_list.add_argument("--all", action="store_true", help="also include sent and acknowledged deliveries")
    delivery_list.add_argument("--job-id")
    delivery_list.add_argument("--before", type=int, help="older than this delivery ID")
    delivery_list.add_argument("--limit", type=int, default=50)
    delivery_list.add_argument("--json", action="store_true")
    delivery_show = delivery_verbs.add_parser("show", help="show saved output for one unsent, held or unknown delivery")
    delivery_show.add_argument("delivery_id", type=int)
    delivery_show.add_argument("--json", action="store_true")
    for action, description in (("retry", "send the original run output to this destination once"),
                                ("acknowledge", "close without sending or proving arrival")):
        delivery_action = delivery_verbs.add_parser(action, help=description)
        delivery_action.add_argument("delivery_id", type=int)
        delivery_action.add_argument("--revision", required=True, help="revision from deliveries list")
        delivery_action.add_argument("--json", action="store_true")
    notepad = jobs_verbs.add_parser("notepad", help="read legacy note or manage named job notes")
    notepad.add_argument("job_id")
    notepad.add_argument("operation", nargs="?", choices=("list", "get", "set", "delete"), default="list")
    notepad.add_argument("key", nargs="?")
    notepad.add_argument("value", nargs="?")
    notepad.add_argument("--text", help="replacement text; an empty string clears notes")
    notepad.add_argument("--json", action="store_true")
    for name, help_text in (
        ("status", "job configuration and recent runs"),
        ("remove", "remove a job but retain its run history"),
        ("pause", "stop a job from firing"),
        ("resume", "let a paused job fire again"),
        ("run", "fire a job now, even if paused"),
        ("delete", "remove a job but retain its run history"),
    ):
        sub = jobs_verbs.add_parser(name, help=help_text)
        sub.add_argument("job_id")
        sub.add_argument("--json", action="store_true")
        if name == "pause":
            sub.add_argument("--reason", default="")
        if name == "status":
            sub.add_argument("--request", help="durable manual-run receipt id")
    runs = jobs_verbs.add_parser("runs", help="recent attempts, including deleted jobs")
    runs.add_argument("job_id", nargs="?")
    runs.add_argument("--limit", type=int)
    runs.add_argument("--before", type=int, help="show retained runs older than this run ID")
    runs.add_argument("--json", action="store_true")

    todo = verbs.add_parser("todo", help="the checklists the agent keeps while it works")
    todo.add_argument("session", nargs="?", help="one session's plan (else the recent ones)")
    todo.add_argument("--json", action="store_true")

    sessions = verbs.add_parser(
        "sessions", help="recent conversation sessions",
        description="List and organize conversations. Pin, unpin, archive and unarchive apply to the "
                    "whole conversation lineage. Archiving clears loaded skills; nothing is deleted.")
    sessions.add_argument("--json", action="store_true")
    sessions.add_argument("--archived", action="store_true", help="list archived conversations only")
    session_verbs = sessions.add_subparsers(dest="session_action")
    from .session_branch import register as register_session_branch
    register_session_branch(session_verbs)
    from .session_prune import register as register_session_prune
    register_session_prune(session_verbs)
    from .session_list import register as register_session_list
    from .session_list import register_bulk_archive
    register_session_list(session_verbs)
    history = session_verbs.add_parser(
        "history", aliases=["browse"], help="scan paginated owner history with client-side metadata filters; "
        "browse is the same as history --interactive",
        description="Read a bounded scan of owner session metadata, filtered client-side. "
                    "This is not a fixed snapshot or a completeness claim. Age uses started_at "
                    "and one UTC time per run; naive timestamps are interpreted as UTC.",
        epilog="Resume with --cursor TOKEN and repeat the same filters. The raw server cursor "
               "is bound to --archived and --telegram, which the hub applies, and not to the other "
               "filters; the age anchor advances on the next invocation.")
    history.add_argument("--archived", dest="history_archived", action="store_true")
    history.add_argument("--limit", type=int, default=100, help="matching result cap, 1..1000 (default 100)")
    history.add_argument("--max-pages", type=int, default=10, help="scan page cap, 1..100 (default 10)")
    history.add_argument("--cursor", help="raw server continuation token")
    history_agent = history.add_mutually_exclusive_group()
    history_agent.add_argument("--agent", help="exact agent identifier")
    history_agent.add_argument("--unassigned", action="store_true", help="missing, null or empty agent")
    history.add_argument("--older-than", dest="older_than_days", type=int, help="started at least DAYS ago, 0..36500")
    history.add_argument("--query", help="literal case-insensitive metadata text, 1..256 characters")
    history.add_argument("--source", choices=("native", "hermes", "claude", "codex", "nerva", "unknown"),
                         help="exact recorded session source")
    history.add_argument("--telegram", choices=("only", "hide"),
                         help="show only chats that hold a message sent from Telegram, or hide them; "
                              "the hub filters before paging")
    history.add_argument("--min-tool-calls", type=int, help="minimum retained assistant tool calls (inclusive)")
    history.add_argument("--max-tool-calls", type=int, help="maximum retained assistant tool calls (inclusive)")
    history.add_argument("--interactive", action="store_true", help="browse pages and inspect a selected recap")
    history.add_argument("--json", action="store_true", default=argparse.SUPPRESS)
    from .session_search import register as register_session_search
    register_session_search(session_verbs)
    renamed = session_verbs.add_parser("rename", help="set a human conversation title")
    renamed.add_argument("session_id")
    renamed.add_argument("title", help="one line of 1 to 100 characters")
    renamed.add_argument("--json", action="store_true", default=argparse.SUPPRESS)
    for action, explanation in (
        ("pin", "pin the whole conversation lineage"),
        ("unpin", "unpin the whole conversation lineage"),
        ("archive", "archive the whole conversation lineage; clears loaded skills, nothing is deleted"),
        ("unarchive", "restore the whole conversation lineage to the active list"),
        ("close", "end what the conversation still runs, then archive it; nothing is deleted"),
    ):
        stamp = session_verbs.add_parser(action, help=explanation, description=explanation)
        if action == "archive":
            # H438: without an ID, the conversations a filter means, after a review.
            stamp.add_argument("session_id", nargs="?")
            register_bulk_archive(stamp)
        else:
            stamp.add_argument("session_id")
        stamp.add_argument("--json", action="store_true", default=argparse.SUPPRESS)
    continuation = session_verbs.add_parser("continue", help="create a new session carrying retained context; does not switch default")
    continuation.add_argument("source_session_id")
    continuation.add_argument("--request-id", required=True, help="stable UUID for safe retry")
    continuation.add_argument("--json", action="store_true")
    imported = session_verbs.add_parser("import", help="import a local Claude Code/Codex JSONL conversation")
    imported.add_argument("--from", dest="foreign_source", choices=("claude", "codex"), required=True)
    imported.add_argument("path", help="owner-selected local JSONL path")
    imported.add_argument("--json", action="store_true")
    # H652 — the session's saved full turns as training data (admin; capture is opt-in).
    exported = session_verbs.add_parser(
        "export", help="the session's saved full turns (tool calls and results kept) as JSONL training data")
    exported.add_argument("session_id")
    exported.add_argument("--format", dest="export_format", choices=("sharegpt", "messages"), default="sharegpt",
                          help="sharegpt: Hermes conversations of from/value (default); messages: OpenAI chat rows")
    exported.add_argument("--sharegpt", dest="export_format", action="store_const", const="sharegpt",
                          help="same as --format sharegpt")
    exported.add_argument("--completed-only", action="store_true",
                          help="only turns that ended on the model's own answer")
    exported.add_argument("-o", "--out", default="-", help="output JSONL path ('-' = stdout)")
    exported.add_argument("--json", action="store_true")

    transcript = session_verbs.add_parser(
        "transcript", help="export redacted retained current conversation text as JSON",
        description="Export the session's redacted retained current history (user and assistant text).")
    transcript.add_argument("session_id")
    transcript.add_argument("-o", "--out", default="-", help="create-only JSON output path ('-' = stdout)")
    transcript.add_argument("--transfer", action="store_true", help="include title, archive and pin placement for another profile")
    transcript.add_argument("--all", dest="whole", action="store_true",
                            help="every message, not only the newest 100; such a file is for reading, not for restore")
    transcript.add_argument("--json", action="store_true", default=argparse.SUPPRESS, help="JSON output (already the default)")
    restored = session_verbs.add_parser("restore", help="preview or restore one retained conversation JSON into this local profile")
    restored.add_argument("file", help="regular UTF-8 transcript file")
    restored.add_argument("--confirm", metavar="SHA256", help="restore only the exact previewed document")
    restored.add_argument("--json", action="store_true", default=argparse.SUPPRESS)

    chat = verbs.add_parser(
        "chat",
        help="one scripted turn: send a message, print the reply (scripts, cron, CI)",
        description="One turn in, one answer out. The message is the MESSAGE argument, else "
                    "--file PATH (- reads stdin), else whatever is piped on stdin; a terminal is "
                    "never read for the message. With -z the answer is the ONLY thing on stdout and every "
                    "diagnostic goes to stderr, so the command composes in a pipeline. A turn that "
                    "did not complete — one that queued an approval, was refused, or came back "
                    "empty — prints nothing on stdout and exits non-zero. Exit 0 answered · 1 the "
                    "turn did not complete · 2 usage · 3 no hub · 4 not authorised · 130 "
                    "interrupted.",
        epilog="examples:\n"
               "  nerva chat -z \"what is on my calendar?\"\n"
               "  echo \"summarise this\" | nerva chat -z --usage-file spend.json\n"
               "  nerva chat -z -f prompt.txt --agent athena\n"
               "  nerva chat -z --image screenshot.png \"what does this error say?\"\n"
               "  nerva chat -i            (the interactive chat on this terminal; /keys inside)\n"
               "  nerva chat -i \"look at this\" --image shot.png   (start it with a first message)\n"
               "  nerva chat -i -r latest  (resume; a clean exit prints the id to resume)\n"
               "  nerva chat -w login --fetch \"fix the login test\"   (in a git worktree of its own)\n"
               "\n"
               "This verb never auto-approves. If the turn queues an action for approval it\n"
               "stays queued: stdout is empty, the exit code is 1, and stderr names what to\n"
               "decide with `nerva approvals`.\n"
               "\n"
               "Run from a terminal (stdin not piped), the turn's questions are asked right\n"
               "here while it runs: a clarify question, a missing secret (typed without echo,\n"
               "stored only in the hub's secret store) and, after the turn, each approval card\n"
               "it queued (accept, reject, defer, or leave it queued). --no-prompts turns this off.",
        formatter_class=argparse.RawDescriptionHelpFormatter)
    chat.add_argument("message", nargs="?",
                      help="the message; omit it to read --file or stdin")
    chat.add_argument("-f", "--file", metavar="PATH",
                      help="read the message from PATH, or from stdin when PATH is -")
    chat.add_argument("-z", "--oneshot", action="store_true",
                      help="only the answer on stdout; diagnostics on stderr; non-zero when the "
                           "turn did not complete")
    chat.add_argument("--usage-file", metavar="PATH",
                      help="write a JSON report of this run (written even when it fails)")
    chat.add_argument("--agent", help="address one agent instead of the router")
    chat.add_argument("-s", "--skills", action="append", metavar="NAMES",
                      help="preload 1–5 skills for ordinary text turns; comma-separated or repeated; "
                           "slash commands and image turns run separately")
    # Keep CLI help/completion stdlib-only; test parity with the runtime ladder.
    chat.add_argument("--reasoning", choices=("none", "minimal", "low", "medium", "high", "xhigh", "max", "ultra"),
                      help="reasoning effort for this invocation only")
    chat.add_argument("--model", metavar="MODEL",
                      help="the model for this invocation only, as in qwen3:8b or gemini:gemini-2.5-pro; nothing "
                           "is saved. If it cannot answer, the message is refused and no other model answers")
    chat.add_argument("--provider", metavar="NAME",
                      help="the provider for this invocation only: lm-studio, ollama, gemini, anthropic or the hub's "
                           "own cloud provider. Without --model, the model the hub uses there")
    selection = chat.add_mutually_exclusive_group()
    selection.add_argument("--session", help="explicit existing conversation session")
    selection.add_argument("-r", "--resume", metavar="SELECTOR", help="exact ID, unique prefix, title, latest, or @claude/@codex")
    selection.add_argument("-c", "--continue", dest="continue_latest", action="store_true",
                           help="use the latest unarchived conversation and print a free recap")
    chat.add_argument("-w", "--worktree", metavar="NAME",
                      help="work in the git worktree NAME of the project (llm.project_dir), made when it is not there. "
                           "Without --session, -r or -c: in the conversation that has that tree, else in a new one")
    chat.add_argument("--from", dest="worktree_from", metavar="BASE",
                      help="with -w, for a new tree: the branch, tag or commit it begins at, as in origin/main "
                           "(the project's current one)")
    chat.add_argument("--fetch", dest="worktree_fetch", action="store_true",
                      help="with -w, for a new tree: ask the remote for that branch first (without --from its default "
                           "branch). This connects to the address of the remote")
    chat.add_argument("--json", action="store_true")
    chat.add_argument("-i", "--interactive", action="store_true",
                      help="an interactive chat on this terminal (H224): Enter sends, Alt+Enter is a "
                           "newline, Ctrl+C clears / stops the turn / exits, Tab completes, "
                           "/keys lists the rest")
    chat.add_argument("--no-history", action="store_true",
                      help="with -i: keep no history file (NERVA_CHAT_HISTORY=off does it for every chat)")
    chat.add_argument("--no-prompts", action="store_true",
                      help="do not answer the turn's questions, secret requests or approvals here, "
                           "even on a terminal")
    chat.add_argument("--save-files", metavar="DIR", default=None,
                      help="save the files the reply hands over in this folder (an existing file is never "
                           "written over); without it they are only named")
    chat.add_argument("--image", action="append", metavar="PATH",
                      help="ask the vision model about this PNG/JPEG/GIF/WebP/BMP/TIFF/AVIF file (up to 8, 4 MiB "
                           "each); the turn goes to the hub's vision model only, never to an agent")
    chat.add_argument("--clipboard-image", action="store_true",
                      help="attach the image on the clipboard (wl-paste, xclip, pngpaste, "
                           "osascript, or PowerShell on Windows and WSL), as --image does")
    chat.add_argument("--remote-vision", metavar="URL",
                      help="acknowledge that the images go to this vision destination off the "
                           "hub's machine; it must name the destination the hub reports")
    _selection_flags(chat)

    acp = verbs.add_parser(
        "acp",
        help="be an editor's coding agent over the Agent Client Protocol (stdio)",
        description="Speak the Agent Client Protocol (JSON-RPC on stdin/stdout) so an editor "
                    "(Zed, JetBrains, any ACP client) drives Nerva as its coding agent. Every turn "
                    "runs in the running hub; every permission the editor answers is the same "
                    "decision as the HUD's approval card; no answer is a reject. Needs the hub "
                    "and JARVIS_ADMIN_TOKEN (to decide approvals). See docs/ACP_EDITORS.md.",
        epilog="examples:\n"
               "  nerva acp --check\n"
               "  python /path/to/jarvis-hub/scripts/nerva.py acp   # the command an editor launches",
        formatter_class=argparse.RawDescriptionHelpFormatter)
    acp.add_argument("--check", action="store_true",
                     help="check the hub, the credential and the protocol setup, then exit")
    acp.add_argument("--version", action="store_true",
                     help="print the agent's version and ACP protocol version, then exit")
    acp.add_argument("--permission-timeout", type=float, metavar="SECONDS", default=None,
                     help="seconds the editor has to answer a permission before it is a reject "
                          "(default JARVIS_ACP_PERMISSION_TIMEOUT, else 300)")
    acp.add_argument("--token-file", metavar="PATH",
                     help="read the owner's admin token from PATH (your own file, mode 0600, not a "
                          "link) instead of the environment, so the editor's settings hold no token")

    send = verbs.add_parser(
        "send",
        help="message a configured channel, or reply to an inbox thread (scripts, cron, CI)",
        description="Send one message with no model call. The body is the MESSAGE argument, else "
                    "--file PATH (- reads stdin), else whatever is piped on stdin; a terminal is "
                    "never read, with or without -f -. Bodies are text of up to 4,000 characters as "
                    "delivered (the subject counts where it becomes the first line). --attach sends "
                    "files after the words, to your own private Telegram chat only. The hub reads "
                    "them, so a file must be on the hub's machine, in its outputs/ folder or a folder "
                    "listed in NERVA_MEDIA_DELIVERY_DIRS; when one may not leave, nothing is sent. "
                    "The answer names the chat and Telegram's number of the message. "
                    "Exit 0 sent, or waiting for your approval (the output says which) · 1 not "
                    "delivered (the hub refused, or the transport failed), not all of it, or not "
                    "confirmed (it may have arrived; the text says so) · 2 usage · 3 no hub · "
                    "4 not authorised.",
        epilog="examples:\n"
               "  nerva send --channel telegram \"deploy finished\"\n"
               "  echo \"RAM 92%\" | nerva send --channel telegram\n"
               "  nerva send --channel telegram -s \"[CI]\" -f build.log\n"
               "  nerva send --channel telegram --key backup-2026-12-24 \"backup finished\"\n"
               "  nerva send --channel telegram -a outputs/report.pdf \"the report\"\n"
               "  nerva send --list telegram",
        formatter_class=argparse.RawDescriptionHelpFormatter)
    target = send.add_mutually_exclusive_group(required=True)
    target.add_argument("--list", action="store_true",
                        help="list configured channels and inbox targets; MESSAGE, if given, filters by channel")
    target.add_argument("--to", metavar="THREAD_ID", help="exact thread id from --list (a governed reply)")
    target.add_argument("--channel", metavar="CHANNEL",
                        help="a configured destination from --list (telegram, voice, …) — no thread needed")
    send.add_argument("message", nargs="?",
                      help="the message (up to 4,000 characters); omit it to read --file or stdin")
    send.add_argument("-f", "--file", metavar="PATH",
                      help="read the body from PATH, or from stdin when PATH is -")
    send.add_argument("-a", "--attach", metavar="PATH", action="append", default=[],
                      help="send this file too (up to 4 times); a 'MEDIA: PATH' line in the MESSAGE "
                           "argument does the same, one in --file or stdin is text")
    send.add_argument("-s", "--subject", metavar="LINE",
                      help="one printable subject line (≤200), sent as the first line of the message")
    send.add_argument("--key", metavar="KEY",
                      help="names this delivery, so that a script may run again: within 24 hours the same key is not "
                           "sent twice to the same --channel while an earlier try arrived or may have. For words only, "
                           "not with --attach")
    send.add_argument("-q", "--quiet", action="store_true", help="print nothing on success")
    send.add_argument("--json", action="store_true")

    desktop = verbs.add_parser(
        "desktop", help="start the desktop app; with an action: may Nerva see and use this screen")
    desktop_launch.register(desktop)
    desktop_verbs = desktop.add_subparsers(dest="sub", metavar="action")
    desktop_status = desktop_verbs.add_parser(
        "status", help="the ordered setup path for this host, and the first thing to do")
    desktop_status.add_argument("--json", action="store_true", default=argparse.SUPPRESS)
    desktop_grant = desktop_verbs.add_parser(
        "grant", help="open the OS pane where you award a permission (owner; grants nothing itself)")
    desktop_grant.add_argument("step", help="the step key from `nerva desktop status`")
    desktop_guide.register(desktop_verbs)

    # H089 — the hub as a per-user service (systemd user unit / launchd agent).
    service_install.register(verbs)
    from .hub_cmd import register as configure_hub
    configure_hub(verbs)

    # H014 — the same module uninstall.sh / UNINSTALL.bat run; nothing is decided here.
    # On Windows the verb runs from the .venv it would delete (locked), so the module refuses
    # the software removal there and points to UNINSTALL.bat; --dry-run/--gui-only still work.
    uninstall = verbs.add_parser(
        "uninstall", help="remove the installed software (offline; your data stays unless --purge-data;"
                          " on Windows use UNINSTALL.bat for the engine — the running .venv is locked)")
    uninstall.add_argument("--dry-run", action="store_true",
                           help="print what would be removed and whether data would be purged")
    uninstall.add_argument("--confirm", action="store_true", help="required to actually remove anything")
    uninstall.add_argument("--purge-data", action="store_true",
                           help="also erase the data root (backup-first; needs the folder name typed back)")
    uninstall.add_argument("--yes-purge", metavar="PATH",
                           help="the data root's absolute path, for --purge-data without a prompt")
    uninstall.add_argument("--no-backup", action="store_true", help="with --purge-data, skip the backup")
    uninstall.add_argument("--gui", action="store_true", help="also remove the desktop app")
    uninstall.add_argument("--gui-only", action="store_true",
                           help="remove only the desktop app; keep the engine and your data")
    uninstall.add_argument("--gui-summary", action="store_true",
                           help="JSON probe of the desktop app (installed, paths); removes nothing")
    uninstall.add_argument("--root", help="app root to uninstall from")

    security = verbs.add_parser(
        "security", help="checks you can run on this box: known vulnerabilities in what is installed")
    security.set_defaults(action="audit")
    security_verbs = security.add_subparsers(dest="action", metavar="action")
    security.add_argument("--skip-venv", action="store_true", help="omit installed interpreter distributions")
    security.add_argument("--skip-plugins", action="store_true", help="omit registered extension Python pins")
    security.add_argument("--skip-mcp", action="store_true", help="omit saved pinned npx/uvx MCP packages")
    security_audit = security_verbs.add_parser(
        "audit",
        help="known vulnerabilities in this interpreter, declared extension pins, and saved pinned MCP commands, "
             "from OSV.dev — exit 0 clean · 1 findings at/above --fail-on · 5 database not "
             "consulted (nothing is claimed)",
        description="Checks this interpreter's installed distributions, owner-declared extension "
                    "Python pins, and exact pinned npx/uvx refs in saved MCP commands against OSV.dev. "
                    "Unpinned or unsupported commands are named as unaudited; declared pins are not "
                    "proof of extension installation or activation. System packages are outside scope. "
                    "Only package name+version pairs leave the machine after hub egress authorization. Exit 0 clean · "
                    "1 findings at/above --fail-on · 5 the database was not consulted or the audit "
                    "did not complete (nothing is claimed).")
    security_audit.add_argument(
        "--fail-on", choices=("low", "moderate", "high", "critical"), default="low",
        help="the lowest severity that fails the run (default: low, i.e. any finding — stricter "
             "than Hermes's critical, on purpose). An advisory with no stated severity always "
             "fails: unrated is not safe.")
    security_audit.add_argument(
        "--ignore-vuln", action="append", default=[], metavar="ID",
        help="an advisory id or alias to list but not fail on (repeatable)")
    security_audit.add_argument(
        "--extension", action="append", default=[], metavar="MANIFEST",
        help="an extension descriptor whose exact Python pins are audited too (repeatable)")
    security_audit.add_argument(
        "--offline", action="store_true",
        help="enumerate only; consult no database and claim nothing (exit 5)")
    security_audit.add_argument(
        "--osv-url", default=_OSV_DEFAULT, metavar="URL",
        help="an https OSV-compatible endpoint (default: api.osv.dev)")
    security_audit.add_argument("--json", action="store_true")
    security_audit.add_argument("--skip-venv", action="store_true", default=argparse.SUPPRESS,
                                help="omit installed interpreter distributions")
    security_audit.add_argument("--skip-plugins", action="store_true", default=argparse.SUPPRESS,
                                help="omit registered extension Python pins")
    security_audit.add_argument("--skip-mcp", action="store_true", default=argparse.SUPPRESS,
                                help="omit saved pinned npx/uvx MCP packages")

    completion = verbs.add_parser("completion", help="print a shell completion script")
    completion.add_argument("shell", choices=("bash", "zsh", "fish"))
    _register_approved_extension_commands(verbs, environ)
    return parser


def _acquisition_enabled_in_root(root: Path, env: Mapping[str, str]) -> bool:
    """Read-only check whether ``acquisition.enabled`` is True for *root* (H001/H570)."""
    from agents.core import settings_db

    candidates = [root / "settings.db"]
    if env.get("JARVIS_HOME") == os.environ.get("JARVIS_HOME") and settings_db.DB_PATH not in candidates:
        candidates.append(Path(settings_db.DB_PATH))
    db_path = next((p for p in candidates if p.is_file() and not p.is_symlink()), None)
    if db_path is None:
        return False
    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    try:
        row = conn.execute(
            "SELECT value FROM settings WHERE category='acquisition' AND key='enabled'"
        ).fetchone()
    except sqlite3.Error:
        return False
    finally:
        conn.close()
    if not row or not isinstance(row[0], str):
        return False
    try:
        return json.loads(row[0]) is True
    except ValueError:
        return False


def _approved_extension_commands(environ: Mapping[str, str] | None = None) -> tuple[dict[str, Any], ...]:
    """Data-only discovery of owner-approved extension commands for *environ* (H001/H570).

    Mirrors ``RestoredExtensionCommands.restore`` without importing or executing any
    extension code: requires safe mode off, ``acquisition.enabled`` True, non-colliding
    canonical/hyphen spellings, matching ``declared_digest`` and ``grant_revision``, and
    the ``commands`` capability in the current consent grant.
    """
    contextual = _PARSER_ENVIRON.get()
    env = environ if environ is not None else (contextual if contextual is not None else os.environ)
    raw_safe = str(env.get("NERVA_SAFE_MODE") or env.get("JARVIS_SAFE_MODE") or "").strip().lower()
    if raw_safe in {"1", "true", "yes", "on"}:
        return ()
    try:
        from agents.core.paths import data_root

        root = data_root(env)
    except Exception:
        return ()
    hints_path = root / "extensions" / "activation_hints.json"
    consent_path = root / "extensions" / "consent.json"
    if (not hints_path.is_file() or hints_path.is_symlink()
            or not consent_path.is_file() or consent_path.is_symlink()):
        return ()
    if not _acquisition_enabled_in_root(root, env):
        return ()
    try:
        from agents.core.commands import build_default_registry
        from agents.core.extensions.activation_hints import ActivationHintStore
        from agents.core.extensions.consent import ExtensionConsentStore
        from agents.core.extensions.manifest import ExtensionManifest
        from agents.core.extensions.restored_commands import RestoredExtensionCommands

        hints = tuple(ActivationHintStore(hints_path).read_all())
        if not hints:
            return ()
        consent = ExtensionConsentStore(consent_path)
        reserved_slash = {cmd.name for cmd in build_default_registry().commands()}
    except Exception:
        return ()

    id_counts: dict[str, int] = {}
    spelling_owners: dict[str, set[str]] = {}
    for hint in hints:
        manifest = getattr(hint, "manifest", None)
        ext_id = getattr(manifest, "id", None)
        commands = getattr(manifest, "commands", ())
        if isinstance(ext_id, str):
            id_counts[ext_id] = id_counts.get(ext_id, 0) + 1
        if not isinstance(ext_id, str) or not isinstance(commands, (tuple, list)):
            continue
        for name in commands:
            if isinstance(name, str):
                for spelling in {name, name.replace("_", "-")}:
                    spelling_owners.setdefault(spelling, set()).add(ext_id)
    colliding_ids = {name for owners in spelling_owners.values() if len(owners) > 1 for name in owners}

    out: list[dict[str, Any]] = []
    for hint in hints:
        manifest = getattr(hint, "manifest", None)
        ext_id = getattr(manifest, "id", None)
        if (not isinstance(manifest, ExtensionManifest) or not isinstance(ext_id, str)
                or id_counts.get(ext_id) != 1 or ext_id in colliding_ids
                or not manifest.commands or not RestoredExtensionCommands._hint_well_formed(hint)):
            continue
        decision = None
        with contextlib.suppress(Exception):
            decision = consent.check(manifest)
        if decision is None:
            continue
        granted = getattr(decision, "granted_capabilities", None)
        if not (getattr(decision, "allowed", False) is True
                and getattr(decision, "declared_digest", getattr(decision, "digest", None))
                == hint.declared_digest
                and getattr(decision, "grant_revision", None) == hint.grant_revision
                and (granted is None or "commands" in granted)):
            continue
        if any(name in reserved_slash or name.replace("_", "-") in reserved_slash for name in manifest.commands):
            continue
        for cmd_name in manifest.commands:
            out.append({
                "name": cmd_name,
                "extension_id": ext_id,
                "requires_args": cmd_name in manifest.command_requires_args,
            })
    out.sort(key=lambda row: row["name"])
    return tuple(out)


def _register_approved_extension_commands(verbs: argparse._SubParsersAction,
                                          environ: Mapping[str, str] | None) -> None:
    taken = set(verbs.choices)
    for row in _approved_extension_commands(environ):
        cmd_name = row["name"]
        if cmd_name in taken:
            continue
        hyphen = cmd_name.replace("_", "-")
        aliases = [hyphen] if hyphen != cmd_name and hyphen not in taken else []
        taken.add(cmd_name)
        taken.update(aliases)
        ext_sub = verbs.add_parser(
            cmd_name,
            aliases=aliases,
            help=f"run approved command /{cmd_name} from extension {row['extension_id']}",
        )
        ext_sub.add_argument("extension_args", nargs=argparse.REMAINDER, default=[],
                             help="arguments forwarded to the extension command")
        ext_sub.set_defaults(
            _extension_command=cmd_name,
            _extension_id=row["extension_id"],
            _extension_requires_args=bool(row["requires_args"]),
        )


def command_tree(parser: argparse.ArgumentParser | None = None) -> dict[str, list[str]]:
    """verb → its sub-verbs, read from the parser so completion can never drift from it."""
    parser = parser or build_parser()
    tree: dict[str, list[str]] = {}
    for action in parser._actions:
        if not isinstance(action, argparse._SubParsersAction):
            continue
        for name, sub in action.choices.items():
            tree[name] = sorted(
                child
                for sub_action in sub._actions
                if isinstance(sub_action, argparse._SubParsersAction)
                for child in sub_action.choices
            )
    return tree


# ── verbs ─────────────────────────────────────────────────────────────────────


def _desktop_plan():
    """Probe this host and build the setup path. Imported late: the probe is heavy."""
    from agents.core.desktop_setup import plan
    from agents.core.host_probe import probe_host

    return plan(probe_host())


def cmd_desktop(ns: argparse.Namespace, ctx: Context) -> int:
    """Without an action the desktop app is started (H043). `status` only looks; `grant` opens a
    settings pane and still grants nothing."""
    if ns.sub is None:
        return desktop_launch.run(ns, ctx)
    if ns.sub in ("setup", "verify"):
        return getattr(desktop_guide, ns.sub)(ns, ctx)
    from agents.core.desktop_setup import open_settings, render

    try:
        report = _desktop_plan()
    except Exception as exc:  # a host fact we could not establish is not a crash
        ctx.err.write(f"could not probe this host: {type(exc).__name__}\n")
        return EXIT_FAILED

    if ns.sub == "status":
        if ns.json:
            ctx.out.write(json.dumps(report.to_dict(), indent=2, ensure_ascii=False) + "\n")
        else:
            ctx.out.write(render(report))
        return EXIT_OK if report.ready else EXIT_FAILED

    step = report.step(ns.step)
    if step is None:
        keys = ", ".join(s.key for s in report.steps)
        ctx.err.write(f"no step named {ns.step!r} on this host. Steps here: {keys}\n")
        return EXIT_USAGE
    import subprocess  # nosec B404 - fixed argv from a closed table, never a shell

    # The argv can only be one of desktop_setup._OPENERS' own values: open_settings
    # checks the Opener by identity, so neither this call site nor a caller can
    # substitute one. tests/test_desktop_setup.py pins that with a value-equal
    # forgery that must still be refused.
    result = open_settings(
        step,
        spawn=lambda argv: subprocess.run(argv, check=False),  # nosec B603 - see above
    )
    if not result.get("ok"):
        ctx.err.write(f"{result.get('reason', 'grant_failed')}\n")
        return EXIT_FAILED
    ctx.out.write(
        f"opened {result['opened']}\n"
        "Grant it there, then run `nerva desktop verify`: it looks at the screen once and says whether that works.\n"
    )
    return EXIT_OK


def cmd_trial(ns: argparse.Namespace, ctx: Context) -> int:
    from .trial import run

    return run(ns, ctx)


def cmd_support(ns: argparse.Namespace, ctx: Context) -> int:
    """H009 — the report a support thread asks for. Online it is the hub's own
    ``/api/support/bundle`` (what the HUD Support panel copies); ``--offline`` builds the
    same allow-listed bundle from this data root when the hub is down."""
    from datetime import UTC, datetime

    from agents.core import support_bundle

    lines = ns.logs
    if not 0 <= lines <= support_bundle.MAX_LOG_LINES:
        ctx.err.write(f"--logs takes 0..{support_bundle.MAX_LOG_LINES}\n")
        return EXIT_USAGE
    if ns.offline:
        bundle = support_bundle.build_bundle(now_iso=datetime.now(UTC).isoformat(),
                                             environ=ctx.environ, log_lines=lines)
    else:
        query = f"?{urlencode({'log_lines': lines})}" if lines else ""
        bundle = ctx.client().get(f"/api/support/bundle{query}")
        if not isinstance(bundle, dict):
            ctx.err.write("support bundle request returned a malformed response\n")
            return EXIT_FAILED
    text = (json.dumps(bundle, indent=2, ensure_ascii=False, default=str) + "\n" if ns.json
            else support_bundle.render_text(bundle))
    ctx.out.write(text)
    if ns.out:
        from agents.core.persistence.private_file import atomic_private_write

        path = Path(ns.out)
        atomic_private_write(path, lambda stage: stage.write_text(text, encoding="utf-8"))
        ctx.err.write(f"written to {path}\n")
    return EXIT_OK


def cmd_doctor(ns: argparse.Namespace, ctx: Context) -> int:
    try:
        if str(REPO_ROOT) not in sys.path:
            sys.path.insert(0, str(REPO_ROOT))
        from scripts import doctor
    except ImportError:
        ctx.err.write("doctor is not available in this install (scripts/doctor.py missing)\n")
        return EXIT_FAILED
    argv = []
    if ns.json:
        argv.append("--json")
    if ns.smoke:
        argv.append("--smoke")
    if ns.local_pilot:
        argv.append("--local-pilot")
    if getattr(ns, "providers", False):
        argv.append("--providers")
    if getattr(ns, "fix_acl", False):
        argv.append("--fix-acl")
    if getattr(ns, "ack", None) is not None:
        argv += ["--ack", ns.ack]
    return int(doctor.main(argv, env=_doctor_environ(ctx, doctor.PROFILE_HUB)))


def _doctor_environ(ctx: Context, key: str) -> Mapping[str, str]:
    """The doctor's environment with the address of the selected named profile's hub under *key*,
    so that it checks the hub ``nerva status`` reads. The client asks for the profile's own run
    first: a stale record never sends the doctor, or a token, to another program. When no hub of
    the profile answers, the address is empty and the doctor asks none."""
    if not any(name != "default" for name in profile_endpoint.selections(ctx.environ)) or (
            ctx.environ.get("NERVA_HUB_URL") or "").strip():
        return ctx.environ
    try:
        client = ctx.client()
        client.get("/healthz")
    except HubError:
        return {**ctx.environ, key: ""}
    return {**ctx.environ, key: client.base_url}


def _extension_descriptor(path, ctx):
    """Read the descriptor here, so the owner consents to the bytes they can see."""
    from agents.core.extensions.manifest import ManifestError, load_manifest
    from agents.core.extensions.submission import canonical_descriptor

    if extension_packages.NAME.fullmatch(path) and not Path(path).is_file():
        return extension_packages.descriptor_of(path, ctx)      # an installed one: the hub kept it
    try:
        manifest = load_manifest(path)
    except ManifestError as exc:
        ctx.err.write(f"{exc}\n")
        return None
    # Re-serialize from the parsed manifest rather than forwarding raw file bytes:
    # what the hub records consent for is exactly what was validated locally, and
    # an unknown field in the file can never ride along to the route.
    return canonical_descriptor(manifest)


_CONSENT_DIFF_ITEM = re.compile(r"(?:capability|tool|command|command_requires_args|event"
                                r"|channel|channel_host|channel_sends|channel_secret|channel_terms|channel_label)"
                                r":[a-z][a-z0-9_.-]{0,400}")


def _extension_consent_screen(ns: argparse.Namespace, ctx: Context, body: dict, declined=()):
    """H570 — show what the owner is agreeing to before anything is recorded.

    The risk sentences come from this checkout's registry and the declarations from
    the descriptor validated here; only the state and the diff come from the hub, and
    each diff item is shape-checked before it is printed. Returns True to go on, or an
    exit code. Without a terminal the owner must say ``--yes``: a pipe never agrees.
    ``declined`` capabilities are marked as staying off; an earlier partial grant the
    hub reports is shown too, so agreeing again cannot widen it unseen.
    """
    from agents.core.extensions.capabilities import consent_screen, render_screen
    from agents.core.extensions.manifest import parse_manifest

    report = ctx.client().post("/api/plugins/extensions/consent",
                               {"manifest": body, "revoke": False, "preview": True})
    if not isinstance(report, dict) or report.get("ok") is not True or report.get("preview") is not True:
        reason = report.get("reason") if isinstance(report, dict) else None
        if not isinstance(reason, str) or re.fullmatch(r"[a-z_]{1,64}", reason) is None:
            reason = "malformed_response"
        ctx.err.write(f"consent preview refused: {reason}\n")
        return EXIT_FAILED
    state = report.get("consent")
    diff = {key: report.get(key) for key in ("added_declarations", "removed_declarations")}
    digest = report.get("declared_digest")
    if (state not in {"granted", "not_granted", "changed"}
            or not isinstance(digest, str) or re.fullmatch(r"[0-9a-f]{64}", digest) is None
            or any(not isinstance(value, list) or len(value) > 512
                   or any(not isinstance(item, str) or _CONSENT_DIFF_ITEM.fullmatch(item) is None
                          for item in value) for value in diff.values())):
        ctx.err.write("consent preview returned a malformed response\n")
        return EXIT_FAILED
    manifest = parse_manifest(body)
    granted = report.get("granted_capabilities")
    if granted is not None and (
            state != "granted" or not isinstance(granted, list) or not granted
            or any(not isinstance(name, str) or name not in manifest.capabilities for name in granted)
            or len(set(granted)) != len(granted)):
        ctx.err.write("consent preview returned a malformed response\n")
        return EXIT_FAILED
    decision = {"consent": state, "declared_digest": digest, **diff}
    if granted is not None:
        decision["granted_capabilities"] = granted
    screen = consent_screen(manifest, decision, declined=declined)
    if ns.preview:
        if ns.json:
            ctx.dump({"ok": True, "preview": True, "screen": screen})
        else:
            for line in render_screen(screen):
                ctx.say(line)
        return EXIT_OK
    if not ns.json:
        for line in render_screen(screen):
            ctx.say(line)
    if ns.yes:
        return True
    isatty = getattr(ctx.inp, "isatty", None)
    if not callable(isatty) or not isatty():
        ctx.err.write("confirmation_required: read the screen (--preview) and rerun with --yes\n")
        return EXIT_FAILED
    ctx.out.write("Agree to exactly this? [y/N] ")
    flush = getattr(ctx.out, "flush", None)
    if callable(flush):
        flush()
    answer = (ctx.inp.readline() or "").strip().lower()
    if answer not in {"y", "yes"}:
        ctx.say("Nothing recorded.")
        return EXIT_FAILED
    return True


def _valid_extension_names(value: Any) -> bool:
    """Validate the bounded manifest command-name shape used by signed extensions."""
    return (isinstance(value, list) and len(value) <= MAX_DECLARATIONS
            and all(isinstance(name, str) and re.fullmatch(r"[a-z][a-z0-9_]{0,63}", name)
                    for name in value)
            and len(set(value)) == len(value))


_RESTART_RESTORE_STATES = frozenset({
    "not_configured", "saved", "save_failed", "removed", "remove_failed",
})
_RESTART_RESTORE_REASON = re.compile(r"[a-z][a-z0-9_]{0,63}\Z")


def _restart_restore_status(report: dict) -> tuple[bool, str | None]:
    """Return whether the field was present and a strictly bounded state, if valid.

    Older hubs omit the field; that remains compatible. Invalid new values are
    treated as unconfirmed restoration, and reason text is never printed.
    """
    if "restart_restore" not in report:
        return False, None
    value = report.get("restart_restore")
    if not isinstance(value, dict) or set(value) - {"state", "reason"}:
        return True, None
    state = value.get("state")
    if not isinstance(state, str) or state not in _RESTART_RESTORE_STATES:
        return True, None
    if "reason" in value:
        reason = value["reason"]
        if not isinstance(reason, str) or _RESTART_RESTORE_REASON.fullmatch(reason) is None:
            return True, None
    return True, state


def _restart_restore_warning(action: str, present: bool, state: str | None) -> str | None:
    if not present:
        return None
    if action == "activate":
        if state == "saved":
            return None
        if state == "save_failed":
            return ("Warning: extension is active now, but restart restoration was not confirmed; "
                    "it may not return after the hub restarts.")
        if state == "not_configured":
            return ("Warning: restart restoration is not configured; this extension may not "
                    "return after the hub restarts.")
        return ("Warning: restart restoration status is unavailable; do not assume this extension "
                "will return after the hub restarts.")
    if action == "revoke":
        if state == "removed":
            return None
        if state == "remove_failed":
            return ("Warning: consent is revoked, but removal of the saved restart route was not "
                    "confirmed; authority remains revoked.")
        if state == "not_configured":
            return ("Warning: consent is revoked, but the saved restart-route store is not "
                    "configured; authority remains revoked.")
        return ("Warning: consent is revoked, but saved restart-route removal is unconfirmed; "
                "authority remains revoked.")
    return None


def _install_body(authored) -> dict:
    from agents.core.extensions.submission import canonical_descriptor

    return {"manifest": canonical_descriptor(authored.manifest), "source": authored.code,
            "test": authored.test_code, "provenance": dict(authored.provenance)}


_INSTALL_REASON = re.compile(r"[a-z_]{1,64}")


def _say_install(ctx: Context, report: Any) -> bool:
    """One install reply: the card to accept, or the named refusal. True on a queued card."""
    if not isinstance(report, dict):
        ctx.err.write("extension install returned a malformed response\n")
        return False
    if report.get("ok") is not True:
        reason = report.get("reason")
        ctx.say(f"Refused: {reason if isinstance(reason, str) and _INSTALL_REASON.fullmatch(reason) else 'unknown'}")
        return False
    task, ident, version = report.get("pending"), report.get("extension"), report.get("version")
    if (not isinstance(task, int) or not isinstance(ident, str) or re.fullmatch(r"[a-z][a-z0-9_]{0,63}", ident) is None
            or not isinstance(version, str) or re.fullmatch(r"[0-9A-Za-z.+-]{1,64}", version) is None):
        ctx.err.write("extension install returned a malformed response\n")
        return False
    ctx.say(f"Verified {ident} {version} in the sandbox; install card #{task} is waiting for you.")
    ctx.say(f"  Accept it in the HUD or with `nerva approvals accept {task}`. It runs only after "
            f"`nerva extensions consent {ident}` and `nerva extensions activate {ident}`.")
    return True


def cmd_extension_install(ns: argparse.Namespace, ctx: Context) -> int:
    """H566 / H571: the author's path in, one approval card per extension."""
    from agents.core.extensions.packs import PackError, RemoteExtension, load_pack
    from agents.core.extensions.submission import SubmissionError, read_directory, read_installed

    if ns.action == "pack" and ns.pack_action != "install":
        return extension_packages.run_pack(ns, ctx)
    if ns.action == "install" and (ns.git or ns.catalog or ns.ref or ns.path or ns.preview or ns.yes):
        if sum(map(bool, (ns.git, ns.catalog, ns.directory, ns.installed))) != 1 or ns.directory or ns.installed:
            ctx.err.write("name one place: a folder, --installed, --git or --catalog; --preview and --yes go with the last two\n")
            return EXIT_FAILED
        if ns.catalog and (ns.ref or ns.path):
            ctx.err.write("--ref and --path go with --git; a source is approved at one commit\n")
            return EXIT_FAILED
        return (extension_packages.install_listed if ns.catalog else extension_packages.install_git)(ns, ctx)
    try:
        if ns.action == "pack":
            opened = extension_packages.open_pack(ns, ctx)
            if opened is None:
                return EXIT_FAILED
            entries, signed = opened
            authored = load_pack(ns.pack, entries=entries, remote=extension_packages.read_member(ctx))
        elif bool(ns.directory) == bool(ns.installed):
            ctx.err.write("name a folder or pass --installed ID (not both)\n")
            return EXIT_FAILED
        else:
            authored = [read_installed(ns.installed) if ns.installed else read_directory(ns.directory)]
    except PackError as exc:
        where = f" (entry {exc.index})" if exc.index is not None else ""
        ctx.err.write(f"{exc.reason}{where}\n")
        return EXIT_FAILED
    except SubmissionError as exc:
        ctx.err.write(f"{exc.reason}\n")
        return EXIT_FAILED
    reports, success = [], True
    signed = signed if ns.action == "pack" else {}
    for item in authored:
        # One request and one card per extension: a pack never collapses to one consent.
        report = (extension_packages.ask_member(ctx, item, signed) if isinstance(item, RemoteExtension) else
                  ctx.client().post("/api/plugins/extensions/install", {**_install_body(item), **signed}))
        reports.append(report)
        if not ns.json:
            success = _say_install(ctx, report) and success
        else:
            success = isinstance(report, dict) and report.get("ok") is True and success
        if not success:
            break
    if ns.json:
        ctx.dump(reports if ns.action == "pack" else reports[0])
    return EXIT_OK if success else EXIT_FAILED


def cmd_extensions(ns: argparse.Namespace, ctx: Context) -> int:
    if ns.action in extension_packages.VERBS:
        return extension_packages.run(ns, ctx)
    if ns.action in {"install", "pack"}:
        return cmd_extension_install(ns, ctx)
    if ns.action == "doctor":
        from agents.core.extensions.doctor import doctor_installed, doctor_paths

        if ns.installed == bool(ns.paths):
            ctx.err.write("name descriptor files or pass --installed (not both)\n")
            return EXIT_FAILED
        report = doctor_installed() if ns.installed else doctor_paths(ns.paths)
        success = report["ok"]
    elif ns.action in {"consent", "activate"}:
        body = _extension_descriptor(ns.path, ctx)
        if body is None:
            return EXIT_FAILED
        declined = list(dict.fromkeys(getattr(ns, "decline", None) or ()))
        if declined:
            # H570: review by capability. Checked here, before anything reaches the hub.
            from agents.core.extensions.manifest import parse_manifest

            declared = parse_manifest(body).capabilities
            problem = ("--decline cannot be combined with --revoke" if ns.revoke
                       else "--decline names a capability this descriptor does not declare"
                       if any(name not in declared for name in declined)
                       else "--decline leaves nothing to grant; to refuse, do not consent"
                       if set(declared) <= set(declined) else None)
            if problem:
                ctx.err.write(problem + "\n")
                return EXIT_FAILED
        if ns.action == "consent" and not ns.revoke:
            agreed = _extension_consent_screen(ns, ctx, body, declined)
            if agreed is not True:
                return agreed
        if ns.action == "consent":
            request = {"manifest": body, "revoke": bool(ns.revoke)}
            if declined:
                request["capabilities"] = [name for name in declared if name not in declined]
            report = ctx.client().post("/api/plugins/extensions/consent", request)
        else:
            report = ctx.client().post("/api/plugins/extensions/activate", {"manifest": body})
        if not isinstance(report, dict):
            ctx.err.write("extension request returned a malformed response\n")
            return EXIT_FAILED
        success = report.get("ok") is True
        restore_present, restore_state = _restart_restore_status(report)
        if ns.json:
            ctx.dump(report)
        elif not success:
            ctx.say(f"Refused: {report.get('reason', 'unknown')}")
        elif ns.action == "consent":
            revoked = bool(ns.revoke or report.get("revoked") is True)
            left_off = f"; left off: {', '.join(declined)}" if declined and not revoked else ""
            ctx.say("Consent withdrawn." if revoked else
                    f"Consent recorded for {body['id']} ({report.get('declared_digest', '')[:12]}){left_off}.")
            warning = _restart_restore_warning("revoke" if revoked else "consent",
                                               restore_present, restore_state)
            if warning:
                ctx.say(warning)
        else:
            activation = report.get("activation") or {}
            tools = activation.get("callable_tools") or []
            ctx.say(f"Activated {activation.get('id')} {activation.get('version')}; callable tools: {len(tools)}")
            for tool in tools:
                ctx.say(f"  {tool}")
            for channel in activation.get("channels") or []:
                ctx.say(f"  It adds the messenger {channel}, which is off. Turn it on: nerva channels enable {channel}")
            warning = _restart_restore_warning("activate", restore_present, restore_state)
            if warning:
                ctx.say(warning)
        return EXIT_OK if success else EXIT_FAILED
    else:
        report = ctx.client().get("/api/plugins/extensions")
        if (not isinstance(report, dict) or report.get("mode") != "inspection_only"
                or not isinstance(report.get("extensions"), list)
                or not isinstance(report.get("reason"), str)
                or any(not isinstance(row, dict)
                       or any(not isinstance(row.get(key), str) for key in ("id", "version", "reason"))
                       or not isinstance(row.get("callable_tools"), list)
                       or not _valid_extension_names(row.get("callable_commands"))
                       or ("declared_commands" in row
                           and not _valid_extension_names(row.get("declared_commands")))
                       or (row.get("callable_commands")
                           and ("declared_commands" not in row
                                or not set(row["callable_commands"]).issubset(row["declared_commands"])
                                or row.get("signature_verified") is not True
                                or row.get("execution_available") is not True
                                or row.get("reason") != "activated"))
                       # An unavailable row must not advertise any callable surface.
                       or (row.get("execution_available") is not True
                           and (row.get("execution_available") is not False
                                or row.get("callable_tools") != []
                                or row.get("callable_commands") != []))
                       for row in report["extensions"])):
            ctx.err.write("extension inspection returned a malformed response\n")
            return EXIT_FAILED
        success = (report["reason"] in {"sdk_dispatch_unavailable", "activated",
                                        "acquisition_disabled", "acquisition_not_composed"}
                   and all(row["reason"] in {"sdk_dispatch_unavailable", "acquired_inactive", "activated"}
                           for row in report["extensions"]))
    if ns.json:
        ctx.dump(report)
    else:
        ctx.say("Extension inspection only; SDK dispatch is unavailable."
                if report.get("reason") != "activated" else "Extension inspection; some extensions are activated.")
        for error in report.get("errors", []):
            ctx.say(f"  {error['reason']}")
        for row in report.get("extensions", []):
            issues = ", ".join(row.get("issues", [])) or row["reason"]
            ctx.say(f"  {row['id']} {row['version']}: {issues}; callable tools: {len(row.get('callable_tools') or [])}; "
                    f"callable commands: {len(row.get('callable_commands') or [])}")
        if not report.get("extensions") and report.get("reason"):
            ctx.say(f"  {report['reason']}")
    return EXIT_OK if success else EXIT_FAILED


#: /status's legacy ``model_state`` says ``ready`` when ANY model is resident — even one
#: the Jarvis route would not use. The terminal shows it as what it is; whether the route
#: is runnable is the separate ``runnable:`` line (H242).
_MODEL_STATE_WORDS = {"ready": "resident"}


def _runnable(client: HubClient) -> dict:
    """The hub's strict route verdict — the model block of the first-run command center
    (onboarding._model_snapshot: the same select_backend a Jarvis turn makes, plus
    residency). Hermes's ``setup.runtime_check``. Read-only; never raises for a verdict
    it could not read — that is a named reason too. It runs after ``/status`` answered,
    so a transport failure here (a timeout, a reset) is ``hub_unreachable`` for this line,
    not "no hub": the rest of the status still prints."""
    try:
        center = client.get("/api/onboarding/command-center")
    except HubUnavailable as exc:
        return {"ready": None, "reason": "hub_unreachable", "error": exc.reason}
    except HubError as exc:
        if exc.status in (401, 403):
            return {"ready": None, "reason": "needs_token", "error": exc.reason}
        return {"ready": None, "reason": "command_center_unavailable",
                "error": f"HTTP {exc.status}: {exc.reason}"}
    model = center.get("model") if isinstance(center, dict) else None
    if not isinstance(model, dict):
        return {"ready": None, "reason": "malformed_reply"}
    ready = model.get("ready")
    verdict = {
        "ready": ready if isinstance(ready, bool) else None,
        "reason": _named(model.get("reason")) or "unreported",
        "route": _named(model.get("route")),
        "provider": _named(model.get("selected_provider")) or _named(model.get("active_provider")),
        "model": _named(model.get("selected_model")) or _named(model.get("active_model")),
    }
    if verdict["ready"] is True and not (verdict["route"] and verdict["provider"] and verdict["model"]):
        # Same rule as the doctor's strict row: "yes" must say what resolves.
        return {"ready": None, "reason": "malformed_reply",
                "error": "ready without a named route/provider/model"}
    return verdict


def _named(value: Any) -> str | None:
    return value.strip() if isinstance(value, str) and value.strip() else None


def _withheld_admin(client: Any) -> bool:
    """The admin token is set and this client keeps it back: plain http off this machine
    would carry it in clear text (review-H273f m2)."""
    sends = getattr(client, "_sends_admin_token", None)
    return bool(getattr(client, "admin_token", "")) and callable(sends) and not sends()


def _refusal_tier(reason: str) -> str | None:
    """The tier the hub's refusal asked for, read from its own reason (agents/web.py's
    guards): "admin", "user", or None when the reason does not say."""
    text = (reason or "").lower()
    if "admin token required" in text or text.startswith("admin disabled from network"):
        return "admin"
    if "user token required" in text or "disabled from network" in text:
        return "user"
    return None


def _auth_hint(client: Any, reason: str = "") -> str:
    """What to do about a 401/403, for the client that was refused and the hub's own
    reason. The withheld admin token is named as one possible cause, beside the user
    token, never as the only one (review-H273g m3). The reason says which tier the hub
    wanted: only a token of that tier that was sent is called refused, and a verb that
    needs the admin tier asks for the admin token when only the user token is set
    (review-H273i m2). Recovery is the additive ``issue``; ``rotate`` revokes every
    token of the tier, so it is named only for a leaked one."""
    if _withheld_admin(client):
        return (f"JARVIS_ADMIN_TOKEN is set but was withheld from {client.base_url}: plain http to "
                "another machine would carry it in clear text. If this needs the admin token, point "
                "NERVA_HUB_URL at an https address or run it on the hub itself; otherwise set "
                "JARVIS_USER_TOKEN, or check that it is current.")
    admin_set = bool(getattr(client, "admin_token", ""))
    user_set = bool(getattr(client, "user_token", ""))
    tier = _refusal_tier(reason)
    if "disabled from network" in (reason or "").lower():
        name = "JARVIS_ADMIN_TOKEN" if tier == "admin" else "JARVIS_USER_TOKEN"
        return (f"The hub has no {name} configured, so it refuses this from another machine "
                f"whatever is sent: set {name} on the hub (mint one there: python "
                f"scripts/token_recover.py issue {tier or 'user'}) and use it here, or run the verb "
                "on the hub itself.")
    if tier == "admin":
        if not admin_set:
            also = " (JARVIS_USER_TOKEN is not enough)" if user_set else ""
            return (f"This needs JARVIS_ADMIN_TOKEN{also}. Mint one on the box: python "
                    "scripts/token_recover.py issue admin.")
        return ("The hub refused JARVIS_ADMIN_TOKEN: it may be expired or revoked. Mint another on "
                "the box: python scripts/token_recover.py issue admin (rotate admin only if it "
                "leaked: rotating revokes every admin token).")
    sent = [name for name, value in (("JARVIS_ADMIN_TOKEN", admin_set),
                                     ("JARVIS_USER_TOKEN", user_set)) if value]
    if tier == "user":
        if not sent:
            return ("Set JARVIS_USER_TOKEN (mint one on the box: python scripts/token_recover.py "
                    "issue user) or JARVIS_ADMIN_TOKEN.")
        return (f"The hub refused {' and '.join(sent)}: it may be expired or revoked. Mint another "
                "on the box: python scripts/token_recover.py issue user.")
    if sent:
        return (f"The hub refused {' and '.join(sent)}: it may be expired or revoked, or this needs "
                "the other tier. Mint another on the box: python scripts/token_recover.py issue "
                "admin (or issue user).")
    return ("Set JARVIS_ADMIN_TOKEN (mint one on the box: python scripts/token_recover.py issue admin) "
            "or JARVIS_USER_TOKEN.")


def not_let_in(ctx: Context, exc: HubError, words: str) -> int:
    """The end of a verb that keeps the hub's own words to itself: *words*, then the token it needs."""
    ctx.err.write(f"{words} {_auth_hint(ctx.client(), exc.reason)}\n")
    return EXIT_AUTH


def _before_the_chat(ctx: Context, exc: HubError, words: str) -> None:
    """Why ``nerva chat`` ended before a message went out: *words*, and the token when that is what is missing."""
    hint = f"\n{_auth_hint(ctx.client(), exc.reason)}" if exc.status in (401, 403) else ""
    ctx.err.write(f"{words}{hint}\n")


def _read_hint(client: Any, reason: str = "") -> str:
    """The status lines' version of the hint, for a read the hub refused (a user-tier
    read). The hub's reason rules causes out: a hub with no user token configured
    refuses every read from the network, whatever is sent (review-H273i n4)."""
    if "disabled from network" in (reason or "").lower():
        return "(refused from the network: the hub has no JARVIS_USER_TOKEN configured)"
    if _withheld_admin(client):
        if getattr(client, "user_token", ""):
            return ("(refused: JARVIS_ADMIN_TOKEN is withheld over plain http, and JARVIS_USER_TOKEN "
                    "may be expired or revoked)")
        return "(needs JARVIS_USER_TOKEN to read here: JARVIS_ADMIN_TOKEN is withheld over plain http)"
    if getattr(client, "admin_token", "") or getattr(client, "user_token", ""):
        return "(refused: the token set may be expired or revoked)"
    return "(needs JARVIS_USER_TOKEN or JARVIS_ADMIN_TOKEN to read)"


def _runnable_line(verdict: Mapping[str, Any], client: Any = None) -> str:
    reason = verdict.get("reason")
    if reason == "needs_token":
        return _read_hint(client, str(verdict.get("error") or ""))
    if reason in ("command_center_unavailable", "malformed_reply", "hub_unreachable"):
        error = verdict.get("error")
        return f"unknown — {reason}" + (f" ({error})" if error else "")
    route = verdict.get("route")
    target = (
        f"route {route} → {verdict.get('provider') or '?'}/{verdict.get('model') or '?'}"
        if route else "no route"
    )
    if verdict.get("ready") is True:
        return f"yes — {target} ({reason})"
    word = "unknown" if verdict.get("ready") is None else "no"
    return f"{word} — {reason}: {target}"


#: H019 — a name from the hub (a unit, a channel) is printed only in systemd's characters;
#: anything else (a control sequence from a hub at a wrong address) reads as unknown.
_PRINTABLE_NAME = re.compile(r"[A-Za-z0-9:_.@\-]{1,128}")
_SERVICE_MANAGERS = frozenset({"systemd", "launchd", "s6", "nssm", "task-scheduler", "none", "unknown"})


def _count_value(value: Any) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else None


def _printable(value: Any) -> str | None:
    return value if isinstance(value, str) and _PRINTABLE_NAME.fullmatch(value) else None


def _uptime_words(seconds: Any) -> str:
    whole = _count_value(seconds)
    if whole is None:
        return "unknown"
    hours, rest = divmod(whole, 3600)
    return f"{hours}:{rest // 60:02d}:{rest % 60:02d}"


def _service_line(block: Any) -> str:
    """H019 — the hub's service block in one line (Hermes' Gateway Service: manager,
    running, installed-but-not-managing vs installed-but-stopped, pid). A fact the hub could
    not read says unknown; an older hub that sends no block says so."""
    if not isinstance(block, dict):
        return "unknown (this hub does not report it)"
    manager = block.get("manager") if block.get("manager") in _SERVICE_MANAGERS else "unknown"
    unit = _printable(block.get("unit"))
    shipped = unit or "the shipped unit"
    state, active = block.get("state"), block.get("active")
    if state == "managed" and manager not in ("none", "unknown"):
        head = f"{manager} — running as {unit}" if unit else f"{manager} — running (unit name unknown)"
    elif state == "unconfirmed" and manager not in ("none", "unknown"):
        head = f"{manager}? — not confirmed that it runs this hub" + (f" (unit {unit})" if unit else "")
    elif state == "installed_not_managing":
        how = " and active" if active is True else (" (state unknown)" if active is None else "")
        head = f"none detected — {shipped} is installed{how} but not managing this hub"
    elif state == "installed_stopped":
        head = f"none detected — {shipped} is installed but stopped; this hub runs outside it"
    elif state == "not_installed":
        head = f"none detected — {shipped} is not installed"
    elif state == "unsupported":
        head = "none detected — no service unit Nerva ships applies on this host"
    else:
        head = "unknown — the service manager could not be read"
    pid = _count_value(block.get("pid"))
    return f"{head} · pid {pid if pid is not None else 'unknown'} · up {_uptime_words(block.get('uptime_s'))}"


def _second_service_line(block: Any) -> str | None:
    """RB-3 — the hub is installed as a service under more than one name (the current and the
    future one): each can start a hub on the same data folder. None when it is not."""
    others = block.get("other_units") if isinstance(block, dict) else None
    names = [name for name in map(_printable, others if isinstance(others, list) else []) if name]
    if not names:
        return None
    head = (f"{' and '.join(names)} are both installed" if len(names) > 1
            else f"{names[0]} is installed too")
    return f"{head}: two hub services can start two hubs on one data folder; remove one of them"


def _in_use(running: Any, cap: Any) -> str:
    held, limit = _count_value(running), _count_value(cap)
    text = f"{held if held is not None else '?'}/{limit if limit is not None else '?'} in use"
    return text + (" (full)" if held is not None and limit is not None and held >= limit else "")


def _slots_line(slots: Any) -> str:
    """H019 — concurrency in use against what is allowed (Hermes' Sessions → Slots): turns
    holding a session's lease, each running channel's chat lanes, the sub-agents."""
    if not isinstance(slots, dict):
        return "unknown (this hub does not report it)"
    parts = []
    turns = slots.get("turns")
    running = _count_value(turns.get("running")) if isinstance(turns, dict) else None
    if running is None:
        parts.append("turns unknown")
    elif _count_value(turns.get("cap")) is not None:
        parts.append(f"turns {_in_use(running, turns.get('cap'))}")
    else:
        per = _count_value(turns.get("per_session"))
        bound = f"{per} per session" if per is not None else "per-session bound unknown"
        parts.append(f"turns {running} running ({bound}, no hub-wide cap)")
    lanes = slots.get("lanes")
    if isinstance(lanes, list):
        for row in lanes:
            if not isinstance(row, dict):
                continue
            text = f"{_printable(row.get('channel')) or '?'} lanes {_in_use(row.get('running'), row.get('cap'))}"
            queued = _count_value(row.get("queued"))
            parts.append(text + (f", {queued} queued" if queued else ("" if queued == 0 else ", queued unknown")))
    else:
        parts.append("chat lanes unknown")
    sub = slots.get("subagents")
    if isinstance(sub, dict) and _count_value(sub.get("running")) is not None and _count_value(sub.get("cap")) is not None:
        parts.append(f"sub-agents {_in_use(sub['running'], sub['cap'])}")
    else:
        parts.append("sub-agents unknown")
    return " · ".join(parts)


#: The status lines' value column: holder rows sit under the `slots:` value.
_STATUS_INDENT = " " * 15


def _holder_rows(detail: Any) -> list[str]:
    """H019 — one row per slot holder under `slots:` (Hermes' Slots rows: surface, session
    id, age), from `GET /api/status/slots`; nothing when the hub did not return them."""
    holders = detail.get("holders") if isinstance(detail, dict) else None
    if not isinstance(holders, list):
        return []
    rows = []
    for row in holders:
        if not isinstance(row, dict):
            continue
        surface = _printable(row.get("surface")) or "unknown"
        session = _printable(row.get("session_id")) or "?"
        rows.append(f"{_STATUS_INDENT}{surface:<17} {session:<24} held {_uptime_words(row.get('age_s'))}")
    total = _count_value(detail.get("holders_total"))
    if total is not None and total > len(rows):
        rows.append(f"{_STATUS_INDENT}… and {total - len(rows)} more")
    return rows


def _estop_banner(estop: Any) -> str | None:
    """H019 — the e-stop announced at the top of `nerva status` while it is engaged
    (Hermes' pause banner under the status header); None when it is not engaged."""
    if not isinstance(estop, dict) or not estop.get("engaged"):
        return None
    state = estop.get("state") if isinstance(estop.get("state"), dict) else {}
    since = _plain(owner_time.shown(state.get("engaged_at") or "?"), 64)
    reason = _plain(state.get("reason") or "no reason given")
    return f"  PAUSED — emergency stop ENGAGED since {since} — {reason}; `nerva estop resume` lifts it"


def _local_service_line() -> str | None:
    """H019 — no hub answered on this machine: the unit Nerva ships, as this box sees it
    (Hermes' "stopped" / "installed but stopped"), and a second one beside it (RB-3). None
    where no unit is shipped."""
    from agents.core import service_status

    try:
        unit = service_status.shipped_unit()
    except Exception:
        return None
    if not isinstance(unit, dict) or not unit.get("applicable"):
        return None
    second = _second_service_line(unit)
    return _shipped_unit_words(unit) + (f"\n{_STATUS_INDENT}{second}" if second else "")


def _shipped_unit_words(unit: Mapping[str, Any]) -> str:
    name = _printable(unit.get("unit")) or "the service unit"
    installed, active = unit.get("installed"), unit.get("active")
    if installed is None:
        return f"{name}: could not tell whether it is installed"
    if installed is False:
        return f"{name} is not installed"
    if active is False:
        return f"{name} is installed but stopped"
    if active is True:
        return f"{name} is active, yet no hub answers at this address (still starting, or another port)"
    return f"{name} is installed; its state is unknown"


def _scheduler_line(ctx: Context) -> str | None:
    """SW-06 — no hub answered: whether the process that last ran this profile's jobs has ended.

    A hub without its address record, or on another port, still runs them, and so can the runtime
    coordinator. None where no scheduler ever ran, or where the selection has no data root."""
    from agents.core.autonomy.jobs_owner import SchedulerOwner
    from agents.core.env_alias import normalized
    from agents.core.paths import data_root

    try:
        root = data_root(normalized(ctx.environ))
    except (OSError, RuntimeError, ValueError):       # the error that follows is about the selection
        return None
    owner = SchedulerOwner(root / "autonomy" / "jobs.db").read()
    if owner["state"] == "unowned" and not owner["recorded"]:
        return None
    if owner["state"] == "unverified":
        return owner["summary"] + ". Do not take it for stopped"
    if owner["state"] != "unowned":
        return owner["summary"] + ". It is still running: stop it before the jobs run anywhere else"
    return owner["summary"] + (". That process has not ended yet" if owner["process"] == "verified" else "")


def _local_hub_line(ctx: Context) -> str | None:
    """H042: no hub answered, yet one runs on this data folder: it starts, stops, hangs or has
    another address. None when there is none."""
    from .hub_cmd import running_line

    try:
        return running_line(ctx)
    except (OSError, RuntimeError, ValueError):
        return None


def _model_line(status: Mapping[str, Any]) -> str:
    """The model of the server named beside ``backend``. One that the other server holds is named with it."""
    state = str(status.get("model_state", "unknown"))
    loaded, holder, backend = (status.get(key) for key in ("loaded_model", "loaded_on", "llm_backend"))
    if loaded and holder and backend not in (None, "none", holder):
        return (f"{status.get('configured_model') or '—'} ({backend} does not say that it is loaded; "
                f"{holder} has {loaded} loaded)")
    return f"{loaded or status.get('configured_model') or '—'} ({_MODEL_STATE_WORDS.get(state, state)})"


def cmd_status(ns: argparse.Namespace, ctx: Context) -> int:
    client = None
    try:
        client = ctx.client()
        status = client.get("/status")
    except ProfileHubNotFound:
        scheduler = None if ns.json else _scheduler_line(ctx)
        local = None if ns.json else _local_hub_line(ctx)      # it starts, hangs or stops: no address to ask yet
        if scheduler or local:
            ctx.say("nerva — " + ("the hub of the selected profile was not reached" if local
                                   else "no hub of the selected profile was found"))
        if local:
            ctx.say(f"  hub:         {local}")
        if scheduler:
            ctx.say(f"  scheduler:   {scheduler}")
        raise
    except HubUnavailable:
        here = not ns.json and is_loopback_url(str(getattr(client, "base_url", "")))
        # H019: say what this box's service unit is doing; the no-hub error follows (exit 3).
        line = _local_service_line() if here else None
        # H082: and why the last run ended, from this machine's own data root.
        last = service_install.run_lines(1) if here else []
        scheduler = _scheduler_line(ctx) if here else None
        local = _local_hub_line(ctx) if here else None
        if line or last or scheduler or local:
            ctx.say(f"nerva — no hub answered at {client.base_url}")
        if local:
            ctx.say(f"  hub:         {local}")
        if line:
            ctx.say(f"  service:     {line}")
        for run_line in last:
            ctx.say(f"  last run:    {run_line}")
        if scheduler:
            ctx.say(f"  scheduler:   {scheduler}")
        raise
    if not isinstance(status, dict):
        raise HubError(0, "malformed /status reply")
    estop = None
    estop_refused = ""
    try:
        estop = client.get("/api/ops/estop")
    except HubError as exc:
        if exc.status not in (401, 403):
            raise
        estop_refused = exc.reason
    # H019: who holds the slots (a user-tier read). A hub without the route, or one that
    # refuses it, leaves the rows out; only a hub gone away mid-way ends the verb.
    slot_holders, holders_refused = None, None
    try:
        slot_holders = client.get("/api/status/slots")
    except HubUnavailable:
        raise
    except HubError as exc:
        if exc.status in (401, 403):
            holders_refused = exc.reason
    if not isinstance(slot_holders, dict):
        slot_holders = None
    runnable = _runnable(client)
    if ns.json:
        ctx.dump({"status": status, "estop": estop, "runnable": runnable, "slot_holders": slot_holders})
        return EXIT_OK
    agents = status.get("agents") or []
    ctx.say(f"nerva {status.get('version', '?')} — {client.base_url}")
    banner = _estop_banner(estop)
    if banner:   # H019: a paused hub says so at the top (Hermes' pause banner)
        ctx.say(banner)
    ctx.say(f"  backend:     {status.get('llm_backend', 'none')}")
    ctx.say(f"  model:       {_model_line(status)}")
    ctx.say(f"  runnable:    {_runnable_line(runnable, client)}")
    ctx.say(f"  agents:      {status.get('agents_online', 0)}/{status.get('agents_total', len(agents))} busy")
    channels = status.get("channels") or []
    names = ", ".join(
        str(c.get("id") or c.get("channel") or c) if isinstance(c, dict) else str(c) for c in channels
    )
    ctx.say(f"  channels:    {names or '—'}")
    gateway = status.get("gateway") if isinstance(status.get("gateway"), dict) else {}
    for lost in gateway.get("trouble") or []:             # H100: a silent channel is not a quiet one
        again = f", tries again in {lost['retry_in_s']} s" if lost.get("retry_in_s") else ""
        ctx.say(f"  connection:  {lost.get('id')} lost it ({lost.get('error') or lost.get('state')}){again}")
    ctx.say(f"  service:     {_service_line(status.get('service'))}")
    second = _second_service_line(status.get("service"))
    if second:
        ctx.say(f"{_STATUS_INDENT}{second}")
    slots = status.get("slots")
    ctx.say(f"  slots:       {_slots_line(slots)}")
    for row in _holder_rows(slot_holders):
        ctx.say(row)
    turns = slots.get("turns") if isinstance(slots, dict) else None
    if holders_refused is not None and isinstance(turns, dict) and _count_value(turns.get("running")):
        ctx.say(f"{_STATUS_INDENT}holders {_read_hint(client, holders_refused)}")
    if isinstance(estop, dict):
        if estop.get("engaged"):
            state = estop.get("state") if isinstance(estop.get("state"), dict) else {}
            ctx.say(f"  e-stop:      ENGAGED since {_plain(owner_time.shown(state.get('engaged_at') or '?'), 64)}"
                    f" — {_plain(state.get('reason') or 'no reason given')}")
        else:
            ctx.say("  e-stop:      not engaged")
        if estop.get("other_stop"):
            ctx.say(f"{_STATUS_INDENT}{_plain(estop['other_stop'], 400)}")
    else:
        ctx.say(f"  e-stop:      {_read_hint(client, estop_refused)}")
    return EXIT_OK


def _settings():
    from agents.core import settings_db

    return settings_db


def _is_secret(row: Mapping[str, Any]) -> bool:
    # A key the store encrypts is a credential whatever its name (review-H465d nit 5); H006:
    # the store's own rule as well as the hint list. One rule for every view
    # (``settings_db.secret_for_view``: `config list|get|edit` and `--explain` agree).
    return _settings().secret_for_view(str(row.get("category", "")), str(row.get("key", "")),
                                       str(row.get("kind", "")))


def _shown(row: Mapping[str, Any], *, reveal: bool) -> Any:
    if reveal:
        return row.get("value")
    if _is_secret(row) and row.get("value") not in (None, "", [], {}):
        return "••••••"
    # H257 review M2: a credential inside a json value (an MCP server's headers) is
    # masked leaf by leaf, as the export leaves such a setting out.
    return _settings().masked_leaves(row.get("value"))


def _reads_masked(settings: Any, spec: Mapping[str, Any], category: str, key: str, path: list[Any],
                  value: Any) -> bool:
    """Whether a view shows what a write of *value* reaches (the setting, or the leaf at
    *path* inside it) as the mask."""
    if _is_secret({"category": category, "key": key, "kind": spec.get("kind", "")}):
        return True
    from agents.core import settings_path

    # A placeholder in the leaf's place: is it masked because of where it is, not what it holds?
    probe = settings_path.set_in(value, path, "placeholder") if path else value
    return bool(path) and settings_path.get_in(settings.masked_leaves(probe), path) == settings.MASK


def _resolve_name(settings: Any, name: str, *, stored: bool = False) -> tuple[str, str, list[Any]] | None:
    """H688 — ``(category, key, path below the key)`` for a setting name, or None when no
    declared setting matches. Keys whose name contains a dot are matched greedily; a
    malformed or ambiguous name is a usage error (exit 2) naming how to spell it.

    With *stored* (``config get``), a name no declared setting matches is matched next
    against the rows stored in its category, as ``config list`` shows them: rows nothing
    declares (``cache.entries``, a removed declaration's leftover) stay readable. Writes
    never pass it — they stay limited to declared settings."""
    from agents.core import settings_path

    try:
        resolved = settings_path.resolve_setting(name, settings._SPEC.keys())
        if resolved is None and stored:
            category = settings_path.parse(name)[0].text
            rows = settings.get_category(category)
            resolved = settings_path.resolve_setting(name, {(category, str(r["key"])) for r in rows})
        return resolved
    except settings_path.PathError as exc:
        raise argparse.ArgumentTypeError(str(exc)) from exc


def _coerce_inner(value: str) -> Any:
    """H688 — a value written inside a json setting: JSON when it parses (a number, true,
    an object), else the text as typed."""
    try:
        return json.loads(value)
    except ValueError:
        return value


def _edits_config(ns: argparse.Namespace) -> bool:
    if ns.action == "task-models":
        return bool(ns.edit)
    if ns.action == "fallbacks":
        return ns.fallback_action != "list"
    if ns.action == "retired":
        return bool(ns.restore or ns.purge)
    return ns.action in ("set", "unset", "edit", "migrate")


def cmd_config(ns: argparse.Namespace, ctx: Context) -> int:
    if ns.action == "env" and ns.credentials:
        from .credential_readiness import run

        return run(ns, ctx)
    settings = _settings()
    if ns.action == "fallbacks":
        return _config_fallbacks(ns, ctx, settings)
    if ns.action == "task-models":
        from agents.core.env_provenance import hub_value
        from agents.core.llm.auxiliary_text import (
            TASK_SERVERS,
            AuxiliaryConfigError,
            auxiliary_choices,
        )

        try:
            choices = auxiliary_choices(lookup=lambda name: hub_value(name, ctx.environ) or "")
        except (AuxiliaryConfigError, RuntimeError, OSError):
            ctx.err.write("Cannot resolve local task models. Check this profile's settings and model overrides.\n")
            return EXIT_FAILED
        if ns.json:
            ctx.dump(choices)
        else:
            ctx.say("Local task models for the next hub launch. Model availability is unchecked.")
            for number, item in enumerate(choices, 1):
                server = f" on {TASK_SERVERS[item['provider']]}" if item["provider"] else ""
                choice = (f"{item['model']}{server} ({item['source']})" if item["model"] is not None
                          else f"active model (fallback {item['fallback']})")
                ctx.say(f"{number}. {item['task']:<24} {choice}  [{item['env_name']}]")
            if ns.edit:
                if ctx.inp is None:
                    ctx.err.write("Task selection needs an input stream. Use config set instead.\n")
                    return EXIT_USAGE
                ctx.say("Enter a task number, or press Enter to cancel.")
                answer = ctx.inp.readline().strip()
                if not answer:
                    return EXIT_OK
                if answer not in {str(n) for n in range(1, len(choices) + 1)}:
                    ctx.err.write("Choose a listed task number.\n")
                    return EXIT_USAGE
                task = choices[int(answer) - 1]["task"]
                ctx.say(f"Enter a local model ID for {task}, - to clear, or press Enter to cancel.")
                model = ctx.inp.readline().strip()
                if not model:
                    return EXIT_OK
                if model != "-":
                    ctx.say("Enter lm-studio or ollama to keep this task on that server, "
                            "or press Enter to follow the chat's local server.")
                    server = ctx.inp.readline().strip()
                    if server and server not in TASK_SERVERS:
                        ctx.err.write(f"Choose {' or '.join(TASK_SERVERS)}. Nothing was saved.\n")
                        return EXIT_USAGE
                    if server:
                        model = json.dumps({"provider": server, "model": model}, ensure_ascii=False)
                return cmd_config(argparse.Namespace(action="unset" if model == "-" else "set",
                                                     name=f"llm.auxiliary_models.{task}", value=model), ctx)
            ctx.say("Open the menu with nerva config task-models --edit")
            ctx.say("Choose with nerva config set llm.auxiliary_models.TASK MODEL")
            ctx.say("Choose the server too: nerva config set llm.auxiliary_models.TASK "
                    """'{"provider": "ollama", "model": "MODEL"}'""")
            ctx.say("Remove with nerva config unset llm.auxiliary_models.TASK")
            ctx.say("Models to ask when that one fails: nerva config fallbacks --task TASK list")
        return EXIT_OK
    if ns.action == "list":
        groups = settings.get_all()
        if ns.category:
            groups = {ns.category: groups.get(ns.category, [])}
            if not groups[ns.category]:
                ctx.err.write(f"no settings category {ns.category!r}\n")
                return EXIT_FAILED
        if ns.json:
            ctx.dump({cat: [{**row, "value": _shown(row, reveal=ns.reveal)} for row in rows] for cat, rows in groups.items()})
            return EXIT_OK
        for cat, rows in groups.items():
            for row in rows:
                shown = json.dumps(_shown(row, reveal=ns.reveal), ensure_ascii=False)
                # H273: "default" is the declared value; "set" was changed from it
                source = f", {row['source']}" if row.get("source") else ""
                overlay = (f"; in effect: {json.dumps(row['in_effect'])} by {row['overlay']}"
                           if row.get("overlay") else "")
                managed = _managed_note(row)
                ctx.say(f"{cat}.{row['key']} = {shown}  ({row.get('kind', '?')}{source}{overlay}{managed})")
        return EXIT_OK
    if ns.action == "get" and getattr(ns, "explain", False):
        return _config_explain(ns, ctx, settings)
    if ns.action == "reload":
        return _config_reload(ns, ctx)
    if ns.action in ("map", "effective"):
        return _config_view(ns, ctx)
    if ns.action in ("set", "unset"):
        from agents.core.owner_config import is_variable

        if is_variable(ns.name):
            return _config_variable(ns, ctx)
    if ns.action == "get":
        from agents.core import settings_path

        resolved = _resolve_name(settings, ns.name, stored=True)
        row = None
        if resolved is not None:
            category, key, path = resolved
            row = next((r for r in settings.get_category(category) if r["key"] == key), None)
        if row is None:
            ctx.err.write(f"no setting {ns.name}{_did_you_mean(settings, ns.name)}\n")
            return EXIT_FAILED
        try:
            # A secret stays masked whole, wherever inside it the name points. What a selected
            # posture forces is the value in effect (H248); --explain names the saved one too.
            value = settings_path.get_in(row.get("in_effect") if row.get("overlay") else row.get("value"), path)
        except settings_path.PathError as exc:
            ctx.err.write(f"{ns.name}: {exc}\n")
            return EXIT_FAILED
        ctx.say(json.dumps(_shown({**row, "value": value}, reveal=ns.reveal), ensure_ascii=False))
        return EXIT_OK
    if ns.action in ("set", "unset"):
        from agents.core import settings_path

        resolved = _resolve_name(settings, ns.name)
        spec = settings._SPEC.get(resolved[:2]) if resolved is not None else None
        if resolved is None or spec is None:
            ctx.err.write(f"{ns.name} is not a declared setting{_did_you_mean(settings, ns.name)} "
                          "(see `nerva config list`)\n")
            return EXIT_FAILED
        category, key, path = resolved
        if ns.action == "set" and getattr(ns, "value", None) is None:
            if path or not settings.secret_for_view(category, key, str(spec.get("kind", ""))):
                ctx.err.write(f"{ns.name}: give the new value after the name\n")
                return EXIT_USAGE
            ns.value = _typed_secret(ns.name, ctx)
            if not ns.value:
                ctx.err.write(f"{ns.name}: nothing was typed; not changed\n")
                return EXIT_USAGE
        elif (ns.action == "set" and ns.value == "-" and not path
              and settings.secret_for_view(category, key, str(spec.get("kind", "")))):
            ns.value = ctx.inp.readline().rstrip("\r\n")
        if (category, key) in settings.ROUTE_ONLY:
            # review-H329 F1: a route-only row has one writer (the skill switches, which record a
            # switch-on; H613 the voice command providers, which ask for approval).
            hint = " — use `nerva skills on|off`" if category == "skills" else ""
            ctx.err.write(f"{ns.name} is changed only in {settings.ROUTE_ONLY[(category, key)]}{hint}\n")
            return EXIT_FAILED
        kind = str(spec.get("kind", "text"))
        if not path:
            # G1 — Hermes's `config set|unset` on a pinned key: refused whatever the value
            # (a path below a json setting is judged by the pinned leaves it would change)
            refusal = _managed_refusal(ns.name, category, key)
            if refusal:
                ctx.err.write(refusal + "\n")
                return EXIT_FAILED
        try:
            if path:
                # H688 — inside a json value: the rest of the name is a path, the new whole
                # value goes through the same validation and guards as any other write.
                current = settings.get_value(category, key, spec.get("value"))
                if ns.action == "unset":
                    value = settings_path.unset_in(current, path)
                else:
                    # A numeric model ID is still text; an object names the server too (H261).
                    task_model = (category, key) == ("llm", "auxiliary_models")
                    inner = (ns.value if task_model and not ns.value.lstrip().startswith("{")
                             else _coerce_inner(ns.value))
                    if task_model and inner is ns.value and inner.lstrip().startswith("{"):
                        raise ValueError("that is not valid JSON")
                    value = settings_path.set_in(current, path, inner)
            elif ns.action == "unset":
                value = copy.deepcopy(spec.get("value"))
            else:
                value = _coerce(ns.value, kind)
            if ns.action == "set" and not getattr(ns, "force", False):
                # H257 — Hermes's `config set` guard: a whole section (an object) is not
                # replaced by a value that is not one unless the owner says --force.
                section = (None if path and (category, key) == ("llm", "auxiliary_models")   # one model choice
                           else _section_replaced(settings.get_value(category, key, spec.get("value")), path, value))
                if section is not None:
                    ctx.err.write(f"{ns.name}: not changed — it holds a section of {section} key(s) and "
                                  "the new value is not an object; rerun with --force to replace the "
                                  "whole section\n")
                    return EXIT_FAILED
        except ValueError as exc:  # settings_path.PathError is a ValueError
            ctx.err.write(f"{ns.name}: {exc}\n")
            return EXIT_FAILED
        if ns.action == "set" and ns.value == settings.MASK and _reads_masked(settings, spec, category, key, path, value):
            # H253: the mask `config get` shows, sent back, is not a new credential.
            ctx.say(f"{ns.name} unchanged — {settings.MASK} is what a view shows instead of a credential; "
                    "nothing was written")
            return EXIT_OK
        errors = settings.validate_category(category, {key: value})
        if errors:
            ctx.err.write(f"{ns.name}: rejected — {'; '.join(errors)}\n")
            return EXIT_FAILED
        value = _stamped(category, key, value)
        refusal = _write_setting(settings, ns.name, category, key, value, ns)
        if refusal:
            ctx.err.write("".join(line + "\n" for line in refusal))
            return EXIT_FAILED
        # A stored secret is echoed back masked, as `config get` shows it (review-H465e
        # nit 3); the value typed on this command line is the shell's to keep or not.
        when = _when_applied(category, key, spec, value)
        if ns.action == "unset":
            what = "removed" if path else "back to its declared value"
            ctx.say(f"{ns.name} {what}  ({when})")
            _say_channel_look(ctx, category, key, path)
            return EXIT_OK
        written = settings_path.get_in(value, path) if path else value
        shown = _shown({"key": key, "kind": spec.get("kind", ""), "value": written}, reveal=False)
        ctx.say(f"{ns.name} = {json.dumps(shown, ensure_ascii=False)}  ({when})")
        row = next((r for r in settings.get_category(category) if r["key"] == key), {})
        if row.get("overlay"):
            ctx.say(f"  not in effect now: the selected posture forces {json.dumps(row['in_effect'])}; the saved value "
                    "counts once the posture is off (product.posture)")
        from agents.core.owner_config import outranked_by

        winner = outranked_by(category, key, ctx.environ)
        if winner:
            ctx.say(f"  {winner} is set and wins over this setting; take it out for the saved value to count "
                    f"(nerva config get {winner} --explain)")
        _say_channel_look(ctx, category, key, path)
        return EXIT_OK
    if ns.action == "edit":
        return _config_edit(ns, ctx, settings)
    if ns.action == "path":
        return _config_path(ns, ctx, settings)
    if ns.action == "env-path":
        return _config_env_path(ns, ctx)
    if ns.action == "migrate":
        return _config_migrate(ns, ctx, settings)
    if ns.action == "managed":
        return _config_managed(ns, ctx)
    if ns.action == "env":
        return _config_env(ns, ctx)
    if ns.action == "retired":
        return _config_retired(ns, ctx, settings)
    if ns.action == "check":
        problems: list[str] = []
        for cat, rows in settings.get_all().items():
            for row in rows:
                for error in settings.validate_category(cat, {row["key"]: row["value"]}):
                    problems.append(f"{cat}.{row['key']}: {error}")
        if problems:
            for problem in problems:
                ctx.say(f"  ✗ {problem}")
            ctx.say(f"{len(problems)} setting(s) do not match their declared schema")
        else:
            ctx.say("every stored setting matches its declared schema")
        refused = _check_schema_version(ctx, settings)
        _check_environment(ctx)
        return EXIT_FAILED if problems or refused else EXIT_OK
    return EXIT_USAGE


_FALLBACK_LIMITS = (
    "After a rate limit, an overload, a refused key or a failed connection, the next model continues "
    "the same reply and can see earlier tool results. A cloud model is used only when the agent, the "
    "cloud fallback setting, the approved models and the daily spend cap allow it. Agents that only "
    "use local models never reach one. Pinned requests keep their original route.")
_CLOUD_CONSENT = ("{provider} at {host} can then receive this profile's conversations and tool results "
                  "when an earlier model fails, and may charge for them.")
_TASK_FALLBACK_LIMITS = (
    "When the model of this task fails without an answer, the next one is asked. The conversation's list is "
    "not used here, nor this one there. {terms}")


class _FallbackList:
    """The list a ``config fallbacks`` command is about: the conversation's, or one task's (H635)."""

    def __init__(self, task: str) -> None:
        self.task = task
        self.key = "auxiliary_fallbacks" if task else "local_fallbacks"
        self.name = f"llm.{self.key}" + (f".{task}" if task else "")

    def read(self) -> list:
        from agents.core.llm.fallback_settings import read_auxiliary_fallbacks, read_local_fallbacks

        return read_auxiliary_fallbacks().get(self.task, []) if self.task else read_local_fallbacks()

    def problem(self, rows: list) -> str | None:
        from agents.core.llm.fallback_settings import fallback_problem, task_list_problem

        return task_list_problem(self.task, rows) if self.task else fallback_problem(rows)

    def value(self, rows: list) -> Any:
        """The whole setting with this list in it."""
        from agents.core.llm.fallback_settings import read_auxiliary_fallbacks

        if not self.task:
            return rows
        try:
            lists = {task: kept for task, kept in read_auxiliary_fallbacks().items() if task != self.task}
        except ValueError:
            if rows:
                raise
            lists = {}      # clearing repairs a stored value nothing can read
        return {**lists, **({self.task: rows} if rows else {})}

    def refusal(self) -> str:
        from agents.core.llm.fallback_settings import task_pinned

        if self.task and not task_pinned(self.key, self.task):
            return ""
        return _managed_refusal(self.name, "llm", self.key)

    def consent(self, row: dict) -> str:
        from agents.core.llm.auxiliary_routes import SENDS

        if not self.task:
            return _CLOUD_CONSENT.format(**row)
        return (f"{row['provider']} at {row['host']} can then receive this when an earlier model fails, "
                f"and may charge for it. {SENDS.get(self.task, '')}")

    def limits(self) -> str:
        from agents.core.llm.auxiliary_routes import LOCAL_ONLY

        if not self.task:
            return _FALLBACK_LIMITS
        return _TASK_FALLBACK_LIMITS.format(terms=LOCAL_ONLY.get(self.task) or (
            "A cloud model gets the text only when every agent of the conversation, the hub's cloud settings "
            "and the provider's data terms you accepted allow it."))


def _fallback_line(number: int, row: dict) -> str:
    if "host" in row:
        return f"{number}. {row['provider']} {row['model']} (cloud, {row['host']})"
    return f"{number}. {row['provider']} {row['origin']} {row['model']}"


def _fallback_row(provider: str, target: list[str]) -> dict[str, str] | str:
    """The row a typed ``PROVIDER [ORIGIN] MODEL`` names, or what is wrong with it."""
    from agents.core.llm.fallback_settings import cloud_fallback_providers, cloud_row

    if provider in ("lm-studio", "ollama"):
        if len(target) != 2:
            return f"{provider} needs a loopback origin and a model ID"
        return {"provider": provider, "origin": target[0], "model": target[1]}
    if provider not in cloud_fallback_providers():
        return "unknown provider; choose lm-studio, ollama or one of " + ", ".join(cloud_fallback_providers())
    if len(target) != 1:
        return f"{provider} needs a model ID"
    return cloud_row(provider, target[0])


def _change_fallbacks(ns: argparse.Namespace, ctx: Context, rows: list) -> str | None:
    """Apply one add, remove or move to *rows* in place; the reason when it is refused."""
    where = f"choose a position from 1 to {len(rows)}"
    if ns.fallback_action == "add":
        row = _fallback_row(ns.provider, ns.target)
        if isinstance(row, str):
            return row
        rows.append(row)
    elif ns.fallback_action == "remove":
        if not 1 <= ns.position <= len(rows):
            return where
        rows.pop(ns.position - 1)
    elif ns.fallback_action == "move":
        if not 1 <= ns.from_position <= len(rows) or not 1 <= ns.to_position <= len(rows):
            return where
        rows.insert(ns.to_position - 1, rows.pop(ns.from_position - 1))
    return None


def _resting_models() -> list[dict]:
    """The models passed over for now (H606), read from the profile's quota file if there is one."""
    from agents.core.llm.model_rests import Rests
    from agents.core.paths import data_path

    return Rests().listed() if data_path("provider_quota.db").exists() else []


def _config_fallbacks(ns: argparse.Namespace, ctx: Context, settings: Any) -> int:
    from agents.core.autonomy import mode
    from agents.core.llm.auxiliary_text import _TASKS
    from agents.core.llm.fallback_settings import is_cloud_row
    from agents.core.settings_lock import SettingsLockBusy

    if ns.task and ns.task not in _TASKS:
        ctx.err.write(f"unknown task {ns.task}; choose one of {', '.join(_TASKS)}\n")
        return EXIT_USAGE
    listed = _FallbackList(ns.task)
    name = listed.name
    if ns.fallback_action == "retry":
        from agents.core.llm.model_rests import end

        if not end():
            ctx.err.write("The rests of failed models could not be ended.\n")
            return EXIT_FAILED
        ctx.say("Every model is asked again from the next message on.")
        return EXIT_OK
    if ns.fallback_action == "list":
        try:
            rows = listed.read()
        except (OSError, ValueError, RuntimeError) as exc:
            ctx.err.write(f"{name}: {exc}\n")
            return EXIT_FAILED
        if ns.json:
            ctx.dump({"enabled": bool(rows), "fallbacks": rows, "max_entries": 4, "eligibility": listed.limits(),
                      "task": ns.task or None, "resting": _resting_models()})
        else:
            of = f" for {ns.task}" if ns.task else ""
            ctx.say(f"Model fallback{of} {'enabled' if rows else 'disabled'} ({len(rows)}/4 entries)")
            for number, item in enumerate(rows, 1):
                ctx.say(_fallback_line(number, item))
            for rest in _resting_models():
                ctx.say(f"{rest['provider']}/{rest['model'] or '*'} is {rest['text']}. "
                        "Ask it now: nerva config fallbacks retry")
            ctx.say(listed.limits())
        return EXIT_OK
    before = None
    if ns.fallback_action == "edit":
        reviewed = _edit_fallback_order(ns, ctx, listed)
        if isinstance(reviewed, int):
            return reviewed
        before, edited = reviewed
    try:
        with mode._write_lock:
            refusal = listed.refusal()
            if refusal:
                ctx.err.write(refusal + "\n")
                return EXIT_FAILED
            rows = [] if ns.fallback_action == "clear" else listed.read()
            if before is not None:
                if rows != before:
                    ctx.err.write(f"{name}: changed while you were editing; not saved\n")
                    return EXIT_FAILED
                rows = edited
            elif refusal := _change_fallbacks(ns, ctx, rows):
                ctx.err.write(f"{name}: {refusal}\n")
                return EXIT_FAILED
            if ns.fallback_action == "move" and ns.from_position == ns.to_position:
                ctx.say(f"{name}: unchanged")
                return EXIT_OK
            problem = listed.problem(rows)
            if problem:
                ctx.err.write(problem + "\n")
                return EXIT_FAILED
            if ns.fallback_action == "add" and is_cloud_row(rows[-1]) and not ns.accept_cloud:
                ctx.err.write(f"{name}: not changed — " + listed.consent(rows[-1])
                              + " Rerun with --accept-cloud to accept that.\n")
                return EXIT_FAILED
            if ns.fallback_action == "move" and ns.dry_run:
                ctx.say(f"{name}: would move {ns.from_position} to {ns.to_position}; no changes saved")
                for number, item in enumerate(rows, 1):
                    ctx.say(_fallback_line(number, item))
                return EXIT_OK
            refusal = _write_setting(settings, name, "llm", listed.key, listed.value(rows), ns)
            if refusal:
                ctx.err.write("".join(line + "\n" for line in refusal))
                return EXIT_FAILED
    except (OSError, ValueError, RuntimeError, SettingsLockBusy) as exc:
        ctx.err.write(f"{name}: not changed — {exc}\n")
        return EXIT_FAILED
    ctx.say(f"{name}: {'disabled' if not rows else f'{len(rows)} ordered entries saved'}")
    return EXIT_OK


def _edit_fallback_order(ns: argparse.Namespace, ctx: Context, listed: _FallbackList) -> int | tuple[list, list]:
    """Collect changes to the whole order, then one confirmation (H031): ``(before, after)``,
    or the exit code when nothing is to be saved."""
    from agents.core.llm import selection_guards as guards
    from agents.core.llm.fallback_settings import is_cloud_row

    name = listed.name

    if ctx.inp is None:
        ctx.err.write(f"{name}: edit requires input\n")
        return EXIT_FAILED
    refusal = listed.refusal()
    if refusal:
        ctx.err.write(refusal + "\n")
        return EXIT_FAILED
    try:
        before = listed.read()
    except (OSError, ValueError, RuntimeError) as exc:
        ctx.err.write(f"{name}: {exc}\n")
        return EXIT_FAILED
    rows = [dict(row) for row in before]
    while True:
        ctx.say(f"Fallback order ({len(rows)}/4)")
        for number, row in enumerate(rows, 1):
            ctx.say(_fallback_line(number, row))
        ctx.say("add PROVIDER [ORIGIN] MODEL, remove N, move FROM TO, save, or Enter to cancel")
        words = ctx.inp.readline().split()
        if not words:
            ctx.say("Cancelled.")
            return EXIT_OK
        if words == ["save"]:
            break
        step = argparse.Namespace(fallback_action=words[0])
        try:
            if words[0] == "add" and len(words) >= 3:
                step.provider, step.target = words[1], words[2:]
            elif words[0] == "remove" and len(words) == 2:
                step.position = int(words[1])
            elif words[0] == "move" and len(words) == 3:
                step.from_position, step.to_position = int(words[1]), int(words[2])
            else:
                raise ValueError
        except ValueError:
            ctx.say("Not understood.")
            continue
        changed = list(rows)
        problem = _change_fallbacks(step, ctx, changed) or listed.problem(changed)
        if problem:
            ctx.say(problem)
        else:
            rows = changed
    if rows == before:
        ctx.say(f"{name}: unchanged")
        return EXIT_OK
    added = [row for row in rows if is_cloud_row(row) and row not in before]
    if added:
        for row in added:
            ctx.say(listed.consent(row))
        for finding in guards.evaluate(guards.choices_from_settings(
                "llm", {listed.key: listed.value(rows)}, lambda key: listed.value(before))):
            ctx.say(finding.message)
        ctx.say("Type accept to accept this and save. Anything else cancels.")
        if ctx.inp.readline().strip() != "accept":
            ctx.say("Cancelled.")
            return EXIT_OK
        ns.confirm_expensive = ns.acknowledge_training = True
    return before, rows


def _config_explain(ns: argparse.Namespace, ctx: Context, settings: Any) -> int:
    """H248 — ``nerva config get NAME --explain``: the value in effect and the plane that
    supplied it, then every plane that has a say. Secrets stay masked (``--reveal`` does not
    apply here); an environment variable is reported set/unset per layer, never a value."""
    from agents.core import config_resolve, env_registry

    name = ns.name
    if not name.startswith(("agents.", "NERVA_", "JARVIS_")) and "." in name:
        resolved = _resolve_name(settings, name, stored=True)
        if resolved is None:
            ctx.err.write(f"no setting {name}{_did_you_mean(settings, name)}\n")
            return EXIT_FAILED
        name = f"{resolved[0]}.{resolved[1]}"
    try:
        view = config_resolve.explain(name, ctx.environ)
    except RuntimeError as exc:          # a refused JARVIS_PROFILE
        ctx.err.write(f"{exc}\n")
        return EXIT_USAGE
    if view is None:
        ctx.err.write(f"nothing is known about {_plain(name, 128)}{_did_you_mean(settings, name)}\n")
        return EXIT_FAILED
    if getattr(ns, "json", False):
        ctx.dump(view)
        return EXIT_OK
    if view["kind"] == "environment":
        state = "set" if view["set"] else "unset"
        ctx.say(f"{view['name']}: {state}  (supplied by: {view['supplied_by']})"
                + ("" if view["known"] else "  — nothing in this build reads it"))
        if view.get("purpose"):
            ctx.say(f"  → {_plain(view['purpose'], 240)}")
        if view.get("default_rule") and not view["set"]:
            ctx.say(f"  unset: {_plain(view['default_rule'], 200)}")
        if applies := env_registry.applies_text(view):
            ctx.say(f"  {_plain(view['type'], 20)} · {_plain(applies, 400)}")
    else:
        ctx.say(f"{view['name']} = {json.dumps(view['value'], ensure_ascii=False)}  "
                f"(supplied by: {view['supplied_by']})")
        if view.get("purpose"):
            ctx.say(f"  → {_plain(view['purpose'], 440)}")
    for layer in view["layers"]:
        marker = "←" if layer["plane"] == view["supplied_by"] else " "
        bits = [f"  {marker} {layer['plane']:<22}"]
        if "value" in layer:
            bits.append(_plain(json.dumps(layer["value"], ensure_ascii=False), 120))
        if "names" in layer:
            bits.append(", ".join(f"{n['name']} ({'set' if n['set'] else 'unset'}"
                                  f"{'; refused: ' + n['refused'] if n.get('refused') else ''})" for n in layer["names"]))
        if layer.get("source"):
            bits.append(f"[{_plain(layer['source'], 120)}]")
        if layer.get("leaves"):
            bits.append("pinned at " + ", ".join(str(leaf) for leaf in layer["leaves"]))
        if layer.get("invalid"):
            bits.append("(invalid; the last valid pin applies)" if layer.get("applies") else "(invalid, not applied)")
        ctx.say("  ".join(bits))
        if layer.get("note"):
            ctx.say(f"      {layer['note']}")
    if view.get("expands"):
        ctx.say("  readers get its environment references expanded (the value is not shown here)")
    if "saved" in view:
        ctx.say(f"  saved: {json.dumps(view['saved'], ensure_ascii=False)}, not in effect while the selected posture "
                "forces the value")
    if "safe_mode" in view:
        inside = view["safe_mode"]
        ctx.say("  a hub started in safe mode "
                + ("leaves it out and uses what the code does without it" if inside.get("left_out") else
                   f"uses {json.dumps(inside['value'], ensure_ascii=False)}" if "value" in inside else
                   "uses a stricter value"))
    if view.get("note"):
        ctx.say(f"  note: {view['note']}")
    return EXIT_OK


def _did_you_mean(settings: Any, name: str, limit: int = 3) -> str:
    """H257 — `` — did you mean a.b, c.d?`` for a name no declared setting matches
    (difflib over the declared ``category.key`` names), or ``""`` when nothing is close."""
    import difflib

    names = sorted(f"{category}.{key}" for category, key in settings._SPEC)
    head = name if len(name) <= 200 else name[:200]
    close = difflib.get_close_matches(head, names, n=limit, cutoff=0.6)
    if not close:
        # a dotted path below a key: suggest by the category.key part alone
        stem = ".".join(head.split(".")[:2])
        close = difflib.get_close_matches(stem, names, n=limit, cutoff=0.6) if stem != head else []
    return f" — did you mean {', '.join(close)}?" if close else ""


def _section_replaced(current: Any, path: list[Any], new: Any) -> int | None:
    """H257 — how many keys the object a ``config set`` would replace holds, when it is an
    object (a section) and *new* — the whole new value at the same place — is not one;
    None when the write replaces no section."""
    from agents.core import settings_path

    try:
        before = settings_path.get_in(current, path) if path else current
    except settings_path.PathError:
        return None                   # a new key: nothing is replaced
    after = settings_path.get_in(new, path) if path else new
    if isinstance(before, Mapping) and before and not isinstance(after, Mapping):
        return len(before)
    return None


def _stamped(category: str, key: str, value: Any) -> Any:
    """review-H688 r2: the HUD syncs appearance across devices on this revision; a CLI
    write moves it as ``appearance.update_appearance`` does, or no other device sees it."""
    if (category, key) == ("appearance", "preferences") and isinstance(value, dict):
        return {**value, "_revision": uuid.uuid4().hex}
    return value


def _say_channel_look(ctx: Context, category: str, key: str, path: list[Any]) -> None:
    """H030 — after a change to one channel's tools: where to see what it is offered now and
    what its tools still need. The running hub answers that, not this offline write."""
    if (category, key) != ("llm", "channel_tools") or not path:
        return
    from agents.core.action_origin import OPERATOR_TURN_CHANNELS
    from agents.core.tool_profiles import valid_channel

    channel = path[0].text
    if valid_channel(channel):
        view = "owner" if channel in OPERATOR_TURN_CHANNELS else "inbound-owner"
        ctx.say(f"See its tools and what they still need: nerva inspect --as {view} "
                f"--channel {channel} --section tools")


def _write_setting(settings: Any, name: str, category: str, key: str, value: Any,
                   ns: argparse.Namespace) -> list[str]:
    """H257 review M1 — the whole read-check-write runs under the settings-write lock,
    which is held across processes (``settings_lock``): the hub's writers and sync wait
    for it, and nothing it checked can change before the write."""
    from agents.core.autonomy import mode
    from agents.core.settings_lock import SettingsLockBusy

    try:
        with mode._write_lock:
            return _write_setting_locked(settings, name, category, key, value, ns)
    except SettingsLockBusy as exc:
        return [f"{name}: not changed — {exc}"]


def _write_setting_locked(settings: Any, name: str, category: str, key: str, value: Any,
                          ns: argparse.Namespace) -> list[str]:
    """The guarded write ``config set``, ``unset`` and ``edit`` share once a value has
    passed its schema: the retention approval (H262), the selection guards (H378), the
    write, and the approval lowering a narrowing implies. Returns the lines that explain
    a refusal (nothing written), or ``[]`` once the value is stored."""
    # G1 — a value an administrator pinned is refused before any guard or approval sees it.
    refusal = _managed_refusal(name, category, key, value)
    if refusal:
        return [refusal]
    # H262 — a value that makes retention delete deeper than a human approved waits for
    # the approval queue, which is the hub's: refused here (the approval is read, read-only).
    from agents.core import retention

    if retention.needs_approval({category: {key: value}}, retention.stored_values(),
                                retention.approved_horizons_offline()):
        return [f"{name}: not changed — it would make retention delete deeper than approved; "
                "change it in the HUD, Settings → Retention, which asks for approval"]
    # H378 — a model choice passes the selection guards here as on the hub's routes.
    from agents.core.llm import selection_guards as guards
    from agents.core.llm.provider_selection import SelectionConflict
    from agents.core.llm.providers.selection_gates import SelectionBusy, SelectionUnavailable
    from agents.core.managed_scope import ManagedRefused

    try:
        pair_state = (settings.compatible_pair_state()
                      if category == 'llm' and key in {'compatible_provider', 'compatible_model'}
                      else None)
    except (SelectionBusy, SelectionUnavailable) as exc:
        return [f'{name}: {exc} — not changed, retry']

    def current(other_key):
        if pair_state is not None and other_key == 'compatible_provider':
            return pair_state[1]
        if pair_state is not None and other_key == 'compatible_model':
            return pair_state[2]
        return settings.get_value(category, other_key)

    choices = guards.choices_from_settings(category, {key: value}, current)
    if choices:
        from agents.core.llm.local_fitness import prepare_sync

        prepare_sync(choices)
        try:
            findings = guards.enforce(choices, confirm_expensive=getattr(ns, "confirm_expensive", False),
                                      acknowledge_training=getattr(ns, "acknowledge_training", False))
        except guards.SelectionRefused as refused:
            lines = [f"{name}: {finding.message}" for finding in refused.findings]
            if not refused.missing:                 # H634: nothing to confirm
                return [*lines, f"{name}: not changed"]
            flags = " ".join("--" + need.replace("_", "-") for need in refused.missing)
            lines.append(f"{name}: not changed — rerun with {flags} to choose it anyway")
            return lines
        try:
            guards.record(findings, "cli", _audit_log())
        except guards.ConsentNotRecorded as exc:
            return [f"{name}: {exc}"]
    approval_key = category == "autonomy" and key in ("mode", "agent_modes", "mode_floor", "room_modes")
    before = settings.get_value(category, key) if approval_key else None
    # H257 — the write itself goes through ``locked_settings_write`` as the route's does
    # (re-entering the lock the caller holds; there is no live policy here to sync).
    from agents.core.autonomy.mode import locked_settings_write

    try:
        if pair_state is not None:
            locked_settings_write(None, settings.put_category, category, {key: value},
                                  expected_pair_revision=pair_state[0])
        else:
            locked_settings_write(None, settings.put_category, category, {key: value})
    except (SelectionConflict, SelectionBusy, SelectionUnavailable):
        return [f'{name}: compatible provider/model changed or busy — not changed, retry']
    except ManagedRefused as exc:           # G1: the managed layer moved under this write
        return [f"{name}: {exc}"]
    except sqlite3.OperationalError as exc:
        return [f"{name}: {_busy(exc)}"]
    if approval_key:
        # H484: the approval dial written straight to the store is on the audit log too.
        from agents.core.autonomy.mode import audit_offline_write

        audit_offline_write(_audit_log(), key, before, value, actor="owner", surface="cli")
    else:
        # H257 — every other write is on the audit log in the route's own words (AUD-8):
        # the key name, and the value only for a choice-kind key, never a secret.
        from agents.core import settings_audit

        settings_audit.record(_audit_log(), settings_audit.change_preview(category, [key], {key: value},
                                                                          surface="cli"))
    if f"{category}.{key}" in retention.RETENTION_KEYS:
        # H262 review — a narrowing is a human decision too: the approval is lowered to it,
        # so deepening again later needs a new approval (never raised here).
        retention.lower_approval_offline()
    return []


def _typed_secret(name: str, ctx: Context) -> str:
    """A secret typed without echo, or one line from a pipe."""
    if ctx.secret_reader is not None:
        return str(ctx.secret_reader(f"{name}: ")).strip()
    if ctx.inp is sys.stdin and sys.stdin.isatty():
        import getpass

        return getpass.getpass(f"{name}: ").strip()
    return ctx.inp.readline().rstrip("\r\n").strip()


def _config_variable(ns: argparse.Namespace, ctx: Context) -> int:
    """H268 — ``nerva config set|unset NAME`` for a variable: ``owner_config`` says where the
    name belongs (the encrypted store, the channels' settings, the ``.env`` file) and checks
    it there, exactly as the HUD's route does. A secret is never printed back."""
    from agents.core import owner_config
    from agents.core.managed_scope import ManagedRefused

    shown = ns.name
    try:
        target = owner_config.resolve(ns.name)
        shown = target.shown
        if ns.action == "unset":
            out = owner_config.unset_value(target, environ=ctx.environ, audit=_audit_log(), surface="cli")
        else:
            value = ns.value
            if value is None and not target.secret:
                ctx.err.write(f"{shown}: give the new value after the name\n")
                return EXIT_USAGE
            if value is None:
                value = _typed_secret(shown, ctx)
            elif value == "-":
                value = ctx.inp.readline().rstrip("\r\n")
            elif target.secret:
                ctx.err.write(f"note: this shell may keep the typed value of {shown} in its history; leave the "
                              "value out to be asked for it\n")
            out = owner_config.set_value(
                target, value, environ=ctx.environ, audit=_audit_log(), surface="cli",
                acknowledge_training=ns.acknowledge_training, confirm_expensive=ns.confirm_expensive,
                same_key=ns.same_key)
    except owner_config.Refused as exc:
        text = str(exc)
        ctx.err.write((text if shown in text else f"{shown}: {text}") + "\n")
        if exc.needs:
            flags = " ".join("--" + need.replace("_", "-") for need in exc.needs)
            ctx.err.write(f"{shown}: not changed — rerun with {flags} to go ahead\n")
        return EXIT_FAILED
    except ManagedRefused as exc:
        ctx.err.write(f"{exc}\n")
        return EXIT_FAILED
    except RuntimeError as exc:         # a refused JARVIS_PROFILE
        ctx.err.write(f"{exc}\n")
        return EXIT_USAGE
    where = out["stored_in"] + (f" ({out['path']})" if out.get("path") else "")
    if ns.action == "unset":
        ctx.say(f"{shown} taken out of {where}  ({out['applies']})" if out["changed"]
                else f"{shown} was not set in any file or store; nothing was changed")
        return EXIT_OK
    written = "set" if out["secret"] else f"= {out['value']}"
    if not out["changed"]:
        ctx.say(f"{shown} {written} already, in {where}; nothing was changed")
        return EXIT_OK
    ctx.say(f"{shown} {written} in {where}  ({out['applies']})")
    return EXIT_OK


def _config_view(ns: argparse.Namespace, ctx: Context) -> int:
    """H632 — ``nerva config map`` (the page in docs/CONFIGURATION.md) and ``nerva config
    effective`` (this profile). Both read; neither prints a secret or where a source is on this machine."""
    from agents.core import config_map

    if ns.action == "map":
        if ns.json:
            ctx.dump(config_map.the_map())
        else:
            ctx.out.write(config_map.markdown())
        return EXIT_OK
    try:
        view = config_map.effective(ctx.environ)
    except RuntimeError as exc:          # a refused JARVIS_PROFILE
        ctx.err.write(f"{exc}\n")
        return EXIT_USAGE
    if ns.json:
        ctx.dump(view)
        return EXIT_OK
    ctx.say(f"profile: {view['profile']}")
    if view["managed"]["active"]:
        ctx.say(f"managed by your administrator: {view['managed']['writes']}")
    ctx.say(f"\nsettings that differ from their default: {len(view['settings'])}")
    for row in view["settings"]:
        shown = _plain(json.dumps(row["value"], ensure_ascii=False), 120)
        ctx.say(f"  {row['name']} = {shown}  [{row['supplied_by']}]"
                + (f"  — {row['outranked_by']} is set and wins" if row.get("outranked_by") else ""))
    ctx.say(f"\nvariables that are set: {len(view['variables'])}")
    for row in view["variables"]:
        ctx.say(f"  {row['name']}" + (f" = {_plain(row['value'], 120)}" if row.get("value") else "")
                + f"  [{row['supplied_by']}]"
                + (f"  also in {', '.join(row['also_set_in'])}" if row["also_set_in"] else "")
                + (f"  — wins over {row['wins_over']}" if row.get("wins_over") else "")
                + (f"  — {row['note']}" if row.get("note") else ""))
    if view["unread"]:
        ctx.say("\nin a .env file, but not names this build declares: " + ", ".join(view["unread"]))
    if view["unread_files"]:
        ctx.say("\nnot looked into (a link, a pipe or unreadable), though a start reads it and it can win over what is "
                "shown here: " + ", ".join(view["unread_files"]))
    ctx.say("\nfiles the agents are given:")
    for row in view["files"]:
        ctx.say(f"  {row['name']}: {row['in_use'] or 'none'}")
    ctx.say("\nEvery source and when it is read: nerva config map. Folders: nerva config path, nerva config env-path")
    return EXIT_OK


def _config_reload(ns: argparse.Namespace, ctx: Context) -> int:
    """H268 — ``nerva config reload``: the running hub re-reads the keys and plain variables
    this command writes, and says what changed. It needs the hub and its admin token."""
    out = ctx.client().post("/api/admin/config/reload", {})
    if ns.json:
        ctx.dump(out)
        return EXIT_OK
    changed, removed = out.get("changed") or [], out.get("removed") or []
    ctx.say(f"{out.get('count', 0)} value(s) reloaded"
            + (f"; changed: {', '.join(_plain(n, 128) for n in changed)}" if changed else "")
            + (f"; removed: {', '.join(_plain(n, 128) for n in removed)}" if removed else ""))
    if out.get("unread"):
        ctx.say("not read again (a link, a pipe or unreadable), so what the start took from it stays: "
                + ", ".join(_plain(n, 128) for n in out["unread"]))
    if out.get("needs_restart"):
        ctx.say("restart the hub to apply: " + ", ".join(_plain(n, 128) for n in out["needs_restart"]))
    return EXIT_OK


def _managed_note(row: Mapping[str, Any]) -> str:
    """G1 — ``; managed by your administrator (file)`` for a pinned row, else ``""``."""
    managed = row.get("managed")
    if not isinstance(managed, Mapping):
        return ""
    leaves = managed.get("leaves") or []
    where = f" at {', '.join(str(leaf) for leaf in leaves)}" if leaves else ""
    invalid = ("; the file gives no valid pin now, the last valid one applies" if managed.get("kept") else
               "; the pinned value is invalid and not applied" if managed.get("invalid") else "")
    return f"; managed by your administrator{where} ({managed.get('source')}){invalid}"


def _managed_refusal(name: str, category: str, key: str, value: Any = None) -> str:
    """G1 — the line that refuses a write the managed layer forbids (audited), or ``""``.
    Without *value* the write is refused whenever the key is pinned (``config unset``)."""
    from agents.core import managed_scope

    try:
        managed_scope.check_setting_write(category, key, managed_scope.ANY if value is None else value)
    except managed_scope.ManagedRefused as exc:
        from agents.core.autonomy.mode import SimpleAudit, _audit

        _audit(SimpleAudit(_audit_log()), f"settings.{category}.{key} write refused: {exc} (via cli)",
               "settings_managed_refused")
        return f"{name}: {exc}"
    return ""


def _env_surface(environ: Mapping[str, str]) -> tuple[dict, list[str]]:
    """H264 — the environment as the hub's load would see it (``config_resolve.env_surface``)."""
    from agents.core.config_resolve import env_surface

    return env_surface(environ)


def _unread_lines(names: list[str]) -> list[str]:
    from agents.core import env_registry

    lines = []
    for item in env_registry.unread(names):
        hint = f" — did you mean {item['did_you_mean']}?" if item["did_you_mean"] else ""
        lines.append(f"  ⚠ {_plain(item['name'], 128)} is set but nothing reads it{hint}")
    return lines


def _config_env(ns: argparse.Namespace, ctx: Context) -> int:
    """``nerva config env`` — Hermes's ``config check`` environment half: every variable the
    registry declares, ✓ set (and the layer that supplies it) or ○ unset (and what holds
    then), with what it is for, its type and what it applies to; then the names that look
    like Nerva configuration but that nothing reads."""
    from agents.core import env_provenance as ep
    from agents.core import env_registry

    try:
        table, names = _env_surface(ctx.environ)
    except RuntimeError as exc:         # a refused JARVIS_PROFILE
        ctx.err.write(f"{exc}\n")
        return EXIT_USAGE
    every = env_registry.status(table)
    rows = [row for row in every if row["set"]] if ns.set else every
    if ns.json:
        ctx.dump({"variables": rows, "unread": env_registry.unread(names),
                  "documented": list(env_registry.documented_share())})
        return EXIT_OK
    for row in rows:
        if row["set"]:
            line = f"  ✓ {row['name']}  ({ep.LABELS.get(row['layer'], row['layer'])})"
        else:
            line = f"  ○ {row['name']}"
            if shipped := env_registry.default_text(row):
                line += f"  ({_plain(shipped, 200)})"
        if row["purpose"]:
            line += f" → {_plain(row['purpose'], 240)}"
        if row["required_when"] and not row["set"]:
            line += f"  [{_plain(row['required_when'], 80)}]"
        ctx.say(line)
        if applies := env_registry.applies_text(row):
            ctx.say(f"      {_plain(row['type'], 20)} · {_plain(applies, 400)}")
    ctx.say(f"{sum(1 for row in every if row['set'])} of {len(every)} declared variables set")
    for line in _unread_lines(names):
        ctx.say(line)
    return EXIT_OK


def _config_retired(ns: argparse.Namespace, ctx: Context, settings: Any) -> int:
    """``nerva config retired [--json]`` lists what a migration step kept aside, every
    value masked (an encrypted one whole); ``--purge --yes [ID…]`` deletes them, audited."""
    from agents.core import managed_scope, settings_audit, settings_ladder

    store = Path(settings.DB_PATH)
    if not store.exists():
        ctx.say("nothing kept aside: there is no settings store yet")
        return EXIT_OK
    if ns.restore is not None:
        if ns.purge or ns.ids:
            ctx.err.write("config retired: --restore takes one id, without --purge or other ids\n")
            return EXIT_USAGE
        return _config_retired_restore(ns, ctx, settings, store)
    if ns.purge:
        if not ns.yes:
            ctx.err.write("config retired --purge deletes kept-aside values for good; add --yes to confirm\n")
            return EXIT_USAGE
        try:
            managed_scope.check_writable()
        except managed_scope.ManagedRefused as exc:
            ctx.err.write(f"config retired: {exc}\n")
            return EXIT_FAILED
        conn = sqlite3.connect(str(store), timeout=5)
        try:
            with conn:
                gone = settings_ladder.purge_retired(conn, ns.ids or None)
        except sqlite3.Error as exc:
            ctx.err.write(f"{store}: {_busy(exc)}\n")
            return EXIT_FAILED
        finally:
            conn.close()
        settings_audit.record(_audit_log(), f"settings: {gone} kept-aside value(s) purged "
                                            f"({'ids ' + str(sorted(ns.ids)) if ns.ids else 'all'}) (via cli)",
                              "settings_retired_purge")
        ctx.say(f"{gone} kept-aside value(s) deleted")
        return EXIT_OK
    try:
        conn = sqlite3.connect(store.resolve().as_uri() + "?mode=ro", uri=True, timeout=5)
        try:
            rows = settings_ladder.retired(conn)
        finally:
            conn.close()
    except sqlite3.Error as exc:
        ctx.err.write(f"{store}: {exc}\n")
        return EXIT_FAILED
    if ns.json:
        ctx.dump({"retired": rows})
        return EXIT_OK
    if not rows:
        ctx.say("nothing kept aside")
        return EXIT_OK
    for row in rows:
        ctx.say(f"  #{row['id']} {_plain(row['setting'], 80)} = {_plain(json.dumps(row['value'], ensure_ascii=False), 120)}"
                f"  ({_plain(row['step'], 60)}: {_plain(row['why'], 160)})")
    return EXIT_OK


def _config_retired_restore(ns: argparse.Namespace, ctx: Context, settings: Any, store: Path) -> int:
    """H258 — ``nerva config retired --restore ID`` puts an MCP server entry the entry check
    kept aside back at the end of ``mcp.servers``, as it was saved (a kept credential
    decrypted into the list it came from), through ``config set``'s guarded write: the
    managed layer, the schema, the settings-write lock held over the read-check-write, and
    the audit log. Refused with nothing written when the row is not one kept-aside entry,
    the list already holds a server of its name (it would replace that server at load), or
    a write of the list refuses it. The kept copy stays until ``--purge ID --yes``."""
    from agents.core import managed_scope, settings_audit
    from agents.core.autonomy import mode
    from agents.core.settings_lock import SettingsLockBusy

    try:
        managed_scope.check_writable()
    except managed_scope.ManagedRefused as exc:
        ctx.err.write(f"config retired: {exc}\n")
        return EXIT_FAILED
    try:
        with mode._write_lock:
            label, problem = _restore_kept_entry(ns, settings, store)
    except SettingsLockBusy as exc:
        label, problem = "", f"not changed — {exc}"
    except (sqlite3.Error, ValueError, settings.SettingsUnreadable) as exc:
        label, problem = "", f"{store}: {_busy(exc) if isinstance(exc, sqlite3.Error) else type(exc).__name__}"
    if problem:
        ctx.err.write(f"config retired: {problem}\n")
        return EXIT_FAILED
    settings_audit.record(_audit_log(), f"settings: kept-aside entry #{ns.restore} put back into mcp.servers (via cli)",
                          "settings_retired_restore")
    ctx.say(f"{label} (#{ns.restore}) put back into mcp.servers — restart the hub to load it; the kept copy "
            f"stays until `nerva config retired --purge {ns.restore} --yes`")
    return EXIT_OK


def _restore_kept_entry(ns: argparse.Namespace, settings: Any, store: Path) -> tuple[str, str]:
    """``(label, the refusal or "")`` — called with the settings-write lock held."""
    from agents.core import settings_ladder

    conn = sqlite3.connect(store.resolve().as_uri() + "?mode=ro", uri=True, timeout=5)
    try:
        label, entry = settings_ladder.kept_entry(conn, ns.restore)
    except LookupError as exc:
        return "", str(exc)
    finally:
        conn.close()
    found, servers = settings.read_raw_setting("mcp", "servers")
    if not found or not isinstance(servers, list):
        return label, "mcp.servers is not a list of servers: fix it first (`nerva config get mcp.servers`)"
    name = entry.get("name") if isinstance(entry, dict) else None
    if isinstance(name, str) and any(isinstance(s, dict) and s.get("name") == name for s in servers):
        return label, (f"{label} is already in mcp.servers under that name; putting it back would replace "
                       "that server when the list is loaded — not changed")
    servers = [*servers, entry]
    errors = settings.validate_category("mcp", {"servers": servers})
    if errors:
        return label, f"{label} not put back: " + "; ".join(errors)
    refused = _write_setting(settings, "mcp.servers", "mcp", "servers", servers, ns)
    return label, "; ".join(refused)


def _audit_migration(done: list[Any]) -> None:
    """Review m5 — `nerva config migrate`'s writes are on the audit log, as the HTTP reseed
    is: how many, of which kinds, and the setting names (never a value)."""
    from agents.core import settings_audit

    names = sorted({str(c.setting) for c in done})
    kinds = sorted({str(c.kind) for c in done})
    shown = names[:40] + ([f"… and {len(names) - 40} more"] if len(names) > 40 else [])
    settings_audit.record(_audit_log(), f"settings migrated: {len(done)} change(s) ({', '.join(kinds)}): "
                                        f"{shown} (via cli)", "settings_migrate")


def _store_report(settings: Any) -> tuple[int, dict[str, Any] | None]:
    """H258 — ``(the store's stamped schema version, its last post-migration report)``,
    read-only; ``(0, None)`` when there is no store or it cannot be read."""
    from agents.core import settings_ladder

    store = Path(settings.DB_PATH)
    if not store.exists():
        return 0, None
    try:
        conn = sqlite3.connect(store.resolve().as_uri() + "?mode=ro", uri=True, timeout=5)
        try:
            return settings_ladder.read_report(conn)
        finally:
            conn.close()
    except sqlite3.Error:
        return 0, None


def _report_text(value: Any, width: int = 120) -> str:
    """A stored report field, as printable text (review m1: the row may be corrupt)."""
    return _plain(value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, default=str), width)


def _report_when(at: Any) -> str:
    if isinstance(at, bool) or not isinstance(at, (int, float)):
        return "at an unknown time"
    try:
        datetime.fromtimestamp(float(at), UTC)
    except (OverflowError, OSError, ValueError):
        return "at an unknown time"
    return owner_time.shown(at)


def _migration_report_lines(settings: Any) -> list[str]:
    """H258 — the last post-migration report: the steps that ran, the settings and the
    environment variables new since the previous version (names only). Review m1: every
    field is type-checked and each line built on its own, so a corrupt or hostile report
    row is named, never a traceback."""
    from agents.core import env_registry

    _version, report = _store_report(settings)
    if not isinstance(report, dict):
        return []
    lines = [f"since the previous version (upgraded {_report_when(report.get('at'))}, store schema "
             f"{_report_text(report.get('from_version'), 12)} → {_report_text(report.get('to_version'), 12)}):"]
    damaged = 0
    steps = report.get("steps")
    for step in (steps if isinstance(steps, list) else [])[:100]:
        try:
            if not isinstance(step, dict):
                raise TypeError
            if step.get("kind") == "entries":
                lines.extend(_entry_check_lines(step))
                continue
            to = step.get("to")
            arrow = f" → {_report_text(to, 80)}" if isinstance(to, str) and to else ""
            carried = ("" if step.get("carried", True) is not False else
                       f" — not carried ({_report_text(step.get('problem', ''))}), kept aside")
            lines.append(f"  {_report_text(step.get('kind'), 12)} {_report_text(step.get('setting'), 80)}"
                         f"{arrow}{carried}")
        except (TypeError, ValueError):
            damaged += 1
    news = report.get("new_settings")
    news = [n for n in news if isinstance(n, str)] if isinstance(news, list) else []
    if news:
        shown = ", ".join(_plain(n, 80) for n in news[:20]) + (f" … and {len(news) - 20} more" if len(news) > 20 else "")
        lines.append(f"  {len(news)} new setting(s): {shown} (`nerva config list` shows them)")
    entries = env_registry.entries()
    new_env = report.get("new_env")
    new_env = new_env if isinstance(new_env, list) else []
    for name in new_env[:40]:
        if not isinstance(name, str):
            damaged += 1
            continue
        purpose = (entries.get(name) or {}).get("purpose") or ""
        lines.append(f"  new environment variable {_plain(name, 128)}" + (f" → {_plain(purpose, 120)}" if purpose else ""))
    if len(new_env) > 40:
        lines.append(f"  … and {len(new_env) - 40} more new environment variables (`nerva config env` lists them all)")
    if report.get("refused"):
        lines.append(f"  ✗ {_report_text(report.get('detail') or report['refused'], 300)}")
    if damaged:
        lines.append(f"  ⚠ {damaged} entr{'y' if damaged == 1 else 'ies'} of the stored report could not be read")
    return lines


def _entry_check_lines(step: dict[str, Any]) -> list[str]:
    """H258 — an entry check's report line: what it rewrote and what it kept aside (labels
    and reasons only, never a value), and how to put an entry back."""
    lines = [f"  entries {_report_text(step.get('setting'), 80)} — {_report_text(step.get('why'), 160)}"
             + (f" — {_report_text(step.get('problem', ''))}" if step.get("carried") is False else "")]
    rewritten = step.get("rewritten")
    for label in (rewritten if isinstance(rewritten, list) else [])[:50]:
        lines.append(f"    rewritten in this build's spelling: {_report_text(label, 80)}")
    aside = step.get("kept_aside")
    aside = [row for row in aside if isinstance(row, dict)][:50] if isinstance(aside, list) else []
    for row in aside:
        lines.append(f"    kept aside, not loaded: {_report_text(row.get('entry'), 80)} — "
                     f"{_report_text(row.get('why'), 160)}")
    if aside:
        lines.append("    `nerva config retired` lists them (masked); `nerva config retired --restore ID` "
                     "puts one back")
    return lines


def _check_schema_version(ctx: Context, settings: Any) -> bool:
    """H258 — ``config check``'s schema line (and the last report); True when the store is
    stamped below the support floor (``config check`` then fails)."""
    from agents.core import settings_ladder

    version, _report = _store_report(settings)
    why = settings_ladder.verdict(version)
    line = f"settings store schema: version {version} (this build {settings_ladder.STORE_VERSION})"
    ctx.say(line + (f" — {settings_ladder.refusal_text(version, why)}" if why else ""))
    for text in _migration_report_lines(settings):
        ctx.say(text)
    return why == "too_old"


def _check_environment(ctx: Context) -> None:
    """H264 — ``config check``'s environment lines: how many declared variables are set and
    the names nothing reads (a warning: a stale line is not a schema problem)."""
    from agents.core import env_registry

    try:
        table, names = _env_surface(ctx.environ)
    except RuntimeError as exc:
        ctx.say(f"environment: not checked — {exc}")
        return
    rows = env_registry.status(table)
    ctx.say(f"environment: {sum(1 for row in rows if row['set'])} of {len(rows)} declared variables set "
            "(`nerva config env` lists them)")
    for line in _unread_lines(names):
        ctx.say(line)


def _config_managed(ns: argparse.Namespace, ctx: Context) -> int:
    """``nerva config managed`` — the administrator's managed layer: where it is read
    from, each file's state, the pinned settings and environment names (never a value),
    the managed-mode marker and whether writes are refused. Exit 1 when a managed file
    cannot be read (every write is refused until it is fixed)."""
    from agents.core import managed_scope

    info = managed_scope.describe()        # the environment the settings writers judge by
    if ns.json:
        ctx.dump(info)
        return EXIT_FAILED if info["problems"] else EXIT_OK
    if info["directory"] is None:
        ctx.say("no managed configuration: nothing is pinned by an administrator "
                "(NERVA_MANAGED_DIR is not set and /etc/nerva does not exist)")
        return EXIT_OK
    how = "the managed-directory variable" if info["explicit"] else "the system location"
    ctx.say(f"managed directory: {info['directory']}  ({how}"
            + (f", profile {info['profile']}" if info["profile"] else "") + ")")
    for row in info["files"]:
        if row["state"] == "absent":
            continue
        error = f" — {row['error']}" if row.get("error") else ""
        ctx.say(f"  {row['scope']:<10} {row['path']}  {row['state']}{error}")
    for row in info["settings"]:
        leaves = f" (leaves: {', '.join(row['leaves'])})" if row["leaves"] else ""
        ctx.say(f"  setting  {row['name']}{leaves}  ← {row['source']}")
    for row in info["env"]:
        ctx.say(f"  env      {row['name']}  ← {row['source']}")
    if info["lock"]:
        ctx.say(f"managed mode: every configuration write is refused — {info['lock']['instruction']}"
                f" ({info['lock']['source']})")
    for problem in info["problems"]:
        ctx.err.write(f"cannot read the managed configuration: {problem}\n")
    for detail in info.get("details", []):
        ctx.err.write(f"  why: {detail}\n")
    for warning in info.get("warnings", []):
        ctx.err.write(f"warning: {warning}\n")
    ctx.say(f"writes: {info['writes']}")
    return EXIT_FAILED if info["problems"] else EXIT_OK


def _busy(exc: sqlite3.Error) -> str:
    """The reason a store write or read failed with ``OperationalError``, named."""
    return ("settings store busy (another process holds it) — not changed, retry"
            if "locked" in str(exc).lower() or "busy" in str(exc).lower()
            else f"settings store unusable: {_plain(exc, 120)} — not changed")


def _when_applied(category: str, key: str, spec: Mapping[str, Any], value: Any = None) -> str:
    from agents.core import owner_config

    return owner_config.APPLIES_TEXT[owner_config.setting_applies(category, key, str(spec.get("kind", "")), value)]


# ── H006: config edit / path / env-path / migrate ────────────────────────────

_EDIT_HEADER = (
    "# nerva config edit — every setting you may change here, as `nerva config list` prints it.\n"
    "# Change a value and save: `category.key = VALUE`, VALUE as JSON (true/false, 12, 0.7,\n"
    '# "text", ["a", "b"], {"k": 1}); what follows the value on a line is ignored. Lines\n'
    "# starting with # are ignored; delete a line to leave that setting alone. Only values\n"
    "# that differ are written, each through the same checks as `nerva config set`.\n"
)


def _editor_argv(environ: Mapping[str, str]) -> list[str]:
    """``$VISUAL``, then ``$EDITOR`` (split as a shell would, so ``code --wait`` works),
    then the platform's plain editor. On Windows a backslash path is not an escape
    (``posix=False``), and the quotes that leaves around a word are stripped."""
    windows = os.name == "nt"
    for var in ("VISUAL", "EDITOR"):
        try:
            argv = shlex.split(str(environ.get(var, "") or ""), posix=not windows)
        except ValueError:
            argv = []
        if windows:
            argv = [word[1:-1] if len(word) > 1 and word[0] == word[-1] and word[0] in "\"'" else word
                    for word in argv]
        if argv:
            return argv
    return ["notepad"] if windows else ["vi"]


def _run_editor(argv: list[str], path: str) -> int:
    """Run the owner's editor on *path* with this terminal; its exit status."""
    import subprocess  # nosec B404 — the owner's own $VISUAL/$EDITOR argv, never a shell

    return subprocess.run([*argv, path], check=False).returncode  # noqa: S603  # nosec B603


def _editor_failure(exc: OSError) -> str:
    """Why the owner's editor did not start, in the words ``config edit`` and ``journey
    edit`` both print."""
    import errno

    if isinstance(exc, FileNotFoundError):
        return "not found"
    # Windows can report either a bad image (193) or an incompatible machine type (216).
    if isinstance(exc, PermissionError) or exc.errno == errno.ENOEXEC or getattr(exc, "winerror", None) in (193, 216):
        return "not executable"
    return "could not start"


def _edit_private_document(ctx: Context, document: str, *, name: str) -> str | None:
    """Open a private scratch file in the selected editor and read back its edits."""
    import tempfile

    from agents.core.persistence.private_file import private_staging_path

    argv = _editor_argv(ctx.environ)
    # Editors can create swap files and replace the original on save.
    with tempfile.TemporaryDirectory(prefix="nerva-edit-") as directory, private_staging_path(
        Path(directory) / name
    ) as temporary:
        temporary.write_text(document, encoding="utf-8")
        try:
            status = _run_editor(argv, str(temporary))
        except OSError as exc:
            ctx.err.write(f"editor {_plain(argv[0], 80)} {_editor_failure(exc)} — set $VISUAL or $EDITOR "
                          "to one; nothing changed\n")
            return None
        if status != 0:
            ctx.err.write(f"editor exited {status}; nothing changed\n")
            return None
        return temporary.read_text(encoding="utf-8")


def _edit_document(settings: Any) -> tuple[str, dict[str, Mapping[str, Any]]]:
    """The file the editor opens, and by name the rows it may change. A secret, a
    route-only row and an undeclared row are named in a comment, their value never
    written to disk (the file is owner-only and removed, but it still leaves this process)."""
    lines = [_EDIT_HEADER]
    editable: dict[str, Mapping[str, Any]] = {}
    for cat, rows in settings.get_all().items():
        lines.append(f"\n# [{cat}]")
        for row in rows:
            name = f"{cat}.{row['key']}"
            if settings._SPEC.get((cat, row["key"])) is None:
                lines.append(f"# {name}: nothing declares it — read it with `nerva config get {name}`")
            elif (cat, row["key"]) in settings.ROUTE_ONLY:
                lines.append(f"# {name}: changed only in {settings.ROUTE_ONLY[(cat, row['key'])]}")
            elif row.get("managed"):          # G1
                lines.append(f"# {name}: {_managed_note(row).lstrip('; ')} — it cannot be changed here")
            elif _is_secret(row):
                lines.append(f"# {name}: a secret — change it with `nerva config set {name} VALUE`")
            else:
                source = f", {row['source']}" if row.get("source") else ""
                lines.append(f"{name} = {json.dumps(row['value'], ensure_ascii=False)}"
                             f"  ({row.get('kind', '?')}{source})")
                editable[name] = row
    return "\n".join(lines) + "\n", editable


def _parse_edit(text: str) -> tuple[dict[str, Any], list[str]]:
    """``(values by name, rejected lines)`` from the saved file: a value is the JSON at
    the start of what follows ``=``; the rest of the line is the annotation and is ignored."""
    decoder = json.JSONDecoder()
    values: dict[str, Any] = {}
    rejected: list[str] = []
    for number, raw in enumerate(text.splitlines(), 1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        name, sep, rest = line.partition("=")
        name = name.strip()
        if not sep or "." not in name or any(ch.isspace() for ch in name):
            rejected.append(f"line {number}: not `category.key = value`: {_plain(line, 80)}")
            continue
        try:
            value, _end = decoder.raw_decode(rest.strip())
        except ValueError:
            rejected.append(f"line {number}: {name}: the value is not JSON "
                            '(true/false, a number, "text" in quotes, [...] or {...})')
            continue
        if name in values:
            rejected.append(f"line {number}: {name} is named twice")
            continue
        values[name] = value
    return values, rejected


def _config_edit(ns: argparse.Namespace, ctx: Context, settings: Any) -> int:
    """``nerva config edit`` — the declared settings in ``$VISUAL``/``$EDITOR``; only the
    values that differ afterwards are written, each through ``config set``'s checks, and
    every line that cannot be written is named. A failed editor writes nothing."""
    document, editable = _edit_document(settings)
    edited = _edit_private_document(ctx, document, name="nerva-config.conf")
    if edited is None:
        return EXIT_FAILED
    values, rejected = ({}, []) if edited == document else _parse_edit(edited)
    changed: list[str] = []
    for name, value in values.items():
        category, _, key = name.partition(".")
        spec = settings._SPEC.get((category, key))
        if spec is None:
            rejected.append(f"{name}: not a declared setting (see `nerva config list`)")
            continue
        if (category, key) in settings.ROUTE_ONLY:
            rejected.append(f"{name}: changed only in {settings.ROUTE_ONLY[(category, key)]}")
            continue
        if _is_secret({"key": key, "kind": spec.get("kind", "")}):
            rejected.append(f"{name}: a secret — change it with `nerva config set {name} VALUE`")
            continue
        current = editable[name]["value"] if name in editable else spec.get("value")
        if settings._same_value(value, current):
            continue
        errors = settings.validate_category(category, {key: value})
        if errors:
            rejected.append(f"{name}: rejected — {'; '.join(errors)}")
            continue
        refusal = _write_setting(settings, name, category, key, _stamped(category, key, value), ns)
        if refusal:
            rejected.extend(refusal)
            continue
        shown = _shown({"key": key, "kind": spec.get("kind", ""), "value": value}, reveal=False)
        changed.append(f"{name} = {json.dumps(shown, ensure_ascii=False)}  ({_when_applied(category, key, spec, value)})")
    for line in changed:
        ctx.say(line)
    for line in rejected:
        ctx.err.write(line + "\n")
    if not changed and not rejected:
        ctx.say("nothing changed")
        return EXIT_OK
    ctx.say(f"{len(changed)} setting(s) changed")
    if rejected:
        ctx.err.write(f"{len(rejected)} line(s) rejected — "
                      + ("the rest was written\n" if changed else "nothing written\n"))
        return EXIT_FAILED
    return EXIT_OK


def _config_path(ns: argparse.Namespace, ctx: Context, settings: Any) -> int:
    """``nerva config path`` — where the data lives: the profile, its data root (as
    ``nerva backup`` resolves it) and the settings store the offline verbs read and
    write, with a row count read without touching it (no init, no seeding)."""
    from agents.core.paths import data_root, profile_name

    try:
        root = data_root(ctx.environ)
    except RuntimeError as exc:         # a refused JARVIS_PROFILE
        ctx.err.write(f"{exc}\n")
        return EXIT_USAGE
    store = Path(settings.DB_PATH)
    present = store.exists()
    count: int | None = None
    if present:
        try:
            conn = sqlite3.connect(store.resolve().as_uri() + "?mode=ro", uri=True, timeout=5)
            try:
                count = int(conn.execute("SELECT COUNT(*) FROM settings").fetchone()[0])
            finally:
                conn.close()
        except sqlite3.Error:
            count = None
    profile = profile_name(ctx.environ) or "default"
    if ns.json:
        ctx.dump({"profile": profile, "data_root": str(root), "settings_db": str(store),
                  "settings_db_present": present, "settings_count": count})
        return EXIT_OK
    if not present:
        state = "not created yet — the hub seeds it at first start, or `nerva config migrate`"
    elif count is None:
        state = "present, not readable as a settings store"
    else:
        state = f"present, {count} settings"
    ctx.say(f"{'profile:':<14}{profile}")
    ctx.say(f"{'data root:':<14}{root}")
    ctx.say(f"{'settings db:':<14}{store}  ({state})")
    return EXIT_OK


def _config_env_path(ns: argparse.Namespace, ctx: Context) -> int:
    """``nerva config env-path`` — the ``.env`` files the hub's load reads, in its order
    (the repo's, then the data home's; a profile reads only its own, H689b), the example
    they start from and the secret store. Names and presence only: a value is never read."""
    from agents.core import env_provenance as ep
    from agents.core.env_config import dotenv_disabled
    from agents.core.paths import app_root, data_root, profile_name, user_home

    environ = ctx.environ
    try:
        profile_env = ep.profile_env_file(environ)
        root = data_root(environ)
    except RuntimeError as exc:         # a refused JARVIS_PROFILE
        ctx.err.write(f"{exc}\n")
        return EXIT_USAGE
    profile = profile_name(environ)
    home = user_home(environ)
    home_env = home / ".env" if home is not None else None
    files: list[dict[str, Any]] = []
    if profile_env is not None:
        files.append({"layer": "profile_env", "label": "profile .env", "path": str(profile_env),
                      "present": profile_env.exists(), "read": True,
                      "note": "the only .env a profile's hub reads"})
    shared_note = ep.PROFILE_NOT_READ if profile else None
    files.append({"layer": ep.REPO_ENV, "label": "repo .env", "path": str(ep.REPO_ENV_FILE),
                  "present": ep.REPO_ENV_FILE.exists(), "read": not profile, "note": shared_note})
    files.append({"layer": ep.USER_ENV, "label": "data-home .env",
                  "path": str(home_env) if home_env is not None else None,
                  "present": bool(home_env is not None and home_env.exists()),
                  "read": not profile and home_env is not None,
                  "note": shared_note or (None if home_env is not None else
                                          "no JARVIS_USER_HOME; the packaged app uses ~/Documents/Nerva/.env")})
    # G1 — the administrator's managed .env, applied last, over every file above
    from agents.core import managed_scope

    managed_root = managed_scope.managed_dir(environ)[0]
    if managed_root is not None:
        files.append({"layer": ep.MANAGED, "label": "managed .env", "path": str(managed_root / managed_scope.ENV_FILE),
                      "present": (managed_root / managed_scope.ENV_FILE).exists(), "read": True,
                      "note": "pinned by your administrator, applied last over every other layer"})
    example = app_root() / ".env.example"
    store = root / "security" / "secrets.enc"
    disabled = bool(dotenv_disabled(environ))
    if ns.json:
        ctx.dump({"profile": profile or "default", "files": files, "example": str(example),
                  "secret_store": {"path": str(store), "present": store.exists()},
                  "dotenv_disabled": disabled})
        return EXIT_OK
    for entry in files:
        line = f"{entry['label'] + ':':<17}{entry['path'] or 'none'}"
        if entry["path"]:
            line += f"  ({'present' if entry['present'] else 'absent'})"
        if entry["note"]:
            line += f"  — {entry['note']}"
        ctx.say(line)
    ctx.say(f"{'.env.example:':<17}{example}" + ("" if example.exists() else "  (absent)"))
    ctx.say(f"{'secret store:':<17}{store}  ({'present' if store.exists() else 'absent'})"
            "  — `nerva secrets` reads it")
    if disabled:
        ctx.say("PYTHON_DOTENV_DISABLED is set: no .env file is loaded")
    ctx.say("values are never printed here; `nerva doctor` names which keys each file sets")
    return EXIT_OK


def _describe_change(change: Any, settings: Any) -> str:
    category, _, key = change.setting.partition(".")
    kind = str((settings._SPEC.get((category, key)) or {}).get("kind", ""))
    after = json.dumps(_shown({"key": key, "kind": kind, "value": change.after}, reveal=False), ensure_ascii=False)
    if change.kind == "seed":
        return f"seed     {change.setting} = {after}   ({change.why})"
    if change.kind == "kept":
        return f"kept     {change.setting}   ({change.why})"
    if change.kind in ("rename", "reshape", "retire", "entries"):     # H258: names only, never a value
        return f"{change.kind:<8} {change.setting}   ({change.why})"
    if change.kind == "refused":
        return f"refused  {change.why}"
    before = json.dumps(_shown({"key": key, "kind": kind, "value": change.before}, reveal=False), ensure_ascii=False)
    return f"{change.kind:<8} {change.setting}: {before} → {after}   ({change.why})"


def _config_migrate(ns: argparse.Namespace, ctx: Context, settings: Any) -> int:
    """``nerva config migrate`` — what this build writes into an existing store (a seed
    for each new setting, a changed shipped default, a retired model id's replacement),
    listed one per line; ``--dry-run`` lists it and writes nothing. A boot does the same
    seeding silently; this is the same work read first, plus the retired-model rewrite on
    every model setting (agents/core/settings_migrate.py)."""
    from agents.core import managed_scope, settings_migrate

    if not ns.dry_run:
        try:            # G1 — managed mode, or an unreadable managed file: nothing is written
            managed_scope.check_writable()
        except managed_scope.ManagedRefused as exc:
            ctx.err.write(f"config migrate: {exc}\n")
            return EXIT_FAILED
    store = Path(settings.DB_PATH)
    try:
        return _config_migrate_run(ns, ctx, settings, settings_migrate, store)
    except sqlite3.OperationalError as exc:
        ctx.err.write(f"{store}: {_busy(exc)}\n")
        return EXIT_FAILED
    except sqlite3.Error as exc:
        ctx.err.write(f"{store} could not be read as a settings store: {exc}\n")
        return EXIT_UNAVAILABLE


def _config_migrate_run(ns: argparse.Namespace, ctx: Context, settings: Any, settings_migrate: Any,
                        store: Path) -> int:
    changes = settings_migrate.plan()
    if changes is None:
        total = len(settings._SPEC)
        if ns.dry_run:
            if ns.json:
                ctx.dump({"dry_run": True, "changes": [], "store": str(store), "would_create": total})
            else:
                ctx.say(f"no settings store at {store}: migrate would create it with all {total} declared "
                        "settings (a hub's first start does the same)")
            return EXIT_OK
        count = settings_migrate.create()
        if ns.json:
            ctx.dump({"dry_run": False, "changes": [], "store": str(store), "created": count})
        else:
            ctx.say(f"created {store} with {count} declared settings")
        return EXIT_OK
    kept = [c for c in changes if c.kind == "kept"]
    refused = [c for c in changes if c.kind == "refused"]
    planned = [c for c in changes if c.kind not in ("kept", "refused")]
    # review M5: a refused store is never written, not even its seeds
    done = planned if ns.dry_run or refused else settings_migrate.apply(changes)
    if done and not ns.dry_run:
        _audit_migration(done)
    if ns.json:
        doc: dict[str, Any] = {"dry_run": bool(ns.dry_run), "changes": [c.to_dict() for c in done],
                               "store": str(store)}
        if kept:
            doc["kept"] = [c.to_dict() for c in kept]
        if refused:
            doc["refused"] = refused[0].why
        ctx.dump(doc)
        return EXIT_FAILED if refused else EXIT_OK
    for change in [*done, *kept, *refused]:
        ctx.say("  " + _describe_change(change, settings))
    if refused:
        ctx.err.write("config migrate: the settings store was not migrated (see above)\n")
        return EXIT_FAILED
    if not ns.dry_run:
        for line in _migration_report_lines(settings):
            ctx.say(line)
    if not done:
        ctx.say(f"nothing to migrate: {store} holds every setting of this build")
    elif ns.dry_run:
        ctx.say(f"{len(done)} change(s) would be made — rerun without --dry-run to apply them")
    else:
        ctx.say(f"{len(done)} change(s) applied; a running hub picks them up within 30 s")
    return EXIT_OK


def _payload(raw: str | None) -> dict[str, Any]:
    if not raw:
        return {}
    value = json.loads(raw)
    if not isinstance(value, dict):
        raise ValueError("--payload must be a JSON object")
    return value


def cmd_tools(ns: argparse.Namespace, ctx: Context) -> int:
    """The tool loop's recent trail — the surface the 5a fence writes to.

    Every event the runtime emits used to be discarded (no sink was ever passed), so
    "the model read a page and the turn was tainted" left no trace anywhere the owner
    could look. This is that trace: bounded, in memory, tool names and reasons only.
    """
    client = ctx.client()
    # argparse already supplies the default, so `or 20` would only ever swallow an
    # explicit `-n 0` and quietly ask for twenty instead of the one the bound implies.
    limit = max(1, min(int(ns.lines or 0), 500))
    reply = client.get(f"/api/admin/tool-events?limit={limit}") or {}
    if ns.json:
        ctx.dump(reply)
        return EXIT_OK
    events = reply.get("events") or []
    if ns.agent:
        events = [e for e in events if e.get("agent_id") == ns.agent]
    if ns.untrusted:
        events = [e for e in events if e.get("event") == "tool_result_untrusted"]
    if not events:
        ctx.say("no tool events yet — the tool loop is off, or nothing has used it")
        return EXIT_OK
    for event in events:
        line = (f"{str(event.get('at', ''))[11:19]}  {event.get('agent_id', '?'):10s}  "
                f"{str(event.get('event', '?')):24s}  {event.get('tool', '')}")
        status = event.get("status")
        if status and status not in ("ok", "requested", "running"):
            line += f"  [{status}]"
        reasons = event.get("reasons")
        if reasons:
            line += f"  reasons={','.join(str(r) for r in reasons)}"
        ctx.say(line)
    counts = reply.get("counts") or {}
    fenced = counts.get("tool_result_untrusted", 0)
    ctx.say(f"{len(events)} shown — since boot: {sum(counts.values())} events, "
            f"{fenced} fenced as untrusted")
    return EXIT_OK


#: `nerva inspect --as` — the inspector's views (agents/core/inspector.py VIEWS, same order).
INSPECT_VIEWS = ("owner", "guest", "inbound-owner", "group-owner", "inbound", "internal")
#: `nerva inspect --section` → the payload's section.
INSPECT_SECTIONS = {"status": "status", "tools": "tools", "skills": "skills", "mcp": "mcp",
                    "prompt": "system_prompt"}


def cmd_inspect(ns: argparse.Namespace, ctx: Context) -> int:
    """H227 — what an agent can do right now, as the chosen principal sees it.

    One read of GET /api/admin/inspector — the payload the HUD's Inspector panel reads —
    rendered section by section; ``--json`` prints it as it came.
    """
    from urllib.parse import urlencode

    view = ns.view
    if view is None and (ns.channel is not None or ns.session is None):
        view = ns.view = "owner"
    if ns.channel is not None:
        # H030 — the look binds the named channel: `<view>@<channel>`, checked here first.
        from agents.core.inspector import CHANNEL_SEPARATOR, CHANNEL_VIEWS, known_view

        view = f"{ns.view}{CHANNEL_SEPARATOR}{ns.channel}"
        if ns.view not in CHANNEL_VIEWS:
            ctx.err.write(f"--channel needs a human in the turn: --as {' | '.join(CHANNEL_VIEWS)}\n")
            return EXIT_USAGE
        if not known_view(view):
            ctx.err.write(f"--channel {_plain(ns.channel, 40)!r}: no turn is bound with that channel "
                          "name (lower case, at most 32 characters, not 'unknown')\n")
            return EXIT_USAGE
    query = [("agent", ns.agent), *([("view", view)] if view is not None else [])]
    if ns.section:
        query.append(("section", INSPECT_SECTIONS[ns.section]))
    if ns.session is not None:
        query.append(("session", ns.session))
    try:
        reply = ctx.client().get(f"/api/admin/inspector?{urlencode(query)}") or {}
    except HubError as exc:
        if ns.session is None or exc.status not in {400, 404, 409, 422} or exc.reason == "unknown_agent":
            raise
        ctx.err.write(f"--session {_plain(ns.session, 80)!r}: {_no_session(exc)}\n")
        return EXIT_USAGE if exc.status in {400, 422} else EXIT_FAILED
    if ns.json:
        ctx.dump(reply)
        return EXIT_OK
    only = INSPECT_SECTIONS[ns.section] if ns.section else None
    for line in render_inspector(reply, only=only):
        ctx.say(_answer_text(line))              # an MCP server and a skill name their own tools and rows
    return EXIT_OK


def _no_session(exc: HubError) -> str:
    """Why a conversation could not be looked at, in words."""
    return {"session_not_found": "no saved conversation has that id or title",
            "ambiguous_selector": "more than one conversation matches; give more of its id",
            "session_unavailable": "no message can go on in it now; if an editor opened it, open it there first",
            }.get(exc.reason, f"it cannot be looked at ({_plain(exc.reason, 80)})")


def inspector_summary(payload: Mapping[str, Any]) -> list[str]:
    """One line for each part of the answer: the panel of `/inspect` in a terminal chat."""
    shown = {**payload, "system_prompt": {**(payload.get("system_prompt") or {}), "system": "", "turn": ""}}
    lines = render_inspector(shown)
    end = lines.index("--- system ---") if "--- system ---" in lines else len(lines)
    return [line for line in lines[:end] if not line.startswith("  ")]


def _held_elsewhere(status: Mapping[str, Any]) -> str:
    holder = status.get("loaded_on")
    return f" on {holder}" if holder and holder != status.get("backend") else ""


def render_inspector(payload: Mapping[str, Any], *, only: str | None = None) -> list[str]:
    """The inspector payload as text, in the payload's section order (*only*: one section)."""
    if only is not None:
        payload = {k: v for k, v in payload.items() if k in ("agent", "view", "posture", "session", only)}
    lines = [f"{payload.get('agent', '?')} as {payload.get('view', '?')} — posture {payload.get('posture', '?')}"]
    session = payload.get("session")
    if isinstance(session, Mapping):
        lines.append(f"chat     {_plain(session.get('title') or 'no title', 120)} · {_plain(session.get('id'), 128)}")
    status = payload.get("status")
    if isinstance(status, Mapping):
        loaded = status.get("loaded_model")
        lines.append(
            f"status   nerva {status.get('version', '?')} · backend {status.get('backend', 'none')} · "
            f"model {status.get('model') or '?'} · {status.get('model_state', 'unknown')}"
            + (f" ({loaded}{_held_elsewhere(status)})" if loaded else "")
            + f" · context budget {status.get('context_tokens') or '75% of the model window'}"
            + f" · tool loop {'on' if status.get('tool_loop') else 'off'}"
            + (" · SAFE MODE" if status.get("safe_mode") else ""))
        runtime = status.get("runtime")
        if isinstance(runtime, Mapping):   # H076: what the next message would run with
            lines.append(
                f"runtime  {runtime.get('problem') or str(runtime.get('model')) + ' via ' + str(runtime.get('route'))}"
                f" · chosen by {runtime.get('source')} · reasoning {runtime.get('reasoning') or 'default'}"
                f" · personality {runtime.get('personality') or 'none'}"
                + (" · channel instructions" if runtime.get("channel_instructions") else ""))
        context = status.get("context")
        if isinstance(context, Mapping):     # the meter of this conversation, as /context shows it
            lines.append(f"context  could not be measured: {_plain(context['error'], 200)}" if context.get("error") else
                         f"context  about {context.get('used', 0):,} of {context.get('window', 0):,} tokens "
                         f"({context.get('percent', 0)}%) · {context.get('turns') or 0} messages kept, "
                         f"about {context.get('history_tokens', 0):,} tokens of them")
    tools = payload.get("tools")
    if isinstance(tools, Mapping):
        offered = list(tools.get("offered") or [])
        withheld = list(tools.get("withheld") or [])
        head = f"tools    {len(offered)} offered of {tools.get('registry', 0)}"
        if tools.get("offer_tokens"):
            head += f", about {tools['offer_tokens']} tokens"
        if not tools.get("wired", True):
            head += " — the tool runtime is not wired"
        elif tools.get("error"):
            head += " — the offer could not be resolved, so nothing is offered"
        elif not tools.get("loop_enabled"):
            head += " — the tool loop is off: none of these reach the model until llm.tool_loop_enabled is on"
        if tools.get("plan_mode"):
            refused = sum(1 for row in offered if row.get("refused"))
            head += f" — plan mode: {refused} of them are refused until it is left"
        lines.append(head)
        lines.extend(_inspector_channel_lines(tools))
        for row in offered:
            marks = [m for m, on in (("gated", row.get("gated")),
                                     ("untrusted output", row.get("untrusted_output")),
                                     ("refused in plan mode", row.get("refused"))) if on]
            description = str(row.get("description") or "")
            if len(description) > 60:
                description = description[:59] + "…"
            cost = f"{row['tokens']:>5}" if row.get("tokens") else " " * 5
            lines.append(f"  {row.get('name', '?'):22s} {cost} {', '.join(marks):24s} {description}".rstrip())
        if withheld:
            lines.append(f"  withheld ({len(withheld)}): {', '.join(withheld)}")
            lines.extend(_inspector_reason_lines(tools, withheld))
        lines.extend(_inspector_setup_lines(tools))
    skills = payload.get("skills")
    if isinstance(skills, Mapping):
        if not skills.get("in_prompt", True):
            lines.append("skills   none in the prompt (llm.skills_in_prompt is off)")
        else:
            lines.append(f"skills   {skills.get('count', 0)} in the prompt")
        groups = [group for group in skills.get("groups") or [] if isinstance(group, Mapping)]
        for group in groups:                 # the index as the prompt carries it, commandless skills too
            lines.append(f"  {_plain(group.get('category'), 64)}" + (" (names only)" if group.get("names_only") else ""))
            lines += [f"    {_plain(row.get('text'), 600)}" for row in group.get("skills") or [] if isinstance(row, Mapping)]
        for row in [] if groups else skills.get("rows") or []:
            lines.append(f"  {row.get('command', '?'):24s} {row.get('description', '')}".rstrip())
        if skills.get("loaded"):
            lines.append("  read in full by this conversation: " + ", ".join(_plain(name, 64) for name in skills["loaded"]))
    mcp = payload.get("mcp")
    if isinstance(mcp, Mapping):
        servers = list(mcp.get("servers") or [])
        lines.append(f"mcp      {len(servers)} servers, {mcp.get('connected', 0)} connected")
        for row in servers:
            names = ", ".join(row.get("tool_names") or [])
            lines.append(f"  {row.get('name', '?'):16s} {row.get('transport', ''):16s} {row.get('trust', ''):10s} "
                         f"{'connected' if row.get('connected') else 'down':10s} {row.get('tools', 0)} tools"
                         + (f", {row['offered']} offered" if type(row.get("offered")) is int else "")
                         + (f": {names}" if names else "")
                         + (" (only for this conversation)" if row.get("one_conversation") else ""))
    prompt = payload.get("system_prompt")
    if isinstance(prompt, Mapping):
        if prompt.get("withheld"):
            lines.append("prompt   withheld: the secret redactor could not be loaded")
        else:
            if prompt.get("resolved") is True:
                model, route = prompt.get("model"), prompt.get("route")
                if isinstance(model, str) and model and isinstance(route, str) and route:
                    lines.append(f"prompt   resolved for model {model} via {route}")
                else:
                    lines.append("prompt   unresolved: route details incomplete")
            elif prompt.get("resolved") is False:
                reason = "route unavailable" if prompt.get("route_error") == "unavailable" else "route not resolved"
                lines.append(f"prompt   unresolved: base system prompt only ({reason})")
            else:
                lines.append("prompt   legacy preview: route resolution not reported; model-specific prompt additions unverified")
            lines.append("prompt   fixed empty user message; active history, user input and tool schemas omitted; cached runtime facts may differ")
            size = f"prompt   {prompt.get('bytes', 0)} bytes, about {prompt.get('tokens', 0)} tokens before any history"
            if prompt.get("truncated"):
                size += f", shown to {prompt.get('cap')}"
            lines += [size, "--- system ---", str(prompt.get("system") or ""),
                      "--- turn (an empty user message) ---", str(prompt.get("turn") or "")]
    return lines


def _inspector_channel_lines(tools: Mapping[str, Any]) -> list[str]:
    """H030 — the channel the look bound and the list it has of its own, if any."""
    channel = tools.get("channel")
    if not isinstance(channel, str) or not channel:
        return []
    if tools.get("channel_list_error"):
        return [f"  channel {channel}: llm.channel_tools cannot be read, so nothing is offered"]
    entries = tools.get("channel_list")
    if isinstance(entries, list):
        listed = ", ".join(str(item) for item in entries) or "(empty: nothing is offered)"
        lines = [f"  channel {channel}: its own list in llm.channel_tools: {listed}"]
        unmatched = tools.get("channel_unmatched")
        if isinstance(unmatched, list) and unmatched:
            lines.append(f"  channel {channel}: no tool registered on this hub matches "
                         f"{', '.join(str(item) for item in unmatched)} (a switch or a backend "
                         "it needs is off, or the toolset does not exist)")
        return lines
    return [f"  channel {channel}: no list of its own in llm.channel_tools, so the posture's offer stands"]


def _inspector_reason_lines(tools: Mapping[str, Any], withheld: list) -> list[str]:
    """H030 — one line per reason: what kept the tools out, and which tools."""
    from agents.core.tool_profiles import withheld_feedback

    reasons = tools.get("reasons")
    if not isinstance(reasons, Mapping) or not reasons:
        if tools.get("reasons_error"):
            return ["    why: the reasons could not be read; the offer above stands"]
        return []
    groups: dict[str, list[str]] = {}
    for name in withheld:
        code = reasons.get(name)
        if isinstance(code, str) and code:
            groups.setdefault(code, []).append(str(name))
    return [f"    {withheld_feedback(code)}: {', '.join(names)}" for code, names in groups.items()]


def _inspector_setup_lines(tools: Mapping[str, Any]) -> list[str]:
    """H030 — offered tools whose backend still needs setting up, one line per note, then
    the MCP servers this turn could use and cannot, one line each."""
    lines = ["  setup: could not be checked; the hub's log has the reason"] if tools.get("setup_error") else []
    setup = tools.get("setup")
    groups: dict[str, list[str]] = {}
    for name, note in (setup.items() if isinstance(setup, Mapping) else ()):
        groups.setdefault(str(note), []).append(str(name))
    lines += [f"  setup: {', '.join(names)} — {note}" for note, names in groups.items()]
    servers = tools.get("setup_servers")
    lines += [f"  setup: MCP server {_plain(name, 64)} — {_plain(note, 400)}"
              for name, note in (servers.items() if isinstance(servers, Mapping) else ())]
    return lines


def _valid_consent_offer(offer: Any) -> bool:
    """Only the bounded HUD offer shape earns reusable CLI guidance."""
    if not isinstance(offer, dict):
        return False
    revision = offer.get("revision")
    count = offer.get("count")
    categories = offer.get("categories")
    return (
        isinstance(revision, str) and re.fullmatch(r"[a-f0-9]{64}", revision) is not None
        and type(count) is int and 1 <= count <= 64
        and offer.get("choices") == ["session", "always", "deny"]
        and isinstance(categories, list) and 1 <= len(categories) <= 64
        and all(isinstance(category, dict)
                and isinstance(category.get("description"), str)
                and 1 <= len(category["description"]) <= 500
                and type(category.get("permanent")) is bool
                for category in categories)
    )


_APPROVAL_MODES = ("auto", "ask", "off")
#: What sets a mode above the global dial (``autonomy.mode.InForce``), as a card names it.
_MODE_SOURCES = {"agent": "agent override", "floor": "hub floor", "managed": "administrator's policy",
                 "room": "room policy", "unreadable": "the stored mode could not be read"}


def _approval_mode_note(shown: Any, asked: Any = None) -> str:
    """H484 — the mode line of one approval card: the mode it was asked under when the hub
    recorded one, else the mode in force now (said as such); "" when the hub sent neither
    (an older hub) or something that is not a mode."""
    if isinstance(asked, Mapping) and asked.get("mode") in _APPROVAL_MODES:
        mode, overall = asked["mode"], asked.get("global")
        source = _MODE_SOURCES.get(str(asked.get("source")))
        where = f"{source}; global {overall}" if source and overall in _APPROVAL_MODES else "global"
        why = "the mode is why it waits" if asked.get("by_mode") is True else "the mode is not why it waits"
        return f"asked under mode {mode} ({where}; {why})"
    if not isinstance(shown, Mapping):
        return ""
    effective, overall = shown.get("effective"), shown.get("global")
    if effective not in _APPROVAL_MODES:
        return ""
    source = _MODE_SOURCES.get(str(shown.get("source")))
    if source and overall in _APPROVAL_MODES:
        return f"mode now {effective} ({source}; global {overall})"
    return f"mode now {effective} (global)"


def _say_looser_overrides(ctx: Context, reply: Any) -> None:
    """H484 — name the agents whose own override lets them ask less than the global mode."""
    looser = reply.get("looser") if isinstance(reply, Mapping) else None
    names = [f"{agent}: {mode}" for agent, mode in sorted(looser.items())
             if mode in _APPROVAL_MODES] if isinstance(looser, Mapping) else []
    if names:
        ctx.say("a per-agent override asks less than the global mode for: " + ", ".join(names))


def _cmd_approvals_mode(ns: argparse.Namespace, ctx: Context) -> int:
    """``nerva approvals mode [auto|ask|off]`` — the dial the HUD and ``/approvals`` set.
    Every position only adds asking; ``off`` is the strictest, never a bypass."""
    from agents.core.autonomy.mode import parse_requested

    if ns.value is None:
        reply = ctx.client().get("/autonomy/policy")
        if ns.json:
            ctx.dump(reply)
            return EXIT_OK
        overall = reply.get("global") if isinstance(reply, Mapping) else None
        if overall not in _APPROVAL_MODES:
            ctx.err.write("the hub did not report an approval mode\n")
            return EXIT_FAILED
        ctx.say(f"approval mode: {overall}")
        agents = reply.get("agents")
        for agent, mode in sorted(agents.items()) if isinstance(agents, Mapping) else ():
            if mode in _APPROVAL_MODES:
                ctx.say(f"  {agent}: {mode}" + ("  (ignored while the global mode is off)"
                                                if overall == "off" else ""))
        floor = reply.get("floor")
        if isinstance(floor, Mapping) and floor.get("mode") in ("ask", "off"):
            ctx.say(f"  never less than {floor['mode']} ({_MODE_SOURCES.get(str(floor.get('source')), 'floor')})")
        rooms = reply.get("rooms")
        for room, mode in sorted(rooms.items()) if isinstance(rooms, Mapping) else ():
            if mode in _APPROVAL_MODES:
                ctx.say(f"  room {_printable(room) or '?'}: at least {mode}")
        _say_looser_overrides(ctx, reply)
        return EXIT_OK
    wanted = parse_requested(ns.value)
    if wanted is None:
        ctx.err.write("mode must be auto|ask|off (manual and smart are read as ask and auto)\n")
        return EXIT_USAGE
    client = ctx.client()
    try:
        reply = client.post("/autonomy/mode", {"mode": wanted})
    except HubError as exc:
        if exc.status != 503:
            raise
        # The hub saved nothing, or saved it but runs another mode: say which is in force.
        try:
            now = client.get("/autonomy/policy")
        except (HubError, HubUnavailable):
            now = None
        live = now.get("global") if isinstance(now, Mapping) else None
        if live not in _APPROVAL_MODES:
            ctx.err.write(f"approval mode {wanted} was not confirmed by the hub\n")
        elif live == wanted:
            ctx.err.write(f"approval mode in force: {live} (the hub did not confirm the write; "
                          "check `nerva approvals mode` again)\n")
        else:
            ctx.err.write(f"approval mode in force: {live}; {wanted} did not take effect\n")
        return EXIT_FAILED
    effective = reply.get("mode") if isinstance(reply, Mapping) else None
    if effective != wanted or reply.get("ok") is not True:
        ctx.err.write(f"approval mode {wanted} did not become effective"
                      + (f"; the hub reports {effective}\n" if effective in _APPROVAL_MODES else "\n"))
        return EXIT_FAILED
    if ns.json:
        ctx.dump(reply)
        return EXIT_OK
    ctx.say(f"approval mode: {effective}")
    _say_looser_overrides(ctx, reply)
    if reply.get("audited") is False:
        ctx.err.write("the change is in effect, but the hub could not record it in the audit log\n")
    return EXIT_OK


def _approval_ref(text: str) -> int | str:
    """A task's number, or a tool card's twelve-character id."""
    if re.fullmatch(r"[0-9a-fA-F]{12}", text):
        return text.lower()
    try:
        return int(text)
    except ValueError:
        raise argparse.ArgumentTypeError(f"not a task number or a tool card id: {text!r}") from None


def _say_tool_card(ctx: Context, card: Mapping[str, Any]) -> None:
    from .chat_prompts import card_safe

    ctx.say(f"{card_safe(card.get('ref', '?'))[:20]}  tier {card_safe(card.get('tier', '?'))[:8]}  "
            f"{card_safe(card.get('tool', '?'))[:80]}  — {card_safe(card.get('title', ''))[:400]}")
    for line in card.get("scope") or []:
        ctx.say(f"    {card_safe(line)}")
    if card.get("scope_partial"):
        ctx.say(f"  not all of it is shown: {card_safe(card['scope_partial'])[:200]}; "
                "the Decision Inbox shows it whole")
    if card.get("review_elsewhere"):
        ctx.say(f"  to approve it, {card_safe(card['review_elsewhere'])[:200]}")
    ctx.say(f"  expires {card_safe(owner_time.shown(card['expires_at']))[:40]}; unanswered, it does not run"
            if card.get("expires_at") else "  no time limit; it does not run until you answer")


def _decide_tool_card(ns: argparse.Namespace, ctx: Context, reason: str | None, payload: Any) -> int:
    if payload:
        ctx.err.write("a tool card takes no --payload: approve or reject it as it is\n")
        return EXIT_USAGE
    body: dict[str, Any] = {"approved": ns.action == "accept"}
    if reason is not None:
        body["reason"] = reason
    reply = ctx.client().post(f"/api/actions/{ns.task_id}/decide", body)
    if ns.json:
        ctx.dump(reply)
    status = ((reply or {}).get("action") or {}).get("status") if isinstance(reply, Mapping) else None
    if status != ("approved" if ns.action == "accept" else "rejected"):
        # The first answer stands: an expired or already answered card is not decided again.
        ctx.err.write(f"{ns.task_id} was not {ns.action}ed: it is {status or 'unknown'}\n")
        return EXIT_FAILED
    if not ns.json:
        ctx.say(f"{ns.task_id} {ns.action}ed → {status}")
    return EXIT_OK


_COMMAND_RULES = "/api/permissions/command-rules"


def _rule_place(item: Mapping[str, Any]) -> str:
    from .chat_prompts import card_safe

    where = card_safe(item.get("folder")) or "its default folder"
    return f"for {card_safe(item.get('agent'))} on {card_safe(item.get('target'))}, in {where}"


def _file_command_rule(ctx: Context, item: Mapping[str, Any]) -> tuple[int, dict[str, Any]]:
    """Ask the hub to file one card. ``(exit code, reply)``; the refusal is said here."""
    from .chat_prompts import card_safe

    try:
        reply = ctx.client().post(_COMMAND_RULES, {
            name: str(item.get(name) or "") for name in ("pattern", "target", "agent", "folder")})
    except HubError as exc:
        if exc.status != 409:
            raise
        said = card_safe(exc.message) or "refused by the hub"
        ctx.err.write(f"not asked for: {card_safe(item.get('pattern'))}: {said}\n")
        return EXIT_FAILED, {"ok": False, "pattern": item.get("pattern"), "message": said}
    task_id = reply.get("task_id") if isinstance(reply, Mapping) else None
    if type(task_id) is not int:
        ctx.err.write("the hub did not say which card it filed; look at `nerva approvals list`\n")
        return EXIT_FAILED, {"ok": False, "pattern": item.get("pattern")}
    return EXIT_OK, dict(reply)


def _say_filed_rule(ctx: Context, reply: Mapping[str, Any]) -> None:
    from .chat_prompts import card_safe

    ctx.say(f"#{reply['task_id']}  {card_safe(reply.get('title'))}")
    ctx.say(f"  Waiting for you. Until you accept it, the command asks: nerva approvals accept {reply['task_id']}")


def _cmd_approvals_suggest(ns: argparse.Namespace, ctx: Context) -> int:
    from .chat_prompts import card_safe

    reply = ctx.client().get(_COMMAND_RULES)
    found = reply.get("suggestions") if isinstance(reply, Mapping) else None
    if not isinstance(found, Mapping) or not isinstance(found.get("items"), list):
        ctx.err.write("the hub did not report any suggestions\n")
        return EXIT_FAILED
    items = [item for item in found["items"] if isinstance(item, Mapping)]
    if ns.apply is not None:
        numbers = [int(part) for part in ns.apply.split(",") if part.strip().isdecimal()]
        if (not numbers or len(numbers) != len(ns.apply.split(","))
                or not all(1 <= number <= len(items) for number in numbers)):
            ctx.err.write(f"--apply takes numbers from the list, 1 to {len(items)}, separated by commas\n" if items
                          else "there is nothing to apply: no rule is suggested now\n")
            return EXIT_USAGE
        done = [_file_command_rule(ctx, items[number - 1]) for number in dict.fromkeys(numbers)]
        if ns.json:
            ctx.dump({"filed": [said for _code, said in done]})
        else:
            for code, said in done:
                if code == EXIT_OK:
                    _say_filed_rule(ctx, said)
        return max(code for code, _said in done)
    if ns.json:
        ctx.dump(found)
        return EXIT_OK
    if found.get("audited") is not True:
        ctx.err.write("the audit log is missing or does not verify, so nothing is suggested from it\n")
        return EXIT_FAILED
    if not items:
        ctx.say("no command rule is suggested: no safe terminal command was approved often enough")
        return EXIT_OK
    for number, item in enumerate(items, start=1):
        ctx.say(f"{number}. {card_safe(item.get('pattern'))}  (you approved it {item.get('times')} times)")
        ctx.say(f"   {_rule_place(item)}")
        for example in item.get("examples") or []:
            ctx.say(f"   e.g. {card_safe(example)[:200]}")
    ctx.say("Nothing has changed. `nerva approvals suggest --apply 1` files a card for number 1; "
            "it takes effect when you accept the card.")
    return EXIT_OK


def _cmd_approvals_rules(ns: argparse.Namespace, ctx: Context) -> int:
    from .chat_prompts import card_safe

    reply = ctx.client().get(_COMMAND_RULES)
    rules, waiting = (reply.get("rules"), reply.get("waiting")) if isinstance(reply, Mapping) else (None, None)
    if not isinstance(rules, list) or not isinstance(waiting, list):
        ctx.err.write("the hub did not report its command rules\n")
        return EXIT_FAILED
    if ns.action == "revoke":
        named = [rule for rule in rules if len(ns.rule_id) >= 4 and str(rule.get("id", "")).startswith(ns.rule_id)]
        if len(named) != 1:
            ctx.err.write("more than one rule starts with that; give more of it\n" if named else
                          "no rule in force has that id; see `nerva approvals rules`\n")
            return EXIT_USAGE
        ended = ctx.client().post(f"/api/permissions/{named[0]['id']}/revoke", {})
        if ns.json:
            ctx.dump(ended)
        else:
            ctx.say(f"ended: {card_safe(named[0].get('pattern'))}. It asks again from now on.")
        return EXIT_OK
    if ns.json:
        ctx.dump({"rules": rules, "waiting": waiting})
        return EXIT_OK
    if not rules and not waiting:
        ctx.say("no command rules: every terminal command asks")
    for rule in rules:
        ctx.say(f"{card_safe(rule.get('id'))[:8]}  {card_safe(rule.get('pattern'))}")
        ctx.say(f"  runs without asking {_rule_place(rule)}")
        if rule.get("paused"):
            ctx.say(f"  not used now, so it asks: {card_safe(rule['paused'])}")
    for card in waiting:
        ctx.say(f"#{card.get('task_id')}  {card_safe(card.get('pattern'))}")
        ctx.say(f"  {card_safe(card.get('status'))}, not in force: {_rule_place(card)}")
    return EXIT_OK


def _cmd_approvals_test(ns: argparse.Namespace, ctx: Context) -> int:
    """H020: `kernel explain` for the request a chat would file, and the command rules beside it."""
    from agents.core.autonomy.command_rules import (
        CommandRuleRefused,
        alike_words,
        plain_words,
        rule_for,
        rules_covering,
    )

    from .chat_prompts import card_safe

    result = explain_action("toolrpc.terminal_run", environ=ctx.environ, payload={
        "tool": "terminal_run", "args": {"command": ns.command}})
    rules, unread, pattern, never = None, "", None, ""
    if result["floor_refusal"] is None:
        try:
            reply = ctx.client().get(_COMMAND_RULES)
            listed = reply.get("rules") if isinstance(reply, Mapping) else None
            if isinstance(listed, list):
                rules = [dict(rule) for rule in rules_covering(
                    (rule for rule in listed if isinstance(rule, Mapping)), ns.command)]
            else:
                unread = "the hub did not report them"
        except HubUnavailable:
            unread = "the hub is not reachable"
        except HubError as exc:
            unread = f"HTTP {exc.status}"
    try:
        if result["floor_refusal"] is not None:
            never = "It is refused whoever approves it."
        else:
            pattern = rule_for(ns.command)
    except CommandRuleRefused as exc:
        never = str(exc)
    if ns.json:
        ctx.dump({**result, "rules": rules, "rules_unread": unread or None, "rule_to_ask_for": pattern,
                  "no_rule": never or None})
        return EXIT_OK
    ctx.say("approvals test: " + _plain(ns.command, width=len(ns.command)))
    _say_gates(ctx, result)
    ctx.say(f"  → {result['verdict']}")
    for rule in rules or []:
        ctx.say(f"  rule {card_safe(rule.get('id'))[:8]}: {card_safe(rule.get('pattern'))}")
        ctx.say(f"    not used now, so it asks: {card_safe(rule['paused'])}" if rule.get("paused") else
                "    it runs without asking, when your own message started a clean chat, "
                f"{_rule_place(rule)}; anywhere else it waits")
    if unread:
        ctx.say(f"  the rules in force were not read: {unread}")
    if never:
        ctx.say(f"  no rule can cover it: {never}")
    elif not rules:
        if rules is not None:
            ctx.say("  no command rule in force covers it")
        ctx.say(f"  to stop asking for commands like it: nerva approvals allow {shlex.quote(pattern)}")
        if alike_words(ns.command) != plain_words(ns.command):
            ctx.say("    a rule covers the program by its name only: with a path in front the command still asks")
    ctx.say("  (nothing was run, filed or kept; the gates come from this computer's data folder, "
            "the rules from the running hub)")
    return EXIT_OK


def _secret_reader(ctx: Context) -> Callable[[str], str]:
    if ctx.secret_reader is not None:
        return ctx.secret_reader
    import getpass

    return lambda prompt: getpass.getpass(prompt, stream=ctx.err)


def _offer_sudo_password(ctx: Context, task_id: int) -> None:
    """H226: the `sudo` password for the waiting command *task_id*, when it is one."""
    from .chat_prompts import give_sudo_password

    try:
        listed = ctx.client().get("/autonomy/approvals?kind=toolrpc.terminal_run&postponed=true")
    except HubError:
        return                                   # the decision itself says what is wrong
    cards = listed.get("pending") if isinstance(listed, Mapping) else None
    if any(isinstance(card, Mapping) and card.get("id") == task_id and card.get("sudo_password") is True
           for card in cards or []):
        give_sudo_password(ctx, ctx.client(), task_id, _secret_reader(ctx))


def cmd_approvals(ns: argparse.Namespace, ctx: Context) -> int:
    if ns.action == "test":
        return _cmd_approvals_test(ns, ctx)
    if ns.action == "mode":
        return _cmd_approvals_mode(ns, ctx)
    if ns.action == "suggest":
        return _cmd_approvals_suggest(ns, ctx)
    if ns.action in {"rules", "revoke"}:
        return _cmd_approvals_rules(ns, ctx)
    if ns.action == "allow":
        code, reply = _file_command_rule(ctx, vars(ns))
        if ns.json:
            ctx.dump(reply)
        elif code == EXIT_OK:
            _say_filed_rule(ctx, reply)
        return code
    if ns.action == "list":
        reply = ctx.client().get("/autonomy/approvals")
        if ns.json:
            ctx.dump(reply)
            return EXIT_OK
        pending = (reply or {}).get("pending") or []
        cards = [card for card in (reply or {}).get("tool_cards") or [] if isinstance(card, Mapping)]
        if not pending and not cards:
            ctx.say("no pending approvals")
            return EXIT_OK
        from agents.core.autonomy.file_undo import undo_label

        from .chat_prompts import (
            agent_lines,
            browser_lines,
            card_safe,
            code_lines,
            hook_lines,
            media_lines,
            message_lines,
            place_lines,
            privacy_lines,
            risk_lines,
            script_lines,
            undo_lines,
        )

        for task in pending:
            flag = undo_label(task, "reversible", "IRREVERSIBLE")
            # G4 review M3: hub and model text without bidi or zero-width marks, so a
            # title cannot reorder or hide what sits beside the accept command.
            ctx.say(
                f"#{card_safe(task.get('id', '?'))[:20]}  tier {card_safe(task.get('risk_tier', '?'))[:8]}  "
                f"{flag:12s}  {card_safe(task.get('kind', '?'))[:80]}  — {card_safe(task.get('title', ''))[:400]}"
            )
            for line in (*undo_lines(task), *risk_lines(task), *place_lines(task), *message_lines(task), *script_lines(task), *agent_lines(task), *code_lines(task), *browser_lines(task),
                         *hook_lines(task), *media_lines(task), *privacy_lines(task)):
                ctx.say(f"  {line}")
            note = _approval_mode_note(task.get("approval_mode"), task.get("asked_under"))
            if note:
                ctx.say(f"  {note}")
            offer = task.get("consent_offer")
            task_id = task.get("id")
            if _valid_consent_offer(offer) and type(task_id) is int and task_id > 0:
                count = offer["count"]
                ctx.say(f"  reusable offer: {count} matching request{'s' if count != 1 else ''}; "
                        "choices session|always|deny")
                for category in offer["categories"]:
                    scope = "" if category["permanent"] else " (session only)"
                    ctx.say(f"    {category['description']}{scope}")
                ctx.say(f"  nerva approvals consent {task_id} --choice session "
                        f"--revision {offer['revision']}")
        for card in cards:
            _say_tool_card(ctx, card)
        ctx.say(f"{len(pending) + len(cards)} pending — `nerva approvals accept|reject|defer <id>`")
        return EXIT_OK
    if ns.action == "consent":
        if ns.task_id <= 0:
            ctx.err.write("task id must be positive\n")
            return EXIT_USAGE
        if re.fullmatch(r"[a-f0-9]{64}", ns.revision) is None:
            ctx.err.write("revision must be 64 lowercase hex characters\n")
            return EXIT_USAGE
        from agents.core.autonomy.decision_reasons import normalize_reason

        try:
            reason = normalize_reason(ns.reason)
        except ValueError as exc:
            ctx.err.write(f"{exc}\n")
            return EXIT_USAGE
        body: dict[str, Any] = {"choice": ns.choice, "revision": ns.revision}
        if reason is not None:
            body["reason"] = reason
        reply = ctx.client().post(f"/autonomy/tasks/{ns.task_id}/consent", body)
        tasks = reply.get("tasks") if isinstance(reply, dict) else None
        if (not isinstance(reply, dict) or reply.get("ok") is not True
                or not isinstance(tasks, list) or not tasks
                or not all(isinstance(task, dict) and task for task in tasks)):
            ctx.err.write("consent was not confirmed by the hub\n")
            return EXIT_FAILED
        if ns.json:
            ctx.dump(reply)
        else:
            ctx.say(f"#{ns.task_id} consent {ns.choice} → {len(tasks)} matching "
                    f"request{'s' if len(tasks) != 1 else ''} decided")
        return EXIT_OK
    try:
        payload = _payload(ns.payload)
    except ValueError as exc:
        ctx.err.write(f"{exc}\n")
        return EXIT_USAGE
    from agents.core.autonomy.decision_reasons import normalize_reason

    try:
        reason = normalize_reason(ns.reason)
    except ValueError as exc:
        ctx.err.write(f"{exc}\n")
        return EXIT_USAGE
    if isinstance(ns.task_id, str):
        return _decide_tool_card(ns, ctx, reason, payload)
    body: dict[str, Any] = {"action": ns.action}
    if reason is not None:
        body["reason"] = reason
    if payload:
        body["payload"] = payload
    if ns.action == "accept" and not payload and not ns.json and _is_tty(ctx.inp):
        _offer_sudo_password(ctx, ns.task_id)
    reply = ctx.client().post(f"/autonomy/tasks/{ns.task_id}/decision", body)
    if ns.json:
        ctx.dump(reply)
        return EXIT_OK
    task = (reply or {}).get("task") or {}
    ctx.say(f"#{ns.task_id} {ns.action}ed → {task.get('status', 'done')}")
    if (isinstance(task, Mapping) and task.get("kind") == "backup.restore"
            and ns.action in ("accept", "edit") and task.get("status") == "approved"):
        _follow_accepted_restore(ctx, ns.task_id)
    return EXIT_OK


_CURATOR_READS = frozenset({"status", "usage", "list-unmanaged", "list-archived", "ledger", "reports"})
_CURATOR_SHA256 = re.compile(r"[0-9a-f]{64}\Z")


def _curator_label(value: Any) -> str:
    """One bounded CLI line, even if the hub returned an unexpected string."""
    return "".join(char if char.isprintable() else "?" for char in str(value))[:160]


def _curator_id(value: Any) -> bool:
    return (type(value) is str and 1 <= len(value) <= 128
            and value not in {".", ".."} and "/" not in value and "\\" not in value
            and all(char.isprintable() for char in value))


def _curator_preview_lines(action: str, preview: Mapping[str, Any]) -> list[str]:
    """What a pass or an undo would do, for a person: each skill with its reason, then what a
    pass leaves alone."""
    targets = [row for row in preview.get("targets") or [] if isinstance(row, Mapping)]
    if action == "rollback":
        changes = [row for target in targets for row in target.get("changes") or [] if isinstance(row, Mapping)]
        stay = [row for row in preview.get("kept") or [] if isinstance(row, Mapping)]
        return [f"rollback would make {len(changes)} change(s)"] + [
            f"  {_curator_label(row.get('name'))} {_curator_label(row.get('reason'))}" for row in changes] + (
            [f"leaves {len(stay)} alone"] if stay else []) + [
            f"  {_curator_label(row.get('name'))} {_curator_label(row.get('reason'))}" for row in stay[:50]]
    lines = [f"{action} would change {len(targets)} skill(s); a snapshot of the library is taken first"]
    for row in targets:
        verb = "mark stale" if row.get("action") == "stale" else "retire"
        lines.append(f"  {verb}  {_curator_label(row.get('name'))} — {_curator_label(row.get('reason'))}")
    kept = [row for row in preview.get("kept") or [] if isinstance(row, Mapping)]
    if kept:
        lines.append(f"leaves {len(kept)} alone")
        lines += [f"  keep  {_curator_label(row.get('name'))} — {_curator_label(row.get('reason'))}" for row in kept[:50]]
    return lines


def cmd_curator(ns: argparse.Namespace, ctx: Context) -> int:
    """One CLI for the curator's operations and reports; all writes create owner review cards."""
    action = ns.action
    if action in _CURATOR_READS or (action == "rollback" and ns.list):
        view = "backups" if action == "rollback" else action
        filters: dict[str, str] = {}
        for key in ("origin", "sort", "name", "limit"):
            value = getattr(ns, key, None)
            if value is not None:
                if key == "limit" and not 1 <= value <= 200:
                    ctx.err.write("limit must be between 1 and 200\n")
                    return EXIT_USAGE
                if key == "name" and not _curator_id(value):
                    ctx.err.write("skill name must be a bounded identifier\n")
                    return EXIT_USAGE
                filters[key] = str(value)
        path = f"/api/curator/{view}"
        report_id = getattr(ns, "report_id", None)
        if report_id is not None:
            if not _curator_id(report_id):
                ctx.err.write("report ID must be a bounded identifier\n")
                return EXIT_USAGE
            path, filters = f"{path}/{quote(report_id, safe='')}", {}
        if filters:
            path += "?" + urlencode(filters)
        reply = ctx.client().get(path)
        if not isinstance(reply, Mapping):
            ctx.err.write("curator read unavailable: malformed hub reply\n")
            return EXIT_FAILED
        if report_id is not None and not ns.json and isinstance(reply.get("markdown"), str):
            ctx.say("".join(char if char.isprintable() or char == "\n" else "?" for char in reply["markdown"]))
            return EXIT_OK
        ctx.dump(reply)
        return EXIT_OK

    args: dict[str, Any] = {}
    if action in {"pin", "unpin", "archive"}:
        if not _curator_id(ns.name):
            ctx.err.write("skill name must be a bounded identifier\n")
            return EXIT_USAGE
        args["name"] = ns.name
        if action == "archive" and ns.reason is not None:
            if len(ns.reason) > 280 or not all(char.isprintable() for char in ns.reason):
                ctx.err.write("archive reason must be at most 280 printable characters\n")
                return EXIT_USAGE
            args["reason"] = ns.reason
    elif action == "adopt":
        if bool(ns.name) == bool(ns.all_unmanaged) or (ns.name and not _curator_id(ns.name)):
            ctx.err.write("choose one bounded skill name or --all-unmanaged\n")
            return EXIT_USAGE
        args = {"name": ns.name} if ns.name else {"all_unmanaged": True}
    elif action == "restore":
        if not _curator_id(ns.archive_id):
            ctx.err.write("archive ID must be a bounded identifier\n")
            return EXIT_USAGE
        args["archive_id"] = ns.archive_id
    elif action in {"prune", "purge"}:
        if ns.days is not None:
            if not 1 <= ns.days <= 36_500:
                ctx.err.write("days must be between 1 and 36500\n")
                return EXIT_USAGE
            args["days"] = ns.days
        if action == "purge" and ns.archive_ids:
            if (len(ns.archive_ids) > 128 or len(set(ns.archive_ids)) != len(ns.archive_ids)
                    or not all(_curator_id(value) for value in ns.archive_ids)):
                ctx.err.write("archive IDs must be unique bounded identifiers (at most 128)\n")
                return EXIT_USAGE
            args["archive_ids"] = ns.archive_ids
    elif action == "backup":
        if ns.reason is not None:
            if len(ns.reason) > 280 or not all(char.isprintable() for char in ns.reason):
                ctx.err.write("backup reason must be at most 280 printable characters\n")
                return EXIT_USAGE
            args["reason"] = ns.reason
    elif action == "rollback":
        value = ns.ledger_id or ns.backup_id
        if value is not None and not _curator_id(value):
            ctx.err.write("rollback ID must be a bounded identifier\n")
            return EXIT_USAGE
        if value is not None:
            args["ledger_id" if ns.ledger_id else "backup_id"] = value
    elif action == "run" and ns.consolidate:
        args["consolidate"] = True

    reviewed = getattr(ns, "preview_fingerprint", None)
    if reviewed is not None and not _CURATOR_SHA256.fullmatch(reviewed):
        ctx.err.write("preview fingerprint must be 64 lowercase hex characters\n")
        return EXIT_USAGE
    body = {"operation": action, "args": args}
    preview = ctx.client().post("/api/curator/preview", body)
    if not isinstance(preview, Mapping) or preview.get("ok") is not True or preview.get("status") != "preview":
        reason = preview.get("reason", "unavailable") if isinstance(preview, Mapping) else "unavailable"
        ctx.err.write(f"curator preview refused: {_curator_label(reason)}\n")
        return EXIT_FAILED
    fingerprint = preview.get("preview_fingerprint")
    if type(fingerprint) is not str or not _CURATOR_SHA256.fullmatch(fingerprint):
        ctx.err.write("curator preview unavailable: missing fingerprint\n")
        return EXIT_FAILED
    if reviewed is not None and reviewed != fingerprint:
        ctx.err.write("curator preview changed; review the current targets before requesting\n")
        return EXIT_FAILED
    if ns.dry_run:
        if action in {"run", "prune", "rollback"} and not ns.json:
            for line in _curator_preview_lines(action, preview):
                ctx.say(line)
        else:
            ctx.dump(preview)
        return EXIT_OK
    outcome = ctx.client().post("/api/curator/request", {**body, "preview_fingerprint": fingerprint})
    if not isinstance(outcome, Mapping) or outcome.get("ok") is not True or outcome.get("status") != "pending":
        reason = outcome.get("reason", "unavailable") if isinstance(outcome, Mapping) else "unavailable"
        ctx.err.write(f"curator request refused: {_curator_label(reason)}\n")
        return EXIT_FAILED
    if ns.json:
        ctx.dump(outcome)
    else:
        targets = preview.get("targets")
        if action in {"run", "prune", "rollback"}:
            for line in _curator_preview_lines(action, preview):
                ctx.say(line)
        elif isinstance(targets, list):
            labels = [_curator_label(item.get("id", item.get("name", "?")) if isinstance(item, Mapping) else item)
                      for item in targets[:20]]
            ctx.say(f"{action}: reviewed {len(targets)} target(s)" + (f" — {', '.join(labels)}" if labels else ""))
        card_id = outcome.get("card_id", outcome.get("request_id", "?"))
        ctx.say(f"approval pending #{_curator_label(card_id)}; decide it in the owner inbox or `nerva approvals list`")
    return EXIT_OK


#: How long ``nerva approvals accept`` waits for an accepted restore to be staged, and
#: how often it asks (H010 review r6). The hub's loop runs the accept after the reply, on
#: its next tick — so the answer never depends on the stage showing up in this window (r7).
RESTORE_FOLLOW_SECONDS = 8.0
RESTORE_FOLLOW_POLL_SECONDS = 0.5


def _restore_of_task(reply: Any, task_id: int) -> tuple[str, Mapping[str, Any]] | None:
    """What ``GET /api/admin/backup`` says about the restore task ``task_id`` accepted:
    ``("staged", view)``, ``("finished", last_restore)`` or ``("refused", row)``, or None
    when nothing yet."""
    if not isinstance(reply, Mapping):
        return None
    staged = reply.get("pending_restore")
    if isinstance(staged, Mapping) and staged.get("task_id") == task_id:
        return "staged", staged
    last = reply.get("last_restore")
    if (isinstance(last, Mapping) and last.get("task_id") == task_id
            and last.get("status") != "deferred"):
        return "finished", last
    refused = reply.get("refused_restore")
    if isinstance(refused, Mapping) and refused.get("task_id") == task_id:
        return "refused", refused
    return None


def _say_accepted_restore(ctx: Context, reply: Any) -> bool:
    """H010 review r7: say at once how the hub applies the accept — the hub's worker stages
    it only on its next tick (60 s by default), far past the follow window. True when said."""
    if not isinstance(reply, Mapping) or reply.get("restart") not in ("self", "manual"):
        return False                                      # a hub that predates r7
    tick = reply.get("stage_within_seconds")
    when = (f"on its next autonomy tick (within ~{tick} s)"
            if isinstance(tick, int) and not isinstance(tick, bool) else "on its next autonomy tick")
    if reply["restart"] == "manual":
        ctx.say(f"  restore accepted, NOT applied yet: the hub stages it {when}, and nothing "
                f"restarts this hub — restart the hub/service yourself once `nerva backup list` "
                f"shows it staged (it says by when)")
    else:
        ctx.say(f"  restore accepted: the hub stages it {when} and restarts itself to apply it "
                f"(`nerva backup list` shows the outcome)")
    return True


def _follow_accepted_restore(ctx: Context, task_id: int) -> None:
    """H010 review r6/r7: the decision route answers ``approved`` before the hub's loop
    stages the restore. Say right away what happens (NOT applied yet when the hub cannot
    restart itself), then wait a bounded few seconds for the stage, an outcome or a refusal
    and add it — never a restart nobody makes, never a stage that will not come."""
    end = time.monotonic() + RESTORE_FOLLOW_SECONDS
    announced = False
    while True:
        try:
            reply = ctx.client().get("/api/admin/backup")
        except HubUnavailable:
            # The hub went away right after the accept: most likely restarting to apply it.
            ctx.say("  the hub stopped answering (restarting to apply the restore?) — "
                    "`nerva backup list` shows whether it was applied")
            return
        except HubError:
            reply = None
        found = _restore_of_task(reply, task_id)
        if found is None and not announced:
            announced = _say_accepted_restore(ctx, reply)
        if found is not None:
            break
        if time.monotonic() >= end:
            if not announced:
                ctx.say("  the restore is not staged yet — `nerva backup list` shows when it is, "
                        "and whether the hub must be restarted by hand")
            return
        time.sleep(RESTORE_FOLLOW_POLL_SECONDS)
    state, view = found
    if state == "refused":
        ctx.say(f"  restore of {view.get('name')} refused ({view.get('reason')}): it will not "
                f"be applied — request it again with `nerva backup restore`")
    elif state == "finished":
        ctx.say(f"  restore of {view.get('name')}: {view.get('status')}")
    elif view.get("action_needed"):
        # The accept staged the restore but nothing restarts this hub.
        ctx.say(f"  restore of {view.get('name')} staged, NOT applied yet: {view['action_needed']}")
    elif view.get("state") == "expired":
        ctx.say(f"  restore of {view.get('name')} staged but expired: it will not be applied")
    elif view.get("restart") == "self":
        ctx.say(f"  restore of {view.get('name')} staged; the hub restarts itself to apply it "
                f"(`nerva backup list` shows the outcome)")
    else:
        ctx.say(f"  restore of {view.get('name')} staged ({view.get('state')}) — "
                f"`nerva backup list` shows when it is applied")


_CHECKPOINT_NOTICE_CODES = frozenset({
    "checkpoint.complete", "checkpoint.preview", "checkpoint.queued",
    "checkpoint.refused", "checkpoint.unavailable", "checkpoint.partial",
})
_CHECKPOINT_SUCCESS_CODES = frozenset({"checkpoint.complete", "checkpoint.preview"})


def _checkpoint_identifier(value: object) -> bool:
    if type(value) is not str or not 1 <= len(value) <= 64:
        return False
    if re.fullmatch(r"file:[1-9][0-9]*|group:[0-9a-f]{32}", value):
        return True
    return bool(re.fullmatch(r"[1-9][0-9]*", value)) and int(value) <= 500


def _checkpoint_path(value: object) -> bool:
    if (type(value) is not str or not 1 <= len(value) <= 4096
            or value.startswith("/") or "\\" in value
            or re.match(r"^[A-Za-z]:", value)
            or any(ord(ch) < 32 or 127 <= ord(ch) <= 159 for ch in value)):
        return False
    return all(part not in {"", ".", ".."} for part in value.split("/"))


def cmd_checkpoints(ns: argparse.Namespace, ctx: Context) -> int:
    """Forward a fixed owner command; only the hub's checkpoint notice decides success."""
    action = ns.action or "status"
    project = getattr(ns, "project", None)
    if project is not None and (
        not isinstance(project, str) or not project.strip() or len(project) > 4096
        or any(ord(ch) < 32 or 127 <= ord(ch) <= 159 for ch in project)
    ):
        ctx.err.write("project must be nonempty, at most 4096 characters, without controls\n")
        return EXIT_USAGE
    limit = getattr(ns, "limit", None)
    if limit is not None and not 1 <= limit <= 500:
        ctx.err.write("limit must be between 1 and 500\n")
        return EXIT_USAGE
    identifier = getattr(ns, "identifier", None)
    if action in {"diff", "restore"} and not _checkpoint_identifier(identifier):
        ctx.err.write("checkpoint ID must be canonical file/group ID or ordinal 1..500\n")
        return EXIT_USAGE
    paths = getattr(ns, "paths", None) or []
    if len(paths) > 500 or len(set(paths)) != len(paths) or not all(
        _checkpoint_path(path) for path in paths
    ):
        ctx.err.write("paths must be unique canonical relative paths (at most 500)\n")
        return EXIT_USAGE
    if paths and isinstance(identifier, str) and identifier.startswith("file:"):
        ctx.err.write("--path selects group members, not a file checkpoint\n")
        return EXIT_USAGE
    execute = bool(getattr(ns, "execute", False))
    force = bool(getattr(ns, "force", False))
    keep_last = getattr(ns, "keep_last", None)
    max_bytes = getattr(ns, "max_bytes", None)
    if keep_last is not None and not 1 <= keep_last <= 5_000:
        ctx.err.write("keep-last must be between 1 and 5000\n")
        return EXIT_USAGE
    if max_bytes is not None and not 1 <= max_bytes <= 1 << 40:
        ctx.err.write("max-bytes must be between 1 and 1099511627776\n")
        return EXIT_USAGE
    include_orphans = bool(getattr(ns, "include_orphans", False))

    tokens = ["/checkpoints", action]
    if identifier is not None:
        tokens.append(identifier)
    if project is not None:
        tokens.extend(("--project", project))
    if limit is not None:
        tokens.extend(("--limit", str(limit)))
    if keep_last is not None:
        tokens.extend(("--keep-last", str(keep_last)))
    if max_bytes is not None:
        tokens.extend(("--max-bytes", str(max_bytes)))
    if include_orphans:
        tokens.append("--include-orphans")
    for path in paths:
        tokens.extend(("--path", path))
    if action in {"prune", "clear", "clear-legacy", "restore"}:
        tokens.append("--execute" if execute else "--dry-run")
    if force:
        tokens.append("--force")
    command = " ".join(shlex.quote(token) for token in tokens)
    if len(command.partition(" ")[2]) > 2_000:
        ctx.err.write("checkpoint command is too long\n")
        return EXIT_USAGE
    reply = ctx.client().post("/chat", {"message": command})
    if not isinstance(reply, Mapping):
        ctx.err.write("checkpoint result unavailable: malformed hub reply\n")
        return EXIT_FAILED

    pending = reply.get("pending_approvals", [])
    if not isinstance(pending, (list, tuple)):
        ctx.err.write("checkpoint result unavailable: approval IDs unreadable; run `nerva approvals list`\n")
        return EXIT_FAILED
    valid_ids = [value for value in pending if type(value) is int and value > 0]
    if pending:
        ids = ", ".join(f"#{value}" for value in dict.fromkeys(valid_ids))
        malformed = len(valid_ids) != len(pending) or len(set(valid_ids)) != len(valid_ids)
        detail = f" ({ids})" if ids else ""
        suffix = "; approval IDs partly unreadable" if malformed else ""
        ctx.err.write(f"checkpoint request queued for approval{detail}{suffix}; "
                      "run `nerva approvals list`\n")
        return EXIT_FAILED

    notices = reply.get("notices")
    if not isinstance(notices, list):
        ctx.err.write("checkpoint result unavailable: no status notice\n")
        return EXIT_FAILED
    checkpoint_notices = [item for item in notices if isinstance(item, Mapping)
                          and isinstance(item.get("code"), str)
                          and item["code"].startswith("checkpoint.")]
    if len(checkpoint_notices) != 1:
        ctx.err.write("checkpoint result unavailable: missing or ambiguous status notice\n")
        return EXIT_FAILED
    notice = checkpoint_notices[0]
    code = notice["code"]
    raw_text = notice.get("text")
    if (code not in _CHECKPOINT_NOTICE_CODES or not isinstance(raw_text, str)
            or not raw_text.strip() or len(raw_text) > 16_000):
        ctx.err.write("checkpoint result unavailable: malformed status notice\n")
        return EXIT_FAILED
    message = _answer_text(raw_text).strip()
    if not message:
        ctx.err.write("checkpoint result unavailable: empty status notice\n")
        return EXIT_FAILED
    if code in _CHECKPOINT_SUCCESS_CODES:
        _write_answer(ctx, message)
        return EXIT_OK
    ctx.err.write(message + "\n")
    return EXIT_FAILED


#: What an offline in-place restore must be told, typed (the forget route's "FORGET" shape).
_RESTORE_WORD = "RESTORE"


def _backup_row(row: Mapping[str, Any]) -> str:
    tags = [tag for tag, on in (("quick", row.get("quick")), ("nightly", row.get("nightly")), ("encrypted", row.get("encrypted"))) if on]
    return f"  {row['name']}  {row['bytes']:>12,d} B  {row['modified_at']}" + (f"  [{', '.join(tags)}]" if tags else "")


def cmd_backup(ns: argparse.Namespace, ctx: Context) -> int:
    """H010 — back up and restore the install. create/list/verify read the data root the
    hub uses (a DB snapshot is consistent while the hub runs); restore crosses the
    irreversible tier: with a hub running it is a ``backup.restore`` approval card the
    hub applies by restarting itself, and with none running it needs RESTORE typed."""
    from agents.core import backup as bk
    from agents.core.env_alias import normalized
    from agents.core.paths import data_root

    # The hub's keys may live only in its .env; a shell does not have them (H253).
    for problem in bk.load_hub_keys():
        ctx.err.write(f"{problem}\n")
    if ns.action == "restore-clone":
        return _backup_clone(ns, ctx)
    root = data_root(normalized(ctx.environ))      # the profile the client selects, in either spelling
    out = bk.default_backup_dir(root)
    if ns.action == "create":
        try:
            made = bk.create_backup(source_root=str(root), out_dir=str(out), label=ns.label,
                                    encrypt=not ns.plain, quick=ns.quick, environ=normalized(ctx.environ))
        except bk.BackupKeyUnwritable as exc:
            ctx.err.write(f"{exc.strerror}\n")
            return EXIT_FAILED
        except sqlite3.Error as exc:
            ctx.err.write(f"no backup was made: a database could not be copied ({exc})\n")
            return EXIT_FAILED
        if ns.json:
            ctx.dump(made)
        else:
            ctx.say(f"{made['mode']} backup {Path(made['archive']).name}: {made['file_count']} file(s), "
                    f"{len(made['dbs'])} DB(s), {made['bytes']:,d} B"
                    + (" (encrypted)" if made["encrypted"] else ""))
            ctx.say(made["key_note"] or bk.plain_note(root))
            if made["not_included"]:
                ctx.say(made["not_included"])
        return EXIT_OK
    if ns.action == "list":
        payload = {"backups": bk.list_backups(str(out)), "pending_restore": bk.staged_restore_view(root),
                   "last_restore": bk.last_restore(root),
                   "refused_restore": bk.last_refused_restore(root)}
        payload["key_note"] = bk.listing_key_note(payload["backups"])
        if ns.json:
            ctx.dump(payload)
            return EXIT_OK
        if not payload["backups"]:
            ctx.say("no backup has ever been made — `nerva backup create`")
        for row in payload["backups"]:
            ctx.say(_backup_row(row))
        if payload["key_note"]:
            ctx.say(payload["key_note"])
        staged = payload["pending_restore"]
        if staged:
            if staged.get("state") == "deferred":
                note = f"deferred: {staged.get('deferred_reason')}"
            elif staged.get("state") == "expired":
                note = "expired: it is discarded, never applied — stage it again"
            else:
                note = f"applied at the next hub start; expires {owner_time.shown(staged.get('expires_at'))}"
            ctx.say(f"staged restore: {staged['name']} ({note}) — `nerva backup cancel` withdraws it")
            if staged.get("action_needed"):
                ctx.say(f"  ACTION NEEDED: the hub could not restart itself — {staged['action_needed']}")
            if staged.get("runtime_resumed_at"):
                ctx.say(f"  not applied in time: jarvis-runtime resumed at {owner_time.shown(staged['runtime_resumed_at'])} "
                        f"and stops again when the hub applies it")
        if payload["last_restore"]:
            last = payload["last_restore"]
            ctx.say(f"last restore: {last.get('name')} {last.get('status')} at {owner_time.shown(last.get('applied_at'))}")
            for note in (bk.left_out_note(last), bk.made_since_note(last, ctx.out)):
                if note:
                    ctx.say(f"  {note}")
        if payload["refused_restore"]:
            # H010 review r7: an accept the apply refused staged nothing; it must be asked again.
            refused = payload["refused_restore"]
            ctx.say(f"refused restore: {refused.get('name')} ({refused.get('reason')}) at "
                    f"{refused.get('at')} — not applied; `nerva backup restore` asks again")
        return EXIT_OK
    if ns.action == "verify":
        name = ns.name
        if not name:
            listing = bk.list_backups(str(out))
            if not listing:
                ctx.err.write("no backups to verify\n")
                return EXIT_FAILED
            name = listing[0]["name"]
        path = bk.resolve_backup(name, out_dir=str(out))
        if path is None:
            ctx.err.write(f"no such backup: {name}\n")
            return EXIT_FAILED
        try:
            report = bk.verify_backup(str(path))
        except bk.SecretStoreError as exc:
            ctx.err.write(bk.undecryptable_note(path.name, exc) + "; nothing was checked\n")
            return EXIT_FAILED
        except (ValueError, OSError) as exc:   # ArchiveRejected is a ValueError
            ctx.err.write(f"archive rejected: {exc}\n")
            return EXIT_FAILED
        if ns.json:
            ctx.dump(report)
        else:
            ctx.say(f"{path.name}: {'ok' if report['ok'] else 'FAILED'} — {report['file_count']} file(s), "
                    + ", ".join(f"{db} {verdict}" for db, verdict in report["dbs"].items())
                    + (f"; {report['problem']}" if report["problem"] else ""))
            if report["not_included"]:
                ctx.say(report["not_included"])
        return EXIT_OK if report["ok"] else EXIT_FAILED
    if ns.action == "cancel":
        result = bk.cancel_staged_restore(root, cancelled_by="nerva-cli")
        if ns.json:
            ctx.dump(result)
        elif result["ok"]:
            ctx.say(f"cancelled the staged restore of {result['cancelled']}")
        elif result.get("reason") == "applying":
            ctx.err.write("the restore is being applied right now and can no longer be cancelled\n")
        else:
            ctx.err.write("no staged restore to cancel\n")
        return EXIT_OK if result["ok"] else EXIT_FAILED
    return _backup_restore(ns, ctx, bk, root)


def _profile_in_use(ctx: Context, name: str) -> str:
    return (f"not restored: the {name} profile is in use, usually by its hub, and no hub of that "
            f"profile answered the request for an approval. Stop it, then run this again"
            + (". Or correct NERVA_HUB_URL, which is set" if (ctx.environ.get("NERVA_HUB_URL") or "").strip()
               else "") + "\n")


def _not_a_stopped_profile(ctx: Context, name: str, root: Path) -> str | None:
    """Why the named profile at *root*, for which no hub was found, still cannot be taken for a
    stopped one; None when it can. A hub that ends well removes its address record, so without
    the record and with the lock free no hub runs. The lock decides, not the number in it: a
    stopped hub leaves its number, and another program may have it now."""
    from agents.core import install_identity

    if install_identity.hub_lock_taken(root):
        return _profile_in_use(ctx, name)
    record = root / profile_endpoint.FILE
    if os.path.lexists(record):
        return (f"not restored: the address record of the {name} profile leads to no running hub of that "
                f"profile, as after a crash or in a copied folder: {record}\n"
                f"If no hub runs on this profile, delete that file and run this again\n")
    return None


def _backup_clone(ns: argparse.Namespace, ctx: Context) -> int:
    """SW-05 — a copy to try schedules on, made beside the profile it came from."""
    from agents.core import paused_clone

    from .profile_bundles import _rows
    from .profiles import ProfileError, _say_old_paths

    try:
        done = paused_clone.restore(ctx.environ, ns.name, ns.clone)
    except ProfileError as exc:
        ctx.err.write(f"{exc}\n")
        return EXIT_USAGE
    except (OSError, RuntimeError) as exc:
        ctx.err.write(f"no copy was made: {exc}\n")
        return EXIT_FAILED
    if ns.json:
        ctx.dump(done)
        return EXIT_OK
    ctx.say(f"made profile {done['name']} from {done['archive']}: {done['data_root']} ({done['files']} files)")
    _rows(ctx, f'paused, with the reason "{done["reason"]}"', done["paused"])
    _rows(ctx, "left out", done["left_out"])
    _rows(ctx, "pointed into the original's folder, and now into the copy's", done["moved"])
    _rows(ctx, "still there, because the administrator's file sets it for every profile", done["still_there"])
    ctx.say("The rest of the original's folder is as it was: saved model keys, approvals, MCP servers and links to "
            "folders outside it.")
    if done["env_outside"]:
        ctx.say("But the .env of the default profile is not in the copy, because it is not in that folder. Put what a "
                f"job needs from it, such as a model key, in {Path(done['data_root']) / '.env'}. If it sets "
                "JARVIS_SECRET_KEY or JARVIS_AUDIT_KEY, copy those too: without them the copy cannot open its saved "
                "keys or continue its audit log. Leave the channels' keys out.")
    _say_old_paths(ctx, done)
    ctx.say(f"start it with: nerva profile start {done['name']} --port PORT")
    ctx.say(f"then try one job: nerva -p {done['name']} jobs resume ID")
    return EXIT_OK


def _backup_restore(ns: argparse.Namespace, ctx: Context, bk: Any, root: Path) -> int:
    from agents.core.env_alias import normalized
    from agents.core.paths import profile_name

    profile = profile_name(normalized(ctx.environ))
    try:
        reply = ctx.client().post("/api/admin/backup/restore", {"name": ns.name, **({"exact": True} if ns.exact else {})})
    except (HubUnavailable, ProfileHubNotFound) as exc:
        if profile is None and isinstance(exc, ProfileHubNotFound):
            raise                     # -p default, and another profile's hub is at its address
        reply = None
        refused = _not_a_stopped_profile(ctx, profile, root) if profile else None
        if refused:
            ctx.err.write(refused)
            return EXIT_FAILED
    if reply is not None:
        task_id = (reply or {}).get("pending") if isinstance(reply, Mapping) else None
        if type(task_id) is not int:
            ctx.err.write("restore result unavailable: malformed hub reply\n")
            return EXIT_FAILED
        if ns.json:
            ctx.dump(reply)
        if ns.exact and reply.get("exact") is not True:
            ctx.err.write("this hub is older than --exact: the restore it queued keeps the files made since the "
                          f"snapshot. Decline approval #{task_id}, restart the hub and ask again\n")
            return EXIT_FAILED
        if ns.json:
            return EXIT_OK
        queued = (f"{'exact ' if ns.exact else ''}restore of {ns.name} queued at the irreversible tier as approval #{task_id}"
                  + (" (already waiting)" if reply.get("existing") else "")
                  + f". Accept it with `nerva approvals accept {task_id}`: the hub stages it")
        if reply.get("restart") == "self":
            ctx.say(queued + ", restarts itself and restores before any store opens.")
        else:
            # H010 review r5: a hub without a self-restart (raw uvicorn, a Windows service
            # without the NSSM marker), or one too old to say — never promise a restart.
            ttl = bk.stage_ttl_seconds() / 3600.0
            ctx.say(queued + ", but this hub cannot restart itself: after the accept, restart "
                    "the hub/service yourself — the restore is applied at the next `python "
                    "serve.py` (service, nerva.exe) start, before any store opens. The stage "
                    f"expires {ttl:g} h after the accept (`nerva backup list` shows when).")
        return EXIT_OK
    # No hub: nothing holds the DBs open, so the restore can run now — but the approval
    # queue that would ask a human is not running either, so the human is asked here.
    ctx.say_profile()
    tier = f"tier 3 ({_TIER_NAMES[3]})"
    if ns.confirm != _RESTORE_WORD:
        typed = ""
        if _is_tty(ctx.inp):
            ctx.err.write(f"backup.restore is {tier}: it overwrites the live data root at {root}"
                          f"{' and removes every file made since the snapshot' if ns.exact else ''}. "
                          f"Type {_RESTORE_WORD} to continue: ")
            typed = (ctx.inp.readline() or "").strip()
        if typed != _RESTORE_WORD:
            ctx.err.write(f"not restored: backup.restore is {tier} — no hub is running to queue it for "
                          f"approval, so rerun with --confirm {_RESTORE_WORD} to restore in place now\n")
            return EXIT_USAGE
    if profile is None or not root.is_dir():       # without a folder there is no archive in it either
        return _restore_in_place(ns, ctx, bk, root, "python serve.py")
    from agents.core import install_identity

    # Held until the restore is done: a hub that starts meanwhile is refused.
    with ExitStack() as held:
        try:
            held.enter_context(install_identity.exclusive_root(root))
        except install_identity.HubAlreadyRunning:
            ctx.err.write(_profile_in_use(ctx, profile))
            return EXIT_FAILED
        except (OSError, RuntimeError) as exc:
            ctx.err.write(f"not restored: the {profile} profile could not be locked ({exc})\n")
            return EXIT_FAILED
        return _restore_in_place(ns, ctx, bk, root, f"nerva profile start {profile} --port PORT")


def _restore_in_place(ns: argparse.Namespace, ctx: Context, bk: Any, root: Path, start: str) -> int:
    """Restore over *root* now, with no hub on it. *start* is how its hub is started."""
    try:
        staged = bk.stage_restore(ns.name, source_root=str(root), requested_by="nerva-cli", exact=ns.exact)
    except FileNotFoundError:
        ctx.err.write(f"no such backup: {ns.name}\n")
        return EXIT_FAILED
    except bk.SecretStoreError as exc:
        ctx.err.write(bk.undecryptable_note(ns.name, exc) + "; nothing was restored\n")
        return EXIT_FAILED
    if staged.get("reason") == "exact_needs_full":
        ctx.err.write(f"not restored: {staged['problem']}\n")
        return EXIT_FAILED
    if not staged["ok"]:
        ctx.err.write(f"not restored: {staged['name']} failed its restore drill: {staged['problem']}\n")
        return EXIT_FAILED
    result = bk.apply_pending_restore(root) or {}
    if ns.json:
        ctx.dump(result)
    elif result.get("status") == "restored":
        ctx.say(f"restored {result['name']} in place: {result['file_count']} file(s); "
                f"rollback point {result.get('rollback')}"
                + ("" if result.get("ok") else f"; the drill found a problem: {result.get('problem')}"))
        for note in (bk.left_out_note(result), bk.made_since_note(result, ctx.out)):
            if note:
                ctx.say(note)
    elif result.get("status") == "deferred":
        ctx.say(f"staged {staged['name']}, deferred: {result['reason']} — it is applied at the next "
                f"hub start ({start}) once no other process has the data root open, unless "
                f"it expires first ({owner_time.shown(staged.get('expires_at'))}); `nerva backup cancel` withdraws it")
    else:
        ctx.err.write(f"restore of {ns.name} failed ({result.get('reason')}): {result.get('detail', '')}\n")
    return EXIT_OK if result.get("status") in ("restored", "deferred") and result.get("ok", True) else EXIT_FAILED


#: The kinds that carry a shell command: the runner's own, and the request a chat files.
_TERMINAL_KINDS = ("terminal.exec", "toolrpc.terminal_run")


def _terminal_request(kind: str, payload: dict[str, Any]) -> dict[str, Any]:
    """The part of *payload* that names the command: a chat's request keeps it in ``args``."""
    if kind != "toolrpc.terminal_run":
        return payload
    args = payload.get("args")
    return args if isinstance(args, dict) else {} if "args" in payload else payload


def _terminal_floor(payload: Mapping[str, Any]) -> tuple[bool, str | None]:
    """H483 — what the terminal floor does to the command a terminal payload names.

    ``(screened, refusal)``: whether the payload names a ``command`` or an ``argv``, and the
    reason the enforcement path itself returns before any target policy or approval is
    consulted — from the same calls. A command line is screened as
    ``GovernedTargetRunner.run`` screens it for every backend (empty, longer than it
    accepts, then ``hardline_match``); an argv as the ``terminal.exec`` contract and the
    local transport screen it (its shape, then ``hardline_match``). So every spelling the
    floor reads through — a path, a wrapper and its options, an assignment, a ``sh -c``
    payload, quoting, a literal substitution — previews the refusal of the plain command, and a
    spelling the floor does not read previews no refusal, because none is made. Nothing
    here runs the command.
    """
    from agents.core.environments.execution import _MAX_COMMAND_CHARS
    from agents.core.environments.local_transport import LocalHostTransport
    from agents.core.environments.terminal_contract import hardline_match

    screened = "command" in payload or "argv" in payload
    if "command" in payload:
        command = payload["command"]
        if not isinstance(command, str) or not command.strip():
            return screened, "empty_command"
        if len(command) > _MAX_COMMAND_CHARS:
            return screened, "command_too_long"
        rule = hardline_match(command)
        if rule is not None:
            return screened, f"hardline_denied:{rule}"
    if "argv" in payload:
        argv = payload["argv"]
        invalid = LocalHostTransport.validate_argv(argv)
        if invalid is not None:
            return screened, invalid
        rule = hardline_match([str(word) for word in argv])
        if rule is not None:
            return screened, f"hardline_denied:{rule}"
    return screened, None


#: How many of the commands inside one line `kernel explain` and `approvals test` print.
_READINGS = 12


def _normalized(command: Any) -> list[str]:
    """The commands *command* comes down to, as the terminal floor and the approval card read them
    (``command_spellings.read``): quotes, escapes and paths resolved, wrappers and ``sh -c`` opened."""
    from agents.core.environments.command_spellings import Unreadable, read
    from agents.core.environments.terminal_contract import _command_name

    try:
        found = read(command).commands
    except (Unreadable, RecursionError):
        return []
    return list(dict.fromkeys(shlex.join([_command_name(words[0]), *words[1:]]) for words in found))


def explain_action(
    kind: str,
    *,
    title: str = "",
    payload: Mapping[str, Any] | None = None,
    tier: int | None = None,
    environ: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """Replay the kernel's gates for one action, statically, from this box's data root.

    The same functions the hub uses (`autonomy.dry_run.preview_task`, the policy's tier
    classification, the mediation registry, the e-stop sentinel), without executing
    anything. What it cannot see: the running hub's live state — per-agent modes, money
    spent today, capability tokens — so the verdict is the *floor*, never a promise.

    For ``terminal.exec``, and for ``toolrpc.terminal_run`` as a chat files it, the command
    in the payload (``command`` text or an ``argv`` list) crosses the terminal floor first, as it does in the runner, ahead of its target
    policy and approval (H483), so a command refused whoever approves it previews DENY in
    every spelling the floor reads. That refusal is reported ahead of an engaged e-stop:
    both are DENY, and the floor's outlasts the e-stop's. What the approval card will say
    about the command (H481) is in ``command_risk``; it names the risk and decides nothing.
    """
    from agents.core import estop
    from agents.core.autonomy.dry_run import preview_task
    from agents.core.autonomy.policy import AutonomyPolicy
    from agents.core.autonomy.terminal_risk import classify as command_risk
    from agents.core.kernel.registry import classify

    task: dict[str, Any] = {"kind": kind, "title": title, "payload": dict(payload or {})}
    terminal = kind in _TERMINAL_KINDS
    request = _terminal_request(kind, task["payload"]) if terminal else {}
    screened, floor_refusal = _terminal_floor(request) if terminal else (False, None)
    risk = None
    if screened and (floor_refusal is None or floor_refusal.startswith("hardline_denied:")):
        risk = command_risk(request["command"] if "command" in request else request["argv"])
    if tier is not None:
        task["risk_tier"] = tier
    policy = AutonomyPolicy()
    classified = int(policy.classify({**task, **task["payload"]}))
    preview = preview_task({**task, "risk_tier": tier if tier is not None else classified})
    # A chat's tool request goes through the ToolRPC broker, whatever tool it names.
    mediation = classify("tool.rpc" if kind == "toolrpc.terminal_run" else kind)
    estop_state = estop.get_state()
    from agents.core.autonomy.mode import read_dial, resolve_dial

    # H484: the stored value as the policy reads it (unknown → ask, boolean False → off),
    # raised to the hub's and the administrator's floor.
    mode = resolve_dial(read_dial()).overall
    # The policy's modes: "auto" — per-tier outcomes; "ask" — anything with a side effect
    # waits (pure reads still act); "off" — everything waits.
    if mode == "off":
        approval_required = True
    elif mode == "ask":
        approval_required = bool(preview["requires_approval"]) or classified >= 1
    else:
        approval_required = bool(preview["requires_approval"])
    # A floor refusal is reported ahead of an engaged kill-switch. Both are DENY, but the
    # floor's is the permanent one: no approval, and no release of the e-stop, runs the
    # command, while the e-stop only pauses dispatch until it is released. (The runner
    # never reads the e-stop itself; dispatch stops before the runner is reached.)
    if floor_refusal is not None and floor_refusal.startswith("hardline_denied:"):
        verdict = (f"DENY — the hardline floor refuses it ({floor_refusal.partition(':')[2]}); "
                   "no approval can run it")
    elif floor_refusal is not None:
        verdict = f"DENY — the terminal refuses it before approval ({floor_refusal}); no approval can run it"
    elif estop_state is not None:
        verdict = "DENY — emergency stop engaged"
    elif mediation is None:
        verdict = (
            "NO BROKER — no component of Nerva emits this kind; the gates above are what "
            "it would face if one did"
        )
    elif approval_required:
        verdict = "QUEUE — waits in the approval inbox"
    else:
        verdict = "GRANT — runs, audited"
    if mediation is not None and mediation.value == "pending":
        verdict += " (broker not yet routed through kernel.authorize; the approval floor still holds)"
    path = [
        {"gate": "kill-switch", "result": "engaged" if estop_state else "clear"},
        {"gate": "mediation", "result": mediation.value if mediation is not None else "unregistered"},
        {"gate": "risk tier", "result": f"{classified} ({_TIER_NAMES.get(classified, '?')})"},
        {"gate": "irreversible", "result": "yes" if preview["irreversible"] else "no"},
        {"gate": "autonomy mode", "result": str(mode)},
        {"gate": "approval", "result": "required" if approval_required else "not required"},
    ]
    if terminal:
        path.insert(0, {"gate": "terminal floor", "result": (
            f"refused: {floor_refusal}" if floor_refusal is not None else "clear" if screened
            else "not screened: no command or argv in the payload")})
        if risk is not None:
            path.insert(1, {"gate": "command risk", "result": risk["summary"]})
    result = {
        "kind": kind,
        "title": title,
        "effects": preview["effects"],
        "mediation": mediation.value if mediation is not None else None,
        "risk_tier": classified,
        "irreversible": preview["irreversible"],
        "autonomy_mode": mode,
        "estop": estop_state,
        "approval_required": approval_required,
        "verdict": verdict,
        "path": path,
        "note": "static replay from this data root; the running hub's live policy, spend and tokens may tighten this, never loosen it",
    }
    if terminal:
        result["floor_refusal"] = floor_refusal
        result["command_risk"] = risk
        # H020: too long, or not a command at all, is refused before anybody reads it.
        result["normalized"] = _normalized(request["command"] if "command" in request else request["argv"]) \
            if risk is not None else []
    return result


def _say_gates(ctx: Context, result: Mapping[str, Any]) -> None:
    """The gates in order, then the commands the terminal checks found in the line."""
    for step in result["path"]:
        ctx.say(f"  {step['gate']:14s} {step['result']}")
    found = result.get("normalized") or []
    for line in found[:_READINGS]:
        ctx.say("  reads as: " + _plain(line, width=len(line)))
    if len(found) > _READINGS:
        ctx.say(f"  … and {len(found) - _READINGS} more (--json lists them)")


_KERNEL_MARKS = {"": "not reviewed", "expected": "expected", "wrong": "a false denial"}


def _kernel_evidence(ns: argparse.Namespace, ctx: Context) -> int:
    from agents.core.kernel.dogfood import KernelEvidence

    store = KernelEvidence()
    try:
        found = store.mark(ns.ids, ns.mark) if ns.action == "mark" else []
        report = store.report()
    except (OSError, sqlite3.Error) as exc:
        ctx.err.write(f"cannot use {store.path}: {exc}\n")
        return EXIT_FAILED
    if ns.action == "mark":
        unknown = sorted(set(ns.ids) - set(found))
        if unknown:
            ctx.err.write(f"no denial {', '.join(map(str, unknown))} in the evidence\n")
            return EXIT_USAGE
        ctx.say(f"marked: {_KERNEL_MARKS[ns.mark]}")
        return EXIT_OK
    if ns.json:
        ctx.dump(report)
        return EXIT_OK
    if report is None:
        ctx.say("No evidence yet. It begins when the hub runs with JARVIS_ACTION_KERNEL=1 and "
                "JARVIS_UNIFIED_ACTION_API=1.")
        return EXIT_OK
    since = f", since {report['since']}" if report["since"] else ""
    ctx.say(f"Days in a row that count: {report['run']} of {report['needed']}{since}")
    ctx.say("day         hub ran  switches  granted  queued  denied  around the kernel")
    for row in report["days"]:
        if row["switches"] == "no data":
            ctx.say(f"{row['day']}  no data: the hub did not run")
            continue
        ctx.say(f"{row['day']}  {row['hours']:5.1f} h  {'both on' if row['switches'] == 'on' else 'one off':8}"
                f"  {row['grant']:7}  {row['queue']:6}  {row['deny']:6}  {row['ungoverned']:6}")
    for kind, count in report["around_the_kernel"].items():
        ctx.say(f"Around the kernel: {_plain(kind)} ({count})")
    for row in report["denials"]:
        when = owner_time.shown(row["first"])
        times = f" ({row['count']} times that day)" if row["count"] > 1 else ""
        ctx.say(f"#{row['id']}  {when}  {_plain(row['kind'])}  {_KERNEL_MARKS[row['mark']]}{times}")
        ctx.say(f"    {_plain(row['reason'], width=len(row['reason']) + 1)}")
    if report["unreviewed"]:
        first = next(row["id"] for row in report["denials"] if not row["mark"])
        ctx.say(f"{report['unreviewed']} not reviewed: `nerva kernel mark expected {first}`, or `wrong` when "
                "the action should have run")
    ctx.say("A day counts with both switches on, nothing around the kernel and no false denial. The decision "
            "also needs one 72 hour soak: python scripts/soak_report.py --start")
    return EXIT_OK


def cmd_kernel(ns: argparse.Namespace, ctx: Context) -> int:
    if ns.action != "explain":
        return _kernel_evidence(ns, ctx)
    try:
        payload = _payload(ns.payload)
    except ValueError as exc:
        ctx.err.write(f"{exc}\n")
        return EXIT_USAGE
    if ns.command is not None:
        # One command per preview: two different ones would answer a question nobody asked.
        if ns.kind == "toolrpc.terminal_run":
            args = payload.setdefault("args", {})
            if not isinstance(args, dict):
                ctx.err.write("the payload's \"args\" must be an object\n")
                return EXIT_USAGE
            if "command" in payload and payload["command"] != ns.command:
                args = payload
            else:
                payload = {**{k: v for k, v in payload.items() if k != "command"}, "args": args}
        else:
            args = payload
        if "command" in args and args["command"] != ns.command:
            ctx.err.write("--command and the payload's \"command\" differ; give the command once\n")
            return EXIT_USAGE
        args["command"] = ns.command
    result = explain_action(ns.kind, title=ns.title, payload=payload, tier=ns.tier, environ=ctx.environ)
    if ns.json:
        ctx.dump(result)
        return EXIT_OK
    ctx.say(f"kernel explain: {ns.kind}")
    _say_gates(ctx, result)
    if ns.kind == "toolrpc.terminal_run" and ns.command is not None:
        ctx.say("  command:       " + _plain(ns.command, width=len(ns.command)))
    if result["effects"]:
        # A previewed command is often one a model proposed: no control character of it
        # reaches the terminal, where it could repaint the verdict below, and none of it is
        # cut off — the tail of a long command is where it would hide what it does.
        shown = []
        for effect in result["effects"]:
            value = str(effect["value"])
            shown.append(f"{effect['field']}={_plain(value, width=len(value))}")
        ctx.say("  effects:       " + ", ".join(shown))
    ctx.say(f"  → {result['verdict']}")
    ctx.say(f"  ({result['note']})")
    return EXIT_OK


def log_path(environ: Mapping[str, str]) -> Path:
    explicit = (environ.get("JARVIS_LOG_FILE") or "").strip()
    if explicit:
        return Path(explicit)
    from agents.core.paths import data_path

    return data_path("logs", "jarvis.log")


def _log_display(value: Any, width: int = 200, *, keep_tail: bool = False) -> str:
    """Printable log filename/error text, including bidi and surrogate-safe names."""
    visible = re.sub(r"[\u202a-\u202e\u2066-\u2069]", "", str(value))
    visible = visible.encode("utf-8", "backslashreplace").decode("utf-8")
    return _plain(visible, width, keep_tail=keep_tail)


def _job_note_display(value: str) -> str:
    """Preserve a bounded note's line breaks while removing terminal controls and bidi marks."""
    visible = re.sub(r"[\u202a-\u202e\u2066-\u2069]", "", value)
    visible = visible.encode("utf-8", "backslashreplace").decode("utf-8")
    return "\n".join(_plain(line, len(line) + 1) for line in visible.split("\n"))


def _skill_files(raw: str) -> list[Path] | None:
    """The SKILL.md files *raw* names: itself, a skill folder's, or each skill folder's."""
    path = Path(raw)
    if path.is_file():
        return [path]
    if not path.is_dir():
        return None
    if (path / "SKILL.md").is_file():
        return [path / "SKILL.md"]
    return sorted(p for p in path.glob("*/SKILL.md") if p.is_file())


def cmd_skills(ns: argparse.Namespace, ctx: Context) -> int:
    """H350 — ``nerva skills lint``: the hard check every write path runs, plus advice.
    H329 — ``nerva skills list | off | on | config``: running-hub skill switches.
    H354 — ``nerva skills verify``: run one skill's reality-harness case on the hub.
    H026 — ``nerva skills bundles list|show|create|delete|reload``: named skill bundles.
    H349 — ``nerva skills pin | unpin``: the owner's pin, and where each skill came from
    in ``nerva skills list``.
    H336 — ``nerva skills catalog [install|repair]``: the vendored Hermes skill catalog.
    H346 — ``nerva skills history | restore``: the skill ledger, and undoing one change.
    H025 — ``nerva skills tap | snapshot | diff`` and H024 — ``search | check | update |
    list-modified | reset`` (``agents/cli/skill_sources.py``).
    H343 — ``nerva skills project``: the skills of a trusted project.
    H352 — ``nerva skills publish | published | publish-target``: a skill on GitHub.
    H619 — ``nerva skills document``: a skill made from a document.
    H417 — ``nerva skills learn``: a draft by the local model, edited by the owner."""
    if ns.action == skill_learn.VERB:
        return skill_learn.run(ns, ctx)
    if ns.action == "document":
        return skill_documents.run(ns, ctx)
    if ns.action == "project":
        return skill_projects.run(ns, ctx)
    if ns.action in skill_publish.VERBS:
        return skill_publish.run(ns, ctx)
    if ns.action in skill_sources.VERBS:
        return skill_sources.run(ns, ctx)
    if ns.action in ("list", "off", "on", "config"):
        return _skill_switches(ns, ctx)
    if ns.action in ("pin", "unpin"):
        return _skill_pin(ns, ctx)
    if ns.action == "history":
        return _skill_ledger(ns, ctx)
    if ns.action == "restore":
        return _skill_restore(ns, ctx)
    if ns.action == "verify":
        return _skill_verify(ns, ctx)
    if ns.action == "bundles":
        return _skill_bundles(ns, ctx)
    if ns.action == "catalog":
        return _skill_catalog(ns, ctx)
    from agents.core.skills.validate import (
        MAX_SKILL_MD_BYTES,
        Problem,
        lint_skill_md,
        validate_skill_md,
    )

    files: list[Path] = []
    for raw in ns.paths:
        found = _skill_files(raw)
        if found is None:
            ctx.err.write(f"no such file or folder: {raw}\n")
            return EXIT_USAGE
        if not found:
            ctx.err.write(f"no SKILL.md in {raw} or in the folders directly under it\n")
            return EXIT_USAGE
        files.extend(found)
    report, errors, advice = [], 0, 0
    for path in dict.fromkeys(files):
        try:
            with open(path, "rb") as handle:
                data = handle.read(MAX_SKILL_MD_BYTES + 1)     # past the cap is an error anyway
                size = os.fstat(handle.fileno()).st_size
        except OSError as exc:
            problems, findings = [Problem("document", f"cannot be read ({exc.strerror or exc})")], []
        else:
            problems = validate_skill_md(data)
            findings = lint_skill_md(data, folder=path.parent.name)
            if len(data) > MAX_SKILL_MD_BYTES:
                # Only the cap's worth was read: the size is the file's (review-H350 F10).
                problems = [Problem("document", f"{max(size, len(data)):,} bytes; at most {MAX_SKILL_MD_BYTES:,}")]
        errors += len(problems)
        advice += len(findings)
        report.append({"path": str(path), "errors": [p.as_dict() for p in problems],
                       "advice": [p.as_dict() for p in findings]})
    if ns.json:
        ctx.dump(report)
    else:
        for entry in report:
            if not entry["errors"] and not entry["advice"]:
                ctx.out.write(f"{entry['path']}: ok\n")
                continue
            ctx.out.write(f"{entry['path']}:\n")
            for kind, items in (("error ", entry["errors"]), ("advice", entry["advice"])):
                for item in items:
                    line = f" (line {item['line']})" if "line" in item else ""
                    ctx.out.write(f"  {kind} {item['field']}: {item['message']}{line}\n")
        ctx.out.write(f"{len(report)} file{'s' if len(report) != 1 else ''}: {errors} error"
                      f"{'s' if errors != 1 else ''}, {advice} advice\n")
    return EXIT_FAILED if errors or (ns.strict and advice) else EXIT_OK


def cmd_logs(ns: argparse.Namespace, ctx: Context) -> int:
    positional_name = getattr(ns, "name", None)
    exact_name = getattr(ns, "exact_name", None)
    if positional_name is not None and exact_name is not None:
        ctx.err.write("choose one log name: positional NAME or --name NAME\n")
        return EXIT_USAGE
    name = exact_name if exact_name is not None else positional_name
    path = log_path(ctx.environ)
    from agents.core import log_tail

    files = log_tail.list_files(path)
    if positional_name == "list":
        if not files:
            ctx.say("no log files for the configured hub log")
        else:
            for item in files:
                ctx.say(f"{_log_display(item['name'], 120)}  {item['size']} bytes  "
                        f"modified {item['modified']}")
        return EXIT_OK
    if not files:
        if path.exists():
            ctx.err.write(f"{_log_display(path, 200, keep_tail=True)} could not be read "
                          "(not a regular log file)\n")
            return EXIT_FAILED
        ctx.err.write(
            f"no log file at {_log_display(path, 200, keep_tail=True)} — file logging is off unless system.log_to_file is on "
            "(`nerva config set system.log_to_file on`) or JARVIS_LOG_FILE is set\n"
        )
        return EXIT_FAILED
    allowed = {item["name"] for item in files}
    if name is not None and name not in allowed:
        available = ", ".join(_log_display(item["name"], 120) for item in files[:10])
        more = " …" if len(files) > 10 else ""
        ctx.err.write(f"no configured log named {_log_display(name, 120)}; available: {available}{more}\n")
        return EXIT_FAILED
    chosen = files[0]["name"] if name is None else name
    selected = path.parent / chosen
    # H145: read from the end within a byte budget and redacted again, as the HUD's log
    # page reads it; a multi-gigabyte log costs the same as a small one.
    if ns.lines <= 0:
        return EXIT_OK
    try:
        tail = log_tail.read_path(selected, lines=ns.lines, cap=max(ns.lines, 1))
    except log_tail.RedactionUnavailable as exc:
        ctx.err.write(f"the secret redactor could not be loaded ({_log_display(exc)}); the log is not shown\n")
        return EXIT_FAILED
    except OSError as exc:
        ctx.err.write(f"{_log_display(selected, 200, keep_tail=True)} could not be read "
                      f"({_log_display(exc.strerror or exc.__class__.__name__)})\n")
        return EXIT_FAILED
    for entry in tail["entries"]:
        ctx.say(entry["text"])
    if tail["truncated"] and len(tail["entries"]) < ns.lines:
        ctx.err.write(f"(only the last {tail['scanned_bytes'] // 1024} KiB of "
                      f"{_log_display(selected, 200, keep_tail=True)} were read)\n")
    return EXIT_OK


def _skill_usage_suffix(usage: Any) -> str:
    """H354 — `` · used 3× (last 2026-10-20 08:15 UTC) · patched 1×``, or `` · never used``;
    nothing when the hub reports no counters (an older hub)."""
    if not isinstance(usage, Mapping):
        return ""
    try:
        used, patched = int(usage.get("use_count") or 0), int(usage.get("patch_count") or 0)
    except (TypeError, ValueError):
        return ""
    if not used:
        # Edited but never run (an owner batch, an approved proposal): say so, don't hide it.
        return f" · never used · patched {patched}×" if patched else " · never used"
    text = f" · used {used}×"
    last = usage.get("last_used_at")
    if isinstance(last, str) and last:
        text += f" (last {owner_time.shown(last)})"
    if patched:
        text += f" · patched {patched}×"
    return text


def _skill_origin_suffix(usage: Any) -> str:
    """H349 — `` · import (hermes) · pinned``: where the hub recorded the skill came from,
    and the owner's pin. Nothing for an older hub, or for an origin it never recorded."""
    if not isinstance(usage, Mapping):
        return ""
    origin = usage.get("origin")
    text = ""
    if isinstance(origin, str) and origin and origin != "unknown":
        text = f" · {_plain(origin, 20)}"
        source = usage.get("source")
        if isinstance(source, str) and source:
            text += f" ({_plain(source, 64)})"
        # Both facts when both are true: agent-made, and an install record in its folder.
        if usage.get("agent_created") is True and origin != "agent":
            text += " · agent-made"
        if usage.get("agent_created") is True and usage.get("write_origin") == "assistant_tool":
            text += " · made in a turn, not curated"
    if usage.get("pinned") is True:
        text += " · pinned"
    return text


def _skill_pin(ns: argparse.Namespace, ctx: Context) -> int:
    """H349 — ``nerva skills pin|unpin NAME``: the hub's ``POST /api/skills/pin``. A
    refusal (no such skill, a skill that ships with Nerva, a sidecar that could not be
    written) is the hub's error and a failed exit, never a printed success."""
    wanted = ns.action == "pin"
    reply = ctx.client().post("/api/skills/pin", {"skill": ns.name, "pinned": wanted})
    if not isinstance(reply, Mapping) or reply.get("ok") is not True or reply.get("pinned") is not wanted:
        ctx.err.write("unexpected reply from the hub: the pin was not confirmed\n")
        return EXIT_FAILED
    if ns.json:
        ctx.dump(reply)
        return EXIT_OK
    name = _plain(reply.get("skill") or ns.name, 130)
    if not reply.get("changed"):
        ctx.say(f"{name}: already {'pinned' if wanted else 'not pinned'}")
        return EXIT_OK
    if wanted:
        ctx.say(f"pinned {name}: the curator leaves it alone, and neither an agent's batch nor the journey's "
                "forget deletes it; your own delete, uninstall or reject still removes it")
    else:
        ctx.say(f"unpinned {name}")
    if not reply.get("audited"):
        ctx.say("note: the intent log could not record this change")
    return EXIT_OK


def _skill_ledger(ns: argparse.Namespace, ctx: Context) -> int:
    """H346 — ``nerva skills history [NAME]``: the hub's ``GET /api/skills/ledger``."""
    from urllib.parse import urlencode

    query = {"limit": max(1, min(ns.limit, 200)), **({"name": ns.name} if ns.name else {})}
    reply = ctx.client().get(f"/api/skills/ledger?{urlencode(query)}")
    entries = reply.get("entries") if isinstance(reply, dict) else None
    if not isinstance(entries, list):
        ctx.err.write("unexpected reply from the hub: no entries in it\n")
        return EXIT_FAILED
    chain = reply.get("chain") if isinstance(reply.get("chain"), dict) else {}
    if ns.json:
        ctx.dump(reply)
        return EXIT_OK if chain.get("ok") is True else EXIT_FAILED
    for entry in entries:
        what = (f"all {entry.get('skills')} skills" if entry.get("type") == "snapshot"
                else _plain(entry.get("skill"), 80))
        status = "" if entry.get("status") == "applied" else f" [{_plain(entry.get('status'), 20)}]"
        if entry.get("confirmed") is False and chain.get("audit_read") is True:
            status += " [unconfirmed]"
        ctx.say(f"{_plain(entry.get('id'), 32)}  {_plain(entry.get('at'), 19)}  "
                f"{_plain(entry.get('operation'), 32)}  {what}  by {_plain(entry.get('actor'), 40)}{status}")
    if not entries:
        ctx.say("no recorded change")
    if chain.get("ok") is not True:
        ctx.err.write("the record of skill changes is not the one Nerva wrote: "
                      f"{chain.get('missing', '?')} line(s) in the audit log are changed or missing here, "
                      f"{chain.get('broken', '?')} do not follow the one before, {chain.get('unreadable', '?')} are "
                      f"unreadable or contradict an earlier one, and {chain.get('unconfirmed', '?')} have no audit "
                      "row. The file was changed outside Nerva, or an older backup was restored\n")
        return EXIT_FAILED
    if chain.get("unconfirmed") or chain.get("audit_read") is not True:
        why = ("the audit log could not be read, so nothing confirms this record" if chain.get("audit_read") is not True
               else f"the audit log has no row for {chain.get('unconfirmed')} line(s) written to this record. "
                    "They were added outside Nerva, or their audit rows were not written or have been removed")
        ctx.err.write(f"note: {why}\n")
    return EXIT_OK


def _skill_restore(ns: argparse.Namespace, ctx: Context) -> int:
    """H346 — ``nerva skills restore ENTRY``: shows what would change, asks, and sends the
    state it showed back, so a skill that changed meanwhile is refused by the hub."""
    from urllib.parse import quote

    path = f"/api/skills/ledger/{quote(ns.entry, safe='')}"
    client = ctx.client()
    detail = client.get(path)
    if not isinstance(detail, dict) or not isinstance(detail.get("skills"), list):
        ctx.err.write("unexpected reply from the hub: no detail of this entry\n")
        return EXIT_FAILED
    if detail.get("restorable") is not True:
        ctx.err.write(f"this change cannot be undone now: {_plain(detail.get('reason'), 80)}\n")
        return EXIT_FAILED
    ask = ctx.err if ns.json else ctx.out
    if (detail.get("entry") or {}).get("confirmed") is False:
        ask.write("The audit log does not confirm this entry, or the earlier line it starts from, so what it "
                  "brings back may not be Nerva's. Check the files.\n")
    for skill in detail["skills"]:
        name = _plain(skill.get("folder"), 80)
        note = (": the whole folder goes" if skill.get("removes_skill")
                else ": it will wait for your review" if skill.get("needs_review") else "")
        ask.write(f"{name}{note}\n")
        for row in skill.get("changes") or []:
            ask.write(f"  {_plain(row.get('change'), 10):8} {_plain(row.get('path'), 200)}\n")
    if detail.get("later_changes"):
        ask.write(f"{int(detail['later_changes'])} later change(s) are undone with it.\n")
    if not ns.yes:
        ask.write("Type 'yes' to confirm: ")
        if callable(getattr(ask, "flush", None)):
            ask.flush()
        try:
            answer = ctx.inp.readline() if ctx.inp is not None else ""
        except (EOFError, KeyboardInterrupt):
            answer = ""
        if (answer or "").strip().lower() != "yes":
            ask.write("\nCancelled: nothing was changed.\n")
            return EXIT_FAILED
    reply = client.post(f"{path}/restore", {"expected_current": detail.get("current")})
    done = isinstance(reply, dict) and reply.get("ok") is True
    if ns.json:
        ctx.dump(reply)
        return EXIT_OK if done else EXIT_FAILED
    if not done:
        ctx.err.write("the hub did not confirm the restore; run `nerva skills history` to see what is there\n")
        return EXIT_FAILED
    ctx.say(f"restored {len(reply.get('skills') or [])} skill(s); the restore is in `nerva skills history` and can "
            "be undone the same way")
    return EXIT_OK


def _skill_verify(ns: argparse.Namespace, ctx: Context) -> int:
    """H354 — ``nerva skills verify <name>``: the hub runs the reality harness's case for
    that skill now; a green probe marks its capability record VERIFIED until the hub's
    next boot, a red one leaves it ref-only. Exit 1 on a red probe, so a script can tell. A skill
    that is only a page for the model has no case to run, which is no failure."""
    from urllib.parse import quote

    reply = ctx.client().post(f"/api/capabilities/skills/{quote(ns.name, safe='')}/verify", {})
    nothing = isinstance(reply, dict) and reply.get("verdict") == "nothing_to_verify"
    if ns.json:
        ctx.dump(reply)
        return EXIT_OK if nothing or isinstance(reply, dict) and reply.get("passed") is True else EXIT_FAILED
    if not isinstance(reply, dict) or "passed" not in reply:
        ctx.err.write("unexpected reply from the hub: no verdict in it\n")
        return EXIT_FAILED
    if nothing:
        ctx.say(f"{reply.get('skill') or ns.name}: nothing to verify — {reply.get('detail', '')}")
        return EXIT_OK
    record = reply.get("record") if isinstance(reply.get("record"), dict) else {}
    passed = bool(reply.get("passed"))
    ctx.say(f"{reply.get('skill') or ns.name}: {'passed' if passed else 'FAILED'} — "
            f"{reply.get('detail', '')} ({reply.get('ref', '')})")
    when = f", verified at {owner_time.shown(reply['verified_at'])}" if reply.get("verified_at") else ""
    ctx.say(f"  record {record.get('state', '?')}{when}; the verdict lives until the hub's next boot")
    return EXIT_OK if passed else EXIT_FAILED


_CATALOG_INSTALL_PATH = "/api/skills/catalog/install"


def _say_package_waits(reply: Mapping[str, Any], ctx: Context) -> None:
    """What the hub just placed of a skill that carries code, and what the owner does next."""
    code = [str(path) for path in reply.get("code_files") or []]
    if code:
        ctx.say(f"  it carries code: {_plain(', '.join(code), 300)}")
    scan = reply.get("scan") if isinstance(reply.get("scan"), Mapping) else {}
    for found in [row for row in scan.get("findings") or [] if isinstance(row, Mapping)][:10]:
        ctx.say(f"  the package check found: {_plain(found.get('path'), 120)}:{_plain(found.get('line'), 8)} "
                f"{_plain(found.get('message'), 200)}")
    ctx.say("  nothing of it runs, and no model is offered it, until you read and approve its files: "
            "PENDING SKILLS on the Skills page")


def _skill_catalog(ns: argparse.Namespace, ctx: Context) -> int:
    """H336 — ``nerva skills catalog``: Hermes's ``skills browse --source official`` (the
    catalog rows of ``GET /skills/imported``, filtered here and capped at 100 like Hermes),
    ``install`` and ``repair`` (``POST /api/skills/catalog/install``, admin, no DEV_MODE: the
    catalog is pinned and byte-verified). The files of a skill that carries code are fetched
    and scanned by the hub, and wait for the owner's review."""
    from agents.core.skills import hermes_catalog

    action = getattr(ns, "catalog_action", None)
    if action in ("install", "repair"):
        body = {"skill": ns.skill, "repair": action == "repair", "force": bool(getattr(ns, "force", False))}
        try:
            # The hub fetches a skill with code file by file before it answers.
            reply = ctx.client().post(_CATALOG_INSTALL_PATH, body, timeout=600.0)
        except HubError as exc:
            if exc.status == 409 and "edited" in str(exc.reason):
                ctx.err.write(f"{_plain(exc.reason, 400)}\nrerun with --force to replace them; a copy of each "
                              "edited file is kept on the hub\n")
                return EXIT_FAILED
            if exc.code in ("scan_dangerous", "kernel_denied", "install_denied", "egress_denied"):
                # A 403 about this package, not about the token that was sent.
                ctx.err.write(f"{_plain(exc.reason, 600)}\n")
                return EXIT_FAILED
            raise
        if not isinstance(reply, Mapping) or reply.get("ok") is not True:
            ctx.err.write("unexpected reply from the hub: the install was not confirmed\n")
            return EXIT_FAILED
        if ns.json:
            ctx.dump(reply)
            return EXIT_OK
        name, commit = _plain(reply.get("skill"), 80), _plain(str(reply.get("commit") or "")[:8], 8)
        status = reply.get("status")
        if status == "intact":
            ctx.say(f"{name}: intact — every file matches the catalog @{commit}; nothing was written")
            return EXIT_OK
        if reply.get("action") == "install":
            ctx.say(f"installed {name} from the Hermes catalog @{commit} ({_plain(reply.get('path'), 160)})")
            if not reply.get("quarantined"):
                ctx.say("  it is an imported skill: its text is read as data until you vouch for it")
        else:
            moved = status == "updated" or reply.get("previous_commit", reply.get("commit")) != reply.get("commit")
            ctx.say(f"{'updated' if moved else 'repaired'} {name} from the Hermes catalog @{commit}")
            for key, word in (("restored", "restored"), ("replaced", "replaced your edit of"),
                              ("backed_up", "kept a copy of")):
                for rel in reply.get(key) or []:
                    ctx.say(f"  {word} {_plain(rel, 200)}")
            if reply.get("backup_dir"):
                ctx.say(f"  copies in {_plain(reply.get('backup_dir'), 300, keep_tail=True)}")
        if reply.get("quarantined"):
            _say_package_waits(reply, ctx)
        if not reply.get("audited"):
            ctx.say("note: the intent log could not record this change")
        return EXIT_OK
    if not 1 <= ns.limit <= hermes_catalog.BROWSE_LIMIT:
        ctx.err.write(f"--limit takes 1 to {hermes_catalog.BROWSE_LIMIT}\n")
        return EXIT_USAGE
    reply = ctx.client().get("/skills/imported")
    catalog = reply.get("hermes_catalog") if isinstance(reply, Mapping) else None
    if not isinstance(catalog, Mapping):
        ctx.err.write("this hub reports no Hermes catalog\n")
        return EXIT_FAILED
    if catalog.get("available") is False:
        ctx.err.write(f"the Hermes catalog is unavailable on the hub: {_plain(catalog.get('error'), 300)}\n")
        return EXIT_FAILED
    rows = catalog.get("skills") if isinstance(catalog.get("skills"), list) else []
    shown, matched = hermes_catalog.browse(rows, search=ns.search, category=ns.category, kind=ns.kind, limit=ns.limit,
                                           decided=hermes_catalog.RECOMMENDED if ns.recommended else "")
    if ns.json:
        ctx.dump({"commit": catalog.get("commit"), "counts": catalog.get("counts"), "matched": matched,
                  "shown": len(shown), "truncated": matched > len(shown), "skills": shown})
        return EXIT_OK
    kinds = [hermes_catalog.shown_kind(row) for row in rows if isinstance(row, dict)]
    ctx.say(f"Hermes catalog @{_plain(str(catalog.get('commit') or '')[:8], 8)}: "
            f"{kinds.count(hermes_catalog.KIND_INSTRUCTION)} installable, "
            f"{kinds.count(hermes_catalog.KIND_UPSTREAM_ONLY)} with code that waits for your review, "
            f"{kinds.count(hermes_catalog.KIND_EXCLUDED)} not offered")
    for row in shown:
        kind = row.get("kind")
        mark = "installed" if row.get("installed_commit") else "excluded" if row.get("installable") is False \
            else "code" if kind == "upstream_only" else "install"
        where = f"{row.get('category')}/{row.get('slug')}" if row.get("category") else row.get("slug")
        line = f"  {mark:<9} {_plain(where, 70):<40} {_plain(row.get('description'), 90)}"
        ctx.say(line.rstrip())
        if row.get("why"):
            ctx.say(f"            {'recommended: ' if row.get('decision') == 'recommended' else ''}{_plain(row['why'], 160)}")
        needs = [str(k) for k in row.get("required_env") or []]
        if needs:
            ctx.say(f"            needs {_plain(', '.join(needs), 160)}")
        if kind == "upstream_only" and row.get("code_files"):
            ctx.say(f"            carries code: {_plain(', '.join(map(str, row['code_files'])), 160)}")
        if row.get("injection_flags"):
            ctx.say("            its text looks like an instruction to a model (flagged)")
    if not shown:
        ctx.say("no catalog skill matches")
    elif matched > len(shown):
        ctx.say(f"showing {len(shown)} of {matched} — narrow with --search/--category, or raise --limit "
                f"(at most {hermes_catalog.BROWSE_LIMIT})")
    else:
        ctx.say(f"{matched} shown")
    ctx.say("install one: nerva skills catalog install <category>/<skill>")
    return EXIT_OK


_BUNDLES_PATH = "/api/skills/bundles"


def _bundle_line(row: Mapping[str, Any]) -> str:
    skills = row.get("skills") if isinstance(row.get("skills"), list) else []
    missing = row.get("missing") if isinstance(row.get("missing"), list) else []
    text = f"{_plain(row.get('slug'), 70)}  {_plain(row.get('name'), 70)}  {len(skills)} skill{'s' if len(skills) != 1 else ''}"
    if missing:
        text += f" ({len(missing)} not installed)"
    return text + (f"  {_plain(row.get('description'), 120)}" if row.get("description") else "")


def _ask_bundle_skills(ctx: Context) -> list[str] | None:
    """Hermes' interactive fallback: one skill a line at ``skill> ``, an empty line ends;
    None when the owner cancels (end of input or Ctrl-C)."""
    ctx.say("No skills passed via --skill. Enter one skill name per line.")
    ctx.say("Submit an empty line to finish.")
    members: list[str] = []
    try:
        while len(members) < 64:
            ctx.out.write("skill> ")
            flush = getattr(ctx.out, "flush", None)
            if callable(flush):
                flush()
            line = ctx.inp.readline()
            if not line:
                return None
            name = line.strip()
            if not name:
                break
            members.append(name)
    except KeyboardInterrupt:
        return None
    return members


def _skill_bundles(ns: argparse.Namespace, ctx: Context) -> int:
    """H026 — ``nerva skills bundles``: keep named skill bundles on the hub (no action
    lists them, as Hermes' ``bundles`` does). A bundle is switched off or on as one unit
    with ``nerva skills off|on --bundle NAME`` (on waits for the owner's approval, as for
    one skill), and loaded into a chat turn with ``/<bundle> [instruction]``."""
    from urllib.parse import quote

    action = ns.bundle_action or "list"       # Hermes: `bundles` alone lists them
    as_json = bool(getattr(ns, "json", False))
    if action == "create":
        members = [s for s in ns.skill if s.strip()]
        if not members:
            if not _is_tty(ctx.inp):
                ctx.err.write("a bundle must name at least one skill: pass --skill NAME (repeat for each); "
                              "without one, skills are asked for only on an interactive terminal\n")
                return EXIT_USAGE
            asked = _ask_bundle_skills(ctx)
            if asked is None:
                ctx.err.write("Cancelled.\n")
                return EXIT_FAILED
            members = asked
            if not members:
                ctx.err.write("A bundle must reference at least one skill.\n")
                return EXIT_USAGE
        body = {"name": ns.name, "skills": members, "description": ns.description, "overwrite": ns.force}
        if ns.instruction is not None:
            body["instruction"] = ns.instruction
        reply = ctx.client().post(_BUNDLES_PATH, body)
    elif action == "delete":
        reply = ctx.client().request("DELETE", f"{_BUNDLES_PATH}/{quote(ns.name, safe='')}")
    elif action == "reload":
        reply = ctx.client().post(f"{_BUNDLES_PATH}/reload", {})
    elif action == "show":
        reply = ctx.client().get(f"{_BUNDLES_PATH}/{quote(ns.name, safe='')}")
    else:
        reply = ctx.client().get(_BUNDLES_PATH)
    if not isinstance(reply, dict):
        ctx.err.write("unexpected reply from the hub\n")
        return EXIT_FAILED
    if as_json:
        ctx.dump(reply)
        return EXIT_OK
    if action == "list":
        rows = reply.get("bundles")
        if not isinstance(rows, list):
            ctx.err.write("unexpected reply from the hub: no bundles in it\n")
            return EXIT_FAILED
        if not rows:
            ctx.say("no bundles yet; create one with: nerva skills bundles create NAME --skill A --skill B")
        for row in rows:
            if isinstance(row, Mapping):
                ctx.say(_bundle_line(row))
        for problem in reply.get("problems") or []:
            if isinstance(problem, Mapping):
                ctx.say(f"skipped {_plain(problem.get('file'), 120)}: {_plain(problem.get('detail'), 200)}")
        if reply.get("directory"):
            ctx.say(f"bundles folder: {_plain(reply['directory'], 300, keep_tail=True)}")
        return EXIT_OK
    if action == "show":
        row = reply.get("bundle") if isinstance(reply.get("bundle"), Mapping) else {}
        missing = {str(m).casefold() for m in row.get("missing") or []}
        ctx.say(f"{_plain(row.get('slug'), 70)}  {_plain(row.get('name'), 70)}")
        if row.get("description"):
            ctx.say(f"  {_plain(row['description'], 200)}")
        ctx.say(f"  file: {_plain(row.get('file'), 300, keep_tail=True)}")
        skills = row.get("skills") if isinstance(row.get("skills"), list) else []
        ctx.say(f"  skills ({len(skills)}):")
        for name in skills:
            ctx.say(f"    - {_plain(name, 130)}{' (not installed)' if str(name).casefold() in missing else ''}")
        if row.get("instruction"):
            ctx.say("  Instruction:")
            for line in str(row["instruction"]).splitlines() or [""]:
                ctx.say(f"    {_plain(line, 300)}")
        return EXIT_OK
    if action == "create":
        row = reply.get("bundle") if isinstance(reply.get("bundle"), Mapping) else {}
        skills = row.get("skills") if isinstance(row.get("skills"), list) else []
        ctx.say(f"{'replaced' if reply.get('replaced') else 'created'} bundle {_plain(row.get('name'), 70)} "
                f"({len(skills)} skill{'s' if len(skills) != 1 else ''}): {_plain(row.get('file'), 300, keep_tail=True)}")
        ctx.say(f"  switch it as one unit: nerva skills off|on --bundle {_plain(row.get('slug'), 70)}")
        return EXIT_OK
    if action == "delete":
        row = reply.get("deleted") if isinstance(reply.get("deleted"), Mapping) else {}
        ctx.say(f"deleted bundle {_plain(row.get('name'), 70)}: {_plain(row.get('file'), 300, keep_tail=True)}; "
                "its skills and their switches are untouched")
        return EXIT_OK
    added = [r for r in reply.get("added") or [] if isinstance(r, Mapping)]
    removed = [r for r in reply.get("removed") or [] if isinstance(r, Mapping)]
    changed = [str(s) for s in reply.get("changed") or []]
    if not (added or removed or changed):
        ctx.say(f"no changes; {reply.get('total', 0)} bundle(s) loaded")
    if added:
        ctx.say(f"added ({len(added)}):")
        for row in added:
            text = f" — {_plain(row['description'], 120)}" if row.get("description") else ""
            ctx.say(f"  + {_plain(row.get('name'), 70)}{text}")
    if removed:
        ctx.say(f"removed ({len(removed)}):")
        for row in removed:
            ctx.say(f"  - {_plain(row.get('name'), 70)}")
    if changed:
        ctx.say(f"changed ({len(changed)}): {', '.join(_plain(s, 70) for s in changed)}")
    if added or removed or changed:
        ctx.say(f"total bundles now: {reply.get('total', 0)}")
    for problem in reply.get("problems") or []:
        if isinstance(problem, Mapping):
            ctx.say(f"skipped {_plain(problem.get('file'), 120)}: {_plain(problem.get('detail'), 200)}")
    return EXIT_OK


def _skill_switches(ns: argparse.Namespace, ctx: Context) -> int:
    client = ctx.client()
    if ns.action == "config":
        return _skill_switch_config(ctx, client)
    if ns.action == "list":
        reply = client.get("/skills")
        skills = reply.get("skills") if isinstance(reply, dict) else None
        if not isinstance(skills, dict):
            ctx.err.write("unexpected reply from the hub: no skills in it\n")
            return EXIT_FAILED
        if ns.json:
            ctx.dump(reply)
            return EXIT_OK
        for name in sorted(skills, key=str.casefold):
            row = skills[name] if isinstance(skills[name], dict) else {}
            scoped = [*(f"on {channel}" for channel in row.get("disabled_channels") or []),
                      *(f"for {agent}" for agent in row.get("disabled_agents") or [])]
            where = ("off everywhere" if row.get("disabled") else "off " + ", ".join(scoped) if scoped else "on")
            ctx.say(f"{name}: {where}{' (essential)' if row.get('essential') else ''}"
                    f"{_skill_usage_suffix(row.get('usage'))}{_skill_origin_suffix(row.get('usage'))}")
        for folder in reply.get("missing_shipped") or []:
            ctx.say(f"{_plain(str(folder), 130)}: missing — ships with Nerva, but skills/{_plain(str(folder), 130)} "
                    "holds no SKILL.md")
        return EXIT_OK
    bundle, toolset, agent = (getattr(ns, key, None) for key in ("bundle", "toolset", "agent"))
    if sum(1 for target in (ns.name, ns.category, bundle, toolset) if target) != 1:
        ctx.err.write("name one skill, or one --category, one --bundle or one --toolset\n")
        return EXIT_USAGE
    if toolset and ns.channel:
        ctx.err.write("a tool group is switched for every agent or for one --agent; what a channel is offered is "
                      "llm.channel_tools\n")
        return EXIT_USAGE
    body = {"enabled": ns.action == "on"}
    body.update({"skill": ns.name} if ns.name else {"category": ns.category} if ns.category
                else {"bundle": bundle})
    if ns.channel:
        body["channel"] = ns.channel
    if agent:
        body["agent"] = agent
    if toolset:
        body = {"toolsets": [toolset], "enabled": body["enabled"], **({"agent": agent} if agent else {})}
        reply = client.post("/api/capabilities/toolsets/switch", body)
    else:
        reply = client.post("/api/skills/switch", body)
    if ns.json:
        ctx.dump(reply)
        return EXIT_OK
    # H026: a bundle member that is not installed is skipped, and said so.
    missing = (reply.get("missing") or []) if isinstance(reply, dict) else []
    if isinstance(reply, dict) and reply.get("status") == "pending":
        ctx.say(f"pending owner approval: task {reply.get('task_id')} · "
                f"{', '.join(reply.get('pending') or [])}")
        for name in reply.get("off_everywhere") or []:
            ctx.say(f"{name}: still off everywhere after a {'one-agent' if agent else 'channel-only'} approval")
        for name in missing:
            ctx.say(f"{_plain(str(name), 130)}: in the bundle but not installed, skipped")
        return EXIT_OK
    changed = reply.get("changed") or [] if isinstance(reply, dict) else []
    where = f"on {ns.channel}" if ns.channel else f"for {agent}" if agent else "everywhere"
    if changed:
        ctx.say(f"switched {ns.action} {where}: {', '.join(changed)}")
    for name in (reply.get("unchanged") or []) if isinstance(reply, dict) else []:
        ctx.say(f"{name}: already {ns.action} {where}")
    for name in (reply.get("off_everywhere") or []) if isinstance(reply, dict) else []:
        ctx.say(f"{name}: still off everywhere (switch it on without {'--agent' if agent else '--channel'})")
    for name in (reply.get("unstorable") or []) if isinstance(reply, dict) else []:
        ctx.say(f"{name}: not switched off; the switch could not be stored")
    for name in (reply.get("essential") or []) if isinstance(reply, dict) else []:
        ctx.say(f"{name}: essential, stays on")
    for name in missing:
        ctx.say(f"{_plain(str(name), 130)}: in the bundle but not installed, skipped")
    if changed and not toolset and isinstance(reply, dict) and not reply.get("audited"):
        ctx.say("note: the intent log could not record this switch")
    return EXIT_OK


def _skill_switch_config(ctx: Context, client: HubClient) -> int:
    """A literal terminal picker using the same owner route as the HUD."""
    if not callable(getattr(ctx.inp, "isatty", None)) or not ctx.inp.isatty():
        ctx.err.write("skills config requires an interactive terminal\n")
        return EXIT_USAGE
    reply = client.get("/skills")
    skills = reply.get("skills") if isinstance(reply, dict) else None
    if not isinstance(skills, dict):
        ctx.err.write("skill list unavailable\n")
        return EXIT_FAILED
    choices = [("skill", name) for name in sorted(skills, key=str.casefold)]
    categories = sorted({row.get("category") for row in skills.values()
                         if isinstance(row, dict) and isinstance(row.get("category"), str)
                         and row.get("category")}, key=str.casefold)
    choices.extend(("category", name) for name in categories)
    def where(row: dict) -> str:
        if row.get("disabled"):
            return "off everywhere"
        channels = row.get("disabled_channels")
        if isinstance(channels, list) and channels:
            return "off on " + ", ".join(str(item) for item in channels)
        agents = row.get("disabled_agents")
        return f"off for {', '.join(map(str, agents))}" if isinstance(agents, list) and agents else "on"

    for number, (kind, name) in enumerate(choices, 1):
        if kind == "skill":
            state = where(skills[name] if isinstance(skills[name], dict) else {})
        else:
            members = [where(row) for row in skills.values()
                       if isinstance(row, dict) and row.get("category") == name]
            state = members[0] if len(set(members)) == 1 else "mixed"
        ctx.say(f"{number}. {kind}: {name} ({state})")
    try:
        ctx.out.write("Choose number (Enter cancels): ")
        line = ctx.inp.readline()
        if not line:
            return EXIT_OK
        selected = line.strip()
        if not selected:
            return EXIT_OK
        if not selected.isdigit() or not 1 <= int(selected) <= len(choices):
            ctx.err.write("invalid choice\n")
            return EXIT_USAGE
        kind, name = choices[int(selected) - 1]
        ctx.out.write("Switch on or off (Enter cancels): ")
        line = ctx.inp.readline()
        if not line:
            return EXIT_OK
        action = line.strip().casefold()
        if not action:
            return EXIT_OK
        if action not in ("on", "off"):
            ctx.err.write("choose on or off\n")
            return EXIT_USAGE
        if action == "off" and kind == "skill" and isinstance(skills[name], dict) and skills[name].get("essential"):
            ctx.err.write("essential skill stays on\n")
            return EXIT_FAILED
        ctx.out.write("Channel (Enter means everywhere): ")
        line = ctx.inp.readline()
        if not line:
            return EXIT_OK
        channel = line.strip()
    except (EOFError, KeyboardInterrupt):
        return EXIT_OK
    if channel and not re.fullmatch(r"[a-z0-9][a-z0-9_.-]{0,31}", channel):
        ctx.err.write("invalid channel\n")
        return EXIT_USAGE
    body = {kind: name, "enabled": action == "on"}
    if channel:
        body["channel"] = channel
    result = client.post("/api/skills/switch", body)
    if isinstance(result, dict) and result.get("status") == "pending":
        ctx.say(f"pending owner approval: task {result.get('task_id')}")
    else:
        ctx.say(f"switched {action}: {', '.join(result.get('changed') or [])}")
    return EXIT_OK


def cmd_estop(ns: argparse.Namespace, ctx: Context) -> int:
    client = ctx.client()
    if ns.action == "status":
        reply = client.get("/api/ops/estop")
    elif ns.action == "engage":
        reply = client.post("/api/ops/estop/engage", {"reason": ns.reason} if ns.reason else {})
    else:
        reply = client.post("/api/ops/estop/resume")
    engaged = bool((reply or {}).get("engaged"))
    state = (reply or {}).get("state") or {}
    if engaged:
        ctx.say(f"e-stop ENGAGED since {owner_time.shown(state.get('engaged_at') or '?')} — {state.get('reason') or 'no reason given'}")
    else:
        ctx.say("e-stop not engaged")
    if (reply or {}).get("other_stop"):        # the app's own stop, which this verb does not lift
        ctx.say(_plain(reply["other_stop"], 400))
    return EXIT_OK


def _update_here(ns: argparse.Namespace, ctx: Context) -> int:
    """H695: repair or update this install with no hub running."""
    from agents.core import hub_update_apply, hub_update_repair

    try:
        if ns.action == "apply":
            if ns.ref:
                ctx.say("--offline updates to the newest commit of the branch updates come from (`nerva update channel`): leave out --ref")
                return EXIT_USAGE
            if not ns.yes:
                ctx.say("an offline update replaces the code of this install: add --yes")
                return EXIT_USAGE
            done = hub_update_repair.apply_offline(ctx.say, stash=ns.stash)
            receipt = done["receipt"] or {}
            if done["status"] == "up_to_date":
                ctx.say(f"already on the newest version ({done['plan']['from_version']}, {str(done['plan']['from'])[:12]})")
            elif done["status"] == "updated":
                ctx.say(f"updated to {receipt.get('to_version')} ({str(receipt.get('to'))[:12]}): start Nerva")
                if receipt.get("stash"):
                    ctx.say(f"your changes to the code are set aside in git: `git stash apply {receipt['stash'][:12]}`")
            else:
                why = receipt.get("rollback_reason") or receipt.get("reason") or "see the lines above"
                ctx.say(f"not updated ({receipt.get('result')}): {hub_update_apply.STOP_WORDS.get(why, why)}")
                if receipt.get("action_needed"):
                    ctx.say(f"  action needed: {receipt['action_needed']}")
            return EXIT_OK if done["status"] != "failed" else EXIT_FAILED
        body = hub_update_repair.diagnose() if ns.check else hub_update_repair.repair(
            (lambda line: None) if ns.json else ctx.say, files=ns.files)
    except hub_update_apply.UpdateRefused as exc:
        ctx.say(f"refused: {exc.code}{' — ' + exc.detail if exc.detail else ''}")
        return EXIT_FAILED
    if ns.json:
        ctx.dump(body)
        return EXIT_OK if body["ok"] else EXIT_FAILED
    receipt = body.get("receipt") or {}
    if receipt:
        ctx.say(f"the {receipt.get('kind')} that was cut off while {receipt.get('interrupted_at')}: "
                f"{str(receipt.get('result') or receipt.get('phase')).replace('_', ' ')}")
        if receipt.get("action_needed"):
            ctx.say(f"  action needed: {receipt['action_needed']}")
    for part in body["parts"]:
        ctx.say(f"  {'ok     ' if part['ok'] else 'DAMAGED'} {part['part']:<9} {part['problem'] or part['detail']}")
        if not part["ok"] and part["fix"]:
            ctx.say(f"            {part['fix']}")
    ctx.say("nothing is damaged" if body["ok"] else
            "run `nerva update repair` with Nerva stopped" if ns.check else "not everything could be put right")
    return EXIT_OK if body["ok"] else EXIT_FAILED


def _start_words(row: Any) -> str:
    row = row if isinstance(row, Mapping) else {}
    return f"process {row.get('pid') or 'unknown'}" + (f" (start {_plain(row['start'], 32)})" if row.get("start") else "")


def _restart_words(seen: Any) -> str | None:
    """H013: what the receipt of an update or a rollback says about its restart."""
    if not isinstance(seen, Mapping):
        return None
    manager = f" under {_plain(seen['manager'], 32)}" if seen.get("manager") else ""
    if seen.get("by") == "nerva":
        text = f"asked for {_report_when(seen.get('requested_at'))} by {_start_words(seen.get('before'))}{manager}"
    elif seen.get("by") == "owner":
        text = f"left to you {_report_when(seen.get('requested_at'))}"
    else:                                # the release before this record did not write it down
        text = "who asked for it is not on record"
    after = seen.get("after")
    if not isinstance(after, Mapping):
        return f"{text}; no new process has answered yet"
    text += f"; {_start_words(after)} started {_report_when(after.get('started_at'))} from {str(after.get('commit'))[:12]}"
    if seen.get("new_process") is False:
        text += ", which is the same start: Nerva did not restart"
    return text + (f", ready {_report_when(seen['ready_at'])}" if seen.get("ready_at") else "")


def _update_channel(ns: argparse.Namespace, ctx: Context, client: HubClient) -> int:
    """H173: the branch updates come from."""
    if ns.operation == "show":
        body = client.get("/api/admin/ops/update") or {}
        if ns.json:
            ctx.dump({key: body.get(key) for key in ("follows", "behind", "ahead", "newer", "shallow",
                                                     "fetched_seconds_ago", "target", "apply_refused")})
            return EXIT_OK
        follows = body.get("follows") or {}
        whose = ("chosen by you" + (f" {_report_when(follows['set_at'])}" if follows.get("set_at") else "")
                 if follows.get("source") == "owner" else "the branch this checkout follows")
        ctx.say(f"updates come from {_plain(follows.get('label') or 'nowhere', 270)} ({whose})")
        news = {True: "it has a newer version", False: "nothing newer as of the last fetch"}.get(
            body.get("newer"), "whether it can be followed is not known, or this checkout went another way")
        count = "an unknown number of" if body.get("behind") is None else body["behind"]
        ctx.say(f"  {news}" + (f": {count} commit(s) behind" if body.get("newer") else ""))
        return EXIT_OK
    remote, _, branch = (ns.branch or "").partition("/")
    if (ns.operation == "set") != bool(branch) or (ns.operation == "clear" and ns.branch):
        ctx.err.write("name the branch: `nerva update channel set origin/main`; `clear` takes no name\n")
        return EXIT_USAGE
    reply = client.post("/api/admin/ops/update/channel",
                        {"remote": remote, "branch": branch} if branch else {"branch": None}) or {}
    ctx.say(f"approval card #{reply.get('task_id')} queued: take updates from {_plain(reply.get('channel'), 270)} — "
            "accept it in the approval queue")
    return EXIT_OK


def cmd_update(ns: argparse.Namespace, ctx: Context) -> int:
    """H624: update the install to a trusted commit, through the hub's approval queue."""
    if ns.action == "repair" or (ns.action == "apply" and ns.offline):
        return _update_here(ns, ctx)
    if ns.action == "rollback" and ns.offline:
        from agents.core import hub_update_apply

        if not ns.yes:
            ctx.say("an offline rollback moves the checkout back and may restore data: add --yes")
            return EXIT_USAGE
        try:
            done = hub_update_apply.rollback_offline(
                None if ns.restore_data is None else ns.restore_data == "yes")
        except hub_update_apply.UpdateRefused as exc:
            ctx.say(f"refused: {exc.code}{' — ' + exc.detail if exc.detail else ''}")
            return EXIT_FAILED
        ctx.say(f"checkout moved back to {str(done.get('to') if done.get('kind') == 'rollback' else done.get('from'))[:12]}"
                + ("; the pre-update backup is staged for the next start" if done.get("data_restored") else "")
                + " — start Nerva again")
        if done.get("action_needed"):
            ctx.say(f"  action needed: {done['action_needed']}")
        return EXIT_OK if done.get("phase") in ("rolled_back_restarting", "rolled_back") else EXIT_FAILED
    client = ctx.client()
    if ns.action == "status":
        body = client.get("/api/admin/ops/update/receipts") or {}
        if ns.json:
            ctx.dump(body)
            return EXIT_OK
        trust = body.get("trust") or {}
        if trust.get("configured"):
            pinned = trust.get("commit") or ", ".join(trust.get("fingerprints") or [])
            ctx.say(f"trust: {trust.get('mode')} · {pinned}")
        else:
            ctx.say("trust: none — every apply is refused (`nerva update trust`)")
        flight = body.get("in_progress")
        lock = body.get("lock") or {}
        if lock.get("held") or lock.get("left"):
            ctx.say(f"lock: {_plain(lock.get('says') if lock.get('held') else lock['left'], 300)}")
        if flight:
            ctx.say(f"in progress: {flight.get('kind')} {str(flight.get('from'))[:12]} → "
                    f"{str(flight.get('to'))[:12]} ({flight.get('phase')})")
            if flight.get("action_needed"):
                ctx.say(f"  action needed: {flight['action_needed']}")
            elif flight.get("interrupted_at"):
                ctx.say(f"  cut off while {flight['interrupted_at']}")
            if restart := _restart_words(flight.get("restart_evidence")):
                ctx.say(f"  restart: {restart}")
        rows = (body.get("receipts") or [])[-10:]
        for row in rows:
            ctx.say(f"  {row.get('id')} {row.get('kind'):<8} {str(row.get('from'))[:12]} → "
                    f"{str(row.get('to'))[:12]} {row.get('result') or row.get('phase')}"
                    + (f" ({row.get('reason')})" if row.get("reason") else "")
                    + (f", cut off while {row['interrupted_at']}" if row.get("interrupted_at") else ""))
        if not flight and rows and (restart := _restart_words(rows[-1].get("restart_evidence"))):
            ctx.say(f"  restart: {restart}")
        if not flight and rows and rows[-1].get("detail"):
            ctx.say(f"  {_plain(rows[-1]['detail'], 300)}")
        if not flight and rows and rows[-1].get("action_needed"):
            ctx.say(f"  action needed: {rows[-1]['action_needed']}")
        if not flight and not rows:
            ctx.say("no update is recorded on this install")
        return EXIT_OK
    if ns.action == "channel":
        return _update_channel(ns, ctx, client)
    if ns.action == "plan":
        query = urlencode({"ref": ns.ref}) if ns.ref else ""
        body = client.get("/api/admin/ops/update/plan" + (f"?{query}" if query else "")) or {}
        if ns.json:
            ctx.dump(body)
            return EXIT_OK
        ctx.say(f"{str(body.get('from'))[:12]} ({body.get('from_version')}) → {str(body.get('to'))[:12]} "
                f"({body.get('to_version')}) · {'about ' if body.get('commit_count_exact') is False else ''}"
                f"{body.get('commit_count')} commit(s), {body.get('file_count')} file(s)")
        verdict = body.get("verdict") or {}
        ctx.say(f"  trust: {'verified (' + str(verdict.get('how')) + ')' if verdict.get('trusted') else verdict.get('reason') or 'unchecked'}")
        deps = body.get("dependencies") or {}
        ctx.say(f"  dependencies: {deps.get('command') or 'lock unchanged'}")
        ctx.say(f"  migrations: {', '.join(body.get('migrations') or []) or 'none expected'}")
        for commit in (body.get("commits") or [])[:20]:
            ctx.say(f"    {str(commit.get('sha'))[:12]} {commit.get('subject', '')}")
        if body.get("refused"):
            ctx.say(f"  refused: {', '.join(body['refused'])}")
            return EXIT_FAILED
        ctx.say("  can apply: `nerva update apply` queues the approval card")
        return EXIT_OK
    if ns.action == "apply":
        reply = client.post("/api/admin/ops/update/apply",
                            {**({"ref": ns.ref} if ns.ref else {}), "dirty_policy": "stash" if ns.stash else "refuse"}) or {}
        ctx.say(f"approval card #{reply.get('task_id')} queued: update {str(reply.get('from'))[:12]} → "
                f"{str(reply.get('to'))[:12]} — accept it in the approval queue")
        return EXIT_OK
    if ns.action == "rollback":
        body = {} if ns.restore_data is None else {"restore_data": ns.restore_data == "yes"}
        reply = client.post("/api/admin/ops/update/rollback", body) or {}
        plan = reply.get("plan") or {}
        ctx.say(f"approval card #{reply.get('task_id')} queued: roll back to {str(plan.get('to'))[:12]}"
                f"{' and restore ' + str(plan.get('backup')) if plan.get('restore_data') else ''} — accept it "
                f"in the approval queue")
        return EXIT_OK
    # trust
    if ns.pin:
        body = {"mode": "pinned", "commit": ns.pin}
    elif ns.ssh_key:
        body = {"mode": "ssh", "principal": ns.principal,
                "keys": [Path(path).read_text(encoding="utf-8").strip() for path in ns.ssh_key]}
    else:
        body = {"mode": "gpg", "public_key": Path(ns.gpg_key).read_text(encoding="utf-8"),
                "fingerprints": ns.fingerprint}
    reply = client.post("/api/admin/ops/update/trust", body) or {}
    ctx.say(f"approval card #{reply.get('task_id')} queued: pin update trust ({reply.get('mode')}) — accept it "
            f"in the approval queue")
    return EXIT_OK


def cmd_lsp(ns: argparse.Namespace, ctx: Context) -> int:
    """H055: language servers, through the hub (it owns the running processes)."""
    client = ctx.client()
    if ns.action == "install":
        reply = client.post("/api/codeintel/lsp/install", {"server": ns.server}) or {}
        ctx.say(f"approval card #{reply.get('task_id')} queued: install {reply.get('server')} "
                f"({', '.join(reply.get('packages') or [])}) — accept it in the approval queue")
        return EXIT_OK
    if ns.action in ("trust", "untrust"):
        reply = client.post("/api/codeintel/lsp/trust",
                            {"root": ns.root, "trusted": ns.action == "trust"}) or {}
        if ns.action == "trust":
            ctx.say(f"language servers may start in {reply.get('root')}")
        else:
            ctx.say(f"{reply.get('root')} no longer trusted; stopped {reply.get('stopped', 0)} server(s)")
        return EXIT_OK
    if ns.action == "definition":
        found = client.post("/api/codeintel/lsp/definition",
                            {"path": os.path.abspath(ns.path), "line": ns.line, "column": ns.column}) or {}
        for place in found.get("places") or []:
            ctx.say(str(place.get("location")))
        if found.get("elsewhere"):
            ctx.say(f"{found['elsewhere']} more outside {found.get('root')} (a library or the language itself)")
        if not found.get("places") and not found.get("elsewhere"):
            ctx.say("the server knows no definition for that place")
            return EXIT_FAILED
        return EXIT_OK
    if ns.action == "clear":
        client.request("DELETE", f"/api/codeintel/lsp/install/{quote(ns.server, safe='')}")
        ctx.say(f"install record for {ns.server} cleared")
        return EXIT_OK
    if ns.action == "install-all":
        status = client.get("/api/codeintel/lsp/status") or {}
        asked: set[tuple] = set()
        for row in status.get("servers") or []:
            packages = tuple((row.get("recipe") or {}).get("packages") or [])
            if row.get("available") or not row.get("installable") or packages in asked:
                continue
            asked.add(packages)   # one card per package (json/css/html share one)
            try:
                reply = client.post("/api/codeintel/lsp/install", {"server": row.get("id")}) or {}
                ctx.say(f"  card #{reply.get('task_id')}: {row.get('id')} ({', '.join(packages)})")
            except HubUnavailable:
                raise
            except HubError as exc:
                ctx.say(f"  {row.get('id')}: {exc.reason}")
        if not asked:
            ctx.say("every installable server is already installed")
        return EXIT_OK
    if ns.action in ("start", "restart"):
        body = {"server": ns.server, **({"root": ns.root} if ns.root else {})}
        if ns.action == "restart":
            client.post("/api/codeintel/lsp/stop", body)
        row = (client.post("/api/codeintel/lsp/start", body) or {}).get("running") or {}
        ctx.say(f"{row.get('server')} running for {row.get('root')} (pid {row.get('pid')}, "
                f"isolation {row.get('isolation')})")
        return EXIT_OK
    if ns.action == "stop":
        body = {k: v for k, v in (("server", ns.server), ("root", ns.root)) if v}
        reply = client.post("/api/codeintel/lsp/stop", body) or {}
        ctx.say(f"stopped {reply.get('stopped', 0)} server(s)")
        return EXIT_OK
    status = client.get("/api/codeintel/lsp/status") or {}
    servers = status.get("servers") or []
    if ns.action == "which":
        row = next((s for s in servers if s.get("id") == ns.server), None)
        if row is None:
            ctx.say(f"unknown server: {ns.server}")
            return EXIT_USAGE
        if not row.get("available"):
            ctx.say(f"{ns.server}: not installed")
            return EXIT_FAILED
        ctx.say(f"{row.get('binary')} ({row.get('source')})")
        return EXIT_OK
    if ns.action == "list":
        for row in servers:
            recipe = row.get("recipe") or {}
            how = (", ".join(recipe.get("packages") or []) + f" via {recipe.get('kind')}"
                   if row.get("installable") else (recipe.get("hint") or "manual"))
            found = f"found ({row.get('source')})" if row.get("available") else "not installed"
            if row.get("disabled"):
                found = "disabled"
            ctx.say(f"  {row.get('id'):<16} {'/'.join(row.get('languages') or []):<34} {found:<18} {how}")
        return EXIT_OK
    if getattr(ns, "json", False):
        ctx.dump(status)
        return EXIT_OK
    state = "on" if status.get("enabled") else "off (JARVIS_LSP=0)"
    ctx.say(f"diagnostics on write: {state} · isolation: {status.get('isolation')} · "
            f"idle kill after {status.get('idle_seconds')}s · tools: {status.get('tools_dir')}")
    if not status.get("can_start", True):
        ctx.say("  no server will start: this computer has no sandbox that works for one (Linux: bubblewrap, "
                "macOS: sandbox-exec, Windows: AppContainer) and NERVA_LSP_REQUIRE_SANDBOX is on "
                "(set it to 0 to run servers with limits only)")
    elif not status.get("sandboxed", True):
        ctx.say("  warning: no sandbox — servers run with resource limits and a scrubbed environment only")
    ctx.say(f"  available: {', '.join(s['id'] for s in servers if s.get('available')) or 'none'}")
    trusted = [row.get("root") for row in status.get("trusted_workspaces") or []]
    ctx.say(f"  trusted workspaces: {', '.join(trusted) or 'none (`nerva lsp trust <git root>`)'}")
    for row in status.get("running") or []:
        ctx.say(f"  running  {row.get('server'):<16} {row.get('root')} pid {row.get('pid')} "
                f"({row.get('diagnostics_served')} checks)")
        if row.get("warning"):
            ctx.say(f"           warning: {row.get('warning')}")
    for row in status.get("broken") or []:
        ctx.say(f"  broken   {row.get('server'):<16} {row.get('root')}: {row.get('reason')} "
                f"(retry in {row.get('retry_in')}s)")
    return EXIT_OK


_RUN_ID = re.compile(r"^[A-Za-z0-9_-]{1,64}$")


def cmd_company(ns: argparse.Namespace, ctx: Context) -> int:
    """H464 — read the work runs, and let a parked one go.

    There is no verb that starts a run, for the same reason there is no route: a run
    opens only on a goal the owner approved in the decision inbox (``nerva goal
    propose`` only asks for one, H462). ``clear-wait`` grants nothing — the run goes
    back to the cadence it was already approved for.
    """
    client = ctx.client()
    if ns.action == "list":
        reply = client.get("/api/company/runs")
        runs = reply.get("runs") if isinstance(reply, dict) else None
        if not isinstance(runs, list):
            ctx.err.write("unexpected reply from the hub: no list of runs in it\n")
            return EXIT_FAILED
        if ns.json:
            ctx.dump(reply)
        elif not runs:
            ctx.say(str(reply.get("reason") or "no work runs"))
        else:
            for run in runs:
                ctx.say(f"{run.get('run_id')}  {run.get('status')}  {run.get('headline')}")
        return EXIT_OK
    if not _RUN_ID.match(ns.run_id or ""):
        ctx.err.write(f"not a run id: {ns.run_id!r} (letters, digits, _ and -)\n")
        return EXIT_USAGE
    reply = client.post(f"/api/company/runs/{ns.run_id}/barrier/clear")
    if ns.json:
        ctx.dump(reply)
    else:
        reply = reply if isinstance(reply, dict) else {}
        # ``cleared`` is what this call did; a newer wait that raced it is named
        # rather than reported as "no barrier" (H464 review F8).
        if reply.get("cleared"):
            ctx.say("cleared")
        elif reply.get("waiting_on"):
            ctx.say(f"not cleared: it is now waiting on {reply['waiting_on']}")
        else:
            ctx.say("no barrier")
    return EXIT_OK


def cmd_goal(ns: argparse.Namespace, ctx: Context) -> int:
    """H462 — say "goal: ..." from the shell.

    ``propose`` sends the goal to the hub's one front door (``POST
    /api/company/goals``, the same as ``/goal`` in chat): the card crosses the Action
    Kernel and waits in the decision inbox, and a run opens only when it is accepted
    there. ``subgoal`` adds a criterion to a running goal, which only narrows it.
    """
    client = ctx.client()
    if ns.action == "propose":
        lines = list(ns.lines)
        if lines == ["-"]:
            lines = ctx.inp.read().splitlines()
        text = "\n".join(line for line in lines if line.strip())
        if not text.strip():
            ctx.err.write("no goal given\n")
            return EXIT_USAGE
        reply = client.post("/api/company/goals", {"text": text})
        if ns.json:
            ctx.dump(reply)
            return EXIT_OK
        reply = reply if isinstance(reply, dict) else {}
        ctx.say(f"proposed as task {reply.get('task_id')}: decide it in the decision inbox "
                "(nerva approvals list); nothing runs until you accept it")
        for line in reply.get("card") or ():
            ctx.say(f"  {line}")
        return EXIT_OK
    if not _RUN_ID.match(ns.run_id or ""):
        ctx.err.write(f"not a run id: {ns.run_id!r} (letters, digits, _ and -)\n")
        return EXIT_USAGE
    criterion = " ".join(ns.criterion).strip()
    reply = client.post(f"/api/company/runs/{ns.run_id}/subgoals", {"text": criterion})
    if ns.json:
        ctx.dump(reply)
        return EXIT_OK
    added = reply.get("subgoal") if isinstance(reply, dict) else None
    added = added if isinstance(added, dict) else {}
    ctx.say(f"added {added.get('id')}: {added.get('describe')}")
    return EXIT_OK


_PAIRING_STATUSES = ("allowed", "pending", "blocked")
#: Where a hook may deliver (agents/core/webhooks.py DELIVER_CHOICES), spelled here so the
#: parser builds without importing the hub.
_WEBHOOK_DESTINATIONS = ("log", "telegram", "voice", "github_review")
_WEBHOOK_PATH = "/api/webhooks"


def cmd_setup(ns: argparse.Namespace, ctx: Context) -> int:
    from .setup_cmd import run

    return run(ns, ctx)


def cmd_channels(ns: argparse.Namespace, ctx: Context) -> int:
    from .channels import cmd_channels as run

    return run(ns, ctx)


def cmd_pairing(ns: argparse.Namespace, ctx: Context) -> int:
    """H051 — approve or revoke who may talk to the agent over a DM channel.

    The same admin routes the HUD's SENDER PAIRING card uses
    (agents/core/routers/pairing.py). ``revoke`` is the store's ``unpair``: the
    record goes, so an approved sender is back to unknown (held for approval on its
    next message) and a blocked one may ask again. ``clear-pending`` is a bulk
    reject and only previews unless ``--confirm`` is given — the CLI's counterpart
    of the HUD's two-step confirm.
    """
    client = ctx.client()
    if ns.action == "list":
        path = "/api/channels/pairing"
        if ns.status:
            path += "?" + urlencode({"status": ns.status})
        reply = client.get(path)
        senders = reply.get("senders") if isinstance(reply, dict) else None
        if not isinstance(senders, list):
            ctx.err.write("unexpected reply from the hub: no list of senders in it\n")
            return EXIT_FAILED
        if ns.json:
            ctx.dump(reply)
            return EXIT_OK
        summary = reply.get("summary") if isinstance(reply.get("summary"), dict) else {}
        if summary:
            state = "on" if summary.get("enabled") else "off (every sender passes)"
            ctx.say(f"pairing {state} · " + " · ".join(
                f"{int(summary.get(name) or 0)} {name}" for name in _PAIRING_STATUSES))
            locked_s = summary.get("code_locked_for_s")
            if type(locked_s) is int and locked_s > 0:      # whole seconds, from the hub
                # H497: a locked-out sender is answered like one with a wrong code, on
                # purpose, so this is where the owner reads that the lock is on.
                ctx.say(f"pairing code locked for {(locked_s + 59) // 60} more min after too "
                        "many wrong codes: every code is ignored until then; approve a sender "
                        "by hand, or set a new code to end the lock")
        if not senders:
            ctx.say("no senders" + (f" with status {ns.status}" if ns.status else ""))
        for sender in senders:
            if not isinstance(sender, dict):
                continue
            name = sender.get("name") or ""
            label = f"  {name}" if name and name != sender.get("sender_id") else ""
            ctx.say(f"{sender.get('channel')}  {sender.get('sender_id')}  {sender.get('status')}{label}")
        return EXIT_OK
    if ns.action == "clear-pending":
        if not ns.confirm:
            reply = client.get("/api/channels/pairing?" + urlencode({"status": "pending"}))
            senders = reply.get("senders") if isinstance(reply, dict) else None
            count = len(senders) if isinstance(senders, list) else 0
            ctx.say(f"would drop {count} pending request(s); nobody is blocked and they may ask again. "
                    "Rerun with --confirm to drop them.")
            return EXIT_OK
        reply = client.post("/api/channels/pairing/clear-pending")
        reply = reply if isinstance(reply, dict) else {}
        if ns.json:
            ctx.dump(reply)
        else:
            # ``audited: false`` is said, so a cleared inbox never implies an audit row.
            ctx.say(f"cleared {int(reply.get('cleared') or 0)} pending"
                    + (" · not audited" if reply.get("audited") is False else ""))
        return EXIT_OK
    body = {"channel": ns.channel, "sender_id": ns.sender_id,
            "action": "approve" if ns.action == "approve" else "unpair"}
    if ns.action == "approve" and ns.name:
        body["name"] = ns.name
    reply = client.post("/api/channels/pairing/decide", body)
    reply = reply if isinstance(reply, dict) else {}
    who = f"{ns.channel}:{ns.sender_id}"
    if ns.action == "revoke" and not reply.get("unpaired"):
        ctx.err.write(f"no pairing record for {who}; nothing to revoke\n")
        return EXIT_FAILED
    if ns.action == "approve" and reply.get("status") != "allowed":
        ctx.err.write(f"the hub did not approve {who}: {reply}\n")
        return EXIT_FAILED
    if ns.json:
        ctx.dump(reply)
    else:
        ctx.say(f"approved {who}" if ns.action == "approve" else f"revoked {who}")
    return EXIT_OK


#: H422 — a reset's ``--target`` and the stores each erases (``memory_tool.RESET_TARGETS``).
_MEMORY_RESET_TARGETS = ("all", "memory", "user")
_MEMORY_STORES = {"all": ("memory", "user"), "memory": ("memory",), "user": ("user",)}
#: Both rings' lock waits on the hub (``cognition.memory.CLEAR_LOCK_TIMEOUT_S`` each), and a margin.
_MEMORY_RESET_TIMEOUT_S = 75.0


def _memory_store_line(target: str, store: Mapping[str, Any]) -> str:
    line = (f"  {target} ({store.get('label') or target}): {int(store.get('entries') or 0)}/"
            f"{store.get('cap')} entries · {int(store.get('chars') or 0)}/{store.get('char_budget')} chars"
            f" · {int(store.get('bytes') or 0):,} bytes on disk")
    if store.get("omitted"):
        line += f" · {int(store['omitted'])} older not shown (over the budget)"
    if store.get("blocked"):
        line += f" · {int(store['blocked'])} blocked as prompt-injection"
    return line


def _memory_erases(target: str, store: Mapping[str, Any]) -> str:
    line = (f"  - {target} ({store.get('label') or target}): {int(store.get('entries') or 0)} entries,"
            f" {int(store.get('bytes') or 0):,} bytes")
    extra = []
    if store.get("copies"):
        extra.append(f"{int(store['copies'])} hand-edit copies ({int(store.get('copies_bytes') or 0):,} bytes)")
    if store.get("undo_writes"):
        extra.append(f"{int(store['undo_writes'])} undoable writes")
    return line + (f", and {' and '.join(extra)}" if extra else "")


def _memory_holds(store: Any) -> bool:
    return isinstance(store, Mapping) and any(
        int(store.get(key) or 0) for key in ("entries", "copies", "undo_writes"))


def _memory_switch(client: Any, ctx: Context, on: bool, as_json: bool) -> int:
    """H422 — ``nerva memory off|on``: post the switch, then reread the status, and claim
    only what the hub reports."""
    reply = client.post("/api/memory/switch", {"enabled": on})
    status = client.get("/api/memory")
    status = status if isinstance(status, dict) else {}
    enabled = status.get("enabled") is True
    if as_json:
        ctx.dump({"switch": reply, "status": status})
        return EXIT_OK if enabled is on else EXIT_FAILED
    if not on:
        if enabled:
            ctx.err.write("memory is still on: the hub saved the switch but still reads it as on; "
                          "check again with `nerva memory` in 30 s\n")
            return EXIT_FAILED
        ctx.say("memory off: from the next turn no prompt carries the agent notes or the user profile, "
                "the memory tool refuses and the background review and reflection add nothing to them; "
                "nothing was erased (the stores stay on disk). "
                "Turn it back on with: nerva memory on")
        return EXIT_OK
    if enabled:
        tail = ", but safe mode leaves it out of every prompt" if status.get("safe_mode") else ""
        ctx.say(f"memory on: the next turn's prompt carries the agent notes and the user profile{tail}")
        return EXIT_OK
    if status.get("switch") is True and status.get("cognition") is False:
        ctx.err.write("the switch is on, but memory stays off: cognition.enabled and cognition.memory_enabled "
                      "must be on too (nerva config set, or a product posture that sets them)\n")
    elif status.get("available") is False:
        ctx.err.write("memory is not available on this hub (no cognition module)\n")
    else:
        ctx.err.write("memory is still off: the hub saved the switch but still reads it as off; "
                      "check again with `nerva memory` in 30 s\n")
    return EXIT_FAILED


#: One held row on the terminal; ``--json`` prints whatever is longer.
_MEMORY_HELD_CHARS = 4000


def _memory_held_lines(record: Mapping[str, Any]) -> list[str]:
    """A held proposal as the owner decides it: who, why, and every change in full."""
    def said(key: str) -> str:
        return _plain(record.get(key) or "unknown")

    lines = [f"{said('id')} · {said('origin')} · {said('status')} · {said('reason')}"
             + (" · from content you did not write" if record.get("tainted") else "")]
    # In full: the file is what tells the owner whose words these are.
    lines += [f"  from {_plain(item.get('source'))}: {_plain(item.get('file'), _MEMORY_HELD_CHARS)}"
              for item in record.get("imported") or [] if isinstance(item, Mapping)]
    for op in record.get("operations") or []:
        if not isinstance(op, Mapping):
            continue
        shown = {key: value for key, value in op.items() if key not in ("target", "action", "text", "outcome")}
        text = _plain(op.get("text") or "", _MEMORY_HELD_CHARS)
        cut = len(str(op.get("text") or "")) > _MEMORY_HELD_CHARS
        lines.append(f"  {_plain(op.get('target'))}{' ' + _plain(op['action']) if op.get('action') else ''}: {text}"
                     + (" (cut; --json shows all of it)" if cut else ""))
        for key, value in shown.items():
            raw = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
            lines.append(f"    {_plain(key)}: {_plain(raw, _MEMORY_HELD_CHARS)}"
                         + (" (cut; --json shows all of it)" if len(raw) > _MEMORY_HELD_CHARS else ""))
        if op.get("outcome"):
            lines.append(f"    outcome: {_plain(op['outcome'])}")
    return lines


def _memory_review(ns: argparse.Namespace, client: Any, ctx: Context, as_json: bool) -> int:
    """H488 — ``nerva memory pending | approve | reject | approval``: the admin routes the
    Long-Term Memory panel uses, so a change held from any surface is decided from the
    terminal too. What is printed is what the hub answered, never what was asked for."""
    if ns.action == "approval" and ns.value:
        reply = client.post("/api/memory/approval", {"enabled": ns.value == "on"})
        if as_json:
            ctx.dump(reply)
        now = reply.get("write_approval") if isinstance(reply, dict) else None
        if now is not (ns.value == "on"):
            ctx.err.write("memory write approval was not changed; run `nerva memory approval` to read it\n")
            return EXIT_FAILED
        if not as_json:
            ctx.say(f"memory write approval is now {ns.value}")
        return EXIT_OK
    if ns.action in ("approve", "reject"):
        from urllib.parse import quote

        approved = ns.action == "approve"
        # An approved change is written before the hub answers; a store may be slow.
        reply = client.post(f"/api/memory/proposals/{quote(ns.proposal, safe='')}/decide",
                            {"approved": approved}, timeout=130.0)
        reply = reply if isinstance(reply, dict) else {}
        done = reply.get("applied") is True if approved else reply.get("status") == "rejected"
        if as_json:
            ctx.dump(reply)
            return EXIT_OK if done else EXIT_FAILED
        proposal = reply.get("proposal") if isinstance(reply.get("proposal"), Mapping) else {}
        outcomes = [_plain(op.get("outcome")) for op in proposal.get("operations") or []
                    if isinstance(op, Mapping) and op.get("outcome")]
        told = f" ({', '.join(outcomes)})" if outcomes else ""
        if done:
            ctx.say(f"{_plain(ns.proposal)}: approved{told}" if approved
                    else f"{_plain(ns.proposal)}: rejected; nothing was written")
            return EXIT_OK
        why = told or f": {_plain(reply.get('reason') or reply.get('status') or 'unknown')}"
        if proposal.get("imported") and outcomes and set(outcomes) <= {"memory_off", "refused"}:
            why += "; the fact still waits under a new ID (nerva memory pending)"
        ctx.err.write(f"{_plain(ns.proposal)}: {ns.action} did not take effect{why}\n")
        return EXIT_FAILED
    body = client.get("/api/memory/proposals")
    if not isinstance(body, dict) or not isinstance(body.get("pending"), list):
        ctx.err.write("unexpected reply from the hub: no held memory writes in it\n")
        return EXIT_FAILED
    if as_json:
        ctx.dump(body)
        return EXIT_OK
    gate = body.get("write_approval")
    ctx.say(f"memory write approval: {'on' if gate is True else 'off' if gate is False else 'unknown'}")
    if ns.action == "approval":
        return EXIT_OK
    if body.get("available") is False:
        ctx.err.write("held memory writes are not available on this hub\n")
        return EXIT_FAILED
    if not body["pending"]:
        ctx.say("no memory writes are waiting for you")
    for record in body["pending"]:
        for line in _memory_held_lines(record) if isinstance(record, Mapping) else ():
            ctx.say(line)
    imports = body.get("imports") if isinstance(body.get("imports"), Mapping) else {}
    if imports.get("error"):
        ctx.say("what `nerva import` queued could not be read now (imports/imports.db in this profile's data folder)")
    elif imports.get("waiting"):
        ctx.say(f"{_plain(imports['waiting'])} more imported fact(s) wait; they are listed as you decide these")
    if body["pending"]:
        ctx.say("decide with: nerva memory approve <id> | nerva memory reject <id>")
    return EXIT_OK


_PROVIDER_SOURCES = {"setting": "chosen in the settings", "VECTOR_BACKEND": "from VECTOR_BACKEND",
                     "default": "the default", "unreadable": "the saved choice cannot be read, so none"}


def _memory_provider(ns: argparse.Namespace, ctx: Context) -> int:
    """H045 — the store behind search memory: what the running hub uses, what its next start
    will use, and a checked change of it. Works on this machine's settings, like ``nerva
    config set``, so a store can be switched off while the hub is down too."""
    from agents.core.env_provenance import load_hub_env
    from agents.core.memory import provider_check

    if ns.gone is not None:
        if ns.choice or ns.allow or ns.revoke or ns.force:
            ctx.err.write("--gone stands alone: nerva memory provider --gone HOST:PORT\n")
            return EXIT_USAGE
        return _memory_gone(ns, ctx)
    if ns.yes:
        ctx.err.write("--yes goes with --gone.\n")
        return EXIT_USAGE
    load_hub_env()                          # QDRANT_URL and EMBED_* may be only in .env
    if ns.revoke:
        if ns.choice or ns.allow:
            ctx.err.write("--revoke stands alone: nerva memory provider --revoke\n")
            return EXIT_USAGE
        return _memory_revoke(ctx)
    if ns.allow and ns.choice != "qdrant":
        ctx.err.write("--allow names the address of a service: use it with qdrant\n")
        return EXIT_USAGE
    if ns.choice:
        from agents.core.memory import providers
        from agents.core.settings_db import get_value, put_category

        before = get_value(*providers.CONSENT, "")
        if ns.allow:
            host = providers.host_of(providers.address(ns.choice))
            if ns.allow.strip().lower() != host:
                ctx.err.write(f"QDRANT_URL points at {host}, not at {ns.allow}. Nothing was changed.\n")
                return EXIT_FAILED
            put_category("memory", {"provider_consent": host})
        problem = provider_check.why_not(ns.choice)
        if problem and not ns.force:
            if ns.allow:
                providers.put_back(before, host)
            ctx.err.write(f"{problem}\nNothing was changed. --force saves it anyway.\n")
            return EXIT_FAILED
        code = cmd_config(argparse.Namespace(action="set", name=provider_check.SETTING, value=ns.choice,
                                             force=False, json=False), ctx)
        if code != EXIT_OK:
            return code
        if problem:
            ctx.say(f"Warning: {problem}")
        ctx.say("Nothing was erased. Search memory finds nothing until you choose a store again."
                if ns.choice == "off" else
                "What is stored in another place is not moved: it is found again when you go back to it. "
                "To take it along while the hub runs: nerva memory move " + (ns.choice if ns.choice == "qdrant" else "sqlite"))
        return EXIT_OK
    saved, source = provider_check.next_start()
    problem = provider_check.why_not("environment" if source == "VECTOR_BACKEND" and saved == "qdrant" else saved)
    try:
        status = ctx.client().get("/api/memory")
    except HubError as exc:
        status, why = None, exc.reason
    status = status if isinstance(status, Mapping) else None
    used = status.get("vector_backend") if status is not None else None
    if ns.json:
        ctx.dump({"running": used, "hub": status is not None, "next_start": saved, "source": source,
                  "restart_needed": status is not None and used != saved, "problem": problem})
        return EXIT_OK
    if status is None:
        ctx.say(f"in use now: unknown ({why})")
    else:
        where = status.get("vector_destination")
        ctx.say(f"in use now: {used or 'none, it could not be opened'}"
                + (f" · {where['store']}" if isinstance(where, Mapping) and isinstance(where.get("store"), str) else "")
                + (f" · {status['vector_problem']}" if status.get("vector_problem") else ""))
    ctx.say(f"next start: {saved} ({_PROVIDER_SOURCES[source]})"
            + (". Restart the hub to apply it" if status is not None and used != saved else ""))
    if problem:
        ctx.say(f"check: {problem}")
    return EXIT_OK


def _memory_revoke(ctx: Context) -> int:
    """H600 — ``nerva memory provider --revoke``: the running hub reads the yes before each request. It is
    asked whether it was started with one of its own, which this terminal cannot see."""
    from agents.core.managed_scope import ManagedRefused
    from agents.core.memory import providers

    try:
        was, environment = providers.withdraw()
    except ManagedRefused as exc:
        ctx.err.write(f"memory.provider_consent was not changed: {exc}\n")
        return EXIT_FAILED
    unasked = ""
    try:
        listed = ctx.client().get("/api/memory/providers")
        environment |= any(row.get("agreed") == "environment" for row in listed.get("providers", ()))
    except HubError as exc:
        unasked = (f"The hub was not asked ({exc.reason}). One that was started with VECTOR_BACKEND=qdrant in its own "
                   "environment has a yes there too, and goes on sending.")
    if environment:
        ctx.err.write("VECTOR_BACKEND in the hub's own environment names the service, and that is a yes too. To stop: "
                      "nerva memory move sqlite, or take that line out and restart the hub.\n")
        return EXIT_FAILED
    ctx.say(f"Nothing more is sent to {was}. What it already holds stays there and is not searched. To bring it back "
            "and erase it there: nerva memory move sqlite" if was else "You had agreed to no address. Nothing was changed.")
    if unasked:
        ctx.say(unasked)
    return EXIT_OK


def _memory_gone(ns: argparse.Namespace, ctx: Context) -> int:
    """``nerva memory provider --gone``: the hub forgets a service that never comes back."""
    client = ctx.client()
    if not ns.yes:
        ctx.say(f"Nerva forgets {ns.gone} and what it still had to delete there. If that service ever starts again, it has "
                "every text it had: Nerva does not delete them any more, and you have to.")
        if not _typed_yes(ctx):
            ctx.say("\nCancelled — nothing was changed.")
            return EXIT_FAILED
    try:
        done = client.post("/api/memory/provider/gone", {"address": ns.gone})
    except HubError as exc:
        if exc.status in (401, 403):
            raise
        ctx.err.write(f"{exc.reason}\n")
        return EXIT_FAILED
    if ns.json:
        ctx.dump(done)
        return EXIT_OK
    for row in done["given_up"]:
        owed = row["deletions_owed"]
        ctx.say(f"Given up: {row['address']}" + (f", with {owed} deletion{'' if owed == 1 else 's'} it never did" if owed else "")
                + ". Deletions do not wait for it any more.")
    return EXIT_OK


def _typed_yes(ctx: Context) -> bool:
    ctx.out.write("Type 'yes' to confirm: ")
    if callable(getattr(ctx.out, "flush", None)):
        ctx.out.flush()
    try:
        answer = ctx.inp.readline() if ctx.inp is not None else ""
    except (EOFError, KeyboardInterrupt):
        answer = ""
    return (answer or "").strip().lower() == "yes"


def _memory_move(ns: argparse.Namespace, ctx: Context) -> int:
    """H432 — ``nerva memory move``: the hub does it live and says what it checked."""
    client = ctx.client()
    listed = client.get("/api/memory/providers")
    used = listed.get("in_use") if isinstance(listed, dict) else None
    if used == ns.to:
        ctx.err.write(f"Search memory is already in {ns.to}.\n")
        return EXIT_FAILED
    if not ns.yes:
        ctx.say(f"This copies every text of search memory from {used or 'where it is'} to {ns.to}, checks that it answers "
                "the same there, and erases the old copy.")
        if not _typed_yes(ctx):
            ctx.say("\nCancelled — nothing was moved.")
            return EXIT_FAILED
    try:
        done = client.post("/api/memory/provider/move", {"provider": ns.to, "allow": ns.allow or ""})
    except HubError as exc:
        if exc.status in (401, 403):
            raise
        ctx.err.write(f"{exc.reason}\n")
        return EXIT_FAILED
    if ns.json:
        ctx.dump(done)
        return EXIT_OK if done.get("erased") else EXIT_FAILED
    ctx.say(f"moved from {done.get('from')} to {done['to']}: {done['copied']} texts"
            + (f", {done['same']} of {done['asked']} searches answered the same" if done["asked"] else "")
            + (f"; {done['without_vector']} are found by their words until the embedding model reads them"
               if done["without_vector"] else ""))
    if not done["erased"]:
        ctx.err.write(f"The old copy is not gone yet: {done['still_there']}\n")
        return EXIT_FAILED
    ctx.say("The old copy is erased. No restart is needed.")
    return EXIT_OK


def cmd_memory(ns: argparse.Namespace, ctx: Context) -> int:
    """H422 — the long-term memory every prompt carries (the agent notes and the user
    profile: LivingMemory's core rings), over the hub's routes.

    ``status`` (the default) reads ``GET /api/memory``: whether the core block reaches the
    prompt and the memory tool can write, and per store its entries, characters against
    the section budget and bytes on disk. ``reset`` shows what it would erase, asks for a
    typed ``yes`` unless ``--yes``, and posts ``POST /api/memory/reset`` (admin; the hub
    records it in the intent log). ``off`` / ``on`` post the owner's memory switch
    (``POST /api/memory/switch``, admin), which no product posture overrides; nothing is
    erased. Each then rereads ``GET /api/memory`` and says what the hub really does: it
    fails when memory is not in the state asked for.
    """
    if ns.action == "provider":
        return _memory_provider(ns, ctx)
    if ns.action == "move":
        return _memory_move(ns, ctx)
    client = ctx.client()
    action = ns.action or "status"
    as_json = bool(getattr(ns, "json", False))
    if action in ("off", "on"):
        return _memory_switch(client, ctx, action == "on", as_json)
    if action in ("pending", "approve", "reject", "approval"):
        return _memory_review(ns, client, ctx, as_json)
    status = client.get("/api/memory")
    stores = status.get("stores") if isinstance(status, dict) else None
    if not isinstance(stores, dict):
        ctx.err.write("unexpected reply from the hub: no memory stores in it\n")
        return EXIT_FAILED
    if action == "status":
        if as_json:
            ctx.dump(status)
            return EXIT_OK
        if "vector_backend" in status:
            backend = status["vector_backend"]
            destination = status.get("vector_destination")
            if backend == "off":
                ctx.say("vector recall: off")
            elif backend in ("memory", "sqlite", "qdrant"):
                line = f"vector recall: {backend}"
                if isinstance(destination, Mapping):
                    if isinstance(destination.get("store"), str):
                        line += f" · {destination['store']}"
                    if isinstance(destination.get("embedding"), str):
                        line += f" · embedding: {destination['embedding']}"
                else:
                    line += " · configured store/embedding unavailable"
                ctx.say(line)
            else:
                ctx.say("vector recall: unavailable")
        turns = status.get("turn_indexing")
        if isinstance(turns, Mapping) and turns.get("held") is True:
            ctx.say("turn indexing: held back while memory write approval is on "
                    f"({int(turns.get('withheld') or 0)} turn(s) not indexed since the hub started)")
        if isinstance(turns, Mapping) and turns.get("untrusted"):
            ctx.say(f"turn indexing: {int(turns['untrusted'])} turn(s) from outside, or in a conversation "
                    "that is not clean, left out since the hub started")
        if not status.get("available"):
            ctx.say("memory: not available on this hub (no cognition module)")
            return EXIT_OK
        if not status.get("enabled"):
            why = ("switched off by the owner (nerva memory on brings it back)" if status.get("switch") is False
                   else "cognition.enabled and cognition.memory_enabled must both be on")
            state = f"off ({why}); the stores stay on disk"
        elif status.get("safe_mode"):
            state = "on, but safe mode leaves it out of every prompt and the memory tool refuses"
        else:
            state = ("on · the prompt carries it · the memory tool "
                     + ("writes in owner turns" if status.get("tool") else "is not offered (llm.tool_loop_enabled off)"))
        ctx.say(f"memory: {state}")
        for target in ("memory", "user"):
            if isinstance(stores.get(target), Mapping):
                ctx.say(_memory_store_line(target, stores[target]))
        if status.get("drift"):
            ctx.say(f"note: {status['drift']}")
        return EXIT_OK
    targets = _MEMORY_STORES[ns.target]
    holding = [target for target in targets if _memory_holds(stores.get(target))]
    if not holding:
        ctx.say("Nothing to reset — the selected memory is empty.")
        return EXIT_OK
    if not as_json or not ns.yes:
        ctx.say("This will permanently erase:")
        for target in holding:
            ctx.say(_memory_erases(target, stores[target]))
    if not ns.yes and not _typed_yes(ctx):
        ctx.say("\nCancelled — nothing was erased.")
        return EXIT_FAILED
    # The hub waits up to 30 s for each ring's lock (CoreMemory.clear) before it answers.
    reply = client.post("/api/memory/reset", {"target": ns.target, "confirm": "RESET"},
                        timeout=_MEMORY_RESET_TIMEOUT_S)
    reply = reply if isinstance(reply, dict) else {}
    if as_json:
        ctx.dump(reply)
        return EXIT_OK if reply.get("ok") is True else EXIT_FAILED
    erased = reply.get("erased") if isinstance(reply.get("erased"), dict) else {}
    for target, count in erased.items():
        label = (stores.get(target) or {}).get("label") or target
        ctx.say(f"  erased {target} ({label}): {int(count or 0)} entries")
    if reply.get("ok") is not True:
        ctx.err.write(f"not erased: {', '.join(reply.get('not_erased') or []) or 'unknown'}; run the reset again\n")
        return EXIT_FAILED
    ctx.say("Memory reset complete. A conversation under way keeps what it started with; "
            "the next one starts with a blank slate.")
    if reply.get("audited") is False:
        ctx.say("note: the intent log could not record this reset")
    return EXIT_OK


#: H202 — the roster tiers ``agents.core.agent_roster.TIERS`` accepts.
_AGENT_TIERS = ("command", "business", "tech", "foundation")


def _agent_line(agent: Mapping[str, Any]) -> str:
    tags = []
    if agent.get("status") == "retired":
        tags.append("retired")
    elif not agent.get("live"):
        tags.append("not live")
    if agent.get("created"):
        tags.append(f"created from {agent.get('template') or 'blank'}")
    if agent.get("protected"):
        tags.append("protected")
    if agent.get("revision"):
        tags.append(f"rev {agent['revision']}")
    line = f"{agent.get('id')}  {agent.get('name')}" + (f"  ({', '.join(tags)})" if tags else "")
    count = agent.get("skill_count")                                       # H244
    about = [part for part in (agent.get("description"),
                               f"{count} skill{'' if count == 1 else 's'}" if type(count) is int else "",
                               agent.get("path")) if part]
    return line + ("\n    " + " · ".join(about) if about else "")


def _agent_config(ns: argparse.Namespace, ctx: Context) -> int:
    """H260 — ``nerva agents config``: one agent's settings on every surface, and a change to
    its model or switch (``GET``/``PUT /api/admin/agents/{id}[/config]``)."""
    path = f"/api/admin/agents/{quote(ns.agent_id.strip().lower(), safe='')}"
    updates: dict[str, Any] = {}
    if ns.model is not None:
        updates["model"] = None if ns.model.strip().lower() == "inherit" else ns.model
    if ns.enabled is not None or ns.inherit_enabled:
        updates["enabled"] = ns.enabled
    if ns.surface and not updates:
        ctx.err.write("--surface says where a change applies: add --model, --enable, --disable or "
                      "--inherit-enabled\n")
        return EXIT_USAGE
    client = ctx.client()
    if updates:
        reply = client.request("PUT", path, {"updates": updates, "channel": ns.surface})
        view = reply.get("settings") if isinstance(reply, dict) else None
    else:
        view = client.get(path + "/config")
    if not isinstance(view, dict) or not isinstance(view.get("surfaces"), list):
        ctx.err.write("unexpected reply from the hub: no settings in it\n")
        return EXIT_FAILED
    if ns.json:
        ctx.dump(view)
        return EXIT_OK
    words = view.get("sources") or {}

    def who(row: Mapping, field: str) -> str:
        inherited = row.get(f"{field}_inherited") and row.get(f"{field}_source") not in ("default", "policy")
        return _plain(words.get(row.get(f"{field}_source"), "unknown"), 60) + (", inherited" if inherited else "")

    if updates:
        ctx.say("saved: " + ", ".join(updates) + f" for {ns.surface or 'every surface'}")
    if view.get("problem"):
        ctx.say(f"note: {_plain(view['problem'], 300)}")
    if view.get("approved_models"):
        ctx.say("approved models: " + ", ".join(_plain(name) for name in view["approved_models"]))
    for row in view["surfaces"]:
        line = f"  {_plain(row.get('surface'), 32):<12} {'on ' if row.get('enabled') else 'off'} ({who(row, 'enabled')})"
        if row.get("takes_model"):
            line += f"  model {_plain(row.get('chosen') or row.get('model') or 'none', 160)} ({who(row, 'model')})"
        ctx.say(line)
        if row.get("problem"):
            ctx.say(f"      {_plain(row['problem'], 400)}")
    return EXIT_OK


def cmd_agents(ns: argparse.Namespace, ctx: Context) -> int:
    """H202 — the owner's roster over the hub's admin routes (the Agents roster and the
    Dossier in the HUD call the same ones; ``agents/core/agent_roster.py``).

    ``list`` (the default) reads ``GET /api/admin/agents/roster``. ``create`` posts a new
    agent from a template or blank (``POST /api/admin/agents``): kept in the roster, live at
    once and at every boot, no plugins or heartbeat granted. ``rename`` changes the display
    name for good; the id stays. ``retire`` shows what stops and what is kept, asks for the
    agent's id typed back unless ``--yes``, and posts the id as the hub's confirmation;
    nothing is deleted, and ``restore`` brings the agent back as it was. ``config`` shows or
    changes the agent's own model and switch (:func:`_agent_config`).
    """
    if ns.action == "config":
        return _agent_config(ns, ctx)
    client = ctx.client()
    action = ns.action or "list"
    as_json = bool(getattr(ns, "json", False))
    if action == "list":
        reply = client.get("/api/admin/agents/roster")
        rows = reply.get("agents") if isinstance(reply, dict) else None
        if not isinstance(rows, list):
            ctx.err.write("unexpected reply from the hub: no list of agents in it\n")
            return EXIT_FAILED
        if as_json:
            ctx.dump(reply)
            return EXIT_OK
        for agent in rows:
            if isinstance(agent, Mapping):
                ctx.say(_agent_line(agent))
        templates = [t.get("key") for t in reply.get("templates") or [] if isinstance(t, Mapping)]
        if templates:
            ctx.say("templates: " + ", ".join(str(t) for t in templates))
        if reply.get("error") == "roster_unreadable":
            ctx.say("note: the roster file could not be read; changes are refused until it is fixed")
        return EXIT_OK
    if action == "create":
        body = {"name": ns.name, "template": ns.template, "agent_id": ns.agent_id, "tier": ns.tier}
        reply = client.post("/api/admin/agents", body)
        verb = "created"
    elif action == "rename":
        reply = client.post(f"/api/admin/agents/{quote(ns.agent_id, safe='')}/rename", {"name": ns.name})
        verb = "renamed" if (reply or {}).get("changed", True) else "unchanged"
    elif action == "restore":
        reply = client.post(f"/api/admin/agents/{quote(ns.agent_id, safe='')}/restore")
        verb = "restored"
    else:
        ident = ns.agent_id.strip().lower()
        if not ns.yes:
            rows = (client.get("/api/admin/agents/roster") or {}).get("agents") or []
            agent = next((a for a in rows if isinstance(a, Mapping) and a.get("id") == ident), None)
            if agent is None:
                ctx.err.write(f"no agent {ident!r} on the roster\n")
                return EXIT_FAILED
            ctx.say(f"Retiring {agent.get('id')} ({agent.get('name')}) takes it out of the hub now and at "
                    "every boot. Nothing is deleted: its persona, persona versions, run history and memory "
                    "stay, and `nerva agents restore` brings it back as it was.")
            ctx.out.write(f"Type '{ident}' to confirm: ")
            if callable(getattr(ctx.out, "flush", None)):
                ctx.out.flush()
            try:
                answer = ctx.inp.readline() if ctx.inp is not None else ""
            except (EOFError, KeyboardInterrupt):
                answer = ""
            if (answer or "").strip().lower() != ident:
                ctx.say("\nCancelled — nothing changed.")
                return EXIT_FAILED
        reply = client.post(f"/api/admin/agents/{quote(ident, safe='')}/retire",
                            {"confirm": ident, "reason": ns.reason})
        verb = "retired"
    reply = reply if isinstance(reply, dict) else {}
    if as_json:
        ctx.dump(reply)
        return EXIT_OK if reply.get("ok") is True else EXIT_FAILED
    agent = reply.get("agent") if isinstance(reply.get("agent"), Mapping) else {}
    ctx.say(f"{verb} {_agent_line(agent)}")
    if reply.get("audited") is False and verb != "unchanged":
        ctx.say("note: the hub's audit log could not record this change")
    return EXIT_OK if reply.get("ok") is True else EXIT_FAILED


#: H046 — Hermes names the same verb `journey`, `learning` and `memory-graph`.
_JOURNEY_ALIASES = ("learning", "memory-graph")
_JOURNEY_DAYS = 30      # the widest window GET /api/dashboard/today serves
_JOURNEY_LIMIT = 50
_JOURNEY_PATH = "/api/dashboard/today"
_JOURNEY_TAGS = {"action": "did", "learning": "learned", "followup": "follow-up"}
#: Where a learned entry is kept, and how a listing names it.
_JOURNEY_STORES = ("memory", "user", "skill", "facts")
_JOURNEY_STORE_TAGS = {"memory": "agent notes", "user": "user profile", "skill": "skill", "facts": "fact"}
_JOURNEY_ENTRY_HELP = ("the id `nerva journey list` prints (memory:<memory|user>:<digest>, skill:<name> "
                       "or learning:<n>)")


def _bounded_int(low: int, high: int) -> Callable[[str], int]:
    """An argparse ``type``: a whole number in ``low..high``, else a usage error."""
    def parse(text: str) -> int:
        try:
            value = int(text)
        except ValueError:
            raise argparse.ArgumentTypeError(f"not a whole number: {text!r}") from None
        if not low <= value <= high:
            raise argparse.ArgumentTypeError(f"{value} is outside {low}-{high}")
        return value
    return parse


def _journey_entry_path(entry: str) -> str:
    return f"{_JOURNEY_PATH}/entries/{quote(entry, safe=':')}"


def _journey_text(item: Mapping[str, Any]) -> str:
    """What one timeline entry says, on one line."""
    kind = item.get("kind")
    if kind == "learning":
        if item.get("store") == "skill":
            return f"skill {item.get('label') or item.get('key')}: {item.get('value') or ''}".rstrip(": ")
        where = item.get("label") or "/".join(
            str(part) for part in (item.get("category"), item.get("key")) if part)
        return f"{where}: {item.get('value')}"
    if kind == "followup":
        detail = item.get("detail")
        return f"{item.get('title')}" + (f": {detail}" if detail else "")
    return str(item.get("title") or f"task #{item.get('id')}")


def _journey_when(item: Mapping[str, Any]) -> str:
    epoch = item.get("epoch")
    if isinstance(epoch, (int, float)) and not isinstance(epoch, bool):
        return owner_time.shown(epoch)
    return _plain(item.get("ts") or "?", 16) if item.get("ts") else "undated         "


def _journey_reply(reply: Any) -> Mapping[str, Any]:
    entry = reply.get("entry") if isinstance(reply, dict) else None
    if not isinstance(entry, Mapping):
        raise HubError(502, "unexpected reply from the hub: no entry in it")
    return entry


def _journey_timeline(ns: argparse.Namespace, ctx: Context, client: HubClient, as_json: bool) -> int:
    query = {"days": getattr(ns, "days", _JOURNEY_DAYS), "limit": getattr(ns, "limit", _JOURNEY_LIMIT)}
    if getattr(ns, "kind", None):
        query["kind"] = ns.kind
    reply = client.get(f"{_JOURNEY_PATH}?{urlencode(query)}")
    if as_json:
        ctx.dump(reply)
        return EXIT_OK
    items = reply.get("items") if isinstance(reply, dict) else None
    if not isinstance(items, list):
        ctx.err.write("unexpected reply from the hub: no timeline items in it\n")
        return EXIT_FAILED
    counts = reply.get("counts") if isinstance(reply.get("counts"), Mapping) else {}
    summary = [f"{int(counts.get('actions') or 0)} did", f"{int(counts.get('learnings') or 0)} learned"]
    if counts.get("followups"):
        summary.append(f"{int(counts['followups'])} follow-ups")
    ctx.say(f"journey · last {reply.get('days', query['days'])} day(s) · " + " · ".join(summary))
    if reply.get("drift"):
        ctx.say(f"note: {_plain(reply['drift'], 300)}")
    if not items:
        ctx.say("nothing in this window yet")
        return EXIT_OK
    for item in items:
        if not isinstance(item, Mapping):
            continue
        tag = _JOURNEY_TAGS.get(str(item.get("kind")), _plain(item.get("kind"), 10))
        ctx.say(f"{_journey_when(item)}  {tag:<9}  {_plain(item.get('entry_id') or '-', 48):<22}  "
                f"{_plain(_journey_text(item), 160)}")
    total = int(counts.get("total") or 0)
    if len(items) < total and not getattr(ns, "kind", None):
        ctx.say(f"showing the newest {len(items)} of {total} (--limit shows more, --kind narrows; "
                "`nerva journey list` lists every learned entry, whatever its age)")
    return EXIT_OK


def _journey_list(ns: argparse.Namespace, ctx: Context, client: HubClient, as_json: bool) -> int:
    """Every learned entry, oldest first, with its id (Hermes's ``journey list``)."""
    query: dict[str, Any] = {"limit": ns.list_limit or 5000}
    if ns.store:
        query["store"] = ns.store
    reply = client.get(f"{_JOURNEY_PATH}/entries?{urlencode(query)}")
    if as_json:
        ctx.dump(reply)
        return EXIT_OK
    entries = reply.get("entries") if isinstance(reply, dict) else None
    if not isinstance(entries, list):
        ctx.err.write("unexpected reply from the hub: no entries in it\n")
        return EXIT_FAILED
    counts = reply.get("counts") if isinstance(reply.get("counts"), Mapping) else {}
    ctx.say("learned · " + " · ".join(f"{int(counts.get(name) or 0)} {_JOURNEY_STORE_TAGS[name]}"
                                      for name in _JOURNEY_STORES))
    if reply.get("drift"):
        ctx.say(f"note: {_plain(reply['drift'], 300)}")
    missing = reply.get("missing") if isinstance(reply.get("missing"), list) else []
    if missing:
        ctx.say("could not be read, so not listed: " + ", ".join(_plain(name, 40) for name in missing))
    if not entries:
        if not missing and not reply.get("drift"):
            ctx.say("No learning yet.")
        return EXIT_OK
    for item in entries:
        if not isinstance(item, Mapping):
            continue
        tag = _JOURNEY_STORE_TAGS.get(str(item.get("store")), _plain(item.get("store"), 12))
        ctx.say(f"{_plain(item.get('entry_id') or '-', 160):<34}  {tag:<12}  {_journey_when(item)}  "
                f"{_plain(_journey_value(item), 160)}")
    total = int(reply.get("total") or 0)
    if len(entries) < total:
        ctx.say(f"showing the newest {len(entries)} of {total} (--limit shows more, --store narrows)")
    return EXIT_OK


def _journey_value(item: Mapping[str, Any]) -> str:
    if item.get("store") == "skill":
        return f"{item.get('label') or item.get('key')}" + (f": {item['value']}" if item.get("value") else "")
    if item.get("store") == "facts":
        return f"{item.get('label')}: {item.get('value')}"
    return str(item.get("value") or "")


def cmd_journey(ns: argparse.Namespace, ctx: Context) -> int:
    """H046 — `nerva journey` (also `nerva learning` / `nerva memory-graph`), Hermes's
    `hermes journey`: look back at what the assistant did and learned.

    With no action it prints the timeline the HUD's TODAY card reads (``GET
    /api/dashboard/today``), newest first, each entry with its id. ``list`` prints every
    learned entry whatever its age, oldest first (``GET /api/dashboard/today/entries``):
    the agent's notes and the user profile every prompt carries, the skills it learned,
    and the stored facts, each with the id ``show``, ``edit`` and ``delete`` take.
    ``show`` reads one (a skill: its SKILL.md). ``delete`` forgets one (after a typed
    ``yes`` unless ``--yes``: a skill is archived, recoverable, and one still awaiting the
    owner's review is discarded, as the review's reject does; a note or profile fact
    keeps an undo) and ``edit`` changes what it says, in ``$VISUAL``/``$EDITOR`` or from
    ``--text``: both are admin memory writes and cross ``kg.write`` on the hub (the Action
    Kernel, when it is on, decides; a refusal is printed and nothing changes). Only a
    learned entry can be changed: an action is the record of what the hub did.
    """
    client = ctx.client()
    action = ns.action
    as_json = bool(getattr(ns, "json", False))
    if action is None:
        return _journey_timeline(ns, ctx, client, as_json)
    if action == "list":
        return _journey_list(ns, ctx, client, as_json)

    path = _journey_entry_path(ns.entry)
    if action == "show":
        reply = client.get(path)
        if as_json:
            ctx.dump(reply)
            return EXIT_OK
        entry = _journey_reply(reply)
        ctx.say(f"{_plain(entry.get('entry_id'), 160)}  {_journey_when(entry)}  {_plain(_journey_text(entry), 400)}")
        if entry.get("store") == "skill" and isinstance(entry.get("content"), str):
            # A learned skill's text came from a model: line by line, with no control
            # character reaching the terminal (an escape sequence is printed as a space).
            ctx.say("")
            for line in entry["content"].splitlines():
                ctx.say(_plain(line, 10_000))
        elif entry.get("content_withheld"):
            # H046 review: a quarantined skill's text is read only in the owner's review.
            ctx.say(f"note: {_plain(entry['content_withheld'], 400)}")
        return EXIT_OK

    if action == "delete":
        return _journey_delete(ns, ctx, client, path, as_json)

    # edit
    entry: Mapping[str, Any] = {}
    if ns.text is not None:
        text = ctx.inp.read() if ns.text == "-" else ns.text
    else:
        entry = _journey_reply(client.get(path))
        skill = entry.get("store") == "skill"
        if skill and entry.get("pending_review"):
            # Never an editor on an empty file in place of a SKILL.md the hub withholds.
            ctx.err.write(f"{_plain(entry.get('content_withheld') or 'this skill awaits the owner review', 400)}; "
                          "nothing changed\n")
            return EXIT_FAILED
        before = str((entry.get("content") if skill else entry.get("value")) or "")
        document = before if before.endswith("\n") else before + "\n"
        edited = _edit_private_document(ctx, document, name="nerva-journey.md" if skill else "nerva-journey.txt")
        if edited is None:
            return EXIT_FAILED
        if edited.strip() == before.strip():
            ctx.say("nothing changed")
            return EXIT_OK
        text = edited
    if not text.strip():
        ctx.err.write("the new text is empty; nothing changed (to forget the entry: nerva journey delete "
                      f"{_plain(ns.entry, 160)})\n")
        return EXIT_USAGE
    reply = _journey_write(ctx, lambda: client.request("PATCH", path, {"value": text}))
    if reply is _REFUSED:
        return EXIT_FAILED
    if as_json:
        ctx.dump(reply)
        return EXIT_OK if isinstance(reply, dict) and reply.get("ok") is True else EXIT_FAILED
    changed = _journey_reply(reply)
    ctx.say(("changed " if reply.get("changed") else "unchanged ")
            + f"{_plain(changed.get('entry_id'), 160)}  {_plain(_journey_text(changed), 400)}")
    if reply.get("changed") and changed.get("entry_id") != ns.entry:
        ctx.say(f"its id is now {_plain(changed.get('entry_id'), 160)} (a note's id follows its text)")
    if reply.get("undo_ref"):
        ctx.say(f"undo: the Long-Term Memory panel, or POST /api/memory/core/undo {{\"ref\": "
                f"\"{_plain(reply['undo_ref'], 40)}\"}}")
    return EXIT_OK


def _journey_reference_line(e: Mapping[str, Any]) -> str:
    """One reference a skill delete left where it is (the HUD's ``referenceLine``)."""
    def get(key: str, limit: int = 120) -> str:
        return _plain(e.get(key), limit) if e.get(key) not in (None, "") else ""

    holder = get("holder", 40)
    if e.get("unreadable"):
        return f"{holder}{' ' + get('file', 200) if get('file', 200) else ''} · could not be read" + (
            f" · {get('why')}" if get("why") else "")
    if holder == "skill":
        if e.get("field") == "related_skills":
            return f"skill {get('name')} · related_skills" + (f" · {get('why')}" if get("why") else "")
        lines = e.get("lines") if isinstance(e.get("lines"), list) else []
        return f"skill {get('name')} · {get('file', 200)} line {', '.join(str(n) for n in lines[:12])}"
    if holder == "bundle":
        return f"bundle {get('name')} · lists {get('member')}" + (f" · {get('why')}" if get("why") else "")
    if holder == "job":
        return f"job {get('name')} ({get('id', 60)}) · {get('field', 60)}"
    if holder in ("load_set", "switch"):
        extra = get("warning", 200) or get("channel", 60)
        return f"{get('setting', 80)}" + (f" · {extra}" if extra else "")
    if holder in ("proposal", "batch"):
        return f"pending {holder} {get('id', 60)}"
    return holder


def _journey_reference_lines(refs: Any) -> list[str]:
    """H330 — what still names a skill the journey archived, one line each, so a delete
    never leaves something pointing at a gone skill without the owner being told."""
    out: list[str] = []
    for ref in refs if isinstance(refs, list) else []:
        if not isinstance(ref, Mapping):
            continue
        for e in ref.get("left") if isinstance(ref.get("left"), list) else []:
            if isinstance(e, Mapping):
                out.append(f"  still names it: {_journey_reference_line(e)}")
        more = ref.get("more")
        if isinstance(more, int) and more > 0:
            out.append(f"  and {more} more")
        hidden = ref.get("hidden")
        if isinstance(hidden, int) and hidden > 0:
            out.append(f"  {hidden} skill(s) not shown here name it too")
    if out:
        out.insert(0, "nothing absorbed it, so these still name the archived skill (edit or remove them):")
    return out


def _journey_delete(ns: argparse.Namespace, ctx: Context, client: HubClient, path: str, as_json: bool) -> int:
    entry = _journey_reply(client.get(path))
    skill = entry.get("store") == "skill"
    pending = skill and bool(entry.get("pending_review"))
    if not ns.yes:
        # With --json the reply alone goes to stdout: the question goes to stderr.
        ask = ctx.err if as_json else ctx.out
        what = ("discards (rejects the skill awaiting review; its folder is kept)" if pending
                else "archives (recoverable)" if skill else "forgets")
        ask.write(f"This {what}: {_plain(_journey_text(entry), 400)}\nType 'yes' to confirm: ")
        if callable(getattr(ask, "flush", None)):
            ask.flush()
        try:
            answer = ctx.inp.readline() if ctx.inp is not None else ""
        except (EOFError, KeyboardInterrupt):
            answer = ""
        if (answer or "").strip().lower() != "yes":
            ask.write("\nCancelled — nothing was forgotten.\n")
            return EXIT_FAILED
    reply = _journey_write(ctx, lambda: client.request("DELETE", path))
    if reply is _REFUSED:
        return EXIT_FAILED
    if as_json:
        ctx.dump(reply)
        return EXIT_OK if isinstance(reply, dict) and reply.get("ok") is True else EXIT_FAILED
    if not (isinstance(reply, dict) and reply.get("ok") is True):
        ctx.err.write("the hub did not confirm the delete; run `nerva journey show` to see what is there\n")
        return EXIT_FAILED
    if skill:
        where = reply.get("archived_to")
        if reply.get("discarded"):
            ctx.say(f"discarded {_plain(reply.get('deleted'), 160)}"
                    + (f" — never loaded again; its folder is kept in {_plain(where, 300)}" if where else ""))
            return EXIT_OK
        ctx.say(f"archived {_plain(reply.get('deleted'), 160)}"
                + (f" — its folder is kept in {_plain(where, 300)}; move it back into the skills folder to "
                   "restore it" if where else ""))
        for line in _journey_reference_lines(reply.get("references")):
            ctx.say(line)
        return EXIT_OK
    ctx.say(f"forgot {_plain(reply.get('deleted'), 160)}")
    if reply.get("undo_ref"):
        ctx.say(f"undo: the Long-Term Memory panel, or POST /api/memory/core/undo {{\"ref\": "
                f"\"{_plain(reply['undo_ref'], 40)}\"}} (`nerva memory reset` erases kept copies)")
    return EXIT_OK


_REFUSED = object()


def _journey_write(ctx: Context, call: Callable[[], Any]) -> Any:
    """An edit or delete; a ``kg.write`` refusal (the write contract or the Action Kernel:
    a halt, a missing capability) is the hub's own reason, not a credential problem, so it
    is printed as such and answers ``_REFUSED``."""
    try:
        return call()
    except HubError as exc:
        if exc.status == 403 and str(exc.reason).startswith(("kernel denied", "contract denied")):
            ctx.err.write(f"{exc.reason}; nothing changed\n")
            return _REFUSED
        raise


def _json_option(flag: str, text: str, *, an_object: bool = False):
    try:
        value = json.loads(text)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(f"{flag} is not JSON: {exc}") from None
    if an_object and not isinstance(value, dict):
        raise argparse.ArgumentTypeError(f"{flag} must be a JSON object")
    return value


def _script_file(flag: str, name: str) -> str:
    try:
        with open(name, encoding="utf-8-sig") as script:
            text = script.read(100_000)
    except (OSError, UnicodeDecodeError) as exc:
        raise argparse.ArgumentTypeError(f"{flag}: {name} cannot be read ({getattr(exc, 'strerror', None) or exc})") from None
    if not text.strip():
        raise argparse.ArgumentTypeError(f"{flag}: {name} is empty")
    return text


def _webhook_line(hook: dict) -> str:
    """One hook as ``list`` shows it: id, name, target, credential kind, switch, and
    what narrows or routes its deliveries."""
    kind = "hmac" if hook.get("signed") else "token"
    parts = [str(hook.get("id")), str(hook.get("name") or hook.get("target") or ""),
             f"{hook.get('target_type')}:{hook.get('target')}", kind, "on" if hook.get("enabled") else "off"]
    deliver = hook.get("deliver") or "log"
    if deliver != "log":
        parts.append(f"-> {deliver}" + (f" {hook['repo']}" if deliver == "github_review" and hook.get("repo") else ""))
    if hook.get("deliver_only") is True:
        parts.append("deliver only")
    if hook.get("events_unreadable"):
        parts.append("events: unreadable")
    elif hook.get("events"):
        parts.append("events: " + ", ".join(str(name) for name in hook["events"]))
    rules = hook.get("filter") if isinstance(hook.get("filter"), list) else []
    if hook.get("filter_unreadable"):
        parts.append("filter: unreadable")
    elif rules:
        parts.append(f"filter: {len(rules)} rule" + ("" if len(rules) == 1 else "s"))
    if hook.get("transform_unreadable"):
        parts.append("transform: unreadable")
    elif hook.get("transform_sha256"):
        parts.append(f"transform: {str(hook['transform_sha256'])[:12]}")
    parts.append(f"calls {int(hook.get('calls') or 0)}")
    return "  ".join(parts)


def cmd_webhook(ns: argparse.Namespace, ctx: Context) -> int:
    """H039 — `nerva webhook subscribe|list|remove|test`, Hermes' `hermes webhook`.

    The same admin routes the HUD's WEBHOOKS card uses (agents/core/routers/webhooks.py).
    ``subscribe`` prints the hook's URL and its token or signing secret once: the hub
    masks it ever after. ``test`` asks the hub for a correctly signed sample delivery run
    through the hook's own receive path, dry (nothing runs, nothing is pushed, no call is
    counted), and shows what a real delivery like it would do.
    """
    if ns.action == "outbound":
        from .outbound_webhooks import run as run_outbound
        return run_outbound(ns, ctx)
    client = ctx.client()
    if ns.action == "list":
        reply = client.get(_WEBHOOK_PATH)
        hooks = reply.get("webhooks") if isinstance(reply, dict) else None
        if not isinstance(hooks, list):
            ctx.err.write("unexpected reply from the hub: no list of webhooks in it\n")
            return EXIT_FAILED
        if ns.json:
            ctx.dump(reply)
            return EXIT_OK
        if not hooks:
            ctx.say("no webhooks")
        for hook in hooks:
            if isinstance(hook, dict):
                ctx.say(_webhook_line(hook))
        return EXIT_OK
    if ns.action == "subscribe":
        body: dict[str, Any] = {
            "target": ns.target, "target_type": ns.target_type, "name": ns.name, "signed": bool(ns.signed),
            "events": [name.strip() for name in ns.events.split(",") if name.strip()],
            "prompt": ns.prompt, "deliver": ns.deliver, "deliver_only": bool(ns.deliver_only),
            "description": ns.description,
        }
        if ns.filter is not None:
            body["filter"] = _json_option("--filter", ns.filter)
        if ns.repo:
            body["repo"] = ns.repo
        if ns.transform is not None:
            body["transform"] = _script_file("--transform", ns.transform)
        reply = client.post(_WEBHOOK_PATH, body, **({"timeout": 45.0} if ns.transform is not None else {}))
        reply = reply if isinstance(reply, dict) else {}
        if ns.json:
            ctx.dump(reply)
            return EXIT_OK
        hook_id = str(reply.get("id") or "")
        ctx.say(f"subscribed {hook_id}  {reply.get('name') or ns.target}  {reply.get('target_type')}:{reply.get('target')}")
        ctx.say(f"POST {client.base_url}{_WEBHOOK_PATH}/{quote(hook_id, safe='')}")
        if reply.get("signed"):
            ctx.say(f"signing secret: {reply.get('signing_secret')}")
            ctx.say("The sender signs each raw body: X-Signature-256: sha256=<HMAC-SHA256 with this secret>.")
            ctx.say("GitHub does this itself: put the secret in the webhook's Secret field, content type application/json.")
            ctx.say("Save it now: the signing secret is shown once and never again.")
        else:
            ctx.say(f"X-Webhook-Token: {reply.get('token')}")
            ctx.say("Save it now: the token is shown once and never again.")
        if reply.get("deliver") == "github_review":
            ctx.say(f"Each pull request of {reply.get('repo')} gets a review drafted for your approval. "
                    "Nothing is posted until you approve it.")
        return EXIT_OK
    path = f"{_WEBHOOK_PATH}/{quote(ns.hook_id, safe='')}"
    if ns.action == "remove":
        try:
            reply = client.request("DELETE", path)
        except HubError as exc:
            if exc.status == 404:
                ctx.err.write(f"no webhook {ns.hook_id}; nothing to remove\n")
                return EXIT_FAILED
            raise
        if ns.json:
            ctx.dump(reply if isinstance(reply, dict) else {"ok": True})
        else:
            ctx.say(f"removed {ns.hook_id}")
        return EXIT_OK
    # test
    body = {}
    if ns.event:
        body["event"] = ns.event
    if ns.payload is not None:
        body["payload"] = _json_option("--payload", ns.payload, an_object=True)
    try:
        reply = client.post(path + "/test", body, timeout=45.0)      # a transform may first wait for its turn
    except HubError as exc:
        if exc.status == 404:
            ctx.err.write(f"no webhook {ns.hook_id}; nothing to test\n")
            return EXIT_FAILED
        raise
    test = reply.get("test") if isinstance(reply, dict) else None
    if not isinstance(test, dict):
        ctx.err.write("unexpected reply from the hub: no test report in it\n")
        return EXIT_FAILED
    if ns.json:
        ctx.dump(reply)
        return EXIT_OK
    verified = "verified" if test.get("authenticated") else "NOT verified"
    ctx.say(f"{test.get('auth')} {verified} · event {test.get('event')} · receiver {test.get('receiver')} "
            f"· hook {'on' if test.get('enabled') else 'off'}")
    outcome, reason = test.get("outcome"), test.get("reason") or ""
    if outcome == "run":
        if test.get("deliver") == "github_review":
            ctx.say(f"would run {test.get('target')}, its review waits for your approval")
        else:
            ctx.say(f"would run {test.get('target')}, reply to {test.get('deliver')}")
    elif outcome == "deliver_only":
        ctx.say(f"would deliver only to {test.get('deliver')}: no turn")
    elif outcome in ("skipped", "filtered"):
        ctx.say(f"would be {outcome}: {reason}")
    else:
        ctx.say(f"would be refused ({test.get('status')}): {reason}")
    if test.get("text"):
        ctx.say(f"text: {test['text']}")
    return EXIT_OK


def _params(pairs: list[str]) -> dict[str, str]:
    out: dict[str, str] = {}
    for pair in pairs:
        key, sep, value = pair.partition("=")
        if not sep or not key.strip():
            raise ValueError(f"--param takes KEY=VALUE, got {pair!r}")
        if key.strip() in out:
            raise ValueError(f"{key.strip()} is given twice")
        out[key.strip()] = value
    return out


def _suggested_work(action: dict) -> str:
    if action.get("type") == "ask":
        return f"asks {action.get('agent') or 'jarvis'}: {action.get('prompt', '')}"
    if action.get("type") == "remind":
        return f"sends you: {action.get('message', '')}"
    return f"prepares the {action.get('kind') or 'daily'} brief"


def _jobs_suggestions(ns: argparse.Namespace, ctx: Context, client: Any) -> int:
    """List the suggested automations, or accept or dismiss one (H458)."""
    if ns.decision and not ns.key:
        ctx.err.write(f"name the suggestion: nerva jobs suggestions {ns.decision} NAME\n")
        return EXIT_USAGE
    key = (ns.key or "").strip().lower().replace("-", "_")
    path = f"/api/jobs/suggestions/{quote(key, safe='')}"
    if ns.decision == "dismiss":
        client.post(path, {"decision": "dismiss"})
        ctx.say(f"dismissed {key}; it will not be suggested again")
        return EXIT_OK
    rows = (client.get("/api/jobs/suggestions") or {}).get("suggestions") or []
    if ns.decision == "accept":
        row = next((item for item in rows if item["key"] == key), None)
        # Not listed: decided before, or never there. The hub says which.
        reply = client.post(path, {"decision": "accept", "revision": row["revision"] if row else "not listed"})
        job = reply.get("job") or {}
        ctx.say(f"{'kept' if reply.get('replayed') else 'armed'} {job.get('id')}  {job.get('name')}  "
                f"{reply.get('confirmation')}")
        ctx.say(f"  {_suggested_work(job.get('action') or {})}")
        return EXIT_OK
    for row in rows:
        ctx.say(f"{row['key']:16s} {row['name']} — {row['schedule_text']} ({row['timezone']})")
        ctx.say(f"{'':16s} {_suggested_work(row['action'])}")
        for place in row.get("delivery") or []:
            ctx.say(f"{'':16s} result: {place['label']}"
                    + ("" if place.get("ready") else f" (not ready: {place.get('reason')})"))
    ctx.say("accept or dismiss one: nerva jobs suggestions accept NAME" if rows else "no suggestions are waiting")
    return EXIT_OK


def _delivery_route(row: dict) -> str:
    """The destination of one delivery: what was asked for and, when the hub kept it, the place."""
    asked = _log_display(row.get("requested") or row.get("target"), 100)
    if row.get("target") not in str(row.get("requested") or row.get("target")).split(", "):
        asked = f"{_log_display(row.get('target'), 100)} ({asked})"
    route = row.get("route")
    return f"{asked} -> {_log_display(route, 240)}" if route else f"{asked} (route not recorded)"


def _job_cli_deliver(options: dict, choice: str) -> None:
    """Default, none and names stay three different things: an empty choice never becomes one."""
    names = [name.strip() for name in choice.split(",")]
    if not all(names):
        raise ValueError("--deliver takes channel names separated by commas, none or default")
    if names == ["default"]:
        options.pop("deliver", None)
    elif names == ["none"]:
        options["deliver"] = []
    elif {"none", "default"} & set(names):
        raise ValueError("--deliver none and default cannot be combined with channel names")
    else:
        options["deliver"] = names


def _saved_job(client: Any, job_id: str) -> dict:
    return (client.get(f"/api/jobs/{quote(job_id, safe='')}") or {}).get("job") or {}


def _default_job_target(action: Any) -> str:
    """What ``--deliver default`` stands for: the channel the job's reminder names, else
    Telegram. Empty for an action that sends no result."""
    if not isinstance(action, dict):
        return "telegram"
    if action.get("type") == "task" or (action.get("type") == "ask" and action.get("deliver") is False):
        return ""
    channel = action.get("channel") if action.get("type") == "remind" else None
    return (channel.strip().lower() if isinstance(channel, str) else "") or "telegram"


def _warn_unready_targets(ctx: Context, client: Any, body: dict, default: str = "") -> None:
    """Name a destination that could not receive a result now. The job is still saved: a
    channel is resolved when the job runs, so it may be connected by then."""
    options = body.get("options")
    names = options.get("deliver") if isinstance(options, dict) else None
    if names is None and default:
        names = [default]
    if not isinstance(names, list) or not names:
        return
    try:
        report = client.get("/api/jobs/doctor")
    except HubError:
        report = None
    rows = report.get("delivery_targets") if isinstance(report, dict) else None
    if not isinstance(rows, list):
        ctx.err.write("warning: delivery channels could not be checked\n")
        return
    rows = [*rows, *(report.get("delivery_routes") or [])]       # origin and all (H455)
    known = {row.get("id"): row for row in rows if isinstance(row, dict)}
    for name in names:
        row = known.get(name) if isinstance(name, str) else None
        if row is None or row.get("ready") is not True:
            reason = (row or {}).get("reason") or "no channel with this name is connected"
            ctx.err.write(f"warning: {_log_display(name, 40)} cannot receive results now: "
                          f"{_log_display(reason, 160)}\n")


def _job_cli_options(ns):
    value = json.loads(ns.options) if ns.options is not None else {}
    if not isinstance(value, dict):
        raise ValueError('--options must be an object')
    if ns.workdir is not None:
        if ns.options is None:
            raise ValueError('--workdir requires complete --options')
        if ns.workdir:
            value['workdir'] = ns.workdir
        else:
            value.pop('workdir', None)
    if ns.toolsets is not None:
        if ns.options is None:
            raise ValueError('--toolsets requires complete --options')
        if ns.toolsets == 'default':
            value.pop('enabled_toolsets', None)
        else:
            value['enabled_toolsets'] = [] if ns.toolsets == 'none' else ns.toolsets.split(',')
    if ns.reasoning_effort is not None:
        if ns.options is None:
            raise ValueError('--reasoning-effort requires complete --options')
        if ns.reasoning_effort == 'default':
            value.pop('reasoning_effort', None)
        else:
            value['reasoning_effort'] = ns.reasoning_effort
    if ns.deliver is not None:
        _job_cli_deliver(value, ns.deliver)
    if ns.continuity is not None:
        value['continuity'] = ns.continuity
    if getattr(ns, 'clear_context_from', False):
        value['context_from'] = []
    elif ns.context_from is not None:
        value['context_from'] = ns.context_from
    return value


def cmd_jobs(ns: argparse.Namespace, ctx: Context) -> int:
    if ns.action == "wake":
        from .jobs_wake_cmd import run as wake_the_hub

        return wake_the_hub(ns, ctx)
    client = ctx.client()
    def machine(payload: Any) -> None:
        ctx.out.write(json.dumps(payload, indent=2, ensure_ascii=True, default=str) + "\n")

    if ns.action == "deliveries":
        if ns.delivery_action == "list":
            if not 1 <= ns.limit <= 100 or ns.before is not None and ns.before <= 0:
                ctx.err.write("delivery limit must be 1-100 and --before must be a positive ID\n")
                return EXIT_USAGE
            params = {"limit": ns.limit, "open_only": str(not ns.all).lower()}
            if ns.before is not None:
                params["before"] = ns.before
            if ns.job_id:
                params["job_id"] = ns.job_id
            reply = client.get("/api/jobs/deliveries?" + urlencode(params)) or {}
            if ns.json:
                machine(reply)
            else:
                for row in reply.get("deliveries") or []:
                    available = ", ".join(action for action, allowed in (("retry", row.get("can_retry")),
                                                                           ("acknowledge", row.get("can_acknowledge"))) if allowed)
                    run = ("legacy hold" if isinstance(row.get("run_id"), int) and row["run_id"] < 0
                           else f"run #{row.get('run_id')}")
                    ctx.say(f"#{row.get('id')}  job {_log_display(row.get('job_id'), 80)}  "
                            f"{run}  {_delivery_route(row)}  "
                            f"{_log_display(row.get('status'), 20)}  attempts {row.get('attempts')}  "
                            f"revision {_log_display(row.get('revision'), 100)}  {available or 'no action'}")
                if not reply.get("deliveries"):
                    ctx.say("no deliveries in this view")
                if reply.get("next_before") is not None:
                    ctx.say(f"older deliveries: --before {reply['next_before']}")
            return EXIT_OK
        if ns.delivery_action == "show":
            if ns.delivery_id <= 0:
                ctx.err.write("show requires a positive delivery ID\n")
                return EXIT_USAGE
            reply = client.get(f"/api/jobs/deliveries/{ns.delivery_id}") or {}
            if not isinstance(reply.get("text"), str):
                ctx.err.write("unexpected delivery output reply from hub\n")
                return EXIT_FAILED
            if ns.json:
                machine(reply)
            else:
                shown = _job_note_display(reply["text"])
                ctx.out.write(shown + ("" if shown.endswith("\n") else "\n"))
            return EXIT_OK
        if ns.delivery_id <= 0 or not ns.revision.strip():
            ctx.err.write("delivery action requires a positive ID and non-empty --revision\n")
            return EXIT_USAGE
        try:
            reply = client.post(f"/api/jobs/deliveries/{ns.delivery_id}",
                                {"action": ns.delivery_action, "revision": ns.revision}) or {}
        except HubError as exc:
            if exc.status != 409:
                raise
            ctx.err.write(f"delivery changed or action refused: {exc.reason}; list again before acting\n")
            return EXIT_FAILED
        row = reply.get("delivery") or {}
        if ns.json:
            machine(reply)
        else:
            ctx.say(f"delivery #{ns.delivery_id}: {_log_display(row.get('status', 'status unavailable'), 30)}; "
                    + ("check the record before assuming arrival" if ns.delivery_action == "retry"
                       else ("closed without sending or proving arrival; saved copy discarded" if row.get("status") == "acknowledged"
                             else "check the record before assuming it is closed")))
        return EXIT_OK if row.get("status") == ("sent" if ns.delivery_action == "retry" else "acknowledged") else EXIT_FAILED
    if ns.action == "incidents":
        if ns.operation == "ack":
            if ns.incident_id is None or ns.incident_id <= 0 or ns.state or ns.job_id or ns.limit is not None:
                ctx.err.write("ack requires one positive incident ID and no list filters\n")
                return EXIT_USAGE
            reply = client.post(f"/api/jobs/incidents/{ns.incident_id}/ack", {})
            if ns.json:
                machine(reply)
            else:
                ctx.say(f"acknowledged incident {ns.incident_id}; job remains unchanged")
            return EXIT_OK
        if ns.incident_id is not None or (ns.limit is not None and not 1 <= ns.limit <= 100):
            ctx.err.write("list accepts filters and a limit from 1 to 100, not an incident ID\n")
            return EXIT_USAGE
        params = {key: value for key, value in (("state", ns.state), ("job_id", ns.job_id),
                                                ("limit", ns.limit)) if value is not None}
        reply = client.get("/api/jobs/incidents" + ("?" + urlencode(params) if params else ""))
        if ns.json:
            machine(reply)
        else:
            for row in reply.get("incidents") or []:
                ctx.say(f"#{row.get('id')}  {_log_display(row.get('state'), 20)}  "
                        f"{_log_display(row.get('failure_type') or 'unknown', 20)}  "
                        f"{_log_display(row.get('job_id'), 80)}  {_log_display(row.get('safe_error'), 160)}")
            if not reply.get("incidents"):
                ctx.say("no incidents")
        return EXIT_OK
    if ns.action == "notepad":
        job_path = f"/api/jobs/{quote(ns.job_id, safe='')}"
        if ns.text is not None and (ns.operation != "list" or ns.key is not None or ns.value is not None):
            ctx.err.write("--text replaces the legacy note and cannot be combined with a key operation\n")
            return EXIT_USAGE
        if ns.text is not None:
            reply = client.request("PUT", job_path + "/notepad", {"text": ns.text})
        else:
            path = job_path + "/notepad/keys"
            if ns.operation == "list":
                if ns.key is not None or ns.value is not None:
                    ctx.err.write("notepad list takes no key or value\n")
                    return EXIT_USAGE
                entries = client.get(path).get("entries") or []
                legacy = (client.get(job_path).get("job") or {}).get("notepad") or ""
                reply = {"entries": entries, "notepad": legacy}
            elif ns.operation == "get":
                if ns.key is None or ns.value is not None:
                    ctx.err.write("notepad get requires one key\n")
                    return EXIT_USAGE
                reply = client.get(path + "?" + urlencode({"key": ns.key}))
            elif ns.operation == "set":
                if ns.key is None or ns.value is None:
                    ctx.err.write("notepad set requires a key and value\n")
                    return EXIT_USAGE
                reply = client.request("PUT", path, {"key": ns.key, "value": ns.value})
            else:
                if ns.key is None or ns.value is not None:
                    ctx.err.write("notepad delete requires one key\n")
                    return EXIT_USAGE
                reply = client.request("DELETE", path + "?" + urlencode({"key": ns.key}))
        if ns.json:
            machine(reply)
        elif ns.operation == "list" and ns.text is None:
            for row in reply["entries"]:
                ctx.say(f"{_log_display(row.get('key'), 128)}  {_log_display(row.get('value'), 200)}")
            if reply["notepad"]:
                ctx.say(f"previous output: {_log_display(reply['notepad'], 200)}")
            elif not reply["entries"]:
                ctx.say("no notes")
        elif ns.operation == "get" and ns.text is None:
            value = (reply.get("entry") or {}).get("value")
            if not isinstance(value, str):
                ctx.err.write("unexpected note reply from hub\n")
                return EXIT_FAILED
            shown = _job_note_display(value)
            ctx.out.write(shown + ("" if shown.endswith("\n") else "\n"))
        else:
            ctx.say("note updated" if ns.operation == "set" or ns.text is not None else "note deleted")
        return EXIT_OK
    if ns.action in ("doctor", "tick", "status"):
        if ns.action == "tick":
            reply = client.post("/api/jobs/tick", {})
        elif ns.action == "status" and ns.request:
            reply = client.get(f"/api/jobs/{ns.job_id}/requests/{ns.request}")
        elif ns.action == "status":
            reply = client.get(f"/api/jobs/{ns.job_id}")
        else:
            reply = client.get(f"/api/jobs/{ns.action}")
        ctx.dump(reply)
        if ns.action == "doctor":
            healthy = isinstance(reply, dict) and reply.get("ok") is True and reply.get("problems") == []
            return EXIT_OK if healthy else EXIT_FAILED
        return EXIT_OK
    if ns.action == "list":
        reply = client.get("/api/jobs") or {}
        if ns.json:
            ctx.dump(reply)
            return EXIT_OK
        scheduler = reply.get("scheduler") or {}
        pulse = scheduler.get("pulse") or {}
        state = pulse.get("state") or ("alive" if scheduler.get("alive") else "NOT RUNNING")
        ctx.say(
            f"scheduler {state} — "
            f"{scheduler.get('runnable', 0)} runnable, {scheduler.get('paused', 0)} paused"
            + (f", {scheduler['held']} held for quiet hours" if scheduler.get("held") else "")
            + (" — quiet hours now" if scheduler.get("quiet_hours") else "")
        )
        if pulse:
            proof = (f"PID {pulse['pid']} at {owner_time.shown(pulse['last_at'])} ({pulse['age_s']}s ago)"
                     if pulse.get("pid") is not None else "no callback confirmed in this process")
            ctx.say(f"  checked {owner_time.shown(pulse['observed_at'])} · {proof}")
        owner = scheduler.get("owner") or {}
        if owner.get("summary"):
            ctx.say(f"  {_log_display(owner['summary'], 300)}")
            if owner.get("advice"):
                ctx.say(f"  warning: {_log_display(owner['advice'], 400)}.")
        recovery = scheduler.get("recovery") or {}
        if recovery:
            ctx.say(f"  missed-slot scan {recovery['scan']} · {owner_time.shown(recovery.get('checked_at') or 'no timestamp')}"
                    f" · {recovery.get('failures', 0)} known failures")
            for item in recovery.get("recent", []):
                detail = item.get("reason") or ""
                if item.get("request_id"):
                    detail = f"request {item['request_id']} · {item.get('status') or 'status unavailable'}"
                if item.get("run_id") is not None:
                    detail += f" · run {item['run_id']} · {item.get('run_status') or 'outcome unavailable'}"
                ctx.say(f"    {owner_time.shown(item['slot'])} {item['job_id']} {item['action']} {detail}".rstrip())
            if recovery.get("more"):
                ctx.say("    Older slots omitted. Check individual job histories.")
        for job in reply.get("jobs") or []:
            state = "paused" if job.get("paused_reason") else ("on" if job.get("enabled") else "off")
            last = f"{job.get('last_status')} {owner_time.shown(job.get('last_run_at') or '')}".strip() if job.get("last_status") else "never ran"
            ctx.say(f"{job.get('id')}  {state:6s} {job.get('schedule_text', ''):28s} {job.get('name', '')}  [{last}]")
            due = (scheduler.get("next_runs") or {}).get(job.get("id"))
            if due and scheduler.get("alive") and pulse.get("state", "fresh") == "fresh" and state == "on":
                ctx.say(f"  Next scheduled {owner_time.shown(due)}  {scheduler.get('timezone', '')}")
        if not reply.get("jobs"):
            ctx.say("no jobs — `nerva jobs blueprints` shows what you can arm in one line")
        return EXIT_OK
    if ns.action == "blueprints":
        for blueprint in (client.get("/api/jobs/blueprints") or {}).get("blueprints") or []:
            ctx.say(f"{blueprint['id']:14s} {blueprint['title']} — {blueprint['description']}")
            ctx.say(f"{'':14s} default: {blueprint['schedule_text']}; params: {', '.join(blueprint.get('params') or [])}")
            if blueprint.get("slash"):
                ctx.say(f"{'':14s} in chat: {blueprint['slash']}")
            if blueprint.get("link"):
                ctx.say(f"{'':14s} as a form: {getattr(client, 'base_url', '')}{blueprint['link']}")
        return EXIT_OK
    if ns.action == "suggestions":
        return _jobs_suggestions(ns, ctx, client)
    if ns.action == "create":
        body: dict[str, Any] = {}
        try:
            if (ns.options is not None or ns.workdir is not None or ns.toolsets is not None
                    or ns.reasoning_effort is not None or ns.deliver is not None
                    or ns.continuity is not None or ns.context_from is not None):
                body["options"] = _job_cli_options(ns)
            if ns.media_id and ns.blueprint:
                raise ValueError("--media-id requires an explicit --action reminder, not a blueprint")
            if ns.blueprint:
                body["blueprint"] = ns.blueprint
                params = _params(ns.param)
                if params:
                    body["params"] = params
            else:
                if not (ns.name and ns.when and ns.action_json):
                    ctx.err.write("without --blueprint, --name, --when and --action are all required\n")
                    return EXIT_USAGE
                body["action"] = json.loads(ns.action_json)
                if ns.media_id:
                    if not isinstance(body["action"], dict) or body["action"].get("type") != "remind":
                        raise ValueError("--media-id requires a reminder action")
                    body["action"]["media_ids"] = ns.media_id
            if ns.name:
                body["name"] = ns.name
            if ns.when is not None:
                body["schedule_text"] = ns.when
            if ns.first_run is not None:
                body["first_run"] = ns.first_run
        except ValueError as exc:
            ctx.err.write(f"{exc}\n")
            return EXIT_USAGE
        asked_default = (ns.deliver or "").strip() == "default"
        _warn_unready_targets(ctx, client, body, _default_job_target(body.get("action")) if asked_default else "")
        reply = _guarded_job_call(ctx, lambda: client.post("/api/jobs", _selection_body(ns, body)))
        if reply is None:
            return EXIT_FAILED
        if ns.json:
            ctx.dump(reply)
            return EXIT_OK
        job = reply.get("job") or {}
        # H687 — the hub says whether a first run was queued now or the job waits.
        when = reply.get("confirmation") or f"{job.get('schedule_text')} ({job.get('cron')})"
        ctx.say(f"armed {job.get('id')}  {when}  {job.get('name')}")
        return EXIT_OK
    if ns.action == "edit":
        if ns.media_id and not ns.action_json:
            ctx.err.write("--media-id requires --action to explicitly reauthorize the reminder\n")
            return EXIT_USAGE
        body = {}
        saved: dict[str, Any] | None = None
        if (ns.options is not None or ns.workdir is not None or ns.toolsets is not None
                or ns.reasoning_effort is not None):
            try:
                body["options"] = _job_cli_options(ns)
            except ValueError as exc:
                ctx.err.write(f"{exc}\n")
                return EXIT_USAGE
        else:
            if ns.continuity is not None:
                body["continuity"] = ns.continuity
            if ns.context_from is not None:
                body["context_from"] = ns.context_from
            elif ns.clear_context_from:
                body["context_from"] = []
            if ns.deliver is not None:
                # The route replaces options as a whole, so start from the saved ones.
                try:
                    choice: dict[str, Any] = {}
                    _job_cli_deliver(choice, ns.deliver)
                except ValueError as exc:
                    ctx.err.write(f"{exc}\n")
                    return EXIT_USAGE
                saved = _saved_job(client, ns.job_id)
                if not isinstance(saved.get("options"), dict):
                    ctx.err.write("the hub did not return this job's saved options; nothing was changed\n")
                    return EXIT_FAILED
                options = {key: value for key, value in saved["options"].items() if key != "deliver"}
                for key in ("continuity", "context_from"):
                    if key in body:
                        options[key] = body.pop(key)
                body["options"] = {**options, **choice}
        if ns.name:
            body["name"] = ns.name
        if ns.when:
            body["schedule_text"] = ns.when
        if ns.action_json:
            try:
                body["action"] = json.loads(ns.action_json)
                if ns.media_id:
                    if not isinstance(body["action"], dict) or body["action"].get("type") != "remind":
                        raise ValueError("--media-id requires a reminder action")
                    body["action"]["media_ids"] = ns.media_id
            except ValueError as exc:
                ctx.err.write(f"{exc}\n")
                return EXIT_USAGE
        if not body:
            ctx.err.write("nothing to change — pass --name, --when or --action\n")
            return EXIT_USAGE
        default = ""
        if (ns.deliver or "").strip() == "default":
            action = body.get("action") or (_saved_job(client, ns.job_id) if saved is None else saved).get("action")
            default = _default_job_target(action)
        _warn_unready_targets(ctx, client, body, default)
        reply = _guarded_job_call(ctx, lambda: client.request("PATCH", f"/api/jobs/{ns.job_id}", _selection_body(ns, body)))
        if reply is None:
            return EXIT_FAILED
        if ns.json:
            ctx.dump(reply)
            return EXIT_OK
        job = reply.get("job") or {}
        if not reply.get("ok"):
            ctx.say(f"{ns.job_id}: {reply.get('error') or reply}")
            return EXIT_OK
        ctx.say(f"edited {job.get('id')}  {job.get('schedule_text')} ({job.get('cron')})  {job.get('name')}")
        return EXIT_OK
    if ns.action == "runs":
        if ns.limit is not None and not 1 <= ns.limit <= 100:
            ctx.err.write("run limit must be 1-100\n")
            return EXIT_USAGE
        if ns.before is not None and not 1 <= ns.before < 2**63:
            ctx.err.write("--before must be a positive run ID within the signed 64-bit range\n")
            return EXIT_USAGE
        path = (f"/api/jobs/{quote(ns.job_id, safe='')}/runs" if ns.job_id else "/api/jobs/runs")
        params = {k: v for k, v in (("limit", ns.limit), ("before", ns.before)) if v is not None}
        reply = client.get(path + ("?" + urlencode(params) if params else "")) or {}
        if ns.json:
            machine(reply)
            return EXIT_OK
        runs = reply.get("runs") or []
        if not runs:
            ctx.say("no older runs retained" if ns.before is not None else "no runs retained")
        for run in runs:
            number = f"#{run['id']}  " if type(run.get("id")) is int else ""
            end = f" → {_log_display(owner_time.shown(run['finished_at'], owner_time.RUN), 40)}" if run.get("finished_at") else ""
            ctx.say(f"{number}{_log_display(run.get('job_id'), 80)}  {_log_display(owner_time.shown(run.get('started_at'), owner_time.RUN), 40)}{end}  "
                    f"{_log_display(run.get('status'), 20):7s} {_log_display(run.get('summary'), 100)}")
            if run.get("error") and run["error"] != run.get("summary"):
                ctx.say(f"  {_log_display(run['error'])}")
        before = reply.get("next_before")
        if type(before) is int and before > 0:
            ctx.say(f"Use --before {before} with the same filters for older runs.")
        return EXIT_OK
    if ns.action in ("delete", "remove"):
        reply = client.request("DELETE", f"/api/jobs/{ns.job_id}") or {}
        ctx.say(f"deleted {ns.job_id}" if reply.get("ok") else f"{ns.job_id}: {reply}")
        return EXIT_OK
    body = {"reason": ns.reason} if ns.action == "pause" and ns.reason else {}
    reply = client.post(f"/api/jobs/{ns.job_id}/{ns.action}", body) or {}
    if ns.json:
        ctx.dump(reply)
        return EXIT_OK
    job = reply.get("job") or {}
    if ns.action == "run":
        receipt = reply.get("request")
        if isinstance(receipt, dict):
            ctx.say(f"accepted · {receipt.get('status')} · request {receipt.get('id')}; "
                    f"nerva jobs status {ns.job_id} --request {receipt.get('id')}")
            return EXIT_OK
        run = reply.get("run") or {}
        ctx.say(f"{run.get('status')}: {run.get('summary', '')}")
        return EXIT_OK if run.get("status") in {"ok", "pending"} else EXIT_FAILED
    state = "paused" if job.get("paused_reason") else "runnable"
    ctx.say(f"{ns.job_id} is {state}")
    return EXIT_OK


def cmd_sessions(ns: argparse.Namespace, ctx: Context) -> int:
    from agents.core import session_words

    if getattr(ns, "archived", False) and getattr(ns, "session_action", None) is not None:
        ctx.err.write("--archived is only available when listing sessions.\n")
        return EXIT_USAGE
    if getattr(ns, "session_action", None) in {"history", "browse"}:
        ns.interactive = ns.interactive or ns.session_action == "browse"
        return _session_history(ns, ctx)
    if getattr(ns, "session_action", None) == "search":
        from .session_search import run as run_session_search
        return run_session_search(ns, ctx)
    if getattr(ns, "session_action", None) in {"branch", "move"}:
        from .session_branch import run as run_session_branch
        return run_session_branch(ns, ctx)
    if getattr(ns, "session_action", None) in {"prune", "delete", "undelete"}:
        from .session_prune import run as run_session_prune
        return run_session_prune(ns, ctx)
    if (getattr(ns, "session_action", None) in {"list", "pinned", "stats"}
            or getattr(ns, "session_action", None) == "archive" and ns.session_id is None):
        from .session_list import run as run_session_list
        return run_session_list(ns, ctx)
    if getattr(ns, "session_action", None) == "archive" and (ns.prune_apply or ns.visitors or session_words.fields(ns)):
        ctx.err.write("Give a conversation id or a filter, not both.\n")
        return EXIT_USAGE
    if getattr(ns, "session_action", None) in {"rename", "pin", "unpin", "archive", "unarchive", "close"}:
        return _organize_session(ns, ctx)
    if getattr(ns, "session_action", None) == "transcript":
        return _export_session_transcript(ns, ctx)
    if getattr(ns, "session_action", None) == "restore":
        return _restore_session_transcript(ns, ctx)
    if getattr(ns, "session_action", None) == "continue":
        reply = ctx.client().post("/sessions/continue", {"source_session_id": ns.source_session_id, "request_id": ns.request_id})
        if ns.json:
            ctx.dump(reply)
        else:
            ctx.say(f"Created {reply['session_id']}; continue with nerva chat --session {reply['session_id']} MESSAGE")
            if type(reply.get("earlier_turns")) is int and reply["earlier_turns"] > 0:
                ctx.say(f"It starts from the newest messages; {reply['earlier_turns']} earlier ones stay in {ns.source_session_id}.")
        return EXIT_OK
    if getattr(ns, "session_action", None) == "import":
        from .client import is_loopback_url
        from .foreign_sessions import ForeignSourceError, read_file

        if not is_loopback_url(hub_url(ctx.environ)):
            ctx.err.write("foreign transcripts can only be imported to a local hub\n")
            return EXIT_AUTH
        try:
            parsed = read_file(ns.foreign_source, ns.path)
        except ForeignSourceError as exc:
            ctx.err.write(f"{exc}\n")
            return EXIT_FAILED
        import uuid
        reply = ctx.client().post("/sessions/import", {**parsed, "request_id": str(uuid.uuid4())})
        if ns.json:
            ctx.dump(reply)
        else:
            ctx.say(f"Imported {reply['session_id']}; resume with nerva chat -r {reply['session_id']} MESSAGE")
        return EXIT_OK
    if getattr(ns, "session_action", None) == "export":
        return _export_trajectories(ns, ctx)
    reply = ctx.client().get("/sessions?archived=true" if getattr(ns, "archived", False) else "/sessions")
    sessions = (reply or {}).get("sessions") or []
    if ns.json:
        ctx.dump(sessions)
        return EXIT_OK
    if not sessions:
        ctx.say("no sessions recorded")
        return EXIT_OK
    for row in sessions:
        # H440: the id a resume opens. ``continuations`` counts the other sessions of the
        # row's conversation (earlier parts, other branches); ``earlier_part`` marks a
        # session that was continued and then used again.
        sid = row.get("resume_id") or row.get("session_id") or row.get("id") or "?"
        started = owner_time.shown(row.get("started_at"))
        title = row.get("title") or ""   # H413
        more = row.get("continuations") or 0
        note = (f"  (+{more} other session{'' if more == 1 else 's'} in this conversation)"
                if isinstance(more, int) and not isinstance(more, bool) and more > 0 else "")
        if row.get("earlier_part") is True:
            note += "  (earlier part, still in use)"
        holder = row.get("holder")       # D13: the process a chat on this session runs in
        if isinstance(holder, dict) and _count_value(holder.get("pid")):
            note += (f"  ({'answering' if holder.get('answering') is True else 'open'} in hub process "
                     f"{holder['pid']})")
        ctx.say(f"{sid}  {started}  {title}".rstrip() + note)
    return EXIT_OK


_NO_TELEGRAM_FILTER = "This hub cannot filter by Telegram; update it or leave out --telegram.\n"


def _session_history(ns: argparse.Namespace, ctx: Context) -> int:
    from .session_history import (
        FilterUnsupported,
        collect_history,
        display_text,
        encode_history,
        validate_options,
    )

    options = {"archived": ns.history_archived, "limit": ns.limit, "max_pages": ns.max_pages,
               "cursor": ns.cursor, "agent": ns.agent, "unassigned": ns.unassigned,
               "older_than_days": ns.older_than_days, "query": ns.query,
               "source": ns.source, "min_tool_calls": ns.min_tool_calls,
               "max_tool_calls": ns.max_tool_calls, "telegram": ns.telegram}
    if ns.interactive and (ns.json or not (_is_tty(ctx.inp) and _is_tty(ctx.out))):
        ctx.err.write("Interactive history needs a terminal on stdin and stdout and cannot use --json.\n")
        return EXIT_USAGE
    try:
        validate_options(**options)
    except ValueError:
        ctx.err.write("Invalid session history options; see sessions history --help.\n")
        return EXIT_USAGE
    if ns.interactive:
        return _browse_session_history(ctx, options)
    try:
        document = collect_history(ctx.client(), **options)
        encoded = encode_history(document)
    except HubUnavailable:
        ctx.err.write("Session history hub unavailable.\n")
        return EXIT_NO_HUB
    except HubError as exc:
        if exc.status in (401, 403):
            return not_let_in(ctx, exc, "Session history request refused.")
        ctx.err.write("Session history request refused.\n")
        return EXIT_FAILED
    except FilterUnsupported:
        ctx.err.write(_NO_TELEGRAM_FILTER)
        return EXIT_FAILED
    except (ValueError, TypeError, RecursionError, UnicodeError, OverflowError):
        ctx.err.write("Could not read session history.\n")
        return EXIT_FAILED
    if ns.json:
        ctx.out.write(encoded)
    else:
        lines = []
        for row in document["sessions"]:
            sid = row.get("resume_id") or row.get("session_id") or row.get("id")
            fields = (sid, owner_time.shown(row.get("started_at")), row.get("agent_id"),
                      row.get("title") or row.get("summary"))
            if "source" in row:
                fields += (row["source"],
                           row["tool_calls"] if row["tool_calls"] is not None else "unknown")
            if row.get("delivery_channel") == "telegram":
                fields += ("[telegram]",)
            if row.get("earlier_parts"):
                fields += (f"[continues {', '.join(row['earlier_parts'])}]",)
            lines.append("  ".join(display_text(value) for value in fields).rstrip())
        ctx.say("\n".join(lines) if lines else "No matching sessions in this scan.")
        ctx.err.write(f"Bounded client-side metadata scan: {document['scanned_pages']} pages, "
                      f"{document['scanned_rows']} rows; stop_reason={document['stop_reason']}.\n")
        if document["next_cursor"] is not None:
            ctx.err.write(f"Resume with --cursor {document['next_cursor']} and the same filters; "
                          "this is not a fixed snapshot.\n")
    return EXIT_OK


def _browse_session_history(ctx: Context, options: dict) -> int:
    from .session_history import FilterUnsupported, collect_history, display_text

    try:
        client = ctx.client()
    except HubUnavailable:
        ctx.err.write("Session history hub unavailable.\n")
        return EXIT_NO_HUB
    options["include_activity"] = True
    seen_cursors = {options["cursor"]} if options["cursor"] is not None else set()
    while True:
        try:
            document = collect_history(client, **options)
        except HubUnavailable:
            ctx.err.write("Session history hub unavailable.\n")
            return EXIT_NO_HUB
        except HubError as exc:
            if exc.status in (401, 403):
                return not_let_in(ctx, exc, "Session history request refused.")
            ctx.err.write("Session history request refused.\n")
            return EXIT_FAILED
        except FilterUnsupported:
            ctx.err.write(_NO_TELEGRAM_FILTER)
            return EXIT_FAILED
        except (ValueError, TypeError, RecursionError, UnicodeError, OverflowError):
            ctx.err.write("Could not read session history.\n")
            return EXIT_FAILED
        rows = document["sessions"]
        for number, row in enumerate(rows, 1):
            sid = row.get("id") or row["session_id"]
            title = display_text(row.get("title") or row.get("summary"))[:120]
            calls = row["tool_calls"] if row["tool_calls"] is not None else "unknown"
            ctx.say(f"{number}. {sid}  {display_text(owner_time.shown(row.get('started_at')))[:32]}  "
                    f"{title}  [{row['source']} · {calls} retained tool call{'s' if calls != 1 else ''}"
                    f"{' · telegram' if row.get('delivery_channel') == 'telegram' else ''}]")
        if not rows:
            ctx.say("No matching sessions in this scan.")
        pages = document["scanned_pages"]
        more = "More history available." if document["next_cursor"] else "End of history."
        ctx.say(f"Scanned {pages} page{'s' if pages != 1 else ''}. {more}")
        while True:
            ctx.out.write("Select a number, n for next page, or q to quit > ")
            ctx.out.flush()
            answer = ctx.inp.readline()
            if not answer or answer.strip().lower() in ("q", "quit", ""):
                return EXIT_OK
            answer = answer.strip().lower()
            if answer == "n":
                if document["next_cursor"] is None:
                    ctx.say("No more pages.")
                    continue
                if document["next_cursor"] in seen_cursors:
                    ctx.err.write("Session history cursor repeated.\n")
                    return EXIT_FAILED
                seen_cursors.add(document["next_cursor"])
                options["cursor"] = document["next_cursor"]
                break
            if (len(answer) > 4 or not answer.isascii() or not answer.isdecimal()
                    or not 1 <= int(answer) <= len(rows)):
                ctx.say("Choose a shown number, n, or q.")
                continue
            sid = rows[int(answer) - 1].get("id") or rows[int(answer) - 1]["session_id"]
            try:
                resolved = client.post("/sessions/resolve", {"selector": sid, "latest_mode": False})
            except HubUnavailable:
                ctx.err.write("Session recap hub unavailable.\n")
                return EXIT_NO_HUB
            except HubError as exc:
                if exc.status in (401, 403):
                    return not_let_in(ctx, exc, "Session recap request refused.")
                ctx.err.write("Session recap request refused.\n")
                return EXIT_FAILED
            recap = resolved.get("recap") if isinstance(resolved, dict) else None
            if (not isinstance(resolved, dict) or resolved.get("session_id") != sid
                    or not isinstance(recap, dict) or not isinstance(recap.get("text"), str)):
                ctx.err.write("Could not confirm selected session recap.\n")
                return EXIT_FAILED
            rendered = "\n".join(display_text(line) for line in recap["text"][:16000].splitlines())
            ctx.say(rendered + ("\n[recap truncated]" if len(recap["text"]) > 16000 else ""))


def _organize_session(ns: argparse.Namespace, ctx: Context) -> int:
    from agents.core.validation import is_valid_session_id as valid_session_id

    from .session_organization import organization_receipt, organization_title

    if not valid_session_id(ns.session_id):
        ctx.err.write("Invalid session identifier for session organization.\n")
        return EXIT_USAGE
    action = ns.session_action
    try:
        title = organization_title(ns.title) if action == "rename" else None
    except ValueError:
        ctx.err.write("A title must be one line of 1 to 100 characters.\n")
        return EXIT_USAGE
    try:
        client = ctx.client()
        if action == "rename":
            reply = client.request("PATCH", f"/sessions/{ns.session_id}/title", {"title": title})
        else:
            reply = client.post(f"/sessions/{ns.session_id}/{action}", {})
        receipt = organization_receipt(reply, ns.session_id, action, title)
    except HubUnavailable:
        ctx.err.write("Session organization hub unavailable; the change may have applied; inspect before retry.\n")
        return EXIT_NO_HUB
    except HubError as exc:
        if exc.status in (401, 403):
            return not_let_in(ctx, exc, "Session organization request refused.")
        reason = f" ({exc.reason})" if exc.reason in ("title_taken", "title_reserved", "still_running", "session_busy") else ""
        ctx.err.write(f"Session organization request refused{reason}.\n")
        return EXIT_FAILED
    except (ValueError, TypeError, RecursionError):
        ctx.err.write("Could not confirm session organization; the change may have applied; inspect before retry.\n")
        return EXIT_FAILED
    if ns.json:
        ctx.dump(receipt)
    elif action == "rename":
        ctx.say(f"Renamed {ns.session_id}: {title}")
    else:
        ctx.say(f"Confirmed {action} for conversation {ns.session_id}.")
        if ended := receipt.get("ended"):
            ctx.say("Ended: " + ", ".join(f"{count} {(what if count != 1 else what.removesuffix('s')).replace('_', ' ')}" for what, count in ended.items()) + ".")
    return EXIT_OK


def _export_session_transcript(ns: argparse.Namespace, ctx: Context) -> int:
    from .session_transcript import (
        encode_transcript,
        valid_session_id,
        whole_transcript,
        write_transcript_file,
    )

    if not valid_session_id(ns.session_id):
        ctx.err.write("Invalid session identifier for retained transcript.\n")
        return EXIT_USAGE
    if ns.whole and ns.transfer:
        ctx.err.write("--all writes a file for reading; use it without --transfer.\n")
        return EXIT_USAGE
    try:
        if ns.whole:
            data = whole_transcript(ctx.client(), ns.session_id)
        else:
            reply = ctx.client().get(f"/sessions/{ns.session_id}/transcript"
                                     + ("?transfer=true" if ns.transfer else ""))
            data = encode_transcript(reply, ns.session_id, transfer=ns.transfer)
            if ns.transfer:     # its format has no place to say it
                reply = ctx.client().get(f"/sessions/{ns.session_id}/transcript")
            if type(reply.get("earlier_turns")) is int and reply["earlier_turns"] > 0:
                ctx.err.write(f"{reply['earlier_turns']} earlier messages are not included; "
                              f"`nerva sessions transcript {ns.session_id} --all` writes every message.\n")
        if ns.out == "-":
            ctx.out.write(data.decode("utf-8") + "\n")
        else:
            write_transcript_file(ns.out, data)
            ctx.err.write("Saved retained current history transcript.\n")
        return EXIT_OK
    except HubUnavailable:
        ctx.err.write("Retained session transcript hub unavailable.\n")
        return EXIT_NO_HUB
    except HubError as exc:
        if exc.status in (401, 403):
            return not_let_in(ctx, exc, "Retained session transcript request refused.")
        ctx.err.write("Retained session transcript request refused.\n")
        return EXIT_FAILED
    except (ValueError, TypeError, RecursionError, OSError):
        ctx.err.write("Could not export retained session transcript.\n")
        return EXIT_FAILED


def _restore_session_transcript(ns: argparse.Namespace, ctx: Context) -> int:
    import hashlib

    from .session_transcript import MAX_TRANSCRIPT_TURNS, read_transcript_file, valid_session_id

    if ns.confirm is not None and re.fullmatch(r"[0-9a-f]{64}", ns.confirm) is None:
        ctx.err.write("Confirmation must be the 64-character preview SHA-256.\n")
        return EXIT_USAGE
    if not is_loopback_url(hub_url(ctx.environ)):
        ctx.err.write("Session restore requires a local hub.\n")
        return EXIT_AUTH
    try:
        raw = read_transcript_file(ns.file)
        digest = hashlib.sha256(raw.encode("utf-8")).hexdigest()
        preview = ns.confirm is None
        body = {"transcript": raw}
        if not preview:
            if ns.confirm != digest:
                ctx.err.write("The file changed or the confirmation did not match. Preview it again.\n")
                return EXIT_FAILED
            body["confirm_sha256"] = digest
        reply = ctx.client().post("/sessions/import", body)
        sid = "source_session_id" if preview else "session_id"
        keys = (sid, "turn_count", "title", "archived", "pinned", "existing")
        if preview:
            keys += ("preview_sha256", "legacy")
        if not isinstance(reply, dict) or not set(keys) <= reply.keys():
            raise ValueError("Invalid restore receipt")
        result = {key: reply[key] for key in keys}
        for opt in ("archive_origin", "project_id", "requested_project_id", "project_status"):
            if opt in reply:
                result[opt] = reply[opt]
        title = result["title"]
        origin = result.get("archive_origin")
        project_id = result.get("project_id")
        req_project = result.get("requested_project_id")
        proj_status = result.get("project_status")
        if (not valid_session_id(result[sid])
                or type(result["turn_count"]) is not int or not 0 < result["turn_count"] <= MAX_TRANSCRIPT_TURNS
                or (title is not None and not isinstance(title, str))
                or any(type(result[key]) is not bool for key in ("archived", "pinned", "existing"))
                or (origin is not None and origin not in ("manual", "auto_idle", "imported"))
                or (project_id is not None and (not isinstance(project_id, str) or not valid_session_id(project_id)))
                or (req_project is not None and (not isinstance(req_project, str) or not valid_session_id(req_project)))
                or (proj_status is not None and proj_status not in ("attached", "absent"))
                or (preview and (result["preview_sha256"] != digest or type(result["legacy"]) is not bool))):
            raise ValueError("Invalid restore receipt")
        if ns.json:
            ctx.dump(result)
        else:
            label = "Already restored" if result["existing"] else "Preview" if preview else "Restored"
            extras = []
            if origin:
                extras.append(f"origin={origin}")
            if proj_status == "attached" and project_id:
                extras.append(f"project={project_id}")
            elif proj_status == "absent" and req_project:
                extras.append(f"project={req_project} (absent, detached)")
            suffix = (", " + ", ".join(extras)) if extras else ""
            ctx.say(f"{label} · {result[sid]} · {result['turn_count']} turns · "
                    f"{json.dumps(title, ensure_ascii=True)} · archived={result['archived']}, pinned={result['pinned']}{suffix}")
            if preview:
                if result["existing"]:
                    ctx.say("The existing copy will keep its current placement.")
                elif result["legacy"]:
                    ctx.say("This older export has no placement. The copy will be archived and unpinned.")
                ctx.say("Only the owner can resume imported text. Files, tools and project links stay behind.")
                ctx.say(f"To confirm, repeat this command with --confirm {digest}")
        return EXIT_OK
    except HubUnavailable:
        ctx.err.write("Session restore hub unavailable. Check the destination before retrying.\n")
        return EXIT_NO_HUB
    except HubError as exc:
        if exc.status in (401, 403):
            return not_let_in(ctx, exc, "Session restore request refused.")
        ctx.err.write("Session restore request refused.\n")
        return EXIT_FAILED
    except (ValueError, TypeError, UnicodeError, OSError):
        ctx.err.write("Could not read or restore session transcript.\n")
        return EXIT_FAILED


def _export_trajectories(ns: argparse.Namespace, ctx: Context) -> int:
    """H652 — ``nerva sessions export ID --sharegpt``: one JSONL row per saved turn, to
    ``-o`` or stdout; the count (and why there may be none) goes to stderr, so a pipe
    into a trainer reads only rows."""
    from urllib.parse import quote

    query = f"format={ns.export_format}" + ("&completed_only=true" if ns.completed_only else "")
    reply = ctx.client().get(f"/sessions/{quote(ns.session_id, safe='')}/trajectories?{query}") or {}
    if ns.json:
        ctx.dump(reply)
        return EXIT_OK
    rows = reply.get("trajectories") or []
    data = "".join(json.dumps(row, ensure_ascii=False) + "\n" for row in rows)
    if ns.out == "-":
        ctx.out.write(data)
    else:
        with open(ns.out, "w", encoding="utf-8") as handle:
            handle.write(data)
    noun = "trajectory" if len(rows) == 1 else "trajectories"
    ctx.err.write(f"{len(rows)} {noun} ({ns.export_format}) from session {ns.session_id}"
                  + ("" if ns.out == "-" else f" written to {ns.out}") + "\n")
    if not rows and reply.get("capture_enabled") is False:
        ctx.err.write("trajectory capture is off; set NERVA_SAVE_TRAJECTORIES=1 on the hub to save full turns\n")
    return EXIT_OK


#: How `nerva todo` draws a status — the same four Hermes uses.
_TODO_MARKS = {"pending": "[ ]", "in_progress": "[>]", "completed": "[x]", "cancelled": "[-]"}


#: Who wrote an item's text, when it was not the owner (the posture's principal).
_TODO_WRITERS = {"guest": "guest turn", "system": "background turn"}


def _todo_tags(item: dict) -> list[str]:
    """What the owner should know about an item's text: a guest's or a household
    member's turn wrote it (``operator/guest`` reads as a household turn), a background
    turn did, or it came from an untrusted source."""
    by = str(item.get("by") or "")
    surface, _, principal = by.partition("/")
    tags = []
    if principal == "guest" and surface == "operator":
        tags.append("household turn")
    elif principal in _TODO_WRITERS:
        tags.append(_TODO_WRITERS[principal])
    if item.get("tainted") is True:
        tags.append("untrusted source")
    return tags


def _plan_shape_ok(plan) -> bool:
    return isinstance(plan, dict) and isinstance(plan.get("todos"), list) and all(
        isinstance(item, dict) for item in plan["todos"])


def _print_plan(ctx: Context, plan: dict) -> None:
    todos = plan.get("todos") or []
    done = sum(1 for item in todos if item.get("status") == "completed")
    head = [str(plan.get("session_id") or "?")]
    head += [str(plan[key]) for key in ("agent", "posture") if plan.get(key)]
    stamp = plan.get("updated_at")
    if isinstance(stamp, (int, float)) and not isinstance(stamp, bool):
        head.append("updated " + owner_time.shown(stamp))
    head.append(f"{done}/{len(todos)} done")
    ctx.say("  ·  ".join(head))
    # Subtasks sit under their parent (H666); a missing, self or cyclic parent draws at
    # the top and nothing is dropped (agents/core/todo_tree.py).
    from agents.core.todo_tree import tree

    for item, depth in tree(todos, lambda row: row.get("id"), lambda row: row.get("parent")):
        mark = _TODO_MARKS.get(str(item.get("status")), "[?]")
        tags = _todo_tags(item)
        ctx.say("  " * (depth + 1) + f"{mark} {item.get('content', '')}"
                + (f"  ({', '.join(tags)})" if tags else ""))


def cmd_todo(ns: argparse.Namespace, ctx: Context) -> int:
    """H315 — what the agent has planned and where it stands, read-only.

    The plans are the ones the model keeps with its `todo` tool; the owner reads them
    here, in the Decision Inbox, and in the tool trail (`nerva tools`), before any
    approval card they lead to appears.
    """
    if ns.session is not None:
        from agents.core.validation import is_valid_session_id

        if not is_valid_session_id(ns.session):
            ctx.err.write(f"not a session id: {ns.session!r} (letters, digits, _ and -)\n")
            return EXIT_USAGE
        plan = ctx.client().get(f"/sessions/{ns.session}/todo")
        if not _plan_shape_ok(plan):
            ctx.err.write("unexpected reply from the hub: no plan in it\n")
            return EXIT_FAILED
        if ns.json:
            ctx.dump(plan)
        elif not plan.get("todos"):
            ctx.say(f"no plan for {ns.session}")
        else:
            _print_plan(ctx, plan)
        return EXIT_OK
    reply = ctx.client().get("/sessions/todo")
    plans = reply.get("plans") if isinstance(reply, dict) else None
    if not isinstance(plans, list) or not all(_plan_shape_ok(plan) for plan in plans):
        ctx.err.write("unexpected reply from the hub: no list of plans in it\n")
        return EXIT_FAILED
    if ns.json:
        ctx.dump(reply)
        return EXIT_OK
    if not plans:
        ctx.say("no plans yet — the agent writes one when it works through a multi-step task")
        return EXIT_OK
    for plan in plans:
        _print_plan(ctx, plan)
    return EXIT_OK


#: Replies that are NOT an answer. The hub returns each of these as a normal HTTP 200
#: ``{"reply": …}``, so a caller that only looks at the status code cannot tell a refused
#: turn from a real one — and a script would treat "Internal error." as the model's
#: opinion. Each entry maps the hub's own wording to a short machine reason.
#:
#: This is a COPY of constants that live in `agents.core.*`, kept here because the CLI's
#: parser and completion must stay stdlib-only (importing the orchestrator to read one
#: string would pull the whole runtime into `nerva --help`). A copy can drift, so the
#: drift is made loud rather than silent: ``test_nerva_oneshot.py`` imports the real
#: constants and fails the moment one of them changes. Treat a failure there as this
#: table needing an update, not as a broken test.
_NOT_AN_ANSWER: dict[str, str] = {
    # agents.core.agent_runtime._APPROVAL_REPLY
    "I paused the tool loop because this action requires approval.":
        "the turn queued an action for approval and was not executed",
    # agents.core.orchestrator.TURN_BUSY_REPLY
    "I'm still working on your previous message — send that again in a moment.":
        "the session was busy with the previous turn",
    # agents.core.turn_runtime.TURN_CAPACITY_REPLY
    "I'm already working on as many conversations as I can handle at once — "
    "send that again in a moment.":
        "the hub was already running as many turns as it may",
    # agents.core.turn_runtime.TURN_STALLED_REPLY
    "I stopped working on that message: it had made no progress for too long. A step that "
    "was already running may still finish, so check what changed before you send it again.":
        "the hub ended the turn: it had made no progress for too long",
    # agents.core.conversation_clock.CONTEXT_REFUSED_REPLY
    "I stopped this turn because its context could not be safely prepared. Please retry; if this persists, reduce the context size.":
        "the turn was refused: its context could not be safely prepared",
    # Older hubs used the pre-dispatch-CAS wording; retain refusal recognition.
    "I stopped this turn because its context compaction could not be safely committed. Please retry.":
        "the turn was refused: its context could not be safely compacted",
    # agents.core.session_continuation.CONTINUATION_REFUSED_REPLY
    "I stopped this turn because this continued conversation could not be safely restored.":
        "the turn was refused: the continued conversation could not be restored",
    # agents.core.llm.base.LOCAL_SELECTION_UNAVAILABLE_REPLY
    "\u26a0\ufe0f No local language model is available. Start LM Studio or Ollama and try again.":
        "no local model is available",
    # agents.core.llm.base.BANK_FIGURES_LOCAL_REPLY
    "\u26a0\ufe0f Bank figures are answered by a model on this computer only, and none can take this turn. "
    "Start LM Studio or Ollama and ask Gecko, or turn on "
    "\"Let a cloud model read bank balances and spending\" in Settings, LLM.":
        "no local model could take the turn that read bank figures",
    # agents.core.llm.base.BANK_FIGURES_ELSEWHERE_REPLY
    "\u26a0\ufe0f Bank figures are answered by a model on this computer only, and your model server is on another "
    "computer or behind a proxy. Start LM Studio or Ollama here, set its address in Settings, LLM, and restart "
    "Nerva, or turn on \"Let a cloud model read bank balances and spending\" there, which also lets the other "
    "computer answer.":
        "the model server that would read bank figures is not on this computer",
    # agents.core.llm.base.CLOUD_SELECTION_UNAVAILABLE_REPLY
    "\u26a0\ufe0f Athena requires a cloud route. "
    "Choose an available cloud provider or switch to Frigga for a local answer.":
        "Athena has no eligible cloud route",
    # agents.core.llm.base.THINKING_EXHAUSTED_REPLY
    "\u26a0\ufe0f The model spent its whole answer budget thinking and produced no visible "
    "answer. Ask again more narrowly, or raise llm.max_tokens (or load a larger-context model).":
        "the model exhausted its answer budget without a visible answer",
    # agents.core.llm.base.OUTPUT_LIMIT_REPLY
    "\u26a0\ufe0f The model reached its output limit without an answer to show. Ask again more narrowly, "
    "or raise llm.max_tokens (or load a larger-context model).":
        "the model reached its output limit without a visible answer",
    # agents.core.llm.base.NO_VISIBLE_ANSWER_REPLY
    "\u26a0\ufe0f The model finished without a visible answer. Ask again more narrowly.":
        "the model finished without a visible answer",
    # agents.core.channels.outbound_safety.EMPTY_TURN_REPLY
    "I finished that turn without an answer to send. Send the message again, "
    "or check /status if this keeps happening.":
        "the model answered with nothing",
    # agents/web.py — the chat route's own two failure replies
    "Internal error.": "the hub failed while handling the turn",
    "Jarvis not initialized.": "the hub has no orchestrator",
    # agents.core.agent_runtime — the tool loop's own stops. Each one means the turn
    # gave up part-way; a script that read them as answers would pipe "I stopped the
    # tool loop because the same tool kept failing." into whatever consumes the reply
    # and record the run as a success.
    "I stopped the tool loop because it reached the safety deadline.":
        "the tool loop stopped: it reached the safety deadline",
    "I stopped the tool loop because its context exceeded the safety budget.":
        "the tool loop stopped: its context exceeded the safety budget",
    "I stopped the tool loop because the model context window metadata could not be validated.":
        "the tool loop stopped: the context window could not be validated",
    "I stopped the tool loop because it kept repeating the same tool call.":
        "the tool loop stopped: it kept repeating the same call",
    "I stopped the tool loop because the same tool kept failing.":
        "the tool loop stopped: the same tool kept failing",
}

#: One stop reason is built with an f-string — agent_runtime's "I stopped the tool loop
#: after N model turns because …" — so no table of exact strings can hold the family.
#: The shared opening is the rule, which also covers stops added after this was written.
_NOT_AN_ANSWER_PREFIXES: dict[str, str] = {
    "I stopped the tool loop": "the tool loop stopped before the turn finished",
}


def _not_an_answer(answer: str) -> str | None:
    """The machine reason this reply is not an answer, or ``None`` if it is one.

    Matched by CONTAINMENT, not equality. The hub does not hand `/chat` the agent's
    reply verbatim: `Orchestrator._synthesize` wraps a single specialist's answer as
    ``"[athena]: …"`` whenever `jarvis` is not among the responders — which is the
    ordinary routed path, not an edge case. An equality test read that wrapper as a
    completed turn and exited 0 with a queued approval printed as the answer, which is
    exactly the Hermes behaviour this verb exists to invert.

    Containment survives the wrapper. It does NOT survive the other synthesis branch,
    where `jarvis.synthesize` re-writes the text through a model. The hub's source-assigned
    ``runtime_stops`` and ``pending_approvals`` fields cover those paths; this table is
    the fallback for older hubs. The trade is deliberate:
    a model that quotes one of these sentences verbatim makes the verb exit non-zero
    with a stated reason, which is the safe direction to be wrong in.
    """
    text = " ".join(str(answer or "").split())
    for sentinel, reason in _NOT_AN_ANSWER.items():
        if " ".join(sentinel.split()) in text:
            return reason
    for prefix, reason in _NOT_AN_ANSWER_PREFIXES.items():
        if prefix in text:
            return reason
    return None


def _pending_ids(raw: Any) -> tuple[list[Any], bool]:
    """``(ids, reported_but_unreadable)`` from a hub's ``pending_approvals``.

    A ``str`` is iterable, so ``list("71")`` is ``['7', '1']`` — two approval ids that
    do not exist, handed to the operator as things to go and decide. Anything that is
    not a list or a tuple is reported as present-but-unreadable rather than exploded:
    a wrong id is worse than no id, because the operator can act on it.
    """
    if not raw:
        return [], False
    if isinstance(raw, (list, tuple)):
        return list(raw), False
    return [], True

#: An escape sequence is stripped whole, terminator included. Dropping only the ESC byte
#: would leave `[2J` behind: inert on a terminal, but noise in the string a script parses.
#: CSI and OSC cover what a model or an echoed tool result actually emits — colour, cursor
#: moves, window titles; anything else falls through to _ANSWER_CONTROL below.
_ANSWER_ESCAPE = re.compile(
    # OSC/DCS/APC/PM: payload bounded, and a newline ends it. Unbounded, one stray
    # `ESC ]` swallowed every character up to the next BEL — across newlines, deleting
    # real answer text; and when no terminator ever arrived the match failed outright
    # and the payload (`0;rm -rf /`) was emitted as visible text, which is the thing
    # the comment above says must not happen. Bounded, both cases lose at most one
    # line of a reply that already contained a terminal escape.
    r"\x1b[\]PX^_][^\x1b\x07\n]{0,256}(?:\x07|\x1b\\|(?=\n)|$)"
    r"|\x1b\[[0-?]*[ -/]*[@-~]"             # CSI … final byte
    r"|\x1b[@-Z\\-_]"                       # two-character escapes
)

#: An answer may legitimately contain newlines and tabs; everything else in the C0/C1
#: range is stripped so a model (or anything upstream of it) cannot repaint the terminal
#: or forge output in a piped run. Deliberately NOT `_plain`, which also eats \n and
#: truncates at 200 characters — that would destroy the payload.
#: H224 review m1: also the bidi controls and zero-width marks (U+200B-U+200F,
#: U+202A-U+202E, U+2066-U+2069, U+FEFF), which can reorder or hide what a reader sees;
#: H223 review: also U+061C (Arabic letter mark), U+2060-U+2064 (word joiner and invisible
#: operators) and U+2028/U+2029 (line and paragraph separators).
_ANSWER_CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f\u061c\u200b-\u200f\u2028-\u202e\u2060-\u2064\u2066-\u2069\ufeff]")


def _answer_text(reply: Any) -> str:
    text = str(reply if reply is not None else "")
    return _ANSWER_CONTROL.sub("", _ANSWER_ESCAPE.sub("", text))


def _write_answer(ctx: Context, text: str, *, stream: Any = None) -> None:
    """Put the answer on stdout (or *stream*) without letting encoding turn a 0 into a crash.

    stdout's encoding belongs to the caller — a pipe under ``LC_ALL=C`` is ascii — and
    a model may answer in any script. A raw write can therefore raise UnicodeEncodeError
    *after* the turn succeeded, which a caller reads as "the turn did not complete" for
    a turn that did, and which skips the receipt that was promised on every path.
    """
    out = ctx.out if stream is None else stream
    try:
        out.write(text + "\n")
        return
    except UnicodeEncodeError:
        pass
    encoding = getattr(out, "encoding", None) or "utf-8"
    out.write(text.encode(encoding, "backslashreplace").decode(encoding, "replace") + "\n")


def _recall_lines(reply: Any) -> list[str]:
    """H430 — the turn's memory recall indicator, one line per memory provider, from the
    ``outcome.recall`` a hub sends its owner. Rendered by the hub's own renderer
    (``recall_admission.describe_recalls``), which renders only counts and closed words:
    anything else in the payload prints nothing."""
    outcome = reply.get("outcome") if isinstance(reply, dict) else None
    if not isinstance(outcome, dict):
        return []
    from agents.core.memory.recall_admission import describe_recalls

    return describe_recalls(outcome.get("recall"))


def _failure_lines(reply: Any) -> list[str]:
    """H394 — why the model gave no answer and what to do about it, from the
    ``outcome.failure`` of a turn that failed. Nothing for a turn that was answered."""
    outcome = reply.get("outcome") if isinstance(reply, dict) else None
    if not isinstance(outcome, dict):
        return []
    from agents.core.failure_surface import failure_line

    line = failure_line(outcome.get("failure"))
    return [line] if line else []


def _context_lines(reply: Any) -> list[str]:
    """H390 — why this turn was refused for its context, or what stood in for the model's summary of
    the older messages. A script reads it on stderr."""
    notices = reply.get("notices") if isinstance(reply, dict) else None
    return [_plain(notice.get("text"), 400) for notice in (notices if isinstance(notices, list) else [])
            if isinstance(notice, Mapping) and notice.get("code") in ("context_refused", "context_digest")]


def _notice_lines(reply: Any) -> list[str]:
    """What the hub says beside the reply, as the app shows it: that a limit moved the answer to a model
    here, that a provider's handling of data is unknown. A person or a script reads it on stderr. What
    another line says already (:func:`_context_lines`, the files that were not attached, a command's own
    answer) is not said twice."""
    notices = reply.get("notices") if isinstance(reply, dict) else None
    said = _plain(reply.get("reply"), 4000) if isinstance(reply, dict) else ""
    lines = []
    for notice in notices if isinstance(notices, list) else []:
        if (isinstance(notice, Mapping) and isinstance(notice.get("text"), str)
                and notice.get("code") not in ("context_refused", "context_digest", "attachment_refused")):
            line = _plain(notice["text"], 1000)
            if line.strip() and line not in said and line not in lines:
                lines.append(line)
    return lines


def _no_model_answer(reply: Any) -> str | None:
    """Why no model answered at all (H394), for a script: a failed call's fixed text is not an
    answer. None when some of the turn was answered, and for a hub that does not say."""
    outcome = reply.get("outcome") if isinstance(reply, dict) else None
    completion = outcome.get("completion") if isinstance(outcome, dict) else None
    kind = completion.get("kind") if isinstance(completion, dict) else None
    return next(iter(_failure_lines(reply)), None) if kind in ("failed", "timeout", "unavailable") else None


def _utc_now() -> str:
    """This run's clock. The hub has its own; these timestamps date the CLI's attempt."""
    from datetime import UTC, datetime

    return datetime.now(UTC).isoformat()


def _elapsed_ms(started: str, finished: str) -> int | None:
    from datetime import datetime

    try:
        return int((datetime.fromisoformat(finished) - datetime.fromisoformat(started)).total_seconds() * 1000)
    except (TypeError, ValueError):
        return None


def _usage_report(**fields: Any) -> dict[str, Any]:
    """The run report, with `null` wherever the value was not actually obtained.

    Never 0 for "unknown": a spend report that prints $0.00 because nobody measured
    is the exact lie this file exists to avoid. A validated server snapshot can fill
    these fields; a missing or malformed one leaves the original null values.
    """
    report: dict[str, Any] = {
        "schema": "nerva.chat.usage.v1",
        "status": "failed", "completed": False, "exit_code": EXIT_FAILED,
        "started_at": None, "finished_at": None, "duration_ms": None,
        "session_id": None, "requested_session_id": None,
        "agent": None, "model": None, "provider": None,
        "api_calls": None, "input_tokens": None, "output_tokens": None,
        "estimated_cost_usd": None, "usage_basis": "unavailable", "cost_basis": "unavailable",
        "runtime_stops": [],
        "pending_approvals": [], "reason": None,
    }
    report.update(fields)
    return report


def _validated_turn_usage(value: Any) -> dict[str, Any] | None:
    """Copy only the bounded, internally consistent v1 telemetry object.

    The CLI cannot infer spend from prose, a model display name, or a legacy hub.
    Treat any malformed field as an unavailable snapshot instead of writing a
    plausible looking partial bill to the atomic receipt.
    """
    import math

    if not isinstance(value, dict) or value.get("schema") != "nerva.turn.usage.v1":
        return None
    usage_bases = {"measured_zero", "provider_complete", "unknown"}
    cost_bases = {"measured_zero", "local_zero", "price_table", "owner_price", "unknown"}

    def count(item: Any, limit: int) -> bool:
        return item is None or (type(item) is int and 0 <= item <= limit)

    def cost(item: Any) -> bool:
        return item is None or (type(item) in (int, float) and 0 <= item <= 1_000_000_000
                                and math.isfinite(item))

    def identity(item: Any, limit: int) -> bool:
        return item is None or (isinstance(item, str) and 0 < len(item) <= limit
                                and re.fullmatch(r"[A-Za-z0-9._/+:-]+", item) is not None
                                and "://" not in item)

    def model_name(item: Any) -> bool:
        # The hub's rule: turn_usage.shown_model.
        return item is None or (isinstance(item, str) and "//" not in item
                                and re.fullmatch(r"[\x21-\x7e]{1,256}", item) is not None)

    def row(item: Any) -> bool:
        if not isinstance(item, dict):
            return False
        if not {"api_calls", "input_tokens", "output_tokens", "estimated_cost_usd",
                "model", "provider", "usage_basis", "cost_basis"} <= item.keys():
            return False
        calls, inp, out = (item.get(key) for key in ("api_calls", "input_tokens", "output_tokens"))
        amount = item.get("estimated_cost_usd")
        usage, basis = item.get("usage_basis"), item.get("cost_basis")
        if not (count(calls, 1_000_000) and count(inp, 1_000_000_000_000)
                and count(out, 1_000_000_000_000) and cost(amount)
                and model_name(item.get("model")) and identity(item.get("provider"), 71)
                and isinstance(usage, str) and usage in usage_bases
                and isinstance(basis, str) and basis in cost_bases):
            return False
        if usage == "measured_zero":
            return (calls == inp == out == 0 and amount == 0 and basis == "measured_zero"
                    and item.get("model") is None and item.get("provider") is None)
        if usage == "provider_complete" and (calls is None or calls < 1 or inp is None or out is None):
            return False
        if usage == "unknown" and (inp is not None or out is not None):
            return False
        if basis == "unknown":
            return amount is None
        if basis == "local_zero":
            return usage == "provider_complete" and amount == 0
        if basis in {"price_table", "owner_price"}:
            return usage == "provider_complete" and amount is not None
        return False

    if not row(value):
        return None
    breakdown = value.get("breakdown")
    if not isinstance(breakdown, list) or len(breakdown) > 16 or not all(row(entry) for entry in breakdown):
        return None
    if value.get("usage_basis") == "measured_zero" and breakdown:
        return None
    truncated = value.get("breakdown_truncated", False)
    if type(truncated) is not bool:
        return None
    date = value.get("price_verified_at")
    if (value.get("cost_basis") == "price_table") != (date is not None):
        return None
    if date is not None:
        from datetime import date as calendar_date

        if not isinstance(date, str) or re.fullmatch(r"\d{4}-\d{2}-\d{2}", date) is None:
            return None
        try:
            calendar_date.fromisoformat(date)
        except ValueError:
            return None
    fields = {key: value[key] for key in (
        "api_calls", "input_tokens", "output_tokens", "estimated_cost_usd",
        "model", "provider", "usage_basis", "cost_basis",
    )}
    fields["breakdown"] = [{key: entry.get(key) for key in (
        "api_calls", "input_tokens", "output_tokens", "estimated_cost_usd",
        "model", "provider", "usage_basis", "cost_basis",
    )} for entry in breakdown]
    if "breakdown_truncated" in value:
        fields["breakdown_truncated"] = truncated
    if date is not None:
        fields["price_verified_at"] = date
    return fields


# Keep this stdlib-only CLI list aligned with agents.core.turn_stops.STOP_REASONS.
TURN_STOP_REASONS = frozenset({
    "window_invalid", "context_refused", "turn_revoked", "replay_refused",
    "tool_call_limit", "no_capability", "no_tools", "tools_withdrawn",
    "guardian_denied", "repeated_call", "approval_required", "failing_tool",
    "iteration_limit", "deadline", "cost_limit", "thinking_exhausted", "generation_failed",
    "generation_refused", "continuation_refused",
})


def _validated_runtime_stops(value: Any) -> list[str] | None:
    if (not isinstance(value, list) or len(value) > len(TURN_STOP_REASONS)
            or any(type(reason) is not str or reason not in TURN_STOP_REASONS for reason in value)
            or value != sorted(set(value))):
        return None
    return list(value)


def _write_usage(path: str, report: dict[str, Any], ctx: Context) -> None:
    """Write the report atomically, so a reader never sees a half-written file.

    A path that cannot be written is a warning, not a different exit code: the run's
    outcome is the run's outcome, and losing the receipt must not change it.
    """
    import tempfile

    temporary = ""
    try:
        target = Path(path)
        with tempfile.NamedTemporaryFile("w", encoding="utf-8", delete=False,
                                         dir=str(target.parent or "."),
                                         prefix=".nerva-usage-", suffix=".json") as handle:
            temporary = handle.name
            # `ensure_ascii=False` keeps the file readable, but a lone surrogate from
            # the hub then raises UnicodeEncodeError — a ValueError, not an OSError, so
            # it used to escape this handler and crash the verb *after* the answer was
            # already on stdout. Losing the receipt must not change the run's outcome.
            json.dump(report, handle, indent=2, ensure_ascii=False, default=str)
            handle.write("\n")
        os.replace(temporary, target)
        temporary = ""
    except (OSError, ValueError, TypeError) as exc:
        reason = getattr(exc, "strerror", None) or type(exc).__name__
        ctx.err.write(f"could not write the usage file to {_plain(path, 120)}: {reason}\n")
    finally:
        # NamedTemporaryFile(delete=False) outlives a failed dump or a failed replace;
        # without this, a cron entry with a mistyped path drops one hidden report file
        # per run into the target's directory, forever.
        if temporary:
            import contextlib

            with contextlib.suppress(OSError):
                os.unlink(temporary)


def read_token_file(path: str) -> str:
    """The admin token from *path* (G11): a regular file of this user's, not a link, not
    readable or writable by group or others (on POSIX), at most 4 KiB, one token."""
    try:
        linfo = os.lstat(path)
    except OSError as exc:
        raise ValueError(f"cannot open it ({exc.strerror or 'error'}; a link is refused)") from None
    if stat.S_ISLNK(linfo.st_mode) or getattr(linfo, "st_file_attributes", 0) & 0x400:
        raise ValueError("cannot open it (a link is refused)")
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(path, flags)
    except OSError as exc:
        raise ValueError(f"cannot open it ({exc.strerror or 'error'}; a link is refused)") from None
    with os.fdopen(fd, "rb") as handle:
        info = os.fstat(handle.fileno())
        if not stat.S_ISREG(info.st_mode):
            raise ValueError("not a regular file")
        if os.name == "posix":
            if info.st_uid != os.getuid():
                raise ValueError("not owned by you")
            if info.st_mode & 0o077:
                raise ValueError("readable or writable by others; chmod 600 it")
        data = handle.read(4097)
    if len(data) > 4096:
        raise ValueError("larger than 4 KiB")
    token = data.decode("utf-8", errors="strict").strip() if data else ""
    if not token or any(ch.isspace() for ch in token):
        raise ValueError("it must hold exactly one token")
    return token


def cmd_acp(ns: argparse.Namespace, ctx: Context) -> int:
    """``nerva acp`` (G11): the ACP agent on stdio. stdout is the protocol channel."""
    from agents import __version__
    from agents.core.acp import PROTOCOL_VERSION
    from agents.core.acp.server import DEFAULT_PERMISSION_TIMEOUT
    from agents.core.env_config import env_float

    if getattr(ns, "version", False):
        ctx.out.write(f"nerva acp {__version__} (Agent Client Protocol {PROTOCOL_VERSION})\n")
        return EXIT_OK
    timeout = ns.permission_timeout
    if timeout is None:
        timeout = env_float("JARVIS_ACP_PERMISSION_TIMEOUT", DEFAULT_PERMISSION_TIMEOUT)
    if not 1 <= timeout <= 24 * 3600:
        ctx.err.write("--permission-timeout must be between 1 and 86400 seconds\n")
        return EXIT_USAGE
    client = ctx.client()
    if ns.token_file:
        try:
            client.admin_token = read_token_file(ns.token_file)
        except ValueError as exc:
            ctx.err.write(f"--token-file refused: {exc}\n")
            return EXIT_USAGE
    if ns.check:
        health = client.get("/api/commands")
        commands = len((health or {}).get("commands") or []) if isinstance(health, dict) else 0
        ctx.err.write(f"hub: {client.base_url} answers ({commands} commands)\n")
        if not client.admin_token:
            ctx.err.write("JARVIS_ADMIN_TOKEN is not set: turns run, but approvals cannot be decided "
                          "from the editor and editor MCP servers cannot be added\n")
            return EXIT_AUTH
        client.get("/autonomy/approvals")
        ctx.err.write(f"credential: approvals readable; permission timeout {timeout:g} s\n")
        ctx.err.write("ok: point the editor at `python <checkout>/scripts/nerva.py acp` (docs/ACP_EDITORS.md)\n")
        return EXIT_OK
    import asyncio

    from .acp_hub import serve_stdio

    try:
        asyncio.run(serve_stdio(client, permission_timeout=timeout, version=__version__))
    except KeyboardInterrupt:
        return EXIT_INTERRUPTED
    return EXIT_OK


def _preload_skills(raw: list[str] | None) -> list[str]:
    """Canonical names for the hub's structured skill preload field."""
    names: list[str] = []
    for group in raw or []:
        for value in group.split(","):
            name = value.strip().removeprefix("/").lower()
            if not re.fullmatch(r"[a-z][a-z0-9_-]{0,63}", name):
                raise ValueError(f"invalid skill name {value.strip()!r}; use lowercase letters, digits, _ or -")
            if name in names:
                raise ValueError(f"duplicate skill {name!r}")
            names.append(name)
            if len(names) > 5:
                raise ValueError("choose at most five distinct skills")
    return names


def _no_message_model(exc: HubError, body: Mapping[str, Any]) -> str:
    """H364: what a hub from before ``--model`` means by its 422, or ""."""
    if exc.status == 422 and exc.reason.startswith(("model: Extra", "provider: Extra")) and (
            "model" in body or "provider" in body):
        return ("this hub does not take a model for one message, so nothing was sent; update the hub, "
                "or send /model first")
    return ""


def _worktree_misuse(ns: argparse.Namespace) -> str:
    """H474: why the flags of ``-w`` do not go together, or ""."""
    if getattr(ns, "worktree", None) is None:
        given = [flag for flag, name in (("--from", "worktree_from"), ("--fetch", "worktree_fetch")) if getattr(ns, name, None)]
        return f"{given[0]} belongs to -w NAME" if given else ""
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}", ns.worktree):
        return ("-w takes the name of a worktree: letters, digits, dots, dashes and underscores, at most 64. "
                "The message comes after it")
    if getattr(ns, "image", None) or getattr(ns, "clipboard_image", False):
        return "-w cannot go with an image: that turn works on no files"
    return ""


def _enter_worktree(ns: argparse.Namespace, ctx: Context, session: str | None) -> str:
    """The conversation that works in the tree of ``-w`` (H474), before anything is sent to it.
    A refusal raises :class:`HubError`: the message then goes nowhere."""
    body = {"name": ns.worktree, "fetch": bool(getattr(ns, "worktree_fetch", False))}
    if getattr(ns, "worktree_from", None):
        body["base"] = ns.worktree_from
    if session:
        body["session_id"] = session
    # A fetch may take the hub two minutes.
    made = ctx.client().post("/sessions/worktree", body, timeout=180.0)
    sid = made.get("session_id") if isinstance(made, dict) else None
    if not isinstance(sid, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", sid):
        raise HubError(502, "the hub did not say which conversation works in the worktree")
    ctx.err.write(f"{_plain(made.get('said'), 1200)}\n")
    return sid


def _interactive_chat(ns: argparse.Namespace, ctx: Context) -> int:
    """H224 — `nerva chat -i`: the interactive terminal chat (agents/cli/repl.py)."""
    # H223: MESSAGE, --image and --clipboard-image are the chat's first message.
    try:
        skills = _preload_skills(getattr(ns, "skills", None))
    except ValueError as exc:
        ctx.err.write(f"--skills: {exc}\n")
        return EXIT_USAGE
    if skills and (getattr(ns, "image", None) or getattr(ns, "clipboard_image", False)):
        ctx.err.write("--skills cannot be used with an image turn; start without an image, then use /image\n")
        return EXIT_USAGE
    conflicts = [flag for flag, given in (
        ("--file", ns.file), ("-z", getattr(ns, "oneshot", False)),
        ("--json", ns.json), ("--usage-file", getattr(ns, "usage_file", None)),
        ("--no-prompts", getattr(ns, "no_prompts", False)),
        ("--save-files", getattr(ns, "save_files", None))) if given]
    if conflicts:
        ctx.err.write(f"-i is the interactive chat; {', '.join(conflicts)} belong to a scripted turn\n")
        return EXIT_USAGE
    if why := _worktree_misuse(ns):
        ctx.err.write(f"{why}\n")
        return EXIT_USAGE
    if not (_is_tty(ctx.inp) and _is_tty(ctx.out)):
        ctx.err.write("-i needs a terminal on stdin and stdout; a script uses `nerva chat MESSAGE`\n")
        return EXIT_USAGE
    first = ns.message if isinstance(ns.message, str) and ns.message.strip() else None
    if first is not None and len(first) > CHAT_MAX_CHARS:
        ctx.err.write(f"the first message is {len(first):,} characters; one turn carries up to {CHAT_MAX_CHARS:,}\n")
        return EXIT_USAGE
    session = getattr(ns, "session", None)
    selector = getattr(ns, "resume", None)
    if selector or getattr(ns, "continue_latest", False):
        if selector and selector.startswith("@"):
            ctx.err.write("-i resumes the hub's own sessions; import a foreign one with "
                          "`nerva chat -r @claude MESSAGE` first\n")
            return EXIT_USAGE
        try:
            resolved = ctx.client().post("/sessions/resolve", {
                "selector": selector or "latest", "latest_mode": bool(getattr(ns, "continue_latest", False))})
        except HubError as exc:
            _before_the_chat(ctx, exc, _plain(exc, 300))
            return EXIT_AUTH if exc.status in (401, 403) else EXIT_FAILED
        session = resolved.get("session_id") if isinstance(resolved, dict) else None
    if ns.worktree is not None:
        try:
            session = _enter_worktree(ns, ctx, session)
        except HubError as exc:
            _before_the_chat(ctx, exc, f"no chat was started: {_plain(exc, 700)}")
            return EXIT_AUTH if exc.status in (401, 403) else EXIT_FAILED
    from .repl import Repl, load_readline, load_terminal

    terminal = load_terminal(ctx)
    repl = Repl(ctx, session_id=session if isinstance(session, str) and session else None,
                agent=ns.agent or None, reasoning=getattr(ns, "reasoning", None),
                model=getattr(ns, "model", None), provider=getattr(ns, "provider", None),
                history=not getattr(ns, "no_history", False), skills=skills, terminal=terminal,
                readline_module=load_readline() if terminal is None else None)
    if not repl.start_with(first, getattr(ns, "image", None) or (),
                           bool(getattr(ns, "clipboard_image", False))):
        return EXIT_USAGE
    return repl.run()


def cmd_chat(ns: argparse.Namespace, ctx: Context) -> int:
    """One scripted turn. H002 — a turn in, an answer out, and an exit code a script can trust.

    The governance clause of the row this implements is binding and visible here: Hermes'
    one-shot mode sets its own YOLO and accept-hooks flags because "no user is watching".
    Nerva does the opposite. A turn that queues an action for approval stays queued; this
    verb reports it on stderr and exits non-zero, and there is no flag that changes that.
    Nothing in this function can approve, execute or bypass a queued item.
    """
    if getattr(ns, "interactive", False):
        return _interactive_chat(ns, ctx)
    oneshot = bool(getattr(ns, "oneshot", False))
    usage_file = getattr(ns, "usage_file", None)
    if usage_file is not None and not str(usage_file).strip():
        # `--usage-file "$SPEND_FILE"` with SPEND_FILE unset. Treating it as "no receipt
        # requested" makes the flag vanish in silence; an unwritable path is warned
        # about, and so is this.
        ctx.err.write("--usage-file was given an empty path; no report will be written\n")
        usage_file = None
    started = _utc_now()
    # A request names intent; only a decoded /chat response can establish the session
    # actually used. The vision branch and every pre-response failure leave this unknown.
    observed_session_id: str | None = None
    observed_usage: dict[str, Any] | None = None
    observed_stops: list[str] = []
    observed_pending: list[Any] = []
    stops_unreadable = False
    interrupted_receipt_written = False

    def finish(code: int, *, status: str, reason: str | None = None,
               pending: list[Any] | None = None, completed: bool | None = None) -> int:
        nonlocal interrupted_receipt_written
        if code == EXIT_INTERRUPTED and interrupted_receipt_written:
            return code
        if usage_file:
            finished = _utc_now()
            _write_usage(usage_file, _usage_report(
                status=status,
                # `completed` is explicit where the exit code and the outcome disagree:
                # without `-z` the verb always exits 0 to keep every existing caller
                # working, but a turn that queued an approval did not complete, and the
                # receipt is machine-readable state, not a terminal courtesy.
                completed=(code == EXIT_OK) if completed is None else completed,
                exit_code=code,
                started_at=started, finished_at=finished,
                duration_ms=_elapsed_ms(started, finished),
                session_id=observed_session_id,
                requested_session_id=getattr(ns, "session", None) or None,
                agent=getattr(ns, "agent", None) or None,
                runtime_stops=list(observed_stops),
                pending_approvals=list(pending or []), reason=reason,
                **(observed_usage or {}),
            ), ctx)
        if code == EXIT_INTERRUPTED:
            interrupted_receipt_written = True
        return code

    def perform() -> int:
        nonlocal observed_session_id, observed_usage, observed_stops, observed_pending, stops_unreadable
        if oneshot and ns.json:
            ctx.err.write("-z and --json both own stdout; pick one\n")
            return finish(EXIT_USAGE, status="usage", reason="-z and --json are mutually exclusive")
        if why := _worktree_misuse(ns):
            ctx.err.write(f"{why}\n")
            return finish(EXIT_USAGE, status="usage", reason=why)
        folder = getattr(ns, "save_files", None)
        if folder is not None and not Path(folder).expanduser().is_dir():     # before the message is sent
            why = f"--save-files: {_plain(folder, 300)} is not a folder"
            ctx.err.write(f"{why}\n")
            return finish(EXIT_USAGE, status="usage", reason=why)
        message, why = _send_body(ns, ctx, verb="nerva chat", bound=CHAT_MAX_CHARS)
        if message is None:
            ctx.err.write(f"{why}\n")
            return finish(EXIT_USAGE, status="usage", reason=why)
        if len(message) > CHAT_MAX_CHARS:
            # _send_body bounds what it *reads* from a file or stdin; an argument arrives
            # whole. `ChatRequest.message` is max_length=4096, so the hub would answer 422 —
            # which a script reads as "the turn failed". It is a usage error, and it is one
            # before the request rather than after it.
            why = (f"the prompt is {len(message):,} characters, and one chat turn carries up to "
                   f"{CHAT_MAX_CHARS:,} — trim it, or split the turn")
            ctx.err.write(f"{why}\n")
            return finish(EXIT_USAGE, status="usage", reason=why)

        try:
            skills = _preload_skills(getattr(ns, "skills", None))
        except ValueError as exc:
            why = f"--skills: {exc}"
            ctx.err.write(f"{why}\n")
            return finish(EXIT_USAGE, status="usage", reason=why)
        if skills and (message.lstrip().startswith("/") or getattr(ns, "image", None)
                       or getattr(ns, "clipboard_image", False)):
            why = ("--skills applies only to ordinary text; run a slash command or image turn "
                   "on its own")
            ctx.err.write(f"{why}\n")
            return finish(EXIT_USAGE, status="usage", reason=why)

        selected_session = getattr(ns, "session", None)
        selector = getattr(ns, "resume", None)
        latest_mode = bool(getattr(ns, "continue_latest", False))
        if selector or latest_mode:
            from .foreign_sessions import ForeignSourceError
            try:
                if selector and selector.startswith(("@claude", "@codex")):
                    from .client import is_loopback_url
                    from .foreign_sessions import discover, read_file

                    if not is_loopback_url(hub_url(ctx.environ)):
                        raise ForeignSourceError("foreign transcripts can only be imported to a local hub")
                    source, _, external_id = selector[1:].partition(":")
                    if source not in {"claude", "codex"}:
                        raise ForeignSourceError("invalid foreign selector")
                    parsed = read_file(source, discover(source, external_id or None))
                    import uuid
                    imported = ctx.client().post("/sessions/import", {**parsed, "request_id": str(uuid.uuid4())})
                    selector = imported["session_id"]
                resolved = ctx.client().post("/sessions/resolve", {
                    "selector": selector or "latest", "latest_mode": latest_mode})
                selected_session = resolved["session_id"]
                recap = resolved.get("recap")
                if recap:
                    ctx.err.write(str(recap.get("text", "") if isinstance(recap, dict) else recap).rstrip() + "\n")
            except ForeignSourceError as exc:
                ctx.err.write(f"{exc}\n")
                return finish(EXIT_FAILED, status="failed", reason=str(exc))
            except HubError as exc:
                _before_the_chat(ctx, exc, str(exc))
                return finish(EXIT_AUTH if exc.status in {401, 403} else EXIT_FAILED,
                              status="unauthorised" if exc.status in {401, 403} else "failed", reason=str(exc))
        if getattr(ns, "worktree", None) is not None:
            try:
                selected_session = _enter_worktree(ns, ctx, selected_session)
            except HubUnavailable:
                finish(EXIT_NO_HUB, status="no_hub", reason="no hub is reachable")
                raise
            except HubError as exc:
                _before_the_chat(ctx, exc, f"the message was not sent: {_plain(exc, 700)}")
                return finish(EXIT_AUTH if exc.status in {401, 403} else EXIT_FAILED,
                              status="unauthorised" if exc.status in {401, 403} else "failed", reason=str(exc))
        if selected_session:
            ns.session = selected_session

        if getattr(ns, "image", None) or getattr(ns, "clipboard_image", False):
            return _vision_turn(ns, ctx, message, finish=finish, oneshot=oneshot)
        if getattr(ns, "remote_vision", None) is not None:
            why = "--remote-vision applies only to an image turn (--image or --clipboard-image)"
            ctx.err.write(f"{why}\n")
            return finish(EXIT_USAGE, status="usage", reason=why)
        if getattr(ns, "acknowledge_training", False) or getattr(ns, "confirm_expensive", False):
            why = "selection confirmation flags on chat apply only to an image turn (--image or --clipboard-image)"
            ctx.err.write(f"{why}\n")
            return finish(EXIT_USAGE, status="usage", reason=why)

        body: dict[str, Any] = {"message": message}
        if skills:
            body["preload_skills"] = skills
        if ns.agent:
            body["agent"] = ns.agent
        if getattr(ns, "reasoning", None) is not None:
            body["reasoning"] = ns.reasoning
        for name in ("model", "provider"):               # H364: for this message alone
            if getattr(ns, name, None) is not None:
                body[name] = getattr(ns, name)
        if selected_session:
            body["session_id"] = selected_session
        # H226: on a terminal, the turn's clarify and secret prompts are answered here,
        # mid-turn, through the hub's pending-input routes. A script (piped stdin) is
        # never read, so nothing changes for it.
        interactive = (_is_tty(ctx.inp) and not ns.json
                       and not getattr(ns, "no_prompts", False))
        if isinstance(ctx.client(), HubClient):
            ctx.client().shows_text = not ns.json
            if interactive:                             # H226: decided here, while the turn waits
                ctx.client().answers = ("approval", "confirmation")
        seen_cards: set[int] = set()
        try:
            if interactive:
                from .chat_prompts import run_turn

                reply = run_turn(ctx, body, read_secret=ctx.secret_reader, cards=seen_cards)
            elif isinstance(ctx.client(), HubClient):      # H316: a script reads no question
                reply = ctx.client().post("/chat", body, headers={"X-Nerva-Pending": "none"})
            else:
                reply = ctx.client().post("/chat", body)
        except HubUnavailable:
            finish(EXIT_NO_HUB, status="no_hub", reason="no hub is reachable")
            raise
        except HubError as exc:
            if why := _no_message_model(exc, body):
                exc.reason, exc.args = why, (f"HTTP {exc.status}: {why}",)
            observed_usage = _validated_turn_usage(getattr(exc, "usage", None))
            if getattr(exc, "runtime_stops", None) is not None:
                parsed_stops = _validated_runtime_stops(exc.runtime_stops)
                stops_unreadable = parsed_stops is None
                observed_stops = parsed_stops or []
            status = "unauthorised" if exc.status in (401, 403) else "failed"
            finish(EXIT_AUTH if exc.status in (401, 403) else EXIT_FAILED,
                   status=status, reason=("the hub returned invalid runtime-stop metadata"
                                          if stops_unreadable else str(exc)))
            raise

        if isinstance(reply, dict):
            observed_usage = _validated_turn_usage(reply.get("usage"))
            if "runtime_stops" in reply:
                parsed_stops = _validated_runtime_stops(reply["runtime_stops"])
                stops_unreadable = parsed_stops is None
                observed_stops = parsed_stops or []
            returned_session = reply.get("session_id")
            if isinstance(returned_session, str) and re.fullmatch(r"[A-Za-z0-9_-]{1,128}", returned_session):
                observed_session_id = returned_session

        raw = (reply or {}).get("reply", "") if isinstance(reply, dict) else ""
        # Sanitise BEFORE judging, not after. The verdict used to read the raw reply while
        # the printer read the cleaned one, so a reply made only of control characters was
        # "not empty" to the guard and an empty line to stdout — exit 0 over nothing — and
        # a sentinel padded with control bytes slipped the table entirely.
        answer = _answer_text(raw)
        # A hub that reports what the turn queued (ChatResponse.pending_approvals) lets this
        # name the ids; an older one does not, and then the refusal is reported without them.
        pending, pending_unreadable = _pending_ids(
            (reply or {}).get("pending_approvals") if isinstance(reply, dict) else None)
        observed_pending = list(pending)
        refusal = _not_an_answer(answer) or _no_model_answer(reply)
        if refusal is None and isinstance(reply, dict) and isinstance(reply.get("held"), dict):
            # H060: the hub's receipt for a message it did not run, not the model's answer.
            refusal = "the message was not run: " + _plain(answer, 300)
        queued = bool(pending or pending_unreadable or "approval_required" in observed_stops
                      or (refusal and "approval" in refusal))
        incomplete = bool(refusal or queued or not answer.strip() or observed_stops or stops_unreadable)
        stop_reason = ("the hub returned invalid runtime-stop metadata" if stops_unreadable else
                       f"model turn stopped: {', '.join(observed_stops)}" if observed_stops else None)

        unsaved = _reply_files(ns, ctx, reply)               # H580
        if not oneshot:
            # The interactive shape is unchanged: print whatever came back, exit 0. Scripts
            # that need the verdict use -z; changing this would break every existing caller.
            # The receipt is new surface, so it is allowed to say what the exit code cannot.
            if ns.json:
                ctx.dump(reply)
            else:
                # H430: which memory this turn used, before the answer (Hermes prints it right
                # after the prefetch) and on stderr, so stdout stays exactly the answer.
                for line in _recall_lines(reply):
                    _write_answer(ctx, line, stream=ctx.err)
                try:
                    from agents.core.env_alias import normalized as _norm_env
                    from agents.core.paths import data_root as _skin_data_root
                    from agents.core.skins import (
                        DEFAULT_SKIN_NAME,
                        _color_enabled,
                        ansi_fg,
                        get_active_skin,
                    )

                    _chat_skin = get_active_skin(
                        env=ctx.environ,
                        directory=_skin_data_root(_norm_env(ctx.environ)) / "skins",
                    )
                    if _chat_skin.name != DEFAULT_SKIN_NAME and _is_tty(ctx.out) and _is_tty(ctx.err):
                        _label = f"{_chat_skin.branding['assistant_label']}:"
                        if _color_enabled(ctx.environ):
                            _fg = ansi_fg(_chat_skin.colors["assistant_name"], env=ctx.environ)
                            if _fg:
                                _label = f"{_fg}{_label}\x1b[0m"
                        ctx.err.write(_label + "\n")
                        flush_err = getattr(ctx.err, "flush", None)
                        if callable(flush_err):
                            flush_err()
                except Exception:
                    pass
                ctx.say(str(raw))
                for line in [*_failure_lines(reply), *_context_lines(reply)]:      # H394: on stderr, like the notices
                    _write_answer(ctx, line, stream=ctx.err)
                # H064: also that /retry moved the conversation; a script that goes on with the old id would not know.
                for line in _notice_lines(reply):
                    _write_answer(ctx, line, stream=ctx.err)
            if interactive and set(pending) - seen_cards:
                from .chat_prompts import decide_queued

                decide_queued(ctx, [i for i in pending if i not in seen_cards], read_secret=_secret_reader(ctx))
            status = "queued_for_approval" if queued else "refused" if incomplete else "completed"
            if unsaved:
                return finish(EXIT_FAILED, status="failed", reason=unsaved, pending=pending)
            return finish(EXIT_OK, status=status, reason=stop_reason or refusal, pending=pending,
                          completed=not incomplete)

        if incomplete:
            reason = stop_reason or refusal or ("the turn queued an action for approval and was not executed"
                                 if queued else "the hub returned an empty answer")
            if (why := _no_model_answer(reply)) and why not in reason:
                reason = f"{reason}: {why}"
            decided: dict[int, str] = {}
            if interactive and set(pending) - seen_cards:
                from .chat_prompts import decide_queued

                decided = decide_queued(ctx, [i for i in pending if i not in seen_cards], read_secret=_secret_reader(ctx))
            if decided:
                # The decision is made, but the action runs later on the hub: the turn still
                # did not complete, and the receipt says what was decided here.
                reason = (f"{reason}; decided here: "
                          + ", ".join(f"#{i} {a}" for i, a in sorted(decided.items())))
            if pending:
                ids = ", ".join(_plain(i, 40) for i in pending)
                reason = f"{reason} (approval {ids})"
                ctx.err.write(f"{reason}; decide it with `nerva approvals`\n")
            elif pending_unreadable:
                ctx.err.write(f"{reason}; this hub reported the approval in a shape this "
                              "version cannot read — run `nerva approvals` to find it\n")
            elif queued:
                ctx.err.write(f"{reason}; this hub did not report the id — run `nerva approvals` to find it\n")
            else:
                ctx.err.write(f"{reason}\n")
            for line in [*_context_lines(reply), *_notice_lines(reply)]:
                _write_answer(ctx, line, stream=ctx.err)
            status = "queued_for_approval" if queued else "refused"
            return finish(EXIT_FAILED, status=status, reason=reason, pending=pending)

        _write_answer(ctx, answer)
        for line in [*_context_lines(reply), *_notice_lines(reply)]:
            _write_answer(ctx, line, stream=ctx.err)
        if unsaved:
            return finish(EXIT_FAILED, status="failed", reason=unsaved, pending=pending)
        return finish(EXIT_OK, status="completed", pending=pending)

    try:
        return perform()
    except KeyboardInterrupt:
        finish(EXIT_INTERRUPTED, status="interrupted", reason="interrupted", pending=observed_pending)
        raise


def _reply_files(ns: argparse.Namespace, ctx: Context, reply: Any) -> str | None:
    """H580: name on stderr the files a reply handed over and what could not be, and save them when
    ``--save-files`` asks for it. The reason when one that was to be saved was not."""
    from . import reply_files

    where, failed = getattr(ns, "save_files", None), None
    for line in reply_files.refusals(reply):
        _write_answer(ctx, line, stream=ctx.err)
    for file in reply_files.listed(reply):
        named = f"{file['name']} ({reply_files.size_words(file['size'])})"
        if where is None:
            _write_answer(ctx, f"attached: {named}; --save-files DIR saves it", stream=ctx.err)
            continue
        try:
            path = reply_files.save(ctx.client(), file, Path(where).expanduser())
        except (HubError, OSError, ValueError) as exc:
            failed = f"{file['name']} was not saved: {_plain(exc, 400)}"
            _write_answer(ctx, failed, stream=ctx.err)
        else:
            _write_answer(ctx, f"saved {path}", stream=ctx.err)
    return failed


#: What one vision turn carries (agents/core/routers/composer_vision.py, the HUD's
#: composer alike): up to eight rasters of up to 4 MiB each, and a 4 000-character question.
VISION_MAX_IMAGES = 8
VISION_MAX_BYTES = 4 * 1024 * 1024
VISION_MAX_PROMPT = 4_000
_RASTER_MAGIC = (
    (b"\x89PNG\r\n\x1a\n", "image/png"),
    (b"\xff\xd8\xff", "image/jpeg"),
    (b"GIF87a", "image/gif"),
    (b"GIF89a", "image/gif"),
    # The hub reads these too and hands them to the model as PNG (H520).
    (b"BM", "image/bmp"),
    (b"II*\x00", "image/tiff"),
    (b"MM\x00*", "image/tiff"),
)


def _image_mime(raw: bytes) -> str | None:
    """The raster type the bytes are, by their signature, never by a file name."""
    for magic, mime in _RASTER_MAGIC:
        if raw.startswith(magic):
            return mime
    if raw[:4] == b"RIFF" and raw[8:12] == b"WEBP":
        return "image/webp"
    if raw[4:12] in (b"ftypavif", b"ftypavis"):
        return "image/avif"
    return None


def _read_image(path: str) -> tuple[bytes | None, str]:
    """``(bytes, "")`` for a regular raster file of at most 4 MiB, else ``(None, why)``.
    The file is opened once, without blocking, and judged by what was opened: a path
    swapped for a pipe between a check and the read never hangs the verb."""
    import stat

    target = Path(path).expanduser()
    try:
        fd = os.open(target, os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_BINARY", 0))
    except FileNotFoundError:
        return None, f"--image {path}: not a file"
    except OSError as exc:
        # Metadata after a denied open only explains refusal; it never admits a read.
        try:
            directory = isinstance(exc, IsADirectoryError) or (
                isinstance(exc, PermissionError) and target.is_dir())
        except OSError:
            directory = False
        if directory:
            return None, f"--image {path}: not a file"
        return None, f"--image {path}: cannot be read ({exc.strerror or exc.__class__.__name__})"
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            return None, f"--image {path}: not a file"
        with os.fdopen(fd, "rb") as fh:
            fd = -1
            raw = fh.read(VISION_MAX_BYTES + 1)
    except OSError as exc:
        return None, f"--image {path}: cannot be read ({exc.strerror or exc.__class__.__name__})"
    finally:
        if fd >= 0:
            os.close(fd)
    if len(raw) > VISION_MAX_BYTES:
        return None, f"--image {path}: larger than 4 MiB"
    if _image_mime(raw) is None:
        return None, f"--image {path}: not a PNG, JPEG, GIF, WebP, BMP, TIFF or AVIF image"
    return raw, ""


#: PowerShell's own clipboard reader: the image as PNG on binary stdout, nothing else.
_POWERSHELL_CLIPBOARD = (
    "Add-Type -AssemblyName System.Windows.Forms,System.Drawing;"
    "$i=[System.Windows.Forms.Clipboard]::GetImage();"
    "if($i){$m=New-Object System.IO.MemoryStream;"
    "$i.Save($m,[System.Drawing.Imaging.ImageFormat]::Png);"
    "$o=[Console]::OpenStandardOutput();$o.Write($m.ToArray(),0,[int]$m.Length);$o.Flush()}")
#: macOS without pngpaste: AppleScript prints the clipboard's PNG as «data PNGf<hex>».
_OSASCRIPT_CLIPBOARD = "the clipboard as «class PNGf»"
_WSL_POWERSHELL = "/mnt/c/Windows/System32/WindowsPowerShell/v1.0/powershell.exe"


def _is_wsl() -> bool:
    try:
        return "microsoft" in Path("/proc/version").read_text(encoding="utf-8", errors="replace").lower()
    except OSError:
        return False


def _windows_powershell(environ: Mapping[str, str], which: Callable[..., str | None],
                        exists: Callable[[str], bool]) -> str | None:
    """Windows PowerShell from the system directory, else the first powershell.exe or
    pwsh.exe in an absolute PATH entry that is not the current directory, which Windows
    searches first (review-H586 m4)."""
    system = os.path.join(environ.get("SystemRoot") or "C:\\Windows", "System32",
                          "WindowsPowerShell", "v1.0", "powershell.exe")
    if exists(system):
        return system
    # Never shutil.which here: on Windows it puts the current directory back at the
    # front of any path it is given (review-H586b B3). The absolute PATH entries are
    # walked instead, the current directory left out.
    cwd = os.path.normcase(os.path.abspath(os.getcwd()))
    entries = [e for e in (environ.get("PATH") or "").split(os.pathsep)
               if e and e != "." and os.path.isabs(e) and os.path.normcase(os.path.abspath(e)) != cwd]
    for name in ("powershell.exe", "pwsh.exe"):
        for entry in entries:
            candidate = os.path.join(entry, name)
            if exists(candidate):
                return candidate
    return None


def _clipboard_command(platform: str, environ: Mapping[str, str],
                       which: Callable[..., str | None], *, wsl: bool = False,
                       exists: Callable[[str], bool] = os.path.isfile) -> list[str] | None:
    """The fixed argv that prints the clipboard's image on this machine, or None:
    pngpaste, else osascript (macOS); PowerShell (Windows); wl-paste (Wayland), xclip
    (X11), else Windows PowerShell through WSL interop."""
    if platform == "darwin":
        if which("pngpaste"):
            return ["pngpaste", "-"]
        return ["osascript", "-e", _OSASCRIPT_CLIPBOARD] if which("osascript") else None
    if platform.startswith("win"):
        exe = _windows_powershell(environ, which, exists)
        return [exe, "-NoProfile", "-STA", "-Command", _POWERSHELL_CLIPBOARD] if exe else None
    if environ.get("WAYLAND_DISPLAY") and which("wl-paste"):
        return ["wl-paste", "--no-newline", "--type", "image/png"]
    if environ.get("DISPLAY") and which("xclip"):
        return ["xclip", "-selection", "clipboard", "-target", "image/png", "-out"]
    if wsl:
        # The interop default, else wherever PATH puts it (a custom automount root).
        exe = _WSL_POWERSHELL if exists(_WSL_POWERSHELL) else which("powershell.exe")
        if exe:
            return [exe, "-NoProfile", "-STA", "-Command", _POWERSHELL_CLIPBOARD]
    return None


def _run_reader(argv: list[str], limit: int, deadline: float = 10.0) -> tuple[int | None, bytes, str]:
    """``(exit code, stdout, why)``: the reader's output, read up to *limit* + 1 bytes
    and never more, within *deadline* seconds; a reader that says more, or takes
    longer, is killed (review-H586 m2). On POSIX it runs in a session of its own and
    the whole group is killed, so a descendant holding the pipe open cannot stretch the
    deadline, and the pipe is read against a monotonic clock, never by a thread
    (review-H586b B2). An interrupt kills it too."""
    import subprocess  # nosec B404  (a fixed argv, never a shell)
    import time

    posix = os.name == "posix"
    try:
        proc = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,  # noqa: S603  # nosec B603
                                stderr=subprocess.DEVNULL, start_new_session=posix)
    except OSError as exc:
        return None, b"", f"{argv[0]} failed ({exc.__class__.__name__})"

    def kill() -> None:
        with _suppressed():
            if posix:
                import signal

                os.killpg(proc.pid, signal.SIGKILL)
            else:
                proc.kill()

    end = time.monotonic() + deadline
    out = bytearray()
    timed_out = False
    pump_alive = False
    try:
        if posix:
            import selectors

            fd = proc.stdout.fileno()
            with selectors.DefaultSelector() as selector:
                selector.register(fd, selectors.EVENT_READ)
                while len(out) <= limit:
                    left = end - time.monotonic()
                    if left <= 0 or not selector.select(left):
                        timed_out = True
                        break
                    chunk = os.read(fd, min(1 << 16, limit + 1 - len(out)))
                    if not chunk:
                        break
                    out += chunk
        else:
            import threading

            box: dict[str, bytes] = {}
            pump = threading.Thread(target=lambda: box.setdefault("out", proc.stdout.read(limit + 1)),
                                    daemon=True)
            pump.start()
            pump.join(deadline)
            pump_alive = pump.is_alive()
            timed_out = pump_alive
            out += box.get("out", b"")
        if timed_out:
            kill()
            return None, b"", f"{argv[0]} did not answer within {deadline:g} s"
        if len(out) > limit:
            kill()
            return None, bytes(out[: limit + 1]), ""
        try:
            code = proc.wait(timeout=max(0.1, end - time.monotonic()))
        except subprocess.TimeoutExpired:
            kill()
            code = None
        return code, bytes(out), ""
    finally:
        if proc.poll() is None:
            kill()                       # an interrupt, or anything else, never leaves it running
        if not pump_alive:
            with _suppressed():
                proc.stdout.close()
        with _suppressed():
            proc.wait(timeout=2)


def _suppressed():
    import contextlib

    return contextlib.suppress(Exception)


def _clipboard_image(environ: Mapping[str, str]) -> tuple[bytes | None, str]:
    """``(bytes, "")`` for the clipboard's image, else ``(None, why)``. Nothing but the
    platform's own clipboard reader runs, with a fixed argv and no shell, its output
    bounded while it is read."""
    import binascii
    import shutil

    argv = _clipboard_command(sys.platform, environ, shutil.which, wsl=_is_wsl())
    if argv is None:
        return None, ("--clipboard-image: no clipboard reader found (wl-paste or xclip on "
                      "Linux, pngpaste or osascript on macOS, PowerShell on Windows and WSL); "
                      "save the image and pass --image PATH")
    hexed = argv[0] == "osascript"
    code, raw, why = _run_reader(argv, 2 * VISION_MAX_BYTES + 64 if hexed else VISION_MAX_BYTES)
    if why:
        return None, f"--clipboard-image: {why}"
    if len(raw) > (2 * VISION_MAX_BYTES + 64 if hexed else VISION_MAX_BYTES):
        # Cut off at the bound (and killed): an image too large, not an empty
        # clipboard (review-H586b B1).
        return None, "--clipboard-image: the image is larger than 4 MiB"
    if hexed and code == 0 and raw:
        text = raw.decode("utf-8", errors="replace").strip()
        head, _, body = text.partition("«data PNGf")
        try:
            raw = binascii.unhexlify(body.removesuffix("»")) if body and not head else b""
        except (binascii.Error, ValueError):
            raw = b""
    if code != 0 or not raw:
        return None, "--clipboard-image: the clipboard holds no image"
    if len(raw) > VISION_MAX_BYTES:
        return None, "--clipboard-image: the image is larger than 4 MiB"
    if _image_mime(raw) is None:
        return None, "--clipboard-image: the clipboard's content is not a PNG, JPEG, GIF, WebP, BMP, TIFF or AVIF image"
    return raw, ""


#: How long an image turn waits for the vision model: the hub gives it 180 s.
VISION_TIMEOUT = 240.0
#: The longest vision answer printed, as the HUD's own display limit.
VISION_MAX_ANSWER = 128 * 1024


def _destination_key(url: str) -> tuple[str, str, int | None, str] | None:
    """A destination as the hub names it (public_config): scheme and host in any case,
    the default port spelled or not, a trailing slash or not — one key."""
    import urllib.parse

    try:
        parts = urllib.parse.urlsplit(url.strip())
        port = parts.port
    except ValueError:
        return None
    scheme = parts.scheme.lower()
    if scheme not in ("http", "https") or not parts.hostname:
        return None
    if parts.username is not None or parts.password is not None or parts.query or parts.fragment:
        return None                     # a look-alike (user@host) is not an acknowledgement
    if port == {"http": 80, "https": 443}[scheme]:
        port = None
    return scheme, parts.hostname.lower(), port, parts.path.rstrip("/")


def _vision_turn(ns: argparse.Namespace, ctx: Context, message: str, *,
                 finish: Callable[..., int], oneshot: bool) -> int:
    """H586 — the terminal's image turn: the HUD composer's, over the same route.

    The images and the question go to POST /api/vlm/composer/describe, the configured
    vision model's route, and never to /chat: no agent, session or tool plan sees them,
    as in the HUD. The destination the hub reports is bound into the request, so a model
    changed in between is refused (409), and a destination off the hub's machine is used
    only when --remote-vision names it (the HUD's per-destination acknowledgement)."""
    import base64

    def usage(why: str) -> int:
        ctx.err.write(f"{why}\n")
        return finish(EXIT_USAGE, status="usage", reason=why)

    def failed(why: str) -> int:
        why = _plain(why, 500)                       # hub text never reaches the terminal raw
        ctx.err.write(f"{why}\n")
        return finish(EXIT_FAILED, status="failed", reason=why)

    for flag, given in (("--agent", ns.agent), ("--session", getattr(ns, "session", None)),
                        ("--reasoning", getattr(ns, "reasoning", None)),
                        ("--model", getattr(ns, "model", None)), ("--provider", getattr(ns, "provider", None))):
        if given:
            return usage(f"{flag} does not apply to an image turn: it goes to the vision model "
                         "only, never to an agent or a conversation")
    if len(message) > VISION_MAX_PROMPT:
        return usage(f"the question is {len(message):,} characters, and an image turn carries "
                     f"up to {VISION_MAX_PROMPT:,}")
    paths = list(getattr(ns, "image", None) or [])
    count = len(paths) + (1 if getattr(ns, "clipboard_image", False) else 0)
    if count > VISION_MAX_IMAGES:
        return usage(f"{count} images given; one turn carries up to {VISION_MAX_IMAGES}")
    acknowledged = getattr(ns, "remote_vision", None)
    if acknowledged is not None and _destination_key(acknowledged) is None:
        return usage(f"--remote-vision {_plain(acknowledged, 200)}: not a plain http(s) address "
                     "(no user name, query or fragment)")
    images: list[str] = []
    for path in paths:
        raw, why = _read_image(path)
        if raw is None:
            return usage(why)
        images.append(f"data:{_image_mime(raw)};base64,{base64.b64encode(raw).decode('ascii')}")
    if getattr(ns, "clipboard_image", False):
        try:
            raw, why = _clipboard_image(ctx.environ)
        except KeyboardInterrupt:
            finish(EXIT_INTERRUPTED, status="interrupted", reason="interrupted")
            raise
        if raw is None:
            return usage(why)
        images.append(f"data:{_image_mime(raw)};base64,{base64.b64encode(raw).decode('ascii')}")

    client = ctx.client()
    try:
        status = client.get("/api/vlm/composer/status")
        if not isinstance(status, dict) or status.get("configured") is not True:
            return failed("no vision model is configured on the hub (Admin → vision model)")
        destination, binding, local = status.get("destination"), status.get("binding"), status.get("local")
        if not isinstance(destination, str) or not isinstance(binding, str) or not isinstance(local, bool):
            return failed("the hub's vision status is incomplete (destination, binding or local "
                          "missing); nothing was sent")
        if "empty_retries" in status or "retry_notice" in status:
            budget, notice = status.get("empty_retries"), status.get("retry_notice")
            if (type(budget) is not int or budget != 1 or not isinstance(notice, str)
                    or not notice.strip() or len(notice) > 500
                    or any(ord(char) < 32 or ord(char) == 127 for char in notice)):
                return failed("the hub's vision retry policy is invalid; nothing was sent")
            ctx.err.write(f"{_plain(notice, 500)}\n")
        requirements = status.get("selection_requirements", [])
        if not isinstance(requirements, list) or len(requirements) > 8:
            return failed("the hub's vision selection requirements are invalid; nothing was sent")
        needs = set()
        for requirement in requirements:
            if not isinstance(requirement, dict):
                return failed("the hub's vision selection requirements are invalid; nothing was sent")
            need, notice = requirement.get("needs"), requirement.get("message")
            if (not isinstance(need, str) or need not in ("acknowledge_training", "confirm_expensive")
                    or need in needs or not isinstance(notice, str) or not notice.strip()
                    or len(notice) > 500 or any(ord(char) < 32 or ord(char) == 127 for char in notice)):
                return failed("the hub's vision selection requirements are invalid; nothing was sent")
            needs.add(need)
        for requirement in requirements:
            ctx.err.write(f"{_plain(requirement['message'], 500)}\n")
        missing = sorted(need for need in needs if getattr(ns, need, False) is not True)
        if missing:
            flags = " and ".join("--" + need.replace("_", "-") for need in missing)
            return usage(f"this image turn requires {flags}; nothing was sent")
        if local and acknowledged is not None:
            ctx.err.write("--remote-vision is not needed: the vision model is on the hub's machine\n")
        if not local and (acknowledged is None
                          or _destination_key(acknowledged) != _destination_key(destination)):
            return usage(f"the vision model is at {_plain(destination, 200)}, off the hub's machine; "
                         "the images go there only with --remote-vision set to that address")
        where = "on the hub's machine" if local else "off the hub's machine"
        model = _plain(str(status.get("model") or "?"), 80)
        ctx.err.write(f"asking {model} at {_plain(destination, 200)} ({where}) about "
                      f"{len(images)} image(s)\n")
        if not local:                       # H520: said before anything is sent there
            ctx.err.write("if that server refuses them for their size, smaller copies go there once\n")
    except KeyboardInterrupt:
        finish(EXIT_INTERRUPTED, status="interrupted", reason="interrupted")
        raise
    except HubUnavailable:
        finish(EXIT_NO_HUB, status="no_hub", reason="no hub is reachable")
        raise
    except HubError as exc:
        if exc.status in (401, 403):
            finish(EXIT_AUTH, status="unauthorised", reason=str(exc))
            raise
        return failed(exc.reason)
    try:
        reply = client.post("/api/vlm/composer/describe", _selection_body(ns, {
            "prompt": message, "images": images, "expected_destination": destination,
            "expected_binding": binding, "remote_ack": not local,
        }), timeout=VISION_TIMEOUT)
    except KeyboardInterrupt:
        finish(EXIT_INTERRUPTED, status="interrupted", reason="interrupted")
        raise
    except HubUnavailable as exc:
        if "timed out" in str(exc):
            # The hub answered the status a moment ago: the model is what is slow.
            return failed(f"the vision model did not answer within {VISION_TIMEOUT:g} s")
        finish(EXIT_NO_HUB, status="no_hub", reason="no hub is reachable")
        raise
    except HubError as exc:
        if exc.status == 401 or (exc.status == 403 and not exc.reason.startswith("Acknowledge")):
            finish(EXIT_AUTH, status="unauthorised", reason=str(exc))
            raise
        return failed(exc.reason)

    if (not isinstance(reply, dict) or reply.get("ok") is not True
            or not isinstance(reply.get("response"), str)):
        return failed("the hub's vision reply is malformed")
    if len(reply["response"]) > VISION_MAX_ANSWER:
        return failed("the vision answer is longer than 128 KiB, the display limit")
    answer = _answer_text(reply["response"])
    if isinstance(reply.get("size_notice"), str):          # H520: it read smaller copies
        ctx.err.write(f"{_plain(reply['size_notice'], 500)}\n")
    if ns.json:
        ctx.dump(reply)
        return finish(EXIT_OK, status="completed" if answer.strip() else "refused",
                      completed=bool(answer.strip()))
    if not answer.strip():
        why = "the vision model returned an empty answer"
        ctx.err.write(f"{why}\n")
        return finish(EXIT_FAILED if oneshot else EXIT_OK, status="refused", reason=why,
                      completed=False)
    _write_answer(ctx, answer)
    return finish(EXIT_OK, status="completed")


#: What one send carries, subject included — the outbound seam's own bound.
SEND_MAX_CHARS = 4_000
#: A send with files waits for their uploads, up to 50 MB each.
SEND_FILES_SECONDS = 600.0
#: What one chat turn carries: `ChatRequest.message` is `max_length=4096` (agents/web.py).
#: Checked here so an over-long prompt is a usage error before the request, not an
#: HTTP 422 that a script would read as "the turn failed".
CHAT_MAX_CHARS = 4_096
_NO_BODY = "no message provided. Pass text as an argument, use --file PATH, or pipe it on stdin"
_CONTROL_CHARS = re.compile(r"[\x00-\x1f\x7f-\x9f\u061c\u200b-\u200f\u2028-\u202e\u2060-\u2064\u2066-\u2069\ufeff]")


def _plain(text: Any, width: int = 200, *, keep_tail: bool = False) -> str:
    """A string from the hub or the shell, safe to put on a terminal: no control characters."""
    out = _CONTROL_CHARS.sub(" ", "" if text is None else str(text))
    if len(out) <= width:
        return out
    return "…" + out[-(width - 1):] if keep_tail else out[: width - 1] + "…"


def _is_tty(stream: Any) -> bool:
    isatty = getattr(stream, "isatty", None)
    try:
        return bool(callable(isatty) and isatty())
    except (OSError, ValueError):
        return False


def _send_body(ns: argparse.Namespace, ctx: Context, *, verb: str = "nerva send",
               bound: int = SEND_MAX_CHARS) -> tuple[str | None, str]:
    """``(body, "")`` from the MESSAGE argument, else ``--file`` (``-`` is stdin), else piped stdin.

    Hermes' precedence, with its one safety rule kept: a terminal is never read, so a
    script that forgot the body gets a usage error instead of a hang. ``(None, reason)``
    is a usage error; the reason names what to fix and never reflects the file's bytes.

    *verb* and *bound* exist because `chat` reads its prompt exactly the way `send` reads
    its message — same precedence, same refusals — but carries a different limit and must
    name itself correctly when it refuses.
    """
    given = ns.message if isinstance(ns.message, str) and ns.message.strip() else None
    if given is not None and ns.file:
        return None, "give the message as an argument or with --file, not both"
    if given is not None:
        return given, ""
    if ns.file == "-":
        if ctx.inp is None or not hasattr(ctx.inp, "read"):
            return None, "stdin is closed; pipe the body or use --file PATH"
        if _is_tty(ctx.inp):
            return None, f"stdin is a terminal, and {verb} never reads one; pipe the body or use --file PATH"
        return _read_body(ctx.inp, "stdin", verb=verb, bound=bound)
    if ns.file:
        try:
            with open(ns.file, encoding="utf-8-sig") as handle:
                if _is_tty(handle):
                    # `-f -` is guarded above, but an explicit terminal path is the same
                    # hang by another spelling: `-f /dev/tty` (or /dev/stdin from an
                    # interactive shell) blocked forever, which is exactly what the "a
                    # terminal is never read" rule exists to prevent.
                    return None, (f"{_plain(ns.file, 120, keep_tail=True)} is a terminal, and {verb} never "
                                  "reads one; pipe the body or point --file at a file")
                return _read_body(handle, _plain(ns.file, 120, keep_tail=True), verb=verb, bound=bound)
        except OSError as exc:
            return None, f"cannot read {_plain(ns.file, 120, keep_tail=True)}: {exc.strerror or type(exc).__name__}"
    if ctx.inp is not None and hasattr(ctx.inp, "read") and not _is_tty(ctx.inp):
        return _read_body(ctx.inp, "stdin", verb=verb, bound=bound)
    return None, _NO_BODY


def _hub_path(path: str) -> str:
    """*path* for a hub on this machine, which has another working directory. ``outputs/…``
    stays as it is when there is no such file here: the hub knows its own folders by name."""
    from agents.core.channels.media_delivery import HUB_FOLDERS

    here = os.path.expanduser(path)
    if os.path.isabs(here) or (path.startswith(tuple(f"{name}/" for name in HUB_FOLDERS)) and not os.path.lexists(here)):
        return here
    return os.path.abspath(here)


def _take_send_files(ns: argparse.Namespace) -> tuple[list[str], str]:
    """``(the files of this send, "")``, or ``([], reason)`` for a usage error.

    ``MEDIA:`` lines are taken out of the MESSAGE argument only. Whoever runs the command wrote
    that; a file or a pipe may carry a program's output, and output must not pick a file.
    """
    from agents.core.channels.media_delivery import MAX_FILES_PER_REPLY, extract_directives

    named: list[str] = []
    if isinstance(ns.message, str):
        ns.message, named = extract_directives(ns.message)
    given = [*ns.attach, *named]
    if not given:
        return [], ""
    if not ns.channel:
        return [], "--attach goes with --channel; a reply to a thread (--to) carries text only"
    files = list(dict.fromkeys(_hub_path(path) if path.strip() else "" for path in given))
    if not all(0 < len(path) <= 1_024 for path in files):
        return [], "--attach takes a path of up to 1,024 characters"
    if len(files) > MAX_FILES_PER_REPLY:
        return [], f"at most {MAX_FILES_PER_REPLY} files go with one message"
    return files, ""


def _say_sent(ns: argparse.Namespace, ctx: Context, reply: dict, *, words: bool) -> None:
    """What became of a message the hub accepted: files may still wait for the owner."""
    count, waiting = reply.get("files") or 0, reply.get("waiting") or []
    receipt = reply.get("receipt")
    silent = isinstance(receipt, dict) and receipt.get("state") == "silent"
    if words and not (silent and count):
        said = _sent_words(ns.channel, receipt)
    else:
        said = f"sent to {ns.channel}" if count or not waiting else "nothing was sent yet"
    if count:
        said += f" with {count} file{'' if count == 1 else 's'}"
    if waiting:
        said += (f"; {len(waiting)} file{' waits' if len(waiting) == 1 else 's wait'} for your approval as request "
                 f"{', '.join(_plain(task, 20) for task in waiting)} (see nerva approvals list)")
    ctx.say(said + ("" if reply.get("audited") else "  (WARNING: not recorded in the audit log)"))


def _read_body(stream: Any, label: str, *, verb: str = "nerva send",
               bound: int = SEND_MAX_CHARS) -> tuple[str | None, str]:
    """At most the bound plus one character is read: a runaway file is refused, not loaded."""
    try:
        text = stream.read(bound + 1)
        if isinstance(text, bytes):
            # The bound counts CHARACTERS; `read` on a binary stream counts bytes. A
            # body of 2,000 two-byte characters was being cut mid-character and then
            # reported as "not UTF-8 text" — a wrong diagnosis of a valid body. One
            # UTF-8 character is at most four bytes, so this is enough to decide.
            text += stream.read(3 * (bound + 1))
    except UnicodeDecodeError:
        if label == "stdin":
            return None, f"stdin is not UTF-8 text; {verb} carries text bodies only"
        return None, (f"{label} is not a text file. --file reads the message body (logs, reports, "
                      "markdown); " + ("--attach PATH sends the file itself; attachments follow the words"
                                       if verb == "nerva send" else f"attachments are not carried by {verb}"))
    except OSError as exc:
        return None, f"cannot read {label}: {exc.strerror or type(exc).__name__}"
    if isinstance(text, bytes):
        decoded = None
        for cut in range(4):
            # Only the tail can be a truncated character: drop up to three bytes before
            # calling the body invalid, so an over-long body is refused for its LENGTH
            # rather than misreported as binary.
            try:
                decoded = text[: len(text) - cut].decode("utf-8")
                break
            except UnicodeDecodeError:
                continue
        if decoded is None:
            return None, f"{label} is not UTF-8 text"
        text = decoded
    if not isinstance(text, str):
        return None, _NO_BODY
    text = text.lstrip("\ufeff")
    if not text.strip():
        return None, _NO_BODY
    if len(text) > bound:
        return None, (f"{label} is longer than {bound:,} characters, which is what {verb} "
                      "carries — trim it, or send the tail")
    return text, ""


def _say_send_names(ctx: Context, named: list[dict]) -> None:
    """H062 — the owner's channel names. Quoted: a shell reads a bare ``#`` as a comment."""
    for row in named:
        mark = "ready " if row.get("ready") else "not ok"
        ctx.say(f"--channel '{_plain(row.get('name', '?'), 32)}' {mark}  {_send_row_note(row)}")


def _send_row_note(row: dict) -> str:
    return _plain(row.get("reason", "")) or ("takes files" if row.get("files") is True else "")


def _send_list_name(ns: argparse.Namespace, ctx: Context, only: str, named: list[dict]) -> int:
    found = [row for row in named if row.get("name") == only]
    if not found:
        known = ", ".join(sorted(_plain(row.get("name", ""), 32) for row in named))
        ctx.err.write(f"no channel is named '{only[:32]}'. Named: {known or '(none)'}\n")
        return EXIT_FAILED
    if ns.json:
        ctx.dump({"names": found})
    else:
        _say_send_names(ctx, found)
    return EXIT_OK


#: A send can wait on Telegram: its answer, two more tries, a pause it asks for.
SEND_SECONDS = 90.0


def _post_send(ctx: Context, payload: dict) -> Any:
    """H018 — the hub's answer to one send. A hub that went away with the message already in its
    hands is an answer too: the message may have been sent, so this is never "no hub, try again"."""
    files = payload.get("attachments")
    try:
        return ctx.client().post("/api/channels/send", payload,
                                 timeout=SEND_FILES_SECONDS if files else SEND_SECONDS)
    except HubUnavailable as exc:
        if not exc.reached:
            raise
        what = "did not answer in time" if exc.timed_out else "went away before it answered"
        return {"ok": False, "error": f"the hub {what}: the message "
                                      f"{'and its files may still be on their way' if files else 'may have arrived'}. "
                                      "Look in the chat before you "
                                      "send it again" + (", or send it again with the same --key"
                                                         if payload.get("key") else ""),
                "receipt": {"state": "unknown", "message_ids": [], "chat": ""}}
    except HubError as exc:
        if exc.status != 422:
            raise
        return {"ok": False, "error": exc.reason, **({"receipt": exc.receipt} if exc.receipt else {})}


def _sent_words(channel: str, receipt: Any) -> str:
    receipt = receipt if isinstance(receipt, dict) else {}
    if receipt.get("state") == "already_sent":
        return f"already sent to {channel} with this key; nothing was sent now"
    if receipt.get("state") == "silent":
        return "nothing was sent: this text is how an agent says that it has nothing to say"
    numbers = [str(n) for n in receipt.get("message_ids") or [] if type(n) is int]
    facts = ([f"chat {_plain(receipt['chat'], 32)}"] if receipt.get("chat") else [])
    if numbers:
        facts.append(f"message {', '.join(numbers)}")
    return f"sent to {channel}" + (f" ({', '.join(facts)})" if facts else "")


def cmd_send(ns: argparse.Namespace, ctx: Context) -> int:
    """One message, no model call. Queue acceptance is never delivery confirmation.

    H480: the body comes from the argument, a file or stdin; a subject rides as the first
    line; a file is named and the hub reads it; exit codes are 0 sent · 1 not delivered ·
    2 usage, plus Nerva's own 3 (no hub) and 4 (not authorised).
    """
    if ns.list:
        if ns.file or ns.subject or ns.key or ns.attach:
            ctx.err.write("--list takes no body, subject, key or attachment; a MESSAGE argument filters by channel\n")
            return EXIT_USAGE
        only = (ns.message or "").strip().lower()
        if only:
            from agents.core.channels.outbound import DIRECT_SEND_CHANNELS

            if only not in DIRECT_SEND_CHANNELS and not only.startswith("#"):
                ctx.err.write(f"--list filters by a direct-send channel or a #name: "
                              f"{', '.join(DIRECT_SEND_CHANNELS)}; not '{only[:32]}'\n")
                return EXIT_USAGE
        client = ctx.client()
        # A hub that does not serve destinations (older, or the route disabled) must not
        # cost the owner the inbox listing too: --list reports what it can reach.
        try:
            targets = client.get("/api/channels/targets")
        except HubError:
            targets = None
        rows_t = targets.get("targets") if isinstance(targets, dict) else None
        named = [row for row in (targets.get("names") or [] if isinstance(targets, dict) else [])
                 if isinstance(row, dict)]
        if only.startswith("#"):
            return _send_list_name(ns, ctx, only, named)
        if only and isinstance(rows_t, list):
            known = sorted(_plain(r.get("channel", ""), 32) for r in rows_t if isinstance(r, dict))
            rows_t = [r for r in rows_t if isinstance(r, dict) and r.get("channel") == only]
            if not rows_t:
                ctx.err.write(f"no targets found for channel '{only}'. Configured: "
                              f"{', '.join(known) or '(none)'}\n")
                return EXIT_FAILED
        elif only:
            ctx.err.write("this hub does not list send targets; only inbox threads are filtered\n")
        if isinstance(rows_t, list) and not ns.json:
            ctx.say("configured destinations (no inbox thread needed):")
            for row in rows_t:
                mark = "ready " if row.get("ready") else "not ok"
                ctx.say(f"--channel {_plain(row.get('channel', '?'), 32):<9} {mark}  {_send_row_note(row)}")
            if not only:
                _say_send_names(ctx, named)
            if rows_t and not any(row.get("ready") for row in rows_t):
                # Spark S-003: the first empty state a stranger meets on the way to their
                # first automation deserves one honest, human line. Delete freely.
                ctx.say("(none ready yet — Nerva has things to say and nowhere to say them; connect one above)")
        status = client.get("/api/channels/inbox/status")
        if not isinstance(status, dict) or status.get("enabled") is not True:
            ctx.err.write("channel inbox unavailable\n")
            return EXIT_FAILED
        reply = client.get("/api/channels/inbox?limit=200")
        rows = reply.get("threads") if isinstance(reply, dict) else None
        if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
            raise HubError(0, "malformed inbox target list")
        if only:
            rows = [row for row in rows if row.get("channel") == only]
            if not rows and rows_t is None:
                ctx.err.write(f"no targets found for channel '{only}' on this hub\n")
                return EXIT_FAILED
        if ns.json:
            ctx.dump({"targets": rows_t, "names": named, "threads": rows})
        elif not rows and reply.get("owner_only") is True:
            ctx.say("the inbox holds the owner's chats: sign in with the owner credential to list them")
        elif not rows:
            ctx.say("no inbox targets — receive a message in a configured channel first")
        else:
            ctx.say("recent inbox targets (up to 200):")
            for row in rows:
                ctx.say(f"{_plain(row.get('thread_id', '?'))}  {_plain(row.get('channel', '?'), 32)}  "
                        f"{_plain(row.get('from', ''))}")
        return EXIT_OK

    # The target id is checked before anything is read, so a bad id costs no stdin.
    if ns.channel is not None and not re.fullmatch(r"[a-z0-9_-]{1,32}|#[A-Za-z0-9][A-Za-z0-9_-]{0,30}", ns.channel):
        ctx.err.write("--channel takes a channel id or a '#name' from `nerva send --list`\n")
        return EXIT_USAGE
    # An id is a single path segment, never a URL, a display name or a guessed recipient.
    if not ns.channel and not re.fullmatch(r"[A-Za-z0-9_:-]{1,200}", ns.to or ""):
        ctx.err.write("--to requires an exact thread id from `nerva send --list`\n")
        return EXIT_USAGE
    from agents.core.channels.media_delivery import extract_directives
    from agents.core.channels.outbound import (
        KEY_RULE,
        KEY_WORDS_ONLY,
        carried_length,
        subject_problem,
        valid_key,
    )

    if ns.key is not None and not ns.channel:
        ctx.err.write("--key goes with --channel; a reply with --to is one request in the approval queue\n")
        return EXIT_USAGE
    if ns.key is not None and not valid_key(ns.key):
        ctx.err.write(f"--key: {KEY_RULE}\n")
        return EXIT_USAGE
    subject = (ns.subject or "").strip()
    problem = subject_problem(ns.channel or "", subject)
    if problem:
        ctx.err.write(f"--subject: {problem}\n")
        return EXIT_USAGE
    files, reason = _take_send_files(ns)
    if reason:
        ctx.err.write(f"{reason}\n")
        return EXIT_USAGE
    if files and ns.key is not None:
        ctx.err.write(f"--key: {KEY_WORDS_ONLY}\n")
        return EXIT_USAGE
    body, reason = _send_body(ns, ctx)
    if body is None and reason == _NO_BODY and files:
        body = ""
    if body is None:
        ctx.err.write(f"{reason}\n")
        return EXIT_USAGE
    if body and not ns.message and not ns.quiet and extract_directives(body)[1]:
        ctx.err.write("a MEDIA: line in a piped or --file body is sent as text; use --attach PATH to send the file\n")
    carried = carried_length(ns.channel or "", body, subject)
    if carried > SEND_MAX_CHARS:
        ctx.err.write(f"the message is {carried:,} characters as delivered (subject included); nerva send "
                      f"carries up to {SEND_MAX_CHARS:,} — trim it, or send the tail\n")
        return EXIT_USAGE

    if ns.channel:
        # A configured destination, not a thread: reversible tier, recorded in the
        # IntentLog by the route. `audited:false` is surfaced, never hidden — an
        # unrecorded send is a real (small) governance gap the owner should see.
        payload = {"channel": ns.channel, "text": body, "source": "nerva.cli.send"}
        if subject:
            payload["subject"] = subject
        if ns.key:
            payload["key"] = ns.key
        if files:
            payload["attachments"] = files
        reply = _post_send(ctx, payload)
        sent = isinstance(reply, dict) and reply.get("ok") is True
        if sent and files and "files" not in reply:
            ctx.err.write("this hub is older than --attach: it sent the words and no file. Update and restart the hub\n")
            return EXIT_FAILED
        if ns.json:
            ctx.dump(reply)
        elif sent and not ns.quiet:
            _say_sent(ns, ctx, reply, words=bool(body or subject))
        elif not sent:
            reason = reply.get("error") or reply.get("reason") if isinstance(reply, dict) else None
            receipt = reply.get("receipt") if isinstance(reply, dict) else None
            state = receipt.get("state") if isinstance(receipt, dict) else ""
            opening = {"unknown": "not confirmed", "partial": "sent in part"}.get(state, "not sent")
            ctx.err.write(f"{opening}: {_plain(reason, 400) or 'the hub refused the message'}\n")
        return EXIT_OK if sent else EXIT_FAILED

    # A thread reply has no title anywhere, so the subject is Hermes' first line.
    text = f"{subject}\n\n{body.lstrip()}" if subject else body
    client = ctx.client()
    path = f"/api/channels/inbox/{ns.to}"
    found = client.get(path)
    thread = found.get("thread") if isinstance(found, dict) else None
    if (not isinstance(thread, dict) or thread.get("thread_id") != ns.to
            or not isinstance(thread.get("reply"), dict) or not thread["reply"]):
        ctx.err.write("target has no resolved inbox recipient; nothing was queued\n")
        return EXIT_FAILED
    reply = client.post(f"{path}/reply", {"text": text, "source": "nerva.cli.send"})
    task_id = reply.get("task_id") if isinstance(reply, dict) else None
    queued = (isinstance(reply, dict) and reply.get("ok") is True
              and reply.get("queued") is True and type(task_id) is int and task_id > 0)
    if ns.json:
        ctx.dump(reply)
    elif queued and not ns.quiet:
        ctx.say(f"queued task {task_id} for {ns.to} — delivery follows the hub's approval policy")
    elif not queued:
        reason = reply.get("reason") if isinstance(reply, dict) else None
        ctx.err.write(f"reply was not queued: {_plain(reason) or 'no durable task returned'}\n")
    return EXIT_OK if queued else EXIT_FAILED


def completion_script(shell: str, parser: argparse.ArgumentParser | None = None, *,
                      profiles_base: str | None = None) -> str:
    """H004/H574 — command paths, help text and profile names; see ``agents.cli.completion``."""
    from .completion import SHELLS
    from .completion import completion_script as generate

    if shell not in SHELLS:
        raise ValueError(f"unsupported completion shell: {shell!r}")
    return generate(shell, parser or build_parser(), profiles_base=profiles_base)


def cmd_completion(ns: argparse.Namespace, ctx: Context) -> int:
    tok = _PARSER_ENVIRON.set(ctx.environ)
    try:
        parser = build_parser()
    finally:
        _PARSER_ENVIRON.reset(tok)
    ctx.out.write(completion_script(ns.shell, parser))
    return EXIT_OK


def cmd_extension_command(ns: argparse.Namespace, ctx: Context) -> int:
    """H001 — dispatch an approved extension command through the governed hub ``/chat`` door."""
    cmd_name = getattr(ns, "_extension_command", None)
    approved = {row["name"]: row for row in _approved_extension_commands(ctx.environ)}
    meta = approved.get(cmd_name) if isinstance(cmd_name, str) else None
    if meta is None:
        ctx.err.write(f"extension command {cmd_name!r} is no longer approved in this profile\n")
        return EXIT_FAILED
    raw_args = list(getattr(ns, "extension_args", None) or [])
    if raw_args and raw_args[0] == "--":
        raw_args = raw_args[1:]
    if any(any(ch in token for ch in ("\r", "\n", "\x00")) for token in raw_args):
        ctx.err.write("extension command arguments cannot contain control line breaks or NUL bytes\n")
        return EXIT_USAGE
    joined = " ".join(raw_args).strip()
    if meta["requires_args"] and not joined:
        ctx.err.write(f"/{cmd_name} requires arguments\n")
        return EXIT_USAGE
    if len(joined) > 2_000:
        ctx.err.write("extension command arguments are too long\n")
        return EXIT_USAGE
    slash_line = f"/{cmd_name}" + (f" {joined}" if joined else "")
    reply = ctx.client().post("/chat", {"message": slash_line})
    if not isinstance(reply, Mapping) or not isinstance(reply.get("reply"), str):
        ctx.err.write("extension command result unavailable: malformed hub reply\n")
        return EXIT_FAILED
    answer = _answer_text(reply["reply"]).strip()
    if answer == "This extension command requires the owner.":
        ctx.err.write(answer + "\n")
        return EXIT_AUTH
    if answer.startswith(("Command error:", "Unknown command:")):
        ctx.err.write(answer + "\n")
        return EXIT_FAILED
    _write_answer(ctx, answer)
    return EXIT_OK


def cmd_prompt_size(ns: argparse.Namespace, ctx: Context) -> int:
    """H048 — the fixed per-call floor, by component, largest first.

    Offline on purpose: it reads the personas off disk and asks the tool registry
    for the specs it already declares. No hub, no backend, no request. That is
    what makes it usable for the question it answers — "what am I paying before
    the conversation starts" — on a box where the hub is not even running.
    """
    import json as _json
    from pathlib import Path

    from agents.core.llm.tokenizer import offline_vocabulary
    from agents.core.prompt_size import breakdown, render, render_provider_counts
    from agents.core.token_calibration import CALIBRATION, StoreUnreadable

    root = Path(__file__).resolve().parent.parent          # …/agents
    specs: list = []
    try:
        from agents.core.tool_rpc import ToolRPCServer  # declared specs only
        server = ToolRPCServer.__new__(ToolRPCServer)
        specs = server.tools() if getattr(server, "_tools", None) else []
    except Exception:
        # A registry that will not construct offline is not a reason to refuse the
        # report: the personas are the dominant term and they are always readable.
        specs = []

    with offline_vocabulary():
        report = breakdown(agents_root=root, tool_specs=specs, skills=())
    if not specs:
        report.notes.append(
            "Tool schemas are not included: the registry is populated at boot, and "
            "this verb deliberately does not boot one. Run it against a live hub's "
            "`nerva tools` output to add them."
        )
    # H048: how far off these estimates were for the requests a provider counted, as the hub kept it.
    try:
        compared, unread = CALIBRATION.models(), None
    except StoreUnreadable as exc:
        compared, unread = [], str(exc)
    if getattr(ns, "json", False):
        payload = report.as_dict()
        floor, soul = report.per_call(getattr(ns, "agent", "") or "")
        payload["per_call_tokens"] = floor
        payload["per_call_soul"] = soul.name if soul else None
        payload["provider_counts"], payload["provider_counts_error"] = compared, unread
        ctx.out.write(_json.dumps(payload, indent=2, ensure_ascii=False) + "\n")
        return EXIT_OK
    ctx.out.write(render(report, window=int(getattr(ns, "window", 0) or 0),
                         agent=getattr(ns, "agent", "") or "") + "\n\n"
                  + render_provider_counts(compared, report.per_call(getattr(ns, "agent", "") or "")[0], unread) + "\n")
    return EXIT_OK


def cmd_service(ns: argparse.Namespace, ctx: Context) -> int:
    """H089, H016 — ``nerva service install|start|stop|restart|status|list|show|uninstall``
    (``agents/cli/service_install.py``, ``service_control.py``)."""
    return service_install.run(ns, ctx)


def cmd_hub(ns: argparse.Namespace, ctx: Context) -> int:
    """H042: ``nerva hub start|status|stop|restart`` (``agents/cli/hub_cmd.py``)."""
    from .hub_cmd import run
    return run(ns, ctx)


def cmd_uninstall(ns: argparse.Namespace, ctx: Context) -> int:
    """Delegate to agents.core.uninstall — its refusals, typed purge prompt and exit codes."""
    from agents.core import uninstall as _uninstall

    argv = [flag for flag, on in (("--dry-run", ns.dry_run), ("--confirm", ns.confirm),
                                  ("--purge-data", ns.purge_data), ("--no-backup", ns.no_backup),
                                  ("--gui", ns.gui), ("--gui-only", ns.gui_only),
                                  ("--gui-summary", ns.gui_summary)) if on]
    if ns.yes_purge is not None:
        argv.append(f"--yes-purge={ns.yes_purge}")
    if ns.root:
        argv += ["--root", ns.root]
    return _uninstall._main(argv, out=ctx.out, inp=ctx.inp)


def cmd_security(ns: argparse.Namespace, ctx: Context) -> int:
    """Audit this install's three dependency surfaces via the governed admin hub."""
    from agents.core.security import dep_audit

    skip = {"venv": bool(getattr(ns, "skip_venv", False)),
            "plugins": bool(getattr(ns, "skip_plugins", False)),
            "mcp": bool(getattr(ns, "skip_mcp", False))}
    osv_url = getattr(ns, "osv_url", _OSV_DEFAULT)
    fail_on = getattr(ns, "fail_on", "low")
    try:
        dep_audit._https_only(osv_url)
    except ValueError as exc:
        ctx.err.write(f"{exc}\n")
        return EXIT_USAGE
    try:
        components, errors = [], []
        if not skip["venv"]:
            found, issues = dep_audit.enumerate_installed()
            components.extend(found)
            errors.extend(issues)
        if not skip["plugins"]:
            found, issues = dep_audit.enumerate_catalog()
            components.extend(found)
            errors.extend(issues)
            found, issues = dep_audit.enumerate_extensions(getattr(ns, "extension", []))
            components.extend(found)
            errors.extend(issues)
        if not skip["mcp"]:
            found, issues = dep_audit.enumerate_mcp()
            components.extend(found)
            errors.extend(issues)
        if len(components) > 4096 or len(errors) > 4096:
            raise ValueError("dependency inventory exceeds audit bound")
        if getattr(ns, "offline", False):
            report = dep_audit.offline_report(components, errors=errors, skipped=skip)
            if getattr(ns, "json", False):
                ctx.dump(report.to_dict())
            else:
                ctx.out.write(dep_audit.render(report) + "\n")
            return EXIT_UNAVAILABLE
        pairs = len({(c.ecosystem, c.name, c.version) for c in components})
        ctx.err.write(
            f"requesting governed hub audit of {pairs} package name+version pairs; "
            f"if admitted, only those pairs go to {dep_audit.host_of(osv_url)}\n"
        )
        response = ctx.client().post("/api/security/dependencies/audit", {
            "components": [c.to_dict() for c in components], "errors": errors,
            "fail_on": fail_on, "ignore_vuln": getattr(ns, "ignore_vuln", []),
            "osv_url": osv_url, "skip": skip,
        })
        if not isinstance(response, dict) or not isinstance(response.get("report"), dict) \
                or not isinstance(response.get("human"), str):
            raise ValueError("invalid hub audit response")
        status = response["report"].get("status")
        if status not in {"clean", "findings", "unavailable"}:
            raise ValueError("invalid hub audit status")
        if getattr(ns, "json", False):
            ctx.dump(response["report"])
        else:
            ctx.out.write(response["human"] + "\n")
        return {"clean": EXIT_OK, "findings": EXIT_FAILED, "unavailable": EXIT_UNAVAILABLE}[status]
    except HubError as exc:
        ctx.err.write(f"governed security audit unavailable (HTTP {exc.status}): nothing is claimed\n")
        if exc.status in (401, 403):
            ctx.err.write(_auth_hint(ctx.client(), exc.reason) + "\n")
        return EXIT_UNAVAILABLE
    except Exception as exc:  # not an answer: neither "clean" nor "findings"
        ctx.err.write(f"security audit did not complete ({type(exc).__name__}): nothing is claimed\n")
        return EXIT_UNAVAILABLE


def cmd_profile(ns: argparse.Namespace, ctx: Context) -> int:
    from . import profiles

    if ns.action in profiles.MANAGEMENT:
        return profiles.manage(ns, ctx)
    try:
        if ns.action == "start":
            if (ns.name == "default" or (ns.profile is not None and ns.profile != ns.name)
                    or any(name != ns.name for name in ns._ambient_profiles)):
                raise profiles.ProfileError("select the same existing named profile for start and -p/JARVIS_PROFILE/NERVA_PROFILE")
            result = profiles.status({**ctx.environ, "JARVIS_PROFILE": ns.name})
            if not result["exists"]:
                raise profiles.ProfileError(f"named profile does not exist: {ns.name}")
            if not (REPO_ROOT / "scripts" / "start_profile.py").is_file():
                ctx.err.write("profile start requires this checkout's scripts/start_profile.py launcher\n")
                return EXIT_UNAVAILABLE
            from scripts import start_profile

            return start_profile.launch(Path(result["data_root"]), port=ns.port,
                                        safe_mode=ns.safe_mode, check=ns.check, out=ctx.out)
        if ns.action == "create":
            result = profiles.create(ctx.environ, ns.name)
        elif ns.action == "list":
            result = profiles.overview(ctx.environ)
        else:
            result = profiles.status(ctx.environ)
    except (profiles.ProfileError, ValueError) as exc:
        ctx.err.write(f"{exc}\n")
        return EXIT_USAGE
    except (OSError, RuntimeError) as exc:
        ctx.err.write(f"profile {ns.action} failed: {exc}\n")
        return EXIT_FAILED
    if ns.json:
        ctx.dump(result)
    elif ns.action == "list":
        for row in result["profiles"]:
            ctx.say(f"{'*' if row['active'] else ' '} {row['name']}  {row['data_root']}"
                    + ("  running" if row["running"] else "")
                    + (f"  {row['description']}" if row["description"] else ""))
        for why in result["unfinished"].values():
            ctx.say(f"! {why}")
    elif ns.action == "status":
        ctx.say(f"active profile: {result['active']}")
        ctx.say(f"data root: {result['data_root']}")
        if not result["exists"]:
            ctx.say("not created yet")
    else:
        ctx.say(f"created profile {result['name']}: {result['data_root']}")
    return EXIT_OK


def cmd_auth(ns: argparse.Namespace, ctx: Context) -> int:
    if ns.auth_provider == "nous":
        from .nous_auth import run
    else:
        from .auth_pools import run
    return run(ns, ctx)


def cmd_secrets(ns: argparse.Namespace, ctx: Context) -> int:
    from .secrets import cmd_secrets as run
    return run(ns, ctx)


def cmd_kanban(ns: argparse.Namespace, ctx: Context) -> int:
    # H323: a goal card is handed in through a judge, a local model that may be slow.
    # H469: so does a card that a local model writes out or splits, up to ten of them with --all.
    action, waits = getattr(ns, "kanban_action", None), 0.0
    if action in ("watch", "tail"):
        from .kanban_watch import follow

        return follow(ns, ctx)
    if action in ("complete", "request-review"):
        waits = 360.0 * len(getattr(ns, "task_ids", None) or [""])
    elif action in ("specify", "decompose"):
        waits = 180.0 * (10 if ns.all_triage else 1)
    result = ctx.client().post("/api/kanban/command", {"argv": ns._kanban_argv}, **({"timeout": waits} if waits else {}))
    if not isinstance(result, dict) or type(result.get("exit_code")) is not int:
        ctx.err.write("Kanban returned an invalid command result\n")
        return EXIT_FAILED
    if result.get("output"):
        ctx.say(str(result["output"]))
    code = result["exit_code"]
    return code if 0 <= code <= 255 and (code != 0 or result.get("ok") is True) else EXIT_FAILED


def cmd_project(ns: argparse.Namespace, ctx: Context) -> int:
    result = ctx.client().post("/api/kanban/projects/command", {"argv": ns._project_argv})
    if not isinstance(result, dict) or type(result.get("exit_code")) is not int:
        ctx.err.write("Project returned an invalid command result\n")
        return EXIT_FAILED
    if result.get("output"):
        ctx.say(str(result["output"]))
    code = result["exit_code"]
    return code if 0 <= code <= 255 and (code != 0 or result.get("ok") is True) else EXIT_FAILED


def _hook_events(reply: Any, ns: argparse.Namespace, ctx: Context) -> int:
    """``nerva hooks events``: the hub's own catalogue, and its map of Hermes's names."""
    reply = reply if isinstance(reply, dict) else {}
    events, upstream = reply.get("events"), reply.get("hermes_events")
    if not isinstance(events, list) or not isinstance(upstream, list):
        ctx.err.write("unexpected reply from the hub: no list of events in it\n")
        return EXIT_FAILED
    if ns.json:
        ctx.dump({"events": events, "hermes_events": upstream})
        return EXIT_OK
    for effect, title in (("decide", "The hook may stop it:"), ("observe", "The hook is told, and its answer is not used:")):
        ctx.say(title)
        for row in events:
            if row.get("effect") == effect:
                ctx.say(f"  {row.get('event')}")
                ctx.say(f"      {row.get('doc')}")
    ctx.say("Hermes's events:")
    for row in upstream:
        ctx.say(f"  {row.get('hermes')}: {row.get('event') or 'none here'}" + (f" ({row['note']})" if row.get("note") else ""))
    return EXIT_OK


def cmd_hooks(ns: argparse.Namespace, ctx: Context) -> int:
    """G17 — the owner's event hooks, over the same admin routes as the HUD's Hooks panel
    (agents/core/routers/hooks.py). ``add`` and ``enable`` only queue an approval card;
    ``disable`` and ``remove`` narrow what runs and apply at once."""
    if ns.action == "review":
        from .hook_review import run as review_hooks

        return review_hooks(ns, ctx)
    client = ctx.client()
    action = {"ls": "list", "rm": "remove"}.get(ns.action, ns.action)
    if action == "events":
        return _hook_events(client.get("/api/hooks"), ns, ctx)
    if action in ("list", "doctor"):
        reply = client.get("/api/hooks")
        hooks = reply.get("hooks") if isinstance(reply, dict) else None
        if not isinstance(hooks, list):
            ctx.err.write("unexpected reply from the hub: no list of hooks in it\n")
            return EXIT_FAILED
        if getattr(ns, "json", False):
            ctx.dump(reply)
            return EXIT_OK
        status = reply.get("status") if isinstance(reply.get("status"), dict) else {}
        blockers = status.get("blockers") or []
        ctx.say("hooks can run here" if status.get("ready") else
                "hooks cannot run here: " + ", ".join(str(b) for b in blockers))
        if not hooks:
            ctx.say("no hooks")
        problems = 0
        for hook in hooks:
            if not isinstance(hook, dict):
                continue
            flags = [hook.get("status") or "?"]
            if hook.get("status") == "pending" and hook.get("pending_card") is False:
                flags.append("its files changed after the card was made, so it was not switched on: remove it and add it again")
            if hook.get("guard"):
                flags.append("guard")
            if hook.get("matcher"):
                what = str(hook.get("event") or "").split(".")[0]
                flags.append(f"{ {'command': 'commands', 'message': 'channels'}.get(what, 'tools')}={hook['matcher']}")
            if hook.get("binding_current") is False:
                flags.append("FILES CHANGED since approval: it will not run "
                             f"(`nerva hooks enable {hook.get('id')}` asks to re-approve)")
                problems += 1
            last = hook.get("last_run") if isinstance(hook.get("last_run"), dict) else None
            if last:
                flags.append(f"last run {last.get('outcome')}")
            if hook.get("dropped"):
                flags.append(f"{hook['dropped']} events lost: it is too slow for them")
            ctx.say(f"{hook.get('id')}  {hook.get('event')}  {' · '.join(flags)}")
            ctx.say(f"    {hook.get('command')}")
        if action == "doctor":
            return EXIT_FAILED if problems or blockers else EXIT_OK
        return EXIT_OK
    if action == "add":
        body: dict[str, Any] = {"event": ns.event, "argv": list(ns.argv), "guard": bool(ns.guard)}
        for key, value in (("matcher", ns.matcher), ("timeout_s", ns.timeout), ("name", ns.name),
                           ("replaces", ns.replaces)):
            if value is not None:
                body[key] = value
        reply = client.post("/api/hooks", body)
    elif action == "remove":
        reply = client.request("DELETE", f"/api/hooks/{quote(ns.hook_id, safe='')}")
    elif action == "test":
        body = {"tool": ns.tool}
        if ns.payload_file:
            try:
                with open(ns.payload_file, encoding="utf-8") as fh:
                    tool_input = json.load(fh)
            except (OSError, ValueError) as exc:
                ctx.err.write(f"could not read {ns.payload_file}: {exc}\n")
                return EXIT_USAGE
            if not isinstance(tool_input, dict):
                ctx.err.write("the payload file must hold a JSON object\n")
                return EXIT_USAGE
            body["tool_input"] = tool_input
        reply = client.post(f"/api/hooks/{quote(ns.hook_id, safe='')}/test", body)
    else:
        reply = client.post(f"/api/hooks/{quote(ns.hook_id, safe='')}/{action}")
    reply = reply if isinstance(reply, dict) else {}
    if getattr(ns, "json", False):
        ctx.dump(reply)
        return EXIT_OK
    if action in ("add", "enable"):
        ctx.say(f"approval card {reply.get('task_id')} queued for hook {(reply.get('hook') or {}).get('id')}; "
                "it runs only after you accept it (nerva hooks review)")
    elif action == "test":
        run = reply.get("run") if isinstance(reply.get("run"), dict) else {}
        ctx.say(f"{run.get('outcome')}" + (" · would block" if run.get("blocked") else "")
                + (f" · {run.get('reason')}" if run.get("reason") else "")
                + (f" · {run.get('message')}" if run.get("message") else ""))
    elif action == "remove":
        ctx.say(f"removed {reply.get('removed')}")
    else:
        ctx.say(f"{ns.hook_id} switched off")
    return EXIT_OK


def cmd_moa(ns: argparse.Namespace, ctx: Context) -> int:
    from .moa import run as run_moa

    return run_moa(ns, ctx)


def cmd_sync(ns: argparse.Namespace, ctx: Context) -> int:
    from .sync_cmd import run as run_sync

    return run_sync(ns, ctx)


def cmd_processes(ns: argparse.Namespace, ctx: Context) -> int:
    from .processes_cmd import run as run_processes

    return run_processes(ns, ctx)


def cmd_usage(ns: argparse.Namespace, ctx: Context) -> int:
    from .usage_cmd import run as run_usage

    return run_usage(ns, ctx)


def cmd_insights(ns: argparse.Namespace, ctx: Context) -> int:
    from .insights_cmd import run as run_insights

    return run_insights(ns, ctx)


def cmd_limits(ns: argparse.Namespace, ctx: Context) -> int:
    from .limits_cmd import run as run_limits

    return run_limits(ns, ctx)


def cmd_backends(ns: argparse.Namespace, ctx: Context) -> int:
    from .backends_cmd import run as run_backends

    return run_backends(ns, ctx)


def cmd_monitoring(ns: argparse.Namespace, ctx: Context) -> int:
    from .insights_cmd import run_monitoring

    return run_monitoring(ns, ctx)


def cmd_traces(ns: argparse.Namespace, ctx: Context) -> int:
    from .traces_cmd import run as run_traces

    return run_traces(ns, ctx)


def cmd_browser(ns: argparse.Namespace, ctx: Context) -> int:
    from .browser_cmd import run as run_browser

    return run_browser(ns, ctx)


def cmd_portal(ns: argparse.Namespace, ctx: Context) -> int:
    from .portal import run as run_portal

    return run_portal(ns, ctx)


def cmd_pets(ns: argparse.Namespace, ctx: Context) -> int:
    from .pets import run as run_pets

    return run_pets(ns, ctx)


def cmd_skin(ns: argparse.Namespace, ctx: Context) -> int:
    from .skins import run as run_skin

    return run_skin(ns, ctx)


def cmd_plugins(ns: argparse.Namespace, ctx: Context) -> int:
    return plugins_cmd.run(ns, ctx)


def cmd_import(ns: argparse.Namespace, ctx: Context) -> int:
    from .import_cmd import run as run_import

    return run_import(ns, ctx)


_VERBS: dict[str, Callable[[argparse.Namespace, Context], int]] = {
    "profile": cmd_profile,
    "secrets": cmd_secrets,
    "kanban": cmd_kanban,
    "project": cmd_project,
    "auth": cmd_auth,
    "doctor": cmd_doctor,
    "prompt-size": cmd_prompt_size,
    "extensions": cmd_extensions,
    "plugins": cmd_plugins,
    "status": cmd_status,
    "config": cmd_config,
    "approvals": cmd_approvals,
    "curator": cmd_curator,
    "checkpoints": cmd_checkpoints,
    "backup": cmd_backup,
    "kernel": cmd_kernel,
    "tools": cmd_tools,
    "setup": cmd_setup,
    "inspect": cmd_inspect,
    "logs": cmd_logs,
    "skills": cmd_skills,
    "estop": cmd_estop,
    "lsp": cmd_lsp,
    "update": cmd_update,
    "company": cmd_company,
    "goal": cmd_goal,
    "channels": cmd_channels,
    "pairing": cmd_pairing,
    "hooks": cmd_hooks,
    "processes": cmd_processes,
    "usage": cmd_usage,
    "insights": cmd_insights,
    "limits": cmd_limits,
    "backends": cmd_backends,
    "monitoring": cmd_monitoring,
    "traces": cmd_traces,
    "browser": cmd_browser,
    "memory": cmd_memory,
    "agents": cmd_agents,
    # argparse names the verb as typed, so each alias dispatches too.
    **dict.fromkeys(("journey", *_JOURNEY_ALIASES), cmd_journey),
    "provider": cmd_custom_provider,
    "model": cmd_model,
    "moa": cmd_moa,
    "sync": cmd_sync,
    "pets": cmd_pets,
    "skin": cmd_skin,
    "import": cmd_import,
    "rooms": cmd_rooms,
    "peers": cmd_peers,
    "outside": cmd_outside,
    "portal": cmd_portal,
    "mcp": cmd_mcp,
    "accounts": cmd_accounts,
    "webhook": cmd_webhook,
    "jobs": cmd_jobs,
    "sessions": cmd_sessions,
    "todo": cmd_todo,
    "chat": cmd_chat,
    "acp": cmd_acp,
    "send": cmd_send,
    "desktop": cmd_desktop,
    "support": cmd_support,
    "trial": cmd_trial,
    "service": cmd_service,
    "hub": cmd_hub,
    "uninstall": cmd_uninstall,
    "security": cmd_security,
    "completion": cmd_completion,
}


def _imports_here(ns: argparse.Namespace) -> bool:
    if ns.operation == "transfer-hermes":
        return ns.action in ("apply", "undo") or (ns.action == "repair-project" and bool(ns.confirm))
    return ns.operation == "apply"


def _edits_secrets(ns: argparse.Namespace) -> bool:
    if ns.provider == "list":                # it has no action
        return ns.check                      # a request to a vault is recorded in the profile's egress ledger
    if ns.provider == "move":
        return bool(ns.names or ns.all)
    if ns.provider == "keychain":
        return ns.action in ("on", "off", "recover")
    if ns.action == "sync":
        return ns.provider in ("vault", "openbao")            # the same; the other sources are programs
    return ns.action in ("setup", "token", "disable", "set", "remove", "revoke", "install",
                         "approve-extension", "remove-extension")


#: H203 — the commands that write to a profile's own folder in this process, and when they do.
#: An edit through a hub needs no row: ``HubClient`` announces those itself. ``profile`` takes
#: the name of the profile it changes; ``pets`` and ``backup restore`` write here only when no
#: hub answers and say so there. tests/test_h203_profile_scope.py runs the writing form of every
#: command and compares the folders, so one that is missing here fails there.
_LOCAL_EDITS: dict[str, Callable[[argparse.Namespace], bool]] = {
    "config": _edits_config,
    "secrets": _edits_secrets,
    "skin": lambda ns: ns.operation in ("use", "set", "reset"),
    "browser": lambda ns: ns.action == "attach" and not ns.folder and not ns.cdp,     # its profile folder
    "import": _imports_here,
    "moa": lambda ns: ns.moa_action in ("set", "delete", "activate") and ns.offline,
    "backup": lambda ns: ns.action in ("create", "cancel"),
    "kernel": lambda ns: ns.action == "mark",
    "memory": lambda ns: ns.action == "provider" and (ns.choice is not None or ns.revoke),
    "doctor": lambda ns: ns.ack is not None or ns.fix_acl,
    "update": lambda ns: (ns.action in ("rollback", "apply") and ns.offline and ns.yes)
    or (ns.action == "repair" and not ns.check and not ns.json),
    "hub": lambda ns: ns.action != "status",      # H042: its log, and the request to stop
    "uninstall": lambda ns: ns.purge_data,
    "trial": lambda ns: ns.action in ("record", "return-path", "remove"),
}


def main(argv: list[str] | None = None, *, context: Context | None = None) -> int:
    raw = list(argv) if argv is not None else sys.argv[1:]
    ambient = context.environ if context is not None else os.environ
    ambient_profiles = profile_endpoint.selections(ambient)
    if context is None:
        _apply_profile_early(raw)
        gone = _unusable_profile()
        if gone:
            sys.stderr.write(gone + "\n")
            return EXIT_USAGE
        parser = build_parser()
    else:
        from agents.core.paths import PROFILE_ENV, profile_error

        parse_env = dict(ambient)
        lead_profile = _leading_profile(raw)
        if lead_profile is not None and lead_profile == lead_profile.strip() and not profile_error({PROFILE_ENV: lead_profile}):
            parse_env[PROFILE_ENV] = lead_profile
        tok = _PARSER_ENVIRON.set(parse_env)
        try:
            parser = build_parser()
        finally:
            _PARSER_ENVIRON.reset(tok)
    try:
        ns = parser.parse_args(raw)
    except SystemExit as exc:
        return int(exc.code) if isinstance(exc.code, int) else EXIT_USAGE
    profile = getattr(ns, "profile", None)
    if ns.verb == "profile" and ns.action == "start":
        ns._ambient_profiles = ambient_profiles
    if profile is not None and context is None:
        # Offline verbs resolve the data root from this process's environment.
        os.environ.update({"JARVIS_PROFILE": profile})
    ctx = context or Context(environ=os.environ)
    if profile is not None and context is not None:
        ctx = replace(ctx, environ={**ctx.environ, "JARVIS_PROFILE": profile}, _client=None)
    verb_at = _verb_index(raw) + 1
    if ns.verb == "kanban":
        ns._kanban_argv = raw[verb_at:]
    elif ns.verb == "project":
        ns._project_argv = raw[verb_at:]
    try:
        if _LOCAL_EDITS.get(ns.verb, lambda ns: False)(ns):
            ctx.say_profile()
        handler = _VERBS.get(ns.verb)
        if handler is None and getattr(ns, "_extension_command", None):
            handler = cmd_extension_command
        if handler is None:
            ctx.err.write(f"unknown verb: {ns.verb}\n")
            return EXIT_USAGE
        return handler(ns, ctx)
    except HubUnavailable as exc:
        ctx.err.write(
            f"{exc.reason}. Start the hub (`nerva hub start`, or python serve.py) or point NERVA_HUB_URL at it "
            f"(now {exc.url}).\n"
        )
        return EXIT_NO_HUB
    except HubError as exc:
        if exc.status in (401, 403):
            ctx.err.write(f"{exc.reason}. {_auth_hint(ctx.client(), exc.reason)}\n")
            return EXIT_AUTH
        ctx.err.write(f"{exc}\n")
        return EXIT_FAILED
    except argparse.ArgumentTypeError as exc:
        ctx.err.write(f"{exc}\n")
        return EXIT_USAGE
    except KeyboardInterrupt:
        # Ctrl-C already exited 130 — but through an uncaught traceback, which in a
        # one-shot pipeline is indistinguishable from a crash and can spill a partial
        # answer. One line, nothing on stdout, the same code a shell would report.
        ctx.err.write("interrupted\n")
        return EXIT_INTERRUPTED


if __name__ == "__main__":  # pragma: no cover - exercised as a subprocess in tests
    # Without this, `python -m agents.cli.nerva <verb>` imports the module, runs
    # nothing and exits 0 — silently, for every verb. There is no console script
    # in pyproject.toml either, so this is the only way the command tree H001
    # promises can actually be invoked outside a test that calls main() in-process.
    raise SystemExit(main())
