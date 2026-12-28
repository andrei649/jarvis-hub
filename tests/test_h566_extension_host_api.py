"""H566: version 1 of the host API is published, and an extension written for it installs, gets only
what it declared, is refused for anything else, and goes away whole.

The extension is ``tests/fixtures/extensions/tidewatch``, kept as it was written for the version that
was first published. It goes through ``nerva`` and the hub's own routes; ``support/extension_rig.py``
says what stands in for what.
"""
from __future__ import annotations

import copy
import json
import shutil
from pathlib import Path

import pytest

from agents.core.commands import Principal
from agents.core.extensions import host_api
from agents.core.extensions.events import EXTENSION_EVENTS
from agents.core.observability.tool_events import ToolEventLog
from tests.support.extension_rig import Rig

ROOT = Path(__file__).resolve().parents[1]
PUBLISHED = ROOT / "docs" / "extension-host-api-v1.json"
#: The contract on the day it was published. This file is never edited.
FIRST = ROOT / "tests" / "fixtures" / "extension_host_api_v1_first.json"
TIDEWATCH = ROOT / "tests" / "fixtures" / "extensions" / "tidewatch"


def _read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def broken_promises(old: dict, new: dict) -> list[str]:
    """What an extension that relies on *old* loses under *new*. Additions are none."""
    lost = []

    def held(what, there):
        if not there:
            lost.append(what)

    held("api_version", old["api_version"] in new["supported_api_versions"])
    held("files", old["files"] == new["files"])
    known = {*old["descriptor"]["required"], *old["descriptor"]["optional"]}
    held("new required field", set(new["descriptor"]["required"]) <= set(old["descriptor"]["required"]))
    held("descriptor field", known <= {*new["descriptor"]["required"], *new["descriptor"]["optional"]})
    held("channel field", old["descriptor"]["channel_fields"] == new["descriptor"]["channel_fields"])
    for part in ("capabilities", "refusals"):
        held(part, old[part].items() <= new[part].items())
    for name, row in old["handlers"].items():
        held(f"handler {name}", new["handlers"].get(name, {}).get("arguments") == row["arguments"])
    for name, carried in old["events"].items():
        held(f"event {name}", set(carried) <= set(new["events"].get(name, ())))
    held("imports", set(old["imports"]) <= set(new["imports"]))
    for name, value in old["limits"].items():
        held(f"limit {name}", new["limits"].get(name, 0) >= value)
    return lost


@pytest.fixture
def rig(tmp_path, monkeypatch):
    made = Rig(tmp_path, monkeypatch)
    yield made
    made.close()
    EXTENSION_EVENTS.unbind()


def _emitted(rig, call, *args, **kwargs):
    """Something the hub does on its own loop, and every delivery it began."""
    async def go():
        call(*args, **kwargs)
        await EXTENSION_EVENTS.bus.drain()

    rig.run(go)


def test_an_extension_for_version_1_installs_with_what_it_declared_and_leaves_whole(tmp_path, rig):
    asked = rig.nerva("install", TIDEWATCH)
    assert asked.code == 0, asked.all
    assert not rig.packages.list_records() and rig.accept()["status"] == "installed"

    # Installed is not agreed to: it is shown with what it asks for, and nothing of it can be used.
    shown = json.loads(rig.nerva("show", "tidewatch", "--json").out)
    assert {row["id"]: row["granted"] for row in shown["declared"]["capabilities"]} == {
        "tools": False, "commands": False, "events.observe": False}
    assert shown["callable_tools"] == [] and rig.nerva("activate", "tidewatch").code == 1

    assert rig.nerva("consent", "tidewatch", "--yes").code == 0 and rig.nerva("activate", "tidewatch").code == 0
    assert rig.call("tidewatch.highest", {"levels": [2, 9, 4]})["result"] == {"tool": "tidewatch.highest", "highest": 9}
    owner = Principal(admin=True)
    said = rig.run(rig.acquisition.commands.dispatch, "/tide_report at noon", orch=rig.orch, principal=owner)
    assert said.reply == "tide_report: AT NOON"
    _emitted(rig, ToolEventLog().record, {"event": "tool_result", "tool": "calendar.read", "status": "ok",
                                            "result": "private words"})
    seen = rig.runner.inputs[-1]
    assert seen["event"] == "tool.completed" and list(seen["payload"]) == _read(PUBLISHED)["events"]["tool.completed"]
    assert (seen["payload"]["tool"], seen["payload"]["status"]) == ("calendar.read", "ok")
    assert "private words" not in json.dumps(rig.runner.inputs)
    assert rig.runner.runs[-1][1] == 0

    # What it did not declare does not reach it, and what it does wrong stays its own.
    runs = len(rig.runner.runs)
    _emitted(rig, EXTENSION_EVENTS.emit, "session.ended", session_id="s1")
    assert len(rig.runner.runs) == runs
    assert not rig.rpc.allows("tidewatch.lowest")
    assert rig.call("tidewatch.highest", {"levels": []})["ok"] is False
    assert rig.call("tidewatch.highest", {"levels": [1]})["ok"] is True

    assert rig.nerva("remove", "tidewatch", "--yes").code == 0
    for _ in range(2):                                                    # now, and after a restart
        assert not rig.rpc.allows("tidewatch.highest") and rig.packages.get("tidewatch") is None
        gone = rig.run(rig.acquisition.commands.dispatch, "/tide_report x", orch=rig.orch, principal=owner)
        assert gone.status == "unknown"
        runs = len(rig.runner.runs)
        if EXTENSION_EVENTS.bus is not None:
            _emitted(rig, EXTENSION_EVENTS.emit, "session.started", session_id="s2")
        assert len(rig.runner.runs) == runs and rig.consents() == () and rig.hints() == ()
        rig.restart()
        rig.acquisition.restore_extension_commands()


