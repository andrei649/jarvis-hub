"""The Comms page reads a thread with the answers its sender already got.

Every message goes in through ``Gateway.route`` and a real channel turn over the real
Telegram adapter (only the Bot API and the model are fake), and the thread is read back over
``GET /api/channels/inbox/{thread_id}``, as the page does.
"""

from __future__ import annotations

import asyncio
import json
import time
from types import SimpleNamespace

import httpx
import pytest

from agents.core import session_background as background
from agents.core import session_loops
from agents.core.autonomy.jobs import JobRunner, JobStore
from agents.core.channel_inbox import ChannelInboxStore
from agents.core.channel_reply import ChannelReplyBroker
from agents.core.channels import outbound_safety
from agents.core.channels.gateway import Gateway
from agents.core.channels.media_delivery import DeliverableFile
from agents.core.channels.outbound import send_to_target
from agents.core.channels.telegram import TelegramChannel
from tests.h062_fixture import OWNER_CHAT, OWNER_USER, hub, web_app
from tests.test_h072_background_chat import ANSWER as BG_ANSWER
from tests.test_h072_background_chat import chat  # noqa: F401 - a fixture

ANSWER = "Friday works, 3pm."


class BotApi:
    """The Bot API: what each chat shows, by message id. ``refuse`` names what fails next."""

    is_closed = False

    def __init__(self):
        self.shown: dict[int, tuple[int, str]] = {}
        self.refuse: dict[str, object] = {}

    async def post(self, url, json=None, data=None, **_kwargs):
        json = json or data
        method = url.rsplit("/", 1)[-1]
        failure = self.refuse.get(method)
        request = httpx.Request("POST", url)
        if isinstance(failure, Exception):
            raise failure
        if failure:
            return httpx.Response(failure, request=request, json={"ok": False, "description": "no"})
        message_id = json.get("message_id") or len(self.shown) + 101
        if method in ("sendMessage", "editMessageText"):
            self.shown[message_id] = (json["chat_id"], json["text"])
        return httpx.Response(200, request=request, json={"ok": True, "result": {"message_id": message_id}})

    async def aclose(self):
        return None

    def texts(self, chat=OWNER_CHAT):
        return [text for cid, text in self.shown.values() if str(cid) == str(chat)]


@pytest.fixture
def rig(tmp_path, monkeypatch):
    monkeypatch.setattr(outbound_safety, "_known_redactor", None)

    def build(answer=ANSWER, *, stream=False, settings=None, **store):
        adapter = TelegramChannel("fixture")
        adapter.client = api = BotApi()
        orch, _, _ = hub(tmp_path, monkeypatch,
                         {"channels.streaming_replies": stream, **(settings or {})}, telegram=adapter)

        async def whole(text, channel="voice", agent_override=None):
            command = await orch._dispatch_command(text)
            return command.reply if command is not None else await said(text)

        async def said(text):
            return (await answer(text)) if callable(answer) else answer

        async def streamed(text, channel="voice", on_token=None, **_kwargs):
            reply = await said(text)
            for word in reply.split(" "):
                await on_token(word + " ")
            return reply

        orch.handle_input, orch.handle_input_stream = whole, streamed
        orch.channel_inbox = ChannelInboxStore(tmp_path / "inbox.json", **store)
        gateway = Gateway(handler=orch.channel_handler, inbox_store=orch.channel_inbox,
                          pending_handler=orch.channel_pending_handler)
        gateway.set_rate_limit(1000)
        adapter.handler = gateway.route
        return SimpleNamespace(orch=orch, api=api, gateway=gateway, inbox=orch.channel_inbox, adapter=adapter)

    return build


async def write(hub_, text, *, chat=OWNER_CHAT, sender=OWNER_USER, **extra):
    return await hub_.gateway.route(text, channel="telegram", chat_id=chat, sender=str(sender),
                                    **{"chat_type": "private", **extra})


async def read(hub_, monkeypatch):
    """(the row in the list, the thread's messages) of the newest thread, over the routes."""
    async with web_app(hub_.orch, monkeypatch) as client:
        row = (await client.get("/api/channels/inbox")).json()["threads"][0]
        body = (await client.get(f"/api/channels/inbox/{row['thread_id']}?limit=200")).json()
    return row, body["messages"]


def turns(messages):
    return [(m["direction"], m["text"]) for m in messages]


