"""H111 — who is answered, where and when, in one order for every channel.

The rules are the owner's (``channels.inbound_rules`` in the settings store, and the variables of the
Telegram group gate). Each test sends real updates through the Telegram adapter's poll loop, or a
message through the browser and voice adapters, into the real gateway and pairing store; what a
message should become is written out here and not read from the code under test.
"""
from __future__ import annotations

import itertools
import json
import time
from datetime import UTC, datetime

import pytest

from agents.core import settings_db
from agents.core.channels import inbound_policy
from agents.core.channels.batching import Coalescer
from agents.core.channels.catalog import SHIPPED
from agents.core.channels.gateway import Gateway
from agents.core.channels.group_policy import GroupPolicy
from agents.core.channels.inbound_policy import InboundPolicy, InboundRuleError
from agents.core.channels.voice import VoiceChannel
from agents.core.channels.web import WebChannel
from tests.h058_access_fixture import private_store
from tests.support.telegram_setup import GOOD, nerva
from tests.test_h017_channel_setup import hub, until, world  # noqa: F401 - fixtures: the real app and Telegram on loopback
from tests.test_h059_inbound_policy_matrix import (  # noqa: F401 - the front door without rules of a place
    BOT_ID,
    HOLD,
    OWNER,
    PAIRED,
    POLICIES,
    STRANGER,
    _clean_front_door,
    _FrontDoor,
)

ROOM, TOPIC = -1001, 7
#: Monday 2026-01-05: at noon the hours below are open, at three in the morning they are not.
OPEN = datetime(2026, 1, 5, 12, tzinfo=UTC).timestamp()
CLOSED = datetime(2026, 1, 5, 3, tzinfo=UTC).timestamp()
DAY = ["daily 08:00-20:00"]
NIGHT = ["daily 22:00-06:00"]
_ids = itertools.count(50_000)


@pytest.fixture(autouse=True)
def _settings(monkeypatch, tmp_path):
    private_store(monkeypatch, tmp_path)


def rules(table: dict) -> None:
    """As the owner saves them, through the settings store and its checks."""
    assert settings_db.validate_category("channels", {"inbound_rules": table}) == []
    settings_db.put_category("channels", {"inbound_rules": table})


@pytest.fixture
async def door(tmp_path, monkeypatch):
    found = _FrontDoor(tmp_path, monkeypatch, "pairing", "mention")
    found.audited = []
    found.now = found.wall = OPEN
    policy = InboundPolicy(is_owner=lambda _channel, sender, _chat: str(sender) == str(OWNER), clock=lambda: found.now,
                           audit=lambda preview, _action: found.audited.append(preview), zone=lambda: UTC)
    found.channel.inbound = found.gateway.inbound = found.policy = policy
    found.channel.pre_turn_interrupt = lambda **about: found.disturbed.append(about["text"])
    found.channel._wall_clock = lambda: found.wall          # Telegram hands each message over at once
    found.disturbed = []
    found.gateway.set_rate_limit(100_000)
    found.store.approve("telegram", str(OWNER))
    yield found
    await found.close()


def message(text="hello", *, sender=PAIRED, chat=None, topic=None, at=OPEN, **more) -> dict:
    more = {**more, **({"message_thread_id": topic, "is_topic_message": True} if topic else {})}
    return {"update_id": next(_ids), "message": {
        "message_id": next(_ids), "from": {"id": sender}, "date": int(at), "text": text,
        "chat": {"id": sender if chat is None else chat, "type": "private" if chat is None else "supergroup"}, **more}}


async def outcome(door, *args, **kwargs) -> str:
    """What one message became: answered, observed, told (a direct chat was sent a line) or ignored."""
    door.handled.clear()
    door.sent.clear()
    door.told.clear()
    door.policy.tally.rows.clear()
    door.wall = kwargs.get("at", OPEN)
    await door.deliver(message(*args, **kwargs))
    assert len(door.handled) <= 1
    if door.handled:
        return "observed" if door.handled[0][2] else "answered"
    return "told" if door.sent else "ignored"


def why(door) -> list[str]:
    return [rule for _place, rule in door.policy.tally.rows]


