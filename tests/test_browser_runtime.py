"""The selected browser plan is exact, bounded, and inert without owner authority."""
import asyncio
import importlib.util
from types import SimpleNamespace

import pytest


def test_windows_chrome_readiness_uses_the_binary_it_launches(monkeypatch, tmp_path):
    from agents.core import browser_runtime as runtime

    chrome = tmp_path / 'Google' / 'Chrome' / 'Application' / 'chrome.exe'
    chrome.parent.mkdir(parents=True)
    chrome.touch()
    monkeypatch.setattr(runtime.sys, 'platform', 'win32')
    monkeypatch.setenv('PROGRAMFILES', str(tmp_path))
    monkeypatch.setenv('PROGRAMFILES(X86)', str(tmp_path / 'absent'))
    monkeypatch.setenv('LOCALAPPDATA', str(tmp_path / 'absent'))
    assert runtime._chrome_binary() == str(chrome)
    assert runtime._launch_target() == {'executable_path': str(chrome)}


@pytest.mark.asyncio
async def test_orphan_reap_accepts_windows_playwright_driver_path(monkeypatch, tmp_path):
    import tempfile

    from agents.core import browser_session
    from agents.core.browser_profile import create_owned_profile
    from agents.core.browser_session import BrowserOwnershipJournal

    monkeypatch.setattr(browser_session, '_WINDOWS', True)
    monkeypatch.setattr(tempfile, 'tempdir', str(tmp_path))
    profile, identity = create_owned_profile()
    path = tmp_path / ('a' * 32 + '.json')
    journal = BrowserOwnershipJournal(tmp_path)
    record = {'profile': str(profile), 'profile_identity': identity, 'native': None,
              'owner_process': [1, 1.0], 'controller': [2, 2.0]}
    monkeypatch.setattr(journal, 'read', lambda _path: record)
    monkeypatch.setattr(journal, 'remove', lambda _sid: None)

    class Controller:
        def create_time(self):
            return 2.0
        def is_running(self):
            return True
        def exe(self):
            return r'C:\Python\Lib\site-packages\playwright\driver\node.exe'
        def cmdline(self):
            return [self.exe(), r'C:\Python\Lib\site-packages\playwright\driver\package\cli.js',
                    'run-driver']
        def terminate(self):
            pass
        def wait(self, timeout):
            return 0

    controller = Controller()
    import psutil
    monkeypatch.setattr(psutil, 'Process', lambda pid: controller if pid == 2 else (_ for _ in ()).throw(psutil.NoSuchProcess(pid)))
    monkeypatch.setattr(psutil, 'process_iter', lambda _attrs: [])
    assert await journal.reap_entry(path) is True
    assert not profile.exists()


def test_driver_path_match_keeps_posix_identity_semantics(monkeypatch):
    from agents.core import browser_session

    monkeypatch.setattr(browser_session, '_WINDOWS', False)
    assert browser_session._is_playwright_driver(['/usr/lib/playwright/driver/node'])
    assert not browser_session._is_playwright_driver([r'C:\Lib\Playwright\Driver\node.exe'])
    monkeypatch.setattr(browser_session, '_WINDOWS', True)
    command = [r'C:\Lib\Playwright\Driver\node.exe',
               r'C:\Lib\Playwright\Driver\package\cli.js', 'run-driver']
    assert browser_session._is_playwright_driver(command)
    assert not browser_session._is_playwright_driver([r'C:\editor.exe', *command[1:]])


@pytest.mark.asyncio
async def test_real_driver_mutation_requires_exact_live_task_bound_step():
    from agents.core.browser_kernel import BrowserActionExecutor, approved_step_scope
    from agents.core.kernel import Decision, Verdict

    class Driver:
        requires_kernel = True
        def __init__(self):
            self.calls = []
        async def click(self, **kwargs):
            self.calls.append(kwargs)
            return {'clicked': kwargs['selector']}

    driver = Driver()
    actions = []
    def kernel(action, *, approval_check):
        actions.append(action)
        return Decision(Verdict.GRANT if approval_check(action) else Verdict.QUEUE, tier=3)

    executor = BrowserActionExecutor(driver, authorizer=kernel)
    task = SimpleNamespace(id=42, agent='jarvis', origin='generated')
    step = {'action': 'click', 'selector': '#submit'}
    assert (await executor.perform(step)).status == 'refused'
    with approved_step_scope(task, 'a' * 64, 2, step, lambda: True):
        from asyncio import create_task

        assert (await create_task(executor.perform(step))).status == 'refused'
        assert (await executor.perform({'action': 'click', 'selector': '#other'})).status == 'refused'
        assert (await executor.perform(step)).status == 'completed'
    assert driver.calls == [{'selector': '#submit'}]
    assert actions[0].payload == {
        'action': 'click', 'args': {'selector': '#submit'}, 'risk_tier': 3,
        'approved_task_id': 42, 'plan_sha256': 'a' * 64, 'step_index': 2,
    }


