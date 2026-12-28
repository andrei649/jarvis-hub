"""Name what a shell command risks before anyone is asked to approve it (H481 / H483).

``rm -rf ~/projects`` is not on the hardline floor, so it may run once approved; the card
has to say "recursive delete", not only show the words. :func:`classify` reads the command
in every spelling the floor reads (``environments.command_spellings``) against the pinned
warning catalogue (``hermes_command_detection.DANGEROUS_PATTERNS``) and the programs below,
and says how bad each finding is and whether it can be undone.

It describes; it grants and refuses nothing. ``none`` means no known pattern matched, not
that the command is safe, and the wording says so.
"""

from __future__ import annotations

import functools
import re
from collections.abc import Callable, Mapping, Sequence
from typing import Any

LEVELS = ("none", "caution", "high", "refused")

#: How a finding ends: what an undo looks like, never promised when it is not known.
_ENDINGS = {False: "Cannot be undone.", None: "May not be reversible.", True: "Can usually be undone."}
_LABELS = {"none": "No known risky pattern", "caution": "Caution", "high": "High risk",
           "refused": "Never allowed"}
_SHOWN = 3
_MAX_COMMAND = 40_000

#: Warnings of the pinned catalogue that are not (high, cannot say whether reversible).
_CAUTION = ("caution", None)
_UNDOABLE = ("caution", True)
_FINAL = ("high", False)
_WEIGHTS: tuple[tuple[str, tuple[str, bool | None]], ...] = (
    (r"^(delete in root path|recursive delete|.*destructive delete|xargs with rm|find -(delete|exec)|"
     r"git reset --hard|git clean|format |wipe |disk |delete (volume|backups)|registry .*delete|SQL |"
     r"write to block device|overwrite )", _FINAL),
    (r"^git force push", ("high", None)),
    (r"^(stop/restart|force stop service|docker (restart|compose)|start gateway|hermes update|"
     r"docker context use)", _UNDOABLE),
    (r"^(git branch|package manager uninstall|force kill|kill |.*world/other-writable|recursive chown|"
     r"script execution|shell execution|shell command|chmod \+x|arbitrary program|"
     r"dynamic shell word|docker with|podman|docker/podman)", _CAUTION),
)
#: Said by the pinned catalogue about the way a command is written. The commands inside
#: are read and classified themselves, so these add nothing the owner can act on.
_WRAPPING = frozenset({"shell command via -c/-lc flag"})
#: A ``rm`` whose operand starts at the root: the recursive one is named by its own finding.
_ROOT_PATH = "delete in root path"

_FORCE_PUSH = "git force push (rewrites remote history)"
#: The catalogue's words where an owner would not follow them, or it has two for one thing.
_SAID = {
    "script execution via -e/-c flag": "run code written in the command",
    "script execution via heredoc": "run code written in the command",
    "shell execution via heredoc": "run code written in the command",
    "git force push short flag (rewrites remote history)": _FORCE_PUSH,
}
#: Programs that run the statements they are given; anywhere else SQL words are text.
_DATABASES = frozenset({"psql", "mysql", "mariadb", "sqlite3", "sqlcmd", "sqlplus", "duckdb", "cockroach",
                        "clickhouse-client", "bq"})
_TO_SHELL = re.compile(
    r"\|\s*(?:(?:sudo|doas|env|nohup|nice|exec|command)\s+(?:-\S+\s+|\w+=\S*\s+)*)*(?:[^\s|;&]*/)?"
    r"(?:ba|z|da|k|a|fi)?sh(?:\s+-\S*)*\s*(?:$|[;&|)\n])"
    r"|(?:^|[\s;&|(`/])(?:(?:ba|z|da|k|a|fi)?sh(?:\s+-\S+)*|source|\.)\s+<\(")
_HEREDOC = re.compile(r"<<-?\s*[\w'\"]")
_GIT_OPTIONS_WITH_VALUE = frozenset({"-C", "-c", "--git-dir", "--work-tree", "--namespace"})
_REMOTE_VALUE_OPTIONS = frozenset("-" + letter for letter in "BbcDEeFIiJLlmOopQRSWw")
_CONTAINER_EXEC_VALUE_OPTIONS = frozenset({"-e", "--env", "-u", "--user", "-w", "--workdir", "--env-file"})
_SCRIPT_PROGRAMS = frozenset({"sh", "bash", "zsh", "dash", "ksh", "ash", "fish", "python", "pypy", "node",
                              "deno", "bun", "perl", "ruby", "php", "lua", "source", "."})


