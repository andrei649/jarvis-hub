"""``nerva secrets keychain`` and ``nerva secrets move`` (H187): where the key to the stored secrets is, and keys
on their way out of ``.env``. Both work on the files of the active profile, with or without a running hub."""

from __future__ import annotations

import argparse
import getpass
import sys
from pathlib import Path


def register(providers) -> None:
    chain = providers.add_parser("keychain", help="keep the key that opens the stored secrets in this computer's keychain")
    verbs = chain.add_subparsers(dest="action", required=True)
    verbs.add_parser("status", help="where that key is now, and the keychains this computer has")
    on = verbs.add_parser("on", help="move the key into the keychain")
    on.add_argument("--store", default="", metavar="NAME", help="one of the keychains that status lists")
    off = verbs.add_parser("off", help="put the key back into a file")
    off.add_argument("--plain-text", action="store_true", help="confirm that the key is then stored in plain text")
    key = verbs.add_parser("recovery-key", help="show the key, to open the stored secrets on another computer")
    key.add_argument("--yes", action="store_true", help="also when the output is not a terminal")
    back = verbs.add_parser("recover", help="open the stored secrets with their recovery key")
    back.add_argument("--key-stdin", action="store_true", help="read the recovery key from standard input")
    back.add_argument("--store", default="", metavar="NAME", help="one of the keychains that status lists")
    back.add_argument("--plain-text", action="store_true", help="put it into a file, stored in plain text")
    move = providers.add_parser("move", help="move keys out of .env into the encrypted store")
    move.add_argument("names", nargs="*", metavar="NAME", help="without any, show which keys could move")
    move.add_argument("--all", action="store_true", help="every key that .env holds in plain text")


def run(ns: argparse.Namespace, ctx) -> int:
    from agents.core.secrets import SecretStoreError
    from agents.core.security.os_keychain import KeychainError

    try:
        return _move(ns, ctx) if ns.provider == "move" else _keychain(ns, ctx)
    except (KeychainError, SecretStoreError, OSError) as exc:
        ctx.err.write(f"not changed: {exc}\n" if ns.provider == "move" or ns.action != "status" else f"{exc}\n")
        return 1


def _root() -> Path:
    from agents.core.paths import data_root

    return Path(data_root())


def _say(out, state: dict) -> None:
    if state["place"] == "environment":
        out.write("NERVA_SECRET_KEY gives the key that opens your stored secrets. In a .env file it is stored in plain text.\n")
    elif state["place"] == "none":
        out.write("Nothing is stored yet, so there is no key.\n")
    elif state["place"] == "file":
        out.write(f"The key that opens your stored secrets is stored in plain text in {state['path']}.\n"
                  "Only your user can read the file, but a copy of the disk or of the folder has the key too.\n")
    else:
        out.write(f"The key that opens your stored secrets is kept in {state['label']}.\n")
        if state["loose"]:
            out.write(f"{state['loose']} other key file(s) of this data folder are stored in plain text: "
                      "`nerva secrets keychain on` takes them in.\n")
        if state["problem"]:
            out.write(f"It cannot be read now: {state['problem']}.\n"
                      "Unlock the keychain and start the hub again. If the item is gone, or this folder came from another\n"
                      "computer, `nerva secrets keychain recover` takes the recovery key.\n")


def _keychain(ns: argparse.Namespace, ctx) -> int:
    from agents.core.security import key_places, os_keychain

    out, err, root = ctx.out, ctx.err, _root()
    if ns.action == "status":
        state = key_places.status(root, ask=True)
        _say(out, state)
        for name, why in state["available"].items():
            out.write(f"  {name}: {os_keychain.label(name)}{f' (cannot be used: {why})' if why else ''}\n")
        return 1 if state["problem"] else 0
    if ns.action == "on":
        _say(out, key_places.to_keychain(root, ns.store))
        out.write("Backups made from now on do not hold it; older ones do. To open your stored secrets on another\n"
                  "computer, keep what `nerva secrets keychain recovery-key` shows in a safe place.\n")
        return 0
    if ns.action == "off":
        if not ns.plain_text:
            err.write("not changed: the key would be stored in plain text in a file. Add --plain-text to confirm that\n")
            return 2
        _say(out, key_places.to_files(root))
        return 0
    if ns.action == "recovery-key":
        if not (ns.yes or out.isatty()):
            err.write("not shown: the output is not a terminal. Add --yes to write the key there\n")
            return 2
        err.write("This key opens every secret that Nerva stores in this data folder. Keep it away from this computer.\n")
        out.write(key_places.recovery_key(root) + "\n")
        return 0
    if ns.key_stdin:
        key = ctx.inp.readline()
    elif sys.stdin.isatty():
        key = getpass.getpass("recovery key: ")
    else:
        err.write("recover needs a terminal, or --key-stdin\n")
        return 2
    _say(out, key_places.recover(root, key, ns.store, plain=ns.plain_text))
    return 0


def _move(ns: argparse.Namespace, ctx) -> int:
    from agents.core import owner_config
    from agents.core.managed_scope import ManagedRefused

    from .nerva import _audit_log

    found = owner_config.in_plain_text(ctx.environ)
    if not (ns.names or ns.all):
        for name in found:
            ctx.out.write(f"{name}\n")
        ctx.err.write("These keys are stored in plain text in .env. Name them, or use --all, to move them into the encrypted store\n"
                      if found else ".env has no key that this command can move\n")
        return 0
    failed, moved, still = False, set(), []
    for name in dict.fromkeys([*ns.names, *(found if ns.all else ())]):
        try:
            done = owner_config.move_into_store(owner_config.resolve(name), environ=ctx.environ, audit=_audit_log(), surface="cli")
        except (owner_config.Refused, ManagedRefused) as exc:
            ctx.err.write(f"{exc}\n")
            failed = True
            continue
        ctx.out.write(f"{done['name']}: moved out of {' and '.join(done['taken_out_of'])} into {done['stored_in']}\n")
        moved.add(done["name"])
        still += done["still_in"]
    for text in dict.fromkeys(line["text"] for line in still if line["name"] not in moved):
        ctx.err.write(f"{text}\n")
        failed = True
    ctx.err.write("A running hub goes on with the same keys. An older copy of the .env file, in a backup or a synced\n"
                  "folder, still has them in plain text: replace a key at its provider if such a copy left this computer\n")
    return 1 if failed else 0
