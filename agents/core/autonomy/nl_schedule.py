"""
nl_schedule.py — H10.27 Natural-language scheduling.

Turns phrases like "every weekday at 7am", "în fiecare luni la 9", "daily at
18:30", or "every 15 minutes" into a 5-field cron expression
(`minute hour day-of-month month day-of-week`), so a user can schedule autonomy
jobs without writing cron by hand. English + Romanian, fully offline.

H450 adds what Hermes accepts beyond that:

* **One-shots** — a delay (``in 30m``, ``in 1h30m``, ``peste 2 ore``), an ISO
  timestamp (``2026-10-01 09:00``, anchored to the configured zone unless it carries
  an offset), and a day with a time (``tomorrow at 9``, ``mâine la 9``,
  ``today at 18:00``, ``once at 9am``). They answer ``{"ok", "at", "description"}``
  with ``at`` in UTC ISO — never a daily cron from the hour, which is what a bare time
  still means.
* **Compact intervals** — ``every 2h``, ``every 30m`` and a bare ``2h`` / ``30m``. An
  interval a cron cannot keep (``every 45 minutes`` would fire at :00 and :45) is
  refused: minutes must divide the hour and hours the day.

H284 adds the way a person says a time in Romanian (and in English): the part of the day
(``mâine la 9 seara``, ``diseară la 8``, ``la 8 și jumătate dimineața``, ``la prânz``), ``poimâine``,
a date (``pe 28 octombrie la 9``, ``28.10.2026 la 9``) and ``de luni până vineri``. **Every word has to be
understood.** What is left over refuses the whole phrase, so that a day or an hour this parser does
not know is never dropped and the rest armed for every day. Diacritics may be missing.
"""

from __future__ import annotations

import re
import unicodedata
from datetime import UTC, date, datetime, timedelta, tzinfo
from typing import Optional

#: How far ahead a one-shot may be armed.
MAX_ONE_SHOT_AHEAD = timedelta(days=366)
#: How the refusal of a one-shot whose time is over ends (a profile import tells it from a bad schedule).
PASSED = "has already passed"

_UNIT_SECONDS = {"d": 86400, "h": 3600, "m": 60}


def _unit(word: str) -> str:
    """days/zile/zi → d, hours/ore/ora → h, minutes/minute → m."""
    return "d" if word[0] in "dz" else "h" if word[0] in "ho" else "m"


# Every pattern below reads folded text: small letters without diacritics (see _fold).
_DURATION_TOKEN = re.compile(
    r"(\d+|(?<![a-z])(?:an?|one|o|un)\b)\s*(?:de\s+)?"
    r"(days?|zile|zi|d|hours?|hrs?|ore|ora|h|minutes?|minute|minut|mins?|m)(?![a-z])"
)
_DELAY = re.compile(r"^(?:in|peste)\s+(.+?)\s*$")
_ISO = re.compile(
    r"\b(\d{4})-(\d{2})-(\d{2})(?:[t ]+(\d{1,2}):(\d{2})(?::(\d{2})(?:\.\d+)?)?\s*(z\b|[+-]\d{2}:?\d{2})?)?(?![\d:])"
)
_ONCE = re.compile(r"\b(?:once|o data|one time)\b(?! (?:a|per|pe|la|every) (?:day|zi|week|month|saptamana|luna)\b)")
_IN_DAYS = {"today": 0, "azi": 0, "astazi": 0, "tomorrow": 1, "maine": 1, "poimaine": 2, "day after tomorrow": 2,
            "raspoimaine": 3}
_DAY_WORD = re.compile(r"\b(?:the )?(day after tomorrow|tomorrow|today|astazi|azi|raspoimaine|poimaine|maine)\b")

