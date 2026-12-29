"""git_scopes.py: the three questions a review asks of a checkout, and what there is to review (H186).

* **uncommitted**: everything the next commit could hold: staged, not staged, and the files git does
  not know yet, with their text;
* **branch**: what the branch has committed since it left its base, which is what a pull
  request shows;
* **last turn**: what the agent changed the last time it changed a file here, from the bytes the file tools and
  the terminal's checkpoints kept before and after (:mod:`agents.core.file_checkpoint_history`). A
  file that somebody changed again since is marked.

Files are opened without following a link, and read up to a bound: one that is too large or
not text is listed and says so. Nothing here writes, except that the checkpoint index is
opened as its own readers open it.
"""
from __future__ import annotations

import difflib
import os
import sqlite3
import stat
from collections.abc import Callable
from pathlib import Path
from typing import Any

from agents.core import git_actions, worktree_base, worktrees
from agents.core.git_actions import GitActionRefused, git, head_of, line, read_file

MAX_TEXT = 200_000
MAX_REPOS = 200
MAX_FOLDERS = 20_000
_DEPTH = 4
_SKIPPED = {*worktrees.CACHES, worktrees.TREES_DIR, "vendor", "venv", ".venv", "dist", "build"}
_NO_END = "\0"


def _lines(data: bytes) -> list[str] | None:
    """The lines of a text as git counts them, or None for one that is not text."""
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        return None
    if "\0" in text:
        return None
    if not text:
        return []
    lines = text.split("\n")
    if lines[-1] == "":
        return lines[:-1]
    lines[-1] += _NO_END          # without an end of line: another line than the same with one, as in git
    return lines


def file_change(path: str, old: bytes | None, new: bytes | None, parse: Callable[[str], dict]) -> dict:
    """One file of a diff, in the shape of :func:`parse`; None is a file that is not there."""
    row: dict[str, Any] = {"path": path, "old_path": path, "additions": 0, "deletions": 0, "hunks": [],
                           "status": "added" if old is None else "deleted" if new is None else "modified"}
    if len(old or b"") + len(new or b"") > MAX_TEXT:
        return {**row, "omitted": "too_large"}
    before, after = _lines(old or b""), _lines(new or b"")
    if before is None or after is None:
        return {**row, "omitted": "binary"}
    text = "\n".join(difflib.unified_diff(before, after, "a", "b", lineterm=""))
    parsed = parse("diff --git a/x b/x\n" + text)["files"][0]
    for hunk in parsed["hunks"]:
        for each in hunk["lines"]:
            each["text"] = each["text"].replace(_NO_END, "")
    return {**row, "hunks": parsed["hunks"], "additions": parsed["additions"], "deletions": parsed["deletions"]}


def untracked(repo: Path, parse: Callable[[str], dict], budget: int) -> list[dict]:
    """The files git does not know, with their text while *budget* bytes last. One that was only taken out
    of the index is there too: it is shown against the last commit."""
    rows = []
    for name, code in sorted(git_actions.status(repo).items()):
        if code[1] != "?":
            continue
        shown = git_actions._text(name)
        if name.endswith("/"):
            rows.append({**file_change(shown, None, b"", parse), "omitted": "git_project", "untracked": True})
            continue
        try:
            place = git_actions._place(repo, name)
            size = place.lstat().st_size
            kind, data, _mode = read_file(place) if size <= min(budget, MAX_TEXT) else ("large", b"", 0)
            old = git(repo, "cat-file", "blob", f"HEAD:{name}") if code[0] == "D" else None
        except (OSError, GitActionRefused):
            kind, data, size, old = "other", b"", 0, None
        budget -= len(data)
        row = file_change(shown, old, data, parse)
        omitted = {"large": "too_large", "other": "unreadable", "absent": "unreadable"}.get(kind)
        rows.append({**row, **({"omitted": omitted} if omitted else {}), "untracked": True})
    return rows


def empty_tree(repo: Path) -> str:
    """What a project without a commit is compared with."""
    return git(repo, "hash-object", "-t", "tree", "--stdin", stdin=b"").decode().strip()


