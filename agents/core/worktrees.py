"""worktrees.py — G18: one shared, hardened git-worktree helper.

Three callers make and reclaim git worktrees, and they all go through here:

* **Kanban tasks** (``agents/core/kanban/workspaces.py``): a ``worktree`` card runs in
  ``<repo>/.worktrees/<task_id>`` on ``wt/<task_id>``.
* **Delegated children** (H402, :mod:`agents.core.subagents`): with
  ``autonomy.subagent_worktrees`` on, each child spawned against a git project gets
  ``<repo>/.worktrees/sub-<n>`` on ``sub/<spawn id>``, branched from the project's HEAD,
  and its file tools and its terminal commands are confined to that tree
  (:mod:`agents.core.child_terminal`).
* **Owner sessions** (H474, ``/worktree new``): a conversation is moved into its own
  tree on ``nerva/<name>``; its turns read the project from there and its file tools
  resolve inside it until ``/worktree off``. Another conversation, or the same one later,
  goes on in it with ``/worktree use`` (:func:`claim_session_tree`: one holder at a time).

Adapted from Hermes ``hermes_cli/worktree_ops.py`` (MIT): the ``.worktrees`` layout, the
classification of every tree by age, size, verdict and reason, protected branches, and
"dirty or unpushed work is never removed". Nerva's differences:

**Git never runs a program a repository chose.** A repository's config can make git
run code (a ``filter.<x>.smudge`` on checkout, ``core.sshCommand``, ``gpg.program``, an
``include`` that brings any of those, an alias, a diff driver). Every operation here first
asks :func:`agents.core.verify.workspace.config_refusal` — the G5 allowlist of plain keys
— and refuses a repository whose config holds anything else. The commands then run with
G5's command-line overrides (hooks to ``/dev/null``, no fsmonitor, no external diff, no
signatures, no ssh command, every transport refused, no credential helper), no system or
global config, no terminal prompt, a deadline and a bounded output. Only an owner's
``--fetch`` opens one transport again, for one ``git fetch`` (:mod:`agents.core.worktree_base`).

**Nothing is removed unless it is clean and pushed.** A tree with a staged or modified
tracked file, a commit that no remote-tracking ref (or, with no remote, the trunk) holds,
a lock, a protected branch (``main``, ``master``, ``trunk``, ``develop``, ``release/*``,
or the primary checkout's own branch), or a live binding (a running child, a session that
is using it) is kept, and the classification says which rule kept it. Removal is the
non-force ``git worktree remove``; a generated branch that is merged is then deleted with the safe
``git branch -d``, which itself refuses an unmerged branch.

**Scratch is archived, never deleted.** Untracked files in an otherwise clean tree are
copied into ``<data>/worktrees/archive/<tree>-<time>.tar.gz`` first; only the archived
files are then unlinked (one by one, by the path that was archived), so a file that
appears after the archive keeps the tree, because the non-force removal then refuses.
H053: an archive is created exclusively and never replaces an earlier one; an untracked
folder git does not list file by file (a nested repository) keeps the tree, and so does
scratch past the archive's limits, already in the classification, so the preview says what
``--apply`` will do (``nested_repository``, ``scratch_too_many_files``,
``scratch_too_large``); a file is unlinked only while it is still the very file that was
archived, so one that changed keeps the tree; and the tree is read once more right before
git removes it, so a change, an untracked or a git-ignored file that appeared after it was
classified keeps it too.

**A tree is tied to who holds it** (D23, :class:`Owners`). Each row names the conversations a
tree belongs to. One that no longer exists does not hold its tree any more: the row says
``abandoned``, and the tree is removed only by the owner's own ``--apply``, only when it is
clean and pushed. A tree also held by another conversation, a running sub-agent, an edit or
command waiting for an answer, or the owner's own project folder is kept. Without the owner
(``automatic``: the autonomy tick) only a tree Nerva made and nobody holds goes, and never
one with an untracked file, archived or not.
"""
from __future__ import annotations

import contextlib
import fnmatch
import hashlib
import json
import logging
import os
import re
import selectors
import stat
import subprocess  # nosec B404 - fixed git argv, hardened per the module doc
import tarfile
import tempfile
import threading
import time
from collections.abc import Callable, Iterator
from contextvars import ContextVar
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from agents.core.security.store_seal import open_text, seal_text

logger = logging.getLogger("jarvis.worktrees")

GIT_TIMEOUT = 15.0
#: Writing or deleting every file of a tree; a git that is stopped halfway leaves half a tree.
GIT_TREE_TIMEOUT = 180.0
GIT_OUTPUT = 256_000
#: The same for the list of every tracked file, which is long in a large project.
GIT_INDEX_OUTPUT = 64_000_000
#: Where a repository's managed trees live (Hermes's layout).
TREES_DIR = ".worktrees"
#: Folders a program fills again by itself. When git ignores them they are not kept: not by the
#: board for a finished card's tree, and not when the owner removes a tree with its ignored files.
CACHES = frozenset({"__pycache__", ".pytest_cache", ".ruff_cache", ".mypy_cache", "node_modules"})
#: Branches that are never removed, whatever their state (fnmatch patterns).
PROTECTED_BRANCHES = ("main", "master", "trunk", "develop", "dev", "release/*", "production", "prod")
#: Branch prefixes Nerva generates; only these are deleted after a tree is removed.
GENERATED_PREFIXES = ("wt/", "sub/", "nerva/")
#: Kanban card trees: never classified removable here (the board reclaims its own).
KANBAN_PREFIX = "wt/"
#: How far back a squash of a branch is looked for, and in how many of its files.
SQUASH_COMMITS = 100
SQUASH_FILES = 500
#: What :func:`merge_state` answers; the first two mean that the trunk holds the work.
MERGED, SQUASH_MERGED, NOT_MERGED, UNKNOWN = "merged", "squash_merged", "not_merged", "unknown"
LANDED = (MERGED, SQUASH_MERGED)
#: The most untracked scratch archived from one tree; past it the tree is kept.
ARCHIVE_MAX_BYTES = 64 * 1024 * 1024
ARCHIVE_MAX_FILES = 5000
#: Numbered names an archive tries when its name is taken; it never replaces a file.
ARCHIVE_NAME_TRIES = 100
#: Size walk bound for the classification (files counted, then "at least").
SIZE_WALK_MAX_FILES = 20_000
_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}\Z")


class WorktreeRefused(PermissionError):
    """A git operation Nerva will not run, with the reason in plain words."""


# ── hardened git ──────────────────────────────────────────────────────────────

def _env(mutate: bool) -> dict[str, str]:
    from agents.core.verify.workspace import _env as g5_env

    env = g5_env()
    env["GIT_OPTIONAL_LOCKS"] = "1" if mutate else "0"
    return env


def _argv(*args: str) -> list[str]:
    from agents.core.verify.workspace import _BASE

    return ["git", *_BASE, *args]


def _collect(proc: subprocess.Popen, deadline: float, limit: int) -> tuple[bytes, bool]:
    """Read *proc*'s merged output until EOF; kill it at *deadline* (raises
    ``TimeoutExpired``) or past *limit* bytes (returns ``(output, False)``)."""
    stdout = proc.stdout
    if stdout is None:
        raise RuntimeError("git output pipe is unavailable")
    output = bytearray()
    if os.name == "nt":  # pragma: no cover - select() takes sockets only on Windows
        import queue as _queue

        chunks: _queue.Queue[bytes] = _queue.Queue()

        def pump() -> None:
            try:
                while True:
                    chunk = os.read(stdout.fileno(), 65536)
                    chunks.put(chunk)
                    if not chunk:
                        return
            except OSError:
                chunks.put(b"")

        threading.Thread(target=pump, daemon=True).start()
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                proc.kill()
                proc.wait()
                raise subprocess.TimeoutExpired(proc.args, GIT_TIMEOUT)
            try:
                chunk = chunks.get(timeout=remaining)
            except _queue.Empty:
                continue
            if not chunk:
                return bytes(output), True
            output.extend(chunk)
            if len(output) > limit:
                proc.kill()
                proc.wait()
                return bytes(output[:limit]), False
    with selectors.DefaultSelector() as selector:
        selector.register(stdout, selectors.EVENT_READ)
        while selector.get_map():
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                proc.kill()
                proc.wait()
                raise subprocess.TimeoutExpired(proc.args, GIT_TIMEOUT)
            if not selector.select(remaining):
                continue
            chunk = os.read(stdout.fileno(), 65536)
            if not chunk:
                selector.unregister(stdout)
                continue
            output.extend(chunk)
            if len(output) > limit:
                proc.kill()
                proc.wait()
                return bytes(output[:limit]), False
    return bytes(output), True


