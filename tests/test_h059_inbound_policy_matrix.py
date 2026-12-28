"""H059 — who reaches the assistant, adapter by adapter: the sender, group and mention matrix.

Each rule had its own tests: the group gate (``test_telegram_group_gate.py``), the pairing
store (``test_h12_19_pairing.py``), the allowlist (``test_default_deny_front_door.py``). What
no test pinned was their order, and the order is where the gap was. A group message from a
sender nobody had paired went on to the pairing store's ``request()``, which is the *direct
message* flow: it filed the sender as a pending pairing request in the owner's inbox. In a
room with observe mode on that happened to members who never addressed the bot at all, one
store write per message, and the inbox is bounded (``_MAX_PENDING``) by evicting the oldest
request, so a busy room could push a stranger's real direct request out before the owner
saw it. Pairing is a direct-message conversation; in a room, an unpaired sender is ignored
and recorded nowhere. That is also how the reference gateway behaves ("DM may get a
pairing code; group is silently ignored").

The ladder, as the Telegram adapter, the gateway and the store apply it today:

1. The owner's own ids (``TELEGRAM_ALLOWED_USER_IDS``), when written down, are the whole
   list: the adapter drops anyone else before anything else runs, a paired sender included.
2. A ``/start <token>`` pairing link is redeemed next, wherever it was typed, and never
   reaches a turn (the credential is spent rather than left live in a room).
3. The room rules: an unknown chat type is dropped; a chat allowlist is exact (a forum topic
   is named ``chat:thread``); a sender list for rooms (``TELEGRAM_GROUP_ALLOWED_USER_IDS``)
   drops anyone it does not name and admits nobody by itself; in a room only an addressed message (an ``@mention``, a
   ``/cmd@bot``, a reply to the bot, a ``text_mention``) is answered, unless the owner turned
   the mention requirement off, and observe mode records the rest as context.
4. The sender: the owner's allowlisted ids, paired senders, or anyone while pairing is off
   (with the open bot acknowledged) are admitted. Anyone else is held. A direct message from
   them opens or keeps a pending request, and the first one in an attempt window is answered
   once with the hold notice; a blocked sender is silent; in a room nothing is recorded and
   nothing is said. With ``channels.unknown_dm`` on ``ignore`` a direct message ends the same
   way. A photo, a voice note or a file meets this ladder like text: it is not fetched for a
   sender who is held.

The matrix runs every cell end to end — ``TelegramChannel``'s poll loop, the real
``Gateway`` and a real ``SenderPairing`` file in ``tmp_path`` — and an ignored message
must leave the store file byte for byte as it was. Telegram is the only stranger-facing
adapter still wired (``boot_guards._INBOUND_CHANNELS``); the web and voice adapters carry
no sender, and the last test pins that the pairing gate is never their authority.

Hermetic: no network (the Bot API transport is replaced), no clock games, no model.
"""

from __future__ import annotations

import itertools
import sys
import time
from pathlib import Path

import pytest

repo_root = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(repo_root))
sys.path.insert(0, str(repo_root / "agents"))

from agents.core import boot_guards, settings_db  # noqa: E402
from agents.core.channels import pairing as pairing_mod  # noqa: E402
from agents.core.channels import telegram as telegram_mod  # noqa: E402
from agents.core.channels.gateway import Gateway  # noqa: E402
from agents.core.channels.group_policy import GroupPolicy  # noqa: E402
from agents.core.channels.pairing import ALLOWED, PENDING, SenderPairing  # noqa: E402
from agents.core.channels.telegram import TelegramChannel  # noqa: E402
from agents.core.channels.voice import VoiceChannel  # noqa: E402
from agents.core.channels.web import WebChannel  # noqa: E402

BOT_ID, BOT = 999, "nerva_bot"
# Senders. OWNER is only special at the "allowlist" door, where it is the written-down id.
OWNER, PAIRED, STRANGER, WAITING, BLOCKED_ID = 11, 22, 33, 44, 55
SENDERS = (OWNER, PAIRED, STRANGER, WAITING, BLOCKED_ID)
ROOM, OTHER_ROOM, FORUM = -1001, -1002, -1003
HOLD = "Thanks — your message is awaiting approval by the owner."

