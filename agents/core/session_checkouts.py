"""D05: the checkouts and branches a conversation really changed.

A conversation can work in more than one place: the project folder, a nested repository, a
worktree of its own, the worktrees of its sub-agents. The list of folders the tools *looked*
at (``project_context``) says nothing about that, so what an approved tool call changed is
recorded here: the top folder of the checkout, the branch it was on, the folders inside it
and, for a sub-agent's call, which sub-agent.

- **An edit** (``file_write``, ``file_patch``, ``file_delete``) names its file: the nearest
  folder above it with a ``.git`` is the checkout.
- **A command** (``terminal_run`` on this computer) can change directory and commit
  anywhere, so the checkouts it can reach (:func:`reachable`: the one it starts in, the
  folders its words name, the other worktrees of those repositories and every repository
  nested in them) are read before and after it. One counts when a file, the branch or a
  commit in it changed; a command that only looks changes none. Branches it committed on and
  left again are read from the reflog lines it added. One it starts in or names that has too
  many files to compare is listed as ``unsure`` rather than left out. Files in build and cache
  folders do not count, a branch moved without being checked out (``git branch -f``) is not
  seen, and a change someone else made in the same moment cannot be told apart.
- **No program runs to record this.** ``.git``, ``HEAD`` and the reflog are read as files, so
  a repository's config never matters here.

A gated call runs after its turn, from the queue, perhaps after a restart, so the
conversation (and sub-agent) that asked for it is stored beside the result. Both tables live
in the checkpoint database; they go when the conversation is deleted, and come back with it.
"""
from __future__ import annotations

import contextlib
import hashlib
import json
import logging
import os
import re
import sqlite3
import time
from collections.abc import Iterable, Iterator, Mapping
from contextvars import ContextVar
from dataclasses import dataclass
from pathlib import Path
from typing import Any

logger = logging.getLogger("jarvis.session_checkouts")

#: Rows kept for one conversation and folders kept in a row, newest first; tasks remembered.
KEEP = 200
KEEP_FOLDERS = 20
KEEP_TASKS = 2000
#: The most places one command is looked for in, and the most files compared in each.
MAX_STARTS = 16
MAX_ENTRIES = 20_000
MAX_REFLOG_BYTES = 256_000
_SHA = re.compile(r"[0-9a-f]{7,64}\Z")

#: ``(conversation, spawn id)`` while a sub-agent's turn runs.
_CHILD: ContextVar[tuple[str, str] | None] = ContextVar("d05_child", default=None)


def initialize(conn: sqlite3.Connection) -> None:
    conn.execute("CREATE TABLE IF NOT EXISTS session_checkouts (session_id TEXT NOT NULL, path TEXT NOT NULL, "
                 "branch TEXT NOT NULL, child TEXT NOT NULL, repo TEXT NOT NULL, head TEXT NOT NULL, "
                 "folders TEXT NOT NULL, via TEXT NOT NULL, first_at REAL NOT NULL, last_at REAL NOT NULL, "
                 "PRIMARY KEY(session_id, path, branch, child))")
    conn.execute("CREATE TABLE IF NOT EXISTS session_checkout_tasks (task_id INTEGER PRIMARY KEY, "
                 "session_id TEXT NOT NULL, child TEXT NOT NULL)")
    conn.execute("CREATE TRIGGER IF NOT EXISTS session_checkouts_delete AFTER DELETE ON sessions BEGIN "
                 "DELETE FROM session_checkouts WHERE session_id=OLD.id; "
                 "DELETE FROM session_checkout_tasks WHERE session_id=OLD.id; END")


# ── who is asking ────────────────────────────────────────────────────────────

@contextlib.contextmanager
def child_scope(session: str | None, spawn_id: str | None) -> Iterator[None]:
    """A sub-agent's turn: what it changes belongs to the conversation it works for. A
    sub-agent of a sub-agent belongs to the same conversation."""
    outer = _CHILD.get()
    owner = outer[0] if outer else str(session or "")
    token = _CHILD.set((owner, str(spawn_id or "")))
    try:
        yield
    finally:
        _CHILD.reset(token)


def _asking() -> tuple[str, str]:
    child = _CHILD.get()
    if child is not None:
        return child
    from .llm.request_context import current_session

    return str(current_session() or ""), ""


# ── reading a checkout without running git ───────────────────────────────────

