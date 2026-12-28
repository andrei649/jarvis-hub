"""profile.py — in whose voice, with which skills and how talkatively Nerva answers in a place (H114).

A place is a channel, one chat of it, or one forum topic of a Telegram chat. The owner sets three
fields for it in ``llm.channel_overrides``, next to the model and the instructions of H076:

- ``personality``: a style preset. A conversation's own ``/personality`` comes before it.
- ``skills``: up to :data:`MAX_SKILLS` installed skills whose text goes with every message there,
  through the read, trust and switch checks of any other load (``skills.bundles.place_block``).
- ``verbosity``: what stands beside an answer. ``quiet`` is the answer alone, sent whole; ``normal``
  is what the hub-wide settings say; ``detailed`` also names the tools and skills in use and what was
  learned. An approval, a refusal, a failure or a warning is shown at every level.

What a place does not set comes from the wider one: a topic from its chat, a chat from its channel.
The level of a channel for which nothing is set follows from what it declares: where a message
stays as sent, an interim line would be one more message for good, so only the answer goes there.

This is the owner's configuration: the settings store holds it, the admin routes write it, and no
message or command of a chat does.
"""

from __future__ import annotations

import contextlib
import logging
import re
from collections.abc import Mapping
from typing import Any

from .catalog import SHIPPED

logger = logging.getLogger("jarvis.channels.profile")

QUIET, NORMAL, DETAILED = "quiet", "normal", "detailed"
VERBOSITY: tuple[str, ...] = (QUIET, NORMAL, DETAILED)
FIELDS: tuple[str, ...] = ("personality", "skills", "verbosity")
MAX_SKILLS = 3
_SKILL = re.compile(r"[^\s\x00-\x1f\x7f][^\x00-\x1f\x7f]{0,127}")
_CHAT, _TOPIC = re.compile(r"-?[1-9][0-9]{0,19}"), re.compile(r"[1-9][0-9]{0,19}")


class ProfileError(ValueError):
    """A field that cannot be used; the message says why, for the owner."""


class StoredDamaged(ProfileError):
    """What is stored is not valid, so nothing is written over it."""


def derived(descriptor: Any) -> str:
    """The level a channel has when none is set: what it declares says it."""
    if getattr(descriptor, "supports_edit", False) is True:
        return NORMAL
    return QUIET if getattr(descriptor, "permanent_messages", True) else NORMAL


def shows_more(channel: str) -> bool:
    """Whether anything but the answer is ever shown on *channel*."""
    return channel in SHIPPED and derived(SHIPPED[channel]) != QUIET


def parse_fields(channel: str, raw: Mapping[str, Any]) -> dict[str, Any]:
    """The checked ``skills`` and ``verbosity`` of one entry (the preset is checked beside it)."""
    out: dict[str, Any] = {}
    if "skills" in raw:
        names = raw["skills"]
        if (not isinstance(names, (list, tuple)) or len(names) > MAX_SKILLS
                or not all(isinstance(name, str) and _SKILL.fullmatch(name) for name in names)):
            raise ProfileError(f"skills is a list of at most {MAX_SKILLS} skill names")
        out["skills"] = tuple(dict.fromkeys(name.strip() for name in names))
    if "verbosity" in raw:
        level = raw["verbosity"]
        if not isinstance(level, str) or level not in VERBOSITY:
            raise ProfileError(f"verbosity is one of {', '.join(VERBOSITY)}")
        if not shows_more(channel):
            raise ProfileError(f"only the answer is given on {channel}, so a verbosity there would change nothing")
        out["verbosity"] = level
    return out


def split_place(place: object) -> tuple[str, str | None, str | None]:
    """``telegram:-1001:7`` as (channel, chat, topic)."""
    channel, *rest = str(place).split(":")
    if channel not in SHIPPED:
        raise ProfileError(f"{str(place)[:60]!r} names no channel of this hub")
    if rest and not SHIPPED[channel].supports_threads:
        raise ProfileError(f"{channel} has no separate chats to set this for")
    if len(rest) > 2 or (rest and not _CHAT.fullmatch(rest[0])) or (len(rest) == 2 and not _TOPIC.fullmatch(rest[1])):
        raise ProfileError(f"{str(place)[:60]!r} is not channel, channel:chat id or channel:chat id:topic id")
    return channel, rest[0] if rest else None, rest[1] if len(rest) == 2 else None


# ── what holds in a place ────────────────────────────────────────────────────


def _layers(orch: Any, channel: str, chat: Any, thread: Any) -> list[tuple[str, dict[str, Any]]]:
    """What is set, the narrowest first; nothing when the setting cannot be used (the turn is then
    held to local models and says so: ``session_runtime.resolve``)."""
    from .. import session_runtime

    try:
        table = session_runtime.table_of(orch)
    except session_runtime.RuntimeChoiceError:
        return []
    chat, thread = (None if value in (None, "") else str(value) for value in (chat, thread))
    return session_runtime.layers(table, channel, chat, thread)


