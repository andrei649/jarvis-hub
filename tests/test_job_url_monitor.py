"""URL monitor integration retains durable attempts and per-hop approval."""
import json
import re

import httpx
import pytest

from tests.test_job_scripts import make_runtime, scripts  # noqa: F401
from tests.test_job_url_executor import rig  # noqa: F401


@pytest.mark.asyncio
async def test_url_authoring_requires_live_screening(tmp_path, scripts):
    store, runner, job, *_ = make_runtime(tmp_path, scripts, no_agent=False)
    try:
        with pytest.raises(ValueError, match='URL'):
            runner.edit(job.id, options={'monitor_url':'https://example.com/watch'})
    finally:
        store.close()


def bind(tmp_path, scripts, rig):
    from agents.core.autonomy.jobs_url import url_payload_current
    store, runner, job, _, outputs, prompts=make_runtime(tmp_path, scripts, no_agent=False)
    rig.adapter.current=lambda payload: url_payload_current(store, payload)
    runner.bind_scripts(submit=lambda *a: pytest.fail('URL reached script intake'),
        get=rig.queue.get, find=lambda origin: rig.queue.list(origin=origin, limit=2))
    runner.bind_url_monitor(rig.adapter)
    job=runner.edit(job.id, options={'monitor_url':'https://example.com/watch', 'deliver':['ntfy']})
    return store, runner, job, outputs, prompts


@pytest.mark.asyncio
async def test_final_observation_baseline_and_unchanged_skip(tmp_path, scripts, rig):
    store, runner, job, outputs, prompts=bind(tmp_path, scripts, rig)
    try:
        for _ in range(2):
            await runner.fire(job.id)
            task=rig.queue.list()[0]
            await runner.reconcile_scripts()
            assert len(rig.requests)==len(outputs)
            await rig.worker.apply_decision(task.id, 'accept', decided_by='test owner')
            await rig.worker.tick()
            await runner.reconcile_scripts()
        assert len(rig.requests)==2 and len(outputs)==len(prompts)==1
        assert store.runs(job.id)[0].summary=='Suppressed: no_change'
    finally:
        store.close()


@pytest.mark.asyncio
async def test_redirect_waits_for_fresh_approval_then_finalizes(tmp_path, scripts, rig):
    store, runner, job, outputs, prompts=bind(tmp_path, scripts, rig)
    rig.state.response=lambda: httpx.Response(302, headers={'location':'/next', 'set-cookie':'session=secret-value'}, stream=httpx.ByteStream(b''))
    try:
        await runner.fire(job.id)
        first=rig.queue.list()[0]
        await rig.worker.apply_decision(first.id, 'accept', decided_by='test owner')
        await rig.worker.tick()
        await runner.reconcile_scripts()
        second=rig.queue.list()[0]
        assert second.id != first.id and second.status=='blocked'
        assert second.payload['url']=='https://example.com/next'
        assert not outputs and not prompts and len(rig.requests)==1
        await runner.reconcile_scripts()
        assert len(rig.queue.list())==2
        rig.state.response=lambda: httpx.Response(200, stream=httpx.ByteStream(b'final'))
        await rig.worker.apply_decision(second.id, 'accept', decided_by='test owner')
        await rig.worker.tick()
        await runner.reconcile_scripts()
        assert len(outputs)==len(prompts)==1 and store.runs(job.id)[0].status=='ok'
        assert 'cookie' not in rig.requests[-1].headers
    finally:
        store.close()


