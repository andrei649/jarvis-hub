"""H571: a pinned set of extensions is installed again without a network, its publisher and its digests
are checked by the hub as well, and an update that goes wrong leaves a version that works.

``nerva`` and the hub's own routes over the real stores and the real promotion path;
``support/extension_rig.py`` says what stands in for what.
"""
from __future__ import annotations

import asyncio
import json
import shutil
import socket
from types import SimpleNamespace

import pytest

from agents.core.autonomy import irreversible
from agents.core.extensions.origin import OriginError, make_key, publisher
from agents.core.extensions.origin import sign as sign_pack
from agents.core.kernel import Decision, Verdict
from agents.core.routers import extension_packages
from tests.support.extension_rig import ADMIN, DESCRIPTOR, SOURCE, TEST, Rig, author
from tests.support.git_server import GitServer
from tests.test_h148_git_plugin import files

COMMANDS_SOURCE = SOURCE.replace('"commands": []', '"commands": ["boat_report"]') + '''

def command(name, args):
    return "Report for " + args
'''
V2 = {**DESCRIPTOR, "version": "1.3.0"}
V2_MORE = {**V2, "capabilities": ["tools", "commands"], "commands": ["boat_report"]}
TIDES = {**DESCRIPTOR, "id": "tides", "version": "2.0.0", "tools": ["forecast"],
         "requires": {"extensions": {"boats": "1.2.0"}, "python": {}}}


class Crash(BaseException):
    """The hub goes away here: nothing that catches errors gets to run."""


@pytest.fixture
def rigs(tmp_path, monkeypatch):
    """Hubs on data folders of their own, one at a time: ``rigs("a")``."""
    made = []

    def another(name="hub"):
        if made:
            made[-1].close()
        (tmp_path / name).mkdir()
        made.append(Rig(tmp_path / name, monkeypatch))
        return made[-1]

    yield another
    if made:
        made[-1].close()


def _tides(folder, name="tides"):
    return author(folder, name, descriptor=TIDES, source=SOURCE.replace("boats.summarize", "tides.forecast"),
                  test=TEST.replace("boats.summarize", "tides.forecast"))


def _active(rig, folder):
    assert rig.nerva("install", folder).code == 0
    assert rig.accept()["status"] == "installed"
    ident = json.loads((folder / "extension.json").read_text())["id"]
    assert rig.nerva("consent", ident, "--yes").code == 0
    assert rig.nerva("activate", ident).code == 0


def _answers(rig):
    return rig.call("boats.summarize", {"text": "hi"}).get("result") == {"summary": "hi"}


def _at(rig, stage, error):
    def fail(reached):
        if reached == stage:
            raise error

    rig.broker.failpoint = fail


# ── an update that goes wrong ─────────────────────────────────────────────────

@pytest.mark.parametrize(("stage", "version"), [("verified", "1.2.0"), ("installed", "1.3.0"), ("registered", "1.3.0")])
def test_an_update_cut_off_by_a_crash_ends_as_one_whole_version(tmp_path, rigs, stage, version):
    rig = rigs()
    _active(rig, author(tmp_path))
    assert rig.nerva("update", "boats", author(tmp_path, "newer", descriptor=V2)).code == 0
    _at(rig, stage, Crash())
    accept = rig.run

    async def crashing(call, *args, **kwargs):
        try:
            return await call(*args, **kwargs)
        except Crash:
            return "crashed"

    rig.run = lambda call, *args, **kwargs: accept(crashing, call, *args, **kwargs)
    assert rig.accept() == "crashed"
    rig.run = accept
    assert rig.broker.journal.open_entries()
    rig.restart()

    # Looking at it settles it: the old version whole, or the new one whole, and never a mixture.
    found = json.loads(rig.nerva("show", "boats", "--json").out)
    assert (found["version"], found["signed"]) == (version, True)
    assert rig.broker.journal.open_entries() == []
    kept = [row["version"] for row in found["versions"]]
    assert kept == (["1.2.0"] if version == "1.2.0" else ["1.2.0", "1.3.0"])
    assert rig.nerva("activate", "boats").code == 0 and _answers(rig)
    # Nothing waits for the install that broke off: the next one goes through, and so does a removal.
    assert rig.nerva("update", "boats", author(tmp_path, "newest", descriptor={**V2, "version": "1.4.0"})).code == 0
    assert rig.accept()["version"] == "1.4.0"
    assert rig.nerva("remove", "boats", "--yes").code == 0