@pytest.mark.asyncio
@pytest.mark.parametrize(('method', 'kwargs'), [
    ('click', {'selector': '#go'}),
    ('type', {'selector': '#go', 'text': 'x'}),
    ('submit', {'selector': '#go'}),
    ('execute_js', {'script': '1+1'}),
    ('upload', {'selector': '#go', 'paths': '/tmp/none'}),
    ('download', {'selector': '#go'}),
])
async def test_direct_real_driver_mutation_refuses_before_browser_start(method, kwargs):
    from agents.core.browser_playwright import PlaywrightBrowserDriver, PlaywrightHostDisabled

    driver = PlaywrightBrowserDriver(host_enabled=True)
    with pytest.raises(PlaywrightHostDisabled, match='approved browser step required'):
        await getattr(driver, method)(**kwargs)
    assert driver.profile_dir is None


@pytest.mark.asyncio
async def test_close_failure_retains_owned_profile_until_verified_retry():
    from agents.core.browser_playwright import PlaywrightBrowserDriver, PlaywrightDriverError
    from agents.core.browser_profile import create_owned_profile

    class Context:
        fails = True
        async def close(self):
            if self.fails:
                raise RuntimeError('close failed')

    context = Context()
    profile, identity = create_owned_profile()
    (profile / 'marker').write_text('owned')
    driver = PlaywrightBrowserDriver(host_enabled=True)
    driver._context = context
    driver._profile_dir = profile
    driver._profile_identity = identity
    with pytest.raises(PlaywrightDriverError, match='browser_cleanup_unverified'):
        await driver.close()
    assert driver._context is context and profile.exists()
    context.fails = False
    await driver.close()
    assert driver._context is None and driver.profile_dir is None and not profile.exists()


@pytest.mark.asyncio
async def test_runtime_retains_uncertain_driver_and_blocks_next_proposal(tmp_path, monkeypatch):
    from agents.core.browser_runtime import BrowserPlanRefused, BrowserRuntime

    profile = tmp_path / 'nerva-browser-retained'
    profile.mkdir()
    monkeypatch.setenv('JARVIS_HOME', str(tmp_path))

    class Driver:
        requires_kernel = False
        fails = True
        profile_dir = profile
        def set_transport(self, resolver):
            self.resolver = resolver
        def set_url_guard(self, guard):
            self.guard = guard
        async def navigate(self, *, url):
            return {'url': url}
        async def close(self):
            if self.fails:
                raise RuntimeError('uncertain close')
            profile.rmdir()

    driver = Driver()
    runtime = BrowserRuntime(queue=None, approved_task=lambda: SimpleNamespace(agent='jarvis'),
                             authorizer=None, enqueue=None, execution_check=lambda _: True,
                             fixture_origin='http://fixture.browser.test:45678',
                             driver_factory=lambda: driver)
    monkeypatch.setattr(runtime, '_ready', lambda: None)
    monkeypatch.setattr(runtime, '_current', lambda task, args: True)
    monkeypatch.setattr(runtime, 'preflight', lambda args: args)
    answer = await runtime.execute({'steps': [
        {'action': 'navigate', 'url': 'http://fixture.browser.test:45678/'},
    ]})
    assert answer == {'ok': False, 'reason': 'browser_cleanup_unverified'}
    assert runtime._uncertain_drivers == [driver] and profile.exists()
    monkeypatch.undo()
    with pytest.raises(BrowserPlanRefused, match='browser_cleanup_unverified'):
        runtime._ready()
    driver.fails = False
    assert await runtime.reap_uncertain() is True
    assert runtime._uncertain_drivers == [] and not profile.exists()


@pytest.mark.asyncio
async def test_close_and_reaper_remove_the_same_record_once(tmp_path, monkeypatch):
    import threading

    from agents.core.browser_runtime import BrowserRuntime

    monkeypatch.setenv('JARVIS_HOME', str(tmp_path))
    runtime = BrowserRuntime(queue=None, approved_task=None, authorizer=None, enqueue=None,
                             execution_check=None)
    loop = asyncio.get_running_loop()
    entered, release = asyncio.Event(), threading.Event()
    removed = []

    class Driver:
        async def close(self):
            pass

    def remove(sid):
        removed.append(sid)
        loop.call_soon_threadsafe(entered.set)
        assert release.wait(5)

    monkeypatch.setattr(runtime.journal, 'remove', remove)
    closing = asyncio.create_task(runtime._close_driver(Driver(), 'record'))
    try:
        await asyncio.wait_for(entered.wait(), 5)
        # Let the reaper start while the first removal is still in flight.
        loop.call_soon(release.set)
        assert await runtime.reap_uncertain()
    finally:
        release.set()
        closed = await closing
    assert closed
    assert removed == ['record']