@pytest.mark.asyncio
async def test_restart_completes_persisted_capture_without_new_fetch(tmp_path, scripts, rig):
    from agents.core.autonomy.jobs import JobRunner, JobStore
    from agents.core.autonomy.jobs_url import url_payload_current
    store, runner, job, outputs, prompts=bind(tmp_path, scripts, rig)
    await runner.fire(job.id)
    task=rig.queue.list()[0]
    await rig.worker.apply_decision(task.id, 'accept', decided_by='test owner')
    await rig.worker.tick()
    store.close()
    reopened=JobStore(tmp_path/'jobs.db')
    runner=JobRunner(reopened, orch=runner._orch, scheduler=lambda:None, quiet=lambda:False)
    rig.adapter.current=lambda p: url_payload_current(reopened, p)
    runner.bind_scripts(submit=lambda *a: pytest.fail('replayed script'), get=rig.queue.get,
                        find=lambda origin: rig.queue.list(origin=origin, limit=2))
    runner.bind_url_monitor(rig.adapter)
    try:
        await runner.reconcile_scripts()
        await runner.reconcile_scripts()
        assert len(rig.requests)==len(prompts)==len(outputs)==1
        assert reopened.runs(job.id)[0].status=='ok'
    finally:
        reopened.close()


@pytest.mark.asyncio
async def test_configuration_edit_prevents_old_fetch(tmp_path, scripts, rig):
    store, runner, job, outputs, prompts=bind(tmp_path, scripts, rig)
    try:
        await runner.fire(job.id)
        task=rig.queue.list()[0]
        runner.edit(job.id, name='new generation')
        await rig.worker.apply_decision(task.id, 'accept', decided_by='test owner')
        await rig.worker.tick()
        await runner.reconcile_scripts()
        assert not rig.requests and not outputs and not prompts
    finally:
        store.close()


def test_production_coordinator_binds_narrow_executor(tmp_path, scripts, rig):
    from types import SimpleNamespace

    from agents.core.autonomy.executor import TaskExecutor
    from agents.core.autonomy_coordinator import AutonomyCoordinator
    store, runner, job, outputs, prompts=bind(tmp_path, scripts, rig)
    try:
        coordinator=AutonomyCoordinator(SimpleNamespace(autonomy=rig.worker, jobs=runner,
            secret_broker=SimpleNamespace(redact=rig.adapter.redact)))
        executor=TaskExecutor(execution_guard=rig.worker.execution_allowed)
        coordinator._wire_url_monitor(executor)
        assert executor.resolve('plugin.egress').__self__ is runner._script_runtime.url_adapter
        assert callable(store.url_screen)
    finally:
        store.close()


@pytest.mark.asyncio
async def test_ambiguous_enqueue_logs_safely_and_recovers_once(tmp_path, scripts, rig, monkeypatch, caplog):
    store, runner, job, outputs, prompts = bind(tmp_path, scripts, rig)
    submit = rig.adapter.submit

    def lost_response(payload, origin):
        submit(payload, origin)
        raise RuntimeError('credential=never-log-this')

    monkeypatch.setattr(rig.adapter, 'submit', lost_response)
    try:
        await runner.fire(job.id)
        assert 'URL monitor proposal outcome unknown' in caplog.text
        assert 'never-log-this' not in caplog.text
        await runner.reconcile_scripts()
        await runner.reconcile_scripts()
        assert len(rig.queue.list()) == 1
        task = rig.queue.list()[0]
        await rig.worker.apply_decision(task.id, 'accept', decided_by='test owner')
        await rig.worker.tick()
        await runner.reconcile_scripts()
        assert len(rig.requests) == len(outputs) == len(prompts) == 1
        assert store.runs(job.id)[0].status == 'ok'
    finally:
        store.close()


# ── a watched feed: only entries the job has not seen are news ────────────────────

def _post(n, text='text'):
    return {'id': f'tag:blog.example,2026:{n}', 'title': f'Post {n}', 'link': f'https://blog.example/{n}',
            'date': f'2026-03-{n % 28 + 1:02d}T08:00:00Z', 'summary': text}


def _rss(posts):
    return '<rss version="2.0"><channel><title>Blog</title>' + ''.join(
        f"<item><guid>{p['id']}</guid><title>{p['title']}</title><link>{p['link']}</link>"
        f"<pubDate>{p['date'][8:10]} Mar 2026 08:00:00 GMT</pubDate><description>{p['summary']}</description></item>"
        for p in posts) + '</channel></rss>'


