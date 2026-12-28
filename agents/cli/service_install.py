"""H089, H016 — ``nerva service``: run the hub as a per-user service.

Hermes' gateway installs itself as a systemd user unit or a launchd agent from its CLI.
This is Nerva's equivalent, for the checkout ``nerva`` runs from. ``install``, ``uninstall`` and
``show`` are here; ``start``, ``stop``, ``restart``, ``status`` and ``list`` in ``service_control``:

* **Linux** — ``~/.config/systemd/user/jarvis-hub.service`` (the unit name ``nerva status``
  already looks for). ``Type=notify`` with the watchdog, as the system unit in
  ``deploy/systemd`` (``serve.py`` speaks sd_notify), ``Restart=on-failure`` and
  ``RestartPreventExitStatus=78``: a permanent configuration refusal is not respawned.
  A user unit stops at logout unless lingering is on (``loginctl enable-linger``); the
  install says so.
* **macOS** — ``~/Library/LaunchAgents/ai.nerva.hub.plist``: ``RunAtLoad``, ``KeepAlive``
  = ``{SuccessfulExit: false}`` (launchd has no "do not restart on 78", so the hub run by
  this agent leaves a permanent refusal with 0 — ``agents.core.boot_refusal``), logs in the
  data root's ``logs/`` folder.
* **Windows** — a task of the Task Scheduler, ``JarvisHub`` (``service_task``): it starts at your
  sign-in and needs no administrator. Where the NSSM service of ``deploy/windows`` is installed
  (it starts with the computer, and needs an elevated shell), ``install`` leaves it alone and
  ``uninstall`` says how to remove it.

H016 — a named profile (``nerva -p work service install --port 8081``) gets a service of its own:
``jarvis-hub-work.service``, ``ai.nerva.hub.work``, the task ``JarvisHub-work``. It runs
``scripts/start_profile.py``, so the hub sees that profile's ``.env`` and nothing of this shell or
of the user's session, and listens on loopback only.

RB-3 — the Linux unit has two known names, today's ``jarvis-hub.service`` (the default) and
``nerva.service`` (``--name nerva``). ``show`` and ``uninstall`` find either. ``install`` refuses
while a hub service exists under the other name, as a user or a system unit, ``--force`` or not:
the two would start two hubs on one data folder. The unit it writes also conflicts with the
other name, so systemd stops one when the other starts.

The command line in the file is this interpreter (``sys.executable``) and this checkout's
``serve.py`` — nothing is taken from a request or the environment. ``install`` refuses to
replace a file it did not write (``--force`` does), never writes through a link, writes
atomically, and with ``--now`` asks the manager to load it (``systemctl --user`` from a
fixed system folder, ``/bin/launchctl``; fixed argv, no shell). ``uninstall`` removes only
a file this command wrote. ``--dry-run`` prints the file and the commands and writes
nothing.
"""

from __future__ import annotations

import argparse
import contextlib
import os
import plistlib
import subprocess  # nosec B404 - fixed argv: systemctl/launchctl from fixed system folders, no shell
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path

from agents.cli.profiles import valid_port

UNIT_NAME = "jarvis-hub.service"
#: Every name the unit has or may get, ``service_status.SYSTEMD_UNITS`` (that module is
#: imported only when a verb needs it). ``--name`` takes them without ``.service``.
UNIT_NAMES = (UNIT_NAME, "nerva.service")
TWO_HUBS = "two hub services can start two hubs on one data folder"
USER_UNIT_DIR = "~/.config/systemd/user"
LAUNCHD_LABEL = "ai.nerva.hub"
LAUNCH_AGENTS_DIR = "~/Library/LaunchAgents"
LAUNCHCTL = "/bin/launchctl"
MARKER = "written by `nerva service install`"
COMMAND_TIMEOUT_S = 60
#: ``systemctl enable --now`` answers when the hub is ready, at the latest after TimeoutStartSec.
START_TIMEOUT_S = 320
MAX_ANSWER = 64 * 1024
#: The file under ``logs/`` with the hub's own output, where its manager keeps none.
SERVICE_LOGS = {"launchd": "service.err.log", "windows": "service.out.log"}
MAX_EXISTING_BYTES = 64 * 1024

