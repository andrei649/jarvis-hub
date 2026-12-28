"""H683: on Telegram a person sees that a message arrived, reads the answer while it is written, may
stop it and may take it back; whose answer it is decides who may. No other channel gains any of it.

On a booted hub: its own adapter, gateway, command plane, ledger and turn. Only Telegram's side of
the wire and the model are stand-ins.
"""
from __future__ import annotations

import asyncio
import json
import time

import pytest

from agents.core import settings_db, turn_interrupts
from agents.core.channels import base, delivery_ledger, telegram
from agents.core.channels import manager as manager_module
from agents.core.channels.catalog import SHIPPED
from agents.core.channels.spoken_reply import Audio, Reading
from agents.core.channels.voice import VoiceChannel
from agents.core.channels.web import WebChannel
from tests import telegram_hub
from tests.golden_harness import FakeBackend
from tests.telegram_hub import GUEST, OWNER, methods, words

ROOM = -1002001
SEEN = telegram.TURN_SIGNS["working"]
STOPPED = "⏹ Stopped."


class Model(FakeBackend):
    """Writes the answer the question names: ``go on`` never ends it, ``long`` fills two messages."""

    supports_tools = False

    async def generate_stream(self, model, prompt, system="", max_tokens=1024, temperature=0.7,
                              on_token=None, on_activity=None):
        asked = prompt.split("\nRespond as ")[0].rsplit("\n", 1)[-1]
        self.calls.append({"prompt": asked})
        pieces = ["Here it ", "comes. "] + (["word " * 100] * 12 if "long" in asked else ["Done."])
        for number, piece in enumerate(pieces):
            said = on_token(piece)
            if asyncio.iscoroutine(said):
                await said
            if number == 1 and "go on" in asked and "briefly" not in prompt:
                try:
                    await asyncio.Event().wait()
                finally:
                    self.ended.append(asked)
        return "".join(pieces).strip()


@pytest.fixture(scope="module")
def hub(tmp_path_factory):
    patch = pytest.MonkeyPatch()
    patch.setattr(base, "TYPING_AFTER_S", 0.05)
    patch.setattr(telegram, "STREAM_EDIT_INTERVAL", 0.0)
    before = settings_db.get_value("commands", "user_allowed_commands")
    owners = settings_db.get_value("autonomy", "owner_user_ids")
    settings_db.put_category("commands", {"user_allowed_commands": {"telegram": {
        "dm": ["cancel", "delete"], "group": ["cancel", "delete"]}, "web": {"dm": ["cancel", "delete"]}}})
    try:
        with telegram_hub.booted(tmp_path_factory.mktemp("h683")) as api:
            settings_db.put_category("autonomy", {"owner_user_ids": [OWNER]})       # who the owner is in a group
            api.model = Model()
            api.model.ended = []
            api.orch.llm_router._backend = api.model
            yield api
    finally:
        settings_db.put_category("autonomy", {"owner_user_ids": owners})
        settings_db.put_category("commands", {"user_allowed_commands": before})
        patch.undo()


@pytest.fixture(autouse=True)
def at_rest(hub):
    """No test leaves an answer that is still being written to the next one."""
    yield

    async def end():
        turn_interrupts.stop(_running())

    hub.client.portal.call(end)
    settled(hub)


def _running():
    return [turn for turns in turn_interrupts._live.values() for turn in turns if turn.began]


def settled(hub):
    """Every turn of the bot has ended, its last write included."""
    until = time.monotonic() + 20
    while hub.adapter._writing or hub.adapter._lanes.busy:
        assert time.monotonic() < until, "a turn did not end"
        time.sleep(0.01)


def room(text, **more):
    return {"text": text, "chat": {"id": ROOM, "type": "supergroup"}, **more}


def named(text, **more):
    return room(f"@nerva_bot {text}", entities=[{"type": "mention", "offset": 0, "length": 10}], **more)


def said(calls, text):
    return any(text in str(fields.get("text", "")) for _method, fields, _files in calls)


def signs(calls, message):
    return ["".join(r["emoji"] for r in fields["reaction"]) for method, fields, _files in calls
            if method == "setMessageReaction" and fields["message_id"] == message]


def shown(hub, chat):
    """What stands in *chat* now: each message under its id, as it was last written."""
    texts = {}
    with hub.changed:
        calls = [call[:2] for call in hub.calls]
    for number, (method, fields) in enumerate(calls, 1):
        if fields.get("chat_id") != chat:
            continue
        if method == "sendMessage":
            texts[number] = fields["text"]
        elif method == "editMessageText":
            texts[fields["message_id"]] = fields["text"]
        elif method == "deleteMessage":
            texts.pop(fields["message_id"], None)
    return texts


def last(hub, chat, text):
    return max(number for number, words_ in shown(hub, chat).items() if text in words_)