ANSWERED, OBSERVED, HELD, IGNORED = "answered", "observed", "held", "ignored"
#: Held with nothing said: this sender was already told within the attempt window.
HELD_AGAIN = "held again"

#: How the owner configured the front door: the environment and what ``web.py`` would hand
#: the adapter as ``allowed_user_ids`` for it (the same variable, parsed once each side).
DOORS = {
    "pairing": ({}, None),                                     # the default: the store decides
    "allowlist": ({"TELEGRAM_ALLOWED_USER_IDS": str(OWNER)}, [OWNER]),
    "open": ({"JARVIS_CHANNEL_PAIRING": "0", "JARVIS_CHANNEL_OPEN": "1"}, None),
}

#: The room rules the owner can set.
POLICIES = {
    "mention": GroupPolicy(),                                  # the default
    "rooms": GroupPolicy(allowed_chat_ids=frozenset({str(ROOM), f"{FORUM}:7"})),
    "free": GroupPolicy(require_mention=False),
    "observe": GroupPolicy(observe_mode=True),
    # OWNER is admitted but not heard in rooms; STRANGER is named, and still not paired.
    "members": GroupPolicy(allowed_sender_ids=frozenset({str(PAIRED), str(STRANGER)})),
}

#: Where the message was written and how: chat type, chat id (None: the sender's own DM),
#: text, extra message fields, and the text a turn carries when it is admitted.
CONTEXTS = {
    "dm": ("private", None, "hello", {}, "hello"),
    "mention": ("supergroup", ROOM, "@nerva_bot hello", {}, "hello"),
    "command": ("supergroup", ROOM, "/status@nerva_bot", {}, "/status"),
    "reply": ("supergroup", ROOM, "hello",
              {"reply_to_message": {"message_id": 5, "from": {"id": BOT_ID}}}, "hello"),
    "text_mention": ("group", ROOM, "Nerva, hello",
                     {"entities": [{"type": "text_mention", "offset": 0, "length": 5,
                                    "user": {"id": BOT_ID}}]}, "Nerva, hello"),
    "ambient": ("supergroup", ROOM, "hello everyone", {}, "hello everyone"),
    "other_room": ("supergroup", OTHER_ROOM, "@nerva_bot hello", {}, "hello"),
    "topic": ("supergroup", FORUM, "@nerva_bot hello", {"message_thread_id": 7, "is_topic_message": True}, "hello"),
    "other_topic": ("supergroup", FORUM, "@nerva_bot hello", {"message_thread_id": 8, "is_topic_message": True}, "hello"),
    "unknown_type": ("something_new", ROOM, "@nerva_bot hello", {}, "hello"),
}
_PHOTO = {"photo": [{"file_id": "p1", "file_unique_id": "u1", "file_size": 9,
                     "width": 1, "height": 1}]}
_VOICE = {"voice": {"file_id": "v1", "file_unique_id": "u2", "file_size": 9, "duration": 1}}
_FILE = {"document": {"file_id": "d1", "file_unique_id": "u3", "file_size": 9,
                      "file_name": "a.txt", "mime_type": "text/plain"}}
_TO_BOT = {"reply_to_message": {"message_id": 5, "from": {"id": BOT_ID}}}
#: The same places with something other than text in the message. The last field is the
#: words that survive; the readers are stand-ins that put "READ" in front of them.
MEDIA_CONTEXTS = {
    "dm_photo": ("private", None, None, _PHOTO, ""),
    "dm_photo_caption": ("private", None, None, {**_PHOTO, "caption": "hello"}, "hello"),
    "dm_voice": ("private", None, None, _VOICE, ""),
    "dm_file": ("private", None, None, _FILE, ""),
    "mention_photo": ("supergroup", ROOM, None,
                      {**_PHOTO, "caption": "@nerva_bot hello"}, "hello"),
    "reply_voice": ("supergroup", ROOM, None, {**_VOICE, **_TO_BOT}, ""),
    "mention_file": ("supergroup", ROOM, None,
                     {**_FILE, "caption": "@nerva_bot hello"}, "hello"),
    "ambient_photo": ("supergroup", ROOM, None,
                      {**_PHOTO, "caption": "hello everyone"}, "hello everyone"),
    "other_room_photo": ("supergroup", OTHER_ROOM, None,
                         {**_PHOTO, "caption": "@nerva_bot hello"}, "hello"),
}
ALL_CONTEXTS = {**CONTEXTS, **MEDIA_CONTEXTS}
ADDRESSED = {"dm", "mention", "command", "reply", "text_mention", "other_room", "topic",
             "other_topic", "mention_photo", "reply_voice", "mention_file", "other_room_photo"}
