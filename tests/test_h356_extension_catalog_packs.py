"""H356: catalog provenance, pinned installs and a pack whose members are agreed to one by one.

The sources, the packs and the cards go through ``nerva`` and the hub's routes; the repository is a real
one behind the client's transport seam (``tests/support/git_server.py``).
"""
from __future__ import annotations

import json

import pytest

from agents.core.extensions import catalog
from agents.core.extensions.packs import PackError, parse_pack
from agents.core.kernel import Decision, Verdict
from agents.core.routers import extension_packages
from tests.support.extension_rig import ADMIN, DESCRIPTOR, SOURCE, TEST, Rig, author
from tests.support.git_server import GitServer
from tests.test_h148_git_plugin import files

TIDES = {**DESCRIPTOR, "id": "tides", "version": "2.0.0", "tools": ["forecast"],
         "requires": {"extensions": {"boats": "1.2.0"}, "python": {}}}


def named(text, ident, tool):
    return text.replace("boats.summarize", f"{ident}.{tool}")


def winds(**changes):
    return files("ext/winds", {**DESCRIPTOR, "id": "winds", **changes}, named(SOURCE, "winds", "summarize"),
                 named(TEST, "winds", "summarize"))


def tides(folder="ext/tides", **changes):
    return files(folder, {**TIDES, **changes}, named(SOURCE, "tides", "forecast"), named(TEST, "tides", "forecast"))


@pytest.fixture
def rig(tmp_path, monkeypatch):
    made = Rig(tmp_path, monkeypatch)
    made.server = GitServer(tmp_path / "server")
    made.url = made.server.url("acme/sea")
    monkeypatch.setattr(extension_packages, "_git_transport", made.server.seam)
    monkeypatch.setattr("agents.core.kernel.binding.make_action_kernel",
                        lambda _orch: lambda _action: Decision(verdict=Verdict.GRANT))
    yield made
    made.close()


def _listed(rig, *args):
    commit = rig.server.commit("acme/sea", {**files("ext/boats"), **tides()})
    asked = rig.nerva("source", "add", rig.url, "--path", "ext", *args)
    assert asked.code == 0, asked.all
    return commit


