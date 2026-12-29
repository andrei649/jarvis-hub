"""Session endpoints — extracted from web.py (CLN-3).

Covers the `/sessions` surface: list recent sessions and resume a session by id.
Both are user-guarded. The orchestrator (which owns `checkpoints` + `memory`) is
resolved at request time via `get_orch()` (late binding to `web.orch`), matching
the other extracted routers. Behavior is unchanged from the inline versions.

H315 adds the agent's own plans: `GET /sessions/todo` (the ones the agent most
recently wrote or read) and `GET /sessions/{id}/todo` (one session's), both
user-guarded and never cached — a plan is work in flight and a stale copy misstates it.

H262 adds the pin (`POST /sessions/{id}/pin` and `/unpin`, user-guarded): a pinned chat is
never auto-archived and never deleted by retention; each list row carries `pinned_at`.
H262 review: unarchiving or resuming a chat stamps `kept_at`, from which the archiver
counts its idle time again, so the next sweep does not archive it straight back.

H652 adds ``GET /sessions/{id}/trajectories`` (admin): the session's saved full turns,
exported as ShareGPT or OpenAI chat rows for training (``agents/core/trajectory.py``).

H440 adds the owner's rename (`PATCH /sessions/{id}/title`, user-guarded and owner-fenced
like the pin: a human title is never replaced by the automatic ones), hides the continued
parts of a conversation from `GET /sessions` (each row says which session a resume opens:
`resume_id`, how many other sessions its conversation has: `continuations`, and whether it
is an `earlier_part` still in use), and lets `POST /sessions/resume` take a `title`, which
opens that conversation where it was last used.

H141 adds the bulk delete (`POST /sessions/prune/review`, then `POST /sessions/prune` bound
to what the review showed), the list of deletes that can be undone (`GET /sessions/deleted`)
and the undo (`POST /sessions/deleted/{set_id}/restore`); all admin, never cached
(``agents/core/session_prune.py``).

H438 adds the shared filter (``agents/core/session_filter.py``): ``POST /sessions/find`` lists
the chats it means, ``POST /sessions/stats`` counts them, and the review of a delete takes the
same fields. H218 adds ``POST /sessions/deleted/{set_id}/purge``, which asks for an approval to
erase the kept copies of a delete, and ``GET /sessions/defaults``, the automatic archive's
age and the default project folder. All admin, never cached.
"""

import base64
import binascii
import contextlib
import json
import logging
import re
import sqlite3
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Path, Query, Request
from fastapi.responses import JSONResponse
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StrictBool,
    StrictInt,
    field_validator,
    model_validator,
)

from agents.core import chat_cloud_history, session_filter, session_prune
from agents.core.app_state import get_orch
from agents.core.commands import Principal
from agents.core.memory.session_search import CURSOR_PATTERN, MAX_AROUND_TURN
from agents.core.persistence.shared_file import reading
from agents.core.routers._component import component_unavailable
from agents.core.routers._deps import admin_guard, owner_web_principal, user_guard
from agents.core.validation import is_valid_session_id
from agents.core.web_helpers import shown_json

router = APIRouter(tags=["sessions"])
_CURSOR_MAX_CHARS = 768  # Includes the optional project ID in the encoded view.
_CURSOR_TOKEN_RE = re.compile(r"^[A-Za-z0-9_-]+$")
_log = logging.getLogger(__name__)
_SESSION_ID = r"^[A-Za-z0-9_-]{1,128}$"


@router.post("/api/chat/cloud-history/preview", response_model=chat_cloud_history.HistoryChoice,
             dependencies=[Depends(owner_web_principal)])
async def preview_cloud_history(body: chat_cloud_history.PreviewRequest):
    from agents.core.runtime_commands import choose_for_message
    from agents.core.session_runtime import RuntimeChoiceError, message_model_scope

    orch = get_orch()
    choice = None
    if orch and (body.model or body.provider):
        try:
            choice = await choose_for_message(orch, body.model, body.provider, body.agent)
        except RuntimeChoiceError as exc:
            raise HTTPException(409, str(exc)) from None
    with message_model_scope(choice):
        turn = await chat_cloud_history.preview(orch, body)
    return turn.choice


@router.get("/api/chat/models", dependencies=[Depends(owner_web_principal)])
async def chat_message_models():
    """H364: the models the owner may send one message with (``ChatRequest.model``)."""
    from agents.core.runtime_commands import message_models

    orch = get_orch()
    if not orch:
        raise HTTPException(503, "not initialized")
    return shown_json(await message_models(orch))      # H495: a committee is described in the owner's words


class ResolveSessionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    selector: str
    latest_mode: bool = False
    view: bool = False
    suggest: bool = Field(default=False, description=(
        "Answer {sessions, total}: every session the text could mean, best first, instead of one. "
        "Over the whole store, archived ones included."))


@router.post("/sessions/resolve", dependencies=[Depends(admin_guard)])
async def resolve_session(body: ResolveSessionRequest, req: Request):
    """Return a recap or the selected chat view without changing the shared default.
    With ``suggest``, the sessions the text could mean (H189). A POST: a title is the owner's words."""
    from agents.core.memory.recap import render_recap
    from agents.core.session_continuation import ContinuationRefused, prepare_session
    from agents.core.session_selectors import SessionSelectionError, resolve_with_instance, suggest

    orch = get_orch()
    if orch is None:
        return JSONResponse({"error": "not initialized"}, status_code=503)
    try:
        import asyncio
        if body.suggest:
            return JSONResponse(await asyncio.to_thread(suggest, orch.checkpoints, body.selector), headers=_NO_STORE)
        sid, instance = await asyncio.to_thread(resolve_with_instance, orch.checkpoints, body.selector,
                                               latest_mode=body.latest_mode)
        if body.view:
            if not instance:
                return JSONResponse({"error": "session_replaced"}, status_code=409, headers=_NO_STORE)
            return await view_session(sid, req, expected_session_instance=instance)
        await prepare_session(orch, sid)
        history = await orch.memory.get_history(sid)
    except (SessionSelectionError, ContinuationRefused) as exc:
        return JSONResponse({"error": exc.reason,
                             **({"candidates": exc.candidates} if getattr(exc, "candidates", None) else {})},
                            status_code=exc.status)
    return JSONResponse({"session_id": sid, "recap": render_recap(history)}, headers=_NO_STORE)


class ImportSessionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    source: str
    external_id: str
    turns: list[dict]
    request_id: UUID
    source_sha256: str | None = None


class RestoreSessionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    transcript: str
    confirm_sha256: str | None = None


class SearchSessionsRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    query: str
    limit: StrictInt = 20
    cursor: str | None = Field(default=None, pattern=CURSOR_PATTERN)


class SearchSessionHit(BaseModel):
    session_id: str
    turn: int
    role: str
    timestamp: str | None
    agent_id: str | None
    snippet: str


class SearchSessionsResponse(BaseModel):
    hits: list[SearchSessionHit]
    truncated: bool
    stopped_by: str | None
    next_cursor: str | None = None
    index: str | None = Field(default=None, description=(
        "Named when the search index did not answer alone: filling, damaged (being made again) or "
        "unavailable. The matches then come from the saved conversations too."))


@router.post("/sessions/search", dependencies=[Depends(admin_guard)], response_model=SearchSessionsResponse)
async def search_session_messages(body: SearchSessionsRequest):
    """Find retained owner-readable turns. Repeat with next_cursor for more.

    Restart on 409 if the search order changed. A bounded page can be empty
    and still have a cursor. Truncation without a cursor indicates incomplete coverage.
    """
    from agents.core.memory.history_search import SearchChanged, search_page
    from agents.core.memory.session_search import preflight
    from agents.core.tool_rpc import ToolRPCValidationError

    orch = get_orch()
    if orch is None:
        return JSONResponse({"error": "not initialized"}, status_code=503, headers=_NO_STORE)
    try:
        clean = preflight({"query": body.query, "limit": body.limit})
    except ToolRPCValidationError as exc:
        return JSONResponse({"error": exc.reason}, status_code=400, headers=_NO_STORE)
    try:
        result = await search_page(orch, clean["query"], limit=clean["limit"], cursor=body.cursor)
    except SearchChanged:
        return JSONResponse({"error": "search_changed"}, status_code=409, headers=_NO_STORE)
    except Exception:
        _log.exception("Failed to search session messages")
        return JSONResponse({"error": "session_search_unavailable"}, status_code=503, headers=_NO_STORE)
    return JSONResponse(result, headers=_NO_STORE)


