"""H106: approve, answer a question and pick a model from one Telegram chat, on the running hub.

The hub is booted once for the file. Telegram's side of the wire is a stand-in, and so are the two
model servers, which are real loopback servers: which model answered is read off what they got.
"""
from __future__ import annotations

import asyncio
import json
import os
import time
from types import SimpleNamespace

import httpx
import pytest

from agents.core import session_runtime as runtime
from agents.core import settings_db
from agents.core.channels import model_picker, telegram
from agents.core.channels.session import SessionSource
from agents.core.llm import moa, selection_guards
from agents.core.llm.local_model_inventory import invalidate_local_model_inventory_cache
from agents.core.llm.tool_protocol import ToolCall, ToolTurn
from tests import telegram_hub
from tests.golden_harness import FAKE_MODEL, FakeBackend
from tests.telegram_hub import GUEST, OWNER, methods, words
from tests.test_h076_runtime_control import Cloud, ModelServer

ON_OLLAMA = [f"model-{n:02}" for n in range(1, 13)]
STARTED = {}


class Asking(FakeBackend):
    """A model that calls one tool, then says what the tool answered."""

    supports_tools = True
    tool: tuple = ()

    async def generate_tool_turn(self, model, messages, tools, **_kwargs):
        if messages[-1]["role"] == "tool":
            return ToolTurn(content=f"The tool said: {messages[-1]['content']}")
        name, args = self.tool
        return ToolTurn(tool_calls=(ToolCall(id="t1", name=name, raw_arguments=json.dumps(args), arguments=args),))


@pytest.fixture(scope="module")
def hub(tmp_path_factory):
    before = dict(os.environ)
    lm, ollama = ModelServer("lm-studio", ["studio-a", "studio-b"]), ModelServer("ollama", ON_OLLAMA)
    patch = pytest.MonkeyPatch()
    for name, value in {"JARVIS_LM_STUDIO_URL": lm.url, "JARVIS_OLLAMA_URL": ollama.url, "OLLAMA_HOST": ollama.url,
                        "GEMINI_API_KEY": "", "GEMINI_API_KEYS": "", "ANTHROPIC_API_KEY": "",
                        "ANTHROPIC_API_KEYS": "", "JARVIS_STRICT_LOCAL": "", "JARVIS_SAFE_MODE": ""}.items():
        patch.setenv(name, value)
    kept = {(area, key): settings_db.get_value(area, key) for area, key in (
        ("llm", "tool_loop_enabled"), ("llm", "inbound_actuation"), ("llm", "chat_cloud_models"),
        ("channels", "pending_inputs_enabled"))}
    settings_db.put_category("llm", {"tool_loop_enabled": True, "inbound_actuation": True})
    settings_db.put_category("channels", {"pending_inputs_enabled": True})      # the owner's switch for questions
    patch.setattr(telegram, "httpx", SimpleNamespace(**vars(httpx)))    # only the bot talks to the stand-in
    runtime.use_store(None)
    try:
        with telegram_hub.booted(tmp_path_factory.mktemp("h106")) as api:
            api.lm, api.ollama = lm, ollama
            api.model = Asking()
            api.client.portal.call(api.orch.llm_router.detect)                  # the two servers
            STARTED.update(vars(api.orch.llm_router))
            yield api
    finally:
        for (area, key), value in kept.items():
            settings_db.put_category(area, {key: value})
        runtime.use_store(None)
        patch.undo()
        lm.stop()
        ollama.stop()
        os.environ.clear()
        os.environ.update(before)


@pytest.fixture(autouse=True)
def as_started(hub):
    yield
    router = hub.orch.llm_router
    vars(router).clear()
    vars(router).update(STARTED)
    settings_db.put_category("llm", {"chat_cloud_models": False})
    hub.orch.load_runtime_settings()
    runtime.default_store()._deserialize({})
    runtime.default_store()._save()
    invalidate_local_model_inventory_cache()
    hub.lm.requests.clear()
    hub.ollama.requests.clear()


def answered(calls):
    return "sendMessage" in methods(calls) or "editMessageText" in methods(calls)


def with_buttons(calls):
    return [f for m, f, _ in calls if f.get("reply_markup", {}).get("inline_keyboard")]


