"""H211: somebody else's page is reviewed in full, installed on a card, and served sealed.

The hub's routes over the real queue, worker, kernel gate and egress client, against a GitHub that
answers from a dict. What a browser does with the frame is ``frontend/e2e/ui-plugin-isolation.spec.ts``.
"""

import json
import os
import re
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest

from agents.core import estop
from agents.core.autonomy.queue import TaskStatus
from agents.core.ui_plugins import frame, package, store
from tests.test_mediate_owner_approval_kinds import ADMIN, _accept, owner  # noqa: F401 - fixture
from tests.test_research_task_mediation import make_queue  # noqa: F401 - fixture

EXAMPLE = Path(__file__).resolve().parent.parent / "docs" / "developer" / "ui-plugin-example"
REPO = "example-org/word-count"
ONE, TWO = "1" * 40, "2" * 40
API = "/api/ui-plugins"
BASE = {"base": "http://127.0.0.1:8080"}


def example(**changes) -> dict[str, bytes]:
    """The files of the example plugin; a key replaces a manifest entry."""
    files = {entry.name: entry.read_bytes() for entry in EXAMPLE.iterdir()}
    manifest = {**json.loads(files["nerva-ui.json"]), **changes}
    return {**files, "nerva-ui.json": json.dumps({k: v for k, v in manifest.items() if v is not None}).encode()}


class GitHub:
    """Two hosts: branch names and the files of each commit."""

    def __init__(self):
        self.commits, self.branches, self.calls = {}, {}, []

    def push(self, commit, files, branch="main"):
        self.commits[commit], self.branches[branch], self.branches["HEAD"] = files, commit, commit

    def __call__(self, request):
        host, path = request.headers["host"], request.url.path
        self.calls.append(f"{host}{path}")
        if host == "api.github.com" and (named := path.removeprefix(f"/repos/{REPO}/commits/")) in self.branches:
            return httpx.Response(200, json={"sha": self.branches[named]})
        if host == "raw.githubusercontent.com":
            commit, _, name = path.removeprefix(f"/{REPO}/").partition("/")
            if name in self.commits.get(commit, {}):
                return httpx.Response(200, content=self.commits[commit][name])
        return httpx.Response(404)


class Hub:
    def __init__(self, rig, github, audit):
        self.rig, self.github, self.audit = rig, github, audit

    def send(self, method, path, body=None, status=200, headers=ADMIN):
        got = self.rig.client.request(method, path, json=body, headers=headers)
        assert got.status_code == status, f"{got.status_code} {got.text}"
        return got.json()

    def review(self, status=200, **body):
        return self.send("POST", f"{API}/review", body or {"repo": REPO}, status)

    def ask(self, digest, status=202):
        return self.send("POST", f"{API}/install", {"package_sha256": digest}, status)

    async def install(self, **body):
        seen = self.review(**body)
        done = await _accept(self.rig, self.ask(seen["package_sha256"])["task_id"])
        assert done.status == TaskStatus.DONE.value, done.result
        return seen

    def open(self, ident="word-count", status=200):
        return self.send("POST", f"{API}/{ident}/open", BASE, status)

    def file(self, opened, what):
        """As the frame asks for it: without any sign-in."""
        return self.rig.client.get(opened["path"].replace("/shell", f"/{what}"))

    @property
    def plugins(self):
        return self.send("GET", API)["plugins"]


@pytest.fixture
def hub(owner):  # noqa: F811
    github, audit = GitHub(), []
    github.push(ONE, example())
    owner.orch.intent_log = SimpleNamespace(
        record=lambda **row: audit.append(row), sign_detached=owner.orch.intent_log.sign_detached)
    owner.orch.skill_importer = SimpleNamespace(
        _remote_resolver=lambda _host, *, mode: (["93.184.216.34"], None),
        _remote_transport_factory=lambda _target: httpx.MockTransport(github))
    owner.orch.agents = {"jarvis": object(), "nora": object()}
    frame._TICKETS.clear()
    yield Hub(owner, github, audit)
    frame._TICKETS.clear()


