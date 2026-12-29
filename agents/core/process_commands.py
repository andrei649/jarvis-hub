"""process_commands.py: what a person and an agent do with a program that runs in the background (H302, H023).

``environments/processes.py`` keeps the programs. Here are the ``process`` tool of the agents, the
owner's ``/processes``, the question that starts one again, and the evidence a project's server leaves
for ``/verify start``. None of them starts a program: a start is a ``terminal_run`` with
``background_minutes``, and that is approved each time.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Callable, Mapping
from typing import Any

from . import session_processes
from .capability_manifests import RollbackContract
from .environments.processes import READ_BYTES, RUNNING, WAIT_SECONDS, Processes, ProcessRefused

logger = logging.getLogger("jarvis.process_commands")

TOOL_NAME = "process"
USAGE = ("Usage: /processes · /processes here · /processes show <id> · /processes stop <id> · /processes stop here · "
         "/processes restart <id>")
_ROWS = 20


def brief(record: Mapping) -> dict[str, Any]:
    """One program as a list or an agent sees it: no conversation, a credential in its command masked."""
    from .security.store_scrub import scrub_stored_text

    return {**{key: record[key] for key in ("id", "status", "why", "said", "agent", "task_id", "target", "cwd", "pid", "exit_code",
                                            "started_at", "ends_at", "ended_at", "minutes", "ready_port", "ready_path", "ready_at", "output_mb", "elsewhere",
                                            "unreachable", "left")},
            "command": scrub_stored_text(record["command"])}


async def start_again(orch: Any, record: Mapping) -> dict[str, Any]:
    """End it if it runs, and ask for the same command again. The new start waits for its own approval."""
    from .approval_outcomes import owners_own_request

    server = getattr(orch, "tool_rpc", None)
    if not callable(getattr(server, "handle", None)):
        raise ProcessRefused("terminal_unavailable", "The terminal is not available on this hub.")
    if record["status"] == RUNNING:
        record = await orch.processes.stop(record["id"], by="owner")
        if record["status"] == RUNNING:           # H588: two of them would run once the machine is back
            raise ProcessRefused("process_unreachable", f"It cannot be started again before it ended. {record['said']}")
    args = {"target": record["target"], "command": record["command"], "cwd": record["cwd"],
            "background_minutes": record["minutes"],
            **({"ready_port": record["ready_port"], "ready_path": record["ready_path"]} if record["ready_port"] else {}),
            **({"background_output_mb": record["output_mb"]} if record["output_mb"] else {})}
    with owners_own_request():
        answer = await server.handle({"tool": "terminal_run", "args": args}, actor=record["agent"] or "jarvis")
    answer = answer if isinstance(answer, dict) else {}
    if answer.get("reason") == "approval_required" and type(answer.get("task_id")) is int:
        # still of the conversation it was first asked for in, and still that project's app
        await asyncio.to_thread(orch.processes.asked_again, answer["task_id"], record)
        return {"task_id": answer["task_id"], "said": f"Request {answer['task_id']} waits in Approvals to start it again."}
    raise ProcessRefused(str(answer.get("reason") or "refused"),
                         str(answer.get("detail") or f"The new start was refused: {answer.get('reason') or 'no answer'}."))


# ── the agents' tool ─────────────────────────────────────────────────────────

def register_process_tool(server: Any, *, processes: Callable[[], Processes | None], usable: Callable[[], bool],
                          elsewhere: Callable[[Mapping], bool] = lambda _record: False) -> str:
    """Register ``process``. It reads, waits and stops; :func:`start_again` and any start are not in it. *elsewhere*
    says whether a program is another conversation's: an agent may read that one, but it does not end it (H241)."""

    def _guest() -> bool:
        from .session_access import guest_turn

        try:
            return guest_turn()
        except Exception:  # noqa: BLE001 - a turn that cannot be read is not the owner's
            return True

    def _visible() -> bool:
        return not _guest() and processes() is not None and usable()

    async def _handle(args: dict) -> dict:
        held = processes()
        if held is None or _guest():
            return {"ok": False, "reason": "process_unavailable"}
        action = args.get("action")
        try:
            if action == "list":
                rows = await asyncio.to_thread(held.list, limit=_ROWS)
                foreign = await asyncio.to_thread(lambda: [elsewhere(row) for row in rows])
                return {"ok": True, "processes": [{**brief(row), "this_conversation": bool(session_processes.session_of(row)) and not other}
                                                  for row, other in zip(rows, foreign, strict=True)]}
            if not args.get("id"):
                return {"ok": False, "reason": "process_id_missing", "detail": "Give the id terminal_run answered with, or list them."}
            if action == "stop":
                record = await asyncio.to_thread(held.get, args["id"])
                if await asyncio.to_thread(elsewhere, record):
                    raise ProcessRefused("process_elsewhere", "Another conversation started that program, so it is not ended from "
                                         f"this one. The owner can, with /processes stop {record['id']}.")
                await held.stop(record["id"], by="agent")
            elif action == "wait":
                await held.wait(args["id"], args.get("seconds", 30))
            found = await held.read(args["id"], args.get("after"))
        except ProcessRefused as refused:
            return {"ok": False, "reason": refused.reason, "detail": str(refused)}
        from .security.log_redaction import SecretRedactionFilter

        output = found["output"]
        return {"ok": True, **brief(found), "output": {**output, "text": SecretRedactionFilter().redact_text(output["text"])}}

    server.register_tool(
        TOOL_NAME, _handle, gated=False,
        description=("Look after a program that terminal_run left running in the background (background_minutes): list them, "
                     "read what one printed, wait until it ends or answers on its port, or stop it with all it started. "
                     "A program that another conversation started cannot be stopped from here. "
                     "Read with after=next from the last answer to get only what is new. One on an SSH target goes on while "
                     "this hub is off or its machine does not answer; unreachable says so, and then nothing is known of it. "
                     "To start one again, ask terminal_run for the same command."),
        input_schema={
            "type": "object",
            "properties": {
                "action": {"type": "string", "enum": ["list", "read", "wait", "stop"]},
                "id": {"type": "string", "maxLength": 24, "description": "proc_…; not needed for list."},
                "after": {"type": "integer", "minimum": 0, "description": "Read what follows this place. Without it, the end."},
                "seconds": {"type": "integer", "minimum": 1, "maximum": WAIT_SECONDS,
                            "description": "How long wait waits at most (30 when absent)."},
            },
            "required": ["action"],
            "additionalProperties": False,
        },
        capability_id="tool:process", risk="reversible",
        rollback=RollbackContract(mode="compensate", description="A stopped program is started again with terminal_run, once approved."),
        untrusted_output=True,        # what a program prints can come from anywhere
        parallel_safe=False, visible=_visible,
    )
    return TOOL_NAME


