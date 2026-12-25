"""page-cli-commands: ``docs/cli-command-families.md`` decides every Hermes command family.

The Hermes list is read from the frozen inventory and the Nerva list from the live command tree,
so neither side can move without the page. The one-shot promise the page makes is run here; its
other rules are in ``tests/test_nerva_oneshot.py``.
"""

from __future__ import annotations

import re
import shlex
from pathlib import Path

import pytest

from agents.cli.nerva import EXIT_USAGE, build_parser, command_tree
from tests.test_nerva_cli import _FakeHub, _run

REPO = Path(__file__).resolve().parents[1]
PAGE = REPO / "docs" / "cli-command-families.md"
INVENTORY = REPO / "docs" / "research" / "hermes-inventory-v2026.8.31" / "01-cli-a.md"
CODE = re.compile(r"`([^`\n]+)`")


def _section(title: str) -> str:
    text = PAGE.read_text(encoding="utf-8")
    start = text.index(f"\n## {title}\n") + len(title) + 5
    end = text.find("\n## ", start)
    return text[start:end if end != -1 else len(text)]


def _rows(title: str) -> dict[str, list[str]]:
    """The table of one section: the family of each row and its other cells."""
    found: dict[str, list[str]] = {}
    for line in _section(title).splitlines():
        cells = [cell.strip() for cell in line.strip().strip("|").split("|")]
        if line.startswith("| `"):
            name = cells[0].strip("`")
            assert name not in found, f"{name} has two rows"
            found[name] = cells[1:]
    return found


def _hermes() -> list[str]:
    usage = re.search(r"\{(chat,model,moa,[^}]+)\}", INVENTORY.read_text(encoding="utf-8"))
    return usage.group(1).split(",")


@pytest.fixture(scope="module")
def live() -> set[str]:
    return set(command_tree(build_parser()))


def test_every_hermes_family_and_every_nerva_family_is_decided_once(live):
    hermes = _hermes()
    both = CODE.findall(_section("In both").split("\n\nA shared name")[0])
    missing, own = _rows("Not in Nerva"), _rows("Only in Nerva")
    assert len(hermes) == len(set(hermes)) == 72 and "the 72 top-level commands" in PAGE.read_text(encoding="utf-8")
    assert len(both) == len(set(both))
    assert set(both) == set(hermes) & live
    assert set(missing) == set(hermes) - live, "a listed command exists, or a family is undecided"
    assert set(own) == live - set(hermes)
    assert set(_rows("In both")) <= set(both)


def test_each_missing_family_has_a_reason_and_a_way_and_the_command_refuses_it():
    for family, cells in _rows("Not in Nerva").items():
        assert len(cells) == 2 and all(len(cell) > 6 for cell in cells), family
        code, out, _err, hub = _run([family])
        assert (code, out, hub.calls) == (EXIT_USAGE, "", []), family
    for family in re.findall(r"`hermes ([a-z-]+)`", _section("Not in Nerva")):
        assert _run([family])[0] == EXIT_USAGE, family


def test_every_replacement_the_page_names_exists():
    from agents.core.commands import build_default_registry

    text = PAGE.read_text(encoding="utf-8")
    parser, slash = build_parser(), build_default_registry()
    for command in (span for span in CODE.findall(text) if span.startswith("nerva ")):
        if command == "nerva FAMILY --help":
            continue
        try:
            parser.parse_args(shlex.split(command)[1:])
        except SystemExit:
            pytest.fail(f"the page names a command the CLI refuses: {command}")
    for name in (span[1:] for span in CODE.findall(text) if span.startswith("/")):
        assert slash.get(name) is not None, f"no chat command /{name}"
    for span in (span for span in CODE.findall(text) if span.startswith("python ") and not span.startswith("python -m")):
        assert (REPO / span.split()[1]).is_file(), span
    for link in re.findall(r"\]\(([^)#]+)", text):
        assert (PAGE.parent / link).is_file(), link


def test_the_one_shot_form_prints_the_answer_alone_and_approves_nothing():
    code, out, err, _hub = _run(["chat", "-z", "QUESTION"], hub=_FakeHub({"POST /chat": {"reply": "the answer"}}))
    assert (code, out, err) == (0, "the answer\n", "")
    queued = _FakeHub({"POST /chat": {"reply": "on it", "pending_approvals": [7]}})
    code, out, err, hub = _run(["chat", "-z", "QUESTION"], hub=queued)
    assert (code, out) == (1, "") and "nerva approvals" in err
    assert [call[:2] for call in hub.calls] == [("POST", "/chat")], "nothing was decided"
