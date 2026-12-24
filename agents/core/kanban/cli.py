"""Authenticated Nerva entry point for the pinned Hermes Kanban command tree."""

from __future__ import annotations

import argparse
import asyncio
import sqlite3
import sys
from pathlib import Path

from agents.core.paths import data_path

from . import diagnostic_actions, dispatcher, judge, notifier
from .cli_parser import build_parser
from .cli_upstream import boards, handlers, ops
from .cli_upstream.board_selection import selected_board
from .cli_upstream.output import _err
from .cli_upstream.sink import capture, emit
from .context import KanbanContext, current_context, kanban_scope, scope_is_bound
from .runtime import _DELEGATED
from .task_creation import refuse_unfit_model
from .upstream import kanban_db as kb
from .upstream.compat import require_scoped_path, resolve_board_workdir


class _Usage(Exception):
    pass


class _Exit(Exception):
    def __init__(self, code):
        self.code = code


class _Parser(argparse.ArgumentParser):
    def error(self, message):
        raise _Usage(message)

    def exit(self, status=0, message=None):
        if message:
            emit(message, end="")
        raise _Exit(status)

    def _print_message(self, message, file=None):
        if message:
            emit(message, end="", file=file)


def _result(code: int, out: str, err: str = "", reason: str | None = None):
    output = "\n".join(part for part in (out.rstrip(), err.rstrip()) if part)
    answer = {"ok": code == 0, "exit_code": code, "output": output}
    if reason:
        answer["reason"] = reason
    return answer


def _refused(reason: str, detail: str | None = None, code: int = 1):
    return _result(code, "", detail or f"kanban: {reason}", reason)


def _owner(principal) -> bool:
    channel = str(getattr(principal, "channel", "") or "").strip().lower()
    return bool(getattr(principal, "admin", False)) and channel not in {"", "internal", "system"}


_UNBOUND = frozenset({
    "swarm", "claim", "gc", "specify", "decompose", "heartbeat",
})
#: These would run until stopped, and a command here answers once. What does their work instead.
_ENDLESS = {
    "tail": "`nerva kanban show <task>` prints what happened to a card, `nerva kanban runs <task>` its attempts",
    "watch": "the board page updates itself; `nerva kanban list` and `nerva kanban show <task>` read it here",
    "daemon": "the hub looks after every board by itself; `nerva kanban dispatch` proposes work now",
}
_UNBOUND_BOARD = frozenset({"delete"})


def _parse(argv):
    root = _Parser(prog="nerva", add_help=False)
    build_parser(root.add_subparsers(dest="_root", parser_class=_Parser))
    try:
        return root.parse_args(["kanban", *argv]), None
    except _Exit as exc:
        return None, exc.code
    except _Usage as exc:
        return str(exc), 2


