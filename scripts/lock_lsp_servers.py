#!/usr/bin/env python3
"""Write ``agents/core/codeintel/lsp/npm_locks.py``: every npm file an approved install of a language
server fetches, with its version and its SHA-512.

Run it after changing an npm recipe in ``registry.py``: ``python scripts/lock_lsp_servers.py``. It needs
npm and the network; npm only resolves the versions here (``--package-lock-only``), nothing is installed
and no package's code runs. Read the difference before you commit it: these files run on people's machines.
"""
from __future__ import annotations

import json
import shutil
import subprocess  # nosec B404 — npm by its absolute path, never a shell
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from agents.core.codeintel.lsp.registry import REGISTRIES, SERVERS  # noqa: E402

TARGET = ROOT / "agents" / "core" / "codeintel" / "lsp" / "npm_locks.py"
HEAD = '''"""npm_locks.py — the exact npm files of each language server (H055).

Written by ``python scripts/lock_lsp_servers.py``; do not edit by hand. Each row is where the package
goes, its version, and the SHA-512 of its archive as the registry publishes it (Subresource Integrity).
A package made for one operating system only is left out; no server here needs one.
"""

LOCKS: dict[str, tuple[tuple[str, str, str], ...]] = {
'''


def resolve(packages: tuple[str, ...], npm: str) -> list[tuple[str, str, str]]:
    with tempfile.TemporaryDirectory() as folder:
        (Path(folder) / "package.json").write_text('{"name": "lock", "version": "0.0.0"}', encoding="utf-8")
        subprocess.run([npm, "install",  # nosec B603
                        "--prefix", folder, "--package-lock-only", "--ignore-scripts", "--no-audit",
                        "--no-fund", "--save-exact", "--registry", REGISTRIES["npm"], *packages],
                       cwd=folder, check=True, stdout=subprocess.DEVNULL)
        rows = json.loads((Path(folder) / "package-lock.json").read_text(encoding="utf-8"))["packages"]
    found = []
    for path, row in sorted(rows.items()):
        if not path or row.get("os") or row.get("cpu"):
            continue
        name = path.rpartition("node_modules/")[2]
        expected = f"{REGISTRIES['npm']}{name}/-/{name.rpartition('/')[2]}-{row['version']}.tgz"
        if row["resolved"] != expected or not row["integrity"].startswith("sha512-") or " " in row["integrity"]:
            raise SystemExit(f"{path}: not a plain registry archive with one SHA-512")
        found.append((path, row["version"], row["integrity"]))
    return found


def main() -> int:
    npm = shutil.which("npm")
    if npm is None:
        raise SystemExit("npm is needed to resolve the versions")
    out = [HEAD]
    for packages in dict.fromkeys(row.recipe.packages for row in SERVERS if row.recipe.kind == "npm"):
        out.append(f'    "{packages[0]}": (\n')
        out += [f'        ("{path}", "{version}",\n         "{integrity}"),\n' for path, version, integrity in resolve(packages, npm)]
        out.append("    ),\n")
    TARGET.write_text("".join(out) + "}\n", encoding="utf-8", newline="\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
