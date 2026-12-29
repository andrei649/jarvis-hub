"""B5 — Windows runtime-data root DACL check and directory-only ``--fix-acl`` repair."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import types
from pathlib import Path

repo_root = Path(__file__).resolve().parent.parent
if str(repo_root) not in sys.path:
    sys.path.insert(0, str(repo_root))
if str(repo_root / "agents") not in sys.path:
    sys.path.insert(0, str(repo_root / "agents"))

from agents.cli import nerva  # noqa: E402
from scripts import doctor  # noqa: E402


def test_check_data_root_private_skips_on_posix(monkeypatch, tmp_path):
    monkeypatch.setattr(doctor, "_is_windows", lambda: False)
    check = doctor.check_data_root_private(tmp_path)
    assert (check.name, check.status, check.reason) == (
        "data_root_private",
        doctor.SKIP,
        "skipped:not_windows",
    )
    fixed = doctor.fix_data_root_acl(tmp_path)
    assert fixed["ok"] is True
    assert fixed["status"] == doctor.SKIP


def test_fix_data_root_acl_builds_directory_only_sid_icacls_command(monkeypatch, tmp_path):
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    process_home = tmp_path / "process-default"
    monkeypatch.setenv("JARVIS_HOME", str(process_home))
    env = {"NERVA_HOME": str(data_dir), "NERVA_PROFILE": "walkthrough"}
    profile_dir = tmp_path / "data-profiles" / "walkthrough"
    monkeypatch.setattr(doctor, "_is_windows", lambda: True)

    state = {"private": False, "closed": 0}
    fake_mod = types.ModuleType("agents.core.llm.providers.selection_lease_windows")

    class FakeLeaseUnavailable(Exception):
        pass

    class FakeApi:
        @staticmethod
        def _current_sid() -> str:
            return "S-1-5-21-111-222-333-1001"

    fake_mod._TRUSTED = frozenset({"S-1-5-18", "S-1-5-32-544"})
    fake_mod._PLACEHOLDERS = frozenset({"S-1-3-0", "S-1-3-4"})
    fake_mod.LeaseUnavailable = FakeLeaseUnavailable
    fake_mod._open = lambda path, access, *, directory=False, share=0x7: 42
    fake_mod._stamp = lambda handle, *, directory=False: None
    fake_mod._names_only_us = lambda handle: state["private"]
    fake_mod._native = lambda: (FakeApi(), None, None, None, None, None)
    fake_mod._close = lambda handle: state.__setitem__("closed", state["closed"] + 1)
    monkeypatch.setitem(
        sys.modules,
        "agents.core.llm.providers.selection_lease_windows",
        fake_mod,
    )

    warn = doctor.check_data_root_private(tmp_path, env)
    assert (warn.status, warn.reason) == (doctor.WARN, "data_root_not_private")
    assert doctor.help_for(warn) == "docs/TROUBLESHOOTING.md#symptom-cause-fix"

    seen_cmds: list[list[str]] = []

    def fake_runner(cmd: list[str]):
        seen_cmds.append(cmd)
        state["private"] = True
        return subprocess.CompletedProcess(cmd, 0, stdout="Successfully processed 1 files", stderr="")

    outcome = doctor.fix_data_root_acl(tmp_path, env, runner=fake_runner)
    assert Path(outcome["path"]) == profile_dir
    assert profile_dir.is_dir()
    assert not process_home.exists()
    assert outcome["ok"] is True
    assert outcome["status"] == doctor.OK
    assert outcome["reason"] == "private"
    assert len(seen_cmds) == 1
    cmd = seen_cmds[0]
    assert cmd[1] == str(profile_dir)
    assert "/T" not in cmd and "/t" not in cmd
    assert "/inheritance:r" in cmd
    assert "*S-1-5-21-111-222-333-1001:(OI)(CI)F" in cmd
    assert "*S-1-5-18:(OI)(CI)F" in cmd
    assert "*S-1-5-32-544:(OI)(CI)F" in cmd
    assert state["closed"] >= 2


def test_windows_acl_roundtrip_preserves_child_files(monkeypatch, tmp_path, capsys):
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    child = data_dir / "settings.db"
    child.write_text("keep-settings-readable", encoding="utf-8")
    monkeypatch.setenv("JARVIS_HOME", str(data_dir))

    if os.name == "nt":
        grant = subprocess.run(
            ["icacls", str(data_dir), "/grant", "*S-1-1-0:(OI)(CI)R"],
            capture_output=True,
            text=True,
            check=False,
        )
        assert grant.returncode == 0, grant.stderr
        before = doctor.check_data_root_private(tmp_path)
        assert (before.status, before.reason) == (doctor.WARN, "data_root_not_private")

        rc = doctor.main(["--root", str(tmp_path), "--fix-acl", "--json"])
        assert rc == 0
        payload = json.loads(capsys.readouterr().out)
        assert payload["ok"] is True
        assert payload["reason"] == "private"

        after = doctor.check_data_root_private(tmp_path)
        assert (after.status, after.reason) == (doctor.OK, "private")
        assert child.read_text(encoding="utf-8") == "keep-settings-readable"
    else:
        rc = doctor.main(["--root", str(tmp_path), "--fix-acl", "--json"])
        assert rc == 0
        payload = json.loads(capsys.readouterr().out)
        assert payload["status"] == doctor.SKIP
        assert child.read_text(encoding="utf-8") == "keep-settings-readable"


def test_nerva_cli_forwards_fix_acl_flag(monkeypatch):
    ns = nerva.build_parser().parse_args(["doctor", "--fix-acl", "--json"])
    assert ns.fix_acl is True
    assert ns.json is True

    captured = []
    monkeypatch.setattr(doctor, "main", lambda argv=None, *, env=None: captured.append((argv, env)) or 0)
    supplied = {"NERVA_HOME": "other-root", "NERVA_PROFILE": "work"}
    rc = nerva.cmd_doctor(ns, nerva.Context(environ=supplied))
    assert rc == 0
    # No hub of that profile answers, so the doctor is told to ask none.
    assert captured == [(["--json", "--fix-acl"], {**supplied, doctor.PROFILE_HUB: ""})]


def test_nerva_cli_profile_reaches_doctor_environment(monkeypatch):
    captured = []
    monkeypatch.setattr(doctor, "main", lambda argv=None, *, env=None: captured.append(env) or 0)
    assert nerva.main(["-p", "walkthrough", "doctor", "--fix-acl"],
                      context=nerva.Context(environ={"NERVA_HOME": "other-root"})) == 0
    assert captured == [{"NERVA_HOME": "other-root", "JARVIS_PROFILE": "walkthrough", doctor.PROFILE_HUB: ""}]
