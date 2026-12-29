"""H352 — an approved skill package is published to a repository the owner chose, by one pull
request behind a card; what that repository decides is recorded; and a publication is taken
back to the exact folder there was before.

Every test goes through the HTTP routes, the real approval queue and worker, the real
kernel gate and the real egress client. Only the socket is replaced: GitHub is
``tests/support/fake_github.py``, whose ids and merges are git's own."""

from __future__ import annotations

import io
import json
import logging
import shutil
import subprocess
import urllib.error
import zipfile
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import httpx
import pytest

from agents.cli.client import HubError, _error_details
from agents.cli.nerva import EXIT_FAILED, EXIT_OK, EXIT_USAGE, Context, main
from agents.core.autonomy import irreversible
from agents.core.autonomy.queue import TaskStatus
from agents.core.security.secret_broker import SecretBroker
from agents.core.skills import remote_publish
from agents.core.skills.marketplace import SkillMarketplace
from tests.support.fake_github import FakeGitHub
from tests.test_mediate_owner_approval_kinds import ADMIN, _accept, owner  # noqa: F401 — fixture
from tests.test_research_task_mediation import make_queue  # noqa: F401 — fixture

KEY = "fake+key/for=tests-0123456789"
API = "/api/skills/publishing"
FOLDER = "skills/trial-notes"
MD = "---\nname: trial-notes\ndescription: Summarize a project note.\nversion: {v}\nlicense: MIT\n---\n\nPut {what} first.\n"


class _Stopped(BaseException):
    """The hub goes away here."""


class Hub:
    def __init__(self, rig, github):
        self.rig, self.github, self.client = rig, github, rig.client
        self.market = rig.orch.marketplace
        self.audit = rig.audit

    def post(self, path, body=None, status=202):
        got = self.client.post(path, json=body if body is not None else {}, headers=ADMIN)
        assert got.status_code == status, got.text
        return got.json()

    def write(self, version, what="the decision", folder="trial-notes", md=None, **files):
        """The owner's local folder, published to the catalog and approved: its revision."""
        path = self.market.skills_dir / folder
        shutil.rmtree(path, ignore_errors=True)
        (path / "references").mkdir(parents=True)
        (path / "SKILL.md").write_bytes((md or MD.format(v=version, what=what)).encode())
        for name, data in {"references/a.txt": f"notes {version}\r\n".encode(), **files}.items():
            (path / name).write_bytes(data)
        name = self.post("/api/skills/marketplace/publish", {"name": folder}, 200)["published"]["name"]
        pending = self.market.versions_view(name)["current"]["revision"]
        self.post("/api/skills/marketplace/review",
                  {"name": name, "status": "approved", "expected_revision": pending}, 200)
        return self.market.versions_view(name)["current"]["revision"]

    def package(self, name="trial-notes"):
        """The files of the stored package, without this hub's signature."""
        revision = self.market.versions_view(name)["current"]["revision"]
        with zipfile.ZipFile(io.BytesIO(self.market.preview_package(name, revision))) as held:
            return {n: held.read(n) for n in held.namelist() if n != "SKILL.sig"}

    def ask(self, revision, name="trial-notes", status=202):
        return self.post(f"{API}/publish", {"name": name, "target": "example-org--skills",
                                            "expected_revision": revision}, status)

    async def accept(self, answer):
        return await _accept(self.rig, answer["task_id"])

    async def publish(self, revision):
        asked = self.ask(revision)
        done = await self.accept(asked)
        assert done.status == TaskStatus.DONE.value, done.result
        return asked["publication"]["id"]

    def state(self, ident):
        rows = self.client.get(API, headers=ADMIN).json()["publications"]
        return next(row for row in rows if row["id"] == ident)

    def refresh(self, ident, status=200):
        return self.post(f"{API}/{ident}/refresh", {}, status)["publication"]