@pytest.mark.parametrize("stream", [False, True], ids=["whole", "written in place"])
async def test_the_answer_a_sender_got_stands_under_the_message_it_answers(rig, monkeypatch, stream):
    hub_ = rig(stream=stream)
    await write(hub_, "Are you free on Friday?")
    await write(hub_, "Great, and where?")

    assert hub_.api.texts() == [ANSWER, ANSWER]
    row, messages = await read(hub_, monkeypatch)
    assert turns(messages) == [("in", "Are you free on Friday?"), ("out", ANSWER),
                               ("in", "Great, and where?"), ("out", ANSWER)]
    assert [m["reply_to"] for m in messages] == ["", messages[0]["id"], "", messages[2]["id"]]
    assert all(m["automatic"] for m in messages if m["direction"] == "out")
    # Nobody has read the thread yet: it still waits for a person, under the sender's words.
    assert (row["unread"], row["preview"], row["from"]) == (True, "Great, and where?", str(OWNER_USER))
    assert row["last_message_id"] == messages[2]["id"]
    # The open page reads the thread again when the answer lands after the message.
    assert row["newest_id"] == messages[3]["id"]


async def test_a_reply_from_the_page_still_marks_the_thread_answered(rig, monkeypatch):
    hub_ = rig()
    await write(hub_, "Are you free on Friday?")
    thread = hub_.inbox.threads()[0]
    task = SimpleNamespace(payload={"thread_id": thread["thread_id"], "message_id": thread["last_message_id"],
                                    "channel": "telegram", "text": "See you at the cafe.",
                                    "reply": thread["reply"]})

    async def approve(_text):                 # /approve runs the reply inside a turn of that chat
        assert (await ChannelReplyBroker(
            inbox=hub_.inbox, channel_manager=hub_.orch.channel_manager).execute(task))["status"] == "ok"
        return "Approved."

    hub_.orch.handle_input = lambda text, *_a, **_kw: approve(text)
    await write(hub_, "send it")

    _row, messages = await read(hub_, monkeypatch)
    assert turns(messages)[2:] == [("in", "send it"), ("out", "See you at the cafe."), ("out", "Approved.")]
    assert [m["automatic"] for m in messages[3:]] == [False, True]      # listed once, as the owner's
    assert hub_.inbox.threads()[0]["unread"] is False


async def test_only_what_reached_the_chat_is_an_answer(rig, monkeypatch):
    hub_ = rig()
    hub_.api.refuse = {"sendMessage": 400}
    await write(hub_, "refused")
    hub_.api.refuse = {"sendMessage": httpx.ReadTimeout("no answer")}
    await write(hub_, "lost")
    hub_.api.refuse = {}
    hub_.orch.handle_input = lambda *_a, **_kw: asyncio.sleep(0, "[SILENT]")
    await write(hub_, "nothing to say")
    await write(hub_, "seen in the room", observe_only=True, chat_type="group")

    _row, messages = await read(hub_, monkeypatch)
    assert turns(messages) == [("in", "refused"), ("in", "lost"), ("out", ANSWER),
                               ("in", "nothing to say"), ("in", "seen in the room")]
    # Telegram never confirmed this one, so it may or may not have arrived.
    assert [m["unconfirmed"] for m in messages] == [False, False, True, False, False]


async def test_a_streamed_answer_whose_last_edit_was_lost_is_unconfirmed(rig, monkeypatch):
    hub_ = rig(stream=True)
    hub_.api.refuse = {"editMessageText": httpx.ReadTimeout("no answer")}
    await write(hub_, "Are you free on Friday?")

    _row, messages = await read(hub_, monkeypatch)
    assert turns(messages) == [("in", "Are you free on Friday?"), ("out", ANSWER)]
    assert messages[1]["unconfirmed"] is True


async def test_an_answer_is_kept_as_it_was_sent_without_secrets_or_file_paths(rig, monkeypatch, tmp_path):
    key = "sk-ant-api03-" + "A1b2C3d4" * 6
    hub_ = rig(f"The key is {key}.\nMEDIA: {tmp_path}/private/report.pdf")
    await write(hub_, "send me the report")

    _row, messages = await read(hub_, monkeypatch)
    answer = messages[1]["text"]
    assert key not in " ".join(hub_.api.texts()) and answer.startswith("The key is ")
    assert answer.endswith("[file to attach: report.pdf]")
    stored = (tmp_path / "inbox.json").read_text(encoding="utf-8")
    assert key not in stored and "private/report.pdf" not in stored


