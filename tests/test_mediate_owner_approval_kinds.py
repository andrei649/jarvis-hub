"""Under ``enforce`` the owner can still ask for what cannot be undone.

Deleting or renaming a file, restoring a backup, defining a hook, installing an extension or
a language server, adding a skill source, changing retention, pinning update trust and rolling
an update back: each request goes in through its own HTTP route, waits as a signed card at
tier three, and changes something only after a person accepts it. Policy, kernel, queue and
executor are the hub's own; only the network, the installers and the clock are replaced.
"""

from __future__ import annotations

import json
import os
import sqlite3
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from agents.core import (
    backup,
    file_browser,
    file_browser_windows,
    hub_restart,
    hub_update,
    hub_update_apply,
    settings_db,
)
from agents.core.autonomy import irreversible
from agents.core.autonomy.mediation import MediationReceipt
from agents.core.autonomy.queue import TaskQueueError, TaskStatus
from agents.core.checkpoint import CheckpointManager
from agents.core.codeintel.lsp import manager as lsp_manager
from agents.core.hooks import runner as hook_runner
from agents.core.hooks import store as hook_store
from agents.core.kernel import Verdict
from agents.core.kernel.registry import Mediation, classify
from agents.core.skills import taps
from tests.support.host_read import bare_host, host_was_read_in_a_container  # noqa: F401 — autouse fixture
from tests.support.trusted_python import NO_TRUSTED_PYTHON, trusted_dir, trusted_python
from tests.test_h566_h571_extension_install import DESCRIPTOR, SOURCE, TEST, hub  # noqa: F401 — fixture
from tests.test_research_task_mediation import _Rig, _worker, make_queue  # noqa: F401 — fixture

ADMIN = {"X-Admin-Token": "adm-owner-kinds"}
COMMIT = "c" * 40

#: What the owner may ask for besides ``hub.update``, ``hub.restart``, ``memory.forget``,
#: ``report.export``, ``settings.voice_command``, ``skills.publish``, ``git.action`` and ``ui_plugins.install``, which have
#: their own test files.
OWNER_KINDS = (
    "backup.restore", "extensions.install", "extensions.source_add", "files.delete", "files.move", "files.rename", "files.trash",
    "hooks.define", "hub.update_channel", "hub.update_rollback", "hub.update_trust", "lsp.install", "session.purge", "settings.retention",
    "skills.publish_target", "skills.tap_add", "system.uninstall",
)


@pytest.fixture
def owner(make_queue, monkeypatch, tmp_path):  # noqa: F811
    """The hub's HTTP app over an ``enforce`` queue, with one approved folder to browse."""
    from fastapi.testclient import TestClient

    from agents import web

    home, share = tmp_path / "home", tmp_path / "share"
    home.mkdir(exist_ok=True)
    share.mkdir()
    monkeypatch.setenv("JARVIS_ACTION_KERNEL", "1")
    monkeypatch.setenv("JARVIS_HOME", str(home))
    monkeypatch.setenv("JARVIS_FILE_BROWSER_DIRS", str(share))
    monkeypatch.setattr(settings_db, "DB_PATH", tmp_path / "settings.db")
    monkeypatch.setattr(settings_db, "_initialized", False)
    settings_db.init_db(force=True)
    monkeypatch.setattr(web, "ADMIN_TOKEN", ADMIN["X-Admin-Token"])
    monkeypatch.setattr(web.app, "dependency_overrides", {})
    rig = _Rig(*make_queue())
    checkpoints = CheckpointManager(str(tmp_path / "checkpoints.db"))
    checkpoints.initialize()
    rig.orch.checkpoints = checkpoints
    monkeypatch.setattr(web, "orch", rig.orch)
    rig.client = TestClient(web.app)
    rig.home, rig.share, rig.tmp, rig.patch = home, share, tmp_path, monkeypatch
    hub_restart.reset()
    yield rig
    hub_restart.reset()
    hub_update.reset_for_tests()    # an accepted uninstall stays the action under way
    lsp_manager.set_manager(None)
    checkpoints.close()


