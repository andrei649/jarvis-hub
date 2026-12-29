"""H459: the timer of this very operating system starts the hub for a job, after the hub was killed.

The test sets ``jobs.wake`` to ``computer``, kills the hub and does nothing but look: systemd, launchd or the Task
Scheduler has to run the job. It writes a user timer into the real home folder, so it runs only on a throw-away
machine: ``.github/workflows/h459-timer-native.yml``.
"""
from __future__ import annotations

import os
import subprocess
import time
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from agents.core.autonomy.jobs_wake import _computer
from agents.core.install_identity import hub_lock_taken
from tests.support.rehearsal_hub import rehearsal
from tests.test_h459_off_process_firing import choose, in_two_minutes, record, runs, until

pytestmark = [
    pytest.mark.timeout(480),
    pytest.mark.skipif(os.environ.get("NERVA_TIMER_NATIVE") != "1",
                       reason="sets a timer of the real user (.github/workflows/h459-timer-native.yml)"),
]


def test_the_operating_systems_timer_starts_the_hub_for_its_job(tmp_path):
    with rehearsal(tmp_path, seconds=440) as hub:
        hub._home = Path.home()                     # the timer service reads the real user's folder
        hub.start()
        timer = _computer(hub.data)
        try:
            choose(hub, "computer")
            _job, due = in_two_minutes(hub)
            until(lambda: (found := record(hub)) and datetime.fromisoformat(found["at"]) < due, 40)
            told = until(lambda: (now := hub.json("GET", "/api/jobs")["scheduler"]["wake"])["set"] and now, 40)
            assert (told["trigger"], told["problem"]) == ("computer", ""), told
            hub.kill()
            assert not hub_lock_taken(hub.data) and runs(hub) == []
            listed(timer, "after the hub was killed")
            time.sleep(20)
            listed(timer, "20 s later")

            until(lambda: runs(hub), 240)                                   # nobody here started the hub that ran it
            assert hub_lock_taken(hub.data)
            until(lambda: not hub_lock_taken(hub.data), 240)                # and it ended by itself
            ((status, at),) = runs(hub)
            assert status == "ok" and timedelta(0) <= at - due < timedelta(seconds=90), (at, due)
            assert datetime.fromisoformat(record(hub)["at"]) > due + timedelta(hours=20)
            time.sleep(5)
            assert len(runs(hub)) == 1

            hub.start()
            choose(hub, "off")
            until(lambda: record(hub) is None, 40)
        except BaseException:
            said(timer, hub)
            raise
        finally:
            timer.disarm()


def listed(timer, when: str) -> None:
    """launchd's own account of the agents, for whoever reads a failure (macOS only)."""
    if type(timer).__name__ != "LaunchdTimer":
        return
    for path in timer._paths():
        done = subprocess.run(["launchctl", "print", f"{timer._domain()}/{path.stem}"], capture_output=True, text=True,
                              errors="replace", timeout=60, check=False)
        kept = [line.strip() for line in done.stdout.splitlines()
                if line.strip().startswith(("state =", "runs =", "last exit", "pid =", "path ="))]
        print(f"── {when}: {path.stem} exit {done.returncode} {kept} {done.stderr.strip()[-200:]}")


def said(timer, hub) -> None:
    """What the timer service and the hub it started say, for whoever reads the failure."""
    ask = {"SystemdTimer": lambda: ["systemctl", "--user", "status", "--no-pager", "-n", "60", f"{timer.name}.service", f"{timer.name}.timer"],
           "LaunchdTimer": lambda: ["sh", "-c", "; ".join(f"launchctl print {timer._domain()}/{path.stem}; cat {path}" for path in timer._paths())],
           "WindowsTask": lambda: ["schtasks", "/Query", "/V", "/FO", "LIST", "/TN", timer.name]}[type(timer).__name__]()
    print(subprocess.run(ask, capture_output=True, text=True, errors="replace", timeout=60, check=False))
    if type(timer).__name__ == "LaunchdTimer":        # why launchd no longer has the agent: only it knows
        for more in (["launchctl", "list"], ["log", "show", "--last", "8m", "--info", "--debug", "--style", "compact", "--predicate",
                     f'eventMessage CONTAINS "{timer.name}"']):
            done = subprocess.run(more, capture_output=True, text=True, errors="replace", timeout=90, check=False)
            kept = [line for line in done.stdout.splitlines()     # the background-item records are long and say nothing here
                    if (more[0] != "log" and "nerva" in line) or (more[0] == "log" and "backgroundtaskmanagement" not in line
                                                                  and not line.startswith((" ", "\t", "}", ")")))]
            text = "\n".join(kept)
            print(f"── {' '.join(more[:2])} (exit {done.returncode})\n{text[-12000:]}{done.stderr[-500:]}")
    record_file = hub.data / "jobs" / "wake.json"
    print("── wake.json\n" + (record_file.read_text(encoding="utf-8") if record_file.exists() else "(not there)"))
    for log in sorted(hub.data.rglob("*.log")):
        print(f"── {log.name}\n" + log.read_text(encoding="utf-8", errors="replace")[-6000:])
