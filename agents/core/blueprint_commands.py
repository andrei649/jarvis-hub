"""``/blueprint`` and ``/suggestions``: ready-made automations from a chat (H458).

Both are owner commands. ``/blueprint <name>`` alone schedules nothing: it answers with the
filled-in line to send. Every value goes through the catalog's own validation, so a line is
accepted or refused for the same reason as the desktop form.
"""

from __future__ import annotations

import re
from typing import Any

from .autonomy.jobs import BLUEPRINTS, blueprint_catalog, instantiate_blueprint
from .autonomy.jobs_blueprints import parse_slash
from .autonomy.jobs_routes import answers_in, origin_of

UNAVAILABLE = "Scheduled jobs are not available on this hub."


def _exact_args(ctx: Any) -> str:
    """The arguments as they were sent. ``ctx.args`` reads a phone's dash as ``--``, which
    is right for a flag and would change the words of a reminder."""
    match = re.match(r"\s*/(?:nerva(?:@\w+)?\s+/?)?blueprint(?:@\w+)?(?:\s+(.*))?\Z", ctx.raw_text,
                     re.DOTALL | re.IGNORECASE)
    return (match.group(1) or "").strip() if match else ctx.args


def _name(word: str) -> str:
    return word.strip().lower().replace("-", "_")


def _does(action: dict) -> str:
    """What a run does, in full: this is what the owner accepts."""
    kind = action.get("type")
    if kind == "remind":
        return f"Sends you this message: {action['message']}"
    if kind == "ask":
        return f"Asks {action.get('agent') or 'jarvis'}: {action['prompt']}"
    return "Prepares the morning brief" if action.get("kind") == "morning" else "Prepares the evening review"


def _field_line(field: dict) -> str:
    kind = field["type"]
    if kind == "enum":
        options = field["options"]
        accepts = f"{', '.join(options[:-1])} or {options[-1]}"
    elif kind == "weekdays":
        accepts = f"{','.join(field['options'])}, daily, weekdays or weekends"
    else:
        accepts = {"time": "HH:MM, 24-hour", "number": "a number"}.get(
            kind, f"text, up to {field.get('max_length', 500)} characters")
    return f"{field['key']}: {field['label']} ({accepts}{'; required' if field.get('required') else ''})"


def blueprint_command(ctx: Any) -> str:
    runner = getattr(ctx.orch, "jobs", None)
    if runner is None:
        return UNAVAILABLE
    word, rest = (*_exact_args(ctx).split(None, 1), "", "")[:2]
    if not word:
        lines = [f"{item['id']}: {item['title']}, {item['schedule_text']}" for item in blueprint_catalog()]
        return "\n".join(["Ready-made automations. /blueprint <name> shows the line that schedules one:", *lines])
    blueprint = _name(word)
    if blueprint not in BLUEPRINTS:
        return f"Unknown blueprint {word[:40]!r}. /blueprint lists them."
    if not rest:
        entry = next(item for item in blueprint_catalog() if item["id"] == blueprint)
        return "\n".join([
            f"{entry['title']}. {entry['description']}", "Nothing is scheduled yet. Send this line, changed as you like:",
            "```", entry["slash"], "```",
            *[_field_line(field) for field in entry["fields"]],
            f"Or open the form in the app: {entry['link']}"])
    try:
        name, schedule_text, action = instantiate_blueprint(blueprint, parse_slash(rest))
        job, _first_run, confirmation = runner.arm(name=name, schedule_text=schedule_text, action=action,
                                                   blueprint=blueprint, origin=origin_of(ctx.principal))
    except ValueError as exc:
        return f"Nothing was scheduled: {exc}. /blueprint {blueprint} shows the line to send."
    return f"Scheduled {job.id}: {name}, {confirmation}. {_does(job.action)}\n{answers_in(runner, job)}/jobs lists it."


def _suggestion(row: dict) -> str:
    target = "".join(f"Result: {place['label']}" + ("" if place["ready"] else f" (not ready: {place['reason']})") + "\n"
                     for place in row["delivery"])
    # Each on its own line: the text of a reminder must not run into where it goes.
    return (f"{row['key']}: {row['name']}, {row['schedule_text']} ({row['timezone']})\n{_does(row['action'])}\n{target}"
            f"/suggestions accept {row['key']}\n/suggestions dismiss {row['key']}")


def suggestions_command(ctx: Any) -> str:
    from .autonomy.jobs_suggestions import SuggestionConflict

    runner = getattr(ctx.orch, "jobs", None)
    if runner is None:
        return UNAVAILABLE
    words = ctx.args.split()
    if not words:
        rows = runner.suggestions()
        waiting = len(runner.store.proposals.list())
        lines = (["Suggested automations. Nothing runs until you accept one.", *map(_suggestion, rows)] if rows
                 else ["No suggestions are waiting. /blueprint lists every ready-made automation."])
        if waiting:
            lines.append(f"{waiting} proposed in Chat wait for review in the app, under Scheduled jobs.")
        return "\n\n".join(lines)
    if len(words) != 2 or words[0].lower() not in ("accept", "dismiss"):
        return "Usage: /suggestions, /suggestions accept <name> or /suggestions dismiss <name>. Nothing changed."
    key = _name(words[1])
    try:
        if words[0].lower() == "dismiss":
            runner.store.suggestions.dismiss(key)
            return (f"Dismissed {key}; it will not be suggested again. "
                    f"/blueprint {runner.store.suggestions.row(key)['blueprint']} still sets it up.")
        shown = runner.store.suggestions.view(key)
        job, replayed, confirmation = runner.accept_suggestion(key, shown["revision"] if shown else "",
                                                                 origin=origin_of(ctx.principal))
    except KeyError:
        return f"No suggestion is called {words[1][:40]!r}. /suggestions lists them."
    except ValueError as exc:
        return str(exc) if isinstance(exc, SuggestionConflict) else f"Nothing was scheduled: {exc}"
    if replayed:
        return f"Already scheduled as {job.id}: {job.schedule_text} ({job.cron}). Nothing new was created."
    return f"Scheduled {job.id}: {job.name}, {confirmation}. {_does(job.action)}\n/jobs lists it."
