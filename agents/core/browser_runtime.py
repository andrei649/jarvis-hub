"""Canonical, bounded browser plans and the owner-approved runtime boundary."""
from __future__ import annotations

import asyncio
import contextlib
import hashlib
import importlib.util
import json
import logging
import os
import re
import secrets
import shutil
import sys
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

from . import (
    browser_attached,
    browser_dialogs,
    browser_preview,
    browser_recording,
    browser_scripts,
    browser_vision,
)
from .env_config import env_str

logger = logging.getLogger('jarvis.browser.runtime')

MAX_STEPS = 20
MAX_PLAN_BYTES = 60_000
CLOSE_WAIT_SECONDS = 15.0
#: Sites named to the model; the rest of a longer allow-list is counted.
MAX_DOMAINS_SHOWN = 20
TOOL = 'browser_run'
KIND = 'toolrpc.browser_run'
TITLE = 'Run approved browser plan'
INPUT_SCHEMA = {
    'type': 'object',
    'properties': {'mode': {'type': 'string'}, 'session_id': {'type': 'string'},
                   'steps': {'type': 'array', 'minItems': 1, 'maxItems': MAX_STEPS,
                             'items': {'type': 'object'}},
                   'record': {'type': 'boolean', 'description': (
                       'true only when the person asked for a video of a one-shot run; '
                       'the approval card then shows a privacy note')},
                   'browser': {'type': 'string', 'description': (
                       'the name of a browser the owner attached, to use the accounts it is signed in to')}},
    'additionalProperties': False,
}


class BrowserPlanRefused(ValueError):
    """A browser proposal cannot be run or presented for approval."""


class BrowserPlanStopped(BrowserPlanRefused):
    """A dialog, a script or the image model ended the steps early. *facts* go into the result, and a session
    stays open: its page is whole and the owner can approve what to do next."""

    def __init__(self, reason: str, error: str = '') -> None:
        super().__init__(reason)
        self.facts = {'error': error} if error else {}


#: What the hub says of the steps only its own browser has, before a card and in a result.
OWN_STEP_DETAILS = {
    **browser_dialogs.DETAILS, **browser_scripts.DETAILS, **browser_vision.DETAILS,
    'browser_session_other_site': (
        'A page that stays open keeps to the site it was started on. Start a new one for another site; the open one '
        'can be closed first.'),
    'browser_disconnected': 'The browser ended by itself. What was open in it is gone; start a new one.',
    'attached_browser_own_steps_only': (
        'A dialog, script or vision step runs in a fresh browser of the hub, not in one the owner attached.'),
}
_ONE_RUN_DIALOG = (
    'A dialog opened before the "dialog" step had its turn, so the run ended there and its browser was closed. '
    'Put the "dialog" step right after the step that opens it.')
#: The steps that still work while a dialog holds the page.
_BEHIND_DIALOG = frozenset({'dialog', 'snapshot', 'console', 'wait'})
_READ_STEPS = frozenset({'navigate', 'extract', 'snapshot', 'wait', 'console', 'get_images', 'read_js', 'vision'})
_OWN_STEPS = {
    'dialog': {'action', 'kind', 'message', 'answer'}, 'read_js': {'action', 'script'},
    'execute_js': {'action', 'script'}, 'vision': {'action', 'question'},
}


def _check_own_step(step: dict) -> None:
    """The fields of a step in :data:`_OWN_STEPS`, after its keys."""
    action = step['action']
    if action == 'dialog' and not browser_dialogs.valid_step(step):
        raise BrowserPlanRefused('invalid_browser_dialog')
    if action in {'read_js', 'execute_js'} and not browser_scripts.valid_script(step['script']):
        raise BrowserPlanRefused('invalid_browser_script')
    if action == 'vision' and not browser_vision.valid_question(step['question']):
        raise BrowserPlanRefused('invalid_browser_question')


def _looks(steps) -> int:
    """How many pictures of the page the plan has a model look at."""
    return sum(step['action'] == 'vision' for step in steps)


def _step_seconds(step: dict) -> float:
    return {'wait': 31, 'dialog': 25, 'vision': browser_vision.STEP_SECONDS}.get(step['action'], 15)


def _plan_seconds(steps) -> float:
    return 120 + _looks(steps) * browser_vision.STEP_SECONDS


@dataclass(frozen=True)
class BrowserPlan:
    steps: tuple[dict, ...]
    sha256: str
    video: bool = False
    browser: str = ''

    def args(self) -> dict:
        """The canonical request. ``record`` is there only when a video was asked for, and
        ``browser`` only for a browser the owner attached."""
        return {'steps': list(self.steps), **({'record': True} if self.video else {}),
                **({'browser': self.browser} if self.browser else {})}


@dataclass(frozen=True)
class BrowserRequest:
    mode: str
    steps: tuple[dict, ...]
    sha256: str
    session_id: str | None = None


def _bounded_text(value, limit):
    return type(value) is str and 0 < len(value) <= limit


def _valid_url(value):
    if not _bounded_text(value, 2000):
        return False
    if any(ord(char) <= 32 or ord(char) == 127 for char in value):
        return False
    try:
        parsed = urlsplit(value)
        port = parsed.port
        return (parsed.scheme in {'http', 'https'} and bool(parsed.hostname)
                and parsed.username is None and parsed.password is None
                and parsed.fragment == '' and (port is None or 1 <= port <= 65535))
    except ValueError:
        return False


def validate_browser_plan(args: dict) -> BrowserPlan:
    """Reject any field that could alter an approved action or server authority."""
    if (type(args) is not dict or set(args) - {'record', 'browser'} != {'steps'}
            or type(args.get('record', False)) is not bool):
        raise BrowserPlanRefused('invalid_browser_plan')
    record = args.get('record', False)
    browser = args.get('browser', '')
    if 'browser' in args and not browser_attached.valid_name(browser):
        raise BrowserPlanRefused('attached_browser_unavailable')
    if browser and record:
        raise BrowserPlanRefused('attached_browser_no_recording')
    steps = args['steps']
    if type(steps) is not list or not 1 <= len(steps) <= MAX_STEPS:
        raise BrowserPlanRefused('invalid_browser_plan')
    canonical = []
    for step in steps:
        if type(step) is not dict or type(step.get('action')) is not str:
            raise BrowserPlanRefused('invalid_browser_step')
        action = step['action']
        required = {
            'navigate': {'action', 'url'},
            'extract': {'action', 'selector'},
            'snapshot': {'action'},
            'wait': {'action', 'timeout_ms'},
            'click': {'action', 'selector'},
            'type': {'action', 'selector', 'text'},
            'submit': {'action', 'selector'},
            **_OWN_STEPS,
        }.get(action)
        optional = {'selector'} if action in {'snapshot', 'wait'} else {'text'} if action == 'dialog' else set()
        if required is None or not required <= set(step) or set(step) - required - optional:
            raise BrowserPlanRefused('invalid_browser_step')
        if action == 'navigate' and not _valid_url(step['url']):
            raise BrowserPlanRefused('invalid_browser_url')
        if 'selector' in step and not _bounded_text(step['selector'], 512):
            raise BrowserPlanRefused('invalid_browser_selector')
        if action == 'type' and not _bounded_text(step['text'], 4000):
            raise BrowserPlanRefused('invalid_browser_text')
        if action == 'wait' and (type(step['timeout_ms']) is not int
                                 or not 1 <= step['timeout_ms'] <= 30_000):
            raise BrowserPlanRefused('invalid_browser_wait')
        _check_own_step(step)
        canonical.append({key: step[key] for key in sorted(step)})
    if browser and any(step['action'] in _OWN_STEPS for step in canonical):
        raise BrowserPlanRefused('attached_browser_own_steps_only')
    if _looks(canonical) > browser_vision.MAX_STEPS:
        raise BrowserPlanRefused('too_many_browser_vision_steps')
    if canonical[0]['action'] != 'navigate' and not browser:     # an attached one keeps its page
        raise BrowserPlanRefused('browser_navigation_required')
    encoded = json.dumps(canonical, ensure_ascii=False, allow_nan=False,
                         sort_keys=True, separators=(',', ':')).encode('utf-8')
    if len(encoded) > MAX_PLAN_BYTES:
        raise BrowserPlanRefused('browser_plan_too_large')
    # A recorded plan is another plan: its approval never covers the same steps without a
    # video, nor the other way round. So is one in a browser of the owner's.
    prefix = b'record:' if record else f'browser:{browser}:'.encode() if browser else b''
    return BrowserPlan(tuple(canonical), hashlib.sha256(prefix + encoded).hexdigest(), record, browser)


_SESSION_KEYS = frozenset({'Enter', 'Tab', 'Escape', 'ArrowUp', 'ArrowDown',
                           'ArrowLeft', 'ArrowRight', 'Space', 'Backspace', 'Delete'})


