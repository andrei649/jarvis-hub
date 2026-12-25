"""H346 — what moves or edits an installed skill besides the skill store itself is recorded too.

Every act of the curator (each approved over its own card), the in-place update of a pinned
skill and what a restart puts back of one, and Nerva's own file tools: an approved
``file_write``, ``file_patch`` and ``file_delete``, and the owner's ``/rollback`` of them.
Each goes through its real entry point; an undo from the ledger returns the exact bytes.
"""

from __future__ import annotations

import shutil

import pytest

from agents.core import file_checkpoint_history, file_tools
from agents.core.file_checkpoint_history import FileCheckpointHistory
from agents.core.file_tools import FileScope, FileTools, SnapshotStore
from agents.core.paths import data_path
from agents.core.skills import loader as loader_mod
from agents.core.skills import mutation_ledger, pinned_update
from tests.platform_marks import checkpoint_history_posix
from tests.test_file_tools import _server, _Task
from tests.test_h011_checkpoint_owner_pipeline import make_pipeline, request
from tests.test_h024_pinned_update import COMMITS, NEW
from tests.test_h024_pinned_update import hub as pinned  # noqa: F401
from tests.test_h027_entrypoints import owner  # noqa: F401
from tests.test_h347_curator_operator import older
from tests.test_h604_curator_pass import add_skill, apply, bytes_of, library  # noqa: F401
from tests.test_h604_curator_undo import killed_after, undo


def entries(kind="mutation"):
    """What the ledger lists, oldest first."""
    return [e for e in reversed(mutation_ledger.ledger().history(limit=200)["entries"]) if e["type"] == kind]


def put_back(entry_id, loader=None):
    ledger = mutation_ledger.ledger()
    done = ledger.restore(entry_id, expected_current=ledger.preview(entry_id, loader=loader)["current"],
                          loader=loader, gate=lambda _action: "grant")
    assert done["ok"], done
    return done


def break_the_ledger():
    """Nothing can be recorded from here on: a file stands where its folder goes."""
    where = data_path("skill_ledger")
    shutil.rmtree(where, ignore_errors=True)
    where.parent.mkdir(parents=True, exist_ok=True)
    where.write_bytes(b"not a folder")


# ── the curator, one act at a time ───────────────────────────────────────────────────

def _archived(library, name="old-notes"):  # noqa: F811
    return apply(library, "archive", name)["archive_ids"][0]


def _purged(library):  # noqa: F811
    older(library, _archived(library))
    return apply(library, "purge", "--days", "1")


def _scheduled(library, _ready):  # noqa: F811
    done = library.operations.run_scheduled(authorize=lambda _payload: "grant")
    assert done["ok"], done


def _restored_since_a_copy(library):  # noqa: F811
    archived = _archived(library)
    saved = apply(library, "backup")["backup_id"]
    apply(library, "restore", archived)
    return saved


#: act: (what is there before it, the act, its operation in the ledger). The folders it must
#: record are the ones that differ on disk afterwards, whatever the test thinks they are.
ACTS = {
    "run": (None, lambda lib, _r: apply(lib, "run"), "curator_run"),
    "scheduled run": (None, _scheduled, "curator_run"),
    "archive": (None, lambda lib, _r: apply(lib, "archive", "old-notes"), "curator_archive"),
    "prune": (None, lambda lib, _r: apply(lib, "prune", "--days", "1"), "curator_prune"),
    "restore": (_archived, lambda lib, archived: apply(lib, "restore", archived), "curator_restore"),
    "undo of a run": (lambda lib: apply(lib, "run"), lambda lib, r: undo(lib, r["ledger_id"]), "curator_rollback"),
    "undo of an archive": (lambda lib: apply(lib, "archive", "old-notes"),
                           lambda lib, r: undo(lib, r["ledger_id"]), "curator_rollback"),
    "undo of a restore": (lambda lib: apply(lib, "restore", _archived(lib)),
                          lambda lib, r: undo(lib, r["ledger_id"]), "curator_rollback"),
    "undo of an undo": (lambda lib: undo(lib, apply(lib, "restore", _archived(lib))["ledger_id"]),
                        lambda lib, r: undo(lib, r["ledger_id"]), "curator_rollback"),
    "a saved copy from before a restore": (
        _restored_since_a_copy, lambda lib, saved: apply(lib, "rollback", "--backup-id", saved), "curator_rollback"),
    "the newest copy": (lambda lib: apply(lib, "run"), lambda lib, _r: apply(lib, "rollback"), "curator_rollback"),
}


