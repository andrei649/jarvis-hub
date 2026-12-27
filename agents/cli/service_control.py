"""``nerva service start | stop | restart | status | list``: the installed hub service (H016).

Three managers take the same verbs: a systemd user unit, a launchd agent and a task of the Windows
Task Scheduler (or the NSSM service of ``deploy/windows``, where that is installed). Asking a manager
and believing its answer is not enough: a unit can be ``active`` while the hub in it crashes every few
seconds. So each verb asks the manager and then looks at the hub itself
(``agents.core.hub_process``), and says what it saw.

``status`` is where a restart loop is explained. The hub keeps how each run ended and stops itself
after five crashes in a row (``agents.core.lifecycle_ledger``); this reads those records with what the
manager counted, names the causes and says what starts it again. When the hub cannot even begin to
keep a record (no interpreter, a folder that is gone) the manager's own count and exit status say so.
"""
from __future__ import annotations

import os
import re
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from agents.cli import service_install as si
from agents.cli import service_task
from agents.core import hub_process as hubs
from agents.core import lifecycle_ledger as ledger
from agents.core import service_status

Run = Callable[[list[str]], tuple[int, str]]
START_SECONDS, STOP_SECONDS = 180.0, 60.0
POLL_SECONDS = 0.2
#: A program that is started has begun its record, or ended, by then.
UNBEGUN_SECONDS = 8.0
#: ``sc.exe``: the caller may not control services without an elevated prompt.
ACCESS_DENIED = 5
_LAUNCHD_FIELD = re.compile(r"^\s*(state|runs|last exit code|last terminating signal)\s*=\s*(.+?)\s*$", re.MULTILINE)


@dataclass(frozen=True)
class Seen:
    """What a manager says of its service. None is "it did not say"."""

    installed: bool | None
    active: bool | None = None
    word: str = ""                  # the manager's own words for its state
    restarts: int | None = None
    last_exit: str = ""


