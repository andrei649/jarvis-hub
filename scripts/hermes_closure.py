#!/usr/bin/env python3
"""Say which of the 460 requirements left open on December 8 are closed, and on what evidence.

The December 8 audit (``docs/research/2026-12-08-hermes-audit.csv``) is frozen: its ratings and
acceptance sentences never change, and the Hermes ledger keeps its own statuses. This tool reads a
separate record, ``docs/research/2026-12-23-hermes-closure.csv``, with one row per requirement that
moved since then. BACKLOG.md asks for exactly that: a revision and a regression test, or a reason
for deferral, per distinct outcome.

    python scripts/hermes_closure.py stats
    python scripts/hermes_closure.py open --family HM-04
    python scripts/hermes_closure.py family HM-04    # what its backlog row still waits for
    python scripts/hermes_closure.py show H061
    python scripts/hermes_closure.py build            # rewrite the summary page and the families' rows in BACKLOG.md
    python scripts/hermes_closure.py build --check    # exit 1 when either is stale

States:
  closed    every clause of the acceptance sentence is demonstrated by the named test
  advanced  part of it is; ``still_open`` says which part is not
  owner     what remains needs the owner's hardware, account, money or decision
  excluded  what remains is ruled out by a recorded owner decision
A requirement without a row is as the audit left it.

A backlog family also owns the upstream changes (D01 to D45) and the documentation pages that the same review
said to compare. ``docs/research/2026-12-23-hermes-followups.csv`` has one row for each of them:
  covered     the named test shows what the check asks
  tracked     the named requirement asks for the same thing and decides it
  irrelevant  outside the product or its scope; the note says why
  held        the review itself left it for a separate scope decision
  open        not shown yet; the note says what is missing
Standard library only.
"""

from __future__ import annotations

import argparse
import csv
import re
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
AUDIT = ROOT / "docs" / "research" / "2026-12-08-hermes-audit.csv"
RECORD = ROOT / "docs" / "research" / "2026-12-23-hermes-closure.csv"
PAGE = ROOT / "docs" / "research" / "2026-12-23-hermes-closure.md"
BACKLOG = ROOT / "BACKLOG.md"
#: The line of a family's backlog row that this tool writes. The box in front of the row follows it too.
RECORD_LINE = "  **Record:** "
#: Where the owner finds the steps of the requirements that wait for them.
OWNER_STEP = "docs/OWNER_TASKS.md#step-hermes-requirements"
FIELDS = ("id", "state", "what_holds", "still_open", "test", "owner_steps", "revision")
STATES = ("closed", "advanced", "owner", "excluded")
PRIORITIES = ("P0", "P1", "P2")
CHANGES = ROOT / "docs" / "research" / "2026-12-08-hermes-changes.csv"
OLYMPUS = ROOT / "docs" / "research" / "2026-12-09-hermes-olympus.md"
PAGES = ROOT / "docs" / "research" / "2026-12-08-hermes-pages.csv"
FOLLOWUPS = ROOT / "docs" / "research" / "2026-12-23-hermes-followups.csv"
FOLLOWUP_FIELDS = ("id", "state", "test", "requirement", "note")
FOLLOWUP_STATES = ("covered", "tracked", "irrelevant", "held", "open")


def _rows(path: Path) -> list[dict[str, str]]:
    with path.open(encoding="utf-8", newline="") as handle:
        return list(csv.DictReader(handle))


def audit() -> dict[str, dict[str, str]]:
    """The requirements the December 8 audit left open, by ID."""
    return {row["id"]: row for row in _rows(AUDIT) if row["priority"] in PRIORITIES}


def record() -> dict[str, dict[str, str]]:
    rows = _rows(RECORD)
    out = {row["id"]: row for row in rows}
    if len(out) != len(rows):
        repeated = sorted(k for k, n in Counter(r["id"] for r in rows).items() if n > 1)
        raise SystemExit(f"{RECORD.name}: more than one row for {', '.join(repeated)}")
    return out


