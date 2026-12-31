"""``/worktree`` and ``/delegations`` — the owner's side of G18 (H474, H401).

``/worktree`` (Hermes ``hermes -w`` and ``/worktree``, ``hermes_cli/worktree_ops.py``):

* ``/worktree new [name] [--from <base>] [--fetch]`` moves this conversation into a git
  worktree of its own: ``<project>/.worktrees/<name>`` on ``nerva/<name>``, begun at the
  project's HEAD or at *base*: a branch here, a branch of a remote (``origin/main``), a tag or
  a commit. ``--fetch`` asks the remote for that branch first (:mod:`.worktree_base`; the
  remote's default branch when no base is named). The answer names the commit. From the next
  turn the session reads the project from there and its file tools resolve inside it.
* ``/worktree use <name>`` goes on in a tree that is there, with whatever is not committed in
  it. One conversation at a time holds a tree (:func:`worktrees.claim_session_tree`).
* ``/worktree off`` moves the conversation back; the tree is kept.
* ``/worktree status`` says where the conversation works, where that tree began and what is not
  committed there. A conversation whose tree is gone is told so and changes no file until ``off``.
* ``/worktree list`` classifies every tree of the project: age, size, verdict and why, and
  names the conversation that holds it, or held it and no longer exists (``abandoned``).
* ``/worktree prune [--apply] [--max-age <hours>]`` shows what a reclaim would remove
  (default) or removes it: only trees that are clean and pushed, never a protected branch,
  a locked tree or one in use; untracked scratch is archived first, never deleted.
* ``/worktree remove <name> [--archive-ignored [--confirm <code>]]`` does that for one tree and
  says why not. ``prune`` keeps a tree with git-ignored files. Here the owner is shown them, and
  with the code of exactly that list they go into the archive and the tree goes.

The project is ``llm.project_dir``. Every git command runs through the shared hardened
helper (``agents.core.worktrees``): a repository whose config could make git run a program
is refused. Creating, moving and removing are refused while the emergency stop is engaged
and while this conversation is in plan mode.

With ``autonomy.worktree_auto_reclaim`` on, :func:`opportunistic_reclaim` runs the same prune on
the autonomy tick, at most hourly, for trees older than ``autonomy.worktree_reclaim_max_age_hours``
— only when the approval mode is not ``off`` and, with the Action Kernel on, only with a
``file.write`` grant. It takes less than ``--apply`` does (D23): only a tree Nerva made that is
clean, pushed and free of untracked files, and that no conversation holds; an abandoned one
waits for the owner.

``/delegations`` lists the durable delegation rows (H401) and ``/delegations collect``
receives the finished results nobody has received yet — each exactly once, whichever
consumer (this command, the conversation that started them, the model's ``delegate_task``
collect, the HTTP claim) is first. ``/delegations resume <id>`` runs one that a stop of the
hub cut off once more, as what it was; its result comes like any other.
"""

from __future__ import annotations

import asyncio
import json
import logging
import shlex
import subprocess  # nosec B404 - its exceptions only
import threading
import time
from pathlib import Path
from typing import Any

from . import worktree_base, worktrees
from .commands import note_outside_words
from .subagent_delivery import KEPT_OUT

logger = logging.getLogger("jarvis.worktree_commands")

WORKTREE_USAGE = ("Usage: /worktree new [name] [--from <branch, tag or commit>] [--fetch] · /worktree use <name> · "
                  "/worktree off · /worktree status · /worktree list · "
                  "/worktree prune [--apply] [--max-age <hours>] [--branches] · "
                  "/worktree remove <name> [--archive-ignored]")
DELEGATIONS_USAGE = ("Usage: /delegations [list] · /delegations collect · /delegations resume <id> · "
                     "/delegations save [tree_id] [--root <spawn_id>] · /delegations trees · "
                     "/delegations load <tree_id> · /delegations diff <left_id> <right_id>")
RECLAIM_INTERVAL_SECONDS = 3600.0
DEFAULT_RECLAIM_MAX_AGE_HOURS = 72
_last_reclaim = 0.0


def _session(orch: Any) -> str:
    return str(getattr(orch, "session_id", None) or "default")


def _project(orch: Any) -> tuple[Path | None, str]:
    """``(the project's primary checkout, "")`` or ``(None, why not)``."""
    getter = getattr(orch, "get_setting", None)
    raw = getter("llm.project_dir", "") if callable(getter) else ""
    if not isinstance(raw, str) or not raw.strip():
        return None, "no project folder is set (llm.project_dir)"
    return repo_at(Path(raw).expanduser())


def _project_here(orch: Any, session: str) -> tuple[Path | None, str]:
    """The project whose trees this conversation speaks of: the one its own tree belongs to, which can be
    another than ``llm.project_dir`` (H196), else that folder's."""
    record = worktrees.session_tree_or_none(session) or {}
    repo = repo_at(Path(record["repo"]))[0] if record.get("repo") else None
    return (repo, "") if repo is not None else _project(orch)


