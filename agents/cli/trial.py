"""``nerva trial`` (SW-01, SW-06): the owner's own record of the daily trial, and the report on it.

Everything stays in this process and in the selected profile's folder. The one thing asked of a
hub is what it runs, so that a Nerva row names its build, its profile and its configured model.
"""

from __future__ import annotations

import argparse
from collections.abc import Callable
from pathlib import Path
from typing import Any

from agents.core import daily_trial

from .client import HubError

_TYPED = "--build, --used-profile and --model"


def _checked(check: Callable[[str], Any]) -> Callable[[str], Any]:
    def parse(value: str) -> Any:
        try:
            return check(value)
        except daily_trial.TrialError as exc:
            raise argparse.ArgumentTypeError(str(exc)) from None
    return parse


def register_parser(verbs: Any) -> None:
    trial = verbs.add_parser("trial", help="record the daily trial of Nerva beside another assistant, and report on it")
    ops = trial.add_subparsers(dest="action", required=True, metavar="action")
    task, count, day = _checked(daily_trial.task_id), _checked(daily_trial.count), _checked(daily_trial.day)

    run = ops.add_parser(
        "record", help="add the result of one task",
        description="Adds one row to the trial log in this profile's folder. It keeps numbers, dates and short names, "
                    "never what you asked or what was answered. For Nerva the build, profile and model come from the "
                    "running hub; for the other product you type them.")
    run.add_argument("--task", type=task, required=True, metavar="T1", help="T1 to T99")
    run.add_argument("--product", choices=daily_trial.PRODUCTS, required=True)
    run.add_argument("--result", choices=daily_trial.RESULTS, required=True)
    run.add_argument("--minutes", type=_checked(daily_trial.amount), required=True, metavar="N")
    for name, what in (("retries", "times you asked again"), ("interventions", "times you had to step in by hand"),
                       ("lost-context", "times it lost something it had been told"),
                       ("wrong-destination", "results that went to the wrong place")):
        run.add_argument(f"--{name}", type=count, required=True, metavar="N", help=what)
    run.add_argument("--interrupted", action="store_true", help="this run was interrupted on purpose or by accident")
    run.add_argument("--incident", action="append", choices=daily_trial.INCIDENTS, default=[],
                     help="repeat for several; any of them on Nerva blocks the task")
    run.add_argument("--input", type=_checked(lambda value: daily_trial.label("input", value)), metavar="NAME",
                     help="a short name for the input used, such as synthetic-a; the same name on both products")
    run.add_argument("--cost", type=_checked(daily_trial.amount), metavar="N",
                     help="what the run cost, in the one currency you use for the whole trial; 0 when free")
    run.add_argument("--day", type=day, metavar="YYYY-MM-DD", help="the day of the run (default: today)")
    for flag, name in (("--build", "build"), ("--used-profile", "profile"), ("--model", "model")):
        run.add_argument(flag, dest=f"used_{name}", metavar="NAME",
                         type=_checked(lambda value, name=name: daily_trial.label(name, value)),
                         help=f"the {name}: needed for the other product; for Nerva when the hub cannot say"
                              + (", or when the task ran on another than its configured one" if name == "model" else ""))

    back = ops.add_parser("return-path", help="note whether going back to the earlier assistant was tried and worked")
    back.add_argument("--task", type=task, required=True, metavar="T1")
    back.add_argument("--tested", choices=("yes", "no"), required=True)
    back.add_argument("--day", type=day, metavar="YYYY-MM-DD", help="default: today")

    remove = ops.add_parser("remove", help="withdraw a wrong entry; it stays in the log, marked, and no longer counts")
    remove.add_argument("row", type=count, metavar="ROW", help="its number in nerva trial list")

    rows = ops.add_parser("list", help="show the recorded rows")
    rows.add_argument("--all", action="store_true", help="also the withdrawn ones")

    made = ops.add_parser(
        "report", help="say for each task whether the roadmap's rule holds, and which clause does not",
        description="Applies the rule in docs/WORKSHOP_ROADMAP.md to the recorded rows. It makes no decision.")
    made.add_argument("--from", dest="since", type=day, metavar="YYYY-MM-DD",
                      help="start of the trial: earlier Nerva runs are left out and counted, the baseline stays")
    made.add_argument("--counts", type=Path, metavar="FILE",
                      help="also write counts only (no dates, names, models or amounts), safe to put in a repository")
    for parser in (run, back, rows, made):
        parser.add_argument("--json", action="store_true")


def _running(ctx: Any) -> dict[str, str | None]:
    """What the hub says it runs. A value it does not give, or not as a short name, is None."""
    client = ctx.client()
    runtime, status = client.get("/api/status/runtime"), client.get("/status")
    if not isinstance(runtime, dict) or not isinstance(status, dict):
        raise HubError(0, "its answer was not understood")
    build = "+".join(part for part in (status.get("version"), runtime.get("startup_revision"))
                     if isinstance(part, str) and part)
    if runtime.get("startup_revision") != runtime.get("checkout_revision"):
        ctx.err.write("The files on disk are not the build that is running. This row names the running one.\n")
    said = {"build": build, "profile": runtime.get("profile"),
            "model": status.get("configured_model") or status.get("loaded_model")}
    for name, value in said.items():
        try:
            said[name] = daily_trial.label(name, value)
        except daily_trial.TrialError:
            said[name] = None
    return said


