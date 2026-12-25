"""The other side of ACP: Nerva as the host of somebody else's agent (H421).

:mod:`.server` makes Nerva an agent inside an editor. Here Nerva stands where the editor stands: it speaks to a
program that has an agent loop of its own (Codex, Claude Code, Gemini CLI, OpenCode and others have an ACP mode)
over the program's stdin and stdout, gives it one task, and turns what it reports into Nerva's own events.

* :func:`project` is that translation. An update has a bounded meaning here or none; nothing of it is run,
  followed as an address, or shown as Nerva's own words.
* The program gets **nothing** of the hub: no file access through the protocol (the hub is not confined and the
  program is, so a file written on its behalf could be led out of its folder), no terminal, no MCP server.
* When the program asks for permission, :class:`AgentHost` asks the function it was given, and answers with the
  option for this one time. "Always" is never chosen: what is remembered in the program, the owner cannot see
  or take back here.

* What the program writes reaches the hub as text that can be stored: an emoji cut between two messages is put together.

Standard library only, as the rest of this package.
"""
from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

from ..whole_text import whole_text
from . import PROTOCOL_VERSION
from .jsonrpc import METHOD_NOT_FOUND, ConnectionClosed, JsonRpcConnection, RpcError

logger = logging.getLogger("nerva.acp.client")

HANDSHAKE_SECONDS = 60.0
CANCEL_SECONDS = 2.0
MAX_TEXT = 200_000
MAX_TITLE = 300
MAX_PLACES = 8
MAX_PLAN = 30
MAX_TOOLS = 2_000
#: What an agent calls its own tools (``ToolKind``). Any other word is ``other``.
TOOL_KINDS = ("read", "edit", "delete", "move", "search", "execute", "think", "fetch", "switch_mode")
_STATUS = {"pending": "tool_requested", "in_progress": "tool_started", "completed": "tool_result", "failed": "tool_failed"}
#: The protocol's error for "sign in first".
AUTH_REQUIRED = -32000

ALLOW, REJECT, CANCELLED = "allow", "reject", "cancelled"


class AgentRefused(RuntimeError):
    """The program could not be used as an agent. ``reason`` is a fixed word."""

    def __init__(self, reason: str, detail: str = "") -> None:
        super().__init__(detail or reason)
        self.reason = reason
        self.detail = detail


@dataclass(frozen=True)
class Event:
    """One thing the agent said or did, in Nerva's words: ``text``, ``thought``, ``tool``, ``plan`` or ``usage``."""

    kind: str
    text: str = ""
    event: str = ""                      # of a tool: tool_requested, tool_started, tool_result, tool_failed
    tool: str = ""                       # its kind, one of TOOL_KINDS or "other"
    call_id: str = ""
    places: tuple[str, ...] = ()
    steps: tuple[tuple[str, str], ...] = ()          # of a plan: (what, pending | in_progress | completed)
    used: int = 0
    window: int = 0
    cost_usd: float | None = None


def _line(value: object, limit: int = MAX_TITLE) -> str:
    """*value* as one line of plain text."""
    if not isinstance(value, str):
        return ""
    return " ".join("".join(ch if ch.isprintable() else " " for ch in value[: limit * 4]).split())[:limit]


def _text(content: object) -> str:
    if isinstance(content, dict) and content.get("type") == "text" and isinstance(content.get("text"), str):
        return content["text"]
    return ""


def _count(value: object) -> int:
    return value if type(value) is int and 0 <= value < 1 << 50 else 0


def tool_kind(value: object) -> str:
    return value if value in TOOL_KINDS else "other"