def repo_at(folder: Path) -> tuple[Path | None, str]:
    """``(the primary checkout of the repository that holds *folder*, "")`` or ``(None, why not)``."""
    from .file_tools import FileScope

    if not folder.is_dir():
        return None, "the project folder does not exist"
    top = worktrees.repo_root(folder)
    if top is None:
        return None, "the project folder is not a git repository"
    repo = worktrees.main_repo(top) or top
    try:
        if FileScope.from_env().root_for(repo.resolve()) is None:
            return None, "the project is outside the owner's file roots"
    except Exception:  # noqa: BLE001
        return None, "the owner's file roots could not be read"
    return repo, ""


def _inside(tree: Path, place: Any) -> bool:
    """Whether *place* (a folder or file) is *tree* or lies in it."""
    if not place:
        return False
    found = Path(place).expanduser().resolve()
    return found == tree or tree in found.parents


class HubOwners(worktrees.Owners):
    """What this hub knows about who holds a tree (D23): its saved conversations, its
    sub-agents, the calls waiting for an answer, the editors' folders, the owner's project
    folder and the checkout the hub itself runs from. A read that fails raises, and the
    tree is then kept."""

    def __init__(self, orch: Any) -> None:
        self._orch = orch
        self._children: list[dict] = []
        self._waiting: set[Path] = set()
        self._failed = True                      # nothing is known before the first refresh

    def refresh(self) -> None:
        self._children, self._waiting = [], set()
        self._failed = False
        queue = getattr(self._orch, "autonomy_queue", None)
        try:
            if callable(getattr(queue, "delegation_trees", None)):
                self._children = queue.delegation_trees()
            self._waiting = worktrees.waiting_paths(queue)
        except Exception:  # noqa: BLE001 - held() raises on it
            logger.warning("the queue could not be read for its worktrees", exc_info=True)
            self._failed = True

    def state(self, session_id: str, record: dict) -> str:
        store = getattr(self._orch, "checkpoints", None)
        if getattr(store, "_conn", None) is None:
            return "unknown"
        if session_id == getattr(self._orch, "session_id", None):
            return "open"
        try:
            row = store.session_row(session_id)
        except Exception:  # noqa: BLE001 - not known is not deleted
            logger.warning("whether a worktree's conversation still exists could not be read", exc_info=True)
            return "unknown"
        if row is None:
            # A tree bound before its chat was first saved says so: absence proves nothing then.
            return "unknown" if record.get("saved") is False else "deleted"
        try:
            meta = json.loads(row.get("metadata") or "{}")
        except ValueError:
            meta = {}
        return "archived" if isinstance(meta, dict) and meta.get("archived_at") else "open"

    def made_for(self, path: Path) -> str | None:
        parents = {row["child_session"]: row["parent_session"] for row in self._children}
        session = next((row["parent_session"] for row in self._children
                        if Path(row["path"]).resolve() == path), None)
        for _ in range(16):                      # a sub-agent's own sub-agent belongs to its parent's chat
            if session not in parents:
                break
            session = parents[session]
        return session or None

    def _users(self, path: Path) -> set[str]:
        if self._failed:
            raise RuntimeError("the approval queue could not be read")
        return {row["status"] for row in self._children if Path(row["path"]).resolve() == path}

    def taken(self, path: Path) -> str | None:
        """An edit that waits for the owner's answer is no holder here: it names its file and
        changes nothing before that, and the conversation that asked may be the one coming back."""
        try:
            if self._users(path) & {"running", "waiting"}:
                return "a sub-agent works in it. /delegations shows it"
            reason = self.held(path)
        except Exception:  # noqa: BLE001 - who works there is not known
            logger.warning("who works in a worktree could not be read", exc_info=True)
            return "who works in it could not be read"
        return {"in_use": "an editor has it open", "project_folder": "it is the project folder itself",
                "hub_checkout": "the hub itself runs from it"}.get(reason or "")

    def held(self, path: Path) -> str | None:
        users = self._users(path)
        if "running" in users:
            return "in_use"
        # H491: a sub-agent that waits for the owner goes on in this same tree.
        if "waiting" in users or worktrees.waits_for(path, self._waiting):
            return "waiting_for_approval"
        getter = getattr(self._orch, "get_setting", None)
        if _inside(path, getter("llm.project_dir", "") if callable(getter) else ""):
            return "project_folder"
        from .acp.sessions import open_folders

        if any(_inside(path, folder) for folder in open_folders()):
            return "in_use"
        return "hub_checkout" if _inside(path, __file__) or _inside(path, Path.cwd()) else None


def _who(row: dict) -> str:
    """Who a tree belongs to, for its line; ids only (a title is a model's text)."""
    sessions = row.get("sessions") or []
    if row.get("abandoned"):
        gone = ", ".join(s["id"] for s in sessions) or f"{row['made_for']['id']} (its sub-agent made it)"
        return f" — abandoned: conversation {gone} no longer exists"
    holders = [s["id"] + (" (archived)" if s["state"] == "archived" else "")
               for s in sessions if s["state"] != "deleted"]
    if holders:
        return f" — held by conversation {', '.join(holders)}"
    return f" — made by a sub-agent of conversation {row['made_for']['id']}" if row.get("made_for") else ""


def _age(seconds: Any) -> str:
    return worktree_base.age(seconds) if isinstance(seconds, (int, float)) else "?"


def _size(value: Any) -> str:
    if not isinstance(value, int):
        return "?"
    for unit in ("B", "KB", "MB", "GB"):
        if value < 1024:
            return f"{value}{unit}"
        value //= 1024
    return f"{value}TB"


