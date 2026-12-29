"""H187 with the real keychains of this computer: the login keychain of a Mac, the Credential Manager of Windows, and
GNOME Keyring and ``pass`` on Linux.

It writes to the keychain of whoever runs it and cleans up, so it runs only when asked:
``NERVA_KEYCHAIN_NATIVE=1`` (``.github/workflows/h187-keychain-native.yml``), with ``NERVA_KEYCHAINS`` naming those
that must be usable there.
"""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

from agents.core.security import key_places, os_keychain

REPO = Path(__file__).resolve().parents[1]
KEY = "sk-or-v1-" + "0123456789abcdef" * 4
EXPECTED = os.environ.get("NERVA_KEYCHAINS", "").split()

pytestmark = [pytest.mark.skipif(os.environ.get("NERVA_KEYCHAIN_NATIVE") != "1", reason="writes to this user's keychain"),
              pytest.mark.timeout(170)]


def test_the_expected_keychains_are_usable_here():
    assert EXPECTED and {name: os_keychain.here().get(name, "not known here") for name in EXPECTED} == dict.fromkeys(EXPECTED, "")


@pytest.mark.parametrize("name", EXPECTED)
def test_the_key_lives_in_the_keychain_and_a_provider_key_leaves_env(tmp_path, name):
    root, home = tmp_path / "data", tmp_path / "home"
    home.mkdir()
    (home / ".env").write_text(f"OPENROUTER_API_KEY={KEY}\n", encoding="utf-8")
    env = {**{k: v for k, v in os.environ.items() if not k.startswith(("JARVIS_", "NERVA_", "OPENROUTER"))},
           "JARVIS_HOME": str(root), "JARVIS_USER_HOME": str(home), "PYTHONUTF8": "1"}

    def python(*args: str) -> subprocess.CompletedProcess:
        return subprocess.run([sys.executable, *args], cwd=REPO, env=env, capture_output=True, text=True, encoding="utf-8",
                              timeout=60, stdin=subprocess.DEVNULL)

    def nerva(*args: str) -> str:
        done = python("-m", "agents.cli.nerva", *args)
        assert done.returncode == 0, done.stdout + done.stderr
        return done.stdout

    def on_disk() -> str:
        return "".join(p.read_bytes().decode("latin-1") for p in tmp_path.rglob("*") if p.is_file())

    python("-c", "from agents.core import integration_keys as k; k._store()")  # makes the store's key, in a file
    file = root.joinpath(*key_places.MAIN)
    key = file.read_text(encoding="ascii")
    try:
        assert os_keychain.label(name) in nerva("secrets", "keychain", "on", "--store", name)
        item = file.read_text(encoding="ascii").rpartition(":")[2]
        assert "moved out of" in nerva("secrets", "move", "--all")
        assert key not in on_disk() and KEY not in on_disk()
        # Another process, as after a restart of the hub, reads the provider key through the keychain.
        read = python("-c", "import os; from agents.core import integration_keys as k; k.apply_stored(); "
                            "print(os.environ.get('OPENROUTER_API_KEY', '')[-8:])")
        assert read.stdout.split()[-1:] == [KEY[-8:]], read.stdout + read.stderr
        assert nerva("secrets", "keychain", "recovery-key", "--yes").split() == [key]
        assert "plain text" in nerva("secrets", "keychain", "off", "--plain-text")
        assert file.read_text(encoding="ascii") == key and os_keychain.KEYCHAINS[name].get(item) is None
    finally:
        key_places.forgetting(root)()