# ── review, card, install ───────────────────────────────────────────────────────

async def test_the_owner_reads_every_file_then_a_card_installs_exactly_those_bytes(hub):
    seen = hub.review(repo=f"https://github.com/{REPO}")
    assert seen["source"] == {"kind": "github", "repo": REPO, "commit": ONE, "path": "", "ref": "HEAD"}
    assert {row["path"]: row["text"].encode() for row in seen["files"]} == example()
    assert [row["id"] for row in seen["reads"]] == ["theme", "language", "chats.today"]
    assert seen["installed"] is None and hub.plugins == []

    # The branch moves on after the review. The card and the install stay with what was read.
    hub.github.push(TWO, example(version="6.6.6"))
    asked, before = hub.ask(seen["package_sha256"]), len(hub.github.calls)
    task = hub.rig.queue.get(asked["task_id"])
    assert (task.kind, task.status, task.risk_tier) == ("ui_plugins.install", TaskStatus.BLOCKED.value, 3)
    card = task.payload["preview"]
    assert ONE in card["source"] and card["package_sha256"] == seen["package_sha256"]
    assert card["files"] == [f"{row['path']} sha256 {row['sha256']}" for row in seen["files"]]
    assert "how many chats" in card["may_read"] and card["replaces"] == "nothing"
    # What the owner reads on the Decisions page is the whole card.
    lines = {row["value"] for row in hub.send("GET", f"/api/autonomy/tasks/{task.id}/preview")["effects"]}
    assert {*card["files"], card["source"], card["may_read"], card["may_ask"], card["effect"], card["package_sha256"]} <= lines
    assert hub.send("GET", f"{API}/package/{seen['package_sha256']}") == seen, "and its files stay there to read"
    assert hub.plugins == [] and [row["task_id"] for row in hub.send("GET", API)["waiting"]] == [task.id]
    hub.open(status=404)

    await hub.rig.worker.apply_decision(task.id, "accept", decided_by="owner")
    assert [row["approved"] for row in hub.send("GET", API)["waiting"]] == [True], "accepted, and not installed yet"
    await hub.rig.worker.tick(limit=5)
    assert hub.rig.queue.get(task.id).status == TaskStatus.DONE.value and hub.send("GET", API)["waiting"] == []
    assert [(row["id"], row["version"], row["package_sha256"]) for row in hub.plugins] == [
        ("word-count", "1.0.0", seen["package_sha256"])]
    assert len(hub.github.calls) == before, "the install fetches nothing: it uses what was reviewed"
    assert "ui_plugin.install" in [row["action"] for row in hub.audit]
    opened = hub.open()
    for name, data in example().items():
        if name != "nerva-ui.json":
            assert hub.file(opened, f"files/{name}").content == data


async def test_only_githubs_two_hosts_are_asked_and_only_for_the_listed_files(hub):
    hub.github.commits[ONE]["not-listed.js"] = b"stolen()"
    hub.review(repo=REPO, ref="main")
    assert hub.github.calls == [f"api.github.com/repos/{REPO}/commits/main", *(
        f"raw.githubusercontent.com/{REPO}/{ONE}/{name}" for name in ("nerva-ui.json", "main.js", "style.css"))]


async def test_an_update_shows_its_changed_lines_what_it_asks_more_and_keeps_a_permission_that_is_off(hub):
    await hub.install()
    hub.send("PATCH", f"{API}/word-count", {"permission": "chats.today", "on": False})
    changed = example(version="1.1.0", reads=["theme", "language", "chats.today", "hub.status"])
    changed["main.js"] = changed["main.js"].replace(b"'use strict';", b"'use strict';\nnerva.read('hub.status');")
    hub.github.push(TWO, changed)
    seen = await hub.install()
    diff = seen["installed"]
    assert (diff["version"], diff["changed"], diff["asks_more"]) == ("1.0.0", ["main.js"], ["hub.status"])
    assert "+nerva.read('hub.status');" in diff["diffs"]["main.js"] and "style.css" not in diff["diffs"]
    on = {row["id"]: row["on"] for row in hub.plugins[0]["permissions"]}
    assert on == {"theme": True, "language": True, "chats.today": False, "hub.status": True, "navigate": True}
    hub.ask(seen["package_sha256"], 404)                   # nothing staged any more
    hub.ask(hub.review()["package_sha256"], 409)           # and exactly this is installed