def _post(rig, path, body, status=202):
    answer = rig.client.post(path, headers=ADMIN, json=body)
    assert answer.status_code == status, answer.text
    return answer.json()


async def _accept(rig, task_id, decided_by="owner"):
    await rig.worker.apply_decision(task_id, "accept", decided_by=decided_by)
    await rig.worker.tick(limit=5)
    return rig.queue.get(task_id)


# ── one request per kind: (the card's id, what must be true before and after the accept) ──

def _ask_delete(rig):
    target = rig.share / "old.txt"
    target.write_text("old", encoding="utf-8")
    root = file_browser.roots()[0].id
    task = _post(rig, "/api/files/delete", {"root": root, "path": "old.txt"})["pending"]
    return task, lambda: not target.exists()


def _ask_rename(rig):
    (rig.share / "a.txt").write_text("a", encoding="utf-8")
    root = file_browser.roots()[0].id
    task = _post(rig, "/api/files/rename", {"root": root, "path": "a.txt", "new_name": "b.txt"})["pending"]
    return task, lambda: (rig.share / "b.txt").exists() and not (rig.share / "a.txt").exists()


def _ask_move(rig):
    """Onto a taken name: the card pins both files, so it is the largest of these payloads."""
    rig.patch.setenv("XDG_DATA_HOME", str(rig.tmp / "xdg"))
    (rig.share / "box").mkdir()
    (rig.share / "c.txt").write_text("new", encoding="utf-8")
    (rig.share / "box" / "c.txt").write_text("old", encoding="utf-8")
    root = file_browser.roots()[0].id
    task = _post(rig, "/api/files/move", {"root": root, "path": "c.txt", "to_root": root, "to_path": "box",
                                          "on_conflict": "replace"})["pending"]
    return task, lambda: (rig.share / "box" / "c.txt").read_bytes() == b"new" and not (rig.share / "c.txt").exists()


def _ask_trash(rig):
    rig.patch.setenv("XDG_DATA_HOME", str(rig.tmp / "xdg"))
    (rig.share / "d.txt").write_text("d", encoding="utf-8")
    task = _post(rig, "/api/files/trash", {"root": file_browser.roots()[0].id, "path": "d.txt"})["pending"]
    kept = rig.tmp / "xdg" / "Trash" / "files" / "d.txt"
    return task, lambda: not (rig.share / "d.txt").exists() and (kept.exists() or os.name == "nt")   # there: the Recycle Bin


def _ask_restore(rig):
    (rig.home / "state.json").write_text("{}", encoding="utf-8")
    name = Path(backup.create_backup()["archive"]).name
    task = _post(rig, "/api/admin/backup/restore", {"name": name})["pending"]
    return task, lambda: backup.staged_restore_view() is not None


def _hook_argv(rig):
    if trusted_python() is None:
        pytest.skip(NO_TRUSTED_PYTHON)
    script = trusted_dir(rig.tmp / "hook-scripts") / "hook.py"
    script.write_text("import sys; sys.stdin.read()\n", encoding="utf-8")
    script.chmod(0o644)
    rig.patch.setattr(hook_runner, "admin_credential_configured", lambda: True)
    return [trusted_python(), str(script)]


def _ask_hook(rig):
    asked = _post(rig, "/api/hooks", {"event": "tool.before", "argv": _hook_argv(rig)})
    return asked["task_id"], lambda: hook_store.all_hooks()[0]["status"] == "active"


def _ask_extension(rig):
    from agents.core.routers import plugins

    made = rig.extension_hub
    rig.orch.acquisition = made.acquisition
    rig.patch.setattr(plugins, "_extension_sandbox_runner", lambda: made.runner)
    asked = _post(rig, "/api/plugins/extensions/install",
                  {"manifest": DESCRIPTOR, "source": SOURCE, "test": TEST}, status=200)
    return asked["pending"], lambda: made.packages.get("boats") is not None


