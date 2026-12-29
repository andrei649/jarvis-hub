"""H016: `nerva service` on this very systemd, launchd or Task Scheduler.

The service of a named profile is installed, started, killed, stopped and removed with the commands a
person types, and killed five times in a row to see the loop stopped and explained. It installs a
service for the real user, so it runs only on a throw-away machine:
``.github/workflows/h016-service-native.yml``.
"""
from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

from tests.support.rehearsal_hub import free_port

REPO = Path(__file__).resolve().parents[1]
pytestmark = [
    pytest.mark.timeout(1500),
    pytest.mark.skipif(os.environ.get("NERVA_SERVICE_NATIVE") != "1",
                       reason="installs a service for the real user (.github/workflows/h016-service-native.yml)"),
]
MANAGER = {"linux": "systemd", "darwin": "launchd", "win32": "task-scheduler"}.get(sys.platform)


def nerva(home: Path, *argv: str) -> tuple[int, str]:
    env = {key: value for key, value in os.environ.items() if not key.startswith(("JARVIS_", "NERVA_"))}
    done = subprocess.run([sys.executable, "-m", "agents.cli", *argv], cwd=REPO, capture_output=True, text=True,
                          errors="replace", timeout=400, check=False, env={**env, "JARVIS_HOME": str(home), "PYTHONUTF8": "1"})
    print(f"$ nerva {' '.join(argv)} -> {done.returncode}\n{done.stdout}{done.stderr}")
    return done.returncode, done.stdout if "--json" in argv else done.stdout + done.stderr


def test_a_named_service_lives_dies_and_explains_itself_on_this_system(tmp_path):
    home, port = tmp_path / "data", free_port()

    def service(*argv: str) -> tuple[int, str]:
        return nerva(home, "-p", "native", "service", *argv)

    def report() -> dict:
        return json.loads(service("status", "--json")[1])

    def until(wanted, seconds: float):
        end = time.monotonic() + seconds
        while not (found := report()) or not wanted(found):
            assert time.monotonic() < end, found
            time.sleep(1)
        return found

    def kill(found: dict) -> None:
        os.kill(found["hub"]["pid"], signal.SIGTERM if os.name == "nt" else signal.SIGKILL)

    assert nerva(home, "profile", "create", "native")[0] == 0
    try:
        assert service("install", "--port", str(port))[0] == 0
        assert service("status")[0] == 3
        code, said = service("start")
        assert code == 0 and f"http://127.0.0.1:{port}" in said
        found = report()
        assert (found["hub"]["manager"], found["active"], found["hub"]["state"]) == (MANAGER, True, "ready"), found
        assert service("restart")[0] == 0
        again = report()
        assert again["hub"]["pid"] != found["hub"]["pid"]
        assert service("stop")[0] == 0 and service("status")[0] == 3
        time.sleep(12)                                      # longer than any of the three waits before a restart
        assert report()["hub"]["state"] == "not_running"

        assert service("start")[0] == 0
        killed = set()
        for _ in range(5):                                  # the starts after the second one wait: 30, 90 and 180 s
            found = until(lambda now: now["hub"]["state"] == "ready" and now["hub"]["pid"] not in killed, 330)
            killed.add(found["hub"]["pid"])
            kill(found)
        found = until(lambda now: now["loop"]["state"] == "stopped", 60)
        assert found["loop"]["count"] == 5 and all("killed from outside" in line for line in found["loop"]["endings"])
        code, said = service("status")
        assert code == 1 and "RESTART LOOP, stopped" in said and "`nerva -p native service start`" in said
        assert service("start")[0] == 0 and service("status")[0] == 0        # that start is let through
        assert nerva(home, "service", "list")[0] == 0
    finally:
        code, _said = service("uninstall")
    assert code == 0 and report()["installed"] is False and report()["hub"]["state"] == "not_running"