def _operands(words: Sequence[str], values: frozenset[str] = frozenset()) -> list[str]:
    found: list[str] = []
    skip = False
    for word in words[1:]:
        if skip:
            skip = False
        elif word.startswith("-") and len(word) > 1:
            skip = word in values
        else:
            found.append(word)
    return found


def _flags(words: Sequence[str]) -> set[str]:
    """Long options without their value, and every letter of a short cluster."""
    found: set[str] = set()
    for word in words[1:]:
        if word.startswith("--"):
            found.add(word.split("=", 1)[0])
        elif word.startswith("-"):
            found.update("-" + letter for letter in word[1:])
    return found


_ELSEWHERE = ("on another machine", "in a container")
Finding = tuple[str, str, "bool | None"]


def _rm(words: Sequence[str]) -> Finding | None:
    return ("delete files", "caution", False) if _operands(words) else None


def _git(words: Sequence[str]) -> Finding | None:
    rest = _operands(words, _GIT_OPTIONS_WITH_VALUE)
    if not rest:
        return None
    verb, flags = rest[0], _flags(words)
    if verb == "checkout" and ("--" in words or "." in rest or flags & {"-f", "--force"}):
        return "discard uncommitted changes", *_FINAL
    if verb == "restore" and not (flags & {"--staged", "-S"} and not flags & {"--worktree", "-W"}):
        return "discard uncommitted changes", *_FINAL
    if verb == "stash" and rest[1:2] in (["drop"], ["clear"]):
        return "delete stashed changes", *_FINAL
    if verb == "push" and (flags & {"-f", "--force", "--force-with-lease"}
                           or any(word.startswith("+") for word in rest[1:])):
        return _FORCE_PUSH, "high", None
    if verb == "push" and (flags & {"--delete", "-d", "--mirror", "--prune"}
                           or any(word.startswith(":") for word in rest[1:])):
        return "delete a branch on the remote", "high", None
    if verb == "push":
        return "publish commits to a remote", *_CAUTION
    if verb in ("filter-branch", "filter-repo"):
        return "rewrite the history of the repository", *_FINAL
    return None


def _container(words: Sequence[str]) -> Finding | None:
    rest, flags = _operands(words), _flags(words)
    if "prune" in rest[:2] or rest[:1] in (["rm"], ["rmi"]) or rest[1:2] in (["rm"], ["remove"]):
        return "delete containers, images or volumes", *_FINAL
    if "down" in rest and flags & {"-v", "--volumes"}:
        return "delete containers and their volumes", *_FINAL
    if rest[:1] == ["push"]:
        return "publish an image", "high", None
    if rest[:1] == ["run"] and ("--privileged" in flags):
        return "run a container with full access to this machine", "high", None
    return None


def _cluster(words: Sequence[str]) -> Finding | None:
    rest = _operands(words, frozenset({"-n", "--namespace", "--context", "--kube-context"}))
    if rest[:1] in (["delete"], ["uninstall"], ["drain"]):
        return "delete cluster resources", *_FINAL
    if rest[:1] in (["apply"], ["replace"], ["upgrade"], ["rollout"], ["scale"], ["patch"]):
        return "change cluster resources", *_CAUTION
    return None


def _infrastructure(words: Sequence[str]) -> Finding | None:
    rest = _operands(words)
    if rest[:1] == ["destroy"]:
        return "destroy infrastructure", *_FINAL
    return ("change infrastructure", "high", None) if rest[:1] == ["apply"] else None


def _cloud(words: Sequence[str]) -> Finding | None:
    gone = re.compile(r"(?:delete|remove|terminate|destroy|purge)\b|rm$|rb$")
    return (("delete cloud resources", *_FINAL)
            if any(gone.match(word) for word in _operands(words)) else None)


