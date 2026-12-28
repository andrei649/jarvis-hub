"""H623 — Nerva knows how it was installed, and every repair and update it names fits that way.

The doctor is what a person runs, so it is what most tests run: in this process for the layouts, and
in a process of its own on a small real install (an unpacked archive with a real ``.venv``, packages
from a local folder, no network), where the command it prints is typed as it stands. The same for the
real installers, twice, on Linux, macOS and Windows is ``scripts/install_acceptance.py``, which
``.github/workflows/h623-install-native.yml`` runs; its shape is checked at the end.
"""
from __future__ import annotations

import json
import os
import shlex
import shutil
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from agents.core import install_method, uninstall
from scripts import bootstrap, doctor, install_acceptance
from tests.test_h624_update_apply import _env, _wheel
from tests.test_h695_repair_a_damaged_install import CODE

REPO = Path(__file__).resolve().parents[1]
WINDOWS = os.name == "nt"
NO_CONTAINER = {"JARVIS_CONTAINER": "none"}


def _tree(root: Path, *, git: str = "") -> Path:
    """The two files the installers go by, and git's folder or file when asked."""
    for name in ("scripts/bootstrap.py", "agents/__init__.py"):
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text("", encoding="utf-8")
    if git == "folder":
        (root / ".git").mkdir()
    elif git == "file":
        (root / ".git").write_text("gitdir: /elsewhere/.git/worktrees/x\n", encoding="utf-8")
    return root


def _doctor(root: Path, capsys, **env) -> dict:
    """``doctor.py --json --root <root>``: the rows by name. No hub and no model server is there to ask."""
    env = {**NO_CONTAINER, "JARVIS_HOME": str(root / "memory_logs"), "NERVA_HUB_URL": "http://127.0.0.1:9", **env}
    capsys.readouterr()
    doctor.main(["--json", "--root", str(root)], env=env)
    return {row["name"]: row for row in json.loads(capsys.readouterr().out)["checks"]}


UPDATER = "UPDATE.bat repair" if WINDOWS else "scripts/update_repair.py --files"


@pytest.mark.parametrize(("where", "git", "env", "method", "evidence", "repair"), [
    ("nerva", "folder", {}, "git", ".git exists", UPDATER),
    ("nerva", "file", {}, "git", "a worktree", UPDATER),
    ("nerva", "", {}, "archive", "there is no .git", UPDATER),
    ("nerva", "folder", {"JARVIS_CONTAINER": "docker"}, "container", "JARVIS_CONTAINER says docker", ""),
    ("nerva", "folder", {"NERVA_CONTAINER": "lxc", "JARVIS_CONTAINER": ""}, "git", ".git exists", UPDATER),
    ("Caskroom/nerva/1.0.0/jarvis-1.0.0", "", {}, "homebrew", "Homebrew's Caskroom", UPDATER),
    ("Microsoft/WinGet/Packages/Nerva.Nerva_x/jarvis-1.0.0", "", {}, "winget", "winget's Packages", UPDATER),
])
def test_doctor_names_the_install_method_and_its_own_repair_command(tmp_path, capsys, where, git, env, method, evidence, repair):
    """A container comes before the .git it carries; a system container (LXC) has no image to pull."""
    root = _tree(tmp_path / where, git=git)
    rows = _doctor(root, capsys, **env)
    row = rows["install_method"]
    assert (row["status"], row["reason"]) == ("ok", method) and evidence in row["detail"], row
    how = row["data"]["install"]
    assert how["method"] == method and how["root"] == str(root) and how["update"]
    if method == "container":
        assert rows["venv"]["reason"] == "not_used:container" and how["scope"] == "container"
        assert how["update"][-1].startswith("docker compose") and "fix" not in rows["venv"].get("data", {})
        return
    assert rows["venv"]["reason"] == "venv_missing" and rows["packages"]["status"] == "skip"
    assert rows["venv"]["data"]["fix"] == how["repair"] and repair in how["repair"][-1] and str(root) in how["repair"][-1]
    first = {"git": "UPDATE.bat" if WINDOWS else "update_repair.py --update", "archive": "download jarvis-<version>.",
             "homebrew": "brew upgrade --cask nerva", "winget": "winget upgrade --id Nerva.Nerva"}[method]
    assert first in how["update"][0]


