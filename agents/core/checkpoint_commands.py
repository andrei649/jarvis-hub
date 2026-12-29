"""Owner checkpoint queries through the existing chat command registry.

Metadata previews never grant restore or maintenance authority. The approved
effect executor is a separate integration boundary.
"""

from __future__ import annotations

import asyncio
import json
import logging
import shlex

from .checkpoint_inventory import CheckpointInventory
from .checkpoint_selection import CheckpointSelection
from .commands import CommandContext, Principal, note_outside_words
from .env_config import env_flag
from .file_tools import FileScope, SnapshotStore
from .session_commands import state_line
from .turn_notices import record_turn_notice

logger = logging.getLogger("jarvis.checkpoint_commands")
_MAINTENANCE = {"prune", "clear", "clear-legacy"}
_MAX_REPLY = 14_000
_OBSOLETE = ("clear-legacy is obsolete and removes nothing. It exists in Hermes for archives of an older layout; Nerva "
             "never had one. To clear old checkpoints, use /checkpoints clear or /checkpoints prune.")


def _parse(args: str, *, rollback: bool) -> dict:
    tokens = shlex.split(args)
    action = tokens.pop(0).lower() if tokens else ("list" if rollback else "status")
    if rollback and action not in {"list", "diff", "restore"}:
        tokens.insert(0, action)
        action = "restore"
    if action not in {"status", "list", "diff", "restore", *_MAINTENANCE}:
        raise ValueError("invalid action")
    result = {"action": action, "project": None, "limit": 20, "execute": False,
              "identifier": None, "paths": None, "force": False,
              "keep_last": None, "max_bytes": None, "include_orphans": False}
    if action in {"diff", "restore"}:
        if not tokens:
            raise ValueError("missing checkpoint")
        result["identifier"] = tokens.pop(0)
        if CheckpointSelection._identifier(result["identifier"]) == (None, None):
            raise ValueError("invalid checkpoint")
    seen = set()
    while tokens:
        flag = tokens.pop(0)
        if flag in seen and flag != "--path":
            raise ValueError("duplicate option")
        seen.add(flag)
        if flag in {"--project", "--limit"}:
            if not tokens or action in {"clear", "clear-legacy"}:
                raise ValueError("invalid query option")
            value = tokens.pop(0)
            if flag == "--limit":
                if action not in {"status", "list"} or not value.isascii() or not value.isdecimal():
                    raise ValueError("invalid limit")
                result["limit"] = int(value)
            else:
                result["project"] = value
        elif flag == "--path":
            if action != "restore" or not tokens:
                raise ValueError("invalid path option")
            value = tokens.pop(0)
            paths = result["paths"] or []
            if not value or len(value) > 4096 or value in paths or len(paths) >= 500:
                raise ValueError("invalid path")
            result["paths"] = [*paths, value]
        elif flag in {"--keep-last", "--max-bytes"}:
            if action != "prune" or not tokens:
                raise ValueError("invalid retention option")
            value = tokens.pop(0)
            if not value.isascii() or not value.isdecimal():
                raise ValueError("invalid retention value")
            amount = int(value)
            if flag == "--keep-last":
                if not 1 <= amount <= 5_000:
                    raise ValueError("invalid keep-last")
                result["keep_last"] = amount
            else:
                if not 1 <= amount <= 1 << 40:
                    raise ValueError("invalid max-bytes")
                result["max_bytes"] = amount
        elif flag == "--include-orphans":
            if action != "prune":
                raise ValueError("invalid orphan option")
            result["include_orphans"] = True
        elif flag in {"--dry-run", "--execute", "--force"}:
            if action not in {*_MAINTENANCE, "restore"}:
                raise ValueError("invalid maintenance option")
            result["execute"] = "--execute" in seen
            result["force"] = "--force" in seen
        else:
            raise ValueError("unknown option")
    if "--dry-run" in seen and "--execute" in seen:
        raise ValueError("conflicting maintenance options")
    CheckpointInventory._arguments(result["project"], result["limit"])
    return result


def _query(principal: Principal, query: dict) -> dict:
    # This function runs off the event loop; do not construct/probe roots for guests.
    CheckpointInventory._authorize(principal)
    from .environments.local_transport import default_roots

    scope = FileScope([*FileScope.from_env().roots, *default_roots()])
    if query["action"] in {"diff", "restore"}:
        selection = CheckpointSelection(SnapshotStore(), scope)
        kwargs = {"project": query["project"]}
        if query["action"] == "diff":
            return selection.diff(principal, query["identifier"], **kwargs)
        return selection.plan(principal, query["identifier"], paths=query["paths"],
                              force=query["force"], **kwargs)
    inventory = CheckpointInventory(
        SnapshotStore(), scope,
        terminal_enabled=env_flag("JARVIS_TERMINAL_CHECKPOINTS"),
        file_enabled=env_flag("JARVIS_FILE_TOOLS"),
    )
    kwargs = {"project": query["project"], "limit": query["limit"]}
    if query["action"] in _MAINTENANCE:
        return inventory.maintenance_preview(
            principal, query["action"], **kwargs,
            include_orphans=query["include_orphans"],
            keep_last=query["keep_last"], max_bytes=query["max_bytes"])
    return getattr(inventory, query["action"])(principal, **kwargs)