# ── the narrowest place wins, field by field ─────────────────────────────────

LEVELS = ("*", "telegram", f"telegram:{ROOM}", f"telegram:{ROOM}:{TOPIC}")
#: For each field: two values, a message that tells them apart, and what it becomes under each.
FIELDS = {
    "mention": ((True, "ignored"), (False, "answered"), {}),
    "observe": ((True, "observed"), (False, "ignored"), {}),
    "wake_words": ((["hey house"], "answered"), ([], "ignored"), {"text": "Hey  HOUSE, is it on?"}),
    "hours": ((DAY, "answered"), (NIGHT, "ignored"), {"text": "@nerva_bot hello"}),
    "senders": (([PAIRED], "answered"), ([STRANGER], "ignored"), {"text": "@nerva_bot hello"}),
    "answer": ((True, "answered"), (False, "ignored"), {"text": "@nerva_bot hello"}),
}


@pytest.mark.parametrize("name", FIELDS)
async def test_the_narrowest_place_that_sets_a_rule_decides_it(door, name):
    """Topic over chat over channel over every channel. The narrowest place that sets the field has
    one value and every wider one the other; places that do not set it change nothing."""
    first, second, extra = FIELDS[name]
    levels = [place for place in LEVELS if name not in ("senders", "answer") or place.count(":")]
    for size in range(1, len(levels) + 1):
        for chosen in itertools.combinations(levels, size):
            for (value, expected), (other, _) in ((first, second), (second, first)):
                table = {place: {name: value if place == chosen[-1] else other} for place in chosen}
                # A place that sets another field only is passed over.
                table = {**{place: {"wake_words" if name != "wake_words" else "hours": ["zebra"]
                                    if name != "wake_words" else "always"} for place in LEVELS if place not in table}, **table}
                rules(table)
                found = await outcome(door, extra.get("text", "hello all"), chat=ROOM, topic=TOPIC)
                assert found == expected, table


async def test_a_rule_of_one_topic_leaves_the_rest_of_the_chat_and_other_chats_alone(door):
    rules({f"telegram:{ROOM}": {"answer": False}, f"telegram:{ROOM}:{TOPIC}": {"answer": True, "mention": False}})
    assert await outcome(door, chat=ROOM, topic=TOPIC) == "answered"
    assert await outcome(door, "@nerva_bot hello", chat=ROOM, topic=8) == "ignored" and why(door) == ["place_off"]
    assert await outcome(door, "@nerva_bot hello", chat=ROOM) == "ignored"
    assert await outcome(door, chat=-1002, topic=TOPIC) == "ignored" and why(door) == ["not_addressed"]
    # The number of a reply in an ordinary group is not a topic (H113), so the topic's rule does not hold for it.
    assert await outcome(door, chat=ROOM, message_thread_id=TOPIC) == "ignored" and why(door) == ["place_off"]


async def test_the_environment_stands_between_the_chat_and_the_channel(door, monkeypatch):
    door.channel.group_policy = GroupPolicy.from_env({"TELEGRAM_GROUP_REQUIRE_MENTION": "1"})
    rules({"*": {"mention": False}, "telegram": {"mention": False}})
    assert await outcome(door, chat=ROOM) == "ignored"
    rules({"telegram": {"mention": False}, f"telegram:{ROOM}": {"mention": False}})
    assert await outcome(door, chat=ROOM) == "answered"
    door.channel.group_policy = GroupPolicy.from_env({})                     # says nothing: the channel's rule holds
    assert await outcome(door, chat=-1002) == "answered"
    # An administrator's pin stands over every rule.
    monkeypatch.setattr("agents.core.managed_scope.env_pins", lambda **_k: {"TELEGRAM_GROUP_REQUIRE_MENTION": "1"})
    assert await outcome(door, chat=ROOM) == "ignored"


async def test_no_rule_widens_the_lists_of_the_environment(door):
    door.channel.group_policy = GroupPolicy.from_env({
        "TELEGRAM_ALLOWED_CHAT_IDS": "-5", "TELEGRAM_GROUP_ALLOWED_USER_IDS": str(OWNER)})
    rules({f"telegram:{ROOM}": {"answer": True, "senders": "any", "mention": False},
           "telegram:-5": {"senders": [PAIRED], "mention": False}})
    assert await outcome(door, chat=ROOM) == "ignored" and why(door) == ["chat_not_allowed"]
    assert await outcome(door, chat=-5) == "ignored" and why(door) == ["sender_not_allowed"]


