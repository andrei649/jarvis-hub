"""goal_programs.py: a program that a goal starts and waits for (H464).

``run: <command> [:: <folder>] [:: <minutes> min]`` is a row of the plan. It becomes one ``terminal_run``
with ``background_minutes``: the owner reads the exact command on the goal's card and approves its start
once more when it is due, like any command. The program then belongs to the run:

* its pid is registered with the run (:meth:`RunBarriers.register_process`), so a run with nothing else to
  do is parked until it ends. A sweep of a parked run spends no step and asks no model;
* the row is done when the program ended by itself with exit code 0. Any other end is a row that failed,
  which the checks of the goal see, and which another attempt may work again;
* when the run is stopped or settled, the program is ended with everything it started, within a second;
* a hub that ended without stopping it ends it at its next start (``environments/processes.py``), and the
  barrier on its pid clears by itself.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from .goal_probes import ProbeError, terminal_ready

logger = logging.getLogger("jarvis.goal_programs")

#: The step kind of such a row is the kind of the task it queues, so the card shows it as what it is.
PROGRAM_KIND = "toolrpc.terminal_run"
DEFAULT_MINUTES = 60
_SEP = " :: "
_MINUTES = re.compile(r"([1-9][0-9]{0,3})\s*(?:min|minutes?|m)\Z", re.I)
_FLAT = ("command", "cwd", "background_minutes")


def bind(line: str) -> dict[str, Any]:
    """The command, the resolved folder and the minutes of a ``run:`` line. Raises :class:`ProbeError`."""
    from agents.core.environments.execution import parse_argv
    from agents.core.environments.local_transport import default_roots
    from agents.core.environments.processes import MAX_MINUTES
    from agents.core.environments.terminal_contract import hardline_match

    from .jobs_workdir import validate_workdir

    if not terminal_ready():
        raise ProbeError("program_terminal_off")
    command, *more = (part.strip() for part in str(line or "").split(_SEP))
    minutes = DEFAULT_MINUTES
    if more and (match := _MINUTES.fullmatch(more[-1])):
        minutes = int(match.group(1))
        more.pop()
    if len(more) > 1 or not command or (more and not more[0]) or not 1 <= minutes <= MAX_MINUTES:
        raise ProbeError("program_malformed")
    _argv, refused = parse_argv(command)
    if refused is not None:
        raise ProbeError("program_needs_a_shell" if refused == "shell_syntax_unsupported" else "program_malformed")
    if hardline_match(command) is not None:
        raise ProbeError("program_never_runs")
    try:
        cwd = validate_workdir(more[0] if more else str(Path(default_roots()[0]).expanduser().resolve()))
    except ValueError:
        raise ProbeError("program_folder_refused") from None
    return {"command": command, "cwd": cwd, "background_minutes": minutes}


def text(bound: Mapping[str, Any]) -> str:
    """What the card says the row does: exactly what the program is started with."""
    return f"run `{bound['command']}` in {bound['cwd']} for at most {bound['background_minutes']} minutes"


def is_program(task: Any) -> bool:
    return isinstance(task, Mapping) and task.get("kind") == PROGRAM_KIND and "command" in task


def honest(summary: str, task: Mapping[str, Any]) -> bool:
    """Whether the row's words are those of the program it starts: no card may say another one."""
    try:
        return summary == text(task) and type(task["background_minutes"]) is int
    except (KeyError, TypeError):
        return False


def queued(task: Mapping[str, Any]) -> dict[str, Any]:
    """The row's task as the governed intake takes it. The card holds it flat: a signed card's JSON
    may not be as deep as the payload is."""
    if not is_program(task):
        return dict(task)
    args = {"target": "local-host", **{key: task[key] for key in _FLAT}}
    return {**{key: value for key, value in task.items() if key not in _FLAT},
            "payload": {"tool": "terminal_run", "target": "terminal_run", "args": args},
            "risk_tier": 3, "autonomy_level": "ask"}


def state_of(processes: Any, task: Any) -> str:
    """``""`` when *task* started no program, else ``open`` while it runs, ``done`` or ``failed``."""
    result = task.result if isinstance(getattr(task, "result", None), Mapping) else {}
    run = result.get("result") if isinstance(result.get("result"), Mapping) else {}
    if not run.get("process_id"):
        return ""
    record = processes.of_task(task.id) if processes is not None else None
    if record is None:                          # its record is gone, so nothing shows that it went well
        return "failed"
    if record["status"] == "running":
        return "open"
    return "done" if record["status"] == "exited" and record["exit_code"] == 0 else "failed"


def probe(processes: Any) -> Any:
    """The pid probe of the barriers: a program this hub holds is running, also on a system that cannot tell
    its pid from a later one. Any other pid is asked of the system."""
    from .run_barriers import default_pid_probe

    if processes is None:
        return default_pid_probe
    return lambda barrier: "alive" if processes.holds(barrier.get("target")) else default_pid_probe(barrier)


def attach(processes: Any, ledger: Any, barriers: Any) -> None:
    """Let the runs own the programs their steps start: each is registered with its run as it starts, and
    ends with it."""

    def started(record: Mapping[str, Any]) -> None:
        run_id = ledger.run_of_task(record["task_id"])
        if run_id is not None:
            barriers.register_process(run_id, record["pid"], label=record["command"])

    def wanted(record: Mapping[str, Any]) -> bool:
        run_id = ledger.run_of_task(record["task_id"])
        run = ledger.get(run_id) if run_id is not None else None
        return run is None or not (run.terminal or run.status == "stopping")

    processes.on_start.append(started)
    processes.wanted = wanted


__all__ = ["DEFAULT_MINUTES", "PROGRAM_KIND", "attach", "bind", "honest", "is_program", "probe", "queued", "state_of", "text"]