EXIT_OK, EXIT_FAILED, EXIT_USAGE = 0, 1, 2


class ServiceError(Exception):
    """A refusal with the owner's next step in its text."""


def repo_root() -> Path:
    return Path(__file__).resolve().parents[2]


@dataclass(frozen=True)
class Names:
    """What the hub's service is called under each manager, for one *profile* ("" the default)."""

    profile: str
    unit: str
    label: str
    task: str


def names_for(profile: str = "", unit: str = "") -> Names:
    from agents.core.service_status import WINDOWS_TASK

    if not profile:
        return Names("", unit or UNIT_NAME, LAUNCHD_LABEL, WINDOWS_TASK)
    return Names(profile, f"{_stem(UNIT_NAME)}-{profile}.service", f"{LAUNCHD_LABEL}.{profile}", f"{WINDOWS_TASK}-{profile}")


def typed(profile: str, command: str) -> str:
    """*command* as a person types it for *profile*: without its name it would be about the default hub."""
    return f"`nerva {f'-p {profile} ' if profile else ''}{command}`"


def _systemd_quote(value: str, *, dollar: bool = True) -> str:
    """One ExecStart word: quoted, with systemd's specifier (``%``) and variable (``$``)
    characters escaped. A control character is refused. ``Environment=`` values pass
    ``dollar=False``: systemd performs no variable expansion there, so a doubled ``$``
    would reach the process as ``$$``."""
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in value):
        raise ServiceError("the interpreter or checkout path holds a control character; "
                           "move the checkout to a plain path")
    escaped = value.replace("\\", "\\\\").replace('"', '\\"').replace("%", "%%")
    if dollar:
        escaped = escaped.replace("$", "$$")
    return f'"{escaped}"'


def _systemd_path(value: str) -> str:
    """A path setting (``WorkingDirectory=``): taken whole, unquoted; only specifiers are
    expanded there, so ``%`` is escaped. It must be absolute."""
    _systemd_quote(value)   # the same control-character refusal
    if not value.startswith("/"):
        raise ServiceError(f"{value!r} is not an absolute path")
    return value.replace("%", "%%")


#: Review M6: the process-only variables that locate the hub. A service started without
#: them would open the default data root — another hub, with empty pairing, memory and
#: keys — so each one set when `install` runs is written into the unit / agent.
LOCATION_VARS = ("JARVIS_HOME", "JARVIS_USER_HOME", "JARVIS_MEMORY_DIR", "JARVIS_MANAGED_DIR")


def location_env(environ) -> dict[str, str]:
    """``{name as spelled: value}`` of :data:`LOCATION_VARS` set in *environ* (either
    spelling — the one the owner used is kept, so the unit never sets one twice)."""
    from agents.core.env_config import resolve_spellings

    found: dict[str, str] = {}
    for name in LOCATION_VARS:
        value, spelled = resolve_spellings(environ or {}, name)
        if isinstance(value, str) and value.strip():
            found[spelled or name] = value
    return found


def marker_line(root: Path) -> str:
    """The exact line that says this command wrote the file, for *this* checkout."""
    return f"Nerva hub — {MARKER} for {root}"


def _systemd_env(name: str, value: str) -> str:
    """One ``Environment=`` line: the whole assignment quoted, ``\\`` ``"`` escaped and
    specifiers (``%``) doubled; ``$`` is left alone (no variable expansion there)."""
    return f"Environment={_systemd_quote(f'{name}={value}', dollar=False)}"


def _stem(unit: str) -> str:
    return unit.removesuffix(".service")


