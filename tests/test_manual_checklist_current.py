"""The owner can follow the manual test documents without meeting a step for something that is gone.

The checklist (``docs/MANUAL_TESTING.md``) and the deep manual outlived several features: the
channels other than Telegram, the house and camera integrations and Worldview were removed on
2026-11-25, the HUD's first shell on 2026-11-24, and part of the checklist named routes and settings
the product never had. A step like that costs a tester half an hour and ends in a finding about nothing.

A step whose feature is gone is marked ``**Retired <date>**`` and kept. ``active_text`` in
``scripts/check_test_manual.py`` blanks what is marked, and everything these tests read is what is
left: the steps a person is still asked to do.
"""

import asyncio
import importlib.util
import json
import os
import re
from functools import cache
from pathlib import Path

import pytest

from agents.core import product_posture, settings_db
from agents.core.agent import Agent
from tests.test_h276_endpoint_switch import Provider, hub  # noqa: F401
from tests.test_settings_db import temp_db  # noqa: F401

REPO = Path(__file__).resolve().parent.parent
CHECKLIST = "docs/MANUAL_TESTING.md"
RUNBOOK = "docs/COWORK_QA_RUNBOOK.md"
TEST_DRIVE = "docs/OWNER_TEST_DRIVE.md"
DEEP_MANUAL = "docs/TEST_MANUAL.md"
# Chapter 14 is generated from the route snapshots; tests/test_api_sweep_current.py owns it.
CHAPTERS = sorted(
    f"docs/test-manual/{p.name}"
    for p in (REPO / "docs/test-manual").glob("*.md")
    if not p.name.startswith("14-")
)
DOCS = (CHECKLIST, DEEP_MANUAL, RUNBOOK, TEST_DRIVE, *CHAPTERS)

# Why a step may be retired, by the date its marker carries.
RETIREMENTS = {
    "2026-11-25": "2026-11-25-nerva-finish-line.md",  # channels, house, cameras, Worldview
    "2026-09-22": "never an updater manifest",  # update.json, a stray copy of a script's output
    "2026-12-24": "never matched the product",  # a duplicate section, replaced by the active one
    "2026-11-24": "PHASE_B_PLAN.md",  # the HUD's first shell, replaced by the page frame
}

_spec = importlib.util.spec_from_file_location(
    "check_test_manual", REPO / "scripts/check_test_manual.py")
lint = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(lint)


@cache
def _read(name: str) -> str:
    return (REPO / name).read_text(encoding="utf-8")


@cache
def _active(name: str) -> str:
    return lint.active_text(_read(name))


def _flat(name: str) -> str:
    """The text without line breaks and quote marks, so a sentence can be found across lines."""
    return " ".join(re.sub(r"(?m)^> ?", "", _read(name)).split())


def _lines(name: str):
    return enumerate(_active(name).split("\n"), 1)


# --- the marker itself ------------------------------------------------------------------------


def test_a_marker_retires_exactly_the_step_it_leads() -> None:
    text = "\n".join([
        "## A. Kept",
        "- [ ] **Telegram** round-trip",
        "- **Retired 2026-11-25** — **Slack** round-trip",
        "  with its second line",
        "  - and its nested step",
        "- [ ] **Voice** round-trip",
        "- [ ] a step that says Discord was removed, with no date",
        "- [ ] a step whose text ends with retired 2026-11-25",
        "| X-1 | House card (retired 2026-11-25) | open it |",
        "| X-2 | Media card | the house half was retired 2026-11-25 |",
        "Prose *(Retired 2026-11-25: the camera (both) half)* goes on.",
        "",
        "## B. Cameras — retired 2026-11-25",
        "### B1",
        "- [ ] look at a camera",
        "## C. Kept too",
        "- [ ] last",
    ])
    assert [line for line in lint.active_text(text).split("\n") if line] == [
        "## A. Kept",
        "- [ ] **Telegram** round-trip",
        "- [ ] **Voice** round-trip",
        "- [ ] a step that says Discord was removed, with no date",
        "- [ ] a step whose text ends with retired 2026-11-25",
        "| X-2 | Media card | the house half was retired 2026-11-25 |",
        "Prose  goes on.",
        "## C. Kept too",
        "- [ ] last",
    ]
    assert lint.active_text(text).count("\n") == text.count("\n")


@pytest.mark.parametrize("name", DOCS)
def test_a_retired_step_says_when_and_by_which_decision_and_has_no_box_to_tick(name: str) -> None:
    text = _read(name)
    pairs = zip(text.split("\n"), _active(name).split("\n"), strict=True)
    for number, (line, kept) in enumerate(pairs, 1):
        if line == kept or kept.strip():  # a live step may retire one clause of itself
            continue
        assert "[ ]" not in line and "[x]" not in line, f"{name}:{number} can still be ticked: {line}"
    for date in {m.group(0)[-10:] for m in lint.RETIRED_RE.finditer(text)}:
        assert date in RETIREMENTS, f"{name} retires a step on {date}, a date with no decision here"
        assert RETIREMENTS[date] in text, f"{name} retires steps on {date} and never says why"


# --- what the active steps may name -------------------------------------------------------------

_REMOVED_AREA = re.compile(
    r"slack|discord|whatsapp|\bsms\b|\btwilio\b|ntfy|mattermost|google chat|\be-?mail channel|"
    r"\bmatrix (?:channel|room|bridge)|\bsignal (?:channel|bridge)|\bteams channel|"
    r"SMTP|IMAP|home[ _-]?assistant|\bHA\b|\bfrigate\b|\bonvif\b|\bcameras?\b|(?:house|camera)panel|"
    r"\bhouse[ _-](?:brain|graph|panel|state|control|card|projection)|/api/house|/api/cameras|"
    r"world[ _-]?view|signal[ _-]layer|world[ _-]?intel|modes_world|world_app|deck\.gl|\bargus\b|\bhestia\b",
    re.I,
)

# Active lines that name a removed area on purpose. Every entry says what the line is for; an entry
# whose line is gone fails too, so the list cannot outlive its reason.
_NAMED_ON_PURPOSE: dict[tuple[str, str], str] = {
    ("docs/test-manual/05-console-panels-b.md", "| PNB-119 |"): "checks that the demo peer of that name is not shown as real",
    ("docs/test-manual/07-autonomy-governance.md", "| GOV-095 |"): "asks for discord to see it refused",
    ("docs/test-manual/09-memory-knowledge.md", "Howard archive/WhatsApp/"): "imports a chat export file",
    ("docs/test-manual/11-channels-voice-mobile.md", "| CHN-174 |"): "names each channel to see it refused",
    ("docs/test-manual/11-channels-voice-mobile.md", "the email channel was removed"): "a closed gap",
    ("docs/test-manual/15-audit-gap-verification.md", "raw Facebook/WhatsApp drop"): "a folder of export files",
}