def validate_browser_request(args: dict) -> BrowserRequest:
    """Canonical session proposal; the id and ref are lookups, never authority."""
    if type(args) is not dict or args.get('mode') not in {'start', 'act', 'close'}:
        raise BrowserPlanRefused('invalid_browser_session')
    mode = args['mode']
    if args.get('record', False) is not False:
        raise BrowserPlanRefused('browser_recording_one_run_only')
    args = {key: value for key, value in args.items() if key != 'record'}
    expected = {'mode', 'steps'} if mode == 'start' else (
        {'mode', 'session_id', 'steps'} if mode == 'act' else {'mode', 'session_id'})
    if set(args) != expected:
        raise BrowserPlanRefused('invalid_browser_session')
    sid = args.get('session_id')
    if sid is not None and (type(sid) is not str or re.fullmatch('[0-9a-f]{32}', sid) is None):
        raise BrowserPlanRefused('invalid_browser_session')
    if mode == 'close':
        return BrowserRequest(mode, (), hashlib.sha256(b'close').hexdigest(), sid)
    steps = args['steps']
    if type(steps) is not list or not 1 <= len(steps) <= MAX_STEPS:
        raise BrowserPlanRefused('invalid_browser_plan')
    if mode == 'start':
        plan = validate_browser_plan({'steps': steps})
        return BrowserRequest(mode, plan.steps, plan.sha256)
    canonical = []
    for step in steps:
        if type(step) is not dict or type(step.get('action')) is not str:
            raise BrowserPlanRefused('invalid_browser_step')
        action = step['action']
        required = {
            'navigate': {'action', 'url'}, 'snapshot': {'action'},
            'extract': {'action', 'selector'}, 'wait': {'action', 'timeout_ms'},
            'click': {'action', 'ref'}, 'type': {'action', 'ref', 'text'},
            'submit': {'action', 'ref'}, 'scroll': {'action', 'ref', 'direction', 'pixels'},
            'press': {'action', 'ref', 'key'}, 'back': {'action'},
            'console': {'action'}, 'get_images': {'action'}, **_OWN_STEPS,
        }.get(action)
        optional = {'selector'} if action in {'snapshot', 'wait'} else {'text'} if action == 'dialog' else set()
        if required is None or not required <= set(step) or set(step) - required - optional:
            raise BrowserPlanRefused('invalid_browser_step')
        if action == 'navigate' and not _valid_url(step['url']):
            raise BrowserPlanRefused('invalid_browser_url')
        if 'selector' in step and not _bounded_text(step['selector'], 512):
            raise BrowserPlanRefused('invalid_browser_selector')
        if 'ref' in step and (type(step['ref']) is not str
                              or re.fullmatch(r'@e[1-9][0-9]{0,5}', step['ref']) is None):
            raise BrowserPlanRefused('invalid_browser_ref')
        if action == 'type' and not _bounded_text(step['text'], 4000):
            raise BrowserPlanRefused('invalid_browser_text')
        if action == 'press' and step['key'] not in _SESSION_KEYS:
            raise BrowserPlanRefused('invalid_browser_key')
        if action == 'scroll' and (step['direction'] not in {'up', 'down'}
                                   or type(step['pixels']) is not int
                                   or not 1 <= step['pixels'] <= 2000):
            raise BrowserPlanRefused('invalid_browser_scroll')
        if action == 'wait' and (type(step['timeout_ms']) is not int
                                 or not 1 <= step['timeout_ms'] <= 30_000):
            raise BrowserPlanRefused('invalid_browser_wait')
        _check_own_step(step)
        canonical.append({key: step[key] for key in sorted(step)})
    if _looks(canonical) > browser_vision.MAX_STEPS:
        raise BrowserPlanRefused('too_many_browser_vision_steps')
    encoded = json.dumps(canonical, ensure_ascii=False, allow_nan=False,
                         sort_keys=True, separators=(',', ':')).encode()
    if len(encoded) > MAX_PLAN_BYTES:
        raise BrowserPlanRefused('browser_plan_too_large')
    return BrowserRequest(mode, tuple(canonical), hashlib.sha256(encoded).hexdigest(), sid)


# browser_run declares this as its max_result_bytes; the whole trace stays inside it.
_TRACE_BYTES = 20_000
_FITTED_FIELDS = {'extract': 'text', 'snapshot': 'elements', 'read_js': 'text', 'execute_js': 'text', 'vision': 'text'}


def _trace_bytes(trace: list) -> int:
    return len(json.dumps(trace, ensure_ascii=False, default=str).encode())


def _append_within_budget(trace: list, outcome: dict, budget: int = _TRACE_BYTES) -> None:
    """Append one step outcome inside the tool's result budget.

    The driver keeps 20,000 characters of page text and up to 500 snapshot elements, so
    an ordinary page alone overran the 20,000-byte trace and the start step refused and
    tore the session down (review of #1321). The newest step's page text or element list
    is cut to what fits and marked truncated, as the driver marks its own cut; snapshot
    refs and every other output are kept whole, and anything else over budget refuses.
    """
    trace.append(outcome)
    if _trace_bytes(trace) <= budget:
        return
    if noted := outcome.pop('dialogs_closed', None):        # a page that floods the plan with alerts: count them
        outcome['more_dialogs_closed'] = outcome.get('more_dialogs_closed', 0) + len(noted)
        if _trace_bytes(trace) <= budget:
            return
    key = _FITTED_FIELDS.get(outcome.get('action'))
    result = outcome.get('result')
    if key is None or type(result) is not dict or type(result.get(key)) not in (str, list):
        raise BrowserPlanRefused('browser_output_too_large')
    full = result[key]
    result['truncated'] = True

    def fits(size: int) -> bool:
        result[key] = full[:size]
        if key == 'elements':
            result['count'] = size
        return _trace_bytes(trace) <= budget

    if not fits(0):
        raise BrowserPlanRefused('browser_output_too_large')
    low, high = 0, len(full)
    while low < high:
        middle = (low + high + 1) // 2
        if fits(middle):
            low = middle
        else:
            high = middle - 1
    fits(low)


def _make_room(trace: list, facts: dict) -> None:
    """Leave out what earlier steps read, the largest first, so that *facts* fit beside the trace."""
    while trace and _trace_bytes([trace, facts]) > _TRACE_BYTES - 500:
        largest = max(trace, key=lambda outcome: _trace_bytes([outcome]))
        if largest.get('result') == {'left_out': True}:
            break
        largest['result'] = {'left_out': True}


async def _run_plan_step(driver, step: dict, run) -> dict:
    """One approved step, given a page that may stand still behind a dialog. *run* does it. Raises
    :class:`BrowserPlanStopped` when the plan cannot go on although the browser is whole."""
    watch = driver.dialogs if isinstance(getattr(driver, 'dialogs', None), browser_dialogs.DialogWatch) else None
    if watch is None:                       # a stand-in without a page of its own
        return await run()
    driver.stopped = None
    if watch.open is not None:
        if step['action'] not in _BEHIND_DIALOG:
            raise BrowserPlanStopped('browser_dialog_open')
        if step['action'] == 'snapshot':
            return {'action': 'snapshot', 'status': 'done',
                    'result': {'observation': 'dialog', 'dialog': watch.open.view(), 'refs': []}}
    failed = None
    try:
        outcome = await run()
    except browser_vision.VisionRefused as exc:
        raise BrowserPlanStopped(str(exc)) from None
    except BrowserPlanRefused:
        raise
    except Exception as exc:
        outcome, failed = {}, exc
    if outcome.get('status') != 'done':
        if driver.stopped is None and not driver.lost:
            await asyncio.sleep(0.2)        # the end of the browser is told a moment after the call fails
        if driver.stopped is not None:
            raise BrowserPlanStopped(driver.stopped.reason, driver.stopped.error) from None
        if driver.lost:
            raise BrowserPlanRefused('browser_disconnected') from None
        if failed is not None:
            raise failed
    outcome.update(watch.take_noted())
    return outcome


def _stopped_result(exc: BrowserPlanStopped, driver, trace: list, *, session: bool) -> dict:
    """Why the plan ended, after which steps, and the dialog that is open."""
    reason, watch = str(exc), driver.dialogs
    detail = _ONE_RUN_DIALOG if reason == 'browser_dialog_open' and not session else OWN_STEP_DETAILS.get(reason, '')
    facts = {'reason': reason, 'detail': detail, 'stopped_at': len(trace) + 1, **exc.facts, **watch.take_noted(),
             **({'dialog': watch.open.view()} if watch.open is not None else {})}
    _make_room(trace, facts)
    return {'ok': False, **facts, 'trace': trace}