# ── the owner's command ──────────────────────────────────────────────────────

def line(record: Mapping) -> str:
    from .commands import note_outside_words

    note_outside_words()               # H443: a command that a model or a project's file wrote
    shown = brief(record)
    return f"{shown['id']} · {' '.join(shown['command'].split())[:120]} · {shown['said']}"


async def processes_command(ctx: Any) -> str:
    held: Processes | None = getattr(ctx.orch, "processes", None)
    if held is None:
        return "Background programs are not available on this hub."
    words = (ctx.args or "").split()
    action = words[0].lower() if words else "list"
    try:
        if action == "list" and len(words) <= 1:
            rows = await asyncio.to_thread(held.list, limit=_ROWS)
            if not rows:
                return "No program runs in the background. An approved command starts one when its request says for how long."
            return "\n".join([*(line(row) for row in rows), "", USAGE])
        session = str(getattr(ctx.orch, "session_id", None) or "")
        if action == "here" and len(words) == 1:
            rows = await session_processes.owned(ctx.orch, held, session, limit=_ROWS)
            return "\n".join([*(line(row) for row in rows), "", USAGE]) if rows else f"No program was started from this conversation. {USAGE}"
        if action not in ("show", "stop", "restart") or len(words) != 2:
            return USAGE
        if action == "stop" and words[1].lower() == "here":
            rows = await session_processes.owned(ctx.orch, held, session, running=True)
            if not rows:
                return "No program of this conversation runs."
            return "\n".join(line(row) for row in await asyncio.gather(*(held.stop(row["id"], by="owner") for row in rows)))
        if action == "stop":
            return line(await held.stop(words[1], by="owner"))
        if action == "restart":
            return (await start_again(ctx.orch, await asyncio.to_thread(held.get, words[1])))["said"]
        found = await held.read(words[1], None, 3000)
        from .commands import note_outside_words

        note_outside_words()
        return f"{line(found)}\n\n{found['output']['text'].rstrip() or '(it printed nothing yet)'}"
    except ProcessRefused as refused:
        return str(refused)


# ── the project's server, as evidence (/verify start) ────────────────────────

def note_server(orch: Any, record: Mapping) -> None:
    """A program that serves (``ready_port``) answered, or ended before it did: evidence that the project
    starts, or that it does not, when it was started as the app of its project."""
    if not record["ready_port"] or (record["status"] != RUNNING and record["ready_at"]):
        return                                          # it answered once, and that is recorded
    if record["status"] != RUNNING and record["why"] in ("owner", "agent", "estop", "hub_stop", "hub_lost"):
        return                                          # it was ended, which says nothing about the project

    async def note() -> None:
        from .verify import evidence

        try:
            tail = await asyncio.to_thread(orch.processes.log(record).read, None, 2000)
            await asyncio.to_thread(evidence.record_start, record, tail["text"], audit=getattr(orch, "intent_log", None),
                                    now=time.time())
        except Exception:
            logger.warning("the start of a project was not recorded as evidence", exc_info=True)

    _keep(asyncio.ensure_future(note()))


def note_check(orch: Any, record: Mapping) -> None:
    """A check that ran in the background ended: evidence like one that ran in the turn. One that was
    ended from outside proves nothing, and that is recorded too; a time limit is a failure of the check."""
    if record["ready_port"] or not record["cwd"] or record["elsewhere"]:
        return                                          # another machine's folder is no project of this one

    async def note() -> None:
        from .security.log_redaction import SecretRedactionFilter
        from .verify import evidence

        result = {"exit_code": record["exit_code"]}
        if record["why"] == "time_limit":
            result.update(exit_code=evidence.NO_EXIT_CODE, reason="timeout")
        elif record["why"]:
            result["reason"] = "stopped"
        try:
            tail = await asyncio.to_thread(orch.processes.log(record).read, None, 2000)
            result["stdout"] = SecretRedactionFilter().redact_text(tail["text"])
            await asyncio.to_thread(evidence.record_terminal, record["task_id"],
                                    {"command": record["command"], "cwd": record["cwd"]}, result,
                                    audit=getattr(orch, "intent_log", None), now=time.time())
        except Exception:
            logger.warning("a check that ran in the background was not recorded as evidence", exc_info=True)

    _keep(asyncio.ensure_future(note()))


_noting: set[asyncio.Future] = set()


def _keep(work: asyncio.Future) -> None:
    _noting.add(work)
    work.add_done_callback(_noting.discard)


__all__ = ["READ_BYTES", "TOOL_NAME", "USAGE", "brief", "line", "note_check", "note_server", "processes_command", "register_process_tool",
           "start_again"]