def _ask_language_server(rig):
    from agents.core.codeintel.lsp import install

    tools = rig.tmp / "tools"
    lsp_manager.set_manager(lsp_manager.LspManager(tools=tools, timeout=2.0, search_path=""))
    rig.patch.setattr(install, "toolchain", lambda kind: "/usr/bin/" + kind)

    async def fetched(argv, env, base):
        folder = tools / "go" / "bin"
        folder.mkdir(parents=True, exist_ok=True)
        for name in ("gopls", "gopls.exe"):
            (folder / name).write_text("#!/bin/sh\n", encoding="utf-8")
            (folder / name).chmod(0o755)
        return 0, "ok"

    rig.patch.setattr(install, "_run", fetched)
    asked = _post(rig, "/api/codeintel/lsp/install", {"server": "gopls"})
    return asked["task_id"], lambda: install.install_state(tools)["gopls"]["status"] == "installed"


def _ask_retention(rig):
    answer = rig.client.put("/api/admin/settings/retention", headers=ADMIN,
                            json={"values": {"enabled": True, "audit_ttl_days": 30}})
    assert answer.status_code == 202, answer.text
    return answer.json()["pending"], lambda: settings_db.get_value("retention", "audit_ttl_days") == 30


def _ask_erase_chats(rig):
    from agents.core import session_archive

    folder = session_archive.default_backup_dir()
    record = {"session_id": "s", "session": {"id": "s", "instance_id": "i", "metadata": '{"title": "Trip"}'}}
    name = session_archive.backup_name("s", "20261201T000000000000Z", session_archive.conversation_key(record))
    copy = session_archive._write_backup(record, folder / name)
    task = _post(rig, f"/sessions/deleted/{session_archive.set_id(name)}/purge", {})["pending"]
    return int(task), lambda: not copy.exists()


def _ask_skill_source(rig):
    asked = _post(rig, "/api/skills/taps", {"repo": "example-org/skills", "commit": COMMIT})
    return asked["task_id"], lambda: any(
        row.get("repo") == "example-org/skills" and row.get("status") == "active"
        for row in taps.listing()["taps"])


def _ask_publish_target(rig):
    from agents.core.skills import publish_targets
    from agents.core.skills.marketplace import SkillMarketplace

    rig.orch.marketplace = SkillMarketplace(skills_dir=rig.tmp / "skills", db_path=rig.tmp / "market.db")
    asked = _post(rig, "/api/skills/publishing/targets", {"repo": "example-org/skills"})
    return asked["task_id"], lambda: [row["status"] for row in publish_targets.targets(rig.orch)] == ["active"]


def _ask_trust(rig):
    asked = _post(rig, "/api/admin/ops/update/trust", {"mode": "pinned", "commit": COMMIT})
    return asked["task_id"], lambda: hub_update_apply.trust_status().get("commit") == COMMIT


def _ask_channel(rig):
    from agents.core import hub_update

    rig.patch.setattr(hub_update, "_install_kind", lambda: "git")
    rig.patch.setattr(hub_update_apply, "tracked", lambda: {"source": "checkout", "label": "origin/main"})
    rig.patch.setattr(hub_update_apply, "_git", lambda *a, **_k: (0, "origin", ""))
    rig.patch.setattr(hub_update_apply, "_rev", lambda _ref: COMMIT)
    asked = _post(rig, "/api/admin/ops/update/channel", {"branch": "beta"})
    return asked["task_id"], lambda: (hub_update_apply.channel() or {}).get("branch") == "beta"