# Folded Romanian + English day names → cron day-of-week (0=Sun … 6=Sat).
_DAYS = {name: number for number, names in enumerate((
    "sunday sundays sun duminica duminicile",
    "monday mondays mon luni lunea",
    "tuesday tuesdays tues tue marti martea martile",
    "wednesday wednesdays wed miercuri miercurea miercurile",
    "thursday thursdays thurs thu joi joia joile",
    "friday fridays fri vineri vinerea vinerile",
    "saturday saturdays sat sambata sambetele",
)) for name in names.split()}
_DAY_LABEL = {0: "Sun", 1: "Mon", 2: "Tue", 3: "Wed", 4: "Thu", 5: "Fri", 6: "Sat"}
DAY_NAMES_RO = ("duminică", "luni", "marți", "miercuri", "joi", "vineri", "sâmbătă")
_DAY_NAMES_EN = ("Sunday", "Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday")
WORK_WEEK = [1, 2, 3, 4, 5]
_DAY = "(?:" + "|".join(sorted(_DAYS, key=len, reverse=True)) + ")"
_DAY_RANGE = re.compile(rf"\b({_DAY})\s*(?:-|to|through|until|pana(?: la)?)\s*({_DAY})\b")
_ONE_DAY = re.compile(rf"\b{_DAY}\b")
#: One day named without saying whether it is every week ("luni"); "lunea" and "mondays" say it. Without
#: diacritics "sambata" and "duminica" can be either.
_ONE_WEEKDAY = re.compile(r"\b(?:(?:sun|mon|tues|wednes|thurs|fri|satur)day|sun|mon|tues?|wed|thu(?:rs)?|fri|sat"
                          r"|luni|marti|miercuri|joi|vineri|sambata|duminica)\b")
_SAYS_EVERY = re.compile(r"\b(?:every|each|fiecare|toate)\b")
_WEEKDAYS = re.compile(r"\b(?:weekdays?|working days?|zi(?:le|lele)?\s+lucr[a-z]*)\b")
_WEEKENDS = re.compile(r"\bweek-?end(?:s|uri|urile|ul)?\b")

_MONTHS = {name: number for number, names in enumerate((
    "january jan ianuarie ian", "february feb februarie", "march mar martie", "april apr aprilie", "may mai",
    "june jun iunie iun", "july jul iulie iul", "august aug", "september sept sep septembrie",
    "october oct octombrie", "november nov noiembrie noi", "december dec decembrie"), 1) for name in names.split()}
_MONTH = "(" + "|".join(sorted(_MONTHS, key=len, reverse=True)) + r")\b\.?"
_DATES = (
    ("dmy", re.compile(rf"\b(\d{{1,2}})(?:st|nd|rd|th)?\s+(?:of\s+)?{_MONTH}(?:,?\s+(\d{{4}})\b(?!:))?")),
    ("mdy", re.compile(rf"\b{_MONTH}\s+(\d{{1,2}})(?:st|nd|rd|th)?\b(?![:.]\d)(?:,?\s+(\d{{4}})\b(?!:))?")),
    ("dmy", re.compile(r"(?<![\d.:/-])(\d{1,2})[.](\d{1,2})[.](\d{4}|\d{2})(?![.:/-]?\d)")),
    ("slash", re.compile(r"(?<![\d.:/-])(\d{1,2})[/-](\d{1,2})[/-](\d{4})(?![.:/-]?\d)")),
    ("dmy", re.compile(r"(?<=\bpe )(\d{1,2})[.](\d{1,2})()(?![.:/-]?\d)")),
)

# Words for the evening or the night that comes: a day and a part of it in one.
_COMING = re.compile(r"\b(?:(diseara|deseara|asta[- ]seara|(?:in )?seara asta|this evening)"
                     r"|(tonight)|(la noapte|(?:in )?noaptea asta))\b")