@pytest.mark.asyncio
@pytest.mark.parametrize('cancels', [1, 2])
async def test_hanging_close_retains_owner_across_cancellation_and_bounded_reaper(
    tmp_path, monkeypatch, cancels,
):
    from agents.core.browser_runtime import BrowserRuntime

    entered = asyncio.Event()
    release = asyncio.Event()
    profile = tmp_path / 'nerva-browser-retained'
    profile.mkdir()
    monkeypatch.setenv('JARVIS_HOME', str(tmp_path))

    class Driver:
        requires_kernel = False
        profile_dir = profile
        def set_transport(self, _resolver):
            pass
        def set_url_guard(self, _guard):
            pass
        async def navigate(self, *, url):
            return {'url': url}
        async def close(self):
            entered.set()
            await release.wait()
            profile.rmdir()

    driver = Driver()
    runtime = BrowserRuntime(queue=None, approved_task=lambda: SimpleNamespace(agent='jarvis'),
                             authorizer=None, enqueue=None, execution_check=lambda _: True,
                             fixture_origin='http://fixture.browser.test:45678',
                             driver_factory=lambda: driver)
    monkeypatch.setattr(runtime, '_ready', lambda: None)
    monkeypatch.setattr(runtime, '_current', lambda task, args: True)
    monkeypatch.setattr(runtime, 'preflight', lambda args: args)
    monkeypatch.setattr('agents.core.browser_runtime.CLOSE_WAIT_SECONDS', 0.05, raising=False)
    running = asyncio.create_task(runtime.execute({'steps': [
        {'action': 'navigate', 'url': 'http://fixture.browser.test:45678/'},
    ]}))
    await asyncio.wait_for(entered.wait(), 2)
    try:
        for _ in range(cancels):
            running.cancel()
            await asyncio.sleep(0)
        done, _ = await asyncio.wait({running}, timeout=0.3)
        assert running in done, 'cancelled browser run remained stuck in close'
        with pytest.raises(asyncio.CancelledError):
            await running
        assert runtime._uncertain_drivers == [driver]
        assert profile.exists()
        assert await asyncio.wait_for(runtime.reap_uncertain(), 1) is False
        assert runtime._uncertain_drivers == [driver]
        release.set()
        for _ in range(3):
            if await asyncio.wait_for(runtime.reap_uncertain(), 1):
                break
            await asyncio.sleep(0.02)
        else:
            pytest.fail('bounded cleanup retry never settled')
        assert runtime._uncertain_drivers == [] and not profile.exists()
    finally:
        release.set()
        if not running.done():
            running.cancel()
        await asyncio.gather(running, return_exceptions=True)


@pytest.mark.parametrize('plan', [
    [],
    [{'action': 'navigate', 'url': 'https://example.com'}] * 21,
    [{'action': 'execute_js', 'script': 'alert(1)'}],
    [{'action': 'navigate', 'url': 'https://example.com', 'allowlist': ['example.com']}],
    [{'action': 'navigate', 'url': 'file:///etc/passwd'}],
    [{'action': 'navigate', 'url': 'https://exa\nmple.com/'}],
    [{'action': 'navigate', 'url': 'https://example.com/' + 'x' * 2000}],
    [{'action': 'navigate', 'url': 'https://example.com/'},
     {'action': 'click', 'selector': 'x' * 513}],
    [{'action': 'click', 'selector': '#x', 'approved_task_id': 1}],
    [{'action': 'type', 'selector': '#x', 'text': 'x' * 4001}],
    [{'action': 'wait', 'timeout_ms': 30001}],
])
def test_browser_plan_rejects_unapproved_shape_and_bounds(plan):
    from agents.core.browser_runtime import BrowserPlanRefused, validate_browser_plan

    with pytest.raises(BrowserPlanRefused):
        validate_browser_plan({'steps': plan})


def test_browser_plan_canonical_bytes_are_stable_and_preserve_exact_step():
    from agents.core.browser_runtime import validate_browser_plan

    first = validate_browser_plan({'steps': [
        {'action': 'navigate', 'url': 'https://example.com/path?x=1'},
        {'action': 'snapshot', 'selector': 'body'},
        {'action': 'click', 'selector': '#submit'},
    ]})
    second = validate_browser_plan({'steps': [
        {'url': 'https://example.com/path?x=1', 'action': 'navigate'},
        {'selector': 'body', 'action': 'snapshot'},
        {'selector': '#submit', 'action': 'click'},
    ]})
    assert first.steps == second.steps
    assert first.sha256 == second.sha256
    assert first.steps[0]['url'] == 'https://example.com/path?x=1'


def test_unreadable_ownership_records_disable_the_browser_without_breaking_hub_start(monkeypatch):
    from agents.core.browser_runtime import BrowserPlanRefused, BrowserRuntime
    from agents.core.browser_session import BrowserOwnershipJournal, SessionRefused

    def unavailable(_self):
        raise SessionRefused('browser_journal_unavailable')

    monkeypatch.setattr(BrowserOwnershipJournal, 'entries', unavailable)
    runtime = BrowserRuntime(queue=None, approved_task=None, authorizer=None,
                             enqueue=None, execution_check=None)
    assert not runtime.ready()
    with pytest.raises(BrowserPlanRefused, match='browser_cleanup_unverified'):
        runtime._ready()