def reply_to(number, *, person=999):
    return {"reply_to_message": {"message_id": number, "from": {"id": person, "is_bot": person == 999}}}


def answered(hub, message, **options):
    """*message* is asked and its answer is complete."""
    hub.send(message, lambda c: said(c, "Done.") or said(c, "word word"), **options)
    settled(hub)


def say(hub, message, text, **options):
    return hub.send(message, lambda c: said(c, text), **options)


# ── receipt, streamed edits, stop ────────────────────────────────────────────


def test_a_message_is_marked_as_received_while_another_is_answered_and_a_cancel_ends_only_that_one(hub):
    first, second = {"message_id": 70001, "text": "go on about rivers"}, {"message_id": 70002, "text": "and lakes?"}
    before = len(hub.calls)
    # "typing" is sent beside the answer, so under load it can arrive after the first words.
    calls = hub.send(first, lambda c: signs(c, 70001) == [SEEN] and said(c, "comes.") and any(m == "sendChatAction" for m, *_ in c))
    assert "sendChatAction" in [method for method, *_ in calls]
    assert [method for method in methods(calls) if "Message" in method and "Reaction" not in method] == [
        "sendMessage", "editMessageText"], "one message that grows"
    hub.send(second, lambda c: signs(c, 70002) == [SEEN])           # its turn has not begun
    assert not any("lakes" in call["prompt"] for call in hub.model.calls)
    calls = hub.send({"text": "/cancel"}, lambda c: said(c, "Done.") and signs(c, 70002)[-1:] == ["👍"])
    assert said(calls, "The answer being written here was stopped.") and signs(calls, 70001) == ["👎"]
    texts = list(shown(hub, OWNER).values())
    stopped, = [text for text in texts if STOPPED in text]
    assert stopped.startswith("Here it comes.") and "▍" not in stopped, "the message that was being written says it"
    assert hub.model.ended == ["go on about rivers"] and signs(hub.calls[before:], 70002) == [SEEN, "👍"]
    assert not hub.root.joinpath("ESTOP").exists() and not hub.client.portal.call(_engaged)
    assert "Nothing is being answered in this chat" in words(say(hub, {"text": "/cancel"}, "right now"))


async def _engaged():
    from agents.core import estop
    return estop.get_state() is not None


def test_a_stop_in_the_middle_of_a_request_to_telegram_still_ends_the_message_it_wrote(hub, monkeypatch):
    honest = hub.adapter._edit_message

    async def edits_slowly(*args, **options):
        await asyncio.sleep(0.4)
        return await honest(*args, **options)

    monkeypatch.setattr(hub.adapter, "_edit_message", edits_slowly)
    before = len(hub.calls)
    hub.send({"text": "go on about hills"}, lambda c: said(c, "Here it"))
    say(hub, {"text": "/cancel"}, STOPPED)
    settled(hub)
    assert "Here it comes." in shown(hub, OWNER)[last(hub, OWNER, STOPPED)]
    sent = [f["text"] for m, f, _files in hub.calls[before:] if m == "sendMessage" and "Here it" in f["text"]]
    assert len(sent) == 1, "the answer is not sent a second time"


def test_a_message_that_still_waits_when_the_bot_stops_loses_its_mark_and_is_answered_after_the_start(hub, monkeypatch):
    monkeypatch.setattr(telegram, "LANE_DRAIN_BUDGET", 0.01)
    for step in (hub.adapter.stop, hub.adapter.start):          # it keeps its place in this test's own ledger
        hub.client.portal.call(step)
    waits = {"message_id": 70004, "text": "and clouds?"}
    hub.send({"message_id": 70003, "text": "go on about rain"}, lambda c: said(c, "comes."))
    hub.send(waits, lambda c: signs(c, 70004) == [SEEN])
    before = len(hub.calls)
    hub.client.portal.call(hub.adapter.stop)
    assert signs(hub.calls[before:], 70004) == [""]
    hub.client.portal.call(hub.adapter.start)
    with hub.changed:
        assert hub.changed.wait_for(lambda: said(hub.calls[before:], "Done."), 20)
    settled(hub)
    assert sum("clouds" in call["prompt"] for call in hub.model.calls) == 1


def test_the_emergency_stop_does_not_wait_behind_a_cancel_that_looks_for_its_answer(hub, monkeypatch):
    from agents.core import commands

    answered(hub, {"text": "a question"})
    monkeypatch.setattr(commands, "CANCEL_WAIT_S", 3.0)
    done = asyncio.Event()

    async def on_its_way():
        hub.adapter.run_in_session(OWNER, done.wait)

    async def over():
        done.set()

    hub.client.portal.call(on_its_way)
    before = len(hub.calls)
    try:
        hub._arrives({"text": "/cancel"}, OWNER)
        say(hub, {"text": "/stop"}, "mergency stop")
        assert not said(hub.calls[before:], "No answer is being written here")
        say(hub, {"text": "/resume"}, "lifted")
    finally:
        hub.client.portal.call(over)
    settled(hub)