class Card:
    """A message with buttons in the chat, as the phone shows it."""

    def __init__(self, hub, calls):
        self.hub, self.fields = hub, with_buttons(calls)[-1]
        self.id = self.fields.get("message_id") or next(
            n for n, call in enumerate(hub.calls, 1) if call[1] is self.fields)

    @property
    def text(self):
        return self.fields["text"]

    @property
    def buttons(self):
        return {button["text"]: button["callback_data"] for row in self.fields["reply_markup"]["inline_keyboard"]
                for button in row}

    def tap(self, label, *, sender=OWNER, chat=OWNER, data=None, message_id=None, topic=None):
        data = data or next(d for text, d in self.buttons.items() if label in text)
        calls = self.hub.send({"id": f"tap-{time.monotonic_ns()}", "data": data, "message": {
            "message_id": message_id or self.id, "chat": {"id": chat, "type": "private"}, **(topic or {})}},
            lambda c: "answerCallbackQuery" in methods(c), sender=sender, as_="callback_query")
        self.said = next(f["text"] for m, f, _ in calls if m == "answerCallbackQuery")
        for method, fields, _ in calls:
            if method == "editMessageText":
                assert fields["message_id"] == self.id
                self.fields = fields
        return calls


def ask_for_models(hub, text="/model"):
    return Card(hub, hub.send({"text": text}, with_buttons))


def chosen(hub):
    """What the owner's chat is set to, as the file on disk has it."""
    store = runtime.RuntimeChoiceStore(runtime.default_store().path)
    return [row["model"] for row in store._sessions.values() if row.get("model")]


def until(said):
    return lambda calls: said in words(calls)


def say(hub, said):
    return hub.send({"text": "tell me something"}, until(said))


def test_the_owner_approves_answers_a_question_and_picks_a_model_in_one_telegram_chat(hub, monkeypatch):
    router, made = hub.orch.llm_router, []
    router._backend, router._backend_name = hub.model, "fake-local"             # a model that calls tools
    router._local_model = router._detected_model = FAKE_MODEL

    # Approve: the request waits, its card shows it whole, and only the owner's yes runs it, once.
    hub.orch.tool_rpc.register_tool("stamp", lambda args: made.append(args) or "stamped", gated=True,
                                    description="Make one stamp.",
                                    input_schema={"type": "object", "properties": {"on": {"type": "string"}}})
    hub.model.tool = ("stamp", {"on": "the blue form"})
    try:
        start = len(hub.calls)
        hub.send({"text": "stamp the form"}, until("requires approval"))
        hub.client.portal.call(hub.orch.autonomy.tick)
        card = Card(hub, hub.calls[start:])
        shown = Card(hub, card.tap("Show the request"))
        assert "the blue form" in shown.text and made == []
        shown.tap("", data=next(iter(shown.buttons.values())))
        for _ in range(3):
            hub.client.portal.call(hub.orch.autonomy.tick)
        assert made == [{"on": "the blue form"}]
    finally:
        assert hub.client.portal.call(hub.orch.tool_rpc.unregister_tool, "stamp")

    # Clarify: the turn waits for the tap and goes on with it.
    hub.model.tool = ("clarify", {"question": "Which city?", "choices": ["Cluj", "Iasi"]})
    question = Card(hub, hub.send({"text": "book a room"}, with_buttons))
    assert "Which city?" in question.text
    before = len(hub.calls)
    question.tap("Iasi")
    with hub.changed:
        assert hub.changed.wait_for(lambda: '"user_response": "Iasi"' in words(hub.calls[before:]), 20)

    # Pick a model: provider, page, model; the next message goes to it.
    vars(router).clear()
    vars(router).update(STARTED)
    monkeypatch.setitem(hub.orch._runtime_settings, "llm.tool_loop_enabled", False)     # these servers only talk
    card = ask_for_models(hub)
    assert "Next message here: studio-a" in card.text and {"LM Studio (2)", "Ollama (12)"} <= set(card.buttons)
    card.tap("Ollama")
    assert "page 1 of 2" in card.text and "ollama:model-08" in card.text and "model-09" not in card.text
    card.tap("Next")
    card.tap("model-11")
    assert card.said == "ollama:model-11 answers here now."
    assert card.text.startswith("ollama:model-11 now answers this conversation.") and card.buttons == {}
    assert chosen(hub) == [{"provider": "ollama", "model": "model-11"}]
    say(hub, "answer from ollama")
    assert "Active model: ollama:model-11 (chosen by the owner; howard keeps a local model)" in json.dumps(
        hub.ollama.requests[-1])
    asked = hub.send({"text": "which model are you?"}, until("sir."))            # answered by the hub itself
    assert "Your messages here are answered by ollama:model-11" in words(asked)
    assert hub.ollama.models_asked[-1] == "model-11" and hub.lm.models_asked == []


