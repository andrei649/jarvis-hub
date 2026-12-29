"""``nerva desktop``: start the installed desktop app, and say whether it really came up (H043).

The app (``desktop/README.md``) starts or finds a hub on 127.0.0.1:8080 and opens its windows once
that hub is ready. Started from here it is told which installation this command belongs to, unless
the owner chose one, and it is followed until it is up: the process lives, it says that its hub is
ready, the hub answers ``/readyz`` and no window was refused. Every other end has a name (``result``
with ``--json``). The app goes on when this command or its terminal ends.

Nothing is searched for: the places are the ones an installer uses, the same list
``nerva uninstall`` works from.
"""
from __future__ import annotations

import argparse
import contextlib
import os
import plistlib
import re
import subprocess  # nosec B404 - one program with no arguments, no shell
import sys
import time
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from agents.cli.hub_cmd import _environment, _plain
from agents.core import hub_process, uninstall

EXIT_OK, EXIT_FAILED = 0, 1
#: The only address the app talks to (``desktop/src-tauri/src/hub.rs``).
HUB = ("127.0.0.1", 8080)
#: The app itself gives its hub 120 s, and once more when it replaces one that hangs.
WAIT_SECONDS = 150.0
#: After "ready" the windows open; one that is refused is reported within this time.
SETTLE_SECONDS = 1.5
#: What the app writes on its error output. A test holds these against its source.
READY_LINE = "Nerva hub ready"
NOT_READY_LINE = "Nerva hub not ready: "
NO_START_LINE = "Nerva hub: not starting one: "
NO_WINDOW_LINE = "HUD windows not opened: "
LOG_NAME, LOG_BYTES = "desktop-app.log", 1024 * 1024
HUB_DIR_VARIABLE = "NERVA_DESKTOP_HUB_DIR"
#: What a program needs to open a window. A named profile starts from a clean environment.
GUI_ENV = ("DISPLAY", "WAYLAND_DISPLAY", "XAUTHORITY", "DBUS_SESSION_BUS_ADDRESS", "XDG_RUNTIME_DIR", "XDG_SESSION_TYPE",
           "XDG_CURRENT_DESKTOP", "XDG_DATA_DIRS", "XDG_DATA_HOME", "XDG_CONFIG_HOME", "XDG_CACHE_HOME", "GDK_BACKEND",
           "NERVA_LANG", "NERVA_DESKTOP_HUB", HUB_DIR_VARIABLE, "NERVA_DESKTOP_QUICK_ENTRY",
           "NERVA_DESKTOP_NOTIFICATIONS", "NERVA_DESKTOP_BACKGROUND_THROTTLING")
BUILD_HINT = ("No installer is published: build the app in this checkout with `cargo tauri build` in desktop/src-tauri "
              "and install what it leaves under target/release/bundle (desktop/README.md, Host build)")


def register(desktop: argparse.ArgumentParser) -> None:
    desktop.add_argument("--source", action="store_true",
                         help="start the app built in this checkout instead of an installed one (it builds nothing)")
    desktop.add_argument("--app", metavar="PATH", help="the app to start, when it is kept somewhere else (an AppImage)")
    desktop.add_argument("--no-wait", action="store_true", help="start it and do not wait until it is up")
    desktop.add_argument("--timeout", type=float, default=WAIT_SECONDS, metavar="SECONDS",
                         help=f"how long to wait until it is up (default: {WAIT_SECONDS:g})")
    desktop.add_argument("--json", action="store_true", help="one JSON object; `result` names how it ended")


@dataclass(frozen=True)
class Found:
    program: Path | None
    looked_at: tuple[str, ...]
    #: A build in this checkout, when no installed app was found.
    built: Path | None = None


def _platform() -> str:
    return sys.platform


def _repo() -> Path:
    return Path(__file__).resolve().parents[2]


