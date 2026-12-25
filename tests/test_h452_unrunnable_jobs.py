"""H452. A job that is known not to run is paused before it reserves or spends anything.

Every case goes through the owner's routes (create, run now, incidents, acknowledge,
resume) and the runner's own dispatch, on a hub whose job intake is bound by the real
coordinator code."""

import asyncio
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

repo_root = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(repo_root))
sys.path.insert(0, str(repo_root / "agents"))

from agents import web  # noqa: E402
from agents.core import estop, settings_db  # noqa: E402
from agents.core.autonomy import error_logger  # noqa: E402
from agents.core.autonomy.jobs import JobRunner, JobStore, utc_now  # noqa: E402
from agents.core.autonomy.jobs_scripts import SCRIPTS_SUPPORTED  # noqa: E402
from agents.core.autonomy_coordinator import AutonomyCoordinator  # noqa: E402

ADMIN = {"x-admin-token": "secret"}
ASK = {"type": "ask", "prompt": "report"}
NO_AGENT = {"type": "ask", "prompt": ""}

pytestmark = pytest.mark.skipif(not SCRIPTS_SUPPORTED, reason="no local script target on this system")


@pytest.fixture(scope="module")
def client():
    with TestClient(web.app) as value:
        yield value


class Sink:
    def __init__(self):
        self.sent = []

    async def send(self, text, **kwargs):
        self.sent.append(text)
        return True


class Hub:
    """The parts of the hub a scheduled job reaches, and the owner's routes to them."""

    def __init__(self, client, tmp_path):
        self.client, self.home, self.quiet = client, tmp_path, False
        self.alerts, self.proposed, self.prompts = [], [], []
        self.toolsets = {"time", "echo"}
        self.orch = SimpleNamespace(
            channels={"first": Sink()}, llm_router=None, agents={"jarvis": object()}, process=self._answer,
            tool_rpc=SimpleNamespace(tools=lambda: [{"name": name} for name in sorted(self.toolsets)]),
            autonomy=SimpleNamespace(govern_enqueue=self._enqueue),
            autonomy_queue=SimpleNamespace(get=lambda _id: None, list=lambda **_kw: []),
        )
        self.store = JobStore(tmp_path / "jobs.db")
        self.runner = JobRunner(self.store, orch=self.orch, scheduler=lambda: None, quiet=lambda: self.quiet)
        self.orch.jobs = self.runner
        coordinator = object.__new__(AutonomyCoordinator)
        coordinator._orch = self.orch
        coordinator._bind_job_intake()

    async def _answer(self, prompt, **_kwargs):
        self.prompts.append(prompt)
        return "the answer"

    def _enqueue(self, **kwargs):
        self.proposed.append(kwargs)
        return len(self.proposed)

    def script(self, source="print('ready')", name="watch.py"):
        path = self.home / "scripts" / name
        path.parent.mkdir(exist_ok=True)
        path.write_bytes(source.encode("utf-8"))
        return path

    def create(self, action, **options):
        reply = self.client.post("/api/jobs", headers=ADMIN, json={
            "name": "daily", "schedule_text": "0 9 * * *", "first_run": False, "action": action,
            "options": {"repeat": 1, "deliver": [], **options}})
        assert reply.status_code == 201, reply.text
        return reply.json()["job"]["id"]

    def run(self, job_id):
        """▶ now: accepted by the route, executed by the dispatch the hub drains."""
        reply = self.client.post(f"/api/jobs/{job_id}/run", headers=ADMIN)
        assert reply.status_code == 202, reply.text
        asyncio.run(self.runner.drain_manual())
        path = f"/api/jobs/{job_id}/requests/{reply.json()['request']['id']}"
        return self.client.get(path, headers=ADMIN).json()["request"]

    def job(self, job_id):
        return self.client.get(f"/api/jobs/{job_id}", headers=ADMIN).json()["job"]

    def incidents(self, job_id):
        reply = self.client.get("/api/jobs/incidents", headers=ADMIN, params={"job_id": job_id})
        return reply.json()["incidents"]

    def problems(self, job_id):
        report = self.client.get("/api/jobs/doctor", headers=ADMIN).json()
        return [(row["code"], row["reason"]) for row in report["problems"] if row["job_id"] == job_id]


