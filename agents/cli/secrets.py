"""Owner CLI for external secret sources: Bitwarden, 1Password, a KV vault over HTTP and
the password manager on this machine (docs/SECRET_SOURCES.md).

Command shapes adapted from Hermes hermes_cli/{secrets_cli,
onepassword_secrets_cli}.py at 59b2aeef6c7a (MIT). Nerva stores bootstrap
tokens in SecretStore and never exports resolved values to process environment.
"""

from __future__ import annotations

import argparse
import getpass
import re
import subprocess  # nosec B404 - fixed helper argv, no shell; credentials use a narrow child environment
import sys
import time
from datetime import datetime
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from agents.core.secrets import SecretStore
    from agents.core.security.secret_sources import ExternalSecretSources

_REGIONS = {"us": "", "eu": "https://vault.bitwarden.eu"}


def __getattr__(name: str):
    """Keep the existing injectable source class without loading it for CLI help."""
    if name == "ExternalSecretSources":
        from agents.core.security.secret_sources import ExternalSecretSources

        return ExternalSecretSources
    if name in ("SecretStore", "SecretStoreError"):
        # Lazy (H574 review): `nerva` builds its parser before running a verb, and an
        # import here would fix the secret store's path before `-p NAME` applies.
        from agents.core import secrets

        return getattr(secrets, name)
    raise AttributeError(name)


def _default_store() -> SecretStore:
    """The active profile's secret store, its path resolved now — never the path
    ``agents.core.secrets`` fixed when it was first imported (H574 review: a ``-p NAME``
    applied after that import wrote the profile's tokens into the default profile)."""
    from agents.core.paths import data_path
    from agents.core.secrets import SecretStore as real

    store_type = globals().get("SecretStore", real)
    if store_type is not real:
        return store_type()   # an injected store (tests)
    return real(data_path("security", "secrets.enc"))


def register_parser(subparsers) -> None:
    parent = subparsers.add_parser("secrets", help="manage external password-manager sources")
    providers = parent.add_subparsers(dest="provider", required=True)
    for provider, aliases, help_text in (
        ("bitwarden", ("bw",), "Bitwarden Secrets Manager as a secret source"),
        ("onepassword", ("op", "1password"), "1Password service account as a secret source"),
    ):
        p = providers.add_parser(provider, aliases=list(aliases), help=help_text)
        verbs = p.add_subparsers(dest="action", required=True)
        setup = verbs.add_parser("setup", help="configure and enable this source")
        setup.add_argument("--binary-path", default="", help="existing helper executable")
        if provider == "bitwarden":
            setup.add_argument("--project-id", required=True)
            setup.add_argument("--region", choices=("us", "eu", "self-hosted"), default="us")
            setup.add_argument("--server-url", default="", help="HTTPS URL for self-hosted region")
            setup.add_argument("--hub-keys", action="store_true",
                               help="also use provider and bot keys found in the project, where nothing else sets them")
        else:
            setup.add_argument("--account", default="")
        verbs.add_parser("status", help="local configuration and helper availability")
        token = verbs.add_parser("token", help="store or rotate an encrypted bootstrap token")
        token.add_argument("--token-stdin", action="store_true", help="read one line from stdin")
        token.add_argument("--no-verify", action="store_true", help="store without a live identity probe")
        sync = verbs.add_parser("sync", help="fetch now and show resolved names only")
        sync.add_argument("--fresh", action="store_true", help="skip the in-memory cache")
        verbs.add_parser("disable", help="disable source without removing references or token")
        if provider == "bitwarden":
            verbs.add_parser("install", help="explicitly install pinned bws helper")
        else:
            mapping = verbs.add_parser("set", help="map ENV_VAR to an op:// reference")
            mapping.add_argument("env_var")
            mapping.add_argument("reference")
            _reference_verbs(verbs, mapping)
    _register_vault(providers)
    _register_command(providers)
    listing = providers.add_parser("list", help="show where each key comes from, and what else also holds it")
    listing.add_argument("--check", action="store_true", help="ask every source now")
    from .secrets_keychain import register

    register(providers)