def _copies(words: Sequence[str]) -> Finding | None:
    if any(word.startswith("--del") for word in words) or "--remove-source-files" in words:
        return "delete files while copying", *_FINAL
    return None


def _published(words: Sequence[str]) -> Finding | None:
    return (("publish a package", *_FINAL)
            if _operands(words)[:1] in (["publish"], ["upload"], ["unpublish"]) else None)


def _transfer(words: Sequence[str]) -> Finding | None:
    flags = _flags(words)
    joined = " ".join(words).lower()
    sends = {"-d", "-F", "-T", "--data", "--data-raw", "--data-binary", "--data-urlencode", "--json",
             "--form", "--upload-file", "--post-data", "--post-file", "--body-data", "--body-file"}
    if re.search(r"(?:-x|--request|--method)[ =]?delete\b", joined):
        return "ask a server to delete something", *_FINAL
    if flags & sends or re.search(r"(?:-x|--request|--method)[ =]?(?:post|put|patch)\b", joined):
        return "send data to a server", "high", None
    return None


def _always(text: str, level: str, undo: bool | None) -> Callable[[Sequence[str]], Finding]:
    return lambda _words: (text, level, undo)


_PROGRAMS: Mapping[str, Callable[[Sequence[str]], Finding | None]] = {
    "rm": _rm, "unlink": _rm, "del": _rm, "erase": _rm, "git": _git,
    "shred": _always("overwrite files beyond recovery", *_FINAL),
    "truncate": _always("cut files short", *_FINAL),
    "docker": _container, "podman": _container, "kubectl": _cluster, "helm": _cluster, "oc": _cluster,
    "terraform": _infrastructure, "tofu": _infrastructure, "pulumi": _infrastructure,
    "aws": _cloud, "gcloud": _cloud, "az": _cloud, "gsutil": _cloud, "gh": _cloud, "rclone": _cloud,
    "rsync": _copies, "robocopy": lambda w: (("delete files while copying", *_FINAL)
                                              if any(x.lower() in ("/mir", "/purge") for x in w) else None),
    "npm": _published, "pnpm": _published, "yarn": _published, "cargo": _published, "twine": _published,
    "poetry": _published, "uv": _published, "gem": _published,
    "curl": _transfer, "wget": _transfer, "http": _transfer,
    "fdisk": _always("change disk partitions", *_FINAL), "parted": _always("change disk partitions", *_FINAL),
    "sfdisk": _always("change disk partitions", *_FINAL), "lvremove": _always("delete a disk volume", *_FINAL),
    "vgremove": _always("delete a disk volume", *_FINAL),
    "zpool": lambda w: ("delete a storage pool", *_FINAL) if "destroy" in w else None,
    "zfs": lambda w: ("delete a storage volume", *_FINAL) if "destroy" in w else None,
    "passwd": _always("change accounts on this machine", *_CAUTION),
    "useradd": _always("change accounts on this machine", *_CAUTION),
    "userdel": _always("delete an account on this machine", *_FINAL),
    "usermod": _always("change accounts on this machine", *_CAUTION),
    "visudo": _always("change who may act as root", "high", None),
    "crontab": lambda w: None if "-l" in w else ("replace the scheduled jobs of this account", "high", None),
    "sudo": _always("run as another user, usually root", *_CAUTION),
    "doas": _always("run as another user, usually root", *_CAUTION),
    "su": _always("run as another user, usually root", *_CAUTION),
    "kill": _always("stop processes", *_UNDOABLE), "pkill": _always("stop processes", *_UNDOABLE),
    "killall": _always("stop processes", *_UNDOABLE),
    "eval": _always("run text as a command", *_CAUTION),
}


def _weight(description: str) -> tuple[str, bool | None]:
    for pattern, weight in _WEIGHTS:
        if re.match(pattern, description):
            return weight
    return "high", None