@dataclass(frozen=True)
class Checkout:
    root: Path
    git_dir: Path

    @property
    def repo(self) -> Path:
        """The primary checkout (a linked worktree's ``commondir`` leads to it)."""
        common = self.git_dir
        with contextlib.suppress(OSError):
            common = (self.git_dir / _line(self.git_dir / "commondir")).resolve()
        return common.parent if common.name == ".git" else self.root


def _line(path: Path) -> str:
    with path.open("rb") as stream:
        return stream.read(4096).decode("utf-8", "surrogateescape").split("\n", 1)[0].strip()


def _checkout_at(folder: Path) -> Checkout | None:
    dot = folder / ".git"
    try:
        if dot.is_dir():
            return Checkout(folder, dot)
        if dot.is_file() and (line := _line(dot)).startswith("gitdir:"):
            return Checkout(folder, (folder / line[len("gitdir:"):].strip()).resolve())
    except OSError:
        logger.debug("a .git entry could not be read", exc_info=True)
    return None


def checkout_of(path: Path) -> Checkout | None:
    """The checkout *path* (a file or folder, perhaps gone by now) lies in, the nearest one."""
    return next((found for folder in (path, *path.parents) if (found := _checkout_at(folder))), None)


def _head(checkout: Checkout) -> tuple[str, str]:
    """``(branch, commit)``: the branch is '' on a detached HEAD, the commit is '' on a branch."""
    try:
        line = _line(checkout.git_dir / "HEAD")
    except OSError:
        return "", ""
    if line.startswith("ref: refs/heads/"):
        return line[len("ref: refs/heads/"):], ""
    return "", line[:12] if _SHA.match(line) else ""


# ── what a command changed ───────────────────────────────────────────────────

@dataclass(frozen=True)
class Mark:
    """One checkout as it was read: its HEAD, the length of its reflog and its files by folder."""

    checkout: Checkout
    head: tuple[str, str]
    log: int
    files: dict[str, str] | None        # None when there were too many to compare


def _mark(checkout: Checkout, files: dict[str, str] | None) -> Mark:
    try:
        log = (checkout.git_dir / "logs" / "HEAD").stat().st_size
    except OSError:
        log = 0
    return Mark(checkout, _head(checkout), log, files)


def _walk(start: Path, seen: dict[Path, Mark], apart: Iterable[Path] = ()) -> bool:
    """Read the checkout at *start* and every one nested in it into *seen*; False when it
    holds more than :data:`MAX_ENTRIES` files and was not read to the end. The folders in
    *apart* are read on their own, so neither a large tree around one nor a build folder it
    lies in hides it."""
    from .verify.evidence import _TREE_SKIP

    found: dict[Path, tuple[Checkout, dict[str, str]]] = {}
    inside: dict[str, Path] = {}
    others = {str(root) for root in apart} - {str(start)}
    count, complete = 0, True
    for here, dirs, files in os.walk(start, followlinks=False):
        folder = Path(here)
        if (".git" in dirs or ".git" in files) and (checkout := _checkout_at(folder)) is not None:
            found[folder] = (checkout, {})
            inside[here] = folder
        else:
            inside[here] = inside.get(os.path.dirname(here), start)
        dirs[:] = sorted(d for d in dirs if d not in _TREE_SKIP and os.path.join(here, d) not in others)
        count += len(files) + 1
        if count > MAX_ENTRIES:
            complete = False
            break
        root = inside[here]
        if root not in found:
            continue
        digest = hashlib.sha256()
        links = (d for d in dirs if os.path.islink(os.path.join(here, d)))     # os.walk lists these as folders
        names = sorted({*files, *links} - {".git"})
        for name in names:
            path = os.path.join(here, name)
            with contextlib.suppress(OSError):
                info = os.lstat(path)
                digest.update(f"{path}\0{info.st_size}\0{info.st_mtime_ns}\0{info.st_mode}\n".encode(
                    "utf-8", "surrogateescape"))
        if names:
            found[root][1][folder.relative_to(root).as_posix()] = digest.hexdigest()
    for root, (checkout, folders) in found.items():
        seen[root] = _mark(checkout, folders if complete else None)
    return complete


def _words(command: str, depth: int = 2) -> list[str]:
    from .environments.execution import parse_argv

    words = parse_argv(command)[0] or command.split()        # as the terminal itself splits it
    # ``bash -c "cd lib && git commit"``: the quoted script is words too.
    return [part for word in words
            for part in ([word, *_words(word, depth - 1)] if depth and len(word.split()) > 1 else [word])]