def due() -> dict[str, dict[str, str]]:
    """The upstream changes, by ID, and the documentation pages to compare, by path."""
    out = {row["id"]: {"family": row["backlog"], "kind": "change", "title": row["title"], "check": row["acceptance"],
                       "held": "yes" if row["action"] == "Hold" else ""} for row in _rows(CHANGES)}
    for line in OLYMPUS.read_text(encoding="utf-8").splitlines():
        cells = re.match(r"\| (D\d\d) · (HM-\d\d) \| (.*?) \| (.*) \|$", line.strip())
        if cells:
            title = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", cells[3])
            out[cells[1]] = {"family": cells[2], "kind": "change", "title": title, "check": cells[4], "held": ""}
    out.update({row["path"]: {"family": row["backlog"], "kind": "page", "title": Path(row["path"]).stem,
                              "check": row["next_check"], "held": ""}
                for row in _rows(PAGES) if row["decision"] == "compare"})
    return out


def followups() -> dict[str, dict[str, str]]:
    return {row["id"]: row for row in _rows(FOLLOWUPS)}


def _missing_test(reference: str) -> bool:
    """``tests/x.py::test_name`` or ``frontend/x.test.tsx > title``: is the file there, and the Python test in it?"""
    path, _, name = reference.partition("::")
    file = ROOT / path.split(" > ")[0].strip()
    if not file.is_file():
        return True
    name = name.split("[")[0].split("::")[-1].strip()
    return bool(name) and not re.search(rf"def {re.escape(name)}\(", file.read_text(encoding="utf-8"))


def followup_problems() -> list[str]:
    wanted, rows, known, found = due(), _rows(FOLLOWUPS), audit(), []
    seen = Counter(row["id"] for row in rows)
    found += [f"{rid}: {n} rows" for rid, n in seen.items() if n > 1]
    found += [f"{rid}: no row" for rid in wanted if rid not in seen]
    for row in rows:
        rid, state = row["id"], row["state"]
        if rid not in wanted:
            found.append(f"{rid}: not a change or page the review said to compare")
            continue
        if state not in FOLLOWUP_STATES:
            found.append(f"{rid}: unknown state {state!r}")
        if state != "covered" and not row["note"].strip():
            found.append(f"{rid}: {state}, but no note says why")
        if (state == "held") != bool(wanted[rid]["held"]):
            found.append(f"{rid}: only what the review held for a scope decision is held")
        if state == "tracked" and row["requirement"] not in known:
            found.append(f"{rid}: tracked by {row['requirement']!r}, which the audit did not leave open")
        tests = [t.strip() for t in row["test"].split(";") if t.strip()]
        if state == "covered" and not tests:
            found.append(f"{rid}: covered, but no test named")
        found += [f"{rid}: {t} does not exist" for t in tests if _missing_test(t)]
    return found


def family_left(family: str) -> list[str]:
    """What the family's backlog row still waits for, one line each. Empty: the row can be ticked."""
    rec, settled = record(), ("closed", "excluded")
    out = []
    for rid, row in audit().items():
        state = rec[rid]["state"] if rid in rec else "untouched"
        if row["backlog"] == family and state not in settled:
            out.append(f"{rid} {state}: {_cell(rec[rid]['still_open'] if rid in rec else row['acceptance'])}")
    rows = followups()
    for rid, item in due().items():
        row = rows.get(rid)
        if item["family"] != family or not row:
            continue
        if row["state"] == "open":
            out.append(f"{rid} open: {_cell(row['note'])}")
        elif row["state"] == "tracked":
            state = rec.get(row["requirement"], {}).get("state", "untouched")
            if state not in settled and audit()[row["requirement"]]["backlog"] != family:
                out.append(f"{rid} waits for {row['requirement']} ({state})")
    return out


