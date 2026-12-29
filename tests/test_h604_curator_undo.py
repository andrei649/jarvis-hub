"""H604 / H347 — undoing a curator change gives the previous library back whole, or changes nothing.

Same path as ``test_h604_curator_pass``: the real command or authenticated route, its own
approval card, the live kernel, the real loader, usage sidecar and journal."""

import io
import shutil

import pytest

from agents.core.skills import curator_operations
from agents.core.skills.curator_authority import curator_authorize
from tests.test_h027_entrypoints import owner  # noqa: F401
from tests.test_h604_curator_pass import (  # noqa: F401
    HEADERS,
    add_skill,
    apply,
    bytes_of,
    library,
    restarted,
)


class Killed(BaseException):
    """The process died: no handler of the curator runs."""


def look(hub, operation, **args):
    """The preview, asked of the authenticated route: nothing is requested yet."""
    return hub.client.post("/api/curator/preview", json={"operation": operation, "args": args}, headers=HEADERS).json()


def undo(hub, ledger_id):
    return apply(hub, "rollback", "--ledger-id", ledger_id)


def standing(hub):
    """The library, the archive and each skill's state and pin: what an undo is judged by."""
    return (bytes_of(hub.path.parent), bytes_of(hub.operations.archive_dir) if hub.operations.archive_dir.exists() else {},
            {name: (row["state"], row["pinned"]) for name, row in hub.orch.skill_usage.list().items()},
            sorted(row["name"] for row in hub.operations._state()["archives"].values()))


def killed_after(hub, monkeypatch, moves, *argv, step="_move_tree"):
    """Approve *argv*, die once *step* was done *moves* times, and start again on what is on disk."""
    pending = hub.invoke(*argv)
    real, done = getattr(curator_operations, step), []

    def move(source, *args, **kwargs):
        out = real(source, *args, **kwargs)
        done.append(source)
        if len(done) == moves:
            raise Killed
        return out

    monkeypatch.setattr(curator_operations, step, move)
    with pytest.raises(Killed):
        hub.operations.approvals.decide(pending["card_id"], True, by="user")
        hub.operations.apply_decision(pending["card_id"], authorize=curator_authorize(hub.orch))
    monkeypatch.setattr(curator_operations, step, real)
    restarted(hub)
    hub.orch.skills.discover()
    return hub.invoke("ledger")["items"][0]


# ── an undo is final, and says so before the owner is asked ──────────────────

@pytest.mark.parametrize("argv", [("run",), ("archive", "old-notes")])
def test_undoing_the_undo_of_a_retirement_is_refused_and_never_leaves_a_skill_twice(library, argv):  # noqa: F811
    done = apply(library, *argv)
    rolled = undo(library, done["ledger_id"])
    before = standing(library)
    assert before[3] == [] and library.old.is_dir()

    refused = look(library, "rollback", ledger_id=rolled["ledger_id"])
    assert (refused["ok"], refused["reason"]) == (False, "undo_is_final")
    offered = {row["id"]: row["undoable"] for row in library.invoke("ledger")["items"]}
    assert offered == {done["ledger_id"]: False, rolled["ledger_id"]: False}
    # Nor by the copy a single undo saves first, which is also the newest backup.
    if argv[0] == "archive":
        assert look(library, "rollback", backup_id=rolled["backup_id"])["reason"] == "already_installed"
        assert look(library, "rollback")["reason"] == "already_installed"
    assert standing(library) == before

    again = apply(library, "archive", "old-notes")
    assert again["status"] == "applied" and standing(library)[3] == ["old-notes"], "retiring it again is a new act"


def test_the_plain_preview_of_an_undo_names_each_skill_and_what_happens_to_it(library):  # noqa: F811
    from agents.cli.nerva import Context, main

    class Client:
        def post(self, path, body):
            return library.client.post(path, json=body, headers=HEADERS).json()

    ran, out = apply(library, "run"), io.StringIO()
    context = Context(environ={}, out=out, err=io.StringIO(), client_factory=lambda _env: Client())
    assert main(["curator", "rollback", "--ledger-id", ran["ledger_id"], "--dry-run"], context=context) == 0
    assert "old-notes comes back from the archive" in out.getvalue()
    assert "idle-notes is no longer marked stale" in out.getvalue()