@dataclass
class Service:
    """One hub service: its names, the data root it serves and what runs its manager."""

    kind: str
    names: si.Names
    root: Path                      # the checkout
    data: Path
    run: Run

    @property
    def name(self) -> str:
        return {"systemd": self.names.unit, "launchd": self.names.label}.get(self.kind, self.names.task)

    def says(self, action: str) -> str:
        """The command a person types for it."""
        return si.typed(self.names.profile, action)

    @property
    def manager(self) -> str:
        """As the hub names what runs it."""
        return self.kind if self.kind != "windows" else "nssm" if self.nssm() else "task-scheduler"

    @property
    def path(self) -> Path | None:
        return None if self.kind == "windows" else si.target(self.kind, self.names)

    @property
    def log(self) -> str:
        if self.kind == "systemd":
            return f"journalctl --user -u {self.names.unit.removesuffix('.service')} -n 100"
        return str(self.data / "logs" / si.SERVICE_LOGS[self.kind])

    # ── what the manager says ────────────────────────────────────────────────

    def seen(self) -> Seen:
        return {"systemd": self._systemd, "launchd": self._launchd, "windows": self._windows}[self.kind]()

    def _systemctl(self, *words: str) -> list[str]:
        binary = service_status.systemctl_path()
        if binary is None:
            raise si.ServiceError("systemctl was not found in a system folder")
        return [binary, "--user", *words]

    def _systemd(self) -> Seen:
        installed = os.path.lexists(self.path)
        if not installed:
            return Seen(False)
        _, said = self.run(self._systemctl("show", self.names.unit, "-p",
                                           "ActiveState,SubState,NRestarts,ExecMainStatus,Result"))
        found = dict(line.split("=", 1) for line in said.splitlines() if "=" in line)
        state = found.get("ActiveState", "")
        count, status, why = (found.get(key, "") for key in ("NRestarts", "ExecMainStatus", "Result"))
        ended = {"": "", "success": "", "signal": f"killed by signal {status}",
                 "exit-code": f"exit status {status}" + (" (the program could not be started)" if status == "203" else ""),
                 }.get(why, f"ended by {why.replace('-', ' ')}")     # a watchdog, timeout, oom-kill or core-dump
        return Seen(True, service_status.systemd_state(state), " / ".join(filter(None, (state, found.get("SubState")))),
                    int(count) if count.isdigit() else None, ended)

    def _domain(self) -> str:
        return f"gui/{os.getuid()}" if hasattr(os, "getuid") else "gui/0"

    def _launchd(self) -> Seen:
        if not os.path.lexists(self.path):
            return Seen(False)
        code, said = self.run([si.LAUNCHCTL, "print", f"{self._domain()}/{self.names.label}"])
        if code:
            return Seen(True, False, "not loaded")
        found = dict(reversed(_LAUNCHD_FIELD.findall(said)))   # the first of each is the job's own
        runs, ended, by = (found.get(key, "") for key in ("runs", "last exit code", "last terminating signal"))
        return Seen(True, found.get("state") == "running", found.get("state", ""),
                    max(0, int(runs) - 1) if runs.isdigit() else None,
                    f"exit status {ended}" if ended.isdigit() and ended != "0" else f"killed by {si.short(by)}" if by else "")

    def nssm(self) -> str | None:
        """The NSSM service of the default hub, when that is how it is installed."""
        return None if self.names.profile else next(iter(si.windows_names()), None)

    def _sc(self, verb: str, name: str) -> list[str]:
        binary = service_status.sc_path()
        if binary is None:
            raise si.ServiceError("sc.exe was not found in the system folder")
        return [binary, verb, name]

    def _windows(self) -> Seen:
        name = self.nssm()
        if name:
            _, said = self.run(self._sc("query", name))
            active = service_status.windows_state(said)
            return Seen(True, active, {True: "running", False: "stopped"}.get(active, ""))
        if service_task.owner(self.names.task, self.root, self.run) is None:
            return Seen(False)
        result = service_task.last_result(self.names.task, self.run)
        if result == service_task.TASK_RUNNING:
            return Seen(True, True, "running")
        return Seen(True, None if result is None else False, "" if result is None else "not running",
                    last_exit="" if result in (None, 0, service_task.NEVER_RUN, service_task.ENDED) else f"exit status {result}")

    # ── what it is asked ─────────────────────────────────────────────────────

    def begin(self) -> list[tuple[list[str], bool]]:
        """The commands that start it, each with whether it may fail."""
        if self.kind == "systemd":
            # Enabled too: a service that is started here also starts at the next login, as the other two do.
            return [(self._systemctl("daemon-reload"), True), (self._systemctl("enable", self.names.unit), True),
                    (self._systemctl("reset-failed", self.names.unit), True),
                    (self._systemctl("start", "--no-block", self.names.unit), False)]
        if self.kind == "launchd":
            if self.seen().word == "not loaded":
                return [([si.LAUNCHCTL, "bootstrap", self._domain(), str(self.path)], False)]
            return [([si.LAUNCHCTL, "kickstart", f"{self._domain()}/{self.names.label}"], False)]
        name = self.nssm()
        return [(self._sc("start", name) if name else service_task.command(self.names.task, "start"), False)]

    def end(self) -> list[tuple[list[str], bool]]:
        if self.kind == "systemd":
            return [(self._systemctl("stop", self.names.unit), False)]
        if self.kind == "launchd":   # the file stays, so it is loaded again at the next login
            return [([si.LAUNCHCTL, "bootout", f"{self._domain()}/{self.names.label}"], True)]
        name = self.nssm()
        # The task's keeper ends with its hub; ending the task is for one that waits between two tries.
        return [(self._sc("stop", name), False)] if name else [(service_task.command(self.names.task, "end"), True)]

    def tell(self, commands: list[tuple[list[str], bool]]) -> None:
        for argv, may_fail in commands:
            code, said = self.run(argv)
            if code and not may_fail:
                elevated = " Run this again from an elevated prompt." if self.kind == "windows" and code == ACCESS_DENIED else ""
                raise si.ServiceError(f"{' '.join(argv)} failed: {si.short(said) or f'exit {code}'}.{elevated}")


# ── the verbs ─────────────────────────────────────────────────────────────────


