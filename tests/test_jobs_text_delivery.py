"""One output, independent owner decisions after interruption."""
import asyncio
import json
import os
import sqlite3
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from agents.core import estop, safe_mode
from agents.core.autonomy.jobs import JobRunner, JobStore
from agents.core.channels.delivery_ledger import note_partial, note_send_failure


class Sink:
    token = "fixture"
    api_base = "local"

    def __init__(self):
        self.sent = []
        self.result = "ok"

    async def send(self, text, **kwargs):
        self.sent.append(text)
        if self.result == "refused":
            note_send_failure(status=429)
        if self.result == "partial":
            note_send_failure(status=429)
            note_partial()
        if self.result == "lost":
            raise TimeoutError
        return self.result == "ok"


@pytest.fixture
def rig(tmp_path, monkeypatch):
    monkeypatch.setenv("AUTONOMY_OWNER_CHAT_ID", "891")
    monkeypatch.setattr(estop, "check_paused", lambda *a: False)
    monkeypatch.setattr(safe_mode, "enabled", lambda: False)
    orch = SimpleNamespace(channels={"first": Sink(), "telegram": Sink()})
    stores = []

    def start(quiet=False):
        store = JobStore(tmp_path / "jobs.db")
        stores.append(store)
        return JobRunner(store, orch=orch, scheduler=lambda: None, quiet=lambda: quiet)

    yield start, orch.channels
    for store in stores:
        store.close()


def create(runner):
    return runner.create(name="delivery", schedule_text="0 9 * * *",
                         action={"type": "remind", "message": "private original"},
                         options={"deliver": ["first", "telegram"], "repeat": 1})


@pytest.mark.asyncio
async def test_busy_delivery_gate_waits_without_consuming_another_run(rig):
    start, channels = rig
    r = start()
    job = create(r)
    with r.store.dispatch.gate(job.id, delivery=True) as acquired:
        assert acquired
        task = asyncio.create_task(r.fire(job.id))
        async with asyncio.timeout(5):
            while not r.store.deliveries.list():
                await asyncio.sleep(0.01)
        assert not task.done()
    assert (await asyncio.wait_for(task, 5)).status == "ok"
    assert channels["first"].sent == channels["telegram"].sent == ["private original"]
    assert r.store.get(job.id).attempts == 1


@pytest.mark.asyncio
async def test_paused_holds_do_not_starve_later_jobs_and_can_be_closed(rig):
    start, channels = rig
    r = start(quiet=True)
    paused = r.create(name="paused", schedule_text="0 9 * * *",
                      action={"type": "remind", "message": "waiting"})
    binding = r.text_delivery._binding(paused, "telegram", r.text_delivery.destination("telegram"))
    for _ in range(101):
        run = r.store.record_run(paused.id, started_at="start", finished_at="end", status="ok")
        r.store.deliveries.prepare(paused, run.id, "waiting", {"telegram": binding}, held=True)
    r.store.pause(paused.id, "owner paused")
    job = create(r)
    await r.fire(job.id)
    r = start()
    assert await r.flush_held() == 2
    assert channels["telegram"].sent == ["private original"]
    assert r.store.get(paused.id).paused_reason == "owner paused"
    row = r.store.deliveries.list(job_id=paused.id, open_only=True)[0]
    assert r.text_delivery.public(row)["can_acknowledge"]
    await r.text_delivery.review(row["id"], row["revision"], "acknowledge")
    assert r.store.held_count() == 100
    assert r.store.deliveries.preview(row["id"]) is None


@pytest.mark.asyncio
async def test_first_target_refusal_does_not_skip_second_or_hide_failure(rig):
    start, channels = rig
    r = start()
    job = create(r)
    channels["first"].result = "refused"
    await r.fire(job.id)
    sent, failed = r.store.deliveries.list()
    assert sent["status"] == "sent" and failed["status"] == "unsent"
    assert r.store.get(job.id).last_delivery_status == "failed"
    assert channels["telegram"].sent == ["private original"]