@pytest.mark.parametrize("name", DOCS)
def test_no_active_step_asks_for_a_removed_channel_house_camera_or_worldview_feature(name: str) -> None:
    allowed = {key: 0 for doc, key in _NAMED_ON_PURPOSE if doc == name}
    found = []
    for number, line in _lines(name):
        if not _REMOVED_AREA.search(line):
            continue
        key = next((k for k in allowed if k in line), None)
        if key is None:
            found.append(f"{name}:{number}: {line.strip()[:200]}")
        else:
            allowed[key] += 1
    assert not found, "active steps name a removed area:\n" + "\n".join(found)
    assert all(allowed.values()), f"no active line needs these exceptions any more: {allowed}"


# --- the HUD's first shell --------------------------------------------------------------------------

# Its parts, by component name, by class and by the words that stood on the screen. Phase B deleted it
# on 2026-11-24 (docs/design/hud-next/PHASE_B_PLAN.md, section 2.4 says what replaced each part).
_REMOVED_SHELL = re.compile(
    r"\bTopBar\b|(?i:\btop[- ]?bar\b)|(?i:\bnav(?:igation)?[- ]rail\b)|\bRailDrawer\b|\.rail-|"
    r"(?i:\brail (?:button|label|mode|tooltip)s?\b)|\brail COMMS\b|"
    r"(?i:\bticker (?:header|bar|items?|track|strip)\b)|ALL NOMINAL|TOTUL NOMINAL|all systems nominal|"
    r"RosterColumn|ContextColumn|(?i:\b(?:roster|context|left|right) column\b)|"
    r"SYSTEM (?:panel|sidebar)|DECISION QUEUE|queue clear|(?:WEATHER|HEARTBEAT) (?:widget|panel|sidebar)|TODAY (?:widget|sidebar)|"
    r"(?:calendar|weather) not connected`|"
    r"ConsoleOverlay|(?i:\bconsole overlay\b)|\u25a6|CONSOLE button|WORLD button|"
    r"(?i:\bambient (?:overlay|button|screen)\b)|Ambient mode|"
    r"ModeEmpty|ModeStub|DemoBanner|LangMenu|LiveSourceChip|Design preview|"
    r"(?i:\bcognition tab\b)|buildTrace|traceFromCognition|CognitionStream|"
    r"TRANSMIT|DIRECT LINE|\u25d0 (?:enable |preview with )?(?i:demo)|"
    r"(?i:\b(?:LLM|DATA|EGRESS|MIC|AGENTS|LOCAL|model|HUD) badge\b)|(?i:\bprov(?:enance)? chip\b)"
)

# Active lines that name such a part on purpose, with what the line is for (as _NAMED_ON_PURPOSE).
_SHELL_NAMED_ON_PURPOSE: dict[tuple[str, str], str] = {
    ("docs/test-manual/06-standalone-pages.md", "approval queue clear"): "Mission Control's own words",
    ("docs/test-manual/06-standalone-pages.md", "| PGE-114 |"): "the Console of the legacy page /v1, which stays",
    ("docs/test-manual/06-standalone-pages.md", "| PGE-117 |"): "the Console of the legacy page /v1, which stays",
    ("docs/test-manual/07-autonomy-governance.md", "approval queue clear"): "Mission Control's own words",
    ("docs/test-manual/10-workflows-eval.md", "| WFL-015 |"): "the top bar of the legacy page /v1, which stays",
}


@pytest.mark.parametrize("name", DOCS)
def test_no_active_step_uses_a_part_of_the_hud_shell_that_was_deleted(name: str) -> None:
    allowed = {key: 0 for doc, key in _SHELL_NAMED_ON_PURPOSE if doc == name}
    found = []
    for number, line in _lines(name):
        hit = _REMOVED_SHELL.search(line)
        if not hit:
            continue
        key = next((k for k in allowed if k in line), None)
        if key is None:
            found.append(f"{name}:{number}: {hit[0]!r} in: {line.strip()[:160]}")
        else:
            allowed[key] += 1
    assert not found, "active steps use the deleted shell:\n" + "\n".join(found)
    assert all(allowed.values()), f"no active line needs these exceptions any more: {allowed}"


_CITED_LINE = re.compile(
    r"(?<![\w/.<>*{}$-])((?:[\w.-]+/)*[\w-][\w.-]*\.(?:tsx?|mjs|cjs|css|html|py|sh|ps1|bat|toml|rs|js|json|ya?ml|md))"
    r"((?::|, ?:)\d+(?:[-\u2013]\d+)?(?:, ?:?\d+(?:[-\u2013]\d+)?)*)")


@cache
def _line_count(path: str) -> int:
    return len(_read(path).splitlines())


def test_every_line_number_an_active_step_cites_is_inside_the_file() -> None:
    """A file that shrank leaves citations past its end. A name several files share passes if one is long enough."""
    files = _repo_files()
    outside = []
    for name in DOCS:
        for number, line in _lines(name):
            for path, cited in _CITED_LINE.findall(line):
                last = max(int(n) for n in re.findall(r"\d+", cited))
                sizes = [_line_count(f[1:]) for f in files if f.endswith("/" + re.sub(r"^\.+/", "", path))]
                if sizes and last > max(sizes):
                    outside.append(f"{name}:{number} {path}{cited} (the file has {max(sizes)} lines)")
    assert not outside, "these lines do not exist:\n" + "\n".join(outside)


@pytest.mark.parametrize("name", ["04-console-panels-a.md", "05-console-panels-b.md"])
def test_the_panel_chapters_name_the_panels_file_without_a_line_number(name: str) -> None:
    """The panels move by thousands of lines in ``gap.tsx``: a number there sends a tester to another panel."""
    cited = re.findall(r"gap\.tsx`?:\d+", _read(f"docs/test-manual/{name}"))
    assert not cited, f"search for the quoted text instead: {cited}"


def _panel_groups() -> dict[str, int]:
    """How many panels each group of ``console-routes.ts`` holds, by the group's name."""
    groups = re.findall(r'"group": "([^"]+)"', _read("frontend/src/console-routes.ts"))
    assert "Home" in groups and len(set(groups)) >= 9, set(groups)
    return {group.upper(): groups.count(group) for group in set(groups)}


