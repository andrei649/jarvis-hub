"""H151, H118, H201: each channel's card in the HUD does the whole job on a running hub: save, test,
turn on, pair, turn off, with no restart, and it approves and revokes who may write.

The hub is the real app with its lifespan and Telegram answers on loopback (see
``tests/test_h017_channel_setup.py``). Every step is a request the card makes.
"""
from __future__ import annotations

import json
import os
import time

import pytest

from tests.support.telegram_setup import BAD, GOOD, nerva
from tests.test_h017_channel_setup import bot, hub, until, world  # noqa: F401 - fixtures

ADMIN = {"X-Admin-Token": "adm-setup"}
CARDS = "/api/admin/channels"
VISITOR, OTHER_VISITOR = 4201, 4202


@pytest.fixture
def cards(hub):  # noqa: F811
    """What the card asks, and the hub's pairing store emptied of this file's people afterwards."""
    from agents.core import settings_db

    def ask(method, path, body=None, status=200):
        reply = hub.client.request(method, path, headers=ADMIN, json={} if body is None and method == "POST" else body)
        assert reply.status_code == status, (path, reply.status_code, reply.text)
        return reply.json()

    hub.ask = ask
    hub.row = lambda cid: next(c for c in ask("GET", f"{CARDS}/config")["channels"] if c["id"] == cid)
    yield hub
    store = hub.web.orch.sender_pairing
    for person in store.list_senders():
        store.decide(person["channel"], person["sender_id"], "unpair")
    store._attempts.clear()
    store.revoke_deeplinks()
    settings_db.put_category("channels", {"telegram_enabled": True, "web_enabled": True, "voice_enabled": True})
    settings_db.put_category("general", {"wake_words": ["nerva", "jarvis", "hub"]})
    settings_db.put_category("voice", {"mic_surfaces": ["hud", "mobile"], "local_only": False})
    settings_db.put_category("channels", {"web_detached_seconds": 1800})
    hub.web.orch.load_runtime_settings()
    for cid in ("web", "voice"):
        if cid not in hub.web.orch.channels:
            ask("POST", f"{CARDS}/{cid}/activate")


def connect(cards):
    cards.ask("PUT", f"{CARDS}/telegram/secret", {"name": "TELEGRAM_BOT_TOKEN", "value": GOOD})
    started = cards.ask("POST", f"{CARDS}/telegram/activate")
    assert started["ok"], started
    return started


def audit(cards):
    return cards.ask("GET", "/api/admin/audit?limit=200")


# ── H151 ─────────────────────────────────────────────────────────────────────────

def test_a_bot_is_saved_tested_turned_on_off_and_on_again_without_a_restart(cards):
    row = cards.row("telegram")
    assert (row["enabled"], row["running"], row["bot"]) == (False, False, None)     # no token: not on
    cards.ask("PUT", f"{CARDS}/telegram/secret", {"name": "TELEGRAM_BOT_TOKEN", "value": GOOD})
    cards.ask("PUT", f"{CARDS}/telegram/config", {"values": {"autonomy.owner_chat_id": str(VISITOR)}})
    assert cards.ask("POST", f"{CARDS}/telegram/test")["test"]["bot"]["username"] == "rehearsal_bot"
    assert bot(cards) is None and cards.row("telegram")["enabled"] is True          # testing starts nothing
    on = cards.ask("POST", f"{CARDS}/telegram/activate")
    assert on["ok"] and on["channel"]["running"] and on["channel"]["bot"] == "rehearsal_bot"
    assert cards.web.orch.plugins["telegram"].token == GOOD

    off = cards.ask("POST", f"{CARDS}/telegram/deactivate")
    assert off["ok"] and off["status"] == "stopped" and "stays off after a restart" in off["detail"]
    row = off["channel"]
    assert (row["enabled"], row["switch"], row["running"], row["restart_required"]) == (False, False, False, False)
    assert row["fields"][0]["set"] is True                                          # the token is kept
    # Nothing is read from Telegram any more, and nothing speaks for the bot.
    assert bot(cards) is None and cards.web.orch.plugins["telegram"].token == ""
    assert cards.web.orch.autonomy.notifier is None                                 # a request waits in the HUD
    cards.api.calls.clear()
    mine = cards.api.chat(VISITOR)
    cards.api.say(VISITOR, "/whoami")
    time.sleep(0.3)
    assert cards.api.asked("getUpdates") == [] and not mine.lines()
    assert not cards.client.portal.call(lambda: cards.web.orch.channel_manager.send("telegram", "hello", chat_id=VISITOR))
    assert cards.api.calls == []
    assert cards.ask("POST", f"{CARDS}/telegram/deactivate")["ok"]                  # off again is still off

    back = cards.ask("POST", f"{CARDS}/telegram/activate")
    assert back["ok"] and back["channel"]["enabled"] and bot(cards).on_callback is not None
    assert cards.web.orch.autonomy.notifier is not None
    until(lambda: cards.api.asked("getUpdates"))
    assert cards.web.orch.plugins["telegram"].token == GOOD
    rows = json.dumps(audit(cards))
    assert "telegram activated: resumed" in rows and "telegram turned off: stopped" in rows and GOOD not in rows