@pytest.fixture
def hub(client, tmp_path, monkeypatch):
    monkeypatch.setattr(web, "ADMIN_TOKEN", "secret")
    monkeypatch.setenv("JARVIS_HOME", str(tmp_path))
    for flag in ("JARVIS_TERMINAL_TARGETS", "JARVIS_TERMINAL_LOCAL_HOST", "JARVIS_ACTION_KERNEL"):
        monkeypatch.setenv(flag, "1")
    monkeypatch.setenv("AUTONOMY_OWNER_CHAT_ID", "891")
    monkeypatch.setattr(estop, "check_paused", lambda *_a: False)
    monkeypatch.setattr(settings_db, "read_job_tool_policy", lambda: {
        "platform_toolsets": {}, "disabled_toolsets": [], "allow_agent_scheduling": False})
    value = Hub(client, tmp_path)
    monkeypatch.setattr(error_logger, "persist_problem", value.alerts.append)
    monkeypatch.setattr(web, "orch", value.orch)
    yield value
    value.store.close()


def approved_folder(hub, monkeypatch):
    from agents.core.autonomy import jobs_workdir

    folder = hub.home / "work"
    folder.mkdir()
    monkeypatch.setattr(jobs_workdir, "default_roots", lambda: [str(hub.home)])
    return folder


# Each case creates a job that works, takes away what it needs and returns how to give it back.
def script_deleted(hub, monkeypatch):
    path = hub.script()
    return hub.create(NO_AGENT, script="watch.py", no_agent=True), path.unlink, hub.script


def script_grown(hub, monkeypatch):
    hub.script()
    return (hub.create(ASK, script="watch.py"), lambda: hub.script("print('x')\n" * 400), hub.script)


def script_broken(hub, monkeypatch):
    hub.script()
    return (hub.create(NO_AGENT, script="watch.py", no_agent=True), lambda: hub.script("print('x'"), hub.script)


def monitor_replaced_by_a_link(hub, monkeypatch):
    path = hub.script()
    other = hub.script(name="other.py")

    def link():
        path.unlink()
        path.symlink_to(other)

    def restore():
        path.unlink()
        hub.script()

    return hub.create(ASK, monitor_script="watch.py"), link, restore


def folder_deleted(hub, monkeypatch):
    folder = approved_folder(hub, monkeypatch)
    hub.script()
    return (hub.create(NO_AGENT, script="watch.py", no_agent=True, workdir=str(folder)), folder.rmdir, folder.mkdir)


def script_intake_switched_off(hub, monkeypatch):
    hub.script()
    return (hub.create(NO_AGENT, script="watch.py", no_agent=True),
            lambda: monkeypatch.setenv("JARVIS_TERMINAL_LOCAL_HOST", "0"),
            lambda: monkeypatch.setenv("JARVIS_TERMINAL_LOCAL_HOST", "1"))


def kernel_switched_off(hub, monkeypatch):
    # The approved command would be refused, so no approval is asked for.
    hub.script()
    return (hub.create(ASK, script="watch.py"), lambda: monkeypatch.setenv("JARVIS_ACTION_KERNEL", "0"),
            lambda: monkeypatch.setenv("JARVIS_ACTION_KERNEL", "1"))


def task_intake_gone(hub, monkeypatch):
    worker = hub.orch.autonomy

    def drop():
        hub.orch.autonomy = None

    def restore():
        hub.orch.autonomy = worker

    return hub.create({"type": "task", "kind": "note", "title": "check"}), drop, restore


def brief_without_a_queue(hub, monkeypatch):
    from agents.core.autonomy import digest

    monkeypatch.setattr(digest, "build_morning_brief", lambda _queue: "good morning")
    queue = hub.orch.autonomy_queue

    def drop():
        hub.orch.autonomy_queue = None

    def restore():
        hub.orch.autonomy_queue = queue

    return hub.create({"type": "brief", "kind": "morning"}), drop, restore


