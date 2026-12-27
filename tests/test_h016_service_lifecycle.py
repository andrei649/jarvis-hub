"""H016: `nerva service` installs a named service and controls it on Linux, macOS and Windows, and says
why a hub in it keeps ending.

The three managers are stood in for by :class:`Manager`, which reads the file or the task the install
made and runs what it says: real processes of this checkout's launchers with a one-line application
(the stand-in of H042's tests). On a real systemd, launchd and Task Scheduler the same steps run in
``tests/test_h016_service_native.py`` (``.github/workflows/h016-service-native.yml``).
"""
from __future__ import annotations

import json
import os
import plistlib
import shlex
import signal
import subprocess  # nosec B404 - this interpreter
import sys
import threading
import time
from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace
from xml.etree import ElementTree

import pytest

from agents.cli import service_control, service_install, service_task
from agents.core import hub_process, service_status
from agents.core import lifecycle_ledger as ledger
from scripts import service_keeper
from tests.test_h042_hub_start_status_stop import Owner, _record

pytestmark = [
    pytest.mark.timeout(240),
    pytest.mark.skipif(os.name != "posix", reason="windows-lane os-posix-api: one computer stands in for three, with POSIX paths"),
]
REPO = Path(__file__).resolve().parents[1]
KINDS = {"systemd": "linux", "launchd": "darwin", "windows": "win32"}