def systemd_user_unit(python: str, root: Path, env: dict[str, str] | None = None, *,
                      unit: str = UNIT_NAME, words: list[str] | None = None, profile: str = "") -> str:
    words = [python, *(words or [str(root / "serve.py")])]
    _systemd_quote(str(root))   # a control character in the checkout path is refused first
    return "\n".join([
        f"# {marker_line(root)}",
        f"# Remove with `nerva {f'-p {profile} ' if profile else ''}service uninstall`. Logs: journalctl --user -u {_stem(unit)} -f",
        "[Unit]",
        f"Description=Nerva hub{f' of the profile {profile}' if profile else ''} (per-user service)",
        "After=network-online.target",
        "Wants=network-online.target",
        *([] if profile else ["# The same hub under its other name: never both at once, the last one started runs."]),
        *[f"{setting}={other}" for other in (() if profile else UNIT_NAMES) if other != unit for setting in ("Conflicts", "After")],
        "",
        "[Service]",
        "# serve.py tells systemd when it is ready and feeds the watchdog (H283).",
        "Type=notify",
        "NotifyAccess=main",
        "WatchdogSec=60",
        "TimeoutStartSec=300",
        f"WorkingDirectory={_systemd_path(str(root))}",
        "ExecStart=" + " ".join(_systemd_quote(word) for word in words),
        *[_systemd_env(name, value) for name, value in sorted((env or {}).items())],
        "Restart=on-failure",
        "RestartSec=5",
        "# 78: the configuration is refused and no restart can cure it (H089), or it crashed",
        "# five times in a row (H082).",
        "RestartPreventExitStatus=78",
        "KillSignal=SIGTERM",
        "TimeoutStopSec=20",
        "NoNewPrivileges=yes",
        "",
        "[Install]",
        "WantedBy=default.target",
        "",
    ])


def launchd_plist(python: str, root: Path, log_dir: Path, env: dict[str, str] | None = None, *,
                  label: str = LAUNCHD_LABEL, words: list[str] | None = None) -> bytes:
    payload = {
        "Label": label,
        "Comment": marker_line(root),
        "ProgramArguments": [python, *(words or [str(root / "serve.py")])],
        "WorkingDirectory": str(root),
        "RunAtLoad": True,
        "KeepAlive": {"SuccessfulExit": False},
        "ThrottleInterval": 10,
        "ExitTimeOut": 20,      # as TimeoutStopSec above; without it launchd takes a default that its manual does not promise
        "ProcessType": "Background",
        "EnvironmentVariables": {**dict(env or {}), "NERVA_SERVICE_WRAPPER": "launchd"},
        "StandardOutPath": str(log_dir / "service.out.log"),
        "StandardErrorPath": str(log_dir / "service.err.log"),
    }
    return plistlib.dumps(payload, sort_keys=False)


def _platform_kind(platform: str) -> str:
    if platform.startswith("linux"):
        return "systemd"
    if platform == "darwin":
        return "launchd"
    if platform == "win32":
        return "windows"
    return "unsupported"


def _target(kind: str, unit: str = UNIT_NAME) -> Path:
    if kind == "systemd":
        return Path(os.path.expanduser(USER_UNIT_DIR)) / unit
    return Path(os.path.expanduser(LAUNCH_AGENTS_DIR)) / f"{LAUNCHD_LABEL}.plist"


def target(kind: str, names: Names) -> Path:
    """The file of the service *names*."""
    return _target(kind, names.unit).with_name(names.unit if kind == "systemd" else f"{names.label}.plist")


def _read_existing(path: Path) -> bytes | None:
    """The file at *path*, or None when there is none. A link, a non-regular file or an
    oversized one is refused: this command neither follows nor replaces it."""
    if path.is_symlink():
        raise ServiceError(f"{path} is a link; remove it yourself first")
    if not path.exists():
        return None
    if not path.is_file():
        raise ServiceError(f"{path} is not a regular file; remove it yourself first")
    fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
    with os.fdopen(fd, "rb") as handle:
        data = handle.read(MAX_EXISTING_BYTES + 1)
    if len(data) > MAX_EXISTING_BYTES:
        raise ServiceError(f"{path} is larger than a service file; remove it yourself first")
    return data


