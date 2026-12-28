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
   is named ``chat:thread``); in a room only an addressed message (an ``@mention``, a
   ``/cmd@bot``, a reply to the bot, a ``text_mention``) is answered, unless the owner turned
   the mention requirement off, and observe mode records the rest as context.
4. The sender: the owner's allowlisted ids, paired senders, or anyone while pairing is off
   (with the open bot acknowledged) are admitted. Anyone else is held. A direct message from
   them opens or keeps a pending request and the gateway hands back the hold reply; a
   blocked sender is silent; in a room nothing is recorded and nothing is said.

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
from pathlib import Path

import pytest

repo_root = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(repo_root))
sys.path.insert(0, str(repo_root / "agents"))

from agents.core import boot_guards  # noqa: E402
from agents.core.channels import pairing as pairing_mod  # noqa: E402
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
    "topic": ("supergroup", FORUM, "@nerva_bot hello", {"message_thread_id": 7}, "hello"),
    "other_topic": ("supergroup", FORUM, "@nerva_bot hello", {"message_thread_id": 8}, "hello"),
    "unknown_type": ("something_new", ROOM, "@nerva_bot hello", {}, "hello"),
}
ADDRESSED = {"dm", "mention", "command", "reply", "text_mention", "other_room", "topic",
             "other_topic"}

_ids = itertools.count(1)


@pytest.fixture(autouse=True)
def _clean_front_door(monkeypatch):
    # One turn per message: H117's batching has its own tests.
    monkeypatch.setenv("JARVIS_INBOUND_BATCH_MS", "0")
    for name in ("TELEGRAM_ALLOWED_USER_IDS", "JARVIS_CHANNEL_PAIRING", "NERVA_CHANNEL_PAIRING",
                 "JARVIS_CHANNEL_OPEN", "NERVA_CHANNEL_OPEN"):
        monkeypatch.delenv(name, raising=False)


# ── the ladder, written out ──────────────────────────────────────────────────


def _room_verdict(context: str, policy: str) -> str:
    """What the room rules alone make of a message: addressed, observed or dropped."""
    if context == "unknown_type":
        return "dropped"
    if policy == "rooms" and context in {"other_room", "other_topic"}:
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
    verdict = _room_verdict(context, policy)
    if verdict == "dropped":
        return IGNORED                 # 3. room rules
    if _admitted(door, sender):        # 4. the sender
        return ANSWERED if verdict == "addressed" else OBSERVED
    if context == "dm" and sender != BLOCKED_ID:
        return HELD                    # only a direct message asks to be paired
    return IGNORED


# ── the harness: adapter -> gateway -> store, all real ───────────────────────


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
    chat_type, chat_id, text, extra, _turn = CONTEXTS[context]
    return {"update_id": next(_ids), "message": {
        "message_id": next(_ids), "from": {"id": sender},
        "chat": {"id": sender if chat_id is None else chat_id, "type": chat_type},
        "text": text, **extra,
    }}


async def _observe(door: _FrontDoor, sender: int, context: str) -> str:
    """Send one message; say what became of it, checking each outcome's whole contract."""
    status_before, file_before = door.store.status("telegram", str(sender)), door.stored()
    assert file_before is not None     # the seeded store is on disk, so "unchanged" means something
    await door.deliver(_update(sender, context))
    turn = CONTEXTS[context][4]
    if door.handled:
        assert door.handled == [(str(sender), turn, door.handled[0][2])], door.handled
        assert door.told == []
        return OBSERVED if door.handled[0][2] else ANSWERED
    if door.told:
        assert door.told == [(str(sender), HOLD)]
        assert door.store.status("telegram", str(sender)) == PENDING
        return HELD
    # Ignored: nobody was told anything and nothing was written down, not even an attempt.
    assert door.store.status("telegram", str(sender)) == status_before
    assert door.stored() == file_before, "an ignored message rewrote the pairing store"
    assert door.sent == []
    return IGNORED


@pytest.mark.parametrize("door_name", sorted(DOORS))
@pytest.mark.parametrize("policy", sorted(POLICIES))
async def test_every_sender_in_every_room_meets_the_ladder(tmp_path, monkeypatch, door_name, policy):
    """The whole matrix for one door and one room policy: 5 senders x 10 places."""
    wrong = []
    for n, (sender, context) in enumerate(itertools.product(SENDERS, CONTEXTS)):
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