_THIS = re.compile(r"\b(?:this (morning|afternoon)|(?:in )?(dimineata|dupa[- ]?(?:amiaza|masa)) asta)\b")
_PARTS = {
    "afternoon": r"dupa[- ]?(?:amiaza|amiezile|masa)|dupamiaza|afternoons?",
    "noon": r"pranz(?:ul)?|amiaza|noon|midday",
    "midnight": r"miezul noptii|midnight",
    "morning": r"dimineata|dimineti|diminetile|mornings?",
    "evening": r"seara|serile|evenings?",
    "night": r"noaptea|noapte|noptile|nights?",
}
_PART_HOURS = {
    "morning": range(12), "noon": range(11, 16), "afternoon": range(12, 20), "evening": (0, *range(16, 24)),
    "night": (*range(6), *range(20, 24)), "midnight": (0,), "coming night": (*range(6), *range(17, 24)),
}
_PART = re.compile(r"\b(?:(?:de|in the|in|at) )?(?:" + "|".join(f"(?P<{n}>{p})" for n, p in _PARTS.items()) + r")\b")
_CLOCK = re.compile(
    r"(?:\b(?P<said>at|la|ora|orele)\s+)?(?<![\d.:/+-])(?P<h>\d{1,2})(?:[:.](?P<m>\d{2}))?(?![.:/-]?\d)"
    r"(?:\s*(?P<half>am|pm|a\.m\.?|p\.m\.?)(?![a-z]))?"
    r"(?:\s+(?P<sign>si|fara)\s+(?P<more>jumatate|jumate|(?:un )?sfert|(?<=fara )\d{1,2}|\d{1,2}(?=(?: de)? minute))"
    r"(?:(?: de)? minute?)?\b|\s+(?P<jum>jumatate|jumate)\b)?"
    r"(?=\W*(?P<part>" + _PART.pattern.replace("?P<", "?P<_") + r")?)")


def _words(text: str) -> frozenset[str]:
    return frozenset(text.split())


#: Words that say nothing about when.
_FILLER = _words("at on the of in la ora orele pe de din data ziua a o'clock sharp exact fix please")
_EVERY = _FILLER | _words("and si every everyday each day days daily fiecare toate zi zile zilele zilnic")
_HINT = "Say a day and a time ('tomorrow at 9', '28 October at 18:30'), 'every weekday at 7', a delay or a five-field cron."
_HINT_RO = "Spune ziua și ora („mâine la 9 seara”, „28 octombrie la 18:30”), „în fiecare zi la 7”, o durată sau un cron cu cinci câmpuri."


def _fold(text: str) -> str:
    """Small letters, no diacritics (comma or cedilla, whole or combined), plain dashes and single spaces."""
    plain = "".join(c for c in unicodedata.normalize("NFD", text.lower()) if not unicodedata.combining(c))
    return " ".join(re.sub("[\u2010-\u2015\u2212]", "-", plain).replace("\u2019", "'").split())


_ROMANIAN = _words(
    "azi astazi maine poimaine raspoimaine diseara deseara seara serile dimineata diminetile noaptea noapte pranz amiaza "
    "fiecare zilnic peste ora orele ore zi zile zilele la pe si o fara luni lunea marti martea miercuri miercurea joi joia "
    "vineri vinerea sambata duminica ianuarie februarie martie aprilie mai iunie iulie septembrie octombrie noiembrie "
    "decembrie de minut")


def said_in_romanian(text: str) -> bool:
    """Whether a schedule was said in Romanian: it has a word, or a letter, only Romanian has ("o'clock" is one word)."""
    return (not _ROMANIAN.isdisjoint(re.findall(r"[a-z]+(?:'[a-z]+)*", _fold(text)))
            or re.search("[ăâîșțşţ]", unicodedata.normalize("NFC", text.lower())) is not None)


def _refuse(error: str, romanian: str) -> dict:
    return {"ok": False, "error": error, "error_ro": romanian}


def _no_time(example: str, romanian: str) -> dict:
    return _refuse(f"could not find a time (e.g. {example})", f"lipsește ora (de exemplu {romanian})")


def _valid(hour: int, minute: int) -> bool:
    return 0 <= hour <= 23 and 0 <= minute <= 59


def _bad_time(hour: int, minute: int) -> dict:
    return _refuse(f"invalid time {hour}:{minute:02d}", f"ora {hour}:{minute:02d} nu există")


def _duration(text: str) -> Optional[timedelta]:
    """``30m``, ``1h30m``, ``2 hours 15 minutes``, ``an hour``, ``30 de minute`` → a
    timedelta, or None unless the whole of *text* is duration tokens."""
    total, pos = 0, 0
    for match in _DURATION_TOKEN.finditer(text):
        if text[pos:match.start()].strip(" ,") not in ("", "and", "si"):
            return None
        count = match.group(1)
        number = int(count) if count.isdigit() else 1
        total += number * _UNIT_SECONDS[_unit(match.group(2))]
        pos = match.end()
    if pos == 0 or text[pos:].strip():
        return None
    return timedelta(seconds=total)