def _reference_verbs(verbs, mapping) -> None:
    mapping.add_argument("--expires", default="", metavar="WHEN",
                         help="refuse the reference after this moment: 30d, 12h or 2027-01-31T09:00")
    revoke = verbs.add_parser("revoke", help="refuse this ENV_VAR from now on, wherever else it may be stored")
    revoke.add_argument("env_var")
    remove = verbs.add_parser("remove", help="remove an ENV_VAR reference mapping; other places may supply it again")
    remove.add_argument("env_var")


def _register_vault(providers) -> None:
    p = providers.add_parser("vault", aliases=["openbao"], help="KV version 2 vault over HTTP as a secret source")
    verbs = p.add_subparsers(dest="action", required=True)
    setup = verbs.add_parser("setup", help="configure and enable this source")
    setup.add_argument("--address", required=True, help="https://host[:port]; http only for this machine")
    setup.add_argument("--namespace", default="")
    setup.add_argument("--lease-seconds", type=int, default=300, help="how long a key is used before it is asked for again")
    verbs.add_parser("status", help="local configuration")
    token = verbs.add_parser("token", help="store or rotate the encrypted vault token")
    token.add_argument("--token-stdin", action="store_true", help="read one line from stdin")
    mapping = verbs.add_parser("set", help="map ENV_VAR to a vault field")
    mapping.add_argument("env_var")
    mapping.add_argument("reference", help="mount/path#field")
    _reference_verbs(verbs, mapping)
    verbs.add_parser("sync", help="ask now and show resolved names only")
    verbs.add_parser("disable", help="disable source without removing references or token")


def _register_command(providers) -> None:
    p = providers.add_parser("command", aliases=["cmd"], help="the password manager on this machine as a secret source")
    verbs = p.add_subparsers(dest="action", required=True)
    setup = verbs.add_parser("setup", help="enable this source")
    setup.add_argument("--adapter", default="", help="pin the program of this adapter")
    setup.add_argument("--program-path", default="", help="absolute path of the adapter's program")
    setup.add_argument("--lease-seconds", type=int, default=300, help="how long a key is used before it is asked for again")
    verbs.add_parser("status", help="local configuration and program availability")
    verbs.add_parser("adapters", help="the password managers this source can ask, and their parameters")
    token = verbs.add_parser("token", help="store or rotate an adapter's encrypted unlock value")
    token.add_argument("--adapter", required=True)
    token.add_argument("--token-stdin", action="store_true", help="read one line from stdin")
    mapping = verbs.add_parser("set", help="map ENV_VAR to an entry")
    mapping.add_argument("env_var")
    mapping.add_argument("--adapter", required=True)
    mapping.add_argument("--param", action="append", default=[], metavar="NAME=VALUE")
    _reference_verbs(verbs, mapping)
    verbs.add_parser("sync", help="ask now and show resolved names only")
    verbs.add_parser("disable", help="disable source without removing references or tokens")
    check = verbs.add_parser("check-extension", help="show what an adapter description would run; approves nothing")
    approve = verbs.add_parser("approve-extension", help="approve an adapter description for one exact program")
    approve.add_argument("--digest", required=True, help="the digest check-extension showed")
    for verb in (check, approve):
        verb.add_argument("file")
        verb.add_argument("--program-path", required=True, help="absolute path of the program")
    drop = verbs.add_parser("remove-extension", help="withdraw an approval; its references are refused")
    drop.add_argument("adapter")


