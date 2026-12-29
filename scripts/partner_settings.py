#!/usr/bin/env python3
"""The installer's partner step: the stricter settings of a design-partner install (GAP-0).

``scripts/bootstrap.py --partner`` runs this with the new environment's interpreter once the
packages are installed. It loads the ``.env`` files as the hub does, asks at the terminal which
agent may use which plugin that sends something out, and leaves an install with:

* ``product.posture`` = ``design_partner`` and ``security.guardrails_mode`` at least ``REDACT``
  in the settings store. The hardened mode changes only the guardrails *default*, and a
  settings store holds that default as a value from its first start on, so it is written here;
* ``NERVA_HARDENED=1``, ``NERVA_AUDIT_KEY`` and ``NERVA_PLUGIN_GRANTS`` in the ``.env`` file this
  hub reads. The hub refuses to start hardened without the audit key, so the three lines go in
  with one write: there is no moment in which only one of them is there.

Then it checks the result: a check that fails is said, and what was written stays. Every other
reason to refuse that can be known beforehand comes before the first write. The question goes to
stderr and stdout has one JSON line; the audit key made here goes into the file and is in neither.
A second run finds everything in place and writes nothing.
"""

from __future__ import annotations

import argparse
import difflib
import json
import os
import secrets
import sys
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

_ROOT = str(Path(__file__).resolve().parent.parent)
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

HARDENED, AUDIT_KEY, GRANTS = "JARVIS_HARDENED", "JARVIS_AUDIT_KEY", "JARVIS_PLUGIN_GRANTS"
#: The guardrails modes that are at least as strict as the hardened default.
_STRICT_GUARDRAILS = ("REDACT", "BLOCK")


class PartnerRefused(Exception):
    """The settings were not applied; ``reason`` is for programs, ``detail`` says what to do."""

    def __init__(self, reason: str, detail: str) -> None:
        super().__init__(f"{reason}: {detail}")
        self.reason, self.detail = reason, detail


# ── which agent may use which plugin ─────────────────────────────────────────────

def held_back() -> dict[str, str]:
    """``{plugin id: what it does}`` of the plugins the hardened mode closes to every agent that
    is not named for it: they send something to a third party and serve all agents otherwise."""
    from agents.core.plugin_gate import BUILTIN_PLUGINS, DataScope

    return {name: manifest.description for name, manifest in BUILTIN_PLUGINS.items()
            if manifest.data_scope == DataScope.TRANSMITTED and "all" in manifest.agents_served}


def agents() -> tuple[list[str], list[str]]:
    """``(agents that can be given a plugin, agents that stay on this computer)``."""
    from agents.core.config import JarvisConfig
    from agents.core.llm.hybrid_router import LOCAL_ONLY_AGENTS

    active = [row for row in JarvisConfig().agents.values() if row.status == "active"]
    local = {row.id for row in active if row.id in LOCAL_ONLY_AGENTS or row.llm_policy == "local"}
    return [row.id for row in active if row.id not in local], sorted(local)


def _unknown(kind: str, name: str, known) -> PartnerRefused:
    close = difflib.get_close_matches(name.lower(), list(known), n=1)
    hint = f" Did you mean {close[0]}?" if close else ""
    return PartnerRefused(f"unknown_{kind}", f"{name[:64]!r} is not {'an agent' if kind == 'agent' else 'a plugin'} "
                          f"that can be named here.{hint} There are: {', '.join(known)}")


def check_agent(name: str) -> str:
    """*name* as an agent that can be given a plugin, or :class:`PartnerRefused`."""
    free, local = agents()
    wanted = name.strip().lower()
    if wanted in local:
        raise PartnerRefused("local_agent", f"{wanted} works on this computer only, and these plugins send "
                             "something out of it. Name another agent")
    if wanted not in free:
        raise _unknown("agent", name.strip(), free)
    return wanted


def check_plugins(text: str) -> list[str]:
    """Plugins written as ids or as their numbers in :func:`held_back`, spaces or commas between."""
    known = list(held_back())
    found = []
    for word in text.replace(",", " ").split():
        number = int(word) if word.isdecimal() and len(word) < 4 else 0
        name = known[number - 1] if 0 < number <= len(known) else word.lower()
        if name not in known:
            raise _unknown("plugin", word, known)
        found.append(name)
    return found