def _landed(row: dict) -> str:
    """Whether the branch's work is in the trunk, for its line (H053)."""
    trunk = row.get("trunk") or "the main branch"
    said = {worktrees.MERGED: f" — merged into {trunk}",
            worktrees.SQUASH_MERGED: f" — merged into {trunk} as one commit",
            worktrees.NOT_MERGED: f" — not merged into {trunk}"}.get(row.get("merged"), "")
    if row.get("merged") == worktrees.NOT_MERGED and row.get("unpushed") == 0:
        said += "; its commits are on the remote, as last fetched"
    if row.get("removed") and row.get("branch_deleted") is False:
        said += f"; the branch {row['branch']} is kept"
    return said


def _branch_row(row: dict) -> str:
    done = " — removed" if row["removed"] else ""
    return f"- branch {row['branch']}: {row['verdict']}{_landed(row)}{done}"


def _row(row: dict, repo: Path) -> str:
    try:
        shown = str(Path(row["path"]).relative_to(repo)) or "."
    except ValueError:
        shown = row["path"]
    removed = " — removed" if row.get("removed") else ""
    archive = f" (scratch archived to {row['archive']})" if row.get("archive") else ""
    planned = ""
    if row.get("verdict") == "removable" and row.get("reason") == "scratch_only" and not row.get("removed"):
        # H053: the preview says what --apply would keep: these files go to an archive first.
        planned = f" — {row.get('untracked')} untracked file(s) would be archived first"
    began = worktree_base.said(None if row.get("primary") or row.get("removed") else worktrees.tree_record(row["path"]))
    return (f"- {shown} [{row.get('branch') or 'detached'}] age {_age(row.get('age_seconds'))}, "
            f"{_size(row.get('size_bytes'))}: {row.get('verdict')} ({row.get('reason')}){_who(row)}{_landed(row)}"
            f"{f' — begun at {began}' if began else ''}"
            f"{removed}{archive}"
            f"{planned}")


async def worktree_command(ctx: Any) -> str:
    orch = ctx.orch
    try:
        argv = shlex.split(ctx.args or "")
    except ValueError:
        return WORKTREE_USAGE
    action = argv.pop(0).lower() if argv else "status"
    session = _session(orch)
    if action == "status":
        record = await asyncio.to_thread(worktrees.session_tree_or_none, session)
        if not record:
            return "This conversation works in the project folder itself. /worktree new moves it into its own tree."
        return await asyncio.to_thread(_status, record)
    if action == "off":                       # before the project is looked for: it may be gone too
        record = await asyncio.to_thread(worktrees.session_tree_or_none, session)
        if not record:
            return "This conversation is not in a worktree."
        await asyncio.to_thread(worktrees.set_session_tree, session, None)
        logger.info("session %s left worktree %s", session[:80], record.get("path"))
        if not Path(record["path"]).is_dir():
            return f"This conversation is back in the project folder. Its tree {record['path']} was gone already."
        name = Path(record["path"]).name
        home = (await asyncio.to_thread(_project, orch))[0]
        if home is None or home != Path(record.get("repo") or home):     # a lane of another project (H196)
            return (f"This conversation is out of the tree {record['path']}, which is kept with everything in it. "
                    "Projects, beside the chat page, puts a conversation back into it while its project is listed there.")
        return (f"This conversation is back in the project folder. The tree {record['path']} is kept with everything "
                f"in it; /worktree use {name} goes on in it, and /worktree prune reclaims it once it is clean and pushed.")
    repo, why = await asyncio.to_thread(_project_here, orch, session)
    if repo is None:
        return f"No worktree: {why}."
    if action == "list":
        try:
            rows = await asyncio.to_thread(worktrees.classify_all, repo, owners=HubOwners(orch))
        except worktrees.WorktreeRefused as exc:
            return str(exc)
        return "\n".join([f"Worktrees of {repo}:", *(_row(r, repo) for r in rows)])
    refusal = worktrees.write_refusal(session_id=session)
    if refusal is not None:
        return f"Nothing changed: {refusal}."
    if action == "new":
        return await _new(orch, session, repo, argv)
    if action == "use":
        if len(argv) != 1:
            return WORKTREE_USAGE
        try:
            return _said(await _use(orch, session, repo, argv[0]))
        except REFUSED as exc:
            return f"This conversation stays where it is: {refused_text(exc)}"
    if action == "remove":
        return await asyncio.to_thread(_remove, orch, session, repo, argv)
    if action == "prune":
        apply, max_age, branches = False, 0.0, False
        while argv:
            word = argv.pop(0)
            if word == "--apply":
                apply = True
            elif word == "--branches":
                branches = True
            elif word == "--max-age" and argv:
                try:
                    max_age = max(0.0, float(argv.pop(0)))
                except ValueError:
                    return WORKTREE_USAGE
            else:
                return WORKTREE_USAGE
        try:
            report = await asyncio.to_thread(worktrees.prune, repo, min_age_seconds=max_age * 3600,
                                             apply=apply, owners=HubOwners(orch))
            loose = await asyncio.to_thread(worktrees.merged_branches, repo, apply=apply) if branches else []
        except worktrees.WorktreeRefused as exc:
            return str(exc)
        head = (f"Reclaimed {report['removed']} tree(s):" if apply
                else "What /worktree prune --apply would do (nothing was removed):")
        return "\n".join([head, *(_row(r, repo) for r in report["trees"]), *map(_branch_row, loose)])
    return WORKTREE_USAGE


