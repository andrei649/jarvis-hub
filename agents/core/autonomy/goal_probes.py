"""goal_probes.py: the checks of a goal that the hub can look at itself (H462, H463).

A goal ends when something other than the worker says it is done. A ``verify:`` line in
one of the forms below becomes a probe; any other line stays words, which nothing can
establish, so it never passes on its own.

===================================================  ====================================
``verify:`` line                                     Holds when
===================================================  ====================================
``plan tasks completed``                             every planned queue task finished
``file exists: <path>``                              the file is there
``file contains: <path> :: <text>``                  the text is in the file
``file sha256: <path> = <64 hex>``                   the file has exactly these bytes
``json value: <path> :: <dotted.key> = <literal>``   the JSON file has this value there
``gate: <script.py> [:: <folder>]``                  the owner's script exits with 0
===================================================  ====================================

**What is frozen.** :func:`bind` turns a line into its canonical text when the goal is
proposed: an absolute path, so a later change of the file roots cannot point the check at
another file, and for a gate the SHA-256 of the script. That text is both the check's
``describe`` (what the card shows) and its ``probe_ref`` (what is looked at), so neither
can say something the other does not. It is in the approval's fingerprint, which the run
pins when it opens.

**File probes are reads.** They stay inside the file tools' own scope (the owner's roots,
secret names and hub state refused), follow no link that appeared later, and take a
regular file, read up to a bound (``file exists`` reads nothing). Whatever stops them is a
check that does not hold, with the reason; no text from the file is ever in that reason.

**A gate is host execution.** :class:`Gate` carries the exact command the owner approved,
with the script's source inside it, as scheduled scripts do (``jobs_scripts``). It never
runs here: it is handed to the governed intake as one ``terminal_run`` task, so the
hardline list, the terminal contract and the approval all apply to every run of it.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import re
import stat
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

PLAN_TASKS_COMPLETED = "plan tasks completed"

#: The step kind of a gate run. Reserved: a plan row or a scope may not use it.
GATE_KIND = "goal.gate"
GATE_TASK_KIND = "toolrpc.terminal_run"
GATE_TIMEOUT_SECONDS = 60
MAX_GATES = 5

#: The largest file a probe reads.
MAX_PROBE_BYTES = 8 * 1024 * 1024

_FORM = re.compile(r"^(file exists|file contains|file sha256|json value|gate)\s*:\s*(.*)$", re.I)
_HEX = re.compile(r"[0-9a-f]{64}\Z")
_CODE = re.compile(r"[a-z0-9_:.]{1,80}\Z")
_SEP = " :: "


class ProbeError(ValueError):
    """A check that cannot be bound. ``reason`` is a bounded, public code."""

    def __init__(self, reason: str) -> None:
        self.reason = reason
        super().__init__(reason)


class ProbeMiss(Exception):
    """The probe looked and the property does not hold. The text says why, in the hub's
    own words: never content read from a file or printed by a program."""


@dataclass(frozen=True)
class _File:
    form: str
    path: str
    want: str = ""
    key: str = ""

    @property
    def text(self) -> str:
        if self.form == "file exists":
            return f"file exists: {self.path}"
        if self.form == "file contains":
            return f"file contains: {self.path}{_SEP}{self.want}"
        if self.form == "file sha256":
            return f"file sha256: {self.path} = {self.want}"
        return f"json value: {self.path}{_SEP}{self.key} = {self.want}"


def _parse_file(form: str, rest: str) -> _File:
    """One file line, split. Raises ``check_malformed`` rather than keep half a check."""
    want = key = ""
    path = rest
    if form in ("file contains", "json value"):
        path, found, want = rest.partition(_SEP)
        if not found:
            raise ProbeError("check_malformed")
    if form == "file sha256":
        path, found, want = rest.rpartition(" = ")
        want = want.strip().lower()
        if not found or not _HEX.match(want):
            raise ProbeError("check_malformed")
    if form == "json value":
        key, found, want = want.partition(" = ")
        key = key.strip()
        if not found or not all(part for part in key.split(".")):
            raise ProbeError("check_malformed")
        try:
            want = json.dumps(json.loads(want), sort_keys=True, ensure_ascii=False)
        except (ValueError, RecursionError):
            want = json.dumps(want.strip(), ensure_ascii=False)     # a bare word is a string
    path, want = path.strip(), want.strip()
    if not path or _SEP in path or (form != "file exists" and not want):
        raise ProbeError("check_malformed")
    return _File(form, path, want, key)


def form_of(line: str) -> str:
    """The form *line* is written in (``file exists`` … ``gate``), or ``""`` for words."""
    match = _FORM.match(str(line or "").strip())
    return match.group(1).lower() if match else ""


def bind_file(line: str) -> str:
    """The canonical text of a file check: its path resolved inside the file roots now."""
    from agents.core.file_tools import FileScope, FileScopeError

    match = _FORM.match(str(line or "").strip())
    if match is None or match.group(1).lower() == "gate":
        raise ProbeError("check_malformed")
    parsed = _parse_file(match.group(1).lower(), match.group(2).strip())
    try:
        resolved = FileScope.from_env().resolve(parsed.path)
    except (FileScopeError, ValueError):
        raise ProbeError("check_path_refused") from None
    bound = _File(parsed.form, str(resolved), parsed.want, parsed.key)
    try:
        same = _parse_file(bound.form, bound.text.split(": ", 1)[1]) == bound
    except ProbeError:
        same = False
    if not same:                      # a path that cannot be written back unambiguously
        raise ProbeError("check_malformed")
    return bound.text


# ── looking ──────────────────────────────────────────────────────────────────

def _open_bounded(path: str, *, read: bool = True) -> bytes:
    """The bytes of the regular file at *path*; ``read=False`` only looks that it is one."""
    from agents.core.file_tools import FileScope, FileScopeError

    try:
        now = FileScope.from_env().resolve(path)
    except (FileScopeError, ValueError):
        raise ProbeMiss("the file tools may not read that path") from None
    if os.path.normcase(str(now)) != os.path.normcase(path):
        raise ProbeMiss("a link now leads that path somewhere else")
    flags = (os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
             | getattr(os, "O_BINARY", 0))
    try:
        fd = os.open(now, flags)
    except (FileNotFoundError, NotADirectoryError):
        raise ProbeMiss("the file is not there") from None
    except OSError:
        raise ProbeMiss("the file could not be opened") from None
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            raise ProbeMiss("it is not a regular file")
        if not read:
            return b""
        if info.st_size > MAX_PROBE_BYTES:
            raise ProbeMiss(f"the file is over {MAX_PROBE_BYTES // (1024 * 1024)} MB, "
                            "the most a check reads")
        with os.fdopen(fd, "rb", closefd=False) as stream:
            data = stream.read(MAX_PROBE_BYTES + 1)
    finally:
        os.close(fd)
    if len(data) > MAX_PROBE_BYTES:
        raise ProbeMiss("the file grew while it was read")
    return data


def _json_same(found: Any, want: Any) -> bool:
    numbers = (int, float)
    if isinstance(found, bool) or isinstance(want, bool):
        return found is want
    if isinstance(found, numbers) and isinstance(want, numbers):
        return found == want
    if isinstance(found, list) and isinstance(want, list):
        return len(found) == len(want) and all(map(_json_same, found, want))
    if isinstance(found, dict) and isinstance(want, dict):
        return found.keys() == want.keys() and all(_json_same(found[k], want[k]) for k in want)
    return type(found) is type(want) and found == want


def _look(check: _File) -> bool:
    data = _open_bounded(check.path, read=check.form != "file exists")
    if check.form == "file exists":
        return True
    if check.form == "file sha256":
        if hashlib.sha256(data).hexdigest() != check.want:
            raise ProbeMiss("the file has other bytes")
        return True
    if check.form == "file contains":
        if check.want not in data.decode("utf-8", "replace"):
            raise ProbeMiss("the text is not in the file")
        return True
    try:
        value = json.loads(data)
    except (ValueError, RecursionError):
        raise ProbeMiss("the file is not valid JSON") from None
    for part in check.key.split("."):
        if isinstance(value, dict) and part in value:
            value = value[part]
        elif isinstance(value, list) and part.isdecimal() and int(part) < len(value):
            value = value[int(part)]
        else:
            raise ProbeMiss("the file has no value under that key")
    try:
        same = _json_same(value, json.loads(check.want))
    except RecursionError:
        raise ProbeMiss("the value is nested too deeply to compare") from None
    if not same:
        raise ProbeMiss("the file has another value under that key")
    return True


def _canonical_file(ref: str) -> _File | None:
    match = _FORM.match(str(ref or ""))
    if match is None or match.group(1).lower() == "gate":
        return None
    try:
        parsed = _parse_file(match.group(1).lower(), match.group(2))
    except ProbeError:
        return None
    return parsed if parsed.text == ref and Path(parsed.path).is_absolute() else None


def file_probe(ref: str) -> Callable[[], Any] | None:
    """The probe for a canonical file check, or ``None`` when *ref* is not exactly one.

    Only the text :func:`bind_file` produced is accepted, so a card written by hand with a
    relative path or a loose spelling stays unprobed."""
    parsed = _canonical_file(ref)
    return None if parsed is None else lambda: asyncio.to_thread(_look, parsed)


def look(ref: str) -> bool:
    """Look at a canonical file check now. False when *ref* is not one; raises
    :class:`ProbeMiss` with the reason when it does not hold."""
    parsed = _canonical_file(ref)
    return parsed is not None and _look(parsed)


# ── gates ────────────────────────────────────────────────────────────────────

@dataclass(frozen=True)
class Gate:
    """One script the owner attached to a goal, as exact bytes.

    ``command`` holds the source itself, so editing or deleting the file under
    ``scripts/`` afterwards changes nothing. ``sha256`` is of the source inside the
    command, and :meth:`from_row` checks that the two agree."""

    check: str
    script: str
    cwd: str
    sha256: str
    command: str

    @property
    def text(self) -> str:
        return f"gate: {self.script}{_SEP}{self.cwd} = {self.sha256}"

    @property
    def source(self) -> str:
        return _argv_of(self.command)[3]

    @property
    def program(self) -> str:
        return _argv_of(self.command)[0]

    @property
    def args(self) -> dict[str, Any]:
        return {"target": "local-host", "command": self.command, "cwd": self.cwd,
                "timeout": GATE_TIMEOUT_SECONDS}

    def as_dict(self) -> dict[str, str]:
        return {"check": self.check, "script": self.script, "cwd": self.cwd,
                "sha256": self.sha256, "command": self.command}

    @classmethod
    def from_row(cls, row: Any) -> Gate:
        if not isinstance(row, Mapping) or any(
                not isinstance(row.get(key), str) or not row[key]
                for key in ("check", "script", "cwd", "sha256", "command")):
            raise ProbeError("invalid_gate")
        gate = cls(**{key: row[key] for key in ("check", "script", "cwd", "sha256", "command")})
        if hashlib.sha256(gate.source.encode("utf-8")).hexdigest() != gate.sha256:
            raise ProbeError("invalid_gate")
        return gate

    def label(self, attempt: int) -> str:
        """The ledger's name for this gate's run in one attempt."""
        return f"attempt {attempt}: gate {self.check} {self.script}"[:500]

    def task(self, attempt: int) -> dict[str, Any]:
        """What the governed intake is asked for. Always an ask, at the highest tier."""
        return {"agent": "jarvis", "kind": GATE_TASK_KIND,
                "title": f"Goal gate {self.script}, attempt {attempt}"[:200],
                "payload": {"tool": "terminal_run", "target": "terminal_run", "args": self.args},
                "risk_tier": 3, "autonomy_level": "ask"}


def _argv_of(command: str) -> list[str]:
    from agents.core.environments.execution import parse_argv

    argv, refusal = parse_argv(command, windows=os.name == "nt")
    if refusal or len(argv) != 4 or argv[1:3] != ["-I", "-c"]:
        raise ProbeError("invalid_gate")
    return argv


def terminal_ready() -> bool:
    """Whether this hub has the governed local terminal a gate runs on."""
    from agents.core.env_config import env_flag

    return all(env_flag(name) for name in (
        "JARVIS_TERMINAL_TARGETS", "JARVIS_TERMINAL_LOCAL_HOST", "JARVIS_ACTION_KERNEL"))


def bind_gate(line: str, check: str) -> Gate:
    """Read the owner's script once, now, and freeze it into a command."""
    from agents.core.environments.local_transport import default_roots

    from .jobs_scripts import snapshot_script
    from .jobs_workdir import validate_workdir

    match = _FORM.match(str(line or "").strip())
    if match is None or match.group(1).lower() != "gate":
        raise ProbeError("check_malformed")
    if not terminal_ready():
        raise ProbeError("gate_terminal_off")
    script, found, folder = (part.strip() for part in match.group(2).partition(_SEP))
    if not script or (found and not folder):
        raise ProbeError("check_malformed")
    try:
        cwd = validate_workdir(folder or str(Path(default_roots()[0]).expanduser().resolve()))
    except ValueError:
        raise ProbeError("gate_folder_refused") from None
    try:
        command = snapshot_script(script, cwd=cwd)["command"]
    except (ValueError, SyntaxError, OSError) as exc:
        raise ProbeError(f"gate_script_refused:{str(exc)[:200] or type(exc).__name__}") from None
    source = _argv_of(command)[3]
    return Gate(check=check, script=script, cwd=cwd, command=command,
                sha256=hashlib.sha256(source.encode("utf-8")).hexdigest())