def family_line(family: str) -> tuple[bool, str]:
    """If the family's backlog row can be ticked, and what its record line says."""
    rec, left = record(), [line.split(" ", 2)[:2] for line in family_left(family)]
    states = Counter(rec[rid]["state"] if rid in rec else "untouched" for rid, row in audit().items() if row["backlog"] == family)
    checks = sum(item["family"] == family for item in due().values())
    said = f"{states['closed']} of {states.total()} requirements closed, each by a test of its whole acceptance sentence"
    if states["excluded"]:
        said += f"; {states['excluded']} ruled out by a recorded decision"
    owner = [rid for rid, state in left if state == "owner:"]
    rest = [Path(rid).stem for rid, state in left if state != "owner:"]
    if rest:
        said += f". Still to do ({len(rest)}): {', '.join(rest)}"
    elif not left:
        said += f". {checks} upstream changes and pages compared, none left open" if checks else ""
    if owner:
        said += f". Waits for the owner: [{', '.join(owner)}]({OWNER_STEP})" if not rest else f". For the owner: {', '.join(owner)}"
    return not left, f"{said} ([record](docs/research/{PAGE.name}))."


def backlog() -> str:
    """BACKLOG.md with the box and the record line of each family's row as the record has them."""
    out: list[str] = []
    lines = BACKLOG.read_text(encoding="utf-8").splitlines(keepends=True)
    families = {row["backlog"] for row in audit().values()}
    for number, line in enumerate(lines):
        row = re.match(r"- \[[ xX]\] (\*\*(HM-\d\d)\b.*)", line, re.S)
        if row and row[2] in families:
            done, said = family_line(row[2])
            out += [f"- [{'x' if done else ' '}] {row[1]}", f"{RECORD_LINE}{said}\n"]
        elif not line.startswith(RECORD_LINE):
            out.append(line)
        elif not re.match(r"- \[[ xX]\] \*\*HM-\d\d\b", lines[number - 1]):
            raise SystemExit(f"BACKLOG.md:{number + 1}: a record line belongs directly below the first line of a family's row")
    return "".join(out)


def problems() -> list[str]:
    """Everything that would make a row untrue or unreadable."""
    known, found = audit(), []
    for rid, row in record().items():
        if rid not in known:
            found.append(f"{rid}: not one of the requirements the audit left open")
        if row["state"] not in STATES:
            found.append(f"{rid}: unknown state {row['state']!r}")
        if not row["what_holds"].strip() and row["state"] in ("closed", "advanced"):
            found.append(f"{rid}: says nothing about what now holds")
        if row["state"] == "closed" and row["still_open"].strip():
            found.append(f"{rid}: closed, yet something is still open")
        if row["state"] != "closed" and not row["still_open"].strip():
            found.append(f"{rid}: {row['state']}, but does not say what is open")
        if row["state"] == "owner" and not row["owner_steps"].strip():
            found.append(f"{rid}: waits for the owner without saying what to do")
        if row["state"] in ("closed", "advanced"):
            tests = [t for t in row["test"].split() if t]
            if not tests:
                found.append(f"{rid}: no test named")
            found += [f"{rid}: {t} does not exist" for t in tests if not (ROOT / t).is_file()]
    return found


def tally() -> dict[str, Counter]:
    """Counts per backlog family and per priority: total, each state, and untouched."""
    rec, out = record(), {}
    for rid, row in audit().items():
        state = rec[rid]["state"] if rid in rec else "untouched"
        for key in (row["backlog"], row["priority"], "all"):
            out.setdefault(key, Counter()).update(("total", state))
    return out


def _cell(text: str) -> str:
    return " ".join(text.split()).replace("|", "\\|")


