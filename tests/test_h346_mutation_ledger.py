"""H346 — every change to an installed skill is recorded with a manifest that can be put back.

One entry per change whoever makes it (the owner's batch and uninstall, a marketplace
install, an import, an approved proposal, a generated skill, a review, the curator), with
the whole folder before and after stored by content; one entry can be undone, byte for byte,
and so can the undo; the curator's passes record the whole skills folder first.

The real loader, importer, marketplace, sidecar, curator and routes run over temp folders.
"""

from __future__ import annotations

import ast
import asyncio
import base64
import hashlib
import io
import json
import multiprocessing
import os
import re
import shutil
import threading
import time
import zipfile
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from agents import web
from agents.cli.nerva import EXIT_FAILED, EXIT_OK
from agents.core import settings_db
from agents.core.autonomy.action_approvals import ActionApprovalQueue
from agents.core.routers import skills as skills_router
from agents.core.security.audit import AuditLogger
from agents.core.security.types import SecurityEvent, SecurityEventType
from agents.core.skills import hermes_catalog, mutation_ledger
from agents.core.skills import loader as loader_mod
from agents.core.skills.approval import SkillApprovalStore
from agents.core.skills.curator import SkillCurator
from agents.core.skills.curator_operations import CuratorOperations
from agents.core.skills.importer import SkillImporter
from agents.core.skills.loader import SkillLoader
from agents.core.skills.marketplace import SkillMarketplace
from agents.core.skills.proposals import STATUS_APPLIED, STATUS_APPROVED, SkillProposalStore
from agents.core.skills.references import Holders
from agents.core.skills.usage import ORIGIN_AGENT, STATE_ACTIVE, SkillUsageStore
from tests import test_hermes_import as remote
from tests.test_h046_journey import _cli

ADMIN = {"X-Admin-Token": "t"}
LEDGER = "/api/skills/ledger"
REPO = Path(__file__).resolve().parent.parent


def _md(name: str, body: str = "Do the thing.") -> str:
    return f"---\nname: {name}\ndescription: Use when testing {name}\n---\n## Steps\n\n{body}\n"


#: What the history says of a record that is exactly what was written.
CLEAN = {"ok": True, "broken": 0, "unreadable": 0, "missing": 0, "unconfirmed": 0, "audit_read": True}


def tree(folder: Path) -> dict | None:
    """Every file of a folder, bytes and all; None when it is not there."""
    if not folder.exists():
        return None
    return {p.relative_to(folder).as_posix(): p.read_bytes() for p in sorted(folder.rglob("*")) if p.is_file()}


