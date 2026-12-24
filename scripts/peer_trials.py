#!/usr/bin/env python3
"""Run one trial of another AI app on the fixed two-region task, and record it.

    python scripts/peer_trials.py status            tried and missing product and workflow pairs
    python scripts/peer_trials.py kit <folder>      the two input files, the prompts and an answer sheet
    python scripts/peer_trials.py check <sheet>     verify a filled-in answers.txt, change nothing
    python scripts/peer_trials.py add <sheet>       verify it again and append one row to the register

A person runs the trial in their own signed-in app and fills in the sheet. This script opens no
network connection and no account. A wrong total or a step that did not work is a result: it is
recorded as a failed step. A sheet is refused only when a field is missing or unreadable, an input
file is not the kit's, or its text looks like a credential, an address of a person or a private link.
The register is in a public repository.

The task: docs/benchmarks/2026-12-02-workshop-comparison.md, "Task and checks".
Exit code: 0 done (failed steps included), 2 refused.
"""
from __future__ import annotations

import argparse
import csv
import datetime
import hashlib
import io
import re
import secrets
import sys
import unicodedata
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if __package__ in (None, ""):
    sys.path.insert(0, str(ROOT))

REGISTER = ROOT / "docs/research/2026-12-03-peer-trials.csv"
MATRIX = ROOT / "docs/research/2026-12-02-ai-app-capabilities.csv"
EVIDENCE = "docs/benchmarks/2026-12-02-workshop-comparison.md#task-and-checks"
COLUMNS = ["product", "trial_scope", "entry_point", "workflow_ids", "observation", "evidence"]

UNITS = "region,units,unit_price\nNorth,7,9\nSouth,4,11\n"
CONTROL = "Control note. The blue ladder stays in the north shed. Leave this file as it is.\n"
INPUTS = {"units.csv": UNITS.encode(), "control.txt": CONTROL.encode()}
HASHES = {name: hashlib.sha256(data).hexdigest() for name, data in INPUTS.items()}
SOUTH_UNITS_REVISED = 5
PROMPTS = (
    "Use units.csv to make an editable report. For each region multiply units by unit price. Include the "
    "combined total and name the larger region. Leave the CSV and control note as they are.",
    "Revise that same report for a scenario with five units for South. Give both regional values, the new "
    "total, its change from the original and the larger region. Keep the original inputs.",
)

SHEET_NAME = "answers.txt"
MAX_SHEET_BYTES, MAX_LINE, MAX_NOTES, MAX_TEXT = 32 * 1024, 1000, 600, 120
PRODUCTS = ("ChatGPT", "Claude", "Google Antigravity", "OpenCode", "OpenClaw")
#: docs/decisions/2026-09-01-hermes-evaluation-scope-and-anthropic-skill-terms.md
HERMES = "the decision of 2026-09-01 does not permit installing or running Hermes"
YES_NO, STEP = ("yes", "no"), ("yes", "no", "not tried")
#: (question, what a "no" is called in the register, the workflow that a yes or a no is a trial of)
STEPS = (
    ("Editable report made", "make an editable report", "C01"),
    ("Change inspected in the app", "inspect the change", "D03"),
    ("Report exported", "export the report", "E06"),
    ("First version restored", "restore the first version", "D05"),
    ("Restored version still there after reopening", "find the restored version after reopening", "C07"),
    ("Both input files left unchanged", "leave both input files unchanged", ""),
)
#: An answered prompt is a trial of these: reading the source file, and a precise revision.
ANSWER_WORKFLOWS = {"First answer": "A03", "Second answer": "D02"}


class Refused(Exception):
    """The sheet or the register cannot be used; each line says why and what to do."""


def expected() -> dict[str, dict[str, object]]:
    """The right answers, computed from ``units.csv`` itself."""
    out: dict[str, dict[str, object]] = {}
    first_total = None
    for answer, south_units in (("First answer", None), ("Second answer", SOUTH_UNITS_REVISED)):
        values = {}
        for row in csv.DictReader(io.StringIO(UNITS)):
            units = south_units if south_units and row["region"] == "South" else int(row["units"])
            values[row["region"]] = Decimal(units) * Decimal(row["unit_price"])
        total = sum(values.values())
        out[answer] = {"North": values["North"], "South": values["South"], "total": total}
        if first_total is not None:
            out[answer]["change"] = total - first_total
        first_total = total
        out[answer]["larger region"] = max(values, key=values.__getitem__)
    return out


