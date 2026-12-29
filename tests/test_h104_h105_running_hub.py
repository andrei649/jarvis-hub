"""H104 and H105 on the running hub: one message to the bot, its answer written in place from the
model's own words, one approved reply written in place, and what each message and page is shown.

Booted once for the file. Only Telegram's side of the wire and the model are stand-ins.
"""
from __future__ import annotations

import asyncio
import itertools
import json

import pytest

from agents.core import settings_db
from agents.core.channels import base, delivery_ledger, telegram
from agents.core.channels import manager as manager_module
from agents.core.channels.descriptor import SEND_KIND
from agents.core.channels.render import to_telegram_html
from agents.core.llm.tool_protocol import ToolCall, ToolTurn
from tests import telegram_hub
from tests.golden_harness import FakeBackend
from tests.telegram_hub import GUEST, OWNER

WORDS = [f"word{n} " for n in range(40)]
ANSWER = "**It is done.** " + "".join(WORDS).strip()
APPROVED = "Dear neighbour,\n\n" + " ".join(f"sentence {n} is **here**." for n in range(36)) + "\n\nThanks."
ADMIN = {"X-Admin-Token": "h104-owner"}


class Model(FakeBackend):
    """Thinks until the message that asked carries its sign, then writes word by word, with pauses."""

    supports_tools = False

    async def generate_stream(self, model, prompt, system="", max_tokens=1024, temperature=0.7,
                              on_token=None, on_activity=None):
        pieces = ["**It is done.** ", *WORDS]
        async with asyncio.timeout(20):
            while telegram.TURN_SIGNS["working"] not in reactions(self.api.calls[self.since:]):
                await asyncio.sleep(0.01)
        for piece in pieces:
            if piece in (WORDS[9], WORDS[19], WORDS[29]):
                await asyncio.sleep(0.05)               # longer than the least time between two edits
            said = on_token(piece)
            if asyncio.iscoroutine(said):
                await said
        return "".join(pieces).strip()

    async def generate_tool_turn(self, model, messages, tools, **_kwargs):
        if messages[-1]["role"] == "tool":
            return ToolTurn(content="I asked for it.")
        return ToolTurn(tool_calls=(ToolCall(id="t1", name=self.tool[0], raw_arguments=json.dumps(self.tool[1]),
                                             arguments=self.tool[1]),))


def reactions(calls):
    return ["".join(r["emoji"] for r in fields["reaction"]) for method, fields, _ in calls
            if method == "setMessageReaction"]


def ended(calls):
    return bool(set(reactions(calls)) & {"👍", "👎", "🙏"})


@pytest.fixture(scope="module")
def hub(tmp_path_factory):
    patch = pytest.MonkeyPatch()
    patch.setenv("JARVIS_ADMIN_TOKEN", ADMIN["X-Admin-Token"])
    patch.setattr(base, "TYPING_AFTER_S", 0.05)
    patch.setattr(telegram, "STREAM_EDIT_INTERVAL", 0.01)
    before = {key: settings_db.get_value("llm", key) for key in ("tool_loop_enabled", "inbound_actuation")}
    settings_db.put_category("llm", dict.fromkeys(before, True))
    try:
        with telegram_hub.booted(tmp_path_factory.mktemp("h104")) as api:
            api.model = Model()
            api.model.api, api.model.since = api, 0
            api.orch.llm_router._backend = api.model
            yield api
    finally:
        settings_db.put_category("llm", before)
        patch.undo()


@pytest.fixture
def judged(monkeypatch):
    """What each send contract was asked."""
    asked = []
    for name in ("CHANNEL_SEND_CONTRACT", "CHANNEL_REPLY_TRANSPORT_CONTRACT"):
        contract = getattr(manager_module, name)

        class Asked:
            def evaluate(self, view, *, _contract=contract, **kwargs):
                asked.append(view["kind"])
                return _contract.evaluate(view, **kwargs)

        monkeypatch.setattr(manager_module, name, Asked())
    return asked


