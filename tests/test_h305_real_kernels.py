"""H305, H540 against the real things: OpenSSH on loopback, a real Docker daemon, and the hub's own chat turn in front.

Runs only in the Docker lane of CI (RUN_SANDBOX_ISOLATION=1). There a missing daemon, image or SSH server fails: a
skip would hide that the lane proves nothing."""
from __future__ import annotations

import json
import os
import subprocess

import pytest

from agents.core import estop, remote_kernel, settings_db
from tests import h176_ssh
from tests.h305_remote import MACHINE, booted, call, eventually
from tests.platform_marks import ssh_forward_posix

pytestmark = [ssh_forward_posix, pytest.mark.skipif(
    os.environ.get("RUN_SANDBOX_ISOLATION") != "1",
    reason="real containers run only in the dedicated Docker CI lane (set RUN_SANDBOX_ISOLATION=1)")]

#: What the closed container must refuse, asked from inside.
PROBE = """
import os, socket
def tried(act):
    try:
        act()
        return "yes"
    except OSError:
        return "no"
print("network", tried(lambda: socket.create_connection(("1.1.1.1", 53), timeout=2)))
print("root", tried(lambda: open("/escape", "w")), "tmp", tried(lambda: open("here.txt", "w")), os.getcwd())
print("docker", os.path.exists("/var/run/docker.sock"), "names", sorted(n for n in os.environ if "KEY" in n or "SSH" in n))
print("caps", next(line.split()[1] for line in open("/proc/self/status") if line.startswith("CapEff")))
os.kill(1, 9)
print("still here", len(os.listdir("/sys/class/net")))
"""
SEEN = ["network no", "root no tmp yes /tmp", "docker False names []", "caps 0000000000000000", "still here 1"]


def docker(*words) -> str:
    done = subprocess.run(["docker", *words], capture_output=True, text=True, timeout=60)
    assert done.returncode == 0, done.stderr
    return done.stdout


def containers() -> list[str]:
    return sorted(docker("ps", "-a", "--filter", "name=nerva-kernel-", "--format", "{{.Names}}").split())


@pytest.fixture(scope="module")
def world(tmp_path_factory):
    image = os.environ.get("JARVIS_ACQUISITION_SANDBOX_IMAGE", "")
    assert "@sha256:" in image, "the Docker lane must name its image by digest"
    assert h176_ssh.missing() == "" and docker("version", "--format", "{{.Server.Version}}").strip()
    home = tmp_path_factory.mktemp("h305r").resolve()
    more = {"SetEnv": f"DOCKER_HOST={os.environ['DOCKER_HOST']}"} if os.environ.get("DOCKER_HOST") else {}
    server = h176_ssh.Sshd(home / "sshd", **more).start()
    row = {"user": server.user, "hostname": "127.0.0.1", "port": server.port, "identity_file": str(server.key), "roots": ["/"]}
    pinned = f"[127.0.0.1]:{server.port} {server.host_key}\n"
    try:
        with booted(home, row=row, known_hosts=pinned, image=image) as hub:
            hub.server, hub.pinned, hub.home = server, pinned, home
            yield hub
    finally:
        server.stop()


@pytest.fixture(autouse=True)
def fresh(world, request):
    world.chat = f"h305r-{request.node.name[:40]}"
    world.on_loop(world.orch.new_session, world.chat)
    yield
    estop.disengage()
    world.on_loop(world.orch.session_kernels.shutdown)
    assert containers() == []


def logins(hub) -> int:
    return hub.server.log().count("Accepted publickey")


def test_execute_code_keeps_state_on_an_approved_remote_docker_host(world):
    before = logins(world)
    card = world.ask_code("x = 41")
    assert logins(world) == before and containers() == []                     # nothing before the yes
    ran = world.approve(card)
    assert ran["ok"] is True and ran["machine"] == MACHINE, ran
    later = world.run("print(x + 1)")
    assert later["stdout"] == "42\n" and later["continuity"] == "continued", later
    (name,) = containers()
    found = json.loads(docker("inspect", name))[0]
    host = found["HostConfig"]
    assert (host["NetworkMode"], host["ReadonlyRootfs"], host["CapDrop"], host["Privileged"]) == ("none", True, ["ALL"], False)
    assert host["Memory"] == host["MemorySwap"] == 256 * 1024 * 1024 and host["PidsLimit"] == 64 and found["Mounts"] == []
    assert not [entry for entry in found["Config"]["Env"] if "H305" in entry]
    seen = world.run(PROBE)
    assert seen["stdout"].splitlines() == SEEN, seen

    (world.root / "far.txt").write_text("from the hub\n", encoding="utf-8")
    asked = world.run("from jarvis_tools import file_read, file_write\n"
                      "print(file_read('far.txt')['result']['content'].strip(), file_write('new.txt', 'x')['reason'])")
    assert asked["stdout"] == "from the hub approval_required\n" and not (world.root / "new.txt").exists()
    much = world.run("print('a' * 60000 + 'MIDDLE' + 'z' * 60000)")
    assert len(much["stdout"].encode()) < 60_000 and much["stdout_bytes"] == 120_007

    assert world.answers(call("print(1)", reset=True)) == [] and containers() == []