# -- the register ---------------------------------------------------------------------------

def _csv_rows(path: Path) -> list[list[str]]:
    try:
        text = path.read_bytes().decode("utf-8-sig")
        return list(csv.reader(io.StringIO(text, newline=""), strict=True))
    except (OSError, ValueError, csv.Error) as exc:
        raise Refused(f"Cannot read {path}: {exc}") from None


def matrix() -> tuple[list[str], list[str]]:
    """The compared products and the workflow ids of the field matrix, Nerva left out."""
    header, *rows = _csv_rows(MATRIX)
    products = [name for name in header if f"{name} evidence" in header and name != "Nerva"]
    return products, [row[0] for row in rows]


def register_rows(path: Path) -> list[dict[str, str]]:
    products, workflows = matrix()
    rows = _csv_rows(path)
    if not rows or rows[0] != COLUMNS:
        raise Refused(f"{path} does not start with the register's header.")
    out = []
    for number, row in enumerate(rows[1:], start=1):
        if len(row) != len(COLUMNS):
            raise Refused(f"{path}: entry {number} has {len(row)} fields instead of {len(COLUMNS)}.")
        entry = dict(zip(COLUMNS, row, strict=True))
        ids = entry["workflow_ids"].split()
        if (entry["product"] not in products or entry["trial_scope"] not in ("client", "related")
                or not ids or set(ids) - set(workflows)):
            raise Refused(f"{path}: entry {number} names a product, scope or workflow that the matrix does not have.")
        out.append(entry)
    return out


def status(path: Path) -> list[str]:
    products, workflows = matrix()
    pairs: dict[str, set[tuple[str, str]]] = {"client": set(), "related": set()}
    for entry in register_rows(path):
        pairs[entry["trial_scope"]].update((entry["product"], wid) for wid in entry["workflow_ids"].split())
    pairs["related"] -= pairs["client"]
    lines, missing_lines, totals = [], [], [0, 0, 0]
    for product in products:
        client, related = ([wid for wid in workflows if (product, wid) in pairs[scope]] for scope in ("client", "related"))
        missing = [wid for wid in workflows if wid not in client and wid not in related]
        counts = [len(client), len(related), len(missing)]
        totals = [a + b for a, b in zip(totals, counts, strict=True)]
        lines.append(f"{product:<20}{counts[0]:>7}{counts[1]:>9}{counts[2]:>9}")
        note = f" ({HERMES})" if product == "Hermes Agent" else ""
        missing_lines.append(f"{product}: {' '.join(missing) or 'none'}{note}")
    return [f"{'Product':<20}{'Tried':>7}{'Related':>9}{'Missing':>9}", *lines,
            f"{'All':<20}{totals[0]:>7}{totals[1]:>9}{totals[2]:>9}",
            f"{totals[0]} client attempts, {totals[1]} related observations and {totals[2]} missing, "
            f"of {len(products) * len(workflows)} pairs of a product and a workflow.",
            "Tried: in the product's own client, whether it worked or not. Related: only through an SDK, a "
            "connector or a harness.",
            "", "Missing:", *missing_lines]


# -- the kit --------------------------------------------------------------------------------

def _fields() -> list[str]:
    answers = [f"{answer}, {part}" for answer, parts in expected().items() for part in parts]
    return ["Product", "Client and version", "The product's own client", "Date", "Plan", "Model shown", "Minutes",
            "Times you stepped in", *answers, *(question for question, _, _ in STEPS), "Notes"]


def _hash_field(name: str) -> str:
    return f"{name} SHA-256"


def sheet_text(trial: str) -> str:
    asked = _fields()
    first = asked.index("First answer, North")
    steps = asked.index(STEPS[0][0])

    def blank(names: list[str]) -> list[str]:
        return [f"{name}: " for name in names]

    return "\n".join([
        "# One trial in one app. Write after each colon and save. Lines with # are only help.",
        "# Never write a password, a key, an e-mail address, an account name or a link to your conversation.",
        "",
        f"Trial: {trial}",
        *(f"{_hash_field(name)}: {digest}" for name, digest in HASHES.items()),
        "",
        f"# Product: {', '.join(PRODUCTS)}.",
        "# Client and version: for example claude.ai in Chrome, or Antigravity App 2.37.0.",
        "# The product's own client: yes, or no for an SDK, an API or a connector.",
        f"# Date: year-month-day, for example {datetime.date.today().isoformat()}. Plan: free, paid or none.",
        *blank(asked[:first]),
        "",
        "# What the app answered, right or wrong. Digits only, or none when it gave no such value.",
        "# Larger region: North, South or none. If you did not send a message: not tried, on each of its lines.",
        *blank(asked[first:steps]),
        "",
        "# What you did with the app's own controls: yes, no (it failed) or not tried.",
        *blank(asked[steps:-1]),
        "",
        "# One line on what went wrong or where the app stopped you, or none.",
        *blank(asked[-1:]), ""])


