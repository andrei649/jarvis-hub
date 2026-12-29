"""Backup faults the writers of the manual met: what the nightly job may remove, and what each answer leaves unsaid."""
from __future__ import annotations

import io
import json
import os
import sqlite3
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from agents.core import backup as bk
from agents.core.scheduler_service import SchedulerService


@pytest.fixture
def home(tmp_path, monkeypatch):
    """A packaged install: the data in ``memory``, and the owner's own things beside it."""
    home = tmp_path / "Nerva"
    root = home / "memory"
    (root / "security").mkdir(parents=True)
    (root / "security" / "keys.json").write_text("{}", encoding="utf-8")
    (root / "hooks").mkdir()
    (root / "hooks" / "mine.json").write_text("{}", encoding="utf-8")
    db = sqlite3.connect(root / "settings.db")
    with db:
        db.execute("CREATE TABLE t (v TEXT)")
    db.close()
    (home / "skills" / "my-skill").mkdir(parents=True)
    (home / "skills" / "my-skill" / "SKILL.md").write_text("---\nname: my-skill\n---\n", encoding="utf-8")
    (home / "souls" / "jarvis").mkdir(parents=True)
    (home / "souls" / "jarvis" / "SOUL.local.md").write_text("Be brief.", encoding="utf-8")
    (home / ".env").write_text("JARVIS_BACKUP_NOTE=1\n", encoding="utf-8")
    monkeypatch.setenv("JARVIS_USER_HOME", str(home))
    monkeypatch.setenv("JARVIS_KEY_DIR", str(tmp_path / "keys"))
    for name in ("JARVIS_HOME", "JARVIS_MEMORY_DIR", "JARVIS_PROFILE", "JARVIS_BACKUP_KEY", "JARVIS_SECRET_KEY",
                 "JARVIS_BACKUP_NOTE"):
        monkeypatch.setenv(name, "")
        monkeypatch.delenv(name)
    return SimpleNamespace(home=home, root=root)


def _cli(home, *argv):
    from agents.cli.client import HubUnavailable
    from agents.cli.nerva import Context, main

    class Down:
        base_url = "http://127.0.0.1:1"

        def post(self, *_a, **_k):
            raise HubUnavailable(self.base_url, "refused")

        get = post

    out, err = io.StringIO(), io.StringIO()
    env = {key: os.environ[key] for key in ("JARVIS_USER_HOME", "JARVIS_KEY_DIR")}
    code = main(list(argv), context=Context(environ=env, out=out, err=err, client_factory=lambda _env: Down()))
    return code, out.getvalue(), err.getvalue()


def _nightly(settings=None):
    values = settings or {}
    return SchedulerService(SimpleNamespace(
        get_setting=lambda key, default=None: values.get(key, default))).run_backup()


def _age(name: str, days: float, out: Path) -> None:
    stamp = time.time() - days * 86_400
    os.utime(out / name, (stamp, stamp))


def test_the_nightly_job_removes_only_what_the_nightly_job_made(home):
    """Hand-made, labelled, quick, taken before a restore and uploaded copies stay, and count for nothing."""
    out = home.root / "backups"
    code, said, err = _cli(home, "backup", "create", "--label", "before the move", "--json")
    assert code == 0, err
    by_hand = [Path(json.loads(said)["archive"]).name]
    by_hand.append(Path(bk.create_backup(label="nightly")["archive"]).name)      # a label is not the mark
    by_hand.append(Path(bk.create_backup(quick=True)["archive"]).name)
    by_hand.append(Path(bk.create_backup(rollback=True)["archive"]).name)
    uploaded = "jarvis-backup-upload-20200101T000000_000000Z_abc.tar.gz.enc"
    (out / uploaded).write_bytes(b"x")
    by_hand.append(uploaded)
    for name in by_hand:
        _age(name, 400, out)
    made = []
    for days in (3, 2, 1):
        made.append(Path(_nightly({"memory.backup_keep": 2})["archive"]).name)
        _age(made[-1], days, out)
    last = _nightly({"memory.backup_keep": 2})
    assert last["ok"] and last["pruned"] == [made[1]]             # made[0] went a night earlier
    left = {row["name"]: row["nightly"] for row in bk.list_backups()}
    assert left == {**dict.fromkeys(by_hand, False), made[2]: True, Path(last["archive"]).name: True}