def cmd_secrets(ns: argparse.Namespace, ctx, *, store: SecretStore | None = None,
                sources: ExternalSecretSources | None = None) -> int:
    """Offline command handler. Root wires this to the main CLI dispatch table."""
    if ns.provider in ("keychain", "move"):
        from .secrets_keychain import run

        return run(ns, ctx)
    from agents.core.secrets import SecretStoreError
    from agents.core.security.secret_sources import onepassword
    from agents.core.security.secret_sources.base import executable, valid_env_name
    from agents.core.security.secret_sources.registry import MAPPING_REFUSED, mapping_refused

    source_type = globals().get("ExternalSecretSources")
    if source_type is None:
        from agents.core.security.secret_sources import ExternalSecretSources as source_type

    out, err = ctx.out, ctx.err
    if ns.provider == "list" or ns.provider in _MAPPED_ALIASES or getattr(ns, "action", "") == "revoke":
        try:
            source = sources or source_type(store or _default_store())
            if ns.provider == "list":
                return _list(ns, ctx, source)
            provider = _MAPPED_ALIASES.get(ns.provider, "onepassword")
            return _mapped(ns, ctx, source, provider)
        except ValueError as exc:            # our own wording: it names a parameter, never a value
            err.write(f"not changed: {exc}\n")
            return 2
        except SecretStoreError as exc:
            err.write(f"secret source command failed: {type(exc).__name__}\n")
            return 1
        except (OSError, RuntimeError) as exc:
            err.write(f"secret source command unavailable: {type(exc).__name__}\n")
            return 1
    provider = "bitwarden" if ns.provider in ("bitwarden", "bw") else "onepassword"
    try:
        source = sources or source_type(store or _default_store())
        cfg = source.configuration(provider)
        action = ns.action
        if action == "status":
            binary = executable(str(cfg.get("binary_path") or ""), "bws" if provider == "bitwarden" else "op")
            out.write(f"{provider}: {'enabled' if cfg.get('enabled') else 'disabled'}\n")
            out.write(f"token: {'stored' if source.token_present(provider) else 'absent'}\n")
            out.write(f"helper: {'available' if binary else 'missing'}\n")
            if provider == "bitwarden":
                out.write(f"project: {cfg.get('project_id') or '(unset)'}\n")
                out.write(f"region: {cfg.get('server_url') or 'US default'}\n")
            else:
                out.write(f"references: {len(cfg.get('env') or {})}\n")
                for name in sorted(cfg.get("env") or {}):
                    out.write(f"  {name}\n")
            return 0
        if action == "setup":
            binary = executable(ns.binary_path.strip(), "bws" if provider == "bitwarden" else "op")
            if binary is None:
                err.write("secret-manager helper is missing; install it before setup\n")
                return 1
            if provider == "bitwarden":
                region = ns.region
                if region == "self-hosted" and not ns.server_url:
                    err.write("self-hosted region requires --server-url\n")
                    return 2
                if region != "self-hosted" and ns.server_url:
                    err.write("--server-url requires --region self-hosted\n")
                    return 2
                cfg.update(enabled=True, project_id=ns.project_id.strip(),
                           server_url=ns.server_url.strip() if region == "self-hosted" else _REGIONS[region],
                           binary_path=ns.binary_path.strip() or binary, cache_ttl_seconds=60,
                           hub_keys=bool(getattr(ns, "hub_keys", False)))
                if not cfg["project_id"]:
                    err.write("project ID is required\n")
                    return 2
            else:
                cfg.update(enabled=True, account=ns.account.strip(), binary_path=ns.binary_path.strip() or binary,
                           env=cfg.get("env") or {}, cache_ttl_seconds=60)
            source.configure(provider, cfg)
            out.write(f"{provider} enabled; use token to store a bootstrap credential\n")
            return 0
        if action == "token":
            if ns.token_stdin:
                token = ctx.inp.readline().rstrip("\r\n")
            elif sys.stdin.isatty():
                token = getpass.getpass(f"{provider} token: ")
            else:
                err.write("token requires an owner TTY or --token-stdin\n")
                return 2
            if not token:
                err.write("empty token\n")
                return 2
            if _is_a_name(token, err):
                return 2
            if not ns.no_verify and not _verify_token(source, provider, cfg, token):
                err.write("token verification failed; previous token preserved\n")
                return 1
            source.set_token(provider, token)
            out.write("encrypted token stored\n")
            return 0
        if action == "disable":
            cfg["enabled"] = False
            source.configure(provider, cfg)
            out.write(f"{provider} disabled\n")
            return 0
        if action == "set" and provider == "onepassword":
            if not valid_env_name(ns.env_var) or not onepassword.valid_reference(ns.reference):
                err.write("expected ENV_VAR and op://vault/item/field reference\n")
                return 2
            if ns.env_var not in (cfg.get("env") or {}) and mapping_refused(ns.env_var):
                err.write(f"not changed: {MAPPING_REFUSED.format(name=ns.env_var)}\n")
                return 2
            try:
                ends = _expiry(ns.expires)
            except ValueError as exc:
                err.write(f"not changed: {exc}\n")
                return 2
            _bind(cfg, ns.env_var, ns.reference.strip(), ends)
            source.configure(provider, cfg)
            out.write(f"{ns.env_var} mapped\n")
            _handle_note(out, ns.env_var)
            return 0
        if action == "remove" and provider == "onepassword":
            refs = dict(cfg.get("env") or {})
            if ns.env_var not in refs:
                err.write("reference not found\n")
                return 1
            _unbind(cfg, ns.env_var)
            source.configure(provider, cfg)
            out.write(f"{ns.env_var} unmapped\n")
            return 0
        if action == "sync":
            if ns.fresh:
                source.clear_cache()
            result = source.fetch_report(provider)
            if result.error:
                err.write(f"{provider} sync failed ({result.error_kind or 'unavailable'})\n")
                return 1
            for name in sorted(result.secrets):
                out.write(f"{name}\n")
            out.write(f"resolved: {len(result.secrets)}\n")
            return 0
        if action == "install" and provider == "bitwarden":
            from agents.core.security.secret_sources.install import install_bws
            binary = install_bws()
            out.write(f"bws installed: {binary}\n")
            return 0
        return 2
    except (ValueError, SecretStoreError) as exc:
        err.write(f"secret source command failed: {type(exc).__name__}\n")
        return 1
    except (OSError, RuntimeError) as exc:
        err.write(f"secret source command unavailable: {type(exc).__name__}\n")
        return 1


