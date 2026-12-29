"""H116: what a person wrote while Nerva was off is answered once after the start, and nothing in it
that is an order runs late.

On a booted hub: its own Telegram adapter, gateway, command plane and turn; only Telegram's side of
the wire and the model are stand-ins. What waited for its turn at the stop:
``test_h116_waited_for_its_turn.py``.
"""
from __future__ import annotations

import time

import pytest

from agents.core import settings_db
from agents.core.channels import backfill
from tests import telegram_hub
from tests.telegram_hub import GUEST, OWNER, words

ROOM = -1002000


@pytest.fixture(scope="module")
def hub(tmp_path_factory):
    before = settings_db.get_value("sessions", "reset_triggers")
    settings_db.put_category("sessions", {"reset_triggers": ["/new", "/reset", "start over"]})
    try:
        with telegram_hub.booted(tmp_path_factory.mktemp("h116")) as api:
            yield api
    finally:
        settings_db.put_category("sessions", {"reset_triggers": before})


class Offline:
    """The bot is stopped inside the block; what arrives there was sent while Nerva was off."""

    def __init__(self, hub):
        self.hub = hub

    def __enter__(self):
        self.hub.client.portal.call(self.hub.adapter.stop)
        return self

    def __exit__(self, *_exc):
        self.hub.client.portal.call(self.hub.adapter.start)

    def sent(self, text, *, ago=60, sender=OWNER, **message):
        self.hub._arrives({"text": text, "date": int(time.time()) - ago, **message}, sender)


def asked(hub):
    """What the model was asked for an answer, not for a title."""
    return [call["prompt"] for call in hub.model.calls if "Respond as " in call["prompt"]]


def refusals(calls):
    return [fields["chat_id"] for _m, fields, _f in calls if fields.get("text") == backfill.COMMAND_REFUSED]


def test_missed_messages_are_answered_once_and_no_old_order_or_reset_text_runs(hub):
    hub.send({"text": "my first message"}, lambda c: "sendMessage" in telegram_hub.methods(c))
    conversations = dict(hub.orch._channel_sessions)
    before, prompts = len(hub.calls), len(asked(hub))
    room = {"chat": {"id": ROOM, "type": "supergroup"}, "entities": [{"type": "mention", "offset": 0, "length": 10}]}
    with Offline(hub) as offline:
        offline.sent("start over")
        offline.sent("restart nerva")
        offline.sent("/new")
        offline.sent("@nerva_bot /new", **room)
        offline.sent("start over", sender=GUEST)
        offline.sent("what did I miss?")
    with hub.changed:
        assert hub.changed.wait_for(lambda: any("what did I miss?" in p for p in asked(hub)[prompts:])
                                    and "sendMessage" in telegram_hub.methods(hub.calls[-1:]), 20)
    # A second start finds nothing left to do.
    with Offline(hub):
        pass
    hub.send({"text": "and now?"}, lambda c: "sendMessage" in telegram_hub.methods(c))
    calls = hub.calls[before:]
    first, second = asked(hub)[prompts:]                    # each message once
    assert first.split("\nRespond as ")[0].endswith("what did I miss?")
    assert second.split("\nRespond as ")[0].endswith("and now?")
    assert sorted(refusals(calls)) == sorted([OWNER] * 3 + [ROOM, GUEST])
    assert hub.orch._channel_sessions == conversations, "the conversation is the one from before"
    assert "Start a new conversation?" not in words(calls) and "restart" not in words(calls).lower()
    assert not any("start over" in p or "restart nerva" in p for p in asked(hub)[prompts:])


def test_an_old_voice_note_that_says_the_reset_text_starts_no_new_conversation(hub, monkeypatch):
    from agents.core.channels.inbound_voice import Transcript

    async def heard(_attachment):
        return Transcript(ok=True, text="start over")

    monkeypatch.setattr(hub.adapter, "_read_voice", heard)
    monkeypatch.setattr(hub.adapter, "_echo_transcripts", lambda: False)
    conversations, before, prompts = dict(hub.orch._channel_sessions), len(hub.calls), len(asked(hub))
    with Offline(hub) as offline:
        offline.hub._arrives({"date": int(time.time()) - 60, "voice": {"file_id": "v", "duration": 1}}, OWNER)
    with hub.changed:
        assert hub.changed.wait_for(lambda: refusals(hub.calls[before:]) == [OWNER], 20), hub.calls[before:]
    assert hub.orch._channel_sessions == conversations and len(asked(hub)) == prompts
    assert not hub.adapter._voice_pending