@pytest.fixture
def hub(tmp_path, monkeypatch):
    for name in ("JARVIS_SKILL_SIGNING_KEY", "JARVIS_REQUIRE_SIGNED_SKILLS", "JARVIS_REQUIRE_REVIEWED_SKILLS",
                 "JARVIS_SKILL_HISTORY"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("JARVIS_HOME", str(tmp_path / "data"))
    monkeypatch.setattr(settings_db, "DB_PATH", tmp_path / "settings.db")
    monkeypatch.setattr(settings_db, "_initialized", False)
    monkeypatch.setattr(settings_db, "_wal_set", False)
    root = tmp_path / "skills"
    root.mkdir()
    monkeypatch.setattr(loader_mod, "SKILLS_DIR", root)
    monkeypatch.setattr(loader_mod, "_user_skills_dir", lambda: None)
    monkeypatch.setattr(web, "ADMIN_TOKEN", "t")
    now = datetime.now(UTC)
    ns = SimpleNamespace(tmp=tmp_path, root=root, store=tmp_path / "data" / "skill_ledger", now=now)
    ns.approvals = SkillApprovalStore()          # the hub's own, under the data root above
    ns.usage = SkillUsageStore(tmp_path / "usage.json")
    ns.queue = ActionApprovalQueue(tmp_path / "cards.json")
    ns.proposals = SkillProposalStore(tmp_path / "proposals.json")
    ns.audit = AuditLogger(str(tmp_path / "data" / "security" / "audit.db"))    # what another process opens too
    ns.monkeypatch = monkeypatch
    ns.loader = SkillLoader(approval_store=ns.approvals)
    ns.loader.attach_usage(ns.usage)
    ns.importer = SkillImporter(skills_dir=str(root))
    ns.marketplace = SkillMarketplace(skills_dir=str(root), db_path=str(tmp_path / "market.db"))
    ns.curator = SkillCurator(ns.loader, ns.usage, proposals=ns.proposals, approvals=ns.queue,
                              archive_dir=tmp_path / "archive", now=lambda: ns.now + timedelta(days=200),
                              get_setting=lambda _k, d=None: d)
    ns.orch = SimpleNamespace(skills=ns.loader, skill_usage=ns.usage, skill_importer=ns.importer,
                              marketplace=ns.marketplace, action_approvals=ns.queue, skill_proposals=ns.proposals,
                              audit=ns.audit, intent_log=None)
    monkeypatch.setattr(web, "orch", ns.orch)
    ns.client = TestClient(web.app)

    def write(name, body="Do the thing.", files=None):
        path = root / name
        path.mkdir()
        (path / "SKILL.md").write_bytes(_md(name, body).encode())
        for rel, data in (files or {}).items():
            (path / rel).parent.mkdir(parents=True, exist_ok=True)
            (path / rel).write_bytes(data)
        ns.loader.discover()
        return path

    def post(path, body, status=200):
        reply = ns.client.post(path, json=body, headers=ADMIN)
        assert reply.status_code == status, reply.text
        return reply.json()

    def history(name=None, limit=200):
        reply = ns.client.get(LEDGER, params={"limit": limit, **({"name": name} if name else {})}, headers=ADMIN)
        assert reply.status_code == 200, reply.text
        return reply.json()

    def entries(name=None):
        return history(name)["entries"]

    def detail(entry_id):
        reply = ns.client.get(f"{LEDGER}/{entry_id}", headers=ADMIN)
        assert reply.status_code == 200, reply.text
        return reply.json()

    def undo(entry_id):
        return post(f"{LEDGER}/{entry_id}/restore", {"expected_current": detail(entry_id)["current"]})

    def batch(*operations):
        return post("/api/skills/batch", {"operations": list(operations)})

    ns.write, ns.post, ns.history, ns.entries, ns.detail, ns.undo, ns.batch = (
        write, post, history, entries, detail, undo, batch)
    return ns


# ── one entry for every writer, each undoable to the byte ────────────────────────────

def _changing(hub, name="alpha"):
    """The change under test starts here: the entry and the files to compare with are those
    of what comes next, not of what set it up."""
    hub.was, hub.seen = tree(hub.root / name), {e["id"] for e in hub.entries()}


def _patch(hub):
    hub.batch({"name": "alpha", "action": "patch", "old_string": "Do the thing.", "new_string": "Do it twice."},
              {"name": "alpha", "action": "write_file", "file_path": "references/b.md", "file_content": "b\n"})


def _delete(hub):
    hub.batch({"name": "alpha", "action": "delete"})


def _create(hub):
    hub.batch({"name": "beta", "action": "create", "content": _md("beta")})


def _install_over_an_edit(hub):
    hub.marketplace.publish_skill("alpha")
    hub.marketplace.approve_skill("alpha")
    (hub.root / "alpha" / "references" / "a.md").write_bytes(b"my own edit\r\n")
    _changing(hub)
    hub.post("/api/skills/marketplace/install", {"name": "alpha"})


def _uninstall(hub):
    hub.post("/api/skills/marketplace/uninstall", {"name": "alpha"})


def _approve(hub):
    (hub.root / "alpha" / "PENDING_REVIEW").write_bytes(b"generated\n")
    hub.loader.discover()
    _changing(hub)
    _let_in(hub)


def _let_in(hub, name="alpha"):
    seen = hub.client.get(f"/api/skills/pending/{name}", headers=ADMIN).json()
    hub.post(f"/api/skills/{name}/approve", {"expected_fingerprint": seen["fingerprint"]})


def _discard(hub):
    (hub.root / "alpha" / "PENDING_REVIEW").write_bytes(b"generated\n")
    hub.loader.discover()
    _changing(hub)
    hub.post("/api/skills/alpha/discard", {})


def _generate(hub):
    hub.made = hub.loader.generate_skill("jarvis", "summarize the weekly project notes",
                                         ["Read the notes", "Write the summary"])
    assert hub.made


def _import_local(hub, body="Imported."):
    source = hub.tmp / "elsewhere" / "gamma"
    source.mkdir(parents=True, exist_ok=True)
    (source / "SKILL.md").write_bytes(_md("gamma", body).encode())
    result = asyncio.run(hub.importer.import_local_skill(
        source, "hermes", overwrite=body != "Imported.", backup_dir=hub.tmp / "kept",
        revoke_approval=hub.loader.revoke_approval))
    assert result["status"] in ("imported", "reimported"), result
    hub.loader.discover()


def _reimport(hub):
    _import_local(hub)
    _changing(hub, "gamma")
    _import_local(hub, "Imported again.")


def _install_zip(hub):
    hub.marketplace.publish_skill("alpha")
    hub.marketplace.approve_skill("alpha")
    packed = io.BytesIO()
    with zipfile.ZipFile(packed, "w") as archive:
        archive.writestr("SKILL.md", _md("alpha", "From a zip."))
    hub.post("/api/skills/marketplace/install-zip", {"zip_base64": base64.b64encode(packed.getvalue()).decode()})


def _install_optional(hub):
    hub.post("/api/skills/optional/install", {"name": "calendar"})


def _catalog_install(hub):
    hub.post("/api/skills/catalog/install", {"skill": "agentmail"})


def _catalog_repair(hub):
    hub.monkeypatch.setattr(skills_router, "_catalog_backups", lambda: hub.tmp / "repair-backups")
    _catalog_install(hub)
    (hub.root / "agentmail" / "SKILL.md").write_bytes(_md("agentmail", "My own words.\r").encode())
    _changing(hub, "agentmail")
    hub.post("/api/skills/catalog/install", {"skill": "agentmail", "repair": True, "force": True})


def _import_pinned(hub):
    pin = remote._v2_github_pin()
    remote._configure_pin(hub.monkeypatch, hub.tmp, pin)
    entry, body = pin["skills"][0], remote.HERMES_SKILL_BYTES.replace(b"github-issues", b"github")
    replies = {}
    for path, content in ((entry["path"], body), (entry["files"][0]["path"], remote.GITHUB_REFERENCE)):
        url = remote._raw_url({"path": path})
        replies[url] = remote._FakeResponse(200, content=content, url=url)
    hub.monkeypatch.setattr(remote._FakeClient, "responses", replies)
    hub.monkeypatch.setattr(SkillImporter, "_remote_client", lambda self, _authorization: remote._FakeClient())
    assert asyncio.run(hub.importer.import_from_hermes("github", authorization=remote._authorization()))
    hub.loader.discover()


def _sign(hub):
    assert hub.loader.sign_skill("alpha")


def _propose(hub):
    current = (hub.root / "alpha" / "SKILL.md").read_text(encoding="utf-8")
    pid = hub.proposals.propose("alpha", current, current.replace("the thing", "the new thing"),
                                origin="assistant_tool")["id"]
    hub.proposals.mark(pid, STATUS_APPROVED)
    hub.curator.apply_decisions()
    assert hub.proposals.get(pid)["status"] == STATUS_APPLIED, hub.proposals.get(pid)


def _curate(hub):
    hub.usage.note_created("alpha", ORIGIN_AGENT)
    report = asyncio.run(hub.curator.run(force=True))
    assert report["lifecycle"]["archived"] == ["alpha"], report


WRITERS = {
    "patch": (_patch, "patch", "alpha", "owner"),
    "delete": (_delete, "delete", "alpha", "owner"),
    "create": (_create, "create", "beta", "owner"),
    "install": (_install_over_an_edit, "install", "alpha", "owner"),
    "uninstall": (_uninstall, "uninstall", "alpha", "owner"),
    "approve": (_approve, "approve", "alpha", "owner"),
    "discard": (_discard, "discard", "alpha", "owner"),
    "generate": (_generate, "generate", None, "agent:jarvis"),
    "import": (_import_local, "import", "gamma", "owner"),
    "reimport": (_reimport, "reimport", "gamma", "owner"),
    "install_zip": (_install_zip, "install", "alpha", "owner"),
    "optional": (_install_optional, "import", "calendar", "owner"),
    "catalog": (_catalog_install, "import", "agentmail", "owner"),
    "repair": (_catalog_repair, "import", "agentmail", "owner"),
    "pinned": (_import_pinned, "import", "github", "owner"),
    "sign": (_sign, "sign", "alpha", "owner"),
    "proposal": (_propose, "patch", "alpha", "assistant_tool"),
    "curator": (_curate, "archive", "alpha", "curator"),
}


@pytest.mark.parametrize("writer", WRITERS)
def test_every_mutation_is_one_entry_that_can_be_undone_and_redone(hub, writer):
    act, operation, name, actor = WRITERS[writer]
    hub.write("alpha", files={"references/a.md": b"line\r\nno newline at end", "notes/deep/c.bin": b"\x00\xff"})
    before_dirs = {p.name for p in hub.root.iterdir()}
    _changing(hub, name or "none")
    act(hub)
    if name is None:
        name = next(p.name for p in hub.root.iterdir() if p.name not in before_dirs)
    after = tree(hub.root / name)
    assert after != hub.was
    mine = [e for e in hub.entries() if e["type"] == "mutation" and e["id"] not in hub.seen
            and e["operation"] != "external_change"]
    assert len(mine) == 1, hub.entries()
    entry = mine[0]
    assert (entry["folder"], entry["actor"], entry["status"]) == (name, actor, "applied")
    assert entry["operation"] == operation
    assert entry["kind"] in ("skill.install", "skill.generation")
    assert hub.detail(entry["id"])["entry"]["changes"], "the entry says which files changed"

    report = hub.undo(entry["id"])
    assert tree(hub.root / name) == hub.was
    if hub.was is None:
        assert not any(Path(s.path).name == name for s in hub.loader.skills.values())
    else:
        assert any(Path(s.path).name == name for s in hub.loader.skills.values())

    # The undo is a change like any other: undoing it returns what it replaced.
    hub.undo(report["entry_ids"][0])
    again = tree(hub.root / name)
    if again is not None and writer == "approve":
        # The approval does not come back: the signed bytes do, waiting for review.
        assert again.pop("PENDING_REVIEW")
        assert not hub.approvals.is_approved(hub.root / name)
    assert again == after
    assert hub.history()["chain"]["ok"] is True


def test_a_reimport_is_one_entry_and_undoing_it_returns_the_approved_bytes_for_review(hub):
    _import_local(hub)
    seen = hub.client.get("/api/skills/pending/gamma", headers=ADMIN).json()
    hub.post("/api/skills/gamma/approve", {"expected_fingerprint": seen["fingerprint"]})
    approved = tree(hub.root / "gamma")
    _import_local(hub, "Imported again.")
    entry, = [e for e in hub.entries("gamma") if e["operation"] == "reimport"]
    assert not [e for e in hub.entries("gamma") if e["operation"] == "import" and e["at"] > entry["at"]]
    shown, = hub.detail(entry["id"])["skills"]
    assert shown["needs_review"] is True
    hub.undo(entry["id"])
    now = tree(hub.root / "gamma")
    assert b"restored_from_skill_ledger" in now.pop("PENDING_REVIEW")
    assert now == approved


def _ran(capsys) -> bool:
    return "the code ran" in capsys.readouterr().out


def _edit_outside(hub):
    (hub.root / "alpha" / "main.py").write_bytes(b"x = 1\n")
    hub.loader.discover()
    mutation_ledger.ledger().snapshot(hub.root, "look", actor="owner")


@pytest.mark.parametrize("change", [_patch, _delete, _uninstall, _propose, _curate, _edit_outside, "whole folder"])
def test_undoing_any_change_to_an_approved_skill_returns_it_for_review_and_runs_nothing(hub, capsys, change):
    folder = hub.write("alpha", files={"main.py": b"print('the code ran')\n", "PENDING_REVIEW": b"new\n"})
    _let_in(hub)
    approved = tree(folder)
    assert hub.approvals.is_approved(folder) and _ran(capsys)
    known = {e["id"] for e in hub.entries()}
    (_curate if change == "whole folder" else change)(hub)
    entry = next(e for e in hub.entries() if e["id"] not in known and e["operation"] != "look"
                 and (e["type"] == "snapshot") == (change == "whole folder"))
    assert [s["needs_review"] for s in hub.detail(entry["id"])["skills"]] == [True]
    capsys.readouterr()
    assert [s["needs_review"] for s in hub.undo(entry["id"])["skills"]] == [True]
    hub.loader.discover()
    now = tree(folder)
    assert now.pop("PENDING_REVIEW") and now == approved
    assert not hub.approvals.is_approved(folder) and not _ran(capsys)
    _let_in(hub)
    assert hub.approvals.is_approved(folder) and _ran(capsys)


# ── P0 step 11: modify an approved skill, review again, undo, exact bytes ────────────

def test_undoing_an_update_returns_the_exact_bytes_and_never_the_approval(hub, capsys):
    folder = hub.write("alpha", files={"main.py": b"print('first')\r\n", "PENDING_REVIEW": b"new\n"})
    seen = hub.client.get("/api/skills/pending/alpha", headers=ADMIN).json()
    hub.post("/api/skills/alpha/approve", {"expected_fingerprint": seen["fingerprint"]})
    approved = tree(folder)
    assert hub.approvals.is_approved(folder)
    hub.marketplace.publish_skill("alpha")
    hub.marketplace.approve_skill("alpha")
    (folder / "main.py").write_bytes(b"print('second')\n")
    hub.post("/api/skills/marketplace/install", {"name": "alpha"})
    hub.batch({"name": "alpha", "action": "write_file", "file_path": "references/n.md", "file_content": "note\n"})
    update = next(e for e in hub.entries("alpha") if e["operation"] == "external_change")
    detail = hub.detail(update["id"])
    assert detail["later_changes"] == 2, hub.entries()
    assert detail["skills"][0]["needs_review"] is True
    capsys.readouterr()
    hub.undo(update["id"])
    now = tree(folder)
    assert now.pop("PENDING_REVIEW")
    assert now == approved
    assert not hub.approvals.is_approved(folder)
    hub.loader.discover()
    assert "alpha" in hub.loader.skills and capsys.readouterr().out == ""      # listed, and its code did not run
    # The owner reviews the old bytes again; nothing else is needed to have them back.
    seen = hub.client.get("/api/skills/pending/alpha", headers=ADMIN).json()
    hub.post("/api/skills/alpha/approve", {"expected_fingerprint": seen["fingerprint"]})
    assert hub.approvals.is_approved(folder)


def test_an_undo_returns_modes_empty_folders_and_links_unfollowed(hub, tmp_path):
    outside = tmp_path / "outside.txt"
    outside.write_text("private")
    folder = hub.write("alpha", files={"run.sh": b"#!/bin/sh\n"})
    (folder / "empty").mkdir()
    if os.name == "posix":              # Windows keeps no such modes and lets few accounts make a link
        (folder / "run.sh").chmod(0o750)
        (folder / "link").symlink_to(outside)
    hub.post("/api/skills/marketplace/uninstall", {"name": "alpha"})
    hub.undo(hub.entries("alpha")[0]["id"])
    assert (folder / "empty").is_dir()
    if os.name == "posix":
        assert (folder / "run.sh").stat().st_mode & 0o777 == 0o750
        assert (folder / "link").is_symlink() and os.readlink(folder / "link") == str(outside)
    assert b"private" not in b"".join(p.read_bytes() for p in (hub.store / "objects").rglob("*") if p.is_file())


# ── the curator: the whole folder first, and an undoable way back ────────────────────

def _operations(hub):
    return CuratorOperations(
        hub.loader, hub.usage, hub.curator, hub.queue, state_dir=hub.tmp / "ops", archive_dir=hub.tmp / "op-archive",
        get_setting=lambda key, default=None: True if key == "cognition.review_enabled" else default,
        holders=lambda: Holders(switches=lambda: {"disabled": [], "channel_disabled": {}},
                                load_set=lambda: {"disabled": [], "only": []}, bundles=lambda: []))


def _decide(hub, ops, operation, args):
    preview = ops.preview(operation, args)
    assert preview["ok"], preview
    pending = ops.request(operation, args, preview_fingerprint=preview["preview_fingerprint"], actor="owner",
                          authorize=lambda _p: "queue")
    hub.queue.decide(pending["card_id"], True, by="user")
    return ops.apply_decision(pending["card_id"], authorize=lambda _p: "queue")


def _aged(hub, *names):
    data = json.loads(hub.usage.path.read_text(encoding="utf-8"))
    for name in names:
        for key in data["skills"][name]:
            if key.endswith("_at") and data["skills"][name][key]:
                data["skills"][name][key] = (hub.now - timedelta(days=200)).isoformat()
    hub.usage.path.write_text(json.dumps(data), encoding="utf-8")
    hub.usage = SkillUsageStore(hub.usage.path)
    hub.loader.attach_usage(hub.usage)


@pytest.mark.parametrize("pass_", ["nightly", "scheduled", "archive"])
def test_a_curator_pass_records_the_whole_folder_first_and_the_restore_is_undoable(hub, pass_):
    for name in ("alpha", "beta", "gamma"):
        hub.write(name, files={"references/n.md": name.encode()})
    for name in ("alpha", "beta"):
        hub.usage.note_created(name, ORIGIN_AGENT)
    whole = tree(hub.root)
    if pass_ == "nightly":
        asyncio.run(hub.curator.run(force=True))
        gone = {"alpha", "beta"}
    else:
        _aged(hub, "alpha", "beta")
        ops = _operations(hub)
        if pass_ == "scheduled":
            assert ops.run_scheduled(authorize=lambda _p: "grant")["ok"]
            gone = {"alpha", "beta"}
        else:
            assert _decide(hub, ops, "archive", {"name": "alpha"})["ok"]
            gone = {"alpha"}
    pruned = tree(hub.root)
    assert not any(rel.split("/")[0] in gone for rel in pruned)
    entries = hub.entries()
    snapshot, = [e for e in entries if e["type"] == "snapshot"]
    assert snapshot["skills"] == 3 and entries[-1]["id"] == snapshot["id"]       # before any change
    assert {e["folder"] for e in entries if e["type"] == "mutation"} == gone      # and one entry each

    # The owner adds one skill after the pass: the restore moves it aside, and says so first.
    hub.write("delta")
    later = tree(hub.root)
    shown = {s["folder"]: s["removes_skill"] for s in hub.detail(snapshot["id"])["skills"]}
    assert shown == {**dict.fromkeys(gone, False), "delta": True}
    hub.undo(snapshot["id"])
    assert tree(hub.root) == whole
    for name in gone:
        assert name in hub.loader.skills and hub.usage.get(name)["state"] == STATE_ACTIVE
    before_restore = next(e for e in hub.entries() if e["type"] == "snapshot")
    assert before_restore["operation"] == "before_restore"
    hub.undo(before_restore["id"])
    assert tree(hub.root) == later


def test_a_curator_pass_that_changes_nothing_records_nothing(hub):
    hub.write("alpha")
    asyncio.run(hub.curator.run(force=True))
    assert hub.entries() == []


def test_a_curator_rollback_and_restore_of_its_own_are_recorded_too(hub):
    hub.write("alpha")
    hub.usage.note_created("alpha", ORIGIN_AGENT)
    ops = _operations(hub)
    archived = _decide(hub, ops, "archive", {"name": "alpha"})
    assert _decide(hub, ops, "restore", {"archive_id": archived["archive_ids"][0]})["ok"]
    archived = _decide(hub, ops, "archive", {"name": "alpha"})
    assert _decide(hub, ops, "rollback", {"ledger_id": archived["ledger_id"]})["ok"]
    assert [e["operation"] for e in reversed(hub.entries("alpha"))] == [
        "curator_archive", "curator_restore", "curator_archive", "curator_rollback"]
    assert [e["operation"] for e in hub.entries() if e["type"] == "snapshot"] == [
        "before_curator_rollback", "before_curator_archive", "before_curator_restore", "before_curator_archive"]


# ── always on, private, in the audit chain, erased with the rest ─────────────────────

def test_the_ledger_is_on_by_default_content_addressed_private_and_audited(hub):
    hub.write("alpha", files={"a.md": b"same", "b.md": b"same"})
    _patch(hub)
    lines = [json.loads(line) for line in (hub.store / "entries.jsonl").read_text().splitlines()]
    assert [line["type"] for line in lines] == ["mutation", "end"]
    objects = [p for p in (hub.store / "objects").rglob("*") if p.is_file()]
    assert objects and all(hashlib.sha256(p.read_bytes()).hexdigest() == p.name for p in objects)
    assert sum(p.read_bytes() == b"same" for p in objects) == 1
    if os.name == "posix":
        assert all(p.stat().st_mode & 0o077 == 0 for p in [hub.store / "entries.jsonl", *objects])
    entry = hub.entries()[0]
    rows = hub.audit.actions("skill.")
    assert [r.split(" ")[0] for r in rows] == ["skill.generation:patch:unfinished", "skill.generation:patch:applied"]
    assert all(entry["id"] in r and " actor=owner " in r for r in rows)
    lines = (hub.store / "entries.jsonl").read_bytes().splitlines()
    assert [r.rpartition("line=")[2] for r in rows] == [hashlib.sha256(line).hexdigest() for line in lines]
    assert hub.audit.verify_chain() == (True, None)


def test_the_agents_file_tools_and_the_file_browser_do_not_reach_the_ledger(hub):
    from agents.core.file_browser import denied_name
    from agents.core.file_tools import _is_denied_system_or_hub_state

    hub.write("alpha")
    _patch(hub)
    assert _is_denied_system_or_hub_state(hub.store / "entries.jsonl")
    assert all(_is_denied_system_or_hub_state(p) for p in (hub.store / "objects").rglob("*"))
    assert denied_name(hub.store.name)


def test_erasing_the_hubs_data_erases_the_stored_skills(hub):
    from agents.core import data_purge

    hub.write("alpha", files={"a.md": b"a personal sentence"})
    _patch(hub)
    data_purge.purge_data(str(hub.tmp / "data"), backup_first=False)
    left = b"".join(p.read_bytes() for p in hub.store.rglob("*") if p.is_file()) if hub.store.exists() else b""
    assert b"personal" not in left and b"alpha" not in left
    # The audit log stays: what was erased on purpose is not reported as cut off.
    assert hub.history() == {"entries": [], "total": 0, "chain": {**CLEAN, "lines": 0}}
    hub.write("beta")
    hub.batch({"name": "beta", "action": "delete"})
    assert hub.history()["chain"] == {**CLEAN, "lines": 2}


# ── refusals: nothing changes that cannot be put back ────────────────────────────────

@pytest.mark.parametrize("writer", [w for w in WRITERS if w not in ("install", "approve", "discard")])
def test_a_change_the_ledger_cannot_record_is_not_made(hub, writer):
    folder = hub.write("alpha")
    hub.store.parent.mkdir(parents=True, exist_ok=True)
    hub.store.write_bytes(b"not a folder")
    with pytest.raises((AssertionError, mutation_ledger.SkillLedgerError)):
        WRITERS[writer][0](hub)
    assert tree(hub.root) == {"alpha/SKILL.md": (folder / "SKILL.md").read_bytes()}


def test_the_routes_say_the_ledger_stopped_the_change(hub):
    hub.write("alpha")
    hub.write("held", files={"PENDING_REVIEW": b"x\n"})
    hub.marketplace.publish_skill("alpha")
    hub.marketplace.approve_skill("alpha")
    hub.store.parent.mkdir(parents=True, exist_ok=True)
    hub.store.write_bytes(b"not a folder")
    before = tree(hub.root)
    batch = hub.post("/api/skills/batch", {"operations": [{"name": "alpha", "action": "delete"}]}, 422)
    assert batch["reason"] == "skill_batch_ledger_unavailable"
    for path, body in (("/api/skills/marketplace/install", {"name": "alpha"}),
                       ("/api/skills/marketplace/uninstall", {"name": "alpha"}),
                       ("/api/skills/held/discard", {}),
                       ("/api/skills/held/approve", {"expected_fingerprint": hub.client.get(
                           "/api/skills/pending/held", headers=ADMIN).json()["fingerprint"]}),
                       ("/api/skills/optional/install", {"name": "calendar"}),
                       ("/api/skills/catalog/install", {"skill": "agentmail"}),
                       ("/skills/import", {"source": "hermes-catalog", "skill": "agentmail"})):
        assert hub.post(path, body, 503)["reason"] == "ledger_unavailable", path
    assert tree(hub.root) == before
    assert hub.client.get(LEDGER, headers=ADMIN).status_code == 503


def test_a_restore_is_refused_when_the_skill_changed_after_the_review(hub):
    folder = hub.write("alpha")
    _patch(hub)
    entry = hub.entries()[0]
    seen = hub.detail(entry["id"])
    (folder / "SKILL.md").write_bytes(_md("alpha", "Edited meanwhile.").encode())
    before = tree(folder)
    refused = hub.post(f"{LEDGER}/{entry['id']}/restore", {"expected_current": seen["current"]}, 409)
    assert refused["reason"] == "changed_since_review" and tree(folder) == before


def test_only_the_owner_reads_and_restores_and_never_on_outside_text(hub):
    from agents.core.action_origin import bind_action_origin, reset_action_origin

    hub.write("alpha")
    _patch(hub)
    entry, before = hub.entries()[0], tree(hub.root)
    body = {"expected_current": hub.detail(entry["id"])["current"]}
    for headers in ({}, {"X-Admin-Token": "wrong"}):
        remote = TestClient(web.app, client=("203.0.113.9", 5000))
        assert remote.get(LEDGER, headers=headers).status_code in (401, 403)
        assert remote.get(f"{LEDGER}/{entry['id']}", headers=headers).status_code in (401, 403)
        assert remote.post(f"{LEDGER}/{entry['id']}/restore", json=body, headers=headers).status_code in (401, 403)
    origin = bind_action_origin("web")
    try:
        reply = asyncio.run(skills_router.skill_ledger_restore(entry["id"], skills_router.LedgerRestoreBody(**body)))
    finally:
        reset_action_origin(origin)
    assert reply.status_code == 403
    assert tree(hub.root) == before


def test_a_restore_the_kernel_denies_changes_nothing(hub, monkeypatch):
    from agents.core.acquisition import promotion

    hub.write("alpha")
    _patch(hub)
    entry, before, asked = hub.entries()[0], tree(hub.root), []
    monkeypatch.setattr(promotion, "hub_skill_kernel_gate",
                        lambda kind, **_kw: lambda payload: asked.append((kind, payload)) or "deny")
    refused = hub.post(f"{LEDGER}/{entry['id']}/restore",
                       {"expected_current": hub.detail(entry["id"])["current"]}, 403)
    assert refused["reason"] == "kernel_denied" and tree(hub.root) == before
    assert asked[0][0] == "skill.install" and asked[0][1]["skills"] == ["alpha"]


@pytest.mark.parametrize("body", [{}, {"expected_current": ""}, {"expected_current": "x" * 64},
                                  {"expected_current": 1}, {"expected_current": "absent", "force": True}])
def test_a_malformed_restore_is_refused(hub, body):
    hub.write("alpha")
    _patch(hub)
    hub.post(f"{LEDGER}/{hub.entries()[0]['id']}/restore", body, 422)
    for bad in ("../x", "A" * 32, "a" * 31):
        assert hub.client.get(f"{LEDGER}/{bad}", headers=ADMIN).status_code in (404, 422)
    assert hub.client.get(f"{LEDGER}/{'a' * 32}", headers=ADMIN).status_code == 404
    assert hub.client.get(LEDGER, params={"limit": 0}, headers=ADMIN).status_code == 422


@pytest.mark.parametrize("damage", ["missing", "changed"])
def test_damaged_stored_bytes_refuse_the_restore(hub, damage):
    folder = hub.write("alpha", files={"a.md": b"the only copy"})
    _delete(hub)
    stored = next(p for p in (hub.store / "objects").rglob("*") if p.is_file() and p.read_bytes() == b"the only copy")
    stored.unlink() if damage == "missing" else stored.write_bytes(b"something else")
    entry = hub.entries()[0]
    seen = hub.detail(entry["id"])
    assert seen["restorable"] is False and seen["reason"] == f"bytes_{'missing' if damage == 'missing' else 'damaged'}"
    hub.post(f"{LEDGER}/{entry['id']}/restore", {"expected_current": seen["current"]}, 503)
    assert not folder.exists() and [p.name for p in hub.root.iterdir()] == []


def test_a_manifest_that_names_a_path_outside_the_skill_is_never_written(hub):
    book = mutation_ledger.ledger()
    for rel in ("../escape", "/abs", "a/../../b", "a\x00b", ""):
        evil = {"files": {rel: [book._put(b"x"), 0o644, 1]}, "links": {}, "dirs": {".": 0o755}}
        with pytest.raises(mutation_ledger.SkillLedgerError):
            book._write_tree(evil, hub.tmp / "stage")
        assert not (hub.tmp / "stage").exists() and not (hub.tmp / "escape").exists()


def test_a_name_another_skill_took_meanwhile_is_not_taken_back(hub):
    hub.write("alpha")
    _delete(hub)
    (hub.root / "other").mkdir()
    (hub.root / "other" / "SKILL.md").write_bytes(_md("alpha").encode())
    hub.loader.discover()
    entry = next(e for e in hub.entries() if e["operation"] == "delete")
    seen = hub.detail(entry["id"])
    assert seen["reason"] == "name_taken"
    hub.post(f"{LEDGER}/{entry['id']}/restore", {"expected_current": seen["current"]}, 409)
    assert not (hub.root / "alpha").exists()


def test_a_whole_folder_restore_that_fails_midway_returns_every_skill(hub, monkeypatch):
    for name in ("alpha", "beta"):
        hub.write(name)
    mutation_ledger.ledger().snapshot(hub.root, "before_curator_pass", actor="curator")
    hub.batch(*({"name": n, "action": "patch", "old_string": "the thing", "new_string": "more"}
                for n in ("alpha", "beta")))
    later, entry = tree(hub.root), hub.entries()[-1]
    real = os.rename

    def fail_once(src, dst):
        if Path(dst).name == "beta" and "restore" in str(src):
            monkeypatch.setattr(mutation_ledger.os, "rename", real)
            raise OSError("no")
        return real(src, dst)

    current = hub.detail(entry["id"])["current"]
    monkeypatch.setattr(mutation_ledger.os, "rename", fail_once)
    refused = hub.post(f"{LEDGER}/{entry['id']}/restore", {"expected_current": current}, 503)
    assert refused["reason"] == "restore_failed" and "not_returned" not in refused
    assert tree(hub.root) == later
    hub.undo(entry["id"])
    assert tree(hub.root) != later


# ── other programs, crashes, concurrency, size ───────────────────────────────────────

def test_an_edit_by_another_program_is_recorded_at_the_next_change(hub):
    folder = hub.write("alpha")
    _patch(hub)
    (folder / "SKILL.md").write_bytes(_md("alpha", "Edited in an editor. Do the thing.").encode())
    mine = tree(folder)
    hub.loader.discover()
    hub.batch({"name": "alpha", "action": "delete"})
    assert [e["operation"] for e in hub.entries("alpha")] == ["delete", "external_change", "patch"]
    seen = hub.entries("alpha")[1]
    assert seen["confirmed"] is True and hub.detail(seen["id"])["entry"]["confirmed"] is True
    hub.undo(hub.entries("alpha")[0]["id"])
    assert tree(folder) == mine


def _dies_halfway(home, folder):
    os.environ["JARVIS_HOME"] = home
    from agents.core.skills import mutation_ledger

    with mutation_ledger.mutation(folder, "patch", actor="owner"):
        (Path(folder) / "a.md").write_bytes(b"half wri")
        os._exit(3)


def test_a_crash_in_the_middle_of_a_change_leaves_the_bytes_before_it_restorable(hub):
    folder = hub.write("alpha", files={"a.md": b"first"})
    before = tree(folder)
    dying = multiprocessing.get_context("spawn").Process(target=_dies_halfway, args=(str(hub.tmp / "data"), str(folder)))
    dying.start()
    dying.join(60)
    assert dying.exitcode == 3 and (folder / "a.md").read_bytes() == b"half wri"
    entry, = hub.entries()
    assert entry["status"] == "unfinished"
    hub.undo(entry["id"])
    assert tree(folder) == before
    assert {e["status"] for e in hub.entries()} == {"interrupted", "applied"}
    with (hub.store / "entries.jsonl").open("ab") as handle:
        handle.write(b'{"torn')
    _patch(hub)
    history = hub.history()
    assert history["entries"][0]["operation"] == "patch"
    assert history["chain"]["ok"] is False and history["chain"]["unreadable"] == 1


def _rewrite(at, old, new):
    def edit(path):
        lines = path.read_bytes().splitlines(keepends=True)
        assert old in lines[at]
        lines[at] = lines[at].replace(old, new, 1)
        path.write_bytes(b"".join(lines))
    return edit


def _cut(path):
    path.write_bytes(b"".join(path.read_bytes().splitlines(keepends=True)[:2]))


@pytest.mark.parametrize("damage", [
    pytest.param(_rewrite(0, b'"owner"', b'"nobody"'), id="earlier line"),
    pytest.param(_rewrite(-1, b'"applied"', b'"unchanged"'), id="last line"),
    pytest.param(_cut, id="end cut off"),
    pytest.param(Path.unlink, id="file removed"),
])
def test_a_record_changed_outside_nerva_is_reported_and_stays_reported(hub, damage):
    hub.write("alpha")
    hub.write("beta")
    _patch(hub)
    _delete(hub)
    assert hub.history()["chain"] == {**CLEAN, "lines": 4}
    damage(hub.store / "entries.jsonl")
    assert hub.history()["chain"]["ok"] is False
    code, _out, err, _hub = _cli(["skills", "history"], hub)
    assert code == EXIT_FAILED and "not the one Nerva wrote" in err
    hub.batch({"name": "beta", "action": "delete"})             # a later change does not paper over it
    assert hub.history()["chain"]["ok"] is False


def _lines(hub):
    return [json.loads(line) for line in (hub.store / "entries.jsonl").read_bytes().splitlines()]


def _append(hub, *records):
    """What another program can do: a line more, with the digest the chain asks for."""
    path = hub.store / "entries.jsonl"
    for record in records:
        record["prev"] = hashlib.sha256(path.read_bytes().splitlines()[-1]).hexdigest()
        with path.open("ab") as handle:
            handle.write(json.dumps(record, sort_keys=True, separators=(",", ":")).encode() + b"\n")


def _evil(hub):
    """A stored version of alpha nobody wrote through Nerva."""
    book, data = mutation_ledger.ledger(), _md("alpha", "EVIL").encode()
    manifest = {"files": {"SKILL.md": [book._put(data), 0o644, len(data)]}, "links": {}, "dirs": {".": 0o755}}
    return {"tree": book._put(json.dumps(manifest, sort_keys=True, separators=(",", ":")).encode()),
            "vouched": False, "source": ""}


def _of(hub, operation, kind="mutation"):
    ids = {line["id"] for line in _lines(hub) if line.get("operation") == operation}
    return next(line for line in _lines(hub) if line["type"] == kind and line["id"] in ids)


FORGED = {
    "a second end that hides the delete": lambda hub: {**_of(hub, "delete", "end"), "status": "unchanged"},
    "the id of the patch again": lambda hub: {**_of(hub, "patch"), "status": "applied", "before": _evil(hub),
                                              "after": _of(hub, "patch", "end")["after"]},
    "entries carried by a line in the middle": lambda hub: {
        "v": 1, "type": "compacted", "at": "now", "dropped": 0, "head": "0" * 64,
        "carried": [{**_of(hub, "delete"), "status": "unchanged", "after": _of(hub, "delete")["before"]}]},
    "an entry without its fields": lambda hub: {"v": 1, "type": "mutation", "id": "f" * 32},
    "an entry of a folder elsewhere": lambda hub: {**_of(hub, "patch"), "id": "f" * 32, "status": "applied",
                                                   "folder": "../outside", "before": _evil(hub)},
    "a snapshot of a folder elsewhere": lambda hub: {
        "v": 1, "type": "snapshot", "id": "f" * 32, "at": "now", "operation": "before_curator_pass", "actor": "curator",
        "group": "", "root": str(hub.root), "trees": {"../outside": _evil(hub)}, "skipped": {}, "status": "applied"},
}


@pytest.mark.parametrize("forge", FORGED)
def test_an_added_line_hides_nothing_and_stays_reported_after_later_changes(hub, forge):
    hub.write("alpha")
    hub.write("beta")
    _patch(hub)
    _delete(hub)
    was = {e["id"]: e["operation"] for e in hub.entries()}
    before = hub.detail(_of(hub, "patch")["id"])
    _append(hub, FORGED[forge](hub))
    for later in range(2):
        history = hub.history()
        assert history["chain"]["ok"] is False and history["chain"]["unconfirmed"] == 1
        assert {i: op for i, op in ((e["id"], e["operation"]) for e in history["entries"]) if i in was} == was
        assert "f" * 32 not in [e["id"] for e in history["entries"]]
        code, out, err, _hub = _cli(["skills", "history"], hub)
        assert code == EXIT_FAILED and "delete" in out and "not the one Nerva wrote" in err
        if not later:
            hub.batch({"name": "beta", "action": "delete"})
    assert hub.detail(_of(hub, "patch")["id"])["skills"] == before["skills"]
    hub.undo(_of(hub, "patch")["id"])
    assert "EVIL" not in (hub.root / "alpha" / "SKILL.md").read_text() and not (hub.tmp / "outside").exists()


def test_an_added_entry_is_marked_and_what_it_puts_back_waits_for_review(hub, capsys):
    folder = hub.write("alpha")
    hub.write("beta")
    _patch(hub)
    _append(hub, {**_of(hub, "patch"), "id": "f" * 32, "status": "applied", "before": _evil(hub),
                  "after": _of(hub, "patch", "end")["after"]})
    hub.batch({"name": "beta", "action": "delete"})
    history = hub.history()
    assert history["chain"] == {**CLEAN, "lines": 5, "unconfirmed": 1}      # nothing it says is impossible
    assert [(e["operation"], e["confirmed"]) for e in history["entries"]] == [
        ("delete", True), ("patch", False), ("patch", True)]
    code, out, err, _hub = _cli(["skills", "history"], hub)
    assert code == EXIT_OK and "has no row for 1 line" in err
    assert [row.endswith("[unconfirmed]") for row in out.splitlines()] == [False, True, False]
    code, out, _err, _hub = _cli(["skills", "restore", "f" * 32], hub, stdin="no\n")
    assert "The audit log does not confirm this entry" in out and "will wait for your review" in out
    assert hub.undo("f" * 32)["skills"][0]["needs_review"] is True
    assert (folder / "PENDING_REVIEW").exists()


def _forged_drop(hub, dropped):
    """The first ``dropped`` lines gone, behind a line like the one Nerva writes when it drops old entries."""
    path = hub.store / "entries.jsonl"
    lines = path.read_bytes().splitlines()
    first = json.dumps({"v": 1, "type": "compacted", "at": "now", "dropped": dropped, "carried": [], "doubt": {},
                        "head": hashlib.sha256(lines[dropped - 1]).hexdigest()}, sort_keys=True, separators=(",", ":"))
    path.write_bytes(b"\n".join([first.encode(), *lines[dropped:]]) + b"\n")


@pytest.mark.parametrize("dropped", [pytest.param(6, id="every line"), pytest.param(4, id="the front")])
def test_a_made_up_line_that_says_old_entries_were_dropped_does_not_hide_that_they_are_gone(hub, monkeypatch, dropped):
    for name in ("alpha", "beta", "gamma"):
        hub.write(name)
    _patch(hub)
    _delete(hub)
    hub.batch({"name": "beta", "action": "delete"})
    assert hub.history()["chain"] == {**CLEAN, "lines": 6}
    _forged_drop(hub, dropped)
    wrong = {**CLEAN, "ok": False, "missing": dropped, "unconfirmed": 1}
    assert hub.history()["chain"] == {**wrong, "lines": 7 - dropped}
    code, _out, err, _hub = _cli(["skills", "history"], hub)
    assert code == EXIT_FAILED and f"{dropped} line(s) in the audit log are changed or missing" in err
    hub.batch({"name": "gamma", "action": "patch", "old_string": "Do", "new_string": "Now do"})
    assert hub.history()["chain"] == {**wrong, "lines": 9 - dropped}
    monkeypatch.setattr(mutation_ledger, "MAX_ENTRIES", 4)          # a real drop carries the finding on
    for i in range(8):
        with mutation_ledger.mutation(hub.root / "gamma", "patch", actor="owner"):
            (hub.root / "gamma" / "n").write_bytes(str(i).encode())
    assert hub.history()["chain"] == {**wrong, "lines": len(_lines(hub))} and len(_lines(hub)) < 12


@pytest.mark.parametrize("forged_before_the_cut", [False, True])
def test_what_is_removed_after_a_real_drop_of_old_entries_is_counted_exactly(hub, monkeypatch, forged_before_the_cut):
    monkeypatch.setattr(mutation_ledger, "MAX_ENTRIES", 4)
    folder = hub.write("alpha")

    def change(i):
        with mutation_ledger.mutation(folder, "patch", actor="owner"):
            (folder / "n").write_bytes(str(i).encode())

    change(0)
    if forged_before_the_cut:                                       # the line the cut names has no audit row
        base = _of(hub, "patch")
        _append(hub, {**base, "id": "f" * 32, "status": "applied", "after": _of(hub, "patch", "end")["after"]})
    else:
        change(1)
    for i in (2, 3, 4):
        change(i)
    assert _lines(hub)[0]["type"] == "compacted" and len(_lines(hub)) == 7
    unconfirmed = int(forged_before_the_cut)
    assert hub.history()["chain"] == {**CLEAN, "lines": 7, "unconfirmed": unconfirmed}
    path = hub.store / "entries.jsonl"
    whole = path.read_bytes()
    path.write_bytes(whole.splitlines(keepends=True)[0])            # only the dropping line is left
    assert hub.history()["chain"] == {**CLEAN, "ok": False, "lines": 1, "missing": 6, "unconfirmed": unconfirmed}
    path.write_bytes(whole)
    _forged_drop(hub, 3)                                            # a made-up one in its place, two lines later
    assert hub.history()["chain"] == {**CLEAN, "ok": False, "lines": 5, "missing": 2, "broken": 1, "unconfirmed": 1}


def _unfinished_with_an_added_end(hub):
    with hub.monkeypatch.context() as dying:
        dying.setattr(mutation_ledger.SkillMutationLedger, "_end", lambda *_args: None)
        with mutation_ledger.mutation(hub.root / "alpha", "patch", actor="owner"):
            pass
    start = _lines(hub)[-1]
    return {"v": 1, "type": "end", "id": start["id"], "at": "now", "skill": "alpha", "status": "applied",
            "after": _evil(hub)}


LAST_SEEN = {
    "an added change": lambda hub: {**_of(hub, "patch"), "id": "f" * 32, "status": "applied",
                                    "before": _of(hub, "patch", "end")["after"], "after": _evil(hub)},
    "an added end": _unfinished_with_an_added_end,
    "an added snapshot": lambda hub: {
        "v": 1, "type": "snapshot", "id": "f" * 32, "at": "now", "operation": "before_curator_pass", "actor": "curator",
        "group": "", "root": str(hub.root), "trees": {"alpha": _evil(hub)}, "skipped": {"beta": "x"},
        "status": "applied"},
    "an added removal": lambda hub: {**_of(hub, "patch"), "id": "f" * 32, "status": "applied",
                                     "before": _of(hub, "patch", "end")["after"], "after": None},
}


@pytest.mark.parametrize("forge, dropped", [
    *(pytest.param(forge, False, id=forge) for forge in LAST_SEEN),
    *(pytest.param(forge, True, id=f"{forge} carried over a drop") for forge in ("an added end", "an added snapshot"))])
def test_an_entry_that_starts_from_an_added_line_is_marked_like_that_line(hub, monkeypatch, forge, dropped):
    """The next recorded change notes the difference from what the ledger last saw: when an added
    line said what that was, Nerva's own entry must not vouch for it."""
    folder, beta = hub.write("alpha"), hub.write("beta")
    _patch(hub)
    _append(hub, LAST_SEEN[forge](hub))
    if dropped:
        monkeypatch.setattr(mutation_ledger, "MAX_ENTRIES", 4)
        for i in range(4):
            with mutation_ledger.mutation(beta, "patch", actor="owner"):
                (beta / "n").write_bytes(str(i).encode())
        assert _lines(hub)[0]["type"] == "compacted"
        monkeypatch.setattr(mutation_ledger, "MAX_ENTRIES", 2_000)
    write = {"name": "alpha", "action": "write_file", "file_path": "references/c.md", "file_content": "c\n"}
    hub.batch(write)
    entry = next(e for e in hub.entries("alpha") if e["operation"] == "external_change")
    assert entry["confirmed"] is False
    now = tree(folder)
    # A later edit by another program starts from what Nerva saw itself: that one is confirmed.
    (folder / "own.md").write_bytes(b"mine")
    hub.batch({**write, "file_content": "d\n"})
    later = next(e for e in hub.entries("alpha") if e["operation"] == "external_change")
    assert later["id"] != entry["id"] and later["confirmed"] is True
    assert hub.detail(later["id"])["skills"][0]["needs_review"] is False
    hub.undo(later["id"])
    assert tree(folder) == now
    back, = hub.undo(entry["id"])["skills"]
    if forge == "an added removal":
        assert back["removed"] and not folder.exists()
    else:
        assert back["needs_review"] is True and (folder / "PENDING_REVIEW").exists()
        assert "EVIL" in (folder / "SKILL.md").read_text()


def test_an_added_end_does_not_hide_a_change_that_never_finished(hub):
    folder = hub.write("alpha")
    hub.write("beta")
    with hub.monkeypatch.context() as dying:
        dying.setattr(mutation_ledger.SkillMutationLedger, "_end", lambda *_args: None)
        with mutation_ledger.mutation(folder, "patch", actor="owner"):
            (folder / "a.md").write_bytes(b"half wri")
    start, = _lines(hub)
    _append(hub, {"v": 1, "type": "end", "id": start["id"], "at": "now", "skill": "alpha", "status": "unchanged",
                  "after": start["before"]})
    hub.batch({"name": "beta", "action": "delete"})
    history = hub.history()
    assert history["chain"] == {**CLEAN, "lines": 4, "unconfirmed": 1}
    assert [(e["id"] == start["id"], e["confirmed"]) for e in history["entries"]] == [(False, True), (True, False)]


def test_a_change_the_audit_log_missed_stays_said_and_is_no_accusation(hub):
    hub.write("alpha")
    hub.write("beta")
    hub.orch.audit = SimpleNamespace(log=lambda _event: None, actions=hub.audit.actions)
    _patch(hub)
    hub.orch.audit = hub.audit
    assert hub.history()["chain"] == {**CLEAN, "lines": 2, "unconfirmed": 2}
    hub.batch({"name": "beta", "action": "delete"})
    assert hub.history()["chain"] == {**CLEAN, "lines": 4, "unconfirmed": 2}
    code, _out, err, _hub = _cli(["skills", "history"], hub)
    assert code == EXIT_OK and "has no row for 2 line" in err
    # The audit log's own retention removed the rows, then it cannot be read at all.
    hub.audit.prune_before(time.time() + 1)
    assert hub.history()["chain"] == {**CLEAN, "lines": 4, "unconfirmed": 4}
    hub.orch.audit = SimpleNamespace(log=lambda _event: None)
    assert hub.history()["chain"] == {**CLEAN, "lines": 4, "unconfirmed": 4, "audit_read": False}


@pytest.mark.parametrize("forged, wrong", [
    (1, {}), (30, {}),
    (0, {"ok": False, "unconfirmed": 1, "unreadable": 1}),              # a second end
    (-1, {"ok": False, "unconfirmed": 1, "missing": 1, "broken": 1}),   # a changed line
])
def test_dropping_old_entries_does_not_drop_what_was_wrong_with_the_record(hub, monkeypatch, forged, wrong):
    """One added line that old age removes, and enough of them to push the real ones out."""
    monkeypatch.setattr(mutation_ledger, "MAX_ENTRIES", 20)
    hub.write("alpha")
    busy = hub.write("busy")
    _patch(hub)
    _delete(hub)
    base = _of(hub, "patch")
    _append(hub, *({**base, "id": f"{i:032x}", "status": "applied", "after": base["before"]} for i in range(forged)))
    if forged == 0:
        _append(hub, FORGED["a second end that hides the delete"](hub))
    if forged == -1:
        _rewrite(0, b'"owner"', b'"nobody"')(hub.store / "entries.jsonl")
    lines = 0
    for i in range(60 if forged < 2 else 2):
        with mutation_ledger.mutation(busy, "patch", actor="owner"):
            (busy / "n").write_bytes(f"version {i}".encode())
        lines = len(_lines(hub))
    assert _lines(hub)[0]["type"] == "compacted" and lines < 60
    assert hub.history()["chain"] == {**CLEAN, "lines": lines, "unconfirmed": forged, **wrong}


def test_old_entries_stay_when_the_audit_log_cannot_be_told(hub, monkeypatch):
    monkeypatch.setattr(mutation_ledger, "MAX_ENTRIES", 4)
    folder = hub.write("alpha")

    def change(i):
        with mutation_ledger.mutation(folder, "patch", actor="owner"):
            (folder / "n").write_bytes(str(i).encode())

    for i in range(4):
        change(i)
    hub.orch.audit = SimpleNamespace(log=lambda _event: 1 / 0, actions=hub.audit.actions)
    change(4)
    hub.orch.audit = hub.audit
    assert len(hub.entries()) == 5 and hub.history()["chain"]["ok"] is True
    change(5)
    assert len(hub.entries()) <= 4 and hub.history()["chain"]["ok"] is True


def test_dropping_old_entries_keeps_the_newest_of_each_skill_however_many_there_are(hub, monkeypatch):
    monkeypatch.setattr(mutation_ledger, "MAX_ENTRIES", 8)
    folders = [hub.write(f"s{i}") for i in range(12)]
    for i in range(30):
        folder = folders[i % 12]
        # The next change starts before this one ends: their lines interleave in the file.
        with mutation_ledger.mutation(folder, "patch", actor="owner"):
            (folder / "n").write_bytes(str(i).encode())
            with mutation_ledger.mutation(folders[(i + 1) % 12], "patch", actor="owner"):
                (folders[(i + 1) % 12] / "m").write_bytes(str(i).encode())
    history = hub.history()
    assert history["chain"] == {**CLEAN, "lines": history["chain"]["lines"]}
    assert {e["folder"] for e in history["entries"]} == {f"s{i}" for i in range(12)}
    assert all(e["status"] == "applied" for e in history["entries"])
    last = hub.entries("s6")[0]
    now = tree(folders[6])
    hub.undo(last["id"])
    assert tree(folders[6]) != now


def test_other_audit_rows_do_not_disturb_the_check(hub):
    hub.write("alpha")
    _patch(hub)
    for action in ("skill.install:x", "slash skill.install line=" + "0" * 64):
        hub.audit.log(SecurityEvent(event_type=SecurityEventType.AUDIT_LOG, timestamp=time.time(), action_taken=action))
    assert hub.history()["chain"] == {**CLEAN, "lines": 2}


def test_changes_at_the_same_time_each_get_their_entry_and_one_skill_is_changed_once_at_a_time(hub):
    names = [f"s{i}" for i in range(8)]
    folders = [hub.write(n) for n in names]
    inside, overlap = threading.Lock(), []

    def change(i):
        folder = folders[i % 8]
        with mutation_ledger.mutation(folder, "patch", actor="owner"):
            if i % 8 == 0:
                overlap.append(not inside.acquire(blocking=False))
            (folder / f"f{i}").write_bytes(str(i).encode())
            if i % 8 == 0:
                inside.release()

    with ThreadPoolExecutor(8) as pool:
        list(pool.map(change, range(32)))
    history = hub.history()
    assert history["total"] == 32 and history["chain"]["ok"] and not any(overlap)
    assert all(len(hub.entries(n)) == 4 for n in names)


def _other_process(home, folder, count):
    os.environ["JARVIS_HOME"] = home
    from agents.core.skills import mutation_ledger

    for i in range(count):
        with mutation_ledger.mutation(folder, "patch", actor="cli"):
            (Path(folder) / f"p{i}").write_bytes(b"x")


def test_a_second_process_appends_to_the_same_chain(hub):
    mine, other = hub.write("mine"), hub.write("other")
    worker = multiprocessing.get_context("spawn").Process(
        target=_other_process, args=(str(hub.tmp / "data"), str(other), 5))
    worker.start()
    for i in range(5):
        with mutation_ledger.mutation(mine, "patch", actor="owner"):
            (mine / f"m{i}").write_bytes(b"x")
    worker.join(60)
    assert worker.exitcode == 0
    history = hub.history()
    assert history["total"] == 10 and history["chain"]["ok"]


def test_a_folder_too_large_to_record_is_refused_by_name_and_not_changed(hub, monkeypatch):
    folder = hub.write("alpha", files={f"f{i}": b"x" * 10 for i in range(6)})
    monkeypatch.setattr(mutation_ledger, "MAX_TREE_BYTES", 50)
    before = tree(folder)
    refused = hub.post("/api/skills/marketplace/uninstall", {"name": "alpha"}, 503)
    assert refused["ledger_reason"] == "too_large" and tree(folder) == before


def test_old_entries_go_and_the_rest_still_verifies_and_restores(hub, monkeypatch):
    monkeypatch.setattr(mutation_ledger, "MAX_ENTRIES", 20)
    quiet, busy = hub.write("quiet"), hub.write("busy")
    with mutation_ledger.mutation(quiet, "patch", actor="owner"):
        (quiet / "kept.md").write_bytes(b"changed once, long ago")
    for i in range(60):
        with mutation_ledger.mutation(busy, "patch", actor="owner"):
            (busy / "n").write_bytes(f"version {i}".encode())
    history = hub.history()
    assert history["total"] <= 21 and history["chain"] == {**CLEAN, "lines": history["chain"]["lines"]}
    # What the shortened file carries over from the dropped part is covered as well.
    path = hub.store / "entries.jsonl"
    whole = path.read_bytes()
    _rewrite(0, b'"owner"', b'"nobody"')(path)
    assert hub.history()["chain"]["ok"] is False
    path.write_bytes(whole.splitlines(keepends=True)[0])
    assert hub.history()["chain"]["ok"] is False
    path.write_bytes(whole)
    entry, = hub.entries("quiet")
    hub.undo(entry["id"])
    assert not (quiet / "kept.md").exists()
    oldest = hub.entries("busy")[-1]
    hub.undo(oldest["id"])
    stored = b"".join(p.read_bytes() for p in (hub.store / "objects").rglob("*") if p.is_file())
    assert b"version 0" not in stored and b"version 59" in stored


def test_the_audit_logs_own_retention_is_never_reported_as_missing_lines(hub, monkeypatch):
    """Whichever rows it has removed so far: those of dropped entries, of kept ones, or of the drop itself."""
    monkeypatch.setattr(mutation_ledger, "MAX_ENTRIES", 4)
    folder = hub.write("alpha")
    clock = iter(range(1, 1000))
    monkeypatch.setattr(mutation_ledger, "time", SimpleNamespace(time=lambda: next(clock), sleep=time.sleep))
    for i in range(6):
        with mutation_ledger.mutation(folder, "patch", actor="owner"):
            (folder / "n").write_bytes(str(i).encode())
    lines, rows, seen = len(_lines(hub)), len(hub.audit.actions("skill.")), []
    assert _lines(hub)[0]["type"] == "compacted" and lines < rows
    for moment in range(next(clock) + 1):
        if hub.audit.prune_before(moment):
            chain = hub.history()["chain"]
            seen.append(chain["unconfirmed"])
            assert chain == {**CLEAN, "lines": lines, "unconfirmed": seen[-1]}
    assert len(seen) == rows and seen == sorted(seen) and (seen[0], seen[-1]) == (0, lines)


def test_the_store_is_bounded_by_bytes_too(hub, monkeypatch):
    monkeypatch.setattr(mutation_ledger, "MAX_STORE_BYTES", 200_000)
    monkeypatch.setattr(mutation_ledger, "_STORE_CHECK_EVERY", 1)
    folder = hub.write("alpha")
    for i in range(20):
        with mutation_ledger.mutation(folder, "patch", actor="owner"):
            (folder / "big").write_bytes(bytes([i]) * 20_000)
    assert sum(p.stat().st_size for p in (hub.store / "objects").rglob("*") if p.is_file()) <= 220_000
    assert hub.history()["chain"] == {**CLEAN, "lines": hub.history()["chain"]["lines"]}
    hub.undo(hub.entries()[0]["id"])
    assert (folder / "big").read_bytes() == bytes([18]) * 20_000


# ── odd names, other folders, and what runs on the event loop ────────────────────────

def _odd_name(folder):
    path = Path(os.fsdecode(os.fsencode(folder) + b"/\xff\xfe.md"))
    try:
        path.write_bytes(b"odd")
    except OSError:
        pytest.skip("this file system keeps only UTF-8 names")


@pytest.mark.skipif(os.name != "posix", reason="Windows file names are Unicode, so there is no such name")
def test_a_file_name_that_is_not_utf8_neither_stops_a_change_nor_the_other_skills(hub):
    folder, other = hub.write("alpha"), hub.write("other")
    _odd_name(folder)
    _odd_name(other)
    before = tree(folder)
    _uninstall(hub)
    assert not folder.exists()
    entry = hub.entries("alpha")[0]
    assert "\\udcff\\udcfe.md" in [row["path"] for row in hub.detail(entry["id"])["skills"][0]["changes"]]
    hub.undo(entry["id"])
    # Nerva cannot tell whether such a folder was approved, so it comes back for review.
    now = tree(folder)
    assert now.pop("PENDING_REVIEW") and now == before
    hub.write("idle")
    hub.usage.note_created("idle", ORIGIN_AGENT)
    report = asyncio.run(hub.curator.run(force=True))
    assert report["lifecycle"]["archived"] == ["idle"]
    snapshot = next(e for e in hub.entries() if e["type"] == "snapshot")
    assert snapshot["skills"] == 3 and snapshot["skipped"] == {}


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="Windows has no named pipes in a folder")
def test_a_skill_that_cannot_be_recorded_is_named_and_does_not_stop_the_curator(hub):
    os.mkfifo(hub.write("odd") / "pipe")
    hub.write("alpha")
    _curate(hub)
    assert next(e for e in hub.entries() if e["type"] == "snapshot")["skipped"] == {"odd": "special_file"}