@pytest.fixture
async def hub(owner, tmp_path, monkeypatch):  # noqa: F811
    rig, records = owner, []
    folder = tmp_path / "github"
    folder.mkdir()
    github = FakeGitHub(folder, key=KEY)
    rig.audit = records
    rig.orch.intent_log = SimpleNamespace(
        record=lambda **row: records.append(row), sign_detached=rig.orch.intent_log.sign_detached)
    rig.orch.secret_broker = SecretBroker()
    rig.orch.secret_broker.put("github_token", KEY)
    rig.orch.marketplace = SkillMarketplace(skills_dir=tmp_path / "skills", db_path=tmp_path / "market.db")
    rig.orch.skill_importer = SimpleNamespace(
        _remote_resolver=lambda _host, *, mode: (["93.184.216.34"], None),
        _remote_transport_factory=lambda _target: httpx.MockTransport(github))
    made = Hub(rig, github)
    done = await made.accept(made.post(f"{API}/targets", {"repo": "example-org/skills"}))
    assert done.status == TaskStatus.DONE.value and github.calls == []
    return made


def writes(github):
    return [call for call in github.calls if call[0] != "GET"]


async def test_an_approved_revision_opens_one_pull_request_and_rollback_restores_the_earlier_package(hub, caplog):
    caplog.set_level(logging.DEBUG)
    first = hub.write("1.0")
    package_one = hub.package()
    asked = hub.ask(first)
    task = hub.rig.queue.get(asked["task_id"])
    assert (task.kind, task.status, task.risk_tier) == ("skills.publish", TaskStatus.BLOCKED.value, 3)
    assert hub.github.calls == [], "nothing is sent before the card is accepted"
    done = await hub.accept(asked)
    assert done.status == TaskStatus.DONE.value, done.result
    one = asked["publication"]["id"]
    # One pull request, on a branch of its own; the base branch is as it was.
    assert [p["number"] for p in hub.github.pulls] == [1] and hub.github.files(FOLDER) == {}
    assert hub.github.files(FOLDER, hub.github.pulls[0]["head"]["ref"]) == package_one
    assert set(package_one) == {"SKILL.md", "references/a.txt"}
    # What was opened reads as the card said.
    card = task.payload
    assert (hub.github.pulls[0]["title"], hub.github.pulls[0]["body"]) == (card["pull_title"], card["body"])
    assert card["preview"]["pull_request"] == f"{card['pull_title']}\n\n{card['body']}"
    assert "`MIT`" in card["body"] and len(card["body"]) <= 400

    # The repository's own decision is read back; it is not the local one.
    assert hub.refresh(one)["decision"] == "pending"
    hub.github.merge(1)
    settled = hub.refresh(one)
    assert (settled["state"], settled["decision"]) == ("merged", "approved")
    assert settled["merge_commit"] == hub.github.tip("main") and settled["changed_there"] is False
    assert hub.market.versions_view("trial-notes")["current"]["revision"] == first

    # A newer package, with a file less and a file more.
    second = hub.write("2.0", "the deadline", **{"extra.txt": b"x"})
    two = await hub.publish(second)
    hub.github.merge(2)
    assert hub.refresh(two)["decision"] == "approved"
    assert hub.github.files(FOLDER) == hub.package() != package_one

    # Rollback: a card, one more pull request, and the first package byte for byte.
    back = hub.post(f"{API}/{two}/rollback")
    assert back["action"] == "rollback" and "version 1.0" in back["publication"]["returns_to"]
    assert len(hub.github.pulls) == 2
    assert (await hub.accept(back)).status == TaskStatus.DONE.value
    assert len(hub.github.pulls) == 3 and hub.github.files(FOLDER) == hub.package()
    hub.github.merge(3)
    assert hub.refresh(back["publication"]["id"])["decision"] == "approved"
    assert hub.github.files(FOLDER) == package_one
    # The rollback is a publication too: taking it back returns the newer package.
    again = hub.post(f"{API}/{back['publication']['id']}/rollback")
    assert "version 2.0" in again["publication"]["returns_to"]
    await hub.accept(again)
    hub.github.merge(4)
    assert hub.github.files(FOLDER) == hub.package()

    # The key went into the request header and nowhere else.
    held = json.dumps([hub.client.get(API, headers=ADMIN).json(), hub.audit, asked, back,
                       [hub.rig.queue.get(t["task_id"]).result for t in (asked, back, again)]], default=str)
    everything = held + caplog.text + (hub.market.db_path.read_bytes().decode("latin-1"))
    assert KEY not in everything and json.dumps(KEY)[1:-1] not in everything
    assert {"skill.publish.open", "skill.publish.merged"} <= {row["action"] for row in hub.audit}


