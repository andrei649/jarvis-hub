"""H342 — the credential files a skill declares are checked before it runs.

A SKILL.md may declare ``required_credential_files`` (Hermes: a path under its home; a missing
file means ``setup_needed``). Nerva looks for each one only inside the skill's own folder,
``<data>/security/skill-credentials/<skill>/``, and counts it only as a regular, non-empty file
with no link or junction on the way. A declared path that could name anything else (absolute,
a drive, ``..``, a backslash, ``~``) is refused and never looked up. A runnable skill with a
declared file missing refuses to run and says which file and where it goes; the owner's setup
view lists it; skill_view tells the model. The check never reads a file's content. A guest turn does
not run a skill on the owner's credential file unless the owner shared the skill (H496).
"""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

repo_root = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(repo_root))
sys.path.insert(0, str(repo_root / "agents"))

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

import agents.web as web  # noqa: E402
from agents.core import integration_keys, paths  # noqa: E402
from agents.core.skills import skill_secrets  # noqa: E402
from agents.core.skills.loader import Skill, SkillLoader  # noqa: E402

ADMIN = {"X-Admin-Token": "owner-test"}
CANARY = "SYNTHETIC-oauth-token-do-not-leak-0123456789"
NAME = "gmail-tool"


@pytest.fixture(autouse=True)
def _isolated(monkeypatch, tmp_path):
    monkeypatch.setenv("JARVIS_HOME", str(tmp_path / "home"))
    monkeypatch.delenv("JARVIS_PROFILE", raising=False)
    monkeypatch.setattr(integration_keys, "_store_path", lambda: tmp_path / "secrets.enc")
    monkeypatch.delenv("H342_FILE_KEY", raising=False)
    yield


def _folder(name: str = NAME) -> Path:
    return Path(paths.data_path("security", "skill-credentials", name))


def _place(relative: str, name: str = NAME, content: str = CANARY) -> Path:
    target = _folder(name).joinpath(*relative.split("/"))
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(content, encoding="utf-8")
    return target


def _skill(files=("google_token.json",), env=(), name: str = NAME):
    manifest = {"name": name, "required_credential_files": [{"path": p} for p in files]}
    if env:
        manifest["required_environment_variables"] = [{"name": n, "prompt": f"Enter {n}"} for n in env]
    skill = Skill(name, None, manifest)
    seen = []

    async def handle(command, args, context):
        seen.append(dict(context.get("skill_env") or {}))
        return "ran"

    skill.module = SimpleNamespace(handle=handle)
    return skill, seen


def _run(skill, channel: str = "") -> str:
    return asyncio.run(skill.execute("go", "", {"channel": channel}))


def _link_dir(link: Path, target: Path) -> None:
    if os.name == "nt":
        result = subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(target)],
                                capture_output=True, text=True, check=False)
        if result.returncode != 0:
            pytest.skip(f"junction creation unavailable: {result.stderr or result.stdout}")
    else:
        try:
            link.symlink_to(target, target_is_directory=True)
        except OSError as exc:
            pytest.skip(f"symlink creation unavailable: {exc}")


def _link_file(link: Path, target: Path) -> None:
    try:
        os.symlink(target, link)
    except OSError as exc:  # Windows without the symlink privilege
        pytest.skip(f"cannot create a file symlink here: {exc}")


SKILL_MD = """---
name: gmail-tool
description: Read the owner's mail.
required_credential_files:
  - path: google_token.json
    description: OAuth token (created by the setup script)
  - client_secret.json
---
# gmail-tool

Use the token.
"""


def test_a_declared_file_is_looked_for_in_the_skills_own_folder_and_never_read(tmp_path):
    skill_dir = tmp_path / "skills" / NAME
    skill_dir.mkdir(parents=True)
    (skill_dir / "SKILL.md").write_text(SKILL_MD, encoding="utf-8")
    manifest = SkillLoader()._parse_manifest(skill_dir / "SKILL.md")
    skill = Skill(manifest["name"], skill_dir, manifest)
    assert skill.required_files == ["google_token.json", "client_secret.json"]
    assert skill_secrets.credential_folder(NAME) == _folder()
    assert _folder().is_relative_to(tmp_path / "home")
    rows = skill_secrets.file_requirements(skill)
    assert rows == [{"path": "google_token.json", "description": "OAuth token (created by the setup script)",
                     "present": False},
                    {"path": "client_secret.json", "present": False}]
    assert skill_secrets.missing_files(skill) == ["google_token.json", "client_secret.json"]
    assert skill.to_dict()["setup_needed"] == ["google_token.json", "client_secret.json"]
    _place("google_token.json")
    assert skill_secrets.missing_files(skill) == ["client_secret.json"]
    _place("client_secret.json")
    assert skill_secrets.missing_files(skill) == []
    assert skill.to_dict()["setup_needed"] == []
    # Presence only: nothing anywhere carries what the file holds.
    for text in (json.dumps(skill.to_dict()), json.dumps(skill_secrets.file_requirements(skill))):
        assert CANARY not in text