def _ask_rollback(rig):
    moved = []
    hub_restart.install(lambda: None)          # only a hub that can restart itself takes the card
    rig.patch.setattr(hub_update_apply, "rollback_plan", lambda _data=None: {
        "can_rollback": True, "refused": [], "receipt": "r1", "from": COMMIT, "to": "d" * 40,
        "backup": "before.tar.gz", "restore_data": True, "dependencies_changed": True,
        "from_version": "1.1.0", "to_version": "1.0.0"})
    rig.patch.setattr(hub_update_apply, "_rollback_command",
                      lambda payload, *_a, **_k: moved.append(payload["to"]) or {"id": "r2", "result": None})
    asked = _post(rig, "/api/admin/ops/update/rollback", {})
    return asked["task_id"], lambda: moved == ["d" * 40]


def _ask_uninstall(rig):
    from agents.core import paths, uninstall_app

    checkout = rig.tmp / "nerva"
    (checkout / ".venv").mkdir(parents=True)
    rig.patch.setattr(paths, "app_root", lambda: checkout)
    bare_host(rig.patch)
    rig.patch.setattr(uninstall_app, "STOP_DELAY_S", 0.0)
    rig.patch.setattr(uninstall_app, "_stop_hub", lambda *asked: stopped.append(asked[0]["mode"]))
    stopped = []
    hub_restart.install(lambda: None)
    shown = rig.client.get("/api/admin/ops/uninstall", headers=ADMIN).json()["modes"]["software"]
    asked = _post(rig, "/api/admin/ops/uninstall",
                  {"mode": "software", "typed": shown["phrase"], "list_id": shown["list_id"]})
    return asked["task_id"], lambda: stopped == ["software"]


def _ask_extension_source(rig):
    from agents.core.extensions import catalog
    from agents.core.routers import extension_packages
    from tests.support.git_server import GitServer

    server = GitServer(rig.tmp / "server")
    server.commit("acme/sea", {"extension.json": json.dumps(DESCRIPTOR), "main.py": SOURCE, "test_extension.py": TEST})
    rig.patch.setattr(extension_packages, "_git_transport", server.seam)
    asked = _post(rig, "/api/plugins/extension-sources", {"url": server.url("acme/sea")})
    return asked["pending"], lambda: [row["id"] for row in catalog.search()] == ["boats"]


ASK = {
    "backup.restore": _ask_restore, "extensions.install": _ask_extension, "extensions.source_add": _ask_extension_source, "files.delete": _ask_delete,
    "files.move": _ask_move, "files.rename": _ask_rename, "files.trash": _ask_trash, "hooks.define": _ask_hook, "hub.update_rollback": _ask_rollback,
    "hub.update_channel": _ask_channel, "hub.update_trust": _ask_trust, "lsp.install": _ask_language_server,
    "session.purge": _ask_erase_chats, "settings.retention": _ask_retention, "skills.tap_add": _ask_skill_source,
    "skills.publish_target": _ask_publish_target, "system.uninstall": _ask_uninstall,
}


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", OWNER_KINDS)
async def test_the_owners_request_waits_as_a_signed_card_and_applies_only_on_an_accept(
    owner, request, kind
):
    if kind == "extensions.install":
        owner.extension_hub = request.getfixturevalue("hub")
        owner.patch.setenv("JARVIS_HOME", str(owner.home))
    task_id, applied = ASK[kind](owner)
    task = owner.queue.get(task_id)
    assert (task.kind, task.status, task.risk_tier) == (kind, TaskStatus.BLOCKED.value, 3)
    assert task.payload["preview"] and task.payload["reversible"] is False
    receipt = MediationReceipt.from_dict(task.mediation_receipt)
    assert (receipt.kind, receipt.effective_tier) == (kind, 3)
    assert [row.id for row in irreversible.pending(owner.orch, kind)] == [task_id]
    assert owner.queue.verified_mediation_stats()["authorized_enqueue"] == 1

    await owner.worker.tick(limit=5)          # waiting is waiting: nothing ran
    assert owner.queue.get(task_id).status == TaskStatus.BLOCKED.value and not applied()

    done = await _accept(owner, task_id)
    assert done.status == TaskStatus.DONE.value, done.result
    assert applied()
    stats = owner.queue.verified_mediation_stats()
    assert stats["valid"] and stats["governed"] == 1


