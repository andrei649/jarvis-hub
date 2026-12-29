"""H217: a command starts the program its words mean on Windows and under WSL, or says why nothing ran.

These run on every system: the side is named by the test, and the programs of "Windows" are small scripts, so what
starts really starts. ``test_h217_launch_native.py`` asks the same of a real Windows and a real WSL.
"""
from __future__ import annotations

import asyncio
import os
import shlex
import ssl
import subprocess
import sys
import types
from pathlib import Path

import pytest

from agents.core import host_programs, power, tls_trust, wsl_paths
from agents.core.environments.execution import GovernedTargetRunner
from agents.core.environments.local_transport import LocalHostTransport
from agents.core.file_tools import FileScope, FileTools, SnapshotStore
from agents.core.mcp.client import MCPServer
from agents.core.mcp.manage import explain
from agents.core.security import child_network
from tests.test_local_transport import _FakeSandbox, _grant, _local_registry

posix = pytest.mark.skipif(os.name == "nt", reason="the stand-in programs are #! scripts; the native file asks Windows itself")


def program(folder: Path, name: str, says: str = "", *, windows: bool = False) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / name
    path.write_bytes(b"MZ\0\0" if windows else f'#!/bin/sh\necho "{says}" "$@"\n'.encode())
    path.chmod(0o755)
    return path


@pytest.fixture
def armed(monkeypatch, tmp_path):
    """The terminal of the owner's computer, on the side and with the PATH that a test names."""
    monkeypatch.setenv("JARVIS_TERMINAL_LOCAL_HOST", "1")
    monkeypatch.setenv("JARVIS_ACTION_KERNEL", "1")
    root = tmp_path / "project"
    root.mkdir()

    async def ask(command, cwd=None):
        runner = GovernedTargetRunner(_local_registry(), _FakeSandbox(), authorizer=_grant, approval_check=lambda task: task == 7,
                                      local_transport=LocalHostTransport([root]))
        return await runner.run(target="local-host", agent="jarvis", command=command, cwd=cwd, approved_task_id=7)

    def on(side, *folders):
        monkeypatch.setattr(host_programs, "side", lambda: side)
        monkeypatch.setattr(host_programs, "_system_folders", lambda: [])
        monkeypatch.setattr(host_programs, "saved_path", lambda: "")
        monkeypatch.setenv("PATHEXT", ".COM;.EXE;.BAT;.CMD")
        monkeypatch.setenv("PATH", os.pathsep.join(map(str, folders)))
        for name in ("PROGRAMFILES", "PROGRAMW6432", "PROGRAMFILES(X86)", "LOCALAPPDATA"):
            monkeypatch.setenv(name, str(tmp_path / "none"))

    return types.SimpleNamespace(ask=ask, on=on, root=root, folder=tmp_path)


def mounts(tmp_path: Path, folder: Path, drive: str = "C") -> str:
    """The mount table of a WSL whose drive *drive* is at *folder*."""
    table = tmp_path / "mounts"
    table.write_text(f"{drive}:\\134 {folder} 9p rw,noatime,aname=drvfs;path={drive}:\\;uid=1000;symlinkroot=/mnt/,cache=5 0 0\n",
                     encoding="utf-8")
    return str(table)


# ── Windows ──────────────────────────────────────────────────────────────────


@posix
async def test_npm_runs_on_windows_though_its_file_is_npm_cmd(armed):
    program(armed.folder / "node", "npm.cmd", "npm says")
    armed.on("windows", armed.folder / "node", "/usr/bin", "/bin")
    done = await armed.ask("npm run build:web")
    assert done["ok"] and done["stdout"].strip() == "npm says run build:web", done


