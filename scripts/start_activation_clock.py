#!/usr/bin/env python3
"""The installer's clock step (GAP-0): count the time to the first accepted action from here.

``scripts/bootstrap.py`` runs this with the new environment's interpreter once the packages are
installed. It loads the ``.env`` files as the hub does, so the clock is in the folder the hub
will use, and prints one JSON line: ``{"clock": "started" | "started_late" | "kept" |
"unreadable"}``. Safe to run again: a clock that exists is never reset.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path


def main() -> int:
    root = str(Path(__file__).resolve().parent.parent)
    if root not in sys.path:
        sys.path.insert(0, root)
    from agents.core.env_provenance import load_hub_env

    load_hub_env()
    from agents.core.first_action import start_at_install

    state, _record = start_at_install()
    print(json.dumps({"clock": state}))
    return 0


if __name__ == "__main__":
    try:
        status = main()
    except SystemExit as exc:   # a configuration the hub refuses too: its first line says why
        print(str(exc).partition("\n")[0], file=sys.stderr)
        status = 1
    except Exception as exc:  # noqa: BLE001 - named for the installer, which carries on
        print(type(exc).__name__, file=sys.stderr)
        status = 1
    raise SystemExit(status)
