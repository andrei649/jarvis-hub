"""H347 — the owner runs, pauses, pins, restores and purges, each on the record and undoable.

Every act goes through the real ``nerva curator`` command, the authenticated hub, its own
approval card and the live action kernel (fixtures of the H604 and H027 tests)."""

import os
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

from agents.core.action_origin import bind_action_origin, reset_action_origin
from tests.test_h027_entrypoints import owner  # noqa: F401
from tests.test_h604_curator_pass import HEADERS, apply, bytes_of, library  # noqa: F401


def snapshot(hub):
    rows = hub.orch.skill_usage.list()
    return (bytes_of(hub.path.parent), {name: (row["pinned"], row["state"]) for name, row in rows.items()},
            hub.invoke("status")["paused"], sorted(row["id"] for row in hub.invoke("list-archived")["items"]))


def older(hub, archive_id, days=3):
    """An archive made *days* ago, without waiting for it."""
    when = datetime.now(UTC) - timedelta(days=days)
    state = hub.operations._state()
    state["archives"][archive_id]["at"] = when.isoformat()
    hub.operations._save(state)
    os.utime(hub.operations.archive_dir / archive_id, (when.timestamp(), when.timestamp()))


@pytest.mark.parametrize("act", ["run", "pause", "pin", "restore", "purge"])
def test_each_act_waits_for_the_owner_is_recorded_twice_and_can_be_undone(library, act):  # noqa: F811
    argv = {"run": ["run"], "pause": ["pause"], "pin": ["pin", "idle-notes"]}.get(act)
    if argv is None:
        archive_id = apply(library, "archive", "old-notes")["archive_ids"][0]
        older(library, archive_id)
        argv = ["restore", archive_id] if act == "restore" else ["purge", "--days", "1"]
    before = snapshot(library)

    pending = library.invoke(*argv)
    assert snapshot(library) == before, "nothing happens before the owner decides"
    done = library.decide(pending["card_id"])
    assert done["status"] == "applied" and done["audited"] is True
    changed = snapshot(library)
    assert changed != before

    entry = library.invoke("ledger")["items"][0]
    assert (entry["operation"], entry["actor"], entry["card_id"], entry["status"]) == (
        act, "owner", pending["card_id"], "applied")
    record = [row for row in library.log._entries if row["action"] == f"skill.curator.{act}"][-1]
    assert record["metadata"]["ledger_id"] == entry["id"] and record["why"]

    rolled = apply(library, "rollback", "--ledger-id", entry["id"])
    assert rolled["status"] == "applied"
    after = snapshot(library)
    if act == "restore":
        # Undoing a restore archives the skill again, under a new archive id.
        assert after[:3] == before[:3] and len(after[3]) == 1
    else:
        assert after == before
    assert [row["action"] for row in library.log._entries if row["action"].startswith("skill.curator.")][-1] == (
        "skill.curator.rollback")
    assert library.log.verify()["ok"] is True


def test_a_refused_card_and_a_kernel_halt_change_nothing(library):  # noqa: F811
    before = snapshot(library)
    card = library.invoke("run")["card_id"]
    said_no = library.client.post(f"/api/actions/{card}/decide", json={"approved": False}, headers=HEADERS)
    assert said_no.json()["ok"] is False
    card = library.invoke("run")["card_id"]
    library.orch.kill_switch.engage(reason="owner halt after review")
    assert library.decide(card)["reason"] == "authorization_denied"
    assert snapshot(library) == before and library.invoke("ledger")["items"] == []


def test_the_owner_can_run_a_pass_while_the_nightly_one_is_off_or_paused(owner):  # noqa: F811
    assert owner.invoke("status")["scheduled"] is False  # the learning loop is off as shipped
    assert owner.operations.run_scheduled(authorize=lambda _payload: "grant")["reason"] == "curator_disabled"
    assert apply(owner, "run")["status"] == "applied"
    apply(owner, "pause")
    assert apply(owner, "run")["status"] == "applied"