@router.post("/sessions/import", dependencies=[Depends(admin_guard)])
async def import_session(body: ImportSessionRequest | RestoreSessionRequest):
    """Import owner-attested text or preview and confirm a portable Nerva conversation."""
    from agents.core.foreign_history import ForeignHistoryRefused
    from agents.core.session_import import import_turns, restore_transcript

    orch = get_orch()
    if orch is None:
        return JSONResponse({"error": "not initialized"}, status_code=503)
    try:
        import asyncio
        if isinstance(body, RestoreSessionRequest):
            result = await asyncio.to_thread(restore_transcript, orch.checkpoints, body.transcript, body.confirm_sha256)
            if body.confirm_sha256:
                # H141: what "undo this import" must still find (POST /sessions/prune).
                from agents.core.session_prune import revision_of

                result["revision"] = await asyncio.to_thread(revision_of, orch, result["session_id"])
            return JSONResponse(result, status_code=201 if body.confirm_sha256 else 200, headers=_NO_STORE)
        result = await asyncio.to_thread(import_turns, orch.checkpoints, source=body.source,
                                         external_id=body.external_id, turns=body.turns,
                                         request_id=str(body.request_id), source_sha256=body.source_sha256)
    except ForeignHistoryRefused as exc:
        return JSONResponse({"error": exc.reason}, status_code=exc.status, headers=_NO_STORE)
    return JSONResponse(result, status_code=201, headers=_NO_STORE)


def _encode_sessions_cursor(started_at: str | None, session_id: str, archived: bool,
                            project_id: str | None = None, telegram: str | None = None,
                            visitors: bool = False) -> str:
    payload = {"v": 1, "archived": archived, "started_at": started_at, "id": session_id}
    if visitors:
        payload["visitors"] = True
    if project_id is not None:
        payload["project_id"] = project_id
    if telegram is not None:
        payload["telegram"] = telegram
    raw = json.dumps(payload, ensure_ascii=True, separators=(",", ":"), sort_keys=True).encode("ascii")
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def _decode_sessions_cursor(token: str, archived: bool, project_id: str | None = None,
                            telegram: str | None = None, visitors: bool = False) -> tuple[str | None, str]:
    from agents.core.validation import is_valid_session_id

    if (not isinstance(token, str) or not 1 <= len(token) <= _CURSOR_MAX_CHARS
            or _CURSOR_TOKEN_RE.fullmatch(token) is None):
        raise HTTPException(status_code=400, detail={"error": "invalid_cursor"})
    try:
        raw = base64.b64decode(token + "=" * (-len(token) % 4), altchars=b"-_", validate=True)
        if base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=") != token:
            raise ValueError("noncanonical cursor")
        value = json.loads(raw.decode("ascii"))
    except (binascii.Error, UnicodeError, ValueError, TypeError, json.JSONDecodeError):
        raise HTTPException(status_code=400, detail={"error": "invalid_cursor"}) from None
    fields = {"v", "archived", "started_at", "id"}
    if project_id is not None:
        fields.add("project_id")
    if telegram is not None:
        fields.add("telegram")
    if visitors:
        fields.add("visitors")
    if (not isinstance(value, dict) or set(value) != fields or value.get("project_id") != project_id
            or value.get("telegram") != telegram or (visitors and value["visitors"] is not True)
            or type(value["v"]) is not int or value["v"] != 1
            or type(value["archived"]) is not bool or value["archived"] is not archived
            or (value["started_at"] is not None
                and (not isinstance(value["started_at"], str) or len(value["started_at"]) > 128))
            or not is_valid_session_id(value["id"])):
        raise HTTPException(status_code=400, detail={"error": "invalid_cursor"})
    return value["started_at"], value["id"]


@router.get("/sessions/page", dependencies=[Depends(admin_guard)])
async def get_sessions_page(
    archived: bool = False,
    limit: int = Query(default=20, ge=1, le=100),
    cursor: str | None = None,
    project_id: str | None = None,
    activity: bool = False,
    read_state: bool = False,
    telegram: Literal["only", "hide"] | None = None,
    visitors: bool = False,
):
    """Owner-only keyset page over the full saved-session list.

    The legacy ``GET /sessions`` remains the bounded guest/mobile view. This route
    uses an explicit stable keyset so owners can page through older history without
    exposing a cursor through the user-guarded endpoint. An optional exact
    Workshop project ID filters before pagination and is echoed in the response.
    Opt in to inspect each saved history for its origin and recorded assistant
    tool calls. A null count means unavailable. Optional read state refers to the
    latest saved assistant reply. Listing never marks a reply or selects a chat.
    Each row's ``delivery_channel`` is ``telegram`` when a Telegram message is recorded in
    the chat and ``unknown`` otherwise; it says nothing about where a chat was imported from
    (``source``). A row that continues other chats names them in ``earlier_parts``, the nearest
    first: older messages can be there alone, and such a chat is mostly in no row of its own. ``telegram=only`` or ``telegram=hide`` filters by it before pagination,
    together with the project and archive filters, and is echoed in the response.

    H435: website visitors', webhooks' and other people's MCP conversations are listed only
    with ``visitors=true``, and nothing else is then: there can be any number of them.
    """
    from ..session_document import PROJECT_ID_RE

    if project_id is not None and not PROJECT_ID_RE.fullmatch(project_id):
        return JSONResponse({"error": "invalid_project_id"}, status_code=400, headers=_NO_STORE)
    orch = get_orch()
    if not orch:
        return JSONResponse({"error": "not initialized"}, status_code=503, headers=_NO_STORE)
    try:
        before = (_decode_sessions_cursor(cursor, archived, project_id, telegram, visitors)
                  if cursor is not None else None)
    except HTTPException:
        return JSONResponse({"error": "invalid_cursor"}, status_code=400, headers=_NO_STORE)
    try:
        rows, has_more = orch.checkpoints.get_sessions_page(limit, archived=archived, before=before,
                                                           project_id=project_id, telegram=telegram,
                                                           **({"visitors": True} if visitors else {}))
    except Exception:
        _log.exception("Failed to read a session page")
        return JSONResponse({"error": "session_page_unavailable"}, status_code=503, headers=_NO_STORE)

    from ..session_titles import title_fields

    ids = [row.get("session_id") or row.get("id") for row in rows]
    others_fn = getattr(orch.checkpoints, "lineage_others", None)
    others = others_fn(ids) if callable(others_fn) else {}
    continued_fn = getattr(orch.checkpoints, "continued_sessions", None)
    continued = continued_fn(ids) if callable(continued_fn) else set()
    parts_fn = getattr(orch.checkpoints, "earlier_parts", None)
    parts = parts_fn(ids) if callable(parts_fn) else {}
    holders = _live_holders(orch)
    enriched = [{**row, **title_fields(row.get("metadata")), **_stamp_fields(row),
                 **_lineage_fields(sid, others, continued), "holder": holders.get(sid),
                 **({"earlier_parts": parts[sid]} if sid in parts else {})}
                for sid, row in zip(ids, rows, strict=True)]
    import asyncio

    from ..session_access import speakers
    spoken = await asyncio.to_thread(speakers, orch.checkpoints, ids)
    for row in enriched:
        if spoken.get(row["id"]):
            row["speakers"] = spoken[row["id"]]     # H435: which surface, and whose words
    if activity or read_state:
        from ..session_continuation import saved_activity

        for row in enriched:
            details = await asyncio.to_thread(saved_activity, orch, row["id"], row.get("instance_id"),
                                              read_state=read_state)
            row.update(details if activity else {"read_state": details["read_state"]})
    next_cursor = None
    if has_more and rows:
        last = rows[-1]
        next_cursor = _encode_sessions_cursor(last.get("started_at"), last["id"], archived, project_id,
                                              telegram, visitors)
    return JSONResponse({"sessions": enriched, "next_cursor": next_cursor,
                         **({"project_id": project_id} if project_id is not None else {}),
                         **({"telegram": telegram} if telegram is not None else {})}, headers=_NO_STORE)


class ReviewPruneRequest(session_filter.FilterFields):
    """The chats by id, or a rule (the shared filter, H438); never both, and never neither."""
    session_ids: list[Annotated[str, Field(pattern=_SESSION_ID)]] | None = Field(
        default=None, min_length=1, max_length=session_prune.MAX_CHATS)
    visitors: StrictBool = False

    @model_validator(mode="after")
    def _says_which(self):
        if self.is_rule() == (self.session_ids is not None) or (
                self.session_ids and (self.archived != "any" or self.visitors)):
            raise ValueError("name the chats, or give a rule (older_than_days, empty_only, source, title, ...)")
        return self