class Manager:
    """systemd, launchd or the Task Scheduler, as far as these tests ask it anything."""

    def __init__(self, kind: str, home: Path) -> None:
        self.kind, self.home = kind, home
        self.asked: list[list[str]] = []
        self.tasks: dict[str, str] = {}
        self.loaded: set[str] = set()
        self.threads: dict[str, threading.Thread] = {}
        self.children: dict[str, subprocess.Popen] = {}
        self.status: dict[str, int] = {}
        self.restarts: dict[str, int] = {}
        self.wanted: set[str] = set()

    # what the installed file says to run
    def program(self, name: str) -> tuple[list[str], dict[str, str]]:
        env = {k: v for k, v in os.environ.items() if k not in service_install.LOCATION_VARS and k != "JARVIS_PORT"}
        if self.kind == "systemd":
            lines = (self.home / ".config/systemd/user" / name).read_text(encoding="utf-8").splitlines()
            env.update(shlex.split(line.partition("=")[2])[0].split("=", 1) for line in lines if line.startswith("Environment="))
            env["NOTIFY_SOCKET"] = str(self.home / "nobody")
            return shlex.split(next(line[10:] for line in lines if line.startswith("ExecStart="))), env
        plist = plistlib.loads((self.home / "Library/LaunchAgents" / f"{name}.plist").read_bytes())
        assert plist["Label"] == name
        return plist["ProgramArguments"], {**env, **plist["EnvironmentVariables"]}

    def _keep(self, name: str) -> None:
        if self.kind == "windows":
            action = ElementTree.fromstring(self.tasks[name]).find(".//{*}Arguments").text
            script, *arguments = shlex.split(action)
            assert Path(script) == Path(service_keeper.__file__)
            self.status[name] = service_status.TASK_RUNNING
            self.status[name] = service_keeper.main(arguments)
            return
        argv, env = self.program(name)
        while name in self.wanted:
            with open(self.home / "journal", "ab") as out:
                child = self.children[name] = subprocess.Popen(argv, env=env, stdout=out, stderr=out)  # nosec B603
                code = self.status[name] = child.wait()
            if code in (0, 78, -signal.SIGTERM) or name not in self.wanted:
                return
            self.restarts[name] = self.restarts.get(name, 0) + 1

    def _begin(self, name: str) -> None:
        if name not in self.threads or not self.threads[name].is_alive():
            self.wanted.add(name)
            self.threads[name] = threading.Thread(target=self._keep, args=(name,), daemon=True)
            self.threads[name].start()

    def _end(self, name: str) -> None:
        self.wanted.discard(name)
        if name in self.children and self.children[name].poll() is None:
            self.children[name].terminate()
        if name in self.threads:
            self.threads[name].join(30)

    def _runs(self, name: str) -> bool:
        return name in self.threads and self.threads[name].is_alive()

    def __call__(self, argv: list[str]) -> tuple[int, str]:
        self.asked.append(argv)
        return {"systemd": self._systemctl, "launchd": self._launchctl, "windows": self._schtasks}[self.kind](*argv[1:])

    def _systemctl(self, scope: str, verb: str, *words: str) -> tuple[int, str]:
        assert scope == "--user"
        name = next((word for word in words if word.endswith(".service")), "")
        if verb == "start" or (verb == "enable" and "--now" in words):
            self._begin(name)
        elif verb in ("stop", "disable"):
            self._end(name)
        elif verb == "show":
            word = "active" if self._runs(name) else "failed" if self.status.get(name, 0) > 0 else "inactive"
            return 0, (f"ActiveState={word}\nSubState=x\nNRestarts={self.restarts.get(name, 0)}\n"
                       f"ExecMainStatus={abs(self.status.get(name, 0))}\n"
                       f"Result={'success' if self.status.get(name, 0) in (0, -signal.SIGTERM) else 'exit-code'}\n")
        return 0, ""

    def _launchctl(self, verb: str, where: str, path: str = "") -> tuple[int, str]:
        name = Path(path).stem if path else where.rsplit("/", 1)[-1]
        if verb in ("bootstrap", "kickstart"):
            assert (name in self.loaded) is (verb == "kickstart")
            self.loaded.add(name)
            self._begin(name)
        elif name not in self.loaded:
            return 113, ""
        elif verb == "bootout":
            self._end(name)
            self.loaded.discard(name)
        else:
            return 0, (f"{where} = {{\n\tstate = {'running' if self._runs(name) else 'not running'}\n\truns = "
                       f"{self.restarts.get(name, 0) + 1}\n\tlast exit code = {self.status.get(name, '(never exited)')}\n}}\n")
        return 0, ""

    def _schtasks(self, verb: str, _tn: str, name: str, *words: str) -> tuple[int, str]:
        if verb == "/Create":
            self.tasks[name] = Path(words[1]).read_bytes().decode("utf-16").split("?>", 1)[1]
            return 0, "SUCCESS"
        if name not in self.tasks:
            return 1, ""
        if verb == "/Run":
            self._begin(name)
        elif verb == "/Delete":
            del self.tasks[name]
        elif verb == "/Query" and "/XML" in words:
            return 0, self.tasks[name]
        elif verb == "/Query":
            result = self.status.get(name, service_task.NEVER_RUN)
            return 0, f'"PC","\\{name}","N/A","Bereit","Nur interaktiv","27.12.2026 20:00:00","{result}","PC\\me","pythonw"\n'
        return 0, ""


class Desk(Owner):
    """The owner of H042's tests, at a computer whose service manager is *kind*."""

    def __init__(self, folder: Path, monkeypatch, kind: str) -> None:
        super().__init__(folder, monkeypatch)
        self.kind, self.home = kind, folder / "home"
        self.home.mkdir()
        monkeypatch.setenv("HOME", str(self.home))
        self.manager = Manager(kind, self.home)
        monkeypatch.setattr(service_status, "systemctl_path", lambda **_: "/usr/bin/systemctl")
        found = "C:\\Windows\\System32\\schtasks.exe" if kind == "windows" else None
        for module in (service_status, service_task):
            monkeypatch.setattr(module, "schtasks_path", lambda *_a, **_k: found)
        self.services: set[str] = set()                      # the Windows Services registry
        monkeypatch.setitem(sys.modules, "winreg", SimpleNamespace(HKEY_LOCAL_MACHINE=0, OpenKey=self._open_key))
        monkeypatch.setattr(service_keeper, "PAUSE_SECONDS", 0.05)
        run = service_install.run
        monkeypatch.setattr(service_install, "run",
                            lambda ns, ctx: run(ns, ctx, platform=KINDS[kind], runner=self.manager))

    def _open_key(self, _root, path: str):
        if path.rsplit("\\", 1)[-1] not in self.services:
            raise FileNotFoundError(path)
        return nullcontext()

    def service(self, *argv: str, profile: str = "") -> tuple[int, str]:
        return self.types(*(["-p", profile] if profile else []), "service", *argv)

    def report(self, profile: str = "") -> tuple[int, dict]:
        code, said = self.service("status", "--json", profile=profile)
        return code, json.loads(said)


