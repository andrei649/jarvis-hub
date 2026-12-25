"""H053: preview and safely prune merged git worktrees while preserving untracked files.

Written from the owner's side, on real throwaway git repositories under ``tmp_path`` (no
network, no model). ``/worktree prune`` without ``--apply`` is a preview: it changes nothing
on disk and says how many untracked files a removal would archive. ``--apply`` removes a tree
whose branch is merged, after archiving its untracked files. It never loses one: an archive
never replaces an earlier archive, an untracked nested repository keeps its tree, and so
does a file that changes after it was archived or any change made after the tree was
checked (a new untracked or git-ignored file, an edit, a commit).

D23: the preview names the conversation that holds a tree and reports the tree of a deleted
one as abandoned; the automatic reclaim keeps every dirty, shared, held or hand-made tree.
"""

from __future__ import annotations

import hashlib
import os
import shutil
import stat
import subprocess
import sys
import tarfile
from pathlib import Path
from types import SimpleNamespace

import pytest

repo_root = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(repo_root))
sys.path.insert(0, str(repo_root / "agents"))

from agents.core import estop, worktree_commands, worktrees  # noqa: E402
from agents.core.file_tools import FileScope  # noqa: E402

IDENTITY = ("-c", "user.email=t@example.invalid", "-c", "user.name=T")


def _git(path: Path, *args: str) -> str:
    result = subprocess.run(["git", *args], cwd=path, check=True, capture_output=True, text=True, timeout=20)
    return result.stdout.strip()


def _commit(path: Path, name: str, data: bytes) -> None:
    (path / name).write_bytes(data)
    _git(path, "add", name)
    _git(path, *IDENTITY, "commit", "-q", "-m", name)


def _repo(root: Path) -> Path:
    repo = root / "repo"
    repo.mkdir(parents=True)
    _git(repo, "init", "-q", "-b", "main")
    _commit(repo, "app.py", b"print('hi')\n")
    return repo


def _branches(repo: Path) -> set[str]:
    return set(_git(repo, "branch", "--format=%(refname:short)").split())


def _snapshot(root: Path) -> dict[str, object]:
    """Every file and folder under *root* (repositories, their .git folders, the trees):
    size, modification time and content digest. A preview must leave all of it as it was."""
    seen: dict[str, object] = {}
    for folder, dirs, files in os.walk(root):
        for name in dirs:
            path = os.path.join(folder, name)
            seen[path + os.sep] = os.lstat(path).st_mtime_ns
        for name in files:
            path = os.path.join(folder, name)
            info = os.lstat(path)
            with open(path, "rb") as stream:
                seen[path] = (info.st_size, info.st_mtime_ns, hashlib.sha256(stream.read()).hexdigest())
    return seen


def _merged_unmerged_gone(repo: Path) -> tuple[Path, Path, Path]:
    """A tree whose branch is merged into main and holds an untracked note, a tree with a
    commit main does not hold, and a tree whose folder was deleted by hand."""
    merged = Path(worktrees.create(repo, repo / ".worktrees" / "merged", "nerva/merged").path)
    _commit(merged, "feature.py", b"feature = 1\n")
    _git(repo, *IDENTITY, "merge", "-q", "--no-ff", "-m", "merge feature", "nerva/merged")
    (merged / "notes").mkdir()
    (merged / "notes" / "todo.txt").write_bytes(b"my untracked notes\n")
    unmerged = Path(worktrees.create(repo, repo / ".worktrees" / "unmerged", "nerva/unmerged").path)
    _commit(unmerged, "wip.py", b"wip = 1\n")
    gone = Path(worktrees.create(repo, repo / ".worktrees" / "gone", "nerva/gone").path)
    shutil.rmtree(gone)
    return merged, unmerged, gone


def _rows(report: dict) -> dict[str, dict]:
    return {Path(row["path"]).name: row for row in report["trees"]}


@pytest.fixture(autouse=True)
def _clean_estop():
    estop.disengage()
    yield
    estop.disengage()


@pytest.fixture
def owned(tmp_path, monkeypatch):
    monkeypatch.setattr(FileScope, "from_env", classmethod(lambda cls: cls([tmp_path])))
    monkeypatch.setattr(worktrees, "archive_root", lambda: tmp_path / "archive")
    monkeypatch.setattr(worktrees, "sessions_path", lambda: tmp_path / "state" / "sessions.json")
    return tmp_path


# ── the preview changes nothing ──────────────────────────────────────────────────

def test_the_preview_changes_nothing_and_classifies_merged_unmerged_and_missing_trees(owned):
    repo = _repo(owned)
    _merged_unmerged_gone(repo)
    branches = _branches(repo)
    before = _snapshot(owned)
    report = worktrees.prune(repo, min_age_seconds=0, apply=False)
    assert _snapshot(owned) == before                     # not one file, folder or byte changed
    assert _branches(repo) == branches and not (owned / "archive").exists()
    assert report["applied"] is False and report["removed"] == 0
    rows = _rows(report)
    assert (rows["merged"]["verdict"], rows["merged"]["reason"], rows["merged"]["untracked"]) == (
        "removable", "scratch_only", 1)
    assert (rows["unmerged"]["verdict"], rows["unmerged"]["reason"]) == ("keep", "unpushed_commits")
    assert rows["gone"]["verdict"] == "stale"


