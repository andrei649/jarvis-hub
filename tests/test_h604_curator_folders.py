"""H347 / H604 — a folder that cannot be moved, renamed or deleted never costs a skill.

A folder another program holds (Windows) or one in a read-only parent refuses its own rename and
removal while its files can still be deleted. Whatever the curator was asked to do then, each
skill is whole in its place or whole in the archive, and the answer says which. Same path as
``test_h604_curator_pass``: the authenticated route, its own approval card, the live kernel."""

import os
import shutil

import pytest

from tests.test_h027_entrypoints import owner  # noqa: F401
from tests.test_h347_curator_operator import older
from tests.test_h604_curator_pass import add_skill, apply, bytes_of, library  # noqa: F401
from tests.test_h604_curator_undo import killed_after, look, standing, undo


@pytest.fixture
def held(monkeypatch):
    """Another program is inside *folder*: it can be neither renamed nor removed; its files can."""
    def hold(folder):
        name, rename, rmdir = str(folder), os.rename, os.rmdir
        this = os.stat(folder)

        def is_held(path, dir_fd=None):      # the folder itself: a copy elsewhere may have its name
            try:
                return os.path.samestat(os.stat(path, dir_fd=dir_fd, follow_symlinks=False), this)
            except OSError:
                return False

        def no_rename(source, dest, *, src_dir_fd=None, dst_dir_fd=None):
            if is_held(source, src_dir_fd):
                raise PermissionError(13, "in use", name)
            return rename(source, dest, src_dir_fd=src_dir_fd, dst_dir_fd=dst_dir_fd)

        def no_rmdir(path, *, dir_fd=None):
            if is_held(path, dir_fd):
                raise PermissionError(32, "in use", name)
            return rmdir(path, dir_fd=dir_fd)

        monkeypatch.setattr(os, "rename", no_rename)
        monkeypatch.setattr(os, "rmdir", no_rmdir)

        def release():
            monkeypatch.setattr(os, "rename", rename)
            monkeypatch.setattr(os, "rmdir", rmdir)
        return release
    return hold


@pytest.fixture
def read_only():
    """The parent folder can be read but not written: nothing in it can be renamed or removed."""
    changed = []

    def lock(folder):
        os.chmod(folder, 0o555)
        changed.append(folder)
        return lambda: os.chmod(folder, 0o755)
    yield lock
    for folder in changed:
        os.chmod(folder, 0o755)


# ── bringing a skill back ────────────────────────────────────────────────────

@pytest.mark.parametrize("act, how", [("restore", "folder in use"), ("undo of a retirement", "folder in use"),
                                      ("undo of a pass", "folder in use"), ("snapshot", "folder in use"),
                                      ("restore", "read-only archive"), ("undo of a pass", "read-only archive")])
def test_a_skill_comes_back_whole_from_an_archive_folder_that_cannot_be_removed(library, held, read_only, act, how):  # noqa: F811
    (library.old / "notes.txt").write_text("the only copy", encoding="utf-8")
    library.orch.skills.discover()
    files = bytes_of(library.path.parent)
    ran = apply(library, "archive", "old-notes") if act in {"restore", "undo of a retirement"} else apply(library, "run")
    folder = library.operations.archive_dir / ran["archive_ids"][0]
    pending = library.invoke(*(("restore", folder.name) if act == "restore"
                               else ("rollback", "--backup-id", ran["snapshot_id"]) if act == "snapshot"
                               else ("rollback", "--ledger-id", ran["ledger_id"])))
    release = held(folder) if how == "folder in use" else read_only(library.operations.archive_dir)
    done = library.decide(pending["card_id"])
    release()
    assert done["status"] == "applied", done
    assert bytes_of(library.path.parent) == files and "old-notes" in library.orch.skills.skills
    assert library.invoke("list-archived")["items"] == []
    # What could not be deleted is deleted by the next act, and is in nobody's way until then.
    if how == "folder in use":
        assert folder.is_dir()
    apply(library, "pin", "old-notes")
    assert not folder.exists() and bytes_of(library.operations.archive_dir) == {}
    assert bytes_of(library.path.parent) == files