async def test_the_first_publication_is_taken_back_to_no_folder(hub):
    one = await hub.publish(hub.write("1.0"))
    hub.github.merge(1)
    hub.refresh(one)
    back = hub.post(f"{API}/{one}/rollback")
    assert "no folder" in back["publication"]["returns_to"]
    assert back["card"]["removes"] == ["SKILL.md", "references/a.txt"]
    assert (await hub.accept(back)).status == TaskStatus.DONE.value
    hub.github.merge(2)
    assert hub.github.files(FOLDER) == {}
    assert hub.github.git("show", "main:README.md") == "skills"
    assert hub.refresh(back["publication"]["id"])["state"] == "merged"
    assert (await hub.accept(hub.post(f"{API}/{back['publication']['id']}/rollback"))).status == TaskStatus.DONE.value
    hub.github.merge(3)
    assert hub.github.files(FOLDER) == hub.package()


async def test_a_folder_somebody_else_had_there_comes_back_as_it_was(hub):
    theirs = {f"{FOLDER}/SKILL.md": b"theirs\n", f"{FOLDER}/run.sh": b"#!/bin/sh\n"}
    hub.github.put(theirs)
    hub.github.put({"other.txt": b"1"})
    before = hub.github.git("rev-parse", f"main:{FOLDER}")
    one = await hub.publish(hub.write("1.0"))
    hub.github.merge(1)
    assert hub.github.files(FOLDER) == hub.package()
    hub.refresh(one)
    hub.github.put({"other.txt": b"2"})          # elsewhere in the repository: stays
    back = hub.post(f"{API}/{one}/rollback")
    assert before in back["publication"]["returns_to"] and back["card"]["files"] == ["SKILL.md", "run.sh"]
    await hub.accept(back)
    hub.github.merge(2)
    assert hub.github.git("rev-parse", f"main:{FOLDER}") == before
    assert hub.github.git("show", "main:other.txt") == "2"


async def test_a_folder_changed_since_the_merge_is_not_rolled_back_over(hub):
    one = await hub.publish(hub.write("1.0"))
    hub.github.merge(1)
    hub.refresh(one)
    hub.github.put({f"{FOLDER}/fix.txt": b"theirs"})
    back = hub.post(f"{API}/{one}/rollback")
    done = await hub.accept(back)
    assert done.result["reason"] == "target_changed" and len(hub.github.pulls) == 1
    row = hub.state(back["publication"]["id"])
    assert row["state"] == "failed" and "publish the version you want" in row["reason_text"]


async def test_a_pull_request_the_repository_closed_is_recorded_as_rejected(hub):
    one = await hub.publish(hub.write("1.0"))
    hub.github.pulls[0]["state"] = "closed"
    row = hub.refresh(one)
    assert (row["state"], row["decision"]) == ("closed", "rejected")
    assert hub.market.versions_view("trial-notes")["current"]["review_status"] == "approved"
    assert hub.post(f"{API}/{one}/rollback", status=409)["error"] == "nothing_to_roll_back"
    # The folder is free again, and the same package may be offered once more.
    assert await hub.publish(hub.market.versions_view("trial-notes")["current"]["revision"]) != one
    assert [p["state"] for p in hub.github.pulls] == ["closed", "open"]


async def test_an_open_pull_request_is_closed_behind_a_card(hub):
    revision = hub.write("1.0")
    one = await hub.publish(revision)
    assert hub.ask(revision, status=409)["error"] == "undecided_publication"
    back = hub.post(f"{API}/{one}/rollback")
    assert back["action"] == "withdraw" and hub.github.pulls[0]["state"] == "open"
    assert hub.post(f"{API}/{one}/rollback", status=409)["error"] == "already_requested"
    assert (await hub.accept(back)).status == TaskStatus.DONE.value
    assert hub.github.pulls[0]["state"] == "closed"
    assert (hub.state(one)["state"], hub.state(one)["decision"]) == ("closed", "withdrawn")
    # Merged by them while the card waited: said, not undone in silence.
    two = await hub.publish(revision)
    back = hub.post(f"{API}/{two}/rollback")
    hub.github.merge(2)
    done = await hub.accept(back)
    assert done.result["reason"] == "already_merged" and hub.state(two)["state"] == "merged"