def url_approvals_not_enforced(hub, monkeypatch):
    from agents.core.autonomy.jobs_url import URLMonitorExecutor, url_payload_current

    queue = SimpleNamespace(mediation_mode="enforce")
    worker = SimpleNamespace(queue=queue, govern_enqueue=hub._enqueue,
                             _mediation_signer=SimpleNamespace(sign=lambda _data: "signed"))
    hub.runner.bind_url_monitor(URLMonitorExecutor(
        worker, kernel=lambda _action: None, redact=lambda text: text,
        current=lambda payload: url_payload_current(hub.store, payload)))
    return (hub.create(ASK, monitor_url="https://example.com/status"),
            lambda: setattr(queue, "mediation_mode", "off"), lambda: setattr(queue, "mediation_mode", "enforce"))


def _router(hub):
    from agents.core.llm.hybrid_router import HybridRouter

    router = object.__new__(HybridRouter)
    router._backend_name, router._local_available, router._ollama_available = "lm-studio", True, False
    router._gemini_backend, router._claude_backend, router._compatible_backend = object(), None, None
    router._selected_provider_required = False
    hub.orch.llm_router = router
    return router


def agent_switched_off(hub, monkeypatch):
    settings = {}
    hub.orch.agents["friday"], hub.orch._runtime_settings = object(), settings
    hub.orch.get_setting = settings.get
    return (hub.create({**ASK, "agent": "friday"}),
            lambda: settings.update({"llm.agent_overrides": {"friday": {"channels": {"job": {"enabled": False}}}}}),
            settings.clear)


def model_of_the_agent_not_running(hub, monkeypatch):
    # The hub's own local model still answers others; nothing stands in for a model set for an agent.
    router = _router(hub)
    router._ollama_available, router._ollama_backend = True, object()
    router.agent_overrides = {"friday": {"provider": "ollama", "model": "small:1b"}}
    hub.orch.agents["friday"] = object()
    return (hub.create({**ASK, "agent": "friday"}), lambda: setattr(router, "_ollama_available", False),
            lambda: setattr(router, "_ollama_available", True))


def effort_a_local_model_refuses(hub, monkeypatch):
    router = _router(hub)
    return (hub.create(ASK, reasoning_effort="high"), lambda: setattr(router, "_gemini_backend", None),
            lambda: setattr(router, "_gemini_backend", object()))


def _media_job(hub, monkeypatch):
    from agents.core.artifact_store import BinaryArtifactStore
    from agents.core.channels import send_rate_limit

    class Telegram(Sink):
        token, api_base = "fixture", "https://api.telegram.org/botfixture"

        async def send_media(self, data, **kwargs):
            return True

        async def send_scheduled_text(self, text, **kwargs):
            return True

    monkeypatch.setenv("JARVIS_BINARY_ARTIFACTS", "1")
    monkeypatch.setattr(send_rate_limit, "allow_send", lambda _channel: True)
    hub.orch.action_audit = SimpleNamespace(log=lambda *_args: "logged")
    hub.orch.channels["telegram"] = Telegram()
    item = BinaryArtifactStore(hub.home).put(b"%PDF-1.7\nreport\n%%EOF")
    job_id = hub.create({"type": "remind", "message": "report", "media_ids": [item["id"]]}, deliver=["telegram"])
    return job_id, BinaryArtifactStore(hub.home).directory / item["id"]


def media_deleted(hub, monkeypatch):
    job_id, blob = _media_job(hub, monkeypatch)
    data = blob.read_bytes()
    return job_id, blob.unlink, lambda: blob.write_bytes(data)


def media_for_another_chat(hub, monkeypatch):
    job_id, _ = _media_job(hub, monkeypatch)
    return (job_id, lambda: monkeypatch.setenv("AUTONOMY_OWNER_CHAT_ID", "892"),
            lambda: monkeypatch.setenv("AUTONOMY_OWNER_CHAT_ID", "891"))