@posix
@pytest.mark.parametrize("word", ["a&calc", "%PATH%", "a|b", "x^y", "say\"hi", "!x!", "1>2"])
async def test_a_word_that_cmd_would_read_as_a_command_is_refused_before_a_batch_file_starts(armed, word):
    marker = armed.folder / "started"
    script = program(armed.folder / "node", "npm.cmd")
    script.write_text(f"#!/bin/sh\ntouch {marker}\n", encoding="utf-8")
    armed.on("windows", armed.folder / "node", "/usr/bin", "/bin")
    refused = await armed.ask("npm run " + shlex.quote(word))
    assert (refused["ok"], refused["reason"]) == (False, host_programs.UNSAFE_WORD), refused
    assert "npm.cmd" in refused["detail"] and "Nothing ran" in refused["detail"] and not marker.exists()


@posix
@pytest.mark.parametrize("name", ["npm.cmd.", "npm.cmd ", "npm.bat. .", "whole file"])
def test_a_batch_file_named_with_dots_or_spaces_at_its_end_is_one_all_the_same(armed, monkeypatch, name):
    script = program(armed.folder / "node", "npm.bat" if "bat" in name else "npm.cmd")
    armed.on("windows", armed.folder / "node")
    exists = os.path.isfile
    monkeypatch.setattr(host_programs.os.path, "isfile", lambda path: exists(str(path).rstrip(" .")))     # as Windows reads a name
    named = f"{script}." if name == "whole file" else name
    with pytest.raises(host_programs.ProgramRefused) as refused:
        host_programs.ready([named, "a&calc"])
    assert refused.value.reason == host_programs.UNSAFE_WORD
    assert host_programs.ready([named, "test"])[0] == [str(script), "test"]


@posix
def test_the_refusal_names_the_sign_and_its_place_and_repeats_no_argument(armed):
    program(armed.folder / "node", "npx.cmd")
    armed.on("windows", armed.folder / "node")
    for word, sign in (("Zx9!kd83jfQ1", "!"), ("Zx9kd\n83jfQ1", "line end")):          # it is written to the log for an MCP server
        with pytest.raises(host_programs.ProgramRefused) as refused:
            host_programs.ready(["npx", "server", "--key", word])
        assert "Zx9" not in refused.value.detail and f"{sign} in word 4" in refused.value.detail


@posix
async def test_the_same_word_reaches_a_program_that_is_no_batch_file(armed):
    program(armed.folder / "tools", "say.exe", "got")
    armed.on("windows", armed.folder / "tools", "/usr/bin", "/bin")
    done = await armed.ask("say.exe 'a&b 100%'")
    assert done["stdout"].strip() == "got a&b 100%"


@posix
@pytest.mark.parametrize("word", ["bash", "sh", "bash.exe"])
async def test_bash_on_windows_is_git_bash_and_never_the_door_to_wsl(armed, word):
    program(armed.folder / "Windows" / "System32", "bash.exe", "this is WSL")
    program(armed.folder / "Windows" / "System32", "sh.exe", "this is WSL")
    program(armed.folder / "Git" / "cmd", "git.exe")
    for name in ("bash.exe", "sh.exe"):
        program(armed.folder / "Git" / "bin", name, "git's own")
    armed.on("windows", armed.folder / "Windows" / "System32", armed.folder / "Git" / "cmd", "/usr/bin", "/bin")
    done = await armed.ask(f"{word} build.sh")
    assert done["stdout"].strip() == "git's own build.sh"


@posix
async def test_without_git_bash_is_refused_with_what_to_install(armed):
    program(armed.folder / "Windows" / "System32", "bash.exe", "this is WSL")
    armed.on("windows", armed.folder / "Windows" / "System32")
    refused = await armed.ask("bash build.sh")
    assert (refused["ok"], refused["reason"]) == (False, host_programs.NO_BASH)
    assert "Git for Windows" in refused["detail"]


@posix
async def test_a_word_of_cmd_exe_says_how_to_run_it_and_an_unknown_name_is_not_found(armed):
    armed.on("windows", armed.folder / "empty")
    refused = await armed.ask("dir")
    assert refused["reason"] == host_programs.SHELL_WORD and "cmd /c dir" in refused["detail"]
    assert (await armed.ask("no-such-program"))["reason"] == "executable_not_found"


