"""H218 — chats archived by a policy, backed up when they go, put back; erased only with an
approval; and a default project the owner can set.

One chat is taken the whole way: the owner sets the age, the sweep archives it, retention (once
a person approved it) deletes it with a backup, and the undo brings it back as it was. Then the
last step, the one with no undo: erasing the kept copy waits for a card.
"""
from __future__ import annotations

import subprocess
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from agents.core import lifecycle_sweep, project_context, retention, settings_db
from agents.core.autonomy import irreversible
from agents.core.autonomy.policy import AutonomyPolicy
from agents.core.autonomy.worker import AutonomyWorker
from agents.core.session_archive import default_backup_dir
from tests.test_h141_prune_selected import GUEST, OWNER, _cli, hub  # noqa: F401 — fixture


@pytest.fixture
def home(hub, tmp_path, monkeypatch):  # noqa: F811
    monkeypatch.setattr(settings_db, "DB_PATH", tmp_path / "settings.db")
    monkeypatch.setattr(settings_db, "_initialized", False)
    settings_db.init_db(force=True)
    monkeypatch.delenv("JARVIS_ACTION_KERNEL", raising=False)
    monkeypatch.delenv("JARVIS_TASK_MEDIATION", raising=False)
    monkeypatch.setattr(lifecycle_sweep, "_ours", lambda _root: True)
    hub.orch._runtime_settings = {}
    hub.orch.get_setting = lambda key, default=None: settings_db.get_value(*key.split(".", 1), default)
    hub.orch.load_runtime_settings = lambda: None
    hub.orch.audit, hub.orch.ingestion_watcher = None, None
    hub.orch.autonomy = AutonomyWorker(
        hub.orch.autonomy_queue, policy=AutonomyPolicy(cap_per_action=50, daily_ceiling=200))
    return hub


def _put(hub, category, **values):  # noqa: F811
    return hub.http.put(f"/api/admin/settings/{category}", json={"values": values}, headers=OWNER)


async def _decide(hub, answer, decision="accept"):  # noqa: F811
    task = await hub.orch.autonomy.apply_decision(int(answer["pending"]), decision, decided_by="admin")
    return task, (await irreversible.execute(task, orch=hub.orch) if decision == "accept" else None)


async def test_a_chat_is_archived_by_policy_deleted_with_a_backup_and_put_back(home):
    await home.chat("old", "the plan for Rome", title="Trip", days_old=45)
    await home.chat("kept", "pinned words", title="Kept", days_old=45, pinned=True)
    turns, now = home.turns("old"), datetime.now(UTC)
    assert _put(home, "memory", auto_archive_days=30).status_code == 200
    assert home.get("/sessions/defaults").json()["archive_after_days"] == 30

    report = await lifecycle_sweep.run_sweep(home.orch, now=now.timestamp())
    assert report["archived"] == ["old"] and home.turns("old") == turns
    archived = home.get("/sessions?archived=true").json()["sessions"]
    assert [(row["id"], row["archived_reason"]) for row in archived] == [("old", "auto_idle")]

    # Deleting by age is asked for in the same settings, and waits for a person.
    asked = _put(home, "retention", enabled=True, conversation_ttl_days=40)
    assert asked.status_code == 202, asked.text
    later = (now + timedelta(days=20)).timestamp()
    task, done = await _decide(home, asked.json())
    assert done["status"] == "ok", done
    report = await lifecycle_sweep.run_sweep(home.orch, now=later)
    assert report["retention"]["conversations"]["deleted"] == ["old"] and home.ids() == {"kept"}
    kept, = home.get("/sessions/deleted").json()["sets"]
    assert kept["titles"] == ["Trip"] and len(home.copies()) == 1
    back = home.post(f"/sessions/deleted/{kept['set_id']}/restore").json()
    assert back["ok"] and home.ids() == {"kept", "old"}
    home.restart()
    assert home.turns("old") == turns and home.found("Rome") == {"old"}
    # Bringing it back is the owner keeping it: the next sweep leaves it alone.
    report = await lifecycle_sweep.run_sweep(home.orch, now=later + 86400 * 2)
    assert home.ids() == {"kept", "old"}, report


async def test_the_copies_of_a_delete_are_erased_only_after_the_owner_accepts(home):
    await home.chat("a", "secret words", title="Trip", days_old=3)
    gone = home.prune(home.review(session_ids=["a"])["chats"]).json()["set_id"]
    path = f"/sessions/deleted/{gone}/purge"
    assert home.post(path, headers=GUEST).status_code in (401, 403)
    asked = home.post(path)
    assert asked.status_code == 202 and len(home.copies()) == 1, asked.text
    assert home.post(path).json() == {**asked.json(), "existing": True}, "one card for one request"
    card = home.orch.autonomy_queue.get(int(asked.json()["pending"]))
    assert (card.status, card.kind, card.risk_tier) == ("blocked", "session.purge", 3)
    assert card.payload["preview"]["titles"] == ["Trip"] and card.payload["reversible"] is False
    assert "secret words" not in str(card.payload)

    rejected, _ = await _decide(home, asked.json(), "reject")
    assert (await irreversible.execute(rejected, orch=home.orch))["status"] == "refused"
    assert len(home.copies()) == 1 and home.post(f"/sessions/deleted/{gone}/restore").json()["ok"]

    code, out, _ = _cli(home, "undelete", gone, "--erase")
    assert code == 0 and "Nothing is erased yet" in out and len(home.copies()) == 1
    pending = {"pending": out.split("approval ")[1].split()[0]}
    _task, done = await _decide(home, pending)
    assert (done["status"], done["erased"]) == ("ok", 1) and not home.copies()
    assert home.post(f"/sessions/deleted/{gone}/restore").status_code == 404
    assert home.post(path).status_code == 404 and "a" in home.ids(), "the chat that was put back is not touched"