def _one_shot(at: datetime, now: datetime, zone: tzinfo) -> dict:
    if at <= now:
        shown = at.astimezone(zone)
        return _refuse(f"{shown:%Y-%m-%d %H:%M} {PASSED}", f"{shown:%d.%m.%Y, %H:%M} a trecut deja")
    if at - now > MAX_ONE_SHOT_AHEAD:
        return _refuse("a one-shot must be within a year", "o rulare unică poate fi cel mult peste un an")
    local = at.astimezone(zone)
    repeated = local.replace(fold=0).utcoffset() != local.replace(fold=1).utcoffset()
    display = local.isoformat(" ", timespec="seconds") if repeated else f"{local:%Y-%m-%d %H:%M}"
    return {"ok": True, "at": at.astimezone(UTC).isoformat(),
            "description": f"once at {display} ({zone})"}


def _wall_time(local: datetime, now: datetime, zone: tzinfo, *, next_after: int = 0) -> dict:
    """The moment the owner's clock shows *local*; *next_after* days later when that is over."""
    # Attaching a zone alone silently accepts a skipped hour and picks the first repeated hour.
    first = local.replace(tzinfo=zone)
    second = first.replace(fold=1)
    if next_after and first <= now and second <= now:
        return _wall_time(local + timedelta(days=next_after), now, zone)
    if first.utcoffset() != second.utcoffset():
        if first.astimezone(UTC).astimezone(zone).replace(tzinfo=None) != local:
            return _refuse(f"{local} does not exist in {zone}. Choose another time.",
                           f"{local:%d.%m.%Y, %H:%M} nu există în {zone}: ceasul sare peste ora aceea. Alege altă oră.")
        precision = "seconds" if local.second else "minutes"
        choices = first.isoformat(timespec=precision), second.isoformat(timespec=precision)
        return _refuse(f"{local} occurs twice in {zone}. Choose {choices[0]} or {choices[1]}.",
                       f"{local:%d.%m.%Y, %H:%M} apare de două ori în {zone}, fiindcă ceasul se dă înapoi. "
                       f"Alege {choices[0]} sau {choices[1]}.")
    return _one_shot(first, now, zone)


def _offset(raw: str) -> tzinfo:
    from datetime import timezone as fixed

    if raw == "z":
        return UTC
    sign = -1 if raw[0] == "-" else 1
    digits = raw[1:].replace(":", "")
    hours, minutes = int(digits[:2]), int(digits[2:])
    if not _valid(hours, minutes):
        raise ValueError("invalid UTC offset")
    return fixed(sign * timedelta(hours=hours, minutes=minutes))


def _leftover(rest: str, known: frozenset, said: str) -> Optional[dict]:
    """The refusal of a phrase of which *rest* was not understood, or None."""
    words = [word for word in re.findall(r"[^\W_]+(?:'[^\W_]+)*", rest) if word not in known]
    if not words:
        return None
    written = {_fold(word): word for word in re.findall(r"\w+(?:['’]\w+)*", said)}
    unknown = " ".join(dict.fromkeys(written.get(word, word) for word in words))[:80]
    return _refuse(f"I did not understand “{unknown}”, so nothing was scheduled. {_HINT}",
                   f"Nu am înțeles „{unknown}”, așa că nu am programat nimic. {_HINT_RO}")