REFUSED = "Attachment 1 was not sent: it is not in a folder Nerva may send from."
OWNER_ONLY = "Files are sent only to the owner, in a private chat; none were attached."
WORDS = "Here is the report you asked for."


async def _reply_with_files(rig, monkeypatch, reply, *, stream=False, sender=OWNER_USER):
    """(the hub, the thread's answers) of one message that arrived over Telegram itself."""
    hub_ = rig(reply, stream=stream)
    await hub_.adapter._handle_update({"update_id": 1, "message": {
        "message_id": 9, "date": time.time(), "text": "send me the report",
        "chat": {"id": sender, "type": "private"}, "from": {"id": sender}}})
    await hub_.adapter._flush_all_turns()
    _row, messages = await read(hub_, monkeypatch)
    return hub_, [text for direction, text in turns(messages) if direction == "out"]


@pytest.mark.parametrize("stream", [False, True], ids=["whole", "written in place"])
async def test_a_refused_file_stands_in_the_thread_as_the_chat_was_told(rig, monkeypatch, tmp_path, stream):
    reply = f"{WORDS}\nMEDIA: {tmp_path}/report.pdf"
    hub_, answers = await _reply_with_files(rig, monkeypatch, reply, stream=stream)
    assert hub_.api.texts(OWNER_USER)[-1] == REFUSED
    assert answers == [f"{WORDS}\n{REFUSED}"]


@pytest.mark.parametrize("stream", [False, True], ids=["whole", "written in place"])
async def test_a_file_a_guest_does_not_get_is_not_named_in_their_thread(rig, monkeypatch, tmp_path, stream):
    hub_, answers = await _reply_with_files(rig, monkeypatch, f"{WORDS}\nMEDIA: {tmp_path}/report.pdf",
                                            stream=stream, sender=77)
    assert hub_.api.texts(77)[-1] == OWNER_ONLY and answers == [f"{WORDS}\n{OWNER_ONLY}"]


@pytest.mark.parametrize("stream", [False, True], ids=["whole", "written in place"])
async def test_a_reply_that_is_only_a_refused_file_is_in_the_thread_too(rig, monkeypatch, tmp_path, stream):
    hub_, answers = await _reply_with_files(rig, monkeypatch, f"MEDIA: {tmp_path}/report.pdf", stream=stream)
    assert hub_.api.texts(OWNER_USER)[-1] == REFUSED and answers == [REFUSED]


@pytest.mark.parametrize("stream", [False, True], ids=["whole", "written in place"])
async def test_of_several_files_the_thread_says_which_arrived_and_why_another_did_not(
        rig, monkeypatch, tmp_path, stream, action_kernel_off):      # with it on every file waits for the owner
    sent = tmp_path / "out"
    sent.mkdir()
    (sent / "plan.txt").write_text("the plan", encoding="utf-8")
    monkeypatch.setenv("JARVIS_MEDIA_DELIVERY_DIRS", str(sent))
    reply = f"{WORDS}\nMEDIA: {sent}/plan.txt\nMEDIA: {tmp_path}/report.pdf"
    _hub, answers = await _reply_with_files(rig, monkeypatch, reply, stream=stream)
    assert answers == [f"{WORDS}\n[file: plan.txt]\n{REFUSED.replace('1', '2')}"]


async def test_a_refusal_the_chat_never_got_is_not_in_the_thread(rig, monkeypatch, tmp_path):
    from agents.core.channels.telegram import TelegramChannel as Channel

    post = Channel._post

    async def no_service_line(self, url, **kwargs):
        if "was not sent" in str(kwargs.get("json", {}).get("text", "")):
            return httpx.Response(400, request=httpx.Request("POST", url), json={"ok": False, "description": "no"})
        return await post(self, url, **kwargs)

    monkeypatch.setattr(Channel, "_post", no_service_line)
    hub_, answers = await _reply_with_files(rig, monkeypatch, f"{WORDS}\nMEDIA: {tmp_path}/report.pdf")
    assert hub_.api.texts(OWNER_USER) == [WORDS] and answers == [WORDS]


