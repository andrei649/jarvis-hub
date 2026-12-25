"""The /api/jobs surface (Hermes absorption, wave 2) — admin-guarded, honest 503 without a runner."""

from __future__ import annotations

import threading
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from agents import web
from agents.core import estop
from agents.core.autonomy.jobs import JobCreateReplay, JobRunner, JobStore

ADMIN = {"x-admin-token": "secret"}


def test_create_key_replays_across_connections_and_rejects_changes(hub):
    client, orch, _telegram = hub
    body = {"name": "water", "schedule_text": "every day at 10",
            "action": {"type": "remind", "message": "drink water"}}
    headers = {**ADMIN, "Idempotency-Key": "create-water"}
    first = client.post("/api/jobs", json=body, headers=headers)
    assert first.status_code == 201
    other = JobStore(orch.jobs.store._path)
    original_runner = orch.jobs
    try:
        orch.jobs = JobRunner(other, orch=orch, scheduler=lambda: _Scheduler(), quiet=lambda: False)
        replay = client.post("/api/jobs", json=body, headers=headers)
        assert replay.status_code == 200 and replay.json()["replayed"] is True
        assert replay.json()["job"]["id"] == first.json()["job"]["id"]
        assert len(other.list()) == 1
        changed = client.post("/api/jobs", json={**body, "name": "tea"}, headers=headers)
        assert changed.status_code == 409 and changed.json()["error"] == "idempotency_key_reused"
        assert len(other.list()) == 1
    finally:
        orch.jobs = original_runner
        other.close()


def test_create_key_deleted_job_is_not_recreated(hub):
    client, orch, _telegram = hub
    body = {"name": "water", "schedule_text": "every day at 10",
            "action": {"type": "remind", "message": "drink water"}}
    headers = {**ADMIN, "Idempotency-Key": "create-delete"}
    created = client.post("/api/jobs", json=body, headers=headers)
    job_id = created.json()["job"]["id"]
    assert client.delete(f"/api/jobs/{job_id}", headers=ADMIN).status_code == 200
    replay = client.post("/api/jobs", json=body, headers=headers)
    assert replay.status_code == 409 and replay.json()["error"] == "job_creation_deleted"
    assert replay.json()["job_id"] == job_id and not orch.jobs.store.list()


def test_create_key_ignores_one_time_consent_flags_on_retry(hub):
    client, orch, _telegram = hub
    body = {"name": "water", "schedule_text": "every day at 10",
            "action": {"type": "remind", "message": "drink water"}}
    headers = {**ADMIN, "Idempotency-Key": "create-consented"}
    created = client.post("/api/jobs", json={**body, "confirm_expensive": True,
                                              "acknowledge_training": True}, headers=headers)
    assert created.status_code == 201
    retry = client.post("/api/jobs", json=body, headers=headers)
    assert retry.status_code == 200 and retry.json()["job"]["id"] == created.json()["job"]["id"]
    assert len(orch.jobs.store.list()) == 1


def test_create_key_rejects_malformed_header_after_admin_guard(hub):
    client, orch, _telegram = hub
    body = {"name": "water", "schedule_text": "every day at 10",
            "action": {"type": "remind", "message": "water"}}
    bad = {"Idempotency-Key": "bad key"}
    assert client.post("/api/jobs", json=body, headers=bad).status_code == 401
    refused = client.post("/api/jobs", json=body, headers={**ADMIN, **bad})
    assert refused.status_code == 400 and refused.json()["error"] == "invalid_idempotency_key"
    assert orch.jobs.store.list() == []


