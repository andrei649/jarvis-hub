"""Small faults that reviewers met beside their own work, in skills, sources, imports and extensions.

Each test drives what a person uses: the hub's own routes, the command line, or an approved card.
"""
from __future__ import annotations

import base64
import io
import json
import shutil
import zipfile
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

from agents.core.autonomy import irreversible
from agents.core.extensions import submission
from agents.core.extensions.submission import read_directory
from agents.core.skills import load_check, mutation_ledger, signing
from tests.test_h346_mutation_ledger import ADMIN, tree
from tests.test_h346_mutation_ledger import hub as skills_hub  # noqa: F401 — fixture
from tests.test_h346_skill_writers import SKILL_MD, _approved, workshop  # noqa: F401 — fixture
from tests.test_h417_learning_insights import hub as learning  # noqa: F401 — fixture
from tests.test_h566_h571_extension_install import _task, author
from tests.test_h566_h571_extension_install import hub as extensions  # noqa: F401 — fixture
from tests.test_mediate_owner_approval_kinds import COMMIT, _post, owner  # noqa: F401 — fixture
from tests.test_research_task_mediation import make_queue  # noqa: F401 — fixture

KEY = "an-owner-key-of-this-test"
CODE = b"def get_commands():\n    return []\n"


def _pending(hub):
    rows = hub.client.get("/api/skills/pending", headers=ADMIN).json()["pending"]
    return {row["name"]: row for row in rows}


# ── a signed skill that was edited ───────────────────────────────────────────

@pytest.fixture
def signed(skills_hub, monkeypatch):  # noqa: F811
    monkeypatch.setenv("JARVIS_SKILL_SIGNING_KEY", KEY)
    skills_hub.write("deploy", files={"main.py": CODE})
    skills_hub.write("notes")
    for name in ("deploy", "notes"):
        assert skills_hub.loader.sign_skill(name)
    assert _pending(skills_hub) == {} and skills_hub.loader.skills["deploy"].module is not None
    return skills_hub


@pytest.mark.parametrize("name, file", [("deploy", "main.py"), ("notes", "SKILL.md")])
@pytest.mark.parametrize("after", ["at once", "a message"])
def test_a_signed_skill_that_was_edited_is_listed_for_review_with_the_reason(signed, name, file, after):
    path = signed.root / name / file
    path.write_bytes(path.read_bytes() + b"\n# edited\n")
    if after == "a message":
        assert load_check.refresh(signed.loader) == [name]
        assert signed.loader.skills[name].hold == load_check.SIGNATURE and signed.loader.skills[name].module is None
    row = _pending(signed)[name]
    assert row["held"] == load_check.SIGNATURE and "signature does not fit its files" in row["reason"]
    assert row["changed_since_approval"] is False
    seen = signed.client.get(f"/api/skills/pending/{name}", headers=ADMIN).json()
    assert "# edited" in next(f["text"] for f in seen["files"] if f["path"] == file)
    assert seen["review_note"] == row["reason"]
    signed.post(f"/api/skills/{name}/approve", {"expected_fingerprint": seen["fingerprint"]})
    assert _pending(signed) == {} and signed.loader.skills[name].hold == ""


def test_the_signed_files_put_back_need_no_review(signed):
    path = signed.root / "notes" / "SKILL.md"
    was = path.read_bytes()
    path.write_bytes(was + b"edited")
    load_check.refresh(signed.loader)
    path.write_bytes(was)
    load_check.refresh(signed.loader)
    assert _pending(signed) == {} and signed.loader.skills["notes"].signature_reason == "signed"


def test_an_approval_still_counts_when_the_signature_beside_it_does_not_fit(signed, monkeypatch):
    """The key was changed since: what the owner approved here is as approved as before."""
    snapshot = signing.source_snapshot(signed.root / "notes")
    signed.approvals.approve(signed.root / "notes", snapshot=snapshot)
    monkeypatch.setenv("JARVIS_SKILL_SIGNING_KEY", "another key")
    signed.loader.discover()
    assert set(_pending(signed)) == {"deploy"} and signed.loader.skills["notes"].hold == ""


# ── a ZIP with a folder around the skill ─────────────────────────────────────

MD = "---\nname: water-plants\ndescription: Use when plants need water\nversion: {}\n---\n## Steps\n\nWater them.\n"


def _zip(version, *, inside="water-plants/", more=None):
    data = io.BytesIO()
    with zipfile.ZipFile(data, "w") as archive:
        if inside:
            archive.writestr(inside, "")
        archive.writestr(f"{inside}SKILL.md", MD.format(version))
        archive.writestr(f"{inside}references/a.md", version)
        for name, body in (more or {}).items():
            archive.writestr(name, body)
    return {"zip_base64": base64.b64encode(data.getvalue()).decode()}