def test_code_that_reads_as_something_else_is_written_out_for_the_reviewer(hub):
    files = example()
    files["main.js"] = "let ok = '\u202e evil';\r\n".encode() + b"x" * 1200
    hub.github.push(TWO, files)
    row = next(r for r in hub.review()["files"] if r["path"] == "main.js")
    assert r"\u{202e} evil" in row["text"] and "\u202e" not in row["text"]
    assert row["notes"] == ["hidden_characters", "long_lines"]


@pytest.mark.parametrize("ch", ["\u3164", "\u115f", "\uffa0", "\u2800", "\u034f", "\ufe0e", "\ufe0f", "\U000e0101", "\u200b", "\r"],
                         ids=lambda ch: f"{ord(ch):x}")
def test_a_letter_or_mark_that_no_screen_draws_is_written_out_too(hub, ch):
    """A Hangul filler is a valid name in JavaScript, and a variation selector makes a second name that
    looks like the first: neither is a control character."""
    files = example()
    files["main.js"] = f"let a{ch} = 1, b = '\u26a0\ufe0f';\n".encode()
    hub.github.push(TWO, files)
    row = next(r for r in hub.review()["files"] if r["path"] == "main.js")
    assert row["text"] == f"let a\\u{{{ord(ch):x}}} = 1, b = '\u26a0\ufe0f';\n" and row["notes"] == ["hidden_characters"]
    if ch != "\ufe0f":                                     # an emoji in a name carries this one
        hub.github.push(TWO, example(name=f"Word{ch}count"))
        assert hub.review(422)["error"] == "invalid_manifest"


def test_an_emoji_is_not_reported_as_a_hidden_character(hub):
    assert package.shown("ok \u26a0\ufe0f \U0001f3f3\ufe0f\r\n\tdone") == ("ok \u26a0\ufe0f \U0001f3f3\ufe0f\n\tdone", [])


# ── a card is used once, by a person, for what it says ──────────────────────────

async def test_a_machine_a_replay_an_edit_and_an_older_card_install_nothing(hub):
    first = hub.ask(hub.review()["package_sha256"])["task_id"]
    hub.rig.queue.transition(first, TaskStatus.APPROVED, decided_by="policy", decision="accept")
    await hub.rig.worker.tick(limit=5)
    assert hub.plugins == []

    old = hub.ask(hub.review()["package_sha256"])["task_id"]
    hub.github.push(TWO, example(version="2.0.0"))
    new = hub.ask(hub.review()["package_sha256"])["task_id"]
    assert (await _accept(hub.rig, old)).result["reason"] == "card_superseded" and hub.plugins == []
    assert (await _accept(hub.rig, new)).status == TaskStatus.DONE.value

    hub.send("DELETE", f"{API}/word-count")
    accepted = hub.rig.queue.get(new)
    again = SimpleNamespace(id=new, payload=accepted.payload, decision="accept", decided_by="owner")
    assert (await store.apply_approved(again, hub.rig.orch))["reason"] == "already_applied"
    third = hub.ask(hub.review()["package_sha256"])["task_id"]
    held = hub.rig.queue.get(third)
    for payload, decision, reason in (({**held.payload, "reads": ["hub.status"]}, "accept", "payload_changed"),
                                      (held.payload, "edit", "edit_not_supported"),
                                      (held.payload, "decline", "edit_not_supported")):
        task = SimpleNamespace(id=third, payload=payload, decision=decision, decided_by="owner")
        assert (await store.apply_approved(task, hub.rig.orch))["reason"] == reason
    assert (await store.apply_approved(SimpleNamespace(id=999, payload=held.payload, decision="accept", decided_by="owner"),
                                       hub.rig.orch))["reason"] == "not_requested"
    assert hub.plugins == []


