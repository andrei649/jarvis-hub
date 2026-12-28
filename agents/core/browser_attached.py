"""One approved plan in a browser that the owner attached (``nerva browser attach``, H246).

The hub's half. The browser itself is a program of the owner's (:mod:`agents.cli.browser_attach`)
that registered with the broker and is signed in wherever the owner signed in with it. A plan has
that browser alone. Each step crosses ``browser.step`` in the kernel here, waits in the broker
until the program picks it up, and is asked about once more right before the program carries it
out (:meth:`AttachedPlan.gate`): is the plan still allowed, and is the page on an allowed site.
What the page answers counts only when the address the browser reports after the step is on one too.

While the owner has the browser nothing is sent and the plan waits, for :data:`MAX_WAIT_SECONDS`
in all. Whatever ends a plan ends it by name (:data:`DETAILS`).
"""
from __future__ import annotations

import asyncio
import logging
import time
from datetime import UTC, datetime
from typing import Any
from urllib.parse import urlsplit

from .browser_broker import BROWSER_NAME, BrowserBrokerError

logger = logging.getLogger('jarvis.browser.attached')

#: A task that runs in a browser from before this moment belongs to a hub that is gone.
_LOADED_AT = datetime.now(UTC)
#: The plan's own time, without the time the owner had the browser.
MAX_ACTIVE_SECONDS = 120.0
#: All waiting for the owner together. Below the default budget of a queued task (30 minutes).
MAX_WAIT_SECONDS = 1200.0
#: How long the program may take for one step; a ``wait`` step has its own time on top.
STEP_SECONDS = 25.0
_POLL_SECONDS = 0.05
_ALIVE_SECONDS = 0.25

TITLE = 'Run approved browser plan in your browser "{name}"'
CARD_NOTE = (
    'This runs in the browser "{name}" that you attached, not in a fresh one. That browser is signed in '
    'to your accounts, so every step acts as you there, and what the pages show goes to the agent that asked.')

DETAILS = {
    'attached_browser_unavailable': (
        'No browser with this name is attached now. The owner attaches one with '
        '"nerva browser attach --name NAME"; then ask again.'),
    'attached_browser_owner_only': (
        'Only the owner can ask for a plan in a browser the owner attached. Leave "browser" out: the plan then '
        'asks for a fresh browser, without any sign-in.'),
    'attached_browser_changed': (
        'The browser was attached anew since this plan was approved, so the approval no longer fits it. '
        'Ask again for a new card.'),
    'attached_browser_busy': 'Another plan or step has this browser. Ask again when it has ended.',
    'attached_browser_one_run_only': 'An attached browser takes one plan of steps, not a session (mode).',
    'attached_browser_no_recording': 'A run in an attached browser is not recorded. Ask again without "record".',
    'attached_browser_detached': 'The browser was detached while the plan ran. Nothing more was sent to it.',
    'attached_browser_lease_expired': (
        'The browser stopped answering, so the plan ended. A step that was already with it may have been '
        'carried out.'),
    'attached_browser_no_answer': (
        'The browser did not answer a step in time. That step may have been carried out; nothing was sent '
        'after it.'),
    'attached_browser_site_refused': (
        'The page is not on a site this hub may open. Nothing of it was passed on and the plan ended.'),
    'attached_browser_bad_answer': 'The browser answered a step in a form the hub does not accept.',
    'attached_browser_step_failed': 'A step could not be carried out, so the plan ended there.',
    'attached_browser_interrupted': 'The hub ended while the plan ran. It does not go on.',
    'browser_handback_expired': (
        'You took the browser over and did not hand it back in time, so the plan ended.'),
    'browser_plan_stopped': 'You stopped this plan. The browser stays attached.',
    'browser_emergency_stop': 'The emergency stop ended this plan.',
    'browser_kernel_refused': 'The Action Kernel refused a step of this plan.',
    'browser_timeout': 'The plan took longer than two minutes, without the time you had the browser.',
}
_ENDED = {
    'session_not_found': 'attached_browser_detached', 'controller_detached': 'attached_browser_detached',
    'plan_ended': 'attached_browser_detached', 'controller_lease_expired': 'attached_browser_lease_expired',
    'browser_busy': 'attached_browser_busy',
}
#: What the program says about a step that did not work: its own words, never the page's.
STEP_FAILURES = {
    'element_not_found': 'the element was not on the page in time',
    'element_in_another_frame': 'the element is in a frame of another page',
    'page_did_not_open': 'the page did not open',
    'action_failed': 'the browser could not do it',
}