def _is_saved(orch: Any, session: str) -> bool:
    """Save the conversation that takes a tree (a new chat may have no row yet), so that its
    absence later means it was deleted (D23). False when the store could not."""
    store = getattr(orch, "checkpoints", None)
    if getattr(store, "_conn", None) is None:
        return False
    try:
        store.create_session_record(session)
        return store.session_row(session) is not None
    except Exception:  # noqa: BLE001 - not known: the tree stays held
        logger.warning("whether this conversation is saved could not be read", exc_info=True)
        return False


#: One tree is made at a time: of several who ask for the same name the first has it, and the others hear so.
_MAKING = threading.Lock()
#: What a git that refuses, fails or takes too long raises here, with the refusals (an ``OSError``).
REFUSED = (OSError, ValueError, RuntimeError, subprocess.SubprocessError)


class _MadeOnly(RuntimeError):
    """The tree was made and the conversation is not in it. The text says so itself."""


def refused_text(exc: Exception) -> str:
    text = "git took too long there" if isinstance(exc, subprocess.TimeoutExpired) else str(exc) or type(exc).__name__
    return text if text.endswith((".", "`")) else f"{text}."


def _name(name: str) -> str:
    if not worktrees.valid_name(name):
        raise ValueError("A worktree name is letters, digits, dots, dashes and underscores (at most 64).")
    return name


def _of_the_board(branch: str | None) -> bool:
    return (branch or "").startswith(worktrees.KANBAN_PREFIX)


def _there(repo: Path, name: str) -> worktrees.Tree:
    """The tree *name* of the project, with its folder, or why there is none to work in."""
    path = (repo / worktrees.TREES_DIR / _name(name)).resolve()
    tree = next((t for t in worktrees.list_trees(repo) if Path(t.path) == path and not t.primary), None)
    if tree is None:
        raise worktrees.WorktreeRefused(f"there is no tree {name}. /worktree list shows them, /worktree new {name} makes it")
    if not path.is_dir():
        raise worktrees.WorktreeRefused(f"the folder of {name} is gone. /worktree prune --apply lets git forget it, and the "
                                        "commits stay on its branch")
    if _of_the_board(tree.branch):
        raise worktrees.WorktreeRefused(f"{name} belongs to a card of the board, which hands it out and cleans it up")
    return tree


def _facts(tree: worktrees.Tree) -> dict:
    """What there is to say about a tree: where it began and what is in it that no commit holds."""
    record = worktrees.tree_record(tree.path) or worktree_base.left_trunk(tree.path)
    state = worktrees.tree_state(tree.path, base=(record or {}).get("base") or None)
    return {"path": tree.path, "branch": tree.branch or "", "made": False, "begun_at": worktree_base.said(record),
            "base": (record or {}).get("base") or "", "changed": len(state["tracked_changes"]),
            "new_files": len(state["untracked"]), "commits": state["unpushed"] if record else -1}


def _count(number: int, one: str) -> str:
    return f"{number} {one}{'' if number == 1 else 's'}"


def _in_it(facts: dict) -> str:
    """The two sentences of :func:`_facts`."""
    begun = f" It began at {facts['begun_at']}." if facts["begun_at"] else " Where it began is not known."
    if facts["made"]:
        return begun
    open_ = [_count(facts[key], what) for key, what in (("changed", "changed file"), ("new_files", "new file")) if facts[key]]
    since = f"{_count(facts['commits'], 'commit')} since then" if facts["commits"] > 0 else ""
    there = f"{' and '.join(open_)} not committed" if open_ else "nothing that is not committed"
    return f"{begun} In it: {there}{f', {since}' if since else ''}."


def _status(record: dict) -> str:
    path = Path(record["path"])
    if not path.is_dir():
        return (f"The tree of this conversation, {path}, is gone. Its file tools reach nothing until /worktree off moves "
                "it back to the project folder.")
    try:
        said = _in_it(_facts(worktrees.Tree(path=str(path), branch=record.get("branch"))))
    except REFUSED:       # git cannot say now; where it works is known
        said = ""
    return f"This conversation works in {path} on {record.get('branch') or 'no branch'}.{said} /worktree off moves it back."


def _said(facts: dict) -> str:
    left = f" The tree it was in, {facts['left']}, is kept." if facts.get("left") else ""
    return (f"This conversation now works in its own tree: {facts['path']} on {facts['branch'] or 'no branch'}.{_in_it(facts)}{facts.get('note', '')}{left} "
            "From the next message its file tools and project context are there. /worktree off moves it back.")


def _binding(orch: Any, session: str, repo: Path, tree: worktrees.Tree, base: str) -> dict:
    return {"path": tree.path, "repo": str(repo), "branch": tree.branch, "base": base or tree.head,
            "created_at": time.time(), "saved": _is_saved(orch, session)}