@pytest.mark.parametrize("questions, shared", [(False, False), (True, True)], ids=["as-shipped", "one-shared-chat"])
def test_the_list_needs_no_other_setting_and_nerva_chooses_again_with_one_tap(hub, monkeypatch, questions, shared):
    monkeypatch.setitem(hub.orch._runtime_settings, "channels.pending_inputs_enabled", questions)
    monkeypatch.setitem(hub.orch._runtime_settings, "memory.cross_channel_sessions", shared)
    monkeypatch.setitem(hub.orch.__dict__, "_pending_inputs", hub.orch.__dict__.get("_pending_inputs") if questions else None)
    card = ask_for_models(hub)
    card.tap("LM Studio")
    card.tap("studio-b")
    assert chosen(hub) == [{"provider": "lm-studio", "model": "studio-b"}]
    again = ask_for_models(hub)
    again.tap("LM Studio")
    assert "2. lm-studio:studio-b ← in use here" in again.text and "✓ 2. studio-b" in again.buttons
    again.tap("Let Nerva choose")
    assert chosen(hub) == [] and "Nerva's own routing" in again.text


def test_in_a_topic_the_list_and_its_taps_stay_in_that_topic(hub):
    topic = {"message_thread_id": 7, "is_topic_message": True}
    calls = hub.send({"text": "/model", **topic}, with_buttons)
    card = Card(hub, calls)
    assert card.fields["message_thread_id"] == 7
    data = card.buttons["Close"][:-1] + "c1"
    card.tap("", data=data)
    assert card.said == "Not applied." and chosen(hub) == []                    # as if tapped outside the topic
    card.tap("", data=data, topic=topic)
    assert chosen(hub) == [{"provider": "lm-studio", "model": "studio-b"}]
    (session, row), = runtime.default_store()._sessions.items()
    assert row and session == hub.orch._channel_session_now(SessionSource(
        channel="telegram", sender=str(OWNER), thread_id=f"{OWNER}:topic:7", chat_type="thread"), False)


def test_a_preset_of_several_models_is_offered_and_says_whom_it_asks(hub):
    moa.save_preset(moa.validate_preset("council", proposers=["ollama:model-01", "ollama:model-02"], aggregator="lm-studio:studio-a"))
    try:
        card = ask_for_models(hub)
        card.tap("Several models together")
        assert "moa:council (asks 3 models, all on this hub's own servers)" in card.text
        card.tap("council")
    finally:
        moa.delete_preset("council")
    assert chosen(hub) == [{"provider": "moa", "model": "council"}] and "Each message is sent to 3 models" in card.text


def test_only_the_owner_gets_a_list_and_only_the_owners_tap_on_that_message_counts(hub):
    refused = hub.send({"text": "/model"}, answered, sender=GUEST)
    assert not with_buttons(refused) and "studio" not in words(refused)
    card = ask_for_models(hub)
    before = card.text
    for wrong in ({"sender": GUEST}, {"chat": GUEST}, {"message_id": card.id + 5000}, {"sender": GUEST, "chat": GUEST}):
        calls = card.tap("Ollama", **wrong)
        assert card.said == "Not applied." and "editMessageText" not in methods(calls)
    for data in ("h106:short:c0", card.buttons["Close"][:-1] + "c0123", card.buttons["Close"][:-1] + "c998",
                 card.buttons["Close"][:-1] + "z1"):
        card.tap("", data=data)
        assert card.said == "Not applied."
    assert card.text == before and chosen(hub) == []


def test_a_used_replaced_closed_or_old_list_changes_nothing_and_loses_its_buttons(hub, monkeypatch):
    def dead(card, data):
        kept = chosen(hub)
        calls = card.tap("", data=data)
        assert card.said == "This list is closed. Send /model for a new list." and chosen(hub) == kept
        assert ("editMessageReplyMarkup", {"inline_keyboard": []}) in [
            (m, f.get("reply_markup")) for m, f, _ in calls]

    first = ask_for_models(hub)
    one = first.buttons["Close"][:-1] + "c0"
    second = ask_for_models(hub)
    dead(first, one)                                                            # replaced
    two = second.buttons["Close"][:-1] + "c0"
    second.tap("", data=two)
    assert chosen(hub) == [{"provider": "lm-studio", "model": "studio-a"}]
    dead(second, second_choice := two[:-1] + "1")                               # used
    third = ask_for_models(hub)
    third.tap("Close")
    assert "Nothing changed" in third.text
    dead(third, second_choice)
    fourth = ask_for_models(hub)
    old = fourth.buttons["Close"][:-1] + "c1"
    next(iter(hub.orch.model_cards._open.values())).made -= model_picker.LASTS_S + 1
    dead(fourth, old)                                                           # too old
    fifth = ask_for_models(hub)
    monkeypatch.setitem(hub.orch.__dict__, "_model_cards", None)                # what a restart leaves
    dead(fifth, fifth.buttons["Close"][:-1] + "c1")