@pytest.fixture
def desk(tmp_path, monkeypatch, request):
    one = Desk(tmp_path, monkeypatch, getattr(request, "param", "systemd"))
    yield one
    one.manager.wanted.clear()
    one.leaves()
    for thread in one.manager.threads.values():
        thread.join(20)


each_system = pytest.mark.parametrize("desk", KINDS, indirect=True)


# ── install, start, look, stop, remove ────────────────────────────────────────


@each_system
def test_the_service_is_installed_started_checked_restarted_stopped_and_removed(desk):
    code, said = desk.service("start")
    assert code == 1 and "is not installed" in said and "nerva service install --now" in said
    assert desk.report()[0] == 3
    code, said = desk.service("install", "--port", str(desk.port))
    assert code == 0, said
    assert desk.report()[1]["installed"] is True and desk.report()[0] == 3       # installed, and not running

    code, said = desk.service("start")
    assert code == 0 and f"the hub is ready at http://127.0.0.1:{desk.port}" in said, said
    code, found = desk.report()
    assert (code, found["active"], found["hub"]["state"], found["loop"]["state"]) == (0, True, "ready", "none"), found
    assert found["hub"]["manager"] == found["manager"] == {"windows": "task-scheduler"}.get(desk.kind, desk.kind)
    assert not found["outside_the_service"]
    first = found["hub"]["pid"]
    assert "runs already" in desk.service("start")[1] and desk.report()[1]["hub"]["pid"] == first

    if desk.kind == "systemd":                                                   # it is a stop and a start, whose commands follow anyway
        code, said = desk.service("restart")
        assert code == 0 and desk.report()[1]["hub"]["pid"] != first, said
    code, said = desk.service("stop")
    assert code == 0 and "is stopped" in said, said
    assert desk.report()[0] == 3 and hub_process.look(desk.root).state == "not_running"
    assert "stopped" in ledger.history(base=desk.root / ledger.DIR_NAME)[0]["ended"]["detail"]     # it drained, not died
    assert desk.service("uninstall")[0] == 0
    assert desk.report()[1]["installed"] is False


@each_system
def test_a_named_profile_has_a_service_of_its_own_that_sees_nothing_of_this_shell(desk):
    assert desk.service("install", "--port", "8123", profile="work")[1].count("nerva profile create work") == 1
    assert desk.types("profile", "create", "work")[0] == 0
    code, said = desk.service("install", profile="work")
    assert code == 1 and "--port" in said
    assert desk.service("install", "--port", str(desk.port))[0] == 0
    code, said = desk.service("install", "--port", "8123", profile="work")
    assert code == 0, said

    rows = json.loads(desk.service("list", "--json")[1])
    names = {row["profile"]: row["service"] for row in rows}
    assert names == {"systemd": {"default": "jarvis-hub.service", "work": "jarvis-hub-work.service"},
                     "launchd": {"default": "ai.nerva.hub", "work": "ai.nerva.hub.work"},
                     "windows": {"default": "JarvisHub", "work": "JarvisHub-work"}}[desk.kind]
    assert all(row["installed"] for row in rows)
    assert all(name in desk.service("list")[1] for name in names.values())

    asked = len(desk.manager.asked)
    desk.monkeypatch.setattr(service_control, "_how_it_goes", lambda *_a: 0)
    desk.monkeypatch.setattr(desk.manager, "_begin", lambda name: desk.manager.wanted.add(name))
    assert desk.service("start", profile="work")[0] == 0
    assert desk.manager.wanted == {names["work"]}                                # the other one was not touched
    assert all(names["work"] in " ".join(argv) for argv in desk.manager.asked[asked:] if "daemon-reload" not in argv)
    assert desk.service("uninstall", profile="work")[0] == 0
    assert "`nerva -p work service install --port PORT --now`" in desk.service("start", profile="work")[1]
    assert {row["profile"]: row["installed"] for row in json.loads(desk.service("list", "--json")[1])} == {
        "default": True, "work": False}