async def _use(orch: Any, session: str, repo: Path, name: str) -> dict:
    def work() -> dict:
        tree = _there(repo, name)
        before = worktrees.session_tree(session)
        facts = _facts(tree)
        worktrees.claim_session_tree(session, _binding(orch, session, repo, tree, facts["base"]), HubOwners(orch))
        if before and Path(before["path"]).is_dir() and Path(before["path"]).resolve() != Path(tree.path):
            facts["left"] = before["path"]
        logger.info("session %s goes on in worktree %s", session[:80], tree.path)
        return facts

    return await asyncio.to_thread(work)


async def _make(orch: Any, session: str | None, repo: Path, name: str, spec: str | None, ask_remote: bool) -> dict:
    """A new tree *name* for *session* (None: for nobody yet), from *spec*; raises with the reason, and has then
    made none."""
    def work() -> dict:
        existing = worktrees.session_tree(session) if session is not None else None
        if existing:
            raise worktrees.WorktreeRefused(f"This conversation already works in {existing['path']}. /worktree off first")
        path, branch = repo / worktrees.TREES_DIR / _name(name), f"nerva/{name}"

        def free() -> None:
            if any(Path(t.path) == path.resolve() for t in worktrees.list_trees(repo)):
                _there(repo, name)                   # its folder is gone, or it is a card's: that is the reason
                raise worktrees.WorktreeRefused(f"{name} exists already. /worktree use {name} goes on in it")

        free()
        note = ""
        if worktrees.git_out(repo, "rev-parse", "--verify", "--quiet", f"refs/heads/{branch}"):
            if spec or ask_remote:
                raise worktrees.WorktreeRefused(f"the branch {branch} exists already and stays where it is. Choose another "
                                                "name, or leave --from and --fetch out to go on with that branch")
            facts, commit = worktree_base.left_trunk(repo, f"refs/heads/{branch}") or {}, "HEAD"
            note = f" The branch {branch} was there already: the tree goes on with its commits."
        else:
            base = worktree_base.resolve_base(repo, spec, ask_remote=ask_remote)
            facts, commit = base.record(), base.sha
            if base.behind:
                note = (f" {base.upstream} is {_count(base.behind, 'commit')} ahead of it, as this computer last heard; "
                        f"--from {base.upstream} --fetch begins at the newest.")
        with _MAKING:
            free()                                   # somebody may have made it since
            worktrees.acquire(path)                  # nobody else takes it between these steps
            try:
                tree = worktrees.create(repo, path, branch, base=commit)
                try:
                    worktrees.remember_tree(tree.path, facts)
                    if session is not None:
                        worktrees.claim_session_tree(session, _binding(orch, session, repo, tree, facts.get("base") or ""),
                                                     HubOwners(orch), leased=1)
                except REFUSED as exc:
                    raise _MadeOnly(f"The tree {name} was made, but this conversation is not in it: {refused_text(exc)} "
                                    f"/worktree use {name} tries again.") from exc
            finally:
                worktrees.release(path)
        logger.info("session %s moved into worktree %s", (session or "nobody")[:80], tree.path)
        return {"path": tree.path, "branch": tree.branch, "made": True, "begun_at": worktree_base.said(facts),
                "base": facts.get("base") or "", "changed": 0, "new_files": 0, "commits": 0, "note": note}

    return await asyncio.to_thread(work)


async def _new(orch: Any, session: str, repo: Path, argv: list[str]) -> str:
    name, base, ask_remote = None, None, False
    while argv:
        word = argv.pop(0)
        if word == "--from" and argv:
            base = argv.pop(0)
        elif word == "--fetch":
            ask_remote = True
        elif name is None and not word.startswith("-"):
            name = word
        else:
            return WORKTREE_USAGE
    try:
        return _said(await _make(orch, session, repo, name or time.strftime("s-%Y%m%d-%H%M%S"), base, ask_remote))
    except _MadeOnly as exc:
        return str(exc)
    except REFUSED as exc:
        return f"No worktree was made: {refused_text(exc)}"


async def enter(orch: Any, session: str | None, name: str, *, base: str | None = None, ask_remote: bool = False,
                repo: Path | None = None) -> dict:
    """``nerva chat -w NAME`` (H474): the tree *name*, made when it is not there, and the conversation
    that works in it. Without *session* that is the one that holds the tree already, else a new
    one; the hub's current conversation stays where it is. *repo*: the project, when it is not
    ``llm.project_dir``'s (H196). Raises with the reason."""
    from uuid import uuid4

    from .session_commands import discard

    refusal = worktrees.write_refusal(session_id=session)
    if refusal is not None:
        raise worktrees.WorktreeRefused(refusal)
    if repo is None:
        repo, why = await asyncio.to_thread(_project, orch)
        if repo is None:
            raise worktrees.WorktreeRefused(why)
    path = (repo / worktrees.TREES_DIR / _name(name)).resolve()
    there = await asyncio.to_thread(lambda: any(Path(t.path) == path for t in worktrees.list_trees(repo)))
    if there and (base or ask_remote):
        raise worktrees.WorktreeRefused(f"the tree {name} exists already and keeps the commit it began at. Leave out where it "
                                        "should begin to go on in it, or choose another name")
    if session is None and there:
        session = await asyncio.to_thread(worktrees.open_holder, path, HubOwners(orch))
    fresh = session is None
    if session is None:
        session = f"session_{uuid4().hex}"
        await orch.memory.new_session(session, startup_placeholder=True, select=False)
        await asyncio.to_thread(orch.memory.conversation._save_snapshot, session)
    try:
        facts = await (_use(orch, session, repo, name) if there else _make(orch, session, repo, name, base, ask_remote))
    except BaseException:
        if fresh:
            await asyncio.shield(discard(orch, session))
        raise
    return {**facts, "session_id": session, "said": _said(facts)}