def test_every_other_undo_can_be_undone_and_redone(library):  # noqa: F811
    archived = apply(library, "archive", "old-notes")
    restored = apply(library, "restore", archived["archive_ids"][0])
    active = standing(library)
    back = undo(library, restored["ledger_id"])
    assert standing(library)[3] == ["old-notes"] and not library.old.exists()
    forth = undo(library, back["ledger_id"])
    assert standing(library) == active
    undo(library, forth["ledger_id"])
    assert standing(library)[3] == ["old-notes"] and not library.old.exists()


def test_undoing_a_restore_keeps_an_older_archive_of_the_same_name(library):  # noqa: F811
    apply(library, "archive", "old-notes")
    add_skill(library, "old-notes", idle=1, body="A second skill of that name.")
    second = apply(library, "archive", "old-notes")
    restored = apply(library, "restore", second["archive_ids"][0])
    back = undo(library, restored["ledger_id"])
    undo(library, back["ledger_id"])
    names = library.operations._state()["archives"]
    assert [row["name"] for row in names.values()] == ["old-notes"]
    folder = library.operations.archive_dir / next(iter(names))
    assert b"Read fixture data." in (folder / "SKILL.md").read_bytes(), "the first skill's bytes are still there"


@pytest.mark.parametrize("later, reason", [("edit", "rollback_conflict"), ("pin", "pinned")])
def test_undoing_a_restore_is_refused_in_the_preview_once_the_skill_moved_on(library, later, reason):  # noqa: F811
    restored = apply(library, "restore", apply(library, "archive", "old-notes")["archive_ids"][0])
    if later == "edit":
        (library.old / "SKILL.md").write_bytes((library.old / "SKILL.md").read_bytes() + b"\nMine.\n")
    else:
        apply(library, "pin", "old-notes")
    assert look(library, "rollback", ledger_id=restored["ledger_id"])["reason"] == reason


def test_undoing_a_large_pass_saves_the_usage_file_once_and_plans_each_step_once(library, monkeypatch):  # noqa: F811
    """Each save writes every skill's row, and each plan reads every file of every skill that comes back."""
    for n in range(6):
        add_skill(library, f"old-{n}", idle=200)
    before = standing(library)
    ran = apply(library, "run")
    assert len(ran["archived"]) == 7
    saves, read = [], []
    save, revision = library.orch.skill_usage._save, curator_operations._tree_revision
    monkeypatch.setattr(library.orch.skill_usage, "_save", lambda: (saves.append(1), save())[1])
    monkeypatch.setattr(curator_operations, "_tree_revision", lambda path: (read.append(path.name), revision(path))[1])
    shown = look(library, "rollback", ledger_id=ran["ledger_id"])
    assert shown["ok"] and len(read) == 7
    pending = library.client.post("/api/curator/request", json={
        "operation": "rollback", "args": {"ledger_id": ran["ledger_id"]},
        "preview_fingerprint": shown["preview_fingerprint"]}, headers=HEADERS).json()
    assert pending["status"] == "pending" and len(read) == 14, "the request measures once more, not twice"
    assert library.decide(pending["card_id"])["status"] == "applied"
    assert standing(library) == before
    assert len(saves) == 1


# ── whole, or not at all ─────────────────────────────────────────────────────

def test_a_name_in_use_again_refuses_the_undo_before_the_first_move_and_it_works_once_it_is_free(library):  # noqa: F811
    add_skill(library, "aa-notes", idle=200)
    files = bytes_of(library.path.parent)
    ran = library.operations.run_scheduled(authorize=curator_authorize(library.orch))
    assert ran["archived"] == ["aa-notes", "old-notes"] and ran["stale"] == ["idle-notes"]
    add_skill(library, "old-notes", idle=1, body="A new skill of that name.")
    before = standing(library)

    refused = look(library, "rollback", ledger_id=ran["ledger_id"])
    assert (refused["ok"], refused["reason"]) == (False, "destination_occupied")
    assert standing(library) == before
    assert library.invoke("reports", ran["report_id"])["report"]["rolled_back"] is None

    apply(library, "archive", "old-notes")
    preview = library.invoke("rollback", "--ledger-id", ran["ledger_id"], "--dry-run")
    assert {row["name"]: row["reason"] for row in preview["targets"][0]["changes"]} == {
        "aa-notes": "comes back from the archive", "old-notes": "comes back from the archive",
        "idle-notes": "is no longer marked stale"}
    assert undo(library, ran["ledger_id"])["status"] == "applied"
    assert bytes_of(library.path.parent) == files
    assert standing(library)[3] == ["old-notes"], "the newer skill stays in the archive"


