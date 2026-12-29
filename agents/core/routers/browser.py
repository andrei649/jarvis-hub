"""Governed browser-use endpoints (H15.1) — extracted from web.py (CLN-3)."""

from __future__ import annotations

import asyncio
import json
import re
from collections.abc import Mapping
from typing import Annotated, Literal
from urllib.parse import urlsplit

from fastapi import APIRouter, Depends, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, Response
from fastapi.routing import APIRoute
from pydantic import BaseModel, ConfigDict, Field

from agents.core import browser_attached, browser_dialogs, browser_preview, browser_recording
from agents.core.routers._deps import owner_web_principal, user_guard
from agents.core.routers.integrations_setup import same_origin_write
from agents.core.security.browser_session import same_origin

from agents.core.web_helpers import nocache_json


class _BrowserValidationRoute(APIRoute):
    """Keep rejected browser inputs out of FastAPI's verbose 422 body."""

    def get_route_handler(self):
        route_handler = super().get_route_handler()

        async def bounded_route_handler(request: Request):
            try:
                return await route_handler(request)
            except RequestValidationError:
                return nocache_json(
                    {"detail": "invalid_browser_request"},
                    status_code=422,
                )

        return bounded_route_handler


router = APIRouter(tags=["browser"], route_class=_BrowserValidationRoute)

_OBSERVATION_BYTES = 16_000


def _safe_origin(value) -> bool:
    if type(value) is not str or len(value) > 253:
        return False
    try:
        parsed = urlsplit(value)
        return (parsed.scheme in {'http', 'https'} and bool(parsed.hostname)
                and parsed.username is None and parsed.password is None
                and (parsed.port is None or 1 <= parsed.port <= 65_535)
                and not parsed.path and not parsed.query and not parsed.fragment
                and not any(ord(char) <= 32 or ord(char) == 127 for char in value))
    except ValueError:
        return False


def _safe_image_url(value) -> bool:
    if type(value) is not str or len(value) > 512:
        return False
    if not value:
        return True
    try:
        parsed = urlsplit(value)
        return (parsed.scheme in {'http', 'https'} and bool(parsed.hostname)
                and parsed.username is None and parsed.password is None
                and (parsed.port is None or 1 <= parsed.port <= 65_535)
                and not parsed.fragment
                and not any(ord(char) <= 32 or ord(char) == 127 for char in value))
    except ValueError:
        return False


def _project_browser_observations(trace) -> tuple[list[dict], bool]:
    """Only expected typed browser observations reach the owner HUD."""
    if type(trace) is not list:
        return [], False
    output: list[dict] = []
    truncated = False
    for step in trace[:20]:
        if type(step) is not dict or step.get('status') != 'done':
            continue
        action, raw = step.get('action'), step.get('result')
        if type(raw) is not dict or action not in {'console', 'get_images', 'read_js', 'execute_js', 'vision'}:
            continue
        if action == 'console' and raw.get('observation') == 'console':
            records = []
            for item in raw.get('records', [])[:32] if type(raw.get('records')) is list else []:
                if (type(item) is dict and item.get('level') in {
                        'log', 'info', 'warning', 'error', 'debug', 'other'}
                        and type(item.get('text')) is str and len(item['text']) <= 512
                        and (item.get('source_origin') == ''
                             or _safe_origin(item.get('source_origin')))
                        and type(item.get('document_epoch')) is int
                        and item['document_epoch'] >= 0):
                    records.append({key: item[key] for key in
                                    ('level', 'text', 'source_origin', 'document_epoch')})
            projected = {'action': 'console', 'records': records}
        elif action == 'get_images' and raw.get('observation') == 'images':
            images = []
            for item in raw.get('images', [])[:24] if type(raw.get('images')) is list else []:
                if (type(item) is dict and _safe_image_url(item.get('source_url'))
                        and type(item.get('alt')) is str and len(item['alt']) <= 128
                        and type(item.get('width')) is int and 0 <= item['width'] <= 100_000
                        and type(item.get('height')) is int and 0 <= item['height'] <= 100_000
                        and type(item.get('fetchable')) is bool
                        and (not item['fetchable'] or bool(item['source_url']))
                        and _safe_origin(item.get('frame_origin'))
                        and type(item.get('document_epoch')) is int
                        and item['document_epoch'] >= 0):
                    row = {key: item[key] for key in ('source_url', 'alt', 'width', 'height',
                                                       'fetchable', 'frame_origin', 'document_epoch')}
                    ref = item.get('ref')
                    if type(ref) is str and re.fullmatch(r'@e[1-9][0-9]{0,5}', ref):
                        row['ref'] = ref
                    images.append(row)
            projected = {'action': 'get_images', 'images': images}
        elif action in {'read_js', 'execute_js', 'vision'} and type(raw.get('text')) is str:
            projected = {'action': action, 'text': raw['text'][:4_000]}
        else:
            continue
        dropped = raw.get('dropped')
        if type(dropped) is int and 0 <= dropped <= 1_000_000:
            projected['dropped'] = dropped
        if type(raw.get('truncated')) is bool:
            projected['truncated'] = raw['truncated']
        if len(json.dumps([*output, projected], ensure_ascii=False).encode()) > _OBSERVATION_BYTES:
            truncated = True
            break
        output.append(projected)
    return output, truncated