def _install(hub, body, status=200):
    hub.loader.discover()                           # this hub is the one asked which names are taken
    return hub.post("/api/skills/marketplace/install-zip", body, status=status)


@pytest.mark.parametrize("inside", ["water-plants/", "water-plants-main/", "a/b/"])
def test_a_zip_with_a_folder_around_the_skill_loads_and_updates(skills_hub, inside):  # noqa: F811
    folder = skills_hub.root / "water-plants"
    _install(skills_hub, _zip("1.0.0", inside=inside))
    assert sorted(tree(folder)) == ["EXTERNAL_SOURCE", "SKILL.md", "references/a.md"]
    skills_hub.loader.discover()
    assert skills_hub.loader.skills["water-plants"].version == "1.0.0"
    look = skills_hub.post("/api/skills/marketplace/zip-preview", _zip("1.1.0", inside=inside))
    assert (look["installed"], look["changed"], look["added"], look["removed"]) == (
        True, ["SKILL.md", "references/a.md"], [], [])
    _install(skills_hub, _zip("1.1.0", inside=inside))
    skills_hub.loader.discover()
    assert skills_hub.loader.skills["water-plants"].version == "1.1.0"


def test_a_copy_that_an_earlier_version_placed_one_folder_too_deep_is_repaired(skills_hub):  # noqa: F811
    folder = skills_hub.root / "water-plants"
    deep = folder / "water-plants"
    deep.mkdir(parents=True)
    (deep / "SKILL.md").write_text(MD.format("1.0.0"), encoding="utf-8")
    for place in (folder, deep):
        (place / "EXTERNAL_SOURCE").write_text("source=marketplace\n", encoding="utf-8")
    _install(skills_hub, _zip("1.1.0"))
    assert not deep.exists() and "1.1.0" in (folder / "SKILL.md").read_text(encoding="utf-8")


@pytest.mark.parametrize("placed_by", ["the owner", "the marketplace"])
def test_a_folder_that_holds_something_else_is_never_replaced(skills_hub, placed_by):  # noqa: F811
    deep = skills_hub.root / "water-plants" / "inner"
    deep.mkdir(parents=True)
    name = "water-plants" if placed_by == "the owner" else "another"
    (deep / "SKILL.md").write_text(MD.format("1").replace("water-plants", name), encoding="utf-8")
    if placed_by == "the marketplace":
        (deep.parent / "EXTERNAL_SOURCE").write_text("source=marketplace\n", encoding="utf-8")
    before = tree(skills_hub.root)
    _install(skills_hub, _zip("2"), status=422)
    assert tree(skills_hub.root) == before


def test_files_beside_the_folder_are_refused_and_not_dropped(skills_hub):  # noqa: F811
    body = _zip("1", more={"main.py": "print()"})
    said = skills_hub.post("/api/skills/marketplace/zip-preview", body, status=422)
    assert "files outside the folder of its SKILL.md" in json.dumps(said)
    assert "files outside the folder of its SKILL.md" in _install(skills_hub, body, status=400)["error"]
    assert list(skills_hub.root.iterdir()) == []


def test_a_folder_that_the_mac_compressed_installs_without_the_macs_own_files(skills_hub):  # noqa: F811
    more = {"__MACOSX/water-plants/._SKILL.md": "icons", "__MACOSX/._water-plants": "tags"}
    look = skills_hub.post("/api/skills/marketplace/zip-preview", _zip("1", more=more))
    assert look["added"] == ["SKILL.md", "references/a.md"]
    _install(skills_hub, _zip("1", more=more))
    assert sorted(tree(skills_hub.root / "water-plants")) == ["EXTERNAL_SOURCE", "SKILL.md", "references/a.md"]


def test_a_second_manifest_name_is_refused_inside_the_folder_as_it_is_at_the_top(skills_hub):  # noqa: F811
    """``skill.md`` beside ``SKILL.md`` is the same file on Windows and on a Mac, folder around it or not."""
    for inside in ("", "water-plants/"):
        body = _zip("1", inside=inside, more={f"{inside}skill.md": "---\nname: other\n---\n"})
        said = skills_hub.post("/api/skills/marketplace/zip-preview", body, status=422)
        assert "must be named SKILL.md" in said["error"], inside
        assert "must be named SKILL.md" in _install(skills_hub, body, status=400)["error"], inside
    assert list(skills_hub.root.iterdir()) == []


# ── the advice after an edit ─────────────────────────────────────────────────