@posix
async def test_a_program_installed_after_nerva_started_is_found_with_its_neighbours(armed, monkeypatch):
    new = armed.folder / "installed later"
    program(new, "node.exe", "node")
    program(new, "tool.cmd").write_text('#!/bin/sh\nnode.exe "$PATH"\n', encoding="utf-8")
    armed.on("windows", "/usr/bin", "/bin")
    assert (await armed.ask("tool"))["reason"] == "executable_not_found"
    monkeypatch.setattr(host_programs, "saved_path", lambda: str(new))
    done = await armed.ask("tool")
    assert done["ok"] and done["stdout"].strip() == f"node /usr/bin:/bin:{new}"


def test_the_saved_path_is_what_windows_keeps_for_everybody_and_for_this_user(monkeypatch):
    kept = {("HKLM", r"SYSTEM\CurrentControlSet\Control\Session Manager\Environment"): "%SystemRoot%\\system32",
            ("HKCU", "Environment"): "C:\\Users\\me\\npm"}

    class Key:
        def __init__(self, value):
            self.value = value

        def __enter__(self):
            return self

        def __exit__(self, *_):
            return False

    def opened(hive, key):
        if (hive, key) not in kept:
            raise FileNotFoundError(key)
        return Key(kept[hive, key])

    fake = types.SimpleNamespace(HKEY_LOCAL_MACHINE="HKLM", HKEY_CURRENT_USER="HKCU", OpenKey=opened,
                                 QueryValueEx=lambda key, name: (key.value, 2),
                                 ExpandEnvironmentStrings=lambda text: text.replace("%SystemRoot%", "C:\\Windows"))
    monkeypatch.setitem(sys.modules, "winreg", fake)
    assert host_programs.saved_path() == os.pathsep.join(("C:\\Windows\\system32", "C:\\Users\\me\\npm"))
    del kept["HKCU", "Environment"]                                   # a user without variables of their own
    assert host_programs.saved_path() == "C:\\Windows\\system32"


# ── WSL ──────────────────────────────────────────────────────────────────────


@pytest.fixture
def wsl(armed, monkeypatch):
    drive = armed.folder / "c"
    npm = program(drive / "Program Files" / "nodejs", "npm", "npm of Windows")
    program(npm.parent, "npm.cmd")
    monkeypatch.setattr(wsl_paths, "MOUNTS", mounts(armed.folder, drive))
    real = wsl_paths._windows_mounts
    monkeypatch.setattr(wsl_paths, "_windows_mounts", lambda _table: real(str(armed.folder / "mounts")))
    armed.windows, armed.linux, armed.drive = npm.parent, armed.folder / "usr" / "bin", drive
    return armed


@posix
async def test_a_plain_name_takes_the_program_of_this_linux_even_behind_the_one_of_windows(wsl):
    program(wsl.linux, "npm", "npm of Linux")
    wsl.on("wsl", wsl.windows, wsl.linux, "/usr/bin", "/bin")
    assert (await wsl.ask("npm test"))["stdout"].strip() == "npm of Linux test"


@posix
async def test_a_name_that_leads_only_to_windows_is_refused_and_the_whole_file_runs(wsl):
    wsl.on("wsl", wsl.windows, "/usr/bin", "/bin")
    refused = await wsl.ask("npm test")
    assert (refused["ok"], refused["reason"]) == (False, host_programs.WINDOWS_PROGRAM)
    assert str(wsl.windows / "npm") in refused["detail"] and "Install npm in this Linux" in refused["detail"]
    meant = await wsl.ask(shlex.join([str(wsl.windows / "npm"), "test"]))      # the way out the refusal names
    assert meant["stdout"].strip() == "npm of Windows test"


@posix
async def test_a_linux_script_on_a_windows_drive_is_no_program_of_windows(wsl):
    program(wsl.drive / "dev" / "venv" / "bin", "pytest", "ours")
    wsl.on("wsl", wsl.drive / "dev" / "venv" / "bin", "/usr/bin", "/bin")
    assert (await wsl.ask("pytest -q"))["stdout"].strip() == "ours -q"


