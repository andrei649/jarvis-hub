"""H079, H682: every executable slash name this caller may use, to browse and to search.

:func:`catalogue` is the one list, without a cap: ``/commands`` pages through it or searches it,
and Telegram's inline mode offers from it (``channels/inline_picker.py``). It is filtered by who
asks and names only what the chat would run for them.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Iterable
from dataclasses import dataclass

from .owner_language import known, say

PAGE_SIZE = 20
#: The longest search ``/commands`` takes; more is not somebody naming a command.
MAX_SEARCH = 100
_PAGE = re.compile(r"[1-9][0-9]{0,5}\Z")
_NUMBER = re.compile(r"[+-]?[0-9]+\Z")
_SKILL_NAME = re.compile(r"[a-z][a-z0-9_-]{0,63}\Z")
_ABOUT_CHARS = 160
logger = logging.getLogger("jarvis.commands.discovery")


def _usage() -> str:
    return say("Usage: /commands [page] or /commands <words> [page]",
               "Folosire: /commands [pagina] sau /commands <cuvinte> [pagina]")


@dataclass(frozen=True)
class Entry:
    #: The names the chat takes for it, its own first, without the slash.
    names: tuple[str, ...]
    #: What runs it, before any arguments.
    command: str
    #: Its row in the browsed list.
    line: str
    #: What it says it does. A skill's words are its author's, cleaned; a room is not shown them.
    about: str = ""
    skill: bool = False
    #: The hub's own English words for it, found by a search also when the pages are in Romanian.
    english: str = ""


@dataclass(frozen=True)
class Catalogue:
    entries: tuple[Entry, ...]
    note: str = ""
    #: Skills left out because something the chat looks up first has their name.
    collisions: int = 0


def catalogue(orch, principal, agent: str = "", *, registry=None) -> Catalogue | None:
    """What *principal* may run in this chat, uncapped; None when there is no registry (*orch*'s
    own, unless the registry that is answering is given)."""
    from .channels.native_metadata import safe_description
    from .commands import ALIASES, CommandRegistry
    from .principal import PRIVATE, audience_of
    from .quick_commands import help_lines, stored_names
    from .slash_access import answers_the_room, listed_names

    registry = getattr(orch, "commands", None) if registry is None else registry
    if not isinstance(registry, CommandRegistry):
        return None
    visible = registry.visible(principal)
    if principal.admin is not True:
        allowed = listed_names(registry, principal, orch=orch)
        visible = [command for command in visible if allowed is None or command.name in allowed]
    else:
        visible = [command for command in visible if answers_the_room(principal, command.name)]     # H278
    entries = [Entry((command.name, *command.aliases,
                      *(alias for alias, name in ALIASES.items() if name == command.name)),
                     f"/{command.name}", command.summary,
                     safe_description(known(command.description), _ABOUT_CHARS),
                     english=safe_description(command.description, _ABOUT_CHARS))
               for command in visible]
    if principal.admin is not True:
        return Catalogue(tuple(entries))

    from .skills import bundles, slash_load, switches, visibility
    from .skills.project_skills import turn_view

    quick = stored_names()
    for line in help_lines(registry, principal):
        name = line[1:].split(" ", 1)[0]
        entries.append(Entry((name,), f"/{name}", line, say("quick command", "comandă rapidă"),
                             english="quick command"))

    def taken(name):
        return name == "nerva" or name in ALIASES or registry.get(name) is not None or name in quick

    try:
        stored = bundles.list_bundles()
    except OSError:
        # Bundle lookup precedes skills: neither shortcut is usable then.
        return Catalogue(tuple(entries), say("Skill and bundle discovery is unavailable.",
                                             "Abilitățile și pachetele nu pot fi citite acum."))
    private = audience_of(principal) == PRIVATE
    for bundle in stored:
        about = safe_description(str(bundle.description or say("skill bundle", "pachet de abilități")), _ABOUT_CHARS) if private else ""
        entries.append(Entry((bundle.slug,), f"/bundle {bundle.slug}",
                             f"/bundle {bundle.slug} — " + say(f"bundle ({len(bundle.skills)} skills)",
                                                                 f"pachet ({len(bundle.skills)} abilități)"), about))
    note, collisions = "", 0
    bundle_names = {bundle.slug for bundle in stored}
    loader = turn_view(getattr(orch, "skills", None))
    skills = list((getattr(loader, "skills", None) or {}).values())
    named_by = slash_load.named_by(skills)
    shown: set[str] = set()
    states: dict = {}
    if skills:
        try:
            # Read once for the whole list, not once for each skill.
            states = {"switches": switches.state(), "visibility": visibility.context()}
        except Exception:
            skills, note = [], say("Skills could not be checked and are omitted.",
                                   "Abilitățile nu au putut fi verificate și lipsesc.")
    for skill in sorted(skills, key=lambda item: item.name):
        name = bundles.slugify(skill.name)
        # The resolver accepts this Telegram spelling of skill mentions.
        label = name.replace('-', '_') if principal.channel == "telegram" else name
        if not _SKILL_NAME.fullmatch(name) or name in bundle_names or name in shown:
            continue
        if taken(name) or taken(label):
            collisions += 1
            continue
        try:
            if loader.catalog_gate(skill, agent or None, **states):
                continue
            if [id(hit) for hit in named_by.get(name, ())] != [id(skill)]:
                continue        # two skills answer to it, so the chat would refuse it
        except Exception:
            note = say("Some skills could not be checked and are omitted.",
                       "Unele abilități nu au putut fi verificate și lipsesc.")
            continue
        shown.add(name)
        about = safe_description(str(getattr(skill, "description", "") or ""), _ABOUT_CHARS) if private else ""
        entries.append(Entry((name,), f"/{label}", f"/{label} — " + say("skill", "abilitate"), about, skill=True))
    return Catalogue(tuple(entries), note, collisions)


def _plain(text: str) -> str:
    """*text* as names are compared: its words, without case and whatever stands between them."""
    return "_".join(re.split(r"[\W_]+", text.casefold())).strip("_")


def _rank(entry: Entry, wanted: str, words: list[str]) -> int | None:
    names = [_plain(name) for name in entry.names]
    if wanted in names:
        return 0
    for rank, fits in enumerate((lambda name: name.startswith(wanted), lambda name: f"_{wanted}" in f"_{name}",
                                 lambda name: wanted in name), start=1):
        if any(map(fits, names)):
            return rank
    said = "_" + "_".join(names) + "_" + _plain(entry.about) + "_" + _plain(entry.english)
    return 4 if all(f"_{word}" in said for word in words) else None


def search(entries: Iterable[Entry], text: str) -> list[Entry]:
    """The *entries* that fit *text*, best first: the exact name, a name that starts with it, a
    word of a name that does, a name that holds it, then all its words among the name and what the
    entry says it does. Equal ones keep their order. No text is every entry."""
    wanted = _plain(text)
    if not wanted:
        return [] if text.strip().strip("/") else list(entries)
    words = wanted.split("_")
    ranked = [(rank, entry) for entry in entries if (rank := _rank(entry, wanted, words)) is not None]
    return [entry for _rank_, entry in sorted(ranked, key=lambda pair: pair[0])]


def _inline_hint(orch, principal) -> str:
    """How the owner searches as they type in Telegram, or what switches that on (getMe says which)."""
    if principal.channel != "telegram" or principal.admin is not True or principal.scope != "dm":
        return ""
    adapter = (getattr(orch, "channels", None) or {}).get("telegram")
    name, on = getattr(adapter, "bot_username", None), getattr(adapter, "answers_inline", None)
    if not name or on is None:
        return ""
    if on:
        return say(f"Search as you type, in any chat: @{name} and a word.",
                   f"Caută în timp ce scrii, în orice chat: @{name} și un cuvânt.")
    return say(f"To search as you type in any chat, send /setinline to @BotFather for @{name}.",
               f"Ca să cauți în timp ce scrii, în orice chat, trimite /setinline la @BotFather pentru @{name}.")


def _pages(count: int) -> int:
    return max(1, (count + PAGE_SIZE - 1) // PAGE_SIZE)


def reply(ctx) -> str:
    raw = ctx.args.strip() or "1"
    if _NUMBER.fullmatch(raw) and not _PAGE.fullmatch(raw):
        return _usage() + say(" — choose a positive page number.", " — alege un număr de pagină pozitiv.")
    if len(raw) > MAX_SEARCH:
        return _usage() + say(f" — search for a name or a few words of at most {MAX_SEARCH} characters.",
                              f" — caută un nume sau câteva cuvinte, cel mult {MAX_SEARCH} de caractere.")
    found = catalogue(ctx.orch, ctx.principal, getattr(ctx, "agent", ""))
    if found is None:
        return say("No commands are registered.", "Nu este înregistrată nicio comandă.")
    if found.collisions:
        logger.warning("Skill command collision refusals: %d", found.collisions)
    entries, words, page = list(found.entries), "", raw
    if not _PAGE.fullmatch(raw):
        head, _space, last = raw.rpartition(" ")
        words, page = (head.strip(), last) if head.strip() and _PAGE.fullmatch(last) else (raw, "1")
        entries = search(found.entries, words)
        if words != raw and (int(page) > _pages(len(entries)) or not entries):
            # A number that is no page of that search is one more word of it.
            words, page, entries = raw, "1", search(found.entries, raw)
        if not entries:
            return (say("No command you can use here fits those words. ",
                        "Nicio comandă pe care o poți folosi aici nu se potrivește cu acele cuvinte. ")
                    + f"{_usage()}." + (f" {found.note}" if found.note else ""))
    number, total = int(page), _pages(len(entries))
    if number > total:
        return _usage() + say(f" — choose a page from 1 to {total}.", f" — alege o pagină de la 1 la {total}.")
    selected = [f"{entry.line}: {entry.about}" if words and entry.skill and entry.about else entry.line
                for entry in entries[(number - 1) * PAGE_SIZE:number * PAGE_SIZE]]
    again = f"/commands {words} " if words else "/commands "
    footer = (say("Next: ", "Mai departe: ") + f"{again}{number + 1}" if number < total
              else say("End of command list.", "Aici se termină lista de comenzi."))
    if found.note:
        footer += " " + found.note
    hint = "" if words else _inline_hint(ctx.orch, ctx.principal)
    title = say(f"Commands — page {number}/{total} ({len(entries)} entr{'y' if len(entries) == 1 else 'ies'})",
                f"Comenzi — pagina {number}/{total} (în total {len(entries)})")
    return '\n'.join([title, *selected, footer, *([hint] if hint else [])])