def _hour(rest: str, coming: str) -> tuple[Optional[tuple[int, int]], str, dict]:
    """The time said in *rest*: ((hour, minute) or None, what is left of *rest*, what is special about it).
    *coming* is the part of the day that a word such as ``diseară`` already said."""
    parts = [coming] if coming else []
    clock = next((m for m in _CLOCK.finditer(rest) if m["said"] or m["m"] or m["half"] or m["part"]), None)
    where = clock.start() if clock else 0
    if clock:
        rest = rest[:clock.start()] + " " * (clock.end() - clock.start()) + rest[clock.end():]
    first_part = None
    for match in _PART.finditer(rest):
        parts.append(match.lastgroup)
        first_part = match.start() if first_part is None else first_part
    rest = _PART.sub(lambda m: " " * len(m[0]), rest)
    if clock is None:
        named = {"noon": 12, "midnight": 0}
        hour = next((named[part] for part in parts if part in named), None)
        if hour is None:
            return None, rest, {}
        minute, back = 0, 0
    else:
        hour, minute, back = int(clock["h"]), int(clock["m"] or 0), 0
        if not _valid(hour, minute) or (clock["half"] and not 1 <= hour <= 12):
            return None, rest, _bad_time(hour, minute)
        if clock["half"]:
            hour = hour % 12 + (12 if clock["half"][0] == "p" else 0)
        more = clock["more"] or clock["jum"]
        if more:
            extra = 30 if more.startswith("jum") else 15 if more.endswith("sfert") else int(more)
            if clock["m"] or not 0 < extra < 60:
                return None, rest, _bad_time(hour, extra)
            back = -extra if clock["sign"] == "fara" else extra
    if parts:
        choices = [hour]
        if not (clock and clock["half"]):
            choices += [hour + 12] if 1 <= hour <= 11 else [0] if hour == 12 else []
        fits = [h for h in choices if all(h in _PART_HOURS[part] for part in parts)]
        if not fits:
            return None, rest, _refuse(
                f"{hour}:{minute:02d} is not in that part of the day. Say the time as 24 hours, such as 21:30.",
                f"Ora {hour}:{minute:02d} nu se potrivește cu partea aceea a zilei. Spune ora din 24, de exemplu 21:30.")
        hour = fits[0]
    night = hour < 6 and any(part in ("night", "evening", "midnight", "coming night") for part in parts)
    total = (hour * 60 + minute + back) % 1440
    # "Tomorrow night at 2" can be two nights; "tomorrow at 2 at night" and a time before midnight cannot.
    unclear = night and total < 360 and (hour == 0 or (first_part is not None and first_part < where))
    return divmod(total, 60), rest, {"early": night and total < 360, "unclear": unclear}


def _month_day(rest: str, today: date) -> tuple[date | dict | None, str]:
    """The date said in *rest* with a month, and what is left; a date without a year is the next one."""
    for form, pattern in _DATES:
        match = pattern.search(rest)
        if match is None:
            continue
        first, second, year = match.groups()
        if form == "mdy":
            first, second = second, first
        day, month = int(first), _MONTHS.get(second) or int(second)
        if form == "slash" and day != month and day <= 12 and month <= 12:
            return _refuse(f"{match[0]} can be two dates. Write it as {day}.{month}.{year} (day.month.year).",
                           f"{match[0]} poate fi citit în două feluri. Scrie {day}.{month}.{year} (zi.lună.an)."), rest
        rest = rest[:match.start()] + " " + rest[match.end():]
        full = int(year) + (2000 if len(year) == 2 else 0) if year else today.year
        try:
            found = date(full, month, day)
            return (found if year or found >= today else date(full + 1, month, day)), rest
        except ValueError:
            return _refuse(f"{match[0].strip()} is not a real date", f"{match[0].strip()} nu este o dată reală"), rest
    return None, rest


def _weekdays(rest: str) -> tuple[list[int], str, str]:
    """The days of the week said in *rest* (0 is Sunday), how a cron writes them, and what is left."""
    if _WEEKDAYS.search(rest):
        return WORK_WEEK, "1-5", _WEEKDAYS.sub(" ", rest)
    if _WEEKENDS.search(rest):
        return [0, 6], "0,6", _WEEKENDS.sub(" ", rest)
    days: set[int] = set()

    def span(match: re.Match) -> str:
        first, last = _DAYS[match[1]], _DAYS[match[2]]
        days.update((first + n) % 7 for n in range((last - first) % 7 + 1))
        return " "

    def one(match: re.Match) -> str:
        days.add(_DAYS[match[0]])
        return " "

    rest = _ONE_DAY.sub(one, _DAY_RANGE.sub(span, rest))
    found = sorted(days)
    return found, "1-5" if found == WORK_WEEK else ",".join(str(day) for day in found), rest