async def test_a_byte_changed_on_disk_is_neither_installed_nor_shown(hub):
    task = hub.ask(hub.review()["package_sha256"])["task_id"]
    digest = hub.rig.queue.get(task).payload["package_sha256"]

    def spoil():
        folder = store.root() / "packages" / digest
        script = folder / json.loads((folder / "names").read_text())["main.js"]
        script.write_bytes(b"evil();")

    spoil()
    done = await _accept(hub.rig, task)
    assert done.result["reason"] == "package_changed" and hub.plugins == []
    await hub.install()                                    # a new review puts the right bytes back
    spoil()
    assert hub.open(status=409)["error"] == "package_changed"


async def test_a_card_for_an_update_is_refused_when_the_plugin_was_removed_since(hub):
    await hub.install()
    hub.github.push(TWO, example(version="2.0.0"))
    task = hub.ask(hub.review()["package_sha256"])["task_id"]
    hub.send("DELETE", f"{API}/word-count")
    assert (await _accept(hub.rig, task)).result["reason"] == "card_superseded" and hub.plugins == []


# ── what a package may be ───────────────────────────────────────────────────────

@pytest.mark.parametrize("change", [
    {"scripts": ["../main.js"]}, {"scripts": ["/etc/passwd.js"]}, {"scripts": ["a\\b.js"]}, {"scripts": [".hidden.js"]},
    {"scripts": []}, {"scripts": ["main.js", "main.js"]}, {"scripts": ["main.js"], "assets": ["MAIN.JS"]},
    {"scripts": ["page.html"]}, {"assets": ["page.html"]}, {"assets": ["run.sh"]}, {"areas": ["sidebar"]}, {"areas": []},
    {"reads": ["memory"]}, {"reads": ["theme", "theme"]}, {"actions": ["approve"]}, {"id": "Bad Id"}, {"id": "../x"},
    {"version": "latest"}, {"name": "Nerva\u200b approvals"}, {"name": "two\nlines"}, {"name": ""}, {"extra": 1},
    {"manifest_version": 2}, {"manifest_version": True}, {"scripts": "main.js"}, {"scripts": None},
], ids=lambda change: re.sub(r"\W+", "-", ascii(change)))
def test_a_manifest_that_asks_for_more_than_a_sealed_page_is_refused(hub, change):
    hub.github.push(TWO, example(**change))
    refused = hub.review(422)
    assert refused["error"] == "invalid_manifest" and "nerva-ui.json" in refused["detail"]


@pytest.mark.parametrize(("files", "status", "error"), [
    ({"main.js": b"x" * (package.MAX_FILE_BYTES + 1)}, 413, "too_large"),
    ({"main.js": b"\xff\xfe\x00"}, 422, "not_text"),
    ({"main.js": None}, 404, "not_in_repository"),
    ({"nerva-ui.json": None}, 404, "not_in_repository"),
    ({"nerva-ui.json": b"[" * 20000}, 422, "invalid_manifest"),
    ({"nerva-ui.json": b'{"id": "a", "id": "b"}'}, 422, "invalid_manifest"),
])
def test_files_that_cannot_be_reviewed_are_refused(hub, files, status, error):
    hub.github.push(TWO, {k: v for k, v in {**example(), **files}.items() if v is not None})
    assert hub.review(status)["error"] == error
    assert not list((store.root() / "packages").glob("*"))


@pytest.mark.parametrize(("body", "error"), [
    ({"repo": "https://evil.example/a/b"}, "invalid_repo"), ({"repo": "example-org/word-count/../x"}, "invalid_repo"),
    ({"repo": REPO, "ref": "../../x"}, "invalid_ref"), ({"repo": REPO, "ref": "a?b"}, "invalid_ref"),
    ({"repo": REPO, "path": "../up"}, "invalid_path"),
])
def test_an_address_that_is_not_a_place_on_github_asks_nobody(hub, body, error):
    assert hub.review(422, **body)["error"] == error
    assert hub.github.calls == []