def test_a_removal_after_a_crash_does_not_wait_for_an_install_that_nobody_finishes(tmp_path, rigs):
    rig = rigs()
    _active(rig, author(tmp_path))
    assert rig.nerva("update", "boats", author(tmp_path, "newer", descriptor=V2)).code == 0
    path = tmp_path / "hub" / "home"
    requests = next(path.rglob("install_requests.json"))
    rows = json.loads(requests.read_text())
    waiting = next(row for row in rows["requests"].values() if row["status"] == "pending")
    waiting.update(status="installing", installing_at=waiting["requested_at"])     # cut off before the journal began
    requests.write_text(json.dumps(rows))
    rig.closed.add(len(rig.tasks))
    rig.restart()
    gone = rig.nerva("remove", "boats", "--yes")
    assert gone.code == 0, gone.all
    assert rig.packages.list_records(include_retained=True) == []


def test_an_update_that_breaks_while_it_is_installed_leaves_the_running_version_running(tmp_path, rigs):
    rig = rigs()
    _active(rig, author(tmp_path))
    newer = author(tmp_path, "newer", descriptor=V2)
    assert rig.nerva("update", "boats", newer).code == 0
    _at(rig, "verified", OSError("no space left"))
    answer = rig.accept()
    assert answer["status"] == "failed" and answer["kept_version"] == "1.2.0" and "1.2.0 is still installed" in answer["detail"]
    assert _answers(rig)                                          # without another activation

    # The new version is on the disk and cannot be put in its place, each time it is tried.
    rig.broker.failpoint = None
    index = rig.market.index_acquired_package

    def broken(row):
        if row["version"] == "1.3.0":
            raise RuntimeError("the index is damaged")
        return index(row)

    rig.market.index_acquired_package = broken
    assert rig.nerva("update", "boats", newer).code == 0
    answer = rig.accept()
    assert answer["status"] == "failed" and answer["kept_version"] == "1.2.0"
    assert _answers(rig) and rig.broker.journal.open_entries() == []
    assert [row.version for row in rig.packages.list_records(include_retained=True)] == ["1.2.0"]
    assert not [name for name in rig.package_files() if "1.3.0" in name]
    # What had never been installed is not there afterwards either.
    assert rig.nerva("remove", "boats", "--yes").code == 0
    assert rig.nerva("install", newer).code == 0
    answer = rig.accept()
    assert answer["status"] == "failed" and "kept_version" not in answer and rig.packages.get("boats") is None
    rig.market.index_acquired_package = index
    assert rig.nerva("install", newer).code == 0 and rig.accept()["status"] == "installed"


