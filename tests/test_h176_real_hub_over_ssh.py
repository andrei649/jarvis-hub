"""H176 — drive and update a remote hub over a real SSH connection.

Nothing here is a stand-in: OpenSSH's own server listens on loopback, the far hub is this
checkout's ``serve.py`` in a second installation (its own folder, data, access key and git
history), and this hub starts it, talks to it and updates it through its gateway routes.
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest

from tests import h176_ssh
from tests.test_h175_gateways import GW, add, controls, far_path, home, hub  # noqa: F401 - fixtures

ROOT = Path(__file__).resolve().parents[1]
KEY = "synthetic-far-hub-owner"
NEW_VERSION = "99.0.0"

pytestmark = [pytest.mark.enable_socket, pytest.mark.timeout(240),
              pytest.mark.skipif(bool(h176_ssh.missing()), reason=h176_ssh.missing() or "-")]


def git(folder: Path, *args: str) -> str:
    return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", "-c",
                           "commit.gpgsign=false", *args], cwd=folder, check=True, capture_output=True,
                          text=True).stdout.strip()


@pytest.fixture
def machine(tmp_path):
    """The other machine: an SSH server, and an installation that is one commit behind its origin."""
    origin, far = tmp_path / "origin", tmp_path / "far nerva"
    origin.mkdir()
    for name in ("agents", "scripts", "skills", "runtime"):
        shutil.copytree(ROOT / name, origin / name, ignore=shutil.ignore_patterns("__pycache__"))
    for name in ("serve.py", ".gitignore", "requirements-beta.lock", "requirements-beta.txt", "pyproject.toml"):
        shutil.copy(ROOT / name, origin / name)
    git(origin, "init", "-q", "-b", "main")
    git(origin, "add", "-A")
    git(origin, "commit", "-q", "-m", "old")
    git(tmp_path, "clone", "-q", str(origin), str(far))
    code = origin / "agents" / "__init__.py"
    text, changed = re.subn(r'(?m)^__version__\s*=.*$', f'__version__ = "{NEW_VERSION}"', code.read_text("utf-8"))
    assert changed == 1
    code.write_text(text, encoding="utf-8")
    git(origin, "commit", "-q", "-am", "new version")

    (far / ".venv").symlink_to(sys.prefix, target_is_directory=True)
    # Approved work waits for a round of a minute by default; the shortest one keeps the test short.
    subprocess.run([str(far / ".venv/bin/python"), "-c", "from agents.core import settings_db as s; s.init_db(); "
                    "s.put_category('system', {'autonomy_tick': 15})"], cwd=far, check=True, capture_output=True,
                   env={"PATH": os.environ["PATH"], "HOME": str(tmp_path), "PYTHONDONTWRITEBYTECODE": "1"})
    (far / ".env").write_text(f"JARVIS_ADMIN_TOKEN={KEY}\nJARVIS_USER_TOKEN={KEY}-user\n", encoding="utf-8")
    owner_home = tmp_path / "owner-home"
    owner_home.mkdir()
    server = h176_ssh.Sshd(tmp_path / "ssh", SetEnv=f"HOME={owner_home} HF_HUB_OFFLINE=1 PYTHONDONTWRITEBYTECODE=1 "
                                                    # a build machine may itself be a container
                                                    "JARVIS_CONTAINER=none")
    server.start()
    server.far, server.home, server.new = far, owner_home, git(origin, "rev-parse", "HEAD")
    server.old = git(far, "rev-parse", "HEAD")
    try:
        yield server
    finally:
        h176_ssh.end_programs_of(far)
        server.stop()


def until(what, seconds: float = 90.0):
    end = time.monotonic() + seconds
    while not (seen := what()):
        assert time.monotonic() < end, "it did not happen in time"
        time.sleep(0.25)
    return seen


def accept(hub, row, task: int) -> None:  # noqa: F811
    """What the owner presses in a window that is open on the far hub."""
    said = hub.post(far_path(row, f"/autonomy/tasks/{task}/decision"), json={"action": "accept"})
    assert said.status_code == 200, said.text


def test_a_remote_hub_is_started_driven_and_updated_over_a_real_ssh_connection(hub, machine):  # noqa: F811
    port = h176_ssh.free_port()
    row = add(hub, kind="ssh", label="Workstation", token=KEY,
              ssh=machine.gateway(port, hub_dir=str(machine.far)))
    legs = hub.post(f"{GW}/{row['id']}/test").json()["legs"]
    assert legs[0]["code"] == "hub_not_running", legs

    # start: the hub comes up in its own installation, and the gateway passes its test
    log = machine.home / ".local/state/nerva" / f"hub-{port}.log"
    started = hub.post(f"{GW}/{row['id']}/start")
    assert started.status_code == 200, (started.text, log.exists() and log.read_text()[-3000:])
    assert started.json()["state"] == "started" and started.json()["ok"] is True
    assert hub.post(f"{GW}/{row['id']}/start").json()["state"] == "running", "a second press starts nothing"

    # drive: a conversation turn runs there and is kept there
    said = hub.post(far_path(row, "/chat"), json={"message": "/version"})
    assert said.status_code == 200, said.text
    assert said.json()["reply"].startswith("Nerva ") and NEW_VERSION not in said.json()["reply"]
    kept = hub.get(far_path(row, "/sessions")).text
    assert said.json()["session_id"] in kept

    # the far hub trusts nothing yet, so nothing can be asked of it
    refused = hub.post(f"{GW}/{row['id']}/update", json={"to": machine.new})
    assert (refused.status_code, refused.json()["error"]) == (409, "update_refused"), refused.text
    assert "no_trust_configured" in refused.json()["message"]
    trust = hub.post(far_path(row, "/api/admin/ops/update/trust"), json={"mode": "pinned", "commit": machine.new})
    assert trust.status_code == 202, trust.text
    accept(hub, row, trust.json()["task_id"])
    until(lambda: hub.get(far_path(row, "/api/admin/ops/update/receipts")).json()["trust"]["configured"])

    # update: the far hub is asked for exactly the commit that was shown, and asks its owner
    plan = hub.post(f"{GW}/{row['id']}/update/check").json()["plan"]
    assert plan["refused"] == [], plan
    assert (plan["from"], plan["to"], plan["to_version"]) == (machine.old, machine.new, NEW_VERSION), plan
    assert plan["can_apply"] is True and plan["fetch"] == "ok", plan
    asked = hub.post(f"{GW}/{row['id']}/update", json={"to": machine.new}).json()["update"]
    assert asked["phase"] == "waiting"
    assert git(machine.far, "rev-parse", "HEAD") == machine.old, "nothing changes before the approval"

    accept(hub, row, asked["task_id"])

    def ended():
        now = hub.get(f"{GW}/updates").json()["updates"][0]
        return now if now["phase"] == "done" else None

    done = until(ended, 150)
    assert done["result"] == "updated", (done, log.read_text()[-3000:])
    assert done["receipt"]["result"] == "verified"
    assert [(line["label"], line["state"]) for line in done["restored"]] == [("Workstation", "restored")]
    now = hub.get(far_path(row, "/api/admin/ops/update")).json()
    assert now["version"] == NEW_VERSION and machine.new.startswith(now["commit"])
    assert "Accepted publickey" in machine.log()