# ── the order of the rules ───────────────────────────────────────────────────

#: The rules of a room in the order they are asked.
ORDER = ("chat_not_allowed", "place_off", "sender_not_allowed", "not_addressed", "outside_hours")


async def test_the_first_rule_a_room_message_breaks_decides_it_whatever_else_it_breaks(door):
    """Every combination of rules broken and kept, with and without observing, by a sender who is
    paired and by one who is not: 128 messages."""
    for broken in itertools.product((False, True), repeat=len(ORDER)):
        breaks = dict(zip(ORDER, broken, strict=True))
        for observe, sender in itertools.product((False, True), (PAIRED, STRANGER)):
            door.channel.group_policy = GroupPolicy(
                allowed_chat_ids=frozenset({"-5" if breaks["chat_not_allowed"] else str(ROOM)}))
            rules({"*": {"hours": DAY, "observe": observe}, f"telegram:{ROOM}": {
                "answer": not breaks["place_off"],
                "senders": [OWNER] if breaks["sender_not_allowed"] else [PAIRED, STRANGER]}})
            found = await outcome(door, "hello" if breaks["not_addressed"] else "@nerva_bot hello", sender=sender,
                                  chat=ROOM, at=CLOSED if breaks["outside_hours"] else OPEN)
            first = next((rule for rule in ORDER if breaks[rule]), None)
            if first is None:
                expected = "answered"
            else:
                expected = "observed" if observe and first in ORDER[3:] else "ignored"
            if sender == STRANGER:
                expected = "ignored"                # and nobody unpaired is heard, not even as context
            assert found == expected, (breaks, observe, sender)
            if first is not None and sender == PAIRED:
                assert why(door) == [first]         # counted, also when it was kept as context
            assert door.store.status("telegram", str(STRANGER)) == "unknown"
            assert not door.sent


async def test_in_a_direct_chat_the_place_comes_first_then_pairing_then_the_hours(door):
    closed = {"*": {"hours": DAY}}
    rules({**closed, f"telegram:{PAIRED}": {"answer": False}, f"telegram:{STRANGER}": {"answer": False}})
    for person in (PAIRED, STRANGER):
        assert await outcome(door, sender=person, at=CLOSED) == "ignored" and why(door) == ["place_off"]
    assert door.store.status("telegram", str(STRANGER)) == "unknown"        # nothing was filed

    rules(closed)
    assert await outcome(door, sender=PAIRED) == "answered"
    # A stranger waits for the owner at any hour, and is not told the hours.
    assert await outcome(door, sender=STRANGER, at=CLOSED) == "told"
    assert door.sent == [(STRANGER, HOLD)]
    door.now = CLOSED
    assert await outcome(door, sender=PAIRED, at=CLOSED) == "told" and why(door) == ["outside_hours"]
    assert door.sent == [(PAIRED, "Nerva answers here daily 08:00-20:00 (UTC). This message was not passed on; "
                                  "write again then.")]
    assert await outcome(door, sender=PAIRED, at=CLOSED + 60) == "ignored"   # told once until it opens again
    assert await outcome(door, sender=PAIRED, at=CLOSED + 86400) == "told"


# ── the owner, and what belongs to a turn that runs ──────────────────────────


async def test_the_hours_never_shut_the_owner_out(door):
    rules({"*": {"hours": DAY}, f"telegram:{OWNER}": {"answer": False, "hours": DAY}})
    assert await outcome(door, sender=OWNER, at=CLOSED) == "answered"
    # In a room the owner is one of the people there, but a command of theirs always runs.
    assert await outcome(door, "@nerva_bot hello", sender=OWNER, chat=ROOM, at=CLOSED) == "ignored"
    assert await outcome(door, "/stop@nerva_bot", sender=OWNER, chat=ROOM, at=CLOSED) == "answered"
    assert await outcome(door, "/stop@nerva_bot", sender=PAIRED, chat=ROOM, at=CLOSED) == "ignored"
    assert await outcome(door, "/stop", sender=OWNER, chat=ROOM, at=CLOSED) == "ignored" and why(door) == ["not_addressed"]