def run_git(cwd: Path | str, *args: str, mutate: bool = False, timeout: float = GIT_TIMEOUT,
            limit: int = GIT_OUTPUT, network: str = "", merge_stderr: bool = True) -> subprocess.CompletedProcess:
    """Run one fixed git command in *cwd* with the G5 overrides and a clean environment.
    Output (stdout and stderr merged) is bounded; an overflow is exit code 1. With
    ``merge_stderr=False`` git's stderr is dropped, for a caller that parses the output:
    a warning can then never be read as part of a name. *network* is the host it may connect to
    (:mod:`.worktree_base`): it then takes the declared way out, and where the owner restricts and
    it cannot be held to that, it does not start (``OSError``)."""
    done = run_git_bytes(cwd, *args, mutate=mutate, timeout=timeout, limit=limit, network=network,
                         errors=merge_stderr)
    if done.stderr:
        return subprocess.CompletedProcess(done.args, done.returncode, "", done.stderr)
    return subprocess.CompletedProcess(done.args, done.returncode, done.stdout.decode("utf-8", errors="replace"), "")


def run_git_bytes(cwd: Path | str, *args: str, mutate: bool = False, timeout: float = GIT_TIMEOUT,
                  limit: int = GIT_OUTPUT, network: str = "", stdin: bytes | None = None,
                  extra_env: dict[str, str] | None = None, errors: bool = True) -> subprocess.CompletedProcess:
    """:func:`run_git` with the output as git wrote it. *stdin* is given to git whole; *extra_env*
    holds what may not stand in an argument list, which every program here can read; without
    *errors* what git says beside its output is dropped, for an output that is parsed."""
    from agents.core.security import child_network

    argv = _argv(*args)
    start = (lambda *a, **kw: child_network.popen(*a, **kw)[0]) if network else child_network.popen_own
    with tempfile.TemporaryFile() if stdin is not None else contextlib.nullcontext(subprocess.DEVNULL) as given:
        if stdin is not None:
            given.write(stdin)
            given.seek(0)
        with start("git", argv, cwd=str(cwd), env={**_env(mutate), **(extra_env or {})}, stdin=given,
                   stdout=subprocess.PIPE, stderr=subprocess.STDOUT if errors else subprocess.DEVNULL) as proc:
            deadline = time.monotonic() + timeout
            output, complete = _collect(proc, deadline, limit)
            if not complete:
                return subprocess.CompletedProcess(argv, 1, b"", "git output exceeded its bound")
            try:
                code = proc.wait(timeout=max(0.001, deadline - time.monotonic()))
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()
                raise
    return subprocess.CompletedProcess(argv, code, output, "")


def git_out(cwd: Path | str, *args: str) -> str | None:
    try:
        result = run_git(cwd, *args)
    except (OSError, subprocess.SubprocessError):
        return None
    return result.stdout.strip() if result.returncode == 0 else None


def config_refusal(repo: Path | str) -> str | None:
    """Why *repo*'s config could make git run a program (G5's allowlist), or None."""
    from agents.core.verify.workspace import config_refusal as g5_refusal

    return g5_refusal(Path(repo))


def require_plain(repo: Path | str) -> None:
    refused = config_refusal(repo)
    if refused is not None:
        raise WorktreeRefused(f"git refused: {refused} (Nerva runs git only on a repository "
                              "whose config cannot make it run a program)")


def check_branch(branch: str) -> None:
    if (not isinstance(branch, str) or not branch or len(branch) > 240 or branch.startswith(("-", "/"))
            or branch.endswith(("/", ".lock")) or any(p in {"", ".", ".."} for p in branch.split("/"))):
        raise ValueError("invalid worktree branch")
    try:
        result = run_git(Path("/"), "check-ref-format", "--branch", branch)
    except (OSError, subprocess.SubprocessError) as exc:
        raise ValueError("invalid worktree branch") from exc
    if result.returncode:
        raise ValueError("invalid worktree branch")


def valid_name(name: str) -> bool:
    return isinstance(name, str) and bool(_NAME.fullmatch(name))


def repo_root(path: Path | str) -> Path | None:
    """The top of the checkout *path* is in (a linked tree's own top), or None."""
    path = Path(path)
    if not path.is_dir():
        return None
    out = git_out(path, "rev-parse", "--show-toplevel")
    return Path(out).resolve() if out else None


def main_repo(path: Path | str) -> Path | None:
    """The primary checkout behind *path* (the parent of the common ``.git``), or None."""
    out = git_out(path, "rev-parse", "--path-format=absolute", "--git-common-dir")
    if not out:
        return None
    common = Path(out).resolve()
    return common.parent if common.name == ".git" else None


def is_protected(branch: str | None, primary_branch: str | None = None) -> bool:
    if not branch:
        return False
    if primary_branch and branch == primary_branch:
        return True
    return any(fnmatch.fnmatchcase(branch, pattern) for pattern in PROTECTED_BRANCHES)


# ── trees ─────────────────────────────────────────────────────────────────────

@dataclass
class Tree:
    path: str
    branch: str | None = None
    head: str | None = None
    primary: bool = False
    locked: bool = False
    prunable: bool = False


def list_trees(repo: Path | str) -> list[Tree]:
    """Every worktree git knows for *repo* (the primary first)."""
    require_plain(repo)
    result = run_git(repo, "worktree", "list", "--porcelain", "-z")
    if result.returncode:
        raise RuntimeError("git worktree list failed")
    trees: list[Tree] = []
    current: Tree | None = None
    for field_ in result.stdout.split("\0"):
        if not field_:
            if current is not None:
                trees.append(current)
                current = None
            continue
        key, _, value = field_.partition(" ")
        if key == "worktree":
            if current is not None:
                trees.append(current)
            current = Tree(path=str(Path(value).resolve()))
        elif current is None:
            continue
        elif key == "HEAD":
            current.head = value
        elif key == "branch":
            current.branch = value.removeprefix("refs/heads/")
        elif key == "locked":
            current.locked = True
        elif key == "prunable":
            current.prunable = True
        elif key == "bare":
            current.primary = True
    if current is not None:
        trees.append(current)
    if trees:
        trees[0].primary = True
    return trees


def create(repo: Path | str, path: Path | str, branch: str, *, base: str = "HEAD") -> Tree:
    """Make the worktree *path* on *branch* (new from *base*, or the existing branch)."""
    repo, path = Path(repo), Path(path)
    require_plain(repo)
    check_branch(branch)
    if base != "HEAD":
        check_branch(base)
    if path.exists() or path.is_symlink():
        raise ValueError("worktree target is occupied")
    _require_inside(repo, path)
    exists = run_git(repo, "show-ref", "--verify", "--quiet", f"refs/heads/{branch}").returncode == 0
    args = (("worktree", "add", str(path), branch) if exists
            else ("worktree", "add", "-b", branch, str(path), base))
    path.parent.mkdir(parents=True, exist_ok=True)
    _require_inside(repo, path)                  # again, now that the parent exists
    if path.parent == repo / TREES_DIR:
        _exclude_trees_dir(repo)
    result = run_git(repo, *args, mutate=True, timeout=GIT_TREE_TIMEOUT)
    if result.returncode:
        raise RuntimeError(f"git worktree add failed: {result.stdout.strip()[:300]}")
    head = git_out(path, "rev-parse", "HEAD")
    return Tree(path=str(path.resolve()), branch=branch, head=head)


def _require_inside(repo: Path, path: Path) -> None:
    """A tree is made only inside its repository, through no symlink: a committed
    ``.worktrees`` link (or any linked parent) pointing elsewhere is refused."""
    root = Path(repo).resolve()
    current = Path(path)
    while current != current.parent and current != Path(repo):
        if current.is_symlink():
            raise WorktreeRefused("a worktree path goes through a symbolic link; refused")
        current = current.parent
    parent = Path(path).parent
    resolved = (parent.resolve() if parent.exists() else Path(os.path.normpath(parent))) / Path(path).name
    if root not in resolved.parents:
        raise WorktreeRefused("a worktree must lie inside its repository; refused")