async def test_the_owner_preview_says_which_untracked_files_would_be_archived(owned):
    repo = _repo(owned)
    _merged_unmerged_gone(repo)
    settings = {"llm.project_dir": str(repo)}
    orch = SimpleNamespace(session_id="conv-h053", get_setting=lambda k, d=None: settings.get(k, d))
    before = _snapshot(owned)
    reply = await worktree_commands.worktree_command(SimpleNamespace(orch=orch, args="prune"))
    assert _snapshot(owned) == before
    assert "nothing was removed" in reply
    lines = reply.splitlines()
    merged = next(line for line in lines if "[nerva/merged]" in line)
    assert "removable (scratch_only)" in merged
    assert "1 untracked file(s) would be archived first" in merged
    unmerged = next(line for line in lines if "[nerva/unmerged]" in line)
    assert "keep (unpushed_commits)" in unmerged and "archived" not in unmerged


# ── --apply removes the merged tree and keeps its untracked files ─────────────────

def test_apply_removes_the_merged_tree_after_archiving_its_untracked_files(owned):
    repo = _repo(owned)
    merged, unmerged, gone = _merged_unmerged_gone(repo)
    report = worktrees.prune(repo, min_age_seconds=0, apply=True)
    rows = _rows(report)
    assert rows["merged"]["removed"] is True and rows["merged"]["branch_deleted"] is True
    assert not merged.exists() and "nerva/merged" not in _branches(repo)
    with tarfile.open(rows["merged"]["archive"]) as archive:
        assert archive.extractfile("notes/todo.txt").read() == b"my untracked notes\n"
    # owner-only on POSIX (Windows keeps only a read-only bit, which an archive does not set)
    assert stat.S_IMODE(os.stat(rows["merged"]["archive"]).st_mode) == (0o666 if os.name == "nt" else 0o600)
    assert (repo / "feature.py").exists()                 # the merged work lives on in main
    assert rows["unmerged"]["removed"] is False and (unmerged / "wip.py").exists()
    assert "nerva/unmerged" in _branches(repo)
    assert rows["gone"]["reason"] == "stale_metadata_pruned" and "nerva/gone" in _branches(repo)


def test_an_archive_never_replaces_an_earlier_one(owned, monkeypatch):
    repo = _repo(owned)
    first = Path(worktrees.create(repo, repo / ".worktrees" / "feat", "nerva/feat-a").path)
    second = Path(worktrees.create(repo, repo / "elsewhere" / "feat", "nerva/feat-b").path)
    (first / "a.txt").write_bytes(b"the first tree's notes")
    (second / "b.txt").write_bytes(b"the second tree's notes")
    # Both trees are archived within the same second, so both archive names start alike.
    monkeypatch.setattr(worktrees.time, "strftime", lambda fmt, *rest: "20261219-120000")
    report = worktrees.prune(repo, min_age_seconds=0, apply=True)
    archives = [row["archive"] for row in report["trees"] if row.get("archive")]
    assert len(archives) == 2 and len(set(archives)) == 2
    held: dict[str, bytes] = {}
    for path in archives:
        with tarfile.open(path) as archive:
            for member in archive.getmembers():
                held[member.name] = archive.extractfile(member).read()
    assert held == {"a.txt": b"the first tree's notes", "b.txt": b"the second tree's notes"}
    assert not first.exists() and not second.exists()


async def _owner_prune(repo: Path, args: str = "prune") -> str:
    """What the owner reads after ``/worktree <args>`` in a conversation on *repo*."""
    settings = {"llm.project_dir": str(repo)}
    orch = SimpleNamespace(session_id="conv-h053", get_setting=lambda k, d=None: settings.get(k, d))
    return await worktree_commands.worktree_command(SimpleNamespace(orch=orch, args=args))


def _line(reply: str, branch: str) -> str:
    return next(line for line in reply.splitlines() if f"[{branch}]" in line)