def media_cut_off_by_a_crash(hub, monkeypatch):
    # The process ended between two parts: nobody knows what arrived, so nothing is sent again.
    job_id, _ = _media_job(hub, monkeypatch)
    action = hub.job(job_id)["action"]

    def crash():
        _open_media_receipt(hub, job_id)

    def save_again():
        reply = hub.client.patch(f"/api/jobs/{job_id}", headers=ADMIN, json={"action": action})
        assert reply.status_code == 200, reply.text

    return job_id, crash, save_again


def _open_media_receipt(hub, job_id):
    generation, _ = hub.runner.media._binding(job_id)
    data = json.dumps({"text": "report", "sent": 0, "total": 2, "reason": ""})
    with hub.store._lock, hub.store._conn:
        hub.store._conn.execute("INSERT INTO job_media_receipts VALUES (?,?,?,?,?,?)",
                                ("cut", job_id, generation, "sending", data, 1.0))


def toolset_uninstalled(hub, monkeypatch):
    return (hub.create(ASK, enabled_toolsets=["basic"]), lambda: hub.toolsets.discard("time"),
            lambda: hub.toolsets.add("time"))


def reminder_channel_gone(hub, monkeypatch):
    sink = hub.orch.channels["first"]
    return (hub.create({"type": "remind", "message": "water"}, deliver=["first"]),
            hub.orch.channels.clear, lambda: hub.orch.channels.update(first=sink))


def urgent_reminder_at_night(hub, monkeypatch):
    # An urgent message does not wait for the morning, so neither does its missing channel.
    hub.orch.autonomy.budget = SimpleNamespace(consume=lambda **_kw: True)
    sink = hub.orch.channels["first"]
    job_id = hub.create({"type": "remind", "message": "water", "urgent": True}, deliver=["first"])
    hub.quiet = True
    return job_id, hub.orch.channels.clear, lambda: hub.orch.channels.update(first=sink)


def reminder_with_one_dead_channel(hub, monkeypatch):
    # A direct delivery sends to nobody unless every destination is there.
    hub.orch.channels["second"] = sink = Sink()
    return (hub.create({"type": "remind", "message": "water"}, deliver=["first", "second"]),
            lambda: hub.orch.channels.pop("second"), lambda: hub.orch.channels.update(second=sink))


def script_output_with_nowhere_to_go(hub, monkeypatch):
    hub.script()
    sink = hub.orch.channels["first"]
    return (hub.create(NO_AGENT, script="watch.py", no_agent=True, deliver=["first"]),
            hub.orch.channels.clear, lambda: hub.orch.channels.update(first=sink))


def record_no_longer_valid(hub, monkeypatch):
    job_id = hub.create(ASK)
    return (job_id, lambda: hub.store.update(job_id, options={"repeat": 1, "deliver": [], "skills": ["x"]}),
            lambda: hub.store.update(job_id, options={"repeat": 1, "deliver": []}))