def test_a_bot_turned_off_is_not_turned_on_by_a_bad_token_or_by_a_key_source(cards):
    from agents.core.security.secret_sources import hub as sources

    connect(cards)
    cards.ask("POST", f"{CARDS}/telegram/deactivate")
    # An external key source that answers again brings its value to the hub, not the bot.
    cards.client.portal.call(sources._plugins, cards.web.orch, {"TELEGRAM_BOT_TOKEN"})
    assert cards.client.portal.call(sources._telegram, cards.web.orch, {"TELEGRAM_BOT_TOKEN"}) is True
    assert bot(cards) is None and cards.web.orch.plugins["telegram"].token == ""
    cards.ask("PUT", f"{CARDS}/telegram/secret", {"name": "TELEGRAM_BOT_TOKEN", "value": BAD})
    refused = cards.ask("POST", f"{CARDS}/telegram/activate")
    assert refused["ok"] is False and "refused the token" in refused["detail"] and BAD not in json.dumps(refused)
    assert refused["channel"]["switch"] is False and bot(cards) is None


def test_a_bot_that_does_not_confirm_its_stop_is_reported_and_never_doubled(cards, monkeypatch):
    connect(cards)
    running, manager = bot(cards), cards.web.orch.channel_manager

    async def unconfirmed(_cid, _channel):
        return False

    with monkeypatch.context() as patch:
        patch.setattr(manager, "_bounded_platform_stop", unconfirmed)
        off = cards.ask("POST", f"{CARDS}/telegram/deactivate")
    assert off["ok"] is False and "did not close in time" in off["detail"]
    assert bot(cards) is running and off["channel"]["switch"] is False and off["channel"]["restart_required"] is True
    assert cards.ask("POST", f"{CARDS}/telegram/deactivate")["ok"] and bot(cards) is None and not running._running


def test_safe_mode_turns_a_channel_off_but_none_on_and_keeps_the_choice(cards, monkeypatch):
    connect(cards)
    cards.ask("POST", f"{CARDS}/voice/deactivate")
    monkeypatch.setattr("agents.core.safe_mode.enabled", lambda *a, **k: True)
    assert cards.ask("POST", f"{CARDS}/telegram/deactivate")["ok"] and bot(cards) is None
    for cid in ("telegram", "voice"):
        reply = cards.ask("POST", f"{CARDS}/{cid}/activate")
        assert reply["ok"] is False and "safe mode" in reply["detail"]
        assert reply["channel"]["switch"] is False and cid not in cards.web.orch.channels


def test_only_the_admin_turns_a_channel_off_only_from_this_origin_and_not_past_a_pin(cards, tmp_path, monkeypatch):
    from agents.core import managed_scope

    connect(cards)
    path = f"{CARDS}/telegram/deactivate"
    assert cards.client.post(path, json={}).status_code in (401, 403)
    assert cards.client.post(path, json={}, headers={**ADMIN, "Sec-Fetch-Site": "cross-site"}).status_code == 403
    cards.ask("POST", f"{CARDS}/discord/deactivate", status=404)
    (tmp_path / "config.yaml").write_text("channels:\n  telegram_enabled: true\n  web_detached_seconds: 5\n", encoding="utf-8")
    monkeypatch.setenv("NERVA_MANAGED_DIR", str(tmp_path))
    monkeypatch.setattr(managed_scope, "_TRUST_ANY_OWNER_FOR_TESTS", True)
    monkeypatch.setattr("agents.core.settings_db._LAST_VALID_PIN", {})
    managed_scope.invalidate()
    try:
        assert cards.ask("POST", path, status=409)["error"] == "managed"
        assert bot(cards)._running
        field = cards.row("web")["fields"][0]
        assert (field["value"], field["source"], field["editable"]) == ("5", "managed", False)
    finally:
        monkeypatch.undo()
        managed_scope.invalidate()