def test_an_edited_skill_of_facts_is_not_told_that_no_step_checks_the_result(learning):  # noqa: F811
    def send(path, body):
        answer = learning.http.post(path, headers={"X-Admin-Token": "owner-secret"}, json=body)
        assert answer.status_code < 300, answer.text
        return answer.json()

    learning.orch.local_answer = "WHEN: Use when you plan a delivery\n1. The gate opens at seven.\n2. The ramp is narrow."
    got = send("/api/skills/procedures/draft", {"agent": "jarvis", "topic": "the depot", "kind": "knowledge"})
    assert got["advice"] == []
    saved = send("/api/skills/procedures", {"agent": "jarvis", "description": got["description"], "steps": got["steps"],
                                            "request_id": "a" * 32})
    name = saved["skill"]
    seen = learning.http.get(f"/api/skills/pending/{name}", headers={"X-Admin-Token": "owner-secret"}).json()
    done = send(f"/api/skills/pending/{name}/edit", {
        "description": got["description"], "steps": [*got["steps"], "The depot moved on 2026-12-24."],
        "expected_fingerprint": seen["fingerprint"]})
    assert done["advice"] == ["It names a date. A skill is for the next time too."]


# ── a skill source whose card is over ────────────────────────────────────────

SOURCE = {"repo": "example-org/skills", "commit": COMMIT}


def _sources(rig):
    answer = rig.client.get("/api/skills/taps", headers={"X-User-Token": "a-guest-of-this-test"})
    assert answer.status_code == 200, answer.text
    return {row["id"]: row["status"] for row in answer.json()["taps"] if not row["builtin"]}


@pytest.mark.parametrize("end", ["expired", "accepted too late", "declined"])
async def test_a_skill_source_whose_card_is_over_can_be_asked_for_again(owner, monkeypatch, end):  # noqa: F811
    from agents import web
    from agents.core.autonomy import queue as queue_mod

    monkeypatch.setattr(web, "USER_TOKEN", "a-guest-of-this-test")
    first = _post(owner, "/api/skills/taps", SOURCE)["task_id"]
    assert _post(owner, "/api/skills/taps", SOURCE, status=409)["error"] == "exists", "its card still waits"
    assert _sources(owner) == {"example-org--skills": "pending"}
    if end == "declined":
        await owner.worker.apply_decision(first, "reject", decided_by="owner")
    else:
        later = datetime.now(UTC) + timedelta(days=30)
        with monkeypatch.context() as clock:
            clock.setattr(queue_mod, "_approval_now", lambda now=None: later)
            if end == "expired":
                owner.queue.expire_pending_approvals()
            else:
                with pytest.raises(queue_mod.TaskQueueError):
                    await owner.worker.apply_decision(first, "accept", decided_by="owner")
    assert _sources(owner) == {}, "nobody can accept it any more, so it does not stand there as waiting"
    second = _post(owner, "/api/skills/taps", {**SOURCE, "commit": "d" * 40})["task_id"]
    assert second != first and _sources(owner) == {"example-org--skills": "pending"}
    await owner.worker.apply_decision(second, "accept", decided_by="owner")
    await owner.worker.tick(limit=5)
    assert _sources(owner) == {"example-org--skills": "active"}
    assert _post(owner, "/api/skills/taps", SOURCE, status=409)["error"] == "exists", "one in use is never replaced"


# ── Nerva's file tool in a skill folder that is a link ───────────────────────

async def test_a_file_written_into_a_linked_skill_is_in_no_skill_history_and_can_be_put_back(workshop):  # noqa: F811
    """Left as it is (docs/skill-versions.md says so): the folder is somebody else's place."""
    real = workshop / "elsewhere"
    real.mkdir()
    (real / "SKILL.md").write_bytes(SKILL_MD)
    try:
        (workshop / "skills" / "gamma").symlink_to(real, target_is_directory=True)
    except OSError:
        pytest.skip("this account may not make links")
    done, tools = await _approved(workshop, "file_write", path="skills/gamma/SKILL.md", content="changed")
    assert done["status"] == "ok" and (real / "SKILL.md").read_bytes() == b"changed"
    assert mutation_ledger.ledger().history()["entries"] == []
    assert tools.restore_snapshot(done["result"]["snapshot_ref"]) and (real / "SKILL.md").read_bytes() == SKILL_MD


# ── an assistant whose folder is a link ──────────────────────────────────────