def _atom(posts):
    return '<feed xmlns="http://www.w3.org/2005/Atom"><title>Blog</title>' + ''.join(
        f"<entry><id>{p['id']}</id><title>{p['title']}</title><link href=\"{p['link']}\"/>"
        f"<published>{p['date']}</published><summary>{p['summary']}</summary></entry>" for p in posts) + '</feed>'


def _json_feed(posts):
    return json.dumps({'version': 'https://jsonfeed.org/version/1.1', 'title': 'Blog', 'items': [
        {'id': p['id'], 'title': p['title'], 'url': p['link'], 'date_published': p['date'],
         'content_text': p['summary']} for p in posts]})


async def _observe(rig, runner, body):
    """One firing whose single GET, once approved, returns *body*."""
    rig.state.response = lambda: httpx.Response(200, stream=httpx.ByteStream(body.encode()))
    job = runner.store.list()[0]
    await runner.fire(job.id)
    await rig.worker.apply_decision(rig.queue.list()[0].id, 'accept', decided_by='test owner')
    await rig.worker.tick()
    await runner.reconcile_scripts()
    return runner.store.runs(job.id)[0]


def _told(prompt):
    """The monitor context the model was given."""
    return json.loads(re.search(r'\{"event".*\}', prompt).group())


def _reopen(tmp_path, runner, rig):
    from agents.core.autonomy.jobs import JobRunner, JobStore
    from agents.core.autonomy.jobs_url import url_payload_current
    store = JobStore(tmp_path/'jobs.db')
    resumed = JobRunner(store, orch=runner._orch, scheduler=lambda: None, quiet=lambda: False)
    rig.adapter.current = lambda p: url_payload_current(store, p)
    resumed.bind_scripts(submit=lambda *a: pytest.fail('URL reached script intake'), get=rig.queue.get,
                         find=lambda origin: rig.queue.list(origin=origin, limit=2))
    resumed.bind_url_monitor(rig.adapter)
    return store, resumed


@pytest.mark.asyncio
@pytest.mark.parametrize('feed', [_rss, _atom, _json_feed])
async def test_a_watched_feed_reports_only_its_new_entry_also_after_a_restart(tmp_path, scripts, rig, feed):
    store, runner, _, _, prompts = bind(tmp_path, scripts, rig)
    one, two, three, four = (_post(n) for n in range(1, 5))
    try:
        await _observe(rig, runner, feed([two, one]))
        first = _told(prompts[0])
        assert first['event'] == 'Monitor Baseline (first run)'
        assert [e['title'] for e in first['entries']] == ['Post 2', 'Post 1']

        for quiet in ([two, one], [one, two], [_post(2, 'corrected'), one], [two], [two, one], []):
            assert (await _observe(rig, runner, feed(quiet))).summary == 'Suppressed: no_change', quiet
        assert len(prompts) == 1

        assert (await _observe(rig, runner, feed([three, two, one]))).status == 'ok'
        news = _told(prompts[1])
        assert news['event'] == 'NEW FEED ENTRIES' and news['held_for_next_run'] == 0
        assert news['entries'] == [{k: three[k] for k in ('title', 'link', 'date', 'summary')}]
        assert 'Post 1' not in prompts[1] and 'Post 2' not in prompts[1]

        store.close()
        store, runner = _reopen(tmp_path, runner, rig)
        assert (await _observe(rig, runner, feed([one, three]))).summary == 'Suppressed: no_change'
        await _observe(rig, runner, feed([four, three, two, one]))
        assert len(prompts) == 3 and [e['title'] for e in _told(prompts[2])['entries']] == ['Post 4']
    finally:
        store.close()