def _project_dialog(raw) -> dict | None:
    """The words of an open dialog, for the owner who is about to answer it. They are the page's own."""
    if (type(raw) is not dict or raw.get('kind') not in browser_dialogs.KINDS or type(raw.get('message')) is not str
            or len(raw['message']) > browser_dialogs.MAX_MESSAGE):
        return None
    offered = raw.get('offered_text')
    return {'kind': raw['kind'], 'message': raw['message'],
            'offered_text': offered[:200] if type(offered) is str else '',
            'message_truncated': raw.get('message_truncated') is True}


@router.get('/api/browser/status', dependencies=[Depends(user_guard)])
async def browser_status():
    """Read-only server execution readiness; the preview allowlist is unrelated."""
    from agents.core.app_state import get_orch
    from agents.core.operator_router import _browser_available

    return nocache_json({'available': _browser_available(get_orch())})


def _session_runtime():
    from agents.core.app_state import get_orch

    server = getattr(get_orch(), 'tool_rpc', None)
    spec = getattr(server, '_tools', {}).get('browser_run') if server is not None else None
    runtime = getattr(spec.get('handler'), '__self__', None) if isinstance(spec, dict) else None
    return runtime if callable(getattr(runtime, 'close_owner_session', None)) else None


def _open_dialog(session) -> dict | None:
    found = getattr(getattr(session.driver, 'dialogs', None), 'open', None)
    return found.view() if isinstance(found, browser_dialogs.OpenDialog) else None


def _session_state(session) -> dict:
    """What an owner needs to act on an open page: its elements, and what stands in the way."""
    return {'generation': session.generation,
            'refs': [{'ref': key, 'role': value.role[:64], 'name': value.name[:128]}
                     for key, value in list(session.refs.items())[:100]],
            'active': session.active_task is not None, 'paused': session.paused,
            'dialog': _project_dialog(_open_dialog(session)),
            'expires_in': int(session.remaining_seconds())}


@router.get('/api/browser/sessions', dependencies=[Depends(owner_web_principal)])
async def browser_sessions():
    """Authenticated owner projection; no profile paths or page text authority."""
    runtime = _session_runtime()
    if runtime is None:
        return nocache_json({'available': False, 'sessions': []})
    rows = []
    for session in list(runtime.sessions.values())[:4]:
        page = getattr(session.driver, '_page', None)
        url = str(getattr(page, 'url', ''))
        parsed = urlsplit(url)
        origin = f'{parsed.scheme}://{parsed.netloc}' if parsed.scheme in {'http', 'https'} else ''
        rows.append({'id': session.id, 'origin': origin[:253], **_session_state(session)})
    return nocache_json({'available': runtime.ready(), 'sessions': rows,
                         'cleanup_uncertain': bool(runtime._uncertain_drivers
                                                   or runtime._journal_uncertain)})


