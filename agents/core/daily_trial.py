"""The owner's daily trial: one row per task result, and the rule of docs/WORKSHOP_ROADMAP.md
applied to them (SW-01, SW-06).

The log is ``trial/daily.jsonl`` under the selected profile's data root, readable by its owner
alone. Every field is a number, a date, a name from a fixed list or a short label without
spaces, so no prompt or reply can be written into it. Nothing here logs, and the support
bundle does not read this file. Rows are never edited: a wrong one is withdrawn by a later
entry, and the report says how many were.
"""

from __future__ import annotations

import json
import re
import stat
from collections.abc import Iterable, Mapping
from datetime import UTC, date, datetime
from fractions import Fraction
from pathlib import Path

from agents.core import owner_clock

PRODUCTS = ("nerva", "other")
RESULTS = ("ok", "failed")
#: What blocks a task whatever else went well.
INCIDENTS = ("lost-edit", "wrong-profile", "disclosure", "duplicate-effect", "unexplained-delivery")
COUNTS = ("retries", "interventions", "lost_context", "wrong_destination")
IDENTITY = ("build", "profile", "model")
TRIAL_DAYS = 3
#: The task list of the roadmap; the report says so while the log holds fewer.
TRIAL_TASKS = 5

MAX_COUNT = 9999
MAX_AMOUNT = 999999
MAX_ENTRIES = 5000
_MAX_BYTES = 8 * 1024 * 1024
_TASK = re.compile(r"T[1-9][0-9]?")
_LABELS = {
    "build": re.compile(r"[A-Za-z0-9][A-Za-z0-9._+/:-]{0,63}"),
    "profile": re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}"),
    "model": re.compile(r"[A-Za-z0-9][A-Za-z0-9._+/:@-]{0,127}"),
    "input": re.compile(r"[a-z0-9][a-z0-9._-]{0,31}"),
}
_AMOUNT = re.compile(r"[0-9]{1,6}(?:\.[0-9]{1,4})?")
_DAY = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")
_RUN_KEYS = {"id", "kind", "recorded_at", "day", "task", "product", "result", "minutes", *COUNTS, "interrupted",
             *IDENTITY, "typed", "input", "cost", "incidents"}
_KEYS = {"run": _RUN_KEYS, "return_path": {"id", "kind", "recorded_at", "day", "task", "tested"},
         "withdrawn": {"id", "kind", "recorded_at", "target"}}


class TrialError(ValueError):
    """Why nothing was read or written, in words for the owner."""


# ── values ────────────────────────────────────────────────────────────────────


def task_id(value: str) -> str:
    text = value.strip().upper()
    if not _TASK.fullmatch(text):
        raise TrialError("a task is T1 to T99; keep what it stands for in your own notes")
    return text


def label(name: str, value: str) -> str:
    """A short name without spaces. A key or a password pasted here is refused, not kept."""
    from agents.core.settings_db import _looks_like_credential

    if not isinstance(value, str) or not _LABELS[name].fullmatch(value):
        kind = "lowercase letters" if name == "input" else "letters"
        raise TrialError(f"{name} takes one short name without spaces ({kind}, digits, dots and dashes), never a text")
    if _looks_like_credential(value):
        raise TrialError(f"{name} looks like a key or a sign-in, which this log does not keep")
    return value


def count(value: str) -> int:
    if not re.fullmatch(r"[0-9]{1,4}", value):
        raise TrialError(f"a whole number from 0 to {MAX_COUNT}")
    return int(value)


def amount(value: str) -> int | float:
    if not _AMOUNT.fullmatch(value):
        raise TrialError(f"a number from 0 to {MAX_AMOUNT}, with a dot for decimals")
    return float(value) if "." in value else int(value)


def day(value: str) -> str:
    """A day that has begun on the owner's clock, as YYYY-MM-DD."""
    try:
        found = date.fromisoformat(value) if _DAY.fullmatch(value) else None
    except ValueError:
        found = None
    if found is None:
        raise TrialError("a day is YYYY-MM-DD")
    if found > owner_clock.at().date():
        raise TrialError("that day has not come yet")
    return value


def today() -> str:
    return owner_clock.at().date().isoformat()


# ── the log ───────────────────────────────────────────────────────────────────


def log_path(environ: Mapping[str, str]) -> Path:
    from agents.core.local_profiles import status

    found = status(environ)
    if found["active"] != "default" and not found["exists"]:
        raise TrialError(f"there is no profile {found['active']!r} here. nerva profile create {found['active']} makes it")
    return Path(found["data_root"]) / "trial" / "daily.jsonl"


def _number(value: object, most: int, kinds: tuple[type, ...]) -> bool:
    return isinstance(value, kinds) and not isinstance(value, bool) and 0 <= value <= most