async def test_an_answer_stopped_while_an_earlier_frame_is_still_leaving_is_in_the_thread(rig, monkeypatch):
    """/stop while the final text waits for a frame of the same message: it ends as a cancelled
    send, and the part that the chat shows is in its thread."""
    hub_ = rig("Yes.")
    await write(hub_, "Are you free?")
    draft = hub_.adapter.begin_stream(chat_id=OWNER_CHAT)
    await draft.push("Friday works")
    leaving, go, post = asyncio.Event(), asyncio.Event(), hub_.api.post

    async def slow(url, **kwargs):
        leaving.set()
        await go.wait()
        return await post(url, **kwargs)

    monkeypatch.setattr(hub_.api, "post", slow)
    draft._interval = 0
    frame = asyncio.create_task(draft.push(", 3pm."))
    await asyncio.wait_for(leaving.wait(), 5)
    final = asyncio.create_task(draft.finish(ANSWER))
    await asyncio.sleep(0)
    final.cancel()
    with pytest.raises(asyncio.CancelledError):
        await final
    go.set()
    await frame
    _row, messages = await read(hub_, monkeypatch)
    assert turns(messages) == [("in", "Are you free?"), ("out", "Yes."), ("out", ANSWER)]


async def test_an_answer_goes_only_into_the_thread_of_the_chat_it_was_sent_to(rig, monkeypatch):
    async def tells_another_chat(_text):
        await hub_.orch.channel_manager.send("telegram", "Sam asks about Friday.", chat_id=900)
        return "I passed it on."

    hub_ = rig(tells_another_chat)
    await write(hub_, "tell Kim")
    await hub_.orch.channel_manager.send("telegram", "Good morning.", chat_id=900)          # no turn

    assert hub_.api.texts(900) == ["Sam asks about Friday.", "Good morning."]
    _row, messages = await read(hub_, monkeypatch)
    assert turns(messages) == [("in", "tell Kim"), ("out", "I passed it on.")]


# ── what Nerva sends when no message is being answered ───────────────────────

async def test_the_reply_to_a_background_task_is_in_the_thread_that_asked_for_it(chat, tmp_path):  # noqa: F811
    inbox = ChannelInboxStore(tmp_path / "inbox.json")
    gateway = Gateway(handler=chat.orch.channel_handler, inbox_store=inbox)
    say = {"channel": "telegram", "sender": "42", "chat_id": "42", "chat_type": "private"}
    await gateway.route("/bg List the decisions", **say)
    await background.scan(chat.orch)
    await gateway.route("hello", **say)

    messages = inbox.messages(inbox.threads()[0]["thread_id"])
    assert [m["text"] for m in messages if m["direction"] == "out"] == [text for _chat, text in chat.adapter.sent]
    assert turns(messages)[2:4] == [("out", f"Background task finished.\n\n{BG_ANSWER}"), ("in", "hello")]
    assert messages[2]["automatic"] is True


async def _remind(hub_, tmp_path):
    jobs = JobRunner(JobStore(tmp_path / "jobs.db"), orch=hub_.orch, scheduler=lambda: None, quiet=lambda: False)
    job = jobs.create(name="reminder", schedule_text="0 9 * * *", options={},
                      action={"type": "remind", "message": "Call the plumber."})
    assert (await jobs.fire(job.id)).status == "ok"


async def _wake_a_loop(hub_, _tmp_path):
    route = {"channel": "telegram", "chat": str(OWNER_CHAT), "sender": str(OWNER_USER), "scope": "dm"}
    assert await session_loops._deliver(hub_.orch, route, "Call the plumber.")


async def _send_from_the_page(hub_, _tmp_path):
    assert (await send_to_target(hub_.orch, "telegram", "Call the plumber."))["ok"]


async def _send_a_scheduled_text(hub_, _tmp_path):
    assert await hub_.orch.channels["telegram"].send_scheduled_text("Call the plumber.", chat_id=OWNER_CHAT)


@pytest.mark.parametrize("send", [_remind, _wake_a_loop, _send_from_the_page, _send_a_scheduled_text])
async def test_what_is_sent_between_two_messages_stands_between_them(rig, monkeypatch, tmp_path, send):
    hub_ = rig()
    hub_.orch.channels = hub_.orch.channel_manager.channels
    await write(hub_, "good morning")
    await send(hub_, tmp_path)
    await write(hub_, "I did")

    assert hub_.api.texts() == [ANSWER, "Call the plumber.", ANSWER]
    row, messages = await read(hub_, monkeypatch)
    assert turns(messages) == [("in", "good morning"), ("out", ANSWER), ("out", "Call the plumber."),
                               ("in", "I did"), ("out", ANSWER)]
    assert messages[2]["automatic"] is True and messages[2]["reply_to"] == ""
    assert (row["unread"], row["preview"]) == (True, "I did")


