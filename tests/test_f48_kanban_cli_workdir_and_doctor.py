"""F48 — Kanban CLI default-workdir FileScope binding, boards show --json, and nerva doctor OCR/ai_graph readiness."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from agents.core.kanban.cli import execute_command
from agents.core.kanban.context import KanbanContext, kanban_scope
from agents.core.kanban.upstream import kanban_db as kb
from scripts import doctor

OWNER = SimpleNamespace(channel="web", admin=True)


def _orch():
    settings = {"llm.kanban": True}
    return SimpleNamespace(
        agents={"jarvis": object(), "frigga": object()},
        get_setting=lambda key, default=None: settings.get(key, default),
        _autonomy=None,
    )


@pytest.mark.asyncio
async def test_cli_boards_create_and_show_bind_default_workdir_within_file_scope(tmp_path, monkeypatch):
    allowed_root = tmp_path / "allowed"
    workdir = allowed_root / "repo-a"
    workdir.mkdir(parents=True)
    monkeypatch.setenv("JARVIS_HOME", str(tmp_path / "data"))
    monkeypatch.setenv("JARVIS_FILE_ROOTS", str(allowed_root))
    orch = _orch()

    created = await execute_command(
        orch,
        ["boards", "create", "ops", "--name", "Ops Board", "--default-workdir", str(workdir), "--switch"],
        OWNER,
    )
    assert created["ok"], created
    assert str(workdir.resolve()) in created["output"]

    with kanban_scope(KanbanContext(tmp_path / "data" / "kanban", "owner", board="ops", can_mutate=True)):
        kb.write_board_metadata("ops", project_id="proj_123")

    shown_text = await execute_command(orch, ["boards", "show"], OWNER)
    assert shown_text["ok"], shown_text
    assert f"Workdir:      {workdir.resolve()}" in shown_text["output"]
    assert "Project:      proj_123" in shown_text["output"]

    shown_json = await execute_command(orch, ["boards", "show", "--json"], OWNER)
    assert shown_json["ok"], shown_json
    payload = json.loads(shown_json["output"])
    assert payload["slug"] == "ops"
    assert payload["name"] == "Ops Board"
    assert payload["default_workdir"] == str(workdir.resolve())
    assert payload["project_id"] == "proj_123"
    assert payload["total"] == 0


@pytest.mark.asyncio
async def test_cli_boards_set_default_workdir_sets_and_clears_metadata(tmp_path, monkeypatch):
    allowed_root = tmp_path / "allowed"
    workdir = allowed_root / "repo-b"
    workdir.mkdir(parents=True)
    monkeypatch.setenv("JARVIS_HOME", str(tmp_path / "data"))
    monkeypatch.setenv("JARVIS_FILE_ROOTS", str(allowed_root))
    orch = _orch()

    with kanban_scope(KanbanContext(tmp_path / "kanban", "owner", can_mutate=True)):
        assert (await execute_command(orch, ["boards", "create", "eng"], OWNER))["ok"]

        updated = await execute_command(
            orch,
            ["boards", "set-default-workdir", "eng", str(workdir), "--json"],
            OWNER,
        )
        assert updated["ok"], updated
        assert json.loads(updated["output"]) == {
            "slug": "eng",
            "default_workdir": str(workdir.resolve()),
        }
        assert kb.read_board_metadata("eng")["default_workdir"] == str(workdir.resolve())

        cleared = await execute_command(
            orch,
            ["boards", "set-default-workdir", "eng"],
            OWNER,
        )
        assert cleared["ok"], cleared
        assert "cleared" in cleared["output"]
        assert kb.read_board_metadata("eng").get("default_workdir") is None


@pytest.mark.asyncio
async def test_cli_boards_default_workdir_refuses_escape_relative_file_and_permanent_delete(tmp_path, monkeypatch):
    allowed_root = tmp_path / "allowed"
    allowed_root.mkdir()
    outside_dir = tmp_path / "outside"
    outside_dir.mkdir()
    plain_file = allowed_root / "notes.txt"
    plain_file.write_text("not a dir", encoding="utf-8")
    monkeypatch.setenv("JARVIS_HOME", str(tmp_path / "data"))
    monkeypatch.setenv("JARVIS_FILE_ROOTS", str(allowed_root))
    orch = _orch()

    with kanban_scope(KanbanContext(tmp_path / "kanban", "owner", can_mutate=True)):
        assert (await execute_command(orch, ["boards", "create", "sec"], OWNER))["ok"]

        for bad in (str(outside_dir), "relative/dir", str(plain_file), str(allowed_root / "missing")):
            res_create = await execute_command(
                orch,
                ["boards", "create", "bad-board", "--default-workdir", bad],
                OWNER,
            )
            assert not res_create["ok"], bad
            assert not kb.board_exists("bad-board")

            res_set = await execute_command(
                orch,
                ["boards", "set-default-workdir", "sec", bad],
                OWNER,
            )
            assert not res_set["ok"], bad
            assert kb.read_board_metadata("sec").get("default_workdir") is None

        rm_delete = await execute_command(orch, ["boards", "rm", "sec", "--delete"], OWNER)
        assert not rm_delete["ok"]
        assert rm_delete["reason"] == "adapter_unbound"

        alias_delete = await execute_command(orch, ["boards", "delete", "sec"], OWNER)
        assert not alias_delete["ok"]
        assert alias_delete["reason"] == "adapter_unbound"


def _languages(*names):
    """Stands in for ``subprocess.run`` of ``tesseract --list-langs``."""
    printed = "\n".join(['List of available languages in "/usr/share/tessdata/" (2):', *names]).encode()
    return lambda argv, **_kw: SimpleNamespace(returncode=0, stdout=printed, stderr=b"")


def _ocr(env=None, *, packages=(), programs=(), languages=("eng", "osd")):
    return doctor.check_ocr(
        {} if env is None else env, which=lambda name: f"/usr/bin/{name}" if name in programs else None,
        run=_languages(*languages), package=lambda name: "" if name in packages else "is not installed")


def test_doctor_check_ocr_reports_posix_and_windows_readiness_without_failing(tmp_path, monkeypatch):
    monkeypatch.setattr(doctor, "_is_windows", lambda: False)
    both = ("pypdfium2", "pytesseract")
    no_packages = _ocr(programs=("tesseract", "pdftoppm"))
    assert no_packages.status == doctor.WARN, "the programs alone read nothing"
    assert no_packages.reason == "ocr_partial:missing_pypdfium2+pytesseract"
    assert doctor.help_for(no_packages) == "docs/TROUBLESHOOTING.md#symptom-cause-fix"

    ready = _ocr(packages=both, programs=("tesseract",))
    assert (ready.status, ready.reason) == (doctor.OK, "ocr_ready:tesseract"), "pdftoppm is not used"

    no_program = _ocr(packages=both, programs=("pdftoppm",))
    assert (no_program.status, no_program.reason) == (doctor.WARN, "ocr_partial:missing_tesseract")

    no_language = _ocr({"NERVA_WORKSPACE_OCR_LANG": "ron+eng"}, packages=both, programs=("tesseract",))
    assert (no_language.status, no_language.reason) == (doctor.WARN, "ocr_partial:missing_language:ron")

    neither = _ocr()
    assert neither.status == doctor.WARN
    assert neither.reason == "ocr_unavailable"

    monkeypatch.setattr(doctor, "_is_windows", lambda: True)
    win_missing = _ocr({"SYSTEMROOT": str(tmp_path / "NoWindows")})
    assert win_missing.status == doctor.WARN
    assert win_missing.reason == "ocr_unavailable"

    win_root = tmp_path / "Windows"
    ps_exe = win_root / "System32" / "WindowsPowerShell" / "v1.0" / "powershell.exe"
    ps_exe.parent.mkdir(parents=True)
    ps_exe.write_text("", encoding="utf-8")
    win_ok = _ocr({"SYSTEMROOT": str(win_root)})
    assert win_ok.status == doctor.OK
    assert win_ok.reason == "ocr_ready:winrt"


def test_doctor_check_ai_graph_skips_when_absent_and_warns_when_stale(tmp_path):
    skipped = doctor.check_ai_graph(tmp_path)
    assert skipped.status == doctor.SKIP
    assert skipped.reason == "skipped:no_graph"

    docs_dir = tmp_path / "docs"
    docs_dir.mkdir()
    agents_dir = tmp_path / "agents"
    agents_dir.mkdir()
    (agents_dir / "mod_a.py").write_text("x = 1\n", encoding="utf-8")
    graph_file = docs_dir / "ai_graph.json"
    graph_file.write_text(json.dumps({"modules": {"agents/mod_a.py": {}}, "skills": []}), encoding="utf-8")

    synced = doctor.check_ai_graph(tmp_path)
    assert synced.status == doctor.OK
    assert synced.reason == "ai_graph_in_sync"

    (agents_dir / "mod_b.py").write_text("y = 2\n", encoding="utf-8")
    stale = doctor.check_ai_graph(tmp_path)
    assert stale.status == doctor.WARN
    assert stale.reason == "ai_graph_stale"
    assert doctor.help_for(stale) == "docs/TROUBLESHOOTING.md#symptom-cause-fix"

    graph_file.write_text("{broken json", encoding="utf-8")
    corrupt = doctor.check_ai_graph(tmp_path)
    assert corrupt.status == doctor.WARN
    assert corrupt.reason == "ai_graph_stale"


def test_doctor_live_repo_ai_graph_check_never_fails():
    repo_root = Path(__file__).resolve().parents[1]
    verdict = doctor.check_ai_graph(repo_root)
    assert verdict.status in (doctor.OK, doctor.WARN)
    assert verdict.status != doctor.FAIL
