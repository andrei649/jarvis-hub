"""A stand-in for Telegram that behaves as the live check needs (H083, H092, H100): it reads the HTML of a message
into words and entities, keeps the command menus, opens topics and names them in its answers, and the owner at
the phone presses a button and sends a command when asked. :attr:`Phone.fault` makes it do one thing wrong.
"""

from __future__ import annotations

import asyncio
import json
import re
import time
from datetime import UTC, datetime
from html.parser import HTMLParser

from tests import test_h018_h070_telegram_delivery_proof as proof

OWNER, GROUP, TOPIC = proof.OWNER, proof.GROUP, 77
#: How much faster than the clock on the wall the check's own clock runs in a test.
SPEED = 20
_KINDS = {"b": "bold", "i": "italic", "code": "code", "pre": "pre", "a": "text_link"}


class _Html(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.text, self.entities, self._open = "", [], []

    def _at(self) -> int:
        return len(self.text.encode("utf-16-le")) // 2      # as Telegram counts

    def handle_starttag(self, tag, attrs) -> None:
        self._open.append((tag, self._at()))

    def handle_endtag(self, tag) -> None:
        opened, start = self._open.pop()
        assert opened == tag, "Telegram refuses markup that is not closed in order"
        self.entities.append({"type": _KINDS[tag], "offset": start, "length": self._at() - start})

    def handle_data(self, data) -> None:
        self.text += data


class _Handler(proof._Handler):
    def _method(self, method: str, body: dict) -> None:
        sink = self.server.sink
        if sink.down:
            self.close_connection = True
            return
        if method == "getUpdates":
            sink.polled.append(time.monotonic())
        if method == "setMyCommands":
            menu = [row for row in body["commands"] if not (sink.fault == "menu" and row["command"] == "status")]
            sink.menus[json.dumps(body.get("scope") or {"type": "default"}, sort_keys=True)] = menu
            self._answer(200, {"ok": True, "result": True})
        elif method == "getMyCommands":
            self._answer(200, {"ok": True, "result": sink.menus.get(json.dumps(body["scope"], sort_keys=True), [])})
        elif method == "createForumTopic":
            sink.topics += 1
            if sink.fault == "no-topics":
                self._answer(400, {"ok": False, "description": "Bad Request: the chat is not a forum"})
            else:
                self._answer(200, {"ok": True, "result": {"message_thread_id": TOPIC, "name": body["name"]}})
        else:
            super()._method(method, body)

    def _answer(self, status: int, data: dict) -> None:
        """The message as Telegram stored it, in the answer to the request that sent it."""
        sink, result = self.server.sink, data.get("result")
        method = self.path.rsplit("/", 1)[-1]
        if method in ("sendMessage", "editMessageText") and status == 200 and isinstance(result, dict):
            _method, body, _files = sink.sent[-1]
            parsed = _Html()
            if body.get("parse_mode") == "HTML":
                parsed.feed(body["text"])
            else:
                parsed.text = body["text"]
            text = parsed.text.strip()
            result["text"] = text[:-5] if sink.fault == "words" else text
            result["entities"] = [] if sink.fault == "entities" else parsed.entities
            topic = body.get("message_thread_id")
            if topic is not None:
                result["message_thread_id"] = TOPIC + 1 if sink.fault == "topic" else topic
            if "reply_markup" in body and sink.fault != "button":
                result["reply_markup"] = body["reply_markup"]
            sink.phone(body, result)
        super()._answer(status, data)


class Phone(proof.BotApi):
    """Telegram, and the owner who looks at the chat."""

    def __init__(self, folder) -> None:
        super().__init__(folder)
        self._server.RequestHandlerClass = _Handler
        self.menus: dict[str, list] = {}
        self.topics = 0
        self.polled: list[float] = []
        self.calm()

    @property
    def down(self) -> bool:
        """The service is gone: no new connection, and the open ones end without an answer."""
        return bool(self.refuse_tunnel)

    def calm(self) -> None:
        self.fault: str | None = None
        self.refuse_tunnel = 0
        #: Whether the owner presses the buttons and sends the command that the check asks for, and who presses.
        self.present, self.presser = True, OWNER

    def phone(self, body: dict, message: dict) -> None:
        if not self.present:
            return
        for row in (body.get("reply_markup") or {}).get("inline_keyboard") or []:
            self.arrives({"callback_query": {"id": f"press-{message['message_id']}", "from": {"id": self.presser},
                                             "data": row[0]["callback_data"], "message": {
                "message_id": message["message_id"], "chat": {"id": int(body["chat_id"]), "type": "private"}}}})
        if asked := re.search(r"send (/status\S*) here", str(body["text"])):
            self.arrives({"message": {
                "message_id": 9000 + len(self._said), "date": int(datetime.now(UTC).timestamp()), "text": asked[1],
                "entities": [{"type": "bot_command", "offset": 0, "length": len(asked[1])}],
                "message_thread_id": body["message_thread_id"], "is_topic_message": True,
                "from": {"id": OWNER, "is_bot": False, "first_name": "Ana"},
                "chat": {"id": int(body["chat_id"]), "type": "supergroup", "is_forum": True}}})

    def arrives(self, update: dict) -> None:
        with self._news:
            self._said.append({"update_id": len(self._said) + 1, **update})
            self._news.notify_all()


def hurry(monkeypatch, adapter, speed: int = SPEED) -> list[float]:
    """Let the bot's line, its ladder and its circuit live *speed* times faster than the wall clock.
    The waits it asked for are in the list."""
    from agents.core.channels import telegram

    waits: list[float] = []

    async def wait(seconds: float) -> None:
        waits.append(seconds)
        await asyncio.sleep(seconds / speed)

    monkeypatch.setattr(adapter.line, "clock", lambda: time.monotonic() * speed)
    monkeypatch.setattr(adapter._poll_circuit, "_clock", lambda: time.monotonic() * speed)
    monkeypatch.setattr(telegram, "_backoff_sleep", wait)
    monkeypatch.setattr(telegram, "STREAM_EDIT_INTERVAL", 0.01)
    adapter._ladder().reset()
    return waits