def _exclude_trees_dir(repo: Path) -> None:
    """Keep ``.worktrees/`` out of the primary checkout's status (Hermes does the same):
    one line in ``.git/info/exclude``, which is not config and runs nothing."""
    exclude = repo / ".git" / "info" / "exclude"
    try:
        if exclude.parent.is_symlink() or exclude.is_symlink() or not (repo / ".git").is_dir():
            return
        text = exclude.read_text(encoding="utf-8") if exclude.exists() else ""
        if f"/{TREES_DIR}/" in text.splitlines():
            return
        exclude.parent.mkdir(parents=True, exist_ok=True)
        with exclude.open("a", encoding="utf-8") as stream:
            stream.write(("" if not text or text.endswith("\n") else "\n") + f"/{TREES_DIR}/\n")
    except OSError:
        logger.debug("could not add %s to the repository's exclude file", TREES_DIR, exc_info=True)


def tree_state(path: Path | str, *, base: str | None = None) -> dict[str, Any]:
    """Dirty tracked files, untracked files and commits not held anywhere else.

    ``unpushed`` counts the commits on HEAD that no remote-tracking ref holds (with no
    remote: that the trunk does not hold). With *base* (a child's starting commit) it
    counts the commits made since that base instead."""
    path = Path(path)
    status = run_git(path, "status", "--porcelain=v1", "-z", "--untracked-files=all", "--ignored=matching",
                     "--ignore-submodules=all", "--no-renames")
    if status.returncode:
        raise RuntimeError("git status failed")
    tracked: list[str] = []
    untracked: list[str] = []
    ignored: list[str] = []
    for entry in status.stdout.split("\0"):
        if len(entry) < 4:
            continue
        code, name = entry[:2], entry[3:]
        (untracked if code == "??" else ignored if code == "!!" else tracked).append(name)
    if base:
        count = git_out(path, "rev-list", "--count", f"{base}..HEAD")
    else:
        remotes = git_out(path, "for-each-ref", "--format=%(refname)", "refs/remotes")
        if remotes:
            count = git_out(path, "rev-list", "--count", "HEAD", "--not", "--remotes")
        else:
            trunk = next((name for name in ("main", "master", "trunk")
                          if run_git(path, "rev-parse", "--verify", "--quiet",
                                     f"refs/heads/{name}").returncode == 0), None)
            count = git_out(path, "rev-list", "--count", "HEAD", "--not", trunk) if trunk else None
    try:
        unpushed = int(count) if count is not None else -1
    except ValueError:
        unpushed = -1
    return {"tracked_changes": tracked, "untracked": untracked, "ignored": ignored, "unpushed": unpushed}


def hidden_files(path: Path | str) -> list[str]:
    """H053 — what is on disk in the tree and ``git status`` does not report: a tracked file git was
    told to leave alone (``--assume-unchanged``, ``--skip-worktree``), and what lies in a submodule's
    folder. git's own removal deletes both without a word. A name that is not UTF-8 cannot be looked
    up here and counts as there."""
    listed = run_git(path, "ls-files", "-z", "-s", "-v", limit=GIT_INDEX_OUTPUT)
    if listed.returncode:
        raise RuntimeError("git ls-files failed")
    found = []
    for entry in listed.stdout.split("\0"):
        head, _, name = entry.partition("\t")
        tag, mode = head[:1], head[2:8]
        if not name or (tag == "H" and mode != "160000"):
            continue
        place = Path(path) / name
        if "\ufffd" in name:
            found.append(name)
        elif mode == "160000":
            if place.is_dir() and any(place.iterdir()):
                found.append(name)
        elif (tag.islower() or tag == "S") and os.path.lexists(place):
            found.append(name)
    return found


def trunks(path: Path | str) -> list[str]:
    """The branches work is merged into: main, master or trunk here, and the remote's default one."""
    here = next((ref for ref in ("refs/heads/main", "refs/heads/master", "refs/heads/trunk")
                 if git_out(path, "rev-parse", "--verify", "--quiet", ref)), None)
    there = git_out(path, "symbolic-ref", "--quiet", "refs/remotes/origin/HEAD")
    return [ref for ref in (here, there) if ref]


def _squashed(path: Path | str, trunk: str) -> bool:
    """Whether one commit of *trunk* left every file this branch changed as the branch has it: the
    work was merged as a single commit, which git does not call merged. Only compares; an answer
    git cut short, a name git cannot print back or a change too large to compare is no."""
    base = git_out(path, "merge-base", "HEAD", trunk)
    changed = git_out(path, "diff", "--name-only", "-z", "--no-renames", "--no-ext-diff", base, "HEAD") if base else None
    files = [name for name in (changed or "").split("\0") if name]
    if not files or len(files) > SQUASH_FILES or any("\ufffd" in name for name in files):
        return False
    commits = git_out(path, "--literal-pathspecs", "log", "--first-parent", "--format=%H",
                      f"--max-count={SQUASH_COMMITS}", f"{base}..{trunk}", "--", *files)
    return any(run_git(path, "--literal-pathspecs", "diff", "--quiet", "--no-ext-diff", "--no-textconv",
                       "HEAD", commit, "--", *files).returncode == 0 for commit in (commits or "").split())


def merge_state(path: Path | str, ref: str = "HEAD") -> tuple[str, str]:
    """``(state, trunk)`` (H053): whether the work on *ref* is in the branch it would be merged into.
    ``merged``: the trunk holds its commits. ``squash_merged``: the trunk holds what they changed,
    as one commit. Otherwise ``not_merged``, or ``unknown`` when git could not tell. Reads only."""
    found = trunks(path)
    try:
        for trunk in found:
            code = run_git(path, "merge-base", "--is-ancestor", ref, trunk).returncode
            if code == 0:
                return MERGED, _short(trunk)
            if code != 1:
                return UNKNOWN, _short(trunk)
        if ref == "HEAD":
            for trunk in found:
                if _squashed(path, trunk):
                    return SQUASH_MERGED, _short(trunk)
    except (OSError, subprocess.SubprocessError):
        return UNKNOWN, ""
    return (NOT_MERGED, _short(found[0])) if found else (UNKNOWN, "")


def _short(ref: str) -> str:
    return ref.removeprefix("refs/heads/").removeprefix("refs/remotes/")


def _size(path: Path) -> tuple[int, bool]:
    total, files = 0, 0
    for root, dirs, names in os.walk(path, followlinks=False):
        dirs[:] = [d for d in dirs if d != ".git"]
        for name in names:
            files += 1
            if files > SIZE_WALK_MAX_FILES:
                return total, False
            with contextlib.suppress(OSError):
                total += os.lstat(os.path.join(root, name)).st_size
    return total, True


class Owners:
    """Who holds a tree beyond this module's own bindings and leases. This one knows
    nothing, so every bound conversation holds; the hub's (``worktree_commands.HubOwners``)
    knows which conversations still exist."""

    def refresh(self) -> None:
        """Read again what is kept between calls (before a listing and before a removal)."""

    def state(self, session_id: str, record: dict) -> str:
        """``open``, ``archived``, ``deleted`` or ``unknown``; only ``deleted`` lets go."""
        return "unknown"

    def made_for(self, path: Path) -> str | None:
        """The conversation whose sub-agent the tree was made for, when it is known."""
        return None

    def held(self, path: Path) -> str | None:
        """Why something else holds the tree (a row's reason), or None."""
        return None

    def taken(self, path: Path) -> str | None:
        """Why no conversation may work in the tree now (a sentence), other conversations apart, or None."""
        return None


def _hold(path: Path, owners: Owners, row: dict[str, Any]) -> str | None:
    """Why *path* is held now, or None. Fills the row's ``sessions`` and ``abandoned``."""
    try:
        bound = [(sid, rec) for sid, rec in _read_sessions(strict=True).items()
                 if rec.get("path") and Path(rec["path"]).resolve() == path.resolve()]
        row["sessions"] = [{"id": sid, "state": owners.state(sid, rec)} for sid, rec in bound]
        made_for = None if bound else owners.made_for(path)
        if made_for:
            row["made_for"] = {"id": made_for, "state": owners.state(made_for, {})}
        held = owners.held(path)
    except Exception:  # noqa: BLE001 - who holds it is not known, so it is kept
        logger.warning("who holds worktree %s could not be read; it is kept", path, exc_info=True)
        return "holders_unreadable"
    states = [entry["state"] for entry in row["sessions"]] or [(row.get("made_for") or {}).get("state")]
    if str(path) in _leased_paths() or any(entry["state"] != "deleted" for entry in row["sessions"]):
        return "in_use"
    if held is None and all(state == "deleted" for state in states):
        row["abandoned"] = True
    return held


def _made_here(repo: Path | str, tree: Tree) -> bool:
    """A tree Nerva made: its own folder and a branch name it generates."""
    return (Path(tree.path).parent == Path(repo).resolve() / TREES_DIR
            and (tree.branch or "").startswith(GENERATED_PREFIXES))