CASES = [
    (script_deleted, "script_unavailable", "script", "script is missing"),
    (script_grown, "script_unavailable", "script", "at most 2000 bytes"),
    (script_broken, "script_unavailable", "script", "never closed"),
    (monitor_replaced_by_a_link, "script_unavailable", "script", "symlinks are not supported"),
    (folder_deleted, "workdir_unavailable", "config", "workdir is unavailable"),
    (script_intake_switched_off, "intake_unavailable", "config", "need JARVIS_TERMINAL_LOCAL_HOST set to 1"),
    (kernel_switched_off, "intake_unavailable", "config", "need JARVIS_ACTION_KERNEL set to 1"),
    (task_intake_gone, "intake_unavailable", "config", "scheduled-task intake is unavailable"),
    (brief_without_a_queue, "intake_unavailable", "config", "No task queue"),
    (url_approvals_not_enforced, "intake_unavailable", "config", "enforced approvals"),
    (effort_a_local_model_refuses, "model_unavailable", "agent", "Remove the reasoning effort"),
    (agent_switched_off, "model_unavailable", "agent", "friday is turned off on job"),
    (model_of_the_agent_not_running, "model_unavailable", "agent", "Ollama is not running"),
    (media_deleted, "delivery_unavailable", "delivery", "media is unavailable"),
    (media_for_another_chat, "delivery_unavailable", "delivery", "re-save its action"),
    (media_cut_off_by_a_crash, "delivery_unavailable", "delivery", "previous media delivery unresolved"),
    (toolset_uninstalled, "toolsets_unavailable", "config", "unavailable toolset"),
    (reminder_channel_gone, "delivery_unavailable", "delivery", "'first' is not connected"),
    (urgent_reminder_at_night, "delivery_unavailable", "delivery", "'first' is not connected"),
    (reminder_with_one_dead_channel, "delivery_unavailable", "delivery", "'second' is not connected"),
    (script_output_with_nowhere_to_go, "delivery_unavailable", "delivery", "'first' is not connected"),
    (record_no_longer_valid, "config_invalid", "config", "unsupported job options: skills"),
]


@pytest.mark.parametrize("case, code, kind, words", CASES, ids=[case[0].__name__ for case in CASES])
def test_an_unrunnable_job_pauses_before_it_runs_and_keeps_its_only_attempt(hub, monkeypatch, case, code, kind, words):
    job_id, take_away, give_back = case(hub, monkeypatch)
    assert hub.problems(job_id) == [("not_registered", "Active job is not registered with the scheduler")]
    take_away()
    # The doctor names the blocker first, once, and changes nothing.
    assert [row[0] for row in hub.problems(job_id)] == [code, "not_registered"]
    assert hub.job(job_id)["runnable"] is True

    request = hub.run(job_id)
    assert request["status"] == "completed" and request["run"]["status"] == "failed"
    job = hub.job(job_id)
    assert words in job["paused_reason"] and job["paused_reason"].startswith("Paused before execution")
    assert job["attempts"] == 0 and job["runnable"] is False
    assert hub.prompts == hub.proposed == [] and hub.store.deliveries.list() == []
    assert not hub.store.script_attempts.rows()

    (incident,) = hub.incidents(job_id)
    assert (incident["error_code"], incident["failure_type"], incident["state"]) == (code, kind, "alerted")
    assert words in incident["safe_error"] and len(hub.alerts) == 1

    # Acknowledging closes the incident and leaves the job paused; the timer stays quiet.
    ack = f"/api/jobs/incidents/{incident['id']}/ack"
    assert hub.client.post(ack).status_code == 401
    assert hub.client.post(ack, headers=ADMIN).json()["incident"]["state"] == "closed"
    give_back()
    assert hub.job(job_id)["paused_reason"] == job["paused_reason"]
    assert asyncio.run(hub.runner.fire_scheduled(job_id, "0 9 * * *")).status == "skipped"
    assert hub.job(job_id)["attempts"] == 0

    # The cause is repaired: the kept attempt runs once.
    assert hub.client.post(f"/api/jobs/{job_id}/resume", headers=ADMIN).status_code == 200
    request = hub.run(job_id)
    assert request["run"]["status"] in {"ok", "pending"}, request
    assert hub.job(job_id)["attempts"] == 1 and len(hub.alerts) == 1


def test_the_timer_is_stopped_by_the_same_check_and_repeats_open_one_incident(hub, monkeypatch):
    job_id, take_away, _ = script_deleted(hub, monkeypatch)
    take_away()
    run = asyncio.run(hub.runner.fire_scheduled(job_id, "0 9 * * *"))
    assert run.status == "failed" and hub.job(job_id)["attempts"] == 0
    for _ in range(2):          # the owner insists before repairing it
        hub.run(job_id)
    (incident,) = hub.incidents(job_id)
    assert incident["occurrences"] == 3 and len(hub.alerts) == 1
    assert hub.job(job_id)["attempts"] == 0