def branch_base(repo: Path, wanted: str = "") -> tuple[str, str]:
    """``(name, commit)``: where the branch left *wanted*, or the branch of the remote that work goes into."""
    _branch, head = head_of(repo)
    if not head:
        raise GitActionRefused("no_commit", "this project has no commit yet")
    name = wanted or worktree_base.default_branch(repo) or next(
        (each for each in ("main", "master", "trunk") if line(repo, "rev-parse", "--verify", "--quiet", f"refs/heads/{each}")), "")
    if not name:
        raise GitActionRefused("no_base", "which branch this one is for is not known here; choose it")
    base = line(repo, "merge-base", "HEAD", name)
    if not base:
        raise GitActionRefused("no_base", f"{git_actions.shown(name)} is not here, or has nothing in common with this branch")
    return name, base


def branches(repo: Path) -> dict:
    """The branches here and those of the remotes as last heard of, the newest first, and the usual base."""
    here, _head = head_of(repo)
    rows = []
    listed = git(repo, "for-each-ref", "--sort=-committerdate", "--count=400",
                 "--format=%(refname)%00%(objectname)%00%(upstream:short)%00%(committerdate:unix)", "refs/heads", "refs/remotes")
    for each in listed.decode("utf-8", "replace").splitlines():
        ref, sha, upstream, at = (each.split("\0") + ["", "", ""])[:4]
        local = ref.startswith("refs/heads/")
        name = ref.removeprefix("refs/heads/" if local else "refs/remotes/")
        if ref.startswith("refs/remotes/") and ref.endswith("/HEAD"):
            continue
        rows.append({"name": name, "remote": not local, "commit": sha[:12], "current": local and name == here, "follows": upstream,
                     "at": int(at) if at.isdigit() else None, "protected": local and worktrees.is_protected(name)})
    return {"branches": rows, "current": here, "base": worktree_base.default_branch(repo) or ""}


# ── the last turn ────────────────────────────────────────────────────────────

def last_turn(repo: Path, parse: Callable[[str], dict]) -> dict:
    """``{files, stats, turn}``: what the newest turn that changed a file of *repo* changed."""
    from agents.core.file_checkpoint_history import (
        HISTORY_SUPPORTED,
        CheckpointRefusal,
        FileCheckpointHistory,
        _locked,
    )
    from agents.core.file_tools import FileScope, SnapshotStore

    nothing = GitActionRefused("no_turn", "no agent changed a file of this project with a tool that keeps the text from before")
    if not HISTORY_SUPPORTED:
        raise GitActionRefused("not_kept_here", "on this computer Nerva does not keep what a turn changed")
    history = FileCheckpointHistory(SnapshotStore(), FileScope([repo]))
    if not history._db.exists():
        raise nothing
    try:
        with _locked(history.snapshots.directory), history._connection() as db:
            db.row_factory = sqlite3.Row
            turn, changes = _changes(db, repo)
    except (OSError, sqlite3.Error, CheckpointRefusal) as exc:
        raise GitActionRefused("not_readable", "what the last turn changed cannot be read now; try again") from exc
    if not changes:
        raise nothing
    files: dict[str, dict] = {}
    for change in changes:                      # oldest first: the text before is the first one's, after the last one's
        kept = files.setdefault(change["path"], {"before": change["before"]})
        kept["after"] = change["after"]
    rows = []
    for name, kept in sorted(files.items()):
        old, new = _bytes_before(history, kept["before"]), _bytes_after(history, kept["after"])
        if old == new:
            continue
        if False in (old, new):
            row = {**file_change(name, b"", b"", parse), "omitted": "not_kept"}
        else:
            row = file_change(name, old, new, parse)  # type: ignore[arg-type]
        rows.append({**row, "changed_since": _moved_on(repo, name, kept["after"])})
    return {"files": rows, "turn": turn, "stats": {"files_changed": len(rows), "additions": sum(row["additions"] for row in rows),
                                                   "deletions": sum(row["deletions"] for row in rows)}}


def _inside(repo: Path, path: str) -> str | None:
    """*path* as a name of *repo*; None outside it, and for a file of one of its worktrees."""
    try:
        name = Path(path).relative_to(repo).as_posix()
    except ValueError:
        return None
    return None if name.split("/")[0] in (worktrees.TREES_DIR, ".git") else name


