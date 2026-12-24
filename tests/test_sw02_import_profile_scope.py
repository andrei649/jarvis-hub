"""SW-02: `nerva -p NAME import` writes only into that profile, wherever the data root comes from."""
from __future__ import annotations

import io
import os
import subprocess
import sys
from pathlib import Path

import pytest

from agents.cli import nerva
from agents.core import paths

REPO = Path(__file__).resolve().parents[1]
SKILL = "---\nname: notes\ndescription: Tidy notes.\n---\n# Notes\n"


@pytest.fixture
def world(tmp_path):
    """A Hermes copy, an installation that already holds things, and a second profile."""
    copy = tmp_path / "copy" / ".hermes"
    (copy / "memories").mkdir(parents=True)
    (copy / "skills" / "notes").mkdir(parents=True)
    (copy / "skills" / "notes" / "SKILL.md").write_text(SKILL, encoding="utf-8")
    (copy / "SOUL.md").write_text("Be terse.\n", encoding="utf-8")
    (copy / "memories" / "MEMORY.md").write_text("- Name: Ana Test\n", encoding="utf-8")
    (copy / ".env").write_text("SAMPLE_API_KEY=sample-value-1\n", encoding="utf-8")
    return tmp_path


def _seed(root: Path) -> None:
    for folder in (root, root.parent / f"{root.name}-profiles" / "house"):
        (folder / "skills" / "own").mkdir(parents=True)
        (folder / "skills" / "own" / "SKILL.md").write_text("mine", encoding="utf-8")
        (folder / "settings.db").write_bytes(b"mine")


def _tree(root: Path) -> dict[str, bytes | None]:
    return {str(p.relative_to(root)): p.read_bytes() if p.is_file() else None for p in root.rglob("*")}


#: Where the data root comes from, and where that puts the default profile's folder.
SOURCES = {
    "JARVIS_HOME": "install",
    "NERVA_HOME": "install",
    "JARVIS_MEMORY_DIR": "install",
    "JARVIS_USER_HOME": "install/memory",
    None: "install",                       # nothing set: the checkout's own folder (moved here)
}


def _select(monkeypatch, world: Path, source: str | None) -> tuple[dict[str, str], Path]:
    base = world / SOURCES[source]
    for key in list(os.environ):
        if key.startswith(("JARVIS_", "NERVA_")):
            monkeypatch.delenv(key)
    monkeypatch.setattr(paths, "_DEFAULT_ROOT", world / "install" if source is None else world / "elsewhere")
    env = {source: str(world / "install")} if source else {}
    for key, value in env.items():
        # A process folds NERVA_ names when `agents` is first imported, so that is what it holds.
        monkeypatch.setenv(key.replace("NERVA_", "JARVIS_"), value)
    monkeypatch.setenv("JARVIS_PROFILE", "trial")          # as -p leaves it in a real process
    _seed(base)
    return env, base


def _nerva(env: dict[str, str], *args: str) -> tuple[int, str]:
    out, err = io.StringIO(), io.StringIO()
    code = nerva.main(["-p", "trial", *args], context=nerva.Context(environ=env, out=out, err=err))
    return code, out.getvalue() + err.getvalue()


@pytest.mark.parametrize("source", SOURCES)
def test_an_import_an_update_and_a_cleanup_for_a_named_profile_write_only_there(world, monkeypatch, source):
    env, base = _select(monkeypatch, world, source)
    trial = base.parent / f"{base.name}-profiles" / "trial"
    house = trial.parent / "house"
    before = _tree(base), _tree(house)
    chosen = ("--from", "hermes", "--home", str(world / "copy"))

    code, said = _nerva(env, "import", "apply", *chosen, "--only", "skills,persona,memory")
    assert code == 0, said
    assert (trial / "skills" / "notes" / "PENDING_REVIEW").is_file()
    assert (trial / "imports" / "imports.db").is_file()
    assert (trial / "imports" / "hermes" / "persona_preview.md").is_file()

    skill = world / "copy" / ".hermes" / "skills" / "notes" / "SKILL.md"
    skill.write_text(SKILL + "More.\n", encoding="utf-8")
    code, said = _nerva(env, "import", "apply", *chosen, "--only", "skills,tokens", "--update")
    assert code == 0 and "1 reimported" in said, said
    assert list((trial / "imports" / "skill_backups" / "notes").iterdir())
    assert (trial / "security" / "secrets.enc").is_file()

    code, said = _nerva(env, "import", "cleanup", *chosen, "--apply", "--confirm")
    assert code == 0, said
    [kept] = (trial / "imports" / "cleanup_backups" / "hermes").iterdir()
    assert (kept / "SOUL.md").is_file() and not (world / "copy" / ".hermes" / "SOUL.md").exists()

    assert (_tree(base), _tree(house)) == before             # nothing new and nothing changed
    assert not (world / "elsewhere").exists()
    assert {p.name for p in world.iterdir()} <= {"copy", "install", "install-profiles"}


def test_the_folder_is_the_one_of_the_commands_environment_not_of_this_process(world, monkeypatch):
    """`main` can be handed an environment: a profile named in it is found through that one."""
    for name in ("JARVIS_HOME", "JARVIS_PROFILE"):
        monkeypatch.setenv(name, "x")                         # restored after the test
        monkeypatch.delenv(name)
    monkeypatch.setenv("JARVIS_HOME", str(world / "process"))
    code, said = _nerva({"NERVA_USER_HOME": str(world / "chosen")}, "import", "apply", "--from", "hermes",
                        "--home", str(world / "copy"), "--only", "persona,memory")
    assert code == 0, said
    assert (world / "chosen" / "memory-profiles" / "trial" / "imports" / "imports.db").is_file()
    assert not (world / "process").exists() and not (world / "process-profiles").exists()
    code, said = _nerva({"NERVA_USER_HOME": str(world / "chosen")}, "skin", "use", "nerva-obsidian")
    assert code == 0, said
    assert (world / "chosen" / "memory-profiles" / "trial" / "skins" / "active.json").is_file()
    assert not (world / "process").exists() and not (world / "process-profiles").exists()


def test_the_installed_command_imports_into_the_named_profile_only(world):
    """The process a person starts, with the preferred spelling of the variable."""
    _seed(world / "install")
    before = _tree(world / "install")
    env = {key: value for key, value in os.environ.items() if not key.startswith(("JARVIS_", "NERVA_"))}
    env.update(HOME=str(world), USERPROFILE=str(world), NERVA_HOME=str(world / "install"), PYTHONUTF8="1")
    done = subprocess.run(
        [sys.executable, str(REPO / "scripts" / "nerva.py"), "-p", "trial", "import", "apply", "--from", "hermes",
         "--home", str(world / "copy")], cwd=world, env=env, capture_output=True, text=True,
        encoding="utf-8", timeout=120)
    assert done.returncode == 0, done.stderr
    trial = world / "install-profiles" / "trial"
    assert (trial / "skills" / "notes" / "SKILL.md").is_file() and (trial / "imports" / "imports.db").is_file()
    assert _tree(world / "install") == before


def test_the_script_follows_the_selected_profile_too(world, monkeypatch, capsys):
    from scripts import nerva_import

    _env, base = _select(monkeypatch, world, "JARVIS_HOME")
    before = _tree(base)
    assert nerva_import.main(["--from", "hermes", "--home", str(world / "copy"), "--apply"]) == 0, capsys.readouterr()
    trial = world / "install-profiles" / "trial"
    assert (trial / "skills" / "notes" / "SKILL.md").is_file() and (trial / "imports" / "imports.db").is_file()
    assert _tree(base) == before