def test_readiness_requires_all_server_prerequisites_and_ignores_private_optin(monkeypatch):
    from agents.core import browser_runtime as runtime

    queue = SimpleNamespace(mediation_mode='enforce')
    def gate(action):
        return action
    monkeypatch.setattr(importlib.util, 'find_spec', lambda name: object())
    monkeypatch.setattr(runtime, '_chrome_binary', lambda: '/installed/chrome')
    monkeypatch.setenv('JARVIS_UNIFIED_ACTION_API', '1')
    monkeypatch.setenv('JARVIS_ACTION_KERNEL', '1')
    monkeypatch.setenv('JARVIS_PLAYWRIGHT_HOST', '1')
    monkeypatch.setenv('JARVIS_PLAYWRIGHT_BROWSER', 'chromium')
    monkeypatch.delenv('JARVIS_BROWSER_ALLOWED_DOMAINS', raising=False)
    monkeypatch.setenv('JARVIS_BROWSER_ALLOW_PRIVATE_URLS', '1')
    assert runtime.local_browser_ready(kernel=gate, queue=queue) is False
    monkeypatch.setenv('JARVIS_BROWSER_ALLOWED_DOMAINS', 'example.com')
    assert runtime.local_browser_ready(kernel=gate, queue=queue) is True
    monkeypatch.setenv('JARVIS_PLAYWRIGHT_BROWSER', 'firefox')
    assert runtime.local_browser_ready(kernel=gate, queue=queue) is False
    monkeypatch.setenv('JARVIS_PLAYWRIGHT_BROWSER', 'chromium')
    queue.mediation_mode = 'off'
    assert runtime.local_browser_ready(kernel=gate, queue=queue) is False


def test_browser_policy_refuses_ssrf_checker_exception_and_bad_url(monkeypatch):
    from agents.core.browser_agent import BrowserPolicy

    def broken(_url):
        raise RuntimeError('DNS unavailable')

    monkeypatch.setattr('agents.core.security.ssrf.check_ssrf', broken)
    policy = BrowserPolicy(['example.com'])
    assert policy.domain_allowed('https://example.com/')[0] is False
    for url in ('ftp://example.com/', 'https://user:pass@example.com/',
                'https://example.com:bad/', 'https://evil-example.com/'):
        assert policy.domain_allowed(url)[0] is False


def test_public_pin_rejects_mixed_or_invalid_dns_answer():
    from agents.core.browser_transport import BrowserTransportRefused, PinnedResolver

    for ips in (['93.184.216.34', '127.0.0.1'], ['93.184.216.34', 'not-an-ip']):
        pins = PinnedResolver(resolver=lambda _host, *, mode, answers=ips: (answers, None))
        with pytest.raises(BrowserTransportRefused):
            pins.pin('https://example.com/')
        assert pins.pinned_hosts() == frozenset()


@pytest.mark.asyncio
async def test_real_kernel_browser_receipt_is_exact_and_taint_still_queues():
    from agents.core.autonomy.policy import AutonomyPolicy
    from agents.core.browser_kernel import approved_step_scope, browser_receipt_matches
    from agents.core.kernel import Action, Verdict, authorize

    task = SimpleNamespace(id=19, agent='jarvis', origin='generated')
    step = {'action': 'click', 'selector': '#go'}
    payload = {'action': 'click', 'args': {'selector': '#go'}, 'risk_tier': 3,
               'approved_task_id': 19, 'plan_sha256': 'f' * 64, 'step_index': 1}
    action = Action(kind='browser.step', agent='jarvis', origin='generated', payload=payload)
    policy = AutonomyPolicy()
    assert authorize(action, policy=policy,
                     approval_check=browser_receipt_matches).verdict is Verdict.QUEUE
    with approved_step_scope(task, 'f' * 64, 1, step, lambda: True):
        assert authorize(action, policy=policy,
                         approval_check=browser_receipt_matches).verdict is Verdict.GRANT
        assert authorize(action, policy=AutonomyPolicy(mode='ask'),
                         approval_check=browser_receipt_matches).verdict is Verdict.QUEUE
        changed = Action(kind='browser.step', agent='jarvis', origin='generated',
                         payload={**payload, 'args': {'selector': '#other'}})
        assert authorize(changed, policy=policy,
                         approval_check=browser_receipt_matches).verdict is Verdict.QUEUE
        tainted = Action(kind='browser.step', agent='jarvis', origin='external', payload=payload)
        assert authorize(tainted, policy=policy,
                         approval_check=browser_receipt_matches).verdict is Verdict.QUEUE
    external_task = SimpleNamespace(id=19, agent='jarvis', origin='external')
    with approved_step_scope(external_task, 'f' * 64, 1, step, lambda: True):
        assert browser_receipt_matches(tainted) is True
        assert authorize(tainted, policy=policy,
                         approval_check=browser_receipt_matches).verdict is Verdict.QUEUE


# ── recording one approved run ────────────────────────────────────────────────────

_ORIGIN = 'http://fixture.browser.test:45678'
_OWNER = {'X-Admin-Token': 'browser-admin'}


class _Screencast:
    """Playwright's ``page.screencast``: a growing scratch file, copied to ``path`` on stop."""

    def __init__(self, scratch, *, size=2_000, broken=None):
        self.scratch, self.size, self.broken = scratch, size, broken
        self.started, self.path = [], None

    async def start(self, *, path, fps, size):
        if self.broken == 'start':
            raise RuntimeError('private page detail')
        self.started.append({'fps': fps, 'size': size})
        self.path = path
        self.scratch.write_bytes(b'v' * self.size)
        self._impl_obj = SimpleNamespace(
            _artifact=SimpleNamespace(_initializer={'absolutePath': str(self.scratch)}))

    async def stop(self):
        if self.broken == 'stop':
            raise RuntimeError('private page detail')
        from pathlib import Path

        Path(self.path).write_bytes(self.scratch.read_bytes())