_MAPPED_ALIASES = {"vault": "vault", "openbao": "vault", "command": "command", "cmd": "command"}
_STATE_WORDS = {
    "ok": "in use", "on_use": "read when an approved action uses it", "pending": "not checked",
    "missing": "refused: the source has no such value", "expired": "refused: expired",
    "revoked": "refused: revoked", "auth_failed": "refused: the source did not accept the token, or is locked",
    "refused": "refused", "ref_invalid": "refused: the reference is not valid",
    "not_configured": "refused: no token is stored for the source", "binary_missing": "refused: the program is missing",
    "network": "refused: the source cannot be reached", "timeout": "refused: the source did not answer in time",
    "internal": "refused: the source gave no usable answer",
    "ended": "refused: the same key was ended at another name's source",
}


def _expiry(text: str) -> float | None:
    """The wall-clock end of a reference: ``30d``, ``12h``, or an ISO date (local time)."""
    text = text.strip()
    if not text:
        return None
    match = re.fullmatch(r"([1-9][0-9]{0,4})([dh])", text)
    if match:
        return time.time() + int(match[1]) * (86400 if match[2] == "d" else 3600)
    try:
        ends = datetime.fromisoformat(text).timestamp()
    except (ValueError, OverflowError, OSError):
        raise ValueError("--expires takes 30d, 12h or a date such as 2027-01-31T09:00") from None
    if ends <= time.time():
        raise ValueError("--expires must be in the future")
    return ends


def _bind(cfg: dict, name: str, reference, ends: float | None) -> None:
    """Point *name* at *reference*: a new binding, so an earlier revocation or end date of
    the name is over."""
    cfg["env"] = {**(cfg.get("env") or {}), name: reference}
    notes = {key: value for key, value in (cfg.get("references") or {}).items() if key != name}
    if ends is not None:
        notes[name] = {"expires_at": ends}
    cfg["references"] = notes


def _unbind(cfg: dict, name: str) -> None:
    cfg["env"] = {key: value for key, value in (cfg.get("env") or {}).items() if key != name}
    cfg["references"] = {key: value for key, value in (cfg.get("references") or {}).items() if key != name}