ELSEWHERE = {"other_room", "other_topic", "other_room_photo"}

_ids = itertools.count(1)


@pytest.fixture(autouse=True)
def _clean_front_door(monkeypatch):
    # One turn per message: H117's batching has its own tests.
    monkeypatch.setenv("JARVIS_INBOUND_BATCH_MS", "0")
    _unknown_dm(monkeypatch, "pair")
    for name in ("TELEGRAM_ALLOWED_USER_IDS", "JARVIS_CHANNEL_PAIRING", "NERVA_CHANNEL_PAIRING",
                 "JARVIS_CHANNEL_OPEN", "NERVA_CHANNEL_OPEN"):
        monkeypatch.delenv(name, raising=False)


def _unknown_dm(monkeypatch, value):
    """Set the owner's ``channels.unknown_dm``; every other setting reads as it would."""
    real = settings_db.get_value
    monkeypatch.setattr(settings_db, "get_value", lambda category, key, default=None: (
        value if (category, key) == ("channels", "unknown_dm") else real(category, key, default)))


# ── the ladder, written out ──────────────────────────────────────────────────


def _direct(context: str) -> bool:
    return ALL_CONTEXTS[context][0] == "private"


def _room_verdict(sender: int, context: str, policy: str) -> str:
    """What the room rules alone make of a message: addressed, observed or dropped."""
    if _direct(context):
        return "addressed"
    if context == "unknown_type":
        return "dropped"
    if policy == "rooms" and context in ELSEWHERE:
        return "dropped"
    if policy == "members" and sender not in (PAIRED, STRANGER):
        return "dropped"
    if context in ADDRESSED:
        return "addressed"
    if policy == "free":
        return "addressed"
    if policy == "observe":
        return "observed"
    return "dropped"


def _admitted(door: str, sender: int) -> bool:
    if door == "open":
        return True                    # the gate is off: the store is not consulted at all
    if door == "allowlist":
        return sender == OWNER
    return sender == PAIRED


def expected(door: str, sender: int, context: str, policy: str) -> str:
    if door == "allowlist" and sender != OWNER:
        return IGNORED                 # 1. the written-down ids are the whole list
    verdict = _room_verdict(sender, context, policy)
    if verdict == "dropped":
        return IGNORED                 # 3. room rules
    if _admitted(door, sender):        # 4. the sender
        return ANSWERED if verdict == "addressed" else OBSERVED
    if _direct(context) and sender != BLOCKED_ID:
        # Only a direct message asks to be paired; WAITING asked a moment ago.
        return HELD_AGAIN if sender == WAITING else HELD
    return IGNORED


# ── the harness: adapter -> gateway -> store, all real ───────────────────────


class _Read:
    """A reader's successful result, whatever the kind."""

    ok = True
    cut = False
    notes: tuple = ()           # what of a file was not read: the sender is told before the answer

    @staticmethod
    def to_dict() -> dict:
        return {"ok": True}


