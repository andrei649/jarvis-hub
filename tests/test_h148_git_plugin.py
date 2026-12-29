"""H148: an extension from a Git address is reviewed, installed as a signed package and removed.

The hub's own governed client reads a real Git repository through its transport seam
(``tests/support/git_server.py``); the rest is the rig of H028. The rules the frozen contract asks
for hold here: an address is never a direct install, only a card in the same queue.
"""
from __future__ import annotations

import hashlib
import json
import zlib

import httpx
import pytest

from agents.core.extensions import git_read
from agents.core.extensions.capabilities import CAPABILITY_REGISTRY
from agents.core.extensions.git_read import GitRefused
from agents.core.extensions.git_source import parse_address, readable
from agents.core.kernel import Decision, Verdict
from agents.core.routers import extension_packages
from tests.support.extension_rig import ADMIN, DESCRIPTOR, SOURCE, TEST, Rig
from tests.support.git_server import GitServer

V2 = {**DESCRIPTOR, "version": "1.3.0"}


def files(folder="", descriptor=DESCRIPTOR, source=SOURCE, test=TEST):
    base = f"{folder}/" if folder else ""
    return {f"{base}extension.json": json.dumps(descriptor), f"{base}main.py": source, f"{base}test_extension.py": test}


@pytest.fixture
def rig(tmp_path, monkeypatch):
    made = Rig(tmp_path, monkeypatch)
    made.server = GitServer(tmp_path / "server")
    made.egress = []
    monkeypatch.setattr(extension_packages, "_git_transport", made.server.seam)

    def kernel(action):
        made.egress.append((action.kind, action.payload["method"], action.payload["host"]))
        return Decision(verdict=Verdict.GRANT, reason="")

    monkeypatch.setattr("agents.core.kernel.binding.make_action_kernel", lambda _orch: kernel)
    yield made
    made.close()


def _post(rig, what, body, headers=ADMIN):
    return rig.http.post(f"/api/plugins/extension-packages/git/{what}", json=body, headers=headers)


def _install_body(seen, **more):
    return {key: seen[key] for key in ("url", "commit", "path", "ref", "pins")} | more


def test_a_git_url_is_reviewed_installed_signed_and_removed(rig):
    commit = rig.server.commit("acme/boats", {"README.md": "x", **files("extensions/boats")}, tag="v1")
    url = rig.server.url("acme/boats")

    looked = rig.nerva("install", "--git", url, "--path", "extensions/boats", answer="n\n")
    assert looked.code == 1 and rig.tasks == {} and rig.runner.runs == []      # reading it changed nothing
    for shown in (commit, "def call(tool, payload):", "class BoatsTest", "not who wrote it", CAPABILITY_REGISTRY["tools"].risk):
        assert shown in looked.out, shown
    # The branch moves between the review and the yes: what was reviewed is what is asked for.
    seen = _post(rig, "preview", {"url": url, "path": "extensions/boats"}).json()
    rig.server.commit("acme/boats", files("extensions/boats", source=SOURCE.replace("[:80]", "[:8]")))
    assert _post(rig, "install", _install_body(seen)).json()["ok"] is True
    [task] = rig.tasks.values()
    assert task["kind"] == "extensions.install" and rig.packages.get("boats") is None      # a card, not an install
    assert task["payload"]["provenance"] == {"kind": "git", "url": url, "commit": commit, "path": "extensions/boats"}
    said = task["payload"]["preview"]["provenance"]
    assert commit in said and url in said and "not who wrote it" in said and "owner-asserted" not in said
    assert rig.accept(by="policy")["reason"] == "human_decision_required"

    assert rig.accept()["status"] == "installed"
    record = rig.packages.get("boats")
    assert rig.packages.verify("boats") and rig.packages.signing.verify(record.manifest, record.signature)
    assert (record.path / "main.py").read_text() == SOURCE
    shown = rig.nerva("show", "boats")
    assert commit in shown.out and url in shown.out and "signed by this hub" in shown.out
    assert rig.nerva("consent", "boats", "--yes").code == 0 and rig.nerva("activate", "boats").code == 0
    assert rig.call("boats.summarize", {"text": "from git"})["result"] == {"summary": "from git"}

    assert rig.nerva("remove", "boats", "--yes").code == 0
    assert rig.packages.list_records(include_retained=True) == [] and rig.package_files() == []
    assert not rig.rpc.allows("boats.summarize") and rig.consents() == ()
    assert {row[0] for row in rig.egress} == {"plugin.egress"} and len(rig.egress) == len(rig.server.asked)


