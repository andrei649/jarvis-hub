"""``/review`` — an independent, read-only reviewer of the work in this conversation (H404).

Hermes's ``/review`` (``agent/review_engine.py``) spawns a fresh-context reviewer
sub-agent over what the recent conversation presented. Nerva adopts that module for its
**text** — the reviewer goal, the conversation snapshot and the briefing
(``snapshot_recent_messages``, ``build_review_task``; vendored byte-for-byte, imports
rewritten) — and does the dispatch itself, differently in one essential way:

**The reviewer is read-only.** Hermes's reviewer is a full-privilege child. Nerva's is
spawned through the one spawn gate (:meth:`SubAgentManager.spawn`) with ``read_only``:

* its tools are the child's allowlist (the blocked capabilities already removed:
  no delegation, memory write, channel send, skill authoring or clarify) narrowed to
  the tools that declared themselves ``read_only`` — no write, no send, no terminal;
* it runs under the kernel's read-only floor (``kernel.plan_mode.read_only_floor``):
  the Action Kernel denies every non-read action kind, and the tool front door refuses
  every gated tool and every tool not declared read-only, before preflight or intake —
  so even a tool that reached it some other way is refused;
* its tools are at most ``file_read`` / ``file_list`` / ``file_search``, confined to the
  checkout it reviews (no folder, no tools): nothing networked, no session or memory
  search, so nothing it reads — private code, untrusted text — has a way out;
* it gets no worktree (it writes nothing); the diff and every message of the snapshot are
  handed to it as fenced data with fence delimiters defanged, collected by the hub with
  hardened git (``agents.core.worktrees``);
* the diff holds only the changed files those read tools would open: a secret-looking
  name (``.env``, a key file), a path outside the checkout or a link out of it is left
  out, and the brief and the owner's reply say how many were. ``/diff`` follows the same rule
  (:func:`screened_diff`), because its reply becomes a turn of the conversation reviewed here.

What it reviews: the last exchanges of this conversation (Hermes's snapshot), plus the
project's diff — the working tree against HEAD by default, ``--branch <name>`` for that
branch against its merge base with HEAD. The project is the session's own worktree
(``/worktree new``) when it has one, else ``llm.project_dir``.

Gates: owner only (``tier=ADMIN``); refused while the emergency stop is engaged, the
kill switch is halted or spawning is paused (the spawn gate), and while the approval
mode is ``off``. Allowed in plan mode — the reviewer only reads. By default it runs in
the background and its findings are written into the conversation once; ``--wait`` waits
for them, within the sub-agent time limit.
"""

from __future__ import annotations

import asyncio
import logging
import re
import shlex
from pathlib import Path
from typing import Any, NamedTuple

from .commands import note_outside_words

logger = logging.getLogger("jarvis.review_command")

USAGE = ("Usage: /review [focus] — review this conversation's work and the project's uncommitted diff; "
         "/review --branch <name> [focus] — review a branch against HEAD; add --wait to wait for the findings")
DIFF_MAX_CHARS = 40_000
#: The most characters of changed-file names one diff command is given (a Windows command line
#: holds 32,767); the changed files past it are left out and counted.
MAX_PATHSPEC_CHARS = 16_000
#: Between the diff's label and each note about files left out of it.
NOTE_SEP = "; "
_LITERAL = ":(literal)"
RUNTIME_NOTE = (
    "Runtime note (Nerva): you are a read-only reviewer. Tools that write, send, run commands "
    "or change anything are refused here; use the read tools to open files, and rely on the diff "
    "below, which the hub collected for you. Do not try to run tests: say what should be run and "
    "what you could only read. Report findings as a numbered list (severity, file:line, the "
    "problem, the fix), then a one-line verdict."
)


def project_root(orch: Any) -> Path | None:
    """The session's own worktree when it has one, else ``llm.project_dir``."""
    from . import worktrees

    session = getattr(orch, "session_id", None) or "default"
    record = worktrees.session_tree_or_none(session)
    if record and record.get("path") and Path(record["path"]).is_dir():
        return Path(record["path"])
    getter = getattr(orch, "get_setting", None)
    raw = getter("llm.project_dir", "") if callable(getter) else ""
    return Path(raw) if isinstance(raw, str) and raw.strip() and Path(raw).is_dir() else None


def review_folder(root: Path | None) -> Path | None:
    """The checkout the reviewer may read (its file tools are confined to it), or None."""
    from . import worktrees

    return worktrees.repo_root(root) if root is not None else None