def classify(repo: Path | str, tree: Tree, *, now: float | None = None, min_age_seconds: float = 0.0,
             base: str | None = None, owners: Owners | None = None, automatic: bool = False,
             ignored_too: bool = False) -> dict[str, Any]:
    """One tree's row: age, size, verdict (``removable`` or ``keep``) and the reason.
    *automatic*: nobody is there to look at the row, so whatever needs an owner is kept.
    *ignored_too*: the owner asks for this one tree with its git-ignored files (H474)."""
    now = time.time() if now is None else now
    path = Path(tree.path)
    row: dict[str, Any] = {"path": tree.path, "branch": tree.branch, "head": (tree.head or "")[:12],
                           "primary": tree.primary, "locked": tree.locked}
    primary_branch = None
    if not tree.primary:
        with contextlib.suppress(Exception):
            primary_branch = list_trees(repo)[0].branch

    def verdict(value: str, reason: str) -> dict[str, Any]:
        row.update(verdict=value, reason=reason)
        return row

    if not path.exists():
        row.update(age_seconds=None, size_bytes=None)
        # The folder may be on a disk that is not mounted: only the owner lets git forget it.
        return verdict("keep" if tree.primary or automatic else "stale", "missing")
    try:
        row["age_seconds"] = round(max(0.0, now - path.stat().st_mtime), 1)
    except OSError:
        row["age_seconds"] = None
    size, complete = _size(path)
    row["size_bytes"] = size
    row["size_complete"] = complete
    if tree.primary:
        return verdict("keep", "primary_checkout")
    if tree.locked:
        return verdict("keep", "locked")
    held = _hold(path, owners or Owners(), row)
    if held is not None:
        return verdict("keep", held)
    if is_protected(tree.branch, primary_branch):
        return verdict("keep", "protected_branch")
    if tree.branch is None:
        return verdict("keep", "detached_head")
    if tree.branch.startswith(KANBAN_PREFIX):
        # A kanban card's tree: the board's own cleanup decides, after the card ends.
        return verdict("keep", "kanban_managed")
    try:
        state = tree_state(path, base=base)
        hidden = hidden_files(path)
    except (OSError, RuntimeError, subprocess.SubprocessError):
        return verdict("keep", "state_unreadable")
    row["tracked_changes"] = len(state["tracked_changes"])
    row["untracked"] = len(state["untracked"])
    row["unpushed"] = state["unpushed"]
    row["ignored"] = len(state["ignored"])
    if state["tracked_changes"]:
        return verdict("keep", "uncommitted_changes")
    if state["ignored"] and not ignored_too:
        # git's own removal deletes ignored files; scratch is never deleted, so keep it.
        return verdict("keep", "ignored_files")
    if hidden:
        return verdict("keep", "files_hidden_from_git")
    if base is None:
        row["merged"], row["trunk"] = merge_state(path)
    if state["unpushed"] != 0 and row.get("merged") not in LANDED:
        return verdict("keep", "unpushed_commits" if state["unpushed"] > 0 else "push_state_unknown")
    if row["age_seconds"] is not None and row["age_seconds"] < min_age_seconds:
        return verdict("keep", "too_recent")
    if automatic:
        if row.get("abandoned"):
            return verdict("keep", "abandoned")
        if not _made_here(repo, tree):
            return verdict("keep", "owner_tree")
        if state["untracked"]:
            return verdict("keep", "untracked_files")
    if not state["untracked"]:
        return verdict("removable", "clean_and_pushed" if state["unpushed"] == 0 else row["merged"])
    # H053: scratch the archive would refuse keeps the tree here already, so the preview
    # never promises an archive that --apply would not make.
    try:
        refused = _scratch_check(path.resolve(), state["untracked"])[0]
    except OSError:
        return verdict("keep", "state_unreadable")
    return verdict("keep", refused) if refused is not None else verdict("removable", "scratch_only")


def classify_all(repo: Path | str, *, min_age_seconds: float = 0.0, now: float | None = None,
                 owners: Owners | None = None, automatic: bool = False) -> list[dict[str, Any]]:
    trees = list_trees(repo)
    owners = owners or Owners()
    owners.refresh()
    return [classify(repo, tree, now=now, min_age_seconds=min_age_seconds, owners=owners, automatic=automatic)
            for tree in trees]


def archive_root() -> Path:
    from agents.core.paths import data_path

    return data_path("worktrees", "archive")


def _identity(info: os.stat_result) -> tuple[int, ...]:
    """What makes a file the same file: device, inode, type and mode, size, modification time."""
    return (info.st_dev, info.st_ino, info.st_mode, info.st_size, info.st_mtime_ns)


#: H053 — why a tree's untracked scratch cannot be archived, by the reason the tree's row
#: names (it is then kept, in the preview and by ``--apply`` alike), and the archive's words.
SCRATCH_KEPT = {
    "scratch_too_many_files": "too much untracked scratch to archive; the tree is kept",
    "scratch_outside_tree": "an untracked path points outside the tree; the tree is kept",
    "nested_repository": ("an untracked folder holds its own repository (or an entry is not a file); "
                          "the tree is kept"),
    "scratch_too_large": "untracked scratch is larger than the archive limit; the tree is kept",
}


def _scratch_check(tree_path: Path,
                   files: list[str]) -> tuple[str | None, list[Path], dict[str, tuple[int, ...]]]:
    """Whether the untracked *files* of *tree_path* (resolved; the names as git lists them)
    can be archived: ``(None, members, identities)``, or the :data:`SCRATCH_KEPT` reason
    the archive refuses them for. One rule for :func:`classify` and the archive, so the
    preview says what ``--apply`` does: more than :data:`ARCHIVE_MAX_FILES` entries or
    :data:`ARCHIVE_MAX_BYTES`, a path outside the tree, or an entry that is neither a file
    nor a link (git lists an untracked nested repository as one folder). Only reads
    (``lstat``); an entry that went meanwhile raises :class:`OSError`."""
    if len(files) > ARCHIVE_MAX_FILES:
        return "scratch_too_many_files", [], {}
    total = 0
    members: list[Path] = []
    identities: dict[str, tuple[int, ...]] = {}
    for name in files:
        candidate = Path(os.path.normpath(tree_path / name))
        if tree_path not in candidate.parents:
            return "scratch_outside_tree", [], {}
        info = os.lstat(candidate)
        if not (stat.S_ISREG(info.st_mode) or stat.S_ISLNK(info.st_mode)):
            return "nested_repository", [], {}
        total += info.st_size
        members.append(candidate)
        identities[name] = _identity(info)
    if total > ARCHIVE_MAX_BYTES:
        return "scratch_too_large", [], {}
    return None, members, identities


def archive_scratch(tree_path: Path | str, files: list[str], root: Path | None = None) -> Path | None:
    """Copy the untracked *files* of *tree_path* into a tar.gz under *root*; returns it.

    Symlinks are stored as links, never followed. Over :data:`ARCHIVE_MAX_BYTES` or
    :data:`ARCHIVE_MAX_FILES`, or for an entry that is neither a file nor a link (git lists
    an untracked nested repository as one folder), it refuses (the tree is then kept). The
    archive is created exclusively, so it never replaces an earlier archive."""
    return _archive_scratch(tree_path, files, root)[0]


def _archive_scratch(tree_path: Path | str, files: list[str],
                     root: Path | None = None) -> tuple[Path | None, dict[str, tuple[int, ...]]]:
    """:func:`archive_scratch`, plus each archived file's identity as read before the copy
    (what :func:`_drop_archived` compares before it unlinks anything)."""
    if not files:
        return None, {}
    tree_path = Path(tree_path).resolve()
    refused, members, identities = _scratch_check(tree_path, files)
    if refused is not None:
        raise WorktreeRefused(SCRATCH_KEPT[refused])
    root = Path(root) if root is not None else archive_root()
    root.mkdir(parents=True, exist_ok=True)
    stem = f"{tree_path.name}-{time.strftime('%Y%m%d-%H%M%S')}-{os.getpid()}"
    for attempt in range(ARCHIVE_NAME_TRIES):
        target = root / (f"{stem}-{attempt}.tar.gz" if attempt else f"{stem}.tar.gz")
        try:                                             # exclusive: never replaces an archive
            fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0), 0o600)
        except FileExistsError:
            continue
        break
    else:
        raise WorktreeRefused("no unused archive name was found; the tree is kept")
    try:
        with os.fdopen(fd, "wb") as raw, tarfile.open(fileobj=raw, mode="w:gz") as archive:
            for member in members:
                archive.add(str(member), arcname=str(member.relative_to(tree_path)), recursive=False)
    except BaseException:
        with contextlib.suppress(OSError):
            target.unlink()                              # this call's own unfinished archive
        raise
    return target, identities