@pytest.fixture
async def recording_rig(tmp_path, monkeypatch):
    """The hub's own tool, queue, worker, kernel and routes; only Playwright is a stand-in."""
    import httpx

    from agents import web
    from agents.core import browser_recording, browser_runtime
    from agents.core.autonomy.executor import TaskExecutor
    from agents.core.autonomy.policy import AutonomyPolicy
    from agents.core.autonomy.queue import TaskQueue
    from agents.core.autonomy.worker import AutonomyWorker
    from agents.core.autonomy_coordinator import AutonomyCoordinator
    from agents.core.browser_playwright import PlaywrightBrowserDriver
    from agents.core.kernel.binding import make_action_kernel
    from agents.core.security.capability import KillSwitch
    from tests.test_h28_playwright_driver import FakeManager
    from tests.test_task_mediation_evidence import _head_anchor, _signer

    monkeypatch.setenv('JARVIS_HOME', str(tmp_path / 'data'))
    for name in ('JARVIS_ACTION_KERNEL', 'JARVIS_UNIFIED_ACTION_API', 'JARVIS_PLAYWRIGHT_HOST'):
        monkeypatch.setenv(name, '1')
    monkeypatch.setattr(browser_runtime, 'local_browser_ready', lambda **_kwargs: True)
    package, installed = tmp_path / 'playwright', tmp_path / 'browsers'
    (package / 'driver' / 'package').mkdir(parents=True)
    (package / 'driver' / 'package' / 'browsers.json').write_text(
        '{"browsers": [{"name": "chromium", "revision": "1"}, {"name": "ffmpeg", "revision": "7"}]}')
    monkeypatch.setattr(browser_recording, '_playwright_package', lambda: package)
    monkeypatch.setenv('PLAYWRIGHT_BROWSERS_PATH', str(installed))
    recorder = browser_recording.recorder_path()
    recorder.parent.mkdir(parents=True)
    recorder.touch()

    path = tmp_path / 'queue.db'
    queue = TaskQueue(str(path), mediation_mode='enforce', mediation_signer=_signer(),
                      mediation_head_anchor=_head_anchor(path), mediation_scope='global').initialize()
    worker = AutonomyWorker(queue, policy=AutonomyPolicy())
    orch = SimpleNamespace(agents={}, autonomy=worker, autonomy_queue=queue, intent_log=None,
                           kill_switch=KillSwitch(tmp_path / 'kill.json'), capabilities=None,
                           budget_ledger=None, loop_detector=None, permission_gate=None)
    worker.bind_mediation(make_action_kernel(orch), _signer())
    coordinator = AutonomyCoordinator(orch)
    coordinator._wire_agent_tool_runtime(action_kernel=worker.kernel_gate,
                                         _browser_fixture_origin=_ORIGIN)
    monkeypatch.setattr(web, 'orch', orch)
    monkeypatch.setattr(web, 'USER_TOKEN', 'browser-user')
    monkeypatch.setattr(web, 'ADMIN_TOKEN', 'browser-admin')
    executor = TaskExecutor(execution_guard=worker.execution_allowed)
    executor.register('toolrpc.browser_run', coordinator._approved_desktop_tool_rpc_execute)
    worker.executor = executor.execute
    runtime = orch.tool_rpc._tools['browser_run']['handler'].__self__
    drivers = []

    def make_driver():
        manager = FakeManager()
        manager.playwright.page.screencast = rig.screencast
        drivers.append(PlaywrightBrowserDriver(host_enabled=True, allow_private_urls=True,
                                               playwright_factory=lambda: manager))
        return drivers[-1]

    runtime.driver_factory = make_driver
    client = httpx.AsyncClient(transport=httpx.ASGITransport(app=web.app),
                               base_url='http://testserver')

    async def ask(**extra):
        steps = extra.pop('steps', [{'action': 'navigate', 'url': _ORIGIN + '/'}])
        answer = await client.post('/api/toolrpc/call', headers={'X-User-Token': 'browser-user'},
                                   json={'tool': 'browser_run', 'args': {'steps': steps, **extra}})
        return answer.json()

    async def approve(task_id):
        await worker.apply_decision(task_id, 'accept', decided_by='owner')
        await worker.tick()
        return queue.get(task_id).result['result']

    rig = SimpleNamespace(
        queue=queue, worker=worker, orch=orch, runtime=runtime, client=client, ask=ask,
        approve=approve, drivers=drivers, recorder=recorder,
        screencast=_Screencast(tmp_path / 'scratch.webm'),
        folder=tmp_path / 'data' / 'browser_recordings',
        files=lambda: sorted(item.name for item in (tmp_path / 'data' / 'browser_recordings').glob('*')))
    try:
        yield rig
    finally:
        await client.aclose()
        queue.close()