async def test_an_answer_to_a_question_the_bot_asked_is_taken_at_any_hour(door):
    taken = []

    async def pending(text, **about):
        taken.append((text, about.get("chat_id")))
        return True

    door.channel.pending_reply_handler = pending
    rules({"*": {"hours": DAY}})
    await outcome(door, "the second one", sender=PAIRED, at=CLOSED)
    await outcome(door, "@nerva_bot the first", sender=PAIRED, chat=ROOM, at=CLOSED)
    assert taken == [("the second one", PAIRED), ("the first", ROOM)]
    rules({f"telegram:{ROOM}": {"answer": False}})
    await outcome(door, "@nerva_bot again", sender=PAIRED, chat=ROOM)
    assert len(taken) == 2                          # but not from a chat that is switched off


@pytest.mark.parametrize("chat", [None, ROOM])
async def test_outside_the_hours_nothing_is_fetched_and_no_running_work_is_disturbed(door, chat):
    rules({"*": {"hours": DAY}})
    photo = {"photo": [{"file_id": "p", "file_unique_id": "u", "file_size": 9, "width": 1, "height": 1}],
             "caption": "@nerva_bot look"}
    for more in ({}, photo):
        found = await outcome(door, "@nerva_bot hello" if not more else "", chat=chat, at=CLOSED, **more)
        assert found in ("told", "ignored") and door.fetched == [] and door.disturbed == []
    assert await outcome(door, "", chat=chat, at=OPEN, **photo) == "answered"
    assert len(door.fetched) == 1
    assert len(door.disturbed) == 1


async def test_a_message_is_judged_by_when_it_was_written_not_by_when_the_hub_got_to_it(door):
    """A hub that was off, or a chat whose turn runs long, answers what was written in time; what was
    written at night is not answered because the hub starts in the morning."""
    rules({"*": {"hours": DAY}})
    door.now = CLOSED
    assert await outcome(door, sender=PAIRED, at=OPEN - 86400) == "answered"
    door.now = OPEN
    assert await outcome(door, sender=PAIRED, at=CLOSED) == "told"
    late = message(sender=PAIRED, at=OPEN - 86400)
    late["edited_message"] = {**late.pop("message"), "edit_date": int(CLOSED)}
    door.handled.clear()
    await door.deliver(late)
    assert door.handled == []                       # an edit is written when it is made


@pytest.mark.parametrize("times, handled", [
    ((CLOSED, OPEN), ["two"]), ((OPEN - 86400, CLOSED), ["one"]), ((CLOSED, CLOSED + 60), []),
    ((OPEN - 60, OPEN), ["one\ntwo"]),
])
async def test_messages_read_together_are_each_judged_by_when_they_were_written(door, times, handled):
    """A hub that starts reads a backlog as one burst. A message of the night does not take the one
    of the morning with it, and is not answered with one of the day before."""
    door.channel._batch = Coalescer(0.35, 1.0)
    rules({"*": {"hours": DAY}})
    await door.deliver(*(message(text, sender=PAIRED, at=at) for text, at in zip(("one", "two"), times, strict=True)))
    assert [text for _sender, text, _observed in door.handled] == handled
    assert len(door.sent) == (1 if CLOSED in times else 0)


async def test_a_strangers_burst_outside_the_hours_is_still_one_message_to_the_pairing_store(door):
    door.channel._batch = Coalescer(0.35, 1.0)
    rules({"*": {"hours": DAY}})
    await door.deliver(*(message(str(n), sender=STRANGER, at=CLOSED) for n in range(4)))
    assert door.sent == [(STRANGER, HOLD)] and door.gateway.get_channel_info("telegram")["held_senders"] == 1


# ── every channel ────────────────────────────────────────────────────────────