def _drop_archived(tree_path: Path, identities: dict[str, tuple[int, ...]]) -> bool:
    """Unlink exactly the archived files, then the directories they leave empty.

    A file is unlinked only while it is still the very file that was archived (same device,
    inode, mode, size and modification time); every file is checked before the first unlink
    and each again right before its own. When one changed, moved or went, nothing more is
    unlinked and this returns False: the tree still holds the file and is kept."""
    tree_path = tree_path.resolve()
    targets: list[tuple[Path, tuple[int, ...]]] = []
    for name, identity in identities.items():
        candidate = Path(os.path.normpath(tree_path / name))
        if tree_path not in candidate.parents:
            return False
        targets.append((candidate, identity))

    def unchanged(candidate: Path, identity: tuple[int, ...]) -> bool:
        try:
            return _identity(os.lstat(candidate)) == identity
        except OSError:
            return False

    if not all(unchanged(candidate, identity) for candidate, identity in targets):
        return False
    parents: set[Path] = set()
    for candidate, identity in targets:
        if not unchanged(candidate, identity):
            return False
        try:
            os.unlink(candidate)
        except FileNotFoundError:
            pass
        except OSError:
            return False
        parents.update(p for p in candidate.parents if tree_path in p.parents)
    for directory in sorted(parents, key=lambda p: len(p.parts), reverse=True):
        with contextlib.suppress(OSError):
            directory.rmdir()
    return True


def ignored_files(path: Path | str) -> tuple[list[str], list[str]]:
    """``(files, caches)`` of what git ignores in the tree: every file by its name, and the
    folders of :data:`CACHES`, which a program fills again, by theirs. Raises when git cannot say."""
    listed = run_git(path, "ls-files", "-z", "--others", "--ignored", "--exclude-standard", limit=GIT_INDEX_OUTPUT)
    if listed.returncode:
        raise RuntimeError("git ls-files failed")
    files: list[str] = []
    caches: set[str] = set()
    for name in filter(None, listed.stdout.split("\0")):
        parts = name.split("/")
        at = next((i for i, part in enumerate(parts[:-1]) if part in CACHES), None)
        if at is None:
            files.append(name)
        else:
            caches.add("/".join(parts[:at + 1]))
    return files, sorted(caches)


def _still_clean(path: Path, *, base: str | None = None, caches_go: bool = False) -> bool:
    """Read the tree once more right before git removes it. git's own removal deletes
    git-ignored files and does not look at commits, so anything that appeared after the tree
    was classified (an edit, an untracked or ignored file, a commit) keeps it. With *caches_go*
    what a program fills again does not."""
    try:
        state = tree_state(path, base=base)
        if hidden_files(path):
            return False
        ignored = ignored_files(path)[0] if caches_go and state["ignored"] else state["ignored"]
    except (OSError, RuntimeError, subprocess.SubprocessError):
        return False
    return (not state["tracked_changes"] and not state["untracked"] and not ignored
            and (state["unpushed"] == 0 or (base is None and merge_state(path)[0] in LANDED)))


def reclaim(repo: Path | str, tree_path: Path | str, *, min_age_seconds: float = 0.0,
            base: str | None = None, archive_to: Path | None = None, owners: Owners | None = None,
            automatic: bool = False, confirm: str | None = None) -> dict[str, Any]:
    """Remove one tree when it classifies ``removable``: scratch archived first, the
    non-force ``git worktree remove``, then a generated branch's safe delete.

    *confirm* is the owner's answer to :func:`removal_plan`: the git-ignored files it listed go
    into the archive too. When the tree no longer holds exactly those, it is kept."""
    with _being_removed(Path(tree_path).resolve()):     # nobody claims it while its files go into the archive
        return _reclaim(Path(repo), Path(tree_path).resolve(), min_age_seconds=min_age_seconds, base=base,
                        archive_to=archive_to, owners=owners, automatic=automatic, confirm=confirm)


def _reclaim(repo: Path, tree_path: Path, *, min_age_seconds: float, base: str | None, archive_to: Path | None,
             owners: Owners | None, automatic: bool, confirm: str | None) -> dict[str, Any]:
    trees = {Path(t.path): t for t in list_trees(repo)}
    tree = trees.get(tree_path)
    if tree is None:
        return {"path": str(tree_path), "removed": False, "reason": "not_a_worktree"}
    owners = owners or Owners()
    owners.refresh()
    row = classify(repo, tree, min_age_seconds=min_age_seconds, base=base, owners=owners, automatic=automatic,
                   ignored_too=confirm is not None)
    out = {**row, "removed": False}
    if row["verdict"] == "stale":
        result = run_git(repo, "worktree", "prune", mutate=True)
        out.update(removed=result.returncode == 0, reason="stale_metadata_pruned")
        if out["removed"]:
            _forget_tree(tree_path)
        return out
    if row["verdict"] != "removable":
        return out
    archived = None
    if row["reason"] == "scratch_only" or confirm is not None:
        try:
            untracked = tree_state(tree_path, base=base)["untracked"]
            if confirm is not None:
                plan = removal_plan(tree_path)
                if plan["code"] != confirm:
                    out["reason"] = "changed_since_shown"
                    return out
                untracked = plan["files"]
            archived, identities = _archive_scratch(tree_path, untracked, archive_to)
        except (WorktreeRefused, OSError, RuntimeError, subprocess.SubprocessError) as exc:
            out["reason"] = f"scratch_kept: {exc}"[:200]
            return out
        out["archive"] = str(archived) if archived else None
        if not _drop_archived(tree_path, identities):
            out["reason"] = "scratch_kept: an untracked file changed after it was archived"
            return out
    if not _still_clean(tree_path, base=base, caches_go=confirm is not None):
        out["reason"] = "changed_since_classified"
        return out
    owners.refresh()
    held = _hold(tree_path, owners, dict(row))      # a chat restored, or a child started, meanwhile
    if held is not None:
        out["reason"] = held
        return out
    removed = run_git(repo, "worktree", "remove", str(tree_path), mutate=True, timeout=GIT_TREE_TIMEOUT)
    if removed.returncode:
        out["reason"] = "git_remove_refused"
        return out
    out.update(removed=True, reason="removed")
    _drop_bindings(tree_path)
    branch = tree.branch
    if branch and branch.startswith(GENERATED_PREFIXES):
        # git's safe delete also takes a branch that only its remote copy holds, by what was last
        # fetched: that copy may be gone, and this branch then is the last one.
        kept = base is None and row["merged"] != MERGED
        out["branch_deleted"] = (not kept and
                                 run_git(repo, "branch", "-d", branch, mutate=True).returncode == 0)
    return out


def removal_plan(tree_path: Path | str) -> dict[str, Any]:
    """What removing a tree with its git-ignored files does (H474): ``files`` that go into the
    archive first, ``caches`` that are deleted with it, the reason it is ``refused`` for, or None, and the
    ``code`` that stands for exactly this (each file as it is on disk now, and the commit)."""
    tree_path = Path(tree_path).resolve()
    ignored, caches = ignored_files(tree_path)
    files = sorted({*tree_state(tree_path)["untracked"], *ignored})
    refused, _members, identities = _scratch_check(tree_path, files)
    seen = json.dumps([git_out(tree_path, "rev-parse", "HEAD"), caches, sorted(identities.items())])
    return {"files": files, "caches": caches, "refused": refused, "bytes": sum(i[3] for i in identities.values()),
            "code": hashlib.sha256(seen.encode("utf-8", "surrogateescape")).hexdigest()[:12]}


def prune(repo: Path | str, *, min_age_seconds: float, apply: bool = False,
          archive_to: Path | None = None, owners: Owners | None = None,
          automatic: bool = False) -> dict[str, Any]:
    """Classify every tree; with *apply*, reclaim the removable ones. *automatic* is the
    reclaim nobody asked for: it also keeps what :func:`classify` says needs the owner."""
    rows = classify_all(repo, min_age_seconds=min_age_seconds, owners=owners, automatic=automatic)
    results = []
    for row in rows:
        if apply and row["verdict"] in {"removable", "stale"}:
            results.append(reclaim(repo, row["path"], min_age_seconds=min_age_seconds, archive_to=archive_to,
                                   owners=owners, automatic=automatic))
        else:
            results.append({**row, "removed": False})
    return {"repo": str(repo), "applied": apply, "trees": results,
            "removed": sum(1 for r in results if r.get("removed"))}