def _handle_note(out, name: str) -> None:
    """Say so when a mapping does not reach the hub's own code: the name is not a provider or
    channel key, so only an approved action's ``{{secret:NAME}}`` is answered by the source."""
    from agents.core.security.secret_sources.leases import READ_BY_LIBRARIES, leasable_names

    if name in READ_BY_LIBRARIES:
        out.write(f"note: {READ_BY_LIBRARIES[name]} reads {name} from .env or the environment, not from here\n")
    if name not in leasable_names():
        out.write(f"note: approved actions use this as {{{{secret:{name}}}}}; any other part of Nerva "
                  f"that reads {name} takes it from .env or the environment, not from here\n")


def _list(ns: argparse.Namespace, ctx, source: ExternalSecretSources) -> int:
    from agents.core.env_provenance import load_hub_env
    from agents.core.security.secret_sources.leases import CredentialLeases

    load_hub_env()                           # so a copy in .env is seen
    view = CredentialLeases(sources=source)
    if ns.check:
        view.refresh()
        view.check_handles()
    rows = view.describe()
    for row in rows:
        words = (f"not used while {row['replaced_by']} comes from its source" if row["replaced_by"]
                 else _STATE_WORDS.get(row["state"], row["state"]))
        ctx.out.write(f"{row['name']}: {row['source']}, {words}\n")
        unused = [place for place in row["conflicts"] if place not in row["still_read"]]
        if unused:
            ctx.out.write(f"  also in {', '.join(unused)}; not used\n")
        for place in row["still_read"]:
            ctx.out.write(f"  also in {place}; " + (
                f"{row['library']} uses that one\n" if place == "env" and row["library"]
                else "approved actions use that one\n" if row["kind"] == "key"
                else f"an approved action does not use it, any other part of Nerva that reads {row['name']} does\n"))
    if not rows:
        ctx.out.write("no provider or bot key is set\n")
    refused = [row for row in rows if row["state"] not in ("ok", "on_use", "pending", "replaced")]
    return 1 if ns.check and refused else 0


def _is_a_name(token: str, err) -> bool:
    """H272 — refused before the source is asked anything: it would be sent the name."""
    from agents.core.env_config import names_secret
    from agents.core.secret_refs import HOLDS_THE_VALUE

    if not names_secret(token):
        return False
    err.write(f"not stored: {HOLDS_THE_VALUE}\n")
    return True


def _read_token(ns: argparse.Namespace, ctx, label: str) -> str | None:
    if ns.token_stdin:
        return ctx.inp.readline().rstrip("\r\n")
    if sys.stdin.isatty():
        return getpass.getpass(f"{label} token: ")
    ctx.err.write("token requires an owner TTY or --token-stdin\n")
    return None