def project(update: object) -> Event | None:
    """An ACP ``session/update`` as Nerva's event. None for one that has no meaning here: a command list, a mode,
    the replay of the owner's own words, and whatever a later version of the protocol adds."""
    if not isinstance(update, dict):
        return None
    kind = update.get("sessionUpdate")
    if kind in ("agent_message_chunk", "agent_thought_chunk"):
        text = _text(update.get("content"))
        return Event("text" if kind == "agent_message_chunk" else "thought", text[:MAX_TEXT]) if text else None
    if kind in ("tool_call", "tool_call_update"):
        call_id = _line(update.get("toolCallId"), 80)
        status = update.get("status") or ("pending" if kind == "tool_call" else "")
        event = _STATUS.get(status, "") if isinstance(status, str) else ""
        if not call_id or not (event or update.get("title") or update.get("kind")):
            return None
        rows = update.get("locations")
        places = tuple(_line(row.get("path"), MAX_TITLE) for row in rows[:MAX_PLACES] if isinstance(row, dict)) if isinstance(rows, list) else ()
        return Event("tool", _line(update.get("title")), event or "tool_started", tool_kind(update.get("kind")), call_id,
                     tuple(place for place in places if place))
    if kind == "plan":
        rows = update.get("entries")
        steps = tuple((_line(row.get("content"), 200), row.get("status") if row.get("status") in ("pending", "in_progress", "completed") else "pending")
                      for row in rows[:MAX_PLAN] if isinstance(row, dict)) if isinstance(rows, list) else ()
        steps = tuple(step for step in steps if step[0])
        return Event("plan", steps=steps) if steps else None
    if kind == "usage_update":
        cost = update.get("cost") if isinstance(update.get("cost"), dict) else {}
        amount = cost.get("amount")
        usd = float(amount) if cost.get("currency") == "USD" and type(amount) in (int, float) and 0 <= amount < 1e6 else None
        return Event("usage", used=_count(update.get("used")), window=_count(update.get("size")), cost_usd=usd)
    return None


@dataclass(frozen=True)
class Ask:
    """What the agent wants to be allowed to do."""

    title: str
    tool: str
    call_id: str
    places: tuple[str, ...] = ()
    command: str = ""


def _command(raw: object) -> str:
    """The command of a call as the agent gives it: a text, or a list of words."""
    value = raw.get("command", raw.get("cmd")) if isinstance(raw, dict) else None
    if isinstance(value, list):
        value = " ".join(item for item in value if isinstance(item, str))
    return _line(value, 1_000)


@dataclass
class Outcome:
    """How one task ended. ``stop`` is the protocol's word: end_turn, max_tokens, max_turn_requests, refusal, cancelled."""

    stop: str
    text: str = ""
    events: dict[str, int] = field(default_factory=dict)
    usage: Event | None = None