def parse_grants(text: str) -> list[tuple[str, str]]:
    """``plugin:agent,plugin:agent`` as pairs; ``none`` or nothing is no pair at all."""
    if text.strip().lower() in ("", "none"):
        return []
    pairs = set()
    for entry in filter(None, (part.strip() for part in text.split(","))):
        plugin, colon, agent = entry.partition(":")
        if not colon:
            raise PartnerRefused("grant_unreadable", f"{entry[:64]!r} is not a pair such as social_x:veronica; "
                                 "put a comma between two pairs, or write none")
        name = plugin.strip()
        if name.lower() not in held_back():                 # a number means nothing outside the question
            raise _unknown("plugin", name, list(held_back()))
        pairs.add((name.lower(), check_agent(agent)))
    return sorted(pairs)


# ── what is there now ────────────────────────────────────────────────────────────

def _without(environ: Mapping[str, str], names) -> dict[str, str]:
    from agents.core import env_alias

    return {key: value for key, value in environ.items() if env_alias.canonical(key) not in names}


def _shown(name: str) -> str:
    from agents.core.owner_config import shown_name

    return shown_name(name)


def _env_file(environ: Mapping[str, str]) -> tuple[str, Path]:
    """The ``.env`` file the three lines go into: the first one that has one of them already
    (it wins over the others), else the last one, which is the owner's own."""
    from agents.core import env_provenance as ep
    from agents.core.env_config import other_spelling

    if ep.dotenv_disabled(ep.values_after_files(environ)):
        raise PartnerRefused("env_files_off", "PYTHON_DOTENV_DISABLED is set, so Nerva reads no .env file and the "
                             "settings would have no effect. Take it out and run this again")
    unread = ep.unread_env_files(environ)
    if unread:
        raise PartnerRefused("env_file", f"{' and '.join(unread.values())} is a link, a named pipe or not readable, "
                             "so what it sets is not known here. Make it a plain file and run this again")
    files = ep.hub_env_files(environ)
    ours = {spelled for name in (HARDENED, AUDIT_KEY, GRANTS) for spelled in (name, other_spelling(name)) if spelled}
    _layer, label, path = next((row for row in files if ours & set(ep.env_file_keys(row[2]))), files[-1])
    return label, path


def _signed_audit_row(path: Path) -> tuple[bytes, str] | None:
    """``(what was signed, its hash)`` of the audit log's newest row; None when it has no key."""
    from agents.core.workspace.db import connect_read_only

    if not path.is_file():
        return None
    conn = connect_read_only(path)
    try:
        if not conn.execute("SELECT 1 FROM pragma_table_info('security_events') WHERE name='hash_algo'").fetchone():
            return None
        row = conn.execute("SELECT prev_hash, timestamp, event_type, findings_json, content_preview, action_taken, "
                           "row_hash, hash_algo FROM security_events ORDER BY id DESC LIMIT 1").fetchone()
    finally:
        conn.close()
    if row is None or row["hash_algo"] != "hmac-sha256":
        return None
    return "|".join(map(str, tuple(row)[:6])).encode("utf-8"), row["row_hash"]


