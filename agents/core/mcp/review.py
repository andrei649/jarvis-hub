"""review.py — look at an MCP server before it is saved, then install exactly that (H548, H549).

Adding a server used to save it first; what it offers showed only after "connect". A
**review** turns that round:

1. :meth:`ReviewDesk.begin` takes a server definition (a confirmed catalog plan, an install
   link's, or one the owner typed) that already passed the launch validator. Nothing is
   saved. Typed secrets and a sign-in are held in memory (``catalog.stage``).
2. :meth:`ReviewDesk.probe` starts the server, or connects to it, outside the manager's
   servers (no turn is offered it), lists every tool, stops it, and reports each tool: what
   it says it does, whether the server marks it read-only, what the definition scan found
   (H555) and what it costs in the prompt. ``listing`` is a digest of the whole offer.
3. :meth:`ReviewDesk.install` takes the names the owner chose from that listing. It connects
   the server as it will be saved and refuses unless the server still offers exactly what
   was shown and the chosen tools are exactly what a turn would get. Only then are the
   secrets stored, the server registered and the configuration saved. A failure at any step
   leaves the hub as it was: no server, no saved row, no stored secret.

A tool the scan flagged cannot be chosen. The choice is saved as exact names
(``tools_selected``), so a tool the server adds later stays hidden. The same three steps,
with ``target`` set, choose again among the tools of an installed server; a failure then
leaves its earlier choice. A review ends after :data:`REVIEW_TTL` seconds, with the hub, or
when the owner cancels it, also while the server is being asked; a sign-in made for it is then
revoked and forgotten.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import secrets
import time
import weakref
from collections.abc import Callable, Coroutine
from contextlib import suppress
from dataclasses import dataclass, field
from typing import Any

from agents.core.mcp import catalog, manage
from agents.core.mcp.client import MCPManager, MCPServer, new_grant_id, selection_problem
from agents.core.mcp.http_transport import TRANSPORT_STREAMABLE_HTTP
from agents.core.mcp.model_bridge import MAX_DESCRIPTION_CHARS
from agents.core.mcp.resources import warm_cleaner
from agents.core.resilience import get_circuit_breaker

logger = logging.getLogger("jarvis.mcp.review")

REVIEW_TTL = 15 * 60
MAX_REVIEWS = 8
#: A description is shown whole up to here; past it the row says it was cut.
SHOWN_DESCRIPTION_CHARS = 4000
SHOWN_ARGUMENTS = 60

STATE_READY, STATE_SIGN_IN, STATE_FAILED = "ready", "sign_in", "failed"
#: A remote server's refusals that a sign-in may answer.
_SIGN_IN_REASONS = frozenset({"oauth_required", "reauth_required", "unauthorized"})


class ReviewError(Exception):
    """A refused step, with a stable ``reason`` and what the answer carries besides it."""

    def __init__(self, reason: str, message: str, status: int = 409, **extra: Any) -> None:
        super().__init__(message)
        self.reason, self.message, self.status, self.extra = reason, message, status, extra


@dataclass
class Review:
    id: str
    server: str
    kind: str                             # catalog | link | typed | installed
    row: dict                             # the saved form, without a tool choice
    suggest: Callable[[str], bool]        # which tools start ticked
    target: MCPServer | None = None       # the installed server, when it is one
    plan: dict | None = None              # what the owner confirmed (catalog, link)
    expires: float = 0.0
    state: str = STATE_FAILED
    reason: str | None = "not_checked"
    failure: dict | None = None           # manage.explain: class, message, what to do
    output: list[str] = field(default_factory=list)
    tools: list[dict] = field(default_factory=list)
    listing: str | None = None
    unusable: int = 0
    connect_ms: int | None = None
    protocol: str | None = None
    raw_keys: list[str] = field(default_factory=list)
    trust: str = "read-only"
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    asking: asyncio.Task | None = None    # the server is being started and asked; a cancel ends it
    cancelled: bool = False

    def payload(self) -> dict:
        return {
            "id": self.id, "server": self.server, "kind": self.kind, "state": self.state,
            "transport": self.row.get("transport"), "auth": self.row.get("auth", "none"),
            "trust": self.trust, "reason": self.reason,
            "failure": self.failure, "output": list(self.output),
            "tools": [dict(row) for row in self.tools], "listing": self.listing,
            "tools_unusable": self.unusable, "connect_ms": self.connect_ms, "protocol": self.protocol,
            "holds_keys": list(self.raw_keys),
            "expires_in": max(0, int(self.expires - time.monotonic())),
        }


def listing_digest(offered: dict[str, str]) -> str:
    return hashlib.sha256(json.dumps(sorted(offered.items())).encode("utf-8", "replace")).hexdigest()


def prompt_tokens(tool) -> int:
    """About what offering *tool* costs a turn's prompt: its name, description and schema."""
    from agents.core.llm.tokenizer import estimate_tokens

    return estimate_tokens(json.dumps({
        "name": tool.provider_name, "description": str(tool.description or "")[:MAX_DESCRIPTION_CHARS],
        "parameters": tool.input_schema}, ensure_ascii=False, default=str))


