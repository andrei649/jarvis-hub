"""H253 — the backup archive is an export too: it holds the rotated credentials and, when no
JARVIS_SECRET_KEY is set, the key that opens them.

So a new archive is encrypted unless the owner asks for a plain one, it never carries its own
key, the download route does not serve a plain archive, and when no key can be kept nothing is
written. What encrypting by default must not cost is checked here as well: a large data root is
not held in memory, setting a key later does not lock out the archives made before, and an
archive this box cannot open is a plain refusal.
"""

from __future__ import annotations

import base64
import io
import json
import os
import sqlite3
import sys
import tarfile
from pathlib import Path

import pytest

repo_root = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(repo_root))
sys.path.insert(0, str(repo_root / "agents"))

from agents.core import backup as bk  # noqa: E402
from agents.core.secrets import SecretStore, SecretStoreError  # noqa: E402

ADMIN = {"X-Admin-Token": "h253-admin"}
CREDENTIAL = "h253-stored-" + "Zk7Qp" * 5
KEY_A = base64.urlsafe_b64encode(b"h253-backup-key-a-32-bytes-pad!!").decode()
KEY_B = base64.urlsafe_b64encode(b"h253-backup-key-b-32-bytes-pad!!").decode()


@pytest.fixture
def root(tmp_path, monkeypatch):
    """A data root holding one stored credential, on a box where nobody set a key."""
    home = tmp_path / "data"
    home.mkdir()
    monkeypatch.setenv("JARVIS_HOME", str(home))
    monkeypatch.setenv("JARVIS_KEY_DIR", str(tmp_path / "keys"))
    for name in ("JARVIS_SECRET_KEY", "JARVIS_BACKUP_KEY"):
        monkeypatch.setenv(name, "")
    SecretStore(path=home / "security" / "secrets.enc").set("integration.key.X", CREDENTIAL)
    with sqlite3.connect(home / "settings.db") as db:
        db.execute("CREATE TABLE settings (k TEXT, v TEXT)")
    db.close()
    return home


@pytest.fixture
def client(root, monkeypatch):
    from fastapi.testclient import TestClient

    from agents import web

    monkeypatch.setattr(web, "ADMIN_TOKEN", ADMIN["X-Admin-Token"])
    monkeypatch.setattr(web.app, "dependency_overrides", {})
    return TestClient(web.app)


def _nerva(*argv: str) -> tuple[int, str, str]:
    from agents.cli.nerva import Context, main

    out, err = io.StringIO(), io.StringIO()
    ctx = Context(environ=dict(os.environ), out=out, err=err, inp=io.StringIO(""),
                  client_factory=lambda env: None)
    return main(list(argv), context=ctx), out.getvalue(), err.getvalue()


def _stored(data_root: Path) -> str | None:
    return SecretStore(path=data_root / "security" / "secrets.enc").get("integration.key.X")


def _members(archive: str) -> set[str]:
    with bk._readable_archive(Path(archive), None) as plain, tarfile.open(plain, "r:gz") as tar:
        return set(tar.getnames())


# ── the archive does not ship its own key ────────────────────────────────────────

def test_an_archive_never_holds_its_own_key_when_the_key_directory_is_inside_the_data_root(root, monkeypatch):
    # the container image: HOME and the data root are the same volume
    monkeypatch.setenv("JARVIS_KEY_DIR", str(root / ".config" / "jarvis"))
    first = bk.create_backup()                                      # makes the key file
    second = bk.create_backup()                                     # it exists before the walk
    assert (root / ".config" / "jarvis" / "backup.cipher.key").is_file()
    for made in (first, second, bk.create_backup(encrypt=False)):
        names = _members(made["archive"])
        assert "security/secrets.enc" in names
        assert not [n for n in names if "backup.cipher" in n]


def test_a_restore_in_place_keeps_the_live_backup_key(root, monkeypatch):
    """An archive made before the key was left out can carry an old one."""
    keys = root / ".config" / "jarvis"
    monkeypatch.setenv("JARVIS_KEY_DIR", str(keys))
    monkeypatch.setattr(bk, "_is_backup_key_file", lambda path: False)
    keys.mkdir(parents=True)
    (keys / "backup.cipher.key").write_text(KEY_B, encoding="ascii")
    old = bk.create_backup(encrypt=False)
    (keys / "backup.cipher.key").write_text(KEY_A, encoding="ascii")
    assert bk.restore_backup(old["archive"], str(root), force=True)["ok"]
    assert (keys / "backup.cipher.key").read_text(encoding="ascii") == KEY_A