#: What each shipped channel can be held to, and why the rest has no meaning there. A channel that is
#: not in this table fails the test: it must say which rules hold for its messages, and show it.
CHANNELS = {
    "telegram": {"sender", "group", "mention", "schedule"},
    "web": {"schedule"},            # the hub's own page: no senders, no rooms
    "voice": {"schedule"},          # the microphone of this computer: the same
}


@pytest.mark.parametrize("name", sorted(SHIPPED))
async def test_every_channel_declares_its_rules_and_is_held_to_them(name, door):
    assert set(SHIPPED[name].inbound_rules) == CHANNELS[name]
    for field, rule, value in (("mention", "mention", False), ("observe", "mention", True), ("hours", "schedule", DAY),
                               ("wake_words", "mention", ["hey house"])):
        problems = settings_db.validate_category("channels", {"inbound_rules": {name: {field: value}}})
        assert (problems == []) is (rule in CHANNELS[name]), problems
    chat = {"inbound_rules": {f"{name}:-1001": {"senders": [PAIRED]}}}
    assert (settings_db.validate_category("channels", chat) == []) is ("group" in CHANNELS[name])

    async def say(text):
        door.handled.clear()
        door.sent.clear()
        if name == "telegram":
            door.wall = door.now
            await door.deliver(message(text, sender=PAIRED, at=door.now))
            return bool(door.handled), door.sent[0][1] if door.sent else None
        adapter = {"web": WebChannel, "voice": VoiceChannel}[name](handler=door.gateway.route)
        told = await (adapter.receive(text, client_id="w1") if name == "web" else adapter.handle_transcription(text))
        await adapter.close_lanes()
        return bool(door.handled), told

    for place in (name, "*"):
        rules({place: {"hours": DAY}})
        door.now = OPEN
        assert await say("hello") == (True, None)
        door.now = CLOSED
        handled, told = await say("hello")
        assert not handled
        assert "daily 08:00-20:00" in told if place == name else True
        if name != "telegram":
            assert (await say("/stop"))[0]          # who uses the hub's own page or microphone commands it
        door.now = CLOSED + 86400
    rules({name: {"hours": "always"}, "*": {"hours": DAY}})
    door.now = CLOSED
    assert (await say("hello"))[0]


async def test_a_room_message_no_adapter_judged_is_kept_as_context_outside_the_hours_and_counted(door):
    """The gateway asks for itself: an adapter that judged nothing is held to the hours and to *observe*."""
    rules({f"telegram:{ROOM}": {"hours": DAY, "observe": True}})
    door.now = CLOSED
    await door.gateway.route("hello", channel="telegram", sender=str(PAIRED), chat_id=ROOM, chat_type="supergroup")
    assert [observed for _sender, _text, observed in door.handled] == [True] and why(door) == ["outside_hours"]


async def test_a_channel_with_no_hours_and_no_rooms_reads_no_clock(door):
    door.policy._clock = lambda: 1 / 0
    rules({"telegram": {"mention": False}})
    assert await Gateway(handler=door.gateway.handler, inbound=door.policy).route("hi", channel="web") is None
    assert door.handled


# ── a table nobody can read ──────────────────────────────────────────────────


async def test_rules_that_cannot_be_read_close_the_rooms_and_leave_direct_chats(door, caplog):
    settings_db.put_category("channels", {"inbound_rules": {f"telegram:{ROOM}": {"mention": "no"}}})       # by hand
    door.channel.group_policy = POLICIES["free"]
    for _ in range(3):
        assert await outcome(door, "@nerva_bot hello", chat=ROOM) == "ignored" and why(door) == ["rules_unreadable"]
    assert await outcome(door, sender=PAIRED, at=CLOSED) == "answered"
    said = [record for record in caplog.records if "is not valid" in record.getMessage()]
    assert len(said) == 1 and "mention is true or false" in said[0].getMessage()

    def gone():
        raise OSError("disk")

    door.policy._rules = gone
    door.policy._read = False
    assert await outcome(door, "@nerva_bot hello", chat=ROOM) == "ignored"
    door.policy._rules = lambda: {f"telegram:{ROOM}": {"answer": False}}
    assert await outcome(door, "@nerva_bot hello", chat=ROOM) == "ignored" and why(door) == ["place_off"]
    door.policy._rules = gone                       # for a moment: the rules it gave last still hold
    assert await outcome(door, "@nerva_bot hello", chat=ROOM) == "ignored" and why(door) == ["place_off"]
    assert await outcome(door, "@nerva_bot hello", chat=-1002) == "answered"