def _descriptor(orch: Any, channel: str) -> Any:
    adapter = (getattr(orch, "channels", None) or {}).get(channel)
    return getattr(adapter, "descriptor", None) or SHIPPED.get(channel)


def _pick(layers: list, field: str) -> tuple[Any, str]:
    return next(((row[field], place) for place, row in layers if field in row), (None, ""))


def set_level(orch: Any, channel: str, chat: Any = None, thread: Any = None) -> tuple[str, str] | None:
    """The verbosity the owner set for this topic, chat or channel and which of them, or None."""
    level, place = _pick(_layers(orch, channel, chat, thread), "verbosity")
    return (level, place) if level else None


def level(orch: Any, channel: str, chat: Any = None, thread: Any = None) -> tuple[str, str]:
    """The verbosity in force and where it comes from; ``derived``: from what the channel declares."""
    return set_level(orch, channel, chat, thread) or (derived(_descriptor(orch, channel)), "derived")


def in_place(orch: Any, channel: str, chat: Any = None, thread: Any = None) -> tuple[bool, str]:
    """Whether an answer here is written in place as it is produced, and who says so: the narrowest
    place that sets ``streaming`` or a level, then the hub-wide ``channels.streaming_replies``."""
    from .. import session_runtime

    for place, row in _layers(orch, channel, chat, thread):
        if "streaming" in row:
            return row["streaming"], place
        if row.get("verbosity") == QUIET:
            return False, place
        if "verbosity" in row:
            break
    return session_runtime._setting(orch, "channels.streaming_replies", True) is True, "global"


# ── showing it, and changing it ──────────────────────────────────────────────


def _session_of(orch: Any, channel: str, chat: str | None, topic: str | None) -> str | None:
    """The conversation a chat is on now, or None for a whole channel."""
    from .session import SessionSource, build_session_key, shares_conversation
    from .session_lifecycle import lifecycle

    if chat is None:
        return None
    source = SessionSource(channel=channel, thread_id=f"{chat}:topic:{topic}" if topic else chat,
                           room=chat.startswith("-"))
    try:
        if shares_conversation(orch.get_setting, source):
            return str(orch._channel_session_now(source, True) or "") or None
        service, base = lifecycle(orch), build_session_key(source)
        return service.selected(base, service.store.state(base))
    except Exception:
        logger.debug("the conversation of a chat is not known", exc_info=True)
        return None


def _persona(orch: Any, channel: str, chat: str | None, topic: str | None) -> dict[str, Any]:
    """The preset the next message there runs with, resolved as its turn resolves it."""
    from .. import session_runtime
    from ..cognition import personality_presets as presets

    session = _session_of(orch, channel, chat, topic)
    with session_runtime.peek(orch, channel=channel, chat=chat, thread=topic, session=session):
        name, source = presets.in_force(session)
    return {"value": name, "from": source, "problem": presets.not_applied(name) if name else ""}


def _skills(orch: Any, layers: list, channel: str) -> dict[str, Any]:
    """Each skill of the place, and why it is not read when it is not."""
    from .. import safe_mode
    from ..prompt_builder import PromptBuilder
    from ..skills import bundles, project_skills, switches

    def options(agent: str) -> dict[str, Any]:
        return PromptBuilder._load_options(orch, agent, (getattr(orch, "agents", None) or {}).get(agent))

    names, source = _pick(layers, "skills")
    token = switches.bind_turn_channel(channel)
    try:
        rows = [{"name": name, "loaded": not why and not safe_mode.enabled(), "agents": agents,
                 "why": "safe mode is on" if safe_mode.enabled() else why}
                for name, why, agents in (bundles.place_state(
                    names, project_skills.turn_view(getattr(orch, "skills", None)),
                    lambda agent: options(agent)["max_bytes"], options("jarvis")["template_vars"]) if names else ())]
    finally:
        switches.reset_turn_channel(token)
    return {"value": rows, "from": source or "policy"}


def _shows(orch: Any, channel: str, chat: str | None, topic: str | None) -> dict[str, Any]:
    """What the owner sees there beside the text of an answer. A field that says nothing on this
    channel is left out."""
    from ..learning.review_policy import notification_choice
    from . import turn_progress
    from .reply_stream import can_edit

    descriptor = _descriptor(orch, channel)
    if descriptor is None or not shows_more(channel):
        return {}
    said = set_level(orch, channel, chat, topic)
    learned, whose = notification_choice(orch.get_setting, channel, said)
    group = bool(chat) and chat.startswith("-")
    # Others read a group, so what was learned of the owner is never told there.
    out: dict[str, Any] = {} if group else {"learning": {"value": learned, "from": whose}}
    if descriptor.supports_edit:
        adapter = (getattr(orch, "channels", None) or {}).get(channel)
        written, where = in_place(orch, channel, chat, topic)
        line, by = turn_progress.level_and_source(orch.get_setting, channel, chat, owner=True,
                                                  group=group, said=said)
        out["in_place"] = {"value": written and (adapter is None or can_edit(adapter)), "from": where}
        out["working"] = {"value": line, "from": by}
    return out


