"""`nerva acp` (G11): the ACP agent on stdio, backed by the running hub over HTTP.

Nothing here is a second API. Each :class:`HubBackend` method is one route the HUD or
another ``nerva`` verb already uses, with the same credentials (``JARVIS_ADMIN_TOKEN``):

==========================  ===============================================
open/close a session        ``POST``/``DELETE /api/acp/sessions``
load/resume/fork a session  ``POST /api/acp/sessions`` (``load`` / ``fork``)
list the editor sessions    ``GET /api/acp/sessions``
replay a loaded session     ``GET /sessions/{id}/transcript`` (redacted)
a turn                      ``POST /chat/stream`` (``tool_events`` and ``tool_places`` on)
a word to a running turn    ``POST /chat/steer``
the command catalog         ``GET /api/commands``
the turn's approval cards   ``GET /autonomy/approvals``
decide a card               ``POST /autonomy/tasks/{id}/decision`` / ``/consent``
follow a decided card       ``GET /autonomy/tasks``
answer a clarify question   ``POST /chat/pending/{id}/answer``
an editor's MCP server      ``POST /api/acp/sessions/{id}/mcp``
its mode, read and chosen   ``POST /api/acp/sessions/{id}/lease`` / ``/mode``
the plan panel              ``GET /sessions/{id}/todo``
==========================  ===============================================

stdout is the protocol channel: nothing else may be written to it. Diagnostics go to
stderr. Standard library only.
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import signal
import socket
import sys
import threading
import uuid
from typing import Any
from urllib.parse import quote, urlencode

from agents.core.acp.jsonrpc import MAX_MESSAGE_BYTES
from agents.core.acp.server import AcpServer, BackendRefused

from .client import HubClient, HubError, HubUnavailable, hub_open

#: The longest a turn may run with nothing on its stream (the hub's clarify window).
STREAM_TIMEOUT_SECONDS = 75 * 60.0
#: How long a cancel waits for the hub to hear that the turn is over.
STOP_TURN_SECONDS = 3.0


class HubBackend:
    def __init__(self, client: HubClient, *, opener=hub_open) -> None:
        self.client = client
        client.surface = "editor"            # H226: an answer given in the editor is recorded as its own
        self._opener = opener
        #: session id -> the binding's holder token the hub handed back (H542 review m1).
        self._holders: dict[str, str] = {}
        #: session id -> the id of the turn that runs in it now.
        self._turns: dict[str, str] = {}

    def _held(self, session_id: str) -> dict[str, str]:
        holder = self._holders.get(session_id)
        return {"X-ACP-Holder": holder} if holder else {}

    async def _call(self, method: str, path: str, body: Any = None, *, timeout: float | None = None,
                    headers: dict[str, str] | None = None) -> Any:
        def run():
            if method == "GET":
                return self.client.get(path)
            return self.client.request(method, path, body if body is not None else {}, timeout=timeout,
                                       headers=headers)

        try:
            return await asyncio.to_thread(run)
        except HubUnavailable as exc:
            raise BackendRefused(0, "no hub answered") from exc
        except HubError as exc:
            raise BackendRefused(exc.status, exc.reason) from None

    # ── sessions ─────────────────────────────────────────────────────────────

    async def open_session(self, cwd: str, *, load: str | None = None, fork: str | None = None) -> str:
        body: dict[str, Any] = {"cwd": cwd}
        if load is not None:
            body["load"] = load
        if fork is not None:
            body["fork"] = fork
        reply = await self._call("POST", "/api/acp/sessions", body)
        session_id = reply.get("session_id") if isinstance(reply, dict) else None
        if not isinstance(session_id, str):
            raise BackendRefused(502, "no session id")
        holder = reply.get("holder")
        if isinstance(holder, str) and holder:
            self._holders[session_id] = holder
        return session_id

    async def list_sessions(self, cwd: str | None, cursor: str | None) -> dict[str, Any]:
        query = {k: v for k, v in (("cwd", cwd), ("cursor", cursor)) if v is not None}
        reply = await self._call("GET", "/api/acp/sessions" + (f"?{urlencode(query)}" if query else ""))
        return reply if isinstance(reply, dict) else {}

    async def transcript(self, session_id: str) -> list[dict[str, Any]]:
        """Every message of the conversation, a page at a time (``session/load`` replays it all)."""
        rows: list[dict[str, Any]] = []
        start = 0
        while True:
            reply = await self._call("GET", f"/sessions/{quote(session_id, safe='')}/transcript?from_turn={start}")
            turns = reply.get("turns") if isinstance(reply, dict) else None
            rows += [t for t in turns if isinstance(t, dict)] if isinstance(turns, list) else []
            following = reply.get("next_turn") if isinstance(reply, dict) else None
            if type(following) is not int or following <= start:
                return rows
            start = following

    async def close_session(self, session_id: str) -> None:
        try:
            await self._call("DELETE", f"/api/acp/sessions/{quote(session_id, safe='')}",
                             headers=self._held(session_id))
        finally:
            self._holders.pop(session_id, None)

    async def renew(self, session_id: str) -> str:
        """Keep the conversation; the mode it is in."""
        reply = await self._call("POST", f"/api/acp/sessions/{quote(session_id, safe='')}/lease",
                                 headers=self._held(session_id))
        return str(reply.get("mode") or "") if isinstance(reply, dict) else ""

    async def set_mode(self, session_id: str, mode: str) -> None:
        await self._call("POST", f"/api/acp/sessions/{quote(session_id, safe='')}/mode", {"mode": mode},
                         headers=self._held(session_id))

    async def commands(self) -> list[dict[str, Any]]:
        reply = await self._call("GET", "/api/commands")
        rows = reply.get("commands") if isinstance(reply, dict) else None
        return rows if isinstance(rows, list) else []

    async def add_session_mcp(self, session_id: str, server: dict[str, Any]) -> dict[str, Any]:
        body = {"name": server["name"], "command": server["command"], "args": list(server.get("args") or []),
                "env": dict(server.get("env") or {})}
        reply = await self._call("POST", f"/api/acp/sessions/{quote(session_id, safe='')}/mcp", body,
                                 timeout=60.0, headers=self._held(session_id))
        return reply if isinstance(reply, dict) else {}

    async def todo(self, session_id: str) -> list[dict[str, Any]]:
        reply = await self._call("GET", f"/sessions/{quote(session_id, safe='')}/todo")
        todos = reply.get("todos") if isinstance(reply, dict) else None
        return todos if isinstance(todos, list) else []

    # ── approvals ────────────────────────────────────────────────────────────

    async def approvals(self) -> list[dict[str, Any]]:
        reply = await self._call("GET", "/autonomy/approvals")
        pending = reply.get("pending") if isinstance(reply, dict) else None
        return [card for card in pending if isinstance(card, dict)] if isinstance(pending, list) else []

    async def decide(self, task_id: int, action: str, reason: str | None) -> str:
        body: dict[str, Any] = {"action": action}
        if reason:
            body["reason"] = reason[:280]
        reply = await self._call("POST", f"/autonomy/tasks/{int(task_id)}/decision", body)
        task = reply.get("task") if isinstance(reply, dict) else None
        return str(task.get("status") or "") if isinstance(task, dict) else ""

    async def consent(self, task_id: int, revision: str, choice: str) -> str:
        reply = await self._call("POST", f"/autonomy/tasks/{int(task_id)}/consent",
                                 {"choice": choice, "revision": revision})
        tasks = reply.get("tasks") if isinstance(reply, dict) else None
        for task in tasks if isinstance(tasks, list) else []:
            if isinstance(task, dict) and task.get("id") == task_id:
                return str(task.get("status") or "")
        return ""

    async def _task(self, task_id: int) -> dict[str, Any] | None:
        reply = await self._call("GET", "/autonomy/tasks?limit=200")
        for task in (reply.get("tasks") if isinstance(reply, dict) else None) or []:
            if isinstance(task, dict) and task.get("id") == task_id:
                return task
        return None

    async def task_status(self, task_id: int) -> str | None:
        task = await self._task(task_id)
        return None if task is None else str(task.get("status") or "")

    async def task_result(self, task_id: int) -> dict[str, Any]:
        """What the tool of an executed card answered, or {}."""
        task = await self._task(task_id) or {}
        ran = task.get("result")
        ran = ran.get("result") if isinstance(ran, dict) else None
        return ran if isinstance(ran, dict) else {}

    async def answer_question(self, prompt_id: str, answer: str | None) -> bool:
        body: dict[str, Any] = {"answer": answer} if answer else {"cancel": True}
        try:
            await self._call("POST", f"/chat/pending/{quote(prompt_id, safe='')}/answer", body)
        except BackendRefused:
            return False
        return True

    # ── the turn ─────────────────────────────────────────────────────────────

    async def steer(self, session_id: str, text: str) -> dict[str, Any]:
        """Pass *text* to the turn that this process started in the session, and to no other one.
        Answers its place in that turn's inbox (``queue``, ``position``)."""
        turn = self._turns.get(session_id)
        if turn is None:
            raise BackendRefused(404, "no_active_turn")
        reply = await self._call("POST", "/chat/steer", {"message": text, "turn_id": turn})
        receipt = reply.get("steering") if isinstance(reply, dict) else None
        return receipt if isinstance(receipt, dict) else {}

    async def stream_turn(self, session_id: str, message: str, on_event, cancel: asyncio.Event, *,
                          attachments=None):
        """``POST /chat/stream`` read event by event on a worker thread. A cancel closes
        the connection and tells the hub to drop the turn."""
        loop = asyncio.get_running_loop()
        queue: asyncio.Queue = asyncio.Queue()
        holder: dict[str, Any] = {}
        payload: dict[str, Any] = {"message": message, "session_id": session_id, "tool_events": True,
                                   "tool_places": True}
        if attachments:
            payload["attachments"] = list(attachments)
        stopping = threading.Event()
        turn = self._turns[session_id] = uuid.uuid4().hex

        def put(item):
            loop.call_soon_threadsafe(queue.put_nowait, item)

        def opened(response):
            holder["response"] = response
            if stopping.is_set():   # cancelled while the hub was still answering
                _hang_up(response)

        def reader():
            # H177: the client picks a dropped connection up again after the last event.
            events = self.client.stream(
                "/chat/stream", payload, timeout=STREAM_TIMEOUT_SECONDS, opener=self._opener,
                headers={"X-Nerva-Turn-Id": turn}, stopped=stopping.is_set,
                on_response=opened, largest=MAX_MESSAGE_BYTES)
            answered = False
            try:
                with contextlib.closing(events):
                    for event in events:
                        answered = True   # also when only the hub's answer was lost: it may have the prompt
                        if event.get("type") != "reconnecting":
                            put(("event", event))
            except HubError as exc:
                if not answered and "response" not in holder:
                    put(("refused", exc.status))
                    return
                print(f"nerva acp: the turn's stream ended ({type(exc).__name__})", file=sys.stderr)
            except Exception as exc:  # noqa: BLE001 - a closed or broken stream ends the turn
                print(f"nerva acp: the turn's stream ended ({type(exc).__name__})", file=sys.stderr)
            put(("eof", None))

        worker = threading.Thread(target=reader, name="nerva-acp-turn", daemon=True)
        worker.start()
        waiter = asyncio.ensure_future(cancel.wait())
        end: dict[str, Any] | None = None
        try:
            while True:
                getter = asyncio.ensure_future(queue.get())
                done, _ = await asyncio.wait({getter, waiter}, return_when=asyncio.FIRST_COMPLETED)
                if getter not in done:
                    getter.cancel()
                    return None
                kind, data = getter.result()
                if kind == "refused":
                    raise BackendRefused(int(data), "stream refused")
                if kind == "eof":
                    return end
                if data.get("type") == "end":
                    end = data
                    continue
                await on_event(data)
        finally:
            if self._turns.get(session_id) == turn:
                del self._turns[session_id]
            waiter.cancel()
            if worker.is_alive():
                # Cancelled, or the editor is gone. The hub keeps a turn whose connection merely
                # drops (H177), so this waits until the reader has told it to stop.
                stopping.set()
                _hang_up(holder.get("response"))
                await asyncio.to_thread(worker.join, STOP_TURN_SECONDS)