@pytest.mark.parametrize("table, words", [
    ([], "an object keyed by place"), ({"slack": {"hours": DAY}}, "no channel of this hub"),
    ({"telegram:me": {"mention": True}}, "chat id"), ({"telegram:-1:7:9": {"mention": True}}, "chat id"),
    ({"telegram:-1:-7": {"mention": True}}, "topic id"), ({"*:-1": {"mention": True}}, "no channel of this hub"),
    ({"telegram": {}}, "at least one"), ({"telegram": {"mentoin": True}}, "is not a rule"),
    ({"telegram": {"mention": 1}}, "true or false"), ({"telegram": {"answer": False}}, "one chat or topic"),
    ({"telegram": {"senders": [1]}}, "one chat or topic"), ({"telegram:-1": {"senders": []}}, "list of 1"),
    ({"telegram:-1": {"senders": ["@ann"]}}, "user ids"), ({"telegram": {"wake_words": ["."]}}, "wake word"),
    ({"telegram": {"wake_words": ["a" * 65]}}, "wake word"), ({"telegram": {"hours": []}}, "always"),
    ({"telegram": {"hours": ["whenever"]}}, "mon-fri 08:00-20:00"), ({"telegram": {"hours": ["mon 25:00-26:00"]}}, "24:00"),
    ({"telegram": {"hours": ["mon 08:00-08:00"]}}, "name no time"), ({"telegram": {"hours": ["today 08:00-09:00"]}}, "a day is"),
    ({f"telegram:{n}": {"mention": True} for n in range(1, 102)}, "at most 100"),
])
def test_a_rule_that_is_not_understood_is_refused_in_words(table, words):
    (problem,) = settings_db.validate_category("channels", {"inbound_rules": table})
    assert words in problem and len(problem) < 400


@pytest.mark.parametrize("window, inside, outside", [
    ("mon-fri 08:00-20:00", ["mon 08:00", "fri 19:59"], ["mon 07:59", "fri 20:00", "sat 12:00"]),
    ("fri-mon 10:00-12:00", ["fri 10:00", "sun 11:00", "mon 11:59"], ["tue 11:00", "thu 11:00"]),
    ("sat,sun 00:00-24:00", ["sat 00:00", "sun 23:59"], ["mon 00:00", "fri 23:59"]),
    ("Fri  22:00 - 02:00", ["fri 22:00", "sat 01:59"], ["fri 01:00", "sat 02:00", "sat 22:30"]),
    ("sun 22:00-02:00", ["mon 01:00"], ["sun 01:00", "tue 01:00"]),
])
def test_hours_hold_from_their_first_minute_to_their_last_and_past_midnight(window, inside, outside):
    windows = (inbound_policy.parse_window(window),)
    days = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")

    def at(said):
        day, clock = said.split()
        hour, minute = map(int, clock.split(":"))
        return datetime(2026, 1, 5 + days.index(day), hour, minute, tzinfo=UTC).timestamp()

    assert all(inbound_policy.is_open(windows, at(said), UTC) for said in inside)
    assert not any(inbound_policy.is_open(windows, at(said), UTC) for said in outside)
    for said in outside:
        opens = inbound_policy.next_open(windows, at(said), UTC)
        assert opens > at(said) and inbound_policy.is_open(windows, opens, UTC)
        assert not inbound_policy.is_open(windows, opens - 60, UTC)


async def test_a_wake_word_is_the_owners_words_and_never_a_pattern(door):
    rules({"telegram": {"wake_words": ["nerva", "c++ (a+)+$"]}})
    for text, heard in (("Nerva, lights", True), ("ask NERVA", True), ("minerva is late", False), ("nervas", False),
                        ("use c++ (a+)+$ now", True), ("a" * 4000 + "!", False)):
        started = time.perf_counter()
        assert (await outcome(door, text, chat=ROOM) == "answered") is heard, text[:40]
        assert time.perf_counter() - started < 1
    # A wake word calls the bot; it opens nothing else.
    rules({"telegram": {"wake_words": ["nerva"], "hours": DAY}, f"telegram:{ROOM}": {"senders": [OWNER]}})
    assert await outcome(door, "nerva hello", chat=ROOM) == "ignored" and why(door) == ["sender_not_allowed"]
    assert await outcome(door, "nerva hello", chat=-1002, at=CLOSED) == "ignored" and why(door) == ["outside_hours"]