# ── /worktree remove: one tree, with the owner looking ───────────────────────

#: Why a tree stays, in words and with what to do about it, by the reason of its row.
_KEPT = {
    "in_use": "a conversation, a sub-agent or an editor works in it. /worktree list names it",
    "waiting_for_approval": "an edit or a command in it waits for your answer",
    "uncommitted_changes": "it has changes that are not committed. Commit them there, or undo them, first",
    "unpushed_commits": "it has commits that are neither pushed nor merged. Push or merge its branch first",
    "push_state_unknown": "whether its commits are kept elsewhere is not known",
    "locked": "it is locked. `git worktree unlock` opens it",
    "protected_branch": "its branch is a protected one",
    "detached_head": "it is on no branch, so its commits could be lost",
    "files_hidden_from_git": "it holds files that git status does not mention (assume-unchanged, skip-worktree, a submodule)",
    "ignored_files": "it holds files that git ignores. /worktree remove {name} --archive-ignored shows them",
    "changed_since_shown": "what is in it changed since you were shown the list. Ask again without --confirm",
    "changed_since_classified": "something in it changed just now",
    "project_folder": "it is the project folder",
    "hub_checkout": "the hub itself runs from it",
}
_SHOWN = 20


def _remove(orch: Any, session: str, repo: Path, argv: list[str]) -> str:
    name, ignored_too, code = None, False, None
    while argv:
        word = argv.pop(0)
        if word == "--archive-ignored":
            ignored_too = True
        elif word == "--confirm" and argv:
            code = argv.pop(0)
        elif name is None and not word.startswith("-"):
            name = word
        else:
            return WORKTREE_USAGE
    if name is None or (code is not None and not ignored_too):
        return WORKTREE_USAGE
    try:
        tree, owners = _there(repo, name), HubOwners(orch)
        if Path((worktrees.session_tree(session) or {}).get("path") or "/").resolve() == Path(tree.path):
            return f"The tree {name} is kept: this conversation works in it. /worktree off first."
        if ignored_too and code is None:
            owners.refresh()
            row = worktrees.classify(repo, tree, owners=owners, ignored_too=True)
            return _plan_said(name, worktrees.removal_plan(tree.path)) if row["verdict"] == "removable" else _kept(name, row)
        row = worktrees.reclaim(repo, tree.path, owners=owners, confirm=code)
    except REFUSED as exc:
        return f"Nothing was removed: {refused_text(exc)}"
    if not row["removed"]:
        return _kept(name, row)
    archive = f" The files that were not in git are in {row['archive']}." if row.get("archive") else ""
    branch = (f" Its branch {row['branch']} was merged and is gone too." if row.get("branch_deleted")
              else f" Its branch {row['branch']} stays.")
    return f"The tree {name} is removed.{archive}{branch}"


def _kept(name: str, row: dict) -> str:
    reason = str(row.get("reason"))
    why = _KEPT.get(reason) or worktrees.SCRATCH_KEPT.get(reason) or reason.replace("_", " ")
    archive = f" A copy of its files is in {row['archive']}." if row.get("archive") else ""
    return f"The tree {name} is kept: {refused_text(ValueError(why.format(name=name)))}{archive}"


def _plan_said(name: str, plan: dict) -> str:
    note_outside_words()               # H443: the names of files, which a program may have chosen
    if plan["refused"]:
        return (f"The tree {name} is kept: {worktrees.SCRATCH_KEPT[plan['refused']]}. The archive takes "
                f"{worktrees.ARCHIVE_MAX_FILES:,} files and {_size(worktrees.ARCHIVE_MAX_BYTES)}; delete there yourself what "
                "you do not need, then ask again.")
    lines = [f"What removing the tree {name} would do (nothing was removed):"]
    if plan["files"]:
        lines.append(f"- {_count(len(plan['files']), 'file')} that git does not hold ({_size(plan['bytes'])}) would go into an "
                     "archive in Nerva's data folder; keys in them stay readable there:")
        lines += [f"  - {json.dumps(file, ensure_ascii=True)}" for file in plan["files"][:_SHOWN]]
        if len(plan["files"]) > _SHOWN:
            lines.append(f"  - and {len(plan['files']) - _SHOWN} more")
    if plan["caches"]:
        shown = ", ".join(json.dumps(folder, ensure_ascii=True) for folder in plan["caches"][:_SHOWN])
        more = f" and {len(plan['caches']) - _SHOWN} more" if len(plan["caches"]) > _SHOWN else ""
        lines.append(f"- deleted without a copy, because a program makes them again: {shown}{more}")
    lines.append(f"To do exactly this: /worktree remove {name} --archive-ignored --confirm {plan['code']}")
    return "\n".join(lines)


