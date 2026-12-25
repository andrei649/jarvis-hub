"""live_trial_steps.py — the chat and the connection, checked on the running bot (H083, H092).

``rich``
    Formatting, a long text, a reply that grows in place and a button. Each is judged by the message
    Telegram says it stored: its words, the marks it made of them (``entities``) and its button.
``menu``
    ``setMyCommands``, and then the menu Telegram holds, for everybody and for the owner's chat.
``reconnect``
    The line to Telegram is cut (:mod:`.line`): the open poll is dropped and nothing leaves. It
    passes when the channel said so, waited longer after each failure and never asked earlier than it
    said, was healthy again by itself after the cut, and a press of the owner's then arrived once.
``pause``
    The same loss, and the owner's ``/platform pause`` and ``resume`` on it: a paused bot asks nothing,
    a resumed one is connected.
``topics``
    A message in a topic of a group, and the hub's own answer to a command the owner sends there.

A press or a command of the owner's is waited for two minutes. Without it the step fails and says so.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any

from ..platform_commands import platform_command
from . import outbound, turn_answers
from .live_check import Check, Trial, confirmed, owner, unsure
from .reconnect import HEALTHY_AFTER, JITTER, LADDER, STATE_HEALTHY, STATE_RETRYING
from .telegram import TELEGRAM_MAX_MESSAGE_LENGTH, WireCall

#: How long the owner has for a press or a command.
OWNER_SECONDS = 120.0
#: The line is cut until this many polls failed, and for this long at most.
LOSSES = 4
CUT_SECONDS = 80.0
#: Past the wait it announced, how long the hub may take to ask again and be answered.
SLACK_SECONDS = 20.0
#: How long a paused bot is watched for a request it should not make.
QUIET_SECONDS = 4.0

MARKED = """**Nerva formatting check**