class AgentHost:
    """One program that speaks ACP. *folder* is the only folder it is told of; *seen* hears each event in order;
    *ask* answers ``allow``, ``reject`` or ``cancelled`` for a permission."""

    def __init__(self, reader: Any, writer: Any, *, folder: Path, seen: Callable[[Event], None],
                 ask: Callable[[Ask], Awaitable[str]]) -> None:
        self._folder, self._seen, self._ask = folder, seen, ask
        self._link = JsonRpcConnection(reader, writer, on_request=self._requested, on_notification=self._told)
        self._serving: asyncio.Task | None = None
        self._session = ""
        self._outcome = Outcome("")
        self._known: dict[str, Event] = {}
        self._half: dict[str, str] = {}
        self.name = self.version = ""

    async def __aenter__(self) -> AgentHost:
        self._serving = asyncio.ensure_future(self._link.serve())
        return self

    async def __aexit__(self, *_exc: object) -> None:
        if self._serving is not None:
            self._serving.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await self._serving

    async def open(self) -> None:
        """The handshake and a session in *folder*. :class:`AgentRefused` says why there is none."""
        try:
            hello = await self._link.request("initialize", {
                "protocolVersion": PROTOCOL_VERSION,
                "clientCapabilities": {"fs": {"readTextFile": False, "writeTextFile": False}, "terminal": False},
                "clientInfo": {"name": "nerva", "title": "Nerva", "version": "1"},
            }, timeout=HANDSHAKE_SECONDS)
            if not isinstance(hello, dict) or hello.get("protocolVersion") != PROTOCOL_VERSION:
                raise AgentRefused("other_protocol", f"it speaks another version of the protocol than {PROTOCOL_VERSION}")
            info = hello.get("agentInfo") if isinstance(hello.get("agentInfo"), dict) else {}
            self.name, self.version = _line(info.get("title") or info.get("name"), 80), _line(info.get("version"), 40)
            made = await self._link.request("session/new", {"cwd": str(self._folder), "mcpServers": []}, timeout=HANDSHAKE_SECONDS)
        except RpcError as exc:
            if exc.code == AUTH_REQUIRED:
                raise AgentRefused("not_signed_in", "it asks for a sign-in of its own") from None
            raise AgentRefused("handshake_failed", _line(exc.message, 200)) from None
        except TimeoutError:
            raise AgentRefused("no_answer", "it did not answer the handshake") from None
        except ConnectionClosed:
            raise AgentRefused("ended", "it ended before it had begun") from None
        self._session = made.get("sessionId") if isinstance(made, dict) and isinstance(made.get("sessionId"), str) else ""
        if not self._session or len(self._session) > 500:
            raise AgentRefused("handshake_failed", "it opened no session")

    async def work(self, text: str) -> Outcome:
        """Give it *text* and wait until it says that it is done."""
        self._outcome, self._half = Outcome(""), {}
        try:
            answer = await self._link.request("session/prompt", {
                "sessionId": self._session, "prompt": [{"type": "text", "text": text}]})
        except RpcError as exc:
            if exc.code == AUTH_REQUIRED:
                raise AgentRefused("not_signed_in", "it asks for a sign-in of its own") from None
            raise AgentRefused("failed", _line(exc.message, 200)) from None
        except ConnectionClosed:
            raise AgentRefused("ended", "it ended in the middle of the task") from None
        stop = answer.get("stopReason") if isinstance(answer, dict) else None
        self._outcome.text = whole_text(self._outcome.text + self._half.pop("text", ""))[:MAX_TEXT]
        self._outcome.stop = stop if stop in ("end_turn", "max_tokens", "max_turn_requests", "refusal", "cancelled") else "end_turn"
        return self._outcome

    async def cancel(self) -> None:
        with contextlib.suppress(ConnectionClosed, TimeoutError):
            await asyncio.wait_for(self._link.notify("session/cancel", {"sessionId": self._session}), CANCEL_SECONDS)

    # ── what the program sends ───────────────────────────────────────────────

    async def _told(self, method: str, params: Any) -> None:
        if method != "session/update" or not isinstance(params, dict) or params.get("sessionId") != self._session:
            return
        event = project(params.get("update"))
        counts = self._outcome.events
        if event is None:
            counts["other"] = counts.get("other", 0) + 1
            return
        counts[event.kind] = counts.get(event.kind, 0) + 1
        if event.kind in ("text", "thought"):
            event = self._joined(event)
            if not event.text:
                return
        if event.kind == "text":
            self._outcome.text = (self._outcome.text + event.text)[:MAX_TEXT]
        elif event.kind == "usage":
            self._outcome.usage = event
        elif event.kind == "tool":
            event = self._whole(event)
        self._seen(event)

    def _joined(self, event: Event) -> Event:
        """A message may end in the first half of an emoji: that half waits for the next message of its kind."""
        text = self._half.pop(event.kind, "") + event.text
        if "\ud800" <= text[-1] <= "\udbff":
            text, self._half[event.kind] = text[:-1], text[-1]
        return replace(event, text=whole_text(text))

    def _whole(self, event: Event) -> Event:
        """An update of a call names only what changed: the rest is what was said of it before."""
        before = self._known.get(event.call_id)
        if before is not None:
            event = Event("tool", event.text or before.text, event.event, event.tool if event.tool != "other" else before.tool,
                          event.call_id, event.places or before.places)
        if before is not None or len(self._known) < MAX_TOOLS:
            self._known[event.call_id] = event
        return event

    async def _requested(self, method: str, params: Any) -> Any:
        if method != "session/request_permission":
            raise RpcError(METHOD_NOT_FOUND, "Nerva offers no such thing to an agent")
        call = params.get("toolCall") if isinstance(params, dict) and isinstance(params.get("toolCall"), dict) else {}
        options = params.get("options") if isinstance(params, dict) else None
        known = self._known.get(_line(call.get("toolCallId"), 80))
        said = project({**call, "sessionUpdate": "tool_call"})
        kind = tool_kind(call.get("kind"))
        ask = Ask(_line(call.get("title")) or (known.text if known else ""), kind if kind != "other" or known is None else known.tool,
                  _line(call.get("toolCallId"), 80), (said.places if said else ()) or (known.places if known else ()), _command(call.get("rawInput")))
        verdict = await self._ask(ask) if isinstance(params, dict) and params.get("sessionId") == self._session else REJECT
        wanted = {ALLOW: "allow_once", REJECT: "reject_once"}.get(verdict)
        chosen = next((row.get("optionId") for row in options if isinstance(row, dict) and row.get("kind") == wanted
                       and isinstance(row.get("optionId"), str)), None) if isinstance(options, list) and wanted else None
        if chosen is None:
            return {"outcome": {"outcome": "cancelled"}}       # no answer for this one time is offered, so none is given
        return {"outcome": {"outcome": "selected", "optionId": chosen}}


__all__ = ["ALLOW", "AgentHost", "AgentRefused", "Ask", "CANCELLED", "Event", "Outcome", "REJECT", "TOOL_KINDS", "project"]