def test_an_update_reads_the_same_address_again(rig):
    rig.server.commit("acme/boats", files(), branch="stable")
    url = rig.server.url("acme/boats")
    assert rig.nerva("install", "--git", url, "--ref", "stable", "--yes").code == 0 and rig.accept()["status"] == "installed"
    same = rig.nerva("update", "boats", "--yes")
    assert same.code == 1 and "exactly what is installed" in same.err and len(rig.tasks) == 1
    newest = rig.server.commit("acme/boats", files(descriptor=V2), branch="stable")
    rig.server.commit("acme/boats", files(descriptor={**DESCRIPTOR, "version": "9.0.0"}), branch="wild")
    assert rig.nerva("update", "boats", "--yes").code == 0
    payload = rig.tasks[2]["payload"]
    assert (payload["version"], payload["provenance"]["commit"], payload["provenance"]["ref"]) == ("1.3.0", newest, "stable")
    # Another extension under the address it came from is no update of this one.
    rig.server.commit("acme/boats", files(descriptor={**V2, "id": "tides", "version": "2.0.0"}), branch="stable")
    other = rig.nerva("update", "boats", "--yes")
    assert other.code == 1 and "tides" in other.err and len(rig.tasks) == 2


def test_only_the_bytes_that_were_shown_can_be_asked_for(rig):
    commit = rig.server.commit("acme/boats", files())
    seen = _post(rig, "preview", {"url": rig.server.url("acme/boats")}).json()
    assert seen["commit"] == commit and seen["checks"]["ok"] is True
    for name in seen["pins"]:
        moved = _post(rig, "install", _install_body(seen) | {"pins": {**seen["pins"], name: "0" * 64}})
        assert (moved.status_code, moved.json()["reason"]) == (422, "pin_mismatch"), name
    assert _post(rig, "install", _install_body(seen) | {"commit": "main"}).status_code == 422
    # The kinds the hub vouches for cannot be claimed by a request.
    claimed = rig.http.post("/api/plugins/extensions/install", headers=ADMIN, json={
        "manifest": DESCRIPTOR, "source": SOURCE, "test": TEST, "provenance": {"kind": "git"}})
    assert claimed.status_code == 422 and claimed.json()["reason"] == "invalid_provenance"
    assert rig.tasks == {} and rig.runner.runs == []


def test_the_review_shows_what_a_screen_hides_and_what_the_checks_refuse(rig):
    sneaky = SOURCE + "\n# \u202eeteled\u202c \u200bx\nimport os\n"
    rig.server.commit("acme/boats", files(source=sneaky))
    seen = _post(rig, "preview", {"url": rig.server.url("acme/boats")}).json()
    assert "\\u202eeteled\\u202c \\u200bx" in seen["source"]["text"] and seen["source"]["hidden"] == 3
    assert seen["checks"]["ok"] is False and seen["checks"]["reason"] == "source_rejected"
    asked = rig.nerva("install", "--git", rig.server.url("acme/boats"), "--yes")
    assert asked.code == 1 and "\u202e" not in asked.all and rig.tasks == {}


@pytest.mark.parametrize("address", [
    "http://git.example.com/a/b", "ssh://git@github.com/a/b", "git@github.com:a/b.git", "file:///etc", "ext::sh -c id",
    "--upload-pack=touch /tmp/x", "https://user:word@github.com/a/b", "https://127.0.0.1/a/b", "https://[::1]/a/b",
    "https://localhost/a/b", "https://github.com/a/b?x=1", "https://github.com/a/../b", "https://github.com/a/b#main",
    "https://github.com/a/b%2f..%2fc", "https://github.com", "", "https://github.com/a/b\nx", "https://git.example.com:99999/a/b",
])
def test_an_address_that_is_no_public_https_repository_is_refused_before_anything_is_asked(rig, address):
    refused = _post(rig, "preview", {"url": address})
    assert refused.status_code == 422 and rig.server.asked == [] and rig.egress == []
    if address:
        assert refused.json()["reason"] == "invalid_git_address" and "word" not in refused.json()["detail"].split()


