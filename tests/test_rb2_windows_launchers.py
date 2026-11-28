"""RB-2 — Windows launcher (`START.bat`), NSSM service installer (`deploy/windows/install-service.ps1`),
and generated curl reader (`scripts/gen_api_sweep.py`) `NERVA_*` / `JARVIS_*` parity tests.

Executes the real `START.bat` and `install-service.ps1` scripts in isolated sandboxes on Windows
(with stub `serve.py` / `nssm.cmd`, never touching real services or ports) while keeping every
test function cross-platform so pytest counts match identically on Linux and Windows CI.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from agents.core import env_alias

REPO = Path(__file__).resolve().parent.parent


def test_start_bat_respects_nerva_hud_without_causing_jarvis_hud_conflict(tmp_path):
    start_bat = REPO / "START.bat"
    text = start_bat.read_text(encoding="utf-8")
    assert 'if not defined JARVIS_HUD if not defined NERVA_HUD set "JARVIS_HUD=v2"' in text
    assert "if not defined NERVA_NO_BROWSER" in text

    if os.name == "nt":
        sandbox = tmp_path / "app"
        sandbox.mkdir(parents=True)
        # Strip interactive `pause` commands so cmd.exe exits deterministically in headless tests.
        non_interactive = "\n".join(
            line for line in text.splitlines()
            if not line.strip().lower().startswith("pause")
        )
        (sandbox / "START.bat").write_text(non_interactive + "\n", encoding="utf-8")
        # Link `.venv` via NTFS directory junction to the active Python environment root so
        # `if exist ".venv\Scripts\python.exe"` exercises the primary START.bat branch directly.
        venv_target = Path(sys.prefix)
        if (venv_target / "Scripts" / "python.exe").exists():
            mk = subprocess.run(
                ["cmd.exe", "/c", "mklink", "/J", str(sandbox / ".venv"), str(venv_target)],
                capture_output=True,
                text=True,
                timeout=10,
                check=False,
            )
            assert mk.returncode == 0, mk.stderr or mk.stdout

        out_json = sandbox / "captured_env.json"
        (sandbox / "serve.py").write_text(
            "import json, os, pathlib\n"
            "pathlib.Path(__file__).with_name('captured_env.json').write_text(json.dumps({\n"
            "    'JARVIS_HUD': os.environ.get('JARVIS_HUD'),\n"
            "    'NERVA_HUD': os.environ.get('NERVA_HUD'),\n"
            "}), encoding='utf-8')\n",
            encoding="utf-8",
        )

        # Case 1: NERVA_HUD=v1 set by user -> START.bat must NOT set JARVIS_HUD=v2 (which would exit 78).
        env1 = dict(os.environ)
        env1["PATH"] = str(Path(sys.executable).parent) + os.pathsep + env1.get("PATH", "")
        env1.pop("JARVIS_HUD", None)
        env1.pop("__PYVENV_LAUNCHER__", None)
        env1["NERVA_HUD"] = "v1"
        env1["NERVA_NO_BROWSER"] = "1"
        res1 = subprocess.run(
            ["cmd.exe", "/c", str(sandbox / "START.bat")],
            cwd=str(sandbox),
            env=env1,
            capture_output=True,
            text=True,
            timeout=20,
            check=False,
        )
        assert res1.returncode == 0, f"stdout={res1.stdout}\nstderr={res1.stderr}"
        assert out_json.exists(), f"stdout={res1.stdout}\nstderr={res1.stderr}"
        captured1 = json.loads(out_json.read_text(encoding="utf-8"))
        assert captured1 == {"JARVIS_HUD": None, "NERVA_HUD": "v1"}
        # Confirm env_alias accepts this process environment cleanly without conflict.
        real_env1 = {k: v for k, v in captured1.items() if v is not None}
        assert env_alias.conflicts(real_env1) == []

        # Case 2: Neither set -> START.bat defaults JARVIS_HUD=v2 cleanly.
        out_json.unlink()
        env2 = dict(os.environ)
        env2["PATH"] = str(Path(sys.executable).parent) + os.pathsep + env2.get("PATH", "")
        env2.pop("JARVIS_HUD", None)
        env2.pop("NERVA_HUD", None)
        env2.pop("__PYVENV_LAUNCHER__", None)
        env2["NERVA_NO_BROWSER"] = "1"
        res2 = subprocess.run(
            ["cmd.exe", "/c", str(sandbox / "START.bat")],
            cwd=str(sandbox),
            env=env2,
            capture_output=True,
            text=True,
            timeout=20,
            check=False,
        )
        assert res2.returncode == 0, f"stdout={res2.stdout}\nstderr={res2.stderr}"
        assert out_json.exists(), f"stdout={res2.stdout}\nstderr={res2.stderr}"
        captured2 = json.loads(out_json.read_text(encoding="utf-8"))
        assert captured2 == {"JARVIS_HUD": "v2", "NERVA_HUD": None}


def test_windows_install_service_script_pins_exit_78_and_nssm_wrapper(tmp_path):
    ps1 = REPO / "deploy" / "windows" / "install-service.ps1"
    script_text = ps1.read_text(encoding="utf-8")
    assert "NERVA_SERVICE_WRAPPER=nssm" in script_text
    assert f"AppExit {env_alias.CONFIG_REFUSED_EXIT} Exit" in script_text
    assert "AppExit 0 Exit" in script_text
    assert "AppExit Default Restart" in script_text

    # Permanent process-env conflict raises ConfigurationRefused with exit_status == 78.
    with pytest.raises(env_alias.ConfigurationRefused) as exc_info:
        env_alias.refuse_conflicts({"JARVIS_PORT": "8080", "NERVA_PORT": "9090"})
    assert exc_info.value.exit_status == 78

    pwsh = shutil.which("powershell") or shutil.which("pwsh")
    if os.name == "nt" and pwsh:
        install_root = tmp_path / "install"
        (install_root / ".venv" / "Scripts").mkdir(parents=True)
        (install_root / ".venv" / "Scripts" / "python.exe").write_bytes(b"MZ")
        (install_root / "serve.py").write_text("# stub\n", encoding="utf-8")
        data_root = tmp_path / "programdata"
        bin_dir = tmp_path / "bin"
        bin_dir.mkdir()
        nssm_log = tmp_path / "nssm_calls.txt"
        (bin_dir / "nssm.cmd").write_text(
            f'@echo off\r\necho %*>> "{nssm_log}"\r\nexit /b 0\r\n',
            encoding="utf-8",
        )
        env = dict(os.environ)
        env["PATH"] = str(bin_dir) + os.pathsep + env.get("PATH", "")
        res = subprocess.run(
            [
                pwsh,
                "-NoProfile",
                "-ExecutionPolicy",
                "Bypass",
                "-File",
                str(ps1),
                "-ServiceName",
                "NervaTestSvc",
                "-InstallRoot",
                str(install_root),
                "-DataRoot",
                str(data_root),
                "-BindHost",
                "127.0.0.1",
                "-Port",
                "8088",
                "-ShutdownTimeout",
                "12",
            ],
            env=env,
            capture_output=True,
            text=True,
            timeout=25,
            check=False,
        )
        assert res.returncode == 0, res.stderr or res.stdout
        recorded = nssm_log.read_text(encoding="utf-8")
        assert "install NervaTestSvc" in recorded
        assert "AppEnvironmentExtra" in recorded
        assert "JARVIS_PORT=8088" in recorded
        assert "NERVA_SERVICE_WRAPPER=nssm" in recorded
        assert "AppExit 78 Exit" in recorded
        assert "start NervaTestSvc" in recorded


def test_generated_api_sweep_accepts_preferred_nerva_tokens_first():
    sweep_doc = (REPO / "docs" / "test-manual" / "14-api-surface-sweep.md").read_text(encoding="utf-8")
    assert "${NERVA_ADMIN_TOKEN:-$JARVIS_ADMIN_TOKEN}" in sweep_doc
    assert "${NERVA_USER_TOKEN:-$JARVIS_USER_TOKEN}" in sweep_doc
    assert "os.environ.get('NERVA_ADMIN_TOKEN') or os.environ.get('JARVIS_ADMIN_TOKEN','')" in sweep_doc
    assert "os.environ.get('NERVA_USER_TOKEN') or os.environ.get('JARVIS_USER_TOKEN','')" in sweep_doc
