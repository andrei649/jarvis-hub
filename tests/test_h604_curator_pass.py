"""H604 — a curator pass is saved first, previewed with its reasons, recorded and undone.

Driven through the real CLI, the authenticated hub routes, the owner's approval card and the
real skill loader, usage sidecar and journal (the ``owner`` fixture of the H027 entry-point
tests), and through a booted hub that is stopped and started again."""

import functools
import io
import json
import os
import shutil
import tarfile
from datetime import UTC, datetime, timedelta

import pytest
from anyio.from_thread import start_blocking_portal

from agents.cli import nerva
from agents.core.security.anchor import IntentLog
from agents.core.skills import curator_operations
from agents.core.skills.curator_authority import curator_authorize
from agents.core.skills.curator_operations import CuratorOperations
from agents.core.skills.usage import ORIGIN_AGENT, STATE_ACTIVE, WRITE_TOOL
from tests.test_h027_entrypoints import owner  # noqa: F401

HEADERS = {"X-Admin-Token": "owner-curator"}


def add_skill(owner, name, *, idle, body="Read fixture data.", uses=0, views=0):  # noqa: F811
    path = owner.path.parent / name
    path.mkdir()
    (path / "SKILL.md").write_bytes(
        f"---\nname: {name}\ndescription: Local fixture\n---\n\n# {name}\n\n{body}\n".encode())
    owner.orch.skills._load_skill(path, discovery_root=path.parent)
    owner.orch.skill_usage.note_created(name, ORIGIN_AGENT)
    owner.orch.skills.discover()
    for _ in range(uses):
        owner.orch.skill_usage.bump(name, "use")
    for _ in range(views):
        owner.orch.skill_usage.bump(name, "view")
    age(owner, name, idle)
    return path


def age(owner, name, days):  # noqa: F811
    rec = owner.orch.skill_usage.get(name)
    when = (datetime.now(UTC) - timedelta(days=days)).isoformat()
    rec["created_at"] = when
    for key in ("last_used_at", "last_viewed_at"):
        if rec.get(key) or key == "last_used_at":
            rec[key] = when
    owner.orch.skill_usage.restore_record(name, rec)


#: Built once: the same parser reads every command of these tests.
_parser = functools.cache(nerva.build_parser)


@pytest.fixture
def library(owner, monkeypatch, tmp_path):  # noqa: F811
    """One skill idle long enough to retire, one to mark stale, one in use and one pinned."""
    real = owner.operations.get_setting
    monkeypatch.setattr(owner.operations, "get_setting", lambda key, default=None: (
        True if key in {"cognition.review_enabled", "cognition.enabled"} else real(key, default)))
    owner.log = IntentLog(tmp_path / "intent.json", secret_key="fixture-signing-key-for-tests-only")
    owner.operations.audit = lambda: owner.log
    age(owner, "local-curation", 2)
    owner.old = add_skill(owner, "old-notes", idle=120, uses=3, views=1)
    owner.idle = add_skill(owner, "idle-notes", idle=45)
    owner.kept = add_skill(owner, "kept-notes", idle=400)
    owner.orch.skill_usage.pin("kept-notes", True)
    monkeypatch.setattr(nerva, "build_parser", _parser)
    with start_blocking_portal() as portal:  # one event loop for the test's requests, not one each
        owner.client.portal = portal
        yield owner


def bytes_of(root):
    return {p.relative_to(root).as_posix(): p.read_bytes() for p in root.rglob("*") if p.is_file()}


def apply(owner, *argv):  # noqa: F811
    pending = owner.invoke(*argv)
    assert pending["status"] == "pending", pending
    return owner.decide(pending["card_id"])


def restarted(owner):  # noqa: F811
    """The same data read by a new curator, as after a hub restart."""
    old = owner.operations
    owner.orch.curator_operations = owner.operations = CuratorOperations(
        old.loader, old.usage, old.curator, old.approvals, state_dir=old.state_dir,
        archive_dir=old.archive_dir, get_setting=old.get_setting, holders=old.holders, audit=old.audit)
    return owner.operations