class _FrontDoor:
    def __init__(self, tmp_path, monkeypatch, door: str, policy: str):
        env, allowed_user_ids = DOORS[door]
        for name, value in env.items():
            monkeypatch.setenv(name, value)
        self.path = tmp_path / "sender_pairing.json"
        self.store = SenderPairing(self.path)
        self.store.approve("telegram", str(PAIRED))
        self.store.request("telegram", str(WAITING))
        self.store.block("telegram", str(BLOCKED_ID))
        self.handled: list[tuple[str, str, bool]] = []
        self.told: list[tuple[str, str]] = []

        async def handler(text, channel="web", **kwargs):
            self.handled.append((kwargs.get("sender"), text, bool(kwargs.get("observe_only"))))
            return None

        self.gateway = Gateway(handler=handler, pairing=self.store)

        async def route(text, channel="web", **kwargs):
            # What the gateway hands the adapter to say (the hold reply, for a held DM).
            answer = await self.gateway.route(text, channel=channel, **kwargs)
            if answer:
                self.told.append((kwargs.get("sender"), answer))
            return answer

        self.channel = TelegramChannel(
            token="fixture-token", handler=route, allowed_user_ids=allowed_user_ids,
            group_policy=POLICIES[policy], pairing=self.store,
        )
        self.channel._bot_id, self.channel._bot_username = BOT_ID, BOT
        self.sent: list[tuple[object, str]] = []

        async def send(message, chat_id=None, **_kwargs):
            self.sent.append((chat_id, message))
            return True

        self.channel.send = send
        self.fetched: list[str] = []

        async def read(attachment, *_args):
            self.fetched.append(attachment.kind)
            return _Read()

        async def quiet(*_args, **_kwargs):
            return None

        # The readers are the seam: what they would download is what must not be touched.
        self.channel._read_image = self.channel._read_document = self.channel._read_voice = read
        self.channel.send_action = quiet
        for name in ("image_turn_text", "document_turn_text", "voice_turn_text"):
            monkeypatch.setattr(telegram_mod, name, lambda _read, spoken: f"READ {spoken}".strip())
        monkeypatch.setattr(TelegramChannel, "_echo_transcripts", staticmethod(lambda: False))

    def stored(self) -> bytes | None:
        return self.path.read_bytes() if self.path.exists() else None

    async def deliver(self, *updates: dict) -> None:
        pages = [list(updates)]

        async def fake_updates(**_kwargs):
            if pages:
                return pages.pop(0)
            self.channel._running = False
            return []

        self.channel._get_updates = fake_updates
        self.channel._running = True
        await self.channel._poll_loop()

    async def close(self) -> None:
        await self.channel.client.aclose()


def _update(sender: int, context: str) -> dict:
    chat_type, chat_id, text, extra, _turn = ALL_CONTEXTS[context]
    return {"update_id": next(_ids), "message": {
        "message_id": next(_ids), "from": {"id": sender},
        "chat": {"id": sender if chat_id is None else chat_id, "type": chat_type},
        **({} if text is None else {"text": text}), **extra,
    }}


async def _observe(door: _FrontDoor, sender: int, context: str) -> str:
    """Send one message; say what became of it, checking each outcome's whole contract."""
    status_before, file_before = door.store.status("telegram", str(sender)), door.stored()
    assert file_before is not None     # the seeded store is on disk, so "unchanged" means something
    await door.deliver(_update(sender, context))
    turn = ALL_CONTEXTS[context][4]
    if door.handled:
        observed = door.handled[0][2]
        if context in MEDIA_CONTEXTS and not observed:
            turn = f"READ {turn}".strip()
            assert len(door.fetched) == 1
        assert door.handled == [(str(sender), turn, observed)], door.handled
        assert door.told == [] and door.sent == []
        return OBSERVED if observed else ANSWERED
    assert door.fetched == [], "bytes of a sender who was not admitted were fetched"
    if door.told:
        assert door.told == [(str(sender), HOLD)]
        assert door.store.status("telegram", str(sender)) == PENDING
        if not door.sent:
            return HELD_AGAIN
        # The person reads it: the notice really goes out, to their own chat and once.
        assert door.sent == [(sender, HOLD)]
        return HELD
    # Ignored: nobody was told anything and nothing was written down, not even an attempt.
    assert door.store.status("telegram", str(sender)) == status_before
    assert door.stored() == file_before, "an ignored message rewrote the pairing store"
    assert door.sent == []
    return IGNORED