@pytest.mark.asyncio
async def test_an_error_page_fails_the_run_and_forgets_no_seen_entry(tmp_path, scripts, rig):
    store, runner, _, _, prompts = bind(tmp_path, scripts, rig)
    try:
        await _observe(rig, runner, _rss([_post(1)]))
        broken = await _observe(rig, runner, '<html><body>Down for maintenance</body></html>')
        assert broken.status == 'failed' and 'did not return a readable feed' in broken.error
        await _observe(rig, runner, _rss([_post(2), _post(1)]))
        assert len(prompts) == 2 and [e['title'] for e in _told(prompts[1])['entries']] == ['Post 2']
    finally:
        store.close()


@pytest.mark.asyncio
async def test_more_new_entries_than_one_run_can_hold_are_all_reported_once(tmp_path, scripts, rig):
    store, runner, _, _, prompts = bind(tmp_path, scripts, rig)
    try:
        await _observe(rig, runner, _atom([_post(0)]))
        full = _atom([_post(n, 'long text ' * 60) for n in range(40, -1, -1)])
        titles = []
        for _ in range(12):
            if (await _observe(rig, runner, full)).summary == 'Suppressed: no_change':
                break
            news = _told(prompts[-1])
            titles += [e['title'] for e in news['entries']]
            assert news['held_for_next_run'] == 40 - len(titles)
        assert len(prompts) > 2 and titles == [f'Post {n}' for n in range(40, 0, -1)]
    finally:
        store.close()


@pytest.mark.asyncio
async def test_a_baseline_from_before_entries_were_remembered_still_counts_as_seen(tmp_path, scripts, rig):
    store, runner, job, _, prompts = bind(tmp_path, scripts, rig)
    try:
        await _observe(rig, runner, _rss([_post(2), _post(1)]))
        store._conn.execute('DELETE FROM job_monitor_seen')
        store._conn.commit()
        await _observe(rig, runner, _rss([_post(3), _post(2)]))
        assert [e['title'] for e in _told(prompts[1])['entries']] == ['Post 3']
        assert (await _observe(rig, runner, _rss([_post(1)]))).summary == 'Suppressed: no_change'
        runner.delete(job.id)
        assert store._conn.execute('SELECT COUNT(*) FROM job_monitor_seen').fetchone()[0] == 0
    finally:
        store.close()


@pytest.mark.asyncio
async def test_what_a_busy_feed_leaves_behind_is_bounded_and_its_listed_entries_stay_known(
        tmp_path, scripts, rig, monkeypatch):
    from agents.core.autonomy import jobs_monitor
    monkeypatch.setattr(jobs_monitor, 'MAX_SEEN_ENTRIES', 3)
    store, runner, _, _, prompts = bind(tmp_path, scripts, rig)
    try:
        await _observe(rig, runner, _rss([_post(n) for n in range(5)]))
        await _observe(rig, runner, _rss([_post(n) for n in range(5, 10)]))
        assert store._conn.execute('SELECT COUNT(*) FROM job_monitor_seen').fetchone()[0] == 5
        assert (await _observe(rig, runner, _rss([_post(n) for n in range(5, 10)]))).summary == 'Suppressed: no_change'
        assert len(prompts) == 2
    finally:
        store.close()


@pytest.mark.asyncio
async def test_a_new_baseline_after_an_edit_lists_the_whole_feed_whatever_came_in_between(tmp_path, scripts, rig):
    store, runner, job, _, prompts = bind(tmp_path, scripts, rig)
    try:
        await _observe(rig, runner, _rss([_post(1)]))
        runner.edit(job.id, action={**job.action, 'prompt': 'Another question'})
        await _observe(rig, runner, 'not a feed yet')
        await _observe(rig, runner, _rss([_post(2), _post(1)]))
        first = _told(prompts[2])
        assert first['event'] == 'Monitor Baseline (first readable feed)'
        assert [e['title'] for e in first['entries']] == ['Post 2', 'Post 1']
        assert (await _observe(rig, runner, _rss([_post(2), _post(1)]))).summary == 'Suppressed: no_change'
    finally:
        store.close()