@pytest.mark.asyncio
async def test_retry_one_known_refusal_after_restart_never_reexecutes(rig):
    start, channels = rig
    runner = start()
    job = create(runner)
    channels["telegram"].result = "refused"
    run = await runner.fire(job.id)
    assert run.status == "failed"
    runner.store.close()
    r = start()
    failed, sent = r.store.deliveries.list()
    assert [sent["status"], failed["status"]] == ["sent", "unsent"]
    assert failed["run_id"] == sent["run_id"] == run.id
    assert "private original" not in json.dumps(r.text_delivery.public(failed))
    channels["telegram"].result = "ok"
    before = r.store.runs(job.id)
    result = await r.text_delivery.review(failed["id"], failed["revision"], "retry")
    assert result["status"] == "sent" and result["attempts"] == 2
    assert channels["first"].sent == ["private original"]
    assert channels["telegram"].sent == ["private original"] * 2
    assert r.store.runs(job.id) == before and r.store.get(job.id).attempts == 1
    assert not r.store.get(job.id).runnable
    for row in (failed, sent):
        with pytest.raises(ValueError):
            await r.text_delivery.review(row["id"], row["revision"], "retry")


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["partial", "lost", "bare_false"])
async def test_ambiguous_never_replayed_even_after_restart_and_ack(rig, failure):
    start, channels = rig
    r = start()
    job = create(r)
    channels["telegram"].result = failure
    await r.fire(job.id)
    r = start()
    [row] = r.store.deliveries.list(open_only=True)
    assert r.text_delivery.public(row)["status"] == "unknown"
    with pytest.raises(ValueError):
        await r.text_delivery.review(row["id"], row["revision"], "retry")
    assert r.store.deliveries.open_count(job.id) == 1
    assert any(p["code"] == "delivery_needs_review" for p in r.doctor()["problems"])
    closed = await r.text_delivery.review(row["id"], row["revision"], "acknowledge")
    assert closed["status"] == "acknowledged"
    assert not r.store.deliveries.list(open_only=True)
    assert len(channels["telegram"].sent) == 1


@pytest.mark.asyncio
async def test_retry_checks_live_authority_quiet_pause_and_destination(rig, monkeypatch):
    start, channels = rig
    r = start()
    job = create(r)
    channels["telegram"].result = "refused"
    await r.fire(job.id)
    [row] = r.store.deliveries.list(open_only=True)

    async def refused(runner):
        assert not runner.text_delivery.public(row)["can_retry"]
        with pytest.raises(ValueError):
            await runner.text_delivery.review(row["id"], row["revision"], "retry")

    await refused(start(quiet=True))
    r.store.pause(job.id, "review")
    await refused(r)
    r.store.resume(job.id)
    for module, name in [(safe_mode, "enabled"), (estop, "check_paused")]:
        with monkeypatch.context() as patch:
            patch.setattr(module, name, lambda *a: True)
            await refused(r)
    with monkeypatch.context() as patch:
        patch.setenv("AUTONOMY_OWNER_CHAT_ID", "892")
        await refused(r)
    with monkeypatch.context() as patch:
        patch.setattr(channels["telegram"], "token", "different")
        await refused(r)
    r.store.edit(job.id, action={"type": "remind", "message": "replacement"})
    await refused(r)
    assert channels["telegram"].sent == ["private original"]
    r.store.delete(job.id)
    assert r.store.deliveries.get(row["id"]) is None