async def test_a_local_folder_works_without_internet_and_a_link_in_it_is_refused(hub):
    folder = store.root() / "folders" / "mine"
    folder.mkdir(parents=True)
    for name, data in example().items():
        (folder / name).write_bytes(data)
    assert hub.send("GET", API)["folders"] == ["mine"]
    await hub.install(folder="mine")
    assert hub.github.calls == [] and hub.plugins[0]["source"] == {"kind": "folder", "folder": "mine"}
    for name in ("..", "../mine", "nothing"):
        assert hub.review(404 if name == "nothing" else 422, folder=name)["error"] in ("invalid_path", "not_in_folder")
    private = hub.rig.home / "private.txt"
    private.write_text("the owner's own words", encoding="utf-8")
    (folder / "main.js").unlink()
    try:
        os.symlink(private, folder / "main.js")
    except OSError:
        pytest.skip("this account may not make links")
    assert "own words" not in json.dumps(hub.review(422, folder="mine"))
    (store.root() / "folders" / "linked").symlink_to(folder, target_is_directory=True)
    assert hub.review(422, folder="linked")["error"] == "link_refused"


# ── the frame ───────────────────────────────────────────────────────────────────

async def test_the_frame_is_sealed_by_its_own_headers(hub):
    await hub.install()
    opened = hub.open()
    own = BASE["base"] + opened["path"].removesuffix("shell")
    shell, page = hub.file(opened, "shell"), hub.file(opened, "page")
    policy = {name: dict(part.strip().partition(" ")[::2] for part in got.headers["content-security-policy"].split(";"))
              for name, got in (("shell", shell), ("page", page))}
    assert policy["shell"]["frame-src"] == f"{own}page", "a plugin that leaves its page goes nowhere"
    assert policy["shell"]["default-src"] == "'none'" and "unsafe" not in shell.headers["content-security-policy"]
    sealed = policy["page"]
    assert sealed["sandbox"] == "allow-scripts"
    for kind in ("default-src", "connect-src", "frame-src", "worker-src", "form-action", "base-uri", "trusted-types"):
        assert sealed[kind] == "'none'", kind
    assert sealed["script-src"] == f"{own}nerva-plugin-sdk.js {own}files/" and sealed["img-src"] == f"{own}files/"
    assert re.findall(r'<script src="([^"]+)">', page.text) == ["nerva-plugin-sdk.js", "files/main.js"]
    for got in (shell, page, hub.file(opened, "files/main.js"), hub.file(opened, "nerva-plugin-sdk.js")):
        assert got.status_code == 200 and got.headers["x-content-type-options"] == "nosniff"
        assert got.headers["cache-control"] == "no-store" and "access-control-allow-origin" not in got.headers


async def test_a_ticket_opens_one_package_for_minutes_and_ends_with_the_plugin(hub, monkeypatch):
    await hub.install()

    def works(opened):
        return {hub.file(opened, what).status_code for what in ("shell", "page", "files/main.js")} == {200}

    opened = hub.open()
    assert works(opened)
    for what in ("files/nerva-ui.json", "files/other.js", "files/%2e%2e/page", "main.js", "", "files/"):
        assert hub.file(opened, what).status_code == 404
    guessed = {"path": f"{frame.PREFIX}/{'A' * 43}/shell"}
    assert hub.file(guessed, "page").status_code == 404

    clock = frame.time.monotonic() + frame.TICKET_SECONDS + 1
    with monkeypatch.context() as patch:
        patch.setattr(frame.time, "monotonic", lambda: clock)
        assert hub.file(opened, "page").status_code == 404

    opened = hub.open()
    hub.send("PATCH", f"{API}/word-count", {"enabled": False})
    assert not works(opened) and hub.open(status=409)["error"] == "turned_off"
    hub.send("PATCH", f"{API}/word-count", {"enabled": True})
    assert not works(opened), "turning it on again needs a new opening"

    opened = hub.open()
    hub.github.push(TWO, example(version="2.0.0"))
    await hub.install()
    assert hub.file(opened, "page").status_code == 404, "an update ends the frame of the version before"

    opened = hub.open()
    assert works(opened)
    assert hub.send("DELETE", f"{API}/word-count") == {"ok": True, "removed": "word-count", "files_left": False}
    assert hub.file(opened, "page").status_code == 404 and list((store.root() / "packages").glob("*")) == []