def test_a_pack_from_a_catalog_is_pinned_carded_and_activated_member_by_member(tmp_path, rig):
    commit = _listed(rig)
    card = rig.tasks[1]
    assert card["kind"] == "extensions.source_add" and card["risk_tier"] == 3 and card["autonomy_level"] == "ask"
    shown = card["payload"]["preview"]
    assert shown["commit"] == commit and shown["extensions"] == "boats 1.2.0, tides 2.0.0" and "not audited" in shown["notice"]
    # Nothing is offered before a person accepts exactly that card.
    assert json.loads(rig.nerva("search", "--json").out)["results"] == []
    assert rig.nerva("install", "--catalog", "sea/boats", "--yes").code == 1
    assert rig.accept(by="policy")["reason"] == "human_decision_required"
    assert rig.accept(decision="edit")["reason"] == "edit_not_supported"
    assert rig.accept()["status"] == "ok" and rig.accept()["reason"] == "not_requested"

    asked = len(rig.server.asked)
    found = rig.nerva("search")
    assert "sea/boats 1.2.0" in found.out and "sea/tides 2.0.0" in found.out and "not audited" in found.out
    for words, hits in (("tide", ["tides"]), ("forecast", ["tides"]), ("baots", ["boats"]), ("zebra", [])):
        assert [row["id"] for row in json.loads(rig.nerva("search", words, "--json").out)["results"]] == hits, words
    assert len(rig.server.asked) == asked                                      # a search leaves nothing and asks nobody

    # One out of the catalog, by the ordinary road; its provenance names the source and the commit.
    assert rig.nerva("install", "--catalog", "sea/boats", "--yes").code == 0
    assert "of your source sea" in rig.tasks[2]["payload"]["preview"]["provenance"]
    assert rig.accept()["status"] == "installed"
    boats = json.loads(rig.nerva("show", "boats", "--json").out)
    assert boats["provenance"] == {"kind": "catalog", "source": "sea", "entry": "boats", "url": rig.url, "commit": commit,
                                   "path": "ext/boats"}

    # A pack pins both by that commit; elsewhere it installs one card each.
    assert rig.nerva("install", "--git", rig.url, "--path", "ext/tides", "--yes").code == 0 and rig.accept()["status"] == "installed"
    pack = tmp_path / "sea.json"
    assert rig.nerva("pack", "export", pack, "--installed", "tides", "--installed", "boats").code == 0
    assert [row["git"] for row in json.loads(pack.read_text())["extensions"]] == [
        {"url": rig.url, "commit": commit, "path": "ext/tides"}, {"url": rig.url, "commit": commit, "path": "ext/boats"}]
    for ident in ("tides", "boats"):
        assert rig.nerva("remove", ident, "--yes").code == 0
    assert rig.nerva("pack", "show", pack).out.count("not installed") == 2
    assert rig.nerva("pack", "activate", pack, "--yes", "boats", "--yes", "tides").code == 1 and rig.consents() == ()
    rig.server.commit("acme/sea", files("ext/boats", {**DESCRIPTOR, "version": "6.6.6"}))       # the branch moved on
    before = len(rig.tasks)
    installed = rig.nerva("pack", "install", pack)
    assert installed.code == 0, installed.all
    assert [rig.tasks[n]["payload"]["extension"] for n in (before + 1, before + 2)] == ["boats", "tides"]
    assert all(rig.tasks[n]["payload"]["provenance"]["commit"] == commit for n in (before + 1, before + 2))
    assert rig.accept(before + 1)["status"] == rig.accept(before + 2)["status"] == "installed"

    # Activation asks for each one: a yes for boats, a no for tides.
    done = rig.nerva("pack", "activate", pack, answer="y\nn\n")
    assert done.code == 1 and "boats: active" in done.out and "tides: left out: you did not agree" in done.out
    assert done.out.count("Agree to exactly this?") == 2 and rig.consents() == ("boats",)
    assert rig.call("boats.summarize", {"text": "hi"})["ok"] is True and not rig.rpc.allows("tides.forecast")
    state = {row["id"]: row for row in json.loads(rig.nerva("pack", "show", pack, "--json").out)}
    assert state["boats"]["state"] == "active" and state["tides"] == {
        "id": "tides", "version": "2.0.0", "pinned": True, "state": "you have not agreed yet"}
    assert commit in rig.nerva("show", "tides").out
    rest = rig.nerva("pack", "activate", pack, "--yes", "tides")
    assert rest.code == 0 and rest.out.count("asks to:") == 1 and rig.rpc.allows("tides.forecast")


def test_what_a_member_needs_goes_first_and_a_no_holds_back_only_that(tmp_path, rig):
    pack = _installed_pack(tmp_path, rig)
    silent = rig.nerva("pack", "activate", pack)                                # nobody at a terminal, no yes for all
    assert silent.code == 1 and rig.consents() == () and rig.runtime.active() == ()
    held = rig.nerva("pack", "activate", pack, "--yes", "tides")
    assert held.code == 1 and "tides: left out: it needs boats" in held.out and rig.consents() == ()
    assert rig.nerva("pack", "activate", pack, "--yes", "winds").code == 1
    # Another package of the same name and surface is not the pinned one, whatever was agreed to.
    assert rig.nerva("consent", "boats", "--yes").code == 0
    assert rig.nerva("install", author(tmp_path, "other", source=SOURCE + "\n# other\n")).code == 0
    assert rig.accept()["status"] == "installed"
    other = rig.nerva("pack", "activate", pack, "--yes", "boats", "--yes", "tides")
    assert other.code == 1 and "not the pinned one" in other.out and rig.runtime.active() == ()


