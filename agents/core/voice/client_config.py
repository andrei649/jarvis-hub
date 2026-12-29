"""client_config.py — what every voice client reads from the hub, so that all of them do the same (H532).

A voice conversation has several clients: the page in a browser or in the desktop window, the wall screen,
and the hub's own microphone. The words that end it, the tones, the talk key and the pause that ends a
sentence are the owner's settings; :func:`read` gives them checked and in one spelling. The hub's pipeline
calls it, a page asks ``GET /api/voice/config``.

A stop phrase counts only when it is all that was said (:func:`is_stop_phrase`), and it can only end
something: it never becomes a message and starts no turn.

``frontend/src/shortcuts.ts`` and ``frontend/src/voice-controls.ts`` are the pages' half of these rules; both
sides are held to ``frontend/src/test/voice-control-cases.json``.
"""
from __future__ import annotations

import logging
import re
import unicodedata
from typing import Any

logger = logging.getLogger("jarvis.voice.client_config")

TALK_KEY = "mod+shift+m"
STOP_PHRASES = ("stop", "gata", "oprește-te", "stop listening")
MAX_PHRASES = 20
MAX_PHRASE_LEN = 60
#: The pause that ends a sentence, when ``voice.silence_ms`` is 0: in a page, and at the hub's microphone.
PAGE_SILENCE_MS = 1100
HUB_SILENCE_MS = 1500
SILENCE_RANGE_MS = (500, 5000)
#: How loud (0 to 1, root mean square) somebody speaks into a page's microphone, the longest sentence, and
#: how long a page waits for one to begin.
SPEECH_LEVEL = 0.025
MAX_UTTERANCE_MS = 15_000
WAIT_SPEECH_MS = 7_000

_MODIFIERS = {"mod": "mod", "ctrl": "mod", "cmd": "mod", "meta": "mod", "alt": "alt", "shift": "shift"}
#: The keys with a name that a browser sends (``KeyboardEvent.key``, in small letters). Escape is not one: it
#: throws a recording away.
_NAMED_KEYS = frozenset({"space", "enter", "tab", "backspace", "delete", "insert", "home", "end", "pageup", "pagedown",
                         "arrowup", "arrowdown", "arrowleft", "arrowright", "contextmenu", "pause", "scrolllock",
                         *(f"f{n}" for n in range(1, 25))})


def fold(text: Any) -> str:
    """The words of *text* alone: small letters, no accents, no punctuation, one space between two."""
    if not isinstance(text, str):
        return ""
    plain = "".join(ch for ch in unicodedata.normalize("NFKD", text) if not unicodedata.category(ch).startswith("M"))
    return " ".join("".join(ch if ch.isalnum() else " " for ch in plain.lower()).split())


def is_stop_phrase(text: Any, phrases: Any = None) -> bool:
    """Whether *text* is one of the owner's stop phrases and nothing else. ``stop the backup`` is not."""
    said = fold(text)
    # What an engine says of itself ("[silence]") is not speech.
    if not said or (isinstance(text, str) and text.strip().startswith("[")):
        return False
    return said in {fold(phrase) for phrase in (stop_phrases() if phrases is None else phrases)}


def normal_key(raw: Any) -> str | None:
    """A key as ``shortcuts.ts`` spells it (``Ctrl+Shift+Space`` is ``mod+shift+space``), "" for no key, None for one
    that no keyboard sends."""
    if not isinstance(raw, str) or len(raw) > 40:
        return None
    text = raw.lower()
    if not text.strip() and " " not in text:
        return ""
    head, plus, key = (text[:-2], "+", "+") if text.endswith("++") else ("", "", "+") if text == "+" else text.rpartition("+")
    key = "space" if key and not key.strip() else key.strip()
    parts = [part.strip() for part in head.split("+")] if plus else []
    if any(part not in _MODIFIERS for part in parts) or not (key in _NAMED_KEYS or (len(key) == 1 and key.isprintable())):
        return None
    held = {_MODIFIERS[part] for part in parts}
    # A shifted sign carries its shift in itself ("?"), so shift with one is never sent.
    if "shift" in held and len(key) == 1 and not re.fullmatch("[a-z]", key):
        return None
    return "+".join([*(mod for mod in ("mod", "alt", "shift") if mod in held), key])