# ── preview ──────────────────────────────────────────────────────────────────

def test_the_preview_names_every_proposed_retirement_and_everything_left_alone_with_its_reason(library):
    before = bytes_of(library.path.parent)
    preview = library.invoke("run", "--dry-run")

    proposed = {row["name"]: row for row in preview["targets"]}
    assert set(proposed) == {"old-notes", "idle-notes"}
    assert proposed["old-notes"]["action"] == "archive"
    assert "120 days" in proposed["old-notes"]["reason"] and "90 days" in proposed["old-notes"]["reason"]
    assert proposed["idle-notes"]["action"] == "stale" and "45 days" in proposed["idle-notes"]["reason"]
    kept = {row["name"]: row for row in preview["kept"]}
    assert kept["kept-notes"]["code"] == "pinned" and kept["local-curation"]["code"] == "in_use"
    assert preview["snapshot_first"] is True

    assert bytes_of(library.path.parent) == before
    assert library.approvals.list() == [] and not library.operations.state_dir.exists()


def test_the_approval_card_says_what_the_pass_retires(library):
    pending = library.invoke("run")
    card = library.approvals.get(pending["card_id"])
    assert "retire 1 (old-notes)" in card["summary"] and "mark stale 1 (idle-notes)" in card["summary"]
    assert "120 days" in {row["name"]: row["reason"] for row in card["args"]["targets"]}["old-notes"]


def test_the_plain_preview_reads_as_sentences(library):
    from agents.cli.nerva import Context, main

    class Client:
        def post(self, path, body):
            return library.client.post(path, json=body, headers=HEADERS).json()

    out = io.StringIO()
    context = Context(environ={}, out=out, err=io.StringIO(), client_factory=lambda _env: Client())
    assert main(["curator", "run", "--dry-run"], context=context) == 0
    assert "retire  old-notes — not used for 120 days" in out.getvalue()
    assert "keep  kept-notes — pinned by you" in out.getvalue()


def test_one_skill_that_cannot_be_judged_is_left_alone_and_does_not_stop_the_pass(library):
    named = library.old.parent / "local-curation" / "SKILL.md"
    named.write_bytes(named.read_bytes() + b"\nThen use `old-notes`.\n")
    preview = library.invoke("run", "--dry-run")
    assert {row["name"]: row["code"] for row in preview["kept"]}["old-notes"] == "source_referenced"
    assert [row["name"] for row in preview["targets"]] == ["idle-notes"]
    assert apply(library, "run")["status"] == "applied"
    assert library.old.is_dir()


def test_a_skill_made_in_a_turn_at_the_owners_request_is_never_aged_out(library):
    rec = library.orch.skill_usage.get("old-notes")
    library.orch.skill_usage.restore_record("old-notes", {**rec, "write_origin": WRITE_TOOL})
    preview = library.invoke("run", "--dry-run")
    assert {row["name"]: row["code"] for row in preview["kept"]}["old-notes"] == "not_curated"


def test_a_day_passing_between_review_and_decision_does_not_void_the_card_but_a_use_does(library, monkeypatch):
    pending = library.invoke("run")
    real = library.operations._age
    monkeypatch.setattr(library.operations, "_age", lambda *args: real(*args) + 1)
    applied = library.decide(pending["card_id"])
    assert applied["status"] == "applied" and applied["archived"] == ["old-notes"]

    apply(library, "rollback", "--ledger-id", applied["ledger_id"])
    age(library, "local-curation", 60)
    pending = library.invoke("run")
    library.orch.skill_usage.bump("local-curation", "use")
    assert library.decide(pending["card_id"])["reason"] == "stale_preview"


# ── snapshot, reasons, report ────────────────────────────────────────────────