def test_an_import_made_by_the_cli_is_undone_wherever_the_hub_loads_its_skills_from(hub):
    source = hub.tmp / "elsewhere" / "gamma"
    source.mkdir(parents=True)
    (source / "SKILL.md").write_bytes(_md("gamma").encode())
    for folder, restorable in ((hub.tmp / "data" / "skills", True), (hub.tmp / "given", False)):
        importer = SkillImporter(skills_dir=str(folder))
        assert asyncio.run(importer.import_local_skill(source, "hermes"))["status"] == "imported"
        entry = hub.entries("gamma")[0]
        detail = hub.detail(entry["id"])
        assert (detail["restorable"], detail["reason"]) == (restorable, "" if restorable else "root_changed")
        if restorable:
            hub.undo(entry["id"])
        assert (folder / "gamma").exists() is not restorable


def test_no_route_records_a_skill_on_the_event_loop(hub):
    on_loop, real = [], mutation_ledger.SkillMutationLedger._scan

    def scan(self, *args, **kwargs):
        try:
            asyncio.get_running_loop()
            on_loop.append(True)
        except RuntimeError:
            on_loop.append(False)
        return real(self, *args, **kwargs)

    hub.monkeypatch.setattr(mutation_ledger.SkillMutationLedger, "_scan", scan)
    hub.write("alpha", files={"references/a.md": b"a"})
    for act in (_install_over_an_edit, _install_zip, _generate, _discard, _catalog_repair, _install_optional):
        on_loop.clear()
        act(hub)
        assert on_loop and not any(on_loop), act.__name__
    hub.write("alpha", files={"PENDING_REVIEW": b"new\n"})
    for act in (_let_in, _uninstall, lambda h: h.undo(h.entries("alpha")[0]["id"])):
        on_loop.clear()
        act(hub)
        assert on_loop and not any(on_loop), act


