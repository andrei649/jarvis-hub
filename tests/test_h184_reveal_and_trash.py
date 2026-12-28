"""H184 — trash and "show in folder" act on the computer the hub runs on, inside the approved folders.

The trash card goes through the routes, a real queue and the worker into a real freedesktop.org trash.
The file manager is a stand-in program: what the hub starts, and with which arguments and variables, is
what is proved. The Windows and macOS programs cannot run here; their command lines are checked."""
from __future__ import annotations

import asyncio
import os
import sys
import time
from pathlib import Path, PureWindowsPath
from types import SimpleNamespace
from urllib.parse import unquote

import pytest

from agents.core import file_browser as fb
from agents.core import os_reveal, os_trash
from tests.platform_marks import file_browser_posix

ADMIN = {"X-Admin-Token": "adm-h184"}
unix_desktop = pytest.mark.skipif(
    not hasattr(os, "getuid") or sys.platform == "darwin",
    reason="windows-lane os-posix-api: the freedesktop.org trash and its #! stand-ins for the file manager")


@pytest.fixture
def env(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient

    from agents import web
    from agents.core.autonomy.policy import AutonomyPolicy
    from agents.core.autonomy.queue import TaskQueue
    from agents.core.autonomy.worker import AutonomyWorker, InterruptBudget
    from agents.core.routers import files as files_router

    (tmp_path / "data").mkdir()
    share = tmp_path / "share"
    share.mkdir()
    monkeypatch.setenv("JARVIS_HOME", str(tmp_path / "data"))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "xdg"))
    for name in ("JARVIS_TASK_MEDIATION", "NERVA_TASK_MEDIATION", "NERVA_FILE_BROWSER_DIRS", "DISPLAY", "WAYLAND_DISPLAY"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("JARVIS_FILE_BROWSER_DIRS", str(share))
    queue = TaskQueue(db_path=str(tmp_path / "q.db")).initialize()
    worker = AutonomyWorker(queue, policy=AutonomyPolicy(cap_per_action=50, daily_ceiling=200),
                            budget=InterruptBudget(per_day=4))
    orch = SimpleNamespace(autonomy=worker, audit=None)
    monkeypatch.setattr(web, "ADMIN_TOKEN", ADMIN["X-Admin-Token"])
    monkeypatch.setattr(web.app, "dependency_overrides", {})
    monkeypatch.setattr(files_router, "get_orch", lambda: orch)

    def browser(address="127.0.0.1", opened="http://localhost:8080"):
        return TestClient(web.app, base_url=opened, client=(address, 5000), headers=ADMIN)

    yield SimpleNamespace(browser=browser, client=browser(), queue=queue, worker=worker, orch=orch, share=share.resolve(),
                          root=fb.roots()[0].id, trash=tmp_path / "xdg" / "Trash", tmp=tmp_path, patch=monkeypatch)
    queue.close()


def _ask(env, path):
    return env.client.post("/api/files/trash", json={"root": env.root, "path": path})


def _accept(env, task_id):
    from agents.core.autonomy import irreversible

    asyncio.run(env.worker.apply_decision(task_id, "accept", decided_by="admin"))
    return asyncio.run(irreversible.execute(env.queue.get(task_id), orch=env.orch))


# ── the trash ──────────────────────────────────────────────────────────────────

@unix_desktop
@file_browser_posix
def test_trash_moves_the_file_to_a_place_it_can_come_back_from_after_the_owners_yes(env):
    name = "caiet ș 100%.txt"
    (env.share / name).write_bytes(b"text")
    asked = _ask(env, name)
    assert asked.status_code == 202 and (env.share / name).exists() and not env.trash.exists()
    card = env.queue.get(asked.json()["pending"])
    assert card.title == f"Move {name} from share to the trash" and card.risk_tier == 3
    result = _accept(env, card.id)
    assert result == {"status": "ok", "kind": "files.trash", "trashed": name, "kept_in": str(env.trash / "files" / name)}
    assert not (env.share / name).exists() and (env.trash / "files" / name).read_bytes() == b"text"
    info = (env.trash / "info" / f"{name}.trashinfo").read_text(encoding="ascii").splitlines()
    assert info[0] == "[Trash Info]" and unquote(info[1].removeprefix("Path=")) == str(env.share / name)
    assert abs(time.mktime(time.strptime(info[2].removeprefix("DeletionDate="), "%Y-%m-%dT%H:%M:%S")) - time.time()) < 120
    assert fb.apply_payload(card.payload, kind="files.trash")["reason"] == "changed_since_request", "once is once"

    # The same name again keeps both.
    (env.share / name).write_bytes(b"another")
    assert _accept(env, _ask(env, name).json()["pending"])["status"] == "ok"
    assert sorted(p.read_bytes() for p in (env.trash / "files").iterdir()) == [b"another", b"text"]


@unix_desktop
@file_browser_posix
def test_a_folder_goes_whole_and_the_card_says_what_is_in_it(env):
    (env.share / "docs" / "deep").mkdir(parents=True)
    (env.share / "docs" / "a.txt").write_bytes(b"12345")
    (env.share / "docs" / "deep" / ".env").write_bytes(b"K=1")
    asked = _ask(env, "docs").json()["pending"]
    title = env.queue.get(asked).title
    assert "the folder docs with everything in it (2 files, 8 B, 1 of the names in it hidden" in title
    assert _accept(env, asked)["status"] == "ok"
    assert not (env.share / "docs").exists() and (env.trash / "files" / "docs" / "deep" / ".env").read_bytes() == b"K=1"


@file_browser_posix
def test_what_the_browser_does_not_show_or_what_changed_never_goes_to_the_trash(env):
    (env.share / "id_rsa").write_bytes(b"k")
    (env.share / "a.txt").write_bytes(b"a")
    assert _ask(env, "id_rsa").json()["error"] == "denied_name"
    assert _ask(env, "../share/a.txt").status_code in (400, 403) and _ask(env, "missing").status_code == 404
    if os.name != "nt":
        (env.share / "link").symlink_to(env.tmp)
        assert _ask(env, "link").json()["error"] == "symlink"
    card = _ask(env, "a.txt").json()["pending"]
    (env.share / "a.txt").write_bytes(b"edited since")
    assert _accept(env, card) == {"status": "refused", "reason": "changed_since_request"}
    assert (env.share / "a.txt").read_bytes() == b"edited since"


@unix_desktop
@file_browser_posix
def test_without_a_usable_trash_the_file_stays_and_is_never_deleted_instead(env):
    (env.share / "a.txt").write_bytes(b"a")
    card = _ask(env, "a.txt").json()["pending"]
    # Somebody else's folder, or a link, stands where the trash would be; no other place is on offer.
    env.patch.setattr(os_trash, "_candidates", lambda _folder: [(env.tmp / "elsewhere", None)])
    (env.tmp / "elsewhere").symlink_to(env.share)
    assert _accept(env, card) == {"status": "refused", "reason": "no_trash"}
    env.patch.setattr(os_trash, "refusal", lambda *_a: "its disk is read-only")
    asked = _ask(env, "a.txt")
    assert asked.status_code == 409 and asked.json()["detail"].endswith("its disk is read-only")
    assert [p.name for p in env.share.iterdir()] == ["a.txt"]


@unix_desktop
def test_a_file_on_another_disk_goes_to_the_trash_of_that_disk(tmp_path, monkeypatch):
    """The home trash is on another device; the top of the file's own disk has one of its own."""
    disk = tmp_path / "disk"
    (disk / "papers").mkdir(parents=True)
    (disk / "papers" / "a b.txt").write_bytes(b"a")
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "xdg"))
    monkeypatch.setattr(os_trash, "_device_of_nearest", lambda _path: -1)
    monkeypatch.setattr(os_trash.os.path, "ismount", lambda path: str(path) == str(disk))
    assert os_trash.refusal(disk / "papers", "a b.txt") is None
    kept = os_trash.trash(disk / "papers", "a b.txt")
    place = disk / f".Trash-{os.getuid()}"
    assert Path(kept.where) == place / "files" / "a b.txt" and not (tmp_path / "xdg").exists()
    assert "Path=papers/a%20b.txt\n" in (place / "info" / "a b.txt.trashinfo").read_text(encoding="ascii")
    (disk / "papers" / "a b.txt").write_bytes(b"new")
    assert kept.put_back() is False and (disk / "papers" / "a b.txt").read_bytes() == b"new"
    (disk / "papers" / "a b.txt").unlink()
    assert kept.put_back() is True and (disk / "papers" / "a b.txt").read_bytes() == b"a"
    assert not list((place / "info").iterdir())