def _valid(entry: object) -> bool:
    if not isinstance(entry, dict) or set(entry) != _KEYS.get(str(entry.get("kind"))):
        return False
    if not _number(entry["id"], MAX_ENTRIES, (int,)) or not isinstance(entry["recorded_at"], str):
        return False
    if entry["kind"] == "withdrawn":
        return _number(entry["target"], MAX_ENTRIES, (int,))
    try:
        if not _DAY.fullmatch(entry["day"]) or not _TASK.fullmatch(entry["task"]):
            return False
        date.fromisoformat(entry["day"])
        if entry["kind"] == "return_path":
            return isinstance(entry["tested"], bool)
        named = all(_LABELS[name].fullmatch(entry[name]) for name in IDENTITY)
        return (named and entry["product"] in PRODUCTS and entry["result"] in RESULTS
                and _number(entry["minutes"], MAX_AMOUNT, (int, float))
                and (entry["cost"] is None or _number(entry["cost"], MAX_AMOUNT, (int, float)))
                and all(_number(entry[name], MAX_COUNT, (int,)) for name in COUNTS)
                and isinstance(entry["interrupted"], bool)
                and (entry["input"] is None or bool(_LABELS["input"].fullmatch(entry["input"])))
                and isinstance(entry["typed"], list) and isinstance(entry["incidents"], list)
                and set(entry["typed"]) <= set(IDENTITY) and set(entry["incidents"]) <= set(INCIDENTS))
    except (TypeError, ValueError):
        return False


def _read(path: Path) -> list[dict]:
    """Every entry, or a refusal that names the line: a report on half a log would be wrong."""
    try:
        info = path.lstat()
    except FileNotFoundError:
        return []
    if not stat.S_ISREG(info.st_mode) or info.st_size > _MAX_BYTES:
        raise TrialError(f"{path} is not a trial log. Move it away and try again")
    entries: list[dict] = []
    for number, line in enumerate(path.read_bytes().splitlines(), 1):
        try:
            entry = json.loads(line)
        except (ValueError, RecursionError):                # UnicodeDecodeError is a ValueError too
            entry = None
        if not _valid(entry) or entry["id"] != len(entries) + 1:
            raise TrialError(f"line {number} of {path} cannot be read, so nothing was counted or changed. "
                             "Correct that line, or move the file away to start a new log")
        entries.append(entry)
    return entries


def entries(environ: Mapping[str, str]) -> list[dict]:
    return _read(log_path(environ))


def _append(environ: Mapping[str, str], make) -> dict:
    from agents.core.extensions.store_lock import StoreLockError, locked_store
    from agents.core.persistence.private_file import atomic_private_write

    path = log_path(environ)
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    try:
        with locked_store(path):
            before = _read(path)
            if len(before) >= MAX_ENTRIES:
                raise TrialError(f"the log is full ({MAX_ENTRIES} entries). Move {path} away to start a new one")
            entry = {"id": len(before) + 1, "recorded_at": datetime.now(UTC).isoformat(timespec="seconds"), **make(before)}
            text = "".join(json.dumps(row, ensure_ascii=True) + "\n" for row in [*before, entry])
            atomic_private_write(path, lambda stage: stage.write_bytes(text.encode("ascii")))
    except StoreLockError:
        raise TrialError(f"the log's lock beside {path} could not be taken, so nothing was recorded") from None
    return entry


def record(environ: Mapping[str, str], run: Mapping[str, object]) -> dict:
    entry = {"kind": "run", **run}
    if not _valid({"id": 1, "recorded_at": "", **entry}):
        raise TrialError("that row is not complete, so nothing was recorded")
    return _append(environ, lambda _before: entry)


def record_return_path(environ: Mapping[str, str], task: str, on: str, tested: bool) -> dict:
    return _append(environ, lambda _before: {"kind": "return_path", "day": on, "task": task, "tested": tested})


def withdraw(environ: Mapping[str, str], target: int) -> dict:
    def make(before: list[dict]) -> dict:
        if target not in {row["id"] for row in standing(before)}:
            raise TrialError(f"there is no row #{target} in the log, or it was withdrawn before")
        return {"kind": "withdrawn", "target": target}

    return _append(environ, make)


def standing(found: Iterable[dict]) -> list[dict]:
    """The rows and return tests that were not withdrawn, oldest first."""
    found = list(found)
    gone = {row["target"] for row in found if row["kind"] == "withdrawn"}
    return [row for row in found if row["kind"] != "withdrawn" and row["id"] not in gone]


# ── the report ────────────────────────────────────────────────────────────────

#: Worst first. A task's verdict is the worst status among its clauses.
VERDICTS = ("blocked", "fails", "open", "decide", "holds")


