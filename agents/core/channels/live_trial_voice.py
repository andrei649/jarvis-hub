"""live_trial_voice.py — a voice note there and back, checked on the running bot (H071).

The owner records one note in the private chat, and the hub handles it like any other: downloaded, turned
into words by the speech engine of this hub, answered by the model in words, and the answer spoken. The step
reads what each part wrote down (:class:`.line.Speech`) and what Telegram confirmed. It passes when the note
was heard, the answer arrived in words and Telegram confirmed the clip of it, as a voice note or, when it
could not be one, as an audio file or a plain file. When nothing was spoken it says why, and whether the words
arrived all the same.

It changes no setting: the chat's own ``/voice`` decides whether a note is answered aloud, so it has to be on.
"""

from __future__ import annotations

import asyncio
from typing import Any

from . import voice_mode
from .inbound_voice import NOTES, REASON_NO_STT, InboundVoiceReader, clock
from .line import Speech
from .live_check import Check, Trial, confirmed, owner
from .live_trial_steps import OWNER_SECONDS, _said
from .spoken_reply import (
    REASON_EMPTY,
    REASON_FAILED,
    REASON_LANGUAGE,
    REASON_NO_TTS,
    REASON_PARTIAL,
    REASON_SEND,
    REASON_TOO_LARGE,
    SpokenReply,
)

#: A model on a slow computer can take minutes for its first answer.
ANSWER_SECONDS = 300.0
_ASK = ("Nerva voice check: record a voice note here now, with one short question, for example what seven times "
        "eight is. The answer has to come in words and then as a voice note.")
_AS = {"sendVoice": "as a voice note", "sendAudio": "as an audio file, because it could not be a voice note",
       "sendDocument": "as a plain file, because it could not be a voice note or an audio file"}
_WHY = {REASON_NO_TTS: "no speech engine here can speak", REASON_FAILED: "the speech engine failed",
        REASON_EMPTY: "it holds nothing to read aloud", REASON_TOO_LARGE: "the clip was too large to send",
        REASON_LANGUAGE: "no speech engine here speaks its language", REASON_SEND: "Telegram did not take the clip",
        REASON_PARTIAL: "only a part of it arrived"}


def _not_ready(chat: str) -> str | None:
    """Why this step cannot run on this hub now. Blocking: it looks for the speech engines."""
    deaf = InboundVoiceReader().refusal()
    if deaf is not None:
        return (f"This hub cannot listen to a voice note: {NOTES.get(deaf.reason, NOTES[REASON_NO_STT])}. "
                "docs/VOICE.md says how to set one up.")
    if SpokenReply().refusal() is not None:
        return "This hub cannot speak: no speech engine is set up. docs/VOICE.md says how."
    if voice_mode.default_store().get("telegram", chat) == voice_mode.OFF:
        return "Your private chat is answered in words only. Send /voice voice to the bot, then run this check again."
    return None


async def voice(trial: Trial) -> list[Check] | str:
    who = owner(trial.orch)
    if isinstance(who, str):
        return who
    if (why := await asyncio.to_thread(_not_ready, who.chat)) is not None:
        return why
    chat, watch = int(who.chat), trial.watch
    first = len(watch.speech)
    asked = await _said(trial, who.chat, _ASK)
    if len(confirmed(asked)) != 1:
        return [Check(False, "The message that asks for a voice note did not arrive.", {"requests": len(asked)})]

    def event(kind: str, after: int = 0) -> Speech | None:
        return next((row for row in watch.speech[first:] if row.kind == kind and row.chat == chat and row.after >= after
                     and (kind != "heard" or row.sender == chat)), None)

    heard = await trial.until(lambda: event("heard"), OWNER_SECONDS)
    if heard is None:
        return [Check(False, f"No voice note of yours arrived within {OWNER_SECONDS:.0f} seconds.", {})]
    facts = {name: heard.facts[name] for name in ("seconds", "chars", "sha256")}
    if not heard.facts["ok"]:
        return [Check(False, "Your voice note arrived and was not understood: "
                             f"{NOTES.get(heard.facts['reason'], 'it could not be read')}.", facts)]
    length = f" of {clock(facts['seconds'])}" if facts["seconds"] else ""
    checks = [Check(True, f"Your voice note{length} arrived and was turned into {facts['chars']} characters of text.", facts)]
    spoken = await trial.until(lambda: event("spoken", heard.after), ANSWER_SECONDS)
    answered = event("answered", heard.after)
    calls = [call for call in confirmed(watch.calls[heard.after:]) if call.chat == who.chat]
    checks.append(Check(answered is not None, "The answer arrived in words." if answered else "No answer in words arrived.",
                        {"message_ids": sorted({call.message_id for call in calls if call.method == "sendMessage"})}))
    return [*checks, _aloud(spoken, calls)]


def _aloud(spoken: Speech | None, answers: list[Any]) -> Check:
    if spoken is None:
        return Check(False, f"The answer was not spoken within {ANSWER_SECONDS:.0f} seconds.", {})
    facts = {name: spoken.facts[name] for name in ("backend", "bytes", "sha256", "reason")}
    clip = next((call for call in answers if call.method in _AS and call.sha256 is not None), None)
    if not spoken.facts["ok"] or clip is None:
        why = _WHY.get(spoken.facts["reason"], "the reason is in the hub's log")
        return Check(False, f"The answer was not spoken: {why}. Its words stand.", facts)
    # The digest is of the file Telegram got: ffmpeg may have converted the clip on the way.
    return Check(True, f"The answer was spoken by {facts['backend']} and arrived {_AS[clip.method]}.",
                 {**facts, "method": clip.method, "message_id": clip.message_id, "sha256": clip.sha256})


__all__ = ["ANSWER_SECONDS", "voice"]