@posix
@pytest.mark.parametrize("command", ["powershell.exe -c x", "./tool.exe"])
async def test_a_windows_program_never_starts_where_it_must_be_held_to_a_list_of_hosts(wsl, monkeypatch, command):
    program(wsl.drive / "Windows", "powershell.exe", windows=True)
    program(wsl.root, "tool.exe", windows=True)
    wsl.on("wsl", wsl.drive / "Windows", "/usr/bin", "/bin")
    monkeypatch.setattr(child_network, "must_hold", lambda label: True)
    monkeypatch.setattr(child_network, "_holdable", lambda label: None)
    refused = await wsl.ask(command)
    assert (refused["ok"], refused["reason"]) == (False, host_programs.NOT_HELD), refused


@posix
async def test_off_windows_and_wsl_nothing_is_looked_up(armed, monkeypatch):
    monkeypatch.setenv("PATH", f"{program(armed.folder / 'bin', 'npm', 'plain').parent}:/usr/bin:/bin")
    monkeypatch.setattr(host_programs, "_folders", None)
    monkeypatch.setattr(host_programs, "side", lambda: "")
    assert (await armed.ask("npm"))["stdout"].strip() == "plain"


# ── the other doors ──────────────────────────────────────────────────────────


@posix
async def test_a_local_mcp_server_is_refused_with_a_reason_that_the_owner_reads(wsl):
    wsl.on("wsl", wsl.windows)
    server = MCPServer("files", command="npm exec files")
    assert await server.connect() is False
    assert server.last_error == host_programs.WINDOWS_PROGRAM
    assert explain(server.last_error)["fix"] == "Install the program in this Linux, then connect again."


@pytest.mark.parametrize("reason", host_programs.REASONS)
def test_every_refusal_has_words_for_an_mcp_server(reason):
    words = explain(reason)
    assert words["class"] == "configuration" and words["message"] and words["fix"]


@posix
def test_programs_started_outside_the_event_loop_are_looked_up_too(armed):
    program(armed.folder / "node", "npm.cmd", "npm says")
    armed.on("windows", armed.folder / "node", "/usr/bin", "/bin")
    assert child_network.run("test", ["npm", "x"], capture_output=True, text=True).stdout.strip() == "npm says x"
    child, _network = child_network.popen("test", ["npm", "y"], stdout=subprocess.PIPE)
    assert child.communicate()[0].decode().strip() == "npm says y"
    child = child_network.popen_own("test", ["npm", "z"], stdout=subprocess.PIPE)
    assert child.communicate()[0].decode().strip() == "npm says z"
    with pytest.raises(FileNotFoundError):
        child_network.popen_own("test", ["assoc"])


@posix
def test_what_a_feature_needs_by_name_is_never_the_program_of_windows(wsl, tmp_path):
    from agents.core.codeintel.lsp.install import toolchain
    from agents.core.codeintel.lsp.manager import LspManager
    from agents.core.codeintel.lsp.registry import spec
    from agents.core.outside_agents import OutsideRefused, _checked_command

    program(wsl.windows, "pyright-langserver"), program(wsl.windows, "pyright-langserver.cmd")
    program(wsl.windows, "node", windows=True)                  # a server from npm needs Node, not npm (H055)
    wsl.on("wsl", wsl.windows)
    assert toolchain("npm") is None
    manager = LspManager(tools=tmp_path / "tools", search_path=str(wsl.windows))
    assert manager.locate(spec("pyright")) == (None, None)
    with pytest.raises(OutsideRefused, match="no program npm"):
        _checked_command(["npm", "exec", "agent"])
    ours, node = program(wsl.linux, "npm"), program(wsl.linux, "node")
    wsl.on("wsl", wsl.windows, wsl.linux)
    assert _checked_command(["npm"])[0] == str(ours)
    assert toolchain("npm") == str(node)
    wsl.on("", wsl.windows)                                     # on Linux itself a folder is a folder
    assert toolchain("npm") == str(wsl.windows / "node")