def _key_already_signing() -> str | None:
    """The key that signed the records in this data folder when no ``NERVA_AUDIT_KEY`` was set:
    the hub made one itself. A new key would make those records read as tampered with, so this
    one becomes the audit key. None when nothing was signed yet. Refused when the newest records
    were signed with a key that is not here, such as one that only the hub's service is given."""
    from agents.core.paths import data_path
    from agents.core.security.anchor import IntentLog, sign_with_key, signing_key_paths
    from agents.core.workspace import audit as workspace_audit
    from agents.core.workspace import db as workspace_db

    found: dict[str, str] = {}
    elsewhere: list[str] = []
    log = data_path("security", "intent_log.json")
    try:
        signed = log.is_file() and b"{" in log.read_bytes()
        for path in signing_key_paths(log, os.environ) if signed else ():
            if path.is_file():
                found.setdefault(path.read_text(encoding="utf-8").strip(), "the record of actions")
                break
        key = next(iter(found), "").encode("utf-8")
        # The text given as the key signs nothing: the log is only read here.
        newest = IntentLog(log, secret_key="only read").list(1) if signed else ()  # nosec B106 - not a real key
        for entry in newest:
            if not key or sign_with_key(key, entry["entry_hash"].encode("utf-8")) != entry["signature"]:
                elsewhere.append("the record of actions")
        workspace = workspace_db.existing_db_path()
        if workspace.is_file():
            conn = workspace_db.connect_read_only(workspace)
            try:
                has_trail = conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='audit'").fetchone()
                rows = has_trail and workspace_audit._trail_has_rows(conn)
                key = workspace_audit.existing_key() if rows else None
                if rows and workspace_audit.key_check(conn) != "ok":
                    elsewhere.append("Nerva Workspace")
            finally:
                conn.close()
            if key:
                found.setdefault(key.decode("utf-8"), "Nerva Workspace")
        row = _signed_audit_row(data_path("security", "audit.db"))
        if row and not any(key and sign_with_key(key.encode("utf-8"), row[0]) == row[1] for key in found):
            elsewhere.append("the audit log")
    except (OSError, ValueError, RuntimeError) as exc:
        raise PartnerRefused("signing_key_unreadable", "this data folder has signed records, and the key they were "
                             f"signed with cannot be read ({type(exc).__name__}). Make it readable for this account "
                             "and run this again") from None
    found.pop("", None)
    if elsewhere:
        raise PartnerRefused("signing_key_elsewhere", f"the newest records here ({', '.join(elsewhere)}) were signed "
                             "with a key that this command does not have. Run it with the environment that Nerva "
                             f"starts with, or set {_shown(AUDIT_KEY)} in your .env file to that key. If the key is "
                             "lost, set a new one there: the old records then no longer verify")
    if len(found) > 1:
        raise PartnerRefused("two_signing_keys", f"{' and '.join(found.values())} are signed with two different keys "
                             f"here, and there is one audit key for both. Set {_shown(AUDIT_KEY)} in your .env file to "
                             "the one you want to keep, then run this again")
    return next(iter(found), None)


# ── the write ────────────────────────────────────────────────────────────────────

def _contradicted(name: str, why: str) -> PartnerRefused:
    return PartnerRefused("process_env", f"{_shown(name)} is {why} in the environment this runs in, which wins over "
                          "every .env file. Take it out there and run this again")


def _edit(label: str, path: Path, changes: Mapping[str, str]) -> None:
    """Put *changes* into the file with one write; it is the owner's alone from before the key is in it.

    The hub may not write these names, whoever asks (``code_env.check_env_file_write``, H499), and
    that stays so: this is the owner's own command, outside the hub, for three fixed names."""
    from agents.core import owner_config
    from agents.core.persistence.private_file import harden_private_file

    names = ", ".join(map(_shown, changes))
    try:
        text = owner_config._read_env(names, label, path)
        new = text or ""
        for name, value in changes.items():
            new = owner_config.edit_text(new, name, value)
        if text is not None:
            harden_private_file(path)
        owner_config._write_env(names, label, path, new)
        harden_private_file(path)
    except owner_config.Refused as exc:
        raise PartnerRefused("env_file", str(exc)) from None
    except ValueError as exc:
        raise PartnerRefused("env_file", f"{label} was left alone: {exc}") from None
    except OSError as exc:
        raise PartnerRefused("env_file", f"{label} ({path}) could not be made private to this account "
                             f"({exc.strerror or type(exc).__name__})") from None


def _settings_to_write() -> dict[str, dict[str, Any]]:
    from agents.core import settings_db
    from agents.core.product_posture import DESIGN_PARTNER

    out: dict[str, dict[str, Any]] = {}
    if settings_db.get_value("product", "posture") != DESIGN_PARTNER:
        out["product"] = {"posture": DESIGN_PARTNER}
    if str(settings_db.get_value("security", "guardrails_mode")).upper() not in _STRICT_GUARDRAILS:
        out["security"] = {"guardrails_mode": _STRICT_GUARDRAILS[0]}
    return out


def _record(line: str) -> bool:
    """The change on the hub's audit log, by name; whether it is there. The key is in force by now,
    so the row is signed. The settings stand without the row, and the answer says that it is missing."""
    from agents.core import settings_audit
    from agents.core.security.audit import open_offline

    try:
        log = open_offline()
    except Exception:  # noqa: BLE001 - reported to the caller, as settings_audit.record does
        return False
    try:
        return settings_audit.record(log, line)
    finally:
        log.close()