def test_a_real_pass_saves_the_whole_managed_library_before_its_first_change(library, monkeypatch):
    before = {name: bytes_of(library.path.parent / name)
              for name in ("local-curation", "old-notes", "idle-notes", "kept-notes")}
    seen = []
    real_move = curator_operations._move_tree

    def move(source, dest, *args, **kwargs):
        seen.append(sorted(p.name for p in library.operations.backup_dir.glob("*.tar.gz")))
        return real_move(source, dest, *args, **kwargs)

    monkeypatch.setattr(curator_operations, "_move_tree", move)
    applied = apply(library, "run")
    assert applied["status"] == "applied" and applied["archived"] == ["old-notes"]
    assert seen and seen[0] == [f"{applied['snapshot_id']}.tar.gz"], "the snapshot must exist before the first move"

    saved: dict = {}
    with tarfile.open(library.operations.backup_dir / f"{applied['snapshot_id']}.tar.gz") as archive:
        for member in archive.getmembers():
            if member.name.startswith("skills/"):
                _top, name, rest = member.name.split("/", 2)
                saved.setdefault(name, {})[rest] = archive.extractfile(member).read()
    assert saved == before


def test_without_a_snapshot_the_pass_changes_nothing_and_says_so(library, monkeypatch):
    before, usage = bytes_of(library.path.parent), library.orch.skill_usage.path.read_bytes()
    pending = library.invoke("run")

    def full(*_args, **_kwargs):
        raise OSError("disk full")

    monkeypatch.setattr(library.operations, "_verify_backup", full)
    refused = library.decide(pending["card_id"])
    assert refused["ok"] is False and refused["reason"] == "snapshot_failed"
    assert bytes_of(library.path.parent) == before
    assert library.orch.skill_usage.path.read_bytes() == usage
    assert list(library.operations.backup_dir.iterdir()) == [], "half a snapshot is not kept"
    report = library.invoke("reports", refused["report_id"])
    assert report["report"]["status"] == "refused" and report["report"]["retired"] == []
    assert "Nothing was changed" in report["markdown"]


def test_every_reason_is_kept_in_the_journal_the_archive_the_report_and_the_signed_log(library):
    applied = apply(library, "run")
    entry = library.invoke("ledger")["items"][0]
    assert {row["name"]: row["action"] for row in entry["reasons"]} == {"old-notes": "archive", "idle-notes": "stale"}
    assert "120 days" in library.invoke("list-archived")["items"][0]["reason"]

    listed = library.invoke("reports")["items"][0]
    assert listed["id"] == applied["ledger_id"] and (listed["retired"], listed["stale"]) == (1, 1)
    folder = library.operations.report_dir / applied["ledger_id"]
    assert sorted(p.name for p in folder.iterdir()) == ["REPORT.md", "run.json"]
    report = json.loads((folder / "run.json").read_text(encoding="utf-8"))
    assert report["retired"][0]["archive_id"] == applied["archive_ids"][0]
    assert report["snapshot_id"] == applied["snapshot_id"]
    text = (folder / "REPORT.md").read_text(encoding="utf-8")
    assert "old-notes" in text and "not used for 120 days" in text and "pinned by you" in text
    assert f"nerva curator rollback --ledger-id {applied['ledger_id']}" in text

    record = [row for row in library.log._entries if row["action"] == "skill.curator.run"][-1]
    assert applied["audited"] is True and record["actor"] == "owner"
    assert "not used for 120 days" in record["why"] and record["metadata"]["ledger_id"] == applied["ledger_id"]
    assert library.log.verify()["ok"] is True


def test_the_report_maps_each_consolidated_skill_to_the_one_that_took_its_place(library):
    now = datetime.now(UTC).timestamp()
    library.operations.batches = lambda: [
        {"id": "sb-1", "decided_ts": now - 20, "operations": [
            {"action": "create", "name": "mail"}, {"action": "delete", "name": "mail-a", "absorbed_into": "mail"}]},
        {"id": "sb-2", "decided_ts": now - 10, "operations": [
            {"action": "delete", "name": "mail", "absorbed_into": "post"}, {"action": "delete", "name": "gone"}]}]
    applied = apply(library, "run")
    report = library.invoke("reports", applied["report_id"])
    assert [(row["from"], row["to"]) for row in report["report"]["renames"]] == [("mail-a", "post"), ("mail", "post")]
    assert "mail-a → post" in report["markdown"]


