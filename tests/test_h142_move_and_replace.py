"""H142 — a taken name is the owner's choice, and no choice loses a file.

The Files page uploads and moves inside the approved folders. A name that is taken is shown with the
file that has it; the owner keeps both, or replaces exactly the file that was shown, and the replaced
one is in the trash of the computer. Through the routes, a real task queue and the worker."""
from __future__ import annotations

import asyncio
import errno
import os
import stat
import threading
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import unquote
from zoneinfo import ZoneInfo

import pytest

from agents.core import file_browser as fb
from agents.core import os_trash
from tests.platform_marks import file_browser_posix

ADMIN = {"X-Admin-Token": "adm-h142"}

#: The real Recycle Bin is not a test's to fill; tests/test_h184_reveal_and_trash.py has one test that does.
own_trash_folder = pytest.mark.skipif(
    not hasattr(os, "getuid"), reason="windows-lane os-posix-api: the test reads the freedesktop.org trash folder")


@pytest.fixture
def env(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient

    from agents import web
    from agents.core.autonomy.policy import AutonomyPolicy
    from agents.core.autonomy.queue import TaskQueue
    from agents.core.autonomy.worker import AutonomyWorker, InterruptBudget
    from agents.core.routers import files as files_router

    (tmp_path / "data").mkdir()
    share, archive = tmp_path / "share", tmp_path / "archive"
    share.mkdir()
    archive.mkdir()
    monkeypatch.setenv("JARVIS_HOME", str(tmp_path / "data"))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "xdg"))
    monkeypatch.setattr(os_trash.sys, "platform", "linux" if os.name != "nt" else "win32")
    for name in ("JARVIS_TASK_MEDIATION", "NERVA_TASK_MEDIATION", "NERVA_FILE_BROWSER_DIRS",
                 "NERVA_FILE_BROWSER_MAX_BYTES", "JARVIS_FILE_BROWSER_MAX_BYTES"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("JARVIS_FILE_BROWSER_DIRS", os.pathsep.join((str(share), str(archive))))
    queue = TaskQueue(db_path=str(tmp_path / "q.db")).initialize()
    worker = AutonomyWorker(queue, policy=AutonomyPolicy(cap_per_action=50, daily_ceiling=200),
                            budget=InterruptBudget(per_day=4))
    orch = SimpleNamespace(autonomy=worker, audit=None)
    monkeypatch.setattr(web, "ADMIN_TOKEN", ADMIN["X-Admin-Token"])
    monkeypatch.setattr(web.app, "dependency_overrides", {})
    monkeypatch.setattr(files_router, "get_orch", lambda: orch)
    roots = {root.label: root.id for root in fb.roots()}
    yield SimpleNamespace(client=TestClient(web.app), queue=queue, worker=worker, orch=orch, share=share.resolve(),
                          archive=archive.resolve(), a=roots["share"], b=roots["archive"],
                          trash=tmp_path / "xdg" / "Trash", tmp=tmp_path, patch=monkeypatch)
    queue.close()


def _upload(env, name, data, **more):
    return env.client.put("/api/files/upload", headers=ADMIN, params={"root": env.a, "name": name, **more}, content=data)


def _move(env, path, to="archive", to_path="", **more):
    return env.client.post("/api/files/move", headers=ADMIN, json={
        "root": env.a, "path": path, "to_root": env.b if to == "archive" else env.a, "to_path": to_path, **more})


def _accept(env, task_id):
    from agents.core.autonomy import irreversible

    asyncio.run(env.worker.apply_decision(task_id, "accept", decided_by="admin"))
    return asyncio.run(irreversible.execute(env.queue.get(task_id), orch=env.orch))


def _trashed(env):
    """Every file in the trash, by the place it came from."""
    out = {}
    for info in sorted((env.trash / "info").glob("*.trashinfo")) if env.trash.exists() else ():
        came_from = unquote(info.read_text(encoding="ascii").split("Path=")[1].split("\n")[0])
        out[came_from] = (env.trash / "files" / info.name.removesuffix(".trashinfo")).read_bytes()
    return out


# ── upload ─────────────────────────────────────────────────────────────────────

@own_trash_folder
@file_browser_posix
def test_an_upload_onto_a_taken_name_shows_the_file_and_replaces_it_only_with_its_mark(env):
    (env.share / "notes.txt").write_bytes(b"the first text")
    os.chmod(env.share / "notes.txt", 0o644)
    asked = _upload(env, "notes.txt", b"second")
    assert asked.status_code == 409 and asked.json()["error"] == "exists"
    there = asked.json()["existing"]
    assert there["path"] == "notes.txt" and there["size"] == 14 and there["kind"] == "file"
    assert there["modified"] == pytest.approx((env.share / "notes.txt").stat().st_mtime)
    assert asked.json()["can_replace"] is True and asked.json()["free_name"] == "notes (2).txt"
    assert (env.share / "notes.txt").read_bytes() == b"the first text"

    done = _upload(env, "notes.txt", b"second", replace=there["mark"])
    assert done.status_code == 201, done.text
    assert (env.share / "notes.txt").read_bytes() == b"second"
    assert stat.S_IMODE((env.share / "notes.txt").stat().st_mode) == 0o644, "it keeps who may read it"
    assert _trashed(env) == {str(env.share / "notes.txt"): b"the first text"}
    assert Path(done.json()["replaced_kept_in"]).read_bytes() == b"the first text"

    # The mark was for the first text. The same one again is not a yes to lose the second.
    again = _upload(env, "notes.txt", b"third", replace=there["mark"])
    assert again.status_code == 409 and again.json()["error"] == "changed_since_request"
    assert (env.share / "notes.txt").read_bytes() == b"second"
    third = _upload(env, "notes.txt", b"third", replace=again.json()["existing"]["mark"])
    assert third.status_code == 201
    assert sorted(p.read_bytes() for p in (env.trash / "files").iterdir()) == [b"second", b"the first text"]


@file_browser_posix
def test_an_upload_can_keep_both_files(env):
    (env.share / "notes.txt").write_bytes(b"one")
    (env.share / "notes (2).txt").write_bytes(b"two")
    done = _upload(env, "notes.txt", b"three", keep_both=True)
    assert done.status_code == 201 and done.json()["path"] == "notes (3).txt"
    assert [(env.share / n).read_bytes() for n in ("notes.txt", "notes (2).txt", "notes (3).txt")] == [b"one", b"two", b"three"]
    assert _upload(env, "new.txt", b"x", keep_both=True).json()["path"] == "new.txt"


@file_browser_posix
def test_a_folder_is_never_replaced_and_a_place_without_a_trash_replaces_nothing(env):
    (env.share / "docs").mkdir()
    asked = _upload(env, "docs", b"x").json()
    assert asked["can_replace"] is False
    refused = _upload(env, "docs", b"x", replace=asked["existing"]["mark"])
    assert refused.status_code == 409 and (env.share / "docs").is_dir()

    (env.share / "a.txt").write_bytes(b"old")
    mark = _upload(env, "a.txt", b"new").json()["existing"]["mark"]
    env.patch.setattr(os_trash, "refusal", lambda *_a: "there is none")
    asked = _upload(env, "a.txt", b"new", replace=mark)
    assert asked.status_code == 409 and asked.json()["error"] == "no_trash" and "there is none" in asked.json()["detail"]
    assert (env.share / "a.txt").read_bytes() == b"old"
    assert sorted(p.name for p in env.share.iterdir()) == ["a.txt", "docs"]


@own_trash_folder
@file_browser_posix
def test_a_file_changed_while_its_replacement_was_sent_is_kept(env):
    target = env.share / "a.txt"
    target.write_bytes(b"old")
    mark = _upload(env, "a.txt", b"new").json()["existing"]["mark"]
    flush = fb.Upload._flush

    def changed(self):
        target.write_bytes(b"written meanwhile")
        flush(self)

    env.patch.setattr(fb.Upload, "_flush", changed)
    refused = _upload(env, "a.txt", b"new", replace=mark)
    assert refused.status_code == 409 and refused.json()["error"] == "changed_since_request"
    assert target.read_bytes() == b"written meanwhile" and [p.name for p in env.share.iterdir()] == ["a.txt"]
    assert _trashed(env) == {}


@own_trash_folder
@file_browser_posix
def test_a_replace_that_fails_at_the_last_step_puts_the_old_file_back(env):
    (env.share / "a.txt").write_bytes(b"old")
    mark = _upload(env, "a.txt", b"new").json()["existing"]["mark"]

    def full(self):
        raise fb.FileBrowserError("unwritable")

    env.patch.setattr(fb.Upload, "_publish", full)
    assert _upload(env, "a.txt", b"new", replace=mark).status_code == 500
    assert (env.share / "a.txt").read_bytes() == b"old" and _trashed(env) == {}


@own_trash_folder
@file_browser_posix
def test_the_emergency_stop_refuses_a_replace(env):
    from agents.core.security.capability import KillSwitch

    env.patch.setenv("JARVIS_ACTION_KERNEL", "1")
    env.orch.kill_switch = KillSwitch(env.tmp / "kill_switch.json")
    (env.share / "a.txt").write_bytes(b"old")
    mark = _upload(env, "a.txt", b"new").json()["existing"]["mark"]
    env.orch.kill_switch.engage(reason="test")
    refused = _upload(env, "a.txt", b"new", replace=mark)
    assert refused.status_code == 403 and refused.json()["error"] == "stopped"
    assert (env.share / "a.txt").read_bytes() == b"old" and _trashed(env) == {}
    env.orch.kill_switch.disengage()
    assert _upload(env, "a.txt", b"new", replace=mark).status_code == 201


@own_trash_folder
@file_browser_posix
def test_one_mark_is_one_yes_also_when_two_uploads_send_it_at_once(env):
    (env.share / "a.txt").write_bytes(b"old")
    mark = _upload(env, "a.txt", b"x").json()["existing"]["mark"]
    trash, second = os_trash.trash, []

    def trash_while_another_upload_runs(*args, **more):
        if not second:
            other = threading.Thread(target=lambda: second.append(_upload(env, "a.txt", b"second", replace=mark)))
            second.append(other)
            other.start()
            other.join(0.4)
        return trash(*args, **more)

    env.patch.setattr(os_trash, "trash", trash_while_another_upload_runs)
    first = _upload(env, "a.txt", b"first", replace=mark)
    second[0].join()
    assert (first.status_code, second[1].status_code) == (201, 409)
    assert (env.share / "a.txt").read_bytes() == b"first" and _trashed(env) == {str(env.share / "a.txt"): b"old"}


def test_a_replace_is_refused_when_the_kernel_cannot_be_asked(env):
    from agents.core.routers import files as files_router

    env.patch.setenv("JARVIS_ACTION_KERNEL", "1")
    env.patch.setattr(files_router, "get_orch", lambda: None)
    refused = _upload(env, "a.txt", b"new", replace="a" * 32)
    assert refused.status_code == 403 and refused.json()["error"] == "stopped"


# ── move ───────────────────────────────────────────────────────────────────────

@file_browser_posix
def test_a_move_goes_to_another_approved_folder_after_the_owners_yes(env):
    (env.share / "docs").mkdir()
    (env.share / "docs" / "plan.md").write_bytes(b"plan")
    (env.archive / "2026").mkdir()
    asked = _move(env, "docs/plan.md", to_path="2026")
    assert asked.status_code == 202, asked.text
    assert (env.share / "docs" / "plan.md").exists() and not list((env.archive / "2026").iterdir())
    task = env.queue.get(asked.json()["pending"])
    assert task.title == "Move docs/plan.md from share to archive/2026/plan.md" and task.risk_tier == 3
    assert _move(env, "docs/plan.md", to_path="2026").json() == {"pending": task.id, "existing": True}
    other = _move(env, "docs/plan.md", to_path="").json()
    assert "existing" not in other and other["pending"] != task.id, "another destination is another card"
    assert _accept(env, task.id)["status"] == "ok"
    assert (env.archive / "2026" / "plan.md").read_bytes() == b"plan" and not (env.share / "docs" / "plan.md").exists()
    assert _accept(env, other["pending"]) == {"status": "refused", "reason": "changed_since_request"}
    # A folder goes with everything in it.
    (env.share / "docs" / "more.txt").write_bytes(b"more")
    assert _accept(env, _move(env, "docs", to_path="2026").json()["pending"])["status"] == "ok"
    assert (env.archive / "2026" / "docs" / "more.txt").read_bytes() == b"more" and not (env.share / "docs").exists()


@own_trash_folder
@file_browser_posix
def test_a_move_onto_a_taken_name_needs_the_owners_choice_and_loses_nothing(env):
    (env.share / "a.txt").write_bytes(b"mine")
    (env.archive / "a.txt").write_bytes(b"theirs, longer")
    asked = _move(env, "a.txt")
    assert asked.status_code == 409 and asked.json()["existing"]["size"] == 14 and asked.json()["free_name"] == "a (2).txt"
    assert env.queue.pending_decisions() == []

    both = _move(env, "a.txt", on_conflict="keep_both").json()["pending"]
    assert env.queue.get(both).title.endswith("to archive/a (2).txt"), "the card names the name it will have"
    assert _accept(env, both)["status"] == "ok"
    assert {p.name: p.read_bytes() for p in env.archive.iterdir()} == {"a.txt": b"theirs, longer", "a (2).txt": b"mine"}

    (env.share / "a.txt").write_bytes(b"mine again")
    noon = 1_782_907_200        # 2026-07-01 12:00 UTC
    os.utime(env.archive / "a.txt", (noon, noon))
    env.patch.setattr("agents.core.owner_clock.zone", lambda: ZoneInfo("Europe/Bucharest"))
    card = env.queue.get(_move(env, "a.txt", on_conflict="replace").json()["pending"])
    assert "Replace archive/a.txt (14 B, changed 2026-07-01 15:00; it goes to the trash)" in card.title    # on the owner's clock
    assert (env.archive / "a.txt").read_bytes() == b"theirs, longer"
    result = _accept(env, card.id)
    assert result["status"] == "ok" and Path(result["replaced_kept_in"]).read_bytes() == b"theirs, longer"
    assert (env.archive / "a.txt").read_bytes() == b"mine again" and not (env.share / "a.txt").exists()


@own_trash_folder
@file_browser_posix
def test_what_changed_between_the_card_and_the_yes_is_left_alone(env):
    (env.share / "a.txt").write_bytes(b"mine")
    (env.archive / "a.txt").write_bytes(b"theirs")
    replace = _move(env, "a.txt", on_conflict="replace").json()["pending"]
    (env.archive / "a.txt").write_bytes(b"theirs, edited since")
    assert _accept(env, replace) == {"status": "refused", "reason": "changed_since_request"}
    (env.share / "b.txt").write_bytes(b"b")
    plain = _move(env, "b.txt").json()["pending"]
    (env.archive / "b.txt").write_bytes(b"arrived since")
    assert _accept(env, plain) == {"status": "refused", "reason": "exists"}
    assert {p.name: p.read_bytes() for p in (*env.share.iterdir(), *env.archive.iterdir()) if p.parent == env.share} == {
        "a.txt": b"mine", "b.txt": b"b"}
    assert {p.name: p.read_bytes() for p in env.archive.iterdir()} == {"a.txt": b"theirs, edited since", "b.txt": b"arrived since"}
    assert _trashed(env) == {}


@file_browser_posix
def test_a_move_stays_inside_the_rules_of_the_browser(env):
    (env.share / "docs" / "deep").mkdir(parents=True)
    (env.share / "docs" / "a.txt").write_bytes(b"a")
    (env.share / "id_rsa").write_bytes(b"k")
    outside = env.tmp / "outside"
    outside.mkdir()

    def said(path, **more):
        answer = _move(env, path, **more)
        return answer.status_code, answer.json().get("error")

    assert said("docs", to="share", to_path="docs/deep") == (400, "into_itself")
    assert said("docs/a.txt", to="share", to_path="docs") == (409, "same_place")
    assert said("id_rsa") == (403, "denied_name") and said("docs/a.txt", to_path="../outside")[0] in (400, 403)
    assert said("docs/a.txt", to_path="nowhere") == (404, "not_found")
    assert env.client.post("/api/files/move", headers=ADMIN, json={
        "root": env.a, "path": "docs/a.txt", "to_root": "r000000000000", "to_path": ""}).status_code == 404
    assert env.client.post("/api/files/move", json={"root": env.a, "path": "docs/a.txt", "to_root": env.b}).status_code in (401, 403)
    if os.name != "nt":
        (env.archive / "way-out").symlink_to(outside)
        assert said("docs/a.txt", to_path="way-out") == (403, "symlink")
        (env.share / "link").symlink_to(outside)
        assert said("link") == (403, "symlink")
        os.link(env.share / "docs" / "a.txt", env.share / "docs" / "other-name.txt")
        assert said("docs/a.txt") == (403, "hard_link")
    assert env.queue.pending_decisions() == [] and not list(outside.iterdir())


@own_trash_folder
@file_browser_posix
def test_a_file_moves_to_another_disk_whole_and_the_original_goes_last(env):
    """A second disk is what the hub sees as another device number; the copy itself is real."""
    real = fb._folder_identity

    def other_disk(root, parts):
        found = real(root, parts)
        return {**found, "dev": found["dev"] + 1} if root.label == "archive" else found

    env.patch.setattr(fb, "_folder_identity", other_disk)
    data = os.urandom(3 * 1024 * 1024 + 7)
    (env.share / "big.bin").write_bytes(data)
    os.utime(env.share / "big.bin", ns=(10**18, 10**18))
    (env.archive / "big.bin").write_bytes(b"before")
    card = env.queue.get(_move(env, "big.bin", on_conflict="replace").json()["pending"])
    assert "copied there first" in card.payload["preview"]["other_disk"]
    assert _accept(env, card.id)["status"] == "ok"
    moved = env.archive / "big.bin"
    assert moved.read_bytes() == data and moved.stat().st_mtime_ns == 10**18 and not (env.share / "big.bin").exists()
    assert _trashed(env) == {str(moved): b"before"} and [p.name for p in env.archive.iterdir()] == ["big.bin"]

    (env.share / "docs").mkdir()
    assert _move(env, "docs").json()["error"] == "other_disk"

    # A disk that is full in the middle: the original stays, and no half file is left.
    (env.share / "more.bin").write_bytes(data)
    card = _move(env, "more.bin").json()["pending"]
    env.patch.setattr(fb.Upload, "write", lambda *_a: (_ for _ in ()).throw(fb.FileBrowserError("unwritable")))
    assert _accept(env, card) == {"status": "refused", "reason": "unwritable"}
    assert (env.share / "more.bin").read_bytes() == data and [p.name for p in env.archive.iterdir()] == ["big.bin"]


@own_trash_folder
@file_browser_posix
@pytest.mark.parametrize("taken", [False, True])
def test_a_file_that_cannot_leave_its_folder_leaves_both_ends_as_they_were(env, taken):
    """A folder this account may only read: a name can be added elsewhere, and the old one cannot go."""
    folder = env.share / "read only"
    folder.mkdir()
    (folder / "a.txt").write_bytes(b"mine")
    if taken:
        (env.archive / "a.txt").write_bytes(b"theirs")
    card = _move(env, "read only/a.txt", on_conflict="replace").json()["pending"]
    unlink, only_read = os.unlink, folder.stat().st_ino

    def refused_there(name, *, dir_fd=None):
        if dir_fd is not None and os.fstat(dir_fd).st_ino == only_read:
            raise PermissionError(errno.EACCES, "read only")
        unlink(name, dir_fd=dir_fd)

    env.patch.setattr(fb.os, "unlink", refused_there)
    assert _accept(env, card) == {"status": "refused", "reason": "unwritable"}
    assert (folder / "a.txt").read_bytes() == b"mine" and (folder / "a.txt").stat().st_nlink == 1
    assert [p.read_bytes() for p in env.archive.iterdir()] == ([b"theirs"] if taken else []) and _trashed(env) == {}


@own_trash_folder
@file_browser_posix
def test_two_moves_to_one_name_never_write_over_each_other(env):
    (env.share / "one").mkdir()
    (env.share / "one" / "a.txt").write_bytes(b"1")
    (env.share / "a.txt").write_bytes(b"2")
    first, second = _move(env, "a.txt").json()["pending"], _move(env, "one/a.txt").json()["pending"]
    assert _accept(env, first)["status"] == "ok" and _accept(env, second) == {"status": "refused", "reason": "exists"}
    assert (env.archive / "a.txt").read_bytes() == b"2" and (env.share / "one" / "a.txt").read_bytes() == b"1"


@file_browser_posix
def test_a_card_that_the_browser_did_not_make_moves_nothing(env):
    (env.share / "a.txt").write_bytes(b"a")
    good = env.queue.get(_move(env, "a.txt").json()["pending"]).payload
    for bad in ({"new_name": "../../x"}, {"new_name": "id_rsa"}, {"dest_path": "../.."}, {"dest_root_path": "/"},
                {"source": None}, {"replaces": "yes"}, {"op": "delete"}):
        assert fb.apply_payload({**good, **bad}, kind="files.move")["status"] == "refused", bad
    assert fb.apply_payload(good, kind="files.rename")["status"] == "refused"
    assert (env.share / "a.txt").exists() and not list(env.archive.iterdir())
