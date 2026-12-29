"""H604 / H347 — a hub that dies while a skill backup is restored leaves every skill in a place the
owner can see, and one damaged archive does not hide the others.

Same path as ``test_h604_curator_pass``: the real command or authenticated route, its own approval card,
the live kernel, the real loader, usage sidecar and journal. ``Killed`` ends an act the way a dead
process does: no handler of the curator runs, and only what is on disk is left."""

import os
import shutil

import pytest

from agents.core.skills.curator_authority import curator_authorize
from tests.test_h027_entrypoints import owner  # noqa: F401
from tests.test_h604_curator_pass import add_skill, apply, bytes_of, library, restarted  # noqa: F401
from tests.test_h604_curator_undo import Killed, look, standing, undo


def dies(hub, monkeypatch, point, *argv):
    """Approve *argv* and die at the *point*-th change on disk, by turns before and after it is made;
    then start again on what is there. False: it had fewer changes, and is done."""
    pending = hub.invoke(*argv)
    hub.operations.approvals.decide(pending["card_id"], True, by="user")
    seen = []

    def counted(real):
        def change(*args, **kwargs):
            seen.append(real)
            if len(seen) == (point + 1) // 2 and point % 2:
                raise Killed
            out = real(*args, **kwargs)
            if len(seen) == point // 2 and not point % 2:
                raise Killed
            return out
        return change

    with monkeypatch.context() as patch:
        for module, name in ((os, "rename"), (os, "replace"), (shutil, "rmtree")):
            patch.setattr(module, name, counted(getattr(module, name)))
        try:
            hub.operations.apply_decision(pending["card_id"], authorize=curator_authorize(hub.orch))
            died = False
        except Killed:
            died = True
    restarted(hub)
    hub.orch.skills.discover()
    return died


@pytest.mark.parametrize("since", ["restored since the backup", "retired since the backup"])
def test_a_restore_the_hub_died_in_puts_every_skill_back_or_says_it_is_done(library, monkeypatch, since):  # noqa: F811
    if since.startswith("restored"):
        key = apply(library, "archive", "old-notes")["archive_ids"][0]
        backup = apply(library, "backup")["backup_id"]
        apply(library, "restore", key)
    else:
        backup = apply(library, "backup")["backup_id"]
        apply(library, "archive", "old-notes")
    before, seen, point = standing(library), set(), 0
    while True:
        point += 1
        known = library.invoke("ledger")["total"]
        died = dies(library, monkeypatch, point, "rollback", "--backup-id", backup)
        listed, usage = library.invoke("list-archived"), library.invoke("usage")
        assert listed["ok"] is usage["ok"] is True, point
        shelved = [row for row in listed["items"] if row["name"] == "old-notes"]
        assert len(shelved) == 1 - library.old.is_dir() and not any(row["damaged"] for row in shelved), (point, listed)
        # As it was, or done; never in between, and the journal says which.
        journal, now = library.invoke("ledger"), standing(library)
        if journal["total"] == known:           # it died before it wrote what it was about to do
            assert now == before, point
            continue
        last = journal["items"][0]
        differs = [index for index in range(4) if now[index] != before[index]]
        assert last["status"] == ("applied" if differs else "refused"), (
            point, last["status"], differs, [(sorted(map(str, before[i])), sorted(map(str, now[i]))) for i in differs[:2]])
        assert last["status"] == "applied" or last["reason"] == "hub_stopped", last
        seen.add(last["status"])
        if not died:
            break
        if now != before:                       # done: undo it, as the owner can
            undo(library, last["id"])
            assert standing(library)[0] == before[0], point
            before = standing(library)
    assert seen == {"refused", "applied"} and point > 12, (seen, point)
    assert standing(library)[3] == (["old-notes"] if since.startswith("restored") else [])
    assert not list(library.operations.state_dir.glob("curator-rollback-*/superseded-skills/*"))