@pytest.mark.parametrize("door_name", sorted(DOORS))
@pytest.mark.parametrize("policy", sorted(POLICIES))
async def test_every_sender_in_every_room_meets_the_ladder(tmp_path, monkeypatch, door_name, policy):
    """The whole matrix for one door and one room policy: 5 senders x 10 places, and the
    places again with a photo, a voice note or a file in the message."""
    wrong = []
    for n, (sender, context) in enumerate(itertools.product(SENDERS, ALL_CONTEXTS)):
        want = expected(door_name, sender, context, policy)
        with monkeypatch.context() as cell_env:
            door = _FrontDoor(tmp_path / f"cell{n}", cell_env, door_name, policy)
            try:
                got = await _observe(door, sender, context)
            except AssertionError as broken:
                got = f"{want}, but its contract broke: {broken}"
            finally:
                await door.close()
        if got != want:
            wrong.append(f"sender {sender} / {context}: expected {want}, got {got}")
    assert wrong == []


# ── the harm the room rule removes, end to end ───────────────────────────────


async def test_a_busy_observed_room_cannot_push_a_direct_request_out_of_the_inbox(
        tmp_path, monkeypatch):
    """Observed chatter from members nobody paired used to file each of them as a pending
    request; past ``_MAX_PENDING`` the store evicts the oldest request, which was the
    stranger who had actually written to the bot."""
    door = _FrontDoor(tmp_path, monkeypatch, "pairing", "observe")
    try:
        await door.deliver(_update(STRANGER, "dm"))
        assert door.told == [(str(STRANGER), HOLD)]
        members = range(100_000, 100_000 + pairing_mod._MAX_PENDING + 5)
        await door.deliver(*(_update(member, "ambient") for member in members))
    finally:
        await door.close()

    assert door.handled == []                       # nothing reached a turn
    assert door.told == [(str(STRANGER), HOLD)]     # and nobody in the room was told anything
    pending = {row["sender_id"] for row in door.store.list_senders(PENDING)}
    assert pending == {str(STRANGER), str(WAITING)}
    assert door.store.status("telegram", str(STRANGER)) == PENDING
    assert door.sent == [(STRANGER, HOLD)]
    assert door.gateway.get_channel_info("telegram")["held_senders"] == 1 + len(members)


async def test_a_member_who_wants_in_asks_in_a_direct_message(tmp_path, monkeypatch):
    """The way in from a room: the member writes to the bot directly; once the owner
    approves that request, the same member is answered in the room too."""
    door = _FrontDoor(tmp_path, monkeypatch, "pairing", "mention")
    try:
        await door.deliver(_update(STRANGER, "mention"))
        assert (door.handled, door.told) == ([], [])
        await door.deliver(_update(STRANGER, "dm"))
        assert door.told == [(str(STRANGER), HOLD)]
        door.store.approve("telegram", str(STRANGER))
        await door.deliver(_update(STRANGER, "mention"))
    finally:
        await door.close()
    assert door.handled == [(str(STRANGER), "hello", False)]


# ── pairing links come before the room rules, after the allowlist ────────────


@pytest.mark.parametrize("context", ["dm", "other_room"])
async def test_a_pairing_link_is_spent_where_it_was_typed_and_never_reaches_a_turn(
        tmp_path, monkeypatch, context):
    """Even in a room the chat allowlist excludes: a typed link is a credential already
    shown to that room, so the first sender who typed it is paired and it is spent rather
    than left live for anyone who read it."""
    door = _FrontDoor(tmp_path, monkeypatch, "pairing", "rooms")
    link = door.store.mint_deeplink()
    update = _update(STRANGER, context)
    update["message"]["text"] = f"/start {link['token']}"
    try:
        await door.deliver(update)
    finally:
        await door.close()
    assert door.store.status("telegram", str(STRANGER)) == ALLOWED
    assert door.store.outstanding_deeplinks() == 0
    assert door.handled == [] and door.told == []
    assert [message for _chat, message in door.sent] == ["Paired. This device can now talk to Nerva."]


