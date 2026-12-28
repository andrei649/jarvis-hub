"""repo_lanes.py: the owner's projects, the lanes in their repositories and the chats in them (H196).

A **project** is a row of the project store that ``nerva project`` writes (name and folders). A
**lane** is a git worktree ``<repo>/.worktrees/<name>`` on a branch of its own, begun at a base the
owner chose, in a repository of one of those folders. A **chat** is attached to a lane by the same
binding as ``/worktree use``: its file tools and project context are there from the next turn on.

Nothing about a lane is stored twice. That it exists is git's to say, where it began and who works
in it are the records of :mod:`agents.core.worktrees`, so a lane made in a chat or with
``nerva chat -w`` shows here, and one made here is known there.

The folder of ``llm.project_dir`` is always offered, as the project :data:`FOLDER`, unless a stored
project has it: lanes work without the board. Named projects need ``llm.kanban``, which keeps their store.

Making and removing a lane write to the owner's repository: the emergency stop, the file roots,
Nerva's own installation and, with the Action Kernel on, its policy for a reversible ``file.write``
each can refuse it. Removing takes only what a reclaim takes: nothing that exists only there.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import logging
from contextlib import suppress
from pathlib import Path
from typing import Any

from . import git_actions, git_scopes, worktree_base, worktree_commands, worktrees
from .git_actions import GitActionRefused

logger = logging.getLogger("jarvis.repo_lanes")

#: The id of the project folder that no stored project has. Stored ids begin with ``p_``.
FOLDER = "folder"
#: Lanes of one repository whose changes are counted; the others are listed without the count.
COUNTED = 40
_OUTSIDE = "it has a folder outside the folders Nerva may work in (NERVA_FILE_ROOTS)"


# ── projects ─────────────────────────────────────────────────────────────────

def board_on(orch: Any) -> bool:
    return orch.get_setting("llm.kanban", False) is True


def _scope(*, mutate: bool):
    from .kanban.cli_upstream.board_selection import selected_board
    from .kanban.context import KanbanContext, kanban_scope
    from .paths import data_path

    home = data_path("kanban")
    return kanban_scope(KanbanContext(home, "owner", board=selected_board(home), can_mutate=mutate))


def _row(project: Any) -> dict:
    folders = [{"path": f.path, "label": f.label or "", "primary": bool(f.is_primary),
                "git": (Path(f.path) / ".git").exists()} for f in project.folders]
    return {"id": project.id, "name": project.name, "stored": True, "folders": folders, "refused": ""}


def _stored() -> list[dict]:
    """The stored projects, oldest first. One whose folder may no longer be read says so and hides no other."""
    from .file_tools import FileScopeError
    from .kanban.upstream import projects_db as pdb

    rows = []
    try:
        with _scope(mutate=False), pdb.connect_closing() as conn:
            listed = conn.execute("SELECT id, name FROM projects WHERE archived = 0 ORDER BY created_at, rowid").fetchall()
            for each in listed:
                try:
                    project = pdb.get_project(conn, each["id"])
                except FileScopeError:
                    rows.append({"id": each["id"], "name": each["name"], "stored": True, "folders": [], "refused": _OUTSIDE})
                    continue
                if project is not None:
                    rows.append(_row(project))
    except FileNotFoundError:           # no project was ever made
        return []
    return rows


def _folder(orch: Any) -> dict | None:
    raw = orch.get_setting("llm.project_dir", "")
    if not isinstance(raw, str) or not raw.strip():
        return None
    folder = Path(raw).expanduser()
    if not folder.is_dir():
        return None
    folder = folder.resolve()
    return {"id": FOLDER, "name": folder.name or str(folder), "stored": False, "refused": "",
            "folders": [{"path": str(folder), "label": "", "primary": True, "git": (folder / ".git").exists()}]}


def overview(orch: Any) -> dict:
    """The projects and their folders. Starts no git, so a page can ask for it whenever it opens."""
    rows = _stored() if board_on(orch) else []
    folder = _folder(orch)
    if folder is not None and all(folder["folders"][0]["path"] != f["path"] for row in rows for f in row["folders"]):
        rows.insert(0, folder)
    return {"projects": rows, "board": board_on(orch)}


def find(orch: Any, ident: str) -> dict:
    row = next((each for each in overview(orch)["projects"] if each["id"] == ident), None)
    if row is None:
        raise GitActionRefused("not_found", "this project is not there any more" if ident == FOLDER or board_on(orch) else
                               "named projects are kept with the board, and the board is off (llm.kanban)")
    return row


def _command(orch: Any, action: str, **args: Any) -> None:
    """One verb of ``nerva project``, by the function the terminal uses."""
    from .kanban.cli_upstream.projects_commands import projects_command
    from .kanban.cli_upstream.sink import capture

    if not board_on(orch):
        raise GitActionRefused("board_disabled", "named projects are kept with the board, and the board is off (llm.kanban)")
    with capture() as (_said, bad), _scope(mutate=True):
        try:
            done = projects_command(argparse.Namespace(project_action=action, **args)) == 0
        except (PermissionError, RuntimeError, OSError) as exc:
            raise GitActionRefused("not_changed", str(exc)[:300]) from None
    if not done:
        raise GitActionRefused("not_changed", bad.getvalue().strip().removeprefix("project: ")[:300])


def _real_folder(path: str) -> str:
    """The folder *path* names, inside the owner's file roots and there: a mistyped one is no project."""
    from .file_tools import FileScope, FileScopeError

    try:
        folder = FileScope.from_env().resolve(path.strip())
    except FileScopeError as exc:
        raise GitActionRefused(f"file_scope_{exc}", "this folder is not one of the folders Nerva may work in "
                                                    "(NERVA_FILE_ROOTS)") from None
    if not folder.is_dir():
        raise GitActionRefused("no_folder", "there is no folder at that path on the computer Nerva runs on")
    return str(folder)