def test_a_profile_is_started_with_its_own_settings_and_on_loopback(tmp_path, monkeypatch):
    """What the service of a profile runs: the marks of its manager reach the hub, the shell's keys do not."""
    from scripts import start_profile

    profile = tmp_path / "data-profiles" / "work"
    profile.mkdir(parents=True)
    class Became(Exception):
        """execve does not come back."""

    def execve(_file, _argv, env):
        raise Became(env)

    monkeypatch.setattr(start_profile.os, "execve", execve)
    monkeypatch.setattr(start_profile.os, "chdir", lambda _path: None)
    for name, value in {"NOTIFY_SOCKET": "/run/n", "NERVA_SERVICE_WRAPPER": "launchd", "TELEGRAM_BOT_TOKEN": "1:x",
                        "JARVIS_HOST": "0.0.0.0", "JARVIS_ADMIN_TOKEN": "x"}.items():
        monkeypatch.setenv(name, value)
    for switch, told in (["--service"], ("/run/n", "launchd")), ([], (None, None)):
        with pytest.raises(Became) as became:
            start_profile.main([str(profile), "--port", "8123", *switch])
        env = became.value.args[0]
        assert (env["JARVIS_HOST"], env["JARVIS_PORT"], env["JARVIS_PROFILE"]) == ("127.0.0.1", "8123", "work")
        assert not {"TELEGRAM_BOT_TOKEN", "JARVIS_ADMIN_TOKEN"} & set(env)
        assert (env.get("NOTIFY_SOCKET"), env.get("NERVA_SERVICE_WRAPPER")) == told


@pytest.mark.parametrize("wrapper,status", [("task-scheduler", 78), ("launchd", 0)])
def test_the_service_of_a_profile_that_is_gone_ends_and_is_not_tried_for_ever(tmp_path, monkeypatch, capsys, wrapper, status):
    from scripts import start_profile

    monkeypatch.setenv("NERVA_SERVICE_WRAPPER", wrapper)
    gone = str(tmp_path / "data-profiles" / "gone")
    assert start_profile.main([gone, "--port", "8123", "--service"]) == status
    assert "cannot start" in capsys.readouterr().err
    with pytest.raises(SystemExit):
        start_profile.main([gone, "--port", "8123"])


# ── a hub that keeps ending ───────────────────────────────────────────────────


@pytest.mark.parametrize("desk", ["windows"], indirect=True)
def test_a_hub_that_keeps_crashing_is_started_again_then_stopped_and_status_says_why(desk):
    """The keeper starts it again, the hub's own guard stops the sixth start, and one repaired start is let through."""
    shim = Path(os.environ["PYTHONPATH"]) / "sitecustomize.py"
    whole = shim.read_text(encoding="utf-8")
    shim.write_text(whole + '''
    class Broken:
        def find_spec(self, name, path=None, target=None):
            if name == "agents.web": raise RuntimeError("quotes a private value: hunter2")
    sys.meta_path.insert(0, Broken())
    sys.path.insert(0, os.getcwd())
    from agents.core import lifecycle_ledger
    lifecycle_ledger.CYCLE_WAITS_S = (0.0,)
''', encoding="utf-8")
    assert desk.service("install", "--port", str(desk.port))[0] == 0
    code, said = desk.service("start")
    assert code == 1 and "did not come up" in said and "RuntimeError" in said and "tried again by itself" in said
    desk.manager.threads["JarvisHub"].join(60)
    code, found = desk.report()
    assert (code, found["loop"]["state"], found["loop"]["count"]) == (1, "stopped", 5), found
    assert found["last_exit"] == "exit status 78" and found["active"] is False
    code, said = desk.service("status")
    assert code == 1 and "RESTART LOOP, stopped: 5 starts in a row" in said and said.count("RuntimeError at ") == 5
    assert "nerva service start" in said and "hunter2" not in said
    log = (desk.root / "logs" / "service.out.log").read_text(encoding="utf-8")
    assert log.count("the hub ended with status 1; it is started again") == 5
    assert "RESTART LOOP (stopped)" in desk.service("list")[1]

    shim.write_text(whole, encoding="utf-8")                                     # the owner repairs it
    code, said = desk.service("start")
    assert code == 0, said
    code, found = desk.report()
    assert (code, found["loop"]["state"]) == (0, "none")
    assert desk.service("stop")[0] == 0