def _named_folders(command: str, cwd: Path) -> list[Path]:
    """The folders a command's words name, each ``cd`` followed as far as it can be read."""
    here, found, after_cd = cwd, [], False
    for word in _words(command)[:400]:
        word = (word.rpartition("=")[2] if word.startswith("--") else word).strip("\"'();&|")
        if word in {"cd", "pushd", "chdir"}:
            after_cd = True
            continue
        if word and len(word) < 4096 and "\0" not in word:
            with contextlib.suppress(OSError, RuntimeError, ValueError):
                place = (here / Path(word).expanduser()).resolve()
                if place.exists():
                    found.append(place)
                    here = place if after_cd and place.is_dir() else here
        after_cd = False
    return found


def reachable(command: str, cwd: Path, allowed: Any) -> tuple[list[Path], set[Path]]:
    """The checkouts to compare around a command: where it starts, what it names, and the
    other worktrees of those repositories, inside the owner's file roots (*allowed*). The
    second value is the first two of these."""
    own = checkout_of(cwd)
    starts: list[Path] = [own.root] if own is not None else []
    named = set(starts)

    def add(root: Path) -> None:
        if root not in starts and len(starts) < MAX_STARTS and allowed(root):
            starts.append(root)

    for place in (cwd, *_named_folders(command, cwd)):
        checkout = checkout_of(place)
        if checkout is None:
            if place.is_dir():
                add(place)                   # a folder of several repositories, or a new clone's
            continue
        add(checkout.root)
        named.add(checkout.root)
        repo = checkout.repo
        add(repo)
        with contextlib.suppress(OSError):
            for entry in sorted((repo / ".git" / "worktrees").iterdir()):
                with contextlib.suppress(OSError):
                    add(Path(_line(entry / "gitdir")).parent.resolve())
    return starts, named


@dataclass(frozen=True)
class Survey:
    command: str
    cwd: Path
    allowed: Any
    starts: tuple[Path, ...]
    named: set[Path]        # the checkout it starts in and those its words name
    marks: dict[Path, Mark]
    complete: bool          # every checkout the command can reach is in ``marks``


def survey(command: str, cwd: Path, allowed: Any, also: Iterable[Path] = ()) -> Survey:
    """Read the checkouts around *command*; *also* are those an earlier survey read, which
    the command may have unlinked since."""
    found, named = reachable(command, cwd, allowed)
    starts = tuple(dict.fromkeys([*also, *found]))
    marks: dict[Path, Mark] = {}
    read = [_walk(start, marks, starts) for start in starts]
    return Survey(command, cwd, allowed, starts, named, marks, all(read) and len(starts) < MAX_STARTS)


def _committed_on(before: Mark, after: Mark) -> set[str]:
    """The branches the reflog lines added since *before* moved, a checkout's own aside."""
    if after.log <= before.log:
        return set()
    try:
        with (after.checkout.git_dir / "logs" / "HEAD").open("rb") as stream:
            stream.seek(before.log)
            text = stream.read(MAX_REFLOG_BYTES).decode("utf-8", "replace")
    except OSError:
        return set()
    branch, found = before.head[0], set()
    for line in text.splitlines():
        what = line.partition("\t")[2]
        moved = re.match(r"checkout: moving from \S+ to (\S+)\Z", what)
        if moved:
            branch = "" if _SHA.match(moved[1]) else moved[1]
        elif what and branch:
            found.add(branch)
    return found


#: One branch that changed: ``(checkout, branch, commit, how, the folders with changed files)``.
Change = tuple[Checkout, str, str, str, list[str]]


def compare(before: Survey, after: Survey) -> list[Change]:
    """Each branch the command changed."""
    out: list[Change] = []
    for root, now in after.marks.items():
        was = before.marks.get(root)
        if was is None:                                     # a clone or a worktree it made
            if before.complete:
                out.append((now.checkout, *now.head, "command", []))
            elif root in after.starts and len(before.starts) < MAX_STARTS:
                out.append((now.checkout, *now.head, "unsure", []))
            continue
        known = was.files is not None and now.files is not None
        folders = sorted(name for name in {*was.files, *now.files}
                         if was.files.get(name) != now.files.get(name)) if known else []
        if was.head != now.head or was.log != now.log or folders:
            branches = _committed_on(was, now)
            out.append((now.checkout, *now.head, "command", folders))
            out.extend((now.checkout, branch, "", "command", []) for branch in sorted(branches - {now.head[0]}))
        elif not known and root in before.named:
            out.append((now.checkout, *now.head, "unsure", []))
    out.extend((was.checkout, *was.head, "command", []) for root, was in before.marks.items()
               if root not in after.marks and _checkout_at(root) is None)      # one it removed
    return out