# ── the tier-three human decision ─────────────────────────────────────────────────────────

@pytest.mark.parametrize("kind", sorted(set(irreversible.kinds()) - {"hub.restart"}))
def test_a_kernel_grant_and_a_willing_policy_still_leave_the_card_waiting(
    make_queue, monkeypatch, kind  # noqa: F811
):
    """``hub.restart`` is left out: it needs the owner's original message (test_h084_*)."""
    monkeypatch.setenv("JARVIS_ACTION_KERNEL", "1")
    queue, signer = make_queue()
    worker, asked = _worker(queue, signer, Verdict.GRANT, outcome="act")
    answer = irreversible.enqueue(SimpleNamespace(autonomy=worker), kind, title="Card",
                                  payload={"operation": kind}, preview={"action": "Card"})
    task = queue.get(answer["pending"])
    assert [action.kind for action in asked] == [kind]
    assert (task.status, task.risk_tier, task.autonomy_level) == ("blocked", 3, "ask")
    assert (task.mediation_receipt["verdict"], task.mediation_receipt["effective_tier"]) == ("grant", 3)


@pytest.mark.asyncio
@pytest.mark.parametrize("decided_by", ["policy", "kernel", "smart_approval", "aux_llm"])
async def test_a_machine_that_accepts_a_card_applies_nothing(owner, decided_by):
    task_id, applied = _ask_delete(owner)
    owner.queue.transition(task_id, TaskStatus.APPROVED, decided_by=decided_by, decision="accept")
    await owner.worker.tick(limit=5)
    assert not applied()


@pytest.mark.parametrize("kind", OWNER_KINDS)
def test_a_denied_request_and_a_lookalike_kind_store_nothing(make_queue, monkeypatch, kind):  # noqa: F811
    monkeypatch.setenv("JARVIS_ACTION_KERNEL", "1")
    assert classify(kind) is Mediation.KERNEL
    queue, signer = make_queue()
    worker, _asked = _worker(queue, signer, Verdict.DENY)
    orch = SimpleNamespace(autonomy=worker)
    answer = irreversible.enqueue(orch, kind, title="Card", payload={}, preview={})
    assert answer["refused"] == "approval_queue_refused" and "Action Kernel refused it" in answer["detail"]
    for lookalike in (f"{kind}.extra", kind.upper(), kind.rsplit(".", 1)[0] + ".unknown"):
        assert classify(lookalike) is None
        with pytest.raises(TaskQueueError, match="requires mediation"):
            worker.govern_enqueue("owner", lookalike, "Card", {}, risk_tier=3)
    with pytest.raises(TaskQueueError, match="requires mediation"):
        queue.enqueue("owner", kind, "Card", {})
    assert queue.list() == []


# ── requests whose shape a signed card could not carry ────────────────────────────────────

@pytest.mark.asyncio
async def test_a_file_deep_in_long_folders_is_carded_with_its_name_and_its_folder_readable(owner):
    parts = [letter * 120 for letter in "abcde"]
    folder = owner.share.joinpath(*parts)
    if os.name == "nt":
        folder = Path("\\\\?\\" + str(folder))         # longer than a plain Windows path
    folder.mkdir(parents=True)
    (folder / "last.txt").write_text("x", encoding="utf-8")
    path = "/".join((*parts, "last.txt"))
    asked = _post(owner, "/api/files/delete", {"root": file_browser.roots()[0].id, "path": path})
    task = owner.queue.get(asked["pending"])
    assert len(task.title) == irreversible.TITLE_MAX and "…" in task.title
    assert task.title.startswith("Delete aaa") and "/last.txt in " in task.title
    assert task.payload["preview"]["path"] == path          # the whole of it is on the card
    assert (await _accept(owner, task.id)).status == TaskStatus.DONE.value
    assert not (folder / "last.txt").exists()