def test_reports_are_the_owners_only_and_an_unknown_one_is_not_found(library, monkeypatch):  # noqa: F811
    from agents import web

    monkeypatch.setattr(web, "USER_TOKEN", "user-token")
    report_id = apply(library, "run")["report_id"]
    for path in ("/api/curator/reports", f"/api/curator/reports/{report_id}"):
        assert library.client.get(path).status_code == 401
        assert library.client.get(path, headers={"X-User-Token": "user-token"}).status_code == 401
        assert library.client.get(path, headers=HEADERS).status_code == 200
        assert library.client.get(path + "?private=1", headers=HEADERS).status_code == 422
    for bad in ("0" * 16, "..", "%2e%2e%2fledger", "x" * 300):
        assert library.client.get(f"/api/curator/reports/{bad}", headers=HEADERS).status_code == 404
    token = bind_action_origin("inbound")
    try:
        assert library.operations is not None
        from agents.core.routers import skill_curator
        monkeypatch.setattr(skill_curator, "current_action_origin", lambda: "inbound")
        assert library.client.get("/api/curator/reports", headers=HEADERS).status_code == 403
    finally:
        reset_action_origin(token)


def test_a_change_the_intent_log_could_not_take_is_said_not_hidden(library):  # noqa: F811
    class Broken:
        def record(self, **_fields):
            raise OSError("log unavailable")

    library.operations.audit = Broken
    done = apply(library, "pin", "idle-notes")
    assert done["status"] == "applied" and done["audited"] is False
    assert library.invoke("ledger")["items"][0]["operation"] == "pin"


# ── only what the owner approved is recorded as the owner's ──────────────────

@pytest.fixture
def proposals(library, tmp_path):  # noqa: F811
    """The real proposal ledger behind the curator, as the hub wires it."""
    from agents.core.skills.proposals import SkillProposalStore

    store = SkillProposalStore(path=str(tmp_path / "proposals.json"))
    library.orch.skill_proposals = library.orch.curator._proposals = store
    current = (library.kept / "SKILL.md").read_text(encoding="utf-8")
    rec = store.propose("kept-notes", current, current + "\nBetter steps.\n", origin="background_review")
    card = store.queue_card(rec["id"], library.approvals, agent="background_review", summary="s")
    return SimpleNamespace(store=store, id=rec["id"], card=card)


def change_records(hub):
    return ([row for row in hub.log._entries if row["action"] == "skill.curator.approved_proposals"],
            [row for row in hub.invoke("ledger")["items"] if row["operation"] == "approved_proposals"])


def test_a_proposal_that_waits_for_the_owner_writes_no_record_however_often_the_night_looks(library, proposals):  # noqa: F811
    apply(library, "run")  # today's report exists, as it does all night
    library.operations.apply_proposals()
    state = library.operations.state_file.read_bytes()
    for _ in range(5):
        assert library.operations.apply_proposals()["status"] == "no_changes"
    assert change_records(library) == ([], [])
    assert library.operations.state_file.read_bytes() == state

    assert library.client.post(f"/api/actions/{proposals.card}/decide", json={"approved": True},
                               headers=HEADERS).json()["action"]["applied"]["applied"] == ["kept-notes"]
    signed, journal = change_records(library)
    assert [row["why"] for row in signed] == ["approved skill changes applied: kept-notes"]
    assert [(row["status"], row["targets"]) for row in journal] == [("applied", ["kept-notes"])]
    for _ in range(3):
        library.operations.apply_proposals()
    assert [len(rows) for rows in change_records(library)] == [1, 1]


def test_an_approved_change_the_kernel_keeps_refusing_is_recorded_once_until_it_lands(library, proposals, monkeypatch):  # noqa: F811
    from agents.core.acquisition import promotion

    verdict = ["deny"]
    monkeypatch.setattr(promotion, "hub_skill_kernel_gate", lambda *_a, **_k: lambda _payload: verdict[0])
    library.approvals.decide(proposals.card, True, by="user")
    for _ in range(4):
        out = library.operations.apply_proposals()
        assert out["failed"] == ["kept-notes"]
    signed, journal = change_records(library)
    assert [row["why"] for row in signed] == ["approved skill changes applied: none; not applied: kept-notes (kernel_denied)"]
    assert len(journal) == 1 and journal[0]["targets"] == []

    verdict[0] = "queue"
    assert library.operations.apply_proposals()["applied"] == ["kept-notes"]
    signed, journal = change_records(library)
    assert len(signed) == 2 and signed[-1]["why"] == "approved skill changes applied: kept-notes"
    assert journal[0]["targets"] == ["kept-notes"]