async def test_the_allowlist_runs_before_a_pairing_link(tmp_path, monkeypatch):
    """With the owner's ids written down, a link typed by anyone else is not looked at:
    the sender stays unpaired and the link stays for the owner to use."""
    door = _FrontDoor(tmp_path, monkeypatch, "allowlist", "mention")
    link = door.store.mint_deeplink()
    update = _update(STRANGER, "dm")
    update["message"]["text"] = f"/start {link['token']}"
    try:
        await door.deliver(update)
    finally:
        await door.close()
    assert door.store.status("telegram", str(STRANGER)) != ALLOWED
    assert door.store.outstanding_deeplinks() == 1
    assert door.handled == [] and door.told == [] and door.sent == []


@pytest.mark.parametrize("sender, context, said", [
    (STRANGER, "dm", ["That pairing link is not valid."]),
    (BLOCKED_ID, "dm", []),
    (STRANGER, "mention", []),
    (PAIRED, "mention", []),
])
async def test_a_link_that_pairs_nobody_is_answered_only_in_a_direct_chat(
        tmp_path, monkeypatch, sender, context, said):
    door = _FrontDoor(tmp_path, monkeypatch, "pairing", "mention")
    update = _update(sender, context)
    update["message"]["text"] = "/start not-a-link"
    try:
        await door.deliver(update)
    finally:
        await door.close()
    assert [message for _chat, message in door.sent] == said
    assert door.handled == []


# ── the hold notice, the reply budget and the silent choice ──────────────────


async def test_a_burst_from_a_stranger_earns_one_notice_and_stops_writing(tmp_path, monkeypatch):
    door = _FrontDoor(tmp_path, monkeypatch, "pairing", "mention")
    try:
        await door.deliver(*(_update(STRANGER, "dm") for _ in range(pairing_mod._MAX_ATTEMPTS + 1)))
        assert door.sent == [(STRANGER, HOLD)]
        full = door.stored()
        await door.deliver(*(_update(STRANGER, "dm_photo") for _ in range(20)))
        assert door.sent == [(STRANGER, HOLD)]
        assert door.stored() == full, "a sender over the attempt limit still rewrote the store"

        # The attempts are in the file: a restart does not tell the same person again.
        assert SenderPairing(door.path).gate_inbound("telegram", str(STRANGER))["tell"] is False
    finally:
        await door.close()
    assert door.handled == [] and door.fetched == []


async def test_a_stranger_who_writes_again_in_a_later_window_is_told_again(tmp_path, monkeypatch):
    door = _FrontDoor(tmp_path, monkeypatch, "pairing", "mention")
    now = pairing_mod.time.time()
    try:
        await door.deliver(_update(STRANGER, "dm"))
        monkeypatch.setattr(pairing_mod.time, "time",
                            lambda: now + pairing_mod._ATTEMPT_WINDOW + 60)
        await door.deliver(_update(STRANGER, "dm"))
    finally:
        await door.close()
    assert door.sent == [(STRANGER, HOLD)] * 2


async def test_strangers_cannot_use_up_the_replies_of_the_people_the_owner_admitted(
        tmp_path, monkeypatch):
    door = _FrontDoor(tmp_path, monkeypatch, "pairing", "mention")
    try:
        await door.deliver(*(_update(stranger, context) for stranger in range(900, 930)
                             for context in ("dm", "mention", "dm_photo")))
        assert door.handled == []
        await door.deliver(*(_update(PAIRED, "dm") for _ in range(door.gateway._max_rate + 2)))
    finally:
        await door.close()
    # The full budget is theirs, and it is still a budget.
    assert len(door.handled) == door.gateway._max_rate


async def test_a_crowd_of_strangers_cannot_push_an_earlier_request_out(tmp_path, monkeypatch):
    door = _FrontDoor(tmp_path, monkeypatch, "pairing", "mention")
    budget = pairing_mod._MAX_NEW_REQUESTS
    crowd = range(1000, 1000 + pairing_mod._MAX_PENDING + 50)
    try:
        await door.deliver(_update(STRANGER, "dm"))
        await door.deliver(*(_update(sender, "dm") for sender in crowd[:budget]))
        full = door.stored()
        await door.deliver(*(_update(sender, "dm") for sender in crowd[budget:]))
        assert door.stored() == full, "a sender past the budget still rewrote the store"
    finally:
        await door.close()
    pending = {row["sender_id"] for row in door.store.list_senders("pending")}
    assert len(pending) == budget and {str(STRANGER), str(WAITING)} <= pending
    assert len(door.sent) == budget - 1          # one notice for each request filed in here
    assert door.handled == []