@pytest.mark.asyncio
async def test_held_cancelled_send_does_not_repeat_or_lose_next_target(rig):
    start, channels = rig
    r = start(quiet=True)
    job = create(r)
    await r.fire(job.id)
    assert r.store.held_count() == 2
    r = start()
    entered = asyncio.Event()

    async def wait(text):
        entered.set()
        await asyncio.Event().wait()

    channels["first"].send = wait
    task = asyncio.create_task(r.flush_held())
    await asyncio.wait_for(entered.wait(), 5)
    row = next(x for x in r.store.deliveries.list(open_only=True) if x["status"] == "sending")
    with pytest.raises(ValueError):
        await start().text_delivery.review(row["id"], row["revision"], "acknowledge")
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    r = start()
    assert await r.flush_held() == 1
    assert channels["telegram"].sent == ["private original"]
    assert await r.flush_held() == 0
    assert [r.text_delivery.public(x)["status"] for x in r.store.deliveries.list()] == ["sent", "unknown"]


@pytest.mark.asyncio
async def test_a_message_is_still_sent_when_the_job_status_word_cannot_be_written(rig, monkeypatch):
    start, channels = rig
    r = start()
    job = create(r)
    write, failed = r.text_delivery._latest, []

    def busy_once(*args):
        if not failed:
            failed.append(args)
            raise sqlite3.OperationalError("database is locked")
        write(*args)

    monkeypatch.setattr(r.text_delivery, "_latest", busy_once)
    assert (await r.fire(job.id)).status == "ok"
    assert failed and channels["first"].sent == channels["telegram"].sent == ["private original"]
    assert [x["status"] for x in r.store.deliveries.list()] == ["sent", "sent"]


@pytest.mark.asyncio
async def test_process_exit_inside_second_send_preserves_all_three_decisions(rig, tmp_path):
    start, channels = rig
    r = start()
    job = r.create(name="restart", schedule_text="0 9 * * *",
                   action={"type": "remind", "message": "original"},
                   options={"deliver": ["first", "second", "third"], "repeat": 1})
    r.store.update(job.id, last_delivery_status="ok")   # an earlier run's
    r.store.close()
    # Exit before any finally block can settle the second receipt or finish the run.
    code = """
import asyncio, os, sys
from types import SimpleNamespace
from agents.core import estop, safe_mode
from agents.core.autonomy.jobs import JobRunner, JobStore
estop.check_paused = lambda *a: False
safe_mode.enabled = lambda: False
async def ok(text):
    return True
async def interrupt(text):
    os._exit(23)
channels = {k: SimpleNamespace(send=f) for k, f in
            [('first', ok), ('second', interrupt), ('third', ok)]}
r = JobRunner(JobStore(sys.argv[1]), orch=SimpleNamespace(channels=channels),
              scheduler=lambda: None, quiet=lambda: False)
asyncio.run(r.fire(sys.argv[2]))
"""
    proc = subprocess.run([sys.executable, "-c", code, str(tmp_path / "jobs.db"), job.id],
                          cwd=Path(__file__).resolve().parents[1], timeout=60, check=False,
                          env={**os.environ, "JARVIS_HOME": str(tmp_path / "isolated"),
                               "PYTHON_DOTENV_DISABLED": "1", "JARVIS_TESTING": "1"})
    assert proc.returncode == 23
    channels.update(second=Sink(), third=Sink())
    r = start()
    r.register_all()
    third, second, first = r.store.deliveries.list()
    assert [r.text_delivery.public(x)["status"] for x in (first, second, third)] == [
        "sent", "unknown", "unsent"]
    assert r.store.get(job.id).last_delivery_status == "unknown"
    for row in (first, second):
        with pytest.raises(ValueError):
            await r.text_delivery.review(row["id"], row["revision"], "retry")
    await r.text_delivery.review(third["id"], third["revision"], "retry")
    assert channels["third"].sent == ["original"]
    assert r.store.get(job.id).last_delivery_status == "unknown", "the second one is still open"
    assert not channels["first"].sent and not channels["second"].sent
    assert r.store.get(job.id).attempts == 1
    assert r.store.deliveries.open_count(job.id) == 1
    assert r.store.deliveries.preview(second["id"])["text"] == "original"
