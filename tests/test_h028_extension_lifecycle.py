"""H028: a reviewed extension package is installed, inspected, updated and removed with ``nerva``.

Everything here goes through the command line and the hub's own routes, over the real stores and
the real promotion path; ``tests/support/extension_rig.py`` says what stands in for what.
"""
from __future__ import annotations

import asyncio
import json

import pytest

from agents.core.extensions.capabilities import CAPABILITY_REGISTRY
from tests.support.extension_rig import ADMIN, DESCRIPTOR, SOURCE, TEST, Rig, author

COMMANDS_SOURCE = SOURCE.replace('"commands": []', '"commands": ["boat_report"]') + '''

def command(name, args):
    return "Report for " + args
'''
V2 = {**DESCRIPTOR, "version": "1.3.0", "capabilities": ["tools", "commands"], "commands": ["boat_report"]}


@pytest.fixture
def rig(tmp_path, monkeypatch):
    made = Rig(tmp_path, monkeypatch)
    yield made
    made.close()


def _installed(rig, folder, *, active=True):
    assert rig.nerva("install", folder).code == 0
    assert rig.accept()["status"] == "installed"
    if active:
        ident = json.loads((folder / "extension.json").read_text())["id"]
        assert rig.nerva("consent", ident, "--yes").code == 0
        done = rig.nerva("activate", ident)
        assert done.code == 0, done.all


def test_a_reviewed_package_is_installed_inspected_updated_and_removed_from_the_cli(tmp_path, rig):
    _installed(rig, author(tmp_path))
    assert rig.call("boats.summarize", {"text": "hi"})["result"] == {"summary": "hi"}

    shown = rig.nerva("show", "boats")
    assert shown.code == 0, shown.all
    assert "boats 1.2.0" in shown.out and "signed by this hub" in shown.out
    assert CAPABILITY_REGISTRY["tools"].risk in shown.out
    detail = json.loads(rig.nerva("show", "boats", "--json").out)
    assert detail["signed"] is True and detail["active"] is True and detail["callable_tools"] == ["boats.summarize"]
    assert [(row["id"], row["granted"]) for row in detail["declared"]["capabilities"]] == [("tools", True)]
    assert detail["provenance"] == {"kind": "directory"} and detail["descriptor"] == DESCRIPTOR

    newer = author(tmp_path, "newer", descriptor=V2, source=COMMANDS_SOURCE)
    asked = rig.nerva("update", "boats", newer)
    assert asked.code == 0 and "1.2.0" in asked.out and "1.3.0" in asked.out
    assert "boats 1.2.0" in rig.tasks[2]["payload"]["preview"]["replaces"]
    assert rig.call("boats.summarize", {"text": "still"})["ok"] is True       # the card decides, not the request
    assert rig.accept()["version"] == "1.3.0"
    # The new code runs only after the owner agreed to what it declares now.
    assert not rig.rpc.allows("boats.summarize")
    detail = json.loads(rig.nerva("show", "boats", "--json").out)
    assert detail["version"] == "1.3.0" and detail["active"] is False and detail["consent"]["consent"] == "changed"
    assert [row["granted"] for row in detail["declared"]["capabilities"]] == [False, False]
    assert [row["version"] for row in detail["versions"]] == ["1.2.0", "1.3.0"]
    assert rig.nerva("activate", "boats").code == 1
    assert rig.nerva("consent", "boats", "--decline", "commands", "--yes").code == 0
    assert rig.nerva("activate", "boats").code == 0
    detail = json.loads(rig.nerva("show", "boats", "--json").out)
    assert [(row["id"], row["granted"]) for row in detail["declared"]["capabilities"]] == [
        ("commands", False), ("tools", True)]
    assert rig.hints() == ("boats",)

    unsaid = rig.nerva("remove", "boats")                       # no terminal and no --yes: nothing goes
    assert unsaid.code == 1 and "--yes" in unsaid.err and rig.packages.get("boats") is not None
    assert rig.nerva("remove", "boats", answer="n\n").code == 1 and rig.packages.get("boats") is not None
    gone = rig.nerva("remove", "boats", answer="y\n")
    assert gone.code == 0 and "1.2.0" in gone.out and "1.3.0" in gone.out, gone.all
    assert rig.package_files() == [] and rig.packages.list_records(include_retained=True) == []
    assert rig.consents() == () and rig.hints() == () and not rig.rpc.allows("boats.summarize")
    assert list((tmp_path / "home").rglob("descriptors/*.json")) == []
    after = rig.nerva("show", "boats")
    assert after.code == 1 and "not installed" in after.err
    again = rig.nerva("remove", "boats", "--yes")
    assert again.code == 1 and "not installed" in again.err
    # The same package can come back, and starts from nothing: no old agreement, no old version.
    _installed(rig, tmp_path / "boats", active=False)
    assert rig.nerva("activate", "boats").code == 1