def _installed_pack(tmp_path, rig):
    commit = rig.server.commit("acme/sea", {**files("ext/boats"), **tides()})
    for path in ("ext/boats", "ext/tides"):
        assert rig.nerva("install", "--git", rig.url, "--ref", commit, "--path", path, "--yes").code == 0
        assert rig.accept()["status"] == "installed"
    pack = tmp_path / "sea.json"
    assert rig.nerva("pack", "export", pack, "--installed", "boats", "--installed", "tides").code == 0
    return pack


def test_a_pack_is_refused_whole_when_one_member_is_not_what_it_pins(tmp_path, rig):
    pack = _installed_pack(tmp_path, rig)
    good, cards = json.loads(pack.read_text()), len(rig.tasks)
    for name in ("source_sha256", "test_sha256", "descriptor_sha256", "declared_digest"):
        bad = json.loads(json.dumps(good))
        bad["extensions"][1][name] = "0" * 64                                  # the last one read, after a good first
        pack.write_text(json.dumps(bad))
        refused = rig.nerva("pack", "install", pack)
        assert refused.code == 1 and "pin_mismatch (entry 1)" in refused.err and len(rig.tasks) == cards, name
    bad = json.loads(json.dumps(good))
    bad["extensions"][1]["git"]["commit"] = "0" * 40
    pack.write_text(json.dumps(bad))
    gone = rig.nerva("pack", "install", pack)
    assert gone.code == 1 and "does not serve this commit" in gone.err and len(rig.tasks) == cards


@pytest.mark.parametrize(("change", "reason"), [
    ({"commit": "main"}, "pin_not_exact"), ({"commit": "v1.0.0"}, "pin_not_exact"), ({"commit": "a" * 39}, "pin_not_exact"),
    ({"commit": "A" * 40}, "pin_not_exact"), ({"ref": "main"}, "invalid_entry"), ({"url": 3}, "invalid_entry"),
    ({"url": "http://git.example.com/a/b"}, "invalid_git_address"), ({"url": "https://user:x@git.example.com/a/b"}, "invalid_git_address"),
    ({"url": "https://github.com/a/b/tree/main/x"}, "invalid_git_address"), ({"url": "a/b"}, "invalid_git_address"),
    ({"path": "../up"}, "invalid_git_address"),
])
def test_a_git_member_names_one_commit_of_one_public_address(change, reason):
    entry = {"id": "boats", "version": "1.2.0", "git": {"url": "https://git.example.com/a/b", "commit": "a" * 40},
             **dict.fromkeys(("declared_digest", "descriptor_sha256", "source_sha256", "test_sha256"), "0" * 64)}
    assert parse_pack(json.dumps({"pack_version": 1, "extensions": [entry]}).encode())
    entry["git"] |= change
    with pytest.raises(PackError) as refused:
        parse_pack(json.dumps({"pack_version": 1, "extensions": [entry]}).encode())
    assert refused.value.reason == reason
    entry["git"] = {"url": "https://git.example.com/a/b", "commit": "a" * 40}
    entry["consent"] = "granted"
    with pytest.raises(PackError, match="pack_carries_consent_or_config"):
        parse_pack(json.dumps({"pack_version": 1, "extensions": [entry]}).encode())


