#!/usr/bin/env python3
"""Try ``nerva acp`` in two real editors: Neovim with CodeCompanion and Emacs with agent-shell.

    python scripts/acp_editor_qualify.py --cache ~/.cache/nerva-acp-editors

The editors are test tools: nothing here is a dependency of Nerva and nothing is kept in the
repository. Neovim comes from its release page and is checked against a SHA-256 before it is
unpacked; every plugin is fetched by its commit. Emacs is the computer's own (29.1 or newer).
``tests/test_h542_two_hosts.py`` then drives both against a hub with a scripted model on loopback.
Linux on x86-64 only. The result of the last run is written down in ``docs/ACP_EDITORS.md``.
"""
from __future__ import annotations

import argparse
import hashlib
import os
import re
import shutil
import subprocess  # nosec B404 - fixed argument lists, no shell
import sys
import tempfile
import urllib.request
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))

from agents.core import archive_safe  # noqa: E402

TESTS = "tests/test_h542_two_hosts.py"
NVIM = ("https://github.com/neovim/neovim/releases/download/v0.12.7/nvim-linux-x86_64.tar.gz",
        "bb488a65a18b75c4bf35f128ac91b962eab845ba0e89685f33609b70f6090a12")
#: folder -> (repository, version, commit)
PLUGINS = {
    "codecompanion.nvim": ("https://github.com/olimorris/codecompanion.nvim", "20.7.0",
                           "c3b0ce282c6610a496fd726b3315cdbef1d50287"),
    "plenary.nvim": ("https://github.com/nvim-lua/plenary.nvim", "0.1.4",
                     "50012918b2fc8357b87cff2a7f7f0446e47da174"),
    "agent-shell": ("https://github.com/xenodium/agent-shell", "1.1.8",
                    "75379c5f8f3a533bf0351260fc6c6411b12d5b36"),
    "acp.el": ("https://github.com/xenodium/acp.el", "0.21.1", "d88257acea098a4777366a42c177a27f0b2ca103"),
    "shell-maker": ("https://github.com/xenodium/shell-maker", "0.98.5",
                    "20133f90d857350eb4861aac6195a3a4b7e901b7"),
}
MAX_DOWNLOAD = 64 * 1024 * 1024


def _say(text: str) -> None:
    print(text, flush=True)


def _git(folder: Path, *args: str) -> str:
    env = {**os.environ, "GIT_CONFIG_NOSYSTEM": "1", "GIT_TERMINAL_PROMPT": "0"}
    done = subprocess.run(["git", "-C", str(folder), *args], capture_output=True, text=True,  # nosec B603 B607
                          encoding="utf-8", errors="replace", env=env, check=False)
    if done.returncode:
        raise SystemExit(f"git {args[0]} in {folder.name}: {done.stderr.strip()[-400:]}")
    return done.stdout.strip()


def fetch_nvim(cache: Path) -> None:
    folder, mark = cache / "nvim", cache / "nvim" / ".sha256"
    if mark.is_file() and mark.read_text(encoding="ascii") == NVIM[1]:
        return
    with urllib.request.urlopen(NVIM[0], timeout=120) as answer:  # nosec B310 - a fixed https address
        data = answer.read(MAX_DOWNLOAD + 1)
    if hashlib.sha256(data).hexdigest() != NVIM[1]:
        raise SystemExit("the Neovim download is not the pinned one; nothing was unpacked")
    shutil.rmtree(folder, ignore_errors=True)
    with tempfile.TemporaryDirectory(prefix=".nvim-", dir=cache) as staged:
        arc = Path(staged) / "nvim-linux-x86_64.tar.gz"
        arc.write_bytes(data)
        _, members = archive_safe.tar_listing(arc, compression="gz")
        archive_safe.extract_tar_path(arc, cache, compression="gz")
    for name, kind, mode in members:
        if kind == "file" and (mode & 0o111):
            cache.joinpath(*archive_safe.normalize_member(name)).chmod(0o755)
    (cache / "nvim-linux-x86_64").rename(folder)
    mark.write_text(NVIM[1], encoding="ascii")


def fetch_plugin(cache: Path, name: str) -> None:
    address, _version, commit = PLUGINS[name]
    folder = cache / name
    if not (folder / ".git").is_dir():
        folder.mkdir(parents=True, exist_ok=True)
        _git(folder, "init", "-q")
    _git(folder, "fetch", "-q", "--depth", "1", address, commit)
    _git(folder, "-c", "advice.detachedHead=false", "checkout", "-q", "--force", commit)
    if _git(folder, "rev-parse", "HEAD") != commit:
        raise SystemExit(f"{name} is not at its pinned commit")


def emacs_version() -> str:
    program = shutil.which("emacs")
    if program is None:
        raise SystemExit("no emacs on this computer (Ubuntu: apt-get install emacs-nox); 29.1 or newer is needed")
    said = subprocess.run([program, "--version"], capture_output=True, text=True, check=False).stdout  # nosec B603
    found = re.match(r"GNU Emacs (\d+)\.(\d+)", said)
    if found is None or (int(found[1]), int(found[2])) < (29, 1):
        raise SystemExit(f"Emacs 29.1 or newer is needed; this is {said.splitlines()[0] if said else 'unknown'}")
    return f"{found[1]}.{found[2]}"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    parser.add_argument("--cache", type=Path, default=Path.home() / ".cache" / "nerva-acp-editors",
                        help="the folder the editors are kept in, outside the repository")
    parser.add_argument("--fetch-only", action="store_true", help="fetch and check the editors, run nothing")
    ns = parser.parse_args(argv)
    cache = ns.cache.expanduser().resolve()
    if cache.is_relative_to(REPO):
        raise SystemExit("keep the editors outside the repository")
    cache.mkdir(parents=True, exist_ok=True)
    fetch_nvim(cache)
    for name in PLUGINS:
        fetch_plugin(cache, name)
    _say(f"Neovim 0.12.7 with CodeCompanion {PLUGINS['codecompanion.nvim'][1]}; "
         f"Emacs {emacs_version()} with agent-shell {PLUGINS['agent-shell'][1]}")
    if ns.fetch_only:
        return 0
    return subprocess.run(  # nosec B603 - this repository's own test file
        [sys.executable, "-m", "pytest", TESTS, "-v", "-rs", "-p", "no:cacheprovider"], cwd=REPO,
        env={**os.environ, "ACP_EDITORS": str(cache), "JARVIS_TESTING": "1"}, check=False).returncode


if __name__ == "__main__":
    raise SystemExit(main())
