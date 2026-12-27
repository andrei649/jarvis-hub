"""``/worktree`` and ``/delegations`` — the owner's side of G18 (H474, H401).

``/worktree`` (Hermes ``hermes -w`` and ``/worktree``, ``hermes_cli/worktree_ops.py``):

* ``/worktree new [name] [--from <branch>]`` moves this conversation into a git worktree
  of its own: ``<project>/.worktrees/<name>`` on ``nerva/<name>``, branched from the
  project's HEAD (or the named local branch). From the next turn the session reads the
  project from there and its file tools resolve inside it; nothing else moves.
* ``/worktree off`` moves the conversation back; the tree is kept.
* ``/worktree list`` classifies every tree of the project: age, size, verdict and why, and
  names the conversation that holds it, or held it and no longer exists (``abandoned``).
* ``/worktree prune [--apply] [--max-age <hours>]`` shows what a reclaim would remove
  (default) or removes it: only trees that are clean and pushed, never a protected branch,
  a locked tree or one in use; untracked scratch is archived first, never deleted.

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
import time
from pathlib import Path
from typing import Any

from . import worktrees
from .commands import note_outside_words
from .subagent_delivery import KEPT_OUT

logger = logging.getLogger("jarvis.worktree_commands")

WORKTREE_USAGE = ("Usage: /worktree new [name] [--from <branch>] · /worktree off · /worktree status · "
                  "/worktree list · /worktree prune [--apply] [--max-age <hours>] [--branches]")
DELEGATIONS_USAGE = "Usage: /delegations [list] · /delegations collect · /delegations resume <id>"
RECLAIM_INTERVAL_SECONDS = 3600.0
DEFAULT_RECLAIM_MAX_AGE_HOURS = 72
_last_reclaim = 0.0


def _session(orch: Any) -> str:
    return str(getattr(orch, "session_id", None) or "default")


def _project(orch: Any) -> tuple[Path | None, str]:
    """``(the project's primary checkout, "")`` or ``(None, why not)``."""
    from .file_tools import FileScope

    getter = getattr(orch, "get_setting", None)
    raw = getter("llm.project_dir", "") if callable(getter) else ""
    if not isinstance(raw, str) or not raw.strip():
        return None, "no project folder is set (llm.project_dir)"
    folder = Path(raw).expanduser()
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

    def held(self, path: Path) -> str | None:
        if self._failed:
            raise RuntimeError("the approval queue could not be read")
        users = {row["status"] for row in self._children if Path(row["path"]).resolve() == path}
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
    if not isinstance(seconds, (int, float)):
        return "?"
    if seconds < 3600:
        return f"{int(seconds // 60)}m"
    if seconds < 86400:
        return f"{seconds / 3600:.1f}h"
    return f"{seconds / 86400:.1f}d"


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
    return (f"- {shown} [{row.get('branch') or 'detached'}] age {_age(row.get('age_seconds'))}, "
            f"{_size(row.get('size_bytes'))}: {row.get('verdict')} ({row.get('reason')}){_who(row)}{_landed(row)}"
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
        return f"This conversation works in {record['path']} on {record.get('branch')}. /worktree off moves it back."
    repo, why = await asyncio.to_thread(_project, orch)
    if repo is None:
        return f"No worktree: {why}."
    if action == "list":
        try:
            rows = await asyncio.to_thread(worktrees.classify_all, repo, owners=HubOwners(orch))
        except worktrees.WorktreeRefused as exc:
            return str(exc)
        return "\n".join([f"Worktrees of {repo}:", *(_row(r, repo) for r in rows)])
    if action == "off":
        record = await asyncio.to_thread(worktrees.session_tree_or_none, session)
        if not record:
            return "This conversation is not in a worktree."
        await asyncio.to_thread(worktrees.set_session_tree, session, None)
        logger.info("session %s left worktree %s", session[:80], record.get("path"))
        return (f"This conversation is back in the project folder. The tree {record['path']} is kept; "
                "/worktree prune reclaims it once it is clean and pushed.")
    refusal = worktrees.write_refusal(session_id=session)
    if refusal is not None:
        return f"Nothing changed: {refusal}."
    if action == "new":
        return await _new(orch, session, repo, argv)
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


async def _new(orch: Any, session: str, repo: Path, argv: list[str]) -> str:
    name, base = None, "HEAD"
    while argv:
        word = argv.pop(0)
        if word == "--from" and argv:
            base = argv.pop(0)
        elif name is None:
            name = word
        else:
            return WORKTREE_USAGE
    name = name or time.strftime("s-%Y%m%d-%H%M%S")
    if not worktrees.valid_name(name):
        return "A worktree name is letters, digits, dots, dashes and underscores (at most 64)."
    existing = await asyncio.to_thread(worktrees.session_tree_or_none, session)
    if existing:
        return f"This conversation already works in {existing['path']}. /worktree off first."
    path, branch = repo / worktrees.TREES_DIR / name, f"nerva/{name}"
    try:
        tree = await asyncio.to_thread(worktrees.create, repo, path, branch, base=base)
    except (worktrees.WorktreeRefused, ValueError, RuntimeError) as exc:
        return f"No worktree was made: {exc}"
    await asyncio.to_thread(worktrees.set_session_tree, session, {
        "path": tree.path, "repo": str(repo), "branch": branch, "base": tree.head,
        "created_at": time.time(), "saved": await asyncio.to_thread(_is_saved, orch, session)})
    logger.info("session %s moved into worktree %s", session[:80], tree.path)
    return (f"This conversation now works in its own tree: {tree.path} on {branch} "
            f"(from {base}). From the next message its file tools and project context are there. "
            "/worktree off moves it back.")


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


async def delegations_command(ctx: Any) -> str:
    orch = ctx.orch
    manager = getattr(orch, "subagents", None)
    queue = getattr(orch, "autonomy_queue", None)
    asked = (ctx.args or "").split()
    action = asked[0].lower() if asked else "list"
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


__all__ = ["DELEGATIONS_USAGE", "WORKTREE_USAGE", "delegations_command", "opportunistic_reclaim",
           "worktree_command"]
