"""voice_consent.py — the owner's recorded consent to a voice that can sound like a person (H525).

A voice that is not ``stock`` (``voice_capability.py``) is spoken only while both hold:

* ``voice.persona_voice_consent`` is on: the one switch that stops all of them at once;
* the permission ledger holds the owner's consent for exactly this voice. It is asked for from Console,
  Admin, Support Voice (``POST /api/permissions/voices``), answered on a ``permission.grant`` card like
  every other permission, and lasts until it is revoked. Its key is the digest of :func:`voice_capability.terms`,
  so a new recording, model file or program under the same name needs a new one.

``TTSEngine`` asks :func:`check` before every synthesis, and once more before a command starts. Without a
running hub there is no ledger to read, and the answer is no.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from agents.core.permission_ledger import (
    KIND,
    PERSONA_VOICE,
    PermissionLedger,
    PermissionRequestError,
    terms_key,
    valid_persona_voice_terms,
)

from . import voice_capability
from .voice_capability import Capability

logger = logging.getLogger("jarvis.voice.consent")

SWITCH = ("voice", "persona_voice_consent")
#: Where the owner asks for a consent, as the console names it.
WHERE = "Console, Admin, Support Voice"

#: Why a voice is not spoken, in words for the owner. ``{voice}`` and ``{why}`` come from the voice.
BLOCKED = {
    "switch_off": ("{voice} needs recorded owner consent ({why}), and cloned and persona voices are switched off "
                   "(voice.persona_voice_consent). Turn them on and ask for this voice in " + WHERE + "."),
    "not_recorded": ("{voice} needs recorded owner consent ({why}) and has none. Ask for it in " + WHERE + "."),
    "unusable": ("{voice} is not used: {why}, so there is nothing an owner consent could be recorded for. "
                 "Choose another voice in Settings, Voice."),
    "ledger": ("{voice} needs recorded owner consent ({why}), and the hub cannot read its consent records. "
               "Restart the hub."),
}

#: Why a request files no card.
REFUSALS = {
    "unavailable": "The permission ledger or the task queue is not running; restart the hub.",
    "stock": "That is a stock voice. It needs no consent.",
    "switch_off": ("Cloned and persona voices are switched off. Turn on voice.persona_voice_consent first, "
                   "then ask for this voice."),
    "unusable": "There is nothing to consent to: ",
    "changed": "That voice changed since this page showed it. Read it again, then ask.",
    "too_long": "The name or the place of that voice is too long to show whole on a card.",
    "already_active": "This voice already has your consent.",
    "already_waiting": "A request for this voice is already waiting for your answer.",
    "refused": "The request was refused by the permission rules.",
}


class ConsentRefused(ValueError):
    """A consent that cannot be asked for; ``reason`` is a key of :data:`REFUSALS`."""

    def __init__(self, reason: str, detail: str = "") -> None:
        self.reason = reason if reason in REFUSALS else "refused"
        super().__init__(REFUSALS[self.reason] + detail)


@dataclass(frozen=True)
class Answer:
    allowed: bool
    #: "" when allowed, else a key of :data:`BLOCKED`.
    reason: str = ""
    message: str | None = None


def switch_on() -> bool:
    """The owner's switch for every voice that is not stock; off when it cannot be read."""
    try:
        from agents.core.settings_db import get_value

        return bool(get_value(*SWITCH, False))
    except Exception:
        logger.warning("Could not read voice persona consent; defaulting to off", exc_info=True)
        return False


def _ledger(orch: Any = None) -> PermissionLedger | None:
    if orch is None:
        from agents.core.app_state import get_orch

        orch = get_orch()
    found = getattr(orch, "permission_ledger", None)
    return found if isinstance(found, PermissionLedger) else None


def _no(found: Capability, reason: str) -> Answer:
    return Answer(False, reason, BLOCKED[reason].format(voice=found.asked or "This voice", why=found.why))


def check(found: Capability) -> Answer:
    """Whether *found* may be spoken now. Reads the switch, the voice's file and the ledger each time, so a
    revoked consent ends with the next sentence. Call it off the event loop."""
    if not found.needs_consent:
        return Answer(True)
    if not found.source:            # no engine has it, or its approval is gone: no consent can help
        return _no(found, "unusable")
    if not switch_on():
        return _no(found, "switch_off")
    ledger = _ledger()
    if ledger is None:
        return _no(found, "ledger")
    try:
        terms = voice_capability.terms(found)
        if terms is None:
            return Answer(False, "unusable", f"{found.asked} is not used: its file or its approval cannot be read.")
        key = terms_key(terms)
        allowed = any(grant.key == key for grant in ledger.persona_voices())
    except Exception:
        logger.warning("voice: the consent records could not be read; the voice is not used", exc_info=True)
        return _no(found, "ledger")
    return Answer(True) if allowed else _no(found, "not_recorded")


def configured() -> tuple[str, Capability, Answer]:
    """The voice in Settings, what it is, and whether it may be spoken now. Blocking."""
    from agents.core.settings_db import get_value

    voice = str(get_value("voice", "tts_voice", "auto") or "")
    found = voice_capability.classify(voice)
    return voice, found, check(found)


# ── asking for one, and showing them ─────────────────────────────────────────────────


