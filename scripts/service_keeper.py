"""Keep the hub running for the Windows task that ``nerva service install`` makes (H016).

The Task Scheduler starts a program and does not start it again when it ends with an error. This
is the program: it runs the hub with its output in a log file, and starts it again by the rules of
the other service managers. 0 is a stop and 78 a refusal (the configuration, or five crashes in a
row: ``agents.core.lifecycle_ledger``), so it ends there; 75 is the hub asking to be started again
at once; anything else is a crash, tried again after :data:`PAUSE_SECONDS`.

Standard library only: it also has to say why a hub ends whose packages are gone.
"""
from __future__ import annotations

import argparse
import os
import subprocess  # nosec B404 - this interpreter on this checkout's launchers, no shell
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WRAPPER = "task-scheduler"
PAUSE_SECONDS = 5.0
LOG_BYTES = 5 * 1024 * 1024
STOPPED, REFUSED, AGAIN = 0, 78, 75
#: All that the task may set for the hub: where its data is, and its port.
SETTABLE = frozenset(f"{prefix}{name}" for prefix in ("JARVIS_", "NERVA_")
                     for name in ("HOME", "USER_HOME", "MEMORY_DIR", "MANAGED_DIR", "PORT"))


def _python() -> str:
    """The interpreter with a console: a windowed one has no output to log."""
    beside = Path(sys.executable).with_name("python.exe")
    return str(beside) if os.name == "nt" and beside.is_file() else sys.executable


def command(profile: str | None, port: str | None) -> list[str]:
    if profile is None:
        return [_python(), str(ROOT / "serve.py")]
    return [_python(), str(ROOT / "scripts" / "start_profile.py"), profile, "--service",
            *(["--port", port] if port else [])]


def keep(argv: list[str], env: dict[str, str], log: Path, *, sleep=time.sleep) -> int:
    log.parent.mkdir(parents=True, exist_ok=True)
    hidden = {"creationflags": subprocess.CREATE_NO_WINDOW} if os.name == "nt" else {}
    while True:
        if log.exists() and log.stat().st_size > LOG_BYTES:
            os.replace(log, log.with_name(log.name + ".1"))
        with open(log, "ab") as out:
            code = subprocess.Popen(argv, cwd=ROOT, env=env, stdin=subprocess.DEVNULL, stdout=out,  # nosec B603
                                    stderr=subprocess.STDOUT, **hidden).wait()
            if code in (STOPPED, REFUSED):
                return code
            again = "at once" if code == AGAIN else f"in {PAUSE_SECONDS:g} s"
            out.write(f"Nerva service: the hub ended with status {code}; it is started again {again}\n".encode())
        if code != AGAIN:
            sleep(PAUSE_SECONDS)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--log", type=Path, required=True)
    parser.add_argument("--set", action="append", default=[], metavar="NAME=VALUE", dest="settings")
    parser.add_argument("--profile", help="absolute path of a named profile")
    parser.add_argument("--port")
    args = parser.parse_args(argv)
    env = {**os.environ, "NERVA_SERVICE_WRAPPER": WRAPPER}
    for setting in args.settings:
        name, _, value = setting.partition("=")
        if name not in SETTABLE:
            parser.error(f"{name} cannot be set here")
        prefix, _, rest = name.partition("_")
        env.pop({"JARVIS": "NERVA", "NERVA": "JARVIS"}[prefix] + "_" + rest, None)   # one variable, two spellings
        env[name] = value
    return keep(command(args.profile, args.port), env, args.log)


if __name__ == "__main__":
    raise SystemExit(main())
