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
from agents.core.local_profiles import SYSTEM_ENV  # noqa: E402
from agents.core.paths import data_root, profile_name  # noqa: E402

#: What a service manager tells the program it runs (``--service``). A profile's own keys still
#: come from its own .env and nowhere else.
MANAGER_ENV = ("NOTIFY_SOCKET", "WATCHDOG_USEC", "WATCHDOG_PID", "SYSTEMD_EXEC_PID", "INVOCATION_ID", "JOURNAL_STREAM",
               "XPC_SERVICE_NAME", "NERVA_SERVICE_WRAPPER")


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
           check: bool = False, until_idle: bool = False, service: bool = False, out=None) -> int:
    env = profile_environment(profile)
    if service:
        env.update((name, os.environ[name]) for name in MANAGER_ENV if name in os.environ)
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
    if until_idle:
        command.append("--until-idle")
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
    parser.add_argument("--until-idle", action="store_true",
                        help="end the hub once its scheduled jobs are done and nobody uses it (`nerva jobs wake`)")
    parser.add_argument("--service", action="store_true",
                        help="keep what the service manager tells its program (`nerva service install`)")
    parser.add_argument("--port", type=valid_port, help="override the profile's loopback port")
    args = parser.parse_args(argv)
    try:
        return launch(args.profile, port=args.port, safe_mode=args.safe_mode, check=args.check,
                      until_idle=args.until_idle, service=args.service)
    except (OSError, ValueError) as exc:
        if args.service:      # the profile was renamed or deleted: no second start can cure that
            print(f"Nerva: the service of this profile cannot start: {exc}", file=sys.stderr)
            return 0 if os.environ.get("NERVA_SERVICE_WRAPPER") == "launchd" else 78
        parser.error(str(exc))


if __name__ == "__main__":
    raise SystemExit(main())