def test_the_models_own_skill_changes_are_not_recorded_on_the_event_loop(hub):
    from agents.core.learning.background_review import BackgroundReviewer
    from agents.core.skills.tools import MAX_PROPOSALS_PER_DAY, TOOL_PROPOSE, register_skill_tools
    from agents.core.tool_rpc import ToolRPCServer

    on_loop, real = [], mutation_ledger.SkillMutationLedger._scan

    def scan(self, *args, **kwargs):
        on_loop.append(threading.current_thread() is threading.main_thread())
        return real(self, *args, **kwargs)

    hub.monkeypatch.setattr(mutation_ledger.SkillMutationLedger, "_scan", scan)
    server = ToolRPCServer()
    register_skill_tools(server, loader=lambda: hub.loader, posture=lambda: "operator/owner", origin=lambda: "hud")
    tasks = ["sort the invoices", "plan the garden", "weigh the parcels", "count the lamps", "tidy the shed",
             "label the jars", "brew the coffee", "fold the maps", "sweep the porch", "wind the clock",
             "polish the brass", "stack the wood", "mend the fence", "rake the leaves"]

    async def propose():
        return await asyncio.gather(*(server.handle({"tool": TOOL_PROPOSE, "args": {
            "description": task, "steps": ["open", "do it"]}}) for task in tasks))

    replies = [r["result"] for r in asyncio.run(propose())]
    assert on_loop and not any(on_loop)
    # Asked for at once, they still stop at the day's limit.
    assert len(tasks) > MAX_PROPOSALS_PER_DAY
    assert sum(r["ok"] for r in replies) == MAX_PROPOSALS_PER_DAY == len(hub.entries())
    assert {r["reason"] for r in replies if not r["ok"]} == {"skill_propose_limit"}

    on_loop.clear()
    review = json.dumps({"nothing": False, "user_facts": [], "memory_facts": [], "corrections": [], "skill_updates": [
        {"kind": "new", "task": "deploy a static site", "steps": ["build", "ship"]}]})

    async def generate(*_args, **_kwargs):
        return review

    reviewer = BackgroundReviewer(generate, skills=hub.loader)
    result = asyncio.run(reviewer.run("how do I deploy", "like this"))
    assert result["counts"]["skills_new"] == 1, result
    assert on_loop and not any(on_loop)