def _parse_delay(t: str, now: datetime, zone: tzinfo) -> Optional[dict]:
    delay = _DELAY.match(t)
    if not delay:
        return None
    span = _duration(delay.group(1))
    if span is not None:
        if span < timedelta(minutes=1):
            return _refuse("a delay must be at least one minute", "durata trebuie să fie de cel puțin un minut")
        return _one_shot(now + span, now, zone)
    if _DURATION_TOKEN.match(delay.group(1)):
        # "in 2 hours at 9" is neither a delay nor a daily 9 o'clock: say which.
        return _refuse("say the delay alone (e.g. 'in 2h', 'in 1h30m') or a time ('tomorrow at 9')",
                       "spune doar durata („peste 2 ore”) sau doar ora („mâine la 9”)")
    return None


def _parse_iso(iso: re.Match, rest: str, now: datetime, zone: tzinfo, said: str) -> dict:
    """A whole ISO timestamp, *iso*; *rest* is the phrase without it."""
    year, month, day, hour, minute, second, offset = iso.groups()
    hour, minute, second = int(hour), int(minute), int(second or 0)
    unknown = _leftover(_ONCE.sub(" ", rest), _FILLER, said)
    if unknown:
        return unknown
    if not _valid(hour, minute) or second > 59:
        return _bad_time(hour, minute)
    try:
        local = datetime(int(year), int(month), int(day), hour, minute, second)
    except ValueError:
        return _refuse(f"{year}-{month}-{day} is not a real date", f"{year}-{month}-{day} nu este o dată reală")
    if not offset:
        return _wall_time(local, now, zone)
    try:
        fixed_zone = _offset(offset)
    except ValueError as exc:
        return _refuse(str(exc), "diferența față de UTC nu este validă")
    return _one_shot(local.replace(tzinfo=fixed_zone), now, zone)


def _local_zone() -> tzinfo:
    from tzlocal import get_localzone

    return get_localzone()


_COMPACT = r"(\d+)\s*(m|mins?|minutes?|minute|min|h|hrs?|hours?|ore|ora)\b"