def test_a_list_of_a_conversation_that_was_left_does_not_set_the_new_one(hub, monkeypatch):
    monkeypatch.setitem(hub.orch._runtime_settings, "channels.pending_inputs_enabled", False)
    say(hub, "answer from")                                                 # an empty one is not copied
    card = ask_for_models(hub)
    hub.send({"text": "/branch"}, answered)
    data = card.buttons["Close"][:-1] + "c1"
    card.tap("", data=data)
    assert "another conversation" in card.said and "nothing changed" in card.text and chosen(hub) == []


def test_a_model_that_left_its_server_is_refused_at_the_tap_and_the_list_stays(hub, monkeypatch):
    card = ask_for_models(hub)
    card.tap("Ollama")
    monkeypatch.setattr(hub.ollama, "models", ["model-01"])
    card.tap("model-05")
    assert card.said == "Nothing changed." and "There is no model named model-05 on Ollama" in card.text
    card.tap("model-01")
    assert chosen(hub) == [{"provider": "ollama", "model": "model-01"}]


def test_a_choice_that_cannot_be_saved_says_so(hub, monkeypatch):
    card = ask_for_models(hub)
    card.tap("LM Studio")

    def full(*_args, **_kwargs):
        raise OSError("disk full")

    monkeypatch.setattr(runtime.default_store(), "_save", full)
    card.tap("studio-b")
    assert card.text == "The choice could not be saved; nothing changed." and chosen(hub) == []


def test_a_cloud_model_is_used_only_after_a_second_tap_that_names_where_messages_go_and_the_price(hub, monkeypatch):
    cloud = hub.client.portal.call(Cloud().attach, hub.orch)
    listed = ask_for_models(hub)
    assert "Gemini" not in " ".join(listed.buttons) and "Gemini cannot be chosen now" in listed.text
    assert "llm.chat_cloud_models is off" in listed.text

    settings_db.put_category("llm", {"chat_cloud_models": True})
    hub.orch.load_runtime_settings()
    card = ask_for_models(hub)
    card.tap("Gemini")
    unasked = next(d for t, d in card.buttons.items() if "gemini-2.5-pro" in t)
    card.tap("", data=unasked[:-len(unasked.rsplit(":", 1)[1])] + "y" + unasked.rsplit(":", 1)[1][1:])
    assert chosen(hub) == []                                                    # a yes before the question only asks
    card.tap("", data=unasked)
    assert "Use gemini:gemini-2.5-pro in this conversation?" in card.text and chosen(hub) == []
    assert "would leave this machine for Gemini" in card.text and "per million tokens" in card.text
    card.tap("Back")
    card.tap("Gemini")
    card.tap("gemini-2.5-pro")

    warned = selection_guards.Finding("cost", "confirm_expensive", selection_guards.Choice("m", "gemini", "x"),
                                      "It became very expensive", {"price": "unknown"})
    monkeypatch.setattr(selection_guards, "evaluate", lambda _choices: [warned])
    card.tap("Use it")                                                          # not what was asked: asked again
    assert "It became very expensive" in card.text and chosen(hub) == []
    card.tap("Use it")
    assert chosen(hub) == [{"provider": "gemini", "model": "gemini-2.5-pro"}]
    assert "now leave this machine for Gemini" in card.text
    say(hub, "answer from the cloud")
    assert cloud.wire


def test_a_preset_with_a_cloud_member_asks_with_that_members_price_and_warnings(hub, monkeypatch):
    cost = settings_db.get_value(*selection_guards.COST_SETTING)
    hub.client.portal.call(Cloud().attach, hub.orch)
    settings_db.put_category("llm", {"chat_cloud_models": True})
    settings_db.put_category(selection_guards.COST_SETTING[0], {selection_guards.COST_SETTING[1]: 1})
    hub.orch.load_runtime_settings()
    moa.save_preset(moa.validate_preset("mixed", proposers=["ollama:model-01", "gemini"], aggregator="gemini:gemini-2.5-pro"))
    try:
        card = ask_for_models(hub)
        card.tap("Several models together")
        card.tap("mixed")
        assert "Use moa:mixed in this conversation?" in card.text and "leave this machine" in card.text
        for member in ("gemini-2.5-flash", "gemini-2.5-pro"):                   # the first is what "gemini" means here
            assert f"gemini:{member}: List price $" in card.text and f"{member} costs $" in card.text
        assert chosen(hub) == []
        card.tap("Use it")
    finally:
        moa.delete_preset("mixed")
        settings_db.put_category(selection_guards.COST_SETTING[0], {selection_guards.COST_SETTING[1]: cost})
    assert chosen(hub) == [{"provider": "moa", "model": "mixed"}]


