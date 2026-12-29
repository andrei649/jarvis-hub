"""H063: on a running hub a Telegram conversation starts anew when its owner asks for it and after it has been idle,
and a turn that makes no progress is noticed once.

The hub is the one a person runs (``tests/support/rehearsal_hub.py``). The owner writes to its bot through a Bot API on
loopback, and what the model was given to read says which conversation a message belonged to.
"""
from __future__ import annotations

import json
import sqlite3
import threading
import time

import pytest

from tests.support.fake_openai_server import FakeOpenAIServer
from tests.support.rehearsal_hub import rehearsal
from tests.support.telegram_sink import TelegramSink

pytestmark = pytest.mark.timeout(330)
ANA = 1000
NOTICE = "Nerva has made no progress on a pending conversation"


class Model(FakeOpenAIServer):
    """It answers at once, except to THINK, which it does until it is let go."""

    def __init__(self) -> None:
        super().__init__()
        self.free = threading.Event()
        self.free.set()

    def reply(self, system: str, prompt: str) -> str:
        if "THINK" in prompt:
            self.free.wait(150)
        return "I have read it."

    def given(self, words: str) -> str:
        """Everything the model read when *words* were the newest message, or ""."""
        for row in reversed(list(self.requests)):
            messages = row["body"].get("messages") or []
            asked = [m["content"] for m in messages if m.get("role") == "user" and isinstance(m.get("content"), str)]
            if asked and words in asked[-1]:
                return json.dumps(messages, ensure_ascii=False)
        return ""


def until(done, seconds: float = 60.0):
    limit = time.monotonic() + seconds
    while not (value := done()):
        assert time.monotonic() < limit, "it did not happen in time"
        time.sleep(0.2)
    return value


class Phone:
    """Ana's chat with the bot of *hub*."""

    def __init__(self, hub, model, sink) -> None:
        self.hub, self.model, self.sink, self.chat = hub, model, sink, sink.chat(ANA)
        with (hub.data / ".env").open("a", encoding="utf-8") as env:
            env.write(sink.settings(token="1:rehearsal") + f"AUTONOMY_OWNER_CHAT_ID={ANA}\nTELEGRAM_ALLOWED_USER_IDS={ANA}\n")

    def ask(self, text: str) -> str:
        """She writes *text*; what the model was given to read with it."""
        before = len(self.chat.lines())
        self.sink.say(ANA, text)
        found = until(lambda: self.model.given(text))
        until(lambda: len(self.chat.lines()) > before)                     # and she got an answer
        return found

    def choose(self, **values) -> None:
        status, answer = self.hub.request("PUT", "/api/admin/settings/sessions", {"values": values})
        assert status == 200, answer

    def notices(self) -> int:
        return sum(NOTICE in line for line in self.chat.lines())

    def routes(self, statement: str = "SELECT generation, active FROM routes", *values) -> list[tuple]:
        with sqlite3.connect(self.hub.data / "channel_routes.sqlite", timeout=20) as db:
            rows = db.execute(statement, values).fetchall()
        db.close()
        return rows


def test_a_conversation_is_reset_expires_and_is_noticed_when_it_stalls(tmp_path):
    with Model() as model, TelegramSink(tmp_path) as sink, rehearsal(tmp_path, model=model, seconds=310) as hub:
        phone = Phone(hub, model, sink)
        hub.start()
        phone.choose(reset_mode="none", stall_seconds=300)

        # Reset, by the owner.
        phone.ask("My colour is green.")
        assert "My colour is green." in phone.ask("Which colour did I name?")
        before = len(phone.chat.lines())
        sink.say(ANA, "/new")
        until(lambda: len(phone.chat.lines()) > before)
        fresh = phone.ask("Which colour was it, again?")
        assert "green" not in fresh

        # Expiry, by the watcher: nobody writes, and the conversation has been idle for two hours.
        phone.choose(reset_mode="idle", idle_minutes=60)
        phone.ask("Remember the blue notebook.")
        ((generation, active),) = phone.routes()
        assert active == 1 and "blue notebook" in phone.ask("What should you remember?")

        def expired() -> bool:                                               # the end of her turn writes the time once more
            phone.routes("UPDATE routes SET last_activity = last_activity - 7200 WHERE generation = ? AND last_activity > ?",
                         generation, time.time() - 3600)
            return phone.routes()[0][0] > generation

        until(expired, 150)
        fresh = phone.ask("What was it that you remember?")
        assert "blue notebook" not in fresh and "green" not in fresh

        # The one that began then goes on after a crash.
        hub.kill()
        hub.start()
        assert "What was it that you remember?" in phone.ask("And now?")

        # A turn without progress: one notice, and the answer still comes.
        phone.choose(stall_seconds=5)
        model.free.clear()
        before = len(phone.chat.lines())
        sink.say(ANA, "THINK about it.")
        until(lambda: phone.notices() == 1, 100)
        time.sleep(35)                                                       # the watcher comes round again
        assert phone.notices() == 1
        model.free.set()
        until(lambda: len(phone.chat.lines()) > before + 1)
        assert phone.ask("Are you there?") and phone.notices() == 1

        # Nothing that was reset or expired is lost: it is only another conversation now.
        kept = "".join(path.read_text(encoding="utf-8", errors="replace")
                       for path in hub.data.rglob("*.json*") if path.is_file())
        assert "My colour is green." in kept and "Remember the blue notebook." in kept
        assert sink.strays == [] and sink.refused_hosts == []
