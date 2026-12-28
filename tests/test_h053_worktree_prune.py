"""H053: preview and safely prune merged git worktrees while preserving untracked files.

Written from the owner's side, on real throwaway git repositories under ``tmp_path`` (no
network, no model). ``/worktree prune`` without ``--apply`` is a preview: it changes nothing
on disk and says how many untracked files a removal would archive. ``--apply`` removes a tree
whose branch is merged, after archiving its untracked files. It never loses one: an archive
never replaces an earlier archive, an untracked nested repository keeps its tree, and so
does a file that changes after it was archived or any change made after the tree was
checked (a new untracked or git-ignored file, an edit, a commit).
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