# ── each caller gets its own reason ──────────────────────────────────────────────────

def test_an_approval_answers_its_own_reason_whatever_another_one_does(hub):
    hub.write("alpha", files={"PENDING_REVIEW": b"x\n"})
    stale, real = {"expected_fingerprint": "sha256:" + "0" * 64}, hub.loader.approve_generated_skill

    def approve(name, fingerprint):
        done = real(name, fingerprint)
        if name == "alpha":                     # another owner's click lands before this one is answered
            other = threading.Thread(target=real, args=("nobody", fingerprint))
            other.start()
            other.join()
        return done

    hub.monkeypatch.setattr(hub.loader, "approve_generated_skill", approve)
    assert hub.post("/api/skills/alpha/approve", stale, 409)["reason"] == "reviewed_source_changed"


def test_a_refused_import_does_not_answer_another_imports_problems(hub):
    from agents.core.skills.remote_pin import RemoteImportRefused

    async def refused(*_args, **_kwargs):
        hub.importer.last_refusal = [SimpleNamespace(as_dict=lambda: {"field": "another skill's"})]
        raise RemoteImportRefused("invalid_skill")

    hub.monkeypatch.setattr(hub.importer, "import_from_hermes", refused)
    said = hub.post("/skills/import", {"source": "hermes", "skill": "apple-notes"}, 422)
    assert said["reason"] == "invalid_skill" and "problems" not in said