async def test_an_untracked_nested_repository_keeps_its_tree_and_every_file(owned):
    repo = _repo(owned)
    nest = Path(worktrees.create(repo, repo / ".worktrees" / "nest", "nerva/nest").path)
    inner = nest / "vendor" / "lib"
    inner.mkdir(parents=True)
    _git(inner, "init", "-q", "-b", "main")
    (inner / "precious.txt").write_bytes(b"work inside a nested repository")
    (nest / "loose.txt").write_bytes(b"loose scratch")
    clean = Path(worktrees.create(repo, repo / ".worktrees" / "clean", "nerva/clean").path)
    # the preview already says what --apply will do: the tree is kept, nothing is archived
    preview = _rows(worktrees.prune(repo, min_age_seconds=0, apply=False))
    assert (preview["nest"]["verdict"], preview["nest"]["reason"]) == ("keep", "nested_repository")
    line = _line(await _owner_prune(repo), "nerva/nest")
    assert "keep (nested_repository)" in line and "archived" not in line
    report = worktrees.prune(repo, min_age_seconds=0, apply=True)       # the prune finishes
    rows = _rows(report)
    assert (rows["nest"]["removed"], rows["nest"]["verdict"], rows["nest"]["reason"]) == (
        False, "keep", "nested_repository")
    assert (inner / "precious.txt").read_bytes() == b"work inside a nested repository"
    assert (nest / "loose.txt").read_bytes() == b"loose scratch"       # nothing was unlinked
    assert "nerva/nest" in _branches(repo) and not (owned / "archive").exists()
    assert rows["clean"]["removed"] is True and not clean.exists()     # the other trees still go


@pytest.mark.parametrize("limit", ["scratch_too_many_files", "scratch_too_large"])
async def test_scratch_past_the_archive_limits_keeps_the_tree_in_the_preview_and_on_apply(owned, monkeypatch,
                                                                                          limit):
    repo = _repo(owned)
    tree = Path(worktrees.create(repo, repo / ".worktrees" / "big", "nerva/big").path)
    notes = {f"note-{n}.txt": b"twenty bytes of note" for n in range(3)}
    for name, data in notes.items():
        (tree / name).write_bytes(data)
    if limit == "scratch_too_many_files":
        monkeypatch.setattr(worktrees, "ARCHIVE_MAX_FILES", 2)
    else:
        monkeypatch.setattr(worktrees, "ARCHIVE_MAX_BYTES", 50)
    preview = _rows(worktrees.prune(repo, min_age_seconds=0, apply=False))
    assert (preview["big"]["verdict"], preview["big"]["reason"]) == ("keep", limit)
    line = _line(await _owner_prune(repo), "nerva/big")
    assert f"keep ({limit})" in line and "archived" not in line
    applied = _line(await _owner_prune(repo, "prune --apply"), "nerva/big")
    assert f"keep ({limit})" in applied and "removed" not in applied
    assert {name: (tree / name).read_bytes() for name in notes} == notes
    assert "nerva/big" in _branches(repo) and not (owned / "archive").exists()


def test_a_failed_archive_write_removes_only_its_own_unfinished_archive(owned, monkeypatch):
    repo = _repo(owned)
    tree = Path(worktrees.create(repo, repo / ".worktrees" / "full", "nerva/full").path)
    (tree / "notes.txt").write_bytes(b"notes the disk had no room for")
    monkeypatch.setattr(worktrees.time, "strftime", lambda fmt, *rest: "20261219-120000")
    earlier = owned / "archive" / f"full-20261219-120000-{os.getpid()}.tar.gz"
    earlier.parent.mkdir(parents=True)
    earlier.write_bytes(b"an earlier archive under the name this one tries first")

    def disk_full(self, *args, **kwargs):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(tarfile.TarFile, "add", disk_full)
    row = _rows(worktrees.prune(repo, min_age_seconds=0, apply=True))["full"]
    assert row["removed"] is False and row["reason"].startswith("scratch_kept")
    # the unfinished archive (numbered, since the first name was taken) is gone; the earlier one is untouched
    assert sorted(p.name for p in earlier.parent.iterdir()) == [earlier.name]
    assert earlier.read_bytes() == b"an earlier archive under the name this one tries first"
    assert (tree / "notes.txt").read_bytes() == b"notes the disk had no room for"
    assert "nerva/full" in _branches(repo)


def test_a_file_that_changes_after_it_was_archived_is_never_unlinked(owned, monkeypatch):
    repo = _repo(owned)
    tree = Path(worktrees.create(repo, repo / ".worktrees" / "busy", "nerva/busy").path)
    log = tree / "run.log"
    log.write_bytes(b"first line\n")
    real_add = tarfile.TarFile.add

    def add_then_append(self, name, *args, **kwargs):
        real_add(self, name, *args, **kwargs)
        if Path(name).name == "run.log":                  # a process keeps writing its log
            with open(log, "ab") as stream:
                stream.write(b"a line written after the archive copied the file\n")

    monkeypatch.setattr(tarfile.TarFile, "add", add_then_append)
    report = worktrees.prune(repo, min_age_seconds=0, apply=True)
    row = _rows(report)["busy"]
    assert row["removed"] is False and "changed after it was archived" in row["reason"]
    assert log.read_bytes() == b"first line\na line written after the archive copied the file\n"
    with tarfile.open(row["archive"]) as archive:         # the earlier copy is kept too
        assert archive.extractfile("run.log").read() == b"first line\n"
    assert tree.is_dir() and "nerva/busy" in _branches(repo)