def test_a_vendor_that_may_train_on_messages_is_accepted_only_with_an_audit_row(hub, monkeypatch):
    hub.client.portal.call(Cloud().attach, hub.orch)
    settings_db.put_category("llm", {"chat_cloud_models": True})
    hub.orch.load_runtime_settings()
    monkeypatch.setattr(selection_guards, "evaluate", lambda choices: [selection_guards.Finding(
        "data_policy", "acknowledge_training", choices[0], "The vendor may train on your prompts",
        {"policy": "trains-on-inputs", "provider": "gemini"})])
    rows, log = [], hub.orch.audit.log

    def failing(event, *args, **kwargs):
        raise OSError("no audit log")

    monkeypatch.setattr(hub.orch.audit, "log", failing)
    card = ask_for_models(hub)
    card.tap("Gemini")
    card.tap("gemini-2.5-pro")
    assert "may train on your prompts" in card.text
    card.tap("Use it")
    assert "could not be written to the audit log" in card.text and chosen(hub) == []
    monkeypatch.setattr(hub.orch.audit, "log", lambda event, *a, **k: rows.append(event) or log(event, *a, **k))
    card.tap("gemini-2.5-pro")
    card.tap("Use it")
    assert [row.action_taken for row in rows if "gemini-2.5-pro" in row.content_preview] == ["model_training_consent"]
    assert chosen(hub) == [{"provider": "gemini", "model": "gemini-2.5-pro"}]


def test_what_was_chosen_is_said_even_when_telegram_refuses_the_edit(hub):
    card = ask_for_models(hub)
    hub.answers["editMessageText"] = [(500, {"description": "later"})] * 4
    card.tap("LM Studio")
    assert card.said == "The list could not be updated. Tap again."
    hub.answers["editMessageText"] = [(400, {"description": "Bad Request: message can't be edited"})]
    calls = card.tap("", data=card.buttons["Close"][:-1] + "c1")
    hub.answers.clear()
    assert "lm-studio:studio-b now answers this conversation" in words(calls)
    assert chosen(hub) == [{"provider": "lm-studio", "model": "studio-b"}]


def test_a_card_that_surely_did_not_arrive_leaves_the_words(hub):
    hub.answers["sendMessage"] = [(400, {"description": "Bad Request: BUTTON_DATA_INVALID"})]
    calls = hub.send({"text": "/model"}, lambda c: methods(c).count("sendMessage") >= 2)
    hub.answers.clear()
    card, plain = [fields for method, fields, _ in calls if method == "sendMessage"]
    assert "reply_markup" in card and "reply_markup" not in plain and plain["text"] == card["text"]
    assert not hub.orch.model_cards._open


def test_two_taps_at_once_make_one_choice(hub):
    card = ask_for_models(hub)
    root = card.buttons["Close"][:-1]
    state = next(iter(hub.orch.model_cards._open.values()))

    async def both():
        def tap(number):
            return hub.orch.channel_pending_callback({"id": str(number), "data": f"{root}c{number}", "from": {"id": OWNER},
                "message": {"message_id": state.message_id, "chat": {"id": OWNER, "type": "private"}}})
        return await asyncio.gather(tap(0), tap(1))

    one, two = hub.client.portal.call(both)
    assert one.applied and not two.applied and "last tap" in two.notice
    assert chosen(hub) == [{"provider": "lm-studio", "model": "studio-a"}]


def test_a_long_name_is_whole_in_the_text_and_no_page_is_too_long_for_one_message():
    choices = tuple(model_picker.Choice("ollama", f"{n:03}-" + "x" * 252, "Ollama", "a" * 60) for n in range(30))
    card = model_picker.ModelCard(choices, "s", "1", "1", None, now="n" * 300)
    for number in range(4):
        text, markup = card.page(number)
        assert len(text) < 4096
        for choice in choices[number * 8:number * 8 + 8]:
            assert choice.label in text
        for row in markup["inline_keyboard"]:
            assert all(len(button["callback_data"].encode()) <= 64 for button in row)