@pytest.mark.parametrize("act", ACTS)
def test_each_skill_a_curator_act_moves_is_one_entry_that_gives_it_back(library, act):  # noqa: F811
    setup, run, operation = ACTS[act]
    ready, root = setup(library) if setup else None, library.path.parent
    before, known = bytes_of(root), {e["id"] for e in [*entries(), *entries("snapshot")]}

    run(library, ready)

    after = bytes_of(root)
    folders = {rel.split("/")[0] for rel in before.keys() ^ after.keys()}
    new = [e for e in entries() if e["id"] not in known]
    assert folders and sorted(e["folder"] for e in new) == sorted(folders)
    assert {(e["operation"], e["status"]) for e in new} == {(operation, "applied")}
    assert [e["operation"] for e in entries("snapshot") if e["id"] not in known] == [f"before_{operation}"]
    for entry in new:
        put_back(entry["id"], library.orch.skills)
    assert bytes_of(root) == before


@pytest.mark.parametrize("act", ["purge", "undo of a purge", "backup", "pin"])
def test_a_curator_act_that_moves_no_installed_skill_leaves_no_entry(library, act):  # noqa: F811
    if act != "undo of a purge":
        older(library, _archived(library))
        known = entries() + entries("snapshot")
        apply(library, *{"purge": ("purge", "--days", "1"), "backup": ("backup",), "pin": ("pin", "idle-notes")}[act])
    else:
        purged = _purged(library)
        known = entries() + entries("snapshot")
        undo(library, purged["ledger_id"])
    assert entries() + entries("snapshot") == known


@pytest.mark.parametrize("act", ["run", "restore", "undo of a run", "the newest copy"])
def test_a_curator_act_that_cannot_be_recorded_moves_nothing(library, act):  # noqa: F811
    setup, run, _operation = ACTS[act]
    ready = setup(library) if setup else None
    before = bytes_of(library.path.parent), bytes_of(library.operations.archive_dir)
    break_the_ledger()
    done = run(library, ready)
    assert (done["status"], done["reason"]) == ("refused", "ledger_unavailable")
    assert (bytes_of(library.path.parent), bytes_of(library.operations.archive_dir)) == before


def test_a_pass_the_process_did_not_survive_is_still_the_curators(library, monkeypatch):  # noqa: F811
    add_skill(library, "aa-notes", idle=200)
    before = bytes_of(library.path.parent)
    killed_after(library, monkeypatch, 1, "run")
    moved, = {e["folder"] for e in entries() if e["removed"]}
    entry, = [e for e in entries() if e["folder"] == moved]
    assert (entry["operation"], entry["status"]) == ("curator_run", "failed")
    put_back(entry["id"], library.orch.skills)
    assert bytes_of(library.path.parent) == before


def test_in_a_named_profile_what_the_hub_set_aside_is_no_skill(library, monkeypatch):  # noqa: F811
    """There the skills folder is ``<data root>/skills``, which holds the archive as well."""
    home = data_path("skills")
    shutil.copytree(library.path.parent, home)
    monkeypatch.setattr(loader_mod, "_user_skills_dir", lambda: home)
    for aside in ("archive", "discarded"):
        (home / aside / "old-notes").mkdir(parents=True)
        (home / aside / "old-notes" / "SKILL.md").write_bytes(b"x")
    with mutation_ledger.ledger().tree_pass([home / "old-notes"], "curator_archive", actor="curator"):
        (home / "old-notes").rename(home / "archive" / "moved")
    assert [e["folder"] for e in entries()] == ["old-notes"]
    assert entries("snapshot")[0]["skills"] == 4
    assert mutation_ledger.skill_folder_of(home.resolve() / "archive" / "moved" / "SKILL.md") is None


