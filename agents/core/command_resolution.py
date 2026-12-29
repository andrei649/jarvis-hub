"""H231: what one slash line means, for the chat's unknown-command reply and the quickbar alike.

Both ask this module, so a name, an alias, a quick command, a bundle, a skill and a guess at a
mistyped one come out the same in either place, for the same person. The names are those of
:func:`command_discovery.catalogue`, the list ``/commands`` shows. Nothing is run: an exact name is
only looked up, and a guess stays a suggestion.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from .command_discovery import Entry, catalogue
from .commands import ADMIN, CommandRegistry
from .fuzzy_match import rank
from .owner_language import known, one_answer, say

#: How many commands a mistyped name is answered with.
SUGGESTIONS = 3
_ABOUT = 60


@dataclass(frozen=True)
class Choice:
    """A command as the chat takes it. ``about`` holds the hub's words only: what a skill's author
    wrote is left out, because the chat keeps its reply as the hub's own."""

    name: str
    command: str
    about: str
    origin: str = "command"         # command | quick | bundle | skill
    usage: str = ""
    tier: str = ADMIN


@dataclass(frozen=True)
class Resolution:
    """``exact`` (``choice`` is what the chat runs), ``refused`` (``reason`` is what the chat
    answers) or ``unknown`` (``suggestions``, best first)."""

    status: str
    name: str
    args: str = ""
    choice: Choice | None = None
    reason: str = ""
    suggestions: tuple[Choice, ...] = ()


def choice_of(entry: Entry, registry: CommandRegistry) -> Choice:
    """*entry* of the catalog as a :class:`Choice`."""
    name = entry.names[0]
    command = registry.get(name) if entry.command == f"/{name}" else None
    if command is not None:
        return Choice(name, entry.command, known(command.description), usage=command.usage, tier=command.tier)
    if entry.skill:
        return Choice(name, entry.command, say("skill", "abilitate"), "skill", "[instruction]")
    if entry.command.startswith("/bundle "):
        return Choice(name, entry.command, say("skill bundle", "pachet de abilități"), "bundle", "[instruction]")
    return Choice(name, entry.command, say("quick command", "comandă rapidă"), "quick", "[args]")


def suggestions(registry: CommandRegistry, name: str, *, orch: Any, principal: Any, agent: str = "",
                limit: int = SUGGESTIONS) -> tuple[Choice, ...]:
    """The closest commands *principal* may run here, by name, alias and description, best first."""
    found = catalogue(orch, principal, agent, registry=registry)
    if found is None:
        return ()
    rows: list[tuple[str, str]] = []
    owner: dict[str, Entry] = {}
    for entry in found.entries:
        for index, word in enumerate(entry.names):
            owner.setdefault(word, entry)
            rows.append((word, "" if index else f"{entry.about} {entry.english}"))
    entries: list[Entry] = []
    for word in rank(name, rows, limit=len(rows)):
        if owner[word] not in entries:
            entries.append(owner[word])
        if len(entries) >= limit:
            break
    return tuple(choice_of(entry, registry) for entry in entries)


def sentence(choices: tuple[Choice, ...]) -> str:
    """The choices as the chat words them: " Did you mean /a (…) or /b (…)?", or ""."""
    if not choices:
        return ""
    options = [f"{choice.command} ({choice.about[:_ABOUT]})" for choice in choices]
    joined = options[0] if len(options) == 1 else ", ".join(options[:-1]) + say(" or ", " sau ") + options[-1]
    return say(f" Did you mean {joined}?", f" Ai vrut {joined}?")


def _of_the_owner(text: str, registry: CommandRegistry, orch: Any) -> Resolution | None:
    """A bundle or an installed skill the line names, in the order a turn looks them up."""
    from .skills import bundles, slash_load
    from .skills.project_skills import held_answer, turn_view

    loader = turn_view(getattr(orch, "skills", None))
    if loader is None:
        return None
    taken = getattr(orch, "_command_name_taken", None)
    if not callable(taken):
        def taken(word: str) -> bool:
            return registry.get(word) is not None
    parsed = CommandRegistry.parse(text)
    name, args = parsed if parsed is not None else ("", "")
    asked = bundles.invocation(text, taken=taken)
    if asked is not None and asked.bundle is not None:
        slug = asked.bundle.slug
        return Resolution("exact", slug, args, choice_of(Entry((slug,), f"/bundle {slug}", ""), registry))
    skill = slash_load.resolve(text, loader, taken=taken)
    if skill is None:
        held = held_answer(text, taken=taken)
        return Resolution("refused", name, args, reason=held) if held else None
    if skill.problem:
        return Resolution("refused", name, args, reason=slash_load.REFUSAL)
    slug = bundles.slugify(skill.skill_name)
    return Resolution("exact", slug, args, choice_of(Entry((slug,), f"/{slug}", "", skill=True), registry))


def resolve(text: str, *, orch: Any, principal: Any, agent: str = "") -> Resolution | None:
    """What the chat would make of *text*; None when it is no slash line or the hub has no
    commands yet. Reads the owner's stores and skill folders: call it off the event loop."""
    with one_answer():      # the owner's language is read once, not for every row
        return _resolve(text, orch=orch, principal=principal, agent=agent)


def _resolve(text: str, *, orch: Any, principal: Any, agent: str) -> Resolution | None:
    from .commands import nerva_refusal
    from .slash_access import can_run, denial_text

    registry = getattr(orch, "commands", None)
    parsed = CommandRegistry.parse(text)
    if parsed is None or not isinstance(registry, CommandRegistry):
        return None
    name, args = parsed
    if name == "nerva":
        return Resolution("refused", name, args, reason=nerva_refusal())
    command = registry.get(name)
    if command is None:
        from .quick_commands import named

        quick = named(name)
        if quick and can_run(registry, principal, name, quick=True):
            return Resolution("exact", name, args, choice_of(Entry((name,), f"/{name}", ""), registry))
        if quick:
            return Resolution("refused", name, args,
                              reason=denial_text(registry, name, orch=orch, principal=principal, quick=True))
        if principal.admin is True and (own := _of_the_owner(text, registry, orch)) is not None:
            return own
        return Resolution("unknown", name, args,
                          suggestions=suggestions(registry, name, orch=orch, principal=principal, agent=agent))
    if not can_run(registry, principal, name):
        return Resolution("refused", name, args, reason=denial_text(registry, name, orch=orch, principal=principal))
    return Resolution("exact", command.name, args,
                      choice_of(Entry((command.name,), f"/{command.name}", ""), registry))