def _runs(root: Path, *endings, manager="systemd") -> None:
    """Runs of one manager, oldest first, ten seconds apart; the last is the newest."""
    folder = root / ledger.DIR_NAME
    folder.mkdir(parents=True, exist_ok=True)
    began = time.time() - 10 * len(endings)
    for index, ending in enumerate(endings):
        kind, detail, *more = ending
        row = {"id": f"{index:032x}", "pid": 999_999, "boot_id": ledger._boot_id(), "proc_start": "1", "started_at": began + 10 * index,
               "served_at": None, "ready": False, "manager": manager, "held_s": 0, "oom_kills": None, "stopping": None,
               "ended": {"kind": kind, "detail": detail, "at": began + 10 * index + 1}, **(more[0] if more else {})}
        (folder / f"{row['id']}.json").write_text(json.dumps(row), encoding="utf-8")


CRASH = (ledger.EXCEPTION, "RuntimeError")
PORT = (ledger.BLOCKED, "its port was already in use", {"times": 7, "first_at": 1.0})


@each_system
@pytest.mark.parametrize("endings,state,count,said", [
    ([CRASH, CRASH, CRASH], "crashing", 3, "RESTART LOOP: 3 starts in a row"),
    ([CRASH] * 5 + [(ledger.HELD, "did not start")], "stopped", 5, "RESTART LOOP, stopped: 5 starts"),
    ([PORT], "waiting", 7, "WAITS: something else holds what it needs"),
    ([CRASH, (ledger.STOPPED, "stopped")], "none", 0, "last runs, newest first"),
    ([CRASH], "none", 0, "last runs, newest first"),
])
def test_status_names_the_loop_and_its_causes_from_the_hubs_own_record(desk, endings, state, count, said):
    assert desk.service("install", "--port", str(desk.port))[0] == 0
    manager = {"windows": "task-scheduler"}.get(desk.kind, desk.kind)
    _runs(desk.root, *endings, manager=manager)
    if state in ("crashing", "waiting"):
        assert desk.report()[1]["loop"]["state"] == "none"                       # stopped meanwhile: nothing is tried again
        name = service_control.Service(desk.kind, service_install.names_for(), REPO, desk.root, desk.manager).name
        desk.manager.loaded.add(name)
        desk.manager.status[name] = service_status.TASK_RUNNING if desk.kind == "windows" else 0
        desk.monkeypatch.setattr(desk.manager, "_runs", lambda _name: True)
    code, found = desk.report()
    assert (found["loop"]["state"], found["loop"]["count"]) == (state, count), found
    assert code == (3 if state == "none" else 1)
    text = desk.service("status")[1]
    assert said in text and endings[0][1] in text
    assert bool(found["loop"]["advice"]) is (state != "none")


@pytest.mark.parametrize("word,state", [("activating", "crashing"), ("failed", "stopped")])
def test_a_service_whose_program_cannot_be_started_is_a_loop_too(desk, word, state):
    """No run was ever recorded: only the manager knows."""
    assert desk.service("install", "--port", str(desk.port))[0] == 0
    desk.monkeypatch.setattr(desk.manager, "_systemctl", lambda *_words: (
        0, f"ActiveState={word}\nSubState=auto-restart\nNRestarts=41\nExecMainStatus=203\nResult=exit-code\n"))
    code, found = desk.report()
    assert (code, found["loop"]["state"], found["loop"]["count"]) == (1, state, 41)
    said = desk.service("status")[1]
    assert "exit status 203 (the program could not be started)" in said and "started again 41 times" in said
    assert ("it does not stop by itself" in said) is (state == "crashing") and "After five" not in said

    desk.monkeypatch.setattr(service_control, "UNBEGUN_SECONDS", 0.1)
    began = time.monotonic()
    code, said = desk.service("start")                                           # and a start does not wait for it to the end
    assert code == 1 and "none has begun" in said and "exit status 203" in said, said
    assert time.monotonic() - began < 20