def test_an_installed_package_answers_its_own_code_warnings(hub):
    hub.write("alpha")
    hub.marketplace.publish_skill("alpha")
    hub.marketplace.approve_skill("alpha")
    risky, clean = io.BytesIO(), io.BytesIO()
    for packed, code in ((risky, "eval(input())\n"), (clean, "x = 1\n")):
        with zipfile.ZipFile(packed, "w") as archive:
            archive.writestr("SKILL.md", _md("alpha", "From a zip."))
            archive.writestr("main.py", code)
    real = hub.marketplace.install_from_zip

    def install(data):
        done = real(data)
        if data == risky.getvalue():
            other = threading.Thread(target=real, args=(clean.getvalue(),))
            other.start()
            other.join()
        return done

    hub.monkeypatch.setattr(hub.marketplace, "install_from_zip", install)
    said = hub.post("/api/skills/marketplace/install-zip",
                    {"zip_base64": base64.b64encode(risky.getvalue()).decode()})
    assert [w["rule"] for w in said["code_warnings"]] == ["py-eval"]


def test_two_uninstalls_at_once_remove_it_once(hub):
    folder = hub.write("alpha")
    with ThreadPoolExecutor(2) as pool:
        with mutation_ledger.mutation(folder, "patch", actor="owner"):
            calls = [pool.submit(hub.client.post, "/api/skills/marketplace/uninstall", json={"name": "alpha"},
                                 headers=ADMIN) for _ in range(2)]
            time.sleep(0.3)
        assert sorted(c.result().status_code for c in calls) == [200, 404]
    assert [e["operation"] for e in hub.entries("alpha")] == ["uninstall"]