@pytest.mark.asyncio
async def test_a_browser_run_is_recorded_only_when_the_approved_request_asked_for_it(recording_rig):
    rig = recording_rig
    for extra in ({}, {'record': False}):
        plain = await rig.ask(**extra)
        assert plain['reason'] == 'approval_required', plain
        task = rig.queue.get(plain['task_id'])
        assert 'record' not in task.payload['args'] and 'privacy_note' not in task.payload
        result = await rig.approve(task.id)
        assert result['ok'] is True and 'recording' not in result
    assert rig.screencast.started == [] and rig.files() == []

    asked = await rig.ask(record=True)
    assert asked['reason'] == 'approval_required', asked
    assert rig.screencast.started == [] and rig.files() == []       # nothing before the approval
    result = await rig.approve(asked['task_id'])
    assert result['ok'] is True and len(result['trace']) == 1
    recording = result['recording']
    assert recording['bytes'] == 2_000 and recording['stopped_early'] is False
    assert rig.files() == [recording['file'].removeprefix('browser_recordings/')]
    assert (rig.folder / rig.files()[0]).read_bytes() == b'v' * 2_000


@pytest.mark.asyncio
async def test_every_card_that_can_approve_a_recorded_run_shows_the_privacy_note(
        recording_rig, monkeypatch):
    from agents.cli import chat_prompts, nerva
    from agents.core.acp.render import card_tool_call
    from agents.core.approval_commands import request_text
    from agents.core.autonomy import approval_contract
    from agents.core.autonomy.dry_run import preview_task
    from agents.core.autonomy.escalation import render_escalation
    from agents.core.autonomy.inbox import build_decision_card
    from agents.core.browser_recording import PRIVACY_NOTE

    rig = recording_rig
    long_steps = [{'action': 'navigate', 'url': _ORIGIN + '/' + 'p' * 900}]
    asked = await rig.ask(record=True, steps=long_steps)
    task = rig.queue.get(asked['task_id'])
    assert 'video' in task.title
    for said in ('everything', 'not encrypted', 'until you delete it'):
        assert said in PRIVACY_NOTE
    row = task.to_dict()
    chat_card, listed = [], []
    monkeypatch.setattr(chat_prompts, '_say', lambda _ctx, line='': chat_card.append(line))
    chat_prompts.render_card(SimpleNamespace(), row)
    nerva.cmd_approvals(SimpleNamespace(action='list', json=False), SimpleNamespace(
        say=listed.append, client=lambda: SimpleNamespace(get=lambda _path: {'pending': [row]})))
    chat, _code = request_text(rig.orch, approval_contract.view(rig.orch, str(task.id)))
    shown = {
        'telegram card': build_decision_card(task)['text'].replace('\\', ''),
        'chat /approve': chat,
        'terminal card': '\n'.join(chat_card),
        'nerva approvals list': '\n'.join(listed),
        'editor': str(card_tool_call(row)),
        'escalation': render_escalation(row),
        'inbox preview': preview_task(row)['summary'],
        'docket effects': str([item['value'] for item in preview_task(row)['effects']]),
    }
    assert [name for name, text in shown.items() if PRIVACY_NOTE not in text] == []


@pytest.mark.asyncio
async def test_a_recorded_run_whose_card_lost_the_note_or_the_request_does_not_run(recording_rig):
    rig = recording_rig
    asked = await rig.ask(record=True)
    payload = dict(rig.queue.get(asked['task_id']).payload)
    payload.pop('privacy_note')
    task_id = rig.runtime.enqueue('jarvis', 'toolrpc.browser_run', 'Run', payload=payload,
                                  risk_tier=3, autonomy_level='ask', origin='user')
    assert (await rig.approve(task_id)) == {'ok': False, 'reason': 'browser_approval_invalid'}

    plain = await rig.ask()
    args = dict(rig.queue.get(plain['task_id']).payload['args'], record=True)
    from agents.core.browser_recording import PRIVACY_NOTE
    changed = rig.runtime.enqueue('jarvis', 'toolrpc.browser_run', 'Run', risk_tier=3,
                                  autonomy_level='ask', origin='user',
                                  payload={'tool': 'browser_run', 'target': 'browser_run',
                                           'args': args, 'privacy_note': PRIVACY_NOTE})
    await rig.worker.apply_decision(changed, 'accept', decided_by='owner')
    await rig.worker.tick()
    assert 'approved_payload_changed' in str(rig.queue.get(changed).result)
    assert rig.drivers == [] and rig.files() == []


@pytest.mark.asyncio
async def test_a_missing_recorder_is_refused_by_name_before_a_card_and_nothing_is_downloaded(
        recording_rig, monkeypatch):
    import subprocess

    rig = recording_rig
    waiting = await rig.ask(record=True)
    rig.recorder.unlink()
    monkeypatch.setattr(subprocess, 'Popen', lambda *_a, **_k: pytest.fail('started a program'))
    before = len(rig.queue.pending_decisions())
    answer = await rig.ask(record=True)
    assert answer['ok'] is False and answer['reason'] == 'browser_recording_ffmpeg_missing'
    assert 'python -m playwright install ffmpeg' in answer['detail']
    assert len(rig.queue.pending_decisions()) == before
    # The same run without a video is still offered, and an approved one stops before its first step.
    assert (await rig.ask())['reason'] == 'approval_required'
    await rig.worker.apply_decision(waiting['task_id'], 'accept', decided_by='owner')
    await rig.worker.tick()
    assert 'browser_recording_ffmpeg_missing' in str(rig.queue.get(waiting['task_id']).result)
    assert rig.drivers == [] and rig.files() == [] and not rig.recorder.exists()


