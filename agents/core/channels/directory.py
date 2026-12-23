"""H062 — the owner's names for channel destinations.

``channels.directory`` maps a name to one chat (and topic) of a channel. ``home`` is where
Nerva's own messages to Telegram go: the brief, scheduled jobs, webhook notices and direct
sends. Any other name is addressed as ``#name`` in a send or a job's delivery list.

Two rules hold everywhere a name is read:

* names are declared by the owner, in Settings or with ``/sethome`` and ``/channels`` in the
  chat itself. A chat's title is written by its members, so it is never read as a name;
* an entry that cannot be read is refused by name. It never falls back to another chat.

Approval cards and owner prompts do not come through here: they stay in the owner chat.
"""

from __future__ import annotations

import logging
import re
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

logger = logging.getLogger("jarvis.channels.directory")

CATEGORY, KEY = "channels", "directory"
SETTING = f"{CATEGORY}.{KEY}"
HOME = "home"
MAX_NAMES = 64
_NAME = re.compile(r"[a-z0-9][a-z0-9_-]{0,30}")
#: A name can never be a channel's own id: ``telegram`` must keep meaning the channel.
RESERVED = frozenset({"telegram", "web", "voice", "email", "log", "none", "all"})
#: Telegram ids fit in 52 bits; the bound keeps an entry from holding an arbitrary integer.
_MAX_ID = 1 << 52
_ENTRY_KEYS = {"channel", "chat_id", "thread_id"}
NAME_RULE = "a name is 1 to 31 letters, digits, - or _, and not a channel's own id"


class DirectoryError(ValueError):
    """A name that does not resolve; the message is the owner's diagnosis."""


@dataclass(frozen=True)
class Destination:
    """One chat, and the topic in it when it has topics."""

    channel: str
    chat_id: int
    thread_id: int | None = None

    @property
    def kwargs(self) -> dict[str, int]:
        """What the channel's ``send`` takes."""
        topic = {} if self.thread_id is None else {"message_thread_id": self.thread_id}
        return {"chat_id": self.chat_id, **topic}

    @property
    def address(self) -> str:
        """``<chat>`` or ``<chat>:topic:<n>`` — also the conversation's thread id."""
        return str(self.chat_id) if self.thread_id is None else f"{self.chat_id}:topic:{self.thread_id}"

    def entry(self) -> dict[str, Any]:
        topic = {} if self.thread_id is None else {"thread_id": self.thread_id}
        return {"channel": self.channel, "chat_id": self.chat_id, **topic}


def parse_address(address: str) -> dict[str, int]:
    """The send kwargs :attr:`Destination.address` stands for; ``ValueError`` when malformed."""
    match = re.fullmatch(r"(-?[0-9]{1,20})(?::topic:([1-9][0-9]{0,15}))?", str(address or "").strip())
    if match is None or int(match.group(1)) == 0:
        raise ValueError("not a chat address")
    topic = {} if match.group(2) is None else {"message_thread_id": int(match.group(2))}
    return {"chat_id": int(match.group(1)), **topic}


def normalize_name(value: Any) -> str | None:
    """*value* as a directory key (one leading ``#`` and the case do not matter), or None."""
    text = str(value or "").strip().removeprefix("#").lower()
    return text if _NAME.fullmatch(text) and text not in RESERVED else None


def _destination(entry: Any) -> Destination | None:
    if not isinstance(entry, dict) or set(entry) - _ENTRY_KEYS or entry.get("channel") != "telegram":
        return None
    chat, topic = entry.get("chat_id"), entry.get("thread_id")
    if type(chat) is not int or not 0 < abs(chat) < _MAX_ID:
        return None
    if topic is not None and (type(topic) is not int or not 0 < topic < _MAX_ID):
        return None
    return Destination("telegram", chat, topic)


def configuration_problem(value: Any) -> str | None:
    """Why *value* cannot be stored as the directory, or None when it can."""
    if not isinstance(value, dict):
        return f"{KEY}: must be an object of name to destination"
    if len(value) > MAX_NAMES:
        return f"{KEY}: at most {MAX_NAMES} names"
    for name, entry in value.items():
        if normalize_name(name) != name:
            return f"{KEY}: {str(name)[:40]!r} is not a usable name ({NAME_RULE})"
        if _destination(entry) is None:
            return (f"{KEY}: {name} needs channel \"telegram\", a whole-number chat_id "
                    "and optionally a thread_id for a topic")
    return None