def test_create_key_is_atomic_across_store_connections(tmp_path):
    path = tmp_path / "jobs.db"
    stores = [JobStore(path), JobStore(path)]
    barrier = threading.Barrier(2)

    def create(store):
        barrier.wait()
        try:
            return store.create(name="water", schedule_text="every day at 10",
                                action={"type": "remind", "message": "water"},
                                create_key="simultaneous", payload_hash="canonical").id
        except JobCreateReplay as replay:
            return replay.receipt["job_id"]

    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            ids = list(pool.map(create, stores))
        assert ids[0] == ids[1] and len(stores[0].list()) == 1
        receipt = stores[1].create_receipt("simultaneous")
        assert receipt["job_id"] == ids[0] and receipt["state"] == "pending"
        assert "simultaneous" not in str(receipt) and "water" not in str(receipt)
    finally:
        for store in stores:
            store.close()


class _Scheduler:
    running = True

    def __init__(self):
        self.jobs = {}

    def add_job(self, func, trigger, **kwargs):
        self.jobs[kwargs["id"]] = {**kwargs, **{field.name: str(field) for field in getattr(trigger, "fields", ())}}

    def remove_job(self, job_id):
        self.jobs.pop(job_id, None)

    def get_jobs(self):
        return [SimpleNamespace(id=j) for j in self.jobs]


class _Telegram:
    def __init__(self):
        self.sent = []

    async def send(self, text, chat_id=None, **kwargs):
        self.sent.append((text, chat_id))
        return True


@pytest.fixture
def hub(tmp_path, monkeypatch):
    monkeypatch.setattr(web, "ADMIN_TOKEN", "secret")
    monkeypatch.setattr(estop, "check_paused", lambda component, logger: False)
    telegram = _Telegram()
    orch = SimpleNamespace(
        channels={"telegram": telegram},
        get_setting=lambda key, default=None: "5" if key == "autonomy.owner_chat_id" else default,
    )
    store = JobStore(tmp_path / "jobs.db")
    # The quiet-hours hold (HA-4e) reads the wall clock by default; a lifecycle test that
    # expects delivery must not depend on the hour CI happens to run at (it went red at
    # 22:03 UTC). The hold itself is proven in tests/test_job_quiet_hours.py.
    orch.jobs = JobRunner(store, orch=orch, scheduler=lambda: _Scheduler(), quiet=lambda: False)
    with TestClient(web.app) as client:
        # The app lifespan builds the real orchestrator on startup and tears it down on
        # exit; the stand-in is bound only in between, or the routes resolve the real one
        # and the shutdown trips over the stand-in.
        real = web.orch
        web.orch = orch
        try:
            yield client, orch, telegram
        finally:
            web.orch = real
    store.close()


def test_every_jobs_route_is_owner_only(hub):
    client, _orch, _tg = hub
    assert client.get("/api/jobs").status_code == 401
    assert client.post("/api/jobs", json={}).status_code == 401
    assert client.get("/api/jobs/blueprints").status_code == 401
    assert client.delete("/api/jobs/x").status_code == 401
    assert client.get("/api/jobs/deliveries").status_code == 401
    assert client.get("/api/jobs/deliveries/1").status_code == 401
    assert client.post("/api/jobs/deliveries/1", json={"action": "retry", "revision": "old"}).status_code == 401
    assert client.post("/api/jobs/proposals/x", json={"decision": "accept"}).status_code == 401


def test_approved_prompt_reaches_only_the_named_agent_and_result_stays_local(hub):
    import asyncio

    client, orch, telegram = hub
    seen = []

    async def process_detailed(prompt, *, agent, channel):
        seen.append((prompt, agent, channel))
        return "Synthetic daily summary", None

    orch.agents = {"friday": object(), "jarvis": object()}
    orch.process_detailed = process_detailed
    runner = orch.jobs
    create = runner.propose("ask_agent", {"agent": "friday", "prompt": "Summarize yesterday"},
                            agent="jarvis")
    path = "/api/jobs/proposals/" + create["id"]
    job = client.post(path, headers=ADMIN, json={"decision": "accept"}).json()["job"]
    edit = runner.propose_change("edit", job["id"], {"prompt": "Summarize today"}, agent="jarvis")
    assert edit["before"]["delivery"] == []
    path = "/api/jobs/proposals/" + edit["id"]
    assert client.post(path, headers=ADMIN, json={"decision": "edit"}).status_code == 200
    assert not seen and not telegram.sent
    run = asyncio.run(runner.fire(job["id"], force=True))
    assert run.status == "ok" and len(seen) == 1
    prompt, agent, channel = seen[0]
    assert (agent, channel) == ("friday", "job")
    assert "Summarize today" in prompt and "Summarize yesterday" not in prompt
    assert not telegram.sent and runner.store.outputs.unread_count() == 1
    assert runner.store.outputs.list_inbox()[0]["content"] == "Synthetic daily summary"