async def opportunistic_reclaim(orch: Any, *, authorizer: Any = None, now: float | None = None,
                                force: bool = False) -> dict | None:
    """The autonomy tick's reclaim (H474): at most hourly, only with
    ``autonomy.worktree_auto_reclaim`` on, the approval mode not off, no e-stop, and — kernel on —
    a ``file.write`` grant. Returns the prune report, or None when it did not run."""
    global _last_reclaim
    getter = getattr(orch, "get_setting", None)
    if not callable(getter) or getter("autonomy.worktree_auto_reclaim", False) is not True:
        return None
    switch = getattr(orch, "kill_switch", None)
    try:
        if switch is not None and switch.is_halted():
            return None
        from .subagents import default_pause_path, read_pause

        if read_pause(default_pause_path()) is not None:      # the owner paused machine work
            return None
    except Exception:  # noqa: BLE001 — a state that cannot be read counts as stopped
        return None
    ts = time.time() if now is None else now
    if not force and ts - _last_reclaim < RECLAIM_INTERVAL_SECONDS:
        return None
    try:
        from .autonomy.mode import describe

        if describe(orch, "jarvis")["effective"] in ("off", "unknown"):
            return None
    except Exception:  # noqa: BLE001
        return None
    _last_reclaim = ts
    repo, _why = await asyncio.to_thread(_project, orch)
    if repo is None:
        return None
    refusal = worktrees.write_refusal(authorizer=authorizer, title="Reclaim clean, pushed git worktrees",
                                      payload={"path": str(repo / worktrees.TREES_DIR), "operation": "reclaim"})
    if refusal is not None:
        logger.info("worktree reclaim skipped: %s", refusal)
        return None
    try:
        hours = float(getter("autonomy.worktree_reclaim_max_age_hours", DEFAULT_RECLAIM_MAX_AGE_HOURS))
    except (TypeError, ValueError):
        hours = float(DEFAULT_RECLAIM_MAX_AGE_HOURS)
    try:
        report = await asyncio.to_thread(worktrees.prune, repo, min_age_seconds=max(1.0, hours) * 3600,
                                         apply=True, owners=HubOwners(orch), automatic=True)
    except Exception:  # noqa: BLE001
        logger.warning("worktree reclaim failed", exc_info=True)
        return None
    if report.get("removed"):
        logger.info("worktree reclaim removed %d tree(s) under %s", report["removed"], repo)
    return report


def _delegation_line(row: dict) -> str:
    note_outside_words()               # H443: the goal is what a model asked for
    goal = " ".join(str(row.get("goal") or "").split())[:90]
    flags = []
    if row.get("stalled_at") and row.get("status") == "running":
        flags.append("stalled")
    if row.get("background"):
        flags.append("background")
    if row.get("status") == "waiting":         # H491: the requests it waits for
        asked = (row.get("result") or {}).get("pending_approvals") or []
        flags.append("your answer to " + ", ".join(f"#{a.get('task_id')}" for a in asked if isinstance(a, dict)))
    tail = f" [{', '.join(flags)}]" if flags else ""
    return f"- {row.get('spawn_id')} ({row.get('kind')}) {row.get('status')}{tail}: {goal}"


def _delivery(row: dict) -> str:
    note_outside_words()               # H443: a sub-agent's own account
    result = row.get("result") if isinstance(row.get("result"), dict) else {}
    if result.get("kept_out"):         # H401: this reply is kept in the conversation
        return f"{row.get('spawn_id')} — {row.get('kind')} — {row.get('status')}: {KEPT_OUT}"
    lines = [f"{row.get('spawn_id')} — {row.get('kind')} — {row.get('status')}: "
             + " ".join(str(row.get("goal") or "").split())[:120]]
    if row.get("status") == "done":
        text = str(result.get("output") or "").strip()
        lines.append(text[:4000] or "(no text)")
        if len(text) > 4000:
            lines.append(f"(The first 4000 of {len(text)} characters; the Sub-agents page of the console shows all of it.)")
    else:
        lines.append(f"error: {result.get('error') or 'failed'} {str(result.get('detail') or '')[:300]}".strip())
    decided = [d for d in result.get("decisions") or [] if isinstance(d, dict)]
    if decided:                        # H491: what it went on from
        lines.append("It went on after: " + "; ".join(
            f"#{d.get('task_id')} {str(d.get('outcome') or '?')}" for d in decided) + ".")
    tree = result.get("worktree") if isinstance(result.get("worktree"), dict) else row.get("worktree")
    if isinstance(tree, dict) and tree.get("branch") and tree.get("kept"):
        files = ", ".join(tree.get("changed_files") or [])[:300]
        lines.append(f"Its work is kept on branch {tree['branch']} ({tree.get('path')})"
                     + (f"; it changed: {files}. Re-read those before relying on earlier copies." if files else "."))
    return "\n".join(lines)


_NOT_RESUMED = {
    "unknown_spawn": "there is no sub-agent with that id. /delegations lists them.",
    "not_lost": "it was not cut off. Only one that is listed as lost, or that was stopped at its time limit or in a "
                "stall, can go on.",
    "still_unwinding": "its earlier run has not ended yet. Try again in a moment.",
    "already_resumed": "it was continued already, and it goes on only once. /delegations lists its continuation.",
    "outside_agent": "another agent's program is not started again on its own. Ask for the task again.",
    "agent_no_longer_here": "its agent is no longer on this hub.",
    "approval_mode_off": "the approval mode is off, so nothing goes on. Change it with /approvals mode and try again.",
    "folder_gone": "the folder it was reading no longer exists.",
    "concurrency_cap": "every sub-agent place is taken. Try again when one has ended.",
    "spawn_paused": "new sub-agents are paused. Resume them on the Sub-agents page and try again.",
    "estop_engaged": "the emergency stop is on. Release it with /resume and try again.",
}


