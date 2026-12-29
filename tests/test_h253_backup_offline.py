"""H253 — the backup commands an owner runs with the hub down use the hub's key, and the
``backup-data`` scripts make an encrypted copy.

The hub reads its keys from its ``.env`` files; a shell does not have them. So
``nerva backup`` and ``python -m agents.core.backup`` load the same files before they
choose a key: otherwise they name a key the hub never used, and cannot open its backups on
the day the hub does not start. The scripts copy the data folders of a checkout, which hold
the stored credentials and the key that opens them, so their copy is an export like any
other.
"""

from __future__ import annotations

import base64
import io
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tarfile
import threading
from pathlib import Path

import pytest

repo_root = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(repo_root))

from agents.core import backup as bk  # noqa: E402
from agents.core import env_config  # noqa: E402
from agents.core import env_provenance as ep  # noqa: E402
from agents.core.secrets import SecretStore  # noqa: E402

KEY_A = base64.urlsafe_b64encode(b"h253-offline-key-a-32-bytes-pad!").decode()
KEY_B = base64.urlsafe_b64encode(b"h253-offline-key-b-32-bytes-pad!").decode()
OLD = "h253-rotated-old-" + "Lk3Vd" * 5
NEW = "h253-rotated-new-" + "Mz8Tc" * 5
KEY_NAMES = ("JARVIS_BACKUP_KEY", "NERVA_BACKUP_KEY", "JARVIS_SECRET_KEY", "NERVA_SECRET_KEY",
             "JARVIS_KEY_DIR", "NERVA_KEY_DIR", "JARVIS_PROFILE", "NERVA_PROFILE")

posix_script = pytest.mark.skipif(os.name == "nt", reason="backup-data.sh is the POSIX script; "
                                  "Windows has backup-data.ps1")


class Box:
    """One machine: a data home with its ``.env``, a data root and a key directory."""

    def __init__(self, tmp_path: Path, monkeypatch):
        self.home, self.root, self.keys = tmp_path / "home", tmp_path / "home" / "memory", tmp_path / "keys"
        self.root.mkdir(parents=True)
        self._monkeypatch = monkeypatch
        SecretStore(path=self.root / "security" / "secrets.enc", key="").set("integration.key.X", NEW)
        with sqlite3.connect(self.root / "settings.db") as db:
            db.execute("CREATE TABLE settings (k TEXT, v TEXT)")
        db.close()

    @property
    def keyfile(self) -> Path:
        return self.keys / "backup.cipher.key"

    def env(self, *lines: str) -> None:
        (self.home / ".env").write_text("\n".join(lines) + "\n", encoding="utf-8")

    def shell(self, **variables: str) -> None:
        """A new process started from a shell that has none of the hub's variables."""
        for name in KEY_NAMES:
            os.environ.pop(name, None)
        os.environ.update({"JARVIS_USER_HOME": str(self.home), "JARVIS_HOME": str(self.root),
                           "JARVIS_KEY_DIR": str(self.keys), **variables})
        for name, fresh in (("_HUB_LOADED", None), ("_LOADED", {}), ("_TABLE", {}), ("_FILES", {}),
                            ("_NOT_SET", set()), ("_PROBLEMS", []), ("_REPLACED", {})):
            self._monkeypatch.setattr(ep, name, fresh)
        env_config.pin_environment({})

    def hub_backup(self) -> dict:
        """What the hub's nightly run does, in the hub's own process."""
        self.shell()
        ep.load_hub_env()
        return bk.create_backup(label="nightly")

    def nerva(self, *argv: str, inp: str = "") -> tuple[int, str, str]:
        from agents.cli.nerva import Context, HubUnavailable, main

        class Down:
            def post(self, *_args, **_kwargs):
                raise HubUnavailable("http://127.0.0.1:1", "nothing is listening")

        self.shell()
        out, err = io.StringIO(), io.StringIO()
        ctx = Context(environ=os.environ, out=out, err=err, inp=io.StringIO(inp),
                      client_factory=lambda env: Down())
        return main(list(argv), context=ctx), out.getvalue(), err.getvalue()

    def stored(self) -> str | None:
        return SecretStore(path=self.root / "security" / "secrets.enc", key="").get("integration.key.X")