def test_review_changes_the_trigger_and_keeps_only_the_existing_delivery(hub):
    import asyncio

    client, orch, telegram = hub
    runner = orch.jobs
    scheduler = _Scheduler()
    runner._scheduler = lambda: scheduler
    job, _, _ = runner.arm(name="Break", schedule_text="every day at 9", first_run=False,
                           action={"type": "remind", "message": "Read"}, options={"deliver": ["telegram"]})
    key = "job-" + job.id
    edit = runner.propose_change("edit", job.id, {"message": "Walk", "schedule_text": "every day at 11"},
                                 agent="friday")
    assert scheduler.jobs[key]["hour"] == "9"
    assert not telegram.sent
    path = "/api/jobs/proposals/" + edit["id"]
    assert client.post(path, headers=ADMIN, json={"decision": "edit"}).status_code == 200
    assert scheduler.jobs[key]["hour"] == "11" and not telegram.sent
    assert asyncio.run(runner.fire(job.id, force=True)).status == "ok"
    assert telegram.sent == [("Walk", 5)]
    pause = runner.propose_change("pause", job.id, {}, agent="friday")
    assert key in scheduler.jobs
    path = "/api/jobs/proposals/" + pause["id"]
    assert client.post(path, headers=ADMIN, json={"decision": "pause"}).status_code == 200
    assert key not in scheduler.jobs
    assert telegram.sent == [("Walk", 5)]


def test_review_change_conflicts_and_retries_never_reapply(hub):
    client, orch, _ = hub
    runner = orch.jobs
    job = runner.store.create(name="Break", schedule_text="every day at 9",
                              action={"type": "remind", "message": "Read"})

    def accept(p):
        return client.post("/api/jobs/proposals/" + p["id"], headers=ADMIN, json={"decision": p["operation"]})

    edit = runner.propose_change("edit", job.id, {"message": "Walk"}, agent="friday")
    pause = runner.propose_change("pause", job.id, {}, agent="friday")
    pending = client.get("/api/jobs", headers=ADMIN).json()
    assert pending["proposals"] == [] and len(pending["change_proposals"]) == 2
    path = "/api/jobs/proposals/" + edit["id"]
    assert client.post(path, headers=ADMIN, json={"decision": "accept"}).status_code == 404
    assert client.post(path, headers=ADMIN, json={"decision": "pause"}).status_code == 409
    assert runner.store.get(job.id).action["message"] == "Read"
    result = accept(edit).json()
    assert client.post(path, headers=ADMIN, json={"decision": "pause"}).status_code == 409
    assert result["operation"] == "edit" and result["job"]["action"]["message"] == "Walk"
    assert accept(pause).status_code == 409
    runner.edit(job.id, name="New name")
    assert accept(edit).json()["replayed"] and runner.store.get(job.id).name == "New name"
    pause = runner.propose_change("pause", job.id, {}, agent="friday")
    assert accept(pause).json()["operation"] == "pause"
    assert not runner.store.get(job.id).runnable
    runner.delete(job.id)
    assert accept(pause).status_code == 409
    assert not runner.store.list()
    assert not runner.store.proposals.list()