@pytest.mark.parametrize("late", ["ignored_file", "untracked_file", "edit", "commit"])
def test_a_change_after_the_tree_was_checked_keeps_the_tree(owned, monkeypatch, late):
    repo = _repo(owned)
    (repo / ".gitignore").write_bytes(b"*.local\n")
    _git(repo, "add", ".gitignore")
    _git(repo, *IDENTITY, "commit", "-q", "-m", "ignore")
    tree = Path(worktrees.create(repo, repo / ".worktrees" / "late", "nerva/late").path)
    changed = {"ignored_file": "settings.local", "untracked_file": "draft.txt", "edit": "app.py",
               "commit": "late.py"}[late]
    real_classify = worktrees.classify

    def classify_then_change(*args, **kwargs):
        row = real_classify(*args, **kwargs)
        if Path(row["path"]).name == "late":
            if late == "commit":
                _commit(tree, changed, b"late = 1\n")
            else:                                          # git's own removal deletes an ignored file
                (tree / changed).write_bytes(b"written after the tree was checked\n")
        return row

    monkeypatch.setattr(worktrees, "classify", classify_then_change)
    result = worktrees.reclaim(repo, tree, min_age_seconds=0)
    assert result["removed"] is False and result["reason"] == "changed_since_classified"
    assert (tree / changed).is_file() and "nerva/late" in _branches(repo)
    if late != "commit":
        assert (tree / changed).read_bytes() == b"written after the tree was checked\n"


# ── D23: a tree is tied to the conversation that holds it ─────────────────────────

@pytest.fixture
def chats(owned, monkeypatch):
    """A hub's own conversation store, and how the owner deletes a chat for good."""
    from agents.core.checkpoint import CheckpointManager
    from agents.core.memory import conversation, persistence
    from agents.core.session_archive import delete_session

    memory = owned / "memory"
    memory.mkdir()
    (owned / "state").mkdir()
    monkeypatch.setattr(persistence, "MEMORY_DIR", memory)
    monkeypatch.setattr(conversation, "MEMORY_DIR", memory)
    store = CheckpointManager(str(owned / "state" / "checkpoints.db"))
    store.initialize()

    async def delete(session_id: str) -> None:
        await delete_session(session_id, checkpoints=store, backup_root=owned / "backups",
                             archive_root=owned / "transcripts")

    yield SimpleNamespace(store=store, delete=delete)
    store.close()


def _hub(repo: Path, store, session: str = "chat-now", **settings) -> SimpleNamespace:
    values = {"llm.project_dir": str(repo), **{k.replace("__", "."): v for k, v in settings.items()}}
    return SimpleNamespace(session_id=session, checkpoints=store,
                           get_setting=lambda key, default=None: values.get(key, default))


async def _in_chat(hub: SimpleNamespace, session: str, args: str) -> str:
    hub.session_id = session
    return await worktree_commands.worktree_command(SimpleNamespace(orch=hub, args=args))


def _tree_line(reply: str, name: str) -> str:
    return next(line for line in reply.splitlines() if f"[nerva/{name}]" in line)


@pytest.fixture
def tick(monkeypatch):
    """The opt-in automatic reclaim, run as the autonomy tick runs it, on trees old enough."""
    from agents.core.autonomy import mode

    monkeypatch.setattr(mode, "describe", lambda orch, agent=None: {"effective": "ask"})
    monkeypatch.setattr(worktrees.time, "time", lambda: 10**10)

    async def run(hub) -> dict[str, dict]:
        report = await worktree_commands.opportunistic_reclaim(hub, force=True)
        assert report is not None
        return _rows(report)

    return run