def _remote_payload(words: Sequence[str]) -> tuple[str, str] | None:
    """``(where, command line)`` for a command handed to another machine or a container."""
    name = words[0].rsplit("/", 1)[-1].lower()
    if name == "ssh":
        rest, index = list(words[1:]), 0
        while index < len(rest) and rest[index].startswith("-"):
            index += 2 if rest[index] in _REMOTE_VALUE_OPTIONS else 1
        said = " ".join(rest[index + 1:])
        return ("on another machine", said) if said.strip() else None
    if name in ("docker", "podman") and "exec" in words[1:4]:
        rest = list(words[list(words).index("exec") + 1:])
        while rest and rest[0].startswith("-"):
            rest = rest[2 if rest[0] in _CONTAINER_EXEC_VALUE_OPTIONS else 1:]
        import shlex

        return ("in a container", shlex.join(rest[1:])) if len(rest) > 1 else None
    return None


def _script_program(words: Sequence[str]) -> bool:
    from ..environments.terminal_contract import _command_name

    return re.sub(r"[0-9.]+$", "", _command_name(words[0].lower())) in _SCRIPT_PROGRAMS


def _reads_its_script(words: Sequence[str]) -> bool:
    return _script_program(words) and all(word.startswith("-") for word in words[1:])


def _runs_a_file(words: Sequence[str]) -> bool:
    if words[0].startswith(("./", "../")) or words[0].endswith((".sh", ".py", ".ps1", ".bat", ".cmd")):
        return True
    if words[0] != "." and not _script_program(words):
        return False
    for word in words[1:]:
        if word.startswith("-"):
            if re.fullmatch(r"-[a-z]*[cemprE][a-z]*|--(?:eval|print|version|help)|-V", word):
                return False
            continue
        return True
    return False


def _pinned(text: str) -> list[str]:
    """Every warning about the command line itself that *text* meets; words in quotes are
    what is written, not what is run, and the texts a shell does run are read on their own."""
    from . import hermes_command_detection as detector

    subject = detector._lower_preserving_flags(detector._mask_quoted_prose(text))
    return [description for pattern, description in detector.DANGEROUS_PATTERNS_COMPILED
            if not description.startswith("SQL ") and pattern.search(subject)]


def _statements(text: str) -> list[str]:
    from . import hermes_command_detection as detector

    return [description for pattern, description in detector.DANGEROUS_PATTERNS_COMPILED
            if description.startswith("SQL ") and pattern.search(text)]


def _joined(words: Sequence[str]) -> str:
    """One command as a line whose words cannot be read as anything but words."""
    return " ".join(re.sub(r"[\s;&|<>()`'\"]", "_", word) for word in words)


def _findings(command: str | Sequence[str], depth: int = 0) -> list[Finding]:
    from ..environments.command_spellings import Unreadable, read
    from ..environments.terminal_contract import _command_name, hardline_match
    from ..security.command_content_scanner import scan_command_content
    from . import hermes_command_detection as detector

    raw = command if isinstance(command, str) else " ".join(command)
    found: dict[str, Finding] = {}

    def add(text: str, level: str, undo: bool | None) -> None:
        found.setdefault(text, (text, level, undo))

    rule = hardline_match(command)
    if rule is not None:
        add(f"the terminal refuses it ({rule.replace('_', ' ')})", "refused", False)
    try:
        reading = read(command)
    except (Unreadable, RecursionError):
        add("it is nested or repeated past what can be checked", "high", None)
        return list(found.values())
    # As it was written as well: what one line downloads another one runs.
    descriptions: list[str] = list(detector._download_run_findings(command)) if isinstance(command, str) else []
    for text in reading.texts:
        descriptions += _pinned(text)
        descriptions += detector._download_run_findings(text)
        descriptions += [finding.description for finding in scan_command_content(text)]
        if not _balanced(text):
            add("its quotes are not balanced, so it could not be read", "high", None)
        if _TO_SHELL.search(text):
            add("run what another command prints", "high", None)
    for words in reading.commands:
        name = _command_name(words[0].lower())
        line = _joined([name, *words[1:]])
        descriptions += _pinned(line)
        descriptions += [description for description, _payload in detector._execution_flag_findings(line)]
        if name in _DATABASES:
            descriptions += _statements(raw)
        if _reads_its_script(words) and _HEREDOC.search(raw):
            descriptions.append("script execution via heredoc")
        told = _PROGRAMS.get(name)
        finding = told(words) if told is not None else None
        if finding is not None:
            add(*finding)
        if _runs_a_file(words):
            add("run a script whose contents are not checked here", *_CAUTION)
        remote = _remote_payload(words)
        if remote is not None:
            where, line = remote
            add(f"run a command {where}", *_CAUTION)
            for text, level, undo in _findings(line, depth + 1) if depth < 2 else []:
                if level == "refused":
                    text, level = f"{text.partition('(')[2].rstrip(')')}", "high"
                add(f"{text} {where}", level, undo)
    if reading.computed:
        add("part of it is only known once it runs", "high", None)
    for description in descriptions:
        if description not in _WRAPPING:
            add(_SAID.get(description, description), *_weight(description))
    if any(text.startswith("recursive delete") for text in found):
        found.pop(_ROOT_PATH, None)
    for text in [text for text in found if text.endswith(_ELSEWHERE)]:
        found.pop(text.rsplit(" on another" if "machine" in text else " in a", 1)[0], None)
    if len(found) > 1 and any(level == "high" for _text, level, _undo in found.values()):
        found.pop("delete files", None)
    return list(found.values())