def _require_installed(service: Service) -> None:
    if service.seen().installed:
        return
    if service.kind == "systemd" and not service.names.profile:
        for unit in service_status.installed_units()[0]:
            if unit.scope == "system":
                raise si.ServiceError(f"the hub is a system service here ({unit.path}), which root controls: "
                                      f"sudo systemctl start|stop|restart|status {unit.name.removesuffix('.service')}")
    port = " --port PORT" if service.names.profile else ""
    raise si.ServiceError(f"{service.name} is not installed; {service.says(f'service install{port} --now')} installs and starts it")


def _outside(service: Service, hub: hubs.Hub) -> bool:
    """Whether the hub on this data folder was started another way, not by a manager."""
    return hub.running and hub.run is not None and not hub.manager


def _nothing_begins(service: Service) -> bool:
    """Whether no hub is to come: the manager is done, or systemd starts a program that cannot begin over and over."""
    seen = service.seen()
    return seen.active is False or (service.kind == "systemd" and bool(seen.last_exit)
                                    and (seen.restarts or 0) >= UNRECORDED_RESTARTS)


def _how_it_goes(service: Service, over: set[str], seconds: float, say) -> int:
    """Watch the start until the hub is ready, or a run of it has ended. *over* holds the runs that had ended before."""
    began = time.monotonic()
    while True:
        hub = hubs.look(service.data)
        if hub.state == hubs.READY:
            say(f"{service.name} runs: the hub is ready at {hub.url} (pid {hub.pid})")
            return si.EXIT_OK
        ended = next((run for run in hubs.runs(service.data) if run["id"] not in over
                      and run.get("ended") and run["ended"]["kind"] != ledger.RESTART), None)
        if ended is not None:
            final = ended["ended"]["kind"] in (ledger.HELD, ledger.REFUSED, ledger.STOPPED, ledger.SIGNAL)
            say(f"{service.name} was started and the hub did not come up. It {ledger.describe(ended)}")
            say(("it is not tried again by itself" if final else "it is tried again by itself")
                + f"; {service.says('service status')} says how that goes. Its output: {service.log}")
            return si.EXIT_FAILED
        waited = time.monotonic() - began
        # No run at all, and its manager is not trying: nothing is to come.
        given_up = waited >= UNBEGUN_SECONDS and not hub.running and _nothing_begins(service)
        if given_up or waited >= seconds:
            seen = service.seen()
            say(f"{service.name} was started and the hub is not ready after {waited:.0f} s: "
                + (f"it is {hub.state.replace('_', ' ')}. {hub.detail}" if hub.running else
                   f"none has begun. Its manager says: {', '.join(filter(None, (seen.word, seen.last_exit))) or 'nothing'}"))
            say(f"its output: {service.log}")
            return si.EXIT_FAILED
        time.sleep(POLL_SECONDS)


def start(service: Service, say, *, seconds: float = START_SECONDS) -> int:
    _require_installed(service)
    hub = hubs.look(service.data)
    if _outside(service, hub):
        raise si.ServiceError(f"a hub that was not started by the service runs on this data folder already (pid {hub.pid}). "
                              f"End it first with {service.says('hub stop')}")
    if hub.state == hubs.READY:
        say(f"{service.name} runs already: the hub is ready at {hub.url} (pid {hub.pid})")
        return si.EXIT_OK
    over = {run["id"] for run in hubs.runs(service.data) if run.get("ended")}
    service.tell(service.begin())
    return _how_it_goes(service, over, seconds, say)


def stop(service: Service, say, *, seconds: float = STOP_SECONDS, unless_outside: bool = False) -> int:
    """*unless_outside*: the service goes away, so a hub that is not its own is left as it is."""
    _require_installed(service)
    hub = hubs.look(service.data)
    if _outside(service, hub):
        if unless_outside:
            return si.EXIT_OK
        raise si.ServiceError(f"the hub on this data folder (pid {hub.pid}) was not started by the service. "
                              f"{service.says('hub stop')} ends it")
    until = time.monotonic() + seconds
    if service.kind == "windows" and service.nssm() is None and hub.run is not None and hub.running:
        hubs.ask_to_stop(service.data, hub)      # to end the task is to kill the hub: it is asked first
        while hubs.look(service.data).running and time.monotonic() < until:
            time.sleep(POLL_SECONDS)
    service.tell(service.end())
    while True:
        hub = hubs.look(service.data)
        if not hub.running and service.seen().active is not True:
            again = "when Windows starts" if service.manager == "nssm" else "at the next login"
            say(f"{service.name} is stopped" + (f": {hub.detail}" if hub.run else "") + f". It starts again {again}, "
                f"or with {service.says('service start')}; {service.says('service uninstall')} removes it")
            return si.EXIT_OK
        if time.monotonic() >= until:
            raise si.ServiceError(f"{service.name} was told to stop and has not after {seconds:g} s: the hub is "
                                  f"{hub.state.replace('_', ' ')} (pid {hub.pid}), its manager says {service.seen().word or 'nothing'}")
        time.sleep(POLL_SECONDS)