def test_only_the_person_an_answer_is_for_or_the_owner_stops_it_and_a_stranger_gets_no_sign(hub):
    calls = hub.send(named("go on about seas"), lambda c: said(c, "comes."), sender=GUEST)
    assert "is for somebody else" not in words(calls)
    hub.adapter._pairing.approve("telegram", "6161")
    say(hub, room("/cancel@nerva_bot"), "is for somebody else", sender=6161)
    assert len(_running()) == 1, "it goes on"
    say(hub, room("/cancel@nerva_bot"), STOPPED, sender=GUEST)              # the person it is for
    hub.send(named("go on about skies"), lambda c: said(c, "comes."), sender=GUEST)
    say(hub, room("/cancel@nerva_bot"), STOPPED)                            # the owner
    before = len(hub.calls)
    hub._arrives({"text": "go on about me"}, 7171)
    hub._arrives({"text": "/cancel"}, 7171)
    say(hub, {"text": "/cancel"}, "right now")
    stranger = [method for method, fields, _files in hub.calls[before:] if fields.get("chat_id") == 7171]
    assert not {"sendChatAction", "setMessageReaction"} & set(stranger)
    assert not any("about me" in call["prompt"] for call in hub.model.calls)


# ── taking an answer back ────────────────────────────────────────────────────


def test_the_person_an_answer_is_for_deletes_every_message_of_it_and_nobody_else_does(hub, monkeypatch):
    async def spoken(_chat, _text, _recording):
        return Reading((Audio(ok=True, data=b"OggS", mime="audio/ogg"),))

    monkeypatch.setattr(hub.adapter, "_speak", spoken)
    monkeypatch.setattr(telegram.voice_mode, "wants_voice", lambda _mode, inbound_voice: True)
    before = len(hub.calls)
    logged = {entry["seq"] for entry in hub.orch.intent_log.list(500)}          # another file's hub may have written here
    answered(hub, named("something long"), sender=GUEST)
    monkeypatch.undo()
    clip, = [number for number, call in enumerate(hub.calls, 1) if number > before and call[0] in ("sendVoice", "sendAudio")]
    parts = [number for number, text in shown(hub, ROOM).items() if "word word" in text] + [clip]
    assert len(parts) >= 3
    calls = say(hub, room("/delete", **reply_to(parts[-1])), "is for somebody else", sender=6161)
    assert "deleteMessage" not in methods(calls)
    calls = say(hub, room("/delete", **reply_to(parts[-1])), "Deleted from this chat.", sender=GUEST)
    assert [f["message_id"] for m, f, _ in calls if m == "deleteMessage"] == parts
    assert not set(parts) & set(shown(hub, ROOM))
    calls = say(hub, room("/delete", **reply_to(parts[-1])), "no answer of mine", sender=GUEST)      # a second time
    assert "deleteMessage" not in methods(calls)
    answered(hub, named("a question"), sender=GUEST)
    say(hub, room("/delete", **reply_to(last(hub, ROOM, "Done."))), "Deleted from this chat.")      # the owner
    entries = [entry for entry in hub.orch.intent_log.list(50) if entry["action"] == "chat.reply.delete" and entry["seq"] not in logged]
    assert len(entries) == 2 and {entry["metadata"]["surface"] for entry in entries} == {"telegram"}
    assert "Done." not in json.dumps(entries) and "word word" not in json.dumps(entries)


def test_a_guest_may_do_neither_until_the_owner_lets_them(hub):
    allowed = settings_db.get_value("commands", "user_allowed_commands")
    answered(hub, {"text": "a question"}, sender=GUEST)
    settings_db.put_category("commands", {"user_allowed_commands": {}})
    try:
        for command in ("/cancel", "/delete"):
            calls = say(hub, {"text": command, **reply_to(last(hub, GUEST, "Done."))}, "is admin-only here", sender=GUEST)
            assert "deleteMessage" not in methods(calls)
    finally:
        settings_db.put_category("commands", {"user_allowed_commands": allowed})