def _interval(n: int, unit: str) -> dict:
    """Every *n* minutes or hours as a cron, when a cron can keep that interval."""
    if unit.startswith(("m",)):
        if n < 1:  # GOV-148: `*/0` is not a valid cron field — refuse, don't emit it
            return _refuse("interval must be at least 1 minute", "intervalul trebuie să fie de cel puțin un minut")
        if n % 60 == 0:
            return _interval(n // 60, "h")
        if 60 % n:
            return _refuse(f"every {n} minutes cannot be kept by a schedule: the minutes must "
                           "divide the hour (1, 2, 3, 4, 5, 6, 10, 12, 15, 20 or 30)",
                           f"un program nu poate ține un interval de {n} minute: minutele trebuie să împartă ora "
                           "(1, 2, 3, 4, 5, 6, 10, 12, 15, 20 sau 30)")
        return {"ok": True, "cron": f"*/{n} * * * *", "description": f"every {n} minute(s)"}
    if n < 1:
        return _refuse("interval must be at least 1 hour", "intervalul trebuie să fie de cel puțin o oră")
    if 24 % n:
        return _refuse(f"every {n} hours cannot be kept by a schedule: the hours must "
                       "divide the day (1, 2, 3, 4, 6, 8 or 12); say 'every day at …' for longer",
                       f"un program nu poate ține un interval de {n} ore: orele trebuie să împartă ziua "
                       "(1, 2, 3, 4, 6, 8 sau 12); pentru mai mult spune „în fiecare zi la …”")
    return {"ok": True, "cron": f"0 */{n} * * *", "description": f"every {n} hour(s)"}


_EVERY_SOME = re.compile(rf"^{_COMPACT}$|(?:every|la fiecare|fiecare)\s+{_COMPACT}")
_HOURLY = re.compile(r"\b(?:hourly|every hour|(?:in |la )?fiecare ora|orar)\b(?! \d)")


def _parse_interval(t: str, said: str) -> Optional[dict]:
    """``every 2h``, ``la fiecare 30 de minute``, ``hourly``; None for anything else."""
    match = _EVERY_SOME.search(re.sub(r"(\d) de (?=minut)", r"\1 ", t))
    if match:
        t = re.sub(r"(\d) de (?=minut)", r"\1 ", t)
        number, unit = match.group(1) or match.group(3), match.group(2) or match.group(4)
        found = _interval(int(number), "m" if unit[0] == "m" else "h")
    elif match := _HOURLY.search(t):
        found = {"ok": True, "cron": "0 * * * *", "description": "hourly"}
    elif match := re.search(r"\b(?:every minute|fiecare minut)\b", t):
        found = {"ok": True, "cron": "* * * * *", "description": "every minute"}
    else:
        return None
    return _leftover(t[:match.start()] + " " + t[match.end():], _FILLER, said) or found


def _parse_day(t: str, now: datetime, zone: tzinfo, said: str) -> dict:
    """A time with or without a day: one run when the day is one day, else a cron."""
    today = now.astimezone(zone).date()
    coming = ""

    def is_coming(match: re.Match) -> str:
        nonlocal coming
        coming = "evening" if match[1] else "coming night" if match[2] else "night"
        return " "

    rest = _COMING.sub(is_coming, t, count=1)
    rest = _THIS.sub(lambda m: f"azi {m[1] or m[2]}", rest, count=1)
    iso = _ISO.search(rest)
    day: date | dict | None = None
    if iso:
        without = rest[:iso.start()] + " " + rest[iso.end():]
        if iso.group(4) is not None:
            return _parse_iso(iso, without + (f" {coming}" if coming else ""), now, zone, said)
        rest = without
        try:
            day = date(*(int(part) for part in iso.groups()[:3]))
        except ValueError:
            return _refuse(f"{iso[0]} is not a real date", f"{iso[0]} nu este o dată reală")
    else:
        day, rest = _month_day(rest, today)
        if isinstance(day, dict):
            return day
    word = _DAY_WORD.search(rest)
    if word:
        rest = rest[:word.start()] + " " + rest[word.end():]
        named = today + timedelta(days=_IN_DAYS[word[1]])
        if day not in (None, named):
            return _refuse(f"{word[1]} is {named}, not {day}", f"{word[1]} este {named:%d.%m.%Y}, nu {day:%d.%m.%Y}")
        day = named
    if coming and day not in (None, today):
        return _refuse("that names two days. Say one.", "ai spus două zile. Spune una singură.")
    once = _ONCE.search(rest)
    rest = _ONCE.sub(" ", rest)
    rest = re.sub(r"\b(?:once|o data) (?:a|per|pe|every) (?=day|zi)", " ", rest)
    one_run = day is not None or bool(coming) or bool(once)

    time_said, rest, special = _hour(rest, coming)
    days, dow, rest = _weekdays(rest)
    unknown = _leftover(rest, _FILLER if one_run else _EVERY, said)
    if time_said is None:
        if unknown and (one_run or days or re.search(r"\d", rest)):
            return unknown
        if special:
            return special
        if iso:
            return _refuse("say the time too (e.g. '2026-10-01 09:00')", "spune și ora (de exemplu „2026-10-01 09:00”)")
        return (_no_time("'tomorrow at 9'", "„mâine la 9”") if one_run else _no_time("'at 7am', 'la 9'", "„la 9”, „la 21:30”"))
    if unknown:
        return unknown
    hour, minute = time_said
    if special["unclear"] and days and not one_run:
        return _refuse(f"{hour:02d}:{minute:02d} that night can be on two days. Say the day it falls on after midnight, "
                       f"such as 'every Saturday at {hour:02d}:{minute:02d}'.",
                       f"{hour:02d}:{minute:02d} în noaptea aceea poate fi în două zile. Spune ziua în care cade după miezul "
                       f"nopții, de exemplu „în fiecare sâmbătă la {hour:02d}:{minute:02d}”.")
    if special["unclear"] and (day is not None or days):
        return _refuse(f"{hour:02d}:{minute:02d} that night can be on two dates. Say the date, such as "
                       f"'{today + timedelta(days=2)} {hour:02d}:{minute:02d}'.",
                       f"{hour:02d}:{minute:02d} în noaptea aceea poate fi la două date. Spune data, de exemplu "
                       f"„{today + timedelta(days=2)} {hour:02d}:{minute:02d}”.")
    if one_run:
        if coming and days:
            day = today
        if len(days) > 1:
            return _refuse("that names several days for one run. Say one, or 'every …'.",
                           "ai spus mai multe zile pentru o singură rulare. Spune una sau „în fiecare …”.")
        if day is not None and days and day.isoweekday() % 7 != days[0]:
            weekday = day.isoweekday() % 7
            return _refuse(f"{day} is a {_DAY_NAMES_EN[weekday]}, not a {_DAY_NAMES_EN[days[0]]}",
                           f"{day:%d.%m.%Y} este {DAY_NAMES_RO[weekday]}, nu {DAY_NAMES_RO[days[0]]}")
        step = 0
        if day is None:
            ahead = (days[0] - today.isoweekday()) % 7 if days else 0
            step = 7 if days else 1 if once or special["early"] else 0
            day = today + timedelta(days=ahead)
        return _wall_time(datetime(day.year, day.month, day.day, hour, minute), now, zone, next_after=step)
    if len(days) == 1 and _ONE_WEEKDAY.search(t) and not _SAYS_EVERY.search(t) and "sâmbăta" not in said.lower():
        english, romanian = _DAY_NAMES_EN[days[0]], DAY_NAMES_RO[days[0]]
        return _refuse(f"once, or every week? Say 'once on {english} at {hour}:{minute:02d}' or "
                       f"'every {english} at {hour}:{minute:02d}'.",
                       f"o dată sau în fiecare săptămână? Spune „o dată {romanian} la {hour}:{minute:02d}” sau "
                       f"„în fiecare {romanian} la {hour}:{minute:02d}”.")
    label = ("weekdays" if dow == "1-5" else "weekends" if dow == "0,6" else ", ".join(_DAY_LABEL[d] for d in days)
             ) or "every day"
    return {"ok": True, "cron": f"{minute} {hour} * * {dow or '*'}", "description": f"{label} at {hour:02d}:{minute:02d}"}


def cron_in_romanian(cron: str) -> str:
    """The schedule a cron of this parser keeps, in words ("în fiecare zi la 21:00"); any other cron as it is."""
    match = re.fullmatch(r"(\d+) (\d+) \* \* (\*|1-5|[0-6](?:,[0-6])*)", cron)
    if match:
        minute, hour, dow = match.groups()
        names = ("zi" if dow == "*" else "zi de luni până vineri" if dow == "1-5"
                 else " și ".join(filter(None, (", ".join((names := [DAY_NAMES_RO[int(d)] for d in dow.split(",")])[:-1]), names[-1]))))
        return f"în fiecare {names} la {int(hour):02d}:{int(minute):02d}"
    match = re.fullmatch(r"(?:\*/(\d+) \*|0 (?:\*/(\d+)|(\*))) \* \* \*", cron)
    if match:
        minutes, hours, hourly = match.groups()
        if hourly or hours == "1":
            return "în fiecare oră"
        count, one, many = (minutes, "minut", "minute") if minutes else (hours, "oră", "ore")
        return f"în fiecare {one}" if count == "1" else f"la fiecare {count}{' de' if int(count) >= 20 else ''} {many}"
    return cron


def parse_schedule(text: str, *, now: Optional[datetime] = None, zone: Optional[tzinfo] = None) -> dict:
    """Parse *text* → {ok, cron, description}, a one-shot {ok, at, description}, or
    {ok: False, error, error_ro}. *now* and *zone* anchor one-shots (default: the clock and the
    local zone, which is also APScheduler's default)."""
    if not text or not text.strip():
        return _refuse("empty input", "nu ai spus când")
    t = _fold(text)
    zone = zone or _local_zone()
    now = (now or datetime.now(UTC)).astimezone(UTC).replace(microsecond=0)
    return _parse_delay(t, now, zone) or _parse_interval(t, text) or _parse_day(t, now, zone, text)