def restart(service: Service, say, *, seconds: float = START_SECONDS) -> int:
    code = stop(service, lambda _line: None)
    return code or start(service, say, seconds=seconds)


#: What a loop is, and what ends it.
_LOOPS = {
    "stopped": ("RESTART LOOP, stopped: {count} starts in a row ended abnormally, so it is not tried again",
                "fix the cause, then {start}: that start is let through"),
    "crashing": ("RESTART LOOP: {count} starts in a row ended abnormally, and it is tried again",
                 "fix the cause, or {stop} until you can. After five it stops by itself"),
    "waiting": ("WAITS: something else holds what it needs, and it is tried again every few seconds ({count} so far)",
                "free it, or give the hub another port. It then comes up by itself"),
}
#: The hub counts its crashes itself, so one that never begins is not stopped after five.
_UNRECORDED = "fix the cause, or {stop} until you can: it does not stop by itself"
#: Restarts a manager counts with no run on record: the hub never got as far as keeping one.
UNRECORDED_RESTARTS = 2


def report(service: Service) -> dict:
    """The service, its hub and why it keeps ending, for a program."""
    seen, hub, runs = service.seen(), hubs.look(service.data), hubs.runs(service.data)
    loop, advice = {**ledger.loop(runs), "advice": ""}, ""
    idle = seen.active is False and (service.kind != "launchd" or seen.word == "not loaded")   # launchd waits between two tries
    if idle and loop["state"] in ("crashing", "waiting"):        # it was stopped: nothing is tried again
        loop.update(state="none", count=0, endings=[])
    refused = bool(runs) and (runs[0].get("ended") or {}).get("kind") == ledger.REFUSED
    if loop["state"] == "none" and (seen.restarts or 0) >= UNRECORDED_RESTARTS and seen.last_exit \
            and not hub.running and not refused:
        gave_up = service.kind == "systemd" and not seen.active      # its own limit, five starts in ten seconds
        loop.update(state="stopped" if gave_up else "crashing", count=seen.restarts,
                    endings=[f"it ends before it can say why, with {seen.last_exit}"])
        advice = "" if gave_up else _UNRECORDED
    if loop["state"] != "none":
        loop["advice"] = (advice or _LOOPS[loop["state"]][1]).format(start=service.says("service start"), stop=service.says("service stop"))
    return {"service": service.name, "manager": service.manager, "profile": service.names.profile or "default",
            "installed": seen.installed, "active": seen.active, "manager_says": seen.word, "restarts": seen.restarts,
            "last_exit": seen.last_exit, "file": str(service.path) if service.path else None, "log": service.log,
            "hub": hub.public(), "outside_the_service": _outside(service, hub), "loop": loop,
            "last_runs": [ledger.describe(run) for run in runs[:6]]}