def _left_open(driver, trace: list) -> dict:
    """The dialog that the last step of a finished plan opened, for its result."""
    watch = getattr(driver, 'dialogs', None)
    if not isinstance(watch, browser_dialogs.DialogWatch) or watch.open is None:
        return {}
    facts = {'dialog': watch.open.view()}
    _make_room(trace, facts)
    return facts


def _server_domains() -> tuple[str, ...]:
    from .browser_transport import is_private_host_literal

    raw = env_str('JARVIS_BROWSER_ALLOWED_DOMAINS', '')
    domains = tuple(part.strip().lower() for part in raw.split(',') if part.strip())
    if not domains or len(domains) > 64 or any(
        len(domain) > 253 or is_private_host_literal(domain) or not re.fullmatch(
            r'[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)*', domain)
        for domain in domains
    ):
        raise BrowserPlanRefused('browser_allowlist_unavailable')
    return domains


def _chrome_binary() -> str | None:
    if sys.platform == 'darwin':
        path = Path('/Applications/Google Chrome.app/Contents/MacOS/Google Chrome')
        return str(path) if path.is_file() else None
    if sys.platform == 'win32':
        for root in (os.environ.get('PROGRAMFILES'), os.environ.get('PROGRAMFILES(X86)'),
                     os.environ.get('LOCALAPPDATA')):
            if root:
                path = Path(root) / 'Google' / 'Chrome' / 'Application' / 'chrome.exe'
                if path.is_file():
                    return str(path)
        return None
    for name in ('google-chrome', 'google-chrome-stable', 'chromium', 'chromium-browser'):
        found = shutil.which(name)
        if found:
            return found
    return None


# Playwright resolves channel='chrome' to Google Chrome's fixed install only, never PATH.
_CHROME_CHANNEL_LINUX = Path('/opt/google/chrome/chrome')


def _launch_target() -> dict:
    """What the driver launches: the Chrome channel, or the Chromium readiness found.

    Readiness accepts distro Chromium (docs/PLAYWRIGHT_OPERATOR.md), but every launch asked
    for channel='chrome', so on a Chromium-only Linux host each approved run failed at
    startup after the owner had approved it (review of #1321)."""
    if sys.platform == 'win32':
        binary = _chrome_binary()
        return {'executable_path': binary} if binary else {'channel': 'chrome'}
    if sys.platform != 'linux' or _CHROME_CHANNEL_LINUX.is_file():
        return {'channel': 'chrome'}
    binary = _chrome_binary()
    return {'executable_path': binary} if binary else {'channel': 'chrome'}


def missing_for_browser(*, kernel=None, queue=None, fixture_origin=None) -> str:
    """The first local prerequisite that is not there, or ''; never launches a browser or resolves a site."""
    from .env_config import env_flag
    from .kernel import kernel_enabled

    try:
        if not env_flag('JARVIS_PLAYWRIGHT_HOST'):
            return 'browser_switched_off'
        if not env_flag('JARVIS_UNIFIED_ACTION_API') or not kernel_enabled() or not callable(kernel):
            return 'browser_needs_action_kernel'
        if getattr(queue, 'mediation_mode', None) != 'enforce':
            return 'browser_needs_mediation'
        if env_str('JARVIS_PLAYWRIGHT_BROWSER', 'chromium') != 'chromium':
            return 'browser_engine_unsupported'
        if fixture_origin is None:
            _server_domains()
        if importlib.util.find_spec('playwright') is None or importlib.util.find_spec('psutil') is None:
            return 'browser_package_missing'
        return '' if _chrome_binary() else 'browser_chrome_missing'
    except BrowserPlanRefused as exc:
        return str(exc)
    except (ImportError, ValueError):
        return 'browser_unavailable'


def local_browser_ready(*, kernel=None, queue=None, fixture_origin=None) -> bool:
    """Read-only local prerequisites; never launches a browser or resolves a site."""
    return not missing_for_browser(kernel=kernel, queue=queue, fixture_origin=fixture_origin)


def _fixture_allowed() -> bool:
    """A test, or the reality harness's own child process, which holds no hub data."""
    from .observability.local_live_reality import fixture_page_allowed

    return bool(env_str('PYTEST_CURRENT_TEST')) or fixture_page_allowed()