@pytest.fixture
def box(tmp_path, monkeypatch):
    before = dict(os.environ)
    monkeypatch.setattr(ep, "REPO_ENV_FILE", tmp_path / "no-repo.env")
    made = Box(tmp_path, monkeypatch)
    made.shell()
    yield made
    env_config.pin_environment({})
    os.environ.clear()
    os.environ.update(before)


KEY_IN_ENV = pytest.mark.parametrize("name", ["NERVA_BACKUP_KEY", "JARVIS_SECRET_KEY"])


# ── a key that is only in the hub's .env ─────────────────────────────────────────

@KEY_IN_ENV
def test_with_the_hub_down_the_cli_opens_the_backups_the_hub_made(box, name, capsys):
    box.env(f"{name}={KEY_A}")
    archive = Path(box.hub_backup()["archive"])
    code, out, err = box.nerva("backup", "verify", archive.name)
    assert code == 0 and ": ok" in out, err
    box.shell()                                                     # the module form as well
    assert bk._main(["verify", archive.name]) == 0
    assert json.loads(capsys.readouterr().out)["ok"] is True
    SecretStore(path=box.root / "security" / "secrets.enc", key="").set("integration.key.X", "changed")
    code, out, err = box.nerva("backup", "restore", archive.name, "--confirm", "RESTORE")
    assert code == 0 and "restored" in out, err
    assert not box.keyfile.exists()


@pytest.mark.parametrize("name", ["NERVA_SECRET_KEY", "JARVIS_SECRET_KEY"])
@pytest.mark.parametrize("key", [KEY_A, "a passphrase of the owner"], ids=["key", "passphrase"])
def test_what_a_command_stores_beside_the_hub_opens_with_the_key_in_its_env(box, name, key, tmp_path):
    """`nerva import apply` and `nerva secrets token` made a key of their own, and the hub could not open
    what they wrote."""
    box.env(f'{name}="{key}"')
    store = box.root / "security" / "secrets.enc"
    store.unlink()
    store.with_name("secrets.enc.key").unlink()
    claw = tmp_path / "other" / ".openclaw"
    claw.mkdir(parents=True)
    (claw / ".env").write_text("TELEGRAM_BOT_TOKEN=7000000001:made-up-for-this-test-0123456789\n", encoding="utf-8")
    code, out, err = box.nerva("import", "apply", "--from", "openclaw", "--home", str(claw.parent), "--only", "tokens")
    assert code == 0 and "1 stored" in out, out + err
    code, _, err = box.nerva("secrets", "bitwarden", "token", "--token-stdin", "--no-verify", inp="made-up-vault-value\n")
    assert code == 0, err
    code, out, _ = box.nerva("secrets", "keychain", "status")
    assert code == 0 and out.startswith("NERVA_SECRET_KEY gives the key")
    assert "1 skipped" in box.nerva("import", "plan", "--from", "openclaw", "--home", str(claw.parent), "--only", "tokens")[1]
    assert not store.with_name("secrets.enc.key").exists()          # no second key was made

    box.shell()                                                     # the hub's own process
    ep.load_hub_env()
    held = SecretStore(path=store)
    assert {held.get(entry) for entry in held.names()} == {"7000000001:made-up-for-this-test-0123456789", "made-up-vault-value"}