async def test_two_versions_are_taken_back_one_after_the_other_to_no_folder(hub):
    ids = []
    for number, version in enumerate(("1.0", "2.0"), 1):
        ids.append(await hub.publish(hub.write(version, version)))
        hub.github.merge(number)
        hub.refresh(ids[-1])
    assert hub.post(f"{API}/{ids[0]}/rollback", status=409)["error"] == "not_latest"
    for number, (ident, returns_to) in enumerate(((ids[1], "version 1.0"), (ids[0], "no folder")), 3):
        back = hub.post(f"{API}/{ident}/rollback")
        assert returns_to in back["publication"]["returns_to"]
        assert (await hub.accept(back)).status == TaskStatus.DONE.value
        hub.github.merge(number)
        hub.refresh(back["publication"]["id"])
    assert hub.github.files(FOLDER) == {}


async def test_a_publication_that_failed_first_and_was_merged_later_can_be_taken_back(hub):
    one = await hub.publish(hub.write("1.0"))
    hub.github.merge(1)
    hub.refresh(one)
    second = hub.write("2.0", "the deadline")
    hub.github.answer[("GET", "/git/ref/heads/main")] = 401
    failed = hub.ask(second)
    assert (await hub.accept(failed)).result["reason"] == "key_refused"
    hub.github.answer.clear()
    back = hub.post(f"{API}/{one}/rollback")
    await hub.accept(back)
    hub.github.merge(2)
    hub.refresh(back["publication"]["id"])
    two = await hub.publish(second)
    assert two == failed["publication"]["id"]
    hub.github.merge(3)
    hub.refresh(two)
    assert "no folder" in hub.post(f"{API}/{two}/rollback")["publication"]["returns_to"]


async def test_a_close_that_never_arrived_is_not_said_to_be_yours(hub, monkeypatch):
    one = await hub.publish(hub.write("1.0"))
    work = hub.github._route
    with monkeypatch.context() as patch:           # the request itself is lost, not only its answer
        patch.setattr(hub.github, "_route", lambda m, p, b: httpx.Response(200, json={}) if m == "PATCH" else work(m, p, b))
        hub.github.lose.append(("PATCH", "/pulls/1"))
        assert (await hub.accept(hub.post(f"{API}/{one}/rollback"))).result["reason"] == "no_answer"
    assert hub.refresh(one)["decision"] == "pending"
    hub.github.pulls[0]["state"] = "closed"
    assert hub.refresh(one)["decision"] == "rejected"


async def test_the_decision_shows_everything_the_card_binds(hub):
    def shown(asked):
        got = hub.client.get(f"/api/autonomy/tasks/{asked['task_id']}/preview", headers=ADMIN).json()
        assert all(len(row["value"]) <= 400 for row in got["effects"])
        return got, "\n".join(f"{row['field']}: {row['value']}" for row in got["effects"])

    asked = hub.ask(hub.write("1.0", **{"long.txt": b"x"}))
    card = hub.rig.queue.get(asked["task_id"]).payload
    preview, text = shown(asked)
    assert preview["irreversible"] is True and preview["target"] == card["target"]
    assert len(card["files"]) == 3
    for each in card["files"]:
        assert f"file: {each['path']} · {each['bytes']} bytes · SHA-256 {each['sha256']}" in text
    for part in ("repository: example-org/skills", "base branch: main", f"folder: {FOLDER}", "licence: MIT",
                 "left out: SKILL.sig", "check: ", card["pull_title"], card["package_sha256"]):
        assert part in text
    await hub.accept(asked)
    hub.github.merge(1)
    hub.refresh(asked["publication"]["id"])
    _, text = shown(hub.post(f"{API}/{asked['publication']['id']}/rollback"))
    assert "removes: SKILL.md" in text and "removes: long.txt" in text and "returns to: no folder" in text
    _, text = shown(hub.post(f"{API}/targets", {"repo": "example-org/other"}))
    assert "repository: example-org/other" in text and "key: the stored github_token" in text