def test_a_skill_used_or_pinned_while_the_pass_runs_is_not_retired(library, monkeypatch):
    real = library.operations._snapshot_before

    def snapshot_then_pin(*args):
        out = real(*args)
        library.orch.skill_usage.pin("old-notes", True)
        return out

    monkeypatch.setattr(library.operations, "_snapshot_before", snapshot_then_pin)
    applied = apply(library, "run")
    assert applied["archived"] == [] and library.old.is_dir()
    report = library.invoke("reports", applied["report_id"])["report"]
    assert report["retired"] == []
    assert {row["name"]: row["code"] for row in report["kept"]}["old-notes"] == "changed_during_pass"


def test_the_automatic_snapshots_are_bounded_and_an_owners_backup_is_never_dropped(library, monkeypatch):
    monkeypatch.setattr(curator_operations, "_PASS_SNAPSHOTS", 2)
    mine = apply(library, "backup", "--reason", "mine")["backup_id"]
    taken = [apply(library, "run")["snapshot_id"] for _ in range(4)]
    listed = {row["id"] for row in library.invoke("rollback", "--list")["items"]}
    assert listed == {mine, *taken[-2:]}
    assert {p.name.split(".")[0] for p in library.operations.backup_dir.glob("*.tar.gz")} == listed


# ── the night pass ───────────────────────────────────────────────────────────

def test_the_night_pass_snapshots_records_and_reports_like_the_owners(library):
    out = library.operations.run_scheduled(authorize=curator_authorize(library.orch))
    assert out["status"] == "applied" and out["archived"] == ["old-notes"] and out["snapshot_id"]
    report = library.invoke("reports", out["report_id"])
    assert report["report"]["actor"] == "curator" and "nightly schedule" in report["markdown"]
    assert library.invoke("status")["last_report_id"] == out["report_id"]


def test_a_night_pass_that_cannot_save_first_is_not_retried_every_minute(library, monkeypatch):
    calls = []

    def full(*_args, **_kwargs):
        calls.append(1)
        raise OSError("disk full")

    monkeypatch.setattr(library.operations, "_capture", full)
    allow = curator_authorize(library.orch)
    assert library.operations.run_scheduled(authorize=allow)["reason"] == "snapshot_failed"
    assert library.operations.run_scheduled(authorize=allow)["reason"] == "failed_today"
    assert len(calls) == 1 and len(library.invoke("ledger")["items"]) == 1
    assert library.invoke("status")["last_skipped"]["reason"] == "snapshot_failed"


def test_a_skill_awaiting_review_is_left_out_of_the_snapshot_and_does_not_block_its_rollback(library):
    waiting = add_skill(library, "waiting-notes", idle=1)
    (waiting / "PENDING_REVIEW").write_text("review", encoding="utf-8")
    applied = apply(library, "run")
    assert applied["archived"] == ["old-notes"]
    assert apply(library, "rollback", "--backup-id", applied["snapshot_id"])["status"] == "applied"
    assert library.old.is_dir() and (waiting / "PENDING_REVIEW").is_file()


# ── restoring the previous library ───────────────────────────────────────────

def test_rolling_the_pass_back_restores_the_previous_library_and_its_attribution_after_a_restart(library):
    files, rows = bytes_of(library.path.parent), library.orch.skill_usage.list()
    applied = apply(library, "run")
    assert not library.old.exists()
    restarted(library)

    rolled = apply(library, "rollback", "--ledger-id", applied["ledger_id"])
    assert rolled["status"] == "applied"
    assert bytes_of(library.path.parent) == files
    assert "old-notes" in library.orch.skills.skills
    after = library.orch.skill_usage.list()
    for name, row in rows.items():
        for key in ("origin", "agent_created", "use_count", "view_count", "patch_count", "pinned", "state"):
            assert after[name][key] == row[key], (name, key)
    assert library.invoke("list-archived")["items"] == []
    report = library.invoke("reports", applied["report_id"])
    assert report["report"]["rolled_back"]["ledger_id"] == rolled["ledger_id"]
    assert "Rolled back" in report["markdown"]