# ── what was ignored is written down, and no more than that ──────────────────


async def test_what_was_ignored_is_counted_and_audited_once_a_day_without_its_text(door):
    door.audited.clear()
    for _ in range(5):
        await door.deliver(message("the secret plan", chat=ROOM))
    row, = door.policy.view()["ignored"]
    assert (row["place"], row["rule"], row["count"]) == (f"telegram:{ROOM}", "not_addressed", 5)
    assert len(door.audited) == 1 and "not_addressed" in door.audited[0]
    assert "secret" not in door.audited[0] and str(ROOM) not in door.audited[0]
    door.now += 86400
    await door.deliver(message("more", chat=ROOM))
    assert len(door.audited) == 2
    for chat in range(500):                         # a crowd of rooms fills neither the memory nor the log
        door.policy.note("telegram", -chat - 1, None, "not_addressed")
    assert len(door.policy.tally.rows) == 200 and len(door.audited) <= 1 + InboundPolicy.AUDITS_A_DAY


# ── the running hub: saved in the HUD or the terminal, in force at the next message ──

ADMIN = {"X-Admin-Token": "adm-setup"}
RULES = "/api/admin/channels/rules"


def test_the_owner_sets_a_rule_on_the_running_hub_and_the_next_message_is_judged_by_it(hub):  # noqa: F811
    client = hub.client
    assert client.get(RULES).status_code in (401, 403)
    assert client.put(RULES, json={"place": "*", "rule": {"hours": DAY}}).status_code in (401, 403)
    away = {**ADMIN, "Origin": "https://elsewhere.example", "Sec-Fetch-Site": "cross-site"}
    assert client.put(RULES, json={"place": "*", "rule": {"hours": DAY}}, headers=away).status_code == 403

    def put(place, rule, status=200):
        reply = client.put(RULES, json={"place": place, "rule": rule}, headers=ADMIN)
        assert reply.status_code == status, reply.text
        return reply.json()

    def row(body, place):
        return next(row for row in body["places"] if row["place"] == place)

    refused = put("telegram:-1001", {"hours": ["whenever"]}, 422)
    assert refused["error"] == "invalid_rule" and "mon-fri 08:00-20:00" in refused["detail"]
    put("telegram", {"wake_words": ["hey house"]})
    body = put("telegram:-1001", {"mention": False, "senders": [42]})
    chat = row(body, "telegram:-1001")
    assert chat["in_force"] == {"mention": False, "observe": False, "answer": True, "wake_words": ["hey house"],
                                "senders": ["42"], "hours": "always"}
    assert chat["from"] == {"mention": "telegram:-1001", "senders": "telegram:-1001", "wake_words": "telegram"}

    # The gateway of this hub reads what was just saved, for the browser and for the microphone.
    gateway = hub.web.gateway
    never = ["mon 00:00-00:01"] if datetime.now().weekday() not in (0, 6) else ["wed 00:00-00:01"]
    put("voice", {"hours": never})
    told = client.portal.call(lambda: gateway.route("hello", channel="voice"))
    assert never[0] in told
    ignored = client.get(RULES, headers=ADMIN).json()["ignored"]
    assert [(entry["place"], entry["rule"], entry["count"]) for entry in ignored] == [("voice", "outside_hours", 1)]
    audit = client.get("/api/admin/audit?limit=200", headers=ADMIN).text
    assert "voice message left unanswered: outside_hours" in audit and "the rule for voice was set" in audit

    # The terminal writes the same setting through the same check.
    code, _out, err = nerva(client, "config", "set", "channels.inbound_rules", json.dumps({"telegram": {"hours": ["soon"]}}))
    assert code != 0 and "mon-fri 08:00-20:00" in err
    code, _out, err = nerva(client, "config", "set", "channels.inbound_rules", json.dumps({"telegram": {"mention": False}}))
    assert code == 0, err
    body = client.get(RULES, headers=ADMIN).json()
    assert row(body, "telegram")["own"] == {"mention": False} and len(body["places"]) == 1 + len(SHIPPED)
    assert row(put("telegram", None), "telegram")["own"] is None

    settings_db.put_category("channels", {"inbound_rules": {"telegram": 5}})         # damaged by hand
    assert client.get(RULES, headers=ADMIN).json()["problem"]
    damaged = put("voice", {"hours": DAY}, 409)
    assert damaged["error"] == "settings_damaged" and "nerva config unset channels.inbound_rules" in damaged["detail"]
    assert nerva(client, "config", "unset", "channels.inbound_rules")[0] == 0
    assert client.get(RULES, headers=ADMIN).json()["problem"] is None


