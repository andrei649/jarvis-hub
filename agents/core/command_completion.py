"""H243: what can follow the words typed so far in a slash line, from the live command catalog.

The names are those ``/commands`` lists for the person asking (:func:`command_discovery.catalogue`).
The arguments are read from the command's own ``usage``, the line ``/help`` shows, so a command that
is registered while the hub runs completes without anything else being written for it:

* a bare word is typed as it stands; ``<…>`` is something the person fills in, and in ``<id|all>``
  the words after the first are typed as they stand too;
* ``[…]`` may be left out, ``|`` separates one way to go on from another; ``…`` and ``--`` are
  passed over.

What a ``<…>`` can be filled with comes from ``SlashCommand.fills``, when the command has it. No
handler is entered, and a line is never logged.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Container, Iterable, Iterator
from functools import lru_cache
from typing import Any

from .command_discovery import catalogue
from .command_resolution import suggestions
from .commands import CommandRegistry
from .owner_language import one_answer

MAX_ITEMS = 20
#: A longer line is somebody writing, not looking for a word.
MAX_LINE = 400
_MAX_WORDS = 40
#: The filled-in words that extensions and the owner's own shortcuts write without ``<>``.
_UNMARKED = frozenset({"arguments", "args", "instruction"})
_MARK = re.compile(r"[\[\]|]|<[^>]*>[^\s\[\]|]*|[^\s\[\]|<>]+")
logger = logging.getLogger("jarvis.commands.completion")

# A usage is a tree of tuples, so that a place in it can be compared: ("ways", way, ...) with each
# way a tuple of parts, ("optional", ways), ("word", text) and ("fill", name, texts).
Part = tuple
Place = tuple[Part, ...]


def _ways(marks: list[str]) -> Part:
    ways: list[Place] = []
    way: list[Part] = []
    while marks:
        mark = marks.pop(0)
        if mark == "]":
            break
        if mark == "[":
            way.append(("optional", _ways(marks)))
        elif mark == "|":
            ways.append(tuple(way))
            way = []
        elif mark.startswith("<"):
            name, *texts = mark[1:].partition(">")[0].split("|")
            way.append(("fill", name.strip(), tuple(text.strip() for text in texts)))
        elif mark in _UNMARKED:
            way.append(("fill", mark, ()))
        elif mark not in ("…", "...", "--"):
            way.append(("word", mark))
    return ("ways", *ways, tuple(way))


@lru_cache(maxsize=512)
def _start(usage: str) -> Place:
    return (_ways(_MARK.findall(usage)),)


def _next(place: Place) -> Iterator[Place]:
    """The places *place* stands for, each starting with a word to type or to fill in."""
    if not place:
        return
    first, rest = place[0], place[1:]
    if first[0] == "ways":
        for way in first[1:]:
            yield from _next((*way, *rest))
    elif first[0] == "optional":
        yield from _next((first[1], *rest))
        yield from _next(rest)
    else:
        yield place


def _after(places: Iterable[Place], word: str, one_word: Container[str]) -> dict[Place, None]:
    here = [(first, tuple(rest)) for place in places for first, *rest in _next(place)]
    # A word of the usage is that word, not a value that happens to be spelled like it.
    named = {rest: None for first, rest in here if first[0] == "word" and first[1].lower() == word.lower()}
    found = dict(named)
    for first, rest in here:
        if first[0] == "fill" and not (named and first[1] in one_word):
            found[rest] = None
            if first[1] not in one_word:        # a title or a sentence goes on
                found[(first, *rest)] = None
    return found


def arguments(usage: str, typed: list[str], *, one_word: Container[str] = ()) -> list[tuple[str, str]]:
    """What may come after the words *typed*, in the order of the usage: ``("word", text)`` to
    type as it is, ``("fill", name)`` for something to fill in (one of *one_word* takes one)."""
    places: dict[Place, None] = {_start(usage): None}
    for word in typed:
        places = _after(places, word, one_word)
    found: dict[tuple[str, str], None] = {}
    for place in places:
        for first, *_rest in _next(place):
            if first[0] == "word":
                found[("word", first[1])] = None
            else:
                found.update({("word", text): None for text in first[2]})
                found[("fill", first[1])] = None
    said = {word.lower() for word in typed}
    return [(kind, text) for kind, text in found if not (text.startswith("--") and text.lower() in said)]


def _filled(command: Any, name: str, orch: Any) -> list[tuple[str, str]]:
    from .channels.native_metadata import safe_description

    fill = command.fills.get(name)
    if fill is None:
        return []
    try:
        rows = list(fill(orch))
    except Exception as exc:
        logger.warning("/%s: the values of <%s> could not be listed: %s", command.name, name, type(exc).__name__)
        return []
    # A value that is several words, or holds what a reader would not see, could not be typed back.
    return [(value, safe_description(str(about or ""), 100)) for value, about in rows
            if isinstance(value, str) and value and value.isprintable() and not re.search(r"\s", value)]


def _names(word: str, *, registry: CommandRegistry, orch: Any, principal: Any, agent: str) -> list[dict]:
    from .command_resolution import choice_of

    found = catalogue(orch, principal, agent)
    if found is None:
        return []
    wanted = word[1:].lower()
    choices = [choice_of(entry, registry) for entry in found.entries
               if any(name.startswith(wanted) for name in entry.names)]
    # The names themselves first: an alias (/h) finds its command after those that begin so.
    choices.sort(key=lambda choice: not choice.name.startswith(wanted))
    if not choices and len(wanted) >= 2:
        choices = list(suggestions(registry, wanted, orch=orch, principal=principal, agent=agent))
    return [{"value": choice.command, "description": choice.about, "kind": choice.origin, "usage": choice.usage}
            for choice in choices]


def complete(line: str, *, orch: Any, principal: Any, agent: str = "") -> list[dict]:
    """The words that can take the place of the last one of *line* (after a space: that can come
    next), best first, for what *principal* may run. ``[]`` for anything but a slash line."""
    with one_answer():      # the owner's language is read once, not for every row
        return _complete(line, orch=orch, principal=principal, agent=agent)


def _complete(line: str, *, orch: Any, principal: Any, agent: str) -> list[dict]:
    from .slash_access import can_run

    registry = getattr(orch, "commands", None)
    if (not isinstance(registry, CommandRegistry) or not line.startswith("/") or len(line) > MAX_LINE
            or "\n" in line):
        return []
    *typed, word = re.split(r"\s+", line)
    if not typed:
        return _names(word, registry=registry, orch=orch, principal=principal, agent=agent)[:MAX_ITEMS]
    parsed = CommandRegistry.parse(" ".join([*typed, word]))
    if parsed is None or len(typed) > _MAX_WORDS:
        return []
    name, given = parsed[0], typed[1:]
    if typed[0].lower() == "/nerva" and name != "nerva":
        given = typed[2:]
    command = registry.get(name)
    if command is None or not can_run(registry, principal, command.name):
        return []
    items: list[dict] = []
    for kind, text in arguments(command.usage, given, one_word=command.fills):
        if kind == "word":
            rows = [(text, "")]
        else:       # what the hub holds is the owner's
            rows = _filled(command, text, orch) if principal.admin is True else []
        items += [{"value": value, "description": about, "kind": "argument" if kind == "word" else "value", "usage": ""}
                  for value, about in rows
                  if value.lower().startswith(word.lower()) and value not in {item["value"] for item in items}]
    # The word that is already whole is not offered back when nothing else begins like it.
    return [] if [item["value"] for item in items] == [word] else items[:MAX_ITEMS]