def test_the_owner_goes_back_to_a_version_that_nerva_kept(tmp_path, rigs):
    rig = rigs()
    _active(rig, author(tmp_path))
    assert rig.nerva("rollback", "boats", "--yes").code == 1                         # there is nothing from before
    assert _answers(rig)
    _active(rig, author(tmp_path, "newer", descriptor=V2_MORE, source=COMMANDS_SOURCE))
    seen = json.loads(rig.nerva("show", "boats", "--json").out)

    assert rig.nerva("rollback", "boats").code == 1 and rig.nerva("rollback", "boats", answer="n\n").code == 1
    assert rig.packages.get("boats").version == "1.3.0" and _answers(rig)
    back = rig.nerva("rollback", "boats", answer="y\n")
    assert back.code == 0 and "boats 1.2.0 is installed again" in back.out and "nerva extensions consent" in back.out, back.all
    assert not rig.rpc.allows("boats.summarize") and rig.hints() == ()               # it stands until it is activated
    assert rig.nerva("activate", "boats").code == 1                                  # the agreement was to other things
    assert rig.nerva("consent", "boats", "--yes").code == 0 and rig.nerva("activate", "boats").code == 0
    assert _answers(rig)
    # Going back again looks for something older still, and does not swing to the newer one.
    again = rig.nerva("rollback", "boats", "--yes")
    assert again.code == 1 and "Kept: 1.3.0" in again.err and _answers(rig)

    path = "/api/plugins/extension-packages/boats/rollback"
    late = rig.http.post(path, headers=ADMIN, json={"package_hash": seen["package_hash"], "to": seen["versions"][0]["package_hash"]})
    assert late.status_code == 409 and late.json()["reason"] == "package_moved"
    body = {"package_hash": rig.packages.get("boats").package_hash, "to": seen["package_hash"]}
    assert rig.http.post(path, headers={"X-User-Token": "u"}, json=body).status_code in (401, 403)
    assert rig.http.post(path, headers=ADMIN, json={**body, "to": "0" * 64}).json()["reason"] == "version_not_kept"

    # A kept version whose files were changed does not come back, and the one that runs is not lost for it.
    kept = rig.packages.kept("boats", seen["package_hash"]).path / "main.py"
    kept.chmod(0o600)
    kept.write_text("def register(): return {}\n")
    refused = rig.nerva("rollback", "boats", "--to", "1.3.0", "--yes")
    assert refused.code == 1 and "1.2.0 stays installed" in refused.err and _answers(rig)
    with pytest.raises(Exception, match="not what was signed"):
        rig.run(rig.acquisition.rollback, "boats")                                   # the way of the Acquisition page
    assert rig.packages.get("boats").version == "1.2.0" and _answers(rig)


def _installed(rig, tmp_path, *versions):
    for version in versions:
        folder = author(tmp_path, f"v{version}", descriptor={**DESCRIPTOR, "version": version})
        assert rig.nerva("install", folder).code == 0 and rig.accept()["status"] == "installed"


def test_going_back_skips_the_version_that_the_owner_left_before(tmp_path, rigs):
    rig = rigs()
    _installed(rig, tmp_path, "1.0.0", "1.1.0")
    assert rig.nerva("rollback", "boats", "--yes").code == 0
    _installed(rig, tmp_path, "1.2.0")                                               # it replaced 1.0.0, not 1.1.0
    assert rig.nerva("rollback", "boats", "--yes").code == 0
    assert rig.packages.get("boats").version == "1.0.0"


def test_a_version_that_the_owner_revoked_does_not_come_back(tmp_path, rigs):
    rig = rigs()
    _installed(rig, tmp_path, "1.0.0", "1.1.0")
    revoked = rig.packages.get("boats").package_hash
    rig.run(rig.acquisition.revoke, "boats")
    assert rig.nerva("rollback", "boats", "--yes").code == 0
    now = rig.packages.get("boats")
    assert now.version == "1.0.0" and "1.1.0" not in rig.nerva("show", "boats").out
    assert rig.nerva("rollback", "boats", "--to", "1.1.0", "--yes").code == 1
    answer = rig.http.post("/api/plugins/extension-packages/boats/rollback", headers=ADMIN,
                           json={"package_hash": now.package_hash, "to": revoked})
    assert answer.status_code == 409 and answer.json()["reason"] == "version_not_kept"


def test_an_install_that_is_cancelled_part_way_is_settled_without_a_restart(tmp_path, rigs):
    rig = rigs()
    _installed(rig, tmp_path, "1.0.0")
    assert rig.nerva("update", "boats", author(tmp_path, "newer", descriptor=V2)).code == 0
    _at(rig, "installed", asyncio.CancelledError())

    async def cancelled():
        with pytest.raises(asyncio.CancelledError):
            await irreversible.execute(SimpleNamespace(id=2, kind=rig.tasks[2]["kind"], payload=dict(rig.tasks[2]["payload"]),
                                                       decided_by="owner", decision="accept"), orch=rig.orch)

    rig.closed.add(2)
    rig.run(cancelled)
    rig.broker.failpoint = None
    assert json.loads(rig.nerva("show", "boats", "--json").out)["version"] == "1.3.0"
    assert rig.broker.journal.open_entries() == [] and rig.nerva("remove", "boats", "--yes").code == 0