def test_a_source_moves_only_with_another_card_and_what_it_held_stays_until_then(rig):
    first = _listed(rig, "--ref", "main")
    assert rig.accept()["status"] == "ok"
    same = rig.nerva("source", "refresh", "sea")
    assert same.code == 0 and "newest commit already" in same.out and len(rig.tasks) == 1
    second = rig.server.commit("acme/sea", {**files("ext/boats", {**DESCRIPTOR, "version": "1.3.0"}), "ext/tides/main.py": None,
                                            **winds()})
    moved = rig.nerva("source", "refresh", "sea")
    assert moved.code == 0 and "waits for you" in moved.out
    said = rig.tasks[2]["payload"]["preview"]
    assert said["changes"] == "new: winds 1.2.0; boats 1.2.0 becomes 1.3.0; gone: tides" and first in said["replaces"]
    assert "1 more could not be read" in said["extensions"]
    again = rig.nerva("source", "refresh", "sea")
    assert again.code == 1 and "waits for you already" in again.err
    assert {row["commit"] for row in catalog.search()} == {first}
    # A listing of yesterday cannot be installed as what the source lists today.
    old = catalog.search("boats")[0]
    assert rig.accept(2)["status"] == "ok" and {row["commit"] for row in catalog.search()} == {second}
    stale = rig.http.post("/api/plugins/extension-packages/git/preview", headers=ADMIN, json={
        "url": old["url"], "ref": old["commit"], "path": old["path"], "source": "sea"})
    assert stale.status_code == 409 and stale.json()["reason"] == "not_in_source"
    # An installed one is updated out of the source, to the commit the owner approved.
    assert rig.nerva("install", "--catalog", "sea/winds", "--yes").code == 0 and rig.accept()["status"] == "installed"
    rig.server.commit("acme/sea", winds(version="8.0.0"))
    held = rig.nerva("update", "winds", "--yes")
    assert held.code == 1 and "exactly what is installed" in held.err
    gone = rig.nerva("source", "remove", "sea")
    assert gone.code == 0 and catalog.search() == [] and rig.packages.get("winds") is not None
    lost = rig.nerva("update", "winds", "--yes")
    assert lost.code == 1 and "sea" in lost.err


def test_a_card_that_no_longer_says_what_is_asked_for_lists_nothing(rig):
    _listed(rig)
    card = rig.tasks[1]
    for name, value in (("commit", "0" * 40), ("url", "https://elsewhere.example.com/a/b"), ("index_sha256", "0" * 64)):
        real = card["payload"][name]
        card["payload"][name] = value
        assert rig.accept(1)["reason"] == "payload_changed", name
        card["payload"][name] = real
        rig.closed.clear()
    assert catalog.search() == []
    # Declined: the row stands for nothing, and the same source can be asked for again.
    rig.closed.add(1)
    assert rig.nerva("source", "list").out.count("sea") == 0
    assert rig.nerva("source", "add", rig.url, "--path", "ext").code == 0 and rig.accept(2)["status"] == "ok"
    assert rig.accept(1)["reason"] == "not_requested"
    taken = rig.nerva("source", "add", rig.url, "--name", "sea")
    assert taken.code == 1 and "choose another" in taken.err


def test_folders_that_do_not_hold_up_are_named_and_never_offered(rig):
    rig.server.commit("acme/sea", {
        **files("ext/boats"), **files("ext/copy"), **files("ext/bad", {**DESCRIPTOR, "id": "Bad Id"}),
        "ext/half/extension.json": json.dumps({**DESCRIPTOR, "id": "half"}), **files("ext/sp ace", {**DESCRIPTOR, "id": "space"}),
        "ext/huge/extension.json": " " * 70_000, "ext/huge/main.py": "x", "ext/huge/test_extension.py": "x"})
    assert rig.nerva("source", "add", rig.url).code == 0 and rig.accept()["status"] == "ok"
    [row] = json.loads(rig.nerva("source", "list", "--json").out)["sources"]
    assert row["extensions"] == 1 and {(item["path"], item["reason"]) for item in row["refused"]} == {
        ("ext/copy", "id_twice_in_source"), ("ext/bad", "invalid_extension_id"), ("ext/half", "file_missing"),
        ("ext/huge", "file_too_large"), ("", "unsafe_path")}
    assert [found["id"] for found in catalog.search()] == ["boats"]
    empty = rig.server.commit("acme/none", {"README.md": "x"})
    assert empty and rig.nerva("source", "add", rig.server.url("acme/none")).code == 1


def test_declined_sources_hold_no_place(rig, monkeypatch):
    monkeypatch.setattr(catalog, "MAX_SOURCES", 2)
    rig.server.commit("acme/sea", files())
    for number in range(4):
        asked = rig.nerva("source", "add", rig.url, "--name", f"s{number}")
        assert asked.code == 0, asked.all
        rig.closed.add(number + 1)
    rig.closed -= {4}                                                          # that one waits, so it counts
    assert rig.nerva("source", "add", rig.url, "--name", "s5").code == 0
    full = rig.nerva("source", "add", rig.url, "--name", "s6")
    assert full.code == 1 and "at most 2 sources" in full.err and rig.nerva("source", "list").out.count("waits") == 2