PAGE_ID = re.compile(r'[0-9a-f]{32}|run-[0-9]{1,18}')


def _page_preview(page_id: str) -> browser_preview.PagePreview | None:
    runtime = _session_runtime()
    return runtime.previews.pages.get(page_id) if runtime is not None and PAGE_ID.fullmatch(page_id) else None


@router.get('/api/browser/preview', dependencies=[Depends(owner_web_principal)])
async def browser_preview_pages():
    """The pages of the hub's own browser as their last approved step left them. Only what the hub holds in memory:
    asking reaches no browser and does not keep a page open."""
    runtime = _session_runtime()
    if runtime is None:
        return nocache_json({'available': False, 'reason': 'browser_unavailable', 'sites': [],
                             'hub_run': browser_preview.HUB_RUN, 'pages': []})
    reason = await asyncio.to_thread(runtime.unavailable_reason)
    try:
        sites = list(runtime.sites())
    except ValueError:
        sites = []
    rows = [{'id': page.id, 'kind': page.kind, 'agent': page.agent[:64], 'title': page.title, 'address': page.address,
             'address_cut': page.address_cut, 'picture': bool(page.picture), 'number': page.number,
             'taken_at': page.taken_at, 'seen_generation': page.generation, 'text_chars': len(page.text),
             'ended': page.ended,
             **({**_session_state(session), 'hosts': sorted(session.pins.pinned_hosts())[:20]}
                if (session := runtime.sessions.get(page.id)) is not None else {})}
            for page in reversed(list(runtime.previews.pages.values()))]
    return nocache_json({'available': not reason, 'reason': reason, 'sites': sites,
                         'hub_run': browser_preview.HUB_RUN, 'pages': rows})


@router.get('/api/browser/preview/{page_id}/picture', dependencies=[Depends(owner_web_principal)])
async def browser_preview_picture(page_id: str):
    page = _page_preview(page_id)
    if page is None or not page.picture:
        return nocache_json({'reason': 'browser_page_not_kept'}, status_code=404)
    return Response(page.picture, media_type='image/jpeg', headers={
        'X-Content-Type-Options': 'nosniff', 'Cache-Control': 'no-store', 'X-Preview-Number': str(page.number)})


@router.get('/api/browser/preview/{page_id}/text', dependencies=[Depends(owner_web_principal)])
async def browser_preview_text(page_id: str, offset: int = Query(0, ge=0, le=browser_preview.MAX_TEXT),
                               limit: int = Query(8_000, ge=1, le=20_000)):
    """The words of the page at its last picture, a part at a time. They are the page's own, so untrusted."""
    page = _page_preview(page_id)
    if page is None:
        return nocache_json({'reason': 'browser_page_not_kept'}, status_code=404)
    part = page.text[offset:offset + limit]
    end = offset + len(part)
    return nocache_json({'text': part, 'offset': offset, 'next_offset': end if end < len(page.text) else None,
                         'chars': len(page.text), 'truncated': page.text_cut, 'number': page.number, 'untrusted': True})


@router.delete('/api/browser/preview/{page_id}',
               dependencies=[Depends(owner_web_principal), Depends(same_origin_write)])
async def browser_preview_forget(page_id: str, request: Request):
    """Forget the last picture and words of a page that is closed. An open one is closed first."""
    if not same_origin(request):
        return nocache_json({'reason': 'same_origin_required'}, status_code=403)
    page = _page_preview(page_id)
    if page is None:
        return nocache_json({'reason': 'browser_page_not_kept'}, status_code=404)
    if not page.ended:
        return nocache_json({'reason': 'browser_page_open'}, status_code=409)
    _session_runtime().previews.forget(page_id)
    return nocache_json({'forgotten': True})