def test_review_dismiss_and_accept_exact_proposals_from_two_clients(hub):
    import asyncio

    client, orch, telegram = hub
    runner = orch.jobs
    proposal = runner.propose("reminder", {"message": "Stretch"}, agent="jarvis")
    other = runner.propose("morning_brief", {}, agent="jarvis")
    pending = client.get("/api/jobs", headers=ADMIN).json()
    assert not pending["jobs"] and {p["id"] for p in pending["proposals"]} == {proposal["id"], other["id"]}
    assert proposal["action"] == {"type": "remind", "message": "Stretch"}
    assert proposal["agent"] == "jarvis" and proposal["timezone"]
    path = "/api/jobs/proposals/" + other["id"]
    assert client.post(path, headers=ADMIN, json={"decision": "dismiss"}).json()["dismissed"]
    assert client.post(path, headers=ADMIN, json={"decision": "accept"}).status_code == 404
    path = "/api/jobs/proposals/" + proposal["id"]
    assert client.post(path, headers=ADMIN, json={"decision": "accept", "action": {}}).status_code == 422
    assert not runner.store.list()
    accepted = client.post(path, headers=ADMIN, json={"decision": "accept"})
    assert accepted.status_code == 201 and accepted.json()["first_run"] is None
    job = accepted.json()["job"]
    assert job["cron"] == proposal["cron"] and job["options"]["deliver"] == []
    replay = client.post(path, headers=ADMIN, json={"decision": "accept"})
    assert replay.status_code == 200 and replay.json()["replayed"] and replay.json()["job"]["id"] == job["id"]
    assert client.post(path, headers=ADMIN, json={"decision": "dismiss"}).status_code == 404
    assert len(runner.store.list()) == 1 and not runner.store.dispatch.outstanding()
    assert client.get("/api/jobs", headers=ADMIN).json()["proposals"] == []
    run = asyncio.run(runner.fire(job["id"], force=True))
    assert run.status == "ok" and run.summary == "Stretch"
    assert not telegram.sent
    assert runner.store.outputs.unread_count() == 1
    client.delete("/api/jobs/" + job["id"], headers=ADMIN)
    assert client.post(path, headers=ADMIN, json={"decision": "accept"}).status_code == 409
    assert not runner.store.list()


def test_review_only_one_saved_destination_over_http(hub, monkeypatch):
    import asyncio

    from agents.core.channels.delivery_ledger import note_send_failure

    client, orch, telegram = hub
    original = telegram.send

    async def refused(*args, **kwargs):
        note_send_failure(status=429)
        return False

    monkeypatch.setattr(telegram, "send", refused)
    runner = orch.jobs
    job = runner.create(name="review", schedule_text="0 9 * * *",
                        action={"type": "remind", "message": "private reminder"})
    for _ in range(2):
        asyncio.run(runner.fire(job.id))
    path = "/api/jobs/deliveries"
    first = client.get(path, params={"limit": 1}, headers=ADMIN)
    assert "private reminder" not in first.text and "binding" not in first.text
    [latest] = first.json()["deliveries"]
    assert first.json()["next_before"] == latest["id"]
    [older] = client.get(path, params={"before": latest["id"], "job_id": job.id}, headers=ADMIN).json()["deliveries"]
    assert older["id"] < latest["id"] and older["can_retry"]
    monkeypatch.setattr(telegram, "send", original)
    url = f"{path}/{older['id']}"
    preview = client.get(url, headers=ADMIN)
    assert preview.json() == {"revision": older["revision"], "text": "private reminder"}
    assert "no-store" in preview.headers["cache-control"]
    body = {"action": "retry", "revision": older["revision"]}
    assert client.post(url, json={**body, "target": "other"}, headers=ADMIN).status_code == 422
    assert client.post(url, json=body, headers=ADMIN).json()["delivery"]["status"] == "sent"
    assert client.post(url, json=body, headers=ADMIN).status_code == 409
    assert client.get(url, headers=ADMIN).status_code == 409
    assert telegram.sent == [("private reminder", 5)]
    assert client.get(path, headers=ADMIN).json()["deliveries"] == [latest]
    assert runner.store.get(job.id).last_delivery_status == "failed"
    answer = client.post(f"{path}/{latest['id']}", headers=ADMIN,
                         json={"action": "acknowledge", "revision": latest["revision"]})
    assert answer.json()["delivery"]["status"] == "acknowledged"
    assert client.get(path, headers=ADMIN).json()["deliveries"] == []
    assert len(client.get(path + "?open_only=false", headers=ADMIN).json()["deliveries"]) == 2
    assert len(telegram.sent) == 1