def _preflight(args, context):
    action = args.kanban_action
    if action in _ENDLESS:
        return f"kanban {action}: not here, it would not end. Instead: {_ENDLESS[action]}"
    if action in _UNBOUND:
        return f"kanban {action}: Nerva effect adapter is not bound"
    if (action == "dispatch" and args.failure_limit is not None
            and not 1 <= args.failure_limit <= dispatcher.MAX_FAILURE_LIMIT):
        return f"kanban dispatch: --failure-limit takes 1 to {dispatcher.MAX_FAILURE_LIMIT}"
    if action == "boards":
        sub = args.boards_action or "list"
        if sub in _UNBOUND_BOARD:
            return f"kanban boards {sub}: Nerva board/file adapter is not bound"
        if sub in {"rm", "remove"} and args.delete:
            return "kanban boards rm --delete: permanent deletion adapter is not bound"
        if sub in {"create", "new"} and args.default_workdir:
            args.default_workdir = resolve_board_workdir(args.default_workdir)
        if sub == "set-default-workdir" and args.path and str(args.path).strip():
            args.path = resolve_board_workdir(args.path)
    if action == "create":
        if args.body_file is not None:
            if args.body_file == "-":
                return "kanban create: stdin body adapter is not bound"
            require_scoped_path(Path(args.body_file))
        judge.check_turns(args.goal_mode, args.goal_max_turns)
        if args.skills:
            return "kanban create: worker skill injection adapter is not bound"
        if args.completion_contract not in (None, "local-only"):
            return "kanban create: GitHub/PR completion contract adapter is not bound"
    if action == "attach":
        require_scoped_path(Path(args.path))
    if action == "attach-rm":
        with kb.connect_closing() as conn:
            attachment = kb.get_attachment(conn, args.attachment_id)
        if attachment is not None:
            stored = Path(attachment.stored_path).resolve()
            if not stored.is_relative_to(kb.attachments_root().resolve()):
                return "kanban attach-rm: stored attachment path escapes this board"
    if action == "archive" and getattr(args, "purge_ids", None):
        return "kanban archive --rm: attachment deletion adapter is not bound"
    if action == "request-review" and args.reason and not args.force:
        return "kanban request-review: --reason belongs to --force; what was done goes in --summary"
    targets = []
    if action in {"complete", "archive", "unblock", "reopen-review"}:
        targets = list(getattr(args, "task_ids", ()) or ())
    elif action in {"block", "schedule", "promote"}:
        targets = [args.task_id, *(getattr(args, "ids", None) or ())]
    elif action == "link":
        targets = [args.child_id]
    elif action in {"edit", "assign", "set-model", "reassign", "request-review", "request-changes"}:
        targets = [args.task_id]
    forced = action == "request-review" and args.force
    if targets and not forced and not (action == "reassign" and args.reclaim):
        with kb.connect_closing() as conn:
            for tid in targets:
                task = kb.get_task(conn, tid)
                if task is not None and (task.claim_lock or task.worker_pid):
                    return f"kanban {action}: {_worker_on(action, tid)}"
    if action in {"complete", "request-review"}:
        if action == "complete" and args.force:
            return ("kanban complete --force: not here. `nerva kanban request-review <task> --force --reason ...` takes "
                    "the card from its worker, then complete it")
        raw_metadata = getattr(args, "metadata", None)
        if raw_metadata:
            try:
                metadata = __import__("json").loads(raw_metadata)
            except (TypeError, ValueError):
                metadata = None  # The donor command reports the usage error.
            if isinstance(metadata, dict) and metadata.get("artifacts"):
                return f"kanban {action}: workspace artifact adapter is not bound"
        with kb.connect_closing() as conn:
            tids = args.task_ids if action == "complete" else [args.task_id]
            for tid in tids:
                task = kb.get_task(conn, tid)
                if task is None:
                    continue
                if getattr(args, "accept", False) and not task.goal_mode:
                    return f"kanban complete --accept: {tid} has no judge, so there is nothing to accept. Leave --accept out"
                if task.completion_contract not in (None, "local-only"):
                    return f"kanban {action}: GitHub/PR acceptance adapter is not bound"
    return None


def _worker_on(action, tid) -> str:
    """Why *action* does not touch a card that a worker holds, and the way there."""
    if action == "request-review":
        return (f"a worker is on {tid}. Wait for it to hand the card in, or take the card from it now with "
                f"`nerva kanban request-review {tid} --force --reason '...'`")
    if action in {"request-changes", "reopen-review"}:
        return (f"a worker is on {tid}. Wait for it to finish, or take the card back with `nerva kanban reclaim {tid}`, "
                f"then `nerva kanban unblock {tid}`: a review goes on as a review, and then you can send it back")
    return f"a worker is on {tid}. Take the card back first with `nerva kanban reclaim {tid}`, or wait for it to finish"


def _controller(orch):
    autonomy = getattr(orch, "_autonomy", None)
    return autonomy.kanban_dispatcher() if autonomy else None