# ── H118 ─────────────────────────────────────────────────────────────────────────

def test_every_shipped_channel_has_a_card_with_steps_settings_a_switch_and_a_test(cards):
    from agents.core.channels.catalog import SHIPPED

    rows = cards.ask("GET", f"{CARDS}/config")["channels"]
    assert {row["id"] for row in rows} == set(SHIPPED)
    for row in rows:
        assert row["setup"] and row["fields"] and isinstance(row["enabled"], bool), row["id"]
        found = cards.ask("POST", f"{CARDS}/{row['id']}/test")["test"]
        assert found["detail"] and (found["ok"] or found["kind"] != "error"), found


def test_the_browser_channel_is_configured_tested_and_switched_from_its_card(cards):
    from agents.core import settings_db

    found = cards.ask("POST", f"{CARDS}/web/test")["test"]
    assert found["ok"] and "went through the channel and back" in found["detail"] and "No window listens" in found["detail"]
    channel = cards.web.orch.channels["web"]
    window = channel.connect()
    assert "1 window listens" in cards.ask("POST", f"{CARDS}/web/test")["test"]["detail"]
    assert list(channel.clients) == [window] and channel.clients[window].queue.empty()   # nobody else saw it
    assert cards.ask("POST", f"{CARDS}/web/activate")["ok"] and cards.web.orch.channels["web"] is channel

    name = "channels.web_detached_seconds"
    saved = cards.ask("PUT", f"{CARDS}/web/config", {"values": {name: "60"}})
    assert settings_db.get_value("channels", "web_detached_seconds") == 60
    assert saved["channel"]["restart_required"] is False
    for bad in ("3601", "-1", "soon", "1.5", True):
        cards.ask("PUT", f"{CARDS}/web/config", {"values": {name: bad}}, status=422)
    assert settings_db.get_value("channels", "web_detached_seconds") == 60
    cards.ask("PUT", f"{CARDS}/web/config", {"values": {name: None}})
    assert settings_db.get_value("channels", "web_detached_seconds") == 1800

    off = cards.ask("POST", f"{CARDS}/web/deactivate")
    assert off["ok"] and "web" not in cards.web.orch.channels and settings_db.get_value("channels", "web_enabled") is False
    assert cards.ask("POST", f"{CARDS}/web/test")["test"]["kind"] == "off"
    on = cards.ask("POST", f"{CARDS}/web/activate")
    assert on["ok"] and cards.web.orch.channels["web"]._running and cards.ask("POST", f"{CARDS}/web/test")["test"]["ok"]