def test_jobs_lifecycle_over_http(hub):
    client, orch, telegram = hub
    assert client.get("/api/jobs", headers=ADMIN).json()["jobs"] == []
    blueprints = client.get("/api/jobs/blueprints", headers=ADMIN).json()["blueprints"]
    assert {b["id"] for b in blueprints} >= {"reminder", "morning_brief", "inbox_watch"}

    created = client.post(
        "/api/jobs",
        json={"blueprint": "reminder", "params": {"message": "water", "schedule_text": "every day at 10"}},
        headers=ADMIN,
    )
    assert created.status_code == 201
    job = created.json()["job"]
    assert job["cron"] == "0 10 * * *" and job["name"] == "Reminder" and job["runnable"] is True

    listed = client.get("/api/jobs", headers=ADMIN).json()
    assert [j["id"] for j in listed["jobs"]] == [job["id"]] and listed["scheduler"]["alive"] is True

    ran = client.post(f"/api/jobs/{job['id']}/run", headers=ADMIN).json()
    assert ran["ok"] is True and ran["request"]["status"] == "queued" and telegram.sent == [], ran
    import asyncio
    asyncio.run(orch.jobs.drain_manual())
    status = client.get(f"/api/jobs/{job['id']}/requests/{ran['request']['id']}", headers=ADMIN)
    assert status.json()['request']['run']['status'] == 'ok'
    assert telegram.sent == [("water", 5)]
    runs = client.get(f"/api/jobs/{job['id']}/runs", headers=ADMIN).json()["runs"]
    assert [r["status"] for r in runs] == ["ok"]
    detail = client.get(f"/api/jobs/{job['id']}", headers=ADMIN).json()
    assert detail["job"]["last_status"] == "ok" and len(detail["runs"]) == 1

    paused = client.post(f"/api/jobs/{job['id']}/pause", json={"reason": "holiday"}, headers=ADMIN).json()
    assert paused["job"]["paused_reason"] == "holiday" and paused["job"]["runnable"] is False
    resumed = client.post(f"/api/jobs/{job['id']}/resume", headers=ADMIN).json()
    assert resumed["job"]["runnable"] is True

    assert client.delete(f"/api/jobs/{job['id']}", headers=ADMIN).json() == {"ok": True}
    assert client.get(f"/api/jobs/{job['id']}", headers=ADMIN).status_code == 404
    assert client.post(f"/api/jobs/{job['id']}/run", headers=ADMIN).status_code == 404


def test_the_same_daily_report_from_the_catalog_is_stored_alike_and_first_delivers_the_real_queue(hub, tmp_path):
    import asyncio

    from agents.core.autonomy.queue import TaskQueue

    client, orch, telegram = hub
    orch.autonomy_queue = queue = TaskQueue(tmp_path / "queue.db").initialize()
    try:
        finished = queue.enqueue(agent="jarvis", kind="note", title="Archive the invoices", payload={}, risk_tier=1)
        for status in ("approved", "running", "done"):
            queue.transition(finished, status)
        waiting = queue.enqueue(agent="jarvis", kind="note", title="Reply to the landlord", payload={}, risk_tier=2)
        queue.transition(waiting, "blocked")

        # The owner's own words, and the fields the documented form and chat line fill in.
        for params in ({"schedule_text": "every day at 8"}, {"time": "08:00", "days": "daily"}):
            created = client.post("/api/jobs", json={"blueprint": "morning_brief", "params": params}, headers=ADMIN)
            assert created.status_code == 201, created.text
            job = client.get(f"/api/jobs/{created.json()['job']['id']}", headers=ADMIN).json()["job"]
            assert (job["blueprint"], job["name"], job["cron"], job["action"]) == (
                "morning_brief", "Morning brief", "0 8 * * *", {"type": "brief", "kind": "morning"})
            assert telegram.sent == [], "scheduling a report sends nothing"

            client.post(f"/api/jobs/{job['id']}/run", headers=ADMIN)
            asyncio.run(orch.jobs.drain_manual())
            ((text, chat),) = telegram.sent
            assert chat == 5
            assert f"Archive the invoices `#{finished}`" in text and f"`#{waiting}` Reply to the landlord" in text
            (run,) = client.get(f"/api/jobs/{job['id']}/runs", headers=ADMIN).json()["runs"]
            assert (run["status"], run["summary"]) == ("ok", "morning brief delivered to telegram")
            telegram.sent.clear()
    finally:
        queue.close()