_GROUP_NAMES = r"START|HOME|MEMORY|TRUST|INTEROP|OBSERVE|BUILD|AUTONOMY & AGENTS|ADMIN"


def test_every_hud_address_an_active_step_names_is_a_page() -> None:
    modes = set(re.findall(r"'([a-z]+)'", _read("frontend/src/hud-modes.ts").split("HUD_MODES = [")[1].split("]")[0]))
    panels = set(re.findall(r'"id": "([^"]+)"', _read("frontend/src/console-routes.ts")))
    assert {"cockpit", "glance"} <= modes and "kill-switch" in panels
    unknown = []
    for name in DOCS:
        for number, line in _lines(name):
            for page, panel in re.findall(r"/v2/([a-z][\w-]*)(?:/([a-z][\w-]*))?(?![\w./*<-])", line):
                if page == "console" and (not panel or panel in panels) or page in modes and not panel or page == "assets":
                    continue
                unknown.append(f"{name}:{number} /v2/{page}{'/' + panel if panel else ''}")
    assert not unknown, "the HUD has no such page:\n" + "\n".join(unknown)


@pytest.mark.parametrize("name", DOCS)
def test_a_document_that_says_console_says_how_to_open_a_panel(name: str) -> None:
    """ "Console \u2192 Trust" was a click path in the overlay. A document that keeps the words explains them."""
    if name.endswith("06-standalone-pages.md"):
        return  # its "Console \u2192" steps are on the legacy page /v1, which has one
    if re.search(r"Console \u2192", _active(name)):
        assert "here a step says **Console \u2192 group \u2192 " in _flat(name) and "`/v2/console`" in _read(name)


def test_a_typed_panel_count_is_the_count_of_the_panel_registry() -> None:
    counts = _panel_groups()
    total = sum(counts.values())
    wrong = []
    for name in DOCS:
        for number, line in _lines(name):
            typed = [(g, int(n)) for g, n in re.findall(rf"`?\b({_GROUP_NAMES})\b`? \((\d+)(?: cards?| panels?)?\)", line)]
            typed += [(g.upper(), int(n)) for n, g in re.findall(r"\b(\d+) (Start|Home|Memory|Trust|Interop)\b(?= ?[+,\u00b7)])", line)]
            typed += [("ALL", int(n)) for n in re.findall(r"\b(\d+) (?:cards|panels) total\b|\bmounting (\d+) panels\b", line) for n in n if n]
            wrong += [f"{name}:{number} {group} is typed as {n}" for group, n in typed if n != {**counts, "ALL": total}[group]]
    assert not wrong, f"the registry has {counts}, {total} in all:\n" + "\n".join(wrong)


_CASE_AT = re.compile(r"^(?:\|\s*[*~`]*|#{2,6}\s+[*~`]*|\s*[-*]\s+[*~`]*|[*~`]+)([A-Z]{3}-\d{3}[a-z]?)\b")


def _cases(chapter: str) -> tuple[int, int]:
    """(cases to run, retired cases) of a chapter: a case is an ID that leads a row, a heading or an item."""
    prefix = lint.EXPECTED_PREFIX[Path(chapter).name[:2]]

    def ids(text: str) -> set[str]:
        found = {m[1] for line in text.split("\n") if (m := _CASE_AT.match(line))}
        return {i for i in found if i.startswith(prefix)}

    active = ids(_active(chapter))
    return len(active), len(ids(_read(chapter)) - active)


def _fits(typed: tuple[int, int], real: tuple[int, int]) -> bool:
    """A table may miss a case added since it was counted. It never offers one that is gone."""
    return typed[0] <= real[0] and typed[1] == real[1]


def test_the_summary_tables_count_the_cases_to_run_apart_from_the_retired_ones() -> None:
    real = {Path(c).name[:2]: _cases(c) for c in CHAPTERS}
    manual = re.sub(r"(?<=\d),(?=\d)", "", _read(DEEP_MANUAL))
    ledger = re.findall(r"(?m)^\| (\d\d) \| [^|]+ \| (\d+) \| (\d+) \| +\|", manual)
    chapters = re.findall(r"(?m)^\| \S+ \[(\d\d)\]\([^)]+\) \| [^|]+ \| [^|]+ \| (\d+) \| (\d+) \|", manual)
    assert ledger == chapters, "docs/TEST_MANUAL.md: sections 2.1 and 3 differ"
    typed = {number: (int(run), int(old)) for number, run, old in ledger}
    assert set(typed) == set(real)
    for chapter in CHAPTERS:
        number = Path(chapter).name[:2]
        run, old = typed[number]
        assert _fits((run, old), real[number]), f"chapter {number}: {run} + {old} typed, {real[number]} there"
        total = re.search(r"(?m)^\| \*\*Total\*\* \| \*\*([^|]+?)\*\*", _active(chapter))
        assert total and total[1] == f"{run} to run \u00b7 {old} retired", (chapter, total and total[1], run, old)
    total = re.search(r"\*\*Total without chapter 14\*\* \| \*\*(\d+)\*\* \| \*\*(\d+)\*\*", manual)
    assert total and [int(n) for n in total.groups()] == [sum(column) for column in zip(*typed.values(), strict=True)]


def _groups(chapter: str) -> dict[str, tuple[set[str], set[str]]]:
    """The cases to run and the retired cases of each section "## 07.3 ...", by the section's number."""
    prefix = lint.EXPECTED_PREFIX[Path(chapter).name[:2]]
    groups: dict[str, tuple[set[str], set[str]]] = {}
    run, old, seen = set(), set(), set()
    for line, left in zip(_read(chapter).split("\n"), _active(chapter).split("\n"), strict=True):
        if line.startswith("## "):
            run, old = set(), set()
            if m := re.match(r"## \W*(\d\d\.\w+)", line):
                run, old = groups.setdefault(m[1], (run, old))
        elif (m := _CASE_AT.match(line)) and m[1].startswith(prefix) and m[1] not in seen:
            seen.add(m[1])
            (run if _CASE_AT.match(left) else old).add(m[1])
    return groups