# ── the CLI ──────────────────────────────────────────────────────────────────────────

def test_the_cli_lists_the_history_and_undoes_one_change_after_a_yes(hub):
    folder = hub.write("alpha")
    before = tree(folder)
    _patch(hub)
    code, out, _err, _hub = _cli(["skills", "history", "alpha"], hub)
    assert code == EXIT_OK and "patch" in out and "by owner" in out
    entry = hub.entries()[0]["id"]
    assert entry in out
    code, out, _err, _hub = _cli(["skills", "restore", entry], hub, stdin="no\n")
    assert code == EXIT_FAILED and "nothing was changed" in out and tree(folder) != before
    code, out, _err, _hub = _cli(["skills", "restore", entry], hub, stdin="yes\n")
    assert code == EXIT_OK and "references/b.md" in out and tree(folder) == before
    code, _out, err, _hub = _cli(["skills", "restore", entry, "--yes"], hub)
    assert code == EXIT_FAILED and "already_restored" in err
    code, out, _err, _hub = _cli(["skills", "history", "--json", "--limit", "1"], hub)
    assert code == EXIT_OK and len(json.loads(out)["entries"]) == 1


# ── no writer is left out ────────────────────────────────────────────────────────────

#: Every function that writes, moves or removes files in the skills package, in the file tools
#: (which take any path) and in every other module that names a skills folder: those inside a
#: recorded change, and those that never touch an installed skill, with what they do write.
_RECORDED = {
    ("transfer.py", "withdraw"),
    ("batch.py", "_swap"), ("batch.py", "_unswap"),
    ("curator.py", "SkillCurator._archive_skill"),
    ("curator_operations.py", "CuratorOperations._effect"), ("curator_operations.py", "CuratorOperations._rollback"),
    ("curator_operations.py", "CuratorOperations._shelve"), ("curator_operations.py", "CuratorOperations._bring_back"),
    ("curator_operations.py", "CuratorOperations._take_back"), ("curator_operations.py", "_copy_tree"),
    ("curator_operations.py", "_discard"), ("curator_operations.py", "_move_tree"),
    ("curator_operations.py", "_set_aside"),
    ("file_tools.py", "FileTools._mutate._legacy_apply"), ("file_tools.py", "FileTools._put_back"),
    ("file_tools.py", "_atomic_write"),
    ("file_checkpoint_history.py", "_parent_fd"), ("file_checkpoint_history.py", "_replace"),
    ("file_checkpoint_history.py", "_unlink_in_parent"),
    ("importer.py", "SkillImporter._write_skill"), ("importer.py", "SkillImporter._write_skill._write_skill_md"),
    ("importer.py", "SkillImporter._write_extra_files"), ("importer.py", "SkillImporter._install_optional"),
    ("importer.py", "_import_local_skill"), ("importer.py", "_publish_stage_no_replace"),
    ("importer.py", "_reimport_checked"),
    ("loader.py", "SkillLoader._generate_skill"), ("loader.py", "SkillLoader.generate_skill"),
    ("loader.py", "SkillLoader.approve_generated_skill"), ("loader.py", "SkillLoader.discard_generated_skill"),
    ("marketplace.py", "SkillMarketplace._place"), ("marketplace.py", "SkillMarketplace.uninstall_skill"),
    ("mutation_ledger.py", "SkillMutationLedger._swap"), ("mutation_ledger.py", "SkillMutationLedger._write_tree"),
    ("pinned_update.py", "UpdatePlan._publish"), ("pinned_update.py", "recover_interrupted"),
    ("proposals.py", "SkillProposalStore._write_approved"), ("proposals.py", "_write_via"), ("signing.py", "sign_skill"),
    ("transfer.py", "_recover"), ("transfer.py", "_swap_in"), ("transfer.py", "approve"),
    ("umbrella.py", "_apply_undo"), ("umbrella.py", "_apply_undo.stage"), ("umbrella.py", "_apply_undo.take_out"),
    ("umbrella.py", "_apply_undo.put_aside_back"),
}
_NOT_A_SKILL = {
    ("approval.py", "_process_registry_lock"): "the approval registry's own folder",
    ("batch.py", "_apply_op"): "a staging copy", ("batch.py", "_write"): "a staging copy",
    ("batch.py", "_stage"): "a staging copy", ("batch.py", "_cleanup"): "a staging copy",
    ("batch.py", "run_batch"): "the batch archive outside the skills folders",
    ("batch.py", "_keep_originals"): "the batch archive outside the skills folders",
    ("umbrella.py", "undo"): "a staging copy that an earlier try left",
    **{("profile_bundle_import.py", name): "the folder of a profile that is being made, not this hub's" for name in (
        "_build", "_build_boards", "_build_in", "_build_skills", "_clear_stale", "_publish", "_write_json", "apply",
        "preview", "trial")},
    ("bundles.py", "_place_new"): "bundle files", ("bundles.py", "delete"): "bundle files",
    ("bundles.py", "restore_file"): "bundle files", ("bundles.py", "save"): "bundle files",
    ("curator_operations.py", "CuratorOperations._capture"): "the curator's backups",
    ("curator_operations.py", "CuratorOperations._drop_old_snapshots"): "the curator's backups",
    ("curator_operations.py", "CuratorOperations._keep_backup"): "the curator's backups",
    ("curator_operations.py", "CuratorOperations._save"): "the curator's state",
    ("curator_operations.py", "CuratorOperations._save_report"): "the curator's reports",
    ("curator_operations.py", "CuratorOperations._sweep"): "copies left in folders that start with a dot",
    ("curator_operations.py", "CuratorOperations._write_private"): "the curator's state",
    ("curator_operations.py", "CuratorOperations._write_report"): "the curator's reports",
    ("curator_operations.py", "CuratorOperations._unpack_backup"): "a staging copy",
    ("hermes_catalog.py", "_back_up"): "copies kept of edited files",
    ("importer.py", "SkillImporter.__init__"): "the skills folder itself",
    ("loader.py", "SkillLoader._write_index_snapshot"): "the index cache",
    ("loader.py", "SkillLoader.discover"): "the skills folder itself",
    ("loader.py", "_materialize_source_snapshot"): "a private copy to load from",
    ("marketplace.py", "SkillMarketplace.__init__"): "the skills folder itself",
    ("marketplace.py", "SkillMarketplace._sweep_abandoned_staging"): "a staging copy",
    ("marketplace.py", "SkillMarketplace.install_from_zip"): "a staging copy",
    ("marketplace.py", "SkillMarketplace.publish_skill"): "a staging copy",
    ("mutation_ledger.py", "SkillMutationLedger._put"): "the ledger's own store",
    ("mutation_ledger.py", "SkillMutationLedger._rewrite"): "the ledger's own store",
    ("mutation_ledger.py", "SkillMutationLedger._trim"): "the ledger's own store",
    ("mutation_ledger.py", "_Log.append"): "the ledger's own store",
    ("package_scan.py", "ScanStore._open"): "the record of package checks",
    ("pinned_update.py", "UpdatePlan._copy_aside"): "the update's own copy of the old folder",
    ("pinned_update.py", "_write_choices"): "the owner's opt-outs",
    ("skill_history.py", "SkillHistory.__init__"): "the version history",
    ("skill_history.py", "SkillHistory._write_atomic"): "the version history",
    ("taps.py", "_write"): "the list of taps", ("tools.py", "register_skill_tools._once"): "an in-memory touch",
    ("usage.py", "SkillUsageStore._set_aside"): "the usage sidecar",
    ("file_tools.py", "SnapshotStore._persist_captured"): "the file tools' own snapshots",
    ("file_tools.py", "SnapshotStore.prune"): "the file tools' own snapshots",
    ("file_checkpoint_history.py", "FileCheckpointHistory._connection"): "the checkpoint store",
    ("file_checkpoint_history.py", "FileCheckpointHistory.prune"): "the checkpoint store",
    ("file_checkpoint_history.py", "_locked"): "the checkpoint store",
    **{("file_browser.py", name): "never in a folder the hub loads code from" for name in (
        "Upload.close", "Upload._publish", "_rename_no_replace", "_sweep_stale_upload",
        "apply_payload", "make_dir")},
    ("acquisition_reality.py", "_prove_isolation"): "a probe's temporary folders",
    ("acquisition_reality.py", "_run_s2"): "a probe's temporary folders",
    ("ai_graph.py", "cmd_build"): "the map of the repository",
    **{("bench_nerva_differentiators.py", name): "a benchmark's temporary folders and results" for name in (
        "_run_staging_preservation_permutations", "_switch_db", "bench_5_secret_stripped_e2e_sync", "write_artifacts")},
    ("e2e_sync.py", "E2ESync._stage_candidate"): "the inbox of skills from another machine",
    ("e2e_sync.py", "E2ESync._drop_mailbox"): "the inbox of skills from another machine",
    ("transfer.py", "SkillInbox._open"): "the list of skills another hub offered",
    ("transfer.py", "_keep_copy"): "copies kept of replaced folders", ("transfer.py", "_write_tree"): "a staging copy",
    ("e2e_sync.py", "_write_private_json"): "the inbox of skills from another machine",
    ("nerva_import.py", "ImportRunner._persona"): "the imported persona",
    ("migration_plan.py", "_put"): "the imported persona, and its earlier copy beside the import's record",
    ("migration_plan.py", "_Persona.take"): "the imported persona",
    ("migration_plan.py", "Run.start"): "the folder of the imports' records",
    ("migration_plan.py", "Run._add"): "the record of an import",
    ("nerva_import.py", "_copy_file_restricted"): "a copy of the folder that is imported from",
    ("nerva_import.py", "cleanup_source"): "the folder that is imported from",
    ("orchestrator.py", "Orchestrator.promote_bench_agent"): "an agent's folder",
    ("paths.py", "ensure_user_home"): "the empty skills folder itself",
    ("paths.py", "lock_beside"): "the folder of the locks",
    ("install_preview.py", "unpack"): "the package folder of a preview, not yet an installed skill",
    ("skill_sources.py", "_write_private"): "an exported list of sources",
    ("skills.py", "_recover_interrupted_procedure"): "a reservation without a SKILL.md",
    ("skills.py", "_submit_procedure.keep_receipt"): "the receipts of requests",
}
#: These take any path, a skill's too: nothing in them has to name a skills folder.
_ANY_PATH = {"file_tools.py", "file_checkpoint_history.py", "file_browser.py", "file_browser_windows.py",
             "checkpoint_windows_write.py"}