def _mean(rows: list[dict], name: str) -> Fraction:
    return sum((Fraction(str(row[name])) for row in rows), Fraction(0)) / len(rows)


def _shown(value: Fraction) -> str:
    return f"{float(value):.2f}".rstrip("0").rstrip(".")


def _listed(values: Iterable[object]) -> str:
    return ", ".join(str(value) for value in values)


def _compared(name: str, mine: list[dict], base: list[dict]) -> tuple[bool, str]:
    """Whether Nerva needs more per run than the baseline. Per run, since one side may have more runs."""
    ours, theirs = _mean(mine, name), _mean(base, name)
    # Two different means can round to the same text; the sign keeps the sentence true then.
    sign = ">" if ours > theirs else "<" if ours < theirs else "="
    return ours > theirs, f"{_shown(ours)} per run {sign} {_shown(theirs)} on the other product"


def _same(name: str, mine: list[dict], base: list[dict]) -> tuple[str, str]:
    ours, theirs = ({str(row[name]).casefold() if row[name] else None for row in rows} for rows in (mine, base))
    if None in ours | theirs:
        return "decide", f"mismatch possible: not every run says which {name} it used"
    if ours == theirs and len(ours) == 1:
        return "ok", _listed(ours)
    return "decide", f"mismatch: nerva {_listed(sorted(ours))}; other {_listed(sorted(theirs))}"


def _task(task: str, days: list[str], mine: list[dict], base: list[dict], back: list[dict]) -> dict:
    clauses: list[dict] = []

    def say(clause: str, status: str, detail: str) -> None:
        clauses.append({"clause": clause, "status": status, "detail": detail})

    found = {name: [row for row in mine if name in row["incidents"]] for name in INCIDENTS}
    lost = [row for row in mine if row["wrong_destination"]]
    bad = [f"{name} (#{_listed(row['id'] for row in rows)})" for name, rows in found.items() if rows]
    bad += [f"wrong destination (#{_listed(row['id'] for row in lost)})"] if lost else []
    say("no incident", "blocked" if bad else "ok", _listed(bad) or "none recorded")

    failed = sorted({row["day"] for row in mine if row["result"] != "ok"})
    say("success every day", "fails" if failed else "ok" if mine else "open",
        f"failed on {_listed(failed)}" if failed else "every recorded run was ok" if mine else "no Nerva run yet")
    missing = [on for on in days if on not in {row["day"] for row in mine}]
    short = TRIAL_DAYS - len(days)
    gaps = ([f"nothing recorded on {_listed(missing)}"] if missing else []) + (
        [f"{len(days)} of {TRIAL_DAYS} trial days so far"] if short > 0 else [])
    say("all three days recorded", "open" if gaps else "ok", _listed(gaps) or _listed(days))

    if not mine or not base:
        say("baseline", "open", "nothing to compare: " + ("no run on the other product" if mine else "no Nerva run yet"))
    else:
        more, detail = _compared("interventions", mine, base)
        say("interventions", "fails" if more else "ok", detail)
    say("return path tested", "ok" if back and back[-1]["tested"] else "open",
        f"{'yes' if back[-1]['tested'] else 'no'}, {back[-1]['day']}" if back else "no")

    if mine and base:
        for name, clause in (("minutes", "time"), ("cost", "cost"), ("retries", "retries"), ("lost_context", "lost context")):
            blank = sum(row[name] is None for row in [*mine, *base])
            if blank:
                say(clause, "decide", f"not compared: {blank} of {len(mine) + len(base)} runs do not say (--cost 0 when free)")
                continue
            more, detail = _compared(name, mine, base)
            say(clause, "decide" if more else "ok", detail)
        for name in ("model", "input"):
            say(f"same {name}", *_same(name, mine, base))

    states = {clause["status"] for clause in clauses}
    verdict = next((name for name in VERDICTS if name in states), "holds")
    return {"task": task, "verdict": verdict, "return_path_tested": bool(back and back[-1]["tested"]),
            "clauses": clauses, "runs": {"nerva": _tally(mine), "other": _tally(base)}}


def _tally(rows: list[dict]) -> dict:
    """Counts and nothing else: this part also goes into the file made for sharing."""
    return {"runs": len(rows), "days": len({row["day"] for row in rows}),
            "ok": sum(row["result"] == "ok" for row in rows), "failed": sum(row["result"] != "ok" for row in rows),
            "interrupted": sum(row["interrupted"] for row in rows),
            **{name: sum(row[name] for row in rows) for name in COUNTS},
            "incidents": {name: sum(name in row["incidents"] for row in rows) for name in INCIDENTS}}