# ── a pinned skill, updated in place ─────────────────────────────────────────────────

def _lint(pinned):  # noqa: F811
    return [(e["operation"], e["origin"], e["status"]) for e in entries() if e["folder"] == "lint"]


def test_an_update_in_place_is_one_entry_and_undoing_it_returns_the_old_commit_for_review(  # noqa: F811
        pinned, monkeypatch):  # noqa: F811
    # The hub's one approval registry lies under the data root; this fixture keeps its own beside it.
    monkeypatch.setattr(mutation_ledger, "_approvals", lambda: pinned.orch.skills._approval_store)
    before, known = pinned.tree(), _lint(pinned)
    code, text = pinned.cli("update", "lint")
    assert code == 0, text
    assert _lint(pinned)[len(known):] == [("update", "acme/skills", "applied")]
    assert (pinned.target / "SKILL.md").read_bytes() == COMMITS[NEW]["skills/lint/SKILL.md"]
    new = pinned.tree()
    done = put_back(entries()[-1]["id"], pinned.orch.skills)
    old = pinned.tree()
    assert old.pop("PENDING_REVIEW") and old == before          # it was approved: so it is reviewed again
    put_back(done["entry_ids"][0], pinned.orch.skills)
    assert pinned.tree() == new


def test_an_update_the_ledger_cannot_record_moves_nothing_and_says_why(pinned):  # noqa: F811
    before = pinned.tree()
    break_the_ledger()
    answer = pinned.post_update()
    # Where the skill came from is read first, and that record is in the ledger too.
    assert (answer.status_code, answer.json()["reason"]) == (503, "lock_unavailable"), answer.text
    assert "nothing was changed" in answer.json()["error"]
    assert pinned.tree() == before and [p.name for p in pinned.skills_dir.iterdir()] == ["lint"]
    assert not list(data_path(*pinned_update.BACKUP_PARTS).glob("lint/*"))
    assert pinned.orch.skills.get_skill("lint").sandboxed is False


def test_what_a_restart_puts_back_of_a_killed_update_is_recorded(pinned, monkeypatch):  # noqa: F811
    before, known = pinned.tree(), len(_lint(pinned))

    def killed(self, stage, publish):
        """The process died between the two renames: nothing after them ran."""
        holding = pinned.skills_dir / f"{pinned_update._HOLDING_PREFIX}cut"
        holding.mkdir()
        self.target.rename(holding / "lint")
        raise RuntimeError("killed")

    with monkeypatch.context() as patch:
        patch.setattr(pinned_update.UpdatePlan, "_publish", killed)
        patch.setattr(mutation_ledger.SkillMutationLedger, "_end", lambda *_args: None)
        with pytest.raises(RuntimeError, match="killed"):
            pinned.post_update()
    assert not pinned.target.exists()

    pinned.restart()

    assert pinned.tree() == before
    assert [(row[0], row[2]) for row in _lint(pinned)[known:]] == [
        ("update", "interrupted"), ("undo_interrupted_update", "applied")]
    last = entries()[-1]
    assert (last["actor"], last["created"], last["status"]) == ("nerva", True, "applied")


def test_a_restart_that_cannot_record_leaves_the_old_folder_for_the_next_one(pinned):  # noqa: F811
    before = pinned.tree()
    holding = pinned.skills_dir / f"{pinned_update._HOLDING_PREFIX}cut"
    holding.mkdir()
    pinned.target.rename(holding / "lint")
    break_the_ledger()
    pinned.restart()
    assert not pinned.target.exists() and (holding / "lint").is_dir()
    data_path("skill_ledger").unlink()
    pinned.restart()
    assert pinned.tree() == before and not holding.exists()


# ── Nerva's own file tools ───────────────────────────────────────────────────────────

SKILL_MD = b"---\nname: alpha\ndescription: Use when testing\n---\n\nDo the thing.\r\n"