@pytest.mark.skipif(os.name == "nt", reason="making a link needs a privilege on Windows")
def test_a_command_beside_the_hub_finds_the_key_in_an_env_file_that_is_a_link(box, tmp_path, monkeypatch):
    """The hub reads such a file, the checkout's before the one in the data home."""
    kept = tmp_path / "dotfiles"
    kept.mkdir()
    (kept / "home").write_text(f"NERVA_SECRET_KEY={KEY_A}\n", encoding="utf-8")
    (kept / "repo").write_text(f"JARVIS_USER_HOME={box.home}\n", encoding="utf-8")
    (box.home / ".env").symlink_to(kept / "home")
    store = box.root / "security" / "secrets.enc"
    store.unlink()
    store.with_name("secrets.enc.key").unlink()
    code, _, err = box.nerva("secrets", "bitwarden", "token", "--token-stdin", "--no-verify", inp="made-up-vault-value\n")
    assert code == 0, err
    assert not store.with_name("secrets.enc.key").exists()          # no second key was made
    held = SecretStore(path=store, key=KEY_A)
    assert [held.get(entry) for entry in held.names()] == ["made-up-vault-value"]

    (tmp_path / "repo.env").symlink_to(kept / "repo")
    monkeypatch.setattr(ep, "REPO_ENV_FILE", tmp_path / "repo.env")
    for line, key in ("", KEY_A), (f"JARVIS_SECRET_KEY={KEY_B}\n", KEY_B):
        with (kept / "repo").open("a", encoding="utf-8") as repo:
            repo.write(line)
        box.shell()
        del os.environ["JARVIS_USER_HOME"]                          # only the checkout's file names the data home
        assert ep.store_key() == key
        ep.load_hub_env()
        assert os.environ["JARVIS_SECRET_KEY"] == key               # as the hub has it


@KEY_IN_ENV
def test_the_cli_names_and_uses_the_key_in_the_hubs_env(box, name):
    box.env(f"{name}={KEY_A}")
    box.hub_backup()
    canonical = name.replace("NERVA_", "JARVIS_")
    code, out, err = box.nerva("backup", "list")
    assert code == 0 and f"encrypted with {canonical}" in out, err
    assert "backup.cipher.key" not in out and KEY_A not in out + err
    code, out, err = box.nerva("backup", "create")
    assert code == 0 and f"Encrypted with {canonical}" in out, err
    assert not box.keyfile.exists()                                 # no second key was made
    newest = bk.list_backups()[0]["name"]
    assert bk.verify_backup(str(box.root / "backups" / newest), key=KEY_A)["ok"]


@pytest.mark.parametrize("key_kept", [True, False])
def test_an_offline_update_rollback_stages_the_encrypted_backup_or_says_it_did_not(box, monkeypatch, key_kept):
    """Only the checkout's git steps are faked: the staging and its drill are the product's."""
    from agents.core import hub_update_apply as apply

    box.env(f"NERVA_SECRET_KEY={KEY_A}")
    name = Path(box.hub_backup()["archive"]).name
    if not key_kept:
        box.env("")
    lock = box.root / "nerva-update.lock"            # not the checkout's own, which the next test would read
    monkeypatch.setattr(apply, "lock_path", lambda: lock)
    finished: list[dict] = []
    last = {"id": "u1", "kind": "update", "from": "a" * 40, "to": "b" * 40, "backup": name, "migrations": True}
    for attribute, value in (("current", None), ("last_update", last), ("head", "b" * 40), ("_dirty", False)):
        monkeypatch.setattr(apply, attribute, lambda *_a, _value=value, **_k: _value)
    monkeypatch.setattr(apply, "_return_to", lambda *_a, **_k: {"git": True})
    monkeypatch.setattr(apply, "_record_return", lambda *_a: None)
    monkeypatch.setattr(apply, "_finish_moved_back", lambda receipt, *_a: finished.append(receipt) or receipt)
    code, out, err = box.nerva("update", "rollback", "--offline", "--yes")
    assert code == 0, out + err
    (receipt,) = finished
    assert receipt["data_restore_staged"] is key_kept
    assert (bk.pending_restore(box.root) is not None) is key_kept
    if not key_kept:
        assert name in receipt["action_needed"] and "nerva backup restore" in receipt["action_needed"]


def test_a_key_already_in_the_environment_still_wins_over_the_env_file(box):
    box.env(f"NERVA_BACKUP_KEY={KEY_A}")
    box.shell(JARVIS_BACKUP_KEY=KEY_B)
    assert bk._main(["create"]) == 0
    (row,) = bk.list_backups()
    assert bk.verify_backup(str(box.root / "backups" / row["name"]), key=KEY_B)["ok"]