@each_system
def test_a_start_that_leaves_no_hub_and_no_record_is_reported_without_a_long_wait(desk):
    """As when the profile of the service was deleted: its launcher ends before any hub begins."""
    assert desk.service("install", "--port", str(desk.port))[0] == 0
    desk.monkeypatch.setattr(service_control, "UNBEGUN_SECONDS", 0.1)
    desk.monkeypatch.setattr(desk.manager, "_begin", lambda name: desk.manager.status.update({name: 78}))
    began = time.monotonic()
    code, said = desk.service("start")
    assert code == 1 and "none has begun" in said and "exit status 78" in said, said
    assert time.monotonic() - began < 20


def test_a_crash_long_ago_or_by_hand_is_no_loop_of_the_service(desk):
    _runs(desk.root, CRASH, CRASH, CRASH, manager="")
    assert ledger.loop(ledger.history(base=desk.root / ledger.DIR_NAME))["state"] == "none"
    _runs(desk.root, CRASH, CRASH, CRASH)
    rows = ledger.history(base=desk.root / ledger.DIR_NAME)
    assert ledger.loop(rows)["state"] == "crashing"
    assert ledger.loop(rows, now=time.time() + 3600)["state"] == "none"


# ── what it leaves alone ──────────────────────────────────────────────────────


@each_system
def test_a_hub_somebody_started_by_hand_is_not_taken_for_the_service(desk):
    assert desk.service("install", "--port", str(desk.port))[0] == 0
    hub = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])  # nosec B603
    try:
        _record(desk, pid=hub.pid, proc_start=ledger._process_start(hub.pid), served_at=None)
        code, found = desk.report()
        assert code == 1 and found["outside_the_service"] and found["hub"]["pid"] == hub.pid
        assert "started another way, not by this service" in desk.service("status")[1]
        asked = len(desk.manager.asked)
        for verb in ("start", "stop", "restart"):
            code, said = desk.service(verb)
            assert code == 1 and "nerva hub stop" in said, said
        changing = {"start", "stop", "bootstrap", "bootout", "kickstart", "/Run", "/End"}
        assert not [argv for argv in desk.manager.asked[asked:] if changing & set(argv)]
        if desk.kind == "windows":                                               # to remove the task is not to end that hub
            assert desk.service("uninstall")[0] == 0
        assert hub.poll() is None and not list((desk.root / ledger.DIR_NAME).glob("*.stop"))
    finally:
        hub.kill()
        hub.wait(10)


@pytest.mark.parametrize("desk", ["windows"], indirect=True)
def test_a_task_of_somebody_else_is_neither_replaced_nor_removed(desk):
    desk.manager.tasks["JarvisHub"] = "<Task><Description>mine</Description></Task>"
    code, said = desk.service("install")
    assert code == 1 and "--force" in said
    code, said = desk.service("uninstall")
    assert code == 1 and "remove it yourself" in said
    assert desk.manager.tasks == {"JarvisHub": "<Task><Description>mine</Description></Task>"}
    assert desk.service("install", "--force")[0] == 0 and "nerva service install" in desk.manager.tasks["JarvisHub"]

    desk.services.add("JarvisHub")
    code, said = desk.service("install", "--force")
    assert code == 1 and "two hubs on one data folder" in said