def test_an_answer_can_be_deleted_after_a_restart_but_no_card_no_other_message_and_none_being_written(hub):
    answered(hub, {"text": "a question"})
    kept = last(hub, OWNER, "Done.")
    file = delivery_ledger.store().path                 # the hub that starts next opens it again
    delivery_ledger.store().close()
    delivery_ledger.set_store(delivery_ledger.ReliabilityStore(file))
    say(hub, {"text": "/delete", **reply_to(kept)}, "Deleted from this chat.")

    async def card():
        return await hub.orch.channel_manager.send_pending_card(
            "telegram", "May I?", {"inline_keyboard": [[{"text": "Yes", "callback_data": "x"}]]}, chat_id=OWNER)

    async def decision():
        with telegram.wire_log() as wire:
            await hub.adapter.send_card(OWNER, {"text": "Decide", "reply_markup": {"inline_keyboard": []}})
        return wire[0].message_id

    for message, reason in ((reply_to(hub.client.portal.call(card)), "no answer of mine"),
                            (reply_to(hub.client.portal.call(decision)), "no answer of mine"),
                            (reply_to(70001, person=OWNER), "no answer of mine"),
                            ({}, "as a reply to the answer")):
        assert "deleteMessage" not in methods(say(hub, {"text": "/delete", **message}, reason))
    hub.send({"text": "go on about winds"}, lambda c: said(c, "comes."))
    say(hub, {"text": "/delete", **reply_to(last(hub, OWNER, "comes."))}, "still being written")
    say(hub, {"text": "/cancel"}, STOPPED)
    settled(hub)
    say(hub, {"text": "/delete", **reply_to(last(hub, OWNER, STOPPED))}, "Deleted from this chat.")


@pytest.mark.parametrize("answers, text, tries", [
    ([(400, {"description": "Bad Request: message can't be deleted"})], "refused to delete it", 1),
    ([(400, {"description": "Bad Request: message to delete not found"})], "Deleted from this chat.", 1),
    ([(502, {})], "did not confirm", 1), ([(429, {"parameters": {"retry_after": 1}})], "Deleted from this chat.", 2)])
def test_what_telegram_says_to_a_deletion_is_what_the_person_is_told(hub, monkeypatch, answers, text, tries):
    answered(hub, {"text": "a question"})
    number = last(hub, OWNER, "Done.")
    hub.answers["deleteMessage"] = answers
    calls = say(hub, {"text": "/delete", **reply_to(number)}, text)
    assert methods(calls).count("deleteMessage") == tries
    if "confirm" in text:                                                   # and once more, as it says
        say(hub, {"text": "/delete", **reply_to(number)}, "Deleted from this chat.")


def test_a_deletion_crosses_the_contract_its_send_crossed(hub, monkeypatch):
    from agents.core.automation_contracts import predicate

    answered(hub, {"text": "a question"})
    number, honest = last(hub, OWNER, "Done."), manager_module.CHANNEL_SEND_CONTRACT
    template = manager_module._channel_send_contract_template()
    closed = type(template)(kind=template.kind, description=template.description, requires_approval=False,
                            constraints=(predicate("closed", lambda view, _now: view["message_len"] > 0, reason="closed"),))
    monkeypatch.setattr(manager_module, "CHANNEL_SEND_CONTRACT", closed)
    calls = say(hub, {"text": "/delete", **reply_to(number)}, "do not allow it now")
    assert "deleteMessage" not in methods(calls)
    monkeypatch.setattr(manager_module, "CHANNEL_SEND_CONTRACT", honest)


# ── no other channel ─────────────────────────────────────────────────────────


@pytest.mark.parametrize("channel", [WebChannel, VoiceChannel])
async def test_a_channel_that_cannot_edit_or_delete_says_so_out_loud(channel):
    adapter = channel()
    assert not adapter.descriptor.supports_delete and not adapter.descriptor.supports_edit
    with pytest.raises(base.UnsupportedChannelOperation):
        await adapter.edit_message("window", 1, "x")
    with pytest.raises(base.UnsupportedChannelOperation):
        await adapter.delete_message("window", 1)


def test_the_other_doors_say_what_they_cannot_do_and_no_channel_was_added(hub):
    assert set(SHIPPED) == {"telegram", "web", "voice"}
    assert [name for name, descriptor in SHIPPED.items() if descriptor.supports_delete] == ["telegram"]
    before = len(hub.calls)
    started = time.monotonic()
    for command, text in (("/delete", "only in Telegram"), ("/cancel", "Nothing is being answered")):
        reply = hub.client.post("/chat", json={"message": command}).json()
        assert text in json.dumps(reply)
    assert time.monotonic() - started < 10 and len(hub.calls) == before


def test_the_owner_redirects_an_answer_and_the_same_one_goes_on_with_the_message(hub):
    """H236, through the bot's own lane: a guest cannot, and the owner's words reach the model at once."""
    say(hub, {"text": "please go on"}, "comes.")
    ended = len(hub.model.ended)
    asked = len(hub.model.calls)
    hub._arrives({"text": "/redirect briefly", "from": {"id": GUEST}}, GUEST)
    calls = hub.send({"text": "/redirect briefly"}, lambda c: said(c, "goes on with your message now") and said(c, "Done."))
    assert said(calls, "Done.") and len(hub.model.ended) == ended + 1 and len(hub.model.calls) == asked + 1
    settled(hub)