class PlanEnded(Exception):
    """The plan ends here; *reason* is a key of :data:`DETAILS` or one the runtime gives."""

    def __init__(self, reason: str, *, site: str = '', detail: str = '') -> None:
        super().__init__(reason)
        self.reason, self.site = reason, site
        self.detail = detail or DETAILS.get(reason, '')

    def result(self) -> dict[str, Any]:
        said = f'{self.detail} Site: {self.site}.' if self.site else self.detail
        return {'ok': False, 'reason': self.reason, **({'detail': said} if said else {}),
                **({'site': self.site} if self.site else {})}


def valid_name(name: object) -> bool:
    return type(name) is str and BROWSER_NAME.fullmatch(name) is not None


def card_note(name: str) -> str:
    return CARD_NOTE.format(name=name)


def _site(url: object) -> str:
    try:
        parsed = urlsplit(str(url or ''))
        return (parsed.hostname or '')[:253] if parsed.scheme in {'http', 'https'} else 'no web page'
    except ValueError:
        return 'an address that cannot be read'


def _address(url: object) -> str:
    """*url* without its query and fragment: a signed-in page can carry a key there."""
    return str(url or '').partition('#')[0].partition('?')[0]


class AttachedPlan:
    """The hold of one approved plan on one attached browser, as a context manager."""

    def __init__(self, broker, session_id: str, *, task_id: int, steps: int, policy, why_not, stopped) -> None:
        self.broker, self.session_id, self.policy = broker, session_id, policy
        self.task_id, self.steps = task_id, steps
        #: Why the plan may not go on ('' when it may). *stopped* is the part of it that any
        #: thread can ask; *why_not* also reads the approval, in the plan's own context.
        self.why_not, self.stopped = why_not, stopped
        self.plan_id, self.index, self.reason = '', 0, ''
        self.notes: list[str] = []
        self.active = self.waited = 0.0
        self._asked = self._clock = time.monotonic()

    def __enter__(self) -> AttachedPlan:
        try:
            self.plan_id = self.broker.begin_plan(
                self.session_id, principal_id='owner', task_id=self.task_id, steps=self.steps, gate=self.gate)
        except BrowserBrokerError as exc:
            raise PlanEnded('attached_browser_changed' if exc.reason == 'session_not_found'
                            else _ENDED.get(exc.reason, 'attached_browser_unavailable')) from None
        self._clock = time.monotonic()
        return self

    def __exit__(self, _kind, error, _trace) -> None:
        reason = error.reason if isinstance(error, PlanEnded) else type(error).__name__ if error else ''
        self.notes = self.broker.end_plan(self.session_id, self.plan_id, reason=reason)

    # ── whether to go on ─────────────────────────────────────────────────────

    def gate(self, url: str | None, action: str) -> tuple[str, str]:
        """Asked from the program's own request, on a worker thread, before a step takes effect."""
        reason = self.stopped()
        if reason or url is None or action == 'navigate':     # where it leaves from does not matter
            return reason, ''
        return ('', '') if self.allows(url) else ('attached_browser_site_refused', _site(url))

    def allows(self, url: object) -> bool:
        return self.policy.domain_allowed(_address(url))[0]

    async def require_site(self, url: object) -> None:
        if not await asyncio.to_thread(self.allows, url):
            raise PlanEnded('attached_browser_site_refused', site=_site(url))

    async def _tick(self) -> bool:
        """One look at everything that can end the plan. Whether the owner has the browser."""
        await asyncio.sleep(_POLL_SECONDS)
        now = time.monotonic()
        if now - self._asked >= _ALIVE_SECONDS:
            self._asked = now
            reason = self.why_not()
            if reason:
                raise PlanEnded(reason)
        try:
            held = self.broker.plan_waits(self.session_id, self.plan_id)
        except BrowserBrokerError as exc:
            site = exc.detail if exc.reason == 'attached_browser_site_refused' else ''
            raise PlanEnded(_ENDED.get(exc.reason, exc.reason), site=site) from None
        passed, self._clock = now - self._clock, now
        if held:
            self.waited += passed
        else:
            self.active += passed
        if self.waited > MAX_WAIT_SECONDS:
            raise PlanEnded('browser_handback_expired')
        if self.active > MAX_ACTIVE_SECONDS:
            raise PlanEnded('browser_timeout')
        return held

    async def turn(self, index: int) -> None:
        """Wait until the owner does not have the browser."""
        self.index, self._asked = index, 0.0        # asks for the approval at once
        while await self._tick():
            pass

    # ── one step ─────────────────────────────────────────────────────────────

    async def send(self, step: dict) -> dict:
        """Give *step* to the browser and return what it answered, from an allowed site."""
        while not (command := self._queued(step)):
            await self._tick()
        limit = self.active + STEP_SECONDS + (step['timeout_ms'] / 1000 if step['action'] == 'wait' else 0)
        while (answer := self._answer(command)) is None:
            await self._tick()
            if self.active > limit:
                raise PlanEnded('attached_browser_no_answer')
        ok, output, error = answer
        if not ok:
            why = STEP_FAILURES.get(error, STEP_FAILURES['action_failed'])
            raise PlanEnded('attached_browser_step_failed',
                            detail=f'Step {self.index + 1} ({step["action"]}): {why}. The plan ended there.')
        await self.require_site(output.get('url'))
        return _shaped(step, output)

    def _queued(self, step: dict) -> str:
        try:
            return self.broker.send_step(self.session_id, self.plan_id, self.index, step)
        except BrowserBrokerError as exc:
            raise PlanEnded(_ENDED.get(exc.reason, exc.reason)) from None

    def _answer(self, command: str) -> tuple[bool, dict, str] | None:
        try:
            return self.broker.take_result(self.plan_id, command)
        except BrowserBrokerError as exc:
            raise PlanEnded(_ENDED.get(exc.reason, exc.reason)) from None