def _ours(data: bytes, root: Path, kind: str) -> bool:
    """Whether this command wrote *data* for the checkout *root*: the exact marker line
    (systemd) or ``Comment`` (launchd), not a substring anywhere."""
    if kind == "launchd":
        try:
            return plistlib.loads(data).get("Comment") == marker_line(root)
        except Exception:
            return False
    try:
        lines = data.decode("utf-8").splitlines()
    except UnicodeDecodeError:
        return False
    return f"# {marker_line(root)}" in lines


def _write_atomic(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.parent.is_symlink():
        raise ServiceError(f"{path.parent} is a link; this command does not write through it")
    fd, tmp = tempfile.mkstemp(prefix=f".{path.name}.", dir=str(path.parent))
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(tmp, 0o644)
        os.replace(tmp, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise


def _unit_named(kind: str, name: str | None, profile: str = "") -> str | None:
    """The unit ``--name`` asks for; None when it was not given."""
    if name is None:
        return None
    if profile:
        raise ServiceError(f"--name is for the default profile; the service of {profile} has one name of its own")
    if kind != "systemd":
        raise ServiceError(f"--name chooses the Linux unit; the macOS agent is always {LAUNCHD_LABEL}")
    if f"{name}.service" not in UNIT_NAMES:
        raise ServiceError(f"{name!r} is not a name of the hub's service: "
                           + " or ".join(_stem(unit) for unit in UNIT_NAMES))
    return f"{name}.service"


def _written_here(unit, root: Path) -> bool:
    """Whether ``nerva service`` of the checkout *root* wrote *unit* (an ``InstalledUnit``),
    so that it also replaces and removes it."""
    path = Path(unit.path)
    if path != _target("systemd", unit.name):
        return False
    with contextlib.suppress(ServiceError, OSError):
        return _ours(_read_existing(path) or b"", root, "systemd")
    return False


def _removal_step(unit, root: Path) -> str:
    """How the owner removes *unit* (an ``InstalledUnit``), as a step that works for it."""
    stem = _stem(unit.name)
    if unit.scope == "system":
        return (f"`sudo systemctl disable --now {stem}`, then remove {unit.path} "
                "(deploy/systemd/README.md, \"Rename the services\")")
    if _written_here(unit, root):
        return f"`nerva service uninstall --name {stem}`"
    return f"`systemctl --user disable --now {stem}`, then remove {unit.path}"


def _refuse_a_second_service(unit: str, root: Path) -> None:
    """Refuse to install *unit* while the hub is a service under another name, or while
    that cannot be told. ``--force`` is about the target file, never about this."""
    from agents.core import service_status

    found, unreadable = service_status.installed_units()
    beside = service_status.units_beside(unit, found)
    if beside:
        paths = " and ".join(other.path for other in beside)
        steps = "; ".join(_removal_step(other, root) for other in beside)
        keep = ""
        if all(other.name != unit for other in found):   # else doing nothing would keep both
            keep = " To keep it, do nothing" + (
                f"; `nerva service install --name {_stem(beside[0].name)}` updates its file"
                if all(_written_here(other, root) for other in beside) else "") + "."
        raise ServiceError(f"the hub is a service already ({paths}), and {TWO_HUBS}. "
                           f"Nothing was changed. To go on as {unit}, first remove the other: {steps}.{keep}")
    unread = [path for path in unreadable if not path.endswith(f"/{unit}")]
    if unread:
        raise ServiceError(f"could not tell whether {unread[0]} exists, and {TWO_HUBS}. Nothing was changed. "
                           "Make its folder readable to you, then run this again")


def _commands(kind: str, action: str, target: Path) -> list[list[str]]:      # the file's name is the service's
    if kind == "systemd":
        from agents.core.service_status import systemctl_path

        binary = systemctl_path()
        if binary is None:
            raise ServiceError("systemctl was not found in a system folder")
        if action == "load":
            return [[binary, "--user", "daemon-reload"],
                    [binary, "--user", "enable", "--now", target.name]]
        return [[binary, "--user", "disable", "--now", target.name]]
    domain = f"gui/{os.getuid()}" if hasattr(os, "getuid") else "gui/0"
    if action == "load":
        return [[LAUNCHCTL, "bootstrap", domain, str(target)]]
    return [[LAUNCHCTL, "bootout", f"{domain}/{target.stem}"]]


def short(detail: str) -> str:
    """The start of what a manager said, on one line."""
    return " ".join(detail.split())[:300]


def _run(argv: list[str]) -> tuple[int, str]:
    try:
        done = subprocess.run(argv, capture_output=True, text=True, errors="replace", check=False,  # nosec B603
                              timeout=START_TIMEOUT_S if "enable" in argv else COMMAND_TIMEOUT_S)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return 1, type(exc).__name__
    return done.returncode, ((done.stderr if done.returncode else "") or done.stdout or done.stderr or "")[:MAX_ANSWER]


def _profile(environ) -> str:
    from agents.core.paths import profile_name

    return profile_name(environ) or ""


def _program(root: Path, environ, port: int | None) -> tuple[Path, list[str], dict[str, str]]:
    """What the service runs after the interpreter: ``(data root, words, environment)``."""
    from agents.core.paths import data_root

    profile, data = _profile(environ), data_root(environ)
    if not profile:
        env = location_env(environ)
        return data, [str(root / "serve.py")], {**env, "JARVIS_PORT": str(port)} if port else env
    if port is None:
        raise ServiceError("the hub of a named profile needs a port of its own: add --port PORT")
    if not data.is_dir():
        raise ServiceError(f"the profile {profile} does not exist; `nerva profile create {profile}` makes it")
    return data, [str(root / "scripts" / "start_profile.py"), str(data), "--service", "--port", str(port)], {}


def install(*, kind: str, python: str, root: Path, environ, dry_run: bool, force: bool,
            now: bool, say, run=_run, name: str | None = None, port: int | None = None) -> int:
    profile = _profile(environ)
    unit = _unit_named(kind, name, profile) if kind != "windows" else None
    names = names_for(profile, unit or "")
    if not (root / "serve.py").is_file():
        raise ServiceError(f"{root} has no serve.py; run nerva from the checkout you want to serve")
    data_dir, words, env = _program(root, environ, port)
    if kind == "windows":
        return _install_task(names, python=python, root=root, data_dir=data_dir, port=port, env=env, dry_run=dry_run,
                             force=force, now=now, say=say, run=run)
    path = target(kind, names)
    if kind == "systemd":
        if not profile:
            _refuse_a_second_service(names.unit, root)
        data = systemd_user_unit(python, root, env, unit=names.unit, words=words, profile=profile).encode("utf-8")
    else:
        data = launchd_plist(python, root, data_dir / "logs", env, label=names.label, words=words)
    existing = _read_existing(path)
    if existing is not None and not _ours(existing, root, kind) and not force:
        raise ServiceError(f"{path} exists and was not written by this command; "
                           "pass --force to replace it")
    commands = _commands(kind, "load", path) if now else []
    for line in elsewhere(kind) if not profile else ():      # the same name in the other scope: another data root may be meant
        say(f"note: {line}; {TWO_HUBS}")
    if dry_run:
        say(f"would write {path}:")
        say(data.decode("utf-8").rstrip("\n"))
        for argv in commands:
            say("would run: " + " ".join(argv))
        return EXIT_OK
    if kind == "launchd":
        (data_dir / "logs").mkdir(parents=True, exist_ok=True)
    _write_atomic(path, data)
    say(f"wrote {path}" + (" (replaced)" if existing is not None else ""))
    if kind == "launchd" and existing is not None and commands:
        run(_commands(kind, "unload", path)[0])     # an agent that is loaded keeps its old file
    for argv in commands:
        code, detail = run(argv)
        if code != 0:
            say(f"failed: {' '.join(argv)} — {short(detail) or f'exit {code}'}. {typed(profile, 'service status')} says how the hub fares")
            return EXIT_FAILED
        say("ran: " + " ".join(argv))
    if not commands:
        say("start it with: " + "; ".join(" ".join(argv) for argv in _commands(kind, "load", path)))
    if kind == "systemd":
        say("a user service stops when you log out unless lingering is on: loginctl enable-linger")
    return EXIT_OK


def _install_task(names: Names, *, python: str, root: Path, data_dir: Path, port: int | None, env: dict[str, str],
                  dry_run: bool, force: bool, now: bool, say, run) -> int:
    from agents.cli import service_control, service_task

    if not names.profile and (services := windows_names()):
        raise ServiceError(f"the hub is the Windows service {services[0]} already, and {TWO_HUBS}. Nothing was changed. "
                           f"To go on with a task, first remove it: {_windows_steps('uninstall', None)}")
    made = service_task.owner(names.task, root, run)
    if made is False and not force:
        raise ServiceError(f"a task {names.task} exists and was not made by this command for this checkout; "
                           "pass --force to replace it")
    words = ["--log", str(data_dir / "logs" / SERVICE_LOGS["windows"])]
    for name, value in sorted(env.items()):
        words += ["--set", f"{name}={value}"]
    if names.profile:
        words += ["--profile", str(data_dir), "--port", str(port)]
    xml = service_task.definition(python, root, words, service_task.current_user())
    if dry_run:
        say(f"would make the task {names.task}:")
        say(xml.rstrip("\n"))
        return EXIT_OK
    code, said = service_task.create(names.task, xml, run)
    if code:
        raise ServiceError(f"the task {names.task} was not made: {short(said) or f'exit {code}'}. Where tasks are not allowed, "
                           "the NSSM service in deploy\\windows does the same from an elevated PowerShell")
    say(f"made the task {names.task}" + (" (replaced)" if made is not None else "") + ": it starts the hub when you sign in")
    if now:
        return service_control.start(service_control.Service("windows", names, root, data_dir, run), say)
    say(f"start it with: {typed(names.profile, 'service start')}")
    return EXIT_OK


def _uninstall_task(names: Names, *, root: Path, data_dir: Path, dry_run: bool, say, run) -> int:
    from agents.cli import service_control, service_task

    made = service_task.owner(names.task, root, run)
    if made is None:
        say(f"nothing to remove: there is no task {names.task}")
        return EXIT_OK
    if not made:
        raise ServiceError(f"the task {names.task} was not made by `nerva service install` for this checkout; remove it yourself")
    if dry_run:
        say(f"would stop and remove the task {names.task}")
        return EXIT_OK
    service_control.stop(service_control.Service("windows", names, root, data_dir, run), lambda _line: None, unless_outside=True)
    argv = service_task.command(names.task, "delete")
    code, said = run(argv)
    if code:
        raise ServiceError(f"{' '.join(argv)} failed: {short(said) or f'exit {code}'}")
    say(f"removed the task {names.task}")
    return EXIT_OK


def _uninstall_target(kind: str, name: str | None, profile: str = "") -> Path:
    """The file ``uninstall`` is about: the one ``--name`` names, else the one that exists."""
    unit = _unit_named(kind, name, profile)
    if profile:
        return target(kind, names_for(profile))
    if kind != "systemd" or unit is not None:
        return _target(kind, unit or UNIT_NAME)
    present = [path for path in (_target(kind, known) for known in UNIT_NAMES) if os.path.lexists(path)]
    if len(present) > 1:
        raise ServiceError(f"{' and '.join(map(str, present))} both exist, and {TWO_HUBS}. Say which one to "
                           "remove: " + " or ".join(f"`nerva service uninstall --name {_stem(path.name)}`"
                                                    for path in present))
    return present[0] if present else _target(kind)


def installed_unit(name: str | None, profile: str) -> str:
    """The Linux unit ``start``, ``stop`` and ``status`` are about: the one ``--name`` names, else
    the one that is installed, else today's name."""
    return _uninstall_target("systemd", name, profile).name


def elsewhere(kind: str) -> list[str]:
    """One line for each hub unit this machine has outside the folder this command writes to."""
    if kind != "systemd":
        return []
    from agents.core import service_status

    found, _ = service_status.installed_units()
    return [f"{unit.path} is a {unit.scope} service this command did not write: "
            f"deploy/systemd/README.md says how to remove or rename it"
            for unit in found if Path(unit.path) != _target(kind, unit.name)]


def uninstall(*, kind: str, dry_run: bool, say, run=_run, root: Path | None = None,
              name: str | None = None, profile: str = "") -> int:
    target = _uninstall_target(kind, name, profile)
    existing = _read_existing(target)
    if existing is None:
        say(f"nothing to remove: {target} does not exist")
        for line in elsewhere(kind) if not profile else ():
            say(line)
        return EXIT_OK
    if not _ours(existing, root or repo_root(), kind):
        raise ServiceError(f"{target} was not written by `nerva service install`; remove it yourself")
    commands = _commands(kind, "unload", target)
    if dry_run:
        for argv in commands:
            say("would run: " + " ".join(argv))
        say(f"would remove {target}")
        return EXIT_OK
    for argv in commands:
        code, detail = run(argv)
        # Not loaded is fine: the file is still removed.
        say(("ran: " if code == 0 else f"note: {short(detail) or f'exit {code}'} — ") + " ".join(argv))
    target.unlink()
    say(f"removed {target}")
    if kind == "systemd":
        from agents.core.service_status import systemctl_path

        binary = systemctl_path()
        if binary is not None:
            run([binary, "--user", "daemon-reload"])
    return EXIT_OK


def show(*, kind: str, say, root: Path | None = None, profile: str = "", run=_run) -> int:
    if kind == "windows":
        _show_windows(say, names_for(profile), run)
    else:
        targets = [target(kind, names_for(profile))] if profile else [
            _target(kind, unit) for unit in (UNIT_NAMES if kind == "systemd" else (UNIT_NAME,))]
        present = [(path, data) for path in targets if (data := _read_existing(path)) is not None]
        for path, data in present:
            say(f"installed: {path}" + ("" if _ours(data, root or repo_root(), kind)
                                           else " (not written by nerva service install for this checkout)"))
        others = elsewhere(kind) if not profile else []
        if not present:
            say(f"not installed ({targets[0]})")
        for line in others:
            say(line)
        if len(present) + len(others) > 1:
            say(f"{TWO_HUBS}: keep one of them")
    lines = run_lines()
    if lines:   # H082: read from the data root, so it answers with the hub down too
        say("last runs, newest first:")
        for line in lines:
            say(f"  {line}")
    return EXIT_OK


def windows_names() -> list[str]:
    """The hub's Windows services, under every known name; the running one first."""
    from agents.core import service_status

    unit = service_status.shipped_unit(platform="win32", task=False)
    if unit["installed"] is None:
        raise ServiceError("the Windows service registry could not be read")
    return [unit["unit"], *unit["other_units"]] if unit["installed"] else []


def _show_windows(say, task: Names, run) -> None:
    from agents.cli import service_task
    from agents.core.service_status import schtasks_path

    names = [] if task.profile else windows_names()
    for name in names:
        say(f"installed: the Windows service {name}")
    if schtasks_path() is not None and service_task.owner(task.task, repo_root(), run) is not None:
        say(f"installed: the task {task.task}, which starts the hub when you sign in")
        names.append(task.task)
    if not names:
        say("not installed (no Windows service or task of the hub)")
    if len(names) > 1:
        say(f"{TWO_HUBS}: keep one of them")


def _windows_steps(action: str, name: str | None) -> str:
    from agents.core.service_status import WINDOWS_SERVICES

    script = "deploy\\windows\\install-service.ps1"
    asked = dict(zip(map(_stem, UNIT_NAMES), WINDOWS_SERVICES, strict=True)).get(name or "")
    names = [each for each in windows_names() if asked in (None, each)] if action == "uninstall" else []
    if names:
        return ("Remove the hub's Windows service from an elevated PowerShell: "
                + " or ".join(f"{script} -Uninstall -ServiceName {each}" for each in names)
                + (f" ({TWO_HUBS}: keep one of them)" if len(names) > 1 else "") + ".")
    if action == "uninstall":
        return f"nothing to remove: no Windows service {asked or ' or '.join(WINDOWS_SERVICES)} is installed."
    return (f"On Windows the hub runs as a service through NSSM: run {script}"
            + (f" -ServiceName {asked}" if asked else "") + " from an elevated PowerShell.")


def run_lines(limit: int = 6) -> list[str]:
    """H082 — why the hub's last runs ended, one line each; empty when none is on record."""
    from agents.core import lifecycle_ledger

    return [lifecycle_ledger.describe(record) for record in lifecycle_ledger.history(limit)]


def register(verbs) -> None:
    service = verbs.add_parser(
        "service", help="run the hub as a per-user service: systemd user unit, launchd agent or Windows task (offline)")
    service_verbs = service.add_subparsers(dest="action", required=True)
    inst = service_verbs.add_parser("install", help="write the unit / agent for this checkout")
    inst.add_argument("--dry-run", action="store_true", help="print the file and commands; write nothing")
    inst.add_argument("--force", action="store_true", help="replace a file this command did not write")
    inst.add_argument("--now", action="store_true", help="also enable and start it")
    inst.add_argument("--port", type=valid_port, help="the hub's port; a named profile needs one of its own")
    names = [_stem(unit) for unit in UNIT_NAMES]
    inst.add_argument("--name", choices=names, help=f"the Linux unit's name (default {names[0]}); refused while "
                                                    "the hub is a service under the other one, also with --force")
    uninst = service_verbs.add_parser("uninstall", help="stop it and remove the file this command wrote")
    uninst.add_argument("--dry-run", action="store_true")
    uninst.add_argument("--name", choices=names, help="which Linux unit (default: the one that is installed)")
    service_verbs.add_parser("show", help="whether it is installed, and why its last runs ended")
    for action, words in (("start", "start it and wait until the hub is ready"), ("stop", "let the hub finish, then stop it"),
                          ("restart", "stop it, then start it"),
                          ("status", "how it and its hub fare, and why it keeps ending when it does")):
        verb = service_verbs.add_parser(action, help=words)
        verb.add_argument("--name", choices=names, help="which Linux unit (default: the one that is installed)")
        if action == "status":
            verb.add_argument("--json", action="store_true")
    service_verbs.add_parser("list", help="the hub services of this checkout, one for each profile").add_argument(
        "--json", action="store_true")


def run(ns: argparse.Namespace, ctx, *, platform: str | None = None, python: str | None = None,
        root: Path | None = None, runner=_run) -> int:
    from agents.core.service_status import schtasks_path

    kind = _platform_kind(platform or sys.platform)
    if kind == "unsupported":
        ctx.err.write("no per-user service manager is supported on this platform\n")
        return EXIT_USAGE
    name = getattr(ns, "name", None)
    try:
        profile = _profile(ctx.environ)
        if kind == "windows" and ns.action in ("install", "uninstall") and (
                name or schtasks_path() is None or (ns.action == "uninstall" and not profile and windows_names())):
            ctx.err.write(_windows_steps(ns.action, name) + "\n")
            return EXIT_USAGE
        if ns.action == "install":
            return install(kind=kind, python=python or sys.executable, root=root or repo_root(),
                           environ=ctx.environ, dry_run=ns.dry_run, force=ns.force, now=ns.now,
                           say=ctx.say, run=runner, name=name, port=getattr(ns, "port", None))
        if ns.action == "uninstall":
            if kind == "windows":
                from agents.core.paths import data_root

                return _uninstall_task(names_for(profile), root=root or repo_root(), data_dir=data_root(ctx.environ),
                                       dry_run=ns.dry_run, say=ctx.say, run=runner)
            return uninstall(kind=kind, dry_run=ns.dry_run, say=ctx.say, run=runner, root=root, name=name, profile=profile)
        if ns.action != "show":
            from agents.cli import service_control

            return service_control.run(ns, ctx, kind=kind, root=root or repo_root(), runner=runner)
        return show(kind=kind, say=ctx.say, root=root, profile=profile, run=runner)
    except (ServiceError, OSError, RuntimeError, ValueError) as exc:
        ctx.err.write(f"nerva service: {exc}\n")
        return EXIT_FAILED


__all__ = ["install", "launchd_plist", "register", "run", "show", "systemd_user_unit", "uninstall"]