def test_a_skill_whose_place_was_taken_meanwhile_goes_to_the_archive(library, monkeypatch):  # noqa: F811
    key = apply(library, "archive", "old-notes")["archive_ids"][0]
    backup = apply(library, "backup")["backup_id"]
    apply(library, "restore", key)
    mine = bytes_of(library.old)
    pending = library.invoke("rollback", "--backup-id", backup)
    library.operations.approvals.decide(pending["card_id"], True, by="user")
    real = os.rename

    def last_of_it(source, dest, *args, **kwargs):
        real(source, dest, *args, **kwargs)
        if "superseded-skills" in str(dest):
            raise Killed

    with monkeypatch.context() as patch:
        patch.setattr(os, "rename", last_of_it)
        with pytest.raises(Killed):
            library.operations.apply_decision(pending["card_id"], authorize=curator_authorize(library.orch))
    assert not library.old.exists()
    add_skill(library, "old-notes", idle=1, body="A new skill of that name.")
    restarted(library)
    rows = [row for row in library.invoke("list-archived")["items"] if "its place was taken" in row["reason"]]
    assert [row["name"] for row in rows] == ["old-notes"]
    assert bytes_of(library.operations.archive_dir / rows[0]["id"]) == mine
    assert b"A new skill of that name." in (library.old / "SKILL.md").read_bytes()


# ── one damaged archive ──────────────────────────────────────────────────────

def damaged(hub, how):
    folder = hub.operations.archive_dir / apply(hub, "archive", "old-notes")["archive_ids"][0]
    shutil.rmtree(folder) if how == "missing" else (folder / "SKILL.md").write_text("cut", encoding="utf-8")
    return folder.name


@pytest.mark.parametrize("how", ["missing", "changed"])
def test_one_damaged_archive_is_listed_as_damaged_and_hides_nothing(library, how):  # noqa: F811
    add_skill(library, "zz-notes", idle=1)
    whole = apply(library, "archive", "zz-notes")["archive_ids"][0]
    key = damaged(library, how)
    assert {row["id"]: row["damaged"] for row in library.invoke("list-archived")["items"]} == {whole: False, key: True}
    shown = {row.get("archive_id"): row.get("damaged") for row in library.invoke("usage")["items"]}
    assert shown[whole] is False and shown[key] is True
    assert look(library, "restore", archive_id=key)["ok"] is False

    # A backup is still made. It names what is not in it, and can be restored.
    preview = library.invoke("backup", "--dry-run")
    assert [(row["name"], row["code"]) for row in preview["kept"]] == [("old-notes", "archive_damaged")]
    saved = apply(library, "backup")
    assert saved["kept"][0]["id"] == key
    apply(library, "restore", whole)
    assert apply(library, "rollback", "--backup-id", saved["backup_id"])["status"] == "applied"
    assert {row["id"] for row in library.invoke("list-archived")["items"]} == {whole, key}


@pytest.mark.parametrize("how", ["missing", "changed"])
def test_a_damaged_archive_is_purged_only_when_it_is_named(library, how):  # noqa: F811
    key = damaged(library, how)
    state = library.operations._state()
    state["archives"][key]["at"] = "2025-01-01T00:00:00+00:00"
    library.operations._save(state)
    assert look(library, "purge", days=1)["reason"] == "no_targets"
    done = apply(library, "purge", "--archive-id", key, "--days", "1")
    assert done["status"] == "applied" and library.invoke("list-archived")["items"] == []
    assert not (library.operations.archive_dir / key).exists()
    if how == "missing":
        assert "backup_id" not in done, "there was nothing to save"
        return
    # What was left of it was saved as it was, and the purge can be undone.
    undo(library, done["ledger_id"])
    [row] = library.invoke("list-archived")["items"]
    assert row["damaged"] is False and (library.operations.archive_dir / row["id"] / "SKILL.md").read_text() == "cut"


# ── an undo says what it leaves alone ────────────────────────────────────────

def test_the_undo_of_a_pass_names_a_skill_it_does_not_bring_back(library):  # noqa: F811
    add_skill(library, "zz-notes", idle=200)
    ran = apply(library, "run")
    state = library.operations._state()
    for row in state["archives"].values():
        row["at"] = "2025-01-01T00:00:00+00:00"
    library.operations._save(state)
    for folder in library.operations.archive_dir.iterdir():
        os.utime(folder, (1, 1))
    apply(library, "purge", "--days", "1")
    add_skill(library, "old-notes", idle=1, body="A new skill of that name.")
    preview = look(library, "rollback", ledger_id=ran["ledger_id"])
    assert {row["name"] for row in preview["targets"][0]["changes"]} == {"zz-notes", "idle-notes"}
    [left] = preview["kept"]
    assert left["name"] == "old-notes" and "another skill has its name now" in left["reason"]
    pending = library.invoke("rollback", "--ledger-id", ran["ledger_id"])
    assert "old-notes does not come back" in library.operations.approvals.get(pending["card_id"])["summary"]
    assert library.decide(pending["card_id"])["kept"] == [left]
    assert b"A new skill of that name." in (library.old / "SKILL.md").read_bytes()