def merged_branches(repo: Path | str, *, apply: bool = False) -> list[dict[str, Any]]:
    """H053 — the branches Nerva made that no tree has checked out: one whose commits are in the
    trunk is ``removable`` and, with *apply*, deleted by git's own safe delete, which refuses one
    that is not merged. Every other one is kept; a card's branch belongs to its board."""
    used = {tree.branch for tree in list_trees(repo)}
    listed = git_out(repo, "for-each-ref", "--format=%(refname:short)",
                     *(f"refs/heads/{prefix}" for prefix in GENERATED_PREFIXES if prefix != KANBAN_PREFIX))
    rows = []
    for branch in (listed or "").splitlines():
        if branch in used:
            continue
        state, trunk = merge_state(repo, f"refs/heads/{branch}")
        row = {"branch": branch, "merged": state, "trunk": trunk, "removed": False,
               "verdict": "removable" if state == MERGED else "keep"}
        if apply and state == MERGED:
            row["removed"] = run_git(repo, "branch", "-d", branch, mutate=True).returncode == 0
        rows.append(row)
    return rows


# ── live bindings: who is using a tree right now ─────────────────────────────

_LEASES: dict[str, int] = {}
_LEASE_LOCK = threading.Lock()
_BOUND: ContextVar[Path | None] = ContextVar("nerva_worktree_bound", default=None)


def _leased_paths() -> set[str]:
    with _LEASE_LOCK:
        return {path for path, count in _LEASES.items() if count > 0}


def in_use_paths() -> set[str]:
    return _leased_paths() | _session_tree_paths()


def acquire(path: Path | str) -> None:
    """Hold *path* in use (a reclaim keeps it) until :func:`release`."""
    key = str(Path(path).resolve())
    with _LEASE_LOCK:
        _LEASES[key] = _LEASES.get(key, 0) + 1


def release(path: Path | str) -> None:
    key = str(Path(path).resolve())
    with _LEASE_LOCK:
        if key in _LEASES:
            _LEASES[key] -= 1
            if _LEASES[key] <= 0:
                del _LEASES[key]


@contextlib.contextmanager
def lease(path: Path | str) -> Iterator[None]:
    acquire(path)
    try:
        yield
    finally:
        release(path)


def bound_tree() -> Path | None:
    """The worktree the code in flight is confined to (a child's or a session's), or None."""
    return _BOUND.get()


@contextlib.contextmanager
def tree_scope(path: Path | str) -> Iterator[Path]:
    """Confine the code in this context to *path*: file tools resolve inside it, and the
    tree is held in use (a reclaim keeps it) until the block ends."""
    resolved = Path(path).resolve()
    token = _BOUND.set(resolved)
    try:
        with lease(resolved):
            yield resolved
    finally:
        _BOUND.reset(token)


#: The tree of the delegated child whose code is in flight: a child's own, never a session's.
_CHILD: ContextVar[dict | None] = ContextVar("nerva_worktree_child", default=None)


def bound_child_tree() -> dict | None:
    """``{"path", "branch"}`` of the running child's own worktree, or None outside such a child."""
    child = _CHILD.get()
    return dict(child) if child else None


@contextlib.contextmanager
def child_tree_scope(row: dict) -> Iterator[Path]:
    """:func:`tree_scope` for a delegated child in its own tree (*row*: :meth:`ChildTree.to_dict`), which also
    ties its terminal commands to that tree."""
    with tree_scope(row["path"]) as tree:
        token = _CHILD.set({"path": str(tree), "branch": str(row.get("branch") or "")})
        try:
            yield tree
        finally:
            _CHILD.reset(token)


def _linked_git_dir(path: Path | str) -> Path | None:
    """git's own folder for the linked worktree at *path* (``<.git>/worktrees/<name>``), or None when it is none."""
    try:
        tree = Path(path)
        pointer = tree / ".git"
        if tree.is_symlink() or pointer.is_symlink() or not pointer.is_file():
            return None
        own = (tree / pointer.read_text(encoding="utf-8").removeprefix("gitdir:").strip()).resolve(strict=True)
        # The repository lists it: a pointer to a folder of somebody's making is no worktree.
        if own.parent.name != "worktrees" or tree.resolve() in own.parents or (own / (own / "gitdir").read_text(encoding="utf-8").strip()).resolve() != pointer.resolve():
            return None
        return own
    except (OSError, ValueError, RuntimeError):
        return None


def _head_branch(git_dir: Path) -> str | None:
    try:
        head = (git_dir / "HEAD").read_text(encoding="utf-8").strip()
    except (OSError, ValueError):
        return None
    return head.removeprefix("ref: refs/heads/") if head.startswith("ref: refs/heads/") else None


def tree_branch(path: Path | str) -> tuple[Path, str] | None:
    """``(the repository's .git, the branch)`` of the linked worktree at *path*, or None. Read from git's own files,
    without a program, so it is cheap enough to ask again right before a command starts."""
    own = _linked_git_dir(path)
    branch = _head_branch(own) if own is not None else None
    return (own.parent.parent, branch) if own is not None and branch is not None else None


def checkout_label(path: Path | str) -> tuple[str | None, str | None]:
    """``(branch, mark)`` of the checkout whose top is *path*: what a file checkpoint notes beside its folder.

    The branch is None on a detached HEAD and in a folder that is no checkout. The mark is there for a linked
    worktree alone: one that is removed and made again under the same name has another, even when the folder gets
    the same inode, so what the first one kept is never put into the second. Read without a program."""
    path = Path(path)
    own = _linked_git_dir(path)
    if own is not None:
        try:
            pointer = os.stat(path / ".git", follow_symlinks=False)
        except OSError:
            return None, None
        return _head_branch(own), f"{pointer.st_ino}-{pointer.st_mtime_ns}"
    git_dir = path / ".git"
    return (_head_branch(git_dir) if git_dir.is_dir() and not git_dir.is_symlink() else None), None


def child_tree_facts(child: Any) -> dict[str, str] | None:
    """What makes a child's tree this very tree, or None when it is not there on its own branch: its folder, branch and
    repository, and a mark of the folder that one made again under the same name does not have."""
    try:
        path = Path(child["path"])
        found = tree_branch(path)
        if found is None or found[1] != child["branch"] or path.resolve() != path:
            return None
        folder, pointer = path.stat(), (path / ".git").stat()
        return {"path": str(path), "branch": found[1], "git": str(found[0]),
                "mark": f"{folder.st_dev}-{folder.st_ino}-{pointer.st_ino}-{pointer.st_mtime_ns}"}
    except (KeyError, TypeError, OSError, ValueError, RuntimeError):
        return None


# ── session trees (H474): /worktree new binds a conversation to its own tree ──

_SESSIONS_LOCK = threading.Lock()


def sessions_path() -> Path:
    from agents.core.paths import data_path

    return data_path("worktrees", "sessions.json")


def _read_sessions(*, strict: bool = False) -> dict[str, dict]:
    """The bindings by session. *strict* raises when the file is there and cannot be read:
    a removal must not take that for "no conversation holds a tree"."""
    return _read_records(sessions_path(), strict=strict)


def _read_records(path: Path, *, strict: bool = False) -> dict[str, dict]:
    try:
        data = json.loads(open_text(path.read_text(encoding="utf-8")))
        if strict and not isinstance(data, dict):
            raise ValueError("the bindings file does not hold an object")
    except FileNotFoundError:
        return {}
    except (OSError, ValueError):
        if strict:
            raise
        logger.warning("worktree records unreadable (%s); none applied", path.name)
        return {}
    return {str(k): v for k, v in data.items() if isinstance(v, dict)} if isinstance(data, dict) else {}


def _write_sessions(data: dict[str, dict]) -> None:
    _write_records(sessions_path(), data)