def _program(app: Path, platform: str) -> Path | None:
    """The program of an installed app: inside a macOS bundle or a Windows folder, else the file."""
    if platform == "darwin" and app.suffix == ".app":
        name = uninstall.DESKTOP_BINARY
        with contextlib.suppress(OSError, ValueError, plistlib.InvalidFileException):
            named = plistlib.loads((app / "Contents/Info.plist").read_bytes()).get("CFBundleExecutable")
            name = named if isinstance(named, str) and Path(named).name == named else name
        app = app / "Contents/MacOS" / name
    elif platform.startswith("win") and app.is_dir():
        app = app / f"{uninstall.DESKTOP_BINARY}.exe"
    return app if app.is_file() else None


def _version(path: str) -> tuple[int, ...]:
    """The version in the name of an AppImage. Any other place goes first, in the order of the list."""
    if not path.endswith(".AppImage"):
        return (sys.maxsize,)
    named = re.search(r"_(\d+(?:\.\d+)*)", Path(path).name)
    return tuple(int(part) for part in named.group(1).split(".")) if named else ()


def find_app(environ: Mapping[str, str], *, platform: str, app_root: Path, source: bool = False, **where) -> Found:
    """The app to start. An installed one never gives way to a build, nor the other way round."""
    built = next((Path(p) for p in sorted(uninstall.source_built_artifacts(app_root, platform=platform),
                                          key=lambda p: "release" not in Path(p).parts) if Path(p).is_file()), None)
    if source:
        return Found(built, (str(app_root / uninstall.DESKTOP_SOURCE_TARGET),))
    rows = [row for row in uninstall.desktop_app_targets(platform=platform, environ=environ, app_root=app_root, **where)
            if row["role"] == "app"]
    looked = [row["path"] for row in rows]
    if not platform.startswith("win") and platform != "darwin":
        home = where.get("home") or Path.home()
        looked += [str(Path(home) / folder / "Nerva_*.AppImage") for folder in ("Applications", ".local/bin")]
    # Of several AppImages the newest: the list has them by name, the oldest first.
    rows.sort(key=lambda row: _version(row["path"]), reverse=True)
    program = next((found for row in rows if row["exists"] and (found := _program(Path(row["path"]), platform))), None)
    return Found(program, tuple(dict.fromkeys(looked)), None if program else built)


@dataclass(frozen=True)
class Folders:
    """Where the app keeps its own files (Tauri's folders for its identifier)."""
    data: Path
    config: Path
    logs: Path


def app_folders(environ: Mapping[str, str], *, platform: str, home: Path) -> Folders:
    name = uninstall.DESKTOP_IDENTIFIER
    if platform == "darwin":
        support = home / "Library/Application Support" / name
        return Folders(support, support, home / "Library/Logs" / name)
    if platform.startswith("win"):
        roaming = Path(environ.get("APPDATA") or home / "AppData/Roaming") / name
        return Folders(roaming, roaming, Path(environ.get("LOCALAPPDATA") or home / "AppData/Local") / name / "logs")
    data = Path(environ.get("XDG_DATA_HOME") or home / ".local/share") / name
    return Folders(data, Path(environ.get("XDG_CONFIG_HOME") or home / ".config") / name, data / "logs")


def _open_log(folder: Path):
    """The app's own output, appended to: a copy that runs already may still write in it."""
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / LOG_NAME
    if path.is_symlink():
        raise OSError(f"{path} is a link; remove it yourself first")
    with contextlib.suppress(OSError):
        if path.stat().st_size > LOG_BYTES:
            os.replace(path, path.with_suffix(".log.1"))
    return path, os.fdopen(os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600), "ab")


def _said(path: Path, start: int) -> list[str]:
    with contextlib.suppress(OSError), open(path, "rb") as log:
        log.seek(start)
        return [line for line in log.read(LOG_BYTES).decode("utf-8", errors="replace").splitlines() if line.strip()]
    return []


def _after(lines: list[str], mark: str) -> str | None:
    return next((_plain(line.split(mark, 1)[1]) for line in lines if mark in line), None)


