"""`nerva jobs wake`: start the hub for the job that is due, unless it runs already (H459).

The timer of the operating system runs this, or another scheduler that reads ``jobs/wake.json``. It asks no hub:
there is none. The hub it starts ends by itself (``serve.py --until-idle``).
"""
from __future__ import annotations

import argparse
import os
import subprocess  # nosec B404 - this interpreter and this checkout's serve.py, no shell
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

#: A timer that is early by less than this is on time.
EARLY = timedelta(seconds=60)


def run(ns: argparse.Namespace, ctx) -> int:
    from agents.core import hub_idle, owner_clock
    from agents.core.autonomy.jobs_wake import LEAD, SETTING, read_record, record_path
    from agents.core.install_identity import hub_lock_taken
    from agents.core.paths import data_root, profile_name

    path = Path(ns.file).expanduser() if ns.file else record_path(data_root())
    try:
        record = read_record(path)
    except ValueError as exc:
        if not ns.now:
            ctx.err.write(f"{exc}. The hub writes it while the setting {SETTING} is computer or file\n")
            return 1
        record = {"at": datetime.now(UTC), "data": str(data_root()), "env": {}, "profile": bool(profile_name(ctx.environ)), "port": None}
    if hub_lock_taken(Path(record["data"])):
        ctx.say("a hub runs on this data folder, and fires its jobs itself")
        return 0
    if not ns.now and record["at"] - datetime.now(UTC) > EARLY:
        ctx.say(f"no job is due before {owner_clock.shown(record['at'] + LEAD)}")
        return 0
    repo = Path(__file__).resolve().parents[2]
    env = {**ctx.environ, **record["env"]}
    if record["profile"]:                   # a named profile starts through its launcher, on the port it had
        argv = [sys.executable, str(repo / "scripts" / "start_profile.py"), record["data"], hub_idle.SWITCH]
        argv += ["--port", str(record["port"])] if record["port"] else []
    else:
        argv = [sys.executable, str(repo / "serve.py"), hub_idle.SWITCH]
    ctx.say("starting the hub for its scheduled jobs")
    ctx.out.flush()
    os.chdir(repo)
    if os.name == "nt":
        return subprocess.call(argv, env=env)  # nosec B603
    os.execve(argv[0], argv, env)  # nosec B606


__all__ = ["run"]