class FindSessionsRequest(session_filter.FilterFields):
    pinned: StrictBool | None = None
    visitors: StrictBool = False
    limit: StrictInt = Field(default=20, ge=1, le=100)
    offset: StrictInt = Field(default=0, ge=0, le=10**7)


class SessionStatsRequest(session_filter.FilterFields):
    visitors: StrictBool = False


class PrunedChat(BaseModel):
    model_config = ConfigDict(extra="forbid")
    session_id: str = Field(pattern=_SESSION_ID)
    revision: str = Field(pattern=r"^[a-f0-9]{64}$")


class PruneRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    chats: list[PrunedChat] = Field(min_length=1, max_length=session_prune.MAX_CHATS)
    confirm: str
    request_id: UUID

    @field_validator("chats")
    @classmethod
    def _once_each(cls, value):
        if len({chat.session_id for chat in value}) != len(value):
            raise ValueError("a chat is named twice")
        return value


async def _pruning(work, *, status: int = 200):
    """Run one step of :mod:`agents.core.session_prune` and answer its refusals."""
    orch = get_orch()
    if orch is None:
        return JSONResponse({"error": "not initialized"}, status_code=503, headers=_NO_STORE)
    try:
        return JSONResponse(await work(orch), status_code=status, headers=_NO_STORE)
    except session_prune.PruneRefused as exc:
        return JSONResponse({"error": exc.reason.replace("_", " "), "reason": exc.reason,
                             **exc.details},
                            status_code=exc.status, headers=_NO_STORE)
    except sqlite3.Error:
        _log.warning("the session store did not answer", exc_info=True)
        return JSONResponse({"error": "the session store is unavailable", "reason": "store_unavailable"},
                            status_code=503, headers=_NO_STORE)


def _rule(body: session_filter.FilterFields) -> session_filter.FilterFields:
    return session_filter.FilterFields(**{name: getattr(body, name) for name in session_filter.FilterFields.model_fields})


@router.post("/sessions/find", dependencies=[Depends(admin_guard)])
async def find_sessions(body: FindSessionsRequest):
    """H438 — the chats one filter means, the one used last first, with how many there are.

    The same filter fields as the review of a delete and the stats. Each row says what the
    chat used: its models and providers, recorded tool calls, tokens and cost. ``tool_calls``
    is null, and ``tokens_known`` or ``cost_known`` false, when not all of it was recorded.
    A POST because a title to look for is the owner's own words, which stay out of the log."""
    return await _pruning(lambda orch: session_prune.find(
        orch, _rule(body), pinned=body.pinned, visitors=body.visitors, limit=body.limit, offset=body.offset))


@router.post("/sessions/stats", dependencies=[Depends(admin_guard)])
async def session_stats(body: SessionStatsRequest):
    """H438 — how many chats the filter means and what they hold, the size of the store, and
    what the automatic sweep is set to do. An empty body counts every chat."""
    return await _pruning(lambda orch: session_prune.stats(orch, _rule(body), visitors=body.visitors))


@router.get("/sessions/defaults", dependencies=[Depends(admin_guard)])
async def session_defaults():
    """H218 — what decides where chats go by themselves: after how many idle days one is
    archived (0: never), and the default project folder with the folders that can be picked.
    Both are written through ``PUT /api/admin/settings/{memory,llm}``."""
    from agents.core import project_context, settings_db
    from agents.core.session_archive import MAX_AUTO_DAYS, auto_archive_days

    def read() -> dict:
        folder = settings_db.get_value("llm", "project_dir", "")
        folder = folder.strip() if isinstance(folder, str) else ""
        return {"archive_after_days": auto_archive_days(settings_db.get_value("memory", "auto_archive_days", 0)),
                "max_days": MAX_AUTO_DAYS, "project_dir": folder,
                "project_problem": project_context.folder_problem(folder), **project_context.folder_choices()}

    import asyncio
    try:
        return JSONResponse(await asyncio.to_thread(read), headers=_NO_STORE)
    except (OSError, ValueError, sqlite3.Error):
        _log.warning("the chat defaults could not be read", exc_info=True)
        return JSONResponse({"error": "the settings are unavailable", "reason": "settings_unavailable"},
                            status_code=503, headers=_NO_STORE)


@router.post("/sessions/prune/review", dependencies=[Depends(admin_guard)])
async def review_prune(body: ReviewPruneRequest):
    """H141 — which chats a delete would remove, each with the ``revision`` to confirm.

    Deletes nothing. ``skipped`` names the chats that match but are left: the one in use,
    and, for a rule, pinned ones and ones with a schedule."""
    selection = (session_prune.Selection(session_ids=tuple(body.session_ids)) if body.session_ids
                 else session_prune.Selection(rule=_rule(body), visitors=body.visitors))
    return await _pruning(lambda orch: session_prune.review(orch, selection))


@router.post("/sessions/prune", dependencies=[Depends(admin_guard)])
async def prune_sessions(body: PruneRequest):
    """H141 — delete the reviewed chats, each backed up first. Needs ``confirm: "DELETE"``.

    409 ``changed`` names the chats that are not what was reviewed; this call deleted
    nothing then, and a ``set_id`` beside it holds what an earlier call with the same
    ``request_id`` did delete. Otherwise ``deleted`` and ``failed`` say what happened to
    each chat (``sessions`` of its ``parts`` are gone), and ``set_id`` is what
    ``POST /sessions/deleted/{set_id}/restore`` brings back. The same ``request_id`` again
    continues an interrupted or failed delete, also between the parts of one chat."""
    from agents.core.session_archive import CONFIRM

    if body.confirm != CONFIRM:
        return JSONResponse({"error": 'a permanent delete requires confirm: "DELETE"',
                             "reason": "confirm_required"}, status_code=400, headers=_NO_STORE)
    chats = [chat.model_dump() for chat in body.chats]
    return await _pruning(lambda orch: session_prune.prune(orch, chats, str(body.request_id)))


@router.get("/sessions/deleted", dependencies=[Depends(admin_guard)])
async def get_deleted_sessions():
    """H141 — the deletes that can still be undone, newest first, single ones included."""
    return await _pruning(session_prune.deleted_sets)


@router.post("/sessions/deleted/{set_id}/restore", dependencies=[Depends(admin_guard)])
async def restore_deleted_sessions(set_id: Annotated[str, Path(pattern=r"^[bc]-[0-9a-f]{16}$")]):
    """H141 — undo a delete: its chats come back under their own ids, as they were."""
    return await _pruning(lambda orch: session_prune.restore(orch, set_id))


@router.post("/sessions/deleted/{set_id}/purge", dependencies=[Depends(admin_guard)], status_code=202)
async def purge_deleted_sessions(set_id: Annotated[str, Path(pattern=r"^[bc]-[0-9a-f]{16}$")]):
    """H218 — ask to erase the kept copies of a delete, after which it cannot be undone.

    Erases nothing: the answer names the approval card (``pending``) that waits for the
    owner's decision, the one already waiting when there is one."""
    return await _pruning(lambda orch: session_prune.request_purge(orch, set_id), status=202)


@router.get("/sessions", dependencies=[Depends(user_guard)])
async def get_sessions(req: Request, archived: bool = False, visitors: bool = False):
    """The newest sessions; H218: archived ones only with ``?archived=true``, never mixed in.
    H435: website visitors' and webhooks' conversations only for the owner, with ``?visitors=true``.
    H262: each row carries its ``pinned_at``."""
    orch = get_orch()
    if not orch:
        return JSONResponse({"error": "not initialized"}, status_code=503)
    from agents import web
    from agents.core.foreign_history import status
    admin = web._web_principal(req).admin
    # The lineage predicate runs before the limit, so newer foreign rows cannot push
    # a guest's native history out of the window; the row probe below stays authoritative.
    # H440: both views list every session nobody continued yet — the newest part of a
    # continued chat (each branch of one continued more than once) and every plain chat;
    # the parts that were continued are not rows — except one that got turns after it was
    # continued (third review: ``/sessions/continue`` does not move the chat that is open,
    # so those turns are in no continuation): it is a row again, under its own title,
    # marked ``earlier_part``. Archive, unarchive, pin and (with ``lineage=true``) delete
    # act on the whole conversation.
    # H435: a guest kept apart from the owner is listed their own side's conversations only.
    apart = {"guest_only": True} if web._separated_guest(req) else {"visitors": True} if visitors and admin else {}
    sessions = orch.checkpoints.get_sessions(limit=20, archived=archived, native_only=not admin,
                                             hide_continuations=True, **apart)
    if not admin:
        import asyncio
        sessions = [row for row in sessions if not (await asyncio.to_thread(
            status, orch.checkpoints, row.get("session_id") or row.get("id"))).tainted]
    from ..session_titles import title_fields  # H413: each session's title and its source

    ids = [row.get("session_id") or row.get("id") for row in sessions]
    others = getattr(orch.checkpoints, "lineage_others", None)
    others = others(ids) if callable(others) else {}
    continued = getattr(orch.checkpoints, "continued_sessions", None)
    continued = continued(ids) if callable(continued) else set()
    holders = _live_holders(orch)
    spoken = {}
    if admin:
        import asyncio

        from ..session_access import speakers
        spoken = await asyncio.to_thread(speakers, orch.checkpoints, ids)
    return {"sessions": [{**row, **title_fields(row.get("metadata")), **_stamp_fields(row),
                          **({"speakers": spoken[sid]} if spoken.get(sid) else {}),
                          **_lineage_fields(sid, others, continued), "holder": holders.get(sid)}
                         for sid, row in zip(ids, sessions, strict=True)]}