def test_the_voice_card_says_what_is_missing_and_opens_the_microphone_the_owner_allowed(cards, monkeypatch):
    import asyncio

    from agents.core.channels import local_check
    from agents.core.channels import voice as voice_channel
    from agents.core.routers import voice as voice_routes
    from agents.core.voice.wake_word import WakeWordDetector
    from agents.core.web_helpers import nocache_json

    engines = {"stt": None, "tts": False, "providers": {}}

    async def capabilities():
        return nocache_json(engines)

    monkeypatch.setattr(voice_routes, "voice_capabilities", capabilities)
    missing = cards.ask("POST", f"{CARDS}/voice/test")["test"]
    assert missing["ok"] is False and "install faster-whisper" in missing["detail"] and "Piper or Kokoro" in missing["detail"]
    engines.update(stt="local", tts=True, providers={"stt": "faster-whisper"})
    found = cards.ask("POST", f"{CARDS}/voice/test")["test"]
    assert found["ok"] and "faster-whisper" in found["detail"] and "stays closed" in found["detail"]

    class Detector(WakeWordDetector):
        running = False

    class Pipeline:
        """A pipeline that listens until it is stopped, as the real one does."""
        def __init__(self, on_transcription=None):
            self.detector, self.tts = Detector(), None

        async def start(self):
            self.detector.running = True
            while self.detector.running:
                await asyncio.sleep(0.02)

        def stop(self):
            self.detector.running = False

    monkeypatch.setattr(voice_channel, "VoicePipeline", Pipeline)
    monkeypatch.setattr(voice_channel.VoiceChannel, "SETTLE_SECONDS", 0.1)
    monkeypatch.setattr(local_check, "HAS_OWW", False)
    values = {"voice.mic_surfaces": "hud, host", "general.wake_words": "Computer, nerva"}
    saved = cards.ask("PUT", f"{CARDS}/voice/config", {"values": values})
    assert saved["channel"]["restart_required"] is True
    assert "pip install openwakeword" in cards.ask("POST", f"{CARDS}/voice/test")["test"]["detail"]
    monkeypatch.setattr(local_check, "HAS_OWW", True)
    monkeypatch.setattr(local_check, "HAS_PYAUDIO", True)
    monkeypatch.setattr(local_check.mic_environment, "check", lambda: local_check.mic_environment.Environment("ok", ""))
    waiting = cards.ask("POST", f"{CARDS}/voice/test")["test"]
    assert waiting["ok"] is False and "Press connect now" in waiting["detail"]
    on = cards.ask("POST", f"{CARDS}/voice/activate")
    assert on["ok"] and on["channel"]["restart_required"] is False
    channel = cards.web.orch.channels["voice"]
    assert channel.pipeline.detector.WAKE_WORDS == ["computer", "nerva"]
    assert "listens for: computer, nerva" in cards.ask("POST", f"{CARDS}/voice/test")["test"]["detail"]
    # Only a word of an installed model is ever heard, whatever the settings say.
    channel.pipeline.detector._owl = type("Models", (), {"models": {"hey_nerva_v0.1": None, "alexa": None}})()
    found = cards.ask("POST", f"{CARDS}/voice/test")["test"]
    assert found["ok"] and "listens for: nerva." in found["detail"] and "No model here knows: computer." in found["detail"]
    channel.pipeline.detector._owl.models.pop("hey_nerva_v0.1")
    found = cards.ask("POST", f"{CARDS}/voice/test")["test"]
    assert found["ok"] is False and "knows none of the wake words" in found["detail"] and "alexa" in found["detail"]
    pipeline = channel.pipeline
    assert cards.ask("POST", f"{CARDS}/voice/deactivate")["ok"] and pipeline.detector.running is False

    async def unplugged(self):
        self.detector.running = True
        self.detector.on_state("device", 1.0)       # what the detector says when no device opens
        while self.detector.running:
            await asyncio.sleep(0.02)

    monkeypatch.setattr(Pipeline, "start", unplugged)
    on = cards.ask("POST", f"{CARDS}/voice/activate")
    assert on["ok"] is False and "cannot be opened" in on["detail"] and "keeps trying" in on["detail"]
    assert cards.ask("POST", f"{CARDS}/voice/deactivate")["ok"]

    for bad in ({"voice.mic_surfaces": "camera"}, {"general.wake_words": " , "}, {"voice.local_only": "maybe"}):
        cards.ask("PUT", f"{CARDS}/voice/config", {"values": bad}, status=422)
    # A card writes its own settings only.
    cards.ask("PUT", f"{CARDS}/voice/config", {"values": {"general.wake_words": "x", "general.timezone": "x"}}, status=404)
    assert cards.row("voice")["fields"][1]["value"] == "computer, nerva"


@pytest.mark.parametrize("token", ["not a token", "../../x", BAD])
def test_a_token_that_is_wrong_is_named_wrong_with_the_way_out_and_shown_nowhere(cards, token):
    reply = cards.ask("POST", f"{CARDS}/telegram/test", {"token": token})
    assert reply["test"]["ok"] is False and ("BotFather" in reply["test"]["detail"] or "35 letters" in reply["test"]["detail"])
    assert token not in json.dumps(reply) + json.dumps(audit(cards)) + "\n".join(cards.logs.lines)
    assert cards.api.asked("getMe") == ([BAD] if token == BAD else [])