def test_the_stop_switch_and_a_lost_machine_leave_no_container(world, monkeypatch):
    world.begin()
    (handle,) = [record.handle for record in world.orch.session_kernels._records.values()]
    handle.cell_seconds = 2.0
    assert world.run("while True: pass")["reason"] == "timed_out" and containers() == []

    world.begin()
    estop.engage("test")
    assert world.run("print(1)")["ok"] is False and containers() == []
    estop.disengage()

    # The machine cannot be reached any more: the container ends by itself.
    monkeypatch.setattr(remote_kernel, "REMOTE_WORKER_SOURCE", remote_kernel.REMOTE_WORKER_SOURCE.replace("+ 120", "+ 4"))
    world.begin("import threading, time\nthreading.Thread(target=time.sleep, args=(300,)).start()")
    assert len(containers()) == 1
    eventually(lambda: containers() == [], 30)


def test_another_host_key_or_a_missing_image_is_refused_and_runs_nowhere(world):
    card = world.ask_code("print(1)")
    known = world.home / "known_hosts"
    known.write_text(f"[127.0.0.1]:{world.server.port} {h176_ssh.make_key(world.home / 'other')}\n", encoding="ascii")
    try:
        ran = world.approve(card)
    finally:
        known.write_text(world.pinned, encoding="ascii")
        (world.home / "other").unlink()
    assert ran["reason"] == "machine_unreachable" and "another host key" in ran["detail"], ran

    remote = world.orch.tool_rpc._tools["execute_code_run"]["handler"].__self__
    backend, image = world.orch.session_kernels._backend.remote, remote.image
    absent = "nerva-not-there@sha256:" + "0" * 64
    argv = backend._argv
    try:
        remote.image = backend.image = absent
        backend._argv = remote_kernel.docker_kernel_argv(absent)
        ran = world.approve(world.ask_code("print(1)"))
    finally:
        remote.image, backend.image, backend._argv = image, image, argv
    assert ran["reason"] == "remote_image_missing" and f"docker pull {absent}" in ran["detail"], ran


def test_the_same_tool_on_the_daemon_of_this_computer(world):
    """The twin: no machine named, so the session runs in Docker here, after the same question to the owner."""
    settings_db.put_category("llm", {"execute_code_target": ""})
    world.orch.load_runtime_settings()
    try:
        assert world.orch.sandbox.active_backend() == "docker"
        card = world.ask_code("x = 41")
        assert containers() == []
        first = world.approve(card)
        assert first["ok"] is True and first["continuity"] == "new" and "machine" not in first, first
        assert world.run("print(x + 1)")["stdout"] == "42\n"
        assert "machine" not in world.status()[0] and len(containers()) == 1
        seen = world.run(PROBE)["stdout"].splitlines()
        assert seen[:1] + seen[2:4] == SEEN[:1] + SEEN[2:4], seen
        (world.root / "far.txt").write_text("from the hub\n", encoding="utf-8")
        asked = world.run("from jarvis_tools import file_read, file_write\n"
                          "print(file_read('far.txt')['result']['content'].strip(), file_write('new.txt', 'x')['reason'])")
        assert asked["stdout"] == "from the hub approval_required\n", asked
        prints = world.run("for n in range(1000):\n    print(n)")
        assert prints["ok"] is True and "999" in prints["stdout"], prints
        fresh = world.approve(world.ask_code("print('x' in globals())", reset=True))
        assert fresh["stdout"] == "False\n" and fresh["state_lost"] is True and len(containers()) == 1

        # Without sessions each script is a question of its own, and its container is gone with it.
        settings_db.put_category("llm", {"execute_code_sessions": False})
        world.orch.load_runtime_settings()
        world.on_loop(world.orch.session_kernels.shutdown)
        card = world.ask_code("from jarvis_tools import file_read\nprint(6 * 7, file_read('far.txt')['ok'])")
        assert world.orch.autonomy_queue.get(card).payload["args"]["covers"] == "once"
        once = world.approve(card)
        assert once["stdout"] == "42 True\n" and once["exit_code"] == 0, once
        world.ask_code("print(1)")
    finally:
        settings_db.put_category("llm", {"execute_code_target": MACHINE, "execute_code_sessions": True})
        world.orch.load_runtime_settings()