async def _force_review(orch, args, board) -> int | None:
    """``request-review --force`` on a card that a worker holds; None when there is nobody to force."""
    if not (args.reason or "").strip():
        emit("kanban request-review: --force needs --reason, which the task's history keeps", file=sys.stderr)
        return 2
    with kb.connect_closing() as conn:
        task = kb.get_task(conn, args.task_id)
    if task is None or task.status != "running" or task.current_run_id is None:
        args.force = False                                  # an ordinary hand-in, also when a worker comes first
        return None
    metadata, code = handlers._parse_metadata_flag(args.metadata)
    if code:
        return code
    controller, run_id = _controller(orch), task.current_run_id
    result = (await controller.force_review(
        task.id, dispatcher.ReviewHandoff(args.summary, metadata, args.reviewer), reason=args.reason, board=board,
        expected_run_id=run_id) if controller is not None else {"ok": False, "reason": "governed_worker_unavailable"})
    if not result["ok"]:
        return _err(f"kanban request-review: {dispatcher.recovery_refusal(result)}")
    emit(f"Moved {task.id} to review and ended run #{run_id}, " + (
        "whose worker was at work" if result["status"] == "stopped" else dispatcher.released_because(result))
        + ". What it already did is not undone.")
    return 0


async def _withdraw(orch, action, args, board) -> None:
    """Take back the questions to the owner that this command answered in another way."""
    controller = _controller(orch)
    if controller is None or action not in {
            "request-review", "request-changes", "reopen-review", "complete", "assign", "reassign"}:
        return
    for tid in getattr(args, "task_ids", None) or [args.task_id]:
        await asyncio.to_thread(controller.withdraw_proposals, tid, board=board)


async def _hand_in(orch, args, handler) -> int:
    """``complete`` and ``request-review``, card by card: a goal card goes through its judge."""
    ids = list(dict.fromkeys(args.task_ids)) if args.kanban_action == "complete" else [args.task_id]
    if len(ids) > 1 and (args.summary or args.metadata):
        return int(handler(args) or 0)                       # the donor's refusal: these belong to one card
    failed = 0

    def record_on(write):
        with kb.connect_closing() as conn:
            return write(conn)

    for tid in ids:
        one = argparse.Namespace(**vars(args))
        if args.kanban_action == "complete":
            one.task_ids = [tid]
            if args.accept:
                one._nerva_goal = judge.accepts()
                if not (args.summary or args.result):
                    with kb.connect_closing() as conn:
                        one.summary = (judge.last_verdict(conn, tid) or {}).get("hand_off")

        def act(goal, one=one):
            if goal is not None:
                one._nerva_goal = goal
            return int(handler(one) or 0)

        try:
            failed |= await judge.hand_in(getattr(orch, "llm_router", None), act, record_on)
        except judge.NotDone as exc:
            failed |= _err(f"kanban {args.kanban_action}: {tid}: {exc}")
            emit(f"`nerva kanban complete {tid} --accept` accepts it without the judge.", file=sys.stderr)
    return failed


async def _take_back(orch, args, board) -> tuple[int, bool]:
    """``reclaim``, and the first half of ``reassign --reclaim``: the exit code, and whether a
    worker had to let go."""
    action, run_id = args.kanban_action, getattr(args, "run_id", None)
    with kb.connect_closing() as conn:
        task = kb.get_task(conn, args.task_id)
    if task is None:
        return _err(f"kanban {action}: no such task: {args.task_id}"), False
    if run_id is None:
        if task.status != "running" or task.current_run_id is None:
            return (0 if action == "reassign" else _err(f"kanban reclaim: no worker is on {task.id}")), False
        run_id = task.current_run_id
    controller = _controller(orch)
    result = (await controller.recover_interrupted(task.id, board=board, expected_run_id=run_id,
                                                   reason=args.reason, stop_active=True)
              if controller is not None else {"ok": False, "reason": "governed_worker_unavailable"})
    if not result["ok"]:
        return _err(f"kanban {action}: {dispatcher.recovery_refusal(result)}"), False
    said = {
        "stopped": f"Stopped run #{run_id} of {task.id}. The card is blocked; `nerva kanban unblock {task.id}` lets it go on.",
        "recovered": f"Released {task.id} from run #{run_id}, {dispatcher.released_because(result)}. Check what it left, then "
                     f"`nerva kanban unblock {task.id}` lets the card go on.",
        "already_recovered": f"Run #{run_id} of {task.id} was taken back before; nothing changed.",
        "board_effect_preserved": f"Run #{run_id} of {task.id} had already recorded its outcome; that is kept.",
    }[result["status"]]
    emit(said)
    return 0, True