def gate_verdict(gate: Gate, task: Any) -> tuple[bool, str, str]:
    """``(passed, why not, output tail)`` for one finished gate task.

    Passes only for a task that ran exactly the frozen command in the frozen folder and
    exited with 0. The tail is what the program printed, bounded: data, for the owner and
    the next attempt, never part of the reason."""
    payload = getattr(task, "payload", None)
    if (task is None or getattr(task, "kind", "") != GATE_TASK_KIND
            or not isinstance(payload, Mapping) or payload.get("tool") != "terminal_run"
            or payload.get("args") != gate.args):
        return False, "what ran is not the check you approved", ""
    result = task.result if isinstance(getattr(task, "result", None), Mapping) else {}
    run = result.get("result") if isinstance(result.get("result"), Mapping) else {}
    tail = "\n".join(str(run.get(key) or "").strip() for key in ("stdout", "stderr")).strip()[-1500:]
    status = str(getattr(getattr(task, "status", ""), "value", getattr(task, "status", "")))
    code = run.get("exit_code")
    if type(code) is int and code != 0 and run.get("reason") != "timeout":
        return False, f"the script exited with {code}", tail
    if run.get("reason") == "timeout":
        return False, f"the script did not finish in {GATE_TIMEOUT_SECONDS} seconds", tail
    if (status != "done" or result.get("status") != "ok" or result.get("tool") != "terminal_run"
            or run.get("ok") is not True or type(code) is not int):
        why = str(result.get("reason") or status or "unknown")
        return False, f"the script did not run ({why if _CODE.match(why) else 'failed'})", tail
    return True, "", tail


def criterion_text(text: str) -> str:
    """A criterion added mid-run (``/subgoal``), bound like a ``verify:`` line.

    A file check becomes its canonical text. A gate is refused: it is host execution, and
    only the goal card shows the owner its source. Anything else is kept as written."""
    form = form_of(text)
    if form == "gate":
        raise ProbeError("gate_on_the_card_only")
    return bind_file(text) if form else text


__all__ = [
    "GATE_KIND",
    "MAX_GATES",
    "PLAN_TASKS_COMPLETED",
    "Gate",
    "ProbeError",
    "ProbeMiss",
    "bind_file",
    "bind_gate",
    "criterion_text",
    "file_probe",
    "form_of",
    "gate_verdict",
    "look",
    "terminal_ready",
]