@pytest.mark.parametrize("broken", [b"NERVA_HOST=a\nJARVIS_HOST=b\n", b"X=\xff\xfe\n"])
def test_a_broken_env_file_is_reported_and_does_not_stop_a_restore_drill(box, broken):
    name = Path(box.hub_backup()["archive"]).name                   # made with the key file
    (box.home / ".env").write_bytes(broken)
    code, out, err = box.nerva("backup", "verify", name)
    assert code == 0 and ": ok" in out
    assert "HOST" in err or ".env could not be read" in err


# ── the listing names every key it may take ──────────────────────────────────────

def test_after_a_key_change_the_listing_names_the_old_key_too(box):
    box.hub_backup()                                                # the key file
    assert str(box.keyfile) in box.nerva("backup", "list")[1]
    box.env(f"NERVA_BACKUP_KEY={KEY_A}")
    note = json.loads(box.nerva("backup", "list", "--json")[1])["key_note"]
    # the only archive listed opens with the key file, and a new one will not
    assert "New backups are encrypted with JARVIS_BACKUP_KEY" in note and str(box.keyfile) in note
    box.env(f"NERVA_BACKUP_KEY={KEY_A}", f"NERVA_SECRET_KEY={KEY_B}")
    note = box.nerva("backup", "list")[1]
    assert "JARVIS_SECRET_KEY" in note and str(box.keyfile) in note


def test_the_listing_does_not_name_a_key_file_that_does_not_exist_as_the_key(box):
    box.env(f"NERVA_BACKUP_KEY={KEY_A}")
    name = Path(box.hub_backup()["archive"]).name
    box.env("")                                                     # the key is lost
    note = box.nerva("backup", "list")[1]
    assert "no backup key" in note and "Encrypted with" not in note
    code, _, err = box.nerva("backup", "verify", name)
    assert code == 1 and "nerva config env-path" in err             # a step a desktop has
    box.env(f"NERVA_BACKUP_KEY={KEY_A}")                            # ... and following it works
    assert box.nerva("backup", "verify", name)[0] == 0


# ── a damaged key file ───────────────────────────────────────────────────────────

@pytest.mark.parametrize("content", [b"", b"not a key", b"\xff\xfe\x00"])
def test_a_damaged_key_file_is_named_and_never_replaced(box, content):
    good = Path(box.hub_backup()["archive"]).name
    box.keyfile.chmod(0o600)
    box.keyfile.write_bytes(content)
    code, _, err = box.nerva("backup", "create")
    assert code == 1 and str(box.keyfile) in err and "no backup was made" in err
    code, _, err = box.nerva("backup", "verify", good)
    assert code == 1 and str(box.keyfile) in err and "damaged" in err
    assert "damaged" in box.nerva("backup", "list")[1]
    assert box.keyfile.read_bytes() == content and len(bk.list_backups()) == 1
    box.env(f"NERVA_BACKUP_KEY={KEY_A}")                            # the way out it names
    assert box.nerva("backup", "create")[0] == 0
    assert box.nerva("backup", "verify")[0] == 0


# ── what a plain archive gives away ──────────────────────────────────────────────

def test_a_plain_archive_of_a_folder_with_a_keyed_env_says_so(box):
    (box.root / ".env").write_text(f"NERVA_BACKUP_KEY={KEY_A}\n", encoding="utf-8")   # a profile's root
    _, out, _ = box.nerva("backup", "create", "--plain")
    assert "Not encrypted" in out and ".env" in out and "other backups" in out


# ── scripts/backup-data.sh ───────────────────────────────────────────────────────

@pytest.fixture
def checkout(tmp_path):
    """A checkout with the script, both data folders and a rotated provider key."""
    top = tmp_path / "check out"                                    # a space in the path, on purpose
    (top / "scripts").mkdir(parents=True)
    shutil.copy(repo_root / "scripts" / "backup-data.sh", top / "scripts")
    store = SecretStore(path=top / "memory_logs" / "security" / "secrets.enc", key="")
    store.set("integration.key.OPENROUTER_API_KEY", OLD)
    store.set("integration.key.OPENROUTER_API_KEY", NEW)
    (top / "agents" / "data").mkdir(parents=True)
    for db_path in (top / "agents" / "data" / "memory.db", top / "memory_logs" / "settings.db"):
        with sqlite3.connect(db_path) as db:
            db.execute("CREATE TABLE t (v TEXT)")
            db.execute("INSERT INTO t VALUES ('kept')")
        db.close()
    (top / "memory_logs" / "backups").mkdir()
    (top / "memory_logs" / "backups" / "jarvis-backup-x.tar.gz").write_bytes(b"an earlier plain backup")
    return top