def test_a_nightly_copy_from_before_there_was_a_mark_is_kept(home):
    old = home.root / "backups" / "jarvis-backup-20250101T032000_000000Z_abcdef.tar.gz.enc"
    old.parent.mkdir()
    old.write_bytes(b"x")
    assert _nightly({"memory.backup_keep": 0})["ok"]
    assert [row["name"] for row in bk.list_backups()] == [old.name]


def test_the_two_settings_of_the_nightly_job_are_the_ones_on_the_settings_page(home):
    from agents.core.settings_db import DEFAULTS

    rows = {f"{row['category']}.{row['key']}" for row in DEFAULTS}
    assert {"memory.backup_auto_enabled", "memory.backup_keep"} <= rows
    assert _nightly({"memory.backup_auto_enabled": False}) == {
        "ok": False, "skipped": "memory.backup_auto_enabled is off"}
    assert bk.list_backups() == []


def test_create_and_verify_name_what_lies_beside_the_data_folder(home):
    code, said, err = _cli(home, "backup", "create")
    assert code == 0, err
    code, checked, err = _cli(home, "backup", "verify")
    assert code == 0, err
    for text in (said, checked):
        assert "Not in this backup: " in text
        for path in ("skills", "souls", ".env"):
            assert str(home.home / path) in text
    assert "Copy these yourself" in said


def test_nothing_is_named_that_is_not_there_and_a_quick_copy_says_it_holds_only_databases(home):
    (home.home / ".env").unlink()
    for file in ("skills/my-skill/SKILL.md", "souls/jarvis/SOUL.local.md"):
        (home.home / file).unlink()
    assert bk.create_backup()["not_included"] == ""
    quick = bk.create_backup(quick=True)
    assert "only the databases" in quick["not_included"]
    assert "only the databases" in bk.verify_backup(quick["archive"])["not_included"]


def test_an_archive_that_kept_no_list_still_says_it_holds_the_data_folder_only(home, monkeypatch):
    monkeypatch.setattr(bk.backup_beside, "beside", lambda *_a: None)      # as an older version wrote it
    assert "data folder only" in bk.verify_backup(bk.create_backup()["archive"])["not_included"]


def test_the_folder_of_another_profile_does_not_name_this_ones_files(home, tmp_path):
    other = tmp_path / "elsewhere"
    other.mkdir()
    (other / "a.txt").write_text("a", encoding="utf-8")
    assert bk.create_backup(source_root=str(other))["beside"] == []
    assert bk.backup_beside.beside(home.root, {"JARVIS_USER_HOME": str(home.home), "JARVIS_PROFILE": "work"}) == []


def test_a_restore_in_a_terminal_says_that_keys_and_hooks_were_left_out(home):
    name = Path(bk.create_backup()["archive"]).name
    code, said, err = _cli(home, "backup", "restore", name, "--confirm", "RESTORE")
    assert code == 0, err
    assert "not brought over: the stored keys and sign-ins (security/) and your hooks (hooks/)" in said
    assert "Check to replace them" in said and "Settings, Backup" in said
    assert "not brought over" in _cli(home, "backup", "list")[1]


def test_a_restore_that_left_nothing_out_says_nothing_of_it(home):
    for file in ("security/keys.json", "hooks/mine.json"):
        (home.root / file).unlink()
    name = Path(bk.create_backup()["archive"]).name
    code, said, err = _cli(home, "backup", "restore", name, "--confirm", "RESTORE")
    assert code == 0, err
    assert "not brought over" not in said and "restored " + name in said


def test_the_page_gets_the_same_two_sentences(home, monkeypatch):
    assert _cli(home, "backup", "restore", Path(bk.create_backup()["archive"]).name, "--confirm", "RESTORE")[0] == 0
    from fastapi.testclient import TestClient

    from agents import web

    monkeypatch.setattr(web, "ADMIN_TOKEN", "adm-small")
    client, admin = TestClient(web.app), {"X-Admin-Token": "adm-small"}
    made = client.post("/api/admin/backup", json={}, headers=admin).json()
    assert str(home.home / "skills") in made["not_included"]
    checked = client.post("/api/admin/backup/verify", json={}, headers=admin).json()
    assert checked["not_included"] == made["not_included"]
    listing = client.get("/api/admin/backup", headers=admin).json()
    assert listing["not_included"].startswith("Not in any backup: ") and str(home.home / ".env") in listing["not_included"]
    assert "security/" in listing["last_restore_note"]