def _mapped(ns: argparse.Namespace, ctx, source: ExternalSecretSources, provider: str) -> int:
    """The verbs of the sources that map one name to one reference."""
    from agents.core.security.secret_sources import command
    from agents.core.security.secret_sources.base import valid_env_name

    out, err, action = ctx.out, ctx.err, ns.action
    cfg = source.configuration(provider)
    name = getattr(ns, "env_var", "")
    if name and not valid_env_name(name):
        raise ValueError("expected an ENV_VAR name")
    if action == "setup":
        if not 5 <= ns.lease_seconds <= 900:
            raise ValueError("--lease-seconds must be between 5 and 900")
        cfg.update(enabled=True, lease_seconds=ns.lease_seconds, env=cfg.get("env") or {})
        if provider == "vault":
            cfg.update(address=ns.address.strip().rstrip("/"), namespace=ns.namespace.strip())
        elif ns.adapter or ns.program_path:
            adapter = command.ADAPTERS.get(ns.adapter)
            if adapter is None or command.find_program(adapter, ns.program_path) is None:
                raise ValueError("--adapter and --program-path must name a built-in adapter and its own program")
            cfg["programs"] = {**(cfg.get("programs") or {}), adapter.id: ns.program_path}
        source.configure(provider, cfg)
        out.write(f"{provider} enabled\n")
        return 0
    if action == "status":
        out.write(f"{provider}: {'enabled' if cfg.get('enabled') else 'disabled'}\n")
        if provider == "vault":
            out.write(f"address: {cfg.get('address') or '(unset)'}\n")
            out.write(f"token: {'stored' if source.token_present(provider) else 'absent'}\n")
        else:
            _adapters(out, cfg, source, all_of_them=False)
        out.write(f"references: {len(cfg.get('env') or {})}\n")
        for key in sorted(cfg.get("env") or {}):
            state, left = source.reference_state(provider, key)
            note = f" ({state})" if state else f" (ends in {int(left // 3600)} h)" if left is not None else ""
            out.write(f"  {key}{note}\n")
        return 0
    if action == "adapters":
        _adapters(out, cfg, source, all_of_them=True)
        return 0
    if action == "token":
        label = provider if provider == "vault" else ns.adapter
        if provider == "command" and _adapter(cfg, ns.adapter).token is None:
            raise ValueError(f"{ns.adapter} takes no stored token")
        token = _read_token(ns, ctx, label)
        if not token:
            err.write("empty token\n")
            return 2
        if _is_a_name(token, err):
            return 2
        source.set_token(provider, token, adapter="" if provider == "vault" else ns.adapter)
        out.write("encrypted token stored\n")
        return 0
    if action == "set":
        if provider == "vault":
            reference = ns.reference.strip()
        else:
            pairs = [part.partition("=") for part in ns.param]
            if any(not key or not sign for key, sign, _value in pairs):
                raise ValueError("--param takes NAME=VALUE")
            reference = {"adapter": ns.adapter, "params": {key: value for key, _sign, value in pairs}}
            command.fill(_adapter(cfg, ns.adapter), reference["params"])
            cfg.setdefault("enabled", True)
        _bind(cfg, name, reference, _expiry(ns.expires))
        source.configure(provider, cfg)
        out.write(f"{name} mapped\n")
        _handle_note(out, name)
        first = (source.claimants(name) or [provider])[0]
        if first != provider:
            out.write(f"note: {first} also maps {name} and is asked instead\n")
        elif not cfg.get("enabled"):
            out.write(f"note: {provider} is not enabled; run setup\n")
        return 0
    if action in ("revoke", "remove"):
        if name not in (cfg.get("env") or {}):
            err.write("reference not found\n")
            return 1
        if action == "remove":
            _unbind(cfg, name)
        else:
            cfg["references"] = {**(cfg.get("references") or {}), name: {"revoked": True}}
        source.configure(provider, cfg)
        out.write(f"{name} {'unmapped' if action == 'remove' else 'revoked'}\n")
        return 0
    if action == "disable":
        cfg["enabled"] = False
        source.configure(provider, cfg)
        out.write(f"{provider} disabled\n")
        return 0
    if action == "sync":
        result = source.fetch_report(provider)
        if result.error:
            err.write(f"{provider} sync failed ({result.error_kind or 'unavailable'})\n")
            return 1
        for key in sorted(result.secrets):
            out.write(f"{key}\n")
        for key in sorted(result.name_errors):
            err.write(f"{key}: {_STATE_WORDS.get(str(result.name_errors[key]), 'refused')}\n")
        out.write(f"resolved: {len(result.secrets)}\n")
        return 1 if result.name_errors else 0
    if action == "remove-extension":
        rows = dict(cfg.get("extensions") or {})
        if rows.pop(ns.adapter, None) is None:
            err.write("no such approved adapter\n")
            return 1
        cfg["extensions"] = rows
        source.configure(provider, cfg)
        out.write(f"{ns.adapter} is no longer approved\n")
        return 0
    return _extension(ns, ctx, source, cfg)


def _adapter(cfg: dict, ident: str):
    from agents.core.security.secret_sources import command

    try:
        return command.adapter_for(cfg, ident)[0]
    except KeyError:
        raise ValueError(f"there is no adapter {ident!r}; run nerva secrets command adapters") from None
    except (TypeError, OSError):
        raise ValueError(f"{ident!r} or its program changed since it was approved; approve it again") from None