def test_the_packaged_app_and_a_folder_that_is_no_install_are_told_apart(tmp_path, capsys, monkeypatch):
    rows = _doctor(tmp_path, capsys)
    assert (rows["install_method"]["status"], rows["install_method"]["reason"]) == ("warn", "unknown")
    assert "fix" not in rows["venv"].get("data", {})                       # nothing certain, so nothing guessed
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    rows = _doctor(tmp_path, capsys)
    row = rows["install_method"]
    assert row["reason"] == "packaged" and sys.executable in row["detail"]
    assert row["data"]["install"]["root"] == str(Path(sys.executable).parent) and rows["venv"]["reason"] == "not_used:packaged"
    assert "build_exe.py" in row["data"]["install"]["repair"][0]


def test_data_that_a_package_manager_would_delete_comes_out_first(tmp_path, capsys):
    """Homebrew and winget replace their folder whole, and the default data folder is in it."""
    root = _tree(tmp_path / "Caskroom/nerva/1.0.0")
    (root / "memory_logs").mkdir()
    (root / ".env").write_text("X=1\n", encoding="utf-8")
    row = _doctor(root, capsys)["install_method"]
    assert (row["status"], row["reason"]) == ("warn", "data_in_program_folder")
    how, steps = row["data"]["install"], row["data"]["fix"]
    assert how["data_at_risk"] == [str(root / "memory_logs"), str(root / ".env")] and steps == how["before_update"]
    assert "NERVA_USER_HOME" in steps[-1]
    if not WINDOWS:                                # the copy it asks for is what that folder is read as
        home = tmp_path / "home"
        home.mkdir()
        (root / "memory_logs/settings.db").write_text("mine", encoding="utf-8")
        for step in steps[1:-1]:
            subprocess.run(["bash", "-ec", step], env={"PATH": os.environ["PATH"], "HOME": str(home)}, check=True)
        assert (home / "nerva-data/memory/settings.db").read_text(encoding="utf-8") == "mine"
        assert (home / "nerva-data/.env").read_text(encoding="utf-8") == "X=1\n"
        (home / "nerva-data/memory/settings.db").write_text("newer", encoding="utf-8")
        for step in steps[1:-1]:                   # typed again, once Nerva uses the new place
            subprocess.run(["bash", "-c", step], env={"PATH": os.environ["PATH"], "HOME": str(home)}, check=False)
        assert (home / "nerva-data/memory/settings.db").read_text(encoding="utf-8") == "newer"
        assert not (home / "nerva-data/memory/memory_logs").exists()
    outside = _doctor(root, capsys, JARVIS_HOME=str(tmp_path / "data"))["install_method"]["data"]["install"]
    assert outside["data_at_risk"] == [str(root / ".env")]


def test_a_system_folder_is_worked_on_as_its_owner_and_its_service_is_stopped_first(tmp_path, monkeypatch):
    root = _tree(tmp_path / "jarvis-hub", git="folder")
    units = tmp_path / "system"
    units.mkdir()
    (units / "jarvis-hub.service").write_text(f"[Service]\nWorkingDirectory={root}\n", encoding="utf-8")
    (units / "other.service").write_text(f"[Service]\nWorkingDirectory={root}-old\n", encoding="utf-8")
    monkeypatch.setattr(install_method, "_owner", lambda *_: ("jarvis", False))
    how = install_method.detect(root, env=NO_CONTAINER, windows=False, frozen=False, unit_dirs=(str(units),))
    assert how.scope == "system" and [unit["name"] for unit in how.services] == ["jarvis-hub.service"]
    stop, update, start = how.update
    assert (stop, start) == ("sudo systemctl stop jarvis-hub.service", "sudo systemctl start jarvis-hub.service")
    assert update.startswith(f"cd {shlex.quote(str(root))} && sudo -u jarvis ") and update.endswith("--update")
    assert how.start == [start]


@pytest.mark.skipif(WINDOWS, reason="windows-lane os-posix-api: systemd units and launch agents name POSIX paths")
@pytest.mark.parametrize("timer", ["SystemdTimer", "LaunchdTimer"])
def test_the_timer_for_scheduled_jobs_is_not_taken_for_what_starts_nerva(tmp_path, monkeypatch, timer):
    """``jobs.wake`` writes a unit that names this folder too. Starting it starts no hub, and with it counted
    as the service the owner was not told to stop Nerva first."""
    from datetime import UTC, datetime, timedelta

    from agents.core.autonomy import jobs_wake

    root, units = _tree(tmp_path / "nerva", git="folder"), tmp_path / "units"
    units.mkdir()
    monkeypatch.setattr(jobs_wake, "_repo", lambda: root)
    monkeypatch.setattr(jobs_wake, "_run", lambda *_a, **_k: None)
    kind = getattr(jobs_wake, timer)
    monkeypatch.setattr(kind, "_paths", lambda self, paths=kind._paths: tuple(units / path.name for path in paths(self)))
    monkeypatch.setattr(kind, "_systemctl", staticmethod(lambda: ["systemctl", "--user"]), raising=False)
    monkeypatch.setattr(kind, "_take_out", lambda *_: None, raising=False)
    monkeypatch.setattr(kind, "_known", lambda *_: True, raising=False)
    kind(tmp_path / "data").arm(datetime.now(UTC) + timedelta(hours=1), [sys.executable, str(root / "wake")])
    assert any(str(root) in path.read_text(encoding="utf-8") for path in units.iterdir())
    how = install_method.detect(root, env=NO_CONTAINER, windows=False, frozen=False, unit_dirs=(str(units),))
    assert how.services == [] and how.start[0].endswith("./start.sh")
    assert len(how.update) == 1 and "stop Nerva before" in how.note