def status(service: Service, say, dump=None) -> int:
    """0 when the hub of the service is ready, 3 when it is not installed or was stopped, 1 otherwise."""
    found = report(service)
    loop, hub = found["loop"], found["hub"]
    fine = found["installed"] and hub["state"] == hubs.READY and not found["outside_the_service"] and loop["state"] == "none"
    idle = not found["installed"] or (hub["state"] == hubs.NOT_RUNNING and loop["state"] == "none"
                                       and found["active"] is not True and not found["last_exit"])
    code = si.EXIT_OK if fine else 3 if idle else si.EXIT_FAILED
    if dump is not None:
        dump(found)
        return code
    if not found["installed"]:
        say(f"{service.name} is not installed")
        for line in si.elsewhere(service.kind) if not service.names.profile else []:
            say(line)
    else:
        words = ", ".join(filter(None, (found["manager_says"] or "its manager does not say", found["last_exit"])))
        say(f"{service.name}: {words}" + (f", started again {found['restarts']} times" if found["restarts"] else ""))
        if found["file"]:
            say(f"  file:  {found['file']}")
    if loop["state"] != "none":
        say("  " + _LOOPS[loop["state"]][0].format(count=loop["count"]))
        for line in loop["endings"]:
            say(f"    - {line}")
        say(f"  to do: {loop['advice']}")
    say(f"  hub:   {hub['state'].replace('_', ' ')}" + (f" at {hub['url']}" if hub["url"] else "")
        + (f" (pid {hub['pid']})" if hub["pid"] else "")
        + (", started another way, not by this service" if found["outside_the_service"] else ""))
    if found["installed"]:
        say(f"  log:   {found['log']}")
    if loop["state"] == "none" and found["last_runs"]:
        say("  last runs, newest first:")
        for line in found["last_runs"]:
            say(f"    {line}")
    return code


def services(kind: str, root: Path, environ, run: Run) -> list[Service]:
    """The default profile's service, then one for each named profile."""
    from agents.core.local_profiles import list_profiles

    rows = {row["name"]: Path(row["data_root"]) for row in list_profiles(environ)["profiles"]}
    unit = ""
    if kind == "systemd":
        unit = next((name for name in si.UNIT_NAMES if os.path.lexists(si.target(kind, si.names_for(unit=name)))), "")
    return [Service(kind, si.names_for("" if name == "default" else name, unit), root, rows[name], run)
            for name in sorted(rows, key=lambda name: (name != "default", name))]


def _list(ns, ctx, found: list[Service]) -> int:
    reports = [report(service) for service in found]
    if ns.json:
        ctx.dump(reports)
        return si.EXIT_OK
    for one in reports:
        hub = one["hub"]
        state = "not installed" if not one["installed"] else one["manager_says"] or "installed"
        loop = f"; RESTART LOOP ({one['loop']['state']})" if one["loop"]["state"] in ("stopped", "crashing") else ""
        ctx.say(f"{one['profile']:<20} {one['service']:<32} {state}{loop}; hub {hub['state'].replace('_', ' ')}"
                + (f" at {hub['url']}" if hub["url"] else ""))
    return si.EXIT_OK


def run(ns, ctx, *, kind: str, root: Path, runner: Run) -> int:
    from agents.core.paths import data_root, profile_name

    if ns.action == "list":
        return _list(ns, ctx, services(kind, root, ctx.environ, runner))
    profile = profile_name(ctx.environ) or ""
    unit = si.installed_unit(ns.name, profile) if kind == "systemd" else ""
    if kind != "systemd" and ns.name:
        raise si.ServiceError("--name chooses the Linux unit; elsewhere the service has one name")
    service = Service(kind, si.names_for(profile, unit), root, data_root(ctx.environ), runner)
    if kind == "windows" and (name := service.nssm()):
        service.data = nssm_data_root(name) or service.data
    if ns.action == "status":
        return status(service, ctx.say, ctx.dump if ns.json else None)
    return {"start": start, "stop": stop, "restart": restart}[ns.action](service, ctx.say)


def nssm_data_root(name: str) -> Path | None:
    """Where the hub of the NSSM service keeps its data: the JARVIS_HOME its installer gave it."""
    try:
        import winreg  # type: ignore[import-not-found]

        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, f"{service_status.WINDOWS_SERVICES_KEY}\\{name}\\Parameters") as key:
            words, _ = winreg.QueryValueEx(key, "AppEnvironmentExtra")
    except (ImportError, OSError, AttributeError):
        return None
    from agents.core.env_alias import canonical  # either spelling of the variable

    return next((Path(word.partition("=")[2]) for word in words if canonical(word.partition("=")[0]) == "JARVIS_HOME"), None)


__all__ = ["Seen", "Service", "report", "restart", "run", "services", "start", "status", "stop"]
