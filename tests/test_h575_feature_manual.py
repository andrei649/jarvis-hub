"""H575: a manual with a page for each thing Nerva does: what it does, an example, its limits, its settings, and where that comes from.

The pages are read the way the app and the site read them, and the hub's own routes answer the search.
"""

from __future__ import annotations

import json
import re
import sys
import types
from pathlib import Path

import pytest
from starlette.testclient import TestClient

from agents import __version__
from agents.core import help_index, settings_db
from agents.core.help_index import MANUAL

REPO = Path(__file__).resolve().parents[1]
PAGES = [page for page in help_index.catalog().pages.values() if page.manual]
OWNER = {"X-User-Token": "h575-owner"}


@pytest.fixture
def hub(monkeypatch):
    from agents import web

    monkeypatch.setattr(web.app, "dependency_overrides", {})            # the real guards
    monkeypatch.setattr(web, "USER_TOKEN", "h575-owner")
    return TestClient(web.app)


def test_a_search_finds_the_feature_page_with_its_settings_limits_and_version(hub):
    found = hub.get("/api/help/search", params={"q": "remind every weekday"}, headers=OWNER).json()["results"]
    assert found[0]["slug"] == "automations" and "weekday" in found[0]["snippet"].casefold()
    page = hub.get("/api/help/docs/automations", headers=OWNER).json()["markdown"]
    parts = {row["title"]: row for row in help_index.sections(page) if row["level"] == 2}
    assert [name for name in parts if name in (*help_index.PARTS, "Settings", "Where this comes from")] == [*help_index.PARTS, "Settings", "Where this comes from"]
    # A setting is told with the words and the value that the program itself has for it.
    row = next(row for row in settings_db.DEFAULTS if (row["category"], row["key"]) == ("jobs", "run_timeout_seconds"))
    assert f"| `jobs.run_timeout_seconds` | {row['label']} | `{row['value']}` |" in page
    assert f"This page describes Nerva {__version__}." in page
    named = re.findall(r"`(tests/[^`]+)`", page)
    assert named and all((REPO / name).is_file() for name in named)


def test_a_search_answers_with_the_words_around_it_and_only_to_who_may_read(hub):
    assert hub.get("/api/help/search", params={"q": "weekday"}).status_code == 401
    nothing = hub.get("/api/help/search", params={"q": "xylophone quartz"}, headers=OWNER).json()
    assert nothing == {"query": "xylophone quartz", "results": []}
    assert hub.get("/api/help/search", params={"q": "   "}, headers=OWNER).json()["results"] == []
    listed = hub.get("/api/help/index.json", headers=OWNER).json()
    assert [page["slug"] for page in listed["pages"]] == list(help_index.catalog().pages) and listed["version"] == __version__
    assert listed["pages"][0]["url"] == "/v2/console/docs?doc=user-guide"
    whole = hub.get("/api/help/llms.txt", params={"full": 1}, headers=OWNER)
    assert whole.headers["content-type"].startswith("text/plain") and "# Automations" in whole.text


def test_the_pages_say_nothing_that_the_program_does_not_have():
    assert help_index.problems() == []


@pytest.mark.parametrize("page", PAGES, ids=lambda page: page.slug)
def test_every_page_shows_the_thing_done_and_says_what_it_does_not_do(page):
    facts, body = help_index.about(help_index.source(page))
    assert 20 < len(facts["summary"]) < 200 and facts["summary"].endswith(".")
    heads = help_index.sections(body)
    assert heads[0]["level"] == 1 and heads[0]["title"] == page.title
    lines = body.split("\n")
    cut = {row["title"]: lines[row["line"] + 1:next((later["line"] for later in heads if later["line"] > row["line"] and later["level"] <= 2), None)] for row in heads if row["level"] == 2}
    assert sum(line.startswith("- ") for line in cut["What it does"]) >= 4 and sum(line.startswith("- ") for line in cut["Limits"]) >= 3
    assert len(" ".join(cut["Example"]).split()) > 20
    assert 30 <= len(lines) <= 130 and not re.search(r"\b(?:H\d{3}|powerful|seamless|robust|simply)\b", body)


def test_every_file_of_the_manual_is_on_the_list():
    assert sorted(path.relative_to(REPO).as_posix() for path in (REPO / MANUAL).rglob("*.md")) == sorted(page.path for page in PAGES)