def _sendable(text: Any) -> str:
    """*text* as an answer can carry it: half a surrogate pair is legal in a server's JSON and
    has no UTF-8 form. A name changed here is no name of the server's, so it is never installed."""
    return str(text).encode("utf-8", "replace").decode("utf-8")


def _tool_row(srv: MCPServer, tool, suggest: Callable[[str], bool], *, installed: bool) -> dict:
    findings = srv.quarantine_reasons(tool)
    shown = str(tool.description or "")
    schema = tool.input_schema if isinstance(tool.input_schema, dict) else {}
    properties = schema.get("properties")
    names = [_sendable(n)[:120] for n in properties] if isinstance(properties, dict) else []
    callable_now = srv._trust_denial(tool.name) is None
    return {
        "name": _sendable(tool.name), "description": shown[:SHOWN_DESCRIPTION_CHARS],
        "description_cut": len(shown) > SHOWN_DESCRIPTION_CHARS,
        "arguments": names[:SHOWN_ARGUMENTS], "arguments_more": max(0, len(names) - SHOWN_ARGUMENTS),
        "read_only": tool.read_only, "utility": tool.utility, "findings": findings,
        "digest": tool.definition_digest, "prompt_tokens": prompt_tokens(tool),
        # At the read-only tier a call to a tool the server does not mark read-only is refused.
        "callable": callable_now,
        # For an installed server: what it offers now.
        "suggested": not findings and (installed or callable_now) and bool(suggest(tool.name)),
    }


_DESKS: weakref.WeakKeyDictionary[Any, ReviewDesk] = weakref.WeakKeyDictionary()


def desk_for(manager) -> ReviewDesk:
    desk = _DESKS.get(manager)
    if desk is None:
        desk = _DESKS[manager] = ReviewDesk(manager)
    return desk


def staged_server(manager, name: str) -> MCPServer | None:
    """The server under review as *name* for *manager*, if there is one."""
    try:
        desk = _DESKS.get(manager)
    except TypeError:                            # not a manager that can have a desk
        return None
    return desk.staged(name) if desk is not None else None