def create(orch: Any, name: str, folder: str) -> dict:
    folder = _real_folder(folder)
    before = {row["id"] for row in _stored()} if board_on(orch) else set()
    _command(orch, "create", name=name, folders=[folder], slug=None, primary=None, description=None, icon=None, color=None,
             board=None, use=False)
    made = [row for row in _stored() if row["id"] not in before and row["name"] == name.strip()]
    return {"ok": True, "id": made[-1]["id"] if made else ""}


def _stored_id(orch: Any, ident: str) -> str:
    project = find(orch, ident)
    if project["refused"]:
        raise GitActionRefused("outside_file_roots", project["refused"])
    if not project["stored"]:
        raise GitActionRefused("not_stored", "this is the folder of llm.project_dir. Make a project of it first, then it can have "
                                             "a name and more folders")
    return ident


def rename(orch: Any, ident: str, name: str) -> dict:
    _command(orch, "rename", project=_stored_id(orch, ident), name=name)
    return {"ok": True}


def add_folder(orch: Any, ident: str, path: str) -> dict:
    _command(orch, "add-folder", project=_stored_id(orch, ident), path=_real_folder(path), label=None, primary=False)
    return {"ok": True}


def archive(orch: Any, ident: str) -> dict:
    """Off the list. Its folders, lanes and chats stay; ``nerva project restore`` brings it back."""
    _command(orch, "archive", project=_stored_id(orch, ident))
    return {"ok": True}


# ── lanes ────────────────────────────────────────────────────────────────────

def _repos(project: dict) -> tuple[list[Path], list[dict]]:
    """The repositories of a project's folders, once each, and why a folder has none."""
    repos, without = [], []
    for folder in project["folders"]:
        repo, why = worktree_commands.repo_at(Path(folder["path"]))
        if repo is None:
            without.append({"path": folder["path"], "why": why})
        elif repo not in repos:
            repos.append(repo)
    return repos, without


def _chats(orch: Any, owners: Any, held: dict[Path, list[tuple[str, dict]]], path: Path) -> list[dict]:
    from .security.scanner import SecretScanner

    out = []
    for sid, record in held.get(path, ()):
        state = owners.state(sid, record)
        if state == "deleted":
            continue
        title = ""
        with suppress(Exception):           # a name only; the chat is listed without it
            title = json.loads((orch.checkpoints.session_row(sid) or {}).get("metadata") or "{}").get("title") or ""
        out.append({"id": sid, "state": state, "title": SecretScanner().redact(str(title))[:200]})
    return out


def _lane(tree: worktrees.Tree, count: bool) -> dict:
    path, branch = Path(tree.path), tree.branch or ""
    kind = ("board" if branch.startswith(worktrees.KANBAN_PREFIX) else "sub_agent" if branch.startswith("sub/") else "lane")
    row = {"name": path.name, "path": tree.path, "branch": branch, "kind": kind, "gone": not path.is_dir(),
           "begun": "", "changed": None, "commits": None}
    if row["gone"]:
        return row
    row["begun"] = worktree_base.said(worktrees.tree_record(path))
    if count:
        try:
            facts = worktree_commands._facts(tree)
            row.update(begun=facts["begun_at"], changed=facts["changed"] + facts["new_files"],
                       commits=facts["commits"] if facts["commits"] >= 0 else None)
        except worktree_commands.REFUSED:
            logger.debug("the state of the lane %s could not be read", path, exc_info=True)
    return row