def test_a_runnable_skill_refuses_until_its_declared_file_is_in_place():
    skill, seen = _skill()
    refused = _run(skill)
    assert "needs setup" in refused and "missing credential file(s) google_token.json" in refused
    assert f"security/skill-credentials/{NAME}/" in refused       # it says where the file goes
    assert "environment variable" not in refused and seen == []
    _place("google_token.json")
    assert _run(skill) == "ran" and seen == [{}]
    assert CANARY not in refused


def test_variables_and_files_are_both_required_and_both_named():
    skill, seen = _skill(env=("H342_FILE_KEY",))
    refused = _run(skill)
    assert "missing environment variable(s) H342_FILE_KEY" in refused
    assert "Missing credential file(s) google_token.json" in refused and seen == []
    _place("google_token.json")
    assert "H342_FILE_KEY" in _run(skill) and seen == []          # a value is still missing
    skill_secrets.set_value(skill, "H342_FILE_KEY", "sk-synthetic-0123456789")
    assert _run(skill) == "ran" and seen == [{"H342_FILE_KEY": "sk-synthetic-0123456789"}]


def test_a_skill_that_declares_only_variables_keeps_its_message():
    skill, _seen = _skill(files=(), env=("H342_FILE_KEY",))
    assert _run(skill) == skill_secrets.setup_message(NAME, ["H342_FILE_KEY"]) == (
        f"[skill:{NAME}] needs setup before it can run: missing environment variable(s) H342_FILE_KEY. "
        f"Set them in Skills → Import → Skill setup (or PUT /api/skills/setup/{NAME}/<NAME>); the value is "
        "stored encrypted and handed only to this skill's own commands and scripts.")


@pytest.mark.parametrize("declared", [
    "../outside.json", "sub/../../outside.json", "/etc/hostname", "C:/outside.json",
    "C:\\outside.json", "sub\\outside.json", "~/.ssh/id_rsa", ".", "..", "sub//token.json",
    "./token.json", "token.json.", "a/b/c/d/e.json", "x" * 129, "to ken.json", "token.json\n",
])
def test_a_path_that_could_leave_the_skills_folder_is_refused_and_never_looked_up(declared):
    # Real files sit where a naive join of the declared path would land.
    _place("token.json")
    (_folder().parent / "outside.json").write_text(CANARY, encoding="utf-8")
    (_folder().parent.parent / "outside.json").write_text(CANARY, encoding="utf-8")
    skill, seen = _skill(files=(declared,))
    (row,) = skill_secrets.file_requirements(skill)
    assert row["present"] is False and row["refused"] == "unsafe_path"
    assert skill_secrets.missing_files(skill) == [declared]
    refused = _run(skill)
    assert "needs setup" in refused and seen == []
    # Third-party text is counted in the message, not repeated.
    assert "1 declared credential file path(s) refused" in refused
    if len(declared) > 2:
        assert declared not in refused


def test_a_skill_name_that_cannot_be_a_folder_has_no_files():
    skill, seen = _skill(name="bad name")
    assert skill_secrets.credential_folder("bad name") is None
    assert skill_secrets.credential_folder("trailing.") is None
    assert skill_secrets.file_requirements(skill) == [
        {"path": "google_token.json", "present": False, "refused": "invalid_skill"}]
    refused = _run(skill)
    assert "needs setup" in refused and "1 declared credential file path(s) refused" in refused
    assert seen == []


def test_an_empty_file_or_a_folder_is_not_a_credential_file():
    skill, _seen = _skill(files=("token.json",))
    target = _place("token.json", content="")
    assert skill_secrets.missing_files(skill) == ["token.json"]
    target.unlink()
    target.mkdir()
    assert skill_secrets.missing_files(skill) == ["token.json"]
    target.rmdir()
    _place("token.json")
    assert skill_secrets.missing_files(skill) == []


def test_a_linked_file_does_not_count(tmp_path):
    skill, _seen = _skill(files=("token.json",))
    elsewhere = tmp_path / "elsewhere.json"
    elsewhere.write_text(CANARY, encoding="utf-8")
    _folder().mkdir(parents=True)
    _link_file(_folder() / "token.json", elsewhere)
    assert skill_secrets.missing_files(skill) == ["token.json"]


def test_a_linked_folder_on_the_way_does_not_count(tmp_path):
    elsewhere = tmp_path / "elsewhere"
    (elsewhere / "sub").mkdir(parents=True)
    (elsewhere / "token.json").write_text(CANARY, encoding="utf-8")
    (elsewhere / "sub" / "token.json").write_text(CANARY, encoding="utf-8")
    _folder().parent.mkdir(parents=True)
    _link_dir(_folder(), elsewhere)                       # the skill's own folder is a link
    skill, _seen = _skill(files=("token.json",))
    assert skill_secrets.missing_files(skill) == ["token.json"]
    other, _ = _skill(files=("sub/token.json",), name="other-tool")
    _folder("other-tool").mkdir()
    _link_dir(_folder("other-tool") / "sub", elsewhere / "sub")   # a folder inside it is a link
    assert skill_secrets.missing_files(other) == ["sub/token.json"]
    _place("deep/token.json", name="third-tool")
    third, _ = _skill(files=("deep/token.json",), name="third-tool")
    assert skill_secrets.missing_files(third) == []              # a real nested folder counts