class ScreenedDiff(NamedTuple):
    """What :func:`screened_diff` read: ``outcome`` is ``ok``, or why ``text`` is empty
    (``list_failed``, ``list_too_large``, ``no_changes``, ``withheld``, ``failed``,
    ``too_large``, ``moved``); ``notes`` say what was left out."""

    outcome: str
    text: str = ""
    notes: tuple[str, ...] = ()


def screened_diff(top: Path, *revision: str, pathspecs: tuple[str, ...] = (),
                  limit: int = DIFF_MAX_CHARS * 4) -> ScreenedDiff:
    """The patch ``git diff *revision`` gives for the checkout *top*, holding only the changed
    files the confined read tools would open there. The one way a diff of the project gets into
    a conversation or a brief (``/review``, ``/diff``). The caller has checked the repository's
    config (``worktrees.require_plain``). Blocking."""
    from . import worktrees

    common = ("--no-color", "--no-textconv", "--no-ext-diff", "--ignore-submodules=all", "--submodule=short")
    # The changed names first: each one is held to the rule of the read tools, and only the names
    # that pass are diffed. Git's stderr is dropped in both reads, so a warning is never taken for
    # (part of) a name.
    listed = worktrees.run_git(top, "diff", *common, "--name-only", "--no-renames", "-z", *revision, "--",
                               *pathspecs, merge_stderr=False)
    if listed.returncode:           # with a stderr it is run_git's own verdict: the listing overflowed
        return ScreenedDiff("list_too_large" if listed.stderr else "list_failed")
    # An unmerged file can be listed more than once.
    names = list(dict.fromkeys(name for name in listed.stdout.split("\x00") if name))
    if not names:
        return ScreenedDiff("no_changes")
    shown, withheld, unreached = _reviewable(names, top)
    notes = []
    if withheld:
        notes.append(f"{withheld} changed file{'' if withheld == 1 else 's'} left out: "
                     "secret-looking, outside the checkout or not safe to show alone")
    if unreached:
        counted = "more" if withheld else f"changed file{'' if unreached == 1 else 's'}"
        notes.append(f"{unreached} {counted} left out: too many for one diff")
    if not shown:
        return ScreenedDiff("withheld", notes=tuple(notes))
    result = worktrees.run_git(top, "diff", *common, "--raw", "--patch", "-z", *revision, "--",
                               *(_LITERAL + name for name in shown), merge_stderr=False,
                               limit=limit + sum(len(name.encode("utf-8", "replace")) + 128 for name in shown))
    if result.returncode:
        return ScreenedDiff("too_large" if result.stderr else "failed")
    parsed = _split_raw(result.stdout)
    # The same command names, NUL-separated, every path its patch covers. One that was not let
    # through above (the tree changed between the two reads) withholds the whole diff.
    if parsed is None or not set(parsed[0]) <= set(shown):
        return ScreenedDiff("moved")
    return ScreenedDiff("ok" if parsed[1].strip() else "no_changes", parsed[1], tuple(notes))


def collect_diff(root: Path | None, branch: str | None = None) -> tuple[str, str]:
    """``(label, diff text)`` for the review, read with hardened git; ``("", reason)``
    when there is none to give. The diff covers only the changed files the reviewer's own
    read tools would open; the label says how many were left out. Blocking."""
    from . import worktrees

    if root is None:
        return "", "no project folder is set (llm.project_dir), so only the conversation is reviewed"
    top = worktrees.repo_root(root)
    if top is None:
        return "", "the project folder is not a git repository, so only the conversation is reviewed"
    try:
        worktrees.require_plain(worktrees.main_repo(top) or top)
    except worktrees.WorktreeRefused as exc:
        return "", str(exc)
    if branch:
        worktrees.check_branch(branch)
        if worktrees.run_git(top, "rev-parse", "--verify", "--quiet", f"refs/heads/{branch}").returncode:
            return "", f"there is no local branch {branch}"
        label, revision = f"branch {branch} against its merge base with HEAD", f"HEAD...refs/heads/{branch}"
    else:
        label, revision = "uncommitted changes against HEAD", "HEAD"
    outcome, text, notes = screened_diff(top, revision)
    if outcome == "list_too_large":
        return "", f"the {label} touch too many files to list, so only the conversation is reviewed"
    if outcome == "withheld":
        return "", (f"no file of the {label} can be given to the reviewer ({NOTE_SEP.join(notes)}), "
                    "so only the conversation is reviewed")
    if outcome in ("failed", "too_large"):
        return "", (f"the {label} could not be read as one diff (too large, or git failed), "
                    "so only the conversation is reviewed")
    if outcome == "moved":
        return "", ("the changed files moved while the diff was read, so only the conversation is "
                    "reviewed (run /review again)")
    if outcome != "ok":
        return "", f"there are no {label}"
    if len(text) > DIFF_MAX_CHARS:
        text = text[:DIFF_MAX_CHARS] + f"\n[... diff cut at {DIFF_MAX_CHARS} characters ...]"
    return NOTE_SEP.join([label, *notes]), text


