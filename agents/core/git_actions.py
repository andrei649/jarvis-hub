"""git_actions.py: what the owner does with a reviewed diff, and how each step is taken back (H186).

Seven actions on one checkout. Three change only git's index or the branch that is checked
out, and run at the owner's own click: ``stage``, ``unstage`` and ``branch`` (a new branch
where the work already is). Four wait as a card of the irreversible tier (``git.action``,
:mod:`agents.core.autonomy.irreversible`): ``discard``, ``commit``, ``push`` and
``pull_request``. So does taking back a discard, a commit, a push or a pull request.

**What was shown is what runs.** :func:`plan` reads the exact state an action rests on (the
index entries and the bytes of each named file, the whole index for a commit, the commit, the
branch, the address and what is known of the remote's branch for a push) and gives it a digest. The click
and the accepted card both name that digest, and the page also sends back what its diff was read from (:func:`seen`). The state is read again right before the action,
and when anything moved the action is refused (``preview_changed``) and nothing is done.

**Each action leaves a receipt that says how far its undo goes.**

* stage, unstage: the index entries of these files as they were, while they still are what the
  action left;
* discard: the bytes, the mode and the index entries of these files. They are written into the
  repository's own object store first and held there by ``refs/nerva/undo/<id>``, so git never
  cleans them up; a file that changed since is not overwritten;
* commit: the branch goes back to the commit before it, while the branch still is at this commit and no
  remote has it. No file changes, and its changes are staged again;
* branch: the earlier branch is checked out again and the new one goes, while it has no commit
  of its own;
* push: the remote's branch goes back to what it was (or goes, when the push made it), only
  while it still is exactly the pushed commit;
* pull request: it is closed, while it is open.

An undo has no undo of its own: the action can be done again.

**Git never runs a program a repository chose**: everything goes through the hardened git of
:mod:`agents.core.worktrees`, so the project's hooks do not run and commits are not signed.
The plan says so where the project has a hook. A commit is written with ``commit-tree`` from
the index that was shown, so no editor, template or hook comes in between.

Nerva's own installation is never the working directory of an action.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import re
import stat
import subprocess  # nosec B404 - only its exception classes
import threading
import time
import unicodedata
import uuid
from collections.abc import Callable, Iterable
from contextlib import suppress
from pathlib import Path
from typing import Any

from agents.core import worktrees
from agents.core.env_config import env_str
from agents.core.paths import app_root, data_path
from agents.core.persistence import JsonStore

logger = logging.getLogger("jarvis.git_actions")

APPROVAL_KIND = "git.action"
#: Done at the click: they change no file, no commit and nothing outside this computer.
AT_ONCE = ("stage", "unstage", "branch")
ASKED = ("discard", "commit", "push", "pull_request")
ACTIONS = (*AT_ONCE, *ASKED)
MAX_PATHS = 2000
#: A discard keeps every byte it takes away, so it has the bounds of the worktree archive.
MAX_DISCARD = 500
MAX_KEPT_BYTES = worktrees.ARCHIVE_MAX_BYTES
MAX_MESSAGE = 8000
#: One text of a signed card holds 16,384 characters.
MAX_PULL_TEXT = 16_000
#: Files named on a card; the count is always there.
MAX_LISTED = 100
#: Receipts kept. An older discard loses its row and keeps its ``refs/nerva/undo`` in the repository.
MAX_RECEIPTS = 300
UNDO_REF = "refs/nerva/undo/"
_SHA = re.compile(r"[0-9a-f]{40}(?:[0-9a-f]{24})?\Z")
_CODE = re.compile(r"[ MADRCUT?!]{2}\Z")
#: ``git add -N``: the index has the name and not the text. The second is of a file that HEAD has.
_NOTED = (" A", "DA")
_BUSY_FILES = ("MERGE_HEAD", "CHERRY_PICK_HEAD", "REVERT_HEAD", "rebase-merge", "rebase-apply", "sequencer", "BISECT_LOG")
_HOOKS = {"commit": ("pre-commit", "prepare-commit-msg", "commit-msg", "post-commit"), "push": ("pre-push",)}
#: One local change of a repository at a time; a push does not hold it.
_LOCAL = threading.Lock()
_ROWS = threading.RLock()
#: What was under way before this hub started is not under way any more.
_STARTED = time.time()


class GitActionRefused(ValueError):
    """A bounded refusal: a code, and a sentence for the owner that says what to do."""

    def __init__(self, code: str, detail: str = "", **extra: Any):
        self.code, self.detail, self.extra = code, detail, extra
        super().__init__(detail or code)

    def as_dict(self) -> dict:
        return {"error": self.code, **({"detail": self.detail} if self.detail else {}), **self.extra}


# ── git ──────────────────────────────────────────────────────────────────────

def git(repo: Path, *args: str, mutate: bool = False, stdin: bytes | None = None, limit: int = worktrees.GIT_OUTPUT,
        timeout: float = 60.0, missing: bool = False) -> bytes:
    """The output of one git command; with *missing* a git that says no answers ``b""``."""
    try:
        done = worktrees.run_git_bytes(repo, *args, mutate=mutate, stdin=stdin, limit=limit, timeout=timeout, errors=False)
    except subprocess.TimeoutExpired as exc:
        raise GitActionRefused("git_too_slow", "git took too long in this project") from exc
    except OSError as exc:
        raise GitActionRefused("git_unavailable", "git could not be started") from exc
    if done.stderr:
        raise GitActionRefused("too_large", "this project is too large to do that here; use git in a terminal")
    if done.returncode and not missing:
        verb = next(arg for at, arg in enumerate(args) if not arg.startswith("-") and (not at or args[at - 1] != "-c"))
        raise GitActionRefused("git_failed", f"`git {verb}` did not work here, so nothing more was done. `git status` in a terminal may say why")
    return b"" if done.returncode else done.stdout


def line(repo: Path, *args: str, missing: bool = True) -> str:
    return git(repo, *args, missing=missing).decode("utf-8", "replace").strip()


def _names(raw: bytes) -> list[str]:
    return [os.fsdecode(name) for name in raw.split(b"\0") if name]


def _z(names: Iterable[str]) -> bytes:
    return b"".join(os.fsencode(name) + b"\0" for name in names)


def head_of(repo: Path) -> tuple[str, str]:
    """``(branch, commit)``; "" for no branch (a commit is checked out) and for no commit yet."""
    return line(repo, "symbolic-ref", "--quiet", "--short", "HEAD"), line(repo, "rev-parse", "--verify", "--quiet", "HEAD^{commit}")


def status(repo: Path) -> dict[str, str]:
    """``{path: two letters}`` of git: what is staged, then what is not. ``??`` is a file git does not know."""
    raw = git(repo, "status", "--porcelain=v1", "-z", "--untracked-files=all", "--ignore-submodules=dirty", "--no-renames",
              limit=worktrees.GIT_INDEX_OUTPUT)
    found: dict[str, str] = {}
    for entry in _names(raw):
        code, name = entry[:2], entry[3:]
        if name and _CODE.fullmatch(code):       # a file staged as deleted and there again has two lines
            found[name] = found[name][0] + "?" if name in found else code
    return found


def index(repo: Path) -> dict[str, list[str]]:
    """``{path: ["mode id stage", …]}``, the whole index."""
    found: dict[str, list[str]] = {}
    for entry in _names(git(repo, "ls-files", "-s", "-z", limit=worktrees.GIT_INDEX_OUTPUT)):
        facts, _, name = entry.partition("\t")
        found.setdefault(name, []).append(facts)
    return found


def _at_head(repo: Path, commit: str) -> dict[str, list[str]]:
    if not commit:
        return {}
    found = {}
    for entry in _names(git(repo, "ls-tree", "-r", "-z", "--full-tree", commit, limit=worktrees.GIT_INDEX_OUTPUT)):
        facts, _, name = entry.partition("\t")
        mode, _, ident = facts.split(" ")
        found[name] = [f"{mode} {ident} 0"]
    return found


def _put_entries(repo: Path, entries: dict[str, list[str]], ita: Iterable[str] = ()) -> None:
    """Make the index hold exactly *entries* for these paths; the rest of it stays."""
    zero = "0" * (64 if line(repo, "rev-parse", "--show-object-format") == "sha256" else 40)
    feed = b""
    for name, facts in entries.items():
        feed += f"0 {zero} 0\t".encode() + os.fsencode(name) + b"\0"
        feed += b"".join(fact.encode() + b"\t" + os.fsencode(name) + b"\0" for fact in facts)
    git(repo, "update-index", "-z", "--index-info", mutate=True, stdin=feed)
    if ita := sorted(ita):                       # noted with `git add -N`: named in the index, without its text
        _put_entries(repo, {name: [] for name in ita})
        git(repo, "--literal-pathspecs", "add", "--intent-to-add", "--pathspec-from-file=-", "--pathspec-file-nul",
            mutate=True, stdin=_z(ita))


# ── files ────────────────────────────────────────────────────────────────────

def _place(repo: Path, name: str) -> Path:
    """Where *name* is, when each folder on the way is a folder of the checkout itself."""
    parts = name.split("/")
    if not name or any(part in ("", ".", "..") for part in parts) or parts[0].casefold() == ".git":
        raise GitActionRefused("bad_path", "one of the names is not a file of this project")
    here = repo
    for part in parts[:-1]:
        here = here / part
        try:
            info = here.lstat()
        except FileNotFoundError:
            continue
        if not stat.S_ISDIR(info.st_mode) or here.is_junction():
            raise GitActionRefused("in_the_way", f"{shown(here.relative_to(repo).as_posix())} is not a folder any more, so "
                                                 f"{shown(name)} cannot be reached")
    return repo.joinpath(*parts)


def read_file(path: Path, *, digest: bool = False) -> tuple[str, bytes, int]:
    """``(kind, bytes, mode)`` without following a link: ``file``, ``link`` (its target), ``absent`` or ``other``.
    With *digest* the SHA-256 of a file stands for its bytes, and a file of any size is never held whole."""
    try:
        info = path.lstat()
    except (FileNotFoundError, NotADirectoryError):
        return "absent", b"", 0
    if stat.S_ISLNK(info.st_mode):
        return "link", os.fsencode(os.readlink(path)), 0
    if not stat.S_ISREG(info.st_mode):
        return "other", b"", 0
    fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0) | getattr(os, "O_NONBLOCK", 0))
    with os.fdopen(fd, "rb") as handle:
        return "file", hashlib.file_digest(handle, "sha256").digest() if digest else handle.read(), stat.S_IMODE(info.st_mode)


def _state(repo: Path, name: str) -> list:
    try:
        kind, data, mode = read_file(_place(repo, name), digest=True)
    except OSError as exc:
        raise GitActionRefused("unreadable", f"{shown(name)} cannot be read") from exc
    return [kind, data.hex() if kind == "file" else hashlib.sha256(data).hexdigest(), mode] if kind in ("file", "link") else [kind, "", 0]


def _states(repo: Path, names: Iterable[str]) -> dict[str, list]:
    return {name: _state(repo, name) for name in names}


def _text(name: str) -> str:
    """*name* as JSON can carry it: one that is not UTF-8 is written out, and cannot be chosen."""
    try:
        name.encode("utf-8")
        return name
    except UnicodeEncodeError:
        return shown(name)


def shown(text: str) -> str:
    """*text* with everything that would not be seen written out."""
    return "".join(ch if ch.isprintable() else ch.encode("unicode_escape", "surrogatepass").decode("ascii") for ch in text)


# ── the receipts ─────────────────────────────────────────────────────────────

class _Receipts(JsonStore):
    def _serialize(self) -> Any:
        return {"receipts": self.rows}

    def _deserialize(self, raw: Any) -> None:
        rows = raw.get("receipts") if isinstance(raw, dict) else None
        self.rows: list[dict] = [row for row in rows if isinstance(row, dict)] if isinstance(rows, list) else []


def _book() -> _Receipts:
    return _Receipts(data_path("git_actions.json"))


def _add(row: dict) -> dict:
    with _ROWS:
        book = _book()
        book.rows.append(row)
        for old in [each for each in book.rows if each["state"] != "requested"][: max(0, len(book.rows) - MAX_RECEIPTS)]:
            book.rows.remove(old)
            if old.get("action") != "discard" or old["state"] == "undone":
                with suppress(GitActionRefused, worktrees.WorktreeRefused):
                    _drop_kept(old)
        book._save()
    return row


def _change(ident: str, **values: Any) -> dict:
    with _ROWS:
        book = _book()
        row = next(each for each in book.rows if each["id"] == ident)
        row.update(values, updated_at=time.time())
        book._save()
        return dict(row)


def receipt(ident: str) -> dict:
    row = next((each for each in _book().rows if each["id"] == ident), None)
    if row is None:
        raise GitActionRefused("not_found", "there is no such action")
    return row


def receipts(orch: Any, repo: Path | None = None, limit: int = 50) -> list[dict]:
    """The newest first. A card that ended without being applied is said to be declined."""
    rows = [row for row in _book().rows if repo is None or row["repo"] == str(repo)][::-1][:limit]
    return [public(_settled(orch, row)) for row in rows]


def _settled(orch: Any, row: dict) -> dict:
    from agents.core.skills.publish_targets import card_over

    if row["state"] == "requested" and card_over(orch, row.get("task_id")):
        return _change(row["id"], state="declined")
    if row["state"] == "running" and (row.get("updated_at") or row["at"]) < _STARTED and (
            not row.get("task_id") or card_over(orch, row["task_id"])):
        return _change(row["id"], state="interrupted", reason="the hub stopped in the middle of it")
    return row


def public(row: dict) -> dict:
    kept = ("id", "action", "repo", "branch", "state", "at", "updated_at", "summary", "files", "files_total", "commit", "before",
            "after", "remote", "address", "pull", "url", "reason", "undo", "undoes", "task_id")
    return {**{key: row[key] for key in kept if row.get(key) not in (None, "")},
            "can_undo": row["action"] != "undo" and row["state"] in ("done", "interrupted"),
            "undo_asks": row["action"] not in AT_ONCE}


# ── which checkout ───────────────────────────────────────────────────────────

def scoped_repo(raw: str | None, scope: Any = None) -> Path:
    """The checkout *raw* names inside the owner's file roots (nothing: the first root), whose own
    settings can make git run no program."""
    from agents.core.file_tools import FileScope, FileScopeError

    scope = scope or FileScope.from_env()
    raw = (raw or "").strip()
    try:
        found = scope.roots[0] if not raw else scope.resolve(raw)
    except FileScopeError as exc:
        raise GitActionRefused(f"file_scope_{exc}", "this folder is not one of the folders Nerva may work in (NERVA_FILE_ROOTS)") from None
    if not found.is_dir() or not (found / ".git").exists():
        raise GitActionRefused("not_a_git_repository", "there is no git project at the top of this folder")
    try:
        worktrees.require_plain(found)
    except worktrees.WorktreeRefused as exc:
        raise GitActionRefused("unsafe_git_config", str(exc)) from None
    return found


def why_not(repo: Path, session_id: str | None = None) -> GitActionRefused | None:
    """Why Nerva changes nothing in *repo* now, or None."""
    from agents.core.file_tools import FileScope, _write_scope_from_env

    own = app_root().resolve()
    if repo == own or own in repo.parents or repo in own.parents:
        return GitActionRefused("install_tree", "this folder is Nerva's own installation. Work on a clone of it in another folder")
    main = worktrees.main_repo(repo)
    if main is not None and main != repo and FileScope.from_env().root_for(main) is None:
        return GitActionRefused("outside_file_roots", "this is a worktree of a project outside the folders Nerva may work in")
    writable = _write_scope_from_env()
    if writable is not None and writable.root_for(repo) is None:
        return GitActionRefused("outside_write_roots", "this folder is not one of those Nerva may change files in (NERVA_FILE_WRITE_ROOTS)")
    held = worktrees.write_refusal(session_id=session_id)
    return GitActionRefused("not_now", held) if held else None


def busy_with(repo: Path) -> str:
    """The merge, rebase or the like that is not finished here, or ""."""
    folder = line(repo, "rev-parse", "--path-format=absolute", "--git-dir")
    found = next((name for name in _BUSY_FILES if folder and (Path(folder) / name).exists()), "")
    return {"MERGE_HEAD": "merge", "CHERRY_PICK_HEAD": "cherry-pick", "REVERT_HEAD": "revert", "sequencer": "cherry-pick or revert",
            "BISECT_LOG": "bisect", "": ""}.get(found, "rebase")


def identity(repo: Path) -> tuple[str, str]:
    """Who the owner's git says writes a commit here: the project's setting, else the owner's own
    file. Only these two values are read from it, and none of its includes."""
    places = [("--local",)]
    base = env_str("XDG_CONFIG_HOME", "")
    for path in (Path.home() / ".gitconfig", (Path(base) if base else Path.home() / ".config") / "git" / "config"):
        if path.is_file():
            places.append(("--file", str(path)))
    found = []
    for key in ("user.name", "user.email"):
        value = next((v for at in places if (v := line(repo, "config", *at, "--no-includes", "--get", key))), "")
        found.append(re.sub(r"[\x00-\x1f\x7f<>]", "", value).strip())
    return found[0], found[1]


# ── the plan ─────────────────────────────────────────────────────────────────

def _digest(value: Any) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode("utf-8", "surrogatepass")).hexdigest()


def _plan(repo: Path, action: str, args: dict, state: Any, *, summary: str, undo: str, files: list[dict] | None = None,
          notes: list[str] | None = None, **more: Any) -> dict:
    branch, head = head_of(repo)
    found = {"action": action, "repo": str(repo), "branch": branch, "head": head, "args": args, "summary": summary, "undo": undo,
             "files": files or [], "notes": [note for note in notes or [] if note], "asks": action in ASKED, **more}
    found["digest"] = _digest([action, str(repo), branch, head, args, state])
    return found


def _count(number: int, one: str) -> str:
    return f"{number:,} {one}{'' if number == 1 else 's'}"


def _chosen(repo: Path, args: dict, most: int) -> tuple[list[str], dict[str, str]]:
    names = args.get("paths")
    if not isinstance(names, list) or not names or any(not isinstance(name, str) for name in names):
        raise GitActionRefused("no_files", "choose at least one file")
    names = sorted(set(names))
    if len(names) > most:
        raise GitActionRefused("too_many_files", f"at most {most:,} files at once; choose fewer, or use git in a terminal")
    now = status(repo)
    for name in names:
        if name not in now:
            raise GitActionRefused("not_changed", f"{shown(name)} has no change in this project. Load the diff again")
        if name.endswith("/") or _state(repo, name)[0] == "other":
            raise GitActionRefused("not_a_file", f"{shown(name)} is not a file here now, but a folder or a git project of its own; use git in a terminal")
    return names, now


def _rows(names: Iterable[str], now: dict[str, str]) -> list[dict]:
    return [{"path": _text(name), "status": now[name]} for name in names]


def _plan_stage(repo: Path, args: dict) -> dict:
    names, now = _chosen(repo, args, MAX_PATHS)
    names = [name for name in names if now[name][1] != " "]
    if not names:
        raise GitActionRefused("nothing_to_do", "these files are staged as they are")
    entries = index(repo)
    return _plan(repo, "stage", {"paths": names}, [{name: entries.get(name, []) for name in names}, _states(repo, names)],
                 summary=f"Stage {_count(len(names), 'file')}", files=_rows(names, now),
                 undo="These files are staged as they were before, while nobody stages them again. No file changes.")


def _plan_unstage(repo: Path, args: dict) -> dict:
    names, now = _chosen(repo, args, MAX_PATHS)
    names = [name for name in names if now[name][0] not in " ?"]
    if not names:
        raise GitActionRefused("nothing_to_do", "none of these files is staged")
    entries = index(repo)
    return _plan(repo, "unstage", {"paths": names}, {name: entries.get(name, []) for name in names},
                 summary=f"Unstage {_count(len(names), 'file')}", files=_rows(names, now),
                 undo="Exactly what was staged of these files is staged again, while nobody stages them otherwise. No file changes.")


def _plan_discard(repo: Path, args: dict) -> dict:
    names, now = _chosen(repo, args, MAX_DISCARD)
    if stopped := busy_with(repo):
        raise GitActionRefused("in_progress", f"a {stopped} is not finished here; finish or stop it in a terminal first")
    entries, states = index(repo), _states(repo, names)
    head = _at_head(repo, head_of(repo)[1])
    if any(fact.startswith("160000 ") for name in names for fact in (*entries.get(name, ()), *head.get(name, ()))):
        raise GitActionRefused("not_a_file", "one of these is a git project inside this one; work on it there")
    size = sum(path.lstat().st_size for name in names if states[name][0] == "file" and (path := _place(repo, name)))
    if size > MAX_KEPT_BYTES:
        raise GitActionRefused("too_large", f"Nerva keeps a copy of what it discards, at most {MAX_KEPT_BYTES // 1024 ** 2} MB at once")
    gone = [name for name in names if name not in head]
    return _plan(repo, "discard", {"paths": names}, [{name: entries.get(name, []) for name in names}, states],
                 summary=f"Discard the changes in {_count(len(names), 'file')}", files=_rows(names, now), removes=gone,
                 notes=[f"{_count(len(gone), 'new file')} {'is' if len(gone) == 1 else 'are'} deleted, because the last commit does not "
                        "have it" if gone else "", "Staged changes of these files go too."],
                 undo="The files come back byte for byte, staged as they were, from a copy in the project's own git store. A file "
                      "that changed in between is left alone.")


def _message(args: dict) -> str:
    text = args.get("message")
    text = text.replace("\r\n", "\n").strip() if isinstance(text, str) else ""
    if not text:
        raise GitActionRefused("no_message", "write what the commit does first")
    if len(text) > MAX_MESSAGE:
        raise GitActionRefused("message_too_long", f"a commit message has at most {MAX_MESSAGE:,} characters here")
    _refuse_hidden(text, "the message")
    return text


def _refuse_hidden(text: str, what: str) -> None:
    for ch in text:
        if ch not in "\n\t\u200d" and unicodedata.category(ch) in ("Cc", "Cf", "Cs", "Zl", "Zp"):
            raise GitActionRefused("hidden_characters", f"{what} holds a character that is not seen (U+{ord(ch):04X}); write it again without it")


def _hook_note(repo: Path, action: str) -> str:
    folder = line(repo, "rev-parse", "--path-format=absolute", "--git-common-dir")
    there = [name for name in _HOOKS[action] if folder and os.access(Path(folder) / "hooks" / name, os.X_OK)]
    return f"The project's own check ({', '.join(there)}) does not run: Nerva starts no program a project chose." if there else ""


def _plan_commit(repo: Path, args: dict) -> dict:
    from agents.core import git_remote

    message = _message(args)
    branch, head = head_of(repo)
    if not branch:
        raise GitActionRefused("no_branch", "a commit is checked out here, not a branch, so a new commit could be lost. Make a branch first")
    if stopped := busy_with(repo):
        raise GitActionRefused("in_progress", f"a {stopped} is not finished here; finish it in a terminal")
    now, entries = status(repo), index(repo)
    if any(not fact.endswith(" 0") for facts in entries.values() for fact in facts):
        raise GitActionRefused("conflicts", "some files are in conflict; settle them and stage them first")
    names = sorted(name for name, code in now.items() if code[0] not in " ?!")
    if not names:
        raise GitActionRefused("nothing_staged", "nothing is staged; choose files and stage them first")
    name, email = identity(repo)
    if not name or not email:
        raise GitActionRefused("no_identity", "git does not know who you are. Run `git config --global user.name \"Your name\"` and "
                                              "`git config --global user.email you@example.com` once")
    left = sum(1 for code in now.values() if code[1] != " ")
    newer = [name for name in names if now[name][1] != " "]
    clean: dict[str, Any] = {"message": message}
    more: dict[str, Any] = {}
    state: list = [_digest(entries), name, email]
    notes = [_hook_note(repo, "commit"), f"{_count(left, 'file')} with changes that are not staged {'stays' if left == 1 else 'stay'} out." if left else "",
             f"Of {shown(newer[0])}{f' and {len(newer) - 1:,} more' if len(newer) > 1 else ''} an older version is staged, and that one is "
             "committed. The view of staged changes shows it." if newer else ""]
    summary = f"Commit {_count(len(names), 'file')} on {branch}"
    undo = (f"{branch} goes back to {head[:12] if head else 'having no commit'} and these changes are staged again, while this is the "
            "newest commit of the branch and no remote has it. No file changes.")
    if args.get("push"):
        to = git_remote.push_plan(repo, branch, head, args.get("remote"), first=True)
        clean.update(push=True, remote=to["remote"])
        state.append([to["address"], to["before"]])
        more = {key: to[key] for key in ("remote", "address", "before", "key_name") if to.get(key)}
        notes += [*to["notes"], _hook_note(repo, "push")]
        summary += f" and push it to {to['remote']}"
        undo += f" The push is taken back on its own, first: {to['undo']}"
    return _plan(repo, "commit", clean, state, summary=summary, files=_rows(names, now), notes=notes, undo=undo,
                 author=f"{name} <{email}>", message=message, **more)


def _plan_push(repo: Path, args: dict) -> dict:
    from agents.core import git_remote

    branch, head = head_of(repo)
    to = git_remote.push_plan(repo, branch, head, args.get("remote"))
    return _plan(repo, "push", {"remote": to["remote"]}, [to["address"], to["before"]],
                 summary=f"Push {branch} to {to['remote']}" + ("" if to["before"] else " as a new branch"),
                 undo=to["undo"], notes=[*to["notes"], _hook_note(repo, "push")],
                 commits=to["commits"], commits_total=to["commits_total"],
                 **{key: to[key] for key in ("remote", "address", "before", "key_name") if to.get(key)})


def _plan_branch(repo: Path, args: dict) -> dict:
    name = args.get("name")
    try:
        worktrees.check_branch(name)  # type: ignore[arg-type]
    except ValueError:
        raise GitActionRefused("bad_branch", "that is not a name git takes for a branch; use letters, digits, dashes and slashes") from None
    if name == "HEAD" or name.startswith("refs/"):
        raise GitActionRefused("bad_branch", "choose another name for the branch")
    branch, head = head_of(repo)
    if not branch or not head:
        raise GitActionRefused("no_branch" if head else "no_commit", "a branch can begin where another one is checked out and has a commit")
    if stopped := busy_with(repo):
        raise GitActionRefused("in_progress", f"a {stopped} is not finished here; finish it in a terminal")
    if line(repo, "for-each-ref", "--format=%(refname)", f"refs/heads/{name}"):
        raise GitActionRefused("branch_exists", f"there is a branch {name} already")
    return _plan(repo, "branch", {"name": name}, [], summary=f"Go on in a new branch {name}, begun at {head[:12]}",
                 undo=f"{branch} is checked out again and {name} goes, while it has no commit of its own. No file changes.",
                 notes=["Every change that is not committed comes along."])


def _plan_pull(repo: Path, args: dict) -> dict:
    from agents.core import git_remote

    title = re.sub(r"\s+", " ", args.get("title") if isinstance(args.get("title"), str) else "").strip()
    body = args.get("body") if isinstance(args.get("body"), str) else ""
    body = body.replace("\r\n", "\n").strip()
    if not title or len(title) > 200 or len(body) > MAX_PULL_TEXT:
        raise GitActionRefused("bad_text", f"a pull request needs a title of at most 200 characters and a text of at most {MAX_PULL_TEXT:,}")
    _refuse_hidden(title, "the title")
    _refuse_hidden(body, "the text")
    branch, head = head_of(repo)
    to = git_remote.pull_plan(repo, branch, head, args.get("base"), args.get("remote"))
    draft = args.get("draft") is not False
    clean = {"title": title, "body": body, "base": to["base"], "remote": to["remote"], "draft": draft}
    return _plan(repo, "pull_request", clean, [to["slug"]],
                 summary=f"Open a {'draft ' if draft else ''}pull request from {branch} into {to['base']} on {to['slug']}",
                 undo="The pull request is closed while it is open. Its page and its text stay on GitHub.", notes=to["notes"],
                 slug=to["slug"], base=to["base"], title=title, body=body, key_name=to["key_name"], remote=to["remote"])


_PLANS: dict[str, Callable[[Path, dict], dict]] = {
    "stage": _plan_stage, "unstage": _plan_unstage, "discard": _plan_discard, "commit": _plan_commit, "push": _plan_push,
    "branch": _plan_branch, "pull_request": _plan_pull,
}


def seen(repo: Path) -> dict:
    """``{files: {path: digest}, index: digest}``: what a diff is read from. The page sends back the part an
    action rests on, so that what is staged, discarded or committed is what the owner was looking at."""
    entries = index(repo)
    files = {}
    for name in status(repo):
        with suppress(GitActionRefused):
            files[_text(name)] = _digest([entries.get(name, []), _state(repo, name)])
    return {"files": files, "index": _digest(entries)}


def _as_seen(repo: Path, action: str, args: dict) -> None:
    files, whole = args.get("seen"), args.get("seen_index")
    if (action == "commit" and whole and whole != _digest(index(repo))):
        raise GitActionRefused("preview_changed", "what is staged changed since the diff was loaded. Load it again and look")
    if action not in ("stage", "unstage", "discard") or not files:
        return
    entries = index(repo)
    for name in args.get("paths") or ():
        if files.get(name) != _digest([entries.get(name, []), _state(repo, name)]):
            raise GitActionRefused("preview_changed", f"{shown(name)} changed since the diff was loaded. Load it again and look")


def plan(raw_repo: str | None, action: str, args: dict) -> dict:
    """What *action* would do now, the digest that names it, and how far its undo goes. Changes nothing."""
    if action not in _PLANS:
        raise GitActionRefused("unknown_action", "that is not something Nerva does here")
    repo = scoped_repo(raw_repo)
    refused = why_not(repo)
    if refused is not None:
        raise refused
    _as_seen(repo, action, args)
    return _PLANS[action](repo, args)


def _same(found: dict, digest: str) -> dict:
    if found["digest"] != digest:
        raise GitActionRefused("preview_changed", "something moved since this was shown, so nothing was done. Look at the diff again")
    return found


# ── asking and doing ─────────────────────────────────────────────────────────

def _row(found: dict, **values: Any) -> dict:
    kept = {key: found[key] for key in ("action", "repo", "branch", "head", "args", "digest", "summary", "undo", "remote", "address",
                                        "before", "key_name", "slug") if found.get(key) not in (None, "")}
    return {**kept, "id": uuid.uuid4().hex[:16], "files": [shown(row["path"]) for row in found["files"][:MAX_LISTED]],
            "files_total": len(found["files"]), "at": time.time(), **values}


def run(orch: Any, raw_repo: str | None, action: str, args: dict, digest: str) -> dict:
    """Do what a click may do, or queue the card: ``{"receipt": …}`` with a ``task_id`` when it waits."""
    if action in ASKED:
        found = _same(plan(raw_repo, action, args), digest)
        broker = getattr(orch, "secret_broker", None)
        if broker is not None and broker.holds("\n".join(str(found.get(key) or "") for key in ("message", "title", "body"))):
            raise GitActionRefused("holds_key", "the text holds a value from your secret store; take it out first")
        return _ask(orch, found, _row(found, state="requested"))
    with _LOCAL:
        found = _same(plan(raw_repo, action, args), digest)
        row = _add(_row(found, state="running"))
        return {"receipt": public(_do_local(orch, row, found))}


def _card(found: dict) -> dict:
    """The whole card, one named line each; the Decisions page shows every line."""
    files = [f"{row['status'].replace(' ', '·')} {shown(row['path'])}" for row in found["files"][:MAX_LISTED]]
    rest = len(found["files"]) - len(files)
    card: dict[str, Any] = {"action": found["summary"], "project": found["repo"], "branch": found["branch"]}
    if found["action"] == "commit":
        card |= {"message": found["message"], "written by": found["author"], "on top of": found["head"] or "nothing: the first commit"}
    if found.get("slug"):
        card["repository"] = f"{found['slug']} on GitHub"
    if found["action"] == "pull_request":
        card |= {"from commit": found["head"], "into": found["base"], "title": found["title"],
                 "text": found["body"] or "(none)"}
    if found.get("address"):
        card["sent to"] = found["address"]
        if found["action"] != "undo":
            card["remote branch"] = f"{found['before']}, as this computer knows it" if found.get("before") else "new, as far as this computer knows"
    if found["action"] == "push":
        card |= {"commit": found["head"], "commits": [*found["commits"], *([f"and {found['commits_total'] - len(found['commits']):,} earlier ones"]
                                                                       if found["commits_total"] > len(found["commits"]) else [])]}
    if found.get("key_name"):
        card["signs in with"] = f"your stored key {found['key_name']}"
    if files:
        card["file"] = files + ([f"and {rest:,} more; Code Review shows them all"] if rest else [])
    if found["notes"]:
        card["note"] = found["notes"]
    return {**card, "if you take it back": found["undo"], "state shown": found["digest"]}


def _ask(orch: Any, found: dict, row: dict) -> dict:
    from agents.core.autonomy import irreversible

    card = _card(found)
    where = found.get("slug") or Path(found["repo"]).name
    subject = found.get("message", "").splitlines()[0] if found.get("message") else found.get("title", "")
    title = f"{found['summary']} ({where})" + (f": {subject}" if subject else "")
    payload = {"operation": APPROVAL_KIND, "action": found["action"], "receipt": row["id"], "digest": found["digest"], "repo": found["repo"],
               "target": found.get("address") or found["repo"], "body": found.get("message") or found.get("title") or found["summary"]}
    # Written before the card exists, so an accept can never find nothing.
    _add(row)
    queued = irreversible.enqueue(orch, APPROVAL_KIND, title=title, payload=payload, preview=card)
    if "pending" not in queued:
        _change(row["id"], state="failed", reason=str(queued.get("refused")))
        raise GitActionRefused(str(queued.get("refused") or "approval_queue_unavailable"),
                               str(queued.get("detail") or "the request could not be made; is the approval queue on?"))
    row = _change(row["id"], task_id=queued["pending"])
    return {"task_id": queued["pending"], "receipt": public(row), "card": card}


async def apply_approved(task: Any, orch: Any) -> dict:
    """A person accepted the card: do exactly what it says, once, if everything still is as shown."""
    if str(getattr(task, "decision", "") or "").strip().lower() not in ("accept", "approve"):
        return {"status": "refused", "reason": "edit_not_supported"}
    payload = dict(task.payload)
    try:
        row = await asyncio.to_thread(receipt, str(payload.get("receipt") or ""))
    except GitActionRefused:
        return {"status": "refused", "reason": "not_requested"}
    if row.get("task_id") not in (None, getattr(task, "id", None)) or any(
            payload.get(key) != row.get(key) for key in ("digest", "repo", "action")):
        return {"status": "refused", "reason": "payload_changed"}
    if row["state"] != "requested":
        return {"status": "refused", "reason": "already_applied"}
    try:
        done = await _apply(orch, row)
    except _CommitStands as exc:
        return {"status": "failed", "reason": exc.code, "detail": exc.detail, "receipt": row["id"]}
    except _AlreadyApplied:
        return {"status": "refused", "reason": "already_applied"}
    except GitActionRefused as exc:
        with suppress(StopIteration):
            await asyncio.to_thread(_change, row["id"], state="failed", reason=exc.detail or exc.code)
        return {"status": "refused", "reason": exc.code, "detail": exc.detail}
    return {"status": "ok", "receipt": done["id"], "summary": done["summary"], **({"url": done["url"]} if done.get("url") else {})}


async def _apply(orch: Any, row: dict) -> dict:
    from agents.core import git_remote

    if row["action"] == "undo":
        return await _apply_undo(orch, row)

    def begin() -> tuple[dict, dict]:
        _still_waits(row["id"])
        found = _same(plan(row["repo"], row["action"], row["args"]), row["digest"])
        if row["action"] in ("discard", "commit"):
            return found, _do_local(orch, _change(row["id"], state="running"), found)
        return found, _change(row["id"], state="running")

    def locked() -> tuple[dict, dict]:
        with _LOCAL:
            return begin()

    found, row = await asyncio.to_thread(locked)
    if row["action"] == "push":
        return await asyncio.to_thread(git_remote.push, orch, row)
    if row["action"] == "pull_request":
        return await git_remote.open_pull(orch, row, found)
    if row["args"].get("push"):
        # The commit stands whatever becomes of the push, and has its own receipt; so does the push.
        second = await asyncio.to_thread(_add, {
            **{key: row[key] for key in ("repo", "branch", "remote", "address", "before", "key_name", "task_id") if row.get(key)},
            "id": uuid.uuid4().hex[:16], "action": "push", "head": row["commit"], "args": {"remote": row["args"]["remote"]},
            "digest": row["digest"], "files": [], "files_total": 0, "summary": f"Push {row['branch']} to {row['args']['remote']}",
            "undo": git_remote.undo_words(row["branch"], row["args"]["remote"], row.get("before", "")), "state": "running", "at": time.time()})
        try:
            await asyncio.to_thread(git_remote.push, orch, second)
        except GitActionRefused as exc:
            await asyncio.to_thread(_change, second["id"], state="failed", reason=exc.detail or exc.code)
            raise _CommitStands(exc.code, f"The commit {row['commit'][:12]} was made. The push was not: {exc.detail or exc.code}") from exc
    return row


class _CommitStands(GitActionRefused):
    """Of a commit and a push, the push failed."""


class _AlreadyApplied(GitActionRefused):
    """The same card is being applied, or was, by somebody else."""


def _still_waits(ident: str) -> None:
    """Asked again under :data:`_LOCAL`, so that a second run of one card leaves the receipt of the first alone."""
    if receipt(ident)["state"] != "requested":
        raise _AlreadyApplied("already_applied")


def _do_local(orch: Any, row: dict, found: dict) -> dict:
    """One change of this checkout, with everything its undo needs written down before it."""
    repo = Path(row["repo"])
    try:
        values = _DO[row["action"]](repo, row, found)
    except GitActionRefused as exc:
        _change(row["id"], state="failed", reason=exc.detail or exc.code)
        raise
    except Exception:
        _change(row["id"], state="interrupted", reason="it stopped in the middle; the undo checks each file before it touches one")
        raise
    done = _change(row["id"], state="done", **values)
    _note(orch, done)
    return done


def _note(orch: Any, row: dict) -> None:
    audit = getattr(orch, "intent_log", None)
    if callable(getattr(audit, "record", None)):
        try:
            audit.record(actor="owner", action=f"git.{row['action']}", why=row["summary"], cause="git.review",
                         metadata={"receipt": row["id"], "repo": row["repo"], "commit": row.get("commit", ""), "remote": row.get("address", "")})
        except Exception:  # noqa: BLE001 - a projection
            logger.warning("the action log could not note a git action", exc_info=True)


def _keep(repo: Path, ident: str, contents: dict[str, bytes], blobs: Iterable[str]) -> dict[str, str]:
    """Write *contents* into the project's object store and hold them, and the *blobs* that are there already,
    by one ref, so that no clean-up of git takes them. Returns the id of each."""
    kept = {name: git(repo, "hash-object", "-w", "--stdin", mutate=True, stdin=data).decode().strip() for name, data in contents.items()}
    everything = sorted({*kept.values(), *blobs})
    if everything:
        feed = b"".join(f"100644 blob {ident_}\t{at}".encode() + b"\0" for at, ident_ in enumerate(everything))
        tree = git(repo, "mktree", "-z", mutate=True, stdin=feed).decode().strip()
        git(repo, "update-ref", UNDO_REF + ident, tree, mutate=True)
    return kept


def _drop_kept(row: dict) -> None:
    repo = Path(row["repo"])
    if repo.is_dir() and row["action"] in ("stage", "unstage", "discard"):
        worktrees.require_plain(repo)
        git(repo, "update-ref", "-d", UNDO_REF + row["id"], mutate=True, missing=True)


def _blobs(entries: dict[str, list[str]]) -> list[str]:
    return [fact.split(" ")[1] for facts in entries.values() for fact in facts if not fact.startswith("160000 ")]


def _index_before(repo: Path, row: dict) -> dict:
    """The index entries of the named files, held and written down."""
    names, now = row["args"]["paths"], status(repo)
    entries = index(repo)
    ita = [name for name in names if now.get(name) in _NOTED]
    was = {name: [] if name in ita else entries.get(name, []) for name in names}
    _keep(repo, row["id"], {}, _blobs(was))
    _change(row["id"], was=was, ita=ita)
    return was


def _do_stage(repo: Path, row: dict, found: dict) -> dict:
    names = row["args"]["paths"]
    was, before = _index_before(repo, row), _states(repo, names)
    git(repo, "--literal-pathspecs", "add", "-A", "--pathspec-from-file=-", "--pathspec-file-nul", mutate=True, stdin=_z(names),
        timeout=worktrees.GIT_TREE_TIMEOUT)
    if _states(repo, names) != before:
        _put_entries(repo, was, receipt(row["id"]).get("ita") or ())
        raise GitActionRefused("preview_changed", "a file changed while it was being staged, so nothing is staged. Look at the diff again")
    return {"now": _entries_of(repo, names)}


def _entries_of(repo: Path, names: Iterable[str]) -> dict[str, list[str]]:
    entries = index(repo)
    return {name: entries.get(name, []) for name in names}


def _do_unstage(repo: Path, row: dict, found: dict) -> dict:
    names = row["args"]["paths"]
    _index_before(repo, row)
    head = _at_head(repo, found["head"])
    _put_entries(repo, {name: head.get(name, []) for name in names})
    return {"now": _entries_of(repo, names)}


def _do_discard(repo: Path, row: dict, found: dict) -> dict:
    names = row["args"]["paths"]
    entries, now = index(repo), status(repo)
    ita = [name for name in names if now.get(name) in _NOTED]
    was = {name: [] if name in ita else entries.get(name, []) for name in names}
    held = {name: read_file(_place(repo, name)) for name in names}
    states = {name: [kind, hashlib.sha256(data).hexdigest(), mode] if kind in ("file", "link") else [kind, "", 0]
              for name, (kind, data, mode) in held.items()}
    kept = _keep(repo, row["id"], {name: data for name, (kind, data, _mode) in held.items() if kind in ("file", "link")}, _blobs(was))
    _change(row["id"], was=was, ita=ita, files_before=states, kept=kept)
    head = _at_head(repo, found["head"])
    # The bytes that were kept are the ones that go: a file that changed since they were read stays.
    if _states(repo, names) != states or _entries_of(repo, names) != {name: entries.get(name, []) for name in names}:
        raise GitActionRefused("preview_changed", "a file changed just now, so nothing was discarded. Look at the diff again")
    _put_entries(repo, {name: head.get(name, []) for name in names})
    back = [name for name in names if name in head]
    for name in names:
        if name not in head and states[name][0] != "absent":
            _place(repo, name).unlink()
    if back:
        git(repo, "checkout-index", "-f", "-z", "--stdin", mutate=True, stdin=_z(back), timeout=worktrees.GIT_TREE_TIMEOUT)
    return {"now": _entries_of(repo, names), "files_after": _states(repo, names)}


def _do_commit(repo: Path, row: dict, found: dict) -> dict:
    name, _, email = found["author"].rpartition(" <")
    who = ("-c", f"user.name={name}", "-c", f"user.email={email[:-1]}")
    shown_index = _digest(index(repo))
    tree = git(repo, "write-tree", mutate=True).decode().strip()
    # The tree is of the index that was shown: nothing was staged between the two readings.
    if _digest(index(repo)) != shown_index or found["digest"] != plan(row["repo"], "commit", row["args"])["digest"]:
        raise GitActionRefused("preview_changed", "something was staged just now, so nothing was committed. Look at the diff again")
    parent = ("-p", found["head"]) if found["head"] else ()
    commit = git(repo, *who, "commit-tree", tree, *parent, "-F", "-", mutate=True, stdin=(found["message"] + "\n").encode()).decode().strip()
    if not _SHA.fullmatch(commit):
        raise GitActionRefused("git_failed", "git did not write the commit")
    _change(row["id"], commit=commit)
    subject = found["message"].splitlines()[0][:80]
    git(repo, *who, "update-ref", "-m", f"commit: {subject}", f"refs/heads/{found['branch']}", commit,
        found["head"] or "0" * len(commit), mutate=True)
    return {"commit": commit, "parent": found["head"]}


def _do_branch(repo: Path, row: dict, found: dict) -> dict:
    name = row["args"]["name"]
    git(repo, "update-ref", "-m", f"branch: Created from {found['branch']}", f"refs/heads/{name}", found["head"], "0" * len(found["head"]), mutate=True)
    git(repo, "symbolic-ref", "-m", f"checkout: moving from {found['branch']} to {name}", "HEAD", f"refs/heads/{name}", mutate=True)
    return {"commit": found["head"], "came_from": found["branch"]}


_DO: dict[str, Callable[[Path, dict, dict], dict]] = {
    "stage": _do_stage, "unstage": _do_unstage, "discard": _do_discard, "commit": _do_commit, "branch": _do_branch,
}


# ── taking back ──────────────────────────────────────────────────────────────

def _undo_plan(row: dict) -> dict:
    """What taking *row* back would do now, or why it cannot be. Changes nothing, and asks no remote:
    what a remote holds is checked when the undo runs."""
    from agents.core import git_remote

    if row["action"] == "undo":
        raise GitActionRefused("no_undo", "an undo has none of its own; do the action again")
    if row["state"] not in ("done", "interrupted"):
        raise GitActionRefused("nothing_to_undo", "this did not happen, or was taken back already")
    repo = scoped_repo(row["repo"])
    refused = why_not(repo)
    if refused is not None:
        raise refused
    if row["action"] in ("push", "pull_request"):
        state = git_remote.undo_state(row, _book().rows)
        return _plan(repo, "undo", {"receipt": row["id"]}, state, summary=f"Take back: {row['summary']}", undo="An undo has none of its own.",
                     notes=[row["undo"]], remote=row.get("remote"), address=row.get("address"), before=row.get("commit") or row.get("head"),
                     key_name=row.get("key_name"), slug=row.get("slug"))
    state = _UNDO_CHECK[row["action"]](repo, row)
    return _plan(repo, "undo", {"receipt": row["id"]}, state, summary=f"Take back: {row['summary']}", notes=[row["undo"]],
                 undo="An undo has none of its own; the action can be done again.", files=[{"path": name, "status": "  "} for name in row["files"]])


def undo(orch: Any, ident: str) -> dict:
    """Take one action back: at once for what a click did, by a card for the rest."""
    row = _settled(orch, receipt(ident))
    if row["action"] in AT_ONCE:
        with _LOCAL:
            found = _undo_plan(row)
            back = _add(_row(found, state="running", undoes=ident))
            return {"receipt": public(_undo_local(orch, back, row))}
    found = _undo_plan(row)
    waiting = next((each for each in receipts(orch, limit=MAX_RECEIPTS) if each.get("undoes") == ident and each["state"] == "requested"), None)
    if waiting is not None:
        raise GitActionRefused("already_requested", "taking this back already waits for your decision", task_id=waiting.get("task_id"))
    return _ask(orch, found, _row(found, state="requested", undoes=ident))


async def _apply_undo(orch: Any, back: dict) -> dict:
    from agents.core import git_remote

    row = await asyncio.to_thread(lambda: _settled(orch, receipt(back["undoes"])))

    def begin() -> dict:
        with _LOCAL:
            _still_waits(back["id"])
            _same(_undo_plan(row), back["digest"])
            running = _change(back["id"], state="running")
            return _undo_local(orch, running, row) if row["action"] in _UNDO else running

    back = await asyncio.to_thread(begin)
    if row["action"] == "push":
        await asyncio.to_thread(git_remote.take_push_back, orch, row)
    elif row["action"] == "pull_request":
        await git_remote.close_pull(orch, row)
    else:
        return back
    await asyncio.to_thread(_change, row["id"], state="undone")
    back = await asyncio.to_thread(_change, back["id"], state="done")
    _note(orch, back)
    return back


def _undo_local(orch: Any, back: dict, row: dict) -> dict:
    try:
        left = _UNDO[row["action"]](Path(row["repo"]), row)
    except GitActionRefused as exc:
        _change(back["id"], state="failed", reason=exc.detail or exc.code)
        raise
    except Exception:
        _change(back["id"], state="interrupted", reason="the undo stopped in the middle; it can be asked for again")
        raise
    _change(row["id"], state="undone")
    with suppress(GitActionRefused, worktrees.WorktreeRefused):
        _drop_kept(row)
    done = _change(back["id"], state="done", **(left or {}))
    _note(orch, done)
    return done


def _check_index(repo: Path, row: dict) -> Any:
    names = row["args"]["paths"]
    if "was" not in row:
        raise GitActionRefused("nothing_to_undo", "it stopped before anything was changed")
    if head_of(repo)[1] != row.get("head", ""):
        # The same entries mean something else on top of another commit: put back, they would stage its reversal.
        raise GitActionRefused("moved_since", "a commit was made since, or another one is checked out. Take the commit back first")
    now = _entries_of(repo, names)
    if now != row.get("now", row["was"]):
        raise GitActionRefused("moved_since", "what is staged of these files changed since. Stage or unstage them yourself")
    return now


def _undo_index(repo: Path, row: dict) -> None:
    _put_entries(repo, row["was"], row.get("ita") or ())


def _check_discard(repo: Path, row: dict) -> Any:
    if "kept" not in row:
        raise GitActionRefused("nothing_to_undo", "it stopped before anything was changed")
    names, before = row["args"]["paths"], row["files_before"]
    after, states, entries = row.get("files_after"), _states(repo, names), _entries_of(repo, names)
    dirty = status(repo) if after is None else {}
    for name in names:
        # As it was before counts too: an undo that stopped in the middle can be asked for again.
        as_left = states[name] == before[name] or (states[name] == after[name] and entries[name] == row["now"][name]
                                                   if after is not None else states[name][0] == "absent" or name not in dirty)
        if not as_left:
            raise GitActionRefused("moved_since", f"{shown(name)} changed since, so nothing was put back. What was discarded is kept in "
                                                  f"this project's git under {UNDO_REF}{row['id']}")
    missing = [name for name, blob in row["kept"].items() if line(repo, "cat-file", "-t", blob) != "blob"]
    if missing:
        raise GitActionRefused("copy_gone", f"git no longer has the copy of {shown(missing[0])}, so nothing was put back")
    return [states, entries]


def _undo_discard(repo: Path, row: dict) -> None:
    for name, (kind, sha, mode) in row["files_before"].items():
        place = _place(repo, name)
        if kind == "absent":
            place.unlink(missing_ok=True)
            continue
        data = git(repo, "cat-file", "blob", row["kept"][name], limit=MAX_KEPT_BYTES + 1)
        if hashlib.sha256(data).hexdigest() != sha:
            raise GitActionRefused("copy_gone", f"the copy of {shown(name)} is not what was discarded; the rest of the files is back")
        place.parent.mkdir(parents=True, exist_ok=True)
        new = place.with_name(f".{uuid.uuid4().hex[:12]}.nerva")
        try:
            if kind == "link":
                os.symlink(os.fsdecode(data), new)
            else:
                fd = os.open(new, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0), 0o600)
                with os.fdopen(fd, "wb") as handle:
                    handle.write(data)
                os.chmod(new, mode)
            os.replace(new, place)
        finally:
            new.unlink(missing_ok=True)
    _put_entries(repo, row["was"], row.get("ita") or ())


def _check_commit(repo: Path, row: dict) -> Any:
    commit, branch = row.get("commit"), row["branch"]
    if not commit or (row["state"] == "interrupted" and head_of(repo) == (branch, row.get("head", ""))):
        raise GitActionRefused("nothing_to_undo", "it stopped before the commit was made")
    if head_of(repo) != (branch, commit):
        raise GitActionRefused("moved_since", f"{commit[:12]} is not the newest commit of the branch that is checked out here any more. "
                                              "`git revert` in a terminal makes a commit that takes it back")
    if line(repo, "for-each-ref", "--contains", commit, "--format=%(refname:short)", "refs/remotes"):
        raise GitActionRefused("pushed", "a remote has this commit. Take the push back first")
    return [commit]


def _undo_commit(repo: Path, row: dict) -> None:
    ref, parent = f"refs/heads/{row['branch']}", row.get("head") or ""
    argv = ("update-ref", "-m", "reset: taken back in Nerva", ref, parent, row["commit"]) if parent else ("update-ref", "-d", ref, row["commit"])
    git(repo, *argv, mutate=True)


def _check_branch(repo: Path, row: dict) -> Any:
    name = row["args"]["name"]
    if head_of(repo) == (row["came_from"], row["commit"]) and line(repo, "rev-parse", "--verify", "--quiet", f"refs/heads/{name}") == row["commit"]:
        return [name, "half"]                    # an undo that stopped before it took the branch away
    if head_of(repo) != (name, row["commit"]):
        raise GitActionRefused("moved_since", f"{name} has commits of its own now, or another branch is checked out")
    if line(repo, "rev-parse", "--verify", "--quiet", f"refs/heads/{row['came_from']}") != row["commit"]:
        raise GitActionRefused("moved_since", f"{row['came_from']} moved on, so checking it out would change files. Do it in a terminal")
    return [name]


def _undo_branch(repo: Path, row: dict) -> None:
    name = row["args"]["name"]
    git(repo, "symbolic-ref", "-m", f"checkout: moving from {name} to {row['came_from']}", "HEAD", f"refs/heads/{row['came_from']}", mutate=True)
    git(repo, "update-ref", "-d", f"refs/heads/{name}", row["commit"], mutate=True)


_UNDO_CHECK: dict[str, Callable[[Path, dict], Any]] = {
    "stage": _check_index, "unstage": _check_index, "discard": _check_discard, "commit": _check_commit, "branch": _check_branch}
_UNDO: dict[str, Callable[[Path, dict], dict | None]] = {
    "stage": _undo_index, "unstage": _undo_index, "discard": _undo_discard, "commit": _undo_commit, "branch": _undo_branch}


__all__ = ["ACTIONS", "APPROVAL_KIND", "ASKED", "AT_ONCE", "GitActionRefused", "apply_approved", "busy_with", "head_of", "identity",
           "plan", "public", "read_file", "receipt", "receipts", "run", "scoped_repo", "seen", "shown", "status", "undo", "why_not"]