async def test_the_automatic_reclaim_never_removes_a_dirty_shared_or_held_tree(owned, chats, tick):
    from agents.core.autonomy.queue import TaskQueue

    repo = _repo(owned)
    hub = _hub(repo, chats.store, autonomy__worktree_auto_reclaim=True)
    hub.autonomy_queue = TaskQueue(str(owned / "state" / "queue.db")).initialize()
    made = {}

    def tree(name: str, branch: str | None = None, folder: Path | None = None) -> Path:
        made[name] = Path(worktrees.create(repo, (folder or repo / ".worktrees") / name, branch or f"nerva/{name}").path)
        return made[name]

    tree("spare")                                                     # the control: nobody's, clean, merged
    (tree("edited") / "app.py").write_bytes(b"print('changed')\n")
    (tree("scratch") / "notes.txt").write_bytes(b"only copy\n")
    for name, sessions in {"held": ["open"], "put-away": ["archived"], "shared": ["deleted", "open"],
                           "abandoned": ["deleted"]}.items():
        tree(name)
        for kind in sessions:
            session = f"{kind}-{name}"
            chats.store.create_session_record(session)
            worktrees.set_session_tree(session, {"path": str(made[name])})
            if kind == "deleted":
                await chats.delete(session)
            elif kind == "archived":
                chats.store.set_archived(session, True)
    waiting = tree("waiting")
    hub.autonomy_queue.enqueue("jarvis", "toolrpc.file_write", "an edit the owner has not answered",
                               payload={"tool": "file_write", "args": {"path": str(waiting / "a.py"),
                                                                       "tree": str(waiting)}})
    running = tree("running", "sub/running")
    hub.autonomy_queue.delegation_start({
        "delegation_id": "d1", "spawn_id": "sub-1", "boot_id": "another-process", "kind": "delegate",
        "parent": "jarvis", "agent": "sub", "parent_session": "open-held", "child_session": "session::sub-1",
        "goal": "work", "background": True, "created_at": 1.0, "worktree": {"path": str(running)}})
    # H491: its request is settled, but no pass has continued the sub-agent in its tree yet.
    asked = tree("to-go-on", "sub/to-go-on")
    hub.autonomy_queue.delegation_start({
        "delegation_id": "d2", "spawn_id": "sub-2", "boot_id": "another-process", "kind": "delegate",
        "parent": "jarvis", "agent": "sub", "parent_session": "open-held", "child_session": "session::sub-2",
        "goal": "work", "background": True, "created_at": 2.0, "worktree": {"path": str(asked)}})
    assert hub.autonomy_queue.delegation_wait("d2", {"tasks": []}, {"status": "waiting"})
    tree("by-hand", "feature/by-hand")                                # the owner's own branch
    tree("elsewhere", folder=repo / "trees")                          # and the owner's own place

    rows = await tick(hub)
    assert rows["spare"]["removed"] is True and not made.pop("spare").exists()
    assert {name: rows[name]["reason"] for name in made} == {
        "edited": "uncommitted_changes", "scratch": "untracked_files", "held": "in_use", "put-away": "in_use",
        "shared": "in_use", "abandoned": "abandoned", "waiting": "waiting_for_approval", "running": "in_use",
        "to-go-on": "waiting_for_approval",
        "by-hand": "owner_tree", "elsewhere": "owner_tree"}
    assert all(path.is_dir() and not rows[name]["removed"] for name, path in made.items())
    assert (made["scratch"] / "notes.txt").read_bytes() == b"only copy\n"
    assert not (owned / "archive").exists()


async def test_the_dry_run_names_the_holding_conversation_and_reports_a_deleted_ones_tree_as_abandoned(owned, chats):
    repo = _repo(owned)
    hub = _hub(repo, chats.store)
    for session in ("open", "archived", "deleted", "deleted-dirty", "looking"):
        chats.store.create_session_record(session)
        if session != "looking":
            assert "now works in its own tree" in await _in_chat(hub, session, f"new t-{session}")
    trees = {name: repo / ".worktrees" / f"t-{name}" for name in ("open", "archived", "deleted", "deleted-dirty")}
    (trees["deleted-dirty"] / "app.py").write_bytes(b"print('not saved anywhere else')\n")
    chats.store.set_archived("archived", True)
    assert "keep (in_use)" in _tree_line(await _in_chat(hub, "looking", "prune"), "t-deleted")   # before the delete
    await chats.delete("deleted")
    await chats.delete("deleted-dirty")
    before = _snapshot(repo)

    reply = await _in_chat(hub, "looking", "prune")
    assert "nothing was removed" in reply and _snapshot(repo) == before
    assert "keep (in_use) — held by conversation open" in _tree_line(reply, "t-open")
    assert "keep (in_use) — held by conversation archived (archived)" in _tree_line(reply, "t-archived")
    assert "removable (clean_and_pushed) — abandoned: conversation deleted no longer exists" in _tree_line(
        reply, "t-deleted")
    dirty = _tree_line(reply, "t-deleted-dirty")
    assert "keep (uncommitted_changes) — abandoned: conversation deleted-dirty no longer exists" in dirty

    # Only the owner's --apply removes it, and only because it is clean and pushed.
    reply = await _in_chat(hub, "looking", "prune --apply")
    assert "Reclaimed 1 tree" in reply and not trees["deleted"].exists()
    assert (trees["deleted-dirty"] / "app.py").read_bytes() == b"print('not saved anywhere else')\n"
    assert trees["open"].is_dir() and trees["archived"].is_dir()
    assert worktrees.session_tree("deleted") is None                  # a restored chat never lands in a reused folder
    assert worktrees.session_tree("deleted-dirty") is not None        # its tree is still there to go back to