def test_the_setup_view_lists_the_files_and_is_ready_only_when_all_are_in_place(monkeypatch):
    skill, _seen = _skill(files=("google_token.json", "../escape.json"), env=("H342_FILE_KEY",))
    orch = SimpleNamespace(skills=SimpleNamespace(skills={NAME: skill}), intent_log=None)
    monkeypatch.setattr(web, "orch", orch)
    monkeypatch.setattr(web, "ADMIN_TOKEN", "owner-test")
    client = TestClient(web.app)
    view = client.get(f"/api/skills/setup/{NAME}", headers=ADMIN)
    assert view.status_code == 200, view.text
    body = view.json()
    assert body["ready"] is False
    assert body["missing"] == ["H342_FILE_KEY", "google_token.json", "../escape.json"]
    assert body["credential_files"] == [{"path": "google_token.json", "present": False},
                                        {"path": "../escape.json", "present": False, "refused": "unsafe_path"}]
    assert body["credential_folder"] == str(_folder())
    _place("google_token.json")
    put = client.put(f"/api/skills/setup/{NAME}/H342_FILE_KEY", json={"value": "sk-synthetic-0123456789"},
                     headers=ADMIN)
    assert put.status_code == 200, put.text
    assert put.json()["missing"] == ["../escape.json"] and put.json()["ready"] is False
    clean, _ = _skill(files=("google_token.json",), env=("H342_FILE_KEY",))
    orch.skills.skills[NAME] = clean
    again = client.get(f"/api/skills/setup/{NAME}", headers=ADMIN).json()
    assert again["ready"] is True and again["missing"] == []
    assert again["credential_files"] == [{"path": "google_token.json", "present": True}]
    for text in (view.text, put.text, json.dumps(again)):
        assert CANARY not in text
    # A skill that declares no files says so with an empty list and no folder.
    bare, _ = _skill(files=(), env=("H342_FILE_KEY",))
    orch.skills.skills[NAME] = bare
    plain = client.get(f"/api/skills/setup/{NAME}", headers=ADMIN).json()
    assert plain["credential_files"] == [] and "credential_folder" not in plain


def test_skill_view_tells_the_model_which_file_is_missing(tmp_path):
    from agents.core.skills.tools import read_skill

    skill, _seen = _skill()
    skill.path = tmp_path / NAME
    skill.path.mkdir()
    skill.view_files = {"SKILL.md": SKILL_MD.encode("utf-8")}
    target = SimpleNamespace(skills={NAME: skill}, catalog_gate=lambda _skill, _agent: "")
    reply, _served, _rendered = read_skill(target, NAME)
    assert reply["ok"] is True and reply["readiness"] == "setup_needed"
    assert reply["setup_needed"] == ["google_token.json"]
    assert "missing credential file(s) google_token.json" in reply["setup_note"]
    _place("google_token.json")
    reply, _served, _rendered = read_skill(target, NAME)
    assert reply["ok"] is True and "readiness" not in reply and "setup_needed" not in reply
    assert CANARY not in json.dumps(reply)
    # A refused path keeps the skill not ready; the model is told how many, not the text.
    skill.manifest["required_credential_files"].append({"path": "../../escape-attempt.json"})
    reply, _served, _rendered = read_skill(target, NAME)
    assert reply["readiness"] == "setup_needed" and reply["setup_needed"] == []
    assert "1 declared credential file path(s) refused" in reply["setup_note"]
    assert "escape-attempt" not in json.dumps(reply)


def test_a_guest_turn_does_not_run_a_skill_on_the_owners_credential_file(tmp_path):
    from agents.core.commands import Principal
    from agents.core.orchestrator import bind_turn_principal, reset_turn_principal
    from agents.core.security import credential_scope as cs

    cs.set_ledger_path_for_tests(tmp_path / "credential_shares.json")
    try:
        skill, seen = _skill()
        _place("google_token.json")

        def as_(principal, channel):
            token = bind_turn_principal(principal)
            try:
                return _run(skill, channel)
            finally:
                reset_turn_principal(token)

        guest = Principal(channel="telegram", sender="7", admin=False)
        assert "not shared with guests" in as_(guest, "telegram") and seen == []
        assert as_(Principal(channel="web", sender="owner", admin=True), "web") == "ran"
        cs.share(cs.KIND_SKILL, NAME)
        assert as_(guest, "telegram") == "ran"
    finally:
        cs.set_ledger_path_for_tests(None)


def test_removing_the_skill_leaves_the_owners_files_alone():
    _place("google_token.json")
    skill_secrets.forget_skill(NAME)
    assert (_folder() / "google_token.json").read_text(encoding="utf-8") == CANARY