def _adapters(out, cfg: dict, source: ExternalSecretSources, *, all_of_them: bool) -> None:
    from agents.core.security.secret_sources import command

    used = {ref.get("adapter") for ref in (cfg.get("env") or {}).values() if isinstance(ref, dict)}
    for ident in [*command.ADAPTERS, *sorted(cfg.get("extensions") or {})]:
        if not all_of_them and ident not in used:
            continue
        try:
            adapter, path = command.adapter_for(cfg, ident)
            state = "available" if command.find_program(adapter, path) else "program missing"
        except (KeyError, TypeError, ValueError, OSError):
            out.write(f"{ident}: refused, it changed since it was approved\n")
            continue
        out.write(f"{ident}: {adapter.label}; {state}\n")
        for name, choices in adapter.params.items():
            default = f", {adapter.defaults[name]} when left out" if name in adapter.defaults else ""
            out.write(f"  {name}{' = ' + ' | '.join(choices) if choices else ''}{default}\n")
        if adapter.token:
            out.write(f"  token: {'stored' if source.token_present('command', adapter=ident) else 'absent'}\n")


def _extension(ns: argparse.Namespace, ctx, source: ExternalSecretSources, cfg: dict) -> int:
    """Show, or approve, the one thing an adapter description lets the hub run."""
    from agents.core.security.secret_sources import command

    description = command.load_extension(ns.file)
    adapter = command.parse_extension(description)
    if command.find_program(adapter, ns.program_path) is None:
        raise ValueError("--program-path must be the adapter's own program, by absolute path")
    digest = command.approval_digest(description, ns.program_path, command.program_digest(ns.program_path))
    if ns.action == "check-extension":
        accepted = "".join(f"{{{name}}}: {' | '.join(choices) or 'an entry name, given with set --param'}\n"
                           for name, choices in adapter.params.items())
        if adapter.not_programs:
            accepted += f"called like a program, taken as plain words: {' | '.join(adapter.not_programs)}\n"
        ctx.out.write(f"{adapter.id}: {adapter.label}\nruns: {' '.join([ns.program_path, *adapter.argv])}\n{accepted}"
                      f"token variable: {adapter.token or 'none'}\ndigest: {digest}\n"
                      "nothing is approved; approve-extension --digest takes this digest\n")
        return 0
    if ns.digest.strip().lower() != digest:
        ctx.err.write("not approved: the description or the program is not the one that was checked\n")
        return 1
    cfg["extensions"] = {**(cfg.get("extensions") or {}), adapter.id: {
        "description": description, "program_path": ns.program_path, "approved": digest}}
    cfg.setdefault("enabled", True)
    source.configure("command", cfg)
    ctx.out.write(f"{adapter.id} approved for {ns.program_path}\n")
    return 0


def _verify_token(source: ExternalSecretSources, provider: str, cfg: dict, token: str) -> bool:
    """Probe candidate in an isolated child; a failed rotation leaves store intact."""
    from agents.core.security.secret_sources.base import executable, run_helper

    binary = executable(str(cfg.get("binary_path") or ""), "bws" if provider == "bitwarden" else "op")
    if not binary:
        return False
    if provider == "bitwarden":
        argv = [binary, "project", "list", "--output", "json"]
        env_name = "BWS_ACCESS_TOKEN"
    else:
        argv = [binary, "whoami"]
        if cfg.get("account"):
            argv.extend(("--account", str(cfg["account"])))
        env_name = "OP_SERVICE_ACCOUNT_TOKEN"
    try:
        proc = run_helper(source.runner, argv, credential=token, credential_name=env_name,
                          timeout=cfg.get("timeout_seconds", 10),
                          extra_env={"BWS_SERVER_URL": str(cfg["server_url"])}
                          if provider == "bitwarden" and cfg.get("server_url") else None)
        return proc.returncode == 0
    except (OSError, ValueError, TypeError, subprocess.TimeoutExpired):
        return False