# ── what the check refuses ───────────────────────────────────────────────────

GOOD = """---
summary: It does one thing.
settings: jobs.wake
variables: JARVIS_COMPANY_MODE
pages: /v2/jobs
commands: nerva jobs list
tests: tests/test_a.py
---
# A

## What it does

It lists jobs with `nerva jobs list` or `/jobs`.

## Example

```bash
nerva jobs create --name "A b" --when "every day at 7" --action '{"type": "remind", "message": "x"}'   # one line
/remind tomorrow at 9 | call
```

## Limits

None.
"""


def small(root, text):
    (root / "docs/manual").mkdir(parents=True, exist_ok=True)
    (root / "tests").mkdir(exist_ok=True)
    (root / "tests/test_a.py").write_text("", encoding="utf-8")
    (root / "desktop/src-tauri").mkdir(parents=True, exist_ok=True)
    (root / "desktop/src-tauri/hud-routes.json").write_text(json.dumps({"main": ["/v2/jobs"]}), encoding="utf-8")
    (root / "docs/manual/a.md").write_text(text, encoding="utf-8")
    (root / "docs/public-docs.json").write_text(json.dumps({"schema": 1, "groups": ["All"], "pages": [
        {"slug": "a", "title": "A", "path": "docs/manual/a.md", "group": "All"}]}), encoding="utf-8")
    return help_index.problems(root)


@pytest.mark.parametrize("old, new, said", [
    ("jobs.wake", "jobs.sleep", "docs/manual/a.md: jobs.sleep is none of the program's settings"),
    ("JARVIS_COMPANY_MODE", "JARVIS_COMPANY_MOOD", "docs/manual/a.md: JARVIS_COMPANY_MOOD is none of the program's variables"),
    ("pages: /v2/jobs", "pages: /v2/gone", "docs/manual/a.md: /v2/gone is none of the program's pages"),
    ("commands: nerva jobs list", "commands: nerva jobs sing", "docs/manual/a.md: there is no command `nerva jobs sing`"),
    ("tests/test_a.py", "tests/test_b.py", "docs/manual/a.md: the test tests/test_b.py is not there"),
    ("tests: tests/test_a.py\n", "", "docs/manual/a.md: names no test"),
    ("## Limits\n\nNone.\n", "", "docs/manual/a.md: has no part called 'Limits', or not in its place"),
    ("--when", "--wen", "docs/manual/a.md:18: Nerva does not understand `nerva jobs create --name \"A b\" --wen \"every day at 7\" --action '{\"type\": \"remind\", \"message\": \"x\"}'   # one line`"),
    ("`/jobs`", "`/jobz`", "docs/manual/a.md:13: Nerva does not understand `/jobz`"),
])
def test_a_page_that_names_something_the_program_does_not_have_is_refused(tmp_path, old, new, said):
    assert small(tmp_path, GOOD) == []
    assert small(tmp_path, GOOD.replace(old, new, 1)) == [said]


def test_the_packaged_program_carries_the_pages_and_nothing_else_of_the_folder(monkeypatch):
    """The recipe is run as PyInstaller runs it, with stand-ins for its parts."""
    hooks = types.ModuleType("PyInstaller.utils.hooks")
    hooks.collect_submodules = lambda _name: []
    for name in ("PyInstaller", "PyInstaller.utils"):
        monkeypatch.setitem(sys.modules, name, types.ModuleType(name))
    monkeypatch.setitem(sys.modules, "PyInstaller.utils.hooks", hooks)
    monkeypatch.setattr(sys, "path", list(sys.path))
    seen = {}
    given = {"SPECPATH": str(REPO / "packaging"), "Analysis": lambda *_a, datas, **_k: seen.update(datas=datas) or types.SimpleNamespace(pure=[], scripts=[], binaries=[], datas=[]),
             "PYZ": lambda *_a, **_k: None, "EXE": lambda *_a, **_k: None, "COLLECT": lambda *_a, **_k: None}
    recipe = REPO / "packaging/nerva.spec"
    exec(compile(recipe.read_text(encoding="utf-8"), str(recipe), "exec"), given)
    packed = {(Path(folder) / Path(file).name).as_posix() for file, folder in seen["datas"]}
    assert "agents/core/env_registry.json" in packed
    assert {name for name in packed if name.startswith("docs/")} == {help_index.LIST, *(page.path for page in help_index.catalog().pages.values())}