@pytest.mark.parametrize("lost", [("POST", "/git/refs"), ("POST", "/pulls")])
async def test_a_lost_answer_never_leads_to_a_second_pull_request(hub, lost):
    revision = hub.write("1.0")
    hub.github.lose.append(lost)
    asked = hub.ask(revision)
    done = await hub.accept(asked)
    assert done.result["reason"] == "no_answer"
    one = asked["publication"]["id"]
    assert hub.state(one)["state"] == "unconfirmed"
    assert hub.ask(revision, status=409)["error"] == "undecided_publication"
    if lost[1] == "/pulls":                     # it was opened: the check finds it
        assert hub.refresh(one)["state"] == "open"
    else:                                       # it was not: publishing goes on with the same branch
        assert hub.refresh(one)["state"] == "failed"
        assert await hub.publish(revision) == one
    assert len(hub.github.pulls) == 1 and len(hub.github.branches()) == 2
    assert hub.github.files(FOLDER, hub.github.pulls[0]["head"]["ref"]) == hub.package()


@pytest.mark.parametrize("then", ["the card is run again", "the card ended"])
async def test_a_hub_stopped_in_the_middle_never_opens_a_second_pull_request(hub, monkeypatch, then):
    revision = hub.write("1.0")
    asked = hub.ask(revision)

    async def stopped(*_a, **_k):
        raise _Stopped

    with monkeypatch.context() as patch:
        patch.setattr(remote_publish, "_settled", stopped)
        with pytest.raises(_Stopped):
            await hub.accept(asked)
    assert len(hub.github.pulls) == 1
    one = asked["publication"]["id"]
    assert hub.state(one)["state"] == "sending"
    if then == "the card is run again":
        task = hub.rig.queue.get(asked["task_id"])
        assert (await irreversible.execute(task, orch=hub.rig.orch))["state"] == "open"
        assert (await irreversible.execute(task, orch=hub.rig.orch))["reason"] == "already_applied"
    else:
        hub.rig.queue.transition(asked["task_id"], TaskStatus.FAILED)
        assert hub.state(one)["state"] == "unconfirmed" and hub.refresh(one)["state"] == "open"
    assert len(hub.github.pulls) == 1


async def test_a_lost_answer_while_closing_is_settled_by_a_check(hub):
    one = await hub.publish(hub.write("1.0"))
    hub.github.lose.append(("PATCH", "/pulls/1"))
    done = await hub.accept(hub.post(f"{API}/{one}/rollback"))
    assert done.result["reason"] == "no_answer" and hub.state(one)["state"] == "open"
    assert hub.refresh(one)["decision"] == "withdrawn"


async def test_two_requests_at_once_make_one_card(hub):
    revision = hub.write("1.0")
    body = {"name": "trial-notes", "target": "example-org--skills", "expected_revision": revision}
    with ThreadPoolExecutor(4) as pool:
        answers = [job.result().status_code for job in [
            pool.submit(hub.client.post, f"{API}/publish", json=body, headers=ADMIN) for _ in range(4)]]
    assert sorted(answers) == [202, 409, 409, 409]
    assert len(irreversible.pending(hub.rig.orch, "skills.publish")) == 1