@pytest.fixture
def dotfiles(skills_hub, monkeypatch, tmp_path):  # noqa: F811
    home, kept = tmp_path / "owner-home", tmp_path / "dotfiles" / ".claude"
    skill = kept / "skills" / "tidy"
    skill.mkdir(parents=True)
    home.mkdir()
    (skill / "SKILL.md").write_text(MD.format("1").replace("water-plants", "tidy"), encoding="utf-8")
    try:
        (home / ".claude").symlink_to(kept, target_is_directory=True)
    except OSError:
        pytest.skip("this account may not make links")
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    return SimpleNamespace(home=home, kept=kept, hub=skills_hub)


def test_the_move_in_page_names_a_linked_assistant_as_found_and_not_read(dotfiles):
    said = dotfiles.hub.client.get("/api/admin/migration/sources", headers=ADMIN).json()
    assert said["sources"] == []
    row, = said["not_read"]
    assert (row["id"], row["label"], row["root"]) == ("claude-code", "Claude Code", str(dotfiles.home / ".claude"))
    assert "is a link to" in row["reason"] and str(dotfiles.kept) in row["reason"]
    # What it says to do works: the folder itself in the place of the link.
    (dotfiles.home / ".claude").unlink()
    shutil.copytree(dotfiles.kept, dotfiles.home / ".claude")
    said = dotfiles.hub.client.get("/api/admin/migration/sources", headers=ADMIN).json()
    assert [row["id"] for row in said["sources"]] == ["claude-code"] and said["not_read"] == []


def _import(*args):
    from agents.cli import nerva

    out, err = io.StringIO(), io.StringIO()
    code = nerva.main(["import", *args], context=nerva.Context(environ={}, out=out, err=err))
    return code, out.getvalue(), err.getvalue()


def test_the_import_command_names_it_too_and_its_way_out_works(dotfiles):
    skills = ("--skills-dir", str(dotfiles.home / "into"))
    code, out, err = _import("plan", *skills)
    assert code == 2 and "not read:" in err and "install detected that can be read" in err
    assert ".claude.json" not in err
    (dotfiles.home / ".claude.json").write_text("{}", encoding="utf-8")
    code, out, err = _import("plan", *skills)
    assert f"without {dotfiles.home / '.claude.json'}" in err, "the way out does not read what lies beside the link"
    way = err.split("--home ")[1].splitlines()[0]
    assert Path(way) == dotfiles.kept.parent
    code, out, err = _import("plan", "--home", way, *skills)
    assert code == 0 and "claude-code at" in out and "not read" not in err
    code, out, err = _import("sources", "--json")
    assert [row["source"] for row in json.loads(out)["not_read"]] == ["claude-code"]
    (dotfiles.home / ".claude").unlink()
    (dotfiles.home / ".claude").symlink_to(dotfiles.home / "nowhere", target_is_directory=True)
    code, out, err = _import("sources")
    assert "not read" not in err and "Detected installs: none\n" in out, "a link that leads nowhere is no assistant"


# ── an extension accepted without a usable key ───────────────────────────────

@pytest.mark.parametrize("lost, reason", [
    ("never made", "managed_signing_key_required"), ("after an install", "signing_store_unavailable")])
async def test_an_extension_accepted_without_a_usable_key_says_so_and_can_be_asked_for_again(
        extensions, tmp_path, lost, reason):  # noqa: F811
    hub, keys, backup = extensions, tmp_path / "keys", tmp_path / "keys-backup"

    async def ask(name="boats"):
        descriptor = json.loads((folders[name] / "extension.json").read_text(encoding="utf-8"))
        await submission.submit(hub.acquisition, read_directory(folders[name]), orch=hub.orch, runner=hub.runner)
        assert hub.tasks[-1]["payload"]["extension"] == descriptor["id"]
        return _task(hub, len(hub.tasks) - 1)

    folders = {"boats": author(tmp_path)}
    if lost == "after an install":
        assert (await irreversible.execute(await ask(), orch=hub.orch))["status"] == "installed"
        folders["boats"] = author(tmp_path / "newer", descriptor={
            **json.loads((folders["boats"] / "extension.json").read_text(encoding="utf-8")), "version": "1.3.0"})
    card = await ask()
    shutil.move(keys, backup)
    keys.mkdir()
    refused = await irreversible.execute(card, orch=hub.orch)
    assert (refused["status"], refused["reason"]) == ("refused", reason)
    assert "nothing was installed" in refused["detail"] and "Build → Acquisition" in refused["detail"]
    assert str(tmp_path) not in refused["detail"], "a result can be read in a chat"
    proposal = hub.broker.proposals.get(card.payload["proposal_id"])
    assert proposal.status == "pending", "no decision for good was recorded"
    keys.rmdir()
    shutil.move(backup, keys)
    assert (await irreversible.execute(await ask(), orch=hub.orch))["status"] == "installed"