async def test_an_accepted_card_erases_nothing_when_the_copies_are_not_the_ones_it_named(home):
    await home.chat("a", "one", title="One", days_old=3)
    assert home.http.delete("/sessions/a?confirm=DELETE", headers=OWNER).status_code == 200
    kept, = home.get("/sessions/deleted").json()["sets"]
    asked = home.post(f"/sessions/deleted/{kept['set_id']}/purge").json()
    assert home.post(f"/sessions/deleted/{kept['set_id']}/restore").json()["ok"]
    # The same conversation is deleted again: another copy joins its set.
    assert home.http.delete("/sessions/a?confirm=DELETE", headers=OWNER).status_code == 200
    before = home.copies()
    _task, done = await _decide(home, asked)
    assert (done["status"], done["reason"]) == ("refused", "copies_changed") and home.copies() == before


async def test_no_approval_queue_and_no_contract_mean_nothing_is_erased_or_deleted(home, monkeypatch):
    from agents.core import data_purge

    await home.chat("a", "one", title="One", days_old=3)
    gone = home.prune(home.review(session_ids=["a"])["chats"]).json()["set_id"]
    worker, home.orch.autonomy = home.orch.autonomy, None
    refused = home.post(f"/sessions/deleted/{gone}/purge")
    assert refused.status_code == 503 and refused.json()["reason"] == "approval_queue_unavailable"
    home.orch.autonomy = worker
    await home.chat("b", "two", title="Two", days_old=3)
    monkeypatch.setattr(data_purge, "purge_contract_denial", lambda **_kw: "constraint_failed")
    assert home.post(f"/sessions/deleted/{gone}/purge").status_code == 403
    single = home.http.delete("/sessions/b?confirm=DELETE", headers=OWNER)
    assert single.status_code == 403 and "b" in home.ids() and len(home.copies()) == 1


async def test_a_default_project_is_picked_from_the_folders_nerva_may_open(home, tmp_path, monkeypatch):
    from agents.core.orchestrator import _begin_project_context
    from agents.core.project_context import current

    root, outside = tmp_path / "work", tmp_path / "elsewhere"
    project = root / "garden"
    project.mkdir(parents=True)
    outside.mkdir()
    (root / "a file").write_text("x", encoding="utf-8")
    (root / ".hidden").mkdir()
    (root / ".ssh").mkdir()
    subprocess.run(["git", "init", "-q", str(project)], check=True)
    (project / "AGENTS.md").write_text("water the roses first\n", encoding="utf-8")
    monkeypatch.setenv("JARVIS_FILE_ROOTS", str(root))
    monkeypatch.delenv("JARVIS_SAFE_MODE", raising=False)

    offered = home.get("/sessions/defaults")
    assert offered.headers["cache-control"] == "no-store"
    assert [(f["path"], f["repository"]) for f in offered.json()["folders"]] == [(str(root), False), (str(project), True)]
    assert home.get("/sessions/defaults", GUEST).status_code in (401, 403)

    for bad, why in ((str(outside), "outside the folders"), (str(root / "no such"), "no such folder"),
                     (str(root / "a file"), "no such folder"), ("../elsewhere", "outside the folders"),
                     (str(root / ".ssh"), "a protected folder")):
        refused = _put(home, "llm", project_dir=bad)
        assert refused.status_code == 422 and why in refused.text, (bad, refused.text)
    assert home.get("/sessions/defaults").json()["project_dir"] == ""

    assert _put(home, "llm", project_dir=str(project)).status_code == 200
    got = home.get("/sessions/defaults").json()
    assert (got["project_dir"], got["project_problem"]) == (str(project), None)
    # The next chat works in it: its instructions are read.
    await _begin_project_context(home.orch)
    assert current().workdir == str(project) and "water the roses first" in current().block

    # Its folder goes away (a disk that is not there): the page says it is not used, and a
    # form that sends the same value back can still be saved.
    (project / "AGENTS.md").unlink()
    project.rename(root / "moved")
    assert home.get("/sessions/defaults").json()["project_problem"] == "there is no such folder"
    assert _put(home, "llm", project_dir=str(project)).status_code == 200
    assert _put(home, "llm", project_dir="").status_code == 200


def test_the_refusal_of_a_protected_folder_carries_its_bandit_waiver():
    # security.yml runs bandit against .bandit-baseline.json: a new finding fails CI. It reads the
    # file scope's error code "secret_path" as the name of a password.
    lines = Path(project_context.__file__).read_text(encoding="utf-8").splitlines()
    line, = [line for line in lines if '"secret_path"' in line]
    assert "# nosec B105 - " in line