def _script(top: Path, *args: str, stdin: str = "", **env: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["bash", str(top / "scripts" / "backup-data.sh"), *args], input=stdin, text=True, encoding="utf-8",
        capture_output=True, timeout=120, check=False, cwd=top.parent,
        env={"PATH": f"{Path(sys.executable).parent}{os.pathsep}{os.environ['PATH']}", "HOME": str(top.parent),
             "PYTHONPATH": str(repo_root), "PYTHONUTF8": "1", "JARVIS_KEY_DIR": str(top.parent / "keys"), **env})


def _provider_key(data: Path) -> str | None:
    return SecretStore(path=data / "security" / "secrets.enc", key="").get("integration.key.OPENROUTER_API_KEY")


@posix_script
def test_the_backup_script_encrypts_and_its_restore_brings_the_credential_back(checkout):
    made = _script(checkout, "backup", "copies here")
    assert made.returncode == 0, made.stdout + made.stderr
    dest = checkout.parent / "copies here"
    (copy,) = dest.iterdir()
    assert copy.name.endswith(".tar.gz.enc") and copy.stat().st_mode & 0o077 == 0
    assert not tarfile.is_tarfile(copy)
    keyfile = checkout.parent / "keys" / "backup.cipher.key"
    assert str(keyfile) in made.stdout and keyfile.read_text(encoding="ascii") not in made.stdout + made.stderr
    listed = _script(checkout, "list", BACKUP_DIR=str(dest))
    assert listed.returncode == 0 and copy.name in listed.stdout

    shutil.rmtree(checkout / "memory_logs")
    (checkout / "agents" / "data" / "memory.db").write_bytes(b"broken")
    (checkout / "agents" / "data" / "memory.db-wal").write_bytes(b"a stale journal")
    assert _script(checkout, "restore", str(copy), stdin="n\n").returncode == 1
    assert not (checkout / "memory_logs").exists()
    back = _script(checkout, "restore", str(copy), stdin="y\n")
    assert back.returncode == 0, back.stdout + back.stderr
    assert _provider_key(checkout / "memory_logs") == NEW
    assert not (checkout / "agents" / "data" / "memory.db-wal").exists()
    with sqlite3.connect(checkout / "agents" / "data" / "memory.db") as db:
        assert db.execute("SELECT v FROM t").fetchall() == [("kept",)]
    db.close()
    assert not (checkout / "memory_logs" / "backups").exists()      # no archive inside the archive
    assert not (checkout / "backup_manifest.json").exists()


@posix_script
def test_the_backup_script_makes_a_plain_copy_only_when_asked_and_still_restores_one(checkout):
    made = _script(checkout, "backup", "--plain")
    assert made.returncode == 0 and "Not encrypted" in made.stderr, made.stderr
    (copy,) = (checkout / "backups").iterdir()
    assert copy.name.endswith(".tar.gz")
    shutil.rmtree(checkout / "memory_logs")
    assert _script(checkout, "restore", str(copy), stdin="y\n").returncode == 0
    assert _provider_key(checkout / "memory_logs") == NEW


@posix_script
def test_the_backup_script_writes_nothing_when_it_cannot_encrypt(checkout):
    blocked = checkout.parent / "blocked"
    blocked.write_text("a file", encoding="utf-8")
    made = _script(checkout, JARVIS_KEY_DIR=str(blocked / "keys"))
    assert made.returncode == 1 and "no backup was made" in (made.stdout + made.stderr).lower()
    assert "--plain" in made.stderr
    assert not list((checkout / "backups").glob("*jarvis-data*"))