async def test_what_was_not_approved_sends_nothing(hub, monkeypatch):
    approved = hub.write("1.0")
    hub.post("/api/skills/marketplace/review", {"name": "trial-notes", "status": "pending"}, 200)
    pending = hub.market.versions_view("trial-notes")["current"]["revision"]
    assert hub.ask(pending, status=409)["error"] == "not_approved"
    assert hub.ask(approved, status=409)["error"] == "revision_changed"
    hub.post("/api/skills/marketplace/review", {"name": "trial-notes", "status": "approved"}, 200)
    # Rejected in the catalog between the request and the accept.
    asked = hub.ask(approved)
    hub.post("/api/skills/marketplace/review", {"name": "trial-notes", "status": "rejected"}, 200)
    assert (await hub.accept(asked)).result["reason"] == "revision_changed"
    hub.post("/api/skills/marketplace/review", {"name": "trial-notes", "status": "approved"}, 200)
    # A refused card frees the folder; a machine's yes and an edited card do nothing.
    asked = hub.ask(approved)
    await hub.rig.worker.apply_decision(asked["task_id"], "reject", decided_by="owner")
    assert hub.state(asked["publication"]["id"])["state"] == "declined"
    asked = hub.ask(approved)
    edited = SimpleNamespace(id=asked["task_id"], kind="skills.publish", decided_by="owner", decision="edit",
                             payload=dict(hub.rig.queue.get(asked["task_id"]).payload))
    assert (await irreversible.execute(edited, orch=hub.rig.orch))["reason"] == "edit_not_supported"
    changed = SimpleNamespace(**{**vars(edited), "decision": "accept", "payload": {**edited.payload, "repo": "a/b"}})
    assert (await irreversible.execute(changed, orch=hub.rig.orch))["reason"] == "payload_changed"
    hub.rig.queue.transition(asked["task_id"], TaskStatus.APPROVED, decided_by="policy", decision="accept")
    await hub.rig.worker.tick(limit=5)
    assert hub.github.calls == []
    # The target is removed while the card waits.
    asked = hub.ask(approved)
    assert hub.client.delete(f"{API}/targets/example-org--skills", headers=ADMIN).status_code == 200
    assert (await hub.accept(asked)).result["reason"] == "unknown_target"
    assert hub.github.calls == [] and hub.github.pulls == []


async def test_a_halted_hub_sends_nothing(hub):
    asked = hub.ask(hub.write("1.0"))
    await hub.rig.worker.apply_decision(asked["task_id"], "accept", decided_by="owner")
    task = hub.rig.queue.get(asked["task_id"])
    hub.rig.halted = True
    answer = await remote_publish.apply_approved(task, hub.rig.orch)
    assert (answer["status"], answer["reason"]) == ("refused", "egress_denied") and hub.github.calls == []
    assert hub.state(asked["publication"]["id"])["state"] == "failed"


async def test_a_refusal_of_github_is_named_in_the_hubs_words_and_can_be_tried_again(hub):
    revision = hub.write("1.0")
    for status, reason in ((401, "key_refused"), (403, "key_refused"), (404, "not_found_there"),
                           (301, "repository_moved"), (503, "no_answer")):
        hub.github.answer[("GET", "/git/ref/heads/main")] = status
        asked = hub.ask(revision)
        done = await hub.accept(asked)
        row = hub.state(asked["publication"]["id"])
        assert done.result["reason"] == row["reason"] == reason and row["state"] == "failed" and row["reason_text"]
        assert "refused by the fake" not in json.dumps(row) and writes(hub.github) == []
    hub.github.answer.clear()
    assert await hub.publish(revision) == row["id"] and len(hub.github.pulls) == 1


async def test_a_licence_is_required_and_the_origin_of_an_imported_skill_is_stated(hub):
    bare = "---\nname: trial-notes\ndescription: d\nversion: 1.0\n---\n\nText.\n"
    refused = hub.ask(hub.write("1.0", md=bare), status=422)
    assert refused["error"] == "no_licence" and "LICENSE" in refused["detail"]
    record = {"imported": True, "source": "x", "source_repository": "acme/pack", "source_commit": "c" * 40,
              "source_path": "/home/somebody/private/SKILL.md"}
    asked = hub.ask(hub.write("1.0", md=bare, LICENSE=b"MIT\n", **{"manifest.json": json.dumps(record).encode()}))
    payload = hub.rig.queue.get(asked["task_id"]).payload
    assert payload["licence"] == "see LICENSE" and f"acme/pack@{'c' * 40}" in payload["body"]
    assert payload["left_out"] == ["SKILL.sig", "manifest.json"]
    await hub.accept(asked)
    sent = hub.github.files(FOLDER, hub.github.pulls[0]["head"]["ref"])
    assert set(sent) == {"SKILL.md", "LICENSE", "references/a.txt"}, "the hub's own records stay home"