@pytest.mark.parametrize("name", CHAPTERS)
def test_a_coverage_row_counts_the_cases_its_section_still_has(name: str) -> None:
    lines = _active(name).split("\n")
    end = next(i for i, line in enumerate(lines) if line.startswith("| **Total** |"))
    start = max(i for i, line in enumerate(_read(name).split("\n")[:end]) if not line.startswith("|"))
    groups, wrong, rows = _groups(name), [], 0
    for line in lines[start:end]:
        cells = line.split("|")
        found = re.search(r"\b(\d\d\.\w+)", cells[1]) if len(cells) > 3 else None
        run, old = groups.get(found[1], (set(), set())) if found else (set(), set())
        if not run:
            continue
        rows += 1
        typed = re.match(r" (\d+) \([^)]*\)(?:, (\d+) retired)? $", cells[2])
        if not typed or not _fits((int(typed[1]), int(typed[2] or 0)), (len(run), len(old))):
            wrong.append(f"{found[1]}: {cells[2].strip()} ({len(run)} to run, {len(old)} retired)")
    assert rows >= 5, name
    assert not wrong, "\n".join(wrong)


@pytest.mark.parametrize("name", CHAPTERS)
def test_a_group_with_nothing_left_to_run_is_retired_in_the_coverage_table(name: str) -> None:
    """A row "| 12.7 House | 6 (050-055) |" of an active table whose section is retired is work nobody can do."""
    text = _read(name)
    gone = {m[1] for m in re.finditer(r"(?m)^#{2,4} \W*(\d\d\.\d+)\b.*", text) if lint.RETIRED_RE.search(m[0])}
    still = [f"{name}:{number} {line[:120]}" for number, line in _lines(name)
             if (m := re.match(r"\| (?:\*\*)?(\d\d\.\d+)\b", line)) and m[1] in gone]
    assert not still, "\n".join(still)
    assert not re.search(r"(?i)\bworld \d+ m\b", _active(name))


_ENV_NAME = re.compile(r"\b(?:JARVIS|NERVA)_[A-Z0-9_]+")

# Names in the manuals that are not settings of the hub.
_NOT_HUB_SETTINGS: dict[str, str] = {
    "NERVA_VISION": "the document NERVA_VISION.md",
    "NERVA_HUB_URL": "read by the command line client, agents/cli/client.py",
    "NERVA_SESSION_ID": "a variable of the skill templates",
    "NERVA_DESKTOP_BACKGROUND_THROTTLING": "read by the desktop shell, desktop/src-tauri/src/throttling.rs",
    "JARVIS_AGENT_META": "a constant of the legacy HUD script",
    "JARVIS_FALLBACK_SYS": "a constant of the legacy HUD script",
}


def _registered_names() -> tuple[set[str], tuple[str, ...]]:
    registry = json.loads(_read("agents/core/env_registry.json"))
    names = set(registry["entries"])
    for entry in registry["entries"].values():
        names |= set(entry["aliases"])
    # The Workspace reads its own variables, which the hub's registry does not list.
    for path in ("core/boot_guards.py", *(f"core/workspace/{p.name}" for p in (REPO / "agents/core/workspace").glob("*.py"))):
        names |= set(re.findall(r"""["'](NERVA_WORKSPACE[A-Z_]*)["']""", _read(f"agents/{path}")))
    return names, tuple(family.rstrip("*") for family in registry["families"])


def test_every_setting_an_active_step_names_is_one_the_hub_reads() -> None:
    names, families = _registered_names()
    known = names | set(_NOT_HUB_SETTINGS) | set(families)
    unknown = [
        f"{name}:{number} {found}"
        for name in DOCS
        for number, line in _lines(name)
        for found in _ENV_NAME.findall(line)
        if found not in known and not found.startswith(families) and not (found.endswith("_") and any(k.startswith(found) for k in known))
    ]
    assert not unknown, "no code reads these settings:\n" + "\n".join(unknown)


# --- hub settings --------------------------------------------------------------------------------

_SETTABLE = {(row["category"], row["key"]) for row in settings_db.DEFAULTS}
_CATEGORIES = {category for category, _key in _SETTABLE}
_DOTTED = re.compile(
    r"(?<![\w/.-])(" + "|".join(sorted(_CATEGORIES, key=len, reverse=True)) + r")\.([a-z][a-z0-9_]*)\b(?![(/])")
_FILE_ENDING = {"py", "ts", "db", "yaml"}

# Dotted names that start like a setting and are something else.
_NOT_SETTINGS: dict[str, str] = {
    **dict.fromkeys(("agents.core", "agents.web", "agents.cli"), "a Python module"),
    **dict.fromkeys(("memory.total", "memory.used", "skills.total", "skills.require_signed",
                     "skills.untrusted_names", "autonomy.pending_preview"), "a field of an answer"),
    **dict.fromkeys(("autonomy.auto_approve", "autonomy.decision", "autonomy.push_decision", "autonomy.done",
                     "autonomy.failed", "autonomy.reaped", "memory.precompress_abort",
                     "memory.precompress_checkpoint", "memory.reset", "memory.switch", "memory.undo",
                     "memory.write", "memory.write_refused"), "a row of the audit or intent log"),
    **dict.fromkeys(("learning.record", "mcp.mutating"), "a kind of action the kernel judges"),
}


def _read_without_a_row() -> set[str]:
    """The settings the hub's code asks for by name and nobody can store."""
    asked = re.compile(r"""(?:get_setting|_runtime_settings\.get)\(\s*["']([a-z_]+)\.([a-z0-9_]+)["']""")
    found = {
        pair
        for path in (REPO / "agents").rglob("*.py")
        if "vendor" not in path.parts
        for pair in asked.findall(path.read_text(encoding="utf-8"))
    }
    return {f"{category}.{key}" for category, key in found - _SETTABLE}


def test_every_hub_setting_an_active_step_names_can_be_set() -> None:
    """The hub drops a write to a setting without a row in ``settings_db.DEFAULTS`` and still answers 200.

    The text may name such a setting to say so: then the words "no settings row" stand next to it (in the
    same table row, or within a line of it in prose).
    """
    without_a_row = _read_without_a_row()       # none today: tests/test_settings_without_a_row.py refuses one
    unknown, seen = [], set()
    for name in DOCS:
        lines = _active(name).split("\n")
        for number, line in enumerate(lines, 1):
            dotted_names = {
                f"{category}.{key}" for category, key in _DOTTED.findall(line)
                if key not in _FILE_ENDING and (category, key) not in _SETTABLE
            }
            dotted_names |= without_a_row & set(re.findall(r"(?<![\w/.-])[a-z_]+\.[a-z0-9_]+\b", line))
            near = line if line.lstrip().startswith("|") else " ".join(
                part.strip() for part in lines[max(0, number - 2):number + 1])
            for dotted in sorted(dotted_names - set(product_posture.WAVE1_FLAGS)):
                if dotted in _NOT_SETTINGS:
                    seen.add(dotted)
                elif "no settings row" not in near:
                    unknown.append(f"{name}:{number} {dotted}")
    assert not unknown, "the hub has no row for these settings and drops the write:\n" + "\n".join(unknown)
    assert seen == set(_NOT_SETTINGS), f"no active line needs these any more: {set(_NOT_SETTINGS) - seen}"