@pytest.mark.parametrize("archive_lost", [False, True])
def test_a_step_that_fails_puts_every_skill_back_and_the_undo_can_be_asked_again(library, monkeypatch, archive_lost):  # noqa: F811
    add_skill(library, "aa-notes", idle=200)
    files = bytes_of(library.path.parent)
    ran = apply(library, "run")
    if archive_lost:
        shutil.rmtree(library.operations.archive_dir / ran["archive_ids"][0])
    before = standing(library)
    pending = library.invoke("rollback", "--ledger-id", ran["ledger_id"])
    real, asked = curator_operations._move_tree, []

    def full(source, dest, *args, **kwargs):
        asked.append(source)
        if len(asked) == 2:
            raise OSError("disk full")
        return real(source, dest, *args, **kwargs)

    monkeypatch.setattr(curator_operations, "_move_tree", full)
    refused = library.decide(pending["card_id"])
    monkeypatch.setattr(curator_operations, "_move_tree", real)
    assert len(asked) >= 2
    assert (refused["status"], refused["reason"]) == ("refused", "rollback_failed")
    assert standing(library) == before and not {"aa-notes", "old-notes"} & set(library.orch.skills.skills)
    assert undo(library, ran["ledger_id"])["status"] == "applied"
    assert bytes_of(library.path.parent) == files


def test_an_undo_the_process_did_not_survive_is_finished_after_the_restart(library, monkeypatch):  # noqa: F811
    add_skill(library, "aa-notes", idle=200)
    files = bytes_of(library.path.parent)
    ran = apply(library, "run")
    killed_after(library, monkeypatch, 1, "rollback", "--ledger-id", ran["ledger_id"])
    assert (library.path.parent / "aa-notes").is_dir() and not library.old.exists()
    assert undo(library, ran["ledger_id"])["status"] == "applied"
    assert bytes_of(library.path.parent) == files and standing(library)[3] == []


# ── what the owner did since stands ──────────────────────────────────────────

def test_undoing_a_pass_keeps_a_later_pin_a_later_edit_and_a_withdrawn_approval(library):  # noqa: F811
    store = library.orch.skills._approval_store
    store.approve(library.idle)
    add_skill(library, "aa-notes", idle=200)
    ran = apply(library, "run")
    apply(library, "pin", "idle-notes")
    store.revoke(library.idle)
    apply(library, "restore", next(row["id"] for row in library.invoke("list-archived")["items"] if row["name"] == "old-notes"))
    edited = (library.old / "SKILL.md").read_bytes() + b"\nMine.\n"
    (library.old / "SKILL.md").write_bytes(edited)

    assert undo(library, ran["ledger_id"])["status"] == "applied"
    assert standing(library)[2]["idle-notes"] == ("active", True)
    assert store.is_approved(library.idle) is False, "only a skill that was moved back regains its approval"
    assert (library.old / "SKILL.md").read_bytes() == edited
    assert (library.path.parent / "aa-notes").is_dir()


def test_undoing_a_pass_leaves_a_skill_that_was_retired_after_it_was_marked_stale(library):  # noqa: F811
    ran = apply(library, "run")
    apply(library, "archive", "idle-notes")
    undo(library, ran["ledger_id"])
    assert library.old.is_dir() and not library.idle.exists()
    assert standing(library)[2]["idle-notes"][0] == "archived" and standing(library)[3] == ["idle-notes"]


# ── a pass that was cut short ────────────────────────────────────────────────