async def test_a_package_with_a_key_in_it_is_not_published(hub):
    stored = hub.ask(hub.write("1.0", **{"notes.txt": f"use {KEY}".encode()}), status=403)
    assert stored["error"] == "holds_key" and "notes.txt" in stored["detail"] and KEY not in json.dumps(stored)
    block = b"-----BEGIN RSA PRIVATE KEY-----\n" + b"MIIEowIBAAKCAQEA7" * 8 + b"\n-----END RSA PRIVATE KEY-----\n"
    assert hub.ask(hub.write("1.1", **{"id.pem": block}), status=403)["error"] == "holds_key"
    # Stored after the card was made: checked once more when it is accepted.
    asked = hub.ask(hub.write("1.2", **{"notes.txt": b"later-became-a-secret"}))
    hub.rig.orch.secret_broker.put("other", "later-became-a-secret")
    assert (await hub.accept(asked)).result["reason"] == "holds_key" and hub.github.calls == []


async def test_a_dangerous_package_and_a_missing_key_are_refused_before_a_card(hub):
    revision = hub.write("1.0", **{"run.sh": b"#!/bin/sh\nrm -rf /\n"})
    assert hub.ask(revision, status=403)["error"] == "scan_dangerous"
    revision = hub.write("1.1")
    hub.rig.orch.secret_broker.delete("github_token")
    missing = hub.ask(revision, status=409)
    assert missing["error"] == "key_missing" and "github_token" in missing["detail"]


async def test_two_skills_never_share_a_folder_and_a_heading_name_gets_one(hub):
    md = "# Trial Notes\n> d\n**Version:** 1.0\n\nText.\n"
    await hub.publish(hub.write("1.0"))
    other = hub.write("1.0", folder="other", md=md, LICENSE=b"MIT\n")
    assert hub.ask(other, name="Trial Notes", status=409)["error"] == "folder_taken"


async def test_publishing_the_files_that_are_there_already_says_so(hub):
    revision = hub.write("1.0")
    hub.refresh(await hub.publish(revision))
    hub.github.merge(1)
    hub.refresh(hub.client.get(API, headers=ADMIN).json()["publications"][0]["id"])
    done = await hub.accept(hub.ask(revision))
    assert done.result["reason"] == "nothing_to_change" and writes(hub.github)[-1] == ("POST", "/repos/example-org/skills/pulls")


def test_a_target_needs_an_admin_a_card_and_a_github_key_name(owner, tmp_path):  # noqa: F811
    owner.orch.marketplace = SkillMarketplace(skills_dir=tmp_path / "skills", db_path=tmp_path / "market.db")
    good = {"repo": "example-org/skills", "base": "main", "path": "skills", "key_name": "github_token_skills"}

    def add(status, **changed):
        got = owner.client.post(f"{API}/targets", json={**good, **changed}, headers=ADMIN)
        assert got.status_code == status, got.text
        return got.json()

    assert owner.client.post(f"{API}/targets", json=good).status_code in (401, 403)
    assert owner.client.get(API).status_code in (401, 403)
    crossed = owner.client.post(f"{API}/targets", json=good, headers={**ADMIN, "sec-fetch-site": "cross-site"})
    assert crossed.status_code == 403
    for wrong in ({"repo": "nope"}, {"repo": "a/b.git"}, {"base": "a..b"}, {"base": "nerva/x"}, {"base": "-x"},
                  {"path": "../x"}, {"path": "/x"}, {"key_name": "openai_api_key"}, {"key_name": "github_tokenx"}):
        assert add(422, **wrong)["error"].startswith("invalid_")
    asked = add(202)
    assert add(409)["error"] == "exists"
    payload = owner.queue.get(asked["task_id"]).payload
    assert payload["target"] == "example-org/skills (main), folder skills" and payload["key_name"] == good["key_name"]
    waiting = owner.client.post(f"{API}/publish", headers=ADMIN, json={
        "name": "x", "target": "example-org--skills", "expected_revision": "a" * 64})
    assert waiting.status_code == 409 and waiting.json()["error"] == "target_not_approved"