async def test_a_message_nerva_passes_on_is_in_the_thread_of_the_one_who_got_it(rig):
    async def passes_on(text):
        if text == "tell Kim":
            await hub_.orch.channel_manager.send("telegram", "Sam asks about Friday.", chat_id=900)
            hub_.api.refuse = {"sendMessage": httpx.ReadTimeout("no answer")}
            await hub_.orch.channel_manager.channels["telegram"].send("Are you there?", chat_id=900)
            hub_.api.refuse = {"sendMessage": 400}
            await hub_.orch.channel_manager.channels["telegram"].send("Never sent.", chat_id=900)
            hub_.api.refuse = {}
        return "Fine."

    hub_ = rig(passes_on)
    await write(hub_, "hello", chat=900, sender=900)
    await write(hub_, "tell Kim")

    threads = {t["from"]: hub_.inbox.messages(t["thread_id"]) for t in hub_.inbox.threads()}
    assert turns(threads["900"]) == [("in", "hello"), ("out", "Fine."), ("out", "Sam asks about Friday."),
                                     ("out", "Are you there?")]
    assert [m["unconfirmed"] for m in threads["900"]] == [False, False, False, True]
    assert turns(threads[str(OWNER_USER)]) == [("in", "tell Kim"), ("out", "Fine.")]


@pytest.mark.parametrize("through", ["manager", "adapter"])
async def test_a_send_that_was_stopped_midway_may_have_arrived(rig, through):
    hub_ = rig()
    await write(hub_, "hello")
    posting = asyncio.Event()

    async def hangs(*_args, **_kwargs):
        posting.set()
        await asyncio.sleep(30)

    hub_.api.post = hangs
    manager = hub_.orch.channel_manager
    send = (manager.send("telegram", "On my way.", chat_id=OWNER_CHAT) if through == "manager"
            else manager.channels["telegram"].send("On my way.", chat_id=OWNER_CHAT))
    task = asyncio.create_task(send)
    await asyncio.wait_for(posting.wait(), 5)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    (thread,) = hub_.inbox.threads()
    last = hub_.inbox.messages(thread["thread_id"])[-1]
    assert (last["text"], last["unconfirmed"]) == ("On my way.", True)


async def test_a_message_to_a_whole_group_is_in_no_ones_thread(rig):
    hub_ = rig()
    await write(hub_, "hello all", chat=-100, sender=7, chat_type="group")
    await hub_.orch.channel_manager.send("telegram", "The build is red.", chat_id=-100)
    await hub_.orch.channel_manager.send("telegram", "Good morning.", chat_id=901)      # never wrote here

    (thread,) = hub_.inbox.threads()
    assert turns(hub_.inbox.messages(thread["thread_id"])) == [("in", "hello all"), ("out", ANSWER)]


async def test_what_the_page_names_as_not_listed_is_not_in_the_thread(rig):
    """The page tells its reader about these; one that is stored after all makes it wrong."""
    hub_ = rig()
    await write(hub_, "hello")
    adapter = hub_.orch.channel_manager.channels["telegram"]
    assert await adapter.send_card(OWNER_CHAT, {"text": "Approve task 5?", "buttons": []})
    assert await adapter.request_decision_reason(5, chat_id=OWNER_CHAT)
    hub_.gateway.set_rate_limit(1)
    assert "Rate limit" in await write(hub_, "one too many")

    assert len(hub_.api.texts()) == 3
    (thread,) = hub_.inbox.threads()
    assert turns(hub_.inbox.messages(thread["thread_id"])) == [("in", "hello"), ("out", ANSWER)]


async def _arrives(hub_, message_id, shown, **what):
    """One update from the paired sender, until the chat shows *shown* messages."""
    await hub_.adapter._handle_update({"update_id": message_id, "message": {
        "message_id": message_id, "date": int(time.time()), "from": {"id": OWNER_USER},
        "chat": {"id": OWNER_CHAT, "type": "private"}, **what}})
    for _ in range(200):
        if len(hub_.api.texts()) >= shown:
            return
        await asyncio.sleep(0.01)
    raise AssertionError(hub_.api.texts())