def _reviewable(names: list[str], top: Path) -> tuple[list[str], int, int]:
    """Of the changed *names* git listed (relative to the checkout *top*): the ones the diff may
    show, how many were withheld, and how many were not reached (the names shown fill one
    command line)."""
    from .file_tools import FileScope, FileScopeError, _has_secret_part

    scope = FileScope([top])
    # A pathspec also matches every path below it, so a name that is a folder of another changed
    # name (a file that became a folder, a folder that became a file or a submodule) is withheld
    # too: it would bring that name's diff back unchecked. Every listed name counts here, also
    # the ones past the cut.
    folders = {name[:at] for name in names for at, char in enumerate(name) if char == "/"}
    shown: list[str] = []
    length = reached = 0
    for name in names:
        cost = len(_LITERAL) + len(name) + 1
        if length + cost > MAX_PATHSPEC_CHARS:
            break
        reached += 1
        # The name itself is judged before the path: a diff also carries what the path no longer
        # holds (a deleted file, another branch, a file replaced by a link), which resolving the
        # path alone would let through. U+FFFD marks a name that is not UTF-8 and cannot be
        # given back to git.
        if name in folders or "\ufffd" in name or _has_secret_part(name.split("/")):
            continue
        try:
            scope.resolve(str(top / name))
        except FileScopeError:
            continue
        shown.append(name)
        length += cost
    return shown, reached - len(shown), len(names) - reached


_RAW_ENTRY = re.compile(r":[0-7]{6} [0-7]{6} \S+ \S+ ([A-Z])[0-9]*\Z")


def _split_raw(output: str) -> tuple[list[str], str] | None:
    """``(paths, patch)`` of a ``git diff --raw --patch -z`` output: every path the patch covers
    (both sides of a rename or copy) and the patch text. None when it is not in that shape."""
    paths: list[str] = []
    rest = output
    while rest.startswith(":"):
        entry, _, rest = rest.partition("\x00")
        match = _RAW_ENTRY.match(entry)
        if match is None:
            return None
        for _ in range(2 if match.group(1) in "RC" else 1):
            path, nul, rest = rest.partition("\x00")
            if not nul or not path:
                return None
            paths.append(path)
    if not paths:
        return ([], "") if not rest else None
    # One more NUL ends the raw entries; the patch follows.
    return (paths, rest[1:]) if rest.startswith("\x00") else None


_FENCE_MARKER = re.compile(r"<<\s*(END\s+)?UNTRUSTED", re.IGNORECASE)
#: Hermes's brief says the review is delivered back into the conversation; in Nerva it is
#: delivered to the owner, once: into the conversation, or straight with --wait. The
#: vendored bytes stay as they are: the sentence is replaced here, in the composed brief.
_UPSTREAM_DELIVERY = ("Your review is delivered back into that conversation, addressed to "
                      "the primary agent and its user.")
NERVA_DELIVERY = ("Your review is delivered to the owner once, in the conversation it was asked for in (or "
                  "directly, when they asked to wait for it).")


def neutralise(text: str) -> str:
    """*text* with every fence delimiter defanged (``<<UNTRUSTED``, ``<<END UNTRUSTED>>``,
    in any case or spacing), so data can never close the fence it is put in."""
    return _FENCE_MARKER.sub(lambda m: "< <" + m.group(0)[2:].lstrip(), str(text or ""))


def fenced(text: str, source: str) -> str:
    from .security.quarantine import fence_text

    return fence_text(neutralise(text), source=source)