@router.get('/api/browser/tasks/{task_id}', dependencies=[Depends(owner_web_principal)])
async def browser_task_status(task_id: int):
    """Show the owner's browser outcome without exposing page text or raw task data."""
    from agents.core.browser_runtime import OWN_STEP_DETAILS

    runtime = _session_runtime()
    if runtime is None or runtime.queue is None or task_id < 1:
        return nocache_json({'found': False}, status_code=404)
    task = await asyncio.to_thread(runtime.queue.get, task_id)
    if task is None or task.kind != 'toolrpc.browser_run':
        return nocache_json({'found': False}, status_code=404)
    outcome = task.result.get('result') if type(task.result) is dict else None
    result = {'found': True, 'status': task.status if task.status in {
        'proposed', 'approved', 'running', 'blocked', 'done', 'failed',
        'rejected', 'deferred', 'quarantined', 'expired'} else 'unknown'}
    if type(outcome) is dict and type(outcome.get('ok')) is bool:
        result['ok'] = outcome['ok']
        if type(outcome.get('trace')) is list:
            result['steps'] = min(len(outcome['trace']), 20)
            observations, truncated = _project_browser_observations(outcome['trace'])
            if observations or truncated:
                result['observations'] = observations
                result['observations_truncated'] = truncated
        dialog = _project_dialog(outcome.get('dialog'))
        if dialog is not None:
            result['dialog'] = dialog
        reason = outcome.get('reason')
        if type(reason) is str and re.fullmatch('[a-z_]{1,64}', reason):
            result['reason'] = reason
            detail = outcome.get('detail')
            if reason in {**browser_attached.DETAILS, **OWN_STEP_DETAILS} and type(detail) is str:      # the hub's own words
                result['detail'] = detail[:600]
            if reason == 'browser_script_failed' and type(outcome.get('error')) is str:       # the page's words
                result['error'] = outcome['error'][:300]
        recording = _project_recording(outcome.get('recording'))
        if recording is not None:
            result['recording'] = recording
    return nocache_json(result)


def _project_recording(raw) -> dict | None:
    """The run's video: its name for the routes below, or why there is none."""
    if type(raw) is not dict:
        return None
    file, reason = raw.get('file'), raw.get('reason')
    if type(file) is str and type(raw.get('bytes')) is int:
        return {'file': file.rsplit('/', 1)[-1][:64], 'bytes': raw['bytes'],
                'stopped_early': raw.get('stopped_early') is True}
    if type(reason) is str and re.fullmatch('[a-z_]{1,64}', reason):
        return {'reason': reason}
    return None


@router.get('/api/browser/recordings', dependencies=[Depends(owner_web_principal)])
async def browser_recordings():
    """The videos kept in the data folder, and whether the next run can be recorded."""
    rows = await asyncio.to_thread(browser_recording.recordings)
    reason = await asyncio.to_thread(browser_recording.unavailable_reason)
    return nocache_json({'available': not reason, 'reason': reason,
                         'detail': browser_recording.DETAILS.get(reason, ''),
                         'privacy_note': browser_recording.PRIVACY_NOTE,
                         'recordings': rows})


@router.get('/api/browser/recordings/{name}', dependencies=[Depends(owner_web_principal)])
async def browser_recording_open(name: str):
    path = await asyncio.to_thread(browser_recording.find, name)
    if path is None:
        return nocache_json({'reason': 'browser_recording_not_found'}, status_code=404)
    return FileResponse(path, media_type='video/webm', headers={
        'Content-Disposition': f'inline; filename="{path.name}"',
        'X-Content-Type-Options': 'nosniff', 'Cache-Control': 'no-store'})


