"""child_terminal.py: a delegated child's commands run in its own worktree, and can change nothing else (H402).

With ``autonomy.subagent_worktrees`` on, a sub-agent has a git worktree of its own. Its file tools were confined to
it; its ``terminal_run`` was not. This module ties the command to the tree in four places:

* **When it asks** (:func:`bind_request`): the target is this computer, and the folder is the tree or one inside it.
  Anything else is refused before a card exists. The model's words never name the tree: it comes from the hub's own
  binding of the running child (:func:`agents.core.worktrees.bound_child_tree`).
* **On the card** (:func:`request_facts`, :func:`card_facts`): the tree and its branch stand in the stored request
  beside the arguments, so they are part of what the owner approves and of its fingerprint.
* **When it runs** (:func:`transport`): the approval often comes after the child ended, so the stored request binds the
  run, not the context. A tree that is gone, was made again or is on another branch runs nothing.
* **While it runs** (:func:`shut_in`): a working folder alone holds nothing back, since ``python -c`` can write to any
  path. The command runs under bubblewrap: the tree is writable, the system's programs, the folder of the program it
  names and the repository's history are read-only, and nothing else of this computer is there. It has no network.

The repository's ``.git`` is read-only because the objects and branches in it are the project's own: a command that
could write them could destroy the history of every other checkout. So ``git status`` and ``git diff`` work in the
tree and ``git commit`` does not. Where bubblewrap cannot run, the child has no terminal; nothing runs unconfined
instead."""
from __future__ import annotations

import os
import shutil
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from agents.core import host_programs, worktrees
from agents.core.codeintel.lsp import confine

#: Where the facts of the tree stand in the stored request, beside ``args``.
KEY = "child_tree"
CHANGED = "child_tree_changed"
UNAVAILABLE = "child_containment_unavailable"
CHANGED_DETAIL = ("The sub-agent's copy of the project is gone, was made again or is on another branch since the command was "
                  "asked for. Nothing ran.")
UNAVAILABLE_DETAIL = ("A sub-agent's command must be shut into its copy of the project, which needs bubblewrap (bwrap) on Linux. "
                      "Nothing ran. The agent that delegated the task can ask for the command itself.")
#: Beside each result, so a failed download or commit is not read as a fault of the project.
RAN = ("It ran in the sub-agent's own copy of the project: it could write only there, had no network, and could not commit.")
_HOME = "/tmp/home"  # nosec B108 - a folder in the command's own private /tmp
_MAX_PATH = 64


def available() -> bool:
    return confine.isolation() == "bwrap"


def bind_request(args: Mapping[str, Any], *, is_local: bool, local_target: str) -> dict[str, Any]:
    """*args* of the ``terminal_run`` that is being asked for, held to the running child's tree; unchanged when no
    child with a tree of its own asks. Raises the refusal the model reads."""
    from agents.core.tool_rpc import ToolRPCValidationError

    child = worktrees.bound_child_tree()
    if child is None:
        return dict(args)
    if not is_local:
        way = f'Use the target "{local_target}".' if local_target else "No target on this computer is switched on, so it has none."
        raise ToolRPCValidationError(
            "child_tree_target", detail=f"A sub-agent with its own copy of the project runs commands only there, on this computer. {way}")
    if args.get("background_minutes") is not None:
        raise ToolRPCValidationError(
            "background_unsupported", detail="A sub-agent's command in its own copy of the project cannot stay in the background. "
                                             "Give it a timeout of up to 600 seconds. Nothing ran.")
    if not available():
        raise ToolRPCValidationError(UNAVAILABLE, detail=UNAVAILABLE_DETAIL)
    tree = Path(child["path"])
    if worktrees.child_tree_facts(child) is None:
        raise ToolRPCValidationError(CHANGED, detail=CHANGED_DETAIL)
    try:
        cwd = (tree / str(args.get("cwd") or ".")).resolve()
    except (OSError, ValueError, RuntimeError):
        cwd = None
    if cwd is None or (cwd != tree and tree not in cwd.parents):
        raise ToolRPCValidationError(
            "cwd_outside_child_tree", detail=f"This sub-agent works in its own copy of the project: {tree}. Leave cwd out, or name "
                                             "a folder inside it. Nothing ran.")
    return {**args, "cwd": str(cwd)}


def request_facts() -> dict[str, Any]:
    """What the hub adds to the stored request of a child's command: ``{"child_tree": {...}}``, or nothing."""
    from agents.core.tool_rpc import ToolRPCValidationError

    child = worktrees.bound_child_tree()
    if child is None:
        return {}
    facts = worktrees.child_tree_facts(child)
    if facts is None:
        raise ToolRPCValidationError(CHANGED, detail=CHANGED_DETAIL)
    return {KEY: facts}


def current(facts: object) -> bool:
    """Whether the tree of a stored request is still the very one the card named."""
    return isinstance(facts, Mapping) and worktrees.child_tree_facts(facts) == dict(facts)


def transport(facts: Mapping[str, Any], *, timeout: int):
    """What runs an approved command of a child: rooted at the tree, and shut into it."""
    from agents.core.environments.local_transport import LocalHostTransport

    tree, git_dir = Path(facts["path"]), Path(facts["git"])

    def shut(argv: Sequence[str], cwd: Path, env: Mapping[str, str]) -> list[str]:
        return shut_in(argv, tree=tree, git_dir=git_dir, cwd=cwd, path=env.get("PATH", os.defpath))

    return LocalHostTransport([tree], default_timeout=timeout, shut_in=shut)