@pytest.mark.asyncio
async def test_a_file_on_a_volume_whose_number_needs_all_64_bits_can_be_deleted(owner):
    volume = (1 << 64) - 3
    if os.name == "nt":
        api = file_browser_windows._WinBrowserApi
        stamp = api.stamp
        owner.patch.setattr(api, "stamp", lambda self, handle: {**stamp(self, handle), "dev": volume})
    else:
        real = file_browser._lstat_at

        def network_share(name, dfd):
            st = real(name, dfd)
            fields = {key: getattr(st, key) for key in dir(st) if key.startswith("st_")}
            return SimpleNamespace(**{**fields, "st_ino": volume, "st_dev": volume})

        owner.patch.setattr(file_browser, "_lstat_at", network_share)
    task_id, applied = _ask_delete(owner)
    assert owner.queue.get(task_id).payload["target"]["dev"] == str(volume)
    assert (await _accept(owner, task_id)).status == TaskStatus.DONE.value and applied()


def test_a_control_character_in_a_title_is_written_out_and_never_costs_the_card(owner):
    asked = irreversible.enqueue(owner.orch, "files.rename", title=" Rename a\tb\x1b[2J in Share\n",
                                 payload={}, preview={})
    assert owner.queue.get(asked["pending"]).title == "Rename a\\x09b\\x1b[2J in Share\\x0a"


def test_a_long_hook_command_says_its_title_was_cut_and_is_carded_whole(owner):
    argv = [*_hook_argv(owner), "\t\x1b[2J", " " * 200]
    asked = _post(owner, "/api/hooks", {"event": "tool.before", "argv": argv})
    task = owner.queue.get(asked["task_id"])
    assert task.title.endswith("…") and not any(ord(ch) < 32 for ch in task.title)
    assert task.payload["preview"]["argv"] == argv


def test_a_request_too_large_to_sign_says_so_and_changes_nothing(owner):
    argv = _hook_argv(owner) + ["x" * 1024] * 30
    refused = _post(owner, "/api/hooks", {"event": "tool.before", "argv": argv}, status=422)
    assert refused["error"] == "request_cannot_be_signed" and "Shorten it" in refused["detail"]
    assert owner.queue.list() == [] and hook_store.all_hooks() == []


@pytest.mark.parametrize("levels", range(1, 9))
def test_a_request_nested_too_deep_to_sign_says_so(owner, levels):
    nested = "leaf"
    for _ in range(levels):
        nested = {"in": nested}
    asked = irreversible.enqueue(owner.orch, "files.delete", title="Card", payload=nested, preview={})
    assert "pending" in asked if levels < 6 else asked["refused"] == "request_cannot_be_signed"
    assert len(asked.get("detail", "")) <= 200          # the extension route cuts there


@pytest.mark.parametrize("kind", ["backup.restore", "extensions.install"])
def test_the_restore_and_the_extension_route_give_the_reason_too(owner, request, kind):
    if kind == "extensions.install":
        owner.extension_hub = request.getfixturevalue("hub")
        owner.patch.setenv("JARVIS_HOME", str(owner.home))
    owner.patch.setattr(irreversible, "_signable", lambda _payload: False)
    with pytest.raises(AssertionError, match="request_cannot_be_signed.*Shorten it"):
        ASK[kind](owner)
    assert owner.queue.list() == []


@pytest.mark.asyncio
async def test_a_backup_of_many_databases_in_long_folders_can_still_be_restored(owner):
    deep = owner.home / "workspace" / ("d" * 90) / ("e" * 90)
    if os.name == "nt":
        deep = Path("\\\\?\\" + str(deep))         # longer than a plain Windows path
    deep.mkdir(parents=True)
    for number in range(260):
        sqlite3.connect(deep / f"{number:03d}.db").close()
    task_id, applied = _ask_restore(owner)
    shown = owner.queue.get(task_id).payload["preview"]["verify"]
    more = shown["dbs"].pop("…")
    assert shown["ok"] and set(shown["dbs"].values()) == {"ok"} and len(shown["dbs"]) == 100
    assert int(more.split()[0]) >= 160 and more.endswith("more databases were checked")
    assert (await _accept(owner, task_id)).status == TaskStatus.DONE.value and applied()