def check() -> list[str]:
    """What does not hold of the partner settings in this process, by name, and what would stop
    the hub from starting with them; empty when all is well."""
    from agents.core.boot_guards import enforce_boot_posture
    from agents.core.security import hardened

    wrong = [f"{name}={value}" for name, value in hardened.posture().items()
             if value is not True and name != "guardrails_mode_default"]
    if hardened.guardrails_default() not in _STRICT_GUARDRAILS:
        wrong.append("guardrails_mode_default")
    wrong += [f"{category}.{key}" for category, keys in _settings_to_write().items() for key in keys]
    try:
        enforce_boot_posture()
    except SystemExit as exc:
        wrong.append(f"the hub would not start ({' '.join(str(exc).split())})")
    return wrong


def apply(environ: Mapping[str, str], *, grants: str | None = None,
          ask: Callable[[], list[tuple[str, str]]] | None = None) -> dict[str, Any]:
    """Put the partner settings in place and check them. *environ* is the environment this process
    was started with; its ``.env`` files are loaded already (``load_hub_env``). *grants* is the
    owner's answer given beforehand; else *ask* gets it, once, when it was never given; without
    either, no agent is named. Raises :class:`PartnerRefused`, or the managed layer's
    ``ManagedRefused``: before anything is written, except for ``check_failed`` and for a file or a
    store that refuses the write itself. The answer names what changed, never the key."""
    from agents.core import env_alias, managed_scope, settings_db
    from agents.core import env_provenance as ep
    from agents.core.autonomy.mode import _write_lock, locked_settings_write
    from agents.core.env_config import env_flag, truthy
    from agents.core.plugin_gate import grants_from_env
    from agents.core.settings_lock import SettingsLockBusy

    names = (HARDENED, AUDIT_KEY, GRANTS)
    started = env_alias.normalized(environ)
    was_on, key_now = env_flag(HARDENED), os.environ.get(AUDIT_KEY, "").strip()
    pins = managed_scope.env_pins(environ, strict=False)
    for name, holds in ((HARDENED, was_on), (AUDIT_KEY, bool(key_now))):
        if not holds and name in pins:
            managed_scope.check_env_write(name)             # it names the administrator's file
        if not holds and name in started:
            raise _contradicted(name, "set, but not on," if name == HARDENED else "set to nothing")
    if grants is not None and GRANTS in started:
        raise _contradicted(GRANTS, "set")

    label, path = _env_file(environ)
    in_files = ep.values_after_files(_without(environ, names))
    changes: dict[str, str] = {}
    if HARDENED not in pins and not truthy(in_files.get(HARDENED)):
        changes[HARDENED] = "1"
    key = "kept"
    if not key_now:
        used = _key_already_signing()
        key = "made" if used is None else "taken over"
        changes[AUDIT_KEY] = used or secrets.token_hex(32)
    writes = _settings_to_write()
    for category, values in writes.items():
        managed_scope.split_setting_write(category, values)
    for name in changes:
        managed_scope.check_env_write(name)

    # ``NERVA_PLUGIN_GRANTS=`` left empty is an answer (no agent) once the hardened mode is on;
    # before that it is only a line of a copied .env.example.
    answered = GRANTS in started or GRANTS in pins or bool(in_files.get(GRANTS, "").strip()) or (
        was_on and GRANTS in in_files)
    pairs = None
    if grants is not None:
        pairs = parse_grants(grants)
    elif not answered and ask is not None:
        pairs = ask()
    if pairs is not None:
        wanted = ",".join(f"{plugin}:{agent}" for plugin, agent in pairs)
        if in_files.get(GRANTS) != wanted:
            managed_scope.check_env_write(GRANTS)
            changes[GRANTS] = wanted

    try:
        with _write_lock:
            if changes:
                _edit(label, path, changes)
                ep.refresh_names(list(changes))
            for category, values in writes.items():
                locked_settings_write(None, settings_db.put_category, category, values)
    except SettingsLockBusy as exc:
        raise PartnerRefused("busy", str(exc)) from None
    done = [_shown(name) for name in changes] + [f"{cat}.{name}" for cat, values in writes.items() for name in values]
    recorded = _record(f"partner settings: {', '.join(done)} set (via the installer)") if done else True
    wrong = check()
    if wrong:
        raise PartnerRefused("check_failed", f"written, but this does not hold: {', '.join(wrong)}. Compare the lines "
                             f"in {path} with what `nerva config effective` shows")
    return {"changed": done, "env_file": str(path), "key": key, "recorded": recorded,
            "key_from": "environment" if key_now and AUDIT_KEY in started else "file",
            "asked": pairs is not None or answered,
            "grants": sorted(f"{plugin}:{agent}" for plugin, named in grants_from_env().items() for agent in named)}