async def test_a_chat_that_was_never_saved_or_cannot_be_read_still_holds_its_tree(owned, chats):
    repo = _repo(owned)
    hub = _hub(repo, None)
    await _in_chat(hub, "unsaved", "new fresh")
    hub.checkpoints = chats.store
    assert "keep (in_use)" in _tree_line(await _in_chat(hub, "looking", "prune --apply"), "fresh")
    await _in_chat(hub, "saved", "new kept")
    assert chats.store.session_row("saved")                           # taking a tree saves a brand-new chat
    chats.store.close()                                               # the conversation store is not readable
    hub.checkpoints = SimpleNamespace(session_row=lambda _sid: (_ for _ in ()).throw(OSError("disk")))
    assert "keep (in_use)" in _tree_line(await _in_chat(hub, "looking", "prune --apply"), "kept")
    (owned / "state" / "sessions.json").write_text("{half a file", encoding="utf-8")
    reply = await _in_chat(hub, "looking", "prune --apply")
    assert "keep (holders_unreadable)" in _tree_line(reply, "kept") and "Reclaimed 0" in reply
    assert (repo / ".worktrees" / "kept").is_dir() and (repo / ".worktrees" / "fresh").is_dir()


async def test_the_checkout_the_owner_works_in_is_never_reclaimed(owned, chats, tick):
    repo = _repo(owned)
    mine = Path(worktrees.create(repo, repo / ".worktrees" / "mine", "nerva/mine").path)
    hub = _hub(mine, chats.store, autonomy__worktree_auto_reclaim=True)      # llm.project_dir is that tree
    assert (await tick(hub))["mine"]["reason"] == "project_folder"
    assert "keep (project_folder)" in _tree_line(await _in_chat(hub, "looking", "prune --apply"), "mine")
    assert mine.is_dir()


def test_a_childs_tree_with_new_files_or_an_unanswered_edit_is_kept_when_the_child_ends(owned):
    repo = _repo(owned)
    wrote = worktrees.create_child_tree(repo, "wrote")
    (Path(wrote.path) / "new.py").write_bytes(b"new = 1\n")
    report = worktrees.finish_child_tree(wrote)
    assert (report["kept"], report["reason"], report["changed_files"]) == (True, "has_changes", ["new.py"])
    assert (Path(wrote.path) / "new.py").read_bytes() == b"new = 1\n" and not (owned / "archive").exists()
    asked = worktrees.create_child_tree(repo, "asked")
    report = worktrees.finish_child_tree(asked, waiting={Path(asked.path) / "later.py"})
    assert (report["kept"], report["reason"]) == (True, "waiting_for_approval") and Path(asked.path).is_dir()


def test_a_file_that_appears_while_a_childs_tree_is_being_closed_keeps_the_tree(owned, monkeypatch):
    child = worktrees.create_child_tree(_repo(owned), "late")
    late = Path(child.path) / "late.txt"
    monkeypatch.setattr(worktrees, "waits_for", lambda *_a: late.write_bytes(b"only copy") == 0)   # after the check
    report = worktrees.finish_child_tree(child)
    assert (report["kept"], report["reason"]) == (True, "untracked_files") and late.read_bytes() == b"only copy"


# ── merged, in every way a branch gets merged ────────────────────────────────────

def _with_remote(root: Path) -> tuple[Path, Path]:
    """A project with a remote of its own: a bare repository beside it."""
    repo, remote = _repo(root), root / "origin.git"
    _git(root, "init", "-q", "--bare", "-b", "main", str(remote))
    _git(repo, "remote", "add", "origin", str(remote))
    _git(repo, "push", "-q", "-u", "origin", "main")
    _git(repo, "remote", "set-head", "origin", "main")
    return repo, remote


def _tree(repo: Path, name: str) -> Path:
    return Path(worktrees.create(repo, repo / ".worktrees" / name, f"nerva/{name}").path)


async def _prune(repo: Path, args: str = "prune") -> str:
    settings = {"llm.project_dir": str(repo)}
    orch = SimpleNamespace(session_id="conv-h053", get_setting=lambda k, d=None: settings.get(k, d))
    return await worktree_commands.worktree_command(SimpleNamespace(orch=orch, args=args))


async def test_a_tree_merged_into_local_main_is_pruned_although_the_repository_has_a_remote(owned):
    repo, _ = _with_remote(owned)
    tree = _tree(repo, "done")
    _commit(tree, "feature.py", b"feature = 1\n")
    _git(repo, *IDENTITY, "merge", "-q", "--no-ff", "-m", "merge feature", "nerva/done")     # never pushed
    (tree / "notes.txt").write_bytes(b"my untracked notes\n")
    before = _snapshot(owned)
    line = _tree_line(await _prune(repo), "done")
    assert "removable (scratch_only)" in line and "merged into main" in line
    assert "1 untracked file(s) would be archived first" in line
    assert _snapshot(owned) == before, "the preview wrote nothing, no git object either"

    assert "Reclaimed 1 tree" in await _prune(repo, "prune --apply")
    assert not tree.exists() and "nerva/done" not in _branches(repo)
    (archive,) = (owned / "archive").iterdir()
    with tarfile.open(archive) as bundle:
        assert bundle.extractfile("notes.txt").read() == b"my untracked notes\n"


