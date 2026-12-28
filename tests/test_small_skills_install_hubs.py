"""Small faults that reviewers met beside their own work: starting a hub behind a gateway while an
update waits there, and an update that was cut off before its restart."""
from __future__ import annotations

import time

import pytest

from agents.core import hub_update_apply
from tests import h176_ssh
from tests.test_h175_gateways import GW, controls, home, hub, passing  # noqa: F401 — fixtures
from tests.test_h176_ssh_connection import sshd  # noqa: F401 — fixture
from tests.test_h176_update_gateways import UpdatableHub, ask, quick, state, when  # noqa: F401 — fixtures
from tests.test_h624_interrupted_update import Killed, _tracked, checkout  # noqa: F401 — fixture
from tests.test_h624_update_apply import _accept, _head, _request_apply, upd  # noqa: F401 — fixture


@pytest.fixture
def started(monkeypatch):
    """What this hub would run on the other machine."""
    from agents.core import hub_gateway_link

    runs = []

    async def run(ssh_settings):
        runs.append(ssh_settings["hub_dir"])

    monkeypatch.setattr(hub_gateway_link, "_run_start", run)
    monkeypatch.setattr(hub_gateway_link, "BOOT_SECONDS", 0.2)
    return runs


@pytest.mark.skipif(bool(h176_ssh.missing()), reason=h176_ssh.missing() or "-")
@pytest.mark.enable_socket
@pytest.mark.parametrize("noticed", [False, True])
def test_no_second_hub_is_started_next_to_one_that_restarts_for_an_accepted_update(
        hub, sshd, started, monkeypatch, noticed):  # noqa: F811
    from agents.core import hub_gateway_updates as updates

    with UpdatableHub().serve() as far:
        row = passing(hub, kind="ssh", label="Main", ssh=sshd.gateway(far.port, hub_dir="~/nerva"))
        if not noticed:
            monkeypatch.setattr(updates, "LATER", 60.0)      # nobody looks again while this test runs
            monkeypatch.setattr(updates, "SOON", 60.0)
        assert ask(hub, row).json()["update"]["phase"] == "waiting"
    # Accepted there, and gone: this hub's record still says that the card waits.
    if noticed:
        # A look that was under way while the hub went may first say that it stopped answering.
        when(hub, row, lambda u: (u["trouble"] or {}).get("code") == "hub_not_running")
    assert state(hub, row)["phase"] == "waiting"
    for _press in range(2):
        said = hub.post(f"{GW}/{row['id']}/start")
        assert (said.status_code, said.json()["error"]) == (409, "away_for_update"), said.text
        assert "does not answer in 3 minutes, start it then" in said.json()["message"]
    assert started == []
    # What it says to do works: still away after that, it may be started.
    monkeypatch.setattr(updates, "RESTART_SECONDS", 0.05)
    time.sleep(0.1)
    hub.post(f"{GW}/{row['id']}/start")
    assert started == ["~/nerva"]


@pytest.mark.skipif(bool(h176_ssh.missing()), reason=h176_ssh.missing() or "-")
@pytest.mark.enable_socket
def test_start_finds_a_hub_that_is_back_before_this_hub_looked_again(hub, sshd, started, monkeypatch):  # noqa: F811
    from agents.core import hub_gateway_updates as updates

    monkeypatch.setattr(updates, "LATER", 60.0)      # nobody looks again while this test runs
    monkeypatch.setattr(updates, "SOON", 60.0)
    with UpdatableHub().serve() as far:
        row = passing(hub, kind="ssh", label="Main", ssh=sshd.gateway(far.port, hub_dir="~/nerva"))
        assert ask(hub, row).json()["update"]["phase"] == "waiting"
        away = {"code": "hub_not_running", "message": "", "since": time.time()}
        updates._save({**updates.record_of(row["id"]), "trouble": away})
        said = hub.post(f"{GW}/{row['id']}/start")
    assert (said.status_code, said.json().get("state")) == (200, "running"), said.text
    assert started == []


@pytest.mark.parametrize("phase", ["backed_up", "fast_forwarded", "dependencies_installed"])
def test_an_update_cut_off_before_its_restart_is_finished_offline_and_blocks_no_later_one(
        checkout, monkeypatch, phase):  # noqa: F811
    u, files = checkout, _tracked(checkout)
    queued = _request_apply(u, dirty_policy="stash")
    real = hub_update_apply._save_current

    def dies_after(record):
        real(record)
        if record["phase"] == phase:
            raise Killed

    with monkeypatch.context() as patched:
        patched.setattr(hub_update_apply, "_save_current", dies_after)
        with pytest.raises(Killed):
            _accept(u, queued["task_id"])
    assert hub_update_apply.current()["phase"] == phase
    hub_update_apply.rollback_offline()
    assert hub_update_apply.current() is None and _head(u) == u.before and _tracked(u) == files
    assert _request_apply(u, dirty_policy="stash")["task_id"] != queued["task_id"]