# ── the question, and the command ────────────────────────────────────────────────

def _terminal():
    """Where a person can answer: this terminal, or the one behind ``curl … | bash``, where the
    standard input is the install script itself. None when nobody is there."""
    if sys.stdin is not None and sys.stdin.isatty():
        return sys.stdin
    if os.name != "nt" and sys.stderr.isatty():
        try:
            return open("/dev/tty", encoding="utf-8", errors="replace")
        except OSError:
            return None
    return None


def ask_grants(source) -> list:
    """Ask, agent by agent, which plugins each may use. End of input cancels: nothing is written."""

    def say(text: str = "", end: str = "\n") -> None:
        print(text, end=end, file=sys.stderr, flush=True)

    def answer(question: str) -> str:
        say(question, end="")
        line = source.readline()
        if not line:
            raise PartnerRefused("cancelled", "the question was not answered. Run this again, or give the answer "
                                 "beforehand with --grants")
        return line.strip()

    free, local = agents()
    say("\nThese plugins send something out of this computer. Say which agents the plugin gate lets in\n"
        "to them; it lets in no other. The other plugins stay as they are.\n")
    for number, (name, what) in enumerate(held_back().items(), 1):
        say(f"  {number:>2}  {name:<26} {what}")
    say(f"\nAgents: {', '.join(free)}")
    if local:
        say(f"({', '.join(local)} work on this computer only and cannot be named.)")
    chosen: dict = {}
    while True:
        said = answer("\nAn agent that may use some of them (Enter when there is none, or no other): ")
        if not said:
            return sorted((plugin, agent) for agent, plugins in chosen.items() for plugin in plugins)
        try:
            agent = check_agent(said)
        except PartnerRefused as exc:
            say(f"  {exc.detail}")
            continue
        while True:
            try:
                chosen[agent] = set(check_plugins(answer(f"Plugins for {agent}, by number or name (Enter for none): ")))
                break
            except PartnerRefused as exc:
                if exc.reason == "cancelled":
                    raise
                say(f"  {exc.detail}")
        say(f"  {agent}: {', '.join(sorted(chosen[agent])) or 'none'}")


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").partition("\n")[0])
    parser.add_argument("--grants", metavar="PLUGIN:AGENT,…",
                        help="the answer beforehand, such as social_x:veronica; none for no agent")
    args = parser.parse_args(argv)
    environ = dict(os.environ)
    from agents.core.env_provenance import load_hub_env

    load_hub_env()
    from agents.core.managed_scope import ManagedRefused

    source = _terminal()
    try:
        done = apply(environ, grants=args.grants, ask=(lambda: ask_grants(source)) if source else None)
    except PartnerRefused as exc:
        print(json.dumps({"ok": False, "reason": exc.reason, "detail": exc.detail}))
        return 1
    except ManagedRefused as exc:
        print(json.dumps({"ok": False, "reason": "managed", "detail": str(exc)}))
        return 1
    print(json.dumps({"ok": True, **done}))
    return 0


if __name__ == "__main__":
    try:
        status = main()
    except SystemExit as exc:   # a configuration the hub refuses too: its first line says why
        if isinstance(exc.code, int):
            raise
        print(json.dumps({"ok": False, "reason": "configuration", "detail": str(exc).partition("\n")[0]}))
        status = 1
    except KeyboardInterrupt:
        print(json.dumps({"ok": False, "reason": "cancelled", "detail": "stopped at the keyboard; run this again"}))
        status = 1
    except Exception as exc:  # noqa: BLE001 - only the kind of error: its text could quote a line of .env
        print(json.dumps({"ok": False, "reason": "error", "detail": type(exc).__name__}))
        status = 1
    raise SystemExit(status)