@pytest.mark.skipif(WINDOWS, reason="windows-lane os-posix-api: systemd units and launch agents name POSIX paths")
@pytest.mark.parametrize("name", ["R&D nerva", "50% nerva", "it's nerva"])
def test_a_service_is_found_however_its_file_spells_the_folder(tmp_path, name):
    from agents.cli import service_install

    root, units = _tree(tmp_path / name, git="folder"), tmp_path / "units"
    units.mkdir()
    (units / "ai.nerva.hub.plist").write_bytes(service_install.launchd_plist("/usr/bin/python3", root, tmp_path))
    (units / "own.service").write_text(f"[Service]\nWorkingDirectory={service_install._systemd_path(str(root))}\n", encoding="utf-8")
    how = install_method.detect(root, env=NO_CONTAINER, windows=False, frozen=False, unit_dirs=(str(units),))
    assert [unit["name"] for unit in how.services] == ["ai.nerva.hub", "own.service"]


def test_the_fix_of_a_row_is_for_what_the_row_says(tmp_path, capsys):
    """A lock comes back from git or from the archive, and an update that runs now is left alone."""
    for name in ("requirements", "requirements-beta", "requirements-dev"):
        (tmp_path / f"{name}.txt").write_text("x\n", encoding="utf-8")
    rows = _doctor(_tree(tmp_path), capsys)
    assert rows["locks_in_sync"]["status"] == "fail" and "unpack the release archive" in rows["locks_in_sync"]["data"]["fix"][0]
    assert ("START.bat" if WINDOWS else "./start.sh") in rows["readyz"]["data"]["fix"][0]
    (tmp_path / ".git").mkdir()
    (tmp_path / "memory_logs/update").mkdir(parents=True)
    record = {"kind": "update", "phase": "fast_forwarded", "runner": {"pid": os.getppid(), "start": ""}}
    (tmp_path / "memory_logs/update/current.json").write_text(json.dumps(record), encoding="utf-8")
    rows = _doctor(tmp_path, capsys)
    assert rows["locks_in_sync"]["data"]["fix"][0].startswith(f'git -C "{tmp_path}" checkout HEAD -- requirements.txt requirements.lock')
    assert rows["update_finished"]["reason"] == "update_running" and "fix" not in rows["update_finished"].get("data", {})
    (tmp_path / "memory_logs/update/current.json").write_text(json.dumps({**record, "runner": None}), encoding="utf-8")
    row = _doctor(tmp_path, capsys)["update_finished"]
    assert row["reason"] == "update_cut_off" and UPDATER in row["data"]["fix"][-1]


# ── what the updater says ──────────────────────────────────────────────────────

@pytest.fixture
def archive_hub(tmp_path, monkeypatch):
    """A hub that runs from an unpacked archive."""
    from fastapi.testclient import TestClient

    from agents import web
    from agents.core import hub_restart, hub_update
    from agents.core.routers import ops as ops_router

    root = _tree(tmp_path / "jarvis-1.0.0")
    monkeypatch.setenv("JARVIS_HOME", str(tmp_path / "data"))
    monkeypatch.setattr(hub_update, "repo_root", lambda: root)
    monkeypatch.setattr(hub_update, "_container", lambda: ("", ""))
    monkeypatch.setattr(web, "ADMIN_TOKEN", "adm-h623")
    monkeypatch.setattr(web, "USER_TOKEN", "usr-h623")
    monkeypatch.setattr(web.app, "dependency_overrides", {})
    monkeypatch.setattr(ops_router, "get_orch", lambda: SimpleNamespace(audit=None))
    hub_restart.reset()
    yield SimpleNamespace(client=TestClient(web.app), root=root)
    hub_restart.reset()