def list_checkpoints(limit: int = 20) -> dict:
    """The owner's checkpoint list for the HUD backup section (H162): read-only metadata,
    the same inventory ``/checkpoints list`` answers. Runs off the event loop."""
    query = {"action": "list", "project": None, "limit": limit}
    CheckpointInventory._arguments(None, limit)
    return _query(Principal(channel="hud", admin=True), query)


def diff_checkpoint(identifier: str, *, project: str | None = None) -> dict:
    """Read-only checkpoint diff preview for the HUD Visual Workshop & Backup inspector (H011)."""
    ident = str(identifier or "").strip()
    if not ident or len(ident) > 256 or CheckpointSelection._identifier(ident) == (None, None):
        raise ValueError("invalid checkpoint")
    CheckpointInventory._arguments(project, 20)
    query = {"action": "diff", "identifier": ident, "project": project, "limit": 20}
    return _query(Principal(channel="hud", admin=True), query)


def _notice(code: str, text: str) -> str:
    record_turn_notice(code, text)
    return text


async def checkpoint_command(ctx: CommandContext) -> str:
    if type(ctx.principal) is not Principal or ctx.principal.admin is not True:
        return _notice("checkpoint.refused", "Checkpoint commands require the owner channel.")
    if not isinstance(ctx.args, str) or len(ctx.args) > 2_000:
        return _notice("checkpoint.refused", "Checkpoint command is too long; nothing changed.")
    try:
        query = _parse(ctx.args, rollback=ctx.name == "rollback")
    except ValueError:
        return _notice("checkpoint.refused", "Invalid checkpoint command. Use /checkpoints "
                       "status|list [--project ROOT] [--limit 1..500], or "
                       "diff ID, restore ID [--path REL] [--force] [--dry-run|--execute], "
                       "or prune [--keep-last 1..5000] [--max-bytes 1..1099511627776] "
                       "[--include-orphans] [--force] --dry-run|--execute, "
                       "clear|clear-legacy [--force] --dry-run|--execute.")
    if query["action"] == "clear-legacy":
        # H011: no card is made for a request that can never do anything.
        answer = {"ok": not query["execute"], "action": "clear-legacy", "obsolete": True, "candidates": [],
                  "detail": _OBSOLETE, **({"status": "refused", "reason": "obsolete_command"} if query["execute"] else {})}
        return _notice("checkpoint.refused" if query["execute"] else "checkpoint.preview", json.dumps(answer))
    # H064: a restore waits for its approval, so this is where the owner still is.
    session = getattr(ctx.orch, "session_id", None) if ctx.name == "rollback" else None
    state = {"session": await state_line(ctx.orch, session)} if session else {}
    if query["execute"]:
        from .checkpoint_controller import CheckpointController
        result = await CheckpointController(ctx.orch).request(ctx.principal, query)
        code = "checkpoint.queued" if result.get("status") == "queued" else (
            "checkpoint.unavailable" if result.get("status") == "unavailable" else "checkpoint.refused")
        return _notice(code, json.dumps({**result, **state}, ensure_ascii=False, allow_nan=False))
    try:
        result = await asyncio.to_thread(_query, ctx.principal, query)
        if "storage_diff" in result:
            note_outside_words()       # H443: what is in the files; an alias's answer is kept
        text = json.dumps({**result, **state}, ensure_ascii=False, indent=2, allow_nan=False)
    except Exception:
        logger.warning("Checkpoint inventory unavailable", exc_info=True)
        return _notice("checkpoint.unavailable", "Checkpoint inventory unavailable; nothing changed.")
    complete = result.get("ok") is True and not result.get("truncated", False)
    if len(text) > _MAX_REPLY:
        text = json.dumps({"ok": False, "truncated": True, "reason": "response_too_large",
                           "hint": "Use a smaller --limit or --project."})
        complete = False
    code = ("checkpoint.preview" if query["action"] in {*_MAINTENANCE, "restore"}
            else "checkpoint.complete")
    return _notice(code if complete else "checkpoint.partial", text)