@pytest.mark.asyncio
async def test_a_video_stops_growing_at_the_limit_and_an_oversized_file_is_never_kept(
        recording_rig, monkeypatch):
    from agents.core import browser_playwright, browser_recording

    rig = recording_rig
    monkeypatch.setattr(browser_playwright, 'RECORDING_POLL_SECONDS', 0.01)
    monkeypatch.setattr(browser_recording, 'STOP_RECORDING_BYTES', 1_000)
    monkeypatch.setattr(browser_recording, 'MAX_RECORDING_BYTES', 2_500)
    wait = [{'action': 'navigate', 'url': _ORIGIN + '/'}, {'action': 'extract', 'selector': 'body'}]
    original = rig.screencast.stop
    stopped = asyncio.Event()

    async def stop():
        await original()
        stopped.set()

    rig.screencast.stop = stop

    from tests.test_h28_playwright_driver import FakeLocator

    async def slow_text(self):
        await asyncio.wait_for(stopped.wait(), 5)             # the limit is met in mid-run
        return 'text'

    monkeypatch.setattr(FakeLocator, 'inner_text', slow_text)
    result = await rig.approve((await rig.ask(record=True, steps=wait))['task_id'])
    assert result['ok'] is True and len(result['trace']) == 2     # the run itself goes on
    assert result['recording']['stopped_early'] is True and result['recording']['bytes'] == 2_000
    kept = rig.files()

    rig.screencast.size = 2_501
    result = await rig.approve((await rig.ask(record=True, steps=wait))['task_id'])
    assert result['ok'] is True
    assert result['recording'] == {'reason': 'browser_recording_too_large'}
    assert rig.files() == kept


@pytest.mark.asyncio
@pytest.mark.parametrize(('broken', 'expected'), [
    ('start', {'ok': False, 'reason': 'browser_recording_unavailable'}),
    ('stop', {'reason': 'browser_recording_failed'}),
])
async def test_a_recorder_that_fails_leaves_no_file_and_says_so(recording_rig, broken, expected):
    rig = recording_rig
    rig.screencast.broken = broken
    result = await rig.approve((await rig.ask(record=True))['task_id'])
    page = rig.drivers[0]._factory().playwright.page
    if broken == 'start':
        assert result == expected and page.calls == []            # no step ran unrecorded
    else:
        assert result['ok'] is True and result['recording'] == expected
    assert rig.files() == [] and rig.drivers[0].profile_dir is None


@pytest.mark.asyncio
async def test_a_failed_run_names_its_video_and_a_stopped_hub_keeps_none(recording_rig):
    rig = recording_rig

    async def fail(_url, **_kwargs):
        raise RuntimeError('page failed')

    class Failing(_Screencast):
        async def start(self, **kwargs):
            await super().start(**kwargs)
            rig.drivers[-1]._page.goto = fail

    rig.screencast = Failing(rig.screencast.scratch)
    result = await rig.approve((await rig.ask(record=True))['task_id'])
    assert result['ok'] is False and result['reason'] == 'browser_step_refused'
    assert rig.files() == [result['recording']['file'].removeprefix('browser_recordings/')]

    # The kill switch ends the approval: what was filmed after it is not kept.
    class Halting(_Screencast):
        async def start(self, **kwargs):
            await super().start(**kwargs)
            rig.orch.kill_switch.engage('global', reason='test')

    kept = rig.files()
    rig.screencast = Halting(rig.screencast.scratch)
    asked = await rig.ask(record=True)
    await rig.worker.apply_decision(asked['task_id'], 'accept', decided_by='owner')
    await rig.worker.tick()
    assert rig.screencast.path is not None
    assert "'file'" not in str(rig.queue.get(asked['task_id']).result)
    assert rig.files() == kept


@pytest.mark.asyncio
async def test_a_recorded_run_that_stops_at_a_snapshot_names_its_video_too(
        recording_rig, monkeypatch):
    from tests.test_h28_playwright_driver import FakeLocator

    async def no_such_element(self, **_kwargs):
        raise RuntimeError('private page detail')

    monkeypatch.setattr(FakeLocator, 'aria_snapshot', no_such_element, raising=False)
    rig = recording_rig
    steps = [{'action': 'navigate', 'url': _ORIGIN + '/'}, {'action': 'snapshot', 'selector': '#gone'}]
    result = await rig.approve((await rig.ask(record=True, steps=steps))['task_id'])
    assert result['ok'] is False and result['reason'] == 'browser_step_refused'
    assert rig.files() == [result['recording']['file'].removeprefix('browser_recordings/')]
    assert 'private page detail' not in str(result)


@pytest.mark.asyncio
async def test_a_session_cannot_be_recorded_and_says_which_run_can(recording_rig):
    rig = recording_rig
    for extra in ({'mode': 'start', 'record': True}, {'record': 'yes'}, {'record': 1}):
        answer = await rig.ask(**extra)
        assert answer['ok'] is False and 'task_id' not in answer
        assert answer['reason'] == ('browser_recording_one_run_only' if 'mode' in extra
                                    else 'invalid_browser_plan')