def _live_holders(orch) -> dict[str, dict]:
    """D13 — the process that holds each session a chat is on now, by session id: this hub's,
    since one hub at a time owns the session store (``install_identity.acquire_hub_lock``).
    ``answering`` while a turn runs, with the surface it came from. A session not in here is
    held by nothing."""
    import os

    from ..session_archive import live_session_ids
    from .status import _slot_holders

    try:
        live = {str(sid) for sid in live_session_ids(orch)}
    except Exception:
        _log.warning("live sessions unavailable", exc_info=True)
        live = set()
    turns = {row["session_id"]: row["surface"] for row in _slot_holders(orch) or [] if row["session_id"]}
    return {sid: {"pid": os.getpid(), "answering": sid in turns, "surface": turns.get(sid)}
            for sid in live | turns.keys()}


def _lineage_fields(sid, others: dict, continued=()) -> dict:
    """H440 — ``resume_id``: the session a resume of this row opens (the row itself; the
    field stays for clients written when a row was the first part). ``continuations``: how
    many other sessions its conversation has — earlier and later parts, other branches —
    which is what a whole-conversation delete removes besides this one. ``earlier_part``:
    this session was continued and then used again, so it is listed beside the session
    that continues it."""
    return {"resume_id": sid, "continuations": int(others.get(sid) or 0), "earlier_part": sid in continued}


def _stamp_fields(row: dict) -> dict:
    import json as _json

    try:
        meta = _json.loads(row.get("metadata") or "{}")
    except (TypeError, ValueError):
        meta = {}
    if not isinstance(meta, dict):
        meta = {}
    archived_at = meta.get("archived_at") if isinstance(meta.get("archived_at"), str) else None
    pinned_at = meta.get("pinned_at") if isinstance(meta.get("pinned_at"), str) else None
    reason = meta.get("archived_reason")
    project_id = meta.get("project_id")
    return {
        "archived_at": archived_at,
        "pinned_at": pinned_at,
        "archived_reason": reason if archived_at and reason in ("manual", "auto_idle", "imported") else None,
        "project_id": (
            project_id
            if isinstance(project_id, str) and len(project_id) <= 128 and _CURSOR_TOKEN_RE.fullmatch(project_id) is not None
            else None
        ),
    }


#: The stamps a route may set or clear: the store's writer and the answer's field.
_STAMPS = {"archived": "set_archived", "pinned": "set_pinned"}


async def _set_stamp(session_id: str, field: str, on: bool, req: Request):
    if not is_valid_session_id(session_id):
        return JSONResponse({"error": "invalid session_id"}, status_code=400)
    orch = get_orch()
    if not orch:
        return JSONResponse({"error": "not initialized"}, status_code=503)
    from agents.core.foreign_history import http_owner_guard
    try:
        await http_owner_guard(orch.checkpoints, session_id, req)
    except HTTPException as exc:
        if exc.status_code != 503:
            raise
        return JSONResponse({"error": "the session store is unavailable", "reason": "store_unavailable"},
                            status_code=503)
    if (field, on) == ("archived", False):
        done = _keep(orch.checkpoints, session_id)
    elif (field, on) == ("archived", True):
        import inspect

        writer = getattr(orch.checkpoints, _STAMPS[field])
        done = writer(session_id, on, reason="manual") if "reason" in inspect.signature(writer).parameters else writer(session_id, on)
    else:
        done = getattr(orch.checkpoints, _STAMPS[field])(session_id, on)
    if done is None:
        return JSONResponse({"error": "the session store is unavailable", "reason": "store_unavailable"},
                            status_code=503)
    if not done:
        return JSONResponse({"error": f"session '{session_id}' not found"}, status_code=404)
    if (field, on) == ("archived", True):
        from agents.core.session_archive import forget_skill_loads

        members = getattr(orch.checkpoints, "lineage_members", None)
        for member in (members(session_id) if callable(members) else None) or [session_id]:
            forget_skill_loads(member)          # H326: an archived chat carries no skill loads
    return JSONResponse({"ok": True, "session": session_id, field: on}, headers=_NO_STORE)


def _keep(checkpoints, session_id: str):
    """H262 review — the owner keeps a chat: unarchived, with ``kept_at`` stamped."""
    keep = getattr(checkpoints, "unarchive", None)
    return keep(session_id) if callable(keep) else checkpoints.set_archived(session_id, False)


@router.post("/sessions/{session_id}/archive", dependencies=[Depends(user_guard)])
async def archive_session(session_id: str, req: Request):
    """H218 — put a conversation away: it leaves the list, nothing is deleted."""
    return await _set_stamp(session_id, "archived", True, req)


@router.post("/sessions/{session_id}/close", dependencies=[Depends(admin_guard)])
async def close_session(session_id: str):
    """H236 — end what this conversation still runs, then put it away. ``ended`` counts what was ended: ``answers``,
    ``tasks``, ``sub_agents``, ``programs``, ``recurring`` (a loop or a recurring instruction, paused) and
    ``code_sessions``. Nothing that was said is deleted; a request that waits for a yes stays in Approvals."""
    from agents.core.session_archive import forget_skill_loads
    from agents.core.session_close import CloseRefused, close
    from agents.core.session_processes import parts

    if not is_valid_session_id(session_id):
        return JSONResponse({"error": "invalid session_id"}, status_code=400)
    orch = get_orch()
    if not orch:
        return JSONResponse({"error": "not initialized"}, status_code=503)
    try:
        done = await close(orch, session_id)
    except CloseRefused as exc:
        return JSONResponse({"error": str(exc), "reason": exc.reason, "ended": exc.ended}, status_code=exc.status,
                            headers=_NO_STORE)
    for member in parts(orch, session_id):
        forget_skill_loads(member)              # H326: as for an archived chat
    return JSONResponse({"ok": True, "session": session_id, "archived": True, **done}, headers=_NO_STORE)


@router.post("/sessions/{session_id}/unarchive", dependencies=[Depends(user_guard)])
async def unarchive_session(session_id: str, req: Request):
    """H218 — bring an archived conversation back to the list (a pinned one too)."""
    return await _set_stamp(session_id, "archived", False, req)


@router.post("/sessions/{session_id}/pin", dependencies=[Depends(user_guard)])
async def pin_session(session_id: str, req: Request):
    """H262 — pin a conversation: never auto-archived, never deleted by retention."""
    return await _set_stamp(session_id, "pinned", True, req)


@router.post("/sessions/{session_id}/unpin", dependencies=[Depends(user_guard)])
async def unpin_session(session_id: str, req: Request):
    """H262 — take the pin off; the chat is archived and retained like any other again."""
    return await _set_stamp(session_id, "pinned", False, req)


class RenameSessionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    title: str