def test_the_page_of_a_folder_and_the_short_form_name_the_same_repository():
    assert parse_address("https://github.com/acme/boats/tree/main/ext/boats") == parse_address(
        "acme/boats", "main", "ext/boats") == parse_address("https://GitHub.com/acme/boats/", "main", "/ext/boats/")
    assert parse_address("https://gitlab.com/group/sub/boats/-/tree/v1/ext").path == "ext"
    for ref in ("--force", "a..b", "a b", "a.lock", "/a"):
        with pytest.raises(GitRefused):
            parse_address("acme/boats", ref)
    for path in ("../x", "a/../../x", "a\\b", ".git", "a//b"):
        with pytest.raises(GitRefused):
            parse_address("acme/boats", "", path)


def test_a_server_that_refuses_moves_or_lies_changes_nothing_and_its_words_are_not_repeated(rig, monkeypatch):
    server, url = rig.server, rig.server.url("acme/boats")
    server.commit("acme/boats", {"README.md": "x", **files("one"), **files("two", {**DESCRIPTOR, "id": "tides"})})

    def told(**body):
        answer = _post(rig, "preview", {"url": url, **body})
        assert answer.status_code >= 400 and "private words" not in answer.text and rig.tasks == {}
        return answer.json()

    assert "one, two" in told()["detail"]                                      # the way out: which folders there are
    assert told(ref="nope")["reason"] == "ref_not_found" and told(path="three")["reason"] == "folder_not_found"
    assert told(ref="0" * 40)["reason"] == "commit_not_found"
    assert told(url=server.url("acme/none"))["reason"] == "not_a_git_repository"
    assert told(url="https://elsewhere.example.com/a/b")["reason"] == "git_unreachable"
    info = "/acme/boats.git/info/refs"
    for answer, reason in (
            (httpx.Response(302, headers={"location": "https://127.0.0.1/x"}), "address_moved"),
            (httpx.Response(200, text="<html>private words</html>"), "not_a_git_repository"),
            (httpx.Response(200, content=b"000eversion 2\n001dobject-format=sha256\n0000"), "git_format_unsupported"),
            (httpx.Response(500, text="private words"), "git_unreachable"),
            (httpx.Response(200, content=b"0" * (git_read.MAX_REFS_BYTES + 1)), "repository_too_large")):
        server.instead[info] = answer
        assert told(path="one")["reason"] == reason
    del server.instead[info]
    # A failed read says nothing about the next one.
    assert _post(rig, "preview", {"url": url, "path": "one"}).status_code == 200

    real, turned = server._answer, []

    def damaged(request):
        answer = real(request)
        if b"command=fetch" in request.content and not turned:
            turned.append(True)
            raw = bytearray(answer.content)
            raw[raw.index(b"PACK") + 20] ^= 0xFF
            return httpx.Response(200, content=bytes(raw))
        return answer

    monkeypatch.setattr(server, "_answer", damaged)
    assert told(path="one")["reason"] == "git_answer_damaged"


def test_a_link_a_missing_test_and_a_big_file_are_no_extension(rig):
    server, url = rig.server, rig.server.url("acme/boats")
    server.commit("acme/boats", files())
    work = server.root / "acme/boats.git-work"
    (work / "main.py").unlink()
    (work / "main.py").symlink_to("/etc/passwd")
    server.save("acme/boats")
    assert _post(rig, "preview", {"url": url}).json()["reason"] == "file_not_regular"
    (work / "main.py").unlink()
    server.commit("acme/boats", {"main.py": "x = 1\n" * 20_000})
    assert _post(rig, "preview", {"url": url}).json()["reason"] == "file_too_large"
    server.commit("acme/boats", {"main.py": SOURCE, "test_extension.py": None})
    assert _post(rig, "preview", {"url": url}).json()["reason"] == "file_missing"


def test_a_server_without_filters_and_a_history_of_changes_are_read_the_same(tmp_path):
    """A pack of a real repository holds deltas; a small server sends every file along."""
    import asyncio

    server = GitServer(tmp_path / "plain", filters=False)
    long = SOURCE + "".join(f"# line {n} of a file that is long enough to be stored as a difference\n" for n in range(400))
    for turn in range(4):
        commit = server.commit("a/b", {f"copy{turn}.txt": long + f"# {turn}\n", "main.py": long + f"# {turn}\n"})
    server.git("gc", "-q", "--aggressive", cwd=server.root / "a/b.git-work")

    async def read():
        client = httpx.AsyncClient(transport=httpx.MockTransport(server._answer))

        async def ask(method, url, body, _limit):
            return (await client.request(method, url, content=body)).content

        repository = await git_read.GitRepository(server.url("a/b"), ask).open()
        snapshot = await repository.at(await repository.resolve("main"))
        ids = {name: oid for name, (_mode, oid) in snapshot.folder("").items()}
        return snapshot.commit, ids, await snapshot.files(list(ids.values()), 1 << 20)

    got, ids, held = asyncio.run(read())
    assert got == commit and held[ids["main.py"]].decode() == long + "# 3\n" and held[ids["copy1.txt"]].decode() == long + "# 1\n"
    assert len(server.asked) == 3                                              # nothing was asked for twice