def setting_problem(key: str, value: Any) -> str | None:
    """Why *value* cannot be the setting ``voice.<key>``, or None. Its kind has been checked."""
    if key == "talk_key" and normal_key(value) is None:
        return ("talk_key: a key such as mod+shift+m, mod+shift+l or f8 (mod is Ctrl, on a Mac also Cmd), or empty for none. "
                "Escape is taken: it throws a recording away")
    if key == "stop_phrases":
        if len(value) > MAX_PHRASES:
            return f"stop_phrases: at most {MAX_PHRASES} phrases"
        for phrase in value:
            if not isinstance(phrase, str) or len(phrase) > MAX_PHRASE_LEN or not fold(phrase):
                return f"stop_phrases: each phrase has a letter or a digit, and at most {MAX_PHRASE_LEN} characters"
    if key == "silence_ms" and value != 0 and not SILENCE_RANGE_MS[0] <= value <= SILENCE_RANGE_MS[1]:
        return f"silence_ms: 0 for the usual pause, or {SILENCE_RANGE_MS[0]} to {SILENCE_RANGE_MS[1]} milliseconds"
    return None


def _setting(key: str, default: Any) -> Any:
    try:
        from agents.core import settings_db

        return settings_db.get_value("voice", key, default)
    except Exception as exc:  # noqa: BLE001 — a conversation goes on with the shipped values
        logger.warning("voice: the setting %s cannot be read (%s)", key, type(exc).__name__)
        return default


def talk_key() -> str:
    found = normal_key(_setting("talk_key", TALK_KEY))
    return TALK_KEY if found is None else found


def stop_phrases() -> list[str]:
    """The owner's phrases, each once; none at all when the owner emptied the list."""
    value = _setting("stop_phrases", list(STOP_PHRASES))
    if not isinstance(value, list) or setting_problem("stop_phrases", value):
        return list(STOP_PHRASES)
    once: dict[str, str] = {}
    for phrase in value:
        once.setdefault(fold(phrase), phrase.strip())
    return list(once.values())


def cues() -> bool:
    return _setting("cues", True) is not False


def silence_ms(usual: int) -> int:
    value = _setting("silence_ms", 0)
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value == 0 or setting_problem("silence_ms", value):
        return usual
    return int(value)


def wake_words() -> list[str]:
    """``general.wake_words``, for a page whose browser listens for them itself."""
    try:
        from agents.core import settings_db

        value = settings_db.get_value("general", "wake_words", ["jarvis", "hub"])
    except Exception as exc:  # noqa: BLE001 — as for the settings of this category
        logger.warning("voice: the wake words cannot be read (%s)", type(exc).__name__)
        value = []
    return [word.strip() for word in value if isinstance(word, str) and fold(word)] if isinstance(value, list) else []


def read() -> dict[str, Any]:
    """What a page is told (``GET /api/voice/config``)."""
    return {"talk_key": talk_key(), "cues": cues(), "stop_phrases": stop_phrases(), "silence_ms": silence_ms(PAGE_SILENCE_MS),
            "speech_level": SPEECH_LEVEL, "max_utterance_ms": MAX_UTTERANCE_MS, "wait_speech_ms": WAIT_SPEECH_MS,
            "wake_words": wake_words()}


__all__ = ["HUB_SILENCE_MS", "PAGE_SILENCE_MS", "cues", "fold", "is_stop_phrase", "normal_key", "read", "setting_problem",
           "silence_ms", "stop_phrases", "talk_key"]