def _repo(orch: Any, owners: Any, held: dict, repo: Path) -> dict:
    out: dict[str, Any] = {"path": str(repo), "name": repo.name, "refused": "", "lanes": [], "branches": [], "current": "", "base": ""}
    try:
        trees = [t for t in worktrees.list_trees(repo) if not t.primary and Path(t.path).parent == repo / worktrees.TREES_DIR]
        out["lanes"] = [{**_lane(tree, at < COUNTED), "chats": _chats(orch, owners, held, Path(tree.path))}
                        for at, tree in enumerate(trees)]
        out.update(git_scopes.branches(repo))
    except GitActionRefused as exc:
        out["refused"] = exc.detail
    except worktree_commands.REFUSED as exc:
        out["refused"] = worktree_commands.refused_text(exc)
    refused = None if out["refused"] else git_actions.why_not(repo)
    if refused is not None:
        out["refused"] = refused.detail
    # The branches lanes and cards stand on are no usual beginning; they stay, after the others.
    out["branches"].sort(key=lambda each: not each["remote"] and each["name"].startswith(worktrees.GENERATED_PREFIXES))
    return out


def detail(orch: Any, ident: str) -> dict:
    """One project with its repositories, their branches, their lanes and the chats in them."""
    project = find(orch, ident)
    repos, without = _repos(project)
    owners = worktree_commands.HubOwners(orch)
    held: dict[Path, list[tuple[str, dict]]] = {}
    for sid, record in worktrees.session_bindings().items():
        if record.get("path"):
            held.setdefault(Path(record["path"]).resolve(), []).append((sid, record))
    return {"project": project, "repos": [_repo(orch, owners, held, repo) for repo in repos], "without": without}


def repo_of(orch: Any, ident: str, raw: str) -> Path:
    """The repository *raw* of the project, or a refusal: a lane is made only in the owner's projects."""
    project = find(orch, ident)
    if project["refused"]:
        raise GitActionRefused("outside_file_roots", project["refused"])
    repos, without = _repos(project)
    found = next((repo for repo in repos if str(repo) == raw), None) if raw else (repos[0] if repos else None)
    if found is None:
        raise GitActionRefused("no_repository", "this folder is not a git repository of the project" if raw or not without
                               else without[0]["why"])
    return found


def _may_write(orch: Any, repo: Path, title: str, operation: str) -> None:
    from .kernel.binding import make_action_kernel

    refused = git_actions.why_not(repo)
    if refused is not None:
        raise refused
    why = worktrees.write_refusal(authorizer=make_action_kernel(orch), title=title, reversible=True,
                                  payload={"path": str(repo / worktrees.TREES_DIR), "operation": operation})
    if why:
        raise GitActionRefused("not_now", why)


def _at(repo: Path, name: str) -> worktrees.Tree | None:
    path = (repo / worktrees.TREES_DIR / worktree_commands._name(name)).resolve()
    return next((tree for tree in worktrees.list_trees(repo) if Path(tree.path) == path and not tree.primary), None)


def _lane_there(repo: Path, name: str, *, gone: bool = False) -> worktrees.Tree:
    """The lane *name*, or why there is none to use; the words name what the page can do about it."""
    tree = _at(repo, name)
    if tree is None:
        raise GitActionRefused("no_lane", f"there is no lane {name} in this repository any more")
    if worktree_commands._of_the_board(tree.branch):
        raise GitActionRefused("of_the_board", f"{name} belongs to a card of the board, which hands it out and cleans it up")
    if not gone and not Path(tree.path).is_dir():
        raise GitActionRefused("folder_gone", f"the folder of {name} is gone. Remove the lane, then make it again: its commits stay on its branch")
    return tree


def _check_new(orch: Any, repo: Path, name: str, base: str | None) -> None:
    _may_write(orch, repo, "Make a lane in a project", "worktree_add")
    if _at(repo, name) is not None:
        _lane_there(repo, name)
        raise GitActionRefused("lane_exists", f"there is a lane {name} already. Attach the chat to it, or choose another name")
    if base and worktrees.git_out(repo, "rev-parse", "--verify", "--quiet", f"refs/heads/nerva/{name}"):
        raise GitActionRefused("branch_exists", f"the branch nerva/{name} is there already, from an earlier lane. Choose another name, or "
                                                "begin it “where the project is now”: that goes on with the branch as it is")