def receipts(chat=OWNER):
    return [row for row in delivery_ledger.store().recent(100) if row["target"] == str(chat)]


def ask(hub, text, done=ended, **options):
    hub.model.since = len(hub.calls)
    return hub.send({"text": text}, done, **options)


def test_one_message_to_the_bot_is_answered_by_one_message_that_grows_under_one_decision_and_one_receipt(hub, judged):
    before = len(receipts())
    calls = ask(hub, "please do it")
    words = [(m, f) for m, f, _ in calls if m in ("sendMessage", "editMessageText")]
    assert [m for m, _ in words] == ["sendMessage", *["editMessageText"] * (len(words) - 1)] and len(words) >= 4
    assert len({f["message_id"] for _m, f in words[1:]}) == 1
    grown = [f["text"].removesuffix(" ▍") for _m, f in words]
    assert all(len(a) < len(b) and b.startswith(a) for a, b in itertools.pairwise(grown))       # only ever longer
    assert words[-1][1]["text"] == to_telegram_html(ANSWER) and "▍" in words[-2][1]["text"]
    assert judged == [SEND_KIND]                                                            # not one per frame
    row, = receipts()[: len(receipts()) - before]
    assert row["state"] == "sent"
    # H105, on the message that asked: taken up, then answered, and the typing sign between them.
    assert reactions(calls) == ["👀", "👍"] and "sendChatAction" in [m for m, _f, _ in calls]
    # What the conversation keeps is what the chat shows.
    threads = hub.client.get("/api/channels/inbox", headers=ADMIN).json()["threads"]     # also those of other files' tests
    thread = next(t for t in threads if str(OWNER) in json.dumps(t))
    kept = hub.client.get(f"/api/channels/inbox/{thread['thread_id']}", headers=ADMIN).json()
    assert ANSWER in json.dumps(kept, ensure_ascii=False)


def test_a_turn_the_send_contract_refuses_shows_not_one_frame(hub, monkeypatch):
    from agents.core.automation_contracts import predicate

    template = manager_module._channel_send_contract_template()
    refusing = type(template)(kind=template.kind, description=template.description, requires_approval=False,
                              constraints=(predicate("closed", lambda _view, _now: False, reason="closed"),))
    monkeypatch.setattr(manager_module, "CHANNEL_SEND_CONTRACT", refusing)
    before = len(receipts())
    calls = ask(hub, "please do it")
    assert not {"sendMessage", "editMessageText"} & set(telegram_hub.methods(calls)) and reactions(calls) == ["👀", "👎"]
    assert len(receipts()) == before


def test_one_approved_reply_streams_only_after_the_decision_and_that_decision_covers_every_edit(
        hub, judged, action_kernel_off):
    """Without the Action Kernel: with it on the policy decides this reply and no yes is waited for."""
    hub.send({"text": "Can you confirm?"}, ended, sender=GUEST)
    threads = hub.client.get("/api/channels/inbox", headers=ADMIN).json()["threads"]
    thread = next(t for t in threads if str(GUEST) in json.dumps(t))
    start = len(hub.calls)
    asked = hub.client.post(f"/api/channels/inbox/{thread['thread_id']}/reply", headers=ADMIN,
                            json={"text": APPROVED}).json()
    hub.client.portal.call(hub.orch.autonomy.tick)

    def to_guest():
        return [call for call in hub.calls[start:] if call[1].get("chat_id") == GUEST]

    assert asked["ok"] and to_guest() == []                                           # nothing leaves before the yes
    judged.clear()                                                                    # the owner's card was judged
    def answered(calls):
        return "answerCallbackQuery" in telegram_hub.methods(calls)

    def cards():
        return [f for m, f, _ in hub.calls[start:] if m == "sendMessage" and "reply_markup" in f]

    for shown in (1, 2):                                  # the first tap shows the whole request, the second approves
        with hub.changed:                                 # a card is pushed beside what asked for it, not before it answers
            assert hub.changed.wait_for(lambda wanted=shown: len(cards()) >= wanted, 20), hub.calls[start:]
        button = cards()[-1]["reply_markup"]["inline_keyboard"][0][0]
        assert to_guest() == []
        hub.send({"id": f"tap-{button['text']}", "data": button["callback_data"],
                  "message": {"message_id": 1, "chat": {"id": OWNER, "type": "private"}}}, answered, as_="callback_query")
    for _ in range(3):                                                                # the worker looks again and again
        hub.client.portal.call(hub.orch.autonomy.tick)
    calls = to_guest()
    assert telegram_hub.methods(calls) == ["sendMessage", *["editMessageText"] * 2]
    assert {f["chat_id"] for _m, f, _ in calls} == {GUEST} and len({f["message_id"] for _m, f, _ in calls[1:]}) == 1
    assert calls[-1][1]["text"] == to_telegram_html(APPROVED)
    assert judged == ["channel.reply.transport"]
    row = receipts(GUEST)[0]
    assert (row["state"], row["keyed"]) == ("sent", True)
    assert reactions(calls) == []                                                     # a reply is not a turn