def test_the_answer_names_the_key_to_keep_and_never_shows_it(client, tmp_path, monkeypatch):
    made = client.post("/api/admin/backup", headers=ADMIN, json={}).json()
    keyfile = tmp_path / "keys" / "backup.cipher.key"
    assert made["encrypted"] is True and str(keyfile) in made["key_note"]
    assert keyfile.read_text(encoding="ascii") not in json.dumps(made)
    # an owner whose backups are all nightly runs reads it in the list
    assert str(keyfile) in client.get("/api/admin/backup", headers=ADMIN).json()["key_note"]
    assert str(keyfile) in _nerva("backup", "list")[1]
    monkeypatch.setenv("JARVIS_BACKUP_KEY", KEY_A)
    made = client.post("/api/admin/backup", headers=ADMIN, json={}).json()
    assert "JARVIS_BACKUP_KEY" in made["key_note"] and KEY_A not in json.dumps(made)
    # the first archive still opens only with the key file, so the list names both
    note = client.get("/api/admin/backup", headers=ADMIN).json()["key_note"]
    assert "New backups are encrypted with JARVIS_BACKUP_KEY" in note and str(keyfile) in note


# ── a plain archive is an explicit choice, and it stays on the machine ───────────

def test_a_plain_archive_is_only_made_on_request_and_is_not_served(root, client):
    code, out, err = _nerva("backup", "create")
    assert code == 0 and "(encrypted)" in out and "backup.cipher.key" in out, err
    assert [row["encrypted"] for row in bk.list_backups()] == [True]
    code, out, _ = _nerva("backup", "create", "--plain")
    assert code == 0 and "Not encrypted" in out
    plain = next(row["name"] for row in bk.list_backups() if not row["encrypted"])
    refused = client.get("/api/admin/backup/download", params={"name": plain}, headers=ADMIN)
    assert refused.status_code == 409
    assert refused.json()["error"] == "backup_not_encrypted" and "new" in refused.json()["detail"]
    # it is still a backup of this box
    assert client.post("/api/admin/backup/verify", headers=ADMIN, json={"name": plain}).json()["ok"] is True


def test_a_plain_archive_renamed_as_encrypted_is_not_served(root, client):
    made = Path(bk.create_backup(encrypt=False)["archive"])
    dressed = made.with_name(made.name + ".enc")
    made.rename(dressed)
    got = client.get("/api/admin/backup/download", params={"name": dressed.name}, headers=ADMIN)
    assert got.status_code == 409


def test_with_no_place_for_a_key_nothing_is_written(root, client, tmp_path, monkeypatch):
    blocked = tmp_path / "blocked"
    blocked.write_text("a file, not a directory", encoding="utf-8")
    monkeypatch.setenv("JARVIS_KEY_DIR", str(blocked / "keys"))
    got = client.post("/api/admin/backup", headers=ADMIN, json={})
    assert got.status_code == 500 and got.json()["error"] == "backup_key_unwritable"
    assert "JARVIS_BACKUP_KEY" in got.json()["detail"]
    code, _, err = _nerva("backup", "create")
    assert code == 1 and "no backup was made" in err
    assert bk.list_backups() == []                                  # never a plain copy instead
    monkeypatch.setenv("JARVIS_BACKUP_KEY", KEY_A)                  # the way out it names
    assert client.post("/api/admin/backup", headers=ADMIN, json={}).json()["encrypted"] is True


# ── a key set later, a key taken away ────────────────────────────────────────────

def test_a_key_set_later_does_not_lock_out_the_archives_made_before(root, tmp_path, monkeypatch):
    by_file = bk.create_backup()["archive"]
    monkeypatch.setenv("JARVIS_SECRET_KEY", KEY_A)
    by_secret = bk.create_backup()["archive"]
    monkeypatch.setenv("JARVIS_BACKUP_KEY", KEY_B)
    by_backup = bk.create_backup()["archive"]
    for archive in (by_file, by_secret, by_backup):
        assert bk.verify_backup(archive)["ok"], archive
    # a key given by hand is the only one tried
    with pytest.raises(SecretStoreError):
        bk.verify_backup(by_file, key=KEY_B)


