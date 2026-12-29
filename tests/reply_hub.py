"""The hub's own channel path over one data folder, for the H081 restart tests.

Gateway, orchestrator turn, channel manager, Telegram adapter, delivery ledger and inbox are the
real ones; the model is a stand-in that counts its turns in a file, and Telegram is a loopback
server that keeps what it was sent. Run as a program it is the hub that dies: SIGKILL at a chosen
moment, so nothing gets to clean up.
"""
from __future__ import annotations

import asyncio
import itertools
import json
import os
import signal
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import httpx

OWNER = 7
TOKEN = "4242:rig"
_ids = itertools.count(9000)


class BotApi:
    """getUpdates offers an update until an offset passes it; every sendMessage is kept."""

    def __init__(self) -> None:
        self.updates: list[dict] = []
        self.sent: list[dict] = []
        self.edits: list[dict] = []
        #: What sendMessage answers instead of accepting: (status, body), or "silence" (it takes
        #: the message and never says so).
        self.answer: tuple[int, dict] | str | None = None
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def _answer(self):
                raw = self.rfile.read(int(self.headers.get("content-length") or 0))
                path, _, query = self.path.partition("?")
                method, status, result = path.rsplit("/", 1)[-1], 200, True
                if method == "getMe":
                    result = {"id": 4242, "is_bot": True, "first_name": "Hub", "username": "rig_bot"}
                elif method == "getUpdates":
                    offset = next((int(p[7:]) for p in query.split("&") if p.startswith("offset=")), 0)
                    outer.updates = [u for u in outer.updates if u["update_id"] >= offset]
                    result = list(outer.updates)
                    if not result:
                        time.sleep(0.02)
                elif method in ("sendMessage", "editMessageText"):
                    body = json.loads(raw)
                    if isinstance(outer.answer, tuple):
                        status, reply = outer.answer
                        return self._write(status, reply)
                    (outer.sent if method == "sendMessage" else outer.edits).append(body)
                    if outer.answer == "silence":
                        time.sleep(30)
                        return None
                    result = {"message_id": body.get("message_id") or next(_ids)}
                elif method == "sendDocument":
                    outer.sent.append({"file": len(raw)})
                    result = {"message_id": next(_ids)}
                return self._write(status, {"ok": True, "result": result})

            def _write(self, status, reply):
                body = json.dumps(reply).encode()
                self.send_response(status)
                self.send_header("content-type", "application/json")
                self.send_header("content-length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            do_GET = do_POST = _answer

            def log_message(self, *_args):
                pass

        class Server(ThreadingHTTPServer):
            def handle_error(self, *_args):
                pass                                    # the hub that died hung up

        self.server = Server(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def says(self, text: str, *, chat: int = OWNER, sender: int | None = None, update: dict | None = None,
             **message) -> dict:
        update = update or {"update_id": next(_ids), "message": {
            "message_id": next(_ids), "date": int(time.time()), "text": text,
            "chat": {"id": chat, "type": "private" if chat > 0 else "supergroup"},
            "from": {"id": chat if sender is None else sender}, **message}}
        self.updates.append(update)
        return update

    def texts(self, chat: int = OWNER) -> list[str]:
        return [body["text"] for body in self.sent if body.get("chat_id") == chat]

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()


class _Loopback(httpx.AsyncBaseTransport):
    def __init__(self, port: int) -> None:
        self.port, self.real = port, httpx.AsyncHTTPTransport()
        self.down = False

    async def handle_async_request(self, request):
        if self.down:
            raise httpx.ConnectError("no route", request=request)
        request.url = request.url.copy_with(scheme="http", host="127.0.0.1", port=self.port)
        return await self.real.handle_async_request(request)


class Hub:
    """One process's worth of the hub. *reply* is what the model answers."""

    def __init__(self, root: Path, port: int, *, reply=None, streaming: bool = False, allowed=(OWNER,)) -> None:
        from agents.core.channel_inbox import ChannelInboxStore
        from agents.core.channels.gateway import Gateway
        from agents.core.channels.manager import ChannelManager
        from agents.core.channels.pairing import SenderPairing
        from agents.core.channels.telegram import TelegramChannel
        from tests.test_telegram_streaming import _orchestrator

        self.turns = root / "turns"
        self.reply = reply or (lambda text: f"answer to {text}")
        self.pairing = SenderPairing(root / "pairing.json")
        for person in allowed:
            self.pairing.approve("telegram", str(person))
        self.inbox = ChannelInboxStore(root / "inbox.json")
        self.telegram = TelegramChannel(token=TOKEN, pairing=self.pairing)
        self.wire = _Loopback(port)
        self.telegram.client = httpx.AsyncClient(transport=self.wire, timeout=3)
        self.orch, _captured = _orchestrator(self.telegram, streaming=streaming)
        self.orch.channel_manager = self.manager = ChannelManager()
        self.orch.handle_input, self.orch.handle_input_stream = self._whole, self._stream
        self.gateway = Gateway(handler=self.orch.channel_handler, pairing=self.pairing, inbox_store=self.inbox)
        self.telegram.handler = self.gateway.route
        self.manager.register(self.telegram)

    async def _whole(self, text, channel="voice", agent_override=None):
        with open(self.turns, "a", encoding="utf-8") as log:
            log.write(text + "\n")
        return self.reply(text)

    async def _stream(self, text, channel="voice", on_token=None, agent_override=None, session_id=None):
        reply = await self._whole(text)
        for word in str(reply).split(" "):
            await on_token(word + " ")
        return reply

    async def __aenter__(self) -> Hub:
        await self.manager.start_all()
        return self

    async def __aexit__(self, *_exc) -> None:
        await self.manager.stop_all()

    def answered(self) -> list[str]:
        return self.turns.read_text(encoding="utf-8").splitlines() if self.turns.exists() else []


async def until(ready, seconds: float = 10.0):
    async with asyncio.timeout(seconds):
        while not ready():
            await asyncio.sleep(0.01)


async def _dies(root: Path, port: int, at: str, streaming: bool) -> None:
    """The hub that answers until the platform is holding a message (*at* "attempting") or until
    a reply is about to be handed over ("pending"), and is killed there."""
    from agents.core.channels import delivery_ledger

    delivery_ledger.set_store(delivery_ledger.ReliabilityStore(root / "channel_reliability.db"))
    hub = Hub(root, port, streaming=streaming)
    if at == "pending":
        # Between the write of the row and the handing over.
        delivery_ledger.Delivery.attempting = lambda self: os.kill(os.getpid(), signal.SIGKILL)
    async with hub:
        if at == "attempting":
            await until(lambda: (root / "taken").exists())
            os.kill(os.getpid(), signal.SIGKILL)
        await asyncio.sleep(20)


if __name__ == "__main__":
    asyncio.run(_dies(Path(sys.argv[1]), int(sys.argv[2]), sys.argv[3], sys.argv[4] == "streaming"))
