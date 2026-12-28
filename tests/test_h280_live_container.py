"""H280 against a real Docker daemon: it holds a container to the limits, and a session that was killed goes on.

Runs in the Docker lane of CI (``RUN_SANDBOX_ISOLATION=1``), like ``test_sandbox_isolation.py``. What the hub
does around the container is in ``test_h280_target_limits.py``, which needs no Docker.
"""
from __future__ import annotations

import os
import subprocess
import time
from types import SimpleNamespace

import pytest

from agents.core.environments import (
    GovernedTargetRunner,
    TargetRegistry,
    TerminalTarget,
    docker_session,
)
from agents.core.environments.target_limits import TargetLimits
from agents.core.sandbox import Sandbox

pytestmark = pytest.mark.skipif(
    os.environ.get("RUN_SANDBOX_ISOLATION") != "1",
    reason="sandbox containment runs only in the dedicated Docker CI lane (set RUN_SANDBOX_ISOLATION=1)",
)
IMAGE = os.environ.get("JARVIS_ACQUISITION_SANDBOX_IMAGE") or "python:3.12-slim"


class Box:
    def __init__(self, folder, **limits) -> None:
        self.sandbox = Sandbox(docker_image=IMAGE, timeout=60)
        if self.sandbox.active_backend() != "docker":
            pytest.fail("the Docker lane has no Docker")
        self.sessions = docker_session.DockerSessions(folder / "sessions")
        self.runner = GovernedTargetRunner(TargetRegistry([TerminalTarget(
            "box", "docker", True, frozenset({"*"}), frozenset({"terminal.exec"}), limits=TargetLimits(**limits))]),
            self.sandbox, processes=SimpleNamespace(containers=self.sessions))

    async def __call__(self, command: str) -> dict:
        return await self.runner.run(target="box", agent="jarvis", command=command)

    @property
    def container(self) -> str:
        return self.sessions.stored("box")["container"]


@pytest.fixture(autouse=True)
def _wanted(monkeypatch):
    """The owner's settings name no ``box``, so nothing but the test ends its session."""
    monkeypatch.setattr(docker_session, "_BETWEEN_SECONDS", 3600)


def _docker(*words: str) -> str:
    return subprocess.run(["docker", *words], capture_output=True, text=True, timeout=60, check=False).stdout.strip()


async def test_a_container_of_one_command_is_held_to_memory_and_processes(tmp_path):
    box = Box(tmp_path, memory_mb=32, processes=8, cpus=1)
    hog = await box("tail /dev/zero")
    assert (hog["ok"], hog["reason"], hog["exit_code"]) == (False, "killed", 137), hog
    many = await box("i=0; while [ $i -lt 30 ]; do sleep 5 & i=$((i+1)); done; wait")
    assert many["ok"] is False or "can't fork" in many["stderr"] or "Cannot fork" in many["stderr"], many


async def test_a_killed_session_goes_on_and_is_held_to_its_limits(tmp_path):
    box = Box(tmp_path, session=True, memory_mb=48, processes=16, storage_mb=4)
    try:
        first = await box("echo kept > note; (sleep 300 &) ; cat note")
        assert first["ok"] is True and first["stdout"] == "kept\n", first
        assert _docker("inspect", "-f", "{{.HostConfig.Memory}} {{.HostConfig.PidsLimit}} {{.HostConfig.NetworkMode}} "
                       "{{.HostConfig.ReadonlyRootfs}}", box.container) == f"{48 * 1024 * 1024} 16 none true"
        sleepers = "cat /proc/[0-9]*/cmdline | tr '\\0' ' ' | grep -c 'sleep 30[0]'"       # the image has no ps
        assert (await box(sleepers))["stdout"] == "1\n"
        _docker("kill", box.container)
        after = await box(f"cat note; {sleepers}; id -u")
        assert after["session"]["recovered"] is True and after["session"]["container"] == 2, after
        assert after["stdout"].split() == ["kept", "0", str(os.getuid())]

        hog = await box("tail /dev/zero")
        assert hog["reason"] == "memory_limit" and "48 MB" in hog["detail"], hog
        one = await box("dd if=/dev/zero of=big bs=1M count=20")
        assert one["ok"] is False and (box.sessions.files("box") / "big").stat().st_size <= 4 * 1024 * 1024
        many = await box("rm big; for n in 1 2 3 4 5 6; do dd if=/dev/zero of=part$n bs=1M count=1; done; sleep 20")
        assert many["reason"] == "storage_limit" and _docker("ps", "-aq", "--filter", f"name={box.container}") == ""
        assert (await box("rm part*; ls"))["stdout"] == "note\n"
        assert (await box("echo x > /etc/x"))["ok"] is False
    finally:
        await box.sessions.end("box", files=True)
    assert _docker("ps", "-aq", "--filter", f"label={docker_session.LABEL}=box") == ""


async def test_a_session_ends_with_its_lifetime_without_the_hub(tmp_path, monkeypatch):
    monkeypatch.setattr(docker_session, "SESSION_MINUTES", 0.1)
    box = Box(tmp_path, session=True)
    try:
        assert (await box("echo kept > note"))["ok"] is True
        name = box.container
        cut = await box("sleep 30")
        assert cut["reason"] == "lifetime_limit", cut
        assert _docker("ps", "-q", "--filter", f"name={name}") == ""
        after = await box("cat note")
        assert after["stdout"] == "kept\n" and after["session"]["container"] == 1 and box.container != name
    finally:
        await box.sessions.end("box", files=True)


async def test_a_command_past_its_time_is_gone_from_the_container_too(tmp_path):
    box = Box(tmp_path, session=True, timeout_s=2)
    try:
        await box("true")
        began = time.monotonic()
        assert (await box("(while true; do date >> ticks; sleep 0.2; done)"))["reason"] == "timeout"
        assert time.monotonic() - began < 30
        size = (box.sessions.files("box") / "ticks").stat().st_size
        time.sleep(1)
        assert (box.sessions.files("box") / "ticks").stat().st_size == size
    finally:
        await box.sessions.end("box", files=True)
