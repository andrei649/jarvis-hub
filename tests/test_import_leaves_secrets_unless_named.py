"""SW-02: an import copies tokens only when the person names them, and says how many it left."""
from __future__ import annotations

import io
import json
import re
import shlex
from pathlib import Path

import pytest

from agents.cli import nerva
from scripts import nerva_import

VALUES = ("sample-value-one", "sample-value-two", "sample-value-three")


@pytest.fixture
def world(tmp_path, monkeypatch):
    hermes, codex = tmp_path / "copy" / ".hermes", tmp_path / "copy" / ".codex"
    (hermes / "memories").mkdir(parents=True)
    codex.mkdir()
    (hermes / "SOUL.md").write_text("Be terse.\n", encoding="utf-8")
    (hermes / "memories" / "MEMORY.md").write_text("- Name: Ana Test\n", encoding="utf-8")
    (hermes / ".env").write_text(
        f"SAMPLE_API_KEY={VALUES[0]}\nexport BOT_TOKEN='{VALUES[1]}'\nLOG_LEVEL=info\n", encoding="utf-8")
    (codex / "config.toml").write_text(f'model = "m"\napi_key = "{VALUES[2]}"\n', encoding="utf-8")
    monkeypatch.setenv("JARVIS_HOME", str(tmp_path / "data"))
    return tmp_path


def by_command(world, capsys, *words: str) -> tuple[int, str]:
    """`nerva import plan|apply ...`"""
    out, err = io.StringIO(), io.StringIO()
    code = nerva.main(["import", *words, "--home", str(world / "copy")],
                      context=nerva.Context(environ={"JARVIS_HOME": str(world / "data")}, out=out, err=err))
    return code, out.getvalue() + err.getvalue()


def by_script(world, capsys, verb: str, *words: str) -> tuple[int, str]:
    """`scripts/nerva_import.py [--apply] ...`"""
    from agents.core import secrets
    from agents.core.paths import data_path

    with pytest.MonkeyPatch.context() as patch:            # its default was fixed when it was imported
        patch.setattr(secrets, "DEFAULT_STORE", data_path("security", "secrets.enc"))
        code = nerva_import.main([*(["--apply"] if verb == "apply" else []), *words, "--home", str(world / "copy")])
    said = capsys.readouterr()
    return code, said.out + said.err


BOTH = pytest.mark.parametrize("run", [by_command, by_script])


def stored(world: Path) -> set[str]:
    """The names the hub itself finds: it looks in one store only, whichever command filled it."""
    from agents.core.integration_keys import _store
    from agents.core.paths import data_path

    return set(_store().names()) if data_path("security", "secrets.enc").exists() else set()


def left_lines(said: str) -> list[str]:
    return [line for line in said.splitlines() if "left behind" in line]


@BOTH
def test_an_import_with_default_options_leaves_the_tokens_and_says_so_in_one_line(world, capsys, run):
    for verb in ("plan", "apply"):
        code, said = run(world, capsys, verb, "--from", "hermes")
        assert code == 0, said
        [line] = left_lines(said)
        assert "2 tokens" in line and "--only skills,persona,memory,tokens" in line
        assert not list(world.glob("data/**/secrets.enc*"))
        assert not any(value in said for value in VALUES)
    assert (world / "data" / "imports" / "imports.db").is_file()                 # the rest was imported
    held = b"".join(p.read_bytes() for p in (world / "data").rglob("*") if p.is_file())
    assert not any(value.encode() in held for value in VALUES)


@BOTH
def test_following_that_line_copies_exactly_the_tokens_it_counted(world, capsys, run):
    code, said = run(world, capsys, "apply")
    [line] = left_lines(said)
    assert code == 0 and "3 tokens" in line and "hermes 2" in line and "codex 1" in line
    advice = shlex.split(re.search(r"--only [a-z,]+", line).group())
    code, said = run(world, capsys, "plan", *advice)
    assert code == 0 and "2 would_store" in said and left_lines(said) == [] and stored(world) == set()
    code, said = run(world, capsys, "apply", *advice)
    assert code == 0 and "2 stored" in said and left_lines(said) == []
    assert stored(world) == {"SAMPLE_API_KEY", "BOT_TOKEN", "CODEX_API_KEY"}
    # What is there already is not promised again; a plan that would replace it says so.
    code, said = run(world, capsys, "plan", *advice)
    assert code == 0 and "2 skipped" in said and "would_store" not in said
    code, said = run(world, capsys, "plan", *advice, "--overwrite-tokens")
    assert code == 0 and "2 would_store" in said