def test_an_attempt_waiting_for_approval_survives_a_script_that_disappears(hub, monkeypatch):
    job_id, take_away, _ = script_deleted(hub, monkeypatch)
    hub.store.update(job_id, options={**hub.job(job_id)["options"], "repeat": 5})
    first = hub.run(job_id)
    assert first["status"] == "waiting" and len(hub.proposed) == 1
    take_away()
    again = asyncio.run(hub.runner.fire(job_id))
    assert again.status == "pending" and again.id == first["run"]["id"]
    assert not hub.job(job_id)["paused_reason"] and hub.incidents(job_id) == []


def test_quiet_hours_still_hold_a_reminder_for_a_channel_that_is_not_there_yet(hub, monkeypatch):
    job_id, take_away, _ = reminder_channel_gone(hub, monkeypatch)
    take_away()
    hub.quiet = True
    assert hub.run(job_id)["run"]["status"] == "ok"
    assert hub.store.deliveries.list()[0]["status"] == "held" and hub.incidents(job_id) == []


def test_a_media_delivery_under_way_is_not_reported_as_cut_off(hub, monkeypatch):
    job_id, _ = _media_job(hub, monkeypatch)
    _open_media_receipt(hub, job_id)
    with hub.runner.media._gate(job_id):        # held for as long as a delivery runs
        assert [row[0] for row in hub.problems(job_id)] == ["not_registered"]
    assert "delivery_unavailable" in [row[0] for row in hub.problems(job_id)]


def test_script_output_still_reaches_the_destination_that_works(hub, monkeypatch):
    hub.script()
    job_id = hub.create(NO_AGENT, script="watch.py", no_agent=True, deliver=["first", "absent"])
    assert ("channel_unavailable", "channel 'absent' is not connected") in hub.problems(job_id)
    assert hub.run(job_id)["status"] == "waiting" and len(hub.proposed) == 1


def test_a_job_edited_while_it_is_checked_is_skipped_not_paused(hub, monkeypatch):
    job_id, _, _ = toolset_uninstalled(hub, monkeypatch)

    def edited():
        hub.store.update(job_id, name="renamed")
        return [{"name": "echo"}]

    hub.orch.tool_rpc = SimpleNamespace(tools=edited)
    assert hub.run(job_id)["run"]["status"] == "skipped"
    assert not hub.job(job_id)["paused_reason"] and hub.incidents(job_id) == []


def test_an_unreadable_tool_policy_spends_nothing_and_does_not_pause_at_once(hub, monkeypatch):
    job_id = hub.create(ASK)

    def unreadable():
        raise settings_db.SettingsUnreadable("private path")

    monkeypatch.setattr(settings_db, "read_job_tool_policy", unreadable)
    assert hub.run(job_id)["run"]["status"] == "failed"
    job = hub.job(job_id)
    assert job["attempts"] == 0 and job["runnable"] is True and hub.prompts == []
    assert "private path" not in repr(hub.incidents(job_id))


def test_a_reached_daily_limit_does_not_pause_the_job(hub, monkeypatch):
    from agents.core.llm import cloud_spend

    job_id, take_away, _ = model_of_the_agent_not_running(hub, monkeypatch)
    take_away()
    monkeypatch.setattr(cloud_spend, "blocked", lambda _router: "The daily cloud limit was reached.")
    assert hub.run(job_id)["run"]["status"] == "ok"
    assert not hub.job(job_id)["paused_reason"] and hub.incidents(job_id) == []


def test_a_check_that_breaks_is_a_failed_run_that_spends_nothing(hub, monkeypatch):
    job_id = hub.create(ASK)

    def broken():
        raise OSError("the tool list is gone")

    hub.orch.tool_rpc = SimpleNamespace(tools=broken)
    assert hub.run(job_id)["run"]["status"] == "failed"
    job = hub.job(job_id)
    assert job["attempts"] == 0 and job["runnable"] is True and hub.prompts == []