@router.patch("/sessions/{session_id}/title", dependencies=[Depends(user_guard)])
async def rename_session(session_id: str, body: RenameSessionRequest, req: Request):
    """H440 — the owner names a conversation. A human title is never replaced by the
    first-words title or the local model's upgrade.

    Reach: as the pin and the archive routes, any user-token holder may rename any native
    session (an imported one is the owner's alone). A reserved name (``latest``, an ``@``
    selector, a session id) answers 400 ``title_reserved``; a name another conversation
    already goes by answers 409 ``title_taken``."""
    from agents.core.session_titles import HUMAN, TitleRefused, human_title

    if not is_valid_session_id(session_id):
        return JSONResponse({"error": "invalid session_id"}, status_code=400)
    title = human_title(body.title)
    if not title:
        return JSONResponse({"error": "a title is one line of 1 to 100 characters", "reason": "invalid_title"},
                            status_code=400)
    orch = get_orch()
    if not orch:
        return JSONResponse({"error": "not initialized"}, status_code=503)
    from agents.core.foreign_history import http_owner_guard
    try:
        await http_owner_guard(orch.checkpoints, session_id, req)
    except HTTPException as exc:
        if exc.status_code != 503:
            raise
        return JSONResponse({"error": "the session store is unavailable", "reason": "store_unavailable"},
                            status_code=503)
    try:
        done = orch.checkpoints.rename_session(session_id, title)
    except TitleRefused as exc:
        taken = exc.reason == "title_taken"
        return JSONResponse({"error": ("another conversation already goes by that name" if taken
                                       else "that name is reserved for selecting a session"),
                             "reason": exc.reason}, status_code=409 if taken else 400)
    if done is None:
        return JSONResponse({"error": "the session store is unavailable", "reason": "store_unavailable"},
                            status_code=503)
    if not done:
        return JSONResponse({"error": f"session '{session_id}' not found"}, status_code=404)
    return JSONResponse({"ok": True, "session": session_id, "title": title, "title_source": HUMAN},
                        headers=_NO_STORE)


_DELETE_STATUS = {"active_session": 409, "session_busy": 409, "has_continuations": 409, "not_found": 404,
                  "changed": 409, "recall_unavailable": 503}


@router.delete("/sessions/{session_id}", dependencies=[Depends(admin_guard)])
async def delete_session(session_id: str, confirm: str = "", lineage: bool = False):
    """H218 — delete one conversation for good, backup first. Needs ``?confirm=DELETE``.

    H440 review: a chat that others continue still answers 409 ``has_continuations`` — its
    continuations are never deleted in silence. ``&lineage=true`` says the whole
    conversation: every member — every branch — is deleted, newest first, each with its
    own lease and backup (``deleted``, ``backups`` in the answer; older backups are pruned
    once afterwards, never the ones just written); none when a chat is on any of them,
    and a run that stops part way says which are gone. A row's ``continuations`` in
    ``GET /sessions`` is how many sessions that removes besides the row itself.

    Holds the session's turn lease, as ``create_continuation`` does: a turn on it
    finishes first (it would write the transcript back, or add a turn the backup never
    saw), and one still running past the lease's wait answers 409 ``session_busy``."""
    from agents.core import session_archive

    if not is_valid_session_id(session_id):
        return JSONResponse({"error": "invalid session_id"}, status_code=400)
    if confirm != session_archive.CONFIRM:
        return JSONResponse({"error": "a permanent delete requires ?confirm=DELETE",
                             "reason": "confirm_required"}, status_code=400)
    orch = get_orch()
    if not orch:
        return JSONResponse({"error": "not initialized"}, status_code=503)
    from agents.core.data_purge import purge_contract_denial

    denied = purge_contract_denial(source="api.sessions.delete", backup_first=True, memory=True, session_count=1)
    if denied is not None:
        return JSONResponse({"error": f"contract denied: {denied}", "reason": "contract_denied"}, status_code=403)
    try:
        # H262: the steps the lifecycle sweep's delete shares (session_archive.delete_leased).
        result = await (session_archive.delete_lineage(orch, session_id) if lineage
                        else session_archive.delete_leased(orch, session_id))
    except session_archive.SessionDeleteError as exc:
        gone = ({"deleted": exc.deleted, "backups": getattr(exc, "backups", []), "pruned": getattr(exc, "pruned", [])}
                if getattr(exc, "deleted", None) else {})
        said = exc.detail or ("the chat changed while it was being deleted, so it was kept; try again"
                              if exc.reason == "changed" else exc.reason.replace("_", " "))
        return JSONResponse({"error": said, "reason": exc.reason, **gone},
                            status_code=_DELETE_STATUS.get(exc.reason, 500))
    from agents.core.lifecycle_sweep import compact_after_delete

    await compact_after_delete(orch)
    return JSONResponse(result, headers=_NO_STORE)


_NO_STORE = {"Cache-Control": "no-store"}


def _presence_state(orch, session_id: str) -> tuple[str, str | None]:
    """Probe durable identity without creating a clock, loading history, or selecting a chat."""
    from agents.core.session_archive import _files, live_session_ids
    from agents.core.session_continuation import identity

    try:
        checkpoints = getattr(orch, "checkpoints", None)
        conn = getattr(checkpoints, "_conn", None)
        if conn is None:
            return "unknown", None
        with reading(checkpoints) as conn:
            row = conn.execute("SELECT 1 FROM sessions WHERE id=?", (session_id,)).fetchone()
            current = identity(conn, session_id) if row else None
        if row:
            return ("present", current[1]) if current and current[1] else ("unknown", None)
        if orch is not None and session_id in live_session_ids(orch):
            return "unknown", None
        # A detached transcript or archive can still mean this id is a session.
        for path in _files(session_id, None).values():
            try:
                path.stat()
            except FileNotFoundError:
                continue
            return "unknown", None
        return "missing", None
    except Exception:
        _log.warning("Session presence unavailable", exc_info=True)
        return "unknown", None


class SessionPresence(BaseModel):
    state: Literal["present", "missing", "unknown"]
    instance: str | None


@router.get("/sessions/{session_id}/presence", dependencies=[Depends(admin_guard)], response_model=SessionPresence)
async def get_session_presence(req: Request, session_id: str,
                               wait: int = Query(default=0, ge=0, le=20)):
    """Owner-only presence; a bounded wait wakes when durable identity is removed."""
    import asyncio

    from agents.core import session_archive

    if not is_valid_session_id(session_id):
        return JSONResponse({"error": "invalid session_id"}, status_code=400, headers=_NO_STORE)
    watcher = session_archive.watch_removal(session_id) if wait else None
    try:
        orch = get_orch()
        state, instance = await asyncio.to_thread(_presence_state, orch, session_id)
        if wait and state == "present" and watcher is not None:
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(watcher[1].wait(), wait)
            # Auth and store may have changed while this request was parked.
            await admin_guard(req)
            orch = get_orch()
            state, instance = await asyncio.to_thread(_presence_state, orch, session_id)
        return JSONResponse({"state": state, "instance": instance}, headers=_NO_STORE)
    finally:
        if watcher is not None:
            session_archive.unwatch_removal(session_id, watcher)


class SessionProjectRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    revision: str = Field(pattern=r"^[a-f0-9]{64}$")
    project_id: str | None = Field(pattern=r"^[A-Za-z0-9_-]{1,128}$")


class SessionBranchRequest(SessionProjectRequest):
    through_turn: StrictInt = Field(ge=0)
    request_id: str = Field(pattern=r"^[a-f0-9]{8}(-[a-f0-9]{4}){3}-[a-f0-9]{12}$")


async def _branch_response(session_id, body=None, success=200, *, expected_session_instance=None, from_turn=None):
    from agents.core.foreign_history import ForeignHistoryRefused
    from agents.core.session_branch import session_branch
    from agents.core.session_continuation import ContinuationRefused

    try:
        result = await session_branch(get_orch(), session_id, body,
                                      expected_session_instance=expected_session_instance, from_turn=from_turn)
        return JSONResponse(result, status_code=success, headers=_NO_STORE)
    except (ContinuationRefused, ForeignHistoryRefused) as exc:
        return JSONResponse({"error": exc.reason}, status_code=exc.status, headers=_NO_STORE)
    except Exception:
        return JSONResponse({"error": "branch_unavailable"}, status_code=503, headers=_NO_STORE)


@router.get("/sessions/{session_id}/branch", dependencies=[Depends(admin_guard)])
async def review_session_branch(session_id: str, expected_session_instance: str | None = None,
                                from_turn: Annotated[int | None, Query(ge=0, le=MAX_AROUND_TURN)] = None):
    """The messages a copy can end with, one page at a time: the newest, or those from message
    number ``from_turn`` on. ``revision`` covers the whole chat and is the same on every page."""
    return await _branch_response(session_id, expected_session_instance=expected_session_instance,
                                  from_turn=from_turn)


@router.post("/sessions/{session_id}/branch", dependencies=[Depends(admin_guard)], status_code=201)
async def copy_session_branch(session_id: str, body: SessionBranchRequest):
    return await _branch_response(session_id, body, 201)


@router.put("/sessions/{session_id}/project", dependencies=[Depends(admin_guard)])
async def move_session_project(session_id: str, body: SessionProjectRequest):
    return await _branch_response(session_id, body)


class SessionReadRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    revision: str = Field(pattern=r"^[a-f0-9]{64}$")
    read: bool