# ── the record ───────────────────────────────────────────────────────────────

class SessionCheckouts:
    """The two tables, over the hub's checkpoint store (read at each call). Recording never
    raises into the tool call it follows."""

    def __init__(self, orch: Any) -> None:
        self._orch = orch

    def _store(self) -> Any:
        store = getattr(self._orch, "checkpoints", None)
        return store if getattr(store, "_conn", None) is not None else None

    def note_task(self, task_id: object) -> None:
        """A gated call of this turn was queued: remember which conversation asked."""
        session, child = _asking()
        store = self._store()
        if not session or store is None or type(task_id) is not int or task_id <= 0:
            return
        try:
            with store._lock, store._conn as conn:
                conn.execute("INSERT OR REPLACE INTO session_checkout_tasks VALUES(?,?,?)", (task_id, session, child))
                conn.execute("DELETE FROM session_checkout_tasks WHERE task_id <= ? - ?", (task_id, KEEP_TASKS))
        except Exception:  # noqa: BLE001
            logger.warning("which conversation asked for a call was not recorded", exc_info=True)

    def asking_child(self, task_id: object) -> str:
        """The sub-agent that asked for a queued call, or ""."""
        try:
            return self._asked_by(task_id)[1]
        except Exception:  # noqa: BLE001
            logger.warning("which sub-agent asked for a call could not be read", exc_info=True)
            return ""

    def _asked_by(self, task_id: object) -> tuple[str, str]:
        store = self._store()
        if store is None or type(task_id) is not int:
            return "", ""
        with store._lock:
            row = store._conn.execute("SELECT session_id, child FROM session_checkout_tasks WHERE task_id=?",
                                      (task_id,)).fetchone()
        return (row[0], row[1]) if row else ("", "")

    def _add(self, task_id: object, found: Iterable[Change]) -> None:
        session, child = self._asked_by(task_id)
        store = self._store()
        if not session or store is None:
            return
        now = time.time()
        with store._lock, store._conn as conn:
            for checkout, branch, head, how, changed in found:
                key = (session, str(checkout.root), branch, child)
                row = conn.execute("SELECT folders, via FROM session_checkouts WHERE session_id=? AND path=? "
                                   "AND branch=? AND child=?", key).fetchone()
                folders, via = (json.loads(row[0]), json.loads(row[1])) if row else ([], [])
                readable = (name.encode("utf-8", "replace").decode("utf-8") for name in changed)
                folders = list(dict.fromkeys([*readable, *folders]))[:KEEP_FOLDERS]
                conn.execute(
                    "INSERT INTO session_checkouts VALUES(?,?,?,?,?,?,?,?,?,?) ON CONFLICT(session_id,path,branch,child) "
                    "DO UPDATE SET repo=excluded.repo, head=excluded.head, folders=excluded.folders, "
                    "via=excluded.via, last_at=excluded.last_at",
                    (*key, str(checkout.repo), head, json.dumps(folders), json.dumps(sorted({*via, how})), now, now))
            conn.execute("DELETE FROM session_checkouts WHERE session_id=? AND rowid NOT IN (SELECT rowid FROM "
                         "session_checkouts WHERE session_id=? ORDER BY last_at DESC, rowid DESC LIMIT ?)",
                         (session, session, KEEP))

    def record_edit(self, task_id: object, path: object, result: Mapping) -> None:
        """An approved edit of *path* returned *result*; one that was refused changed nothing."""
        receipt = result.get("mutation_receipt")
        outcome = receipt.get("outcome") if isinstance(receipt, Mapping) else None
        if not isinstance(path, str) or not (result.get("ok") is True or outcome in ("applied", "unknown")):
            return
        try:
            target = Path(path)
            folder = target.parent.resolve()
            checkout = checkout_of(folder)
            if checkout is not None:
                name = folder.relative_to(checkout.root).as_posix()
                self._add(task_id, [(checkout, *_head(checkout), "edit", [name])])
        except Exception:  # noqa: BLE001
            logger.warning("the checkout an edit changed was not recorded", exc_info=True)

    def before_command(self, task_id: object, command: object, cwd: object, own_tree: Any = None) -> Survey | None:
        """Read what a local command can reach, before it runs; None when no conversation
        asked for it, or it cannot be read. *own_tree*: it is shut into this tree (H402)."""
        try:
            from .environments.local_transport import LocalHostTransport
            from .file_tools import FileScope

            if not self._asked_by(task_id)[0] or not isinstance(command, str):
                return None
            jail = LocalHostTransport([own_tree["path"]]) if own_tree else LocalHostTransport.from_env()
            folder = jail.resolve_cwd(cwd if isinstance(cwd, str) else None)
            if folder is None:
                return None
            scope = FileScope([*FileScope.from_env().roots, *jail.roots])
            return survey(command, folder, lambda root: scope.root_for(root) is not None)
        except Exception:  # noqa: BLE001
            logger.warning("the checkouts a command can change were not read", exc_info=True)
            return None

    def record_command(self, task_id: object, before: Survey | None) -> None:
        """The command that *before* was read for has ended, whatever its exit code."""
        if before is None:
            return
        try:
            found = compare(before, survey(before.command, before.cwd, before.allowed, before.starts))
            if found:
                self._add(task_id, found)
        except Exception:  # noqa: BLE001
            logger.warning("the checkouts a command changed were not recorded", exc_info=True)

    def rows(self, session_id: str) -> list[dict[str, Any]]:
        """What *session_id* and its sub-agents changed, newest first."""
        return self._rows("session_id", session_id)

    def of_child(self, spawn_id: str) -> list[dict[str, Any]]:
        """H197: what one sub-agent changed, in whichever conversation it worked for."""
        return self._rows("child", spawn_id)

    def _rows(self, column: str, value: str) -> list[dict[str, Any]]:
        store = self._store()
        if store is None:
            return []
        with store._lock:
            cursor = store._conn.execute(
                "SELECT path, repo, branch, head, child, folders, via, first_at, last_at FROM session_checkouts "
                f"WHERE {column}=? ORDER BY last_at DESC, rowid DESC", (value,))  # nosec B608 - one of two fixed names
            names = [column[0] for column in cursor.description]
            found = [dict(zip(names, row, strict=True)) for row in cursor.fetchall()]
        return [{**row, "folders": json.loads(row["folders"]), "via": json.loads(row["via"])} for row in found]