def test_the_steps_that_need_mcp_server_mode_say_how_to_turn_it_on() -> None:
    assert {("mcp", "server_enabled"), ("mcp", "oauth_required")} <= _SETTABLE
    assert "nerva mcp inbound on" in _active(CHECKLIST)
    section = _active("docs/test-manual/08-security-privacy.md").split("## 08.13 ")[1].split("\n## ")[0]
    assert "nerva mcp inbound on" in section
    assert all(f"| SEC-{number} |" in section for number in range(150, 162))   # none of them is retired


_SETTINGS_WRITE = re.compile(r'(?:settings|\u2026)/([a-z_]+)`?[^{\n]*?(\{"values": ?\{[^{}]*\}\})')
# Bodies a step sends to see the hub refuse them.
_REFUSED_WRITES = {("nonsense", "a"), ("nope", "x"), ("product", "evil_key"), ("product", "not_a_posture"),
                   ("product", "turbo")}


def _settings_writes() -> list[tuple[str, str, dict]]:
    found = []
    for name in DOCS:
        text = re.sub(r"\\\n\s*", " ", _active(name))  # a curl command continued on the next line
        for category, body in _SETTINGS_WRITE.findall(text):
            values = json.loads(body)["values"]
            if any((category, str(part)) in _REFUSED_WRITES for item in values.items() for part in item):
                continue
            found.append((name, category, values))
    return found


def test_the_hub_stores_every_settings_write_a_step_sends(monkeypatch, tmp_path) -> None:
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from agents.core.routers import admin

    monkeypatch.setattr(settings_db, "DB_PATH", tmp_path / "settings.db")
    app = FastAPI()
    app.include_router(admin.router)
    app.dependency_overrides[admin.admin_guard] = lambda: None
    writes = _settings_writes()
    assert len({category for _name, category, _values in writes}) >= 5, writes
    with TestClient(app) as client:
        for name, category, values in writes:
            answer = client.put(f"/api/admin/settings/{category}", json={"values": values})
            assert answer.status_code == 200, (name, category, values, answer.text)
            assert answer.json()["updated"] == len(values) and not answer.json().get("skipped"), (
                name, category, values, answer.json())


# --- routes and files ------------------------------------------------------------------------------

# A path in the text, with or without its method: "`/api/cost`", "`GET /tasks?view=history`".
_ROUTE = re.compile(
    r"(?<![\w/.:}>*-])/(?:api|autonomy|v1|v2|sandbox|sessions|\.well-known|tasks|status|readyz|chat|"
    r"mission-control|plugins|memory|metrics|sw\.js)\b[A-Za-z0-9_\-./{}<>:]*(?:\.\.\.|\u2026)?"
)


# Paths the chapters name that are not routes of the hub.
_NOT_HUB_ROUTES = {
    "/api/v0/models": "LM Studio's own API",
    "/api/tags": "Ollama's own API",
    "/api/v1/key": "OpenRouter's own API",
    "/api/plugins": "named as the path that does not exist; the route is /plugins",
}


def _is_route(path: str) -> bool:
    if not path.endswith("/"):
        return lint.route_known(path)
    routes = json.loads(_read("tests/_snapshots/route_auth.json"))  # "/api/missions/{id}/*"
    prefix = re.sub(r"\{[^}]*\}", "{}", path)
    return any(re.sub(r"\{[^}]*\}", "{}", route.split()[-1]).startswith(prefix) for route in routes)


@pytest.mark.parametrize("name", DOCS)
def test_every_route_an_active_step_names_exists(name: str) -> None:
    unknown = []
    for number, line in _lines(name):
        for found in _ROUTE.findall(line):
            path = found.rstrip(".,:")
            if path.startswith("/v2") or "/v1/models" in path:  # the page itself; LM Studio's own API
                continue
            if "/../" in path or path in _NOT_HUB_ROUTES:  # a traversal probe is meant to fail
                continue
            if path.count("{") > path.count("}"):  # "/api/memory/decay/{ranking, decay}"
                path = path[:path.rindex("{")]
            path = re.sub(r"^/status\.\w+$", "/status", path)  # one field of the answer
            if found.endswith(("...", "\u2026")) or not _is_route(path):
                unknown.append(f"{name}:{number} {found}")
    assert not unknown, "no such route, or not one a tester can call:\n" + "\n".join(unknown)


_METHODS = r"(?:GET|POST|PUT|PATCH|DELETE|HEAD)"
_METHOD_ROUTE = re.compile(rf"\b({_METHODS}(?:\s*[/|,]\s*{_METHODS})*)`?\s+`?(/[\w\-./{{}}<>:,|*%$\u2026]*)")
_CURL_ROUTE = re.compile(r"\bcurl\b([^`]*?):8080(/[\w\-./{}<>$%]*)([^`|;]*)")

# A method and a path that do not go together, named to see that.
_REFUSED_PAIRS = {
    ("docs/test-manual/02-chat-routing-agents.md", "GET", "/api/plugins"): "named as the route that does not exist",
    ("docs/test-manual/11-channels-voice-mobile.md", "POST", "/api/voice/listening"): "expects 405",
}


@cache
def _pairs() -> tuple[set[tuple[str, str]], tuple[tuple[str, re.Pattern], ...]]:
    exact = {(route.split()[0], lint.norm_route(route.split()[1])) for route in lint.KNOWN}
    templates = tuple(
        (method, re.compile(re.escape(path).replace(r"\{\}", "[^/]+"))) for method, path in exact if "{}" in path)
    return exact, templates


def _pair_exists(method: str, path: str) -> bool:
    exact, templates = _pairs()
    path = lint.norm_route(re.sub(r"\$\w+", "{}", path))
    return (method, path) in exact or any(m == method and rx.fullmatch(path) for m, rx in templates)


def _named_pairs(line: str):
    for methods, path in _METHOD_ROUTE.findall(line):
        for method in re.findall(r"[A-Z]+", methods):
            yield method, path
    for before, path, after in _CURL_ROUTE.findall(line):
        named = re.search(r"-X ?([A-Z]+)", before + after)
        sends = re.search(r" (?:-d|--data\S*|-F|--form\S*) ", before + after)
        yield (named[1] if named else "POST" if sends else "GET"), path


