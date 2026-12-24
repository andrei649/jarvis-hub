"""The bounded owner settings for inbound media: bytes (H070) and the length of a voice note (H109)."""

from __future__ import annotations

DEFAULT_BYTES = 8 * 1024 * 1024
MAX_BYTES = 20 * 1024 * 1024
CATEGORY = "channels"
KEY = "max_inbound_media_bytes"


def configuration_problem(value) -> str | None:
    """Why an owner setting write is invalid; zero never disables the safety cap."""
    if type(value) is not int or not 1 <= value <= MAX_BYTES:
        return f"{KEY}: expected a whole number of bytes between 1 and {MAX_BYTES}"
    return None


#: H109: how long a voice note may play. Transcribing holds the chat's turn, so an hour of
#: speech is refused with its length instead of being started.
VOICE_KEY = "max_inbound_voice_seconds"
DEFAULT_VOICE_SECONDS = 1800
MAX_VOICE_SECONDS = 4 * 3600


def voice_configuration_problem(value) -> str | None:
    if type(value) is not int or not 1 <= value <= MAX_VOICE_SECONDS:
        return f"{VOICE_KEY}: expected a whole number of seconds between 1 and {MAX_VOICE_SECONDS}"
    return None


def current_max_voice_seconds() -> int:
    """The owner's limit now; the shipped one when the stored value cannot be used."""
    from agents.core import settings_db

    try:
        value = settings_db.get_value(CATEGORY, VOICE_KEY, DEFAULT_VOICE_SECONDS)
    except Exception:
        return DEFAULT_VOICE_SECONDS
    return value if voice_configuration_problem(value) is None else DEFAULT_VOICE_SECONDS


def current_max_bytes() -> int:
    """Live effective cap, falling back to the bounded 8 MiB default on bad storage."""
    from agents.core import settings_db

    try:
        value = settings_db.get_value(CATEGORY, KEY, DEFAULT_BYTES)
    except Exception:
        return DEFAULT_BYTES
    return value if configuration_problem(value) is None else DEFAULT_BYTES
