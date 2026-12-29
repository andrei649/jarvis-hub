"""Run a project's verify recipe — only through Nerva's governed terminal path.

Hermes's ``agent/verify/runner.py`` spawns the phases itself and boots the app in a
process group of its own. That file is not adopted. Here a phase is one or more
``terminal_run`` calls sent through the tool front door (``ToolRPCServer.handle``), the
same door the model's own commands use, so every one of them:

* is refused in **plan mode** before its approval card exists (the front door's
  plan-mode floor: a verification run executes the project's code, so it is not a read);
* becomes an **approval card** (``toolrpc.terminal_run``, ask tier) unless the owner's
  smart approvals or a standing consent approve that exact command — the approval mode
  (``auto | ask | off``) and the sealed-receipt rule apply unchanged;
* crosses the **target policy plane**, the **hardline denylist**, the ``terminal.exec``
  contract and the **Action Kernel** when it runs (``environments/execution.py``);
* is recorded in the **evidence ledger** when it finishes, by the coordinator hook, whether
  it ran now or later from the approval queue.

What this module adds is order and refusals before anything is queued: the e-stop
(nothing is queued while it is engaged), plan mode, a command that needs a shell (the
governed transports run a plain argv only), and the phase order — a phase runs only when
the one before it passed in this call. A phase that waits for an approval stops the run;
once approved it runs from the queue and its result lands in the ledger, and
``/verify run`` again continues.

The ``start`` command (Hermes's fourth phase, H023) is :func:`boot`: a ``terminal_run`` that stays in
the background (``environments/processes.py``), approved like the others. The hub polls the port and
the readiness path of the recipe, records in the ledger that the app answered or ended before it did,
and ``/verify stop`` ends it with everything it started. The start keeps the project it is for
(``Processes.asked_in``), so the app is still found when the recipe has changed. ``/verify run`` never
starts it.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

logger = logging.getLogger("jarvis.verify.runner")

PHASES = ("bootstrap", "build", "test")
DEFAULT_PHASES = ("build", "test")
DEFAULT_TIMEOUT = 600


@dataclass(frozen=True)
class Step:
    phase: str
    command: str
    refused: str = ""       # why this command cannot go through the governed path


@dataclass
class RunReport:
    root: str
    status: str             # passed | failed | waiting | refused | nothing
    reason: str = ""
    steps: list[dict[str, Any]] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {"root": self.root, "status": self.status, "reason": self.reason, "steps": list(self.steps)}


def plan(recipe, phases: tuple[str, ...] = DEFAULT_PHASES) -> list[Step]:
    """The steps for *phases* of *recipe*, in phase order; a command that needs a shell
    is marked refused (it would be refused by the transport anyway)."""
    from agents.core.environments.execution import parse_argv

    steps: list[Step] = []
    for phase in PHASES:
        if phase not in phases or recipe is None:
            continue
        for command in getattr(recipe, phase, []) or []:
            _argv, problem = parse_argv(command, windows=False)
            steps.append(Step(phase, command, problem or ""))
    return steps


def preflight(session: str | None) -> str:
    """Why nothing may be queued now ('' when it may)."""
    from agents.core import estop
    from agents.core.kernel import plan_mode

    if estop.is_engaged():
        return "the emergency stop is engaged; nothing is queued until /resume"
    try:
        if session and plan_mode.default_store().is_active(session):
            return "this conversation is in plan mode; a verification run executes the project's code, so it waits for /plan off"
    except Exception:  # noqa: BLE001 — an unreadable plan-mode state holds everything
        return "plan mode cannot be read; nothing is queued"
    return ""


def place(target: str | None = None) -> tuple[str, str]:
    """``(the target the project's commands go to, why they cannot)``: the owner's choice (H219) unless *target*
    names one. A project is a folder of this computer, so a container or another machine does not have it, and
    the commands do not run here instead."""
    from agents.core.environments.target_config import chosen_target, on_this_computer

    try:
        name = target or chosen_target()
        return name, "" if on_this_computer(name) else (
            f"commands go to {name}, which does not have this project's folder; choose a target on this computer "
            "under Build → Execution targets to check it")
    except Exception:
        logger.warning("the saved execution targets cannot be used", exc_info=True)
        return "", "where commands run could not be read from the settings"


BOOT_MINUTES = 60


async def boot(tool_rpc, *, root: Path, recipe, session: str | None, target: str | None = None,
               minutes: int = BOOT_MINUTES, actor: str | None = None) -> dict[str, Any]:
    """Ask for the recipe's start command in the background. ``{"status", "reason", "task_id"?}``."""
    from agents.core.environments.execution import parse_argv
    from agents.core.llm.request_context import session_scope

    from ..approval_outcomes import owners_own_request
    from . import evidence

    if recipe is None or not recipe.start:
        return {"status": "nothing", "reason": "the recipe has no start command"}
    _argv, problem = parse_argv(recipe.start, windows=False)
    blocked = (f"{recipe.start!r} needs a shell ({problem}); the governed path runs a plain command only" if problem
               else preflight(session))
    target, elsewhere = place(target)
    blocked = blocked or elsewhere
    if blocked:
        return {"status": "refused", "reason": blocked}
    if tool_rpc is None or not callable(getattr(tool_rpc, "handle", None)):
        return {"status": "refused", "reason": "the tool server is not running"}
    args = {"target": target, "command": recipe.start, "cwd": str(root), "background_minutes": int(minutes)}
    if recipe.port:
        args.update(ready_port=recipe.port, ready_path=recipe.readiness_path or "/")
    with session_scope(session or None), owners_own_request():
        answer = await tool_rpc.handle({"tool": "terminal_run", "args": args}, actor=actor)
    answer = answer if isinstance(answer, dict) else {}
    task_id = answer.get("task_id")
    if isinstance(task_id, int):
        evidence.note_task(task_id, session or "")
    if answer.get("reason") == "approval_required":
        return {"status": "waiting", "task_id": task_id,
                "reason": f"{recipe.start!r} waits for your approval (task {task_id}); once approved it runs for at most "
                          f"{minutes} minutes"}
    detail = answer.get("detail")
    return {"status": "refused", "reason": f"{recipe.start!r} was refused: {answer.get('reason') or 'no answer'}"
                                           + (f" ({detail})" if detail else "")}


async def run(tool_rpc, *, root: Path, recipe, session: str | None, phases: tuple[str, ...] = DEFAULT_PHASES,
              target: str | None = None, timeout: int = DEFAULT_TIMEOUT, actor: str | None = None,
              resume: bool = True) -> RunReport:
    """Send the recipe's *phases* through ``terminal_run`` one command at a time. With
    *resume*, a build or test command the ledger shows passing since the project's last
    edit is not queued again."""
    from agents.core.llm.request_context import session_scope

    from ..approval_outcomes import owners_own_request
    from . import evidence

    report = RunReport(root=str(root), status="nothing")
    steps = plan(recipe, phases)
    if not steps:
        report.reason = "the recipe has no command for " + ", ".join(phases)
        return report
    target, elsewhere = place(target)
    blocked = preflight(session) or elsewhere
    if blocked:
        report.status, report.reason = "refused", blocked
        return report
    if tool_rpc is None or not callable(getattr(tool_rpc, "handle", None)):
        report.status, report.reason = "refused", "the tool server is not running"
        return report
    for step in steps:
        entry: dict[str, Any] = {"phase": step.phase, "command": step.command}
        report.steps.append(entry)
        if step.refused:
            entry["result"] = "refused"
            entry["reason"] = step.refused
            report.status = "refused"
            report.reason = f"{step.command!r} needs a shell ({step.refused}); the governed path runs a plain command only"
            return report
        if resume and step.phase != "bootstrap" and evidence.passed_since_edit(str(root), step.command):
            entry["result"] = "passed"
            entry["reason"] = "already passed since the last edit (ledger)"
            continue
        blocked = preflight(session)     # the e-stop or plan mode may arrive between steps
        if blocked:
            entry["result"] = "refused"
            report.status, report.reason = "refused", blocked
            return report
        args = {"target": target, "command": step.command, "cwd": str(root), "timeout": int(timeout)}
        with session_scope(session or None), owners_own_request():
            answer = await tool_rpc.handle({"tool": "terminal_run", "args": args}, actor=actor)
        task_id = answer.get("task_id") if isinstance(answer, dict) else None
        if isinstance(task_id, int):
            evidence.note_task(task_id, session or "")
        reason = answer.get("reason") if isinstance(answer, dict) else "no_answer"
        if isinstance(answer, dict) and answer.get("reason") == "approval_required":
            entry["result"] = "waiting"
            entry["task_id"] = task_id
            report.status = "waiting"
            report.reason = (f"{step.command!r} waits for your approval (task {task_id}); once it has run, "
                             "/verify run continues with the next phase")
            return report
        result = answer.get("result") if isinstance(answer, dict) and isinstance(answer.get("result"), dict) else answer
        exit_code = result.get("exit_code") if isinstance(result, dict) else None
        if not isinstance(exit_code, int) and isinstance(task_id, int):
            # Run inside the call (a smart approval or a standing consent) but answered
            # without the transport's result (a failing command): the ledger has it.
            row = evidence.for_task(task_id)
            exit_code = row["exit_code"] if row is not None and row["status"] != "error" else None
        if isinstance(exit_code, int) and not isinstance(exit_code, bool):
            entry["exit_code"] = exit_code
            entry["result"] = "passed" if exit_code == 0 else "failed"
            if exit_code != 0:
                report.status, report.reason = "failed", f"{step.command!r} exited with {exit_code}"
                return report
            continue
        entry["result"] = "refused"
        entry["reason"] = str(reason or "refused")
        report.status = "refused"
        detail = answer.get("detail") if isinstance(answer, dict) else ""
        report.reason = f"{step.command!r} was refused: {reason}" + (f" ({detail})" if detail else "")
        return report
    report.status = "passed"
    return report


__all__ = ["BOOT_MINUTES", "DEFAULT_PHASES", "PHASES", "RunReport", "Step", "boot", "plan", "preflight",
           "run"]