@pytest.mark.parametrize("name", DOCS)
def test_every_method_and_path_an_active_step_names_go_together(name: str) -> None:
    unknown, used = [], set()
    text = re.sub(r"\\\n", "  ", _active(name))
    for line in text.split("\n"):
        for method, cited in _named_pairs(line):
            if not cited.strip("/.") or ".." in cited or "%" in cited or cited.endswith(("*", "\u2026")) or (
                    cited.count("<") != cited.count(">")):
                continue  # a traversal probe, a family of routes, or "<64 kB id>"
            if cited.startswith(("/v1/models", "/v2", "/static")):  # LM Studio's own API; the pages
                continue
            for path in lint._expand(cited):
                if (name, method, path.rstrip(".,:")) in _REFUSED_PAIRS:
                    used.add((name, method, path.rstrip(".,:")))
                elif not _pair_exists(method, path):
                    unknown.append(f"{method} {path}   in: {line.strip()[:120]}")
    assert not unknown, f"{name}: no such route:\n" + "\n".join(unknown)
    assert used == {key for key in _REFUSED_PAIRS if key[0] == name}


_TYPED_TIER = re.compile(
    rf"`({_METHODS}) (/[^` ]*)[^`]*`\s*[,(\u2014-]*\s*\(?\**(open|user|admin)\b")
_TIER_FIELD = re.compile(r"Tier:\**\s*\**(open|user|admin)\b")


@pytest.mark.parametrize("name", DOCS)
def test_the_tier_typed_beside_a_route_is_the_tier_the_hub_asks_for(name: str) -> None:
    """A step that calls a guarded route "open" sends the tester without a credential, to a 401 that is no finding."""
    tiers = {(m, lint.norm_route(p)): tier for (m, p), tier in (
        (route.split(" ", 1), tier) for route, tier in lint.AUTH.items())}
    wrong = []
    for number, line in _lines(name):
        typed = _TYPED_TIER.findall(line)
        routes = re.findall(rf"`({_METHODS}) (/[^` ]*)", line)
        if len(routes) == 1 and (field := _TIER_FIELD.search(line)):
            typed.append((*routes[0], field[1]))
        for method, path, tier in typed:
            real = tiers.get((method, lint.norm_route(path.split("?")[0])), tier)
            if real != tier:
                wrong.append(f"{name}:{number} {method} {path} is {real}, typed {tier}")
    assert not wrong, "\n".join(wrong)


# Words of a case that asks the tester to see the defect itself.
_ASKS_FOR_THE_DEFECT = re.compile(
    r"known (?:bug|gap)|current, wrong|expected-current|bugs? to confirm|hard-coded|"
    r"never reads|is (?:\w+ )?\*\*open(?: tier)?\*\*|expect \*\*blank|There is none|there is no way")


def _case_texts(chapter: str) -> dict[str, str]:
    """The text of every case still to run: its table row, or its heading with what follows it."""
    texts: dict[str, str] = {}
    under = None
    for line in _active(chapter).split("## Open gaps")[0].split("\n"):
        if m := _CASE_AT.match(line):
            under = m[1] if line.startswith("#") else None
            texts.setdefault(m[1], line)
        elif line.startswith("#"):
            under = None
        elif under:
            texts[under] += "\n" + line
    return texts


@pytest.mark.parametrize("name", CHAPTERS)
def test_a_case_does_not_ask_for_a_defect_its_own_chapter_records_as_fixed(name: str) -> None:
    cases = _case_texts(name)
    gaps = _active(name).partition("## Open gaps")[2]
    stale = set()
    for gap in re.split(r"\n(?=\d+\. |- \*\*)", gaps):
        if re.search(r"\*\*(?:FIXED|CLOSED)\b", gap):
            stale |= {case for case in re.findall(r"\b[A-Z]{3}-\d{3}[a-z]?\b", gap)
                      if _ASKS_FOR_THE_DEFECT.search(cases.get(case, ""))}
    assert not stale, f"{name}: fixed, and still asked for: {sorted(stale)}"


_SOURCE_FILE = re.compile(r"(?<![\w/.<>*{}$-])((?:[\w.-]+/)*[\w-][\w.-]*\.(?:tsx?|mjs|cjs|css|html|py|sh|ps1|bat|toml|rs))\b")

# Source names in the steps that are not files of the repository.
_NOT_REPO_FILES = {
    "9099/host.html": "a page the step tells the tester to write",
    "job.py": "a file the step tells the tester to write",
    "app.py": "a file the step tells the tester to write",
    "pkg/main.py": "a file the step tells the tester to write",
    "pkg/__init__.py": "a file the step tells the tester to write",
    "sc.bat": "a file the step tells the tester to write",
}


@cache
def _repo_files() -> tuple[str, ...]:
    skipped = {".git", "node_modules", ".venv", "target", "dist", "__pycache__"}
    found = []
    for folder, folders, files in os.walk(REPO):
        folders[:] = [f for f in folders if f not in skipped]
        root = Path(folder).relative_to(REPO).as_posix()
        found += [f"/{root}/{file}" for file in files]
    return tuple(found)


def test_every_source_file_the_active_text_names_exists() -> None:
    cited: dict[str, str] = {}
    for name in DOCS:
        for number, line in _lines(name):
            for path in _SOURCE_FILE.findall(line):
                cited.setdefault(re.sub(r"^\.+/", "", path), f"{name}:{number}")
    known = {f"/{path}": path for path in cited}
    present = {known[file[i:]] for file in _repo_files() for i in range(len(file)) if file[i] == "/" and file[i:] in known}
    missing = {path: where for path, where in cited.items() if path not in present}
    assert set(_NOT_REPO_FILES) <= set(missing), "these exceptions are not needed any more"
    assert not {p: w for p, w in missing.items() if p not in _NOT_REPO_FILES}


@pytest.mark.parametrize("name", CHAPTERS)
def test_the_chapter_lint_finds_nothing_in_the_active_steps(name: str) -> None:
    report = lint.check(REPO / name)
    problems = {
        key: report[key]
        for key in ("bad_routes", "bad_paths", "table_mismatch", "missing_sections", "wrong_prefix")
        if report[key]
    }
    assert not problems