def test_an_install_that_was_taken_back_is_not_offered_in_the_marketplace(tmp_path, rigs, monkeypatch):
    rig = rigs()

    def broken(_name):
        raise RuntimeError("the tool list is damaged")

    monkeypatch.setattr(rig.broker, "_register", broken)
    assert rig.nerva("install", author(tmp_path)).code == 0 and rig.accept()["status"] == "failed"
    assert rig.packages.get("boats") is None
    assert "boats" not in {row["name"] for row in rig.market.list_skills()}


def test_going_back_does_not_take_from_another_extension_the_version_it_needs(tmp_path, rigs):
    rig = rigs()
    _active(rig, author(tmp_path, "older", descriptor={**DESCRIPTOR, "version": "1.1.0"}))
    _active(rig, author(tmp_path))
    _active(rig, _tides(tmp_path))
    refused = rig.nerva("rollback", "boats", "--yes")
    assert refused.code == 1 and "tides needs another version of boats than 1.1.0" in refused.err
    assert rig.packages.get("boats").version == "1.2.0"
    assert rig.nerva("remove", "tides", "--yes").code == 0 and rig.nerva("rollback", "boats", "--yes").code == 0
    assert rig.packages.get("boats").version == "1.1.0"


# ── the same set again, from its publisher ────────────────────────────────────

def _no_network(monkeypatch):
    def refuse(*_args, **_kwargs):
        raise AssertionError("a connection was asked for")

    monkeypatch.setattr(socket.socket, "connect", refuse)
    monkeypatch.setattr(socket, "getaddrinfo", refuse)


@pytest.fixture
def signed(tmp_path, rigs):
    """What a publisher hands out: a folder with a signed pack and its two extensions, and his key."""
    out = tmp_path / "set"
    out.mkdir()
    author(out)
    _tides(out)
    rig = rigs("publisher")
    made = rig.nerva("pack", "keygen", tmp_path / "publisher.key")
    assert made.code == 0
    key = made.out.split()[-1]
    done = rig.nerva("pack", "export", out / "pack.json", out / "tides", out / "boats", "--sign-key", tmp_path / "publisher.key")
    assert done.code == 0 and key in done.out, done.all
    assert rig.nerva("pack", "keygen", tmp_path / "publisher.key").code == 1        # a key is never written over
    assert rig.client.calls == []
    return out, key


def test_a_signed_set_is_reproduced_on_another_hub_without_a_network(tmp_path, rigs, signed, monkeypatch):
    out, key = signed
    rig = rigs("other")
    _no_network(monkeypatch)
    done = rig.nerva("pack", "install", out / "pack.json", "--publisher", key)
    assert done.code == 0 and "Signed by the publisher you named" in done.out, done.all
    assert [rig.tasks[number]["payload"]["extension"] for number in (1, 2)] == ["boats", "tides"]
    for number in (1, 2):
        card = rig.tasks[number]["payload"]["preview"]["provenance"]
        assert key in card and "this hub checked" in card
        assert rig.accept(number)["status"] == "installed"
    assert rig.consents() == () and not rig.rpc.allows("boats.summarize")            # a signature agrees to nothing
    assert rig.nerva("pack", "activate", out / "pack.json", "--yes", "boats", "--yes", "tides").code == 0
    assert _answers(rig)
    pinned = {row["id"]: row for row in json.loads((out / "pack.json").read_text())["extensions"]}
    for ident in ("boats", "tides"):
        found = json.loads(rig.nerva("show", ident, "--json").out)
        assert found["provenance"] == {"kind": "pack", "publisher": key} and found["signed"] is True
        assert found["pins"] == {name: pinned[ident][name] for name in found["pins"]}
        assert key in rig.nerva("show", ident).out