async def test_a_branch_merged_as_one_commit_is_recognised_and_its_commits_stay_on_the_branch(owned):
    repo, remote = _with_remote(owned)
    tree = _tree(repo, "squashed")
    _commit(tree, "feature.py", b"feature = 1\n")
    _commit(tree, "feature.py", b"feature = 2\n")
    _git(tree, "rm", "-q", "app.py")
    _git(tree, *IDENTITY, "commit", "-q", "-m", "drop app")
    _git(tree, "push", "-q", "-u", "origin", "nerva/squashed")
    _commit(repo, "other.py", b"other = 1\n")                        # main moved on meanwhile
    _git(repo, *IDENTITY, "merge", "-q", "--squash", "nerva/squashed")
    _git(repo, *IDENTITY, "commit", "-q", "-m", "feature (#12)")
    _commit(repo, "feature.py", b"feature = 3\n")                    # and again after the merge
    _git(repo, "push", "-q", "origin", "main")
    _git(repo, "push", "-q", "origin", "--delete", "nerva/squashed")
    _git(repo, "fetch", "-q", "--prune", "origin")
    before = _snapshot(owned)
    line = _tree_line(await _prune(repo), "squashed")
    assert "removable (squash_merged)" in line and "merged into main as one commit" in line
    assert _snapshot(owned) == before

    line = _tree_line(await _prune(repo, "prune --apply"), "squashed")
    assert "removed" in line and "the branch nerva/squashed is kept" in line
    assert not tree.exists() and "nerva/squashed" in _branches(repo), "git deletes only a merged branch"


async def test_work_added_after_the_merge_keeps_the_tree(owned, monkeypatch):
    repo, _ = _with_remote(owned)
    squashed, merged = _tree(repo, "squashed"), _tree(repo, "merged")
    _commit(squashed, "feature.py", b"feature = 1\n")
    _git(repo, *IDENTITY, "merge", "-q", "--squash", "nerva/squashed")
    _git(repo, *IDENTITY, "commit", "-q", "-m", "feature (#12)")
    _commit(merged, "more.py", b"more = 1\n")
    _git(repo, *IDENTITY, "merge", "-q", "--no-ff", "-m", "merge more", "nerva/merged")
    assert {name: row["reason"] for name, row in _rows(worktrees.prune(repo, min_age_seconds=0)).items()
            if name != "repo"} == {"squashed": "squash_merged", "merged": "merged"}
    _commit(squashed, "feature.py", b"feature = 2\n")
    _commit(merged, "more.py", b"more = 2\n")
    for reply in (await _prune(repo), await _prune(repo, "prune --apply")):
        for name in ("squashed", "merged"):
            line = _tree_line(reply, name)
            assert "keep (unpushed_commits)" in line and "not merged into main" in line
    assert squashed.is_dir() and merged.is_dir()

    # and work that appears between the check and the removal keeps it too
    late = _tree(repo, "late")
    _commit(late, "late.py", b"late = 1\n")
    _git(repo, *IDENTITY, "merge", "-q", "--no-ff", "-m", "merge late", "nerva/late")
    real = worktrees.classify

    def classify(*args, **kwargs):
        row = real(*args, **kwargs)
        if row["branch"] == "nerva/late" and row["verdict"] == "removable" and not (late / "x.py").exists():
            _commit(late, "x.py", b"x = 1\n")
        return row

    monkeypatch.setattr(worktrees, "classify", classify)
    out = worktrees.reclaim(repo, late, min_age_seconds=0)
    assert out["removed"] is False and out["reason"] == "changed_since_classified" and late.is_dir()


async def test_a_pushed_branch_that_is_not_merged_says_so(owned):
    repo, remote = _with_remote(owned)
    tree = _tree(repo, "pushed")
    _commit(tree, "wip.py", b"wip = 1\n")
    _git(tree, "push", "-q", "-u", "origin", "nerva/pushed")
    line = _tree_line(await _prune(repo), "pushed")
    assert "removable (clean_and_pushed)" in line and "not merged into main; its commits are on the remote" in line
    await _prune(repo, "prune --apply")
    assert not tree.exists() and "nerva/pushed" in _branches(remote)


@pytest.mark.parametrize("doubt", ["too_many_files", "unreadable_name", "git_fails"])
def test_what_cannot_be_compared_is_never_called_merged(owned, monkeypatch, doubt):
    repo, _ = _with_remote(owned)
    tree = _tree(repo, "doubt")
    _commit(tree, "feature.py", b"feature = 1\n")
    _git(repo, *IDENTITY, "merge", "-q", "--squash", "nerva/doubt")
    _git(repo, *IDENTITY, "commit", "-q", "-m", "feature (#12)")
    assert worktrees.merge_state(tree) == ("squash_merged", "main")
    if doubt == "too_many_files":
        monkeypatch.setattr(worktrees, "SQUASH_FILES", 0)
    else:
        real = worktrees.run_git

        def run_git(cwd, *args, **kwargs):
            result = real(cwd, *args, **kwargs)
            if "--name-only" in args and doubt == "unreadable_name":
                result.stdout = "feature\ufffd.py\0"
            if "merge-base" in args and doubt == "git_fails":
                result.returncode = 128
            return result

        monkeypatch.setattr(worktrees, "run_git", run_git)
    assert worktrees.merge_state(tree)[0] in ("not_merged", "unknown")
    assert _rows(worktrees.prune(repo, min_age_seconds=0, apply=True))["doubt"]["verdict"] == "keep" and tree.is_dir()