def test_a_folder_with_very_many_files_is_read_once_and_does_not_hold_the_hub(monkeypatch):
    """The server decides how large a folder is: 40 extensions beside 20,000 files."""
    import asyncio
    import threading

    from agents.core.extensions import git_read
    from agents.core.extensions.git_source import Address

    objects, read = {}, []

    def put(kind, body):
        oid = git_read._name(kind, body)
        objects[oid] = (kind, body)
        return oid

    def tree(rows):
        return put("tree", b"".join(f"{mode} {name}".encode() + b"\0" + bytes.fromhex(oid) for name, mode, oid in rows))

    raw = put("blob", json.dumps(DESCRIPTOR).encode())
    inner = tree((name, "100644", raw) for name in ("extension.json", "main.py", "test_extension.py"))
    top = tree([(f"e{n}", "40000", inner) for n in range(40)] + [(f"f{n}", "100644", raw) for n in range(20_000)])
    real = git_read.Snapshot._entries

    def counted(self, oid):
        read.append((oid, threading.current_thread() is threading.main_thread()))
        return real(self, oid)

    class Repository:
        async def resolve(self, _ref):
            return "a" * 40

        async def at(self, commit):
            return git_read.Snapshot(self, commit, top, objects)

    async def opened(address, _ask):
        return address, Repository()

    monkeypatch.setattr(git_read.Snapshot, "_entries", counted)
    monkeypatch.setattr(catalog, "open_repository", opened)
    row = asyncio.run(catalog.read_index(Address("https://git.example.com/a/b"), None))
    assert len(row["entries"]) == 40 and sum(oid == top for oid, _here in read) <= 2
    assert not any(here for _oid, here in read)


def test_a_damaged_list_of_sources_is_said_and_never_written_over(rig):
    _listed(rig)
    path = catalog._path()
    rows = json.loads(path.read_text())
    path.write_text("{", encoding="utf-8")
    for command in (("source", "list"), ("search",), ("source", "add", rig.url, "--path", "ext"), ("source", "remove", "sea")):
        told = rig.nerva(*command)
        assert told.code == 1 and "cannot be read" in told.err, command
    assert rig.accept(1)["status"] == "refused" and path.read_text() == "{"
    # A row edited by hand to another place is not offered.
    rows["sources"]["sea"] = {"active": {**rows["sources"]["sea"]["pending"]["row"], "url": "file:///etc"}, "pending": None}
    path.write_text(json.dumps(rows))
    assert catalog.search() == [] and rig.nerva("source", "list").code == 0


def test_the_sources_are_the_owners_and_the_card_shows_whole_in_the_inbox(rig):
    for method, path in (("GET", ""), ("POST", ""), ("POST", "/sea/refresh"), ("DELETE", "/sea")):
        assert rig.http.request(method, "/api/plugins/extension-sources" + path, headers={"X-User-Token": "u"},
                                json={}).status_code in (401, 403)
        if method != "GET":
            crossed = rig.http.request(method, "/api/plugins/extension-sources" + path, json={"url": rig.url},
                                       headers={**ADMIN, "sec-fetch-site": "cross-site"})
            assert crossed.status_code == 403
    _listed(rig)
    assert rig.accept()["status"] == "ok" and rig.nerva("install", "--catalog", "sea/boats", "--yes").code == 0
    for number, kind in ((1, "extensions.source_add"), (2, "extensions.install")):
        card = rig.tasks[number]["payload"]
        shown = rig.http.get(f"/api/autonomy/tasks/{number}/preview", headers=ADMIN).json()
        assert shown["kind"] == kind and shown["summary"].startswith("Read")
        text = "\n".join(f"{row['field']} {row['value']}" for row in shown["effects"])
        for value in card["preview"].values():
            for part in value if isinstance(value, list) else [value]:
                assert part[:400] in text and part[400:800] in text, (kind, part)