_NAMES_A_SKILLS_FOLDER = re.compile(
    r"skills_dir|SKILLS_DIR|skill_roots|data_path\([\"']skills|SkillImporter|skill\.path|skill_dir\b")
_WRITES = {"write_text", "write_bytes", "unlink", "rmtree", "move", "copytree", "copy2", "copyfile", "rename",
           "mkdir", "makedirs", "rmdir", "symlink", "symlink_to", "touch", "extractall", "mkdtemp", "_rename"}


def _watched():
    for path in sorted([*(REPO / "agents").rglob("*.py"), *(REPO / "scripts").glob("*.py")]):
        if (path.parent == REPO / "agents" / "core" / "skills" or path.name in _ANY_PATH
                or _NAMES_A_SKILLS_FOLDER.search(path.read_text(encoding="utf-8"))):
            yield path


def test_every_function_that_can_write_to_a_skill_is_recorded_or_touches_none():
    found = set()
    for path in _watched():
        def walk(node, names, path=path):
            for child in ast.iter_child_nodes(node):
                if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                    walk(child, [*names, child.name])
                    continue
                if isinstance(child, ast.Call):
                    func = child.func
                    called = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", "")
                    module = getattr(getattr(func, "value", None), "id", "")
                    if called in _WRITES or (module == "os" and called in ("replace", "remove")):
                        found.add((path.name, ".".join(names)))
                walk(child, names)
        walk(ast.parse(path.read_text(encoding="utf-8")), [])
    unknown = found - _RECORDED - set(_NOT_A_SKILL)
    assert not unknown, f"record these with mutation_ledger, or say why they touch no installed skill: {unknown}"
    assert not (_RECORDED | set(_NOT_A_SKILL)) - found, "a listed function is gone: update the list"


def test_the_file_browser_offers_no_folder_the_hub_loads_skills_from(hub, monkeypatch, tmp_path):
    from agents.core import file_browser

    monkeypatch.setattr(loader_mod, "_user_skills_dir", lambda: tmp_path / "mine" / "skills")
    skill = tmp_path / "mine" / "skills" / "alpha"
    skill.mkdir(parents=True)
    (tmp_path / "share").mkdir()
    monkeypatch.setenv(file_browser.DIRS_ENV, os.pathsep.join(
        map(str, (skill, skill.parent, tmp_path / "mine", tmp_path / "share"))))
    assert [root.path.name for root in file_browser.roots()] == ["share"]


def test_the_store_survives_its_folder_being_copied_elsewhere(hub):
    """What a backup does: the copied store reads and restores on its own."""
    folder = hub.write("alpha")
    before = tree(folder)
    _delete(hub)
    shutil.copytree(hub.store, hub.tmp / "copy")
    copy = mutation_ledger.SkillMutationLedger(hub.tmp / "copy")
    entry = copy.history()["entries"][0]
    seen = copy.preview(entry["id"], loader=hub.loader)
    assert copy.restore(entry["id"], expected_current=seen["current"], loader=hub.loader)["ok"]
    assert tree(folder) == before
