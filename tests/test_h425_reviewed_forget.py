"""Owner review of a dependency closure and its matching living memory records."""
import asyncio
import json
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from fastapi.testclient import TestClient

from agents.core.autonomy import irreversible
from agents.core.autonomy.policy import AutonomyPolicy
from agents.core.autonomy.queue import TaskQueue
from agents.core.autonomy.worker import AutonomyWorker
from agents.core.cognition.memory import TieredMemory
from agents.core.memory.decay import DecayMemory

URL = "/api/memory/decay/forget"
ADMIN = {"X-Admin-Token": "owner-secret"}
GUEST = {"X-User-Token": "guest-secret"}


@pytest.fixture
def stores(tmp_path, monkeypatch):
    from agents import web

    decay = DecayMemory(tmp_path / "decay.json")
    tiers = TieredMemory(path=tmp_path / "cognition" / "living_tiers.json")
    decay.add("a", label="Root", depends_on=["c"])
    decay.add("b", label="Child", depends_on=["a", "other"])
    decay.add("c", label="Grandchild", depends_on=["b"])
    decay.add("other")
    for key in ("a", "c", "other"):
        tiers.add(key, {"text": "private payload"})
    living = SimpleNamespace(tiers=tiers)
    monkeypatch.delenv("JARVIS_ACTION_KERNEL", raising=False)
    monkeypatch.delenv("JARVIS_TASK_MEDIATION", raising=False)
    queue = TaskQueue(str(tmp_path / "queue.db")).initialize()
    worker = AutonomyWorker(queue, policy=AutonomyPolicy(cap_per_action=50, daily_ceiling=200))
    orch = SimpleNamespace(decay=decay, autonomy=worker, audit=Mock(), cognition=SimpleNamespace(module=lambda name: living),
                           _recall_purged=Mock())
    monkeypatch.setattr(web, "orch", orch)
    monkeypatch.setenv("JARVIS_ADMIN_TOKEN", ADMIN["X-Admin-Token"])
    monkeypatch.setenv("JARVIS_USER_TOKEN", GUEST["X-User-Token"])
    http = TestClient(web.app, client=("192.0.2.10", 4000))
    yield http, orch, tiers
    queue.close()


def preview(http):
    response = http.post(URL, headers=ADMIN, json={"id": "a", "preview": True})
    assert response.status_code == 200 and "no-store" in response.headers["cache-control"]
    assert "private payload" not in response.text
    return response.json()


def confirm(http, review, **changes):
    return http.post(URL, headers=ADMIN, json={"id": "a", "confirm": True, "review": review, **changes})


def accept(orch, response):
    assert response.status_code == 202, response.text
    return asyncio.run(orch.autonomy.apply_decision(int(response.json()["pending"]), "accept", decided_by="admin"))


def execute(orch, task):
    return asyncio.run(irreversible.execute(task, orch=orch))


def test_review_is_read_only_and_removal_survives_restart(stores):
    http, orch, tiers = stores
    decay = orch.decay
    before = [store.path.read_bytes() for store in (decay, tiers)]
    plan = preview(http)
    assert plan["ok"] and plan["tiers_available"]
    assert [r["id"] for r in plan["items"]] == ["a", "b", "c"]
    assert plan["items"][1] == {"id": "b", "label": "Child", "depends_on": ["a", "other"], "tier": None}
    assert plan["items"][0]["tier"] and len(plan["review"]) == 64
    assert [store.path.read_bytes() for store in (decay, tiers)] == before
    orch._recall_purged.assert_not_called()
    response = confirm(http, plan["review"])
    assert response.status_code == 202
    assert confirm(http, plan["review"]).json() == response.json()
    pending = orch.autonomy.queue.get(int(response.json()["pending"]))
    assert pending.status == "blocked" and pending.risk_tier == 3 and pending.attention_mode == "none"
    assert pending.payload["preview"]["tracking_ids"] == ["a", "b", "c"]
    assert "private payload" not in json.dumps(pending.payload)
    assert [store.path.read_bytes() for store in (decay, tiers)] == before
    result = execute(orch, accept(orch, response))
    assert result == {"ok": True, "status": "ok", "audited": True,
                      "removed": ["a", "b", "c"], "removed_tiers": ["a", "c"],
                      "removed_situations": [], "removed_facts": [], "removed_copies": [], "deleted_later": []}
    receipts = [call.args[0] for call in orch.audit.log.call_args_list
                if call.args[0].action_taken == "memory.forget"]
    assert len(receipts) == 1
    assert json.loads(receipts[0].content_preview)["removed"] == ["a", "b", "c"]
    orch._recall_purged.assert_called()
    assert [r["id"] for r in DecayMemory(decay.path).ranking()] == ["other"]
    assert [r["id"] for r in TieredMemory(path=tiers.path).records()] == ["other"]
    assert confirm(http, plan["review"]).status_code == 404


