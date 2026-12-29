"""H176 — the SSH connection of a gateway against OpenSSH's own server: what fails is named for
what it is, a connection that died is made again, and starting a hub reports what is missing.

Skipped, with the reason, only where OpenSSH is not installed.
"""
from __future__ import annotations

import os
import time

import pytest

from tests import h176_ssh
from tests.test_h175_gateways import (  # noqa: F401 - fixtures
    GW,
    add,
    controls,
    far,
    far_path,
    home,
    hub,
    passing,
)

pytestmark = [pytest.mark.enable_socket,
              pytest.mark.skipif(bool(h176_ssh.missing()), reason=h176_ssh.missing() or "-")]


@pytest.fixture
def sshd(tmp_path):
    server = h176_ssh.Sshd(tmp_path / "ssh").start()
    yield server
    server.stop()


def reach(hub, row):  # noqa: F811
    leg = hub.post(f"{GW}/{row['id']}/test").json()["legs"][0]
    return "ok" if leg["ok"] else leg["code"]


def test_each_way_the_connection_can_fail_has_its_own_name(hub, far, sshd, tmp_path):  # noqa: F811
    good = sshd.gateway(far.port)
    stranger = tmp_path / "stranger"
    h176_ssh.make_key(stranger)
    other_host = h176_ssh.make_key(tmp_path / "other-host")
    cases = {
        "ok": good,
        "hub_not_running": {**good, "hub_port": h176_ssh.free_port()},
        "ssh_host_key_changed": {**good, "host_key": other_host},
        "ssh_host_key": {**good, "host_key": ""},                  # never trusted on first use
        "ssh_refused": {**good, "identity_file": str(stranger)},
        "ssh_unreachable": {**good, "port": h176_ssh.free_port()},
    }
    seen = {}
    for code, ssh in cases.items():
        row = add(hub, kind="ssh", label=code, ssh=ssh)
        seen[code] = reach(hub, row)
        hub.delete(f"{GW}/{row['id']}")
    assert seen == {code: code for code in cases}
    assert len(far.seen) == 2, "only the good one got as far as signing in"


def test_a_server_that_forbids_forwarding_is_named(hub, far, tmp_path):  # noqa: F811
    server = h176_ssh.Sshd(tmp_path / "ssh", AllowTcpForwarding="no").start()
    try:
        assert reach(hub, add(hub, kind="ssh", ssh=server.gateway(far.port))) == "ssh_no_forward"
    finally:
        server.stop()


def test_a_connection_that_ended_is_made_again_for_the_next_request(hub, far, sshd):  # noqa: F811
    row = passing(hub, kind="ssh", ssh=sshd.gateway(far.port))
    assert hub.get(far_path(row, "/api/x")).status_code == 200
    sshd.drop_sessions()
    end = time.monotonic() + 5
    while sshd._sessions() and time.monotonic() < end:
        time.sleep(0.02)
    time.sleep(0.2)
    assert hub.get(far_path(row, "/api/x")).status_code == 200


def test_a_connection_that_hangs_after_sleep_is_replaced_before_a_request_is_trusted_to_it(  # noqa: F811
        hub, far, sshd, monkeypatch):
    from agents.core import hub_gateway_link as links

    monkeypatch.setattr(links, "QUIET_SECONDS", 0.2)
    monkeypatch.setattr(links, "ALIVE_SECONDS", 0.5)
    row = passing(hub, kind="ssh", ssh=sshd.gateway(far.port))
    assert hub.post(far_path(row, "/api/x"), json={"n": 1}).status_code == 200
    sshd.freeze()
    time.sleep(0.3)
    started = time.monotonic()
    assert hub.post(far_path(row, "/api/x"), json={"n": 2}).status_code == 200
    assert time.monotonic() - started < 8
    sent = [body for method, _p, _h, body in far.seen if method == "POST"]
    assert len(sent) == 2, "the request itself was sent once"


