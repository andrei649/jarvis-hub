"""H217: the real Windows and the real WSL answer the same questions about starting a program, each in its own way.

Nothing about the system is replaced here: the programs are the ones of the machine. ``NERVA_HOST_NATIVE`` names the
side that the run must be on (``windows`` or ``wsl``), so a run on the wrong one fails instead of passing by skipping.
``.github/workflows/h626-windows-wsl-native.yml`` runs this file on both sides of one computer. It expects Git for
Windows and Node on Windows, and no Node in the Linux.
"""
from __future__ import annotations

import os
import shlex
import shutil
import ssl
import subprocess
import sys
import textwrap
import uuid
from pathlib import Path

import pytest

from agents.core import host_programs, power, tls_trust, wsl_paths
from agents.core.environments.execution import GovernedTargetRunner
from agents.core.environments.local_transport import LocalHostTransport
from agents.core.file_tools import FileScope, FileTools, SnapshotStore
from agents.core.security import child_network
from tests.test_local_transport import _FakeSandbox, _grant, _local_registry

SIDE = os.environ.get("NERVA_HOST_NATIVE", "")
pytestmark = pytest.mark.skipif(not SIDE, reason="asks a real Windows or WSL (.github/workflows/h626-windows-wsl-native.yml)")
WINDOWS = SIDE == "windows"
REPO = Path(__file__).resolve().parents[1]


@pytest.fixture
def ask(monkeypatch, tmp_path):
    monkeypatch.setenv("JARVIS_TERMINAL_LOCAL_HOST", "1")
    monkeypatch.setenv("JARVIS_ACTION_KERNEL", "1")

    async def ask(command, root=tmp_path):
        runner = GovernedTargetRunner(_local_registry(), _FakeSandbox(), authorizer=_grant, approval_check=lambda task: task == 7,
                                      local_transport=LocalHostTransport([root]))
        done = await runner.run(target="local-host", agent="jarvis", command=command, approved_task_id=7)
        print(command, "->", done)
        return done

    return ask


@pytest.fixture
def on_the_windows_drive():
    """A new folder on drive C, which both sides can see. Yields ``(its path here, its path on the other side)``."""
    name = "nerva-native-" + uuid.uuid4().hex[:12]
    if WINDOWS:
        here, there = Path("C:\\") / name, f"/mnt/c/{name}"
    else:
        here, there = Path(wsl_paths.drives()["c"]) / name, f"C:\\{name}"
    here.mkdir()
    yield here, there
    shutil.rmtree(here)


def _how_the_folder_is_held(folder):
    """What a failed write on the other side's drive is to be read against: the owner, the mode and the mount."""
    if WINDOWS:
        return None
    info = os.stat(folder)
    mounts = Path("/proc/self/mounts").read_text(encoding="utf-8").splitlines()
    return {"user": os.getuid(), "owner": info.st_uid, "mode": oct(info.st_mode),
            "mounts": [line for line in mounts if "drvfs" in line or line.split()[1].startswith("/mnt/")]}


def test_nerva_knows_which_side_it_is_on():
    assert host_programs.side() == SIDE
    assert (os.name == "nt") is WINDOWS and wsl_paths.running_under_wsl() is not WINDOWS


async def test_npm_of_windows_runs_on_windows_and_is_refused_from_this_linux(ask):
    done = await ask("npm --version")
    if WINDOWS:
        assert done["ok"] and done["stdout"].strip()[0].isdigit()
    else:
        assert done["reason"] == host_programs.WINDOWS_PROGRAM and "/npm" in done["detail"]


async def test_bash_is_the_one_that_works_on_the_files_of_this_side(ask):
    done = await ask("bash -c 'uname -o'")
    assert done["ok"] and done["stdout"].strip() == ("Msys" if WINDOWS else "GNU/Linux")


async def test_a_sign_of_cmd_never_becomes_a_command_of_its_own(ask, tmp_path):
    marker = tmp_path / "ran.txt"
    script = tmp_path / ("say.cmd" if WINDOWS else "say")
    script.write_bytes(b"@echo off\r\necho got %*\r\n" if WINDOWS else b'#!/bin/sh\necho "got $*"\n')
    script.chmod(0o755)
    plain = await ask(shlex.quote(str(script)) + " hello")
    assert plain["stdout"].strip() == "got hello"
    done = await ask(f"{shlex.quote(str(script))} {shlex.quote(f'x&echo hi>{marker}')}")
    assert not marker.exists()
    assert done["reason"] == host_programs.UNSAFE_WORD if WINDOWS else done["stdout"].strip() == f"got x&echo hi>{marker}"
    dotted = await ask(f"{shlex.quote(f'{script}.')} {shlex.quote(f'x&echo hi>{marker}')}")       # Windows drops the dot
    assert dotted["reason"] == (host_programs.UNSAFE_WORD if WINDOWS else "executable_not_found") and not marker.exists()