@router.delete('/api/browser/recordings/{name}',
               dependencies=[Depends(owner_web_principal), Depends(same_origin_write)])
async def browser_recording_delete(name: str, request: Request):
    if not same_origin(request):
        return nocache_json({'reason': 'same_origin_required'}, status_code=403)
    try:
        deleted = await asyncio.to_thread(browser_recording.delete, name)
    except OSError:
        return nocache_json({'reason': 'browser_recording_in_use'}, status_code=409)
    if not deleted:
        return nocache_json({'reason': 'browser_recording_not_found'}, status_code=404)
    return nocache_json({'deleted': True})


@router.post('/api/browser/sessions/{session_id}/close', dependencies=[Depends(owner_web_principal)])
async def browser_session_close(session_id: str):
    """An authenticated owner may always stop a fresh-profile browser."""
    runtime = _session_runtime()
    if runtime is None or re.fullmatch('[0-9a-f]{32}', session_id) is None:
        return nocache_json({'closed': False, 'reason': 'browser_session_unavailable'}, status_code=404)
    closed = await runtime.close_owner_session(session_id)
    runtime.previews.forget(session_id)         # the owner closes a page to be rid of it
    return nocache_json({'closed': closed, 'reason': '' if closed else 'browser_session_unavailable'},
                        status_code=200 if closed else 409)