def test_a_rolled_back_or_restored_skill_is_not_retired_again_the_same_night(library):
    applied = library.operations.run_scheduled(authorize=curator_authorize(library.orch))
    apply(library, "rollback", "--ledger-id", applied["ledger_id"])
    again = library.operations.run_scheduled(authorize=curator_authorize(library.orch))
    assert again.get("archived", []) == [] and library.old.is_dir()

    archived = apply(library, "archive", "old-notes", "--reason", "replaced by the new one")
    assert "replaced by the new one" in library.invoke("list-archived")["items"][0]["reason"]
    apply(library, "restore", archived["archive_ids"][0])
    assert "old-notes" not in {row["name"] for row in library.invoke("run", "--dry-run")["targets"]}


def test_the_snapshot_restores_what_the_archive_lost(library):
    files = bytes_of(library.path.parent)
    applied = apply(library, "run")
    shutil.rmtree(library.operations.archive_dir / applied["archive_ids"][0])
    rolled = apply(library, "rollback", "--ledger-id", applied["ledger_id"])
    assert rolled["status"] == "applied"
    assert bytes_of(library.path.parent) == files
    assert library.orch.skill_usage.get("old-notes")["state"] == STATE_ACTIVE
    assert library.invoke("list-archived")["items"] == []


def test_a_pass_cut_short_by_a_crash_is_undone_from_its_snapshot_after_the_restart(library, monkeypatch):
    add_skill(library, "zz-notes", idle=200)
    files = bytes_of(library.path.parent)
    pending = library.invoke("run")
    real_move, moved = curator_operations._move_tree, []

    class Killed(BaseException):
        """The process died: no handler of the curator runs."""

    def die_after_one(source, dest, *args, **kwargs):
        if moved:
            raise Killed
        moved.append(source)
        return real_move(source, dest, *args, **kwargs)

    monkeypatch.setattr(curator_operations, "_move_tree", die_after_one)
    with pytest.raises(Killed):
        library.operations.approvals.decide(pending["card_id"], True, by="user")
        library.operations.apply_decision(pending["card_id"], authorize=curator_authorize(library.orch))
    monkeypatch.setattr(curator_operations, "_move_tree", real_move)
    assert not library.old.exists() and (library.path.parent / "zz-notes").is_dir()

    restarted(library)
    entry = library.invoke("ledger")["items"][0]
    assert entry["status"] == "in_progress"
    assert apply(library, "rollback", "--ledger-id", entry["id"])["status"] == "applied"
    assert bytes_of(library.path.parent) == files
    assert {"old-notes", "zz-notes"} <= set(library.orch.skills.skills)
    assert library.invoke("list-archived")["items"] == []


def test_a_later_edit_or_a_second_rollback_is_refused_not_overwritten(library):
    applied = apply(library, "run")
    apply(library, "rollback", "--ledger-id", applied["ledger_id"])
    body = {"operation": "rollback", "args": {"ledger_id": applied["ledger_id"]}}
    refused = library.client.post("/api/curator/preview", json=body, headers=HEADERS)
    assert refused.status_code == 409 and refused.json()["reason"] == "already_rolled_back"

    state = library.operations._state()
    state["clocks"] = {}
    library.operations._save(state)
    second = apply(library, "run")
    assert second["archived"] == ["old-notes"]
    library.old.mkdir()
    (library.old / "SKILL.md").write_text("# mine now\n", encoding="utf-8")
    shutil.rmtree(library.operations.archive_dir / second["archive_ids"][0])
    body["args"]["ledger_id"] = second["ledger_id"]
    refused = library.client.post("/api/curator/preview", json=body, headers=HEADERS)
    assert refused.status_code == 409 and refused.json()["reason"] == "rollback_conflict"
    assert (library.old / "SKILL.md").read_text(encoding="utf-8") == "# mine now\n"


def test_an_owners_approval_of_the_same_bytes_comes_back_with_the_skill(library):
    store = library.orch.skills._approval_store
    store.approve(library.old)
    applied = apply(library, "run")
    library.orch.skills.discover()  # any later discovery drops the row of a missing folder
    assert store.is_approved(library.old) is False
    apply(library, "rollback", "--ledger-id", applied["ledger_id"])
    assert store.is_approved(library.old) is True
    assert store.is_approved(library.idle) is False, "nothing gains an approval it did not have"