@BOTH
def test_a_narrower_choice_counts_the_tokens_too_and_keeps_that_choice_in_its_advice(world, capsys, run):
    code, said = run(world, capsys, "apply", "--from", "codex", "--only", "memory")
    [line] = left_lines(said)
    assert code == 0 and "1 token left behind" in line and line.rstrip(" ).").endswith("--only memory,tokens")
    assert stored(world) == set()


@BOTH
def test_nothing_is_said_about_tokens_when_there_are_none(world, capsys, run):
    (world / "copy" / ".hermes" / ".env").write_text("LOG_LEVEL=info\n", encoding="utf-8")
    code, said = run(world, capsys, "apply", "--from", "hermes")
    assert code == 0 and "[APPLIED]" in said and left_lines(said) == []


@BOTH
def test_the_json_report_carries_the_count_and_the_way_to_include_them(world, capsys, run):
    code, said = run(world, capsys, "plan", "--from", "hermes", "--json")
    [report] = json.loads(said)
    assert code == 0 and "tokens" not in report["sections"]
    assert report["tokens_left_behind"] == {"count": 2, "include_with": "--only skills,persona,memory,tokens"}
    code, said = run(world, capsys, "plan", "--from", "hermes", "--json", "--only", "tokens")
    assert "tokens_left_behind" not in json.loads(said)[0]


@BOTH
def test_overwriting_saved_tokens_without_naming_tokens_is_refused_and_writes_nothing(world, capsys, run):
    code, said = run(world, capsys, "apply", "--overwrite-tokens")
    assert code == 2 and "--only skills,persona,memory,tokens" in said
    assert not (world / "data").exists()
    assert run(world, capsys, "apply", "--overwrite-tokens", "--only", "tokens")[0] == 0
    assert stored(world) == {"SAMPLE_API_KEY", "BOT_TOKEN", "CODEX_API_KEY"}


@BOTH
def test_counting_the_tokens_never_stops_an_import_that_does_not_want_them(world, capsys, run):
    claude = world / "copy" / ".claude"
    claude.mkdir()
    (claude / "CLAUDE.md").write_text("Global rules.\n", encoding="utf-8")
    (claude / "settings.json").write_text(
        json.dumps({"env": {"my-api-key": "sample-value-four", "K" * 140 + "_TOKEN": "sample-value-five"}}),
        encoding="utf-8")
    code, said = run(world, capsys, "apply", "--from", "claude-code", "--only", "persona")
    assert code == 0 and "1 previewed" in said and "2 tokens left behind" in said
    for unreadable in ("[" * 5000 + "]" * 5000, '{"n": ' + "1" * 5000 + "}"):     # too deep, too long a number
        (claude / "settings.json").write_text(unreadable, encoding="utf-8")
        code, said = run(world, capsys, "apply", "--from", "claude-code", "--only", "persona")
        assert code == 0 and "1 previewed" in said


@BOTH
def test_a_token_limit_is_a_number_and_not_a_token(world, capsys, run):
    """Claude Code keeps such limits in `env`; as a saved secret the hub would mask that number everywhere."""
    claude = world / "copy" / ".claude"
    claude.mkdir()
    (claude / "settings.json").write_text(
        json.dumps({"env": {"MAX_THINKING_TOKENS": "31999", "ANTHROPIC_AUTH_TOKEN": "20261224"}}), encoding="utf-8")
    code, said = run(world, capsys, "plan", "--from", "claude-code")
    assert code == 0 and "1 token left behind" in said
    code, said = run(world, capsys, "apply", "--from", "claude-code", "--only", "tokens")
    assert code == 0 and stored(world) == {"ANTHROPIC_AUTH_TOKEN"}


def test_a_cleanup_preview_says_that_token_files_are_archived_and_how_to_import_them_first(world, capsys):
    for run, words in ((by_command, ("cleanup",)), (by_script, ("plan", "--cleanup"))):
        code, said = run(world, capsys, *words, "--from", "hermes")
        assert code == 0 and "--only tokens" in said and "archive" in said
    (world / "copy" / ".hermes" / ".env").unlink()
    code, said = by_command(world, capsys, "cleanup", "--from", "hermes")
    assert code == 0 and "--only tokens" not in said