# ── the view: what is there now ──────────────────────────────────────────────

#: Folders whose state git is asked for in one view; the rest say ``not_read``.
MAX_STATES = 30


def _state(path: Path, refusal: Any) -> dict[str, Any]:
    from . import worktrees

    if not path.is_dir():
        return {"state": "missing"}
    checkout = _checkout_at(path)
    if checkout is None:
        return {"state": "missing"}
    refused = refusal(str(path))
    if refused:
        return {"state": "unreadable", "reason": refused}
    branch, head = _head(checkout)
    try:
        state = worktrees.tree_state(path)
    except Exception:  # noqa: BLE001 - said in the row, never read as clean
        logger.warning("a checkout's state could not be read", exc_info=True)
        return {"state": "unreadable", "reason": "git_status_failed", "branch": branch, "head": head}
    changed, new = len(state["tracked_changes"]), len(state["untracked"])
    return {"state": "dirty" if changed or new else "clean", "branch": branch, "head": head, "changed": changed,
            "untracked": new, "unpushed": state["unpushed"] if state["unpushed"] >= 0 else None}


def view(rows: list[dict[str, Any]], *, refusal: Any, reviews: Mapping[str, list[dict]]) -> list[dict[str, Any]]:
    """*rows* with each folder's state now, the F56 reviews saved for that very folder, and
    whether the folder is still on the branch that was changed. *refusal* says why the
    review tool may not open a folder. Blocking (git)."""
    states: dict[str, dict] = {}
    out = []
    for row in rows:
        path = row["path"]
        if path not in states:
            states[path] = _state(Path(path), refusal) if len(states) < MAX_STATES else {"state": "not_read"}
        now = states[path]
        same = "branch" in now and now["branch"] == row["branch"] and (bool(row["branch"]) or now["head"] == row["head"])
        related = [{"review_id": r.get("review_id"), "title": r.get("title"), "branch": r.get("branch"),
                    "open_comments": sum(1 for c in r.get("comments") or [] if not c.get("resolved")),
                    "updated_at": r.get("updated_at")}
                   for r in reviews.get(path, []) if r.get("branch") == (row["branch"] or "HEAD")]
        out.append({**row, "now": now, "on_branch": same, "reviews": related,
                    "reviewable": same and now["state"] in ("clean", "dirty")})
    return out