class _StrictBrowserBody(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class BrowserHandoffBody(_StrictBrowserBody):
    paused: bool
    expected_generation: int = Field(ge=0)


@router.post('/api/browser/sessions/{session_id}/handoff',
             dependencies=[Depends(owner_web_principal), Depends(same_origin_write)])
async def browser_session_handoff(session_id: str, body: BrowserHandoffBody, request: Request):
    from agents.core.browser_runtime import BrowserPlanRefused

    if not same_origin(request):
        return nocache_json({'reason': 'same_origin_required'}, status_code=403)
    runtime = _session_runtime()
    if runtime is None or re.fullmatch('[0-9a-f]{32}', session_id) is None:
        return nocache_json({'reason': 'browser_session_unavailable'}, status_code=404)
    try:
        result = runtime.owner_handoff(session_id, paused=body.paused, expected_generation=body.expected_generation)
    except BrowserPlanRefused as exc:
        return nocache_json({'reason': str(exc)}, status_code=409)
    return nocache_json(result)


class BrowserAskBody(_StrictBrowserBody):
    steps: list[dict] = Field(min_length=1, max_length=20)
    expected_generation: int = Field(ge=0)


@router.post('/api/browser/sessions/{session_id}/steps',
             dependencies=[Depends(owner_web_principal), Depends(same_origin_write)])
async def browser_session_ask(session_id: str, body: BrowserAskBody, request: Request):
    """Ask for steps on a page the owner looks at, whichever agent opened it. This only raises the card of the
    ``browser_run`` tool: nothing is done before it is accepted. A page that changed since is refused."""
    from agents.core.app_state import get_orch

    if not same_origin(request):
        return nocache_json({'reason': 'same_origin_required'}, status_code=403)
    runtime = _session_runtime()
    session = runtime.sessions.get(session_id) if runtime is not None else None
    if session is None or not session.current():
        return nocache_json({'reason': 'browser_session_unavailable'}, status_code=404)
    if session.generation != body.expected_generation:
        return nocache_json({'reason': 'browser_session_changed'}, status_code=409)
    asked = await get_orch().tool_rpc.handle({'tool': 'browser_run', 'args': {
        'mode': 'act', 'session_id': session_id, 'steps': body.steps}}, actor=session.agent)
    if asked.get('reason') == 'approval_required' and type(asked.get('task_id')) is int:
        return nocache_json({'task_id': asked['task_id']}, status_code=202)
    return nocache_json({'reason': _bounded_reason(asked.get('reason')) or 'browser_unavailable',
                         'detail': str(asked.get('detail') or '')[:600]}, status_code=409)


BrowserUrl = Annotated[str, Field(max_length=2000, strict=True)]
BrowserDomain = Annotated[str, Field(max_length=253, strict=True)]
BrowserSelector = Annotated[str, Field(max_length=512, strict=True)]
BrowserTypeText = Annotated[str, Field(max_length=4000, strict=True)]


class BrowserNavigateStep(_StrictBrowserBody):
    action: Literal["navigate"]
    url: BrowserUrl


class BrowserExtractStep(_StrictBrowserBody):
    action: Literal["extract"]
    selector: BrowserSelector


class BrowserClickStep(_StrictBrowserBody):
    action: Literal["click"]
    selector: BrowserSelector


class BrowserTypeStep(_StrictBrowserBody):
    action: Literal["type"]
    selector: BrowserSelector
    text: BrowserTypeText


class BrowserSubmitStep(_StrictBrowserBody):
    action: Literal["submit"]
    selector: BrowserSelector


BrowserPlanStep = Annotated[
    BrowserNavigateStep
    | BrowserExtractStep
    | BrowserClickStep
    | BrowserTypeStep
    | BrowserSubmitStep,
    Field(discriminator="action"),
]


class BrowserCheckBody(_StrictBrowserBody):
    url: BrowserUrl
    allowlist: list[BrowserDomain] = Field(default_factory=list, max_length=100)


class BrowserPreviewBody(_StrictBrowserBody):
    plan: list[BrowserPlanStep] = Field(default_factory=list, max_length=200)
    allowlist: list[BrowserDomain] = Field(default_factory=list, max_length=100)


def _bounded_reason(value) -> str:
    return str(value or "")[:240]


def _project_preview(raw) -> dict[str, list[dict]]:
    raw_steps = raw.get("steps", []) if isinstance(raw, Mapping) else []
    if not isinstance(raw_steps, list):
        raw_steps = []
    projected = []
    for fallback_index, raw_step in enumerate(raw_steps[:200]):
        if not isinstance(raw_step, Mapping):
            continue
        projected.append(
            {
                "index": fallback_index,
                "action": str(raw_step.get("action") or "")[:64],
                "kind": str(raw_step.get("kind") or "")[:32],
                "decision": str(raw_step.get("decision") or "")[:32],
                "reason": _bounded_reason(raw_step.get("reason")),
            }
        )
    return {"steps": projected}


@router.post("/api/browser/check", dependencies=[Depends(user_guard)])
async def browser_check(body: BrowserCheckBody):
    """H15.1 — would this URL pass the egress allowlist + SSRF filter?"""
    from agents.core.browser_agent import BrowserPolicy

    def _check() -> tuple[bool, str]:
        return BrowserPolicy(body.allowlist).domain_allowed(body.url)

    # check_ssrf resolves DNS synchronously (socket.getaddrinfo); inline it froze
    # the event loop for a full DNS round-trip per request. Pay it in a worker
    # thread (asyncio.to_thread), same as the other bounded request paths.
    ok, reason = await asyncio.to_thread(_check)
    return nocache_json({"allowed": ok, "reason": _bounded_reason(reason)})


@router.post("/api/browser/plan/preview", dependencies=[Depends(user_guard)])
async def browser_plan_preview(body: BrowserPreviewBody):
    """H15.1 — governance dry-run: per-step run/approve/block (no execution)."""
    from agents.core.browser_agent import GovernedBrowser, BrowserPolicy

    gb = GovernedBrowser(policy=BrowserPolicy(body.allowlist))
    plan = [step.model_dump(mode="python") for step in body.plan]

    def _preview():
        return gb.preview(plan)

    # Each navigate step runs the same blocking SSRF DNS lookup; with up to 200
    # steps that is up to 200 frozen DNS round-trips on the loop. Offload whole.
    return nocache_json(_project_preview(await asyncio.to_thread(_preview)))