@router.put("/sessions/{session_id}/read-state", dependencies=[Depends(admin_guard)])
async def mark_session_reply(session_id: str, body: SessionReadRequest):
    from agents.core.foreign_history import ForeignHistoryRefused
    from agents.core.session_continuation import ContinuationRefused
    from agents.core.session_read_state import mark_reply

    try:
        return JSONResponse(await mark_reply(get_orch(), session_id, body), headers=_NO_STORE)
    except (ContinuationRefused, ForeignHistoryRefused) as exc:
        return JSONResponse({"error": exc.reason}, status_code=exc.status, headers=_NO_STORE)
    except Exception:
        return JSONResponse({"error": "read_state_unavailable"}, status_code=503, headers=_NO_STORE)


@router.get("/sessions/{session_id}/transcript", dependencies=[Depends(admin_guard)])
async def get_session_transcript(session_id: str, download: bool = False, references: bool = False,
                                 transfer: bool = False, read_state: bool = False,
                                 from_turn: Annotated[int | None, Query(ge=0, le=MAX_AROUND_TURN)] = None):
    """Preview or download retained user/assistant text with secret redaction.

    One page of at most 100 messages: the newest, or those from message number ``from_turn``
    on. ``earlier_turns`` counts the messages before the page (absent at the start of the
    chat); ``next_turn`` is where the next page starts (absent at its end). A ``transfer`` is
    never a page: it holds the messages the chat still loads, and is refused when those are
    more than a copy may hold."""
    from fastapi.responses import Response

    from agents.core.session_continuation import ContinuationRefused
    from agents.core.session_transcript import read_transcript

    orch = get_orch()
    if orch is None:
        return JSONResponse({"error": "not initialized"}, status_code=503, headers=_NO_STORE)
    try:
        if ((transfer and (references or from_turn is not None))
                or (read_state and (transfer or download or references))):
            raise ContinuationRefused("invalid_projection", 422)
        raw = await read_transcript(orch, session_id, references=references, transfer=transfer,
                                    read_state=read_state, page=not transfer, from_turn=from_turn)
    except ContinuationRefused as exc:
        return JSONResponse({"error": exc.reason}, status_code=exc.status, headers=_NO_STORE)
    except Exception:
        # Neither exception messages nor any partially redacted text may escape.
        return JSONResponse({"error": "transcript_unavailable"}, status_code=503, headers=_NO_STORE)
    headers = dict(_NO_STORE)
    if download:
        kind = "transfer" if transfer else "transcript"
        headers["Content-Disposition"] = f'attachment; filename="session-{session_id}-{kind}.json"'
    return Response(raw, media_type="application/json", headers=headers)


@router.get("/sessions/{session_id}/trajectories", dependencies=[Depends(admin_guard)])
async def get_session_trajectories(session_id: str, format: str = "sharegpt", completed_only: bool = False,
                                   jsonl: bool = False, limit: int = 1000):
    """H652 — the session's saved full turns (system, prompt, tool calls, tool results,
    reply) as training data: ``format=sharegpt`` (Hermes ``conversations`` of from/value)
    or ``format=messages`` (OpenAI chat rows for ``training/sft_grpo.py``).
    ``completed_only`` keeps the turns that ended on the model's own answer; ``jsonl``
    answers one row per line. Admin only — a tool result can carry what the owner read.
    Capture is opt-in (``NERVA_SAVE_TRAJECTORIES``), so ``capture_enabled`` says why a
    session may have none."""
    import asyncio

    from fastapi.responses import Response

    from agents.core import trajectory

    if not is_valid_session_id(session_id):
        return JSONResponse({"error": "invalid session_id"}, status_code=400)
    if format not in trajectory.FORMATS:
        return JSONResponse({"error": f"format must be one of {', '.join(trajectory.FORMATS)}"},
                            status_code=400)
    rows = await asyncio.to_thread(trajectory.export, session_id, fmt=format,
                                   completed_only=completed_only, limit=limit)
    if jsonl:
        return Response(trajectory.to_jsonl(rows), media_type="application/x-ndjson", headers=_NO_STORE)
    return JSONResponse({"session_id": session_id, "format": format, "count": len(rows),
                         "capture_enabled": trajectory.capture_enabled(), "trajectories": rows},
                        headers=_NO_STORE)


#: How many plans the recent list returns — the Decision Inbox shows a few, `nerva todo`
#: prints them all.
RECENT_PLANS = 20


@router.get("/sessions/todo", dependencies=[Depends(user_guard)])
async def get_recent_plans(req: Request):
    """H315 — the checklists the agent keeps, the one it most recently wrote or read
    first (each carries ``updated_at``, when its list last changed)."""
    from agents.core import todo_tool

    plans = todo_tool.TODOS.recent(RECENT_PLANS)
    from agents import web
    if not web._web_principal(req).admin:
        orch = get_orch()
        if orch is None:
            return JSONResponse({"error": "not initialized"}, status_code=503)
        import asyncio

        from agents.core.foreign_history import status
        plans = [plan for plan in plans if not (await asyncio.to_thread(
            status, orch.checkpoints, plan.get("session_id", ""))).tainted]
        if web._separated_guest(req):
            from agents.core.session_access import guest_may_read
            plans = [plan for plan in plans if await asyncio.to_thread(
                guest_may_read, orch.checkpoints, plan.get("session_id", ""))]
    return JSONResponse({"plans": plans}, headers=_NO_STORE)


@router.get("/sessions/{session_id}/todo", dependencies=[Depends(user_guard)])
async def get_session_plan(session_id: str, req: Request):
    """H315 — one session's checklist; a session with none answers an empty list."""
    if not is_valid_session_id(session_id):
        return JSONResponse({"error": "invalid session_id"}, status_code=400)
    from agents.core.foreign_history import http_owner_guard
    orch = get_orch()
    if not orch:
        return JSONResponse({"error": "not initialized"}, status_code=503)
    await http_owner_guard(orch.checkpoints, session_id, req)
    from agents.core import todo_tool

    return JSONResponse(todo_tool.TODOS.read(session_id), headers=_NO_STORE)


class BackgroundRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    action: Literal["start", "cancel", "dismiss"]
    expected_session_instance: str = Field(min_length=1)
    revision: str | None
    prompt: str | None = None
    agent: str = "jarvis"


@router.get("/sessions/background", dependencies=[Depends(owner_web_principal)])
async def background_results(session_id: str | None = None, expected_session_instance: str | None = None):
    import asyncio

    from agents.core import session_background as background

    if ((session_id is None) != (expected_session_instance is None)
            or (session_id is not None and (not is_valid_session_id(session_id) or not expected_session_instance))):
        return JSONResponse({"error": "Select an exact saved conversation."}, status_code=422, headers=_NO_STORE)
    orch = get_orch()
    if orch is None:
        return JSONResponse({"error": "not initialized"}, status_code=503, headers=_NO_STORE)
    try:
        result = await asyncio.to_thread(background.store.list_items, orch.checkpoints,
                                         session_id, expected_session_instance)
        return JSONResponse({**result, "scheduler_running": background.available(orch)}, headers=_NO_STORE)
    except background.HeartbeatRefused as exc:
        return JSONResponse({"error": str(exc)}, status_code=exc.status, headers=_NO_STORE)
    except (sqlite3.Error, OSError):
        return JSONResponse({"error": "Background results unavailable."}, status_code=503, headers=_NO_STORE)


@router.post("/sessions/{session_id}/background", dependencies=[Depends(owner_web_principal)])
async def change_background(session_id: str, body: BackgroundRequest):
    from agents.core import session_background as background

    if not is_valid_session_id(session_id):
        return JSONResponse({"error": "invalid session_id"}, status_code=400, headers=_NO_STORE)
    orch = get_orch()
    if orch is None:
        return JSONResponse({"error": "not initialized"}, status_code=503, headers=_NO_STORE)
    try:
        result = await background.change(orch, session_id, body.expected_session_instance,
                                         action=body.action, revision=body.revision,
                                         prompt=body.prompt, agent=body.agent)
        return JSONResponse(result, headers=_NO_STORE)
    except background.HeartbeatRefused as exc:
        return JSONResponse({"error": str(exc)}, status_code=exc.status, headers=_NO_STORE)
    except (sqlite3.Error, OSError):
        return JSONResponse({"error": "Check background work before retrying."}, status_code=503, headers=_NO_STORE)


class SessionHeartbeatRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expected_session_instance: str
    action: Literal["start", "pause", "resume", "clear"]
    revision: str | None
    prompt: str | None = None
    agent: str = "jarvis"
    interval_seconds: StrictInt | None = None
    limit: StrictInt | None = None