def test_an_update_is_a_newer_version_of_what_is_installed(tmp_path, rig):
    folder = author(tmp_path)
    missing = rig.nerva("update", "boats", folder)
    assert missing.code == 1 and "not installed" in missing.err and rig.tasks == {}
    _installed(rig, folder, active=False)
    runs = len(rig.runner.runs)
    same = rig.nerva("update", "boats", folder)
    assert same.code == 1 and "exactly what is installed" in same.err
    for name, descriptor in (("older", {**DESCRIPTOR, "version": "1.1.9"}), ("pre", {**DESCRIPTOR, "version": "1.2.0-rc.1"}),
                             ("edited", DESCRIPTOR)):
        told = rig.nerva("update", "boats", author(tmp_path, name, descriptor=descriptor, source=SOURCE + "\n# x\n"))
        assert told.code == 1 and "1.2.0" in told.err and "newer" in told.err, name
    other = rig.nerva("update", "boats", author(tmp_path, "tides", descriptor={**DESCRIPTOR, "id": "tides"}))
    assert other.code == 1 and "tides" in other.err
    assert len(rig.runner.runs) == runs and len(rig.tasks) == 1               # refused before any container
    # An install that names an older version stays possible: the card says what it replaces.
    assert rig.nerva("install", tmp_path / "older").code == 0


def test_remove_closes_the_waiting_card_and_refuses_what_another_extension_needs(tmp_path, rig):
    _installed(rig, author(tmp_path))
    needs = {**DESCRIPTOR, "id": "tides", "tools": ["forecast"], "requires": {"extensions": {"boats": "1.2.0"}, "python": {}}}
    _installed(rig, author(tmp_path, "tides", descriptor=needs, source=SOURCE.replace("boats.", "tides.").replace("summarize", "forecast"),
                           test=TEST.replace("boats.", "tides.").replace("summarize\"", "forecast\"")), active=False)
    refused = rig.nerva("remove", "boats", "--yes")
    assert refused.code == 1 and "tides" in refused.err
    assert rig.call("boats.summarize", {"text": "x"})["ok"] is True and rig.consents() == ("boats",)
    assert rig.nerva("remove", "tides", "--yes").code == 0

    assert rig.nerva("update", "boats", author(tmp_path, "newer", descriptor=V2, source=COMMANDS_SOURCE)).code == 0
    card = len(rig.tasks)
    gone = rig.nerva("remove", "boats", "--yes")
    assert gone.code == 0 and f"#{card}" in gone.out
    late = rig.accept(card)
    assert late == {"status": "refused", "reason": "card_removed"} and rig.packages.get("boats") is None
    # One that was only asked for so far: the same command takes the request back.
    assert rig.nerva("install", tmp_path / "boats").code == 0
    assert rig.nerva("remove", "boats", "--yes").code == 0
    assert rig.accept()["reason"] == "card_removed" and rig.packages.get("boats") is None
    assert list((tmp_path / "home").rglob("descriptors/*.json")) == []


def test_remove_during_an_in_flight_call_and_after_a_crash_leaves_nothing_callable(tmp_path, rig, monkeypatch):
    _installed(rig, author(tmp_path))

    async def while_it_runs():
        started, held = asyncio.Event(), asyncio.Event()

        async def slow(_command, *, container_name):
            started.set()
            await held.wait()

        rig.runtime.runner = type("Slow", (), {"run": staticmethod(slow)})()
        call = asyncio.create_task(rig.rpc.handle({"tool": "boats.summarize", "args": {"text": "late"}}))
        await started.wait()
        reply = await asyncio.to_thread(rig.http.delete, "/api/plugins/extension-packages/boats", headers=ADMIN)
        return reply, await asyncio.gather(call, return_exceptions=True)

    # The disk refuses once, in the middle: what can run is gone already, and the answer says it is not finished.
    real, broken = rig.packages.remove_all, [True]

    def once(name):
        if broken.pop() if broken else False:
            raise OSError("disk")
        return real(name)

    monkeypatch.setattr(rig.packages, "remove_all", once)
    reply, [late] = rig.run(while_it_runs)
    assert reply.status_code == 503 and reply.json()["reason"] == "remove_incomplete"
    assert isinstance(late, BaseException) or late.get("ok") is not True
    assert not rig.rpc.allows("boats.summarize") and rig.consents() == () and rig.hints() == ()
    again = rig.nerva("remove", "boats", "--yes")
    assert again.code == 0 and rig.package_files() == [] and rig.packages.list_records(include_retained=True) == []
    rig.restart()
    assert rig.nerva("show", "boats").code == 1 and not rig.rpc.allows("boats.summarize")