def _shaped(step: dict, output: dict) -> dict:
    """Only the fields a step answers, in their bounds; the page's address without its query."""
    action, url = step['action'], _address(output.get('url'))[:2000]
    if action == 'navigate':
        status = output.get('status')
        return {'url': url, 'title': str(output.get('title') or '')[:512],
                'status': status if type(status) is int else None}
    if action == 'extract':
        text = output.get('text')
        if type(text) is not str:
            raise PlanEnded('attached_browser_bad_answer')
        return {'text': text[:20_000], 'truncated': output.get('truncated') is True or len(text) > 20_000, 'url': url}
    if action == 'snapshot':
        rows = output.get('elements')
        if type(rows) is not list or any(type(row) is not dict for row in rows):
            raise PlanEnded('attached_browser_bad_answer')
        kept = [{key: row[key] for key in ('ref', 'role', 'name', 'depth', 'rect', 'attrs') if key in row}
                for row in rows[:500]]
        return {'observation': 'structured_ui', 'elements': kept, 'count': len(kept),
                'truncated': output.get('truncated') is True or len(rows) > 500, 'url': url}
    if action == 'wait':
        return {'waited': 'selector' if 'selector' in step else 'timer', 'url': url}
    return {{'click': 'clicked', 'type': 'typed', 'submit': 'submitted'}[action]: step['selector'], 'url': url}