# ── a real hub, stopped and started ──────────────────────────────────────────

@pytest.fixture
def environment_put_back():
    """A hub boot writes the process environment outside monkeypatch; later tests must not inherit it."""
    saved = dict(os.environ)
    yield
    os.environ.clear()
    os.environ.update(saved)


async def test_a_booted_hub_undoes_a_retirement_after_it_was_restarted(environment_put_back, monkeypatch, tmp_path):
    from fastapi.testclient import TestClient

    from agents import web
    from agents.core import settings_db
    from agents.core.skills import loader as loader_module
    from scripts.install_smoke import _build_fake_orchestrator

    home = tmp_path / "home"
    personal = tmp_path / "personal"
    path = personal / "old-notes"
    path.mkdir(parents=True)
    original = b"---\nname: old-notes\ndescription: Fixture\n---\n\n# Old\n\nRead fixture data.\n"
    (path / "SKILL.md").write_bytes(original)
    monkeypatch.setenv("JARVIS_HOME", str(home))
    monkeypatch.setattr(loader_module, "_user_skills_dir", lambda: personal)
    monkeypatch.setattr(loader_module, "_writable_skills_dir", lambda: personal)
    monkeypatch.setattr(settings_db, "DB_PATH", tmp_path / "settings.db")
    monkeypatch.setattr(settings_db, "_initialized", False)
    monkeypatch.setattr(web, "ADMIN_TOKEN", "owner-curator")

    def act(client, operation, args):
        preview = client.post("/api/curator/preview", json={"operation": operation, "args": args}, headers=HEADERS)
        assert preview.status_code == 200, preview.text
        card = client.post("/api/curator/request", headers=HEADERS, json={
            "operation": operation, "args": args, "preview_fingerprint": preview.json()["preview_fingerprint"]})
        assert card.status_code == 202, card.text
        done = client.post(f"/api/actions/{card.json()['card_id']}/decide", json={"approved": True}, headers=HEADERS)
        assert done.status_code == 200, done.text
        return done.json()["action"]["applied"]

    orch, _backend = await _build_fake_orchestrator(home, "first boot")
    try:
        orch.skill_usage.note_created("old-notes", ORIGIN_AGENT)
        orch.skill_usage.bump("old-notes", "use")
        orch.skill_usage.bump("old-notes", "view")
        rec = orch.skill_usage.get("old-notes")
        when = (datetime.now(UTC) - timedelta(days=200)).isoformat()
        orch.skill_usage.restore_record("old-notes", {**rec, "created_at": when, "last_used_at": when,
                                                      "last_viewed_at": when})
        monkeypatch.setattr(web, "orch", orch)
        ran = act(TestClient(web.app), "run", {})  # the learning loop is off: the owner may still run it
        assert ran["archived"] == ["old-notes"] and not path.exists()
        assert ran["audited"] is True
        assert [row for row in orch.intent_log._entries if row["action"] == "skill.curator.run"]
    finally:
        await orch.aclose()

    orch, _backend = await _build_fake_orchestrator(home, "second boot")
    try:
        monkeypatch.setattr(web, "orch", orch)
        client = TestClient(web.app)
        assert "old-notes" not in orch.skills.skills
        listed = client.get("/api/curator/reports", headers=HEADERS).json()["items"]
        assert listed[0]["id"] == ran["ledger_id"] and listed[0]["retired"] == 1
        assert act(client, "rollback", {"ledger_id": ran["ledger_id"]})["status"] == "applied"
        assert (path / "SKILL.md").read_bytes() == original
        assert "old-notes" in orch.skills.skills
        row = orch.skill_usage.get("old-notes")
        assert (row["origin"], row["agent_created"], row["use_count"], row["view_count"], row["state"]) == (
            ORIGIN_AGENT, True, 1, 1, STATE_ACTIVE)
    finally:
        await orch.aclose()