def title(terms: Mapping[str, str]) -> str:
    """What the card says: the voice, what makes it that voice, and how long the consent lasts."""
    what = "a cloned or persona voice" if terms["capability"] == voice_capability.CLONING else "a voice nobody classified"
    return (f"Let Nerva speak in `{terms['voice']}`, {what}: {terms['source']} (digest {terms['mark'][:16]}). It can "
            "sound like a real person. Until you revoke it; a change to what makes this voice asks again.")


_MAX_TITLE = 380        # `nerva approvals list` shows 400 characters of a title


def waiting(orch: Any) -> list[Any]:
    """The consent cards that are not applied yet, oldest first."""
    return [task for task in orch.autonomy_queue.active_kind_tasks(KIND)
            if isinstance(task.payload, Mapping) and task.payload.get("surface") == PERSONA_VOICE
            and valid_persona_voice_terms(task.payload.get("terms"))]


def prepare(voice: str, key: str | None = None) -> dict[str, str]:
    """The terms a consent for *voice* would have, or :class:`ConsentRefused`. *key* is the digest the owner
    was shown. Reads the voice's file: call it off the event loop."""
    found = voice_capability.classify(voice)
    if not found.needs_consent:
        raise ConsentRefused("stock")
    terms = voice_capability.terms(found)
    if terms is None:
        raise ConsentRefused("unusable", f"{found.why}." if not found.source else f"{found.source} cannot be read.")
    if not valid_persona_voice_terms(terms) or len(title(terms)) > _MAX_TITLE:
        raise ConsentRefused("too_long")
    if key is not None and key != terms_key(terms):
        raise ConsentRefused("changed")
    if not switch_on():
        raise ConsentRefused("switch_off")
    return terms


def request(orch: Any, terms: Mapping[str, str]) -> int:
    """File the card that asks for this consent; its task number. Grants nothing."""
    ledger = _ledger(orch)
    if ledger is None or getattr(orch, "autonomy_queue", None) is None or getattr(orch, "autonomy", None) is None:
        raise ConsentRefused("unavailable")
    key = terms_key(terms)
    if any(grant.key == key for grant in ledger.persona_voices()):
        raise ConsentRefused("already_active")
    if any(task.payload.get("key") == key for task in waiting(orch)):
        raise ConsentRefused("already_waiting")
    try:
        return ledger.request(PERSONA_VOICE, key, "always", "owner", orch.autonomy.govern_enqueue,
                              terms=terms, title=title(terms))
    except PermissionRequestError as exc:
        logger.warning("a voice consent was refused: %s", exc.reason)
        raise ConsentRefused("refused") from None


def _shown(voice: str, orch: Any) -> dict[str, Any]:
    found = voice_capability.classify(voice)
    terms = voice_capability.terms(found) if found.needs_consent else None
    key = terms_key(terms) if terms else None
    answer = check(found)
    card = next((task for task in waiting(orch) if key and task.payload.get("key") == key), None)
    return {"voice": found.voice or voice, "selector": voice, "backend": found.backend, "capability": found.capability,
            "why": found.why, "source": found.source, "key": key, "allowed": answer.allowed, "reason": answer.reason,
            "message": answer.message, "waiting_task": card.id if card is not None else None}


def _known_voices() -> list[str]:
    """The voices this hub could be asked for: the one in Settings, the command voices, every Piper and Kokoro
    file, and the hosted engines the owner set up."""
    from agents.core.env_config import env_str
    from agents.core.settings_db import get_value

    from . import kokoro_local, local_providers, openai_speech

    names = [str(get_value("voice", "tts_voice", "") or "")]
    if local_providers.stored_command("tts").get("argv"):
        names.append("command")
    try:
        names += [row["selector"] for row in local_providers.named_command_status("tts")]
    except Exception:
        logger.warning("voice: the named commands could not be read", exc_info=True)
    names += local_providers.list_piper_voices()
    names += kokoro_local.status(kokoro_local.installed())["voices"]
    names += [voice for name, voice in (("XTTS_SERVER_URL", "xtts"), ("ELEVENLABS_API_KEY", "elevenlabs"),
                                        ("FISH_AUDIO_API_KEY", "fish")) if env_str(name)]
    if openai_speech.server() is not None:
        names.append("openai")
    return list(dict.fromkeys(name for name in names if name.strip()))


def state(orch: Any, also: str = "") -> dict[str, Any]:
    """The switch, every voice this hub knows (and *also*, one the owner typed) with its class and its
    consent, and the history. Blocking."""
    ledger = _ledger(orch)
    if ledger is None or getattr(orch, "autonomy_queue", None) is None:
        raise ConsentRefused("unavailable")
    voices = [_shown(name, orch) for name in dict.fromkeys([*filter(None, [also.strip()]), *_known_voices()])]
    history = [{"id": grant.id, "status": grant.status, **(grant.terms_dict() or {}), "granted_by": grant.granted_by,
                "granted_at": grant.created_at, "task_id": grant.task_id,
                "ended_at": grant.updated_at if grant.status != "active" else None, "ended_by": ended_by}
               for grant, ended_by in ledger.persona_voice_history()]
    return {"switch": switch_on(), "setting": ".".join(SWITCH), "voices": voices, "history": history}


__all__ = ["Answer", "BLOCKED", "ConsentRefused", "REFUSALS", "SWITCH", "check", "configured", "prepare", "request", "state",
           "switch_on", "title", "waiting"]