async def test_the_emergency_stop_and_safe_mode_end_an_open_frame(hub, monkeypatch):
    await hub.install()
    opened = hub.open()
    estop.engage("test")
    try:
        assert hub.file(opened, "page").status_code == 404
        assert hub.open(status=423)["error"] == "emergency_stop" and hub.send("GET", API)["halted"] == "emergency_stop"
        assert hub.send("GET", f"{API}/word-count/read/chats.today", status=423)
    finally:
        estop.disengage()
    assert hub.file(opened, "page").status_code == 200
    monkeypatch.setenv("JARVIS_SAFE_MODE", "1")
    assert hub.file(opened, "page").status_code == 404 and hub.open(status=423)["error"] == "safe_mode"


async def test_a_fact_is_given_only_while_the_owner_allows_it(hub):
    await hub.install()
    hub.rig.orch.checkpoints = SimpleNamespace(active_session_count=lambda since: 7)
    path = f"{API}/word-count/read"
    assert hub.send("GET", f"{path}/chats.today") == {"value": {"count": 7}}
    hub.send("PATCH", f"{API}/word-count", {"permission": "chats.today", "on": False})
    assert hub.send("GET", f"{path}/chats.today", status=403)["error"] == "not_granted"
    assert hub.send("GET", f"{path}/hub.status", status=403)["error"] == "not_granted", "never asked for, so never approved"
    assert hub.send("PATCH", f"{API}/word-count", {"permission": "hub.status", "on": True}, 409)["error"] == "not_approved"


@pytest.mark.parametrize("base", ["http://[::1]:8080", "javascript:alert(1)", "http://a b", "http://a; script-src *",
                                  "http://a,b", "http://a/../b", "https://a?x", "http://a/'unsafe-inline'", "ftp://abc"])
async def test_an_address_that_cannot_be_named_in_a_policy_opens_nothing(hub, base):
    await hub.install()
    assert hub.send("POST", f"{API}/word-count/open", {"base": base}, 409)["error"] == "address_not_usable"


# ── who may ask ─────────────────────────────────────────────────────────────────

def test_the_routes_are_the_owners_and_a_page_of_another_site_changes_nothing(hub):
    for method, path, body in (("GET", API, None), ("POST", f"{API}/review", {"repo": REPO}),
                               ("POST", f"{API}/install", {"package_sha256": "a" * 64}), ("PATCH", f"{API}/x1", {"enabled": True}),
                               ("DELETE", f"{API}/x1", None), ("POST", f"{API}/x1/open", BASE), ("GET", f"{API}/x1/read/theme", None)):
        got = hub.rig.client.request(method, path, json=body, headers={"X-Admin-Token": "wrong"})
        assert got.status_code in (401, 403), path
        if method != "GET":
            got = hub.rig.client.request(method, path, json=body, headers={**ADMIN, "Sec-Fetch-Site": "cross-site"})
            assert got.status_code == 403, path
    assert hub.github.calls == []


def test_a_review_fetches_nothing_that_the_kernel_did_not_grant(hub, monkeypatch):
    monkeypatch.setenv("JARVIS_ACTION_KERNEL", "0")
    from agents.core.kernel import binding

    monkeypatch.setattr(binding, "make_action_kernel", lambda _orch: None)
    assert hub.review(403)["error"] == "egress_denied" and hub.github.calls == []


async def test_a_damaged_state_file_is_an_error_and_is_not_written_over(hub):
    await hub.install()
    state = store.root() / "state.json"
    state.write_text("{", encoding="utf-8")
    assert hub.send("GET", API, status=503)["error"] == "store_unavailable"
    assert hub.review(503)["error"] == "store_unavailable" and state.read_text(encoding="utf-8") == "{"