@pytest.mark.parametrize("facts, why", [
    ({}, None), ({"fixed_drive": False}, "fixed drive"), ({"switched_off": True}, "switched off"),
    ({"size": 11}, "larger than the Recycle Bin"), ({"path": "C:\\" + "x" * 300}, "too long")])
def test_windows_is_not_asked_to_recycle_what_it_would_delete_for_good(facts, why):
    said = os_trash.bin_refusal(**{"fixed_drive": True, "switched_off": False, "size": 10, "room": 10, "path": "C:\\a", **facts})
    assert said is None if why is None else why in said


@pytest.mark.skipif(os.name != "nt", reason="windows-lane windows-only: the Recycle Bin of Windows itself")
def test_the_recycle_bin_of_windows_takes_a_file(tmp_path):
    target = tmp_path / "nerva-h184-test.txt"
    target.write_bytes(b"a file of a test")
    if os_trash.refusal(tmp_path, target.name):
        pytest.skip("this drive has no Recycle Bin")
    assert os_trash.trash(tmp_path, target.name).where == "the Recycle Bin" and not target.exists()


def test_the_finder_gets_the_path_as_an_argument_never_as_script(monkeypatch, tmp_path):
    asked = []
    monkeypatch.setattr(os_trash.subprocess, "run", lambda argv, **more: asked.append((argv, more)) or SimpleNamespace(returncode=0))
    monkeypatch.setenv("NERVA_ADMIN_TOKEN", "not-for-the-finder")
    path = tmp_path / 'x" & (do shell script "touch pwned") & ".txt'
    os_trash._finder(path)
    argv, more = asked[0]
    assert argv[0] == "/usr/bin/osascript" and argv[-1] == str(path) and not any("pwned" in part for part in argv[:-1])
    assert "not-for-the-finder" not in str(more["env"])