class BrowserRuntime:
    """One owner-approved plan, one ephemeral Chromium profile, one cleanup owner."""

    def __init__(self, *, queue, approved_task, authorizer, enqueue,
                 execution_check, registration=None, fixture_origin=None,
                 driver_factory=None, control_current=None, revalidator=None,
                 attached_browsers=None, emergency_stopped=None):
        if fixture_origin is not None and not _fixture_allowed():
            raise ValueError('browser fixture is test-only')
        self.queue, self.approved_task = queue, approved_task
        self.authorizer, self.enqueue = authorizer, enqueue
        self.execution_check = execution_check
        self.registration = registration
        self.fixture_origin = fixture_origin
        self.driver_factory = driver_factory
        self.control_current = control_current or (lambda _task: True)
        self.revalidator = revalidator
        #: H246: the broker the owner's attached browsers register with, or None.
        self.attached_browsers = attached_browsers or (lambda: None)
        self.emergency_stopped = emergency_stopped or (lambda: False)
        self.last_profile = None
        self.last_browser_identity = None
        self._uncertain_drivers = []
        self._uncertain_sessions = {}
        self._close_tasks = {}
        self._cleanup_lock = asyncio.Lock()
        from .browser_session import BrowserOwnershipJournal
        self.sessions = {}
        #: What each page showed last, for the owner's preview pane.
        self.previews = browser_preview.PagePreviews()
        self._active_plans = set()
        self.journal = BrowserOwnershipJournal(
            Path(env_str('JARVIS_HOME', str(Path.home() / '.jarvis'))) / 'browser-ownership')
        try:
            self._journal_uncertain = bool(self.journal.entries())
        except (OSError, ValueError):
            self._journal_uncertain = True
        self._reaper_task = None
        self._owner_close_tasks = {}
        if self._journal_uncertain:
            with contextlib.suppress(RuntimeError):
                asyncio.get_running_loop().create_task(self.reap_orphans())

    def ready(self):
        return (not self._uncertain_drivers and not self._journal_uncertain
                and local_browser_ready(kernel=self.authorizer, queue=self.queue,
                                        fixture_origin=self.fixture_origin))

    def unavailable_reason(self) -> str:
        """Why no browser can start on this hub now, or ''."""
        if self.ready():
            return ''
        if self._uncertain_drivers or self._journal_uncertain:
            return 'browser_cleanup_unverified'
        return missing_for_browser(kernel=self.authorizer, queue=self.queue,
                                   fixture_origin=self.fixture_origin) or 'browser_unavailable'

    def sites(self) -> tuple[str, ...]:
        """The sites a plan may open; their subdomains are included."""
        return ('fixture.browser.test', 'frame.other.test') if self.fixture_origin else _server_domains()

    def _sites_listed(self, steps) -> None:
        """No card is raised for a site the plan could not open. The run checks again, with the address behind it."""
        sites = self.sites()
        for step in steps:
            if step['action'] != 'navigate':
                continue
            host = (urlsplit(step['url']).hostname or '').lower().rstrip('.')
            if not any(host == site or host.endswith('.' + site) for site in sites):
                raise BrowserPlanRefused('browser_site_not_listed')

    def _site_note(self) -> str:
        sites = self.sites()
        more = f' and {len(sites) - MAX_DOMAINS_SHOWN} more' if len(sites) > MAX_DOMAINS_SHOWN else ''
        return (f'The browser opens only these sites and their subdomains: {", ".join(sites[:MAX_DOMAINS_SHOWN])}{more}. '
                'The owner names them in NERVA_BROWSER_ALLOWED_DOMAINS.')

    def schema_overrides(self):
        """H296 — the sites a plan may open here, and whether a run can be filmed now. The browsers the
        owner attached are named to the owner's side alone, as the page that lists them does (H435)."""
        from .session_access import kept_apart

        if not self.ready():
            return {'description': 'The browser cannot run on this hub now, so every call is refused.',
                    'omit': list(INPUT_SCHEMA['properties'])}
        domains = (self.fixture_origin,) if self.fixture_origin else _server_domains()
        attached = [] if kept_apart() else sorted(self._attached())
        looks = not self._vision_reason()
        shown = ', '.join(domains[:MAX_DOMAINS_SHOWN])
        if len(domains) > MAX_DOMAINS_SHOWN:
            shown += f' and {len(domains) - MAX_DOMAINS_SHOWN} more'
        return {
            'description': f'Propose one bounded browser plan. It opens only these sites and their subdomains: {shown}. '
                           'The owner approves each plan.',
            'properties': {
                'mode': {'enum': ['start', 'act', 'close'], 'description': (
                    'Leave out for one run. start keeps the page open and answers a session_id; act and close '
                    'take it.')},
                'steps': {'description': (
                    'The first one navigates. A run or start: navigate (url), extract (selector), snapshot, wait '
                    '(timeout_ms), click (selector), type (selector, text), submit (selector). In act, click, type '
                    'and submit take the ref of the last snapshot, and there are scroll, press, back, console and '
                    'get_images. In both: read_js (script: one expression that only reads), execute_js (script: a '
                    'function body that may change the page), '
                    + ('vision (question about a picture of the visible page), ' if looks else '')
                    + 'and dialog (kind confirm, prompt or beforeunload; its exact message; answer accept or dismiss; '
                      'text for a prompt), right after the step that opens it, or alone in act when a result '
                      'shows an open dialog.')},
                **({'browser': {'enum': attached, 'description': (
                    'A browser the owner attached, signed in to the owner\'s accounts. Name it only for a page '
                    'that needs such a sign-in. It takes one run without mode or record, keeps its page between '
                    'runs (so navigate need not come first), and the owner can take it over in between.')}}
                   if attached else {}),
            },
            'omit': [*(['record'] if browser_recording.unavailable_reason() else []),
                     *([] if attached else ['browser'])],
        }

    @staticmethod
    def _vision_reason() -> str:
        """Why no plan can have a page looked at now, or ''."""
        try:
            browser_vision.target()
        except browser_vision.VisionRefused as exc:
            return str(exc)
        return ''

    @staticmethod
    def _own_step_binding(steps, session=None) -> dict:
        """What the approval of these steps is bound to beyond their words: the image model a picture goes to,
        and the very dialog that is open in a session. Raises when there is none."""
        bound = {}
        if _looks(steps):
            try:
                bound['vision'] = browser_vision.target()
            except browser_vision.VisionRefused as exc:
                raise BrowserPlanRefused(str(exc)) from None
        watch = getattr(getattr(session, 'driver', None), 'dialogs', None)
        if isinstance(watch, browser_dialogs.DialogWatch) and steps:
            found = watch.open
            # The step that meets the dialog: whatever only looks or waits goes before it.
            met = next((step for step in steps if step['action'] not in _BEHIND_DIALOG - {'dialog'}), None)
            if found is None and steps[0]['action'] == 'dialog':
                raise BrowserPlanRefused('browser_no_dialog')
            if found is not None and met is not None:
                refused = found.fits(met) if met['action'] == 'dialog' else 'browser_dialog_open'
                if refused:
                    raise BrowserPlanRefused(refused)
                bound['dialog'] = found.number
        return bound

    def _own_steps_current(self, steps, binding, session=None) -> None:
        """The approval still fits, or :class:`BrowserPlanRefused` says what changed."""
        if _looks(steps) and self._own_step_binding(steps)['vision'] != binding['vision']:
            raise BrowserPlanRefused('browser_vision_changed')
        if 'dialog' in binding and session is not None:
            found = session.driver.dialogs.open
            if found is None:                               # answered since, and a later one is another question
                raise BrowserPlanRefused('browser_no_dialog')
            if found.number != binding['dialog']:           # another one, whatever it says
                raise BrowserPlanRefused('browser_dialog_changed')

    def _attached(self) -> dict[str, str]:
        broker = self.attached_browsers()
        return broker.attached() if broker is not None else {}

    def _attachment(self, name: str) -> str:
        """The id of this attachment of the owner's browser *name*."""
        found = self._attached().get(name)
        if found is None:
            raise BrowserPlanRefused('attached_browser_unavailable')
        return found

    def _head(self):
        domains = ('fixture:' + self.fixture_origin,) if self.fixture_origin else _server_domains()
        source = []
        files = ('browser_runtime.py', 'browser_agent.py', 'browser_transport.py',
                 'browser_playwright.py', 'browser_kernel.py', 'browser_session.py',
                 'browser_profile.py', 'browser_recording.py', 'browser_attached.py',
                 'browser_broker.py', 'browser_dialogs.py', 'browser_scripts.py', 'browser_vision.py',
                 'browser_preview.py')
        if os.name == 'nt':
            files += ('browser_windows_journal.py', 'checkpoint_windows_fs.py', 'persistence/private_file.py')
        for name in files:
            source.append(hashlib.sha256((Path(__file__).parent / name).read_bytes()).hexdigest())
        encoded = json.dumps([domains, source, _chrome_binary(),
                              env_str('JARVIS_PLAYWRIGHT_BROWSER', 'chromium')],
                             separators=(',', ':')).encode()
        return hashlib.sha256(encoded).hexdigest()

    def _ready(self):
        if self._uncertain_drivers or self._journal_uncertain:
            raise BrowserPlanRefused('browser_cleanup_unverified')
        if not self.ready():
            raise BrowserPlanRefused('browser_unavailable')

    def _settle_close(self, driver, task):
        if self._close_tasks.get(driver) is not task or not task.done():
            return False
        try:
            task.result()
        except BaseException:
            return False
        self._close_tasks.pop(driver, None)
        self._uncertain_drivers = [item for item in self._uncertain_drivers if item is not driver]
        return True

    def _start_close(self, driver):
        task = self._close_tasks.get(driver)
        if task is not None and not task.done():
            return task
        if all(item is not driver for item in self._uncertain_drivers):
            self._uncertain_drivers.append(driver)
        task = asyncio.create_task(driver.close())
        self._close_tasks[driver] = task
        task.add_done_callback(lambda finished: self._settle_close(driver, finished))
        return task

    async def _await_close(self, driver, task):
        try:
            await asyncio.wait_for(asyncio.shield(task), CLOSE_WAIT_SECONDS)
        except TimeoutError:
            task.cancel()
            return False
        except asyncio.CancelledError:
            if asyncio.current_task().cancelling():
                raise
            return False
        except Exception:
            return False
        return self._settle_close(driver, task) or all(
            item is not driver for item in self._uncertain_drivers)

    def preflight(self, args):
        from .session_access import kept_apart
        from .tool_rpc import ToolRPCValidationError

        try:
            self._ready()
            task = self.approved_task()
            if type(args) is dict and 'mode' in args:
                if 'browser' in args:
                    raise BrowserPlanRefused('attached_browser_one_run_only')
                if task is None:
                    request = validate_browser_request(args)
                    self._sites_listed(request.steps)
                    session = self.sessions.get(request.session_id) if request.session_id else None
                    if request.mode == 'start':
                        if len(self.sessions) >= 4:
                            raise BrowserPlanRefused('browser_session_capacity')
                        generation = 0
                    elif session is None or not session.current() or session.lock.locked():
                        raise BrowserPlanRefused('browser_session_unavailable')
                    elif session.paused and request.mode != 'close':
                        raise BrowserPlanRefused('browser_session_paused')
                    elif any(step['action'] == 'navigate' and urlsplit(step['url']).hostname not in session.pins.pinned_hosts()
                             for step in request.steps):
                        raise BrowserPlanRefused('browser_session_other_site')
                    else:
                        generation = session.generation
                    spec = self.registration() if callable(self.registration) else None
                    if spec is None:
                        raise BrowserPlanRefused('browser_registration_unavailable')
                    bound = {key: value for key, value in args.items() if key != 'record'}
                    if request.mode != 'close':
                        bound['steps'] = list(request.steps)
                    bound['_binding'] = {
                        'nonce': secrets.token_hex(16), 'head': self._head(),
                        'plan_sha256': request.sha256,
                        'registration_key': spec.get('_consent_registration_key'),
                        'registration_epoch': spec.get('_grouping_epoch'),
                        'session_generation': generation,
                        **self._own_step_binding(request.steps, session),
                    }
                    return bound
                if '_binding' not in args:
                    raise BrowserPlanRefused('approved_payload_changed')
                unbound = {key: value for key, value in args.items() if key != '_binding'}
                request = validate_browser_request(unbound)
                binding = args['_binding']
                session = self.sessions.get(request.session_id) if request.session_id else None
                generation = 0 if request.mode == 'start' else (
                    session.generation if session is not None and session.current() else None)
                if session is not None and session.paused and request.mode != 'close':
                    raise BrowserPlanRefused('browser_session_paused')
                if (type(binding) is not dict or set(binding) - {'dialog'} != {
                        'nonce', 'head', 'plan_sha256', 'registration_key',
                        'registration_epoch', 'session_generation',
                        *(('vision',) if _looks(request.steps) else ())}
                        or not re.fullmatch('[0-9a-f]{32}', str(binding['nonce']))
                        or binding['head'] != self._head()
                        or binding['plan_sha256'] != request.sha256
                        or binding['session_generation'] != generation
                        or not self._registration_current(args)
                        or (request.mode != 'close' and args['steps'] != list(request.steps))):
                    raise BrowserPlanRefused('approved_payload_changed')
                self._own_steps_current(request.steps, binding, session)
                return args
            if task is None:
                plan = validate_browser_plan(args)
                if plan.browser and kept_apart():        # before the name is looked up: it says nothing of it
                    raise BrowserPlanRefused('attached_browser_owner_only')
                self._sites_listed(plan.steps)
                self._recording_ready(plan)
                spec = self.registration() if callable(self.registration) else None
                if spec is None:
                    raise BrowserPlanRefused('browser_registration_unavailable')
                return {**plan.args(), '_binding': {
                    'nonce': secrets.token_hex(16), 'head': self._head(),
                    'plan_sha256': plan.sha256,
                    'registration_key': spec.get('_consent_registration_key'),
                    'registration_epoch': spec.get('_grouping_epoch'),
                    **({'attachment': self._attachment(plan.browser)} if plan.browser else {}),
                    **self._own_step_binding(plan.steps),
                }}
            if type(args) is not dict or set(args) - {'record', 'browser'} != {'steps', '_binding'}:
                raise BrowserPlanRefused('approved_payload_changed')
            plan = self._approved_plan(args)
            binding = args['_binding']
            if (type(binding) is not dict or set(binding) != {
                    'nonce', 'head', 'plan_sha256', 'registration_key', 'registration_epoch',
                    *({'attachment'} if plan.browser else ()), *({'vision'} if _looks(plan.steps) else ())}
                    or not re.fullmatch('[0-9a-f]{32}', str(binding['nonce']))
                    or binding['head'] != self._head() or binding['plan_sha256'] != plan.sha256
                    or {key: value for key, value in args.items() if key != '_binding'} != plan.args()
                    or not self._registration_current(args)):
                raise BrowserPlanRefused('approved_payload_changed')
            self._recording_ready(plan)
            self._own_steps_current(plan.steps, binding)
            if plan.browser and self._attachment(plan.browser) != binding['attachment']:
                raise BrowserPlanRefused('attached_browser_changed')
            return args
        except BrowserPlanRefused as exc:
            details = {**browser_recording.DETAILS, **browser_attached.DETAILS, **OWN_STEP_DETAILS,
                       **({'browser_site_not_listed': self._site_note()} if str(exc) == 'browser_site_not_listed' else {})}
            raise ToolRPCValidationError(str(exc), detail=details.get(str(exc), '')) from None
        except OSError:
            raise ToolRPCValidationError('browser_unavailable') from None

    @staticmethod
    def _approved_plan(args) -> BrowserPlan:
        return validate_browser_plan({key: value for key, value in args.items() if key != '_binding'})

    @staticmethod
    def _recording_ready(plan) -> None:
        """Refuse a video that cannot be made before the owner is asked, and again before it runs."""
        reason = browser_recording.unavailable_reason() if plan.video else ''
        if reason:
            raise BrowserPlanRefused(reason)

    @staticmethod
    def _plan_note(args) -> str:
        """What the card of this plan says about people, '' for a plan that keeps and shows nothing of theirs."""
        looks = args.get('_binding', {}).get('vision')
        return ' '.join([
            *([browser_recording.PRIVACY_NOTE] if args.get('record') is True else []),
            *([browser_attached.card_note(args['browser'])] if args.get('browser') else []),
            *([browser_vision.card_note(looks)] if looks else [])])

    def _card_said(self, task, args) -> bool:
        """The card the owner accepted had that note, alone or after the words about outside text."""
        from .browser_kernel import OUTSIDE_NOTE

        note = self._plan_note(args)
        return not note or task.payload.get('privacy_note') in (note, f'{OUTSIDE_NOTE} {note}')

    def intake(self, agent, args):
        from .action_origin import current_action_origin
        from .approval_outcomes import tool_approval_scope
        from .autonomy.approval_grouping import model_request_scope
        from .autonomy.consent_registration import trusted_registration_key
        from .browser_kernel import OUTSIDE_NOTE
        from .kernel import Action, Decision, Verdict
        from .kernel.unattended import bound_door
        from .security.taint import TAINTED_RECALL_ORIGIN, mark_if_untrusted
        from .subagents import delegated_title
        from .tool_rpc import ToolRPCValidationError

        self._ready()
        if args.get('mode') in {'act', 'close'}:
            session = self.sessions.get(args.get('session_id'))
            if session is None or session.agent != agent or not session.current():
                raise ToolRPCValidationError('browser_session_unavailable')
        spec = self.registration() if callable(self.registration) else None
        if spec is None or self.queue is None:
            raise ToolRPCValidationError('browser_registration_unavailable')
        origin = current_action_origin()
        request, title = {'tool': TOOL, 'args': args, 'target': TOOL}, TITLE
        if args.get('record') is True:
            title = browser_recording.TITLE
        elif args.get('browser'):
            title = browser_attached.TITLE.format(name=args['browser'])
        # An outside caller's plan gets no such words, and so no step of it: it waits, as before.
        door = bound_door()
        notes = [OUTSIDE_NOTE] if origin == TAINTED_RECALL_ORIGIN and (door is None or door.own_work) else []
        if notes := [*notes, *filter(None, [self._plan_note(args)])]:
            request['privacy_note'] = ' '.join(notes)
        payload = mark_if_untrusted(request, origin)
        title = delegated_title(title)
        action = Action(kind=KIND, agent=agent, title=title, payload=payload, origin=origin)
        decision = self.authorizer(action)
        if not isinstance(decision, Decision) or decision.verdict not in {Verdict.GRANT, Verdict.QUEUE}:
            raise ToolRPCValidationError('kernel_denied')
        with tool_approval_scope(TOOL), model_request_scope(
            actor=agent, tool=TOOL, args=args, epoch=spec['_grouping_epoch'],
            registration_is_live=lambda: self.registration() is spec,
            registration_key=spec['_consent_registration_key'],
            registration_key_is_live=lambda candidate: (
                self.registration() is spec and trusted_registration_key(TOOL, spec) == candidate),
        ):
            task_id = self.enqueue(agent, KIND, title, payload=payload, risk_tier=3,
                                   autonomy_level='ask', origin=origin)
        task = self.queue.get(task_id)
        if (task is None or task.kind != KIND or task.payload != payload
                or task.autonomy_level != 'ask'):
            raise ToolRPCValidationError('browser_proposal_unbound')
        return task_id

    def _current(self, task, args):
        from .browser_kernel import accepted_by_a_person

        try:
            if task is None or self.queue is None or getattr(self.queue, 'mediation_mode', None) != 'enforce':
                return False
            live = self.queue.get(getattr(task, 'id', None))
            fingerprint = self.queue.execution_fingerprint(task)
            return bool(
                live is not None and live.status == 'running' and live.kind == KIND
                and live.autonomy_level == 'ask' and accepted_by_a_person(live)
                and live.payload == task.payload and live.payload.get('args') == args
                and fingerprint and self.queue.execution_fingerprint(live) == fingerprint
                and self.queue.validate_mediated_execution(task, fingerprint)
                and self.execution_check(task) is True
                and self.control_current(task) is True
                and self._registration_current(args)
            )
        except Exception:
            return False

    def _registration_current(self, args):
        from .autonomy.consent_registration import trusted_registration_key

        spec = self.registration() if callable(self.registration) else None
        binding = args.get('_binding') if type(args) is dict else None
        return bool(
            spec is not None and type(binding) is dict
            and spec.get('capability_id') == 'tool:browser_run'
            and binding.get('registration_key') == spec.get('_consent_registration_key')
            and binding.get('registration_epoch') == spec.get('_grouping_epoch')
            and trusted_registration_key(TOOL, spec) == spec.get('_consent_registration_key')
        )

    async def execute(self, args):
        if type(args) is dict and args.get('mode') in {'start', 'act', 'close'}:
            return await self.execute_session(args)
        from .browser_agent import BrowserPolicy, GovernedBrowser
        from .browser_kernel import BrowserActionExecutor, approved_step_scope
        from .browser_playwright import PlaywrightBrowserDriver
        from .browser_transport import PinnedResolver

        task = self.approved_task()
        part, filming = None, False     # where the recorder saves, until its file is kept or dropped
        video = {}
        try:
            self.preflight(args)
            if not self._current(task, args):
                raise BrowserPlanRefused('browser_approval_invalid')
            plan = self._approved_plan(args)
            deadline = asyncio.get_running_loop().time() + _plan_seconds(plan.steps)
            if not self._card_said(task, args):      # a video, whose browser this is, or who looks at the page
                raise BrowserPlanRefused('browser_approval_invalid')
            if plan.browser:
                return await self._execute_attached(task, args, plan)
            if self.fixture_origin:
                from .browser_agent import FixtureBrowserPolicy
                policy = FixtureBrowserPolicy(self.fixture_origin)
                host = urlsplit(self.fixture_origin).hostname
                pins = PinnedResolver(mode='lan', resolver=lambda candidate, *, mode: (
                    (['127.0.0.1'], None) if candidate == host and mode == 'lan'
                    else ([], 'fixture_only')))
            else:
                policy = BrowserPolicy(list(_server_domains()))
                pins = PinnedResolver(mode='public')
            async with asyncio.timeout_at(deadline):
                for step in plan.steps:
                    if step['action'] == 'navigate':
                        allowed, _ = await asyncio.to_thread(policy.domain_allowed, step['url'])
                        if not allowed or not self._current(task, args):
                            raise BrowserPlanRefused('browser_egress_denied')
                        await pins.pin_async(step['url'])
                        if not self._current(task, args):
                            raise BrowserPlanRefused('browser_approval_invalid')
            if self.driver_factory:
                driver = self.driver_factory()
            else:
                driver = PlaywrightBrowserDriver.from_env(
                    browser='chromium', headless=True, **_launch_target(),
                    allow_private_urls=bool(self.fixture_origin), transport=pins)
            driver.set_transport(pins)
            driver.set_url_guard(policy.domain_allowed)
            bind_execution = getattr(driver, 'set_execution_guard', None)
            if callable(bind_execution):
                bind_execution(lambda: self._current(task, args))
            elif self.driver_factory is None:
                raise BrowserPlanRefused('browser_execution_guard_unavailable')
            executor = BrowserActionExecutor(driver, authorizer=self.authorizer,
                                             revalidator=self.revalidator)
            browser = GovernedBrowser(driver=driver, policy=policy, agent=task.agent,
                                      action_executor=executor, transport=pins)
            trace = []
            page, ended = f"run-{getattr(task, 'id', 0)}", 'failed'
            if hasattr(driver, 'dialogs'):      # held only for a plan that says how to answer
                driver.dialogs.hold = any(step['action'] == 'dialog' for step in plan.steps)
            sid = None
            if self.driver_factory is None:
                sid = secrets.token_hex(16)
                self._bind_journal(driver, sid)
                self._active_plans.add(sid)
            try:
                refused = None
                try:
                    async with asyncio.timeout_at(deadline):
                        if plan.video:
                            part = await asyncio.to_thread(browser_recording.reserve, task.id)
                            await self._start_recording(driver, part)
                            filming = True
                        for index, step in enumerate(plan.steps):
                            if not self._current(task, args):
                                raise BrowserPlanRefused('browser_approval_invalid')
                            with approved_step_scope(task, plan.sha256, index, step,
                                                     lambda: self._current(task, args)):
                                async with asyncio.timeout(_step_seconds(step)):
                                    if (getattr(driver, 'requires_kernel', False) is True
                                            and step['action'] in _READ_STEPS):
                                        read_gate = await executor.check_read(step)
                                        if read_gate.status != 'completed':
                                            raise BrowserPlanRefused('browser_kernel_refused')

                                    async def run(step=step):
                                        if step['action'] == 'snapshot':
                                            return {'action': 'snapshot', 'status': 'done',
                                                    'result': await driver.observe_snapshot(
                                                        selector=step.get('selector', 'body'))}
                                        if step['action'] == 'vision':
                                            return await self._look(driver, step, args)
                                        return await browser.run_step(step)

                                    outcome = await _run_plan_step(driver, step, run)
                            if step['action'] in _OWN_STEPS and not self._current(task, args):
                                raise BrowserPlanRefused('browser_approval_invalid')
                            if outcome.get('status') != 'done':
                                raise BrowserPlanRefused('browser_step_refused')
                            _append_within_budget(trace, outcome)
                            await self._show(driver, page, step, last=index == len(plan.steps) - 1,
                                             kind='run', agent=task.agent)
                except (BrowserPlanRefused, TimeoutError) as exc:
                    refused = exc
                except Exception as exc:
                    # A snapshot raises what the page answered, where every other step is refused
                    # by name. A filmed run is refused by name too, so its result can name the video.
                    if not filming:
                        raise
                    logger.warning('a recorded browser step failed (%s)', type(exc).__name__)
                    refused = BrowserPlanRefused('browser_step_refused')
                # A run that stopped part way is filmed up to there, but only while its
                # approval stands: nothing filmed under a withdrawn one is kept.
                if filming and self._current(task, args):
                    video = await self._keep_recording(driver, part)
                if isinstance(refused, BrowserPlanStopped) and self._current(task, args):
                    return {**_stopped_result(refused, driver, trace, session=False), **video}
                if refused is not None:
                    raise refused
                ended = 'finished'
                return {'ok': True, 'plan_sha256': plan.sha256, **_left_open(driver, trace), 'trace': trace, **video}
            finally:
                self.previews.end(page, ended)
                try:
                    if not await self._close_driver(driver, sid):
                        raise BrowserPlanRefused('browser_cleanup_unverified') from None
                finally:
                    self._active_plans.discard(sid)
        except (BrowserPlanRefused, TimeoutError) as exc:
            reason = 'browser_timeout' if isinstance(exc, TimeoutError) else str(exc)
            detail = OWN_STEP_DETAILS.get(reason)
            return {'ok': False, 'reason': reason, **({'detail': detail} if detail else {}), **video}
        finally:
            if part is not None:
                browser_recording.discard(part)

    async def _show(self, driver, page: str, step: dict, *, last: bool, kind: str, agent: str, session=None) -> None:
        """Keep what an approved step left on the page for the owner's preview pane, while its approval holds."""
        if last or step['action'] in browser_preview.CHANGES:
            await self.previews.look(driver, page, kind=kind, agent=agent,
                                     generation=lambda: session.generation if session is not None else 0)

    @staticmethod
    async def _look(driver, step: dict, args: dict) -> dict:
        """A picture of the visible page, and what the approved model says of it."""
        import base64

        shot = await driver.screenshot(full_page=False)
        said = await browser_vision.ask(base64.b64decode(shot['image_base64']), step['question'],
                                        approved=args['_binding']['vision'])
        return {'action': 'vision', 'status': 'done', 'result': {**said, 'url': shot['url']}}

    async def _execute_attached(self, task, args, plan):
        """The plan in the browser the owner attached: no profile, no recorder, no session here."""
        from .browser_agent import BrowserPolicy, FixtureBrowserPolicy
        from .browser_kernel import BrowserActionExecutor

        policy = (FixtureBrowserPolicy(self.fixture_origin) if self.fixture_origin
                  else BrowserPolicy(list(_server_domains())))

        def stopped():
            if self.emergency_stopped():
                return 'browser_emergency_stop'
            return '' if self.control_current(task) is True else 'browser_approval_invalid'

        def why_not():
            return stopped() or ('' if self._current(task, args) else 'browser_approval_invalid')

        held = browser_attached.AttachedPlan(
            self.attached_browsers(), args['_binding']['attachment'], task_id=task.id, steps=len(plan.steps),
            policy=policy, why_not=why_not, stopped=stopped)
        driver = browser_attached.AttachedBrowserDriver(held)
        executor = BrowserActionExecutor(driver, authorizer=self.authorizer, revalidator=self.revalidator)
        trace = []
        try:
            with held:
                await browser_attached.run_steps(
                    held, task, plan.steps, sha256=plan.sha256, executor=executor, driver=driver,
                    current=lambda: self._current(task, args),
                    keep=lambda outcome: _append_within_budget(trace, outcome, _TRACE_BYTES - 2_000))
            result = {'ok': True, 'plan_sha256': plan.sha256, 'browser': plan.browser, 'trace': trace}
        except browser_attached.PlanEnded as exc:
            result = exc.result()
        except BrowserPlanRefused as exc:
            result = {'ok': False, 'reason': str(exc)}
        return {**result, **({'handback_notes': held.notes} if held.notes else {})}

    @staticmethod
    async def _start_recording(driver, part):
        from .browser_playwright import PlaywrightDriverError, PlaywrightRecordingFailed

        try:
            async with asyncio.timeout(20):
                await driver.start_recording(part, stop_bytes=browser_recording.STOP_RECORDING_BYTES)
        except PlaywrightRecordingFailed:
            raise BrowserPlanRefused('browser_recording_unavailable') from None
        except PlaywrightDriverError:
            raise BrowserPlanRefused('browser_failed') from None      # Chrome itself did not start

    @staticmethod
    async def _keep_recording(driver, part) -> dict:
        """The result's ``recording``: the kept file by name, or the reason there is none."""
        from .browser_playwright import PlaywrightRecordingFailed

        try:
            early = await driver.finish_recording()
        except PlaywrightRecordingFailed:
            return {'recording': {'reason': 'browser_recording_failed'}}
        kept = await asyncio.to_thread(browser_recording.keep, part)
        if 'file' in kept:
            kept['stopped_early'] = early
        return {'recording': kept}

    async def reap_uncertain(self):
        """Bounded explicit retry of retained cleanup; never forget an uncertain owner."""
        async with self._cleanup_lock:
            for driver in list(self._uncertain_drivers):
                task = self._close_tasks.get(driver)
                if task is not None and task.done():
                    if self._settle_close(driver, task):
                        continue
                    task = None
                if task is None:
                    task = self._start_close(driver)
                if not await self._await_close(driver, task):
                    if not task.done():
                        return False
                    task = self._start_close(driver)
                    if not await self._await_close(driver, task):
                        return False
            for driver, sid in list(self._uncertain_sessions.items()):
                if driver not in self._uncertain_drivers and driver not in self._close_tasks:
                    try:
                        await asyncio.to_thread(self.journal.remove, sid)
                    except (OSError, ValueError):
                        self._journal_uncertain = True
                        return False
                    self._uncertain_sessions.pop(driver, None)
            try:
                self._journal_uncertain = bool(self._uncertain_sessions or self._orphan_entries())
            except (OSError, ValueError):
                self._journal_uncertain = True
            return not self._uncertain_drivers and not self._journal_uncertain

    def _orphan_entries(self):
        return [path for path in self.journal.entries()
                if path.stem not in self.sessions and path.stem not in self._active_plans]

    def _bind_journal(self, driver, sid):
        driver.set_ownership_observer(lambda event, profile, identity: self._journal_observer(
            sid, event, profile, identity, driver.profile_identity))

    async def _journal_observer(self, sid, event, profile, identity, profile_identity):
        import psutil

        if not isinstance(profile_identity, dict) or not profile_identity:
            raise BrowserPlanRefused('browser_owner_unverified')
        if event == 'profile':
            if identity is None or not isinstance(getattr(identity, 'pid', None), int):
                raise BrowserPlanRefused('browser_owner_unverified')
            started = await asyncio.to_thread(lambda: psutil.Process(identity.pid).create_time())
            owner_started = await asyncio.to_thread(lambda: psutil.Process(os.getpid()).create_time())
            record = {'profile': str(profile), 'profile_identity': profile_identity,
                      'controller': [identity.pid, started],
                      'owner_process': [os.getpid(), owner_started], 'native': None}
        elif event == 'native':
            record = await asyncio.to_thread(self.journal.read, self.journal._file(sid))
            if (record.get('profile') != str(profile) or record.get('profile_identity') != profile_identity
                    or type(identity) is not tuple or len(identity) != 2
                    or type(identity[0]) is not int):
                raise BrowserPlanRefused('browser_owner_unverified')
            record['native'] = list(identity)
        else:
            raise BrowserPlanRefused('browser_owner_unverified')
        await asyncio.to_thread(self.journal.write, sid, record)

    def _session_authorized(self, session, task, args):
        try:
            return (session.active_task is task and session.active_args is args
                    and session.current() and session.head == self._head()
                    and session.owner == task.decided_by and session.agent == task.agent
                    and session.registration_key == args['_binding']['registration_key']
                    and self._current(task, args))
        except Exception:
            return False

    def _session_registration_current(self, session) -> bool:
        from .autonomy.consent_registration import trusted_registration_key

        try:
            spec = self.registration() if callable(self.registration) else None
            return bool(
                type(session.registration_key) is str and bool(session.registration_key)
                and type(session.registration_epoch) is str
                and re.fullmatch(r'[0-9a-f]{32}', session.registration_epoch) is not None
                and type(spec) is dict and spec.get('capability_id') == 'tool:browser_run'
                and spec.get('_consent_registration_key') == session.registration_key
                and spec.get('_grouping_epoch') == session.registration_epoch
                and trusted_registration_key(TOOL, spec) == session.registration_key
            )
        except Exception:
            return False

    def _session_network_current(self, session):
        """Playwright route tasks lack the worker ContextVar; validate its live row.

        The active tuple is installed only after the worker's full execution
        context check. This narrower callback is for requests spawned by Chrome,
        not for minting a new browser-step approval.
        """
        try:
            task, args = session.active_task, session.active_args
            if task is None or args is None or not session.current() or session.head != self._head():
                return False
            live = self.queue.get(task.id)
            fingerprint = self.queue.execution_fingerprint(task)
            return bool(
                live is not None and live.status == 'running' and live.kind == KIND
                and live.decision == 'accept' and live.decided_by == session.owner
                and live.agent == session.agent and live.payload == task.payload
                and live.payload.get('args') == args and fingerprint
                and self.queue.execution_fingerprint(live) == fingerprint
                and self.queue.validate_mediated_execution(task, fingerprint)
                and self.control_current(task) is True
                and self._registration_current(args)
            )
        except Exception:
            return False

    async def _close_session(self, session, why='closed'):
        self.previews.end(session.id, why)
        session.closed = True
        session.active_task = None
        session.active_args = None
        session.invalidate()
        self.sessions.pop(session.id, None)
        return await self._close_driver(session.driver, session.id)

    async def _close_driver(self, driver, sid):
        self.last_profile = getattr(driver, 'profile_dir', None)
        self.last_browser_identity = getattr(driver, 'owned_browser_identity', None)
        if sid is not None:
            self._uncertain_sessions[driver] = sid
        try:
            settled = await self._await_close(driver, self._start_close(driver))
            if settled and sid is not None:
                # The reaper can finish the same removal while the driver closes.
                async with self._cleanup_lock:
                    if self._uncertain_sessions.get(driver) == sid:
                        await asyncio.to_thread(self.journal.remove, sid)
                        self._uncertain_sessions.pop(driver)
            return settled
        except (OSError, ValueError):
            return False
        finally:
            if driver in self._uncertain_sessions:
                self._journal_uncertain = True
                self._ensure_reaper()

    def _ensure_reaper(self):
        if self._reaper_task is not None and not self._reaper_task.done():
            return
        self._reaper_task = asyncio.create_task(self._reap_sessions())

    async def _reap_sessions(self):
        cleanup_attempts = 0
        while self.sessions or (self._uncertain_sessions and cleanup_attempts < 3):
            await asyncio.sleep(1)
            for session in list(self.sessions.values()):
                try:
                    stale = (not session.current() or session.head != self._head()
                             or getattr(session.driver, 'lost', False) is True
                             or not self._session_registration_current(session)
                             or self.control_current(session.owner_task) is not True)
                except Exception:
                    stale = True
                if stale:
                    self.previews.end(session.id, 'browser_ended' if getattr(session.driver, 'lost', False) is True
                                      else 'withdrawn' if session.current() else 'time_is_up')
                    await self.close_owner_session(session.id)
            if self._uncertain_sessions and cleanup_attempts < 3:
                cleanup_attempts += 1
                await self.reap_uncertain()

    async def reap_orphans(self):
        """On restart, never resume old sessions; reconcile only verified native owners."""
        try:
            results = [await self.journal.reap_entry(path) for path in self._orphan_entries()]
            self._journal_uncertain = bool(self._uncertain_sessions or not all(results))
            return not self._journal_uncertain
        except Exception:
            self._journal_uncertain = True
            return False

    def owner_handoff(self, sid, *, paused, expected_generation):
        """Transfer control between approved steps. Previously signed steps stay invalid after release."""
        session = self.sessions.get(sid)
        if session is None or not session.current():
            raise BrowserPlanRefused('browser_session_unavailable')
        if not session.idle():
            raise BrowserPlanRefused('browser_session_busy')
        if expected_generation != session.generation:
            raise BrowserPlanRefused('browser_session_changed')
        if session.paused != paused:
            session.paused = paused
            session.invalidate()
        return {'paused': session.paused, 'generation': session.generation}

    async def close_owner_session(self, sid):
        """Authenticated owner close needs no actuator approval and never opens Chrome."""
        session = self.sessions.get(sid)
        closing = self._owner_close_tasks.get(sid)
        if session is None and closing is None:
            return False
        if session is not None:
            session.closed = True
            worker = session.active_worker
            if worker is not None and worker is not asyncio.current_task():
                session.close_cancelled = True
                worker.cancel()
        if closing is None and session is not None:
            async def settle():
                async with session.lock:
                    if session.id not in self.sessions:
                        return not self._uncertain_drivers and not self._journal_uncertain
                    return await self._close_session(session)

            closing = asyncio.create_task(settle())
            self._owner_close_tasks[sid] = closing

            def finished(task):
                self._owner_close_tasks.pop(sid, None)
                try:
                    if task.result() is True and not self._uncertain_drivers:
                        self._journal_uncertain = bool(self._uncertain_sessions or self._orphan_entries())
                except BaseException:
                    self._journal_uncertain = True

            closing.add_done_callback(finished)
        try:
            return await asyncio.wait_for(asyncio.shield(closing), CLOSE_WAIT_SECONDS)
        except TimeoutError:
            self._journal_uncertain = True
            return False
        except asyncio.CancelledError:
            self._journal_uncertain = True
            raise

    async def _run_session_steps(self, session, task, args, request):
        from .browser_agent import GovernedBrowser
        from .browser_kernel import BrowserActionExecutor, approved_step_scope

        driver = session.driver
        executor = BrowserActionExecutor(driver, authorizer=self.authorizer,
                                         revalidator=self.revalidator)
        browser = GovernedBrowser(driver=driver, policy=session.policy, agent=task.agent,
                                  action_executor=executor, transport=session.pins)
        trace = []
        deadline = asyncio.get_running_loop().time() + _plan_seconds(request.steps)
        if isinstance(getattr(driver, 'dialogs', None), browser_dialogs.DialogWatch):
            driver.dialogs.approved = args['_binding'].get('dialog')

        async def run(step):
            if step['action'] == 'snapshot':
                result = await driver.reading(session.snapshot())
            elif step['action'] == 'console':
                result = await driver.console()
            elif step['action'] == 'get_images':
                result = await driver.reading(session.get_images())
            elif step['action'] == 'vision':
                return await self._look(driver, step, args)
            else:
                return await browser.run_step(step)
            return {'action': step['action'], 'status': 'done', 'result': result}

        async with asyncio.timeout_at(deadline):
            for index, step in enumerate(request.steps):
                if not self._session_authorized(session, task, args):
                    raise BrowserPlanRefused('browser_approval_invalid')
                if step['action'] == 'navigate':
                    host = urlsplit(step['url']).hostname
                    if host not in session.pins.pinned_hosts():
                        raise BrowserPlanRefused('browser_egress_denied')
                with approved_step_scope(task, request.sha256, index, step,
                                         lambda: self._session_authorized(session, task, args),
                                         session_id=session.id,
                                         session_generation=session.generation):
                    async with asyncio.timeout(_step_seconds(step)):
                        if step['action'] in _READ_STEPS:
                            read_gate = await executor.check_read(step)
                            if read_gate.status != 'completed':
                                raise BrowserPlanRefused('browser_kernel_refused')
                        try:
                            outcome = await _run_plan_step(driver, step, lambda step=step: run(step))
                        except BrowserPlanStopped as exc:
                            # The page is whole, so the session stays for the owner's next answer.
                            if not self._session_authorized(session, task, args):
                                raise BrowserPlanRefused('browser_approval_invalid') from None
                            session.last_used = __import__('time').monotonic()
                            return {'session_id': session.id, 'generation': session.generation,
                                    **_stopped_result(exc, driver, trace, session=True)}
                if outcome.get('status') != 'done':
                    if outcome.get('reason') == 'stale_browser_ref':
                        raise BrowserPlanRefused('stale_browser_ref')
                    raise BrowserPlanRefused('browser_step_refused')
                if not self._session_authorized(session, task, args):
                    raise BrowserPlanRefused('browser_approval_invalid')
                if step['action'] in {'navigate', 'back'}:
                    session.invalidate()
                _append_within_budget(trace, outcome)
                await self._show(driver, session.id, step, last=index == len(request.steps) - 1,
                                 kind='session', agent=session.agent, session=session)
        session.last_used = __import__('time').monotonic()
        return {'ok': True, 'session_id': session.id, 'generation': session.generation,
                **_left_open(driver, trace), 'trace': trace}

    async def execute_session(self, args):
        from .browser_agent import BrowserPolicy, FixtureBrowserPolicy
        from .browser_playwright import PlaywrightBrowserDriver
        from .browser_session import BrowserSession
        from .browser_transport import PinnedResolver

        task = self.approved_task()
        session = None
        new = False
        entered = False
        request = None
        try:
            self.preflight(args)
            if not self._current(task, args):
                raise BrowserPlanRefused('browser_approval_invalid')
            request = validate_browser_request({key: value for key, value in args.items()
                                                if key != '_binding'})
            if not self._card_said(task, args):
                raise BrowserPlanRefused('browser_approval_invalid')
            if request.mode == 'start':
                if len(self.sessions) >= 4:
                    raise BrowserPlanRefused('browser_session_capacity')
                if any(item.agent == task.agent and item.owner == task.decided_by
                       for item in self.sessions.values()):
                    raise BrowserPlanRefused('browser_session_capacity')
                if self.fixture_origin:
                    policy = FixtureBrowserPolicy(self.fixture_origin)
                    pins = PinnedResolver(mode='lan', resolver=lambda candidate, *, mode: (
                        (['127.0.0.1'], None) if candidate in {
                            'fixture.browser.test', 'frame.other.test'} and mode == 'lan'
                        else ([], 'fixture_only')))
                else:
                    policy = BrowserPolicy(list(_server_domains()))
                    pins = PinnedResolver(mode='public')
                async with asyncio.timeout(120):
                    for step in request.steps:
                        if step['action'] == 'navigate':
                            allowed, _ = await asyncio.to_thread(policy.domain_allowed, step['url'])
                            if not allowed or not self._current(task, args):
                                raise BrowserPlanRefused('browser_egress_denied')
                            await pins.pin_async(step['url'])
                driver = self.driver_factory() if self.driver_factory else PlaywrightBrowserDriver.from_env(
                    browser='chromium', headless=True, **_launch_target(),
                    allow_private_urls=bool(self.fixture_origin), transport=pins)
                sid = secrets.token_hex(16)
                session = BrowserSession(sid, driver, policy, pins, task.agent,
                                         task.decided_by, task, self._head(),
                                         args['_binding']['registration_key'],
                                         args['_binding']['registration_epoch'])
                self.sessions[sid] = session
                new = True
                driver.set_transport(pins)
                driver.set_url_guard(policy.domain_allowed)
                driver.set_execution_guard(lambda: self._session_network_current(session))
                driver.set_ref_resolver(session.resolve_ref)
                if hasattr(driver, 'dialogs'):
                    driver.dialogs.hold = True          # the next approved plan can answer
                if self.driver_factory is None:
                    self._bind_journal(driver, sid)
            else:
                session = self.sessions.get(request.session_id)
                if session is not None and session.paused and request.mode != 'close':
                    raise BrowserPlanRefused('browser_session_paused')
                if (session is None or not session.current() or session.agent != task.agent
                        or session.owner != task.decided_by or session.head != self._head()
                        or args['_binding']['session_generation'] != session.generation):
                    raise BrowserPlanRefused('browser_session_unavailable')
            if session.lock.locked():
                raise BrowserPlanRefused('browser_session_busy')
            async with session.lock:
                session.active_task, session.active_args = task, args
                session.active_worker = asyncio.current_task()
                entered = True
                try:
                    if request.mode == 'close':
                        if not await self._close_session(session):
                            raise BrowserPlanRefused('browser_cleanup_unverified')
                        return {'ok': True, 'session_id': request.session_id, 'closed': True}
                    result = await self._run_session_steps(session, task, args, request)
                    self.previews.stays_open(session.id, agent=session.agent,
                                             url=str(getattr(getattr(session.driver, '_page', None), 'url', '')))
                    self._ensure_reaper()
                    return result
                finally:
                    session.active_task = None
                    session.active_args = None
                    session.active_worker = None
        except (BrowserPlanRefused, TimeoutError) as exc:
            if session is not None and (new or (entered and request is not None and request.mode != 'close')):
                await self._close_session(session, 'failed')
            reason = 'browser_timeout' if isinstance(exc, TimeoutError) else str(exc)
            detail = OWN_STEP_DETAILS.get(reason)
            return {'ok': False, 'reason': reason, **({'detail': detail} if detail else {})}
        except asyncio.CancelledError:
            current = asyncio.current_task()
            if (session is not None and session.close_cancelled and current is not None
                    and current.uncancel() == 0):
                # An owner or reaper close cancelled the step it was running. That close
                # settles the browser; the approved task ends refused, and the task running
                # it (the executor's handler, the autonomy loop above it) carries on. Any
                # other cancellation (budget, shutdown) still propagates.
                return {'ok': False, 'reason': 'browser_session_closed'}
            if session is not None and not session.closed:
                await self._close_session(session, 'failed')
            raise
        except Exception:
            if session is not None and not session.closed:
                await self._close_session(session, 'failed')
            return {'ok': False, 'reason': 'browser_failed'}