async def _session_heartbeat(session_id: str, req: Request, principal, *, expected_session_instance: str,
                             action: str = "status", revision: str | None = None,
                             prompt: str | None = None, agent: str = "jarvis",
                             interval_seconds: int | None = None, limit: int | None = None):
    from agents.core.foreign_history import http_owner_guard
    from agents.core.session_heartbeat import HeartbeatRefused, control

    if not is_valid_session_id(session_id):
        return JSONResponse({"error": "invalid session_id"}, status_code=400, headers=_NO_STORE)
    orch = get_orch()
    if orch is None:
        return JSONResponse({"error": "not initialized"}, status_code=503, headers=_NO_STORE)
    await http_owner_guard(orch.checkpoints, session_id, req)
    try:
        result = await control(orch, session_id, principal,
                               expected_session_instance=expected_session_instance,
                               action=action, revision=revision, prompt=prompt, agent=agent,
                               interval_seconds=interval_seconds, limit=10 if limit is None else limit)
    except HeartbeatRefused as exc:
        return JSONResponse({"error": str(exc)}, status_code=exc.status, headers=_NO_STORE)
    return JSONResponse(result, headers=_NO_STORE)


@router.get("/sessions/{session_id}/heartbeat")
async def get_session_heartbeat(session_id: str, req: Request,
                                principal: Annotated[Principal, Depends(owner_web_principal)],
                                expected_session_instance: str = Query(...)):
    return await _session_heartbeat(session_id, req, principal, expected_session_instance=expected_session_instance)


@router.post("/sessions/{session_id}/heartbeat")
async def change_session_heartbeat(session_id: str, body: SessionHeartbeatRequest, req: Request,
                                   principal: Annotated[Principal, Depends(owner_web_principal)]):
    return await _session_heartbeat(session_id, req, principal,
                                    expected_session_instance=body.expected_session_instance,
                                    action=body.action, revision=body.revision, prompt=body.prompt,
                                    agent=body.agent, interval_seconds=body.interval_seconds, limit=body.limit)


@router.get("/sessions/{session_id}/context", dependencies=[Depends(admin_guard)])
async def get_session_context(session_id: str, principal: Annotated[Principal, Depends(owner_web_principal)]):
    """H412 — the context meter: what fills the model's window for this conversation
    (system, tools, skills, memory, history, attachments), against the window and the
    compaction tiers of the policy the loop itself uses. Read-only; estimates."""
    if not is_valid_session_id(session_id):
        return JSONResponse({"error": "invalid session_id"}, status_code=400)
    orch = get_orch()
    if not orch:
        return JSONResponse({"error": "not initialized"}, status_code=503)
    from agents.core import session_runtime
    from agents.core.context_meter import MeterUnavailable, as_a_message_of, breakdown

    try:
        with (session_runtime.peek(orch, channel="web", session=session_id),
              as_a_message_of(orch, principal, session_id)):
            return JSONResponse(await breakdown(orch, session_id), headers=_NO_STORE)
    except MeterUnavailable as exc:
        return JSONResponse({"error": str(exc)}, status_code=409, headers=_NO_STORE)


class CheckoutNow(BaseModel):
    """A folder as it is when the view is read."""

    state: Literal["clean", "dirty", "missing", "unreadable", "not_read"]
    reason: str | None = None
    branch: str | None = None       # '' on a detached HEAD
    head: str | None = None
    changed: int | None = None
    untracked: int | None = None
    unpushed: int | None = None


class CheckoutReview(BaseModel):
    review_id: str
    title: str | None = None
    branch: str | None = None
    open_comments: int
    updated_at: float | None = None


class TouchedCheckout(BaseModel):
    path: str
    repo: str
    branch: str
    head: str
    child: str                      # the sub-agent that changed it, or ''
    folders: list[str]
    via: list[Literal["edit", "command", "unsure"]]
    first_at: float
    last_at: float
    now: CheckoutNow
    on_branch: bool                 # the folder is still on the branch that was changed
    reviewable: bool
    reviews: list[CheckoutReview]


class SessionCheckoutsResponse(BaseModel):
    session: str
    checkouts: list[TouchedCheckout]


@router.get("/sessions/{session_id}/checkouts", dependencies=[Depends(admin_guard)],
            response_model=SessionCheckoutsResponse)
async def get_session_checkouts(session_id: str):
    """D05 — the checkouts and branches this conversation and its sub-agents changed, each
    with what is in the folder now and the code reviews opened on that very folder and
    branch. Read-only: it changes no file, branch or review."""
    import asyncio

    if not is_valid_session_id(session_id):
        return JSONResponse({"error": "invalid session_id"}, status_code=400)
    orch = get_orch()
    if not orch:
        return JSONResponse({"error": "not initialized"}, status_code=503)
    from agents.core import session_checkouts

    from . import code_review

    def read() -> list[dict] | None:
        rows = session_checkouts.SessionCheckouts(orch).rows(session_id)
        if not rows:
            return [] if orch.checkpoints.session_row(session_id) else None
        try:
            reviews = code_review.reviews_by_checkout()
        except code_review.CodeReviewError:
            reviews = {}
        return session_checkouts.view(rows, refusal=code_review.checkout_refusal, reviews=reviews)

    found = await asyncio.to_thread(read)
    if found is None:
        return JSONResponse({"error": "session not found"}, status_code=404)
    return JSONResponse(SessionCheckoutsResponse(session=session_id, checkouts=found).model_dump(), headers=_NO_STORE)


async def _display_history(orch, checkpoints, sid, instance, *, owner):
    history = await orch.memory.get_history(sid, include_board_sources=owner)
    shown = history[-20:]
    if owner:
        from agents.core.memory.interrupted import for_display

        shown = await for_display(checkpoints, sid, instance, shown,
                                  queue=getattr(orch, "autonomy_queue", None))
        from agents.core import turn_events

        shown = await turn_events.for_display(checkpoints, sid, instance, shown,     # H194
                                              queue=getattr(orch, "autonomy_queue", None))
    from agents.core import reply_attachments

    return history, await reply_attachments.for_display(sid, shown, owner=owner)     # H580


@router.get("/sessions/{session_id}/view", dependencies=[Depends(user_guard)])
async def view_session(session_id: str, req: Request, expected_session_instance: str | None = None):
    """Display one durable session without selecting, resuming, or unarchiving it."""
    from agents import web
    from agents.core.chat_reconnect import running
    from agents.core.foreign_history import http_owner_guard
    from agents.core.memory.manager import RewindRefused
    from agents.core.session_continuation import (
        ContinuationRefused,
        current_instance,
        identity,
        prepare_session,
    )

    if not is_valid_session_id(session_id):
        return JSONResponse({"error": "invalid session_id"}, status_code=400, headers=_NO_STORE)
    orch = get_orch()
    if not orch:
        return JSONResponse({"error": "not initialized"}, status_code=503, headers=_NO_STORE)
    cp = getattr(orch, "checkpoints", None)
    if getattr(cp, "_conn", None) is None:
        error = component_unavailable("continuation_unavailable")
        error.headers.update(_NO_STORE)
        return error
    instance = current_instance(cp, session_id)
    if instance is None:
        return JSONResponse({"error": "session_not_found"}, status_code=404, headers=_NO_STORE)
    await http_owner_guard(cp, session_id, req)
    if (expected_session_instance is not None and expected_session_instance != instance
            or current_instance(cp, session_id) != instance):
        return JSONResponse({"error": "session_replaced"}, status_code=409, headers=_NO_STORE)
    try:
        # H140: a page that reopens while its reply is being written must not wait for that
        # reply. The running turn has loaded this history, so the saved rows are read as they are.
        writing = running(session_id, instance)
        async with contextlib.nullcontext(True) if writing else orch.turn_lease(session_id, reads=True) as acquired:
            if not acquired:
                raise ContinuationRefused("source_busy")
            with reading(cp) as conn:
                expected = identity(conn, session_id)
            if expected is None or expected[1] != instance:
                raise ContinuationRefused("session_replaced")
            # A cold rewind must validate its durable head before prepare_session sees it.
            async with orch.memory._lock:
                orch.memory._ensure_rewind_ready(session_id, activate=False)
            if not writing:
                await prepare_session(orch, session_id)
            owner = web._web_principal(req).admin
            _, shown = await _display_history(orch, cp, session_id, instance, owner=owner)
            if current_instance(cp, session_id) != instance:
                raise ContinuationRefused("session_replaced")
            await http_owner_guard(cp, session_id, req)
            with reading(cp) as conn:
                if identity(conn, session_id) != expected:
                    raise ContinuationRefused("session_replaced")
            return JSONResponse({"session": session_id, "session_instance": instance,
                                 "turns": shown}, headers=_NO_STORE)
    except RewindRefused:
        return JSONResponse({"error": "invalid_history"}, status_code=409, headers=_NO_STORE)
    except ContinuationRefused as exc:
        reason = "session_replaced" if exc.reason == "history_identity_changed" else exc.reason
        return JSONResponse({"error": reason}, status_code=exc.status, headers=_NO_STORE)