This line has **bold words**, *slanted words*, `a < b & c` and [a link](https://telegram.org/).

```
if a < b:
    print("code & more")
```

- first point
  - a point inside it

These marks have no partner and stay: 3 * 4 = 12 and **unclosed"""
#: What Telegram must have made of the marks: the kind and the words under it.
MARKS = (("bold", "Nerva formatting check"), ("bold", "bold words"), ("italic", "slanted words"), ("code", "a < b & c"),
         ("text_link", "a link"), ("pre", 'if a < b:\n    print("code & more")'))
#: What must stand there as written.
WORDS = ("- first point\n  - a point inside it", "stay: 3 * 4 = 12 and **unclosed")
LONG_LINES = 80


def _under(text: str, entity: dict) -> str:
    """The words an entity covers; Telegram counts in UTF-16 units."""
    start = int(entity.get("offset") or 0) * 2
    raw = text.encode("utf-16-le")[start:start + int(entity.get("length") or 0) * 2]
    return raw.decode("utf-16-le", "replace").strip()


def _marks(message: dict) -> set[tuple[str, str]]:
    text = str(message.get("text") or "")
    return {(str(entity.get("type")), _under(text, entity)) for entity in message.get("entities") or []
            if isinstance(entity, dict)}


def _named(calls: list[WireCall], chat: str) -> bool:
    return {call.chat for call in calls} | {call.answered_chat for call in confirmed(calls)} == {chat}


def _press(call: WireCall) -> str | None:
    """The data of the one button Telegram stored under a message."""
    rows = ((call.stored or {}).get("reply_markup") or {}).get("inline_keyboard")
    try:
        return rows[0][0]["callback_data"]
    except (IndexError, KeyError, TypeError):
        return None


async def _ask(trial: Trial, chat: str, text: str, label: str, name: str) -> list[Check]:
    """Send *text* with one button to the owner, and wait until it is pressed."""
    data, before = f"trial:{trial.run}:{name}", len(trial.log)
    await trial.adapter.send_card(int(chat), {"text": text, "reply_markup": {
        "inline_keyboard": [[{"text": label, "callback_data": data}]]}})
    calls = trial.log[before:]
    arrived = confirmed(calls)
    facts: dict[str, Any] = {"message_ids": [call.message_id for call in arrived]}
    if len(arrived) != 1 or unsure(calls) or not _named(calls, chat) or _press(arrived[0]) != data:
        return [Check(False, "The message with a button did not arrive as it was sent.", facts)]
    checks = [Check(True, "A message with a button arrived, and Telegram stored the button.", facts)]
    pressed = await trial.until(lambda: [up for up in trial.watch.updates if up.button == data], OWNER_SECONDS)
    if not pressed:
        return [*checks, Check(False, f"The button was not pressed within {OWNER_SECONDS:.0f} seconds, so nothing shows "
                                      "that what you do in the chat arrives.", {"presses": 0})]
    await trial.adapter._edit_message(int(chat), arrived[0].message_id, "Your press arrived. Thank you.",
                                      plain="Your press arrived. Thank you.")
    mine = [up for up in pressed if str(up.sender) == chat]
    return [*checks, Check(bool(mine), "Your press of the button arrived." if mine else
                           "The button was pressed by somebody else.", {"presses": len(pressed)})]


# ── rich chat ────────────────────────────────────────────────────────────────


async def rich(trial: Trial) -> list[Check] | str:
    who = owner(trial.orch)
    if isinstance(who, str):
        return who
    checks = [await _formatted(trial, who.chat), await _long(trial, who.chat), await _growing(trial, who.chat)]
    pressed = await _ask(trial, who.chat, "Nerva formatting check: press the button below.", "I see it", "button")
    return checks + pressed


async def _said(trial: Trial, chat: str, text: str, **where: Any) -> list[WireCall]:
    """Send *text* as a reply goes out. It is not kept in the inbox: a check is no part of a conversation."""
    before = len(trial.log)
    with turn_answers.keeping("telegram", int(chat), lambda _text, _confirmed: None):
        await trial.orch.channel_manager.send("telegram", text, chat_id=int(chat), voice=False, **where)
    return trial.log[before:]


async def _formatted(trial: Trial, chat: str) -> Check:
    calls = await _said(trial, chat, MARKED)
    arrived = confirmed(calls)
    facts: dict[str, Any] = {"requests": len(calls), "message_ids": [call.message_id for call in arrived]}
    if not arrived or not _named(calls, chat):
        return Check(False, "The formatted message did not arrive in your chat.", facts)
    if any(call.status == 400 for call in calls):
        return Check(False, "Telegram refused the formatting, and the message went out as plain words.", facts)
    if len(arrived) != 1:
        return Check(False, f"The formatted message arrived {len(arrived)} times.", facts)
    stored = arrived[0].stored or {}
    lost = sorted({kind for kind, words in MARKS if (kind, words) not in _marks(stored)})
    facts["marks"] = sorted({kind for kind, _words in _marks(stored)})
    if lost:
        return Check(False, f"Telegram did not store this formatting: {', '.join(lost)}.", {**facts, "lost": lost})
    if not all(words in str(stored.get("text") or "") for words in WORDS):
        return Check(False, "A part of the formatted message is missing or changed.", facts)
    return Check(True, "Bold, slanted, code, a code block and a link arrived as formatting, and marks without a "
                       "partner arrived as written.", facts)


async def _long(trial: Trial, chat: str) -> Check:
    lines = [f"Line {number:02d} of {LONG_LINES}: a long answer arrives whole and in order."
             for number in range(1, LONG_LINES + 1)]
    calls = await _said(trial, chat, "\n".join(lines))
    arrived = confirmed(calls)
    texts = [str((call.stored or {}).get("text") or "") for call in arrived]
    facts = {"characters": sum(map(len, lines)) + len(lines) - 1, "parts": len(arrived),
             "message_ids": [call.message_id for call in arrived]}
    if unsure(calls) or not _named(calls, chat):
        return Check(False, "Telegram did not confirm every part of the long text.", facts)
    got = [line for text in texts for line in text.split("\n") if line.strip()]
    in_order = facts["message_ids"] == sorted(facts["message_ids"])
    if len(arrived) < 2 or got != lines or not in_order or max(map(len, texts)) > TELEGRAM_MAX_MESSAGE_LENGTH:
        return Check(False, f"The long text did not arrive whole and in order: {len(got)} of {LONG_LINES} lines.", facts)
    return Check(True, f"A text of {facts['characters']} characters arrived whole and in order, in {len(arrived)} messages.",
                 facts)


async def _growing(trial: Trial, chat: str) -> Check:
    before, final = len(trial.log), "Nerva formatting check: this answer **grew in place** and is complete now."
    draft = trial.adapter.begin_stream(chat_id=int(chat))
    with turn_answers.keeping("telegram", int(chat), lambda _text, _confirmed: None):
        # Two parts with a full wait between them, as a model that writes slowly gives them.
        for part in ("Nerva formatting check: this answer ", "**grew in place** and "):
            await draft.push(part)
            await asyncio.sleep(draft.interval * 1.05)
        await draft.finish(final)
    calls = [call for call in trial.log[before:] if call.method in ("sendMessage", "editMessageText")]
    arrived = confirmed(calls)
    numbers = {call.message_id for call in arrived}
    facts = {"edits": sum(call.method == "editMessageText" for call in arrived), "message_ids": sorted(numbers)}
    if len(arrived) < 3 or len(numbers) != 1 or arrived[0].method != "sendMessage" or not _named(calls, chat):
        return Check(False, "The answer that is written in place did not stay one message that is edited.", facts)
    stored = arrived[-1].stored or {}
    whole = stored.get("text") == final.replace("**", "") and ("bold", "grew in place") in _marks(stored)
    return Check(whole, "An answer grew in place: one message, edited until it was complete." if whole else
                 "The answer that is written in place did not end as its whole text.", facts)


# ── the command menu ─────────────────────────────────────────────────────────


def _rows(menu: Any) -> list[tuple[str, str]]:
    return [(str(row.get("command")), str(row.get("description")).strip()) for row in menu or []]


async def menu(trial: Trial) -> list[Check] | str:
    adapter = trial.adapter
    if not callable(adapter.command_menu):
        return "This hub publishes no command menu."
    taken = await adapter.publish_command_menu()
    everyone, for_owner = adapter.command_menu()
    checks = [Check(taken, "Telegram took the command menu." if taken else "Telegram did not take the command menu.", {})]
    checks.append(await _held(adapter, None, _rows(everyone), "for everybody"))
    if for_owner:
        checks.append(await _held(adapter, for_owner[0], _rows(for_owner[1]), "for your own chat"))
    else:
        checks.append(Check(False, "No private owner chat is configured, so the owner's own menu was not published.", {}))
    return checks


async def _held(adapter: Any, chat: int | None, wanted: list[tuple[str, str]], whose: str) -> Check:
    stored = await adapter.stored_command_menu(chat)
    if stored is None:
        return Check(False, f"Telegram did not answer which menu it holds {whose}.", {"published": len(wanted)})
    held = _rows(stored)
    facts = {"published": len(wanted), "held": len(held), "missing": len(set(wanted) - set(held)),
             "unknown": len(set(held) - set(wanted))}
    same = held == wanted and bool(wanted)
    return Check(same, f"The menu Telegram holds {whose} is the one Nerva published ({len(held)} commands)." if same else
                 f"The menu Telegram holds {whose} is not the one Nerva published.", facts)


# ── the connection ───────────────────────────────────────────────────────────


_BUSY = "Nerva is answering somebody in Telegram now, and this step would cut that answer. Run it again later."


async def _busy(trial: Trial) -> bool:
    """A turn runs in some chat, and goes on running (a press that was just answered does not)."""
    return not await trial.until(lambda: not (trial.adapter.lane_usage() or {}).get("lanes"), SLACK_SECONDS)


def _connected(trial: Trial, *, after: float | None = None) -> bool:
    """Healthy, by the row ``GET /status`` shows, and with a poll answered since *after*."""
    health = trial.adapter.health_snapshot()
    return (health["state"] == STATE_HEALTHY and health["failures"] == 0 and not trial.adapter._catching_up
            and (after is None or any(at >= after for at, _tls in trial.watch.polls)))


def _on_ladder(waits: list[float]) -> bool:
    """Whether *waits* are the first steps of the reconnect ladder, in order."""
    return all(rung * (1 - JITTER) <= wait <= rung * (1 + JITTER) for rung, wait in zip(LADDER, waits, strict=False))


async def reconnect(trial: Trial) -> list[Check] | str:
    who, watch, line = owner(trial.orch), trial.watch, trial.adapter.line
    if isinstance(who, str):
        return who
    if await _busy(trial):
        return _BUSY
    if not await trial.until(lambda: _connected(trial), SLACK_SECONDS):
        return [Check(False, "The bot is not connected now, so there is no connection to lose.", {})]
    if not await trial.until(lambda: trial.adapter._ladder().settled, HEALTHY_AFTER + SLACK_SECONDS):
        return [Check(False, "The connection was lost by itself a moment ago. Run this step again in a minute.", {})]
    since, states = trial.now(), []
    first, asked = len(watch.losses), len(watch.tries)
    line.cut(CUT_SECONDS)
    try:
        await trial.until(lambda: states.append(trial.adapter.health_snapshot())
                          or len(watch.losses) - first >= LOSSES, CUT_SECONDS)
    finally:
        line.heal()
    healed = trial.now()
    losses, during = watch.losses[first:][:len(LADDER)], trial.adapter.health_snapshot()
    waits = [round(loss.wait, 1) for loss in losses]
    through = sum(since < at <= healed for at, _tls in watch.polls)
    shown = any(row["state"] == STATE_RETRYING and row["error"] for row in [*states, during])
    cut = len(losses) >= LOSSES and not through and shown
    checks = [Check(cut, f"The line to Telegram was cut for {healed - since:.0f} seconds. Nothing came through, and "
                         "the channel's state said that it was retrying." if cut else
                    "The cut line was not seen as a lost connection.",
                    {"losses": len(losses), "kinds": sorted({loss.kind for loss in losses}), "answers": through,
                     "state": during["state"], "error": during["error"]})]
    if not cut:
        return checks
    back = await trial.until(lambda: _connected(trial, after=healed), losses[-1].wait + SLACK_SECONDS)
    # When it really asked: the try that follows each loss, beside the wait that was announced for it.
    tries = watch.tries[asked:]
    gaps = [round(next((at for at in tries if at >= loss.at), loss.at) - loss.at, 1) for loss in losses]
    patient = _on_ladder([loss.wait for loss in losses]) and all(
        wait * 0.95 - 0.1 <= gap <= wait + SLACK_SECONDS for wait, gap in zip(waits, gaps, strict=True))
    checks.append(Check(patient, "It waited longer after each failure, and never asked earlier than it said." if patient else
                        "It did not wait as the reconnect steps say.", {"announced_s": waits, "waited_s": gaps}))
    checks.append(Check(bool(back), "It was connected again by itself." if back else "It did not connect again in time.",
                        {"offline_s": round(trial.now() - since, 1), "state": trial.adapter.health_snapshot()["state"]}))
    if not back:
        return checks
    pressed = await _ask(
        trial, who.chat, "Nerva connection check: the line was cut and is back. Press the button, so that this "
                         "direction is checked too.", "It works", "back")
    taken = [up.update_id for up in watch.updates]
    once = len(taken) == len(set(taken))
    return [*checks, *pressed, Check(once, "Nothing you sent was taken twice." if once else
                                     "Something you sent was taken twice.", {"updates": len(taken)})]


async def _platform(trial: Trial, who: Any, args: str) -> str | None:
    """Run the owner's ``/platform`` command; the pause state of the bot after it."""
    await platform_command(SimpleNamespace(orch=trial.orch, principal=who, args=args))
    return (await trial.orch.channel_manager.platform_snapshot())["telegram"]["pause_state"]


async def pause(trial: Trial) -> list[Check] | str:
    who, watch, line = owner(trial.orch), trial.watch, trial.adapter.line
    if isinstance(who, str):
        return who
    if await _busy(trial):
        return _BUSY
    if not await trial.until(lambda: _connected(trial), SLACK_SECONDS):
        return [Check(False, "The bot is not connected now, so there is nothing to pause.", {})]
    line.cut(CUT_SECONDS)
    state = None
    try:
        await trial.until(lambda: trial.adapter.health_snapshot()["state"] == STATE_RETRYING, SLACK_SECONDS)
        state = await _platform(trial, who, "pause telegram")
        line.heal()
        asked = len(watch.tries)
        if state == "paused":       # the line is whole again: only the pause keeps the bot from asking
            await trial.until(lambda: len(watch.tries) > asked, QUIET_SECONDS)
        quiet = state == "paused" and len(watch.tries) == asked
        checks = [Check(quiet, "/platform pause stopped the failing bot: it asked Telegram nothing until it was resumed."
                        if quiet else "/platform pause did not stop the failing bot.", {"pause": state})]
    finally:
        line.heal()
        after, was = trial.now(), state
        for _ in range(3):          # whatever happened above, the bot is not left paused
            if state is None:
                break
            state = await _platform(trial, who, "resume telegram")
    if was is None:
        return checks
    back = state is None and await trial.until(lambda: _connected(trial, after=after), LADDER[-1] + SLACK_SECONDS)
    checks.append(Check(bool(back), "/platform resume connected it again." if back else
                        "/platform resume did not connect it. Press connect now in Channels, or run nerva channels "
                        "activate telegram.", {"pause": state, "state": trial.adapter.health_snapshot()["state"]}))
    if back:
        calls = await _said(trial, who.chat, "Nerva connection check: the bot was paused, and works again.")
        sent = len(confirmed(calls)) == 1 and not unsure(calls) and _named(calls, who.chat)
        checks.append(Check(sent, "A message sent after the resume arrived." if sent else
                            "A message sent after the resume was not confirmed.",
                            {"message_ids": [call.message_id for call in confirmed(calls)]}))
    return checks


# ── topics ───────────────────────────────────────────────────────────────────


async def topics(trial: Trial) -> list[Check] | str:
    who, watch, adapter = owner(trial.orch), trial.watch, trial.adapter
    if trial.topic_chat is None:
        return "This step needs a group with topics. Name it: --topic-chat <the group's number>."
    if isinstance(who, str):
        return who
    chat, topic = str(trial.topic_chat), trial.topic_id
    checks: list[Check] = []
    if topic is None:
        topic, why = await adapter.open_topic(trial.topic_chat, "Nerva delivery check")
        if topic is None:
            return [Check(False, f"Telegram opened no topic in that group ({why}). Switch topics on in the group and let "
                                 "the bot manage them, or name a topic with --topic-id.", {})]
        checks.append(Check(True, "A topic for this check was opened. You can delete it afterwards.", {}))
    name = f"@{adapter._bot_username}" if adapter._bot_username else ""
    sent = await _said(trial, chat, f"Nerva topic check: send /status{name} here, in this topic. The answer must come "
                                    "here too.", message_thread_id=topic)
    arrived = confirmed(sent)
    there = len(arrived) == 1 and not unsure(sent) and _named(sent, chat) and arrived[0].answered_topic == topic
    checks.append(Check(there, "A message to the topic arrived in that topic." if there else
                        "The message to the topic did not arrive in that topic.",
                        {"chat": outbound.ending(chat), "message_ids": [call.message_id for call in arrived]}))
    if not there:
        return checks
    mark = len(watch.calls)

    def asked() -> bool:
        return any(up.command and up.chat == trial.topic_chat and up.topic == topic and str(up.sender) == who.chat
                   for up in watch.updates)

    def answers() -> list[WireCall]:
        return [call for call in confirmed(watch.calls[mark:]) if call.chat == chat and call.method == "sendMessage"]

    if not await trial.until(asked, OWNER_SECONDS):
        return [*checks, Check(False, f"No command of yours arrived from that topic within {OWNER_SECONDS:.0f} seconds.", {})]
    in_topic = await trial.until(lambda: [call for call in answers() if call.answered_topic == topic], SLACK_SECONDS * 2)
    if in_topic:
        return [*checks, Check(True, "Your command was answered in the topic it came from.",
                               {"message_ids": [call.message_id for call in in_topic]})]
    return [*checks, Check(False, "Your command was answered outside the topic it came from." if answers() else
                           "Your command arrived and was not answered. In a group Nerva answers only where "
                           "TELEGRAM_ALLOWED_CHAT_IDS lets it.", {})]


__all__ = ["LOSSES", "MARKED", "OWNER_SECONDS", "menu", "pause", "reconnect", "rich", "topics"]