def test_a_finished_job_is_not_paused_by_what_it_no_longer_needs(hub, monkeypatch):
    job_id = hub.create(ASK)
    assert hub.run(job_id)["run"]["status"] == "ok"
    hub.orch.process = None
    assert hub.run(job_id)["run"]["status"] == "skipped"
    assert not hub.job(job_id)["paused_reason"] and hub.incidents(job_id) == []


def test_the_reason_never_repeats_a_stored_value(hub, monkeypatch):
    job_id, _, _ = script_deleted(hub, monkeypatch)
    hub.orch.secret_broker = SimpleNamespace(redact=lambda text: text.replace("hunter2hunter2", "[hidden]"))
    hub.script("x = 'hunter2hunter2' +* 1")
    from agents.core.autonomy import jobs_scripts

    def refuse(_script, **_kwargs):
        raise ValueError("bad line: x = 'hunter2hunter2'")

    monkeypatch.setattr(jobs_scripts, "snapshot_script", refuse)
    assert ("script_unavailable", "bad line: x = '[hidden]'") in hub.problems(job_id)
    hub.run(job_id)
    assert "hunter2" not in repr((hub.job(job_id), hub.incidents(job_id), hub.alerts))
    assert utc_now()        # the pause itself was written
    assert hub.job(job_id)["paused_reason"]


def test_the_hub_asks_its_own_intake_before_a_script_run_is_spent(hub, monkeypatch):
    """The wiring a hub boots with, not only the binding this file's hub calls itself."""
    from tests.test_web_tools_wiring import _coordinator

    coordinator = _coordinator({})
    runner = JobRunner(hub.store, orch=coordinator._orch, scheduler=lambda: None, quiet=lambda: False)
    coordinator._orch.jobs, coordinator._orch.autonomy_queue = runner, hub.orch.autonomy_queue
    coordinator._wire_agent_tool_runtime()
    hub.script()
    job_id = hub.create(NO_AGENT, script="watch.py", no_agent=True)
    monkeypatch.setenv("JARVIS_TERMINAL_TARGETS", "0")
    run = asyncio.run(runner.fire(job_id))
    assert "need JARVIS_TERMINAL_TARGETS set to 1" in run.error and hub.job(job_id)["attempts"] == 0


@pytest.mark.parametrize("first", ["coordinator", "hub"])
def test_the_runtime_coordinator_leaves_a_reminder_to_the_hub_that_has_the_channel(hub, monkeypatch, first):
    """The shipped installs run a second process with a timer for the same job and no channels."""
    from agents.core.autonomy import jobs_owner

    sink = hub.orch.channels["first"]
    job_id = hub.create({"type": "remind", "message": "water"}, deliver=["first"], repeat=2)
    store = JobStore(hub.home / "jobs.db")
    beside = SimpleNamespace(channels={}, agents={"jarvis": object()})
    coordinator = JobRunner(store, orch=beside, scheduler=lambda: None, quiet=lambda: False)

    def in_process(role, work):
        monkeypatch.setattr(jobs_owner, "_role", lambda: role)
        return asyncio.run(work(hub.runner if role == "hub" else coordinator))

    try:
        order = ["coordinator", "hub"] if first == "coordinator" else ["hub", "coordinator"]
        for role in order:
            in_process(role, lambda runner: runner.fire_scheduled(job_id, "0 9 * * *"))
        assert sink.sent == ["water"] and hub.incidents(job_id) == []

        # The owner's own run waits in the queue for the hub in the same way.
        path = f"/api/jobs/{job_id}/run"
        request = hub.client.post(path, headers=ADMIN).json()["request"]
        for role in order:
            in_process(role, lambda runner: runner.drain_manual())
        done = hub.client.get(f"/api/jobs/{job_id}/requests/{request['id']}", headers=ADMIN).json()["request"]
        assert done["run"]["status"] == "ok" and sink.sent == ["water", "water"]
        assert not hub.job(job_id)["paused_reason"] and hub.job(job_id)["attempts"] == 2
    finally:
        store.close()