def test_a_pack_of_another_publisher_or_a_changed_one_asks_for_nothing(tmp_path, rigs, signed):
    out, key = signed
    pack, good = out / "pack.json", (out / "pack.json").read_text()
    other = make_key(tmp_path / "other.key")
    rig = rigs("other")

    def refused(reason, *args):
        told = rig.nerva("pack", "install", pack, *args)
        assert told.code == 1 and reason in told.err, told.all
        assert rig.client.calls == [] and rig.tasks == {}
        return told.err

    # Signed, but nobody said whose key that is: the key in the file is shown, not believed.
    assert key in refused("publisher_not_named")
    refused("another_publisher", "--publisher", other)
    refused("64 characters", "--publisher", "acme")
    value = json.loads(good)
    unsigned = {name: part for name, part in value.items() if name != "origin"}
    pack.write_text(json.dumps(sign_pack(unsigned, tmp_path / "other.key")))
    refused("another_publisher", "--publisher", key)
    for changed, reason in (
            ({**value, "extensions": value["extensions"][:1]}, "origin_not_verified"),
            ({**value, "origin": {**value["origin"], "public_key": other}}, "origin_not_verified"),
            ({**value, "origin": {**value["origin"], "algorithm": "none"}}, "invalid_origin"),
            ({**value, "origin": None}, "invalid_origin"),
            (unsigned, "pack_not_signed")):
        pack.write_text(json.dumps(changed))
        refused(reason, "--publisher", key)
    # A file that is not what the publisher pinned.
    pack.write_text(good)
    (out / "boats" / "main.py").write_text(SOURCE + "\n# changed\n")
    refused("pin_mismatch", "--publisher", key)

    # Without a signature a pack works as before, and says what that is worth.
    (out / "boats" / "main.py").write_text(SOURCE, newline="\n")
    pack.write_text(json.dumps(unsigned))
    done = rig.nerva("pack", "install", pack)
    assert done.code == 0 and "who made it is not checked" in done.out, done.all
    assert "not verified" in rig.tasks[1]["payload"]["preview"]["provenance"]


def test_the_hub_checks_the_publisher_itself(rigs, signed, tmp_path):
    out, key = signed
    rig = rigs("other")
    pack = (out / "pack.json").read_text()
    body = {"manifest": DESCRIPTOR, "source": SOURCE, "test": TEST, "provenance": {"kind": "pack"}, "pack": pack, "publisher": key}

    def sent(**changes):
        found = {name: part for name, part in {**body, **changes}.items() if part is not None}
        return rig.http.post("/api/plugins/extensions/install", headers=ADMIN, json=found)

    other = make_key(tmp_path / "other.key")
    for changes, reason in (
            ({"source": SOURCE + "\n# changed\n"}, "not_what_the_publisher_signed"),
            ({"manifest": {**DESCRIPTOR, "version": "9.9.9"}}, "not_what_the_publisher_signed"),
            ({"publisher": other}, "another_publisher"),
            ({"pack": pack.replace('"2.0.0"', '"2.0.1"')}, "origin_not_verified"),
            ({"pack": None}, "pack_and_publisher_go_together"),
            ({"publisher": None}, "pack_and_publisher_go_together"),
            ({"pack": None, "publisher": None, "provenance": {"kind": "pack", "publisher": key}}, "invalid_provenance")):
        answer = sent(**changes)
        assert (answer.status_code, answer.json()["reason"]) == (422, reason), changes
    assert rig.tasks == {} and rig.runner.runs == []
    assert sent().json()["ok"] is True and rig.accept()["status"] == "installed"

    # An update that the publisher did not sign says so on its card.
    assert rig.nerva("update", "boats", author(tmp_path, "newer", descriptor=V2)).code == 0
    assert f"signed by the publisher {key}, and this one is not" in rig.tasks[2]["payload"]["preview"]["replaces"]