async def make(orch: Any, repo: Path, name: str, *, base: str | None = None, ask_remote: bool = False) -> dict:
    """The lane *name* of *repo*, begun at *base*, with nobody in it yet."""
    try:
        await asyncio.to_thread(_check_new, orch, repo, name, base)
        return await worktree_commands._make(orch, None, repo, name, base, ask_remote)
    except GitActionRefused:
        raise
    except worktree_commands.REFUSED as exc:
        raise GitActionRefused("not_made", worktree_commands.refused_text(exc)[:600]) from None


def _known(orch: Any, session: str) -> None:
    """Only a chat that is there and not put away can be attached."""
    row = orch.checkpoints.session_row(session)
    if row is None and session not in orch.memory.conversation.sessions:
        raise GitActionRefused("no_chat", "this chat is not there any more")
    if row is not None and worktree_commands.HubOwners(orch).state(session, {}) == "archived":
        raise GitActionRefused("chat_archived", "this chat is archived. Take it out of the archive first")


async def attach(orch: Any, repo: Path, name: str, session: str | None) -> dict:
    """*session* works in the lane from its next turn on; None: the chat that has the lane already, else a
    new one. The lane it was in before is kept. Never under a turn that is running."""
    from .session_continuation import ContinuationRefused, prepare_session

    def ready() -> None:
        refused = git_actions.why_not(repo, session)
        if refused is not None:
            raise refused
        _lane_there(repo, name)                         # never made by an attach
        if session is not None:
            _known(orch, session)

    try:
        await asyncio.to_thread(ready)
        if session is None:
            return await worktree_commands.enter(orch, None, name, repo=repo)
        await prepare_session(orch, session)
        async with orch.turn_lease(session) as acquired:
            if not acquired:
                raise GitActionRefused("session_busy", "this chat is answering right now. Try again when it has finished")
            return await worktree_commands.enter(orch, session, name, repo=repo)
    except ContinuationRefused as exc:
        raise GitActionRefused(exc.reason, "this chat cannot be attached to a lane") from None
    except GitActionRefused:
        raise
    except worktree_commands.REFUSED as exc:
        raise GitActionRefused("not_attached", worktree_commands.refused_text(exc)[:600]) from None


#: Reasons whose words for the chat command name a command that speaks of the chat's own project.
_STAYS = {
    "in_use": "a chat, a sub-agent or an editor works in it. Take its chat out first",
    "ignored_files": "it holds files that git ignores",
    "changed_since_shown": "what is in it changed since you were shown the list. Look again",
}


def _ignored(path: str) -> dict:
    """What removing a lane with its git-ignored files would do, and the code that stands for exactly that."""
    plan = worktrees.removal_plan(path)
    if plan["refused"]:
        return {"why": worktrees.SCRATCH_KEPT[plan["refused"]]}
    shown = worktree_commands._SHOWN
    return {"plan": {"files": plan["files"][:shown], "files_total": len(plan["files"]), "bytes": plan["bytes"],
                     "caches": plan["caches"][:shown], "caches_total": len(plan["caches"]), "code": plan["code"]}}


def remove(orch: Any, repo: Path, name: str, confirm: str | None = None) -> dict:
    """The lane goes when nothing exists only there; else the reason it stays. Files that git ignores are
    first listed (``plan``); with *confirm*, that list's code, they go into the archive and the lane goes."""
    _may_write(orch, repo, "Remove a lane of a project", "worktree_remove")
    try:
        tree = _lane_there(repo, name, gone=True)
        row = worktrees.reclaim(repo, tree.path, owners=worktree_commands.HubOwners(orch), confirm=confirm)
        reason = str(row.get("reason"))
        more = _ignored(tree.path) if not row["removed"] and reason == "ignored_files" else {}
    except GitActionRefused:
        raise
    except worktree_commands.REFUSED as exc:
        raise GitActionRefused("not_removed", worktree_commands.refused_text(exc)) from None
    if not row["removed"]:
        why = more.pop("why", None) or _STAYS.get(reason)
        raise GitActionRefused(reason, f"The lane {name} is kept: {why}." if why else worktree_commands._kept(name, row), **more)
    return {"ok": True, "branch": row.get("branch") or "", "branch_deleted": bool(row.get("branch_deleted")),
            "archive": str(row.get("archive") or "")}


__all__ = ["FOLDER", "add_folder", "archive", "attach", "create", "detail", "find", "make", "overview", "remove", "rename", "repo_of"]