def test_an_archive_this_box_cannot_open_is_refused_in_words(root, client, tmp_path, monkeypatch):
    name = Path(bk.create_backup()["archive"]).name
    (tmp_path / "keys" / "backup.cipher.key").unlink()
    for path in ("verify", "restore"):
        got = client.post(f"/api/admin/backup/{path}", headers=ADMIN, json={"name": name})
        assert got.status_code == 422 and got.json()["error"] == "key_missing", got.text
    code, _, err = _nerva("backup", "verify", name)
    assert code == 1 and "cannot decrypt" in err and "no key was made" in err
    monkeypatch.setenv("JARVIS_BACKUP_KEY", KEY_A)
    got = client.post("/api/admin/backup/verify", headers=ADMIN, json={"name": name})
    assert got.status_code == 422 and got.json()["error"] == "wrong_key"
    assert not (tmp_path / "keys" / "backup.cipher.key").exists()   # a read never makes a key


# ── the hub's own restore still runs unattended ──────────────────────────────────

def test_a_staged_restore_of_a_default_backup_applies_with_no_key_set(root):
    name = Path(bk.create_backup()["archive"]).name
    (root / "note.txt").write_text("written after the backup", encoding="utf-8")
    SecretStore(path=root / "security" / "secrets.enc").set("integration.key.X", "changed")
    assert bk.stage_restore(name, replace_credentials=True)["ok"]
    done = bk.apply_pending_restore(root)
    assert done["status"] == "restored" and done["ok"], done
    assert done["rollback"].endswith(".tar.gz.enc")
    assert _stored(root) == CREDENTIAL


# ── a large archive is sealed in chunks ──────────────────────────────────────────

@pytest.fixture
def chunked(root, monkeypatch):
    """An archive several chunks long, its raw parts and the way to put parts back."""
    monkeypatch.setattr(bk, "_CHUNK_BYTES", 4096)
    (root / "audio.bin").write_bytes(os.urandom(20_000))
    archive = Path(bk.create_backup()["archive"])
    raw = archive.read_bytes()
    assert raw.startswith(bk._CHUNKED_MAGIC)
    parts, at = [], len(bk._CHUNKED_MAGIC)
    while at < len(raw):
        size = 8 + int.from_bytes(raw[at:at + 8], "big")
        parts.append(raw[at:at + size])
        at += size
    assert len(parts) > 3
    return archive, parts


def test_a_large_backup_never_puts_more_than_a_chunk_through_the_cipher_and_restores(
        root, tmp_path, monkeypatch):
    sizes: list[int] = []
    seal = SecretStore.encrypt_bytes
    monkeypatch.setattr(SecretStore, "encrypt_bytes", lambda self, data: sizes.append(len(data)) or seal(self, data))
    monkeypatch.setattr(bk, "_CHUNK_BYTES", 4096)
    audio = os.urandom(20_000)
    (root / "audio.bin").write_bytes(audio)
    archive = bk.create_backup()["archive"]
    assert len(sizes) > 3 and max(sizes) <= 4096 + bk._CHUNK_HEAD
    assert bk.verify_backup(archive)["ok"]
    assert bk.restore_backup(archive, str(tmp_path / "new"))["ok"]
    assert (tmp_path / "new" / "audio.bin").read_bytes() == audio
    assert _stored(tmp_path / "new") == CREDENTIAL


@pytest.mark.parametrize("damage", ["shortened", "reordered", "repeated", "spliced", "trailing", "cut"])
def test_a_chunked_archive_that_was_tampered_with_does_not_open(chunked, damage):
    archive, parts = chunked
    other = Path(bk.create_backup()["archive"]).read_bytes()[len(bk._CHUNKED_MAGIC):]
    foreign = other[:8 + int.from_bytes(other[:8], "big")]
    changed = {"shortened": parts[:-1], "reordered": [parts[1], parts[0], *parts[2:]],
               "repeated": [parts[0], *parts], "spliced": [foreign, *parts[1:]],
               "trailing": [*parts, b"x"], "cut": [*parts[:-1], parts[-1][:-10]]}[damage]
    archive.write_bytes(bk._CHUNKED_MAGIC + b"".join(changed))
    with pytest.raises(SecretStoreError):
        bk.verify_backup(str(archive))