def test_the_first_run_page_leads_to_the_bot_and_the_pairing_link_needs_no_name_typed(cards):
    def action():
        body = cards.ask("GET", "/api/onboarding/command-center")
        assert "connect_telegram" not in [step["key"] for step in body["wizard"]["steps"]]
        return next(a for a in body["first_actions"] if a["key"] == "connect_telegram")

    assert action()["ready"] is False and "set one up in Channels" in action()["reason"]
    assert action()["path"] == "/v2/console/channels-config"
    connect(cards)
    assert (action()["ready"], action()["reason"]) == (True, None)
    link = cards.ask("POST", "/api/channels/pairing/link", {"channel": "telegram"})
    assert link["url"].startswith("https://t.me/rehearsal_bot?start=")
    mine = cards.api.chat(VISITOR)
    cards.api.say(VISITOR, "/start " + link["token"])
    assert mine.wait(20) and cards.web.orch.sender_pairing.is_allowed("telegram", str(VISITOR)) is True
    cards.ask("POST", f"{CARDS}/telegram/deactivate")
    assert action()["reason"] == "turned off in Channels"


def test_the_terminal_turns_the_same_channels_on_and_off(cards):
    connect(cards)
    code, out, err = nerva(cards.client, "channels", "deactivate", "telegram")
    assert code == 0 and "is off" in out, err
    code, out, _err = nerva(cards.client, "channels", "status")
    assert code == 0 and "Telegram: turned off" in out and "Browser: running" in out and "Wake words: nerva" in out
    assert nerva(cards.client, "channels", "activate", "telegram")[0] == 0 and bot(cards)._running
    for channel in ("web", "voice"):
        assert nerva(cards.client, "channels", "activate", channel)[0] == 0
    assert nerva(cards.client, "channels", "test", "web")[0] == 0


# ── H201 ─────────────────────────────────────────────────────────────────────────

def people(cards, **query):
    path = "/api/channels/pairing?" + "&".join(f"{key}={value}" for key, value in query.items())
    return cards.ask("GET", path)


def decide(cards, person, action):
    return cards.ask("POST", "/api/channels/pairing/decide",
                     {"channel": "telegram", "sender_id": str(person), "action": action})


def answered(cards, person, chat, expected, text="/whoami"):
    """Whether the bot answers a command of *person*; a held one gets no answer, or the hold notice.
    An answer that is *expected* is waited for: each chat has its own lane, and this one may be the slower."""
    before = len(chat.lines())

    def answer():
        return any("awaiting approval" not in line for line in chat.lines()[before:])

    cards.api.say(person, text)
    marker = cards.api.chat(OTHER_VISITOR)
    seen = len(marker.lines())
    cards.api.say(OTHER_VISITOR, "/whoami")        # read after it, by someone who is always answered
    until(lambda: len(marker.lines()) > seen)
    if expected:
        return until(answer)
    time.sleep(0.2)
    return answer()


def test_a_sender_approved_on_the_card_is_answered_and_a_revoked_one_is_held_again(cards):
    connect(cards)
    decide(cards, OTHER_VISITOR, "approve")
    chat = cards.api.chat(VISITOR)
    assert answered(cards, VISITOR, chat, False) is False
    held = next(s for s in people(cards, channel="telegram")["senders"] if s["sender_id"] == str(VISITOR))
    assert (held["status"], held["heard"]) == ("pending", False)
    assert decide(cards, VISITOR, "approve")["heard"] is True
    assert answered(cards, VISITOR, chat, True) is True
    gone = decide(cards, VISITOR, "unpair")
    assert (gone["unpaired"], gone["heard"], gone["audited"]) == (True, False, True)
    assert answered(cards, VISITOR, chat, False) is False
    decide(cards, VISITOR, "block")
    assert answered(cards, VISITOR, chat, False) is False
    entries = json.dumps(audit(cards))
    for action in ("approve", "unpair", "block"):
        assert f"pairing {action}: one sender of telegram" in entries
    assert str(VISITOR) not in entries


def test_the_owner_names_their_own_chat_on_the_card_and_env_wins(cards, monkeypatch):
    connect(cards)
    decide(cards, VISITOR, "approve")
    owns = cards.web.orch._channel_principal
    assert owns("telegram", str(VISITOR), VISITOR).admin is False        # approved is not the owner
    for bad in ("-100200", "me", "1 2", "0"):
        cards.ask("PUT", f"{CARDS}/telegram/config", {"values": {"autonomy.owner_chat_id": bad}}, status=422)
    cards.ask("PUT", f"{CARDS}/telegram/config", {"values": {"autonomy.owner_chat_id": str(VISITOR)}})
    assert owns("telegram", str(VISITOR), VISITOR).admin is True
    chat = cards.api.chat(VISITOR)
    before = len(chat.lines())
    trial = cards.ask("POST", f"{CARDS}/telegram/trial", {"steps": ["addressed-send"]})
    # The stand-in for Telegram does not name the chat in its answer, which the check notes; the message came.
    assert trial["steps"][0]["checks"][0]["requests"] == 1 and len(chat.lines()) == before + 1
    monkeypatch.setenv("AUTONOMY_OWNER_CHAT_ID", "99")
    field = next(f for f in cards.row("telegram")["fields"] if f["name"] == "autonomy.owner_chat_id")
    assert (field["value"], field["source"], field["editable"]) == ("99", "env", False)
    cards.ask("PUT", f"{CARDS}/telegram/config", {"values": {"autonomy.owner_chat_id": "7"}}, status=409)