async def test_of_what_nerva_could_not_take_only_its_short_reply_is_in_the_thread(rig):
    """The page says that the sender's half of these is missing: a picture, a place or a file sent
    without words and not read, a /deny with nothing to deny, a pairing link that is not valid."""
    hub_ = rig()
    await write(hub_, "hello")
    await _arrives(hub_, 2, 2, photo=[{"file_id": "p", "file_unique_id": "p", "width": 1, "height": 1, "file_size": 10}])
    await _arrives(hub_, 3, 3, location={"latitude": 1.0, "longitude": 2.0})
    await _arrives(hub_, 4, 4, document={"file_id": "d", "file_unique_id": "d", "file_name": "a.bin",
                                         "mime_type": "application/octet-stream", "file_size": 10})
    await _arrives(hub_, 5, 5, text="/deny because")
    await _arrives(hub_, 6, 6, text="/start not-a-link")

    (thread,) = hub_.inbox.threads()
    kept = turns(hub_.inbox.messages(thread["thread_id"]))
    assert kept[:2] == [("in", "hello"), ("out", ANSWER)]
    assert [way for way, _text in kept[2:]] == ["out"] * 5
    assert [text for _way, text in kept[2:]] == hub_.api.texts()[1:]
    assert "not-a-link" not in str(kept) and "because" not in str(kept)


async def test_an_answer_stopped_while_it_is_written_is_not_in_the_thread_as_the_page_says(rig):
    waits, never = asyncio.Event(), asyncio.Event()

    async def begins(_text):
        return "unused"

    hub_ = rig(begins, stream=True)

    async def streamed(text, channel="voice", on_token=None, **_kwargs):
        await on_token("Friday works ")
        waits.set()
        await never.wait()

    hub_.orch.handle_input_stream = streamed
    turn = asyncio.create_task(write(hub_, "Are you free?"))
    await asyncio.wait_for(waits.wait(), 5)
    turn.cancel()
    await asyncio.gather(turn, return_exceptions=True)
    (thread,) = hub_.inbox.threads()
    assert turns(hub_.inbox.messages(thread["thread_id"])) == [("in", "Are you free?")]
    assert "Friday works" in hub_.api.texts()[0]


async def test_a_file_sent_between_two_messages_is_named(rig):
    hub_ = rig()
    await write(hub_, "save this")
    file = DeliverableFile("talk.json", b"{}", "application/json", "0")
    assert await hub_.orch.channel_manager.channels["telegram"].send_file(OWNER_CHAT, file)
    (thread,) = hub_.inbox.threads()
    assert turns(hub_.inbox.messages(thread["thread_id"]))[2:] == [("out", "[file: talk.json]")]


async def test_two_senders_at_once_each_keep_their_own_answer(rig):
    async def slow(text):
        await asyncio.sleep(0.02 if "Sam" in text else 0)
        return f"Hello {text.split()[-1]}"

    hub_ = rig(slow)
    await asyncio.gather(write(hub_, "I am Sam", chat=7, sender=7), write(hub_, "I am Kim", chat=8, sender=8))

    threads = {t["from"]: turns(hub_.inbox.messages(t["thread_id"])) for t in hub_.inbox.threads()}
    assert threads == {"7": [("in", "I am Sam"), ("out", "Hello Sam")],
                       "8": [("in", "I am Kim"), ("out", "Hello Kim")]}


async def test_a_question_and_what_the_sender_answered_are_both_in_the_thread(rig, monkeypatch):
    async def ask(_text):
        out = await hub_.orch._pending_input_service().clarify(
            {"question": "Which day?", "choices": ["Friday", "Monday"]})
        return f"Booked: {out['user_response']}"

    hub_ = rig(ask, settings={"channels.pending_inputs_enabled": True})
    turn = asyncio.create_task(write(hub_, "book a table"))
    for _ in range(200):
        await asyncio.sleep(0.005)
        if hub_.orch.__dict__.get("_pending_inputs") and hub_.orch._pending_inputs._delivered:
            break
    await write(hub_, "7")
    await write(hub_, "Monday")
    await asyncio.wait_for(turn, 5)

    _row, messages = await read(hub_, monkeypatch)
    assert messages[1]["text"].startswith("Which day?")
    assert turns(messages)[2:] == [
        ("in", "7"), ("out", "Choose a listed option by number or label; the question is still waiting."),
        ("in", "Monday"), ("out", "Booked: Monday")]
    assert messages[3]["reply_to"] == messages[2]["id"]