@pytest.mark.parametrize("name", DOCS)
def test_every_file_a_manual_links_to_exists(name: str) -> None:
    folder = (REPO / name).parent
    missing = []
    for number, line in enumerate(_read(name).split("\n"), 1):
        for target in re.findall(r"\]\(([^)\s#]+)[^)]*\)", line):
            if re.match(r"[a-z]+:", target) or target in ("url",):
                continue
            if not (folder / target).exists():
                missing.append(f"{name}:{number} {target}")
    assert not missing


# --- findings of earlier runs that are repaired ----------------------------------------------------

# R8: a rejected request stayed in the list. R9: "Remember: ..." needed Ollama. S5: POST /chat had no chat of its own.
_REPAIRED = re.compile(r"\bR[89]\b|reject[- ]click|\bReject\b[^.|]*\blist\b|[\"\u201c`]Remember: |per-session `?/chat|session per chat"
                       r"|/chat`?[^|]{0,60}`session_id`")
_EXPECTED_TO_FAIL = re.compile(
    r"expected to (?:reproduce|fail)|not (?:yet )?fixed|\bunfixed\b|never having been fixed|(?<!/ )still (?:open|expects|fails)|no per-session"
    r"|may (?:not visibly|fail)|\bfails? (?:while|whenever)|(?:didn't|did not|doesn't) (?:just )?(?:update|refresh)"
    r"|No test exists|accepted honest failure|functionally broken|honest = PASS|still reproduces|\b422\b", re.I)


def _steps(text: str) -> list[str]:
    """What a tester takes as one step: a table row, or a list item or paragraph with all its lines, on one line."""
    steps, open_ = [], False
    for line in text.split("\n"):
        starts = re.match(r"\s*(?:[-*] |\d+\. |\||#|\*\*)", line)
        if not line.strip():
            open_ = False
        elif starts or not open_:
            steps.append(line.strip())
            open_ = True
        else:
            steps[-1] += " " + line.strip()
    return steps


def _asks_for_a_repaired_finding(step: str) -> bool:
    # The second column of the runbook's tables tells the finding of that day; the later ones are the step.
    cells = step.strip("|").split(" | ")
    asked = " | ".join([cells[0], *cells[2:]]) if re.match(r"\| \*\*[RS]\d\*\* \|", step) else step
    named = _REPAIRED.search(step)
    return bool(named and _EXPECTED_TO_FAIL.search(asked))


@pytest.mark.parametrize("name", DOCS)
def test_no_active_step_expects_r8_r9_or_a_chat_of_its_own_to_fail(name: str) -> None:
    assert [step[:200] for step in _steps(_active(name)) if _asks_for_a_repaired_finding(step)] == []


@pytest.mark.parametrize("step", [
    "| **R8** | **Reject click didn't update the list** | not fixed \u2014 **expected to reproduce** | Reject a card. | File it once. |",
    "| **S5** | **`POST /chat` silently dropped `session_id`** | unknown keys now 422. | `POST /chat` with a `session_id` field | 422. |",
    "Also still open from run 2 and **expected to reproduce**: no per-session `/chat` (a feature decision,\nnot a bug).",
    "- [ ] **R9 \u2014 memory/recall without Ollama** (**not fixed \u2014 expected to reproduce**). With only LM\n  Studio running",
    "- **Known regression R8 \u2014 reject:** the list may not visibly refresh.",
    "| GOV-033 | **R8** | click reject | Run 1 saw the Console list not update \u2014 if it still doesn't update, file once | MINOR |",
    "| Ollama down, LM Studio up | howard answers via LM Studio; `Remember: \u2026` may fail honestly (R9) |",
    "| CHA-004 | Stop Ollama, then \"Remember: \u2026\" | Honest failure on the recall path (run-1 R9, expected to reproduce) |",
    "7. **No test exists for the reject-click list refresh (run-1 R8).**",
    "| Chat memory intents | **`\u26a0\ufe0f The local Ollama model hit an error\u2026`** (R9, honest = PASS) | \"I don't have that\" |",
    "- **Could not verify (needs the real box):** whether run 1's R9 still reproduces in state B",
])
def test_a_step_that_expects_one_of_them_is_found(step: str) -> None:
    joined, = _steps(step)
    assert _asks_for_a_repaired_finding(joined)


def test_the_owner_step_of_the_manual_pass_no_longer_explains_old_expectations() -> None:
    step = _read("docs/OWNER_TASKS.md").split('<a id="step-manual-pass"></a>')[1].split('\n<a id="')[0]
    assert "COWORK_QA_RUNBOOK.md" in step and "MANUAL_TESTING.md" in step
    assert not re.search(r"\bS5\b|\bR[89]\b", step)


def test_the_gap_ledger_knows_the_audit_signal_that_the_running_head_shows() -> None:
    row, = re.findall(r"(?m)^\| G04 \|.*$", _active("docs/test-manual/15-audit-gap-verification.md"))
    cells = [cell.strip() for cell in row.strip("|").split("|")]
    label, = re.findall(r"chainLabelLong: '(Audit [^']+)'", _read("frontend/src/signals/trust-signals.ts"))
    head = _read("frontend/src/frame/RunningHead.tsx")
    assert "= useAuditVerify(" in head and "frontend/src/frame/RunningHead.tsx" in cells[3]
    assert f"**{label}**" in cells[1] and cells[5] == "\u2705", row