def test_an_undo_that_fails_after_a_copy_leaves_every_archive_whole(library, held, monkeypatch):  # noqa: F811
    add_skill(library, "aa-notes", idle=200)
    files = bytes_of(library.path.parent)
    ran = apply(library, "run")
    before = standing(library)
    pending = library.invoke("rollback", "--ledger-id", ran["ledger_id"])
    release = held(library.operations.archive_dir / ran["archive_ids"][0])
    real, failed = library.operations._rediscover, []

    def fails_once():
        if not failed:
            failed.append(1)
            raise OSError("folder unreadable")
        real()

    monkeypatch.setattr(library.operations, "_rediscover", fails_once)
    refused = library.decide(pending["card_id"])
    release()
    assert failed and (refused["status"], refused["reason"]) == ("refused", "rollback_failed")
    assert standing(library) == before
    assert undo(library, ran["ledger_id"])["status"] == "applied"
    assert bytes_of(library.path.parent) == files


def test_a_restore_that_would_take_out_a_skill_in_use_changes_nothing(library, held):  # noqa: F811
    saved = apply(library, "backup")
    archived = apply(library, "archive", "old-notes")
    back = apply(library, "rollback", "--backup-id", saved["backup_id"])
    before = standing(library)
    # Undoing that restore takes old-notes out of its place again.
    pending = library.invoke("rollback", "--ledger-id", back["ledger_id"])
    release = held(library.old)
    refused = library.decide(pending["card_id"])
    release()
    assert (refused["status"], refused["reason"], refused["detail"]) == ("refused", "rollback_failed", "folder_in_use")
    assert standing(library) == before
    assert undo(library, back["ledger_id"])["status"] == "applied"
    assert not library.old.exists() and standing(library)[3] == ["old-notes"]
    assert library.invoke("list-archived")["items"][0]["id"] == archived["archive_ids"][0]


def test_a_checked_copy_that_cannot_be_deleted_changes_no_answer_and_goes_with_the_next_act(library, monkeypatch):  # noqa: F811
    """A snapshot is unpacked once to check it; a virus scanner may still be reading that copy."""
    unlink, state = os.unlink, library.operations.state_dir

    def copies():
        return list(state.glob("curator-verify-*/**/SKILL.md"))

    def scanned(path, *, dir_fd=None):
        this = os.stat(path, dir_fd=dir_fd, follow_symlinks=False)
        if any(os.path.samestat(this, copy.stat()) for copy in copies()):
            raise PermissionError(13, "in use", str(path))
        return unlink(path, dir_fd=dir_fd)

    monkeypatch.setattr(os, "unlink", scanned)
    done = apply(library, "run")
    monkeypatch.setattr(os, "unlink", unlink)
    assert copies() and done["status"] == "applied" and not library.old.exists()
    apply(library, "pin", "local-curation")
    assert not list(state.glob("curator-verify-*"))


# ── taking a skill out ───────────────────────────────────────────────────────

@pytest.mark.parametrize("how", ["folder in use", "read-only skills"])
def test_a_skill_that_cannot_be_moved_stays_installed_and_the_pass_goes_on_and_says_so(library, held, read_only, how):  # noqa: F811
    add_skill(library, "zz-notes", idle=200)
    before = standing(library)
    single, pending = library.invoke("archive", "old-notes"), library.invoke("run")
    release = held(library.old) if how == "folder in use" else read_only(library.path.parent)
    refused = library.decide(single["card_id"])
    assert (refused["status"], refused["reason"]) == ("refused", "folder_in_use")
    assert standing(library) == before
    ran = library.decide(pending["card_id"])
    release()
    assert ran["status"] == "applied"
    if how == "folder in use":
        assert ran["archived"] == ["zz-notes"]
    kept = {row["name"]: row["code"] for row in library.invoke("reports", ran["report_id"])["report"]["kept"]}
    assert kept["old-notes"] == "folder_in_use"
    assert bytes_of(library.old) and "old-notes" not in standing(library)[3]
    assert library.invoke("status")["cut_short"] is None
    assert undo(library, ran["ledger_id"])["status"] == "applied"
    assert standing(library)[0] == before[0] and standing(library)[3] == []


def test_a_purge_keeps_the_archive_it_could_not_delete_and_names_it(library, held):  # noqa: F811
    add_skill(library, "zz-notes", idle=200)
    ran = apply(library, "run")
    for key in ran["archive_ids"]:
        older(library, key)
    first, second = ran["archive_ids"]
    pending = library.invoke("purge", "--days", "1")
    release = held(library.operations.archive_dir / first)
    done = library.decide(pending["card_id"])
    release()
    assert done["status"] == "applied" and [row["name"] for row in done["kept"]] == ["old-notes"]
    assert [row["id"] for row in library.invoke("list-archived")["items"]] == [first]
    assert not (library.operations.archive_dir / second).exists()
    assert undo(library, done["ledger_id"])["status"] == "applied"
    assert standing(library)[3] == ["old-notes", "zz-notes"]