def shut_in(argv: Sequence[str], *, tree: Path, git_dir: Path, cwd: Path, path: str) -> list[str]:
    """The command that runs *argv* in *cwd* with *tree* as the only folder of this computer it can write.

    ``FileNotFoundError`` when its program is not there; ``ConfinementRefused`` when it cannot be shut in."""
    argv, _env = host_programs.ready(argv, {"PATH": path}, cwd=cwd, held=True)
    entries = [Path(entry) for entry in path.split(os.pathsep) if entry and os.path.isabs(entry)][:_MAX_PATH]
    found = shutil.which(str(cwd / argv[0]) if os.path.dirname(argv[0]) else argv[0], path=os.pathsep.join(map(str, entries)))
    if found is None:
        raise FileNotFoundError(argv[0])
    # Its folder without symlinks, because only real folders exist inside; its own name stays (a venv's python is one).
    program = Path(found).parent.resolve() / Path(found).name
    shown = [git_dir]
    for entry in entries:
        shown += _programs_of(entry)
    wrapped, isolation = confine.wrap([str(program), *argv[1:]], root=tree, state_dir=tree, read_only=tuple(shown))
    if isolation != "bwrap":            # JARVIS_LSP_REQUIRE_SANDBOX=0 is the owner's word about language servers alone
        raise confine.ConfinementRefused("sandbox_unavailable")
    pointer, project = str(tree / ".git"), str(tree.parents[1])
    at = wrapped.index("--tmpfs")
    bound = [Path(wrapped[index + 1]) for index, word in enumerate(wrapped[:wrapped.index("--")]) if word == "--ro-bind"]
    # An empty folder where the project is, before what is shown of it: under /tmp it would else be a writable one. A
    # project below a folder that is shown whole (/usr, one of PATH) is read-only with it, and is no mount of its own.
    hidden = not any(folder in tree.parents[1].parents for folder in bound)
    # A hub that runs as root would hand its rights to the command, which could then mount it all again, writable.
    wrapped[at + 2:at + 2] = [*(["--tmpfs", project] if hidden else []), "--cap-drop", "ALL"]
    at = wrapped.index("--chdir")
    wrapped[at:at + 2] = [
        # The file that ties the tree to the repository: the hub's own git reads it afterwards, and one of the command's
        # making could have git run a program.
        "--ro-bind", pointer, pointer,
        "--dir", _HOME, "--setenv", "HOME", _HOME, "--setenv", "TMPDIR", "/tmp",  # nosec B108 - its own private /tmp
        "--setenv", "PATH", os.pathsep.join(dict.fromkeys(str(entry.resolve()) for entry in entries)),
        "--setenv", "PYTHONDONTWRITEBYTECODE", "1",
        *(word for name in ("XDG_CACHE_HOME", "XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_STATE_HOME", "XDG_RUNTIME_DIR")
          for word in ("--unsetenv", name)),
        # Last: outside the mounts above a write fails, instead of going to a folder that vanishes with the command.
        *(["--remount-ro", project] if hidden else []), "--remount-ro", "/", "--chdir", str(cwd)]
    return wrapped


def _programs_of(entry: Path) -> list[Path]:
    """What a folder of PATH needs beside it to work, as the language servers' allowlist decides it."""
    folder = entry.resolve()
    if any(folder == Path(name).resolve() or Path(name).resolve() in folder.parents for name in confine.SYSTEM_DIRS):
        return []
    probe = next((entry / name for name in ("python3", "python") if (entry / name).exists()), entry / "_")
    modules = folder.parent / "lib" / "node_modules"
    return [*confine.runtime_dirs(str(probe)), *([modules] if folder.name == "bin" and modules.is_dir() else [])]


def card_facts(payload: object) -> tuple[str, str] | None:
    """``(folder, branch)`` that a card names for a child's command, or None."""
    facts = payload.get(KEY) if isinstance(payload, Mapping) else None
    if not isinstance(facts, Mapping) or not all(isinstance(facts.get(key), str) and facts[key] for key in ("path", "branch")):
        return None
    return facts["path"], facts["branch"]


def folder_inside(payload: object, cwd: object) -> str | None:
    """The folder of a child's command as its copy names it (``.`` is the copy itself), or None when it is not in
    there. A card shows the copy whole and this beside it: joined, the two can read as a key and would be hidden."""
    own = card_facts(payload)
    try:
        return Path(cwd).relative_to(own[0]).as_posix() if own is not None and isinstance(cwd, str) and ".." not in Path(cwd).parts else None
    except ValueError:
        return None


#: On a card, after the folder and the branch.
CARD = "It runs only in the sub-agent's own copy of the project: it can write nothing else on this computer and has no network."

__all__ = ["CARD", "CHANGED", "CHANGED_DETAIL", "KEY", "RAN", "UNAVAILABLE", "UNAVAILABLE_DETAIL", "available", "bind_request",
           "card_facts", "current", "folder_inside", "request_facts", "shut_in", "transport"]