# ── show in folder ─────────────────────────────────────────────────────────────

@pytest.fixture
def desktop(env):
    """A desktop whose file manager writes down how it was started."""
    programs = env.tmp / "bin"
    programs.mkdir()
    log = env.tmp / "started.txt"

    def install(name, code=0):
        program = programs / name
        program.write_text(f'#!/bin/sh\n{{ echo {name}; for a in "$@"; do echo "arg:$a"; done; env; }} >> "{log}"\nexit {code}\n',
                           encoding="utf-8", newline="\n")
        program.chmod(0o755)

    env.patch.setenv("PATH", f"{programs}{os.pathsep}/usr/bin{os.pathsep}/bin")
    env.patch.setattr(os_reveal.shutil, "which", lambda name: str(programs / name) if (programs / name).exists() else None)
    env.patch.setenv("DISPLAY", ":7")
    env.patch.setenv("NERVA_ADMIN_TOKEN", "a-key-of-the-hub")
    return SimpleNamespace(install=install, log=log)


def _reveal(client, env, path="docs/it's.txt"):
    return client.post("/api/files/reveal", json={"root": env.root, "path": path})


@unix_desktop
@file_browser_posix
def test_show_in_folder_selects_the_file_and_never_opens_it(env, desktop):
    (env.share / "docs").mkdir()
    (env.share / "docs" / "it's.txt").write_bytes(b"x")
    desktop.install("gdbus")
    assert env.client.get("/api/files/roots").json()["reveal"] is True
    assert _reveal(env.client, env).json() == {"ok": True}
    started = desktop.log.read_text(encoding="utf-8")
    uri = (env.share / "docs" / "it's.txt").as_uri()
    assert "arg:org.freedesktop.FileManager1.ShowItems\n" in started and f"arg:['{uri}']\n" in started and "it%27s" in uri
    assert "DISPLAY=:7" in started and "a-key-of-the-hub" not in started

    # A desktop without that service: the folder is opened, not the file.
    desktop.log.unlink()
    desktop.install("gdbus", code=1)
    desktop.install("xdg-open")
    assert _reveal(env.client, env).status_code == 200
    assert f"xdg-open\narg:{env.share / 'docs'}\n" in desktop.log.read_text(encoding="utf-8")
    assert _reveal(env.client, env, "").status_code == 200, "the approved folder itself"


@unix_desktop
@file_browser_posix
def test_only_a_browser_on_the_hubs_own_computer_can_open_a_folder_there(env, desktop):
    (env.share / "docs").mkdir()
    (env.share / "docs" / "it's.txt").write_bytes(b"x")
    (env.share / "id_rsa").write_bytes(b"k")
    desktop.install("xdg-open")
    for elsewhere in (env.browser("192.168.1.20", "http://192.168.1.9:8080"), env.browser("127.0.0.1", "http://hub.example:8080")):
        assert elsewhere.get("/api/files/roots").json()["reveal"] is False
        refused = _reveal(elsewhere, env)
        assert refused.status_code == 409 and refused.json()["error"] == "not_this_computer"
    assert _reveal(env.client, env, "id_rsa").status_code == 403 and _reveal(env.client, env, "missing").status_code == 404
    assert env.client.post("/api/files/reveal", headers={"Sec-Fetch-Site": "cross-site"},
                           json={"root": env.root, "path": ""}).status_code == 403
    assert not desktop.log.exists()


@unix_desktop
@file_browser_posix
def test_a_hub_without_a_desktop_says_so(env, desktop):
    desktop.install("xdg-open", code=4)
    (env.share / "a.txt").write_bytes(b"x")
    refused = _reveal(env.client, env, "a.txt")
    assert refused.status_code == 409 and "did not start" in refused.json()["detail"]
    env.patch.delenv("DISPLAY")
    assert env.client.get("/api/files/roots").json()["reveal"] is False
    refused = _reveal(env.client, env, "a.txt")
    assert refused.json()["error"] == "no_desktop" and "without a desktop" in refused.json()["detail"]


def test_explorer_and_the_finder_are_asked_to_select_the_file(monkeypatch):
    monkeypatch.setattr(os_reveal.sys, "platform", "darwin")
    if os.name != "nt":
        assert os_reveal.commands(Path("/Users/x/a.txt")) == [["/usr/bin/open", "-R", "/Users/x/a.txt"]]
    monkeypatch.setattr(os_reveal, "os", SimpleNamespace(name="nt"))
    monkeypatch.setenv("SYSTEMROOT", r"D:\Win")
    assert os_reveal.commands(PureWindowsPath(r"C:\My files\a, b.txt")) == [r'"D:\Win\explorer.exe" /select,"C:\My files\a, b.txt"']