def report(found: list[dict], since: str | None = None) -> dict:
    """Per task, which clauses of the rule hold. *since* starts the trial at a day: earlier
    Nerva runs are left out and counted, runs on the other product always count as baseline.

    The trial days are the first three days with a Nerva run. Runs after them still count, so
    a late failure or incident is never outside the report."""
    rows = standing(found)
    runs = [row for row in rows if row["kind"] == "run"]
    ours = [row for row in runs if row["product"] == "nerva"]
    mine = [row for row in ours if since is None or row["day"] >= since]
    earlier = [row for row in ours if since is not None and row["day"] < since]
    base = [row for row in runs if row["product"] == "other"]
    days = sorted({row["day"] for row in mine})[:TRIAL_DAYS]
    tasks = sorted({row["task"] for row in rows}, key=lambda task: int(task[1:]))
    return {
        "days": days, "since": since,
        "left_out": {"runs": len(earlier), "with_incident": sum(bool(row["incidents"] or row["wrong_destination"])
                                                                for row in earlier)},
        "withdrawn": sum(row["kind"] == "withdrawn" for row in found),
        "typed": [row["id"] for row in mine if row["typed"]],
        "interrupted": [row["id"] for row in runs if row["interrupted"] and row not in earlier],
        "builds": {"nerva": sorted({row["build"] for row in mine}), "other": sorted({row["build"] for row in base})},
        "tasks": [_task(task, days, [row for row in mine if row["task"] == task],
                        [row for row in base if row["task"] == task],
                        [row for row in rows if row["kind"] == "return_path" and row["task"] == task])
                  for task in tasks],
    }


_SAID = {
    "blocked": "blocked by an incident", "fails": "the rule does not hold", "open": "open, not enough recorded yet",
    "decide": "nothing failed, and there are points you must decide", "holds": "the rule holds"}
_MARK = {"ok": "ok     ", "blocked": "BLOCKED", "fails": "FAILED ", "open": "open   ", "decide": "decide "}


def render(made: Mapping) -> str:
    if not made["tasks"]:
        return "No trial rows yet. Record one with nerva trial record.\n"
    lines = [f"Trial days: {_listed(made['days']) or 'none yet'}" + (f" (from {made['since']})" if made["since"] else ""),
             f"Builds: nerva {_listed(made['builds']['nerva']) or '-'}; other {_listed(made['builds']['other']) or '-'}"]
    left = made["left_out"]
    if left["runs"]:
        lines.append(f"Left out: {left['runs']} earlier Nerva run(s), {left['with_incident']} of them with an incident")
    if made["withdrawn"]:
        lines.append(f"Withdrawn entries, not counted: {made['withdrawn']} (nerva trial list --all shows them)")
    if made["typed"]:
        lines.append(f"Typed by hand, not read from the hub: #{_listed(made['typed'])}")
    if made["interrupted"]:
        lines.append(f"Interrupted runs, counted like the others: #{_listed(made['interrupted'])}")
    if len(made["tasks"]) < TRIAL_TASKS:
        lines.append(f"{len(made['tasks'])} of the roadmap's {TRIAL_TASKS} tasks are in the log")
    for task in made["tasks"]:
        lines += ["", f"{task['task']}: {_SAID[task['verdict']]}"]
        lines += [f"  {_MARK[clause['status']]}  {clause['clause']}: {clause['detail']}" for clause in task["clauses"]]
    return "\n".join([*lines, "", "This report only applies the rule. What you use for each task is your decision."]) + "\n"


COUNTS_KIND = "nerva-trial-counts"


def shareable(made: Mapping) -> dict:
    """The report without a date, amount, build, model, profile or label: counts and fixed words."""
    return {"kind": COUNTS_KIND, "version": 1, "trial_days": len(made["days"]), "withdrawn": made["withdrawn"],
            "left_out": dict(made["left_out"]),
            "tasks": {task["task"]: {
                "verdict": task["verdict"], "return_path_tested": task["return_path_tested"],
                "clauses": {clause["clause"]: clause["status"] for clause in task["clauses"]},
                **task["runs"]} for task in made["tasks"]}}


def write_shareable(path: Path, made: Mapping) -> None:
    """Write :func:`shareable` to *path*. Only an earlier file of this kind is replaced."""
    from agents.core.persistence.private_file import atomic_private_write

    if path.is_symlink() or path.exists():
        try:
            ours = (not path.is_symlink() and path.stat().st_size <= _MAX_BYTES
                    and json.loads(path.read_bytes()).get("kind") == COUNTS_KIND)
        except (OSError, ValueError, AttributeError):
            ours = False
        if not ours:
            raise TrialError(f"{path} exists and is not an earlier counts file, so it was left alone. Choose another name")
    text = json.dumps(shareable(made), indent=2) + "\n"
    atomic_private_write(path, lambda stage: stage.write_bytes(text.encode("ascii")))