def _changes(db: sqlite3.Connection, repo: Path) -> tuple[dict, list[dict]]:
    prefix = f"{repo}{os.sep}"
    aside = f"{prefix}{worktrees.TREES_DIR}{os.sep}"
    entry = db.execute("""SELECT * FROM entries WHERE status='applied' AND substr(path,1,?)=? AND substr(path,1,?)<>?
        ORDER BY id DESC LIMIT 1""", (len(prefix), prefix, len(aside), aside)).fetchone()
    group, files = None, []
    for each in db.execute("SELECT * FROM groups WHERE source_kind LIKE 'terminal%' AND status='finished' ORDER BY created_at DESC LIMIT 100").fetchall():
        files = _group_files(db, repo, each)
        if files:
            group = each
            break
    if entry is None and group is None:
        return {}, []
    newest = entry if group is None or (entry is not None and entry["created_at"] >= group["created_at"]) else group
    key = newest["tool_turn"] if newest is entry else newest["source_key"] if newest["source_kind"] == "terminal_turn" else None
    if key is None:
        entries, groups = ([entry], []) if newest is entry else ([], [group])
    else:
        entries = db.execute("SELECT * FROM entries WHERE status='applied' AND tool_turn=? ORDER BY id", (key,)).fetchall()
        groups = db.execute("SELECT * FROM groups WHERE source_kind='terminal_turn' AND source_key=? AND status='finished'", (key,)).fetchall()
    found = [{"path": name, "at": row["created_at"], "before": ("ref", row["pre_ref"]),
              "after": (bool(row["post_existed"]), row["post_sha"], row["post_size"])}
             for row in entries if (name := _inside(repo, row["path"])) is not None]
    for row in groups:
        found += _group_files(db, repo, row)
    found.sort(key=lambda each: each["at"])
    turn = {"at": max(row["created_at"] for row in (*entries, *groups)), "by": "sub-agent" if str(key or "").startswith("sub-agent:") else "chat",
            "steps": len(entries) + len(groups)}
    return turn, found


def _group_files(db: sqlite3.Connection, repo: Path, group: sqlite3.Row) -> list[dict]:
    rows = db.execute("SELECT * FROM group_files WHERE group_id=? AND change_kind IN ('modified','created','deleted')", (group["id"],)).fetchall()
    return [{"path": name, "at": group["created_at"], "before": ("ref", row["pre_ref"]) if row["pre_existed"] else ("absent", None),
             "after": (bool(row["post_existed"]), row["post_sha"], row["post_size"])}
            for row in rows if (name := _inside(repo, str(Path(group["root"]) / row["path"]))) is not None]


def _bytes_before(history: Any, before: tuple) -> bytes | bool | None:
    """The bytes, None for no file, False when the copy is gone."""
    kind, ref = before
    if kind == "absent":
        return None
    snap = history.load_snapshot(ref)
    if snap is None:
        return False
    if not snap.existed:
        return None
    data = history.snapshot_blob(snap)
    return False if data is None else data


def _bytes_after(history: Any, after: tuple) -> bytes | bool | None:
    existed, sha, size = after
    if not existed:
        return None
    data = history._blob_bytes(sha, size)
    return False if data is None else data


def _moved_on(repo: Path, name: str, after: tuple) -> bool:
    existed, sha, _size = after
    try:
        kind, data, _mode = read_file(git_actions._place(repo, name), digest=True)
    except (OSError, GitActionRefused):
        return True
    return kind != "absent" if not existed else kind != "file" or data.hex() != sha


# ── which projects there are ─────────────────────────────────────────────────

def repos() -> dict:
    """The git projects in the owner's file roots, at most four folders deep. No git is started and no
    link is followed."""
    from agents.core.file_tools import FileScope

    found, seen, more = [], 0, False
    waiting = [(root, 0) for root in FileScope.from_env().roots]
    while waiting:
        folder, depth = waiting.pop(0)
        if len(found) >= MAX_REPOS or seen >= MAX_FOLDERS:
            more = True
            break
        seen += 1
        if (folder / ".git").exists():
            label = worktrees.checkout_label(folder)[0]
            found.append({"path": str(folder), "name": folder.name, "branch": label or ""})
        if depth >= _DEPTH:
            continue
        try:
            inside = sorted(os.scandir(folder), key=lambda each: each.name)
        except OSError:
            continue
        for each in inside:
            try:
                plain = stat.S_ISDIR(each.stat(follow_symlinks=False).st_mode) and not each.is_junction()
            except OSError:
                continue
            if plain and not each.name.startswith(".") and each.name not in _SKIPPED:
                waiting.append((Path(each.path), depth + 1))
    return {"repos": found, "more": more}


__all__ = ["branch_base", "branches", "empty_tree", "file_change", "last_turn", "repos", "untracked"]