async def execute_command(orch, argv, principal, session_id=None, profile="owner", *, owner_command=None):
    """Run one parsed command against a trusted, scoped Nerva board.

    Profile and session identity are supplied by the authenticated Nerva caller;
    parser flags cannot alter either. Worker/delegated contexts cannot become owner.
    """
    if not isinstance(argv, (list, tuple)) or any(not isinstance(v, str) for v in argv):
        return _refused("invalid_argv", code=2)
    try:
        lengths = [len(v.encode("utf-8")) for v in argv]
    except UnicodeError:
        return _refused("invalid_argv", code=2)
    if len(argv) > 128 or any(size > 8192 for size in lengths) or sum(lengths) > 65536:
        return _refused("argv_too_large", code=2)
    if not isinstance(profile, str) or not profile.strip() or (session_id is not None and not isinstance(session_id, str)):
        return _refused("invalid_identity", code=2)
    if not _owner(principal):
        return _refused("owner_required")
    if _DELEGATED.get():
        return _refused("delegated_scope")
    try:
        enabled = orch.get_setting("llm.kanban", False) is True
    except Exception:
        enabled = False
    if not enabled:
        return _refused("board_disabled")
    inherited = current_context()
    if scope_is_bound() and inherited is None:
        return _refused("expired_scope")
    if inherited and (inherited.delegated or inherited.task_id is not None or inherited.run_id is not None or not inherited.can_mutate
                      or inherited.profile != profile):
        return _refused("worker_scope")
    with capture() as (out, err):
        parsed, early = _parse(argv)
        if early is not None:
            if isinstance(parsed, str):
                emit(f"kanban: {parsed}", file=__import__("sys").stderr)
            return _result(early, out.getvalue(), err.getvalue(), "usage" if early else None)
        args = parsed
        action = args.kanban_action
        if not action:
            emit(args._kanban_parser.format_help(), end="")
            return _result(0, out.getvalue(), err.getvalue())
        base = inherited or KanbanContext(data_path("kanban"), profile, can_mutate=True, session_id=session_id)
        if inherited:
            board = inherited.board
        else:
            with kanban_scope(base):
                board = selected_board(base.home)
        if action != "boards" and args.board:
            try:
                board = kb._require_slug(args.board)
            except ValueError as exc:
                return _refused("invalid_board", f"kanban: {exc}", 2)
        context = KanbanContext(base.home, base.profile, board=board, session_id=base.session_id or session_id,
                                can_mutate=True)
        with kanban_scope(context):
            try:
                if action != "boards" and board != "default" and not kb.board_exists(board):
                    return _refused("unknown_board", f"kanban: board {board!r} does not exist")
                rejection = _preflight(args, context)
                if rejection:
                    return _refused("adapter_unbound", rejection)
                if action in {"create", "set-model"}:
                    pin = ((args.model_override, args.provider_override) if action == "create"
                           else (args.model, args.provider))
                    try:
                        await asyncio.to_thread(refuse_unfit_model, *pin)
                    except ValueError as exc:
                        return _refused("local_model_unsafe", f"kanban {action}: {exc}")
                args._nerva_config = diagnostic_actions.rule_config(orch)
                args._nerva_profiles = tuple(
                    name for name in (getattr(orch, "agents", {}) or {})
                    if isinstance(name, str) and name
                )
                if action == "reclaim" or (action == "reassign" and args.reclaim):
                    kb.init_db()
                    code, took = await _take_back(orch, args, board)
                    if code == 0 and action == "reassign":
                        args.reclaim = False                    # done, with its fence; the rest is a plain reassign
                        code = int(handlers._HANDLERS[action](args) or 0)
                        await _withdraw(orch, action, args, board)
                    return _result(code, out.getvalue(), err.getvalue(), "command_failed" if code else None)
                if action == "dispatch":
                    limit = 4 if args.max is None else args.max
                    if args.dry_run:
                        kb.init_db()
                        with kb.connect_closing() as conn:
                            preview = dispatcher.preview_board(conn, board=board, limit=limit, orch=orch)
                        if args.json:
                            emit(__import__("json").dumps(preview, ensure_ascii=False, indent=2))
                        else:
                            would = preview.get("would_queue") or []
                            skipped = preview.get("skipped") or []
                            emit(
                                f"Dispatch dry-run on board {board!r}: "
                                f"{len(would)} would queue, {len(skipped)} skipped "
                                f"(max_workers={preview.get('max_workers')}, "
                                f"per_agent={preview.get('max_workers_per_agent')})"
                                + ("; the board is paused" if preview["dispatch_paused"] else "")
                            )
                            for item in would:
                                emit(f"  would queue {item.get('id')}: @{item.get('assignee')} ({item.get('title')})")
                            for item in skipped:
                                emit(f"  skip {item.get('id')}: {item.get('reason')} ({item.get('title')})")
                        return _result(0, out.getvalue(), err.getvalue())
                    autonomy = getattr(orch, "_autonomy", None)
                    controller = autonomy.kanban_dispatcher() if autonomy else None
                    if controller is None:
                        return _refused("governed_worker_unavailable")
                    if owner_command is not None:
                        if owner_command.orch is not orch or owner_command.principal is not principal:
                            return _refused("owner_required")
                        answer = await controller.request_owner_command(owner_command, board=board, limit=limit,
                                                                         failure_limit=args.failure_limit)
                    else:
                        answer = await controller.request(principal, board=board, limit=limit,
                                                           failure_limit=args.failure_limit)
                    if args.json:
                        emit(__import__("json").dumps(answer, ensure_ascii=False, indent=2))
                    elif answer.get("ok") is True:
                        emit(f"Dispatch {answer.get('status', 'queued')}: {len(answer.get('queued') or [])} queued")
                        for item in answer.get("queued") or []:
                            emit(f"  {item.get('task_id')}: {item.get('status')} ({item.get('queue_id')})")
                        for item in answer.get("reclaimed") or []:
                            emit(f"  {item['task_id']}: released from run #{item['run_id']}, "
                                 f"{dispatcher.released_because(item)}; "
                                 "it waits for you")
                    elif answer.get("reason") == dispatcher.BOARD_PAUSED:
                        emit(f"kanban dispatch: board {board!r} is paused, so nothing was proposed. "
                             f"`nerva kanban boards resume {board}` lets it go on")
                    else:
                        emit(f"kanban dispatch: {answer.get('reason') or 'refused'}")
                    return _result(0 if answer.get("ok") is True else 1, out.getvalue(), err.getvalue(),
                                   None if answer.get("ok") else str(answer.get("reason") or "dispatch_refused"))
                if action == "init":
                    path = kb.init_db()
                    emit(f"Kanban DB initialized at {path}")
                    return _result(0, out.getvalue(), err.getvalue())
                if action == "repair":
                    code = ops._cmd_repair(args)
                    return _result(code, out.getvalue(), err.getvalue(), "repair_failed" if code else None)
                if action == "boards":
                    code = boards._dispatch_boards(args)
                else:
                    kb.init_db()
                    handler = handlers._HANDLERS.get(action)
                    if handler is None:
                        return _refused("unknown_action", code=2)
                    forced = await _force_review(orch, args, board) if action == "request-review" and args.force else None
                    if forced is not None:
                        code = forced
                    elif action in {"complete", "request-review"}:
                        code = await _hand_in(orch, args, handler)
                    elif action.startswith("notify-"):
                        code = notifier.command(orch, args)
                    else:
                        code = int(handler(args) or 0)
                    await _withdraw(orch, action, args, board)
                return _result(code, out.getvalue(), err.getvalue(), "command_failed" if code else None)
            except (ValueError, PermissionError, RuntimeError, NotImplementedError, OSError,
                    sqlite3.Error) as exc:                       # the board's file is damaged, or locked for too long
                return _refused("command_failed", f"kanban: {exc}")
