"""Typed automation forms. Prompts use only the existing governed agent path.

Monitors request evidence from configured tools; they never imply a connector exists.

One entry's ``fields`` are the whole form (H458). The desktop form, the ``/blueprint`` chat
line, the link that opens a filled-in form, ``nerva jobs``, the proposal tool and the page
in ``docs/`` are drawn from them, and every one of them ends in ``instantiate_blueprint``.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any
from urllib.parse import quote, urlencode

#: Where a blueprint link opens. The values sit in the fragment, which a browser never
#: sends to a server; the form reads them and waits for the owner.
LINK_PATH = "/v2/jobs"

DAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
_DAY_NAMES = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")
_DAY_WORDS = {
    **{word: (short,) for short, name in zip(DAYS, _DAY_NAMES, strict=True) for word in (short, name)},
    "daily": DAYS, "weekdays": DAYS[:5], "weekends": DAYS[5:],
}
_NUMBER = re.compile(r"[+-]?([0-9]+\.?[0-9]*|\.[0-9]+)(e[+-]?[0-9]+)?", re.IGNORECASE)
_TIME = re.compile(r"([01]?[0-9]|2[0-3]):([0-5][0-9])")
_CLOCK_SCHEDULE = re.compile(r"every (\S.*) at (\d{1,2}:\d\d)")


def text(key, label, default="", required=True):
    return {
        "key": key,
        "label": label,
        "type": "text",
        "required": required,
        "default": default,
        "max_length": 500,
    }


EXTRA_BLUEPRINTS = [
    (
        "price_watch",
        "Price watch",
        "every day at 9:00",
        [
            text("product", "Product or URL"),
            {
                "key": "threshold",
                "label": "Price threshold",
                "type": "number",
                "required": True,
                "default": 100,
                "minimum": 0,
            },
        ],
        "Check the current price for {product}. Report only new prices below {threshold}, with source and currency. Never purchase.",
    ),
    (
        "competitor_watch",
        "Competitor watch",
        "every weekday at 9:00",
        [text("competitor", "Competitor or website")],
        "Review public updates for {competitor}. Summarize material changes since the previous run with dated sources.",
    ),
    (
        "weekly_review",
        "Weekly review",
        "every friday at 17:00",
        [text("focus", "Review focus", "completed work and open commitments")],
        "Prepare a weekly review of {focus}. The task snapshot below is the record of my task board and approval "
        "queue for the last seven days. Cover in this order: what was completed, what is carried over from before "
        "the week, what is blocked and why, and the next actions, starting with the few that matter most. Never "
        "list completed work as carried over. Name what the snapshot says could not be read or listed. Only "
        "recommend: change no task.",
    ),
    (
        "calendar_preview",
        "Calendar preview",
        "every weekday at 7:00",
        [text("horizon", "Planning horizon", "today")],
        "Review my configured calendar for {horizon}. Flag conflicts, preparation needs and travel gaps. Do not modify events.",
    ),
    (
        "research_digest",
        "Research digest",
        "every weekday at 8:00",
        [text("topic", "Research topic")],
        "Find new research about {topic}. Compare with prior notes, include primary sources and uncertainty; distinguish evidence from opinion.",
    ),
    (
        "project_checkin",
        "Project check-in",
        "every weekday at 16:00",
        [text("project", "Project")],
        "Review {project} using available project context. Report changed blockers, milestone progress and the next decision needed.",
    ),
    (
        "meeting_prep",
        "Meeting preparation",
        "every weekday at 8:00",
        [text("meeting", "Meeting or participant")],
        "Prepare for {meeting} using configured calendar and existing notes: objectives, unresolved questions and relevant context. Do not contact anyone.",
    ),
    (
        "learning_review",
        "Learning review",
        "every day at 18:00",
        [
            text("subject", "Learning subject"),
            {
                "key": "level",
                "label": "Level",
                "type": "enum",
                "required": False,
                "default": "intermediate",
                "options": ["beginner", "intermediate", "advanced"],
            },
        ],
        "Prepare a short active-recall exercise for {subject} at {level} level, adapting to prior notes, then include an answer key.",
    ),
    (
        "habit_reminder",
        "Habit reminder",
        "every day at 12:00",
        [text("habit", "Habit", "Take a short walk")],
        None,
    ),
    (
        "subscription_review",
        "Subscription review",
        "0 9 1 * *",
        [text("scope", "Subscriptions to review", "my recorded subscriptions")],
        "Review {scope} from existing records. Highlight upcoming renewals and missing cost information. Never cancel or buy anything.",
    ),
    (
        "backup_review",
        "Backup review",
        "every monday at 9:00",
        [text("scope", "Backup system", "configured local backups")],
        "Review available status evidence for {scope}. Report last verified backup, failures and evidence gaps. Do not run commands or alter backups.",
    ),
]


#: Blueprints whose agent is handed a list the hub made (``week_snapshot.py``), and what the form says of it.
_SNAPSHOTS = {
    "weekly_review": (
        "week",
        "Hands the agent a read-only list of the last seven days from your task board and approval queue: "
        "completed, carried over, blocked with the reason, and ready next. The model that answers reads the "
        "titles and reasons.",
    ),
}


def schedule_words(time: str, days: str) -> str:
    """The schedule text of a time slot and a days slot, both canonical (see ``_value``)."""
    chosen = tuple(days.split(","))
    if chosen == DAYS:
        when = "day"
    elif chosen == DAYS[:5]:
        when = "weekday"
    else:
        when = ", ".join(_DAY_NAMES[DAYS.index(day)] for day in chosen)
    hour, minute = time.split(":")
    return f"every {when} at {int(hour)}:{minute}"


def _clock_slots(schedule: str) -> list[dict]:
    """A time and a days slot for a default schedule they can express, else none.

    A schedule such as "every 2 hours" keeps its free-text field only.
    """
    match = _CLOCK_SCHEDULE.fullmatch(schedule)
    if match is None:
        return []
    days = {"day": "daily", "weekday": "weekdays"}.get(match.group(1), match.group(1))
    slots: list[dict] = [
        {"key": "time", "label": "Time of day", "type": "time", "required": False, "default": match.group(2)},
        {"key": "days", "label": "Days", "type": "weekdays", "required": False, "default": days,
         "options": list(DAYS)},
    ]
    for slot in slots:
        slot["default"] = _value(slot, slot["default"])
    if schedule_words(slots[0]["default"], slots[1]["default"]) != schedule:
        raise ValueError(f"the default schedule {schedule!r} is not what its slots say")
    return slots


def extend_catalog(catalog):
    for bid, title, schedule, fields, prompt in EXTRA_BLUEPRINTS:
        catalog[bid] = {
            "title": title,
            "description": (
                "A fixed reminder. No model."
                if prompt is None
                else "Uses configured agent capabilities; unavailable sources are reported explicitly."
            ),
            "schedule_text": schedule,
            "action": {"type": "remind", "message": "{habit}"}
            if prompt is None
            else {"type": "ask", "agent": "jarvis", "prompt": prompt, "deliver": True},
            "params": ["schedule_text", *[f["key"] for f in fields]],
            "fields": fields,
            "template": True,
        }
    for bid, (snapshot, description) in _SNAPSHOTS.items():
        catalog[bid]["description"] = description
        catalog[bid]["action"]["snapshot"] = snapshot
    for spec in catalog.values():
        spec.setdefault(
            "fields",
            [
                text(
                    k,
                    k.replace("_", " ").title(),
                    spec["action"].get(k, ""),
                    k in ("message", "prompt"),
                )
                for k in spec["params"]
                if k != "schedule_text"
            ],
        )
        spec["fields"] = [
            {
                "key": "schedule_text",
                "label": "Schedule",
                "type": "text",
                "required": False,
                "default": spec["schedule_text"],
                "max_length": 200,
            },
            *_clock_slots(spec["schedule_text"]),
            *spec["fields"],
        ]
        spec["params"] = [field["key"] for field in spec["fields"]]


def _value(field: Mapping[str, Any], value: Any) -> Any:
    """*value* in the one form every entry point agrees on, or ValueError naming the field.

    The desktop form reads a link by the same rules (``frontend/src/panels/blueprint-values.ts``):
    change both, then run ``scripts/gen_blueprint_docs.py``. A blank is never the default.
    """
    key, kind = field["key"], field["type"]
    if kind == "number":
        if isinstance(value, str):
            if _NUMBER.fullmatch(value.strip()) is None:
                raise ValueError(f"{key} must be a number")
            value = float(value)
        if type(value) not in (int, float) or not field.get("minimum", 0) <= value <= 1e12:
            raise ValueError(f"{key} must be a finite number between 0 and 1000000000000")
        # "100" from a chat line and 100 from the form are the same threshold.
        return int(value) if value == int(value) else value
    if kind == "time":
        match = _TIME.fullmatch(value.strip()) if isinstance(value, str) else None
        if match is None:
            raise ValueError(f"{key} must be HH:MM on the 24-hour clock, such as 07:30")
        return f"{int(match.group(1)):02d}:{match.group(2)}"
    if kind == "weekdays":
        words = re.split(r"[\s,]+", value) if isinstance(value, str) else value
        if not isinstance(words, (list, tuple)) or any(not isinstance(word, str) for word in words):
            raise ValueError(f"{key} must be a list of days, such as mon,wed,fri")
        chosen: set[str] = set()
        for word in filter(None, words):
            if word.lower() not in _DAY_WORDS:
                raise ValueError(f"{key}: '{word[:40]}' is not a day; use {', '.join(DAYS)}, "
                                 "daily, weekdays or weekends")
            chosen.update(_DAY_WORDS[word.lower()])
        if not chosen:
            raise ValueError(f"{key} needs at least one day")
        return ",".join(day for day in DAYS if day in chosen)
    if kind == "enum":
        choices = field["options"]
        if not isinstance(value, str) or value.strip().lower() not in choices:
            raise ValueError(f"{key} must be {', '.join(choices[:-1])} or {choices[-1]}")
        return value.strip().lower()
    limit = field.get("max_length", 500)
    if not isinstance(value, str) or len(value.strip()) > limit:
        raise ValueError(f"{key} must be text of at most {limit} characters")
    value = value.strip().replace("\r\n", "\n").replace("\r", "\n")   # as the form's text area keeps it
    if not value and (field.get("required") or key == "schedule_text"):
        raise ValueError(f"blueprint needs a {key}")
    if not value and field.get("default"):
        raise ValueError(f"{key} is blank; leave it out to use {field['default']}")
    # The form shows a schedule on one line.
    return " ".join(value.split()) if key == "schedule_text" else value


def validate_params(spec, params):
    values = {}
    for field in spec["fields"]:
        value = params.get(field["key"], field.get("default"))
        if value is not None or field["type"] != "text" or field.get("required"):
            value = _value(field, value)
        values[field["key"]] = value
    return values


def schedule_for(spec, params, values) -> str:
    """The schedule text the owner asked for: their own words, or the time and days slots."""
    slots = [key for key in ("time", "days") if key in values and key in params]
    if params.get("schedule_text") is not None:
        if slots:
            raise ValueError(f"give schedule_text or {' and '.join(slots)}, not both")
        return values["schedule_text"]
    return schedule_words(values["time"], values["days"]) if slots else str(spec["schedule_text"])


# ── the entry points drawn from the fields ───────────────────────────────────


def prefilled(spec, params: Mapping[str, Any] | None = None) -> dict[str, str]:
    """Every value a ready-to-send form carries, in field order: *params* over the defaults.

    The schedule appears once, as time and days where the blueprint has them.
    """
    params = params or {}
    keys = [field["key"] for field in spec["fields"]]
    skip = {"time", "days"} if params.get("schedule_text") or "time" not in keys else {"schedule_text"}
    out = {}
    for field in spec["fields"]:
        if field["key"] not in skip:
            value = params.get(field["key"], field.get("default"))
            out[field["key"]] = "" if value in (None, "") else str(_value(field, value))
    return out


def slash_form(blueprint_id: str, spec, params: Mapping[str, Any] | None = None) -> str:
    """The chat line that schedules this blueprint. A value the owner must supply is ``""``."""
    parts = [f"/blueprint {blueprint_id}"]
    for key, value in prefilled(spec, params).items():
        if not re.fullmatch(r"[A-Za-z0-9_.,:/+-]+", value):
            escaped = value.replace("\\", "\\\\").replace('"', '\\"')
            value = f'"{escaped}"'
        parts.append(f"{key}={value}")
    return " ".join(parts)


def deep_link(blueprint_id: str, spec, params: Mapping[str, Any] | None = None) -> str:
    """The hub-relative link that opens the desktop form filled in. It never schedules."""
    pairs = {"blueprint": blueprint_id, **prefilled(spec, params)}
    return f"{LINK_PATH}#{urlencode(pairs, quote_via=quote, safe=':,')}"


_KEY = re.compile(r"\s*([A-Za-z_]+)=")
#: Phones turn a typed quote into a curly one, so either pair delimits a value.
_QUOTES = {'"': '"', "\u201c": "\u201d", "\u201d": "\u201d", "\u201e": "\u201d"}


def parse_slash(text: str) -> dict[str, str]:
    r"""``key=value key="value with spaces"`` as typed. Inside quotes ``\"`` is a quote and
    ``\\`` a backslash. A line that cannot be read whole raises ValueError."""
    values: dict[str, str] = {}
    at, last = 0, ""
    text = text.strip()
    while at < len(text):
        match = _KEY.match(text, at)
        if match is None:
            raise ValueError(f'put a value with spaces in quotes: {last}="…"' if last
                             else "write the values as key=value")
        key, at = match.group(1).lower(), match.end()
        if key in values:
            raise ValueError(f"{key} is given twice")
        closing = _QUOTES.get(text[at:at + 1])
        if closing is None:
            end = at
            while end < len(text) and not text[end].isspace():
                end += 1
            value, at = text[at:end], end
        else:
            at, chars = at + 1, []
            while at < len(text) and text[at] != closing:
                if text[at] == "\\" and text[at + 1:at + 2] in ("\\", '"', closing):
                    at += 1
                chars.append(text[at])
                at += 1
            if at >= len(text):
                raise ValueError(f"the value of {key} has no closing quote")
            value, at = "".join(chars), at + 1
            if at < len(text) and not text[at].isspace():
                raise ValueError(f"leave a space after the closing quote of {key}")
        values[key], last = value, key
    return values