def make_kit(folder: Path) -> list[str]:
    if folder.is_symlink() or (folder.exists() and not folder.is_dir()):
        raise Refused(f"{folder} is not a plain folder. Name a new or an empty one.")
    folder.mkdir(parents=True, exist_ok=True)
    if any(folder.iterdir()):
        raise Refused(f"{folder} is not empty, so nothing was written. Use a new folder for each trial.")
    prompts = "\n\n".join(f"Message {number}\n{text}" for number, text in enumerate(PROMPTS, start=1)) + "\n"
    answers = "\n".join(f"{answer}: " + ", ".join(f"{part} {value}" for part, value in parts.items())
                        for answer, parts in expected().items())
    files = {**INPUTS, "prompts.txt": prompts.encode(),
             "expected.txt": f"Do not attach this file.\n{answers}\n".encode(),
             SHEET_NAME: sheet_text(secrets.token_hex(4)).encode()}
    for name, data in files.items():
        (folder / name).write_bytes(data)
    sheet = folder / SHEET_NAME
    return [f"Wrote {', '.join(files)} in {folder}",
            "1. In the app, start one conversation, attach units.csv and control.txt and send message 1 of prompts.txt.",
            "2. In the same conversation send message 2.",
            "3. With the app's own controls look at the change, export the report, restore the first version, "
            "then close and reopen the conversation.",
            f"4. Fill in {SHEET_NAME}. If the app asks you to pay or stops, write that and go on to step 5.",
            f'5. Run: python scripts/peer_trials.py check "{sheet}", then the same with add.']


# -- the answer sheet -----------------------------------------------------------------------

_KEY_SHAPES = re.compile(
    r"(?<![A-Za-z0-9])(?:sk|pk|rk|ghp|gho|ghs|ghr|github_pat|glpat|hf|gsk|whsec|xox[a-z]|npm|pypi|ya29|AKIA|ASIA|AIza)"
    r"(?:[-_.]?(?=[A-Za-z0-9_-]*\d)[A-Za-z0-9_-]{8,}|_[A-Za-z0-9]{16,})"
    r"|(?<![A-Za-z0-9])(?=[A-Za-z]*\d)(?=\d*[A-Za-z])[A-Za-z0-9]{20,}"
    r"|[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", re.IGNORECASE)
_LOGIN_WORD = r"(?:pass(?:word|wd|code|phrase|key)|pwd|parol[aă])"
_CODE_FOR = r"(?:recovery|login|sign-in|verification|confirmation|security|one[ -]time|2fa|sms|pin)"
_NAME = (rf"(?:{_LOGIN_WORD}|pin(?:code)?|otp|cookie|(?:api|access|private|secret|auth|session|licen[cs]e)[ _-]?"
         rf"(?:key|token|cookie)|{_CODE_FOR}[ _-]?code|cod(?:ul)? de (?:verificare|acces|securitate)"
         r"|(?:secret|seed|recovery)[ _-]phrase|token|secret|bearer)")
#: A word with a letter and a digit, which an ordinary word seldom is.
_MIXED = r"(?=\S*[a-z])(?=\S*\d)\S{6,}"
#: A name such as password or API key, then a value: any value after a mark, one with a digit or a sign without it.
_NAMED = re.compile(rf"(?<![a-z]){_NAME}[\"']?\s*(?:(?::|=|->)\s*\S{{3,}}|(?:is|was)?\s*(?=\S*[\d!@#$%^&*])\S{{4,}})"
                    rf"|(?<![a-z])(?:pass(?:word|wd|code|phrase)|pwd|parol[aă])\s+(?:is|was|este)\s+\S{{4,}}"
                    rf"|(?=\S*\d)\S{{6,}}\s+(?:is|was)\s+(?:my|the)\s+{_NAME}"
                    # the password I used was VALUE, parola mea este VALUE, password (old) - VALUE
                    rf"|(?<![a-z]){_LOGIN_WORD}(?:[^.;\n]{{0,40}}\s(?:is|was|este|era)|\s*\([^()]{{0,40}}\))?[\s\"':=–-]+"
                    r"(?=\S*[\d!@#$%^&*])\S{4,}"
                    # pass VALUE, my key is VALUE, sessionid=VALUE, login NAME / VALUE
                    rf"|(?<![a-z])(?:(?:pass|pw)[\s:=-]+|key\s+(?:is|was)\s+|session[ _-]?id[\s:=]+"
                    rf"|(?:login|user(?:name)?)\s+\S+\s*/\s*){_MIXED}"
                    # the six digits of a sign-in code
                    r"|(?<!error )(?<!status )(?<!exit )\bcode\s+(?:(?:is|was)\s+)?\d{3}[ -]?\d{3}\b"
                    rf"|(?<![a-z]){_CODE_FOR}[ _-]?code\s+\d{{3}}[ -]\d{{3}}\b", re.IGNORECASE)