def _hang_up(response: Any) -> None:
    """Close the turn's connection from outside the reading thread."""
    if response is None:
        return
    with contextlib.suppress(Exception):   # best effort; close() below still runs
        response.fp.raw._sock.shutdown(socket.SHUT_RDWR)  # type: ignore[attr-defined]
    with contextlib.suppress(Exception):
        response.close()


class _StdoutWriter:
    def __init__(self, stream) -> None:
        self._stream = stream

    def write(self, data: bytes) -> None:
        self._stream.write(data)
        self._stream.flush()

    async def drain(self) -> None:
        return None


async def _stdin_reader(stream, *, signals: bool = False) -> asyncio.StreamReader:
    """stdin fed into a StreamReader from a thread (works on every platform). With *signals*,
    being told to end is the end of stdin."""
    loop = asyncio.get_running_loop()
    reader = asyncio.StreamReader(limit=MAX_MESSAGE_BYTES + 1)
    ended = threading.Event()
    fd = stream.fileno()

    def feed(chunk: bytes) -> None:
        if not ended.is_set():
            reader.feed_data(chunk)

    def end() -> None:
        if not ended.is_set():
            ended.set()
            reader.feed_eof()

    def told_to_stop(number: int) -> None:
        # An editor ends its agent with a signal (Neovim, Emacs), not by closing the pipe. What
        # it left open is rejected and let go first; the same signal once more ends at once.
        loop.remove_signal_handler(number)
        end()

    def pump():
        try:
            while True:
                chunk = os.read(fd, 65536)
                if not chunk:
                    break
                loop.call_soon_threadsafe(feed, chunk)
        except (OSError, RuntimeError):          # the pipe is gone, or a signal ended the loop first
            pass
        finally:
            with contextlib.suppress(RuntimeError):
                loop.call_soon_threadsafe(end)

    for name in ("SIGTERM", "SIGHUP") if signals else ():
        with contextlib.suppress(AttributeError, NotImplementedError, RuntimeError, ValueError):   # not on Windows
            number = getattr(signal, name)
            if signal.getsignal(number) is not signal.SIG_IGN:        # an editor started under nohup
                loop.add_signal_handler(number, told_to_stop, number)

    threading.Thread(target=pump, name="nerva-acp-stdin", daemon=True).start()
    return reader


async def serve_stdio(client: HubClient, *, permission_timeout: float, version: str = "") -> None:
    server = AcpServer(HubBackend(client), version=version, permission_timeout=permission_timeout)
    reader = await _stdin_reader(sys.stdin.buffer, signals=True)
    await server.serve(reader, _StdoutWriter(sys.stdout.buffer))


__all__ = ["HubBackend", "serve_stdio"]