@router.get("/sessions/{session_id}/turns/{exchange}/events", dependencies=[Depends(admin_guard)])
async def turn_events_of(session_id: str, exchange: Annotated[str, Path(pattern=r"^[0-9a-f]{16}$")]):
    """H194: what one turn did, in order, each approval as it stands now."""
    from agents.core import turn_events
    from agents.core.session_continuation import current_instance

    if not is_valid_session_id(session_id):
        return JSONResponse({"error": "invalid session_id"}, status_code=400, headers=_NO_STORE)
    orch = get_orch()
    if not orch:
        return JSONResponse({"error": "not initialized"}, status_code=503, headers=_NO_STORE)
    cp = getattr(orch, "checkpoints", None)
    instance = current_instance(cp, session_id)
    kept = await turn_events.of_turn(cp, session_id, instance, exchange,
                                     queue=getattr(orch, "autonomy_queue", None)) if instance else None
    if kept is None:
        return JSONResponse({"error": "turn_not_found"}, status_code=404, headers=_NO_STORE)
    return JSONResponse(kept, headers=_NO_STORE)


class ReviseRequest(BaseModel):
    """``text`` is the question put another way; without it the stored one is asked again."""
    model_config = ConfigDict(extra="forbid")
    exchange: str = Field(pattern=r"^[0-9a-f]{16}$")
    text: str | None = Field(default=None, min_length=1, max_length=4096)
    expected_session_instance: str | None = Field(default=None, min_length=1, max_length=128)

    @field_validator("text")
    @classmethod
    def _not_blank(cls, value):
        if value is not None and not value.strip():
            raise ValueError("text must not be empty")
        return value


@router.post("/sessions/{session_id}/revise", dependencies=[Depends(admin_guard)], status_code=201)
async def revise_session(session_id: str, body: ReviseRequest, req: Request):
    """H194: go back to one question, in a copy that ends before it. The answer names the copy
    and the text to send there as an ordinary message; the original conversation is not touched."""
    from agents import web
    from agents.core.session_revision import RevisionRefused, revise

    if not is_valid_session_id(session_id):
        return JSONResponse({"error": "invalid session_id"}, status_code=400, headers=_NO_STORE)
    orch = get_orch()
    if not orch:
        return JSONResponse({"error": "not initialized"}, status_code=503, headers=_NO_STORE)
    try:
        made = await revise(orch, session_id, body.exchange, body.text, principal=web._web_principal(req),
                            expected_instance=body.expected_session_instance)
    except RevisionRefused as exc:
        return JSONResponse({"error": exc.reason, "detail": str(exc)}, status_code=exc.status, headers=_NO_STORE)
    return JSONResponse(made, status_code=201, headers=_NO_STORE)


@router.post("/sessions/resume", dependencies=[Depends(user_guard)])
async def resume_session(req: Request):
    try:
        body = await req.json()
    except Exception:
        body = {}
    sid = body.get("session_id") if isinstance(body, dict) else None
    title = body.get("title") if isinstance(body, dict) else None
    if not sid and title is not None:
        # H440 — resume by name: the newest member of the lineage that title names. A
        # caller who is not the owner resolves among native sessions only, as their list does.
        import asyncio

        from agents import web
        from agents.core.session_selectors import SessionSelectionError, resolve_title

        orch = get_orch()
        if not orch:
            return JSONResponse({"error": "not initialized"}, status_code=503)
        try:
            sid = await asyncio.to_thread(resolve_title, orch.checkpoints, title,
                                          native_only=not web._web_principal(req).admin,
                                          guest_only=web._separated_guest(req))
        except SessionSelectionError as exc:
            return JSONResponse({"error": exc.reason, **({"candidates": exc.candidates} if exc.candidates else {})},
                                status_code=exc.status)
    if not sid:
        return JSONResponse({"error": "session_id or title required"}, status_code=400)
    # AUD-5: reject anything that isn't an inert identifier before it can reach a
    # filesystem path (memory/persistence.py builds MEMORY_DIR / f"{sid}.json").
    if not is_valid_session_id(sid):
        return JSONResponse({"error": "invalid session_id"}, status_code=400)
    orch = get_orch()
    if not orch:
        return JSONResponse({"error": "not initialized"}, status_code=503)
    from agents.core.foreign_history import http_owner_guard
    from agents.core.session_continuation import current_instance
    instance = current_instance(orch.checkpoints, sid)
    await http_owner_guard(orch.checkpoints, sid, req)
    if current_instance(orch.checkpoints, sid) != instance:
        return JSONResponse({"error": "session_replaced"}, status_code=409, headers=_NO_STORE)
    from agents.core.foreign_history import ForeignHistoryRefused
    from agents.core.session_continuation import ContinuationRefused

    try:
        ok = await orch.memory.resume_session(sid)
    except (ContinuationRefused, ForeignHistoryRefused) as exc:  # history cannot be restored
        return JSONResponse({"error": exc.reason}, status_code=exc.status)
    if not ok:
        return JSONResponse({"error": f"session '{sid}' not found"}, status_code=404)
    orch.session_id = sid
    checkpoints = getattr(orch, "checkpoints", None)
    if checkpoints is not None:
        _keep(checkpoints, sid)   # H218: resuming an archived chat brings it back (H262: pin kept, kept_at stamped)
    from agents import web
    owner = web._web_principal(req).admin
    history, shown = await _display_history(orch, checkpoints, sid, instance, owner=owner)
    if instance and current_instance(orch.checkpoints, sid) != instance:
        return JSONResponse({"error": "session_replaced"}, status_code=409, headers=_NO_STORE)
    from agents.core.memory.recap import render_recap

    # H441 — the recap is rendered from the stored turns, never by a model; "turns"
    # stays the last 20 turns with optional owner-only display fragments.
    return JSONResponse({"ok": True, "session": sid, "turns": shown,
                         **({"session_instance": instance} if instance else {}),
                         "recap": render_recap(history)}, headers=_NO_STORE)


class ContinueSessionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    source_session_id: str
    request_id: UUID

    @field_validator("source_session_id")
    @classmethod
    def valid_source(cls, value):
        if not is_valid_session_id(value):
            raise ValueError("invalid session_id")
        return value


class WorktreeSessionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
    session_id: str | None = Field(default=None, pattern=_SESSION_ID)
    base: str | None = Field(default=None, min_length=1, max_length=240)
    fetch: StrictBool = False


@router.post("/sessions/worktree", dependencies=[Depends(owner_web_principal)])
async def worktree_session(body: WorktreeSessionRequest):
    """H474: ``nerva chat -w NAME``. The conversation that works in this git worktree of the project; both are
    made when they are not there. The hub's current conversation stays where it is."""
    from agents.core.session_continuation import ContinuationRefused, prepare_session
    from agents.core.worktree_commands import REFUSED, enter, refused_text

    orch = get_orch()
    if not orch:
        return JSONResponse({"error": "not initialized"}, status_code=503)
    wanted = {"base": body.base, "ask_remote": body.fetch}
    try:
        if body.session_id is None:
            made = await enter(orch, None, body.name, **wanted)
        else:
            await prepare_session(orch, body.session_id)
            async with orch.turn_lease(body.session_id) as acquired:      # not under a turn that is running
                if not acquired:
                    return JSONResponse({"error": "session_busy"}, status_code=409, headers=_NO_STORE)
                made = await enter(orch, body.session_id, body.name, **wanted)
    except ContinuationRefused as exc:
        return JSONResponse({"error": exc.reason}, status_code=exc.status, headers=_NO_STORE)
    except REFUSED as exc:
        return JSONResponse({"error": "worktree_refused", "detail": refused_text(exc)[:600]}, status_code=409, headers=_NO_STORE)
    return JSONResponse(made, headers=_NO_STORE)


@router.post("/sessions/continue", dependencies=[Depends(admin_guard)])
async def continue_session(body: ContinueSessionRequest):
    from agents.core.session_continuation import ContinuationRefused, create_continuation
    orch = get_orch()
    if not orch:
        return JSONResponse({"error": "not initialized"}, status_code=503)
    try:
        result = await create_continuation(orch, body.source_session_id, str(body.request_id))
    except ContinuationRefused as exc:
        return JSONResponse({"error": exc.reason}, status_code=exc.status)
    return JSONResponse(result, status_code=201)