def test_a_message_whose_tool_waits_for_the_owner_says_so(hub, monkeypatch):
    made = []
    hub.orch.tool_rpc.register_tool("stamp", made.append, description="Make one stamp.", gated=True,
                                    input_schema={"type": "object", "properties": {}, "additionalProperties": False})
    hub.model.tool = ("stamp", {})
    monkeypatch.setattr(hub.model, "supports_tools", True)
    try:
        calls = ask(hub, "make a stamp")
    finally:
        assert hub.client.portal.call(hub.orch.tool_rpc.unregister_tool, "stamp")
    assert reactions(calls)[-1:] == ["🙏"] and made == [], telegram_hub.words(calls)
    assert "requires approval" in telegram_hub.words(calls)


def test_the_web_chat_says_that_the_turn_began_what_it_writes_and_that_it_ended(hub, monkeypatch):
    async def stream(model, prompt, system="", max_tokens=1024, temperature=0.7, on_token=None, on_activity=None):
        for piece in ("It is ", "Tuesday."):
            said = on_token(piece)
            if asyncio.iscoroutine(said):
                await said
        return "It is Tuesday."

    monkeypatch.setattr(hub.model, "generate_stream", stream)
    answer = hub.client.post("/chat/stream", headers=ADMIN, json={"message": "what day is it?"})
    events = [json.loads(line[6:]) for line in answer.text.splitlines() if line.startswith("data: {")]
    kinds = [event["type"] for event in events]
    assert kinds[0] == "start" and kinds[-1] == "end" and "token" in kinds
    assert events[-1]["text"] == "It is Tuesday." and events[-1]["outcome"]["completion"]["kind"] == "answered"


def test_a_stopped_message_and_one_that_is_kept_after_the_stop_are_told_apart(hub, monkeypatch):
    async def endless(*_args, **_kwargs):
        await asyncio.Event().wait()

    monkeypatch.setattr(hub.model, "generate_stream", endless)

    def on(calls, message):
        return reactions([call for call in calls if call[1].get("message_id") == message["message_id"]])

    asked, kept = {"message_id": 90001, "text": "count to a million"}, {"message_id": 90002, "text": "and then?"}
    hub.send(asked, lambda c: on(c, asked) == ["👀"])
    hub.send({"text": "/stop"}, lambda c: on(c, asked)[-1:] == ["👎"])
    calls = hub.send(kept, lambda c: on(c, kept)[-1:] == ["🙏"])
    assert "sendMessage" in telegram_hub.methods(calls)
    hub.send({"text": "/queue clear"}, lambda c: "sendMessage" in telegram_hub.methods(c))
    hub.send({"text": "/resume"}, lambda c: "sendMessage" in telegram_hub.methods(c))