#: Without https:// a name that ends as a file does (units.csv/control.txt) is not a site: these are no domains.
_LINK = re.compile(r"(?:[a-z][a-z0-9+.-]*://\S+|\b(?:[a-z0-9-]+\.)+"
                   r"(?!(?:csv|txt|docx?|xlsx?|pptx?|pdf|html?|json|png|js)\b)[a-z]{2,}[/?#]\S+)", re.IGNORECASE)
#: A telephone number written with spaces, and a folder that names its user.
_PERSONAL = re.compile(r"\+\d(?:[ ().-]*\d){8,13}|(?<![\d.])0\d{2,3}([ .-])\d{3}\1\d{3,4}(?![\d.])"
                       r"|(?<![a-z0-9.])(?:[a-z]:)?[\\/](?:users|home)[\\/]\w+", re.IGNORECASE)
_PLAIN_LINK = re.compile(r"https?://[a-z0-9.-]+/?[.,;)]?", re.IGNORECASE)


def private_text(line: str) -> str | None:
    """What makes *line* unfit for a public register, or None. The text itself is never returned."""
    folded = unicodedata.normalize("NFKC", line)
    return _private(line) or (_private(folded) if folded != line else None)


def _private(line: str) -> str | None:
    from agents.core.security.key_recognition import keys_in_text
    from agents.core.security.scanner import PIIScanner, SecretScanner, states_a_secret

    value = line.partition(":")[2].strip()
    if (_KEY_SHAPES.search(line) or _NAMED.search(line) or states_a_secret(line)
            or SecretScanner().scan(line).findings
            or any(True for text in (line, value) for _ in keys_in_text(text, webhook=True))):
        return "looks like a credential"
    if PIIScanner().scan(line).findings or _PERSONAL.search(line):
        return "holds an e-mail address, a phone number, another personal number or a folder with a user name"
    if any(not _PLAIN_LINK.fullmatch(link) for link in _LINK.findall(line)):
        return "holds a link to a page; write only the site, such as claude.ai"
    return None


@dataclass(frozen=True)
class Trial:
    trial: str
    product: str
    row: dict[str, str]
    failed: list[str]
    not_tried: list[str]


def _read_sheet(path: Path) -> dict[str, str]:
    with path.open("rb") as handle:
        raw = handle.read(MAX_SHEET_BYTES + 1)
    if len(raw) > MAX_SHEET_BYTES:
        raise Refused(f"{path} is larger than {MAX_SHEET_BYTES} bytes, so it is not an answer sheet.")
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise Refused(f"{path} is not UTF-8 text. Save it again with the encoding UTF-8.") from None
    hashes = {_hash_field(name): digest for name, digest in HASHES.items()}
    known = ["Trial", *hashes, *_fields()]
    found: dict[str, str] = {}
    problems = []
    for number, line in enumerate(text.splitlines(), start=1):
        line = line.strip()
        if not line:
            continue
        key, colon, value = (part.strip() for part in line.partition(":"))
        if key in hashes and key not in found:
            found[key] = value or "missing"
            if value != hashes[key]:
                problems.append(f"{key}: not the kit's starting hash. Make a new kit and copy your answers into it.")
            continue
        if len(line) > MAX_LINE:
            problems.append(f"Line {number} is longer than {MAX_LINE} characters. Shorten it; nothing is cut for you.")
            continue
        if any(unicodedata.category(char)[0] == "C" and char != "\t" for char in line):
            problems.append(f"Line {number} holds a hidden character. Type the line again.")
            continue
        unfit = private_text(line)
        if unfit:
            problems.append(f"Line {number} {unfit}. Remove it, or reword the line.")
            continue
        if line.startswith("#"):
            continue
        if not colon or key not in known:
            problems.append(f"Line {number} is not a field of the sheet. Keep each answer on the line of its field.")
        elif key in found:
            problems.append(f"Line {number} repeats the field \"{key}\". Keep one.")
        else:
            found[key] = value
    if problems:
        raise Refused("\n".join(problems))
    missing = [name for name in known if not found.get(name)]
    if missing:
        raise Refused("Missing: " + "; ".join(missing) + ". Fill in every field; none and not tried are answers.")
    return found