def test_bad_requests_are_422_with_reasons(hub):
    client, _orch, _tg = hub
    r = client.post("/api/jobs", json={"name": "x"}, headers=ADMIN)
    assert r.status_code == 422 and "required" in r.json()["errors"][0]
    assert r.json()["error"].startswith("name, schedule_text and action")  # the routers' shape too
    r = client.post("/api/jobs", json={"name": "x", "schedule_text": "every minute", "action": {"type": "remind", "message": "m"}}, headers=ADMIN)
    assert r.status_code == 422 and "five minutes" in r.json()["errors"][0]
    r = client.post("/api/jobs", json={"blueprint": "nope"}, headers=ADMIN)
    assert r.status_code == 422
    r = client.post("/api/jobs", json={"name": "x", "shell": "rm"}, headers=ADMIN)
    assert r.status_code == 422  # extra keys are refused by the body model


def test_a_hub_without_a_runner_says_so(hub, monkeypatch):
    client, orch, _tg = hub
    orch.jobs = None
    assert client.get("/api/jobs", headers=ADMIN).status_code == 503
    assert client.post("/api/jobs", json={"blueprint": "reminder"}, headers=ADMIN).status_code == 503


def test_patch_edits_a_job_and_reports_the_cron_it_will_fire_on(hub):
    """H146/H449's named gap: an owner could arm and delete, never change."""
    client, _orch, _tg = hub
    created = client.post(
        "/api/jobs",
        json={"name": "stand up", "schedule_text": "every weekday at 7",
              "action": {"type": "remind", "message": "stand up"}},
        headers=ADMIN,
    )
    job_id = created.json()["job"]["id"]

    edited = client.patch(
        f"/api/jobs/{job_id}",
        json={"name": "stretch", "schedule_text": "every day at 9"},
        headers=ADMIN,
    )
    assert edited.status_code == 200
    body = edited.json()["job"]
    assert body["name"] == "stretch"
    assert body["schedule_text"] == "every day at 9"
    assert body["cron"] == "0 9 * * *", "the cron must follow the text, not lag behind it"
    # and the change is what a later reader gets, not just what the write echoed
    assert client.get(f"/api/jobs/{job_id}", headers=ADMIN).json()["job"]["cron"] == "0 9 * * *"


def test_patch_leaves_omitted_fields_alone(hub):
    client, _orch, _tg = hub
    created = client.post(
        "/api/jobs",
        json={"name": "stand up", "schedule_text": "every weekday at 7",
              "action": {"type": "remind", "message": "stand up"}},
        headers=ADMIN,
    )
    job_id = created.json()["job"]["id"]
    body = client.patch(f"/api/jobs/{job_id}", json={"name": "stretch"}, headers=ADMIN).json()["job"]
    assert body["schedule_text"] == "every weekday at 7" and body["cron"] == "0 7 * * 1-5"
    assert body["action"] == {"type": "remind", "message": "stand up"}