def _write_records(path: Path, data: dict[str, dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    tmp.write_text(seal_text(json.dumps(data, sort_keys=True, indent=1)), encoding="utf-8")      # H495
    os.replace(tmp, path)


def session_tree(session_id: str) -> dict | None:
    with _SESSIONS_LOCK:
        return _read_sessions().get(str(session_id or "default"))


def session_bindings() -> dict[str, dict]:
    """Every conversation that is bound to a tree, with its record."""
    with _SESSIONS_LOCK:
        return _read_sessions()


def set_session_tree(session_id: str, record: dict | None) -> None:
    with _SESSIONS_LOCK:
        data = _read_sessions()
        key = str(session_id or "default")
        if record is None:
            data.pop(key, None)
        else:
            data[key] = dict(record)
        _write_sessions(data)


#: The trees a reclaim is taking away right now, once for each; read and written under ``_SESSIONS_LOCK``.
_REMOVING: list[str] = []


@contextlib.contextmanager
def _being_removed(path: Path) -> Iterator[None]:
    """While a tree is taken away nobody can claim it. A claim is one step under the same lock:
    it either was there before the reclaim looks for holders, or it sees this and is refused."""
    key = str(path)
    with _SESSIONS_LOCK:
        _REMOVING.append(key)
    try:
        yield
    finally:
        with _SESSIONS_LOCK:
            _REMOVING.remove(key)


def claim_session_tree(session_id: str, record: dict, owners: Owners | None = None, *, leased: int = 0) -> None:
    """Bind *session_id* to the tree of *record*, or raise :class:`WorktreeRefused` with who has it.

    One holder at a time: another conversation that still exists, a sub-agent, an editor and a
    reclaim in progress each keep the claim out. What a deleted conversation left is taken over.
    The check and the write are one step. A tree that this conversation held before is let go.
    *leased* is how many leases on the tree are the caller's own."""
    owners, key = owners or Owners(), str(session_id or "default")
    path = Path(record["path"]).resolve()
    owners.refresh()
    with _SESSIONS_LOCK:
        try:
            data = _read_sessions(strict=True)
        except (OSError, ValueError) as exc:
            raise WorktreeRefused("which conversation holds which tree could not be read") from exc
        if str(path) in _REMOVING or not path.is_dir():
            raise WorktreeRefused("the tree is gone, or it is being removed right now; /worktree list shows "
                                  "whether it is still there")
        bound = {sid: rec for sid, rec in data.items() if rec.get("path") and Path(rec["path"]).resolve() == path}
        for sid, rec in bound.items():
            if sid == key:
                continue
            state = owners.state(sid, rec)
            if state != "deleted":
                archived = ", which is archived: take it out of the archive first" if state == "archived" else ""
                raise WorktreeRefused(f"conversation {sid} works in it{archived}. /worktree off there lets it go")
        why = owners.taken(path)
        if why is not None:
            raise WorktreeRefused(why)
        with _LEASE_LOCK:
            busy = _LEASES.get(str(path), 0) > leased
        if busy:
            raise WorktreeRefused("something is being written in it right now; try again in a moment")
        _write_sessions({**{sid: rec for sid, rec in data.items() if sid == key or sid not in bound}, key: dict(record)})


def open_holder(path: Path | str, owners: Owners) -> str | None:
    """The conversation that works in the tree at *path* and can be gone on with, or None."""
    path = Path(path).resolve()
    with _SESSIONS_LOCK:
        bound = [(sid, rec) for sid, rec in _read_sessions(strict=True).items()
                 if rec.get("path") and Path(rec["path"]).resolve() == path]
    return next((sid for sid, rec in bound if owners.state(sid, rec) == "open"), None)


def move_session_tree(source: str, target: str) -> bool:
    """A conversation goes on under another id: its tree goes with it. Never raises."""
    try:
        with _SESSIONS_LOCK:
            data = _read_sessions(strict=True)
            if source == target or source not in data or target in data:
                return False
            # Its new id may not be saved yet, so its absence proves nothing (D23).
            data[target] = {**data.pop(source), "saved": False}
            _write_sessions(data)
        return True
    except (OSError, ValueError):
        logger.warning("the worktree of a conversation could not follow it to its new id", exc_info=True)
        return False


# ── what is known of a tree itself, whoever works in it ──────────────────────

def trees_path() -> Path:
    return sessions_path().with_name("trees.json")


def _tree_mark(path: Path) -> str | None:
    """What a folder made again under the same name does not have. Without the number of the
    disk, which another start of the computer can change."""
    try:
        pointer = os.lstat(path / ".git")
        return f"{os.lstat(path).st_ino}-{pointer.st_ino}-{pointer.st_mtime_ns}" if stat.S_ISREG(pointer.st_mode) else None
    except OSError:
        return None


def remember_tree(path: Path | str, facts: dict[str, Any]) -> None:
    """Keep where a tree began (:meth:`.worktree_base.Base.record`), for as long as it exists."""
    path = Path(path).resolve()
    with _SESSIONS_LOCK:
        data = _read_records(trees_path())
        data[str(path)] = {**facts, "created_at": time.time(), "mark": _tree_mark(path)}
        _write_records(trees_path(), data)


def tree_record(path: Path | str) -> dict | None:
    """What :func:`remember_tree` kept, when it is about this very tree."""
    path = Path(path).resolve()
    with _SESSIONS_LOCK:
        found = _read_records(trees_path()).get(str(path))
    return found if found and found.get("mark") and found["mark"] == _tree_mark(path) else None


def _forget_tree(path: Path) -> None:
    try:
        with _SESSIONS_LOCK:
            data = _read_records(trees_path(), strict=True)
            if data.pop(str(path), None) is not None:
                _write_records(trees_path(), data)
    except (OSError, ValueError):
        logger.warning("the record of the removed worktree %s could not be dropped", path, exc_info=True)


def _drop_bindings(path: Path) -> None:
    """Forget the bindings to a tree that was just removed, so a deleted chat that is
    restored later is never put into a new tree made under the same name."""
    _forget_tree(path)
    try:
        with _SESSIONS_LOCK:
            data = _read_sessions(strict=True)
            kept = {sid: rec for sid, rec in data.items()
                    if not rec.get("path") or Path(rec["path"]).resolve() != path}
            if len(kept) != len(data):
                _write_sessions(kept)
    except (OSError, ValueError):
        logger.warning("the bindings to the removed worktree %s could not be dropped", path, exc_info=True)


def _session_tree_paths() -> set[str]:
    try:
        with _SESSIONS_LOCK:
            return {str(Path(v["path"]).resolve()) for v in _read_sessions().values() if v.get("path")}
    except Exception:
        return set()


def mark_saved(session_id: str) -> None:
    """The conversation of a binding made before it was saved is saved now: from here on its
    absence means that it was deleted (D23)."""
    with contextlib.suppress(OSError, ValueError), _SESSIONS_LOCK:
        data = _read_sessions(strict=True)
        if data.get(session_id, {}).get("saved") is False:
            data[session_id]["saved"] = True
            _write_sessions(data)


def note_saved(store: Any, session_id: str, record: dict | None = None) -> None:
    """:func:`mark_saved` when *store* has the conversation. Blocking; never raises: not known, the tree stays held."""
    record = record or session_tree_or_none(session_id)
    if record is None or record.get("saved") is not False:
        return
    try:
        if store.session_row(session_id) is not None:
            mark_saved(session_id)
    except Exception:  # noqa: BLE001
        logger.debug("whether a worktree's conversation is saved could not be read", exc_info=True)


def gone_tree(session_id: str) -> str:
    """What a conversation whose own worktree is gone is told instead of the project's files, or ""."""
    record = session_tree_or_none(session_id)
    if not record or not record.get("branch") or not record.get("path") or Path(record["path"]).is_dir():
        return ""
    return (f"The worktree of this conversation, {record['path']}, is gone, so its file tools reach nothing. "
            "/worktree off moves it back to the project folder.")


def session_tree_or_none(session_id: str) -> dict | None:
    """The session's tree record (blocking read), or None — never raises."""
    try:
        return session_tree(session_id)
    except Exception:  # noqa: BLE001
        return None


def apply_session_tree(record: dict | None) -> Path | None:
    """At the start of a turn, in the turn's own context: confine it to the session's
    tree when *record* names one that exists, else clear any binding. Returns the tree.

    A conversation whose own worktree is gone (*record* has a ``branch``) stays bound to the
    place where it was: its file tools find nothing there, and do not change the project."""
    path = Path(record["path"]) if isinstance(record, dict) and record.get("path") else None
    if path is not None and not path.is_dir():
        if record.get("branch"):
            _BOUND.set(Path(os.path.abspath(path)))
            return None
        path = None
    resolved = path.resolve() if path is not None else None
    _BOUND.set(resolved)
    return resolved


def bind_session_tree(session_id: str) -> Path | None:
    """:func:`apply_session_tree` for *session_id* (reads the bindings file)."""
    return apply_session_tree(session_tree_or_none(session_id))


# ── the kernel and the switches: one gate for every write here ──────────────

def write_refusal(*, session_id: str | None = None, authorizer: Callable[..., Any] | None = None,
                  agent: str = "jarvis", title: str = "", payload: dict | None = None,
                  reversible: bool = False) -> str | None:
    """Why a worktree write may not run now, or None: the emergency stop, plan mode on
    the session, and — when the Action Kernel is on — anything but a ``file.write`` grant.
    *reversible* tells the kernel that the write only adds something of its own, which can be
    taken away again: its policy then decides it at that tier, for the origin of the turn, so a
    turn that read outside text and an owner's ``ask`` or ``off`` still do not get it."""
    from agents.core import estop

    if estop.is_engaged():
        return "the emergency stop is engaged"
    try:
        from agents.core.kernel.plan_mode import action_denial

        denied = action_denial("file.write", session_id=session_id)
    except Exception:  # noqa: BLE001 - fail closed
        denied = "plan mode: state unavailable"
    if denied:
        return denied
    if authorizer is None:
        return None
    try:
        from agents.core.kernel import Action, Verdict, kernel_enabled

        if not kernel_enabled():
            return None
        fields: dict[str, Any] = {}
        if reversible:
            from agents.core.action_origin import current_action_origin
            from agents.core.autonomy.policy import RiskTier

            payload = {**(payload or {}), "risk_tier": int(RiskTier.REVERSIBLE)}
            fields["origin"] = current_action_origin()
        decision = authorizer(Action(kind="file.write", agent=agent, title=title or "Git worktree",
                                     payload=dict(payload or {}), **fields))
    except Exception:  # noqa: BLE001 - fail closed
        return "the Action Kernel could not authorize it"
    if getattr(decision, "verdict", None) is Verdict.GRANT:
        return None
    return "the Action Kernel did not grant it: " + str(getattr(decision, "reason", ""))[:160]


@dataclass
class ChildTree:
    """A delegated child's tree (H402): where it is, its branch and the commit it began at."""

    repo: str
    path: str
    branch: str
    base: str
    created_at: float = field(default_factory=time.time)

    def to_dict(self) -> dict:
        return asdict(self)


def child_tree_name(spawn_id: str) -> str:
    """A filesystem- and ref-safe name for a spawn id."""
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "-", str(spawn_id)).strip("-.")[:60]
    return cleaned or "child"


def create_child_tree(project: Path | str, spawn_id: str) -> ChildTree:
    """``<repo>/.worktrees/<spawn>`` on ``sub/<spawn>``, from the repository's HEAD."""
    root = repo_root(project)
    if root is None:
        raise WorktreeRefused("the project folder is not a git repository")
    repo = main_repo(root) or root
    require_plain(repo)
    base = git_out(root, "rev-parse", "HEAD")
    if not base:
        raise WorktreeRefused("the repository has no commit to branch from")
    name = child_tree_name(spawn_id)
    tree = create(repo, repo / TREES_DIR / name, f"sub/{name}", base=base)
    acquire(tree.path)        # in use from the moment it exists; finish_child_tree releases it
    return ChildTree(repo=str(repo), path=tree.path, branch=f"sub/{name}", base=base)


def finish_child_tree(child: ChildTree, *, archive_to: Path | None = None,
                      waiting: set[Path] | None = None) -> dict[str, Any]:
    """After a child ends: remove its tree when it made nothing (no changed or new file, no
    commits since its base), else keep it and report the branch, commits and changed files —
    the reviewable artefact. *waiting* are the paths of calls the owner has not answered
    (:func:`waiting_paths`): a tree one of them is for is kept, or the approved edit would
    have nowhere to go."""
    repo, path = Path(child.repo), Path(child.path)
    release(child.path)
    report: dict[str, Any] = {"path": child.path, "branch": child.branch, "base": child.base[:12]}
    try:
        state = tree_state(path, base=child.base)
    except Exception:  # noqa: BLE001
        report.update(kept=True, reason="state_unreadable")
        return report
    changed = git_out(path, "diff", "--name-only", "--no-renames", "--no-textconv", "--no-ext-diff",
                      "--ignore-submodules=dirty",      # no second git in a folder whose settings are not the project's
                      child.base) or ""
    files = sorted({*changed.splitlines(), *state["tracked_changes"], *state["untracked"]})
    report.update(commits=state["unpushed"], changed_files=files[:50],
                  changed_files_total=len(files))
    if state["ignored"]:
        report.update(kept=True, reason="ignored_files")
        return report
    if state["tracked_changes"] or state["untracked"] or state["unpushed"] != 0:
        report.update(kept=True, reason="has_changes")
        return report
    if waits_for(path, waiting or set()):
        report.update(kept=True, reason="waiting_for_approval")
        return report
    try:
        result = reclaim(repo, path, base=child.base, archive_to=archive_to, automatic=True)
    except Exception as exc:  # noqa: BLE001
        report.update(kept=True, reason=f"reclaim_failed: {type(exc).__name__}")
        return report
    report.update(kept=not result.get("removed"), reason=result.get("reason"))
    if result.get("archive"):
        report["archive"] = result["archive"]
    return report


def commit_all(tree: Path | str, title: str, *, who: str) -> str | None:
    """H421: everything new and changed in *tree* as one commit on its branch, written by *who*. A word says why it is not
    committed. For the tree of a program that has ended and that the hub did not watch: the folder of a submodule is left
    alone, because git would run there with the settings it finds in it."""
    tree = Path(tree)
    require_plain(tree)
    state = tree_state(tree)
    changed = [*state["tracked_changes"], *state["untracked"]]
    if not changed:
        return None
    if len(changed) > ARCHIVE_MAX_FILES:
        return "too_many_files"
    size = 0
    for name in changed:
        with contextlib.suppress(OSError):
            size += (tree / name).lstat().st_size
    if size > ARCHIVE_MAX_BYTES:
        return "too_large"
    listed = run_git(tree, "ls-files", "-z", "-s", limit=GIT_INDEX_OUTPUT)
    if listed.returncode:
        raise RuntimeError("git ls-files failed")
    links = [entry.partition("\t")[2] for entry in listed.stdout.split("\0") if entry.startswith("160000 ")]
    for argv in (("add", "-A", "--", ".", *(f":(exclude,literal,top){link}" for link in links)),
                 ("-c", f"user.name={who}", "-c", "user.email=outside-agent@nerva.invalid", "commit", "-q", "--no-verify", "--no-gpg-sign",
                  "-m", title)):
        done = run_git(tree, *argv, mutate=True, timeout=60.0)
        if done.returncode:
            raise RuntimeError(f"git {argv[-3] if 'commit' in argv else argv[0]} failed: {done.stdout[-200:]}")
    return None


#: Queued calls that name a file or folder, and every state in which one can still run.
_WAITING_KINDS = ("toolrpc.file_write", "toolrpc.file_patch", "toolrpc.file_delete", "toolrpc.terminal_run")
_WAITING_STATES = ("proposed", "blocked", "deferred", "approved", "running")


def waiting_paths(queue: Any) -> set[Path]:
    """The files and folders that queued, unfinished tool calls name (raises when the queue
    cannot be read: the caller then keeps the tree)."""
    if not callable(getattr(queue, "list", None)):
        return set()
    found: set[Path] = set()
    for kind in _WAITING_KINDS:
        for status in _WAITING_STATES:
            for task in queue.list(status=status, kind=kind, limit=10_000):
                args = (task.payload or {}).get("args") or {}
                found.update(Path(args[key]).resolve() for key in ("tree", "path", "cwd")
                             if isinstance(args.get(key), str) and os.path.isabs(args[key]))
    return found


def waits_for(tree: Path, waiting: set[Path]) -> bool:
    tree = tree.resolve()
    return any(tree == path or tree in path.parents for path in waiting)


__all__ = [
    "ARCHIVE_MAX_BYTES", "ChildTree", "GENERATED_PREFIXES", "Owners", "PROTECTED_BRANCHES", "TREES_DIR", "Tree",
    "WorktreeRefused", "apply_session_tree", "archive_scratch", "bind_session_tree", "bound_child_tree", "bound_tree",
    "check_branch", "child_tree_facts", "child_tree_scope", "claim_session_tree", "classify", "classify_all",
    "commit_all", "config_refusal", "create", "create_child_tree", "finish_child_tree", "git_out", "gone_tree", "ignored_files",
    "in_use_paths", "is_protected", "lease", "list_trees", "main_repo", "move_session_tree", "note_saved", "open_holder", "prune",
    "reclaim",
    "remember_tree", "removal_plan", "repo_root", "require_plain", "run_git", "run_git_bytes", "session_tree", "set_session_tree",
    "tree_branch", "tree_record", "tree_scope", "tree_state",
    "valid_name", "waiting_paths", "waits_for", "write_refusal",
]