@posix_script
def test_the_backup_script_keeps_the_newest_fourteen_copies_and_nothing_else_is_touched(checkout):
    dest = checkout / "backups"
    dest.mkdir()
    for n in range(16):
        old = dest / f"jarvis-data-20200101-0000{n:02d}.tar.gz"
        old.write_bytes(b"old")
        os.utime(old, (n, n))
    (dest / "owner-notes.txt").write_text("mine", encoding="utf-8")
    assert _script(checkout).returncode == 0
    left = sorted(p.name for p in dest.iterdir())
    assert len(left) == 15 and "owner-notes.txt" in left and "jarvis-data-20200101-000002.tar.gz" not in left
    assert [name for name in left if name.endswith(".enc")]


def test_the_checkout_restore_refuses_an_archive_the_hub_made(checkout, box, capsys):
    from agents.core import checkout_backup

    hubs = bk.create_backup()["archive"]                            # a data root, not a checkout's folders
    assert checkout_backup.main(["restore", str(checkout), hubs]) == 1
    assert "nerva backup restore" in capsys.readouterr().err
    assert not (checkout / "settings.db").exists()


def test_a_checkout_copy_written_beside_or_into_its_folders_is_complete(checkout, box):
    from agents.core import checkout_backup

    for dest in (checkout, checkout / "memory_logs"):
        made = checkout_backup.create(checkout, dest)
        assert made["file_count"] == 4 and made["folders"] == ["agents/data", "memory_logs"]
        assert Path(made["archive"]).name.startswith("jarvis-data-")
    # the hub does not list it: restoring it over a data root would nest the folders
    assert bk.list_backups(str(checkout / "memory_logs")) == []


@pytest.mark.skipif(os.name == "nt", reason="a directory link needs a privilege on Windows")
def test_a_data_folder_that_is_a_link_is_named_when_the_copy_is_made(checkout, box, tmp_path, capsys):
    from agents.core import checkout_backup

    elsewhere = tmp_path / "other drive"
    (checkout / "memory_logs").rename(elsewhere)
    (checkout / "memory_logs").symlink_to(elsewhere, target_is_directory=True)
    assert checkout_backup.main(["create", str(checkout), str(tmp_path / "copies")]) == 0
    said = capsys.readouterr().out
    assert "memory_logs is a link here" in said and "agents/data is a link" not in said
    archive, = (tmp_path / "copies").glob("jarvis-data-*")
    assert checkout_backup.main(["restore", str(checkout), str(archive)]) == 1      # as it was announced
    (checkout / "memory_logs").unlink()
    (checkout / "memory_logs").mkdir()
    assert checkout_backup.main(["restore", str(checkout), str(archive)]) == 0
    assert (checkout / "memory_logs" / "settings.db").is_file()


def test_two_processes_that_make_the_first_key_together_use_the_same_one(tmp_path, monkeypatch):
    """The first creates the file and fills it a moment later; the second must not read it in between."""
    from agents.core import secrets as store

    path = tmp_path / "k" / "backup.cipher"
    path.parent.mkdir()
    keyfile = path.with_name("backup.cipher.key")
    keyfile.touch()                                         # another process is between the two steps
    material = base64.urlsafe_b64encode(b"k" * 32)
    threading.Timer(0.2, keyfile.write_bytes, [material]).start()
    assert SecretStore(path=path, key="")._load_or_create_keyfile() == material

    keyfile.write_bytes(b"")                                # and one that was cut off there
    monkeypatch.setattr(store, "_KEY_WAIT_SECONDS", 0.05)
    with pytest.raises(store.SecretStoreError, match="cut off before it wrote"):
        SecretStore(path=path, key="")._load_or_create_keyfile()
    assert keyfile.read_bytes() == b""                      # never replaced behind the owner's back


def test_the_windows_script_goes_through_the_same_encrypting_code():
    text = (repo_root / "scripts" / "backup-data.ps1").read_text(encoding="utf-8")
    default, plain = text.split("Compress-Archive")[0], text.split("Compress-Archive")[1]
    assert "agents.core.checkout_backup" in default and "[switch]$Plain" in default
    assert "Not encrypted" in plain