def effective(orch: Any, place: str) -> dict[str, Any]:
    """What holds in *place* for the owner's next message there, and where each value comes from."""
    channel, chat, topic = split_place(place)
    layers = _layers(orch, channel, chat, topic)
    own = next((row for _, row in layers), {})
    chosen, source = level(orch, channel, chat, topic)
    return {"place": place, "own": {name: list(own[name]) if name == "skills" else own[name]
                                    for name in FIELDS if name in own},
            "personality": _persona(orch, channel, chat, topic), "skills": _skills(orch, layers, channel),
            "verbosity": {"value": chosen, "from": source, "can_set": shows_more(channel)},
            "shows": _shows(orch, channel, chat, topic),
            "instructions": {"value": bool(_pick(layers, "system_prompt")[0]),
                             "from": _pick(layers, "system_prompt")[1] or "policy"}}


def places(orch: Any) -> list[str]:
    """Every channel, each chat and topic with a value of its own, and the chats the owner named."""
    from .. import session_runtime
    from . import directory, turn_progress

    found: list[str] = []
    with contextlib.suppress(session_runtime.RuntimeChoiceError):       # :func:`view` says so
        found += session_runtime.table_of(orch)
    found += turn_progress.levels().chats()
    for name in directory.names(orch.get_setting):           # "home" is one of them
        try:
            named = directory.resolve(orch.get_setting, name)
        except directory.DirectoryError:
            continue
        found.append(":".join(str(part) for part in (named.channel, named.chat_id, named.thread_id) if part is not None))
    chats = set()
    for place in found:
        try:
            if split_place(place)[1] is not None:
                chats.add(place)
        except ProfileError:
            continue                # a channel of another kind: the setting may name it
    return [*SHIPPED, *sorted(chats)]


def view(orch: Any, *, also: str | None = None) -> dict[str, Any]:
    """The whole table for the owner; *also* adds one more chat or topic to it."""
    from .. import session_runtime
    from ..cognition import personality_presets as presets
    from ..skills import project_skills

    problem = None
    try:
        session_runtime.table_of(orch)
    except session_runtime.RuntimeChoiceError as exc:
        problem = str(exc)
    listed = places(orch)
    if also is not None:
        split_place(also)
        listed += [] if also in listed else [also]
    loader = project_skills.turn_view(getattr(orch, "skills", None))
    return {"setting": session_runtime.CHANNEL_SETTING, "problem": problem,
            "personalities": [preset.name for preset in presets.catalog() if not preset.blocked],
            "skills": sorted(str(skill.name) for skill in (getattr(loader, "skills", None) or {}).values()),
            "levels": list(VERBOSITY), "max_skills": MAX_SKILLS,
            "places": [effective(orch, place) for place in listed]}


def known_names(orch: Any, fields: Mapping[str, Any]) -> dict[str, Any]:
    """*fields* with each skill under its installed name. A preset or a skill that is not there is
    refused: typed wrong, it would be saved and do nothing."""
    from ..cognition import personality_presets as presets
    from ..skills import bundles, project_skills

    out = dict(fields)
    name = out.get("personality")
    if isinstance(name, str) and name != presets.NONE and presets.resolve(name) is None:
        raise ProfileError(f"there is no personality named {name[:64]!r}")
    if isinstance(out.get("skills"), (list, tuple)):
        loader = project_skills.turn_view(getattr(orch, "skills", None))
        state = bundles.place_state(out["skills"], loader)
        for skill, why, _agents in state:
            if why == bundles.NOT_INSTALLED:
                raise ProfileError(f"there is no installed skill named {skill[:64]!r}")
        out["skills"] = [skill for skill, _why, _agents in state]
    return out


def save(place: str, fields: Mapping[str, Any]) -> None:
    """Store the given fields of one place; None takes one away. The rest of the entry (a model,
    instructions) stays as it is. The caller holds the settings-write lock."""
    from .. import session_runtime, settings_db

    split_place(place)
    category, _, key = session_runtime.CHANNEL_SETTING.partition(".")
    table = settings_db.get_value(category, key, {}) or {}
    try:
        session_runtime.parse_channel_overrides(table)
    except session_runtime.RuntimeChoiceError as exc:
        raise StoredDamaged(str(exc)) from None
    entry = {name: value for name, value in table.get(place, {}).items() if name not in fields}
    entry.update({name: value for name, value in fields.items() if value is not None})
    changed = {name: value for name, value in table.items() if name != place}
    if entry:
        changed[place] = entry
    try:
        session_runtime.parse_channel_overrides(changed)
    except session_runtime.RuntimeChoiceError as exc:
        raise ProfileError(str(exc)) from None
    settings_db.put_category(category, {key: changed})


__all__ = ["DETAILED", "FIELDS", "MAX_SKILLS", "NORMAL", "ProfileError", "QUIET", "StoredDamaged", "VERBOSITY",
           "derived", "effective", "in_place", "known_names", "level", "parse_fields", "places", "save", "set_level",
           "shows_more", "split_place", "view"]