# ── paths ────────────────────────────────────────────────────────────────────


@pytest.fixture
def pasted(wsl, monkeypatch):
    """The file tools of a hub under WSL, whose folder is on the drive of Windows."""
    monkeypatch.setattr(wsl_paths, "running_under_wsl", lambda: True)
    monkeypatch.setenv("WSL_DISTRO_NAME", "Ubuntu")
    (wsl.drive / "dev").mkdir()
    monkeypatch.setenv("JARVIS_FILE_ROOTS", "C:\\dev")
    return wsl


@posix
async def test_a_path_copied_from_windows_reaches_its_file_under_wsl(pasted, tmp_path):
    (pasted.drive / "dev" / "notes.txt").write_text("hello\n", encoding="utf-8")
    tools = FileTools(FileScope.from_env(), snapshots=SnapshotStore(tmp_path / "kept"))
    read = await tools.read_file({"path": "C:\\dev\\notes.txt"})
    assert read["ok"] and "hello" in str(read), read
    card = tools.preflight("file_write")({"path": "C:\\dev\\SOUL.md", "content": "x"})
    assert card["path"] == str(pasted.drive / "dev" / "SOUL.md")               # what the owner is shown is what is written
    assert tools.classify_mutation({"path": "C:\\dev\\SOUL.md", "content": "x"})["class"]
    written = await tools.write_file({"path": "C:\\dev\\new.txt", "content": "x"}, approved=True)
    assert written["ok"] and (pasted.drive / "dev" / "new.txt").read_text(encoding="utf-8") == "x"
    assert sorted(path.name for path in (pasted.drive / "dev").iterdir()) == ["new.txt", "notes.txt"]


@posix
@pytest.mark.parametrize("path,reason", [("C:\\Windows\\win.ini", "outside_scope"), ("C:\\dev\\..\\x", "outside_scope"),
                                         ("\\\\wsl$\\Debian\\home\\me\\x", "other_wsl_distro"), ("C:\\dev\\.env", "secret_path")])
async def test_a_translated_path_is_confined_like_any_other(pasted, tmp_path, path, reason):
    tools = FileTools(FileScope.from_env(), snapshots=SnapshotStore(tmp_path / "kept"))
    assert await tools.read_file({"path": path}) == {"ok": False, "reason": reason}


@posix
async def test_a_command_runs_in_a_folder_named_the_way_of_windows(pasted, monkeypatch):
    pasted.on("wsl", "/usr/bin", "/bin")
    transport = LocalHostTransport(["C:\\dev"])
    done = await transport.run(["pwd"], cwd="C:\\dev")
    assert done["stdout"].strip() == str(pasted.drive / "dev")
    assert (await transport.run(["pwd"], cwd="C:\\"))["reason"] == "cwd_outside_roots"


@posix
def test_everything_that_reads_the_folders_of_the_terminal_reads_them_the_way_of_windows(pasted, monkeypatch):
    from agents.core.autonomy.jobs_workdir import validate_workdir
    from agents.core.environments.local_transport import default_roots
    from agents.core.execution_guidance_context import _local_roots

    monkeypatch.setenv("JARVIS_TERMINAL_LOCAL_ROOTS", "C:\\dev")
    here = str(pasted.drive / "dev")
    assert default_roots() == [here] and _local_roots() == (here,)
    assert validate_workdir(here) == here                                        # a job, and a goal's check, run there


@posix
def test_a_hub_starts_with_folders_written_the_way_of_windows_only_under_wsl(pasted, monkeypatch):
    from agents.core.boot_guards import _folders_problem

    assert _folders_problem("C:\\dev,/home/me") is None
    assert "entry 2" in _folders_problem("C:\\dev,\\\\wsl$\\Debian\\home")
    monkeypatch.setattr(wsl_paths, "running_under_wsl", lambda: False)
    assert "entry 1" in _folders_problem("C:\\dev,/home/me")