async def test_the_budget_for_new_requests_covers_every_door_and_spares_a_right_code(tmp_path, monkeypatch):
    store = SenderPairing(tmp_path / "p.json")
    store.set_code("right-code-123")
    budget, now = pairing_mod._MAX_NEW_REQUESTS, pairing_mod.time.time()
    # Naming another channel each time does not help: the budget is the store's.
    asked = [store.request(f"channel-{i}", "someone")["status"] for i in range(budget + 5)]
    assert asked == ["pending"] * budget + ["rate_limited"] * 5
    held = store.gate_inbound("telegram", "77")
    assert (held["allowed"], held["tell"]) == (False, False)
    assert store.request("channel-0", "someone")["status"] == "pending"     # a waiting one still waits
    assert store.request("telegram", "88", code="wrong-code-123") == {"status": "rate_limited", "allowed": False}
    assert store.request("telegram", "99", code="right-code-123")["allowed"] is True
    # A restart does not reset it; a decision frees one place, and the window ends.
    assert SenderPairing(tmp_path / "p.json").request("telegram", "77")["status"] == "rate_limited"
    store.decide("channel-0", "someone", "reject")
    assert store.request("telegram", "77")["status"] == "pending"
    assert store.request("telegram", "78")["status"] == "rate_limited"
    monkeypatch.setattr(pairing_mod.time, "time", lambda: now + pairing_mod._ATTEMPT_WINDOW + 60)
    assert store.request("telegram", "78")["status"] == "pending"


@pytest.mark.parametrize("value", ["ignore", "IGNORE", "typo", None])
async def test_an_owner_who_ignores_unknown_senders_hears_and_says_nothing(
        tmp_path, monkeypatch, value):
    """``channels.unknown_dm``: anything but ``pair`` is the silent choice, for every kind of
    message; paired senders and a real pairing link keep working."""
    _unknown_dm(monkeypatch, value)
    door = _FrontDoor(tmp_path, monkeypatch, "pairing", "mention")
    before = door.stored()
    link = _update(STRANGER, "dm")
    link["message"]["text"] = "/start not-a-link"
    try:
        for context in ("dm", "dm_photo", "dm_voice", "dm_file", "mention"):
            for sender in (STRANGER, WAITING, BLOCKED_ID):
                assert await _observe(door, sender, context) == IGNORED
        await door.deliver(link)
        assert door.sent == [] and door.stored() == before
        real = _update(STRANGER, "dm")
        real["message"]["text"] = f"/start {door.store.mint_deeplink()['token']}"
        await door.deliver(real, _update(STRANGER, "dm"), _update(PAIRED, "dm"))
    finally:
        await door.close()
    assert [sender for sender, _text, _observed in door.handled] == [str(STRANGER), str(PAIRED)]


async def test_an_unreadable_choice_stays_silent_and_a_failing_store_admits_nobody(
        tmp_path, monkeypatch):
    door = _FrontDoor(tmp_path, monkeypatch, "pairing", "free")

    def broken(*_args, **_kwargs):
        raise OSError("unreadable")

    try:
        monkeypatch.setattr(settings_db, "get_value", broken)
        assert await _observe(door, STRANGER, "dm") == IGNORED
        _unknown_dm(monkeypatch, "pair")
        monkeypatch.setattr(door.store, "is_allowed", broken)
        monkeypatch.setattr(door.store, "gate_inbound", broken)
        await door.deliver(*(_update(STRANGER, context) for context in ALL_CONTEXTS))
    finally:
        await door.close()
    assert (door.handled, door.sent, door.fetched) == ([], [], [])


# ── the words the adapter says without a turn obey the ladder too ────────────