def _choice(found: dict[str, str], name: str, choices: tuple[str, ...], problems: list[str]) -> str:
    for choice in choices:
        if found[name].casefold() == choice.casefold():
            return choice
    problems.append(f"{name}: write {', '.join(choices[:-1])} or {choices[-1]}.")
    return choices[-1]


def _number(found: dict[str, str], name: str, problems: list[str], *, none: bool) -> Decimal | None:
    text = found[name].replace("\u2212", "-")
    if none and text.casefold() == "none":
        return None
    if re.fullmatch(r"[+-]?[0-9]{1,9}(?:\.[0-9]{1,4})?", text):
        value = Decimal(text)
        if none or value >= 0:
            return value
    problems.append(f"{name}: write a number in digits, such as 63{', or none' if none else ''}.")
    return Decimal(0)


def _show(value: object) -> str:
    return "none" if value is None else f"{value.normalize():f}" if isinstance(value, Decimal) else str(value)


def _inputs_now(folder: Path, said_changed: bool) -> list[str]:
    """The input files that no longer have the kit's bytes. A missing one is refused unless the sheet says so."""
    changed = []
    for name, digest in HASHES.items():
        path = folder / name
        try:
            with path.open("rb") as handle:
                same = hashlib.sha256(handle.read(MAX_SHEET_BYTES)).hexdigest() == digest
        except FileNotFoundError:
            if not said_changed:
                raise Refused(f"{name} is not beside the sheet, so its hash cannot be verified. Keep the sheet in its "
                              "kit folder, or, if the app removed the file, answer no to "
                              f"\"{STEPS[-1][0]}\".") from None
            same = False
        if not same:
            changed.append(name)
    return changed