async def test_a_target_added_again_with_another_key_still_settles_and_closes(hub):
    one = await hub.publish(hub.write("1.0"))
    hub.client.delete(f"{API}/targets/example-org--skills", headers=ADMIN)
    assert hub.post(f"{API}/{one}/refresh", status=404)["error"] == "unknown_target"
    hub.rig.orch.secret_broker.delete("github_token")
    hub.rig.orch.secret_broker.put("github_token_skills", KEY)
    await hub.accept(hub.post(f"{API}/targets", {"repo": "example-org/skills", "key_name": "github_token_skills"}))
    assert hub.refresh(one)["state"] == "open"
    assert (await hub.accept(hub.post(f"{API}/{one}/rollback"))).status == TaskStatus.DONE.value
    assert hub.github.pulls[0]["state"] == "closed"


class _Terminal:
    """The CLI's client over the hub's real routes."""

    def __init__(self, http):
        self.http = http

    def request(self, method, path, body=None, **_how):
        got = self.http.request(method, path, headers=ADMIN, json=body)
        if got.status_code >= 400:
            reason, usage, stops, code, said, needs = _error_details(
                urllib.error.HTTPError(path, got.status_code, "refused", {}, io.BytesIO(got.content)))
            raise HubError(got.status_code, reason, code=code, message=said)
        return got.json()

    def get(self, path, **how):
        return self.request("GET", path, **how)

    def post(self, path, body=None, **how):
        return self.request("POST", path, body, **how)


async def test_a_terminal_publishes_checks_and_takes_back(hub):
    def nerva(*args, code=EXIT_OK):
        out, err = io.StringIO(), io.StringIO()
        ctx = Context(environ={}, out=out, err=err, inp=io.StringIO(""), client_factory=lambda _env: _Terminal(hub.client))
        assert main(["skills", *args], context=ctx) == code, out.getvalue() + err.getvalue()
        return out.getvalue() + err.getvalue()

    async def accept_last():
        await _accept(hub.rig, max(task.id for task in hub.rig.queue.list(limit=50)))

    assert "example-org/skills (main), folder skills, key github_token: active" in nerva("publish-target", "list")
    assert "nothing published yet" in nerva("published")
    assert "owner/repo" in nerva("publish", "trial-notes", "--to", "nope", code=EXIT_USAGE)
    hub.write("1.0")
    said = nerva("publish", "trial-notes", "--to", "example-org/skills")
    assert "nothing is sent before you accept it" in said and "file: SKILL.md (" in said and "licence: MIT" in said
    assert "still waits for your decision" in nerva("publish", "trial-notes", "--to", "example-org/skills", code=EXIT_FAILED)
    await accept_last()
    assert "https://github.com/example-org/skills/pull/1" in (listed := nerva("published"))
    ident = listed.split()[0]
    hub.github.merge(1)
    assert "merged" in nerva("published", "--check", ident)
    assert "returns to: no folder" in nerva("published", "--take-back", ident)
    await accept_last()
    assert len(hub.github.pulls) == 2 and "take back trial-notes" in nerva("published")
    assert "removed example-org--skills" in nerva("publish-target", "remove", "example-org/skills")
    assert "approval pending" in nerva("publish-target", "add", "example-org/other", "--base", "trunk")


def test_the_folder_id_on_the_card_is_the_one_git_computes(tmp_path):
    files = {"SKILL.md": b"x", "a/b.txt": b"1", "a.txt": b"2", "a-b": b"3", "a/c/d": b"\xff\0", "A": b""}
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    for name, data in files.items():
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_bytes(data)
    subprocess.run(["git", "-c", "core.autocrlf=false", "add", "-A"], cwd=tmp_path, check=True)
    told = subprocess.run(["git", "write-tree"], cwd=tmp_path, check=True, capture_output=True).stdout.decode().strip()
    assert remote_publish.tree_id({p: remote_publish.blob_id(d) for p, d in files.items()}) == told