def _identity(ns: argparse.Namespace, ctx: Any) -> tuple[dict[str, str], list[str]]:
    """Build, profile and model of the row, and which of them the owner typed for a Nerva run."""
    typed = {name: getattr(ns, f"used_{name}") for name in daily_trial.IDENTITY}
    if ns.product == "other":
        if None in typed.values():
            raise daily_trial.TrialError(f"for the other product, type {_TYPED}")
        return typed, []
    try:
        said = _running(ctx)
    except HubError as exc:
        if None in typed.values():
            if exc.status in (401, 403):
                raise
            raise daily_trial.TrialError(
                f"the hub did not say what it runs ({exc.reason}). Start it and record again, or type {_TYPED}") from None
        return typed, list(daily_trial.IDENTITY)
    from agents.core.local_profiles import status

    chosen = status(ctx.environ)["active"]
    if said["profile"] not in (None, chosen):
        raise daily_trial.TrialError(
            f"the hub runs the profile {said['profile']!r} and this command writes to {chosen!r}. "
            f"Use nerva -p {said['profile']} trial record")
    unknown = [name for name in daily_trial.IDENTITY if said[name] is None and typed[name] is None]
    if unknown:
        flags = ", ".join({"profile": "--used-profile"}.get(name, f"--{name}") for name in unknown)
        raise daily_trial.TrialError(f"the hub does not name its {', '.join(unknown)} in a form this log keeps. Type {flags}")
    by_hand = [name for name, value in typed.items() if value is not None and value != said[name]]
    for name in by_hand:
        if said[name] is not None:
            ctx.err.write(f"The hub says {name} {said[name]}. This row keeps what you typed, and says so.\n")
    asked = [name for name in daily_trial.IDENTITY if typed[name] is None]
    if asked and ns.day not in (None, daily_trial.today()):
        ctx.err.write(f"Read from the hub as it runs now, not on {ns.day}: {', '.join(asked)}. "
                      "If it ran something else that day, withdraw this row and type what it was.\n")
    return {name: typed[name] or said[name] for name in daily_trial.IDENTITY}, by_hand


def _line(row: dict, gone: set[int] = frozenset()) -> str:
    head = f"#{row['id']}  {row['day']}  {row['task']}  "
    if row["kind"] == "return_path":
        text = f"return path tested: {'yes' if row['tested'] else 'no'}"
    else:
        notes = [*(["interrupted"] if row["interrupted"] else []), *row["incidents"],
                 *([f"input {row['input']}"] if row["input"] else []),
                 *([f"cost {row['cost']}"] if row["cost"] is not None else []),
                 *([f"typed: {', '.join(row['typed'])}"] if row["typed"] else [])]
        text = (f"{row['product']}  {row['result']}  {row['minutes']} min  retries {row['retries']}  "
                f"interventions {row['interventions']}  lost context {row['lost_context']}  "
                f"wrong destination {row['wrong_destination']}  {row['build']}  {row['profile']}  {row['model']}"
                + (f"  ({'; '.join(notes)})" if notes else ""))
    return head + text + ("  [withdrawn]" if row["id"] in gone else "")


def _record(ns: argparse.Namespace, ctx: Any) -> dict:
    daily_trial.log_path(ctx.environ)                      # a profile that is not there: before the hub is asked
    identity, by_hand = _identity(ns, ctx)
    return daily_trial.record(ctx.environ, {
        "day": ns.day or daily_trial.today(), "task": ns.task, "product": ns.product, "result": ns.result,
        "minutes": ns.minutes, **{name: getattr(ns, name) for name in daily_trial.COUNTS},
        "interrupted": ns.interrupted, **identity, "typed": by_hand, "input": ns.input, "cost": ns.cost,
        "incidents": list(dict.fromkeys(ns.incident))})


def _list(ns: argparse.Namespace, ctx: Any) -> None:
    found = daily_trial.entries(ctx.environ)
    gone = {row["target"] for row in found if row["kind"] == "withdrawn"}
    rows = [row for row in found if row["kind"] != "withdrawn" and (ns.all or row["id"] not in gone)]
    if ns.json:
        ctx.dump([{**row, "withdrawn": row["id"] in gone} for row in rows])
        return
    for row in rows:
        ctx.say(_line(row, gone))
    if not rows:
        ctx.say("No trial rows yet. Record one with nerva trial record.")


def _report(ns: argparse.Namespace, ctx: Any) -> None:
    made = daily_trial.report(daily_trial.entries(ctx.environ), ns.since)
    if ns.counts:
        daily_trial.write_shareable(ns.counts, made)
    ctx.dump(made) if ns.json else ctx.out.write(daily_trial.render(made))
    if ns.counts:
        ctx.err.write(f"counts only: {ns.counts}\n")


def run(ns: argparse.Namespace, ctx: Any) -> int:
    from .nerva import EXIT_FAILED, EXIT_OK, EXIT_USAGE

    try:
        if ns.action == "list":
            _list(ns, ctx)
        elif ns.action == "report":
            _report(ns, ctx)
        elif ns.action == "remove":
            daily_trial.withdraw(ctx.environ, ns.row)
            ctx.say(f"withdrawn: #{ns.row}. It no longer counts; nerva trial list --all still shows it.")
        else:
            row = _record(ns, ctx) if ns.action == "record" else daily_trial.record_return_path(
                ctx.environ, ns.task, ns.day or daily_trial.today(), ns.tested == "yes")
            ctx.dump(row) if ns.json else ctx.say(f"recorded {_line(row)}")
    except ValueError as exc:                              # a TrialError, or a profile that cannot be used
        ctx.err.write(f"{exc}\n")
        return EXIT_USAGE
    except (OSError, RuntimeError) as exc:
        ctx.err.write(f"trial {ns.action} failed: {exc}\n")
        return EXIT_FAILED
    return EXIT_OK