async def test_a_failing_store_costs_the_copy_and_not_the_answer(rig, monkeypatch):
    hub_ = rig()

    def broken(*_args, **_kwargs):
        raise OSError("disk full")

    monkeypatch.setattr(hub_.inbox, "record_outbound", broken)
    assert await write(hub_, "Are you free on Friday?") == ANSWER
    assert hub_.api.texts() == [ANSWER]


# ── the list row, whatever is left of a thread ───────────────────────────────

def test_a_thread_whose_oldest_kept_message_is_a_reply_is_still_the_senders(tmp_path):
    inbox = ChannelInboxStore(tmp_path / "inbox.json", max_messages=2)
    thread_id = inbox.record_inbound("telegram", "q1", sender="42", metadata={"chat_id": 9})["thread_id"]
    inbox.record_outbound("telegram", "our reply", thread_id=thread_id, metadata={"chat_id": 9})
    inbox.record_inbound("telegram", "q2", sender="42", metadata={"chat_id": 9})
    row = inbox.threads()[0]
    assert (row["from"], row["sender"]) == ("42", "42")

    # With only answers left nobody is named as the sender, least of all Nerva.
    other = inbox.record_inbound("telegram", "hello", sender="7", metadata={"chat_id": 7})
    inbox.record_inbound("telegram", "hello again", sender="7", metadata={"chat_id": 7})
    inbox.record_outbound("telegram", "late answer", thread_id=thread_id, metadata={"chat_id": 9}, automatic=True)
    row = inbox.thread(thread_id)
    assert (row["from"], row["preview"], row["unread"], row["count"]) == ("telegram", "late answer", False, 1)
    assert row["reply"] == {"chat_id": 9} and row["last_message_id"]
    assert inbox.thread(other["thread_id"])["unread"] is True


def test_answers_do_not_halve_the_messages_kept_from_people(tmp_path):
    """500 messages were kept before Nerva's answers were stored beside them."""
    inbox = ChannelInboxStore(tmp_path / "inbox.json")
    inbox._save = lambda: None
    for n in range(520):
        got = inbox.record_inbound("telegram", f"q{n}", sender="42", metadata={"chat_id": 9})
        inbox.record_outbound("telegram", f"a{n}", thread_id=got["thread_id"], automatic=True)
    kept = inbox.messages(got["thread_id"], limit=5000)
    assert sum(m["direction"] == "in" for m in kept) == 500


def test_a_loop_that_talks_all_day_pushes_out_only_its_own_messages(tmp_path):
    inbox = ChannelInboxStore(tmp_path / "inbox.json", max_messages=5)
    kim = inbox.record_inbound("telegram", "hello", sender="7", metadata={"chat_id": 7})
    inbox.record_outbound("telegram", "hi Kim", thread_id=kim["thread_id"], automatic=True)
    owner = inbox.record_inbound("telegram", "watch it", sender="42", metadata={"chat_id": 9})
    for n in range(200):
        assert inbox.record_to_chat("telegram", "9", f"tick {n}")
    assert turns(inbox.messages(kim["thread_id"])) == [("in", "hello"), ("out", "hi Kim")]
    kept = turns(inbox.messages(owner["thread_id"], limit=5000))
    assert kept[0] == ("in", "watch it") and kept[-1] == ("out", "tick 199") and len(kept) == 18


def test_a_message_stored_before_answers_were_kept_says_so(tmp_path):
    path = tmp_path / "inbox.json"
    old = {"thread_id": "telegram:a", "channel": "telegram", "direction": "in", "sender": "42",
           "id": "1", "text": "old question", "ts": 1.0}
    path.write_text(json.dumps({"messages": [old]}), encoding="utf-8")
    inbox = ChannelInboxStore(path)
    inbox.record_inbound("telegram", "new question", sender="42")
    ChannelInboxStore(path)
    assert [m["answers_kept"] for t in ChannelInboxStore(path).threads()
            for m in ChannelInboxStore(path).messages(t["thread_id"])] == [True, False]