# ── what is left in a skill's place ──────────────────────────────────────────

@pytest.mark.parametrize("act", ["restore", "undo", "snapshot"])
def test_an_emptied_folder_in_the_skills_place_is_cleared_and_anything_else_there_is_not_touched(library, act):  # noqa: F811
    files = bytes_of(library.path.parent)
    ran = apply(library, "run")
    args = {"restore": ("restore", {"archive_id": ran["archive_ids"][0]}),
            "undo": ("rollback", {"ledger_id": ran["ledger_id"]}),
            "snapshot": ("rollback", {"backup_id": ran["snapshot_id"]})}[act]
    (library.old / "__pycache__").mkdir(parents=True)
    (library.old / "__pycache__" / "x.pyc").write_bytes(b"made by itself")
    (library.old / "mine.txt").write_text("mine", encoding="utf-8")
    refused = look(library, args[0], **args[1])
    assert (refused["ok"], refused["reason"]) == (False, "folder_in_the_way")
    assert (library.old / "mine.txt").read_text(encoding="utf-8") == "mine"

    (library.old / "mine.txt").unlink()
    argv = [args[0], *(f"--{key.replace('_', '-')}" if act != "restore" else None for key in args[1]), *args[1].values()]
    assert apply(library, *[part for part in argv if part])["status"] == "applied"
    assert bytes_of(library.path.parent) == files


@pytest.mark.parametrize("damage, reason", [("lost", None), ("changed", "rollback_conflict")])
def test_a_damaged_archive_is_replaced_by_the_snapshot_only_when_nothing_in_it_is_new(library, damage, reason):  # noqa: F811
    (library.old / "notes.txt").write_text("the only copy", encoding="utf-8")
    library.orch.skills.discover()
    files = bytes_of(library.path.parent)
    ran = apply(library, "run")
    folder = library.operations.archive_dir / ran["archive_ids"][0]
    if damage == "lost":
        (folder / "notes.txt").unlink()
    else:
        (folder / "notes.txt").write_text("edited in the archive", encoding="utf-8")
    preview = look(library, "rollback", ledger_id=ran["ledger_id"])
    if reason:
        assert preview["reason"] == reason and (folder / "notes.txt").is_file()
        return
    assert {"name": "old-notes", "reason": "comes back from the snapshot"} in preview["targets"][0]["changes"]
    assert undo(library, ran["ledger_id"])["status"] == "applied"
    assert bytes_of(library.path.parent) == files and not folder.exists()


# ── the process dies around a move ───────────────────────────────────────────

@pytest.mark.parametrize("act", ["archive", "restore", "undo of a restore", "purge"])
def test_a_single_act_the_process_did_not_survive_leaves_the_skill_in_one_place_and_the_lists_readable(library, monkeypatch, act):  # noqa: F811
    files = bytes_of(library.path.parent)
    if act == "archive":
        killed_after(library, monkeypatch, 1, "archive", "old-notes")
    else:
        key = apply(library, "archive", "old-notes")["archive_ids"][0]
        if act == "restore":
            killed_after(library, monkeypatch, 1, "restore", key)
        elif act == "purge":
            older(library, key)
            killed_after(library, monkeypatch, 1, "purge", "--days", "1", step="_discard")
        else:
            restored = apply(library, "restore", key)
            killed_after(library, monkeypatch, 1, "rollback", "--ledger-id", restored["ledger_id"])
    listed = library.invoke("list-archived")["items"]
    assert library.invoke("usage")["ok"] is True
    if act == "restore":
        assert listed == [] and bytes_of(library.path.parent) == files
        return
    if act == "purge":
        assert listed == [], "what was being deleted is not offered; its bytes were saved first"
        saved = next(row["id"] for row in library.operations.read("backups")["items"] if row["reason"] == "pre-purge")
        assert apply(library, "rollback", "--backup-id", saved)["status"] == "applied"
        listed = library.invoke("list-archived")["items"]
    assert [row["name"] for row in listed] == ["old-notes"]
    library.orch.skills.skills.pop("old-notes", None)  # a new process never loaded it
    assert apply(library, "restore", listed[0]["id"])["status"] == "applied"
    assert bytes_of(library.path.parent) == files


