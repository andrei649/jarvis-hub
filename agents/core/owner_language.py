"""H284 — the owner's language for a sentence the hub writes itself: what a reminder's confirmation says,
why a time was refused, what a request does unanswered.

It is the language chosen for the pages (Settings, Appearance); words the owner wrote in Romanian are
answered in Romanian whatever the pages are in. Only the wording follows it: what is refused, asked or
run is decided before, and is the same in both languages.
"""

from __future__ import annotations

import logging

from .autonomy.nl_schedule import said_in_romanian

logger = logging.getLogger("nerva.owner_language")

ENGLISH, ROMANIAN = "en", "ro"


def of_the_pages() -> str:
    from .appearance import read_appearance

    try:
        return ROMANIAN if read_appearance()["preferences"]["lang"] == ROMANIAN else ENGLISH
    except Exception as exc:  # noqa: BLE001 — a sentence is still owed when the settings cannot be read
        logger.warning("the owner's language cannot be read (%s); English is used", type(exc).__name__)
        return ENGLISH


def of(words: str = "") -> str:
    """The language to answer *words*, a schedule the owner wrote, in: Romanian for Romanian words, else the pages'."""
    return ROMANIAN if words and said_in_romanian(words) else of_the_pages()


def say(english: str, romanian: str) -> str:
    """The one of two wordings of a sentence that is in the language of the pages."""
    return romanian if of_the_pages() == ROMANIAN else english


def reason(exc: BaseException, words: str = "") -> str:
    """Why something was refused, in Romanian when that is the language and the refusal has those words."""
    romanian = getattr(exc, "romanian", "")
    return romanian if romanian and of(words) == ROMANIAN else str(exc)


__all__ = ["ENGLISH", "ROMANIAN", "of", "of_the_pages", "reason", "say"]