def _balanced(text: str) -> bool:
    """Whether every quote *text* opens is closed; an apostrophe in a comment opens none."""
    from . import hermes_command_detection as detector

    is_open = False
    for kind, _at, _end, _quote in detector._scan_shell(text, subst="uq", comments=True):
        is_open ^= kind == "quote"
    return not is_open


@functools.lru_cache(maxsize=256)
def _classified(command: str | tuple[str, ...]) -> tuple[str, bool | None, tuple[Finding, ...]]:
    try:
        findings = _findings(command if isinstance(command, str) else list(command))
    except Exception:                    # what cannot be read is said to be unread, never clear
        findings = [("it could not be checked", "high", None)]
    findings.sort(key=lambda item: (-LEVELS.index(item[1]), item[2] is not False))
    level = findings[0][1] if findings else "none"
    undo: bool | None = True
    for _text, _level, one in findings:
        undo = False if one is False or undo is False else None if one is None or undo is None else True
    return level, undo if findings else None, tuple(findings)


def classify(command: str | Sequence[str]) -> dict[str, Any]:
    """The risk of one command line or argv: ``level``, ``reversible``, ``findings``, ``summary``."""
    if isinstance(command, str):
        size = len(command)
        key: str | tuple[str, ...] = command
    else:
        key = tuple(str(word) for word in command)
        size = sum(map(len, key))
    if size > _MAX_COMMAND:
        level, undo, findings = "high", None, (("it is too long to be checked", "high", None),)
    else:
        level, undo, findings = _classified(key)
    return {"level": level, "reversible": undo, "findings": [text for text, _level, _undo in findings],
            "summary": _summary(level, undo, [text for text, _level, _undo in findings])}


def _summary(level: str, undo: bool | None, findings: Sequence[str]) -> str:
    if level == "none":
        return "No known risky pattern. Read the command before you approve it."
    more = f" and {len(findings) - _SHOWN} more" if len(findings) > _SHOWN else ""
    return f"{_LABELS[level]}: {'; '.join(findings[:_SHOWN])}{more}. {_ENDINGS[undo]}"


def command_of(task: Any) -> str | list[str] | None:
    """The command line (or argv) *task* would run in a terminal, or None for any other task."""
    kind = task.get("kind") if isinstance(task, Mapping) else getattr(task, "kind", None)
    payload = task.get("payload") if isinstance(task, Mapping) else getattr(task, "payload", None)
    if not isinstance(payload, Mapping):
        return None
    if kind == "toolrpc.terminal_run":
        payload = payload.get("args")
        if not isinstance(payload, Mapping):
            return None
    elif kind != "terminal.exec":
        return None
    command = payload.get("command")
    if isinstance(command, str) and command.strip():
        return command
    argv = payload.get("argv")
    if isinstance(argv, (list, tuple)) and argv and all(isinstance(word, str) for word in argv):
        return list(argv)
    return None


def task_risk(task: Any) -> dict[str, Any] | None:
    """:func:`classify` for the command *task* would run, or None when it runs none."""
    command = command_of(task)
    return classify(command) if command is not None else None


__all__ = ["LEVELS", "classify", "command_of", "task_risk"]