def test_starting_a_hub_says_what_is_missing_there_and_runs_nothing(hub, sshd, tmp_path):  # noqa: F811
    empty, no_python = tmp_path / "an empty one", tmp_path / "no python"
    empty.mkdir()
    (no_python / "agents").mkdir(parents=True)
    (no_python / "agents" / "__init__.py").touch()
    (no_python / "serve.py").touch()
    for folder, says in ((tmp_path / "gone", "is not on that machine"), (empty, "does not hold"),
                         (no_python, "has no .venv")):
        row = add(hub, kind="ssh", label=folder.name,
                  ssh=sshd.gateway(h176_ssh.free_port(), hub_dir=str(folder)))
        said = hub.post(f"{GW}/{row['id']}/start")
        assert (said.status_code, said.json()["error"]) == (502, "start_refused"), said.text
        assert says in said.json()["message"]


def test_the_folder_and_profile_reach_the_far_shell_as_plain_words(hub, sshd, tmp_path, monkeypatch):  # noqa: F811
    """A folder name full of shell syntax starts the hub in that folder and runs nothing else."""
    from agents.core import hub_gateway_link as links

    monkeypatch.setattr(links, "BOOT_SECONDS", 1.0)
    folder = tmp_path / "a; touch ran && (b) *"
    (folder / "agents").mkdir(parents=True)
    (folder / "agents" / "__init__.py").touch()
    (folder / ".venv" / "bin").mkdir(parents=True)
    (folder / "serve.py").touch()
    python = folder / ".venv" / "bin" / "python"
    python.write_text('#!/bin/sh\nprintf "%s|" "$PWD" "$JARVIS_PORT" "$@" > called\n', encoding="utf-8")
    python.chmod(0o755)
    server_home = tmp_path / "server-home"
    server_home.mkdir()
    sshd.stop()
    sshd.options["SetEnv"] = f"HOME={server_home}"
    sshd.start()
    port = h176_ssh.free_port()
    for profile, wanted in (("", "-s|serve.py|"), ("work", f"-s|scripts/nerva.py|profile|start|work|--port|{port}|")):
        row = add(hub, kind="ssh", label="Odd" + profile,
                  ssh=sshd.gateway(port, hub_dir=str(folder), profile=profile))
        said = hub.post(f"{GW}/{row['id']}/start")
        assert said.json()["error"] == "start_silent", "a hub that never answers is not called started"
        assert (folder / "called").read_text(encoding="utf-8") == f"{folder}|{port}|{wanted}"
        hub.delete(f"{GW}/{row['id']}")
    assert not list(tmp_path.rglob("ran"))
    log = server_home / ".local/state/nerva" / f"hub-{port}.log"
    assert log.stat().st_mode & 0o077 == 0


async def test_the_governed_remote_terminal_works_against_a_real_server(sshd, tmp_path):
    """The other SSH code of the hub: exact words, exit code, pinned host key, time limit."""
    from agents.core.environments.ssh_transport import SshHost, SshTransport

    known = tmp_path / "known"
    known.write_text(f"[127.0.0.1]:{sshd.port} {' '.join(sshd.host_key.split()[:2])}\n", encoding="utf-8")
    host = SshHost("box", sshd.user, "127.0.0.1", sshd.port, str(sshd.key), (str(tmp_path),))
    wire = SshTransport({"box": host}, known_hosts=known)
    hostile = "a; touch ran $(touch ran) 'q' \"d\" *\\"
    said = await wire.run(["printf", "%s|", hostile, "é"], target="box")
    assert (said["stdout"], said["exit_code"]) == (f"{hostile}|é|", 0), said
    assert not (tmp_path / "ran").exists()
    assert (await wire.run(["pwd"], target="box"))["stdout"].strip() == os.path.realpath(tmp_path)
    assert (await wire.run(["false"], target="box"))["exit_code"] == 1
    slow = await wire.run(["sleep", "20"], target="box", timeout=1)
    assert slow["ok"] is False and "timeout" in str(slow)
    known.write_text(f"[127.0.0.1]:{sshd.port} {' '.join(h176_ssh.make_key(tmp_path / 'x').split()[:2])}\n",
                     encoding="utf-8")
    wrong = await wire.run(["true"], target="box")
    assert wrong["ok"] is False and wrong["reason"] == "ssh_error", wrong