async def test_dir_is_a_word_of_cmd_on_windows_and_a_program_here(ask, monkeypatch):
    if not WINDOWS:
        assert (await ask("dir"))["ok"]
        return
    # Git for Windows has a dir.exe of its own, and a program that only the saved PATH of Windows names is still
    # found, so this PATH alone does not take it away: "dir" is then that program.
    system32 = os.path.join(os.environ["SYSTEMROOT"], "System32")
    monkeypatch.setenv("PATH", system32)
    installed = shutil.which("dir", path=os.pathsep.join((system32, host_programs.saved_path())))
    done = await ask("dir")
    assert done["ok"] if installed else done.get("reason") == host_programs.SHELL_WORD, (installed, done)
    refused = await ask("ver")                                         # no program has this name
    assert refused.get("reason") == host_programs.SHELL_WORD, refused
    assert (await ask("cmd /c ver"))["ok"]                             # the way out that the refusal names


async def test_a_name_that_is_nowhere_is_not_found_on_either_side(ask):
    assert (await ask("nerva-no-such-program"))["reason"] == "executable_not_found"


async def test_a_windows_program_named_as_one_runs_but_not_where_it_must_be_held(ask, monkeypatch):
    done = await ask("cmd.exe /c ver")
    assert done["ok"] and "Windows" in done["stdout"]
    monkeypatch.setattr(child_network, "must_hold", lambda label: True)
    refused = await ask("cmd.exe /c ver")
    assert refused["reason"] == (child_network.NOT_HELD if WINDOWS else host_programs.NOT_HELD)


async def test_a_path_of_the_other_side_reaches_the_file_and_the_folder(ask, monkeypatch, tmp_path, on_the_windows_drive):
    here, there = on_the_windows_drive
    other = there + ("/" if WINDOWS else "\\")
    monkeypatch.setenv("JARVIS_FILE_ROOTS", there)
    tools = FileTools(FileScope.from_env(), snapshots=SnapshotStore(tmp_path / "kept"))
    wrote = await tools.write_file({"path": other + "ț.txt", "content": "ășț\r\n"}, approved=True)
    assert wrote["ok"], (wrote, _how_the_folder_is_held(here))
    assert (here / "ț.txt").read_bytes() == "ășț\r\n".encode()
    assert "ășț" in str(await tools.read_file({"path": other + "ț.txt"}))
    assert (await tools.read_file({"path": other + ".." + other[-1] + "x"}))["reason"] == "outside_scope"
    done = await LocalHostTransport([there]).run([sys.executable, "-c", "import os; print(os.getcwd())"], cwd=there)
    assert Path(done["stdout"].strip()) == here


def test_the_programs_of_a_hub_without_a_window_get_none():
    child = "import ctypes; print(int(bool(ctypes.windll.kernel32.GetConsoleWindow())), flush=True)"
    hub = textwrap.dedent(f"""
        import subprocess, sys
        from agents.core.host_programs import has_window, hide_child_windows
        hidden = hide_child_windows()
        seen = subprocess.run([sys.executable, "-c", {child!r}], capture_output=True, text=True).stdout if {WINDOWS} else ""
        print(int(has_window()), int(hidden), seen.strip())
        """)
    apart = {"creationflags": subprocess.DETACHED_PROCESS} if WINDOWS else {}
    done = subprocess.run([sys.executable, "-c", hub], capture_output=True, text=True, cwd=REPO, timeout=120, **apart)
    assert done.stdout.split() == (["0", "1", "0"] if WINDOWS else ["1", "0"]), done


def test_what_windows_trusts_counts_on_windows_and_the_public_roots_alone_here(monkeypatch):
    for name in tls_trust.CA_FILE_VARIABLES:
        monkeypatch.delenv(name, raising=False)
    held = {bytes(der) for der in tls_trust.trust_context().get_ca_certs(binary_form=True)}
    assert len(held) > 100
    if WINDOWS:
        kept = {der for store in ("ROOT", "CA") for der, kind, trust in ssl.enum_certificates(store)
                if kind == "x509_asn" and (trust is True or ssl.Purpose.SERVER_AUTH.oid in trust)}
        assert kept and len(kept & held) >= len(kept) // 2, (len(kept), len(kept & held))
    else:
        assert tls_trust.tls_verify() is True


def test_only_windows_itself_can_be_kept_awake():
    assert power.backend_name() == ("windows" if WINDOWS else "")