async def test_merged_branches_without_a_tree_go_only_when_asked_and_only_when_merged(owned):
    repo = _repo(owned)
    for name in ("nerva/old", "nerva/open", "sub/child", "wt/card", "mine"):
        _git(repo, "checkout", "-q", "-b", name, "main")
        _commit(repo, name.replace("/", "-") + ".txt", b"x\n")
        _git(repo, "checkout", "-q", "main")
        if name != "nerva/open":
            _git(repo, *IDENTITY, "merge", "-q", "--no-ff", "-m", f"merge {name}", name)
    before = _snapshot(owned)
    assert "branch" not in (await _prune(repo)).split("\n", 1)[1], "said only when asked"
    reply = await _prune(repo, "prune --branches")
    assert _snapshot(owned) == before
    assert "- branch nerva/old: removable — merged into main" in reply and "- branch sub/child: removable" in reply
    assert "- branch nerva/open: keep — not merged into main" in reply
    assert "wt/card" not in reply and "mine" not in reply, "a card's and the owner's own branches are not listed"
    reply = await _prune(repo, "prune --branches --apply")
    assert "- branch nerva/old: removable — merged into main — removed" in reply
    assert _branches(repo) == {"main", "nerva/open", "wt/card", "mine"}


# ── what git does not mention is not lost either ─────────────────────────────────

@pytest.mark.parametrize("hidden", ["assume-unchanged", "skip-worktree", "submodule"])
async def test_files_that_git_status_does_not_mention_keep_a_merged_tree(owned, hidden):
    repo = _repo(owned)
    if hidden == "submodule":                    # a submodule nobody fetched: an empty folder to git
        head = _git(repo, "rev-parse", "HEAD")
        _git(repo, "update-index", "--add", "--cacheinfo", f"160000,{head},lib")
        _git(repo, *IDENTITY, "commit", "-q", "-m", "a submodule")
    tree = _tree(repo, "quiet")
    _commit(tree, "feature.py", b"feature = 1\n")
    _git(repo, *IDENTITY, "merge", "-q", "--no-ff", "-m", "merge feature", "nerva/quiet")
    assert "removable (" in _tree_line(await _prune(repo), "quiet")
    if hidden == "submodule":
        (tree / "lib").mkdir(exist_ok=True)
        mine = tree / "lib" / "mine.txt"
    else:
        _git(tree, "update-index", f"--{hidden}", "app.py")
        mine = tree / "app.py"
    mine.write_bytes(b"my own words\n")
    (tree / "notes.txt").write_bytes(b"a note\n")
    status = _git(tree, "status", "--porcelain")
    assert "mine" not in status and "app.py" not in status, "git says nothing about it"
    for args in ("prune", "prune --apply"):
        assert "keep (files_hidden_from_git)" in _tree_line(await _prune(repo, args), "quiet")
    assert mine.read_bytes() == b"my own words\n" and (tree / "notes.txt").is_file()
    assert not (owned / "archive").exists()


async def test_a_marked_file_whose_name_git_cannot_print_back_keeps_the_tree(owned, monkeypatch):
    """A name that is not UTF-8 cannot be looked up on disk, so the file counts as one that is there."""
    repo = _repo(owned)
    tree = _tree(repo, "quiet")
    _git(tree, "update-index", "--assume-unchanged", "app.py")
    (tree / "app.py").write_bytes(b"my own words\n")
    real = worktrees.run_git

    def unprintable(path, *args, **kwargs):
        result = real(path, *args, **kwargs)
        if args[0] == "ls-files":
            result.stdout = result.stdout.replace("app.py", "app\ufffd.py")
        return result

    monkeypatch.setattr(worktrees, "run_git", unprintable)
    assert "keep (files_hidden_from_git)" in _tree_line(await _prune(repo, "prune --apply"), "quiet")
    assert (tree / "app.py").read_bytes() == b"my own words\n"


async def test_a_branch_whose_remote_copy_is_gone_unnoticed_is_never_deleted_with_its_tree(owned):
    repo, remote = _with_remote(owned)
    tree = _tree(repo, "pushed")
    _commit(tree, "wip.py", b"wip = 1\n")
    _git(tree, "push", "-q", "-u", "origin", "nerva/pushed")
    _git(remote, "branch", "-q", "-D", "nerva/pushed")               # and nobody has fetched since
    line = _tree_line(await _prune(repo, "prune --apply"), "pushed")
    assert "removed" in line and "the branch nerva/pushed is kept" in line and not tree.exists()
    assert _git(repo, "show", "nerva/pushed:wip.py") == "wip = 1"
