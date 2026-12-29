"""The texts of docs/BRAND_BOOK.md that are pasted in public are true today (A4, repository metadata).

The counts come from project-status.json and the channels from the code. A text is judged alone,
because that is how it is pasted."""

import json
import re

import pytest

from tests.test_o26_p3_6_landing_page import (
    CONDITIONAL_PROMISES,
    REMOVED,
    ROOT,
    _agent_claims,
    _channels,
    _is_true_floor,
)

BOOK = (ROOT / "docs" / "BRAND_BOOK.md").read_text(encoding="utf-8")
STATUS = json.loads((ROOT / "project-status.json").read_text(encoding="utf-8"))


def section(number: int) -> str:
    found = re.search(rf"^## {number}\. .*?(?=^## {number + 1}\. )", BOOK, re.M | re.S)
    assert found, number
    return re.sub(r"^> ?", "", found.group(0), flags=re.M)


def field(name: str) -> str:
    return re.search(rf"^\| \*\*{name}\*\* \| (.+) \|$", section(9), re.M).group(1)


def test_every_count_of_agents_is_the_roster():
    claims = _agent_claims(BOOK) + [int(n) for n in re.findall(r"\b(\d+) specialists\b", BOOK)]
    assert len(claims) >= 5 and set(claims) == {STATUS["active_agents"]}
    named = re.search(r"^\| Individual agents \| ([^|]+) \|", BOOK, re.M).group(1)
    assert len(re.split(r"[,·]", named)) == STATUS["active_agents"]


def test_every_other_count_is_a_floor_that_still_says_something():
    counts = {"tests": STATUS["tests"]["backend"], "HTTP routes": STATUS["routes"],
              "for the interface": STATUS["tests"]["frontend"]}
    claims = [(int(n.replace(",", "")), what) for n, what in re.findall(
        r"([\d,]+)\+ (?:automated Python )?(tests|HTTP routes|for the interface)", re.sub(r"\s+", " ", BOOK))]
    assert {what for _n, what in claims} == set(counts) and len(claims) >= 5
    for claim, what in claims:
        assert _is_true_floor(claim, counts[what]), (claim, what, counts[what])


@pytest.mark.parametrize("number", [3, 8, 9])
def test_a_text_to_paste_names_nothing_removed_and_says_what_has_to_be_switched_on(number):
    text = section(number)
    for name in (*REMOVED, "argus"):
        assert not re.search(rf"\b{name}\b", text, re.I), name
    for piece in re.split(r"\n\s*\n|\n(?=\|)", text):
        flat = re.sub(r"[\s*]+", " ", piece)
        for promise, (wanted, condition) in CONDITIONAL_PROMISES.items():
            assert not re.search(wanted, flat, re.I) or re.search(condition, flat, re.I), (promise, flat)


def test_the_repository_fields_fit_what_github_takes():
    description = field("Description").strip("`")
    assert 40 < len(description) <= 350
    offered = {name for name in ("telegram", "email", "sms", "signal") if re.search(rf"\b{name}\b", description, re.I)}
    assert offered == {"telegram"} <= _channels(), "the channels that ship"
    topics = re.findall(r"`([^`]+)`", field("Topics"))
    assert 5 < len(topics) <= 20 and all(re.fullmatch(r"[a-z0-9][a-z0-9-]{0,49}", topic) for topic in topics)


def test_the_short_texts_keep_their_length():
    parts = dict(re.findall(r"\*\*([^*]+):\*\*\n(.+?)(?=\n\n)", section(8), re.S))
    flat = {name: re.sub(r"\s+", " ", text).strip() for name, text in parts.items()}
    assert len(flat["One-liner (≤140 chars)"]) <= 140
    assert len(re.findall(r"[\w$/-]+", flat["Under 30 words"])) < 30
    assert 80 <= len(re.findall(r"[\w$/,+-]+", flat["100 words"])) <= 125