def test_a_copy_the_process_died_in_is_never_a_skill_and_is_deleted_by_the_next_act(library):  # noqa: F811
    files = bytes_of(library.path.parent)
    half = library.path.parent / ".curator-moving-0123456789abcdef"
    shutil.copytree(library.old, half / "half-notes")
    text = (half / "half-notes" / "SKILL.md").read_text(encoding="utf-8")
    (half / "half-notes" / "SKILL.md").write_text(text.replace("old-notes", "half-notes"), encoding="utf-8")
    library.orch.skills.discover()
    assert "half-notes" not in library.orch.skills.skills
    apply(library, "pin", "old-notes")
    assert bytes_of(library.path.parent) == files


# ── a pass that was cut short gives back only its own ────────────────────────

def test_undoing_a_pass_cut_short_leaves_a_skill_it_never_reached_as_the_owner_left_it(library, monkeypatch):  # noqa: F811
    add_skill(library, "zz-notes", idle=200)
    crashed = killed_after(library, monkeypatch, 1, "run")
    shutil.rmtree(library.path.parent / "zz-notes")
    library.orch.skill_usage.forget("zz-notes")
    library.orch.skills.skills.pop("zz-notes")
    preview = look(library, "rollback", ledger_id=crashed["id"])
    assert {row["name"] for row in preview["targets"][0]["changes"]} == {"old-notes", "idle-notes"}
    undo(library, crashed["id"])
    assert library.old.is_dir() and not (library.path.parent / "zz-notes").exists()


def test_two_passes_cut_short_are_undone_one_by_one(library, monkeypatch):  # noqa: F811
    add_skill(library, "zz-notes", idle=200)
    files = bytes_of(library.path.parent)
    first, second = (killed_after(library, monkeypatch, 1, "run") for _ in range(2))
    assert standing(library)[3] == ["old-notes", "zz-notes"]
    undo(library, first["id"])
    assert library.old.is_dir() and not (library.path.parent / "zz-notes").exists()
    assert library.invoke("status")["cut_short"]["id"] == second["id"]
    undo(library, second["id"])
    assert bytes_of(library.path.parent) == files and library.invoke("status")["cut_short"] is None


def test_a_skill_the_owner_restored_and_then_deleted_does_not_come_back_with_the_pass(library):  # noqa: F811
    ran = apply(library, "run")
    apply(library, "restore", ran["archive_ids"][0])
    shutil.rmtree(library.old)
    library.orch.skills.skills.pop("old-notes")
    assert undo(library, ran["ledger_id"])["status"] == "applied"
    assert not library.old.exists() and standing(library)[2]["idle-notes"][0] == "active"


# ── undo is offered where it works ───────────────────────────────────────────

def test_undo_is_offered_exactly_where_the_hub_takes_it_or_names_what_the_owner_can_clear(library):  # noqa: F811
    ran = apply(library, "run")
    older(library, ran["archive_ids"][0])
    apply(library, "purge", "--days", "1")
    undo(library, ran["ledger_id"])
    single = apply(library, "archive", "old-notes")
    apply(library, "restore", single["archive_ids"][0])
    for argv in (("pin", "idle-notes"), ("unpin", "idle-notes"), ("pause",), ("resume",), ("archive", "idle-notes")):
        last = apply(library, *argv)
    add_skill(library, "idle-notes", idle=1, body="A new skill of that name.")
    rows = library.invoke("ledger")["items"]
    said = {row["id"]: look(library, "rollback", ledger_id=row["id"]) for row in rows}
    shown = [(row["operation"], row["undoable"], said[row["id"]].get("reason")) for row in rows]
    assert shown == [("archive", True, "destination_occupied"), ("resume", True, None),
                     ("pause", False, "rollback_superseded"), ("unpin", True, None),
                     ("pin", False, "rollback_superseded"), ("restore", True, None),
                     ("archive", False, "nothing_to_undo"), ("rollback", False, "undo_is_final"),
                     ("purge", False, "already_installed"), ("run", False, "already_rolled_back")]
    assert rows[0]["id"] == last["ledger_id"]
    assert [row["undoable"] for row in library.invoke("reports")["items"]] == [False]