@pytest.mark.asyncio
async def test_a_long_openpgp_block_is_pinned_exactly_as_it_was_sent(owner):
    lines = "\n".join(f"{n:064d}" for n in range(840))
    block = f"-----BEGIN PGP PUBLIC KEY BLOCK-----\n\n{lines}\n-----END PGP PUBLIC KEY BLOCK-----\n"
    prints, imported = {"A" * 40, "B" * 40}, []

    def keyring(home, armored):
        home.mkdir(parents=True)
        imported.append(armored)
        return prints

    owner.patch.setattr(hub_update_apply, "_import_gpg", keyring)
    asked = _post(owner, "/api/admin/ops/update/trust",
                  {"mode": "gpg", "public_key": block, "fingerprints": sorted(prints)})
    assert (await _accept(owner, asked["task_id"])).status == TaskStatus.DONE.value
    assert imported == [block, block]          # what was checked is what was pinned
    assert hub_update_apply.trust()["keys"] == [
        {"fingerprint": f, "armored": block} for f in sorted(prints)]


@pytest.mark.asyncio
async def test_a_trust_card_that_was_waiting_before_an_upgrade_still_applies(owner):
    record = {"mode": "gpg", "keys": [{"fingerprint": "A" * 40, "armored": "block"}]}
    owner.patch.setattr(hub_update_apply, "_card_trust", lambda asked: asked)
    owner.patch.setattr(hub_update_apply, "_normalise_trust", lambda _body: record)
    owner.patch.setattr(hub_update_apply, "_import_gpg",
                        lambda home, _armored: home.mkdir(parents=True) or {"A" * 40})
    asked = hub_update_apply.request_trust(owner.orch, {})
    assert (await _accept(owner, asked["pending"])).status == TaskStatus.DONE.value
    assert hub_update_apply.trust()["keys"] == record["keys"]


# ── an answer that comes too late, and an edit ───────────────────────────────────────────

def _decide(rig, task_id, **body):
    return rig.client.post(f"/autonomy/tasks/{task_id}/decision", headers=ADMIN, json=body)


def test_the_decision_route_says_that_the_request_expired_and_has_to_be_made_again(owner):
    task_id, applied = _ask_delete(owner)
    owner.patch.setattr(owner.queue, "_mediation_clock_ms", lambda: int(time.time() * 1000) + 25 * 3_600_000)
    for _ in range(2):
        answer = _decide(owner, task_id, action="accept")
        assert answer.status_code == 409 and answer.json() == {
            "reason": "request_expired",
            "error": "this request has expired and nothing was run. Make the request again"}
    assert owner.queue.get(task_id).status == TaskStatus.EXPIRED.value and not applied()
    assert owner.queue.verified_mediation_stats()["ungoverned_detected"] == 0


def test_the_decision_route_says_that_an_edit_needs_a_new_request(owner):
    task_id, applied = _ask_delete(owner)
    before = owner.queue.get(task_id)
    answer = _decide(owner, task_id, action="edit", payload={**before.payload, "path": "other.txt"})
    assert answer.status_code == 409 and answer.json()["reason"] == "edit_needs_new_request"
    assert "make it again" in answer.json()["error"]
    assert owner.queue.get(task_id) == before and not applied()
    owner.patch.setattr(owner.queue, "_mediation_clock_ms", lambda: int(time.time() * 1000) + 25 * 3_600_000)
    late = _decide(owner, task_id, action="edit", payload={**before.payload, "path": "other.txt"})
    assert late.status_code == 409 and late.json()["reason"] == "request_expired"
