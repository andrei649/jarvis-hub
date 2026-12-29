"""Read-only discovery of the commands the current chat principal may use."""

from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel, Field

from agents.core.app_state import get_orch
from agents.core.command_shortcuts import MAX_ROWS, project
from agents.core.commands import CommandRegistry
from agents.core.owner_language import known
from agents.core.routers._deps import _web, user_guard
from agents.core.web_helpers import nocache_json

router = APIRouter(tags=["commands"])


class CommandSummary(BaseModel):
    name: str
    command: str
    description: str
    tier: Literal["user", "admin"]
    usage: str


class ShortcutSummary(BaseModel):
    kind: Literal["quick", "skill", "bundle"]
    name: str
    command: str
    description: str
    tier: Literal["admin"]
    usage: str
    editable_procedure: bool | None = None


class CommandCatalog(BaseModel):
    ok: bool
    commands: list[CommandSummary]
    shortcuts: list[ShortcutSummary] = Field(default_factory=list)
    truncated: bool = False
    shortcuts_unavailable: bool = False


@router.get("/api/commands", response_model=CommandCatalog, dependencies=[Depends(user_guard)])
async def command_catalog(request: Request, agent: Annotated[str | None, Query(min_length=1, max_length=64)] = None):
    """List the live registry using the same owner identity as the chat endpoint.

    No handler is invoked. A hub that has not started its registry reports that
    absence, rather than advertising commands it cannot currently dispatch.
    """
    orch = get_orch()
    registry = getattr(orch, "commands", None)
    if not isinstance(registry, CommandRegistry):
        return nocache_json(
            {"ok": False, "reason": "commands_unavailable", "commands": []}, status_code=503,
        )
    principal = _web()._web_principal(request)
    visible = registry.visible(principal)
    commands = [
        {"name": command.name, "command": f"/{command.name}",
         "description": known(command.description), "tier": command.tier, "usage": command.usage}
        for command in visible[:MAX_ROWS]
    ]
    truncated = len(visible) > MAX_ROWS
    shortcuts = []
    shortcuts_unavailable = False
    if principal.admin is True:
        projected = project(registry, getattr(orch, "skills", None), slots=MAX_ROWS - len(commands), agent=agent)
        shortcuts = projected.rows
        truncated |= projected.truncated
        shortcuts_unavailable = projected.unavailable
    return nocache_json({
        "ok": True,
        "commands": commands,
        "shortcuts": shortcuts,
        "truncated": truncated,
        "shortcuts_unavailable": shortcuts_unavailable,
    })


class CompletionBody(BaseModel):
    line: str = Field(default="", max_length=4_096)
    agent: str = Field(default="jarvis", min_length=1, max_length=64)


class Completion(BaseModel):
    value: str
    description: str
    kind: Literal["command", "quick", "bundle", "skill", "argument", "value"]
    usage: str


class Completions(BaseModel):
    ok: bool
    items: list[Completion]


@router.post("/api/commands/complete", response_model=Completions, dependencies=[Depends(user_guard)])
async def command_completions(body: CompletionBody, request: Request):
    """H243: what the last word of a slash line can become, from the live registry, for the same
    person the chat would answer. Read-only: no handler is entered.

    A POST because the line is what somebody is typing: it belongs in no address and no log."""
    import asyncio

    from agents.core.command_completion import complete

    orch = get_orch()
    if not isinstance(getattr(orch, "commands", None), CommandRegistry):
        return nocache_json({"ok": False, "reason": "commands_unavailable", "items": []}, status_code=503)
    principal = _web()._web_principal(request)
    items = await asyncio.to_thread(complete, body.line, orch=orch, principal=principal, agent=body.agent)
    return nocache_json({"ok": True, "items": items})


class ContextRef(BaseModel):
    ref: str
    kind: Literal["file", "dir"]


class ContextRefCompletions(BaseModel):
    ok: bool
    types: list[str]
    items: list[ContextRef]


@router.get("/api/context-refs", response_model=ContextRefCompletions, dependencies=[Depends(user_guard)])
async def context_ref_completions(prefix: str = Query("", max_length=1024)):
    """H579 — what can follow ``@file:`` in the composer: in-scope paths for ``prefix``
    (directories end in ``/``), resolved through the file tools' own scope; read-only."""
    import asyncio

    from agents.core import context_refs

    try:
        items = await asyncio.to_thread(context_refs.complete, prefix)
    except Exception:           # JARVIS_FILE_ROOTS names a root that cannot be used (unset, it is the workspace)
        return nocache_json({"ok": False, "reason": "file_roots_unusable", "types": list(context_refs.REFERENCE_TYPES),
                             "items": []}, status_code=503)
    return nocache_json({"ok": True, "types": list(context_refs.REFERENCE_TYPES), "items": items})