@pytest.mark.asyncio
async def test_the_owner_lists_opens_and_deletes_a_recording_and_nobody_else_can(recording_rig):
    rig = recording_rig
    asked = await rig.ask(record=True)
    name = (await rig.approve(asked['task_id']))['recording']['file'].removeprefix('browser_recordings/')
    base = '/api/browser/recordings'
    for headers in ({}, {'X-User-Token': 'browser-user'}):
        assert (await rig.client.get(base, headers=headers)).status_code in {401, 403}
        assert (await rig.client.get(f'{base}/{name}', headers=headers)).status_code in {401, 403}
        assert (await rig.client.delete(f'{base}/{name}', headers=headers)).status_code in {401, 403}

    task = (await rig.client.get(f"/api/browser/tasks/{asked['task_id']}", headers=_OWNER)).json()
    assert task['recording'] == {'file': name, 'bytes': 2_000, 'stopped_early': False}
    listed = (await rig.client.get(base, headers=_OWNER)).json()
    assert listed['available'] is True and listed['reason'] == ''
    assert [(row['file'], row['bytes']) for row in listed['recordings']] == [(name, 2_000)]
    opened = await rig.client.get(f'{base}/{name}', headers=_OWNER)
    assert opened.status_code == 200 and opened.content == b'v' * 2_000
    assert opened.headers['content-type'] == 'video/webm'
    assert opened.headers['cache-control'] == 'no-store'

    from agents.core.file_tools import _is_denied_system_or_hub_state
    assert _is_denied_system_or_hub_state(rig.folder / name)       # the agent's file tools

    # Only a finished recording has a name here: never another file of the data folder.
    (rig.folder / 'notes.txt').write_text('private')
    (rig.folder / 'run-9-0011aabb.webm.part').write_text('unfinished')
    for other in ('notes.txt', 'run-9-0011aabb.webm.part', '..%2Fkill.json', 'run-1-00000000.webm'):
        assert (await rig.client.get(f'{base}/{other}', headers=_OWNER)).status_code == 404
        assert (await rig.client.delete(f'{base}/{other}', headers=_OWNER)).status_code == 404
    crossed = await rig.client.delete(f'{base}/{name}',
                                      headers={**_OWNER, 'Sec-Fetch-Site': 'cross-site'})
    assert crossed.status_code == 403 and (rig.folder / name).exists()
    gone = await rig.client.delete(f'{base}/{name}', headers=_OWNER)
    assert gone.status_code == 200 and gone.json() == {'deleted': True}
    assert not (rig.folder / name).exists() and (rig.folder / 'notes.txt').exists()
    assert (await rig.client.get(f'{base}/{name}', headers=_OWNER)).status_code == 404
    assert (await rig.client.delete(f'{base}/{name}', headers=_OWNER)).status_code == 404
    assert (await rig.client.get(base, headers=_OWNER)).json()['recordings'] == []


@pytest.mark.asyncio
async def test_a_full_recordings_folder_refuses_the_next_one_and_deletes_nothing(
        recording_rig, monkeypatch):
    from agents.core import browser_recording

    rig = recording_rig
    monkeypatch.setattr(browser_recording, 'MAX_RECORDINGS', 1)
    await rig.approve((await rig.ask(record=True))['task_id'])
    kept = rig.files()
    refused = await rig.ask(record=True)
    assert refused['reason'] == 'browser_recordings_full' and 'Delete' in refused['detail']
    assert rig.files() == kept
    state = (await rig.client.get('/api/browser/recordings', headers=_OWNER)).json()
    assert state['available'] is False and state['reason'] == 'browser_recordings_full'
    await rig.client.delete(f'/api/browser/recordings/{kept[0]}', headers=_OWNER)
    assert (await rig.ask(record=True))['reason'] == 'approval_required'


def test_the_recorder_is_looked_for_where_playwright_looks(monkeypatch, tmp_path):
    from agents.core import browser_recording as recording

    data = tmp_path / 'driver' / 'package' / 'browsers.json'
    data.parent.mkdir(parents=True)
    data.write_text('{"browsers": [{"name": "ffmpeg", "revision": "1013"}]}')
    monkeypatch.setattr(recording, '_playwright_package', lambda: tmp_path)
    monkeypatch.setenv('PLAYWRIGHT_BROWSERS_PATH', '0')
    monkeypatch.setattr(recording.sys, 'platform', 'win32')
    assert recording.recorder_path() == (
        data.parent / '.local-browsers' / 'ffmpeg-1013' / 'ffmpeg-win64.exe')
    monkeypatch.setenv('PLAYWRIGHT_BROWSERS_PATH', '')
    monkeypatch.setenv('LOCALAPPDATA', str(tmp_path / 'local'))
    assert recording.recorder_path().parent.parent == tmp_path / 'local' / 'ms-playwright'
    monkeypatch.setattr(recording.sys, 'platform', 'linux')
    monkeypatch.setenv('XDG_CACHE_HOME', str(tmp_path / 'cache'))
    assert recording.recorder_path() == (
        tmp_path / 'cache' / 'ms-playwright' / 'ffmpeg-1013' / 'ffmpeg-linux')
    data.write_text('{"browsers": 3}')
    assert recording.recorder_path() is None
    monkeypatch.setattr(recording, '_playwright_package', lambda: None)
    assert recording.recorder_path() is None