def test_the_update_page_and_the_offline_update_name_the_way_that_works_for_an_archive(archive_hub, capsys, monkeypatch):
    from agents.cli import nerva
    from agents.core import hub_update

    body = archive_hub.client.get("/api/admin/ops/update", headers={"X-Admin-Token": "adm-h623"}).json()
    how = body["install_method"]
    assert body["install"] == "not_git" and how["method"] == "archive" and how["root"] == str(archive_hub.root)
    assert body["apply_refused"][0].endswith("it was unpacked from a release archive") and body["can_apply"] is False
    assert not any("trust" in why for why in body["apply_refused"])          # pinning a key would not help here
    assert archive_hub.client.get("/api/admin/ops/update", headers={"X-Admin-Token": "no"}).status_code in (401, 403)

    capsys.readouterr()
    assert nerva.main(["update", "apply", "--offline", "--yes"]) == nerva.EXIT_FAILED
    said = capsys.readouterr().out
    assert "not_a_git_checkout" in said and all(step in said for step in how["update"])
    monkeypatch.setattr(hub_update, "_container", lambda: ("docker", "/.dockerenv"))
    body = archive_hub.client.get("/api/admin/ops/update", headers={"X-Admin-Token": "adm-h623"}).json()
    assert body["install"] == "container" and "/.dockerenv says docker" in body["install_method"]["evidence"]


# ── a small real install ───────────────────────────────────────────────────────