def test_patch_refuses_what_creation_would_refuse(hub):
    client, _orch, _tg = hub
    created = client.post(
        "/api/jobs",
        json={"name": "stand up", "schedule_text": "every weekday at 7",
              "action": {"type": "remind", "message": "stand up"}},
        headers=ADMIN,
    )
    job_id = created.json()["job"]["id"]
    assert client.patch(f"/api/jobs/{job_id}", json={"schedule_text": "every minute"},
                        headers=ADMIN).status_code == 422
    assert client.patch(f"/api/jobs/{job_id}", json={"action": {"type": "remind"}},
                        headers=ADMIN).status_code == 422
    assert client.patch(f"/api/jobs/{job_id}", json={}, headers=ADMIN).status_code == 422
    # a field the body model does not know is refused before it reaches the store
    assert client.patch(f"/api/jobs/{job_id}", json={"enabled": True}, headers=ADMIN).status_code == 422
    # and none of that changed the job
    assert client.get(f"/api/jobs/{job_id}", headers=ADMIN).json()["job"]["cron"] == "0 7 * * 1-5"


def test_patch_on_an_unknown_job_is_404_and_is_owner_only(hub):
    client, _orch, _tg = hub
    assert client.patch("/api/jobs/nope", json={"name": "x"}).status_code == 401
    assert client.patch("/api/jobs/nope", json={"name": "x"}, headers=ADMIN).status_code == 404


def test_patch_without_a_runner_says_so(hub):
    client, orch, _tg = hub
    orch.jobs = None
    assert client.patch("/api/jobs/x", json={"name": "y"}, headers=ADMIN).status_code == 503


def test_advanced_routes_and_options(hub):
    client, orch, _ = hub
    for path in ('doctor','incidents'):
        assert client.get('/api/jobs/'+path).status_code==401
    response=client.post('/api/jobs',headers=ADMIN,json={'name':'bounded','schedule_text':'0 9 * * *','action':{'type':'remind','message':'x'},'options':{'repeat':2,'deliver':[]}})
    assert response.status_code==201
    jid=response.json()['job']['id']
    assert client.patch(f'/api/jobs/{jid}',headers=ADMIN,json={'options':{'repeat':3}}).json()['job']['options']=={'repeat':3}
    assert client.put(f'/api/jobs/{jid}/notepad',headers=ADMIN,json={'text':'remember'}).status_code==200
    assert client.get(f'/api/jobs/{jid}',headers=ADMIN).json()['job']['notepad']=='remember'
    assert client.get('/api/jobs/doctor',headers=ADMIN).status_code==200
    assert client.get('/api/jobs/incidents',headers=ADMIN).json()['incidents']==[]
    assert client.post('/api/jobs/tick',headers=ADMIN).status_code==409


def test_script_run_is_accepted_pending_not_reported_as_finished(hub, tmp_path, monkeypatch):
    client, orch, _ = hub
    monkeypatch.setenv('JARVIS_HOME', str(tmp_path))
    scripts = tmp_path / 'scripts'
    scripts.mkdir()
    (scripts / 'watch.py').write_text("print('ready')")
    orch.jobs.bind_scripts(submit=lambda *a: 17, get=lambda _: None, find=lambda _: [])
    made = client.post('/api/jobs', headers=ADMIN, json={'name': 'watch', 'schedule_text': '0 9 * * *',
        'action': {'type': 'ask', 'prompt': ''}, 'options': {'script': 'watch.py', 'no_agent': True, 'deliver': []}})
    assert made.status_code == 201
    result = client.post('/api/jobs/' + made.json()['job']['id'] + '/run', headers=ADMIN)
    assert result.status_code == 202
    assert result.json()['pending'] is True and result.json()['request']['status'] == 'queued'


def test_manual_receipt_endpoint_is_guarded_and_not_an_execution_path(hub):
    client, orch, telegram = hub
    job = orch.jobs.create(name='manual', schedule_text='0 9 * * *', action={'type':'remind','message':'hi'})
    accepted = client.post(f'/api/jobs/{job.id}/run', headers=ADMIN)
    assert accepted.status_code == 202 and telegram.sent == []
    receipt = accepted.json()['request']
    path = f'/api/jobs/{job.id}/requests/{receipt["id"]}'
    assert client.get(path).status_code in (401,403)
    assert client.get(path, headers=ADMIN).json()['request']['status'] == 'queued'
    assert client.get('/api/jobs/other/requests/' + receipt['id'], headers=ADMIN).status_code == 404
    assert client.get(f'/api/jobs/{job.id}/requests/missing', headers=ADMIN).status_code == 404
    assert telegram.sent == []