def _followup_lines(names: dict[str, str]) -> list[str]:
    wanted, rows, rec = due(), followups(), record()
    counts: dict[str, Counter] = {}
    for rid, item in wanted.items():
        for key in (item["family"], item["kind"], "all"):
            counts.setdefault(key, Counter()).update(("total", rows[rid]["state"]))
    total = counts["all"]
    lines = [
        "", "## Upstream changes and documentation pages", "",
        f"The same review listed {counts['change']['total']} upstream changes and {counts['page']['total']} documentation pages to compare. "
        f"For **{total['covered']}** a test shows what the check asks. {total['tracked']} ask for the same thing as a requirement above and are "
        f"decided there, {total['irrelevant']} are outside the product or its scope, {total['held']} were held by the review for a separate scope "
        f"decision and **{total['open']} are still open**. Every row, with its test or reason, is in "
        "[the follow-up record](2026-12-23-hermes-followups.csv).", "",
        "| Backlog family | Changes and pages | Shown by a test | Decided by a requirement | Out of scope | Held | Open | Family finished |",
        "| --- | ---: | ---: | ---: | ---: | ---: | ---: | --- |",
    ]
    for family in sorted(names):
        count = counts.get(family, Counter())
        left = len(family_left(family))
        cells = " | ".join(str(count[k]) for k in ("total", *FOLLOWUP_STATES))
        lines.append(f"| {family} · {names[family]} | {cells} | {f'no, {left} left' if left else 'yes'} |")
    still = [rid for rid in wanted if rows[rid]["state"] == "open"]
    if still:
        lines += ["", "### Changes and pages still open", "", "| Check | Family | What is missing |", "| --- | --- | --- |"]
        lines += [f"| {_cell(rid.removeprefix('website/docs/'))} · {_cell(wanted[rid]['title'])[:90]} | {wanted[rid]['family']} | {_cell(rows[rid]['note'])} |"
                  for rid in still]
    changes = [rid for rid in wanted if wanted[rid]["kind"] == "change" and rows[rid]["state"] != "open"]
    if changes:
        lines += ["", "### Upstream changes that are settled or decided elsewhere", "", "| Change | State | Test, requirement or reason |", "| --- | --- | --- |"]
    for rid in sorted(changes):
        row = rows[rid]
        first = row["test"].split(";")[0].split("::")[0].split(" > ")[0].strip()
        proof = f"[{Path(first).name}](../../{first})" if first else _cell(row["note"])
        if row["state"] == "tracked":
            proof = f"{row['requirement']} ({rec.get(row['requirement'], {}).get('state', 'untouched')})"
        lines.append(f"| {rid} · {_cell(wanted[rid]['title'])[:90]} | {row['state']} | {proof} |")
    return lines