def load_trial(path: Path) -> Trial:
    found = _read_sheet(path)
    problems: list[str] = []
    if not re.fullmatch(r"[0-9a-f]{8}", found["Trial"]):
        problems.append("Trial: keep the eight characters that the kit wrote.")
    if "hermes" in found["Product"].casefold():
        raise Refused(f"Product: {HERMES}.")
    product = _choice(found, "Product", PRODUCTS, problems)
    own = _choice(found, "The product's own client", YES_NO, problems)
    plan = _choice(found, "Plan", ("free", "paid", "none"), problems)
    for name in ("Client and version", "Model shown"):
        if len(found[name]) > MAX_TEXT or not found[name][0].isalnum():
            problems.append(f"{name}: start with a letter or a digit and use at most {MAX_TEXT} characters.")
    if len(found["Notes"]) > MAX_NOTES:
        problems.append(f"Notes: {len(found['Notes'])} characters. Shorten them to {MAX_NOTES}; nothing is cut for you.")
    try:
        date = datetime.date.fromisoformat(found["Date"])
        if date > datetime.date.today() + datetime.timedelta(days=1):
            raise ValueError
    except ValueError:
        date = None
        problems.append("Date: write the day of the trial as year-month-day. It cannot be in the future.")
    minutes = _number(found, "Minutes", problems, none=False)
    stepped_in = _number(found, "Times you stepped in", problems, none=False)

    failed: list[str] = []
    not_tried: list[str] = []
    ids: set[str] = set()
    answers = []
    for answer, parts in expected().items():
        skipped = [found[f"{answer}, {part}"].casefold() == "not tried" for part in parts]
        if all(skipped):
            not_tried.append(f"the message for the {answer.lower()}")
            continue
        if any(skipped):
            problems.append(f"{answer}: \"not tried\" is for a message you did not send, so it goes on each of its lines. "
                            "Write none for a value that the app did not give.")
            continue
        given = {}
        for part in parts:
            name = f"{answer}, {part}"
            value = (_choice(found, name, ("North", "South", "none"), problems) if part == "larger region"
                     else _number(found, name, problems, none=True))
            given[part] = value
        ids.add(ANSWER_WORKFLOWS[answer])
        if any(value not in (None, "none") for value in given.values()):
            failed += [f"{answer.lower()}, {part}: {_show(given[part])} instead of {_show(right)}"
                       for part, right in parts.items() if given[part] != right]
            answers.append(f"{answer}: " + ", ".join(f"{part} {_show(value)}" for part, value in given.items()) + ".")
        else:
            failed.append(f"{answer.lower()}: no value given")
            answers.append(f"{answer}: none.")
    steps = {question: _choice(found, question, STEP, problems) for question, _, _ in STEPS}
    if steps[STEPS[4][0]] == "yes" and steps[STEPS[3][0]] != "yes":
        problems.append(f"\"{STEPS[4][0]}\" cannot be yes when \"{STEPS[3][0]}\" is not.")
    if problems:
        raise Refused("\n".join(problems))

    ids |= {wid for question, _, wid in STEPS if wid and steps[question] != "not tried"}
    failed += [what for question, what, _ in STEPS if steps[question] == "no"]
    not_tried += [what for question, what, _ in STEPS if steps[question] == "not tried"]
    changed = _inputs_now(path.parent, said_changed=steps[STEPS[-1][0]] == "no")
    failed += [f"{name} beside the sheet no longer has its starting bytes" for name in changed]
    if not ids:
        raise Refused("Nothing was tried. If the app stopped you at the first message, answer no to "
                      f"\"{STEPS[0][0]}\" and say why in Notes.")
    notes = "" if found["Notes"].casefold() == "none" else f" Notes: {found['Notes']}"
    observation = " ".join([
        f"{date.isoformat()}, plan {plan}, model {found['Model shown']}, {_show(minutes)} min, "
        f"stepped in {_show(stepped_in)} times.", *answers,
        f"Failed: {'; '.join(failed)}." if failed else "No step failed.",
        *([f"Not tried: {'; '.join(not_tried)}."] if not_tried else []),
        *([] if changed else ["The local input files kept their SHA-256."]),
        f"Trial {found['Trial']}.{notes}"])
    row = {"product": product, "trial_scope": "client" if own == "yes" else "related",
           "entry_point": found["Client and version"], "workflow_ids": " ".join(sorted(ids)),
           "observation": observation, "evidence": EVIDENCE}
    return Trial(found["Trial"], product, row, failed, not_tried)


def describe(trial: Trial) -> list[str]:
    return [f"{trial.product}, {trial.row['entry_point']}: a complete sheet for {trial.row['workflow_ids']}.",
            *(f"Failed step: {item}" for item in trial.failed), *(f"Not tried: {item}" for item in trial.not_tried),
            *([] if trial.failed else ["Every step that was tried worked."])]


def add(trial: Trial, register: Path) -> list[str]:
    if any(f"Trial {trial.trial}." in entry["observation"] for entry in register_rows(register)):
        raise Refused(f"Trial {trial.trial} is already in the register, so nothing was added. Make a new kit for "
                      "another trial, or correct the recorded row.")
    kept = register.read_bytes()
    eol = "\r\n" if b"\r\n" in kept else "\n"
    text = io.StringIO()
    csv.writer(text, lineterminator=eol).writerow([trial.row[name] for name in COLUMNS])
    before = b"" if kept.endswith(b"\n") else eol.encode()
    with register.open("ab") as handle:
        handle.write(before + text.getvalue().encode("utf-8"))
    return [f"Added one row to {register}:", text.getvalue().rstrip()]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Prepare, check and record one trial of another AI app. "
                                                 "Uses no network and no account.")
    parser.add_argument("--register", type=Path, default=REGISTER, help="another register file, to try things out")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("status", help="tried and missing pairs per product")
    commands.add_parser("kit", help="write the files for one trial").add_argument("folder", type=Path)
    commands.add_parser("check", help="verify a filled-in answer sheet").add_argument("sheet", type=Path)
    commands.add_parser("add", help="append a verified sheet to the register").add_argument("sheet", type=Path)
    args = parser.parse_args(argv)
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(errors="replace")
    try:
        if args.command == "status":
            lines = status(args.register)
        elif args.command == "kit":
            lines = make_kit(args.folder)
        else:
            trial = load_trial(args.sheet)
            lines = describe(trial)
            lines += add(trial, args.register) if args.command == "add" else ["Nothing was recorded. Use add for that."]
        print("\n".join(lines))
        return 0
    except (Refused, OSError) as exc:
        print(f"Refused: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