def test_a_pass_cut_short_is_announced_and_stays_undoable_however_many_nights_pass(library, monkeypatch):  # noqa: F811
    monkeypatch.setattr(curator_operations, "_PASS_SNAPSHOTS", 1)
    add_skill(library, "zz-notes", idle=200)
    files = bytes_of(library.path.parent)
    crashed = killed_after(library, monkeypatch, 1, "run")
    assert crashed["status"] == "in_progress" and crashed["undoable"] is True
    cut = library.invoke("status")["cut_short"]
    assert cut == {"id": crashed["id"], "at": crashed["at"], "operation": "run"}

    night = library.operations.run_scheduled(authorize=curator_authorize(library.orch))
    assert night["archived"] == ["zz-notes"], "the next pass retires what the first did not reach"
    for _ in range(2):
        apply(library, "run")
    assert undo(library, crashed["id"])["status"] == "applied"
    assert library.old.is_dir() and not (library.path.parent / "zz-notes").exists(), "each pass gives back its own"
    assert library.invoke("status")["cut_short"] is None
    assert undo(library, night["ledger_id"])["status"] == "applied"
    assert bytes_of(library.path.parent) == files


@pytest.mark.parametrize("argv", [("run",), ("backup",), ("purge", "--days", "1")])
def test_a_journal_that_cannot_take_the_snapshot_leaves_no_tar_and_changes_nothing(library, monkeypatch, argv):  # noqa: F811
    if argv[0] == "purge":
        from tests.test_h347_curator_operator import older
        older(library, apply(library, "archive", "old-notes")["archive_ids"][0])
    pending = library.invoke(*argv)
    before = standing(library)
    listed, save = len(library.operations._state()["backups"]), library.operations._save

    def full(state):  # the row of the new backup is what no longer fits
        if len(state["backups"]) > listed:
            raise ValueError("state_full")
        save(state)

    monkeypatch.setattr(library.operations, "_save", full)
    refused = library.decide(pending["card_id"])
    assert (refused["status"], refused["reason"], refused["detail"]) == ("refused", "snapshot_failed", "state_full")
    assert list(library.operations.backup_dir.iterdir()) == []
    assert standing(library) == before and library.invoke("ledger")["items"][0]["status"] == "refused"
    assert library.invoke("status")["cut_short"] is None


# ── a whole snapshot put back ────────────────────────────────────────────────

def test_restoring_a_snapshot_says_what_it_changes_and_which_passes_it_undid(library):  # noqa: F811
    first = apply(library, "run")
    apply(library, "pin", "idle-notes")
    second = apply(library, "prune", "--days", "1")
    assert second["archived"] == ["local-curation"]
    preview = look(library, "rollback", backup_id=first["snapshot_id"])
    assert {(row["name"], row["reason"]) for row in preview["targets"][0]["changes"]} == {
        ("old-notes", "comes back"), ("local-curation", "comes back"),
        ("idle-notes", "loses its pin"), ("idle-notes", "is marked active again")}

    restored = apply(library, "rollback", "--backup-id", first["snapshot_id"])
    for ran in (first, second):
        shown = library.invoke("reports", ran["report_id"])
        assert shown["report"]["rolled_back"]["ledger_id"] == restored["ledger_id"]
        assert "Undo this pass" not in shown["markdown"]
        assert look(library, "rollback", ledger_id=ran["ledger_id"])["reason"] == "already_rolled_back"

    # That undo is whole too: both passes are in force again, and can be undone again.
    undo(library, restored["ledger_id"])
    assert standing(library)[3] == ["local-curation", "old-notes"]
    assert library.invoke("reports", first["report_id"])["report"]["rolled_back"] is None
    assert undo(library, second["ledger_id"])["status"] == "applied" and library.path.is_dir()


def test_a_snapshot_that_cannot_be_put_back_whole_leaves_the_library_as_it_was(library, monkeypatch):  # noqa: F811
    ran = apply(library, "run")
    apply(library, "pin", "idle-notes")
    before = standing(library)
    pending = library.invoke("rollback", "--backup-id", ran["snapshot_id"])
    real = library.operations._rediscover
    failed = []

    def fails_once():
        if not failed:
            failed.append(1)
            raise OSError("folder unreadable")
        real()

    monkeypatch.setattr(library.operations, "_rediscover", fails_once)
    refused = library.decide(pending["card_id"])
    assert failed and (refused["status"], refused["reason"]) == ("refused", "rollback_failed")
    assert standing(library) == before
    assert undo(library, ran["ledger_id"])["status"] == "applied" and library.old.is_dir()