def test_a_card_shows_only_the_senders_of_its_channel(cards):
    decide(cards, VISITOR, "approve")
    cards.ask("POST", "/api/channels/pairing/decide", {"channel": "voice", "sender_id": "kitchen", "action": "block"})
    assert [s["sender_id"] for s in people(cards, channel="telegram")["senders"]] == [str(VISITOR)]
    assert [s["sender_id"] for s in people(cards, channel="voice")["senders"]] == ["kitchen"]
    assert len(people(cards)["senders"]) == 2 and "owner_ids" not in people(cards)
    decide_unknown = {"channel": "telegram", "sender_id": "1", "action": "promote"}
    cards.ask("POST", "/api/channels/pairing/decide", decide_unknown, status=400)


def test_the_card_does_not_say_revoked_or_approved_when_the_owner_id_list_decides(cards):
    cards.ask("PUT", f"{CARDS}/telegram/config", {"values": {"TELEGRAM_ALLOWED_USER_IDS": str(VISITOR)}})
    connect(cards)
    assert os.environ["TELEGRAM_ALLOWED_USER_IDS"] == str(VISITOR)
    decide(cards, VISITOR, "approve")
    gone = decide(cards, VISITOR, "unpair")
    assert gone["unpaired"] is True and gone["allowlisted"] is True and gone["heard"] is True    # still answered
    chat, other = cards.api.chat(VISITOR), cards.api.chat(OTHER_VISITOR)
    before = len(chat.lines()), len(other.lines())      # what the tests before this one wrote
    # Someone the list does not name is not answered, approved or not: the card says so.
    assert decide(cards, OTHER_VISITOR, "approve")["heard"] is False
    cards.api.say(OTHER_VISITOR, "/whoami")
    cards.api.say(VISITOR, "/whoami")
    until(lambda: len(chat.lines()) > before[0])
    assert len(other.lines()) == before[1]
    listed = people(cards, channel="telegram")
    assert listed["owner_ids"] == 1 and listed["senders"][0]["heard"] is False

    # The bot keeps the list it was started with: until connect now, a list emptied on the card changes nothing.
    cards.ask("PUT", f"{CARDS}/telegram/config", {"values": {"TELEGRAM_ALLOWED_USER_IDS": None}})
    assert decide(cards, OTHER_VISITOR, "approve")["heard"] is False
    assert people(cards, channel="telegram")["owner_ids"] == 1
    cards.ask("POST", f"{CARDS}/telegram/activate")
    assert decide(cards, OTHER_VISITOR, "approve")["heard"] is True and people(cards, channel="telegram")["owner_ids"] == 0


def test_a_command_sent_while_the_bot_was_off_is_answered_only_to_someone_the_owner_id_list_names(cards):
    cards.ask("PUT", f"{CARDS}/telegram/config", {"values": {"TELEGRAM_ALLOWED_USER_IDS": str(VISITOR)}})
    connect(cards)
    assert decide(cards, OTHER_VISITOR, "approve")["heard"] is False
    cards.ask("POST", f"{CARDS}/telegram/deactivate")
    chat, other = cards.api.chat(VISITOR), cards.api.chat(OTHER_VISITOR)
    before = len(chat.lines()), len(other.lines())
    cards.api.say(OTHER_VISITOR, "/whoami")
    cards.api.say(VISITOR, "/whoami")
    time.sleep(1.1)         # Telegram dates a message in whole seconds; these are older than the start
    cards.ask("POST", f"{CARDS}/telegram/activate")
    until(lambda: len(chat.lines()) > before[0])
    assert "while Nerva was offline" in chat.lines()[-1] and len(other.lines()) == before[1]