def test_the_bot_of_the_running_hub_goes_by_the_hours_saved_a_moment_ago_and_still_answers_its_owner(hub):  # noqa: F811
    person, owner = 61101, 61102
    ask = lambda method, path, body: hub.client.request(method, path, json=body, headers=ADMIN)  # noqa: E731
    settings_db.put_category("autonomy", {"owner_chat_id": str(owner)})
    ask("PUT", "/api/admin/channels/telegram/secret", {"name": "TELEGRAM_BOT_TOKEN", "value": GOOD})
    assert ask("POST", "/api/admin/channels/telegram/activate", {}).json()["ok"]
    for who in (person, owner):
        ask("POST", "/api/channels/pairing/decide", {"channel": "telegram", "sender_id": str(who), "action": "approve"})
    theirs, own = hub.api.chat(person), hub.api.chat(owner)
    assert hub.web.orch.channels["telegram"].inbound is hub.web.gateway.inbound    # one count, one owner
    try:
        hub.api.say(person, "/whoami")
        until(lambda: theirs.lines())
        assert "Nerva answers here" not in theirs.lines()[0]
        # One minute, three days from now: whatever the day is, the bot is closed.
        shut = [f"{('mon', 'tue', 'wed', 'thu', 'fri', 'sat', 'sun')[(datetime.now().weekday() + 3) % 7]} 00:00-00:01"]
        assert ask("PUT", RULES, {"place": "telegram", "rule": {"hours": shut}}).status_code == 200
        before = len(theirs.lines())
        hub.api.say(person, "/whoami")
        until(lambda: len(theirs.lines()) > before)
        assert theirs.lines()[-1].startswith(f"accept Nerva answers here {shut[0]}")
        hub.api.say(owner, "/whoami")
        until(lambda: own.lines())
        assert "Nerva answers here" not in "".join(own.lines()) and len(theirs.lines()) == before + 1
    finally:
        for who in (person, owner):
            ask("POST", "/api/channels/pairing/decide", {"channel": "telegram", "sender_id": str(who), "action": "unpair"})


def test_an_administrators_pin_on_the_rules_is_kept_and_named(hub, tmp_path, monkeypatch):  # noqa: F811
    from agents.core import managed_scope

    managed = tmp_path / "managed"
    managed.mkdir()
    (managed / "config.yaml").write_text('channels:\n  inbound_rules: {telegram: {mention: true}}\n', encoding="utf-8")
    monkeypatch.setenv("NERVA_MANAGED_DIR", str(managed))
    monkeypatch.setattr(managed_scope, "_TRUST_ANY_OWNER_FOR_TESTS", True)
    monkeypatch.setattr("agents.core.settings_db._LAST_VALID_PIN", {})
    managed_scope.invalidate()
    try:
        reply = hub.client.put(RULES, json={"place": "telegram", "rule": {"mention": False}}, headers=ADMIN)
        assert reply.status_code == 409 and reply.json()["error"] == "managed", reply.text
        table = {row["place"]: row for row in hub.client.get(RULES, headers=ADMIN).json()["places"]}
        assert table["telegram"]["own"] == {"mention": True} and table["telegram"]["in_force"]["mention"] is True
    finally:
        monkeypatch.undo()
        managed_scope.invalidate()