def _stored(get_setting: Callable[..., Any] | None) -> dict:
    value = get_setting(SETTING, {}) if callable(get_setting) else {}
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise DirectoryError(f"{SETTING} is not valid; repair it in Settings")
    return value


def names(get_setting: Callable[..., Any] | None) -> list[str]:
    """Every declared name, sorted; [] when the setting cannot be read."""
    try:
        return sorted(name for name in _stored(get_setting) if normalize_name(name) == name)
    except DirectoryError:
        return []


def resolve(get_setting: Callable[..., Any] | None, name: Any) -> Destination:
    """The destination *name* stands for; :class:`DirectoryError` says why there is none."""
    shown = f"#{str(name or '').strip().removeprefix('#')[:32]}"
    key = normalize_name(name)
    if key is None:
        raise DirectoryError(f"{shown!r} is not a channel name: {NAME_RULE}")
    stored = _stored(get_setting)
    if key not in stored:
        known = ", ".join(f"#{item}" for item in names(get_setting)[:20])
        raise DirectoryError(
            f"no channel is named #{key}; " + (f"known names: {known}" if known else "none is named yet")
            + f". Declare one by sending /channels name {key} in that chat")
    found = _destination(stored[key])
    if found is None:
        raise DirectoryError(f"#{key} in {SETTING} is not a valid destination; declare it again")
    return found


def home(get_setting: Callable[..., Any] | None) -> Destination | None:
    """The home channel, or None when the owner declared none (the owner chat is used)."""
    return resolve(get_setting, HOME) if HOME in _stored(get_setting) else None


# ── the owner's change ───────────────────────────────────────────────────────

class NotSaved(RuntimeError):
    """The directory was not changed; the message is safe to show the owner."""


def change(orch: Any, name: str, destination: Destination | None, *, actor: str, surface: str,
           replace: bool = False) -> None:
    """Declare *name* (or forget it, with None) in the settings store, audited. Blocking.

    The caller has established the owner. The stored map is read inside the settings-write
    lock, so two names declared at once are both kept. Nothing is applied when the store or
    an administrator's pin refuses the write; :class:`NotSaved` says so.
    """
    from ..autonomy.mode import locked_settings_write

    key = normalize_name(name)
    if key is None:
        raise NotSaved(NAME_RULE)
    who = f"(via {surface[:24]}, by {str(actor)[:64]})"

    def write() -> None:
        from .. import settings_db
        from ..managed_scope import ManagedRefused

        before = settings_db.get_value(CATEGORY, KEY, {})
        if not isinstance(before, dict):
            raise NotSaved(f"{SETTING} is not valid; repair it in Settings")
        after = {k: v for k, v in before.items() if k != key}
        if destination is None:
            if key not in before:
                raise NotSaved(f"no channel is named #{key}")
        else:
            entry = destination.entry()
            if key in before and before[key] != entry and not replace:
                raise NotSaved(f"#{key} already means another chat; send /channels forget {key} first")
            after[key] = entry
        where = "forgotten" if destination is None else f"{destination.channel} {destination.address}"
        text = f"settings.{SETTING}: #{key} → {where}"
        problem = configuration_problem(after)
        if problem:
            raise NotSaved(problem)
        try:
            _count, skipped = settings_db.put_category(CATEGORY, {KEY: after})
        except ManagedRefused as exc:
            _audit(orch, f"{text} NOT SAVED {who}", "settings_update_refused")
            raise NotSaved(str(exc)) from exc
        except Exception as exc:
            _audit(orch, f"{text} NOT SAVED {who}", "settings_update_failed")
            raise NotSaved("the settings store refused the change") from exc
        if KEY in (skipped or []):
            _audit(orch, f"{text} NOT SAVED {who}", "settings_update_refused")
            raise NotSaved("the settings store did not take the change")
        _audit(orch, f"{text} {who}", "settings_update")

    locked_settings_write(orch, write)


def _audit(orch: Any, preview: str, action: str) -> None:
    from ..security.types import SecurityEvent, SecurityEventType

    try:
        orch.audit.log(SecurityEvent(event_type=SecurityEventType.SETTINGS_CHANGE, timestamp=time.time(),
                                     content_preview=preview, action_taken=action))
    except Exception:  # noqa: BLE001 — the settings store keeps its own change history
        logger.warning("channel directory: the change is not in the audit log", exc_info=True)


__all__ = ["Destination", "DirectoryError", "HOME", "MAX_NAMES", "NAME_RULE", "NotSaved", "SETTING", "change",
           "configuration_problem", "home", "names", "normalize_name", "parse_address", "resolve"]