def _resumed(out: dict, asked: str) -> str:
    if out.get("ok") is True:
        return (f"{asked} goes on as {out['id']}: the same task with the same tools and limits, told what the first run had "
                "called. Its result arrives once, in the conversation that started it.")
    reason = str(out.get("reason") or (out.get("result") or {}).get("error") or "failed")
    return f"{asked} was not resumed: {_NOT_RESUMED.get(reason, reason.replace('_', ' ') + '.')}"


def _delegations_archive_action(manager: Any, action: str, args: list[str]) -> str:
    from . import spawn_tree_archive

    if manager is None:
        return "Sub-agents are not available on this hub."
    if action == "trees":
        if args:
            return DELEGATIONS_USAGE
        rows = manager.list_trees(limit=25)
        if not rows:
            return "No archived delegation trees saved yet."
        note_outside_words()
        lines = ["Archived delegation trees (newest first):"]
        for row in rows:
            tot = row.get("totals") or {}
            lines.append(f"- {row['tree_id']} ({row.get('saved_at')}): "
                         f"{tot.get('node_count', 0)} node(s), ${float(tot.get('cost_usd', 0.0)):.4f}")
        return "\n".join(lines)
    if action == "save":
        tree_id: str | None = None
        root_spawn_id: str | None = None
        idx = 0
        while idx < len(args):
            if args[idx] == "--root" and idx + 1 < len(args):
                root_spawn_id = args[idx + 1]
                idx += 2
            elif tree_id is None and not args[idx].startswith("-"):
                tree_id = args[idx]
                idx += 1
            else:
                return DELEGATIONS_USAGE
        try:
            doc = manager.save_tree(tree_id, root_spawn_id=root_spawn_id)
        except ValueError as exc:
            return f"Delegation tree was not saved: {exc}."
        tot = doc.get("totals") or {}
        return (f"Saved delegation tree {doc['tree_id']}: {tot.get('node_count', 0)} node(s), "
                f"max depth {tot.get('max_depth', 0)}, ${float(tot.get('cost_usd', 0.0)):.4f}.")
    if action in ("load", "replay"):
        if len(args) != 1:
            return DELEGATIONS_USAGE
        try:
            doc = manager.load_tree(args[0])
        except KeyError:
            return f"No archived delegation tree named {args[0]!r}."
        except ValueError as exc:
            return f"Invalid tree id: {exc}."
        note_outside_words()
        return spawn_tree_archive.render_tree(doc)
    if len(args) != 2:
        return DELEGATIONS_USAGE
    try:
        diff = manager.diff_trees(args[0], args[1])
    except KeyError as exc:
        return f"No archived delegation tree named {exc.args[0]!r}."
    except ValueError as exc:
        return f"Invalid tree id: {exc}."
    note_outside_words()
    return spawn_tree_archive.render_tree_diff(diff)


async def delegations_command(ctx: Any) -> str:
    orch = ctx.orch
    manager = getattr(orch, "subagents", None)
    queue = getattr(orch, "autonomy_queue", None)
    asked = (ctx.args or "").split()
    action = asked[0].lower() if asked else "list"
    if action in ("trees", "save", "load", "replay", "diff", "replay-diff"):
        return await asyncio.to_thread(_delegations_archive_action, manager, action, asked[1:])
    if action == "resume" and len(asked) == 2:
        if manager is None:
            return "Sub-agents are not available on this hub."
        return _resumed(await manager.resume_lost(asked[1], consumer="owner:/delegations", background=True), asked[1])
    if len(asked) > 1:
        return DELEGATIONS_USAGE
    if action == "list":
        if queue is None or not hasattr(queue, "delegation_list"):
            return "No delegation record on this hub."
        rows = await asyncio.to_thread(queue.delegation_list, limit=15)
        if not rows:
            return "No sub-agent has run yet."
        undelivered = sum(1 for r in rows if r.get("delivered_at") is None
                          and r.get("status") not in ("running", "waiting", "resumed"))
        tail = f"\n{undelivered} finished result(s) not received yet: /delegations collect." if undelivered else ""
        return "\n".join(["Recent sub-agents (newest first):", *(_delegation_line(r) for r in rows)]) + tail
    if action == "collect":
        if manager is None:
            return "Sub-agents are not available on this hub."
        rows = await manager.claim_completions("owner:/delegations")
        if not rows:
            return "Nothing new: every finished sub-agent result has been received."
        return ("Sub-agent results (each shown once; their words are their own account):\n\n"
                + "\n\n".join(_delivery(r) for r in rows))
    return DELEGATIONS_USAGE


__all__ = ["DELEGATIONS_USAGE", "REFUSED", "WORKTREE_USAGE", "delegations_command", "enter", "opportunistic_reclaim", "refused_text",
           "worktree_command"]
