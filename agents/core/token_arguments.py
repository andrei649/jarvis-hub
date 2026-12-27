"""The words of the token recovery command, read before any store is opened.

It is apart from ``security.token_store`` because loading that package fixes where the audit log
lies, and ``scripts/token_recover.py`` loads the hub's ``.env`` files first. Opening the store makes
it, and a request for help, or a word nobody knows, must write nothing.
"""
from __future__ import annotations

import argparse

SCOPES = ("admin", "user")


def parser(prog: str, description: str | None) -> argparse.ArgumentParser:
    made = argparse.ArgumentParser(prog=prog, description=description,
                                   formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = made.add_subparsers(dest="cmd", required=True)
    for name in ("issue", "rotate"):
        p = sub.add_parser(name)
        p.add_argument("scope", choices=SCOPES)
        p.add_argument("ttl_days", nargs="?", type=float, default=None)
    revoke = sub.add_parser("revoke")
    revoke.add_argument("scope", choices=(*SCOPES, "all"))
    revoke.add_argument("--revoke-env", action="store_true", help="also supersede the static env token(s)")
    sub.add_parser("list")
    return made