@posix
def test_company_data_stays_closed_when_its_folder_is_written_the_way_of_windows(pasted, monkeypatch):
    from agents.core.workspace import config

    company = pasted.drive / "data" / config.DATA_DIRNAME
    company.mkdir(parents=True)
    monkeypatch.setattr(config, "data_path", lambda *parts: pasted.drive.joinpath("data", *parts))
    spelled = f"C:\\data\\{config.DATA_DIRNAME}"
    assert config.hub_roots_without_workspace("JARVIS_FILE_ROOTS", [spelled, "C:\\dev"]) == ["C:\\dev"]


@pytest.mark.parametrize("raw,wsl_side,windows_side", [
    ("C:\\src\\app", "/mnt/c/src/app", "C:\\src\\app"), ("/mnt/d/src", "/mnt/d/src", "D:\\src"), ("/mnt/d", "/mnt/d", "D:\\"),
    ("/mnt/data/x", "/mnt/data/x", "/mnt/data/x"), ("c:notes", "c:notes", "c:notes"), ("notes.txt", "notes.txt", "notes.txt")])
def test_both_sides_read_both_spellings(monkeypatch, raw, wsl_side, windows_side):
    monkeypatch.setattr(wsl_paths, "drives", dict)
    assert wsl_paths.local_spelling(raw, wsl=True) == wsl_side
    assert wsl_paths.local_spelling(raw, wsl=False, windows=True) == windows_side
    assert wsl_paths.local_spelling(raw, wsl=False, windows=False) == raw


def test_a_drive_mounted_elsewhere_is_found_there_and_a_mounted_folder_is_no_drive(tmp_path):
    table = Path(mounts(tmp_path, tmp_path / "c drive".replace(" ", "\\040")))
    table.write_text(table.read_text(encoding="utf-8") + "D:\\134work /work 9p rw,aname=drvfs;path=D:\\work;uid=0 0 0\n"
                     "tmpfs /run tmpfs rw 0 0\nE: /mnt/e drvfs rw 0 0\nshort\n", encoding="utf-8")
    assert wsl_paths.drives(str(table)) == {"c": str(tmp_path / "c drive"), "e": "/mnt/e"}
    assert wsl_paths.on_windows_drive("/work/x", str(table)) and not wsl_paths.on_windows_drive("/workshop", str(table))
    assert wsl_paths.drives(str(tmp_path / "gone")) == {}


# ── windows, certificates, fonts, sleep ──────────────────────────────────────


def test_a_hub_without_a_window_opens_none_for_the_programs_it_starts():
    class Popen:                                     # as subprocess.Popen: asyncio's own inherits from it
        def __init__(self, args, creationflags=0, **more):
            self.flags = creationflags

    class Asyncio(Popen):
        def __init__(self, args, **more):
            super().__init__(args, **more)

    assert host_programs.hide_child_windows(Popen, visible=True) is False and Popen(["x"]).flags == 0
    assert host_programs.hide_child_windows(Popen, visible=False) is True
    assert host_programs.hide_child_windows(Popen, visible=False) is False                  # once is enough
    hidden, group, console, detached = 0x08000000, 0x200, 0x10, 0x8
    assert Popen(["x"]).flags == Asyncio(["x"]).flags == hidden
    assert Popen(["x"], creationflags=group).flags == hidden | group
    assert Popen(["x"], creationflags=console).flags == console                             # asked for a window of its own
    assert Popen(["x"], creationflags=detached).flags == detached


@pytest.mark.parametrize("window", [True, False])
def test_the_hub_that_follows_a_restart_has_a_window_only_when_this_one_does(monkeypatch, window):
    import serve

    started = {}
    monkeypatch.setattr(host_programs, "has_window", lambda: window)
    monkeypatch.setattr(subprocess, "Popen", lambda argv, **more: started.update(more))
    serve._spawn_successor()
    assert bool(started["creationflags"] & 0x10) is window and bool(started["creationflags"] & 0x08000000) is not window