@pytest.mark.parametrize("desk", ["windows"], indirect=True)
def test_the_task_starts_only_for_its_owner_and_never_with_more_rights(desk):
    odd = desk.root.parent / "R&D <x>"
    odd.mkdir()
    desk.monkeypatch.setenv("JARVIS_HOME", str(odd))
    assert desk.service("install", "--port", str(desk.port))[0] == 0
    task = ElementTree.fromstring(desk.manager.tasks["JarvisHub"])               # it is still XML
    text = {node.tag.partition("}")[2]: (node.text or "") for node in task.iter()}
    assert text["RunLevel"] == "LeastPrivilege" and text["LogonType"] == "InteractiveToken"
    assert text["ExecutionTimeLimit"] == "PT0S" and text["MultipleInstancesPolicy"] == "IgnoreNew"
    assert [node.text for node in task.iter() if node.tag.endswith("UserId")] == [service_task.current_user()] * 2
    assert f"JARVIS_HOME={odd}" in shlex.split(text["Arguments"]) and "JARVIS_HOST" not in text["Arguments"]
    with pytest.raises(SystemExit):
        service_keeper.main(["--log", str(odd / "l"), "--set", "JARVIS_HOST=0.0.0.0"])
    with pytest.raises(service_install.ServiceError, match="control character"):
        service_task.definition("python\n", Path("/x"), [], "me")


def test_nothing_the_install_writes_names_an_address(desk):
    """The bind is the hub's own guard's to decide, never the unit's."""
    desk.monkeypatch.setenv("JARVIS_HOST", "0.0.0.0")
    assert desk.service("install", "--port", str(desk.port))[0] == 0
    unit = (desk.home / ".config/systemd/user/jarvis-hub.service").read_text(encoding="utf-8")
    assert "HOST" not in unit and "0.0.0.0" not in unit and f'"JARVIS_PORT={desk.port}"' in unit


def test_the_command_that_would_stop_a_system_service_is_named(desk):
    unit = service_status.InstalledUnit("jarvis-hub.service", "system", "/etc/systemd/system/jarvis-hub.service", None)
    desk.monkeypatch.setattr(service_status, "installed_units", lambda **_: ([unit], []))
    code, said = desk.service("stop")
    assert code == 1 and "sudo systemctl start|stop|restart|status jarvis-hub" in said


def test_the_keeper_answers_each_ending_as_the_other_managers_do(tmp_path, monkeypatch):
    """0 and 78 end it, 75 starts at once, and anything else after the pause."""
    codes, pauses = iter([1, 75, 137, 78]), []

    class Child:
        def __init__(self, *_a, **_k): pass

        def wait(self): return next(codes)

    monkeypatch.setattr(service_keeper.subprocess, "Popen", Child)
    assert service_keeper.keep(["hub"], {}, tmp_path / "logs" / "l", sleep=pauses.append) == 78
    assert pauses == [service_keeper.PAUSE_SECONDS] * 2
    codes = iter([0])
    assert service_keeper.keep(["hub"], {}, tmp_path / "logs" / "l", sleep=pauses.append) == 0


def test_the_hub_leaves_its_restart_to_the_keeper(monkeypatch):
    import serve

    monkeypatch.setattr(serve, "_OS_NAME", "nt")
    assert serve._restart_path({"NERVA_SERVICE_WRAPPER": "task-scheduler"}) == "service"
    assert ledger.manager({"NERVA_SERVICE_WRAPPER": "task-scheduler"}, pid=5, ppid=4) == "task-scheduler"
    assert serve.RESTART_EXIT_CODE == service_keeper.AGAIN


@pytest.mark.parametrize("words, home", [
    (["JARVIS_PORT=8080", "JARVIS_HOME=/srv/data"], "/srv/data"),
    (["NERVA_HOME=/srv/a=b"], "/srv/a=b"),
    (["NERVA_USER_HOME=/other"], None),
])
def test_the_data_folder_of_an_nssm_service_is_read_under_either_spelling(monkeypatch, words, home):
    asked = []
    registry = SimpleNamespace(HKEY_LOCAL_MACHINE=0, OpenKey=lambda _root, path: nullcontext(asked.append(path)),
                               QueryValueEx=lambda _key, _name: (words, 7))
    monkeypatch.setitem(sys.modules, "winreg", registry)
    assert service_control.nssm_data_root("JarvisHub") == (Path(home) if home else None)
    assert asked[0].endswith("\\JarvisHub\\Parameters")