class AttachedBrowserDriver:
    """The attached browser as the kernel's executor sees one: a method for each action."""

    requires_kernel = True

    def __init__(self, plan: AttachedPlan) -> None:
        self.plan = plan
        #: Why the last call failed; the executor answers a failure without its cause.
        self.ended: PlanEnded | None = None

    async def _do(self, action: str, **args) -> dict:
        try:
            return await self.plan.send({'action': action, **args})
        except PlanEnded as exc:
            self.ended = exc
            raise

    async def _act(self, action: str, **args) -> dict:
        from .browser_kernel import physical_browser_step_allowed

        if not physical_browser_step_allowed(action, args):
            raise PlanEnded('browser_kernel_refused')
        return await self._do(action, **args)

    async def navigate(self, *, url: str) -> dict:
        await self.plan.require_site(url)
        return await self._do('navigate', url=url)

    async def extract(self, *, selector: str) -> dict:
        return await self._do('extract', selector=selector)

    async def snapshot(self, *, selector: str = 'body') -> dict:
        return await self._do('snapshot', selector=selector)

    async def wait(self, *, timeout_ms: int, **selector) -> dict:
        return await self._do('wait', timeout_ms=timeout_ms, **selector)

    async def click(self, *, selector: str) -> dict:
        return await self._act('click', selector=selector)

    async def type(self, *, selector: str, text: str) -> dict:
        return await self._act('type', selector=selector, text=text)

    async def submit(self, *, selector: str) -> dict:
        return await self._act('submit', selector=selector)


async def run_steps(plan: AttachedPlan, task, steps, *, sha256: str, executor, driver, current, keep) -> None:
    """Every step in order, each through ``browser.step``. *keep* takes a step's outcome."""
    from .browser_kernel import APPROVED_MUTATIONS, approved_step_scope

    for index, step in enumerate(steps):
        await plan.turn(index)
        with approved_step_scope(task, sha256, index, step, current):
            if step['action'] in APPROVED_MUTATIONS:
                outcome = await executor.perform(step)
                result = outcome.output
            else:
                outcome = await executor.check_read(step)
                result = (await getattr(driver, step['action'])(**{k: v for k, v in step.items() if k != 'action'})
                          if outcome.status == 'completed' else None)
        if driver.ended is not None:
            raise driver.ended
        if outcome.status != 'completed':
            raise PlanEnded(plan.why_not() or 'browser_kernel_refused')
        keep({'action': step['action'], 'status': 'done', 'result': result})


def settle_interrupted(queue) -> int:
    """A plan that ran in an attached browser when the last hub ended does not go on: its card
    says so now, instead of "running" until the stuck-task sweep. The hub calls this as it starts."""
    from .autonomy.queue import TaskQueueError, TaskStatus

    settled = 0
    for task in queue.list(status=TaskStatus.RUNNING.value, kind='toolrpc.browser_run', limit=500):
        args = task.payload.get('args') if type(task.payload) is dict else None
        if (type(args) is not dict or not valid_name(args.get('browser'))
                or datetime.fromisoformat(task.updated_at) >= _LOADED_AT):
            continue
        said = (f'The hub ended while this plan ran in your browser "{args["browser"]}". It does not go on; '
                'the step it was at may have been carried out. Ask again for a new card.')
        try:
            queue.transition(task.id, TaskStatus.FAILED, expected_status=TaskStatus.RUNNING,
                             result={'status': 'failed', 'tool': 'browser_run', 'error': 'interrupted_by_hub_exit',
                                     'reason': 'attached_browser_interrupted', 'detail': said,
                                     'result': {'ok': False, 'reason': 'attached_browser_interrupted',
                                                'detail': said}})
            settled += 1
        except TaskQueueError:
            logger.warning('interrupted browser plan #%s could not be settled', task.id, exc_info=True)
    return settled
