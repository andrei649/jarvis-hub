"""WP-03: one saved Godot edit is checked by one command, through Nerva's own MCP client."""

import hashlib
import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

repo_root = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(repo_root))

from agents.core.mcp.client import MCPManager  # noqa: E402
from scripts import godot_walkthrough  # noqa: E402

NAME = "Harbour lantern 58"


def run(capsys, *argv):
    code = godot_walkthrough.main([str(part) for part in argv])
    said = capsys.readouterr()
    return code, said.out, said.err


def save_as_the_editor(folder, name=NAME):
    """What Godot 4 writes when the prepared node is renamed and the scene saved."""
    scene = folder / "main.tscn"
    text = scene.read_text(encoding="utf-8")
    text = text.replace("[gd_scene format=3]", '[gd_scene format=3 uid="uid://c4k1x0nervachk"]')
    text = text.replace('name="RenameMe" type="Node2D" parent="."',
                        f'name="{name}" type="Node2D" parent="." unique_id=1804289383')
    scene.write_text(text, encoding="utf-8", newline="\n")
    return scene


@pytest.fixture
def project(tmp_path, capsys):
    folder = tmp_path / "godot check"
    code, out, _ = run(capsys, "prepare", folder)
    assert code == 0 and "not unsaved editor memory" in out
    return folder


def test_the_two_commands_a_person_types_pass_on_the_saved_node(tmp_path):
    folder = tmp_path / "typed"

    def typed(*argv):
        return subprocess.run([sys.executable, str(repo_root / "scripts/godot_walkthrough.py"), *argv],
                              cwd=tmp_path, capture_output=True, text=True, encoding="utf-8", timeout=90)

    made = typed("prepare", str(folder))
    assert made.returncode == 0, made.stderr
    scene = save_as_the_editor(folder)
    before = {path.name: path.read_bytes() for path in folder.iterdir()}
    done = typed("check", str(folder), "--name", NAME)
    assert done.returncode == 0, done.stdout + done.stderr
    lines = done.stdout.splitlines()
    assert lines[0] == "PASS"
    assert any(line.startswith("Scene: res://main.tscn") for line in lines)
    assert f"Node: {NAME} (Node2D)" in lines
    assert f"SHA-256: {hashlib.sha256(scene.read_bytes()).hexdigest()}" in lines
    assert "saved scene file, not unsaved editor memory" in lines[-1]
    assert {path.name: path.read_bytes() for path in folder.iterdir()} == before


def test_the_wrong_name_fails_and_so_does_an_edit_that_was_not_saved(project, capsys):
    code, out, _ = run(capsys, "check", project, "--name", NAME)
    assert code == 1 and out.startswith("FAIL") and "Saved nodes: Main, RenameMe" in out
    save_as_the_editor(project)
    code, out, _ = run(capsys, "check", project, "--name", "Harbour lantern 59")
    assert code == 1 and out.startswith("FAIL") and "SHA-256: " in out
    # part of the saved name is not the saved name
    code, out, _ = run(capsys, "check", project, "--name", NAME[:-1])
    assert code == 1 and out.startswith("FAIL")


def test_nerva_s_mcp_client_reads_it_and_the_name_is_not_in_the_request(project, capsys, monkeypatch):
    save_as_the_editor(project)
    calls, real = [], MCPManager.call_tool

    async def seen(self, name, arguments, *args, **kwargs):
        servers = [(s.command, s.trust, s.cwd) for s in self.servers.values()]
        calls.append(repr((name, arguments, servers)))
        return await real(self, name, arguments, *args, **kwargs)

    monkeypatch.setattr(MCPManager, "call_tool", seen)
    assert run(capsys, "check", project, "--name", NAME)[0] == 0
    assert len(calls) == 1 and "mcp_godot_bridge.py" in calls[0] and "read-only" in calls[0]
    assert NAME not in calls[0]


@pytest.fixture
def no_bridge(monkeypatch):
    async def started(_project):
        raise AssertionError("a refused check must not start the bridge")
    monkeypatch.setattr(godot_walkthrough, "read_scene", started)


def test_a_folder_it_did_not_create_is_refused(project, tmp_path, capsys, no_bridge):
    other = tmp_path / "real-game"
    other.mkdir()
    for name in ("project.godot", "main.tscn"):
        shutil.copy(project / name, other / name)
    assert run(capsys, "check", other, "--name", NAME)[0] == 2
    # nor when the marker file is copied into it, is not ours, or is damaged
    stamp = other / godot_walkthrough.STAMP
    shutil.copy(project / godot_walkthrough.STAMP, stamp)
    code, out, err = run(capsys, "check", other, "--name", NAME)
    assert code == 2 and "not made by this script" in err and not out
    for content in ("", "[]", "{", json.dumps({"kind": "x", "folder": str(other)})):
        stamp.write_text(content, encoding="utf-8")
        assert run(capsys, "check", other, "--name", NAME)[0] == 2
    assert run(capsys, "check", tmp_path / "missing", "--name", NAME)[0] == 2


@pytest.mark.parametrize("name, reason", [
    ("Fifteen letters", "at least 16"),
    ("   Fifteen letters   ", "at least 16"),
    ("Harbour.lantern.58", "letters, digits"),
    ("Harbour\\lantern 58", "letters, digits"),
])
def test_a_short_or_impossible_name_is_refused(project, capsys, no_bridge, name, reason):
    code, _, err = run(capsys, "check", project, "--name", name)
    assert code == 2 and reason in err


def test_a_name_already_in_the_path_is_refused_in_any_case(tmp_path, capsys, no_bridge):
    folder = tmp_path / f"my {NAME} project"
    assert run(capsys, "prepare", folder)[0] == 0
    save_as_the_editor(folder)
    for name in (NAME, NAME.upper()):
        code, _, err = run(capsys, "check", folder, "--name", name)
        assert code == 2 and "path" in err


def test_prepare_writes_only_into_an_empty_folder(project, tmp_path, capsys):
    before = (project / "main.tscn").read_bytes()
    assert run(capsys, "prepare", project)[0] == 2
    used = tmp_path / "used"
    used.mkdir()
    (used / "notes.txt").write_text("mine", encoding="utf-8")
    code, _, err = run(capsys, "prepare", used)
    assert code == 2 and "not empty" in err and [p.name for p in used.iterdir()] == ["notes.txt"]
    code, _, _ = run(capsys, "prepare", used / "notes.txt")
    assert code == 2 and (project / "main.tscn").read_bytes() == before


def test_a_missing_scene_is_named_and_not_reported_as_a_result(project, capsys):
    (project / "main.tscn").unlink()
    code, out, err = run(capsys, "check", project, "--name", NAME)
    assert code == 2 and "main.tscn" in err and "FAIL" not in out


def test_the_guide_and_the_owner_step_start_with_this_bridge():
    guide = (repo_root / "docs/professional-tool-smoke.md").read_text(encoding="utf-8")
    ours = guide.index("scripts/godot_walkthrough.py prepare")
    assert ours < guide.index("github.com/Noa3/GodotMCP") and ours < guide.index("NERVA_PRO_SMOKE_")
    assert "saved scene file" in guide and "unsaved editor memory" in guide
    steps = (repo_root / "docs/OWNER_TASKS.md").read_text(encoding="utf-8")
    assert "godot_walkthrough.py check" in steps