class ReviewDesk:
    """The reviews under way for one hub's MCP manager."""

    def __init__(self, manager) -> None:
        # The desk lives as long as its manager (:data:`_DESKS`), so it must not keep it alive.
        self._manager = weakref.ref(manager)
        self.reviews: dict[str, Review] = {}
        self._changing = asyncio.Lock()
        self._sweeper: asyncio.TimerHandle | None = None

    @property
    def manager(self) -> MCPManager:
        return self._manager()

    # ── opening and closing ─────────────────────────────────────────────────

    def get(self, review_id: str) -> Review:
        review = self.reviews.get(review_id)
        if review is None or review.expires <= time.monotonic():
            raise _ended()
        return review

    def staged(self, name: str) -> MCPServer | None:
        """The server under review as *name* (a sign-in needs its address), or None."""
        for review in self.reviews.values():
            if review.server == name and review.target is None and review.expires > time.monotonic():
                return self._server(review.row)
        return None

    async def begin(self, row: dict, *, kind: str, values: dict[str, str] | None = None,
                    suggest: Callable[[str], bool] = lambda name: True,
                    target: MCPServer | None = None, plan: dict | None = None) -> Review:
        """Open a review of *row* (a saved-form server entry). An earlier one of the same
        server is closed first."""
        name = row["name"]
        async with self._changing:
            await self._sweep()
            for old in [r for r in self.reviews.values() if r.server == name]:
                await self._close(old)
            while len(self.reviews) >= MAX_REVIEWS:
                idle = [r for r in self.reviews.values() if not r.lock.locked()]
                if not idle:
                    raise ReviewError("too_many_reviews", "too many servers are being checked", 429)
                await self._close(idle[0])
            review = Review(id=secrets.token_urlsafe(16), server=name, kind=kind,
                            row={k: v for k, v in row.items() if not k.startswith("tools_")},
                            suggest=suggest, target=target, plan=plan, trust=row["trust"],
                            expires=time.monotonic() + REVIEW_TTL)
            if target is None:
                catalog.stage(name, values)
            self.reviews[review.id] = review
            self._sweep_later(REVIEW_TTL + 1)
            return review

    async def cancel(self, review_id: str) -> None:
        """End a review. What the hub is asking the server for it is given up first; an install
        past its last check finishes, and is then no review any more (404)."""
        async with self._changing:
            review = self.get(review_id)
            if review.asking is not None and review.asking.cancel():
                review.cancelled = True
            async with review.lock:              # the server it started is stopped by then
                pass
            await self._close(self.get(review_id))

    async def _ask(self, review: Review, work: Coroutine[Any, Any, None]) -> None:
        """Run *work*, which :meth:`cancel` may end."""
        review.asking = asyncio.ensure_future(work)
        try:
            await review.asking
        except asyncio.CancelledError:
            caller = asyncio.current_task()
            if not review.cancelled or (caller is not None and caller.cancelling()):
                raise                            # the caller itself is being stopped
        finally:
            review.asking = None
        if review.cancelled:
            raise _ended()

    async def _close(self, review: Review) -> None:
        if review.lock.locked():
            raise ReviewError("review_busy", "this server is being checked or installed right now; wait for it")
        async with review.lock:
            self.reviews.pop(review.id, None)
            if review.target is not None:
                return
            from agents.core.mcp import oauth_client

            # Still staged: a sign-in made for the review is revoked, and its tokens go.
            try:
                await oauth_client.sign_out(review.server, forget=True)
            except Exception as exc:
                logger.warning("MCP review: sign-out failed (type=%s)", type(exc).__name__)
            finally:
                catalog.unstage(review.server)

    async def _sweep(self) -> None:
        for review in [r for r in self.reviews.values() if r.expires <= time.monotonic()]:
            with suppress(ReviewError):          # busy: the next pass takes it
                await self._close(review)

    def _sweep_later(self, delay: float) -> None:
        if self._sweeper is not None:
            self._sweeper.cancel()
        loop = asyncio.get_running_loop()

        async def run() -> None:
            async with self._changing:
                await self._sweep()
            if self.reviews:
                self._sweep_later(60.0)

        self._sweeper = loop.call_later(delay, lambda: loop.create_task(run()))

    # ── looking ─────────────────────────────────────────────────────────────

    def _server(self, row: dict, target: MCPServer | None = None) -> MCPServer:
        """The server *row* loads as: what is looked at is what a restart would read. Headers
        are never saved, so an installed server's are taken from it."""
        parser = MCPManager()
        parser.load_from_config([row])
        srv = parser.servers[row["name"]]
        if target is not None:
            srv.headers = dict(target.headers)
        return self.manager._adopt(srv)

    async def _connect(self, srv: MCPServer) -> bool:
        await warm_cleaner()
        if srv.transport == TRANSPORT_STREAMABLE_HTTP:
            # The owner asks now: an open breaker must not answer in the endpoint's place.
            get_circuit_breaker(f"http_client:mcp:{srv.name}").record_success()
        self.manager.under_review.append(srv)
        return await srv.connect()

    async def _stop(self, srv: MCPServer) -> None:
        try:
            await srv.close()
        finally:
            with suppress(ValueError):
                self.manager.under_review.remove(srv)

    async def probe(self, review_id: str, *, trust: str | None = None) -> Review:
        review = self.get(review_id)
        if review.lock.locked():
            raise ReviewError("review_busy", "this server is being checked or installed right now; wait for it")
        async with review.lock:
            review.trust = trust or review.trust
            await self._ask(review, self._look(review))
        return review

    async def _look(self, review: Review) -> None:
        review.state, review.reason = STATE_FAILED, "connect_failed"
        review.tools, review.listing, review.unusable, review.connect_ms = [], None, 0, None
        review.failure, review.output = None, []
        # A look asks nothing of the owner or the model on the server's behalf.
        srv = self._server({**review.row, "trust": review.trust, "sampling": None, "elicitation": False},
                           review.target)
        if self.manager.host is not None:
            srv.host = self.manager.host.for_test()
        started = time.monotonic()
        try:
            if not await self._connect(srv):
                review.reason = srv.last_error or "connect_failed"
                remote = srv.transport == TRANSPORT_STREAMABLE_HTTP
                review.state = STATE_SIGN_IN if remote and review.reason in _SIGN_IN_REASONS else STATE_FAILED
                review.raw_keys = list(srv.raw_credentials)
                review.failure = _failure(srv)
                review.output = await asyncio.to_thread(manage.output_tail, srv)
                return
            review.connect_ms = int((time.monotonic() - started) * 1000)
            review.protocol, review.raw_keys = srv.protocol_version, list(srv.raw_credentials)
            tools, review.unusable = srv.all_tools(), srv.tools_unusable
            listing = listing_digest(srv.listed_definitions)
            review.tools = await asyncio.to_thread(
                lambda: [_tool_row(srv, tool, review.suggest, installed=review.target is not None) for tool in tools])
            review.listing, review.state, review.reason = listing, STATE_READY, None
        finally:
            await self._stop(srv)

    # ── installing ──────────────────────────────────────────────────────────

    async def install(self, review_id: str, *, listing: str, tools: list[str], trust: str | None,
                      save: Callable[[], Any], held: Callable[[str], bool] = lambda name: False) -> dict:
        review = self.get(review_id)
        if review.lock.locked():
            raise ReviewError("review_busy", "this server is being checked or installed right now; wait for it")
        async with review.lock:
            self.get(review_id)
            chosen = self._chosen(review, listing, tools)
            trust = trust or review.trust
            row = {**review.row, "trust": trust, "tools_selected": chosen}
            srv = self._server(row, review.target)
            stored = sorted(n.rsplit(".", 1)[-1] for n in catalog.staging(review.server) or {}
                            if review.target is None and n.startswith(catalog.SECRET_PREFIX))
            keep = False
            try:
                await self._ask(review, self._confirm(review, srv, chosen))
                if review.target is None:
                    self._commit_new(review, srv, save, held)
                    keep = True
                else:
                    self._commit_choice(review, srv, save)
            finally:
                if keep:
                    self.manager.under_review.remove(srv)
                else:
                    await self._stop(srv)
            self.reviews.pop(review.id, None)
            if review.target is not None:
                await self._relist(review.target)
            tokens = sum(t["prompt_tokens"] for t in review.tools if t["name"] in set(chosen))
            return {"server": review.server, "tools": chosen, "tools_count": len(chosen),
                    "tools_offered": len(review.tools), "prompt_tokens": tokens, "trust": trust,
                    "secrets_stored": stored,
                    "connected": (review.target or srv).is_connected()}

    @staticmethod
    def _chosen(review: Review, listing: str, tools: list[str]) -> list[str]:
        if review.listing is None:
            raise ReviewError("not_checked", "the server's tools were not listed yet; check it first")
        if not isinstance(listing, str) or listing != review.listing:
            raise ReviewError("tools_changed", "this is not the list of tools that was last shown",
                              review=review.payload())
        problem = selection_problem(tools)
        if problem == "too_many_tools":
            raise ReviewError(problem, "choose at most 512 tools: each one costs prompt space", 400)
        if problem:
            raise ReviewError(problem, "tools must be a list of tool names", 400)
        rows = {row["name"]: row for row in review.tools}
        unknown = sorted(set(tools) - set(rows))
        if unknown:
            raise ReviewError("unknown_tool", f"the server offers no tool named {_named(unknown)}", 400, tools=unknown)
        unsafe = {name: rows[name]["findings"] for name in tools if rows[name]["findings"]}
        if unsafe:
            raise ReviewError("unsafe_tool", "a tool whose definition failed the scan cannot be installed: "
                              + _named(sorted(unsafe)), findings=unsafe)
        return list(dict.fromkeys(tools))

    async def _confirm(self, review: Review, srv: MCPServer, chosen: list[str]) -> None:
        """The server as it will run still offers what was shown, and a turn would get exactly
        *chosen* from it."""
        if not await self._connect(srv):
            failure = _failure(srv)
            raise ReviewError("install_failed", f"nothing was saved. {failure['message']} {failure['fix']}", 502,
                              detail=failure["reason"], failure=failure)
        if listing_digest(srv.listed_definitions) != review.listing:
            await self._stop(srv)
            await self._look(review)
            raise ReviewError("tools_changed", "the server's tools changed since you saw them; nothing was "
                              "saved, choose again", review=review.payload())
        got = {tool.name for tool in srv.all_tools() if not srv.quarantined(tool)}
        if got != set(chosen):
            raise ReviewError("tool_set_differs", "the server does not give exactly the tools you chose; "
                              "nothing was saved", missing=sorted(set(chosen) - got), extra=sorted(got - set(chosen)))

    def _commit_new(self, review: Review, srv: MCPServer, save: Callable[[], Any],
                    held: Callable[[str], bool]) -> None:
        """Store, register and save, with no pause between them, or put everything back."""
        manager, name = self.manager, review.server
        if name in manager.servers or name in manager._saved_closing or held(name):
            raise ReviewError("name_taken", f"an MCP server named '{name}' was added meanwhile; it is never "
                              "overwritten")
        if not srv.is_connected() or srv._halted():
            raise ReviewError("install_failed", "the server stopped while it was being installed; nothing was "
                              "saved", 502, detail=srv._halted() or srv.last_error or "transport_lost")
        try:
            undo = catalog.commit_staged(name)
        except Exception as exc:
            logger.warning("MCP install: the store refused the server's values (type=%s)", type(exc).__name__)
            raise ReviewError("secret_store_unavailable", "the hub's secret store did not take the keys; "
                              "nothing was saved", 503) from exc
        srv.wanted = True
        srv.grant_id = new_grant_id()     # H150: whatever was approved for a predecessor of this name ended
        manager.register(srv)
        try:
            _written(save())
        except Exception as exc:
            manager.servers.pop(name, None)
            srv.wanted = False
            try:
                undo()
            except Exception as left:
                logger.warning("MCP install: the store kept the server's values (type=%s)", type(left).__name__)
                raise ReviewError("not_saved", "the hub could not save its MCP servers, and what was typed for "
                                  "this one could not be deleted from its secret store again. Check that the hub "
                                  "can write its data folder, then install again", 503,
                                  incomplete=["secrets_removed"]) from exc
            raise _not_saved(exc) from exc

    def _commit_choice(self, review: Review, srv: MCPServer, save: Callable[[], Any]) -> None:
        live = review.target
        if self.manager.servers.get(review.server) is not live:
            raise ReviewError("server_changed", "this server was removed or replaced meanwhile; nothing was saved")
        # Like an edit, another choice ends the approval cards and consents given before it (H150).
        srv.grant_id = new_grant_id()
        srv.imported = ""                  # looked at and chosen from here: no longer only imported
        fields = ("tools_selected", "tools_allow", "tools_deny", "trust", "grant_id", "imported")
        before = {key: getattr(live, key) for key in fields}
        for key in fields:
            setattr(live, key, getattr(srv, key))
        try:
            _written(save())
        except Exception as exc:
            for key, value in before.items():
                setattr(live, key, value)
            raise _not_saved(exc) from exc
        live.revoke_consent()

    async def _relist(self, live: MCPServer) -> None:
        """A connected server's tools follow the new choice at once; one that cannot list them
        is stopped for the supervisor to bring back (:meth:`MCPServer.refresh_tools`)."""
        if live.is_connected():
            await live.refresh_tools()


def _ended() -> ReviewError:
    return ReviewError("review_not_found", "this review ended; start again", 404)


def _named(names: list[str]) -> str:
    return ", ".join(repr(name[:80]) for name in names[:8]) + (f" and {len(names) - 8} more" if len(names) > 8 else "")


def _failure(srv: MCPServer) -> dict:
    return manage.explain(srv.last_error or "connect_failed", srv.failure_detail, unset=manage.unset_secrets(srv))


def _written(saved: Any) -> None:
    """``settings_db.put_category``'s answer: a list left out of the store was not saved."""
    if isinstance(saved, tuple) and saved and not saved[0]:
        raise RuntimeError("not_written")


def _not_saved(exc: Exception) -> ReviewError:
    logger.warning("MCP configuration could not be saved (type=%s)", type(exc).__name__)
    return ReviewError("not_saved", "the hub could not save its MCP servers; nothing was changed", 503)