@pytest.fixture
async def lm_studio_alone(hub, monkeypatch):  # noqa: F811
    """The hub with one local model server that is not Ollama, as the owner of the manual pass has it."""
    server = Provider("lm-studio")
    for name in ("JARVIS_DEEP_MODEL", "JARVIS_ROLE_DEEP_MODEL"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("JARVIS_LM_STUDIO_URL", server.url.removesuffix("/v1"))
    monkeypatch.setenv("JARVIS_OLLAMA_URL", "http://127.0.0.1:9")
    for agent in ("jarvis", "howard"):
        hub.orch.agents[agent] = Agent(agent, {}, hub.orch.llm_router)
    try:
        await hub.orch.llm_router.detect()
        yield hub
    finally:
        server.stop()


async def _say(hub, message: str, **more) -> dict:  # noqa: F811
    answer = await hub.app.post("/chat", json={"message": message, **more})
    assert answer.status_code == 200, answer.text
    return answer.json()


async def test_s5_and_r9_of_the_runbook_hold_as_it_now_says(lm_studio_alone) -> None:
    hub = lm_studio_alone  # noqa: F811
    first, second = [(await _say(hub, "/new"))["session_id"] for _ in range(2)]
    assert first != second
    note = "Note for later: espresso grind 14 clicks."
    remember = "Remember: my espresso grind is 14 clicks."
    replies = {first: await _say(hub, note, session_id=first), second: await _say(hub, remember, session_id=second)}
    for session, sent in ((first, note), (second, remember)):
        reply = replies[session]
        assert reply["session_id"] == session and reply["reply"] == "answer from lm-studio"
        view = (await hub.app.get(f"/sessions/{session}/view")).json()
        assert [turn["content"] for turn in view["turns"]] == [sent, "answer from lm-studio"]
    # R9: the word goes to Howard, whose own model is Ollama's; the model at hand answers and the reply says so.
    assert replies[first]["notices"] == []
    told, = replies[second]["notices"]
    assert "Ollama was not running" in told["text"] and "was used instead" in told["text"]
    unknown = await hub.app.post("/chat", json={"message": note, "session_id": "no-such-chat"})
    assert (unknown.status_code, unknown.json()["error"]) == (404, "session_not_found")

    rows = {row[2:8]: row for row in _active(RUNBOOK).split("\n") if re.match(r"\| \*\*(?:S5|R9)\*\* \|", row)}
    assert "422" not in rows["**S5**"] and "404 `session_not_found`" in rows["**S5**"]
    assert "Ollama was not running" in rows["**R9**"]


async def test_the_memory_steps_do_with_their_own_sentences_what_they_say(lm_studio_alone) -> None:
    hub = lm_studio_alone  # noqa: F811
    case = _read("docs/test-manual/09-memory-knowledge.md").split("#### MEM-021")[1].split("\n#### ")[0]
    steps = " ".join(case.split("- **Steps:**")[1].split("**State A")[0].split())
    sentences = re.findall(r"`([^`]+\.)`", steps)
    noted = [(await _say(hub, sentence))["notices"] != [] for sentence in sentences]
    assert noted == [True, True, False, False], sentences
    expected = " ".join(case.split("- **Expected:** A")[1].split("B \u2192")[0].split())
    for sentence, carries in zip(sentences, noted, strict=True):
        assert (f"`{sentence.split(':')[0]}:`" in expected) is carries, sentence

    # JRN-035 runs with the posture that its journey sets up first.
    posture = await hub.app.put("/api/admin/settings/product", json={"values": {"posture": "companion_wave1"}})
    assert posture.status_code == 200 and hub.orch.memory.embed_turns is True
    row = next(row for row in _active("docs/test-manual/13-scenarios-and-chaos.md").split("\n") if row.startswith("| JRN-035 |"))
    (told, address), = re.findall(r'"([^"]+)" then `GET ([^`]+)`', row)
    await _say(hub, told)
    await asyncio.gather(*hub.orch.memory._embed_pending)      # the message is indexed beside the reply
    assert told in (await hub.app.get(address)).text


# --- the checklist ------------------------------------------------------------------------------


def _headings(text: str) -> list[str]:
    return [line for line in text.split("\n") if line.startswith("## ")]


def test_the_checklist_has_one_section_per_letter() -> None:
    letters = re.findall(r"(?m)^## (?:⭐ )?([A-Z]\d?|\d+)\. ", _read(CHECKLIST))
    assert sorted(set(letters)) == sorted(letters), letters
    assert [h for h in _headings(_active(CHECKLIST)) if h.startswith("## L")] == [
        "## L. Cloud LLM routing, cost & LOCAL_ONLY proof  🔑🤖"
    ]


def test_every_area_of_the_run_record_is_a_section_a_tester_can_run() -> None:
    active = _active(CHECKLIST)
    record = active.split("## 0. Run record")[1].split("\n---")[0]
    rows = re.findall(r"(?m)^\| (\S+) \| [^|]+ \| [^|]*\| \|$", record)
    sections = re.findall(r"(?m)^## (?:(⭐) B0|([A-Z]\d?))\. ", active)
    names = [star or letter for star, letter in sections]
    assert sorted(rows) == sorted(set(names) - {"J", "K"}), "the run record and the sections differ"


def test_the_owner_host_gate_reads_as_cleared_and_blocks_nothing() -> None:
    text = _read(CHECKLIST)
    section = text.split("## N. AI-OS owner-host v1 proof (A8)")[1].split("\n## ")[0]
    assert "cleared on 2026-08-28" in section and "blocks nothing" in section
    sign_off = text.split("**Sign-off:**")[1].split("\n---")[0]
    assert "§N" in sign_off and "cleared on 2026-08-28" in sign_off and "blocks nothing" in sign_off
    for name in DOCS:
        assert not re.search(r"(?i)blocking 1\.0 gate|that block tagging|☐ §N", _active(name)), name


def test_no_test_count_is_typed_into_a_manual_step() -> None:
    """The counts live in project-status.json and move with almost every change."""
    smoke = _read(CHECKLIST).split("## J. Regression smoke")[1].split("\n## ")[0]
    assert "project-status.json" in smoke
    for name in (CHECKLIST, RUNBOOK, TEST_DRIVE, DEEP_MANUAL):
        for number, line in _lines(name):
            assert not re.search(
                r"\*\*[\d,]{2,}\*\* (?:backend|vitest|tests)|(?:frontend|mobile) \*\*\d+|→ \**[\d,]{3,}\** (?:passed|tests)",
                line,
            ), f"{name}:{number} {line}"


# --- the prompt the owner pastes ------------------------------------------------------------------


def _launch_prompt() -> str:
    section = _read(RUNBOOK).split("### 8a.")[1].split("### 8b.")[0]
    return section.split("```text")[1].split("```")[0]


def test_every_path_the_launch_prompt_names_exists() -> None:
    prompt = _launch_prompt()
    paths = re.findall(r"\b(?:docs|scripts|agents|tests|frontend)/[\w./<>-]*[\w/>]", prompt)
    assert "docs/archive/qa-runs/" in paths and "scripts/qa_audit_probes.py" in paths
    for path in paths:
        target = path.split("<")[0]  # docs/qa-runs/<date>-run3.md: the folder must be there
        assert (REPO / target).exists(), path
    for name in re.findall(r"\b[\w-]+\.(?:txt|py|json)\b", prompt):
        assert any((REPO / folder / name).exists() for folder in (".", "scripts")), name


def test_the_launch_prompt_finds_the_run_reports_and_a_folder_windows_has() -> None:
    prompt = _launch_prompt()
    assert (REPO / "docs/archive/qa-runs/2026-07-24-cowork-run.md").is_file()
    assert "docs/archive/qa-runs/2026-07-24-cowork-run.md" in prompt
    assert "$env:TEMP" in prompt
    assert "/tmp/" not in prompt