def test_kernel_queue_rejection_and_concurrent_delivery(stores, monkeypatch):
    http, orch, tiers = stores
    monkeypatch.setenv("JARVIS_ACTION_KERNEL", "1")
    review = preview(http)["review"]
    first = confirm(http, review)
    assert first.status_code == 202
    rejected = asyncio.run(orch.autonomy.apply_decision(
        int(first.json()["pending"]), "reject", decided_by="admin"))
    assert rejected.status == "rejected" and execute(orch, rejected)["status"] == "refused"
    assert len(orch.decay.ranking()) == 4 and len(tiers.records()) == 3
    task = accept(orch, confirm(http, review))

    async def deliver_twice():
        return await asyncio.gather(*(irreversible.execute(task, orch=orch) for _ in range(2)))

    results = asyncio.run(deliver_twice())
    assert sorted(result["status"] for result in results) == ["ok", "refused"]
    assert len([c for c in orch.audit.log.call_args_list if c.args[0].action_taken == "memory.forget"]) == 1


def test_guest_and_unreviewed_requests_never_mutate(stores):
    http, orch, tiers = stores
    for body in ({"id": "a", "preview": True}, {"id": "a", "review": "0"*64, "confirm": True}):
        assert http.post(URL, headers=GUEST, json=body).status_code in (401, 403)
    for body in ([], {"id": "a"}, {"id": "a", "confirm": True}, {"id": "a", "preview": 1},
                 {"id": "a", "preview": True, "confirm": True}, {"id": [], "preview": True}):
        assert http.post(URL, headers=ADMIN, json=body).status_code == 400
    assert confirm(http, "0"*64).status_code == 409
    assert len(orch.decay.ranking()) == 4 and len(tiers.records()) == 3


def test_review_binds_exact_graph_tier_contents_and_profile(stores):
    http, orch, tiers = stores
    review = preview(http)["review"]
    assert confirm(http, review, id="b").status_code == 409
    orch.decay.add("new", depends_on=["b"])
    assert confirm(http, review).status_code == 409
    review = preview(http)["review"]
    tiers.add("c", {"text": "changed"})
    assert confirm(http, review).status_code == 409
    review = preview(http)["review"]
    orch.decay = DecayMemory(orch.decay.path)
    assert confirm(http, review).status_code == 409
    review = preview(http)["review"]
    orch.decay.add("unrelated")
    assert set(execute(orch, accept(orch, confirm(http, review)))["removed"]) == {"a", "b", "c", "new"}


def test_external_change_does_not_get_overwritten(stores):
    http, orch, tiers = stores
    review = preview(http)["review"]
    extra = TieredMemory(path=tiers.path)
    extra.add("new", "outside")
    assert confirm(http, review).status_code == 409
    assert len(TieredMemory(path=tiers.path).records()) == 4
    assert len(orch.decay.ranking()) == 4


def test_tracking_only_is_explicit_and_unloaded_persisted_tiers_block_removal(stores):
    http, orch, tiers = stores
    orch.cognition = None
    assert http.post(URL, headers=ADMIN, json={"id": "a", "preview": True}).status_code == 503
    tiers.path.unlink()
    plan = preview(http)
    assert not plan["tiers_available"] and all(r["tier"] is None for r in plan["items"])
    assert execute(orch, accept(orch, confirm(http, plan["review"])))["removed_tiers"] == []


@pytest.mark.parametrize("fail", ["tiers", "decay"])
def test_failed_write_preserves_previous_records(stores, monkeypatch, fail):
    http, orch, tiers = stores
    review = preview(http)["review"]
    target = tiers if fail == "tiers" else orch.decay
    monkeypatch.setattr(target, "_save", Mock(side_effect=OSError("private payload")))
    result = execute(orch, accept(orch, confirm(http, review)))
    assert result["status"] == "failed" and "private payload" not in str(result)
    for store in (tiers, orch.decay):
        assert store._serialize() == json.loads(store.path.read_text(encoding="utf-8"))
    assert len(tiers.records()) == 3 and len(orch.decay.ranking()) == 4


@pytest.mark.parametrize("change", ["new_child", "edited", "machine", "tampered", "restart"])
def test_approval_rechecks_the_exact_card_and_human_decision(stores, change):
    http, orch, tiers = stores
    task = accept(orch, confirm(http, preview(http)["review"]))
    if change == "new_child":
        orch.decay.add("late", depends_on=["a"])
    elif change == "edited":
        task = SimpleNamespace(**{**vars(task), "decision": "edit"})
    elif change == "machine":
        task = SimpleNamespace(**{**vars(task), "decided_by": "policy"})
    elif change == "tampered":
        task.payload["ids"].pop()
    else:
        orch.decay = DecayMemory(orch.decay.path)
    assert execute(orch, task)["status"] == "refused"
    assert len(orch.decay.ranking()) >= 4 and len(tiers.records()) == 3


def test_kernel_denial_at_intake_and_after_approval(stores, monkeypatch):
    from agents.core.kernel import Verdict, binding

    http, orch, tiers = stores
    review = preview(http)["review"]
    task = accept(orch, confirm(http, review))
    monkeypatch.setenv("JARVIS_ACTION_KERNEL", "1")
    monkeypatch.setattr(binding, "make_action_kernel", lambda _: lambda action: SimpleNamespace(verdict=Verdict.DENY))
    assert confirm(http, review).status_code == 403
    assert execute(orch, task)["status"] == "refused"
    assert len(orch.decay.ranking()) == 4 and len(tiers.records()) == 3