def test_installed_extensions_are_copied_beside_a_pack_and_installed_again(tmp_path, rigs, monkeypatch):
    rig = rigs("first")
    source = SOURCE + "\n# a word that is not ASCII: țărm\n"
    folder = author(tmp_path)
    (folder / "main.py").write_text(source, encoding="utf-8", newline="\n")
    _active(rig, folder)
    out = tmp_path / "set"
    out.mkdir()
    # It came from a folder, so there is no address to pin it by.
    told = rig.nerva("pack", "export", out / "pack.json", "--installed", "boats")
    assert told.code == 1 and "--files" in told.err
    made = rig.nerva("pack", "export", out / "pack.json", "--installed", "boats", "--files")
    assert made.code == 0, made.all
    assert (out / "boats" / "main.py").read_bytes() == source.encode()
    before = json.loads(rig.nerva("show", "boats", "--json").out)["pins"]
    twice = rig.nerva("pack", "export", out / "again.json", "--installed", "boats", "--files")
    assert twice.code == 1 and "not written over" in twice.err and not (out / "again.json").exists()
    shutil.rmtree(folder)
    # A pack that is not made leaves no folders in the way of the next try.
    away = tmp_path / "away"
    away.mkdir()
    ask = ("pack", "export", away / "pack.json", "--installed", "boats", "--files")
    assert rig.nerva(*ask, "--sign-key", tmp_path / "none").code == 1 and list(away.iterdir()) == []
    assert rig.nerva(*ask).code == 0

    main = rig.packages.get("boats").path / "main.py"
    main.chmod(0o600)
    main.write_text(SOURCE)
    damaged = rig.nerva("pack", "export", tmp_path / "damaged.json", "--installed", "boats", "--files")
    assert damaged.code == 1 and "not what this hub signed" in damaged.err and not (tmp_path / "damaged.json").exists()
    assert rig.http.get("/api/plugins/extension-packages/boats/files", headers={"X-User-Token": "u"}).status_code in (401, 403)

    rig = rigs("second")
    _no_network(monkeypatch)
    assert rig.nerva("pack", "install", out / "pack.json").code == 0 and rig.accept()["status"] == "installed"
    assert json.loads(rig.nerva("show", "boats", "--json").out)["pins"] == before


def test_a_member_at_a_git_commit_is_vouched_for_as_well(tmp_path, rigs, monkeypatch):
    rig = rigs()
    server = GitServer(tmp_path / "server")
    monkeypatch.setattr(extension_packages, "_git_transport", server.seam)
    monkeypatch.setattr("agents.core.kernel.binding.make_action_kernel", lambda _orch: lambda _action: Decision(verdict=Verdict.GRANT))
    commit = server.commit("acme/sea", files("ext/boats"))
    assert rig.nerva("install", "--git", server.url("acme/sea"), "--path", "ext/boats", "--yes").code == 0
    assert rig.accept()["status"] == "installed"
    key = make_key(tmp_path / "publisher.key")
    pack = tmp_path / "sea.json"
    assert rig.nerva("pack", "export", pack, "--installed", "boats", "--sign-key", tmp_path / "publisher.key").code == 0
    assert rig.nerva("remove", "boats", "--yes").code == 0
    done = rig.nerva("pack", "install", pack, "--publisher", key)
    assert done.code == 0, done.all
    card = rig.tasks[2]["payload"]["preview"]["provenance"]
    assert key in card and commit in card and "not who wrote it" in card
    assert rig.accept()["status"] == "installed"
    assert json.loads(rig.nerva("show", "boats", "--json").out)["provenance"]["publisher"] == key


def test_the_key_file_is_for_its_owner_and_a_pack_is_signed_by_its_content(tmp_path):
    path = tmp_path / "publisher.key"
    key = make_key(path)
    assert key not in path.read_text() and (path.stat().st_mode & 0o077 == 0 or path.drive)
    pack = {"pack_version": 1, "extensions": [{"id": "boats", "version": "1.0.0"}]}
    made = sign_pack(pack, path)
    assert publisher(json.loads(json.dumps(made, indent=4))) == key and publisher(pack) is None
    for bad in (tmp_path / "none", tmp_path):
        with pytest.raises(OriginError, match="key_file_unreadable"):
            sign_pack(pack, bad)
