#!/usr/bin/env python3
"""Write agents/core/llm/model_catalog.json, the model list that ships with Nerva.

    python scripts/gen_model_catalog.py              read https://models.dev/api.json
    python scripts/gen_model_catalog.py --from FILE  read a copy of it

Run it before a release. It reads the list exactly as the hub does when the owner refreshes it
(agents/core/llm/model_catalog.py), so a provider that is no longer at its reviewed host is
reported and left out: check it, then change CATALOG_KEYS in agents/core/llm/catalog_identity.py.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from datetime import UTC, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "agents")]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Write the model list that ships with Nerva.")
    parser.add_argument("--from", dest="source", type=Path, help="a saved copy of https://models.dev/api.json")
    args = parser.parse_args(argv)

    from agents.core.llm import model_catalog
    from agents.core.llm.catalog_identity import CATALOG_KEYS
    from agents.core.llm.vision_catalog import fetch_payload

    payload = (json.loads(args.source.read_text(encoding="utf-8")) if args.source
               else asyncio.run(fetch_payload(timeout=60)))
    if payload is None:
        print("models.dev did not answer; nothing was written", file=sys.stderr)
        return 1
    providers = model_catalog.read_public(payload)
    if missing := sorted(set(CATALOG_KEYS) - set(providers)):
        print("left out, not at the reviewed host or without models: " + ", ".join(missing), file=sys.stderr)
    data = model_catalog.dump(datetime.now(UTC).isoformat(timespec="seconds"), providers)
    model_catalog.parse(data, "shipped")
    model_catalog.BUNDLED.write_bytes(data)
    print(f"{model_catalog.BUNDLED.relative_to(ROOT)}: {len(providers)} providers, "
          f"{sum(map(len, providers.values()))} models, {len(data) // 1024} KB")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