def _spawn(program: Path, env: dict[str, str], log) -> subprocess.Popen:
    apart: dict = ({"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP} if os.name == "nt"
                   else {"start_new_session": True})        # a closed terminal does not end it
    return subprocess.Popen([str(program)], env=env, cwd=str(Path(program).parent), stdin=subprocess.DEVNULL,  # nosec B603
                            stdout=log, stderr=log, close_fds=True, **apart)


def _hub_owner(folders: Folders, pid: int) -> str:
    """Who started the hub: ``app`` when the app's own ownership record names this process."""
    with contextlib.suppress(OSError, UnicodeDecodeError):
        record = (folders.data / "hub-ownership.txt").read_text(encoding="utf-8")[:4096]
        if f"shell={pid}" in record.splitlines():
            return "app"
    return "someone_else"


def _app_environment(ctx, root: Path, folders: Folders) -> dict[str, str]:
    env = _environment(ctx, root, None)
    env.update({name: ctx.environ[name] for name in GUI_ENV if name in ctx.environ})
    repo = _repo()
    if (HUB_DIR_VARIABLE not in env and not (folders.config / "hub-dir.txt").exists()
            and (repo / "serve.py").is_file() and (repo / "agents/web.py").is_file()):
        env[HUB_DIR_VARIABLE] = str(repo)
    return env


def _elsewhere(root: Path) -> str | None:
    """The address of this installation's hub when it is one the app cannot reach."""
    hub = hub_process.look(root)
    return hub.url if hub.state == hub_process.READY and hub.port not in (None, HUB[1]) else None


def _not_ours(root: Path) -> bool:
    """A hub answers where the app looks, and none runs on this data folder: it belongs to another one."""
    return hub_process._ask(*HUB)[0] is not None and hub_process.look(root).state == hub_process.NOT_RUNNING


def run(ns: argparse.Namespace, ctx) -> int:
    from agents.core.paths import data_root, profile_name

    platform = _platform()
    home = Path(ctx.environ.get("USERPROFILE" if platform.startswith("win") else "HOME") or Path.home())

    def answer(result: str, words: str, *, ok: bool = False, **more) -> int:
        if ns.json:
            ctx.dump({"result": result, "reason": words, **more})
        elif ok:
            ctx.say(words)
        else:
            for line in more.get("output", ()):
                ctx.err.write(f"  {line}\n")
            ctx.err.write(words + "\n")
        return EXIT_OK if ok else EXIT_FAILED

    if ns.app:
        named = Path(ns.app).expanduser().absolute()
        found = Found(_program(named, platform), (str(named),))
    else:
        found = find_app(ctx.environ, platform=platform, home=home, app_root=_repo(), source=ns.source)
    if found.program is None:
        looked = "".join(f"\n  {place}" for place in found.looked_at)
        rest = (f"This checkout holds a build of it: `nerva desktop --source` starts {found.built}"
                if found.built else BUILD_HINT)
        return answer("not_installed", f"the desktop app was not found. Looked at:{looked}\n{rest}. Without it, open the hub's "
                      "address in a browser", looked_at=list(found.looked_at))
    if platform.startswith("linux") and not (ctx.environ.get("DISPLAY") or ctx.environ.get("WAYLAND_DISPLAY")):
        return answer("no_screen", "this terminal belongs to no graphical session (neither DISPLAY nor WAYLAND_DISPLAY is set), "
                      "so the app cannot open a window. Run it from a terminal on the desktop", app=str(found.program))

    root = data_root(ctx.environ)
    folders = app_folders(ctx.environ, platform=platform, home=home)
    other_port = (f"the desktop app only talks to a hub on port {HUB[1]}, and the hub of this installation runs at {{}}. "
                  "Take JARVIS_PORT out of its .env, or use the browser")
    if other := _elsewhere(root):
        return answer("hub_on_another_port", other_port.format(other), app=str(found.program))
    named = profile_name(ctx.environ)
    if named and _not_ours(root):
        return answer("hub_of_another_profile", f"the hub on port {HUB[1]} is not the one of profile {named}, and the app would open "
                      "that one. Stop it with `nerva hub stop` in the profile it belongs to, or use the browser", app=str(found.program))
    try:
        env = _app_environment(ctx, root, folders)
    except ValueError as exc:
        return answer("no_such_profile", _plain(exc), app=str(found.program))
    try:
        path, log = _open_log(folders.logs)
        with log:
            offset = path.stat().st_size
            child = _spawn(found.program, env, log)
    except OSError as exc:
        return answer("not_startable", f"{found.program} could not be started: {_plain(exc)}", app=str(found.program))
    facts = {"app": str(found.program), "log": str(path)}
    if ns.no_wait:
        return answer("started", f"started {found.program} (pid {child.pid}); whether it came up was not checked", ok=True,
                      pid=child.pid, **facts)
    return _follow(ns, answer, child, path, offset, root, folders, facts, other_port, named)


def _follow(ns, answer, child, path: Path, offset: int, root: Path, folders: Folders, facts: dict, other_port: str,
            named: str | None) -> int:
    """Wait until the app is up, or until it says or shows that it will not be."""
    until, slow_look = time.monotonic() + max(0.0, ns.timeout), 0.0
    handed_over = False
    here = {**facts, "pid": child.pid}
    still = "The app stays open and shows how to go on; its output is in " + str(path)
    while True:
        code, lines = child.poll(), _said(path, offset)
        if code is not None and not handed_over:
            # A copy that runs already takes the start over: the new process ends with 0 and no word.
            handed_over = code == 0 and not any("Nerva hub" in line for line in lines)
            if not handed_over:
                return answer("app_ended", f"the app ended before it was up (exit status {code}). Its output is in {path}",
                              status=code, output=[_plain(line, 300) for line in lines[-8:]], **facts)
        if (why := _after(lines, NO_WINDOW_LINE)) is not None:
            return answer("window_not_opened", f"the hub is ready, but the app could not open its window: {why}. {still}", **here)
        if (why := _after(lines, NO_START_LINE)) is not None and not hub_process._ask(*HUB)[0]:
            return answer("hub_not_started", f"the app did not start a hub: {why}. Start one with `nerva hub start`, and the open app "
                          f"goes on with it. {still}", **here)
        if (why := _after(lines, NOT_READY_LINE)) is not None:
            return answer("hub_not_ready", f"the app has no hub: {why}. {still}", **here)
        if (handed_over or any(READY_LINE in line for line in lines)) and hub_process._ask(*HUB)[0]:
            owner = "someone_else" if handed_over else _hub_owner(folders, child.pid)
            strange = owner != "app" and _not_ours(root)
            if strange and named:
                return answer("hub_of_another_profile", f"the app is open, but on a hub that is not the one of profile {named}. Quit the "
                              "app, stop that hub, and run this again", **(facts if handed_over else here))
            note = f". That is not the hub of {root}" if strange else ""
            if handed_over:
                return answer("already_open", "the app was open already and was brought to the front; its hub is ready" + note,
                              ok=True, **facts)
            time.sleep(SETTLE_SECONDS)
            if child.poll() is None and _after(_said(path, offset), NO_WINDOW_LINE) is None:
                whose = ("It started the hub, and quitting the app stops that hub" if owner == "app"
                         else "The hub was running already and keeps running when you quit the app")
                return answer("ready", f"the desktop app is up (pid {child.pid}, {facts['app']}). {whose}{note}", ok=True,
                              hub_started_by=owner, **here)
            continue
        if time.monotonic() >= until:
            return answer("not_ready_in_time", f"the app runs, but its hub was not ready after {ns.timeout:g} s. {still}",
                          **(facts if handed_over else here))
        if time.monotonic() >= slow_look:
            slow_look = time.monotonic() + 3.0
            if other := _elsewhere(root):
                return answer("hub_on_another_port", other_port.format(other), **here)
        time.sleep(0.2)