def test_run_now_idempotency_header_replays_terminal_receipt(hub):
    import asyncio

    client, orch, telegram = hub
    job = orch.jobs.create(name="keyed", schedule_text="0 9 * * *",
                           action={"type": "remind", "message": "once"},
                           options={"deliver": []})
    path = f"/api/jobs/{job.id}/run"
    headers = {**ADMIN, "Idempotency-Key": "lost-http-response"}
    first = client.post(path, headers=headers, content=b"{}").json()["request"]
    asyncio.run(orch.jobs.drain_manual())
    replay = client.post(path, headers=headers, content=b"{}").json()["request"]
    assert replay["id"] == first["id"]
    assert replay["run"]["id"] == orch.jobs.store.runs(job.id)[0].id
    assert len(orch.jobs.store.runs(job.id)) == 1 and telegram.sent == []
    changed = client.post(path, headers={**ADMIN, "Idempotency-Key": "new-run"}, content=b"{}")
    assert changed.status_code == 202 and changed.json()["request"]["id"] != first["id"]


def test_run_now_idempotency_rejects_bad_key_and_other_job_reuse(hub):
    client, orch, _telegram = hub
    a = orch.jobs.create(name="a", schedule_text="0 9 * * *",
                         action={"type": "remind", "message": "a"}, options={"deliver": []})
    b = orch.jobs.create(name="b", schedule_text="0 9 * * *",
                         action={"type": "remind", "message": "b"}, options={"deliver": []})
    bad = client.post(f"/api/jobs/{a.id}/run", headers={**ADMIN, "Idempotency-Key": "bad key"})
    assert bad.status_code == 400 and bad.json()["error"] == "invalid_idempotency_key"
    assert orch.jobs.store.dispatch.outstanding() == []
    key = {**ADMIN, "Idempotency-Key": "bound-to-a"}
    assert client.post(f"/api/jobs/{a.id}/run", headers=key).status_code == 202
    conflict = client.post(f"/api/jobs/{b.id}/run", headers=key)
    assert conflict.status_code == 409 and conflict.json()["error"] == "idempotency_key_reused"
    assert len(orch.jobs.store.dispatch.outstanding()) == 1


def test_jobs_list_omits_receipts_pruned_after_snapshot(hub, monkeypatch):
    client, orch, telegram = hub
    store = orch.jobs.store
    job = orch.jobs.create(name="receipt retention", schedule_text="0 9 * * *",
                           action={"type": "remind", "message": "hi"})
    old = store.dispatch.enqueue(job.id)
    run = store.record_run(job.id, started_at="t", finished_at="t", status="pending")
    store.dispatch.state(old["id"], "waiting", run=run.as_dict())
    snapshot = store.dispatch.outstanding()
    other = JobStore(store._path)
    try:
        other.dispatch.state(old["id"], "completed", run=run.as_dict())
        for _ in range(200):
            receipt = other.dispatch.enqueue(job.id)
            other.dispatch.state(receipt["id"], "cancelled", reason="retention fixture")
        current = other.dispatch.enqueue(job.id)
        snapshot += other.dispatch.outstanding()
        assert store.dispatch.get(old["id"]) is None
        monkeypatch.setattr(store.dispatch, "outstanding", lambda: snapshot)
        response = client.get("/api/jobs", headers=ADMIN)
        assert response.status_code == 200
        assert [r["id"] for r in response.json()["requests"]] == [current["id"]]
        assert store.get(job.id).attempts == 0
        assert telegram.sent == []
    finally:
        other.close()