@pytest.mark.parametrize("sender, context, said", [
    (PAIRED, "dm", ["Not applied."]),
    (PAIRED, "ambient", []),            # a /deny nobody addressed to this bot
    (STRANGER, "ambient", []),
    (STRANGER, "reply", []),
    (STRANGER, "dm", [HOLD]),
    (BLOCKED_ID, "dm", []),
])
async def test_a_denial_command_is_acknowledged_only_to_someone_the_bot_answers(
        tmp_path, monkeypatch, sender, context, said):
    door = _FrontDoor(tmp_path, monkeypatch, "pairing", "mention")
    update = _update(sender, context)
    update["message"]["text"] = "/deny"
    try:
        await door.deliver(update)
    finally:
        await door.close()
    assert [message for _chat, message in door.sent] == said
    assert door.handled == []


@pytest.mark.parametrize("path", ["late", "backlog"])
@pytest.mark.parametrize("context, policy, notices", [
    ("dm", "mention", 1), ("command", "mention", 1), ("ambient", "mention", 0),
    ("other_room", "rooms", 0),
])
async def test_a_late_command_is_refused_aloud_only_where_the_bot_answers(
        tmp_path, monkeypatch, context, policy, notices, path):
    """A command that arrives long after it was sent, on a running poll or in the backlog a
    restart reads, is never run; the notice about it obeys the room rules."""
    door = _FrontDoor(tmp_path, monkeypatch, "pairing", policy)
    update = _update(PAIRED, context)
    update["message"]["text"] = "/status" if context in ("dm", "ambient") else "/status@nerva_bot"
    now = time.time()
    update["message"]["date"] = int(now - 3600)
    try:
        if path == "late":
            await door.deliver(update)
        else:
            door.channel._cutoff = now
            assert await door.channel._hold_backlog(update) is False
    finally:
        await door.close()
    assert len(door.sent) == notices
    assert door.handled == []


# ── the owner's own configuration builds these rules ─────────────────────────


async def test_the_room_sender_list_comes_from_the_environment_and_admits_nobody(
        tmp_path, monkeypatch):
    policy = GroupPolicy.from_env({"TELEGRAM_GROUP_ALLOWED_USER_IDS": f" {PAIRED}, {STRANGER} ,"})
    assert policy == POLICIES["members"]
    assert GroupPolicy.from_env({}) == GroupPolicy.from_env({"TELEGRAM_GROUP_ALLOWED_USER_IDS": " "})
    # Nothing in it matches a sender: every room is quiet rather than open.
    monkeypatch.setitem(POLICIES, "typo", GroupPolicy.from_env(
        {"TELEGRAM_GROUP_ALLOWED_USER_IDS": "@someone"}))
    door = _FrontDoor(tmp_path, monkeypatch, "open", "typo")
    try:
        await door.deliver(*(_update(sender, "mention") for sender in SENDERS))
        assert door.handled == [] and door.sent == []
        await door.deliver(_update(OWNER, "dm"))
    finally:
        await door.close()
    assert door.handled == [(str(OWNER), "hello", False)]


# ── every other adapter still wired ──────────────────────────────────────────


async def test_web_and_voice_carry_no_sender_so_pairing_is_never_their_gate(tmp_path):
    """The hub's own chat page (behind its sign-in) and the host microphone (behind its
    lease) are the owner's surfaces: they reach the gateway without a sender, so neither the
    pairing store nor the room rules decide them. The stranger-facing doors are the boot
    guard's table, and that table is Telegram alone; a new door must join it and this
    matrix."""
    path = tmp_path / "sender_pairing.json"
    store = SenderPairing(path)
    handled = []

    async def handler(text, channel="web", **kwargs):
        handled.append((channel, kwargs.get("sender"), text))
        return "ok"

    gateway = Gateway(handler=handler, pairing=store)
    assert await WebChannel(handler=gateway.route).receive("hello", client_id="c1") == "ok"
    assert await VoiceChannel(handler=gateway.route).handle_transcription("hello") == "ok"

    assert handled == [("web", None, "hello"), ("voice", None, "hello")]
    assert not path.exists() and store.list_senders() == []
    assert [door.name for door in boot_guards._INBOUND_CHANNELS] == ["telegram"]
    assert pairing_mod.CHANNEL_ALLOWLIST_ENVS == {"telegram": "TELEGRAM_ALLOWED_USER_IDS"}
