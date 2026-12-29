"""H136 — the hub's side of the catalogues: what it says in two languages itself, and what the pages have Romanian for.

The gate of the pages' catalogues is ``frontend/src/test/i18n-completeness.test.ts``. A few of them have Romanian only:
the hub names the thing, by a code and in English, and the page shows that English when it has no words of its own.
"""
from __future__ import annotations

import ast
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PAGES = ROOT / "frontend" / "src"
QUOTED = r"'((?:[^'\\]|\\.)*)'"


def table(file: str, name: str) -> dict[str, list[str]]:
    """The entries of ``const NAME: … = { key: 'words' }`` or ``{ key: ['words', 'more words'] }``."""
    source = (PAGES / file).read_text(encoding="utf-8")
    body = re.search(rf"const {name}\b[^=]*= \{{(.*?)\}};", source, re.S)
    assert body, f"{file} has no {name}"
    # A sentence that several rows share is a constant of its own.
    shared = dict(re.findall(rf"const ([A-Z]+) = {QUOTED};", source))
    written = re.sub(r"\b(" + "|".join(shared) + r")\b(?=\])", lambda m: f"'{shared[m[1]]}'", body[1]) if shared else body[1]
    rows = re.findall(rf"(?:'([\w-]+)'|(\w+)): (\[.*?\](?=,|\s)|{QUOTED})", written)
    return {quoted or bare: re.findall(QUOTED, value) for quoted, bare, value, _ in rows}


def hub_names():
    from agents.core import failure_surface
    from agents.core.autonomy.jobs import BLUEPRINTS
    from agents.core.memory.providers import PROVIDERS

    fields = [field for blueprint in BLUEPRINTS.values() for field in blueprint["fields"]]
    typed = {field["key"] for field in fields if field["type"] not in ("time", "weekdays")} - {"schedule_text", "scope"}
    options = {option for field in fields if field["type"] == "enum" for option in field["options"]}
    return {
        ("panels/job-words.ts", "BLUEPRINTS"): (set(BLUEPRINTS), 2),
        ("panels/job-words.ts", "FIELDS"): (typed | options, 1),
        ("panels/job-builder.tsx", "ROUTES_RO"): ({"origin", "all"}, 2),
        ("panels/search-memory.tsx", "RO"): ({one.name for one in PROVIDERS.list()}, 1),
        ("turn-failure.tsx", "FAILURE_RO"): (set(failure_surface.CODES), 2),
        ("turn-failure.tsx", "SIGN_IN_RO"): (set(failure_surface._SIGN_IN), 2),
        ("turn-failure.tsx", "PORTAL_RO"): (set(failure_surface._PORTAL), 2),
    }


def test_the_pages_have_romanian_words_for_each_name_the_hub_gives_them():
    for (file, name), (names, texts) in hub_names().items():
        words = table(file, name)
        assert set(words) == names, f"{file} {name}"
        assert {key: row for key, row in words.items() if len(row) != texts or not all(text.strip() for text in row)} == {}, f"{file} {name}"


def test_the_two_routing_words_are_those_of_the_hub():
    from agents.core.autonomy import jobs_routes

    assert {jobs_routes.ORIGIN, jobs_routes.ALL} == {"origin", "all"}


def test_the_sentences_of_a_run_that_have_romanian_words_are_ones_the_hub_writes():
    source = (PAGES / "panels/job-words.ts").read_text(encoding="utf-8")
    body = re.search(r"const SUMMARIES\b[^=]*= \{(.*?)\};", source, re.S)
    assert body
    rows = re.findall(rf"{QUOTED}:\s*{QUOTED}", body[1])
    hub = "".join(path.read_text(encoding="utf-8") for path in (ROOT / "agents/core/autonomy").glob("jobs*.py"))
    assert len(rows) == 4 and all(romanian.strip() for _, romanian in rows)
    # A reminder's sentence is "reminder " and then what became of its delivery.
    assert [sentence for sentence, _ in rows if f'"{sentence.removeprefix("reminder ")}"' not in hub] == []


#: What people say to Nerva in each language, not what it says to them: one language may have more of those.
HEARD = {"agents/core/voice/dictation.py"}


def in_two_languages():
    """``{"ro": …, "en": …}`` wherever the hub has one written out: ``(where, {"ro": node, "en": node})``."""
    for path in sorted((ROOT / "agents").rglob("*.py")):
        if path.relative_to(ROOT).as_posix() in HEARD:
            continue
        source = path.read_text(encoding="utf-8")
        if '"ro":' not in source and "'ro':" not in source:
            continue
        for node in ast.walk(ast.parse(source)):
            if isinstance(node, ast.Dict):
                keys = [key.value if isinstance(key, ast.Constant) else None for key in node.keys]
                if set(keys) == {"ro", "en"}:
                    yield f"{path.relative_to(ROOT).as_posix()}:{node.lineno}", dict(zip(keys, node.values, strict=True))


def shape(node: ast.AST) -> object:
    """What has to be the same in both languages: the keys, the number of texts, and the places to fill in."""
    if isinstance(node, ast.Dict):
        return {key.value if isinstance(key, ast.Constant) else ast.dump(key): shape(value) for key, value in zip(node.keys, node.values, strict=True)}
    if isinstance(node, ast.Tuple | ast.List):
        return [shape(item) for item in node.elts]
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return sorted(set(re.findall(r"\{(\w*)\}", node.value)))
    if isinstance(node, ast.JoinedStr):
        return sorted({ast.dump(part.value) for part in node.values if isinstance(part, ast.FormattedValue)})
    return type(node).__name__


def test_what_the_hub_says_itself_is_whole_in_both_languages():
    found = list(in_two_languages())
    assert len(found) > 15
    for where, words in found:
        ro, en = shape(words["ro"]), shape(words["en"])
        if isinstance(ro, dict) and isinstance(en, dict):
            # An empty English table: the names it is asked by are the English words, and an unknown one is shown as it is.
            ro = {key: value for key, value in ro.items() if en.get(key) != {}}
            en = {key: value for key, value in en.items() if value != {}}
        assert ro == en, where
        for node in words.values():
            texts = [part.value for part in ast.walk(node) if isinstance(part, ast.Constant) and isinstance(part.value, str)]
            assert not texts or any(text.strip() for text in texts), where
            if not isinstance(node, ast.JoinedStr):
                assert all(text.strip() for text in texts), where
        romanian = "".join(part.value for part in ast.walk(words["ro"]) if isinstance(part, ast.Constant) and isinstance(part.value, str))
        assert not re.search("[ŞşŢţ]", romanian), where