@pytest.fixture(scope="module")
def unpacked(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("h623")
    home, root = tmp / "home", tmp / "jarvis 1.0.0"
    env = {**_env(home), **NO_CONTAINER, "NERVA_HUB_URL": "http://127.0.0.1:9"}
    if WINDOWS:
        env.update(USERPROFILE=str(home), APPDATA=str(home))
    lock = "".join(_wheel(tmp / "simple", name, "1.0", name.replace("-", "_")) for name in ("nerva-base", "nerva-kept"))
    for pattern in (*CODE, "INSTALL.bat", "UPDATE.bat", "install.sh"):
        for found in REPO.glob(pattern):
            target = root / found.relative_to(REPO)
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(found, target)
    (root / "requirements-beta.lock").write_text(lock, encoding="utf-8", newline="\n")
    for where in (home / ".config/pip/pip.conf", home / "pip/pip.ini"):       # every environment made here gets the index
        where.parent.mkdir(parents=True, exist_ok=True)
        where.write_text(f"[global]\nindex-url = {(tmp / 'simple').as_uri()}\n", encoding="utf-8")

    def typed(line: str) -> subprocess.CompletedProcess:
        return subprocess.run(install_acceptance.in_the_shell(line), cwd=tmp, env=env, capture_output=True, text=True, encoding="utf-8",
                              stdin=subprocess.DEVNULL, timeout=300)

    def check() -> dict:
        done = subprocess.run([sys.executable, str(root / "scripts/doctor.py"), "--json"], cwd=tmp, env=env,
                              capture_output=True, text=True, encoding="utf-8", timeout=120)
        return {row["name"]: row for row in json.loads(done.stdout)["checks"]}

    return SimpleNamespace(root=root, typed=typed, check=check, env=env, lock=root / "requirements-beta.lock")


def test_the_command_the_doctor_prints_repairs_a_broken_install(unpacked):
    """Installed by the installer, then damaged twice; each time the doctor's own words are typed."""
    i = unpacked
    before = i.check()
    assert before["venv"]["reason"] == "venv_missing" and before["install_method"]["reason"] == "archive"
    done = i.typed(before["install_method"]["data"]["install"]["install"][0] + " --skip-smoke")
    assert done.returncode == 0, done.stdout + done.stderr
    rows = i.check()
    assert (rows["venv"]["reason"], rows["packages"]["reason"]) == ("venv_ok", "packages_ok"), rows["packages"]

    site = next(i.root.glob(".venv/[Ll]ib*/**/site-packages"))
    (site / "nerva_base.py").unlink()                                          # pip still lists it as installed
    shutil.rmtree(next(site.glob("nerva_kept-*.dist-info")))
    rows = i.check()
    assert rows["packages"]["status"] == "fail" and rows["packages"]["reason"] == "packages_incomplete"
    assert "nerva-base (damaged), nerva-kept (missing)" in rows["packages"]["detail"]

    install_acceptance._lose_the_python(i.root)
    rows = i.check()
    assert (rows["venv"]["status"], rows["venv"]["reason"]) == ("fail", "venv_broken")
    done = i.typed(rows["venv"]["data"]["fix"][0])
    assert done.returncode == 0, done.stdout + done.stderr
    rows = i.check()
    assert (rows["venv"]["reason"], rows["packages"]["reason"]) == ("venv_ok", "packages_ok"), done.stdout
    (aside,) = i.root.glob(".venv.damaged-*")                                 # kept, until an uninstall
    assert [row["path"] for row in uninstall.plan_uninstall(i.root)["targets"]] == [".venv", aside.name]


def test_a_doctor_whose_own_package_is_damaged_still_names_the_command(unpacked):
    """``agents/core`` cannot be imported: the doctor reads the one file it needs by its path."""
    i = unpacked
    broken = i.root / "agents/core/__init__.py"
    whole = broken.read_bytes()
    broken.write_bytes(b"def half(")
    try:
        row = i.check()["install_method"]
        assert row["reason"] == "archive" and row["data"]["install"]["repair"]
    finally:
        broken.write_bytes(whole)


# ── the run on every supported system ──────────────────────────────────────────

def test_the_real_installers_run_twice_on_each_supported_system():
    import yaml

    job = yaml.safe_load((REPO / ".github/workflows/h623-install-native.yml").read_text(encoding="utf-8"))
    when = job[True]                                                           # YAML reads the key `on` as true
    (steps,) = [j["steps"] for j in job["jobs"].values()]
    matrix = next(iter(job["jobs"].values()))["strategy"]["matrix"]["os"]
    assert {name.split("-")[0] for name in matrix} == {"ubuntu", "macos", "windows"}
    assert when["schedule"] and "workflow_dispatch" in when
    runs = next(step["run"] for step in steps if "install_acceptance.py" in step.get("run", ""))
    assert "--only" not in runs and "--rounds 2" in runs
    assert not any(step.get("continue-on-error") for step in steps)
    assert next(step for step in steps if "checkout" in step.get("uses", ""))["with"]["fetch-depth"] == 0
    for name in ("install.sh", "INSTALL.bat", "install.ps1", "UPDATE.bat", "uninstall.sh", "UNINSTALL.bat",
                 "scripts/bootstrap.py", "scripts/update_repair.py", "scripts/doctor.py", "scripts/install_acceptance.py",
                 "agents/core/install_method.py", "requirements-beta.lock"):
        assert name in when["pull_request"]["paths"], name
        assert (REPO / name).is_file()


def test_on_windows_the_acceptance_run_types_into_a_cmd_that_finds_the_systems_own_tools(tmp_path, monkeypatch):
    """The job starts in Git's shell, whose ``tar`` comes first and opens no ``.zip``; the archive steps need the system's."""
    monkeypatch.setattr(install_acceptance, "WINDOWS", True)
    monkeypatch.setenv("SYSTEMROOT", str(tmp_path / "Windows"))
    monkeypatch.setenv("PATH", "/git/usr/bin")
    assert install_acceptance._env(tmp_path / "home")["PATH"].split(os.pathsep) == [str(tmp_path / "Windows/System32"), "/git/usr/bin"]


def test_every_method_and_system_has_its_support_tier_written_down():
    text = (REPO / "docs/COMPATIBILITY.md").read_text(encoding="utf-8")
    tiers = text[text.index("## Support tiers"):text.index("## Where Nerva is installed")]
    for word in ("Tier 1", "Tier 2", "Unsupported", "Ubuntu", "Windows 11", "macOS", "WSL"):
        assert word in tiers, word
    layout = text[text.index("## Where Nerva is installed"):]
    for method in install_method.METHODS:
        assert f"`{method}`" in layout, method


def test_the_windows_installers_can_run_unattended_and_are_readable_by_every_powershell():
    bat = (REPO / "INSTALL.bat").read_text(encoding="utf-8")
    assert '"--no-start" (set "START=0")' in bat and "endlocal & exit /b %RC%" in bat
    asked = bat.index("choice /C YN")
    assert bat.rindex('if "!START!"=="0" goto :end', 0, asked) > bat.index('set "RC=!errorlevel!"')
    # PowerShell 5.1 reads a file without a byte order mark in the old code page: a dash becomes a quote
    (REPO / "install.ps1").read_bytes().decode("ascii")
    script = (REPO / "install.ps1").read_text(encoding="ascii")
    assert "scripts\\bootstrap.py" in script and "requirements-beta.txt" not in script.split("#>", 1)[1]
    if not WINDOWS:
        return
    done = subprocess.run(["powershell", "-NoProfile", "-Command",
                           "$e = $null; [void][System.Management.Automation.Language.Parser]::ParseFile("
                           f"'{REPO / 'install.ps1'}', [ref]$null, [ref]$e); $e.Count"], capture_output=True, text=True, timeout=60)
    assert done.stdout.strip() == "0", done.stdout + done.stderr