def test_a_starting_hub_hides_the_windows_of_its_programs_first(monkeypatch):
    import serve
    from agents.core import env_provenance

    order = []
    monkeypatch.setattr(host_programs, "hide_child_windows", lambda: order.append("hidden"))

    def stop():
        order.append("settings")
        raise SystemExit(0)

    monkeypatch.setattr(env_provenance, "load_hub_env", stop)
    with pytest.raises(SystemExit):
        serve.main()
    assert order == ["hidden", "settings"]


def test_on_windows_a_certificate_that_windows_trusts_is_trusted_without_being_named(monkeypatch, tmp_path):
    from tests.test_h504_tls_trust import CA_VARIABLES, _make_ca, _subjects

    for name in CA_VARIABLES:
        monkeypatch.delenv(name, raising=False)
    company, _key, _cert = _make_ca(tmp_path, "company-proxy-root")
    plain = ssl.create_default_context

    def windows(*args, **more):                      # Python reads the store of Windows into a default context
        context = plain(*args, **more)
        if not args and not more.get("cafile"):
            context.load_verify_locations(cafile=str(company))
        return context

    monkeypatch.setattr(ssl, "create_default_context", windows)
    monkeypatch.setattr(tls_trust, "SYSTEM_STORE", False)
    assert "company-proxy-root" not in _subjects(tls_trust.verify_for("openai", "https://api.example.com"))
    monkeypatch.setattr(tls_trust, "SYSTEM_STORE", True)
    context = tls_trust.verify_for("openai", "https://api.example.com")
    assert "company-proxy-root" in _subjects(context) and len(context.get_ca_certs()) > 100
    assert context.verify_mode == ssl.CERT_REQUIRED and context.check_hostname
    assert tls_trust.owners_file() is None                                 # nobody named one: programs keep their own
    monkeypatch.setenv("JARVIS_CA_BUNDLE", str(tmp_path / "gone.pem"))
    assert "company-proxy-root" in _subjects(tls_trust.trust_context()) and tls_trust.owners_file() is None


@posix
def test_the_browser_under_wsl_draws_with_the_fonts_of_windows_and_gets_no_key(monkeypatch, tmp_path):
    from tests import test_browser_transport as world

    drive = tmp_path / "c"
    (drive / "Windows" / "Fonts").mkdir(parents=True)
    table = mounts(tmp_path, drive)
    real = wsl_paths._windows_mounts
    monkeypatch.setattr(wsl_paths, "_windows_mounts", lambda _table: real(table))
    monkeypatch.setattr(wsl_paths, "running_under_wsl", lambda: True)
    monkeypatch.setenv("DISPLAY", ":0")
    monkeypatch.setenv("OPENAI_API_KEY", "sk-not-for-the-browser")
    driver, manager, _transport = world._driver()
    seen = {}
    launch = manager.playwright.chromium.launch_persistent_context

    async def launched(folder, **more):
        seen.update(more["env"], written=Path(more["env"]["FONTCONFIG_FILE"]).read_text(encoding="utf-8"))
        return await launch(folder, **more)

    manager.playwright.chromium.launch_persistent_context = launched

    async def go():
        await driver.navigate(url="https://example.com/start")
        await driver.close()

    asyncio.run(go())
    assert f"<dir>{drive}/Windows/Fonts</dir>" in seen["written"] and "/etc/fonts/fonts.conf" in seen["written"]
    assert seen["DISPLAY"] == ":0" and "OPENAI_API_KEY" not in seen


def test_under_wsl_nerva_does_not_say_that_it_keeps_windows_awake(monkeypatch):
    monkeypatch.setattr(wsl_paths, "running_under_wsl", lambda: True)
    assert power.backend_name("linux", lambda name: "/usr/bin/" + name) == ""
    monkeypatch.setattr(wsl_paths, "running_under_wsl", lambda: False)
    assert power.backend_name("linux", lambda name: "/usr/bin/" + name) == "systemd-inhibit"