def build_task(messages: list, focus: str, diff_label: str, diff: str) -> tuple[str, str]:
    """``(goal, the reviewer's whole brief)`` from Hermes's text plus Nerva's note and diff.
    Every message of the snapshot and the diff go in as fenced data, delimiters defanged."""
    from types import SimpleNamespace

    from agents.vendor.hermes.agent import review_engine

    snapshot = [{"role": item["role"], "text": fenced(item["text"], "conversation")}
                for item in review_engine.snapshot_recent_messages(messages)]
    skills = review_engine.collect_parent_loaded_skills(SimpleNamespace(), messages)
    goal, context = review_engine.build_review_task(snapshot, focus, skills)
    context = context.replace(_UPSTREAM_DELIVERY, NERVA_DELIVERY)
    parts = [context, "", RUNTIME_NOTE]
    if diff_label and diff:
        parts += ["", f"The diff under review ({diff_label}), as data:", fenced(diff, "git_diff")]
    return goal, "\n".join(parts)


def _approval_mode_off(orch: Any) -> bool:
    try:
        from .autonomy.mode import describe

        return describe(orch, "jarvis")["effective"] in ("off", "unknown")
    except Exception:  # noqa: BLE001 — unreadable is not "on"
        return True


async def review_command(ctx: Any) -> str:
    orch = ctx.orch
    try:
        argv = shlex.split(ctx.args or "")
    except ValueError:
        return USAGE
    branch, wait, words = None, False, []
    while argv:
        word = argv.pop(0)
        if word == "--branch" and argv:
            branch = argv.pop(0)
        elif word == "--wait":
            wait = True
        elif word in ("-h", "--help", "help"):
            return USAGE
        else:
            words.append(word)
    focus = " ".join(words)[:500]
    manager = getattr(orch, "subagents", None)
    if manager is None:
        return "The reviewer is not available on this hub (sub-agents are off)."
    if _approval_mode_off(orch):
        return "The approval mode is off: nothing a machine decides runs, so no reviewer was started."
    memory = getattr(orch, "memory", None)
    session = getattr(orch, "session_id", None)
    from .worktrees import gone_tree

    if gone := await asyncio.to_thread(gone_tree, session or "default"):
        return gone
    messages: list = []
    if memory is not None and session:
        try:
            messages = list(await memory.get_history(session))
        except Exception:  # noqa: BLE001
            messages = []
    if messages and messages[-1].get("role") == "user" and str(messages[-1].get("content", "")).lstrip().startswith("/review"):
        messages = messages[:-1]
    try:
        label, diff = await asyncio.to_thread(collect_diff, project_root(orch), branch)
    except ValueError:
        return "That is not a valid branch name; nothing was reviewed."
    except Exception:  # noqa: BLE001
        logger.warning("/review: the diff could not be read", exc_info=True)
        label, diff = "", "the diff could not be read"
    if not label and not any(m.get("role") in ("user", "assistant") for m in messages if isinstance(m, dict)):
        return f"Nothing to review yet: the conversation is empty and {diff}."
    goal, task = build_task(messages, focus, label, diff if label else "")
    folder = await asyncio.to_thread(review_folder, project_root(orch))
    kwargs = {"agent": "jarvis", "parent": "review", "read_only": True, "kind": "review",
              "confine": str(folder) if folder is not None else None}
    left_out = label.partition(NOTE_SEP)[2]
    note = f" ({left_out or diff})" if left_out or not label else ""
    if wait:
        out = await manager.spawn(task, **kwargs)
        return format_findings(out, note)
    out = await manager.spawn_background(task, **kwargs)
    if out.get("status") != "running":
        return format_findings(out, note)
    return (f"{goal}: a read-only reviewer started ({out['id']}){note}. Its findings arrive once, "
            "in this conversation when it finishes. /delegations collect shows them as soon as they are ready.")


def format_findings(out: dict, note: str = "") -> str:
    if "status" not in out:
        reason = out.get("reason") or "refused"
        detail = out.get("detail") or ""
        return f"No reviewer was started: {reason}{(' — ' + detail) if detail else ''}."
    result = out.get("result") if isinstance(out.get("result"), dict) else {}
    if out.get("status") != "done":
        return (f"The reviewer did not finish ({out.get('status')}: {result.get('error') or 'failed'})"
                f"{note}.")
    note_outside_words()               # H443
    text = str(result.get("output") or "").strip()
    return f"Review findings{note} (the reviewer's own account; verify what matters):\n{text[:12000]}"


__all__ = ["DIFF_MAX_CHARS", "RUNTIME_NOTE", "USAGE", "ScreenedDiff", "build_task", "collect_diff",
           "format_findings", "project_root", "review_command", "screened_diff"]
