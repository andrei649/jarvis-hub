"""Run this checkout's hub on loopback with an existing named profile."""

from __future__ import annotations

import argparse
import os
import subprocess  # nosec B404  # Windows waits for this checkout's foreground hub.
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if __package__ in (None, ""):
    sys.path.insert(0, str(ROOT))

from agents.cli.profiles import valid_port  # noqa: E402
from agents.core.paths import data_root, profile_name  # noqa: E402

# The chosen profile supplies provider settings and credentials through its own .env.
SYSTEM_ENV = {
    "PATH", "HOME", "USER", "LOGNAME", "USERPROFILE", "SYSTEMROOT", "WINDIR", "SYSTEMDRIVE",
    "COMSPEC", "PATHEXT", "APPDATA", "LOCALAPPDATA", "PROGRAMDATA", "PROGRAMFILES",
    "PROGRAMFILES(X86)", "PROGRAMW6432", "PROCESSOR_ARCHITECTURE", "NUMBER_OF_PROCESSORS",
    "TEMP", "TMP", "TMPDIR", "LANG", "LC_ALL", "LC_CTYPE", "TZ", "DISPLAY", "WAYLAND_DISPLAY",
    "XDG_RUNTIME_DIR",
}


def profile_environment(profile: Path) -> dict[str, str]:
    if not profile.is_absolute() or not profile.is_dir():
        raise ValueError("Choose an existing named profile directory by its absolute path.")
    parent = profile.parent
    suffix = "-profiles"
    if not os.path.normcase(parent.name).endswith(suffix) or parent.name == suffix:
        raise ValueError("Expected a named profile under <installation>-profiles.")
    base = parent.with_name(parent.name[:-len(suffix)])
    env = {key: value for key, value in os.environ.items() if key.upper() in SYSTEM_ENV}
    env.update(JARVIS_HOME=str(base), JARVIS_PROFILE=profile.name, JARVIS_HOST="127.0.0.1", PYTHONUTF8="1")
    if profile_name(env) != profile.name or data_root(env) != profile:
        raise ValueError("The selected directory is not a valid named Nerva profile.")
    return env


def launch(profile: Path, *, port: int | None = None, safe_mode: bool = False,
           check: bool = False, out=None) -> int:
    env = profile_environment(profile)
    if port is not None:
        env["JARVIS_PORT"] = str(port)
    stream = out or sys.stdout
    stream.write(f"Checkout: {ROOT}\nProfile:  {data_root(env)}\n")
    if port is not None:
        stream.write(f"URL:      http://127.0.0.1:{port}\n")
    stream.flush()
    if check:
        return 0
    if not sys.executable or not Path(sys.executable).is_absolute():
        raise ValueError("An absolute path to the running Python interpreter is required.")
    command = [sys.executable, "-s", str(ROOT / "serve.py")]
    if safe_mode:
        command.append("--safe-mode")
    if os.name != "nt":
        os.chdir(ROOT)
        os.execve(sys.executable, command, env)  # nosec B606  # Current interpreter with fixed checkout argv.
    # Ctrl+C goes to both Windows console processes. Let the hub finish its own shutdown.
    with subprocess.Popen(command, cwd=ROOT, env=env, shell=False) as hub:  # nosec B603  # Fixed argv, no shell.
        while True:
            try:
                return hub.wait()
            except KeyboardInterrupt:
                continue


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("profile", type=Path, help="absolute path to <installation>-profiles/<name>")
    parser.add_argument("--check", action="store_true", help="show the selected checkout and profile, then exit")
    parser.add_argument("--safe-mode", action="store_true", help="use the hub's recovery mode")
    parser.add_argument("--port", type=valid_port, help="override the profile's loopback port")
    args = parser.parse_args(argv)
    try:
        return launch(args.profile, port=args.port, safe_mode=args.safe_mode, check=args.check)
    except (OSError, ValueError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    raise SystemExit(main())