def test_a_removal_that_a_store_interrupts_is_finished_by_the_same_command(tmp_path, rig, monkeypatch):
    _installed(rig, author(tmp_path))
    artifact = rig.packages.get("boats").manifest["artifact_id"]
    real, broken = rig.market.remove_acquired_package, [True]

    def once(name):
        if broken and broken.pop():
            raise OSError("locked")
        return real(name)

    monkeypatch.setattr(rig.market, "remove_acquired_package", once)
    told = rig.nerva("remove", "boats", "--yes")
    assert told.code == 1 and "Ask again" in told.err and not rig.rpc.allows("boats.summarize")
    assert rig.nerva("remove", "boats", "--yes").code == 0 and rig.package_files() == []
    assert real("boats") is False                                              # its row in the list is gone as well
    assert rig.broker.quarantine.get_record(artifact).status == "revoked"


def test_a_declined_card_is_not_said_to_wait_and_a_preview_of_a_folder_asks_for_nothing(tmp_path, rig):
    _installed(rig, author(tmp_path))
    newer = author(tmp_path, "newer", descriptor=V2, source=COMMANDS_SOURCE)
    for option in (("--preview",), ("--ref", "main")):
        told = rig.nerva("update", "boats", newer, *option)
        assert told.code == 1 and "Git address" in told.err and len(rig.tasks) == 1, option
    assert rig.nerva("update", "boats", newer).code == 0
    assert "#2 waits" in rig.nerva("show", "boats").out and "#2 waits" in rig.nerva("show").out
    rig.closed.add(2)                                                          # the owner said no
    assert "waits" not in rig.nerva("show", "boats").out + rig.nerva("show").out


def test_what_a_removed_package_left_behind_is_shown_and_can_be_cleared(tmp_path, rig):
    """An agreement or a restart hint without its package: ``nerva extensions show`` names it, and
    ``remove`` clears it. A package from before Nerva kept descriptors can still be removed."""
    _installed(rig, author(tmp_path))
    rig.run(rig.broker.rollback, "boats")              # the older way out takes the package alone
    listed = rig.nerva("show")
    assert "boats" in listed.out and "left over" in listed.out
    assert rig.nerva("remove", "boats", "--yes").code == 0 and rig.consents() == () and rig.hints() == ()
    assert "left over" not in rig.nerva("show").out

    _installed(rig, tmp_path / "boats", active=False)
    for kept in (tmp_path / "home").rglob("descriptors/*.json"):
        kept.write_text("{}")
    told = rig.nerva("show", "boats")
    assert told.code == 0 and "extension.json" in told.out
    assert rig.nerva("consent", "boats", "--yes").code == 1
    assert rig.nerva("remove", "boats", "--yes").code == 0 and rig.package_files() == []


def test_only_the_owner_reads_and_removes_and_a_generated_tool_is_left_to_its_own_page(tmp_path, rig):
    _installed(rig, author(tmp_path))
    guest = {"X-User-Token": "u"}
    for method, path in (("GET", ""), ("GET", "/boats"), ("DELETE", "/boats")):
        assert rig.http.request(method, "/api/plugins/extension-packages" + path, headers=guest).status_code in (401, 403)
    crossed = rig.http.delete("/api/plugins/extension-packages/boats", headers={**ADMIN, "sec-fetch-site": "cross-site"})
    assert crossed.status_code == 403
    for name in ("Boats", "..", "a" * 65, "%2e%2e%2fsigning"):
        assert rig.http.delete(f"/api/plugins/extension-packages/{name}", headers=ADMIN).status_code in (404, 405, 422)
    moved = rig.http.delete("/api/plugins/extension-packages/boats?package_hash=" + "0" * 64, headers=ADMIN)
    assert moved.status_code == 409 and rig.packages.get("boats") is not None
    record = rig.packages.get("boats")
    rig.packages._commit([type(record)(**{**{k: getattr(record, k) for k in record.__slots__},
                                          "manifest": {**record.manifest, "model_route": "strict-local"}})])
    refused = rig.nerva("remove", "boats", "--yes")
    assert refused.code == 1 and "Acquisition" in refused.err and rig.packages.get("boats") is not None