@pytest.fixture
def workshop(tmp_path, monkeypatch):
    """The owner's file root holds the skills folder and a plain file beside it."""
    monkeypatch.setenv("JARVIS_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("JARVIS_ACTION_KERNEL", "0")
    root = tmp_path / "project"
    return _skills_in(root, monkeypatch)


def _skills_in(root, monkeypatch):
    skills = root / "skills"
    (skills / "alpha" / "references").mkdir(parents=True)
    (skills / "alpha" / "SKILL.md").write_bytes(SKILL_MD)
    (skills / "alpha" / "references" / "a.md").write_bytes(b"no newline at end")
    (root / "plain.txt").write_bytes(b"plain")
    monkeypatch.setattr(loader_mod, "SKILLS_DIR", skills)
    monkeypatch.setattr(loader_mod, "_user_skills_dir", lambda: None)
    return root


async def _approved(root, tool, **args):
    """The approved card run by the real tool server, as the autonomy worker does."""
    tools = FileTools(FileScope([root]), snapshots=SnapshotStore(data_path("file_tools")), max_bytes=4096)
    server, context = _server(tools)
    return await server.execute(_Task(f"toolrpc.{tool}", {"tool": tool, "args": args, "target": tool}),
                                execution_context=context), tools


EDITS = {
    "file_write": ({"path": "skills/alpha/references/a.md", "content": "changed\n"}, "file_write"),
    "file_write of a new file": ({"path": "skills/alpha/new/deep/b.md", "content": "b\n"}, "file_write"),
    "file_write of a new skill": ({"path": "skills/beta/SKILL.md", "content": SKILL_MD.decode().replace("alpha", "beta")}, "file_write"),
    "file_patch": ({"path": "skills/alpha/SKILL.md", "old_text": "the thing", "new_text": "it twice"}, "file_write"),
    "file_delete": ({"path": "skills/alpha/references/a.md"}, "file_delete"),
}


@pytest.mark.parametrize("history", [pytest.param(True, marks=checkpoint_history_posix), False])
@pytest.mark.parametrize("edit", EDITS)
async def test_an_approved_edit_of_a_skill_file_is_one_entry_that_gives_the_bytes_back(
        workshop, monkeypatch, edit, history):
    monkeypatch.setattr(file_checkpoint_history, "HISTORY_SUPPORTED", history)
    args, operation = EDITS[edit]
    skills, before = workshop / "skills", bytes_of(workshop / "skills")
    done, _tools = await _approved(workshop, edit.split(" ")[0], **args)
    assert done["status"] == "ok", done
    after = bytes_of(skills)
    entry, = entries()
    assert after != before
    assert (entry["operation"], entry["actor"], entry["status"]) == (operation, "jarvis", "applied")
    assert entry["folder"] == args["path"].split("/")[1]
    undone = put_back(entry["id"])
    assert bytes_of(skills) == before
    put_back(undone["entry_ids"][0])
    assert bytes_of(skills) == after


@pytest.mark.parametrize("history", [pytest.param(True, marks=checkpoint_history_posix), False])
@pytest.mark.parametrize("edit", EDITS)
async def test_an_edit_of_a_skill_file_that_cannot_be_recorded_writes_no_byte(workshop, monkeypatch, edit, history):
    monkeypatch.setattr(file_checkpoint_history, "HISTORY_SUPPORTED", history)
    break_the_ledger()
    before, outcomes, real = bytes_of(workshop), [], file_tools._mutation_result

    def result(result, path, operation, outcome, **how):
        outcomes.append(outcome)
        return real(result, path, operation, outcome, **how)

    monkeypatch.setattr(file_tools, "_mutation_result", result)
    done, _tools = await _approved(workshop, edit.split(" ")[0], **EDITS[edit][0])
    assert (done["status"], done["reason"]) == ("failed", "ledger_unavailable"), done
    assert outcomes == ["refused"]
    assert bytes_of(workshop) == before and not (workshop / "skills" / "alpha" / "new").exists()


async def test_a_file_outside_the_skills_is_not_the_ledgers_business(workshop):
    break_the_ledger()                                          # not even asked
    for path in ("plain.txt", "skills/README.md", "skills/.hidden/x.md"):
        done, _tools = await _approved(workshop, "file_write", path=path, content="x")
        assert done["status"] == "ok", done
        assert (workshop / path).read_bytes() == b"x"


async def test_a_skill_edit_is_recorded_off_the_event_loop(workshop, monkeypatch):
    import threading

    where, real = [], mutation_ledger.SkillMutationLedger._scan

    def scan(self, *args, **kwargs):
        where.append(threading.current_thread() is threading.main_thread())
        return real(self, *args, **kwargs)

    monkeypatch.setattr(mutation_ledger.SkillMutationLedger, "_scan", scan)
    await _approved(workshop, "file_delete", path="skills/alpha/references/a.md")
    assert where and not any(where)


@pytest.mark.parametrize("recordable", [True, False])
async def test_putting_a_snapshot_of_a_skill_file_back_is_recorded_too(workshop, recordable):
    before = bytes_of(workshop / "skills")
    done, tools = await _approved(workshop, "file_write", path="skills/alpha/SKILL.md", content="changed")
    changed = bytes_of(workshop / "skills")
    if not recordable:
        break_the_ledger()
    assert tools.restore_snapshot(done["result"]["snapshot_ref"]) is recordable
    assert bytes_of(workshop / "skills") == (before if recordable else changed)
    if recordable:
        assert [(e["operation"], e["actor"]) for e in entries()] == [("file_write", "jarvis"), ("rollback", "owner")]


# ── the owner's /rollback ────────────────────────────────────────────────────────────

async def _rolled_back(orch, identifier):
    task_id = await request(orch, f"/rollback {identifier} --execute")
    await orch.autonomy.apply_decision(task_id, "accept", "user")
    await orch.autonomy.tick()
    return orch.autonomy_queue.get(task_id).result


async def _changed(root, snapshots, group):
    """Two skills and a plain file changed by one approved write each, or by one command."""
    names = ("skills/alpha/SKILL.md", "skills/alpha/references/a.md", "skills/beta/SKILL.md", "plain.txt")
    history = FileCheckpointHistory(snapshots, FileScope([root]))
    if group:
        capture = history.begin_scope(root, source_kind="terminal_invocation", source_key="test")
        for name in names:
            (root / name).write_bytes(b"changed")
        assert history.finish_scope(capture["id"], reaped=True)["status"] == "finished"
        return "group:" + capture["id"]
    tools = FileTools(FileScope([root]), snapshots=snapshots)
    assert (await tools.write_file({"path": str(root / names[0]), "content": "changed"}, approved=True))["ok"]
    return "file:" + str(tools.history.list_entries()[0]["id"])


@checkpoint_history_posix
@pytest.mark.parametrize("recordable", [True, False])
@pytest.mark.parametrize("group", [False, True])
async def test_the_owners_rollback_of_skill_files_is_one_entry_for_each_skill(tmp_path, monkeypatch, group, recordable):
    async with make_pipeline(tmp_path, monkeypatch) as (orch, root, snapshots, sid):
        _skills_in(root, monkeypatch)
        shutil.copytree(root / "skills" / "alpha", root / "skills" / "beta")
        before = bytes_of(root)
        identifier = await _changed(root, snapshots, group)
        changed, known = bytes_of(root), len(entries())
        if not recordable:
            break_the_ledger()
        result = await _rolled_back(orch, identifier)
        if not recordable:
            assert result["status"] != "ok" and "ledger_unavailable" in str(result)
            assert bytes_of(root) == changed and len(await orch.memory.get_history(sid)) == 4
            history = FileCheckpointHistory(snapshots, FileScope([root]))
            state = (history.list_groups() if group else history.list_entries())[0]["status"]
            assert state == ("finished" if group else "applied")          # it can be asked again
            return
        assert result["status"] == "ok", result
        assert bytes_of(root) == before
        new = [e for e in entries()[known:] if e["operation"] != "external_change"]
        assert [(e["operation"], e["actor"], e["folder"]) for e in new] == [
            ("rollback", "owner", folder) for folder in (("alpha", "beta") if group else ("alpha",))]
        for entry in new:
            put_back(entry["id"])
        assert {k: v for k, v in bytes_of(root).items() if k != "plain.txt"} == {
            k: v for k, v in changed.items() if k != "plain.txt"}