def _pack(*objects):
    body = b"PACK\0\0\0\2" + len(objects).to_bytes(4, "big") + b"".join(objects)
    return body + hashlib.sha1(body).digest()


def _object(kind, data, *, size=None, base=b""):
    size, first = len(data) if size is None else size, True
    head, value = bytearray(), size
    while first or value:
        byte = (kind << 4 | value & 15) if first else value & 0x7F
        value >>= 4 if first else 7
        head.append(byte | (0x80 if value else 0))
        first = False
    return bytes(head) + base + zlib.compress(data)


def test_a_hostile_pack_is_refused_and_does_not_grow_or_loop():
    good = _object(3, b"hello")
    oid = hashlib.sha1(b"blob 5\0hello").hexdigest()
    assert git_read.unpack(_pack(good)) == {oid: ("blob", b"hello")}
    insert = bytes([5, 6, 0x90, 5, 1]) + b"!"                                  # copy "hello", add "!"
    assert (b"hello!" in {body for _kind, body in git_read.unpack(_pack(_object(7, insert, base=bytes.fromhex(oid)), good)).values()})
    huge = git_read.MAX_OBJECT_BYTES + 1
    bomb = bytes([5]) + bytes([huge >> shift & 0x7F | 0x80 for shift in (0, 7, 14)]) + bytes([huge >> 21]) + b"\x90\x05"
    for name, pack in {
        "says it is small": _pack(_object(3, b"a" * 5000, size=5)), "says it is huge": _pack(_object(3, b"a", size=huge)),
        "a copy past the end": _pack(good, _object(7, bytes([5, 9, 0x90, 9]), base=bytes.fromhex(oid))),
        "a base that is not there": _pack(_object(7, insert, base=b"x" * 20)), "itself as the base": _pack(_object(6, insert, base=b"\0")),
        "a small delta of a huge file": _pack(good, _object(7, bomb, base=bytes.fromhex(oid))),
        "more objects than it has": _pack(good)[:8] + (2).to_bytes(4, "big") + _pack(good)[12:],
        "too many": b"PACK\0\0\0\2" + (1 << 31).to_bytes(4, "big") + b"\0" * 40, "cut short": _pack(good)[:-25], "nothing": b"",
    }.items():
        with pytest.raises(GitRefused):
            git_read.unpack(pack)
            pytest.fail(name)


def test_the_kernel_the_owner_and_the_switch_decide_whether_anything_is_read(rig, monkeypatch):
    rig.server.commit("acme/boats", files())
    body = {"url": rig.server.url("acme/boats")}
    assert _post(rig, "preview", body, headers={"X-User-Token": "u"}).status_code in (401, 403)
    assert _post(rig, "preview", body, headers={**ADMIN, "sec-fetch-site": "cross-site"}).status_code == 403
    monkeypatch.setattr("agents.core.kernel.binding.make_action_kernel", lambda _orch: lambda _action: Decision(
        verdict=Verdict.DENY, reason="kill_switch"))
    denied = _post(rig, "preview", body)
    assert denied.status_code == 403 and denied.json()["reason"] == "git_egress_denied"
    monkeypatch.setattr("agents.core.kernel.binding.make_action_kernel", lambda _orch: None)
    assert _post(rig, "preview", body).status_code == 403
    monkeypatch.setattr(rig.acquisition, "is_enabled", lambda: False)
    off = _post(rig, "preview", body)
    assert off.status_code == 409 and off.json()["reason"] == "acquisition_disabled" and "acquisition.enabled" in off.json()["detail"]
    assert rig.server.asked == []


def test_code_is_shown_line_by_line_as_it_is():
    assert readable("a\r\nb\tc\n") == ("a\nb\tc\n", 0) and readable("a\rb\x1b[2J") == ("a\\u000db\\u001b[2J", 2)