@pytest.mark.parametrize(("change", "reason"), [
    ({"api_version": 2}, "unsupported_api_version"),
    ({"manifest_version": 2}, "unsupported_manifest_version"),
    ({"events": ["tool.completed", "message.received"]}, "invalid_declarations"),
    ({"capabilities": ["tools", "commands", "network"]}, "invalid_declarations"),
    ({"capabilities": ["tools", "commands"]}, "capability_declaration_mismatch"),
    ({"commands": ["help"], "command_requires_args": []}, "command_collision"),
])
def test_what_version_1_does_not_have_is_refused_before_anything_runs(tmp_path, rig, change, reason):
    folder = tmp_path / "tidewatch"
    shutil.copytree(TIDEWATCH, folder)
    (folder / "extension.json").write_text(json.dumps({**_read(TIDEWATCH / "extension.json"), **change}), encoding="utf-8")
    told = rig.nerva("install", folder)
    assert told.code == 1 and reason in told.all
    # The route refuses the same, whoever asks it.
    answer = rig.http.post("/api/plugins/extensions/install", headers={"X-Admin-Token": "a"}, json={
        "manifest": _read(folder / "extension.json"), "source": (folder / "main.py").read_text(encoding="utf-8"),
        "test": (folder / "test_extension.py").read_text(encoding="utf-8")})
    assert answer.status_code == 422 and answer.json()["reason"] == reason
    assert rig.tasks == {} and rig.runner.runs == [] and not rig.packages.list_records()


def test_code_that_offers_more_than_it_declared_gets_no_card(tmp_path, rig):
    folder = tmp_path / "tidewatch"
    shutil.copytree(TIDEWATCH, folder)
    source = folder / "main.py"
    source.write_text(source.read_text(encoding="utf-8").replace('["tidewatch.highest"]', '["tidewatch.highest", "tidewatch.lowest"]'),
                      encoding="utf-8")
    test = folder / "test_extension.py"
    test.write_text(test.read_text(encoding="utf-8").replace('self.assertEqual(register()["tools"], ["tidewatch.highest"])',
                                                            'self.assertTrue(register()["tools"])'), encoding="utf-8")
    told = rig.nerva("install", folder)
    assert told.code == 1 and rig.runner.runs, told.all
    assert rig.tasks == {} and not rig.packages.list_records()


def test_the_published_contract_is_the_one_this_nerva_keeps(rig):
    assert _read(PUBLISHED) == host_api.contract(), (
        "The host API of an extension changed. Added something: publish it (nerva extensions api --json). "
        "Took something away or made it narrower: that is a new api_version, see docs/EXTENSIONS.md")
    printed = rig.nerva("api", "--json")
    assert printed.code == 0 and json.loads(printed.out) == _read(PUBLISHED)
    words = rig.nerva("api").out
    for name in [*host_api.contract()["handlers"], *host_api.contract()["events"], *host_api.contract()["refusals"].values(),
                 "run seconds: 30"]:
        assert name in words


def test_nothing_that_was_promised_at_the_first_publication_went_away():
    assert broken_promises(_read(FIRST), host_api.contract()) == []


@pytest.mark.parametrize("take", [
    lambda new: new.update(supported_api_versions=[2]),
    lambda new: new["descriptor"]["required"].append("license"),
    lambda new: new["descriptor"]["optional"].remove("command_requires_args"),
    lambda new: new["events"]["tool.completed"].remove("status"),
    lambda new: new["events"].pop("session.started"),
    lambda new: new["handlers"]["call"]["arguments"].append("ctx"),
    lambda new: new["refusals"].update({"97": "failed"}),
    lambda new: new["imports"].remove("json"),
    lambda new: new["limits"].update(input_bytes=1024),
])
def test_taking_something_away_is_noticed_and_adding_is_not(take):
    old, new = _read(FIRST), copy.deepcopy(_read(FIRST))
    new["events"]["memory.saved"] = ["event"]
    new["descriptor"]["optional"].append("homepage")
    new["limits"]["source_bytes"] *= 2
    assert broken_promises(old, new) == []
    take(new)
    assert len(broken_promises(old, new)) == 1
