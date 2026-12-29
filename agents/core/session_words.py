"""H438 — the words of the shared chat filter: the options every ``nerva sessions`` verb and
``/sessions`` in chat take, and the request fields they become.

The lines that say what chats used are here too, so chat and the command line say the same.

Kept apart from :mod:`agents.core.session_filter` (which judges a chat) so the command line
can build its help without loading the hub.
"""
from __future__ import annotations

import argparse
import math
import shlex
from typing import Any


def _usd(text: str) -> float:
    value = float(text)
    if not math.isfinite(value) or value < 0:
        raise argparse.ArgumentTypeError("a cost is a number from 0 up")
    return value


SOURCES = ("native", "claude", "codex", "hermes", "nerva")
#: option → (request field, how to read it, what it asks for, its help)
_OPTIONS: tuple[tuple[str, str, Any, str | None, str], ...] = (
    ("--older-than", "older_than_days", int, "DAYS", "not used for DAYS days (from the latest message), 1..36500"),
    ("--newer-than", "newer_than_days", int, "DAYS", "used in the last DAYS days, 1..36500"),
    ("--source", "source", SOURCES, None, "only conversations from this source"),
    ("--title", "title", str, "TEXT", "the title holds TEXT, whatever its case"),
    ("--model", "model", str, "NAME", "a saved reply came from this model; part of a name is enough"),
    ("--provider", "provider", str, "NAME", "a saved reply came from this provider; part of a name is enough"),
    ("--min-cost", "min_cost_usd", _usd, "USD", "cost at least USD, as far as it was recorded"),
    ("--max-cost", "max_cost_usd", _usd, "USD", "cost at most USD; one with a cost nobody knows never matches"),
    ("--min-tokens", "min_tokens", int, "N", "used at least N tokens, as far as they were recorded"),
    ("--max-tokens", "max_tokens", int, "N", "used at most N tokens; one with an unknown count never matches"),
    ("--min-tool-calls", "min_tool_calls", int, "N", "at least N recorded tool calls"),
    ("--max-tool-calls", "max_tool_calls", int, "N", "at most N recorded tool calls; an unknown count never matches"),
    ("--telegram", "telegram", ("only", "hide"), None, "only conversations with a Telegram message in them, or none of them"),
)
_PREFIX = "filter_"
#: What a phone's keyboard makes of the two dashes of an option.
_DASHES = ("\u2014", "\u2013\u2013", "\u2013", "\u2212\u2212")


def add_arguments(parser: argparse.ArgumentParser, *, where: bool = True) -> None:
    """Add the filter to one verb. ``where`` leaves out ``--only`` for a verb that says it itself."""
    group = parser.add_argument_group("filter", "every one given must hold")
    for option, name, kind, metavar, text in _OPTIONS:
        choices = {"choices": kind} if isinstance(kind, tuple) else {"type": kind, "metavar": metavar}
        group.add_argument(option, dest=_PREFIX + name, default=None, help=text, **choices)
    group.add_argument("--empty", dest=_PREFIX + "empty_only", action="store_true",
                       help="only conversations with nothing in them")
    if where:
        group.add_argument("--only", dest=_PREFIX + "archived", choices=("active", "archived"), default=None,
                           help="only conversations in the list, or only archived ones")


def add_visitors(parser: argparse.ArgumentParser) -> None:
    """``--visitors``: the same filter over the public doors' conversations, never mixed in."""
    parser.add_argument("--visitors", action="store_true",
                        help="website visitors', webhooks' and other people's MCP conversations instead")


def fields(ns: argparse.Namespace) -> dict:
    """The request fields the options of one command line say, only the ones given."""
    return {name.removeprefix(_PREFIX): value for name, value in vars(ns).items()
            if name.startswith(_PREFIX) and value is not None and value is not False}


def again(chosen: dict) -> list[str]:
    """The options that say ``chosen`` again, quoted for a shell: a review prints them so its
    confirmation asks for the same chats."""
    words: list[str] = []
    for option, name, _kind, _metavar, _text in _OPTIONS:
        if name in chosen:
            # ``=``: a title that begins with a dash is a value, not another option.
            words.append(shlex.quote(f"{option}={chosen[name]}"))
    if chosen.get("empty_only"):
        words.append("--empty")
    if chosen.get("archived"):
        words += ["--only", chosen["archived"]]
    return words


class _Parser(argparse.ArgumentParser):
    def error(self, message: str) -> None:      # type: ignore[override]
        raise ValueError(message)


def from_words(text: str) -> dict:
    """The request fields of a filter typed in chat; ``ValueError`` says what is wrong with it."""
    try:
        words = shlex.split(text)
    except ValueError:
        raise ValueError("a quote is not closed") from None
    for at, word in enumerate(words):
        for dash in _DASHES:
            if word.startswith(dash) and len(word) > len(dash):
                words[at] = "--" + word[len(dash):]
                break
    parser = _Parser(prog="/sessions", add_help=False, allow_abbrev=False)
    add_arguments(parser)
    return fields(parser.parse_args(words))


def cost_line(row: dict) -> str:
    """Tokens and cost of one chat or of all, saying when they are not all of it."""
    tokens = f"{row['tokens']:,} tokens{'' if row['tokens_known'] else ' or more'}"
    if not row["cost_known"] and not row["cost_usd"]:
        return f"{tokens}, cost not known"
    return f"{tokens}, ${row['cost_usd']:.4f}{'' if row['cost_known'] else ' or more'}"


def stats_lines(got: dict) -> list[str]:
    """The stats in words, the same in chat and on the command line."""
    size, sweep = _bytes, got["sweep"]
    used = {"tokens": got["tokens"], "tokens_known": not got["tokens_unknown"],
            "cost_usd": got["cost_usd"], "cost_known": not got["cost_unknown"]}
    lines = [f"{got['chats']} chats in {got['sessions']} sessions, {got['messages']} messages "
             f"({got['archived']} archived, {got['pinned']} pinned, {got['telegram']} with Telegram)",
             "sources: " + (", ".join(f"{name} {n}" for name, n in got["by_source"].items()) or "none"),
             "models: " + (", ".join(f"{name} {n}" for name, n in got["by_model"].items()) or "none recorded"),
             f"used: {cost_line(used)}"
             + (f" (not all recorded for {max(got['tokens_unknown'], got['cost_unknown'])} chats)"
                if got["tokens_unknown"] or got["cost_unknown"] else ""),
             f"last used: {(got['oldest_activity'] or 'never')[:10]} to {(got['newest_activity'] or 'never')[:10]}",
             f"size: {size(got['transcript_bytes'])} of saved chats, {size(got['database_bytes'])} chat database, "
             f"{size(got['deletes_kept_bytes'])} in {got['deletes_kept']} deletes that can be undone"]
    after = sweep["archive_after_days"]
    deleting = sweep["delete_after_days"]
    lines.append("automatic: " + (f"archives chats not used for {after} days" if after else "archives nothing") + ", "
                 + (f"deletes archived ones not used for {deleting} days" if deleting
                    else "deletes nothing until you approve it" if sweep["delete_awaits_approval"] else "deletes nothing"))
    return lines


def _bytes(count: int) -> str:
    value = float(count)
    for unit in ("bytes", "KB", "MB"):
        if value < 1024:
            return f"{value:.0f} {unit}" if unit == "bytes" else f"{value:.1f} {unit}"
        value /= 1024
    return f"{value:.1f} GB"


__all__ = ["add_arguments", "add_visitors", "again", "cost_line", "fields", "from_words", "stats_lines"]