def page() -> str:
    known, rec, counts = audit(), record(), tally()
    total = counts["all"]
    lines = [
        "# Requirements closed since December 8",
        "",
        "Generated by `python scripts/hermes_closure.py build` from "
        "[the closure record](2026-12-23-hermes-closure.csv). The "
        "[December 8 audit](2026-12-08-hermes-audit.csv) keeps its ratings and acceptance sentences unchanged.",
        "",
        f"Of the {total['total']} requirements the audit left open, **{total['closed']} are closed**: a test "
        "demonstrates every clause of the acceptance sentence and a second reviewer tried to break it. "
        f"{total['advanced']} have moved but keep an open part, {total['owner']} wait for a step only the owner "
        f"can take, {total['excluded']} are ruled out by a recorded decision and {total['untouched']} are as the audit left them.",
        "",
        "| Priority | Left open | Closed | Moved, part open | Waits for the owner | Ruled out | Untouched |",
        "| --- | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]
    def cells(count: Counter) -> str:
        return " | ".join(str(count[k]) for k in ("total", *STATES, "untouched"))
    lines += [f"| {p} | {cells(counts[p])} |" for p in PRIORITIES]
    lines += ["", "| Backlog family | Left open | Closed | Moved, part open | Waits for the owner | Ruled out | Untouched |",
              "| --- | ---: | ---: | ---: | ---: | ---: | ---: |"]
    names = {row["backlog"]: row["family"] for row in known.values()}
    lines += [f"| {f} · {names[f]} | {cells(counts[f])} |" for f in sorted(names)]
    lines += _followup_lines(names)
    for title, state, head, body in (
        ("Closed", "closed", "| Requirement | What now holds |", lambda r: _cell(r["what_holds"])),
        ("Moved, with a part still open", "advanced", "| Requirement | What now holds | Still open |",
         lambda r: f"{_cell(r['what_holds'])} | {_cell(r['still_open'])}"),
        ("Waiting for the owner", "owner", "| Requirement | What is open | What to do |",
         lambda r: f"{_cell(r['still_open'])} | {_cell(r['owner_steps'])}"),
        ("Ruled out", "excluded", "| Requirement | What is not built, and why |", lambda r: _cell(r["still_open"])),
    ):
        chosen = [rec[rid] for rid in sorted(rec) if rec[rid]["state"] == state]
        if not chosen:
            continue
        lines += ["", f"## {title}", "", head, "| --- |" + " --- |" * (head.count("|") - 2)]
        for row in chosen:
            first = row["test"].split()[0] if row["test"].split() else ""
            label = f"[{row['id']}](../../{first})" if first else row["id"]
            lines.append(f"| {label} · {_cell(known[row['id']]['name'])[:110]} | {body(row)} |")
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("stats", help="counts per priority and per backlog family")
    listing = sub.add_parser("open", help="requirements that are not closed yet, one line each")
    listing.add_argument("--family", help="only one backlog family, for example HM-04")
    listing.add_argument("--priority", choices=PRIORITIES)
    one = sub.add_parser("family", help="what a backlog family still waits for; empty when its row can be ticked")
    one.add_argument("id")
    shown = sub.add_parser("show", help="one requirement, change or page: what it asks, state, evidence")
    shown.add_argument("id")
    build = sub.add_parser("build", help="rewrite the summary page and the families' rows in BACKLOG.md")
    build.add_argument("--check", action="store_true", help="only report whether both are current")
    args = parser.parse_args(argv)
    known, rec = audit(), record()
    if args.command == "stats":
        for key, count in sorted(tally().items()):
            print(f"{key:6} " + "  ".join(f"{k} {count[k]}" for k in ("total", *STATES, "untouched")))
    elif args.command == "open":
        for rid, row in known.items():
            state = rec[rid]["state"] if rid in rec else "untouched"
            if state == "closed" or args.family not in (None, row["backlog"]) or args.priority not in (None, row["priority"]):
                continue
            rest = rec[rid]["still_open"] if rid in rec else row["acceptance"]
            print(f"{rid} {row['priority']} {row['backlog']} {state}: {_cell(rest)[:200]}")
    elif args.command == "family":
        left = family_left(args.id.upper())
        print("\n".join(line[:260] for line in left) if left else f"{args.id.upper()}: nothing left")
    elif args.command == "show" and args.id in due():
        item = due()[args.id]
        print(f"{args.id} · {item['title']} ({item['family']})\ncheck: {item['check']}")
        for key, value in (followups().get(args.id) or {}).items():
            if key != "id" and value.strip():
                print(f"{key}: {value}")
    elif args.command == "show":
        rid = args.id.upper()
        if rid not in known:
            print(f"{rid} is not one of the requirements the audit left open", file=sys.stderr)
            return 2
        print(f"{rid} · {known[rid]['name']}\nacceptance: {known[rid]['acceptance']}")
        for key in FIELDS[1:]:
            if rid in rec and rec[rid][key].strip():
                print(f"{key.replace('_', ' ')}: {rec[rid][key]}")
        if rid not in rec:
            print("state: untouched since the audit")
    else:
        bad = problems() + followup_problems()
        if bad:
            print("\n".join(bad), file=sys.stderr)
            return 1
        stale = {path: text for path, text in ((PAGE, page()), (BACKLOG, backlog()))
                 if not path.exists() or path.read_text(encoding="utf-8") != text}
        for path, text in stale.items():
            if args.check:
                print(f"{path.relative_to(ROOT)} is stale: run python scripts/hermes_closure.py build", file=sys.stderr)
            else:
                path.write_text(text, encoding="utf-8", newline="\n")
                print(f"wrote {path.relative_to(ROOT)}")
        return 1 if args.check and stale else 0
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except BrokenPipeError:  # piped into head
        sys.stderr.close()
