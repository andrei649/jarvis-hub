"""H308, H541 — the owner sees the page the agent opened, reads it and asks for the next step on it.

The page is played (``tests/support/browser_page.py``); the tool, queue, worker, kernel and routes are the product's.
The same with a real Chrome: ``test_h308_page_preview_chromium.py``.
"""
from __future__ import annotations

import asyncio
import json

import pytest

from agents.core import browser_preview
from tests.support.attached_browser import OWNER_HEADERS, USER
from tests.support.browser_page import ORIGIN, own_browser

pytestmark = pytest.mark.asyncio

PREVIEW = '/api/browser/preview'
OPEN = {'action': 'navigate', 'url': ORIGIN + '/bills?key=private-word'}
LOOK = {'action': 'snapshot'}


@pytest.fixture
async def hub(tmp_path, monkeypatch):
    async with own_browser(tmp_path, monkeypatch) as made:
        made.page.screenshot_bytes = b'\xff\xd8 first'

        def pay():
            made.page.text, made.page.screenshot_bytes = 'Paid. Thank you.', b'\xff\xd8 second'

        made.page.text = 'Water: 90'
        made.page.has('button', 'Pay', pay)
        made.page.has('input', 'Note')
        yield made


async def pages(hub) -> list[dict]:
    return (await hub.owner('GET', PREVIEW))['pages']


async def picture(hub, page_id: str):
    return await hub.http.get(f'{PREVIEW}/{page_id}/picture', headers=OWNER_HEADERS)


async def ask(hub, page: dict, *steps, generation: int | None = None):
    return await hub.http.post(f"/api/browser/sessions/{page['id']}/steps", headers=OWNER_HEADERS, json={
        'steps': list(steps), 'expected_generation': page['generation'] if generation is None else generation})


async def test_the_owner_sees_reads_and_drives_the_page_the_agent_opened(hub):
    assert await pages(hub) == []
    asked = await hub.ask([OPEN, LOOK], mode='start')
    assert await pages(hub) == []                           # nothing is opened by asking
    started = await (await hub.accept(asked['task_id']))
    [page] = await pages(hub)
    assert (page['id'], page['kind'], page['ended']) == (started['session_id'], 'session', '')
    assert (page['title'], page['address'], page['address_cut']) == ('Example title', ORIGIN + '/bills', True)
    assert page['generation'] == page['seen_generation'] and page['picture'] is True
    assert [(ref['role'], ref['name']) for ref in page['refs']] == [('button', 'Pay'), ('input', 'Note')]
    shown = await picture(hub, page['id'])
    assert (shown.status_code, shown.content, shown.headers['content-type']) == (200, b'\xff\xd8 first', 'image/jpeg')
    assert shown.headers['cache-control'] == 'no-store'
    read = await hub.owner('GET', f"{PREVIEW}/{page['id']}/text")
    assert (read['text'], read['next_offset'], read['untrusted']) == ('Water: 90', None, True)

    answer = await ask(hub, page, {'action': 'click', 'ref': page['refs'][0]['ref']}, LOOK)
    assert answer.status_code == 202, answer.text
    card = hub.queue.get(answer.json()['task_id'])
    assert card.status == 'blocked' and card.payload['args']['steps'][0]['action'] == 'click'
    assert ('click', 'Pay') not in hub.page.calls           # the click waits for the yes
    result = await (await hub.accept(card.id))
    assert result['ok'] is True and hub.page.calls.count(('click', 'Pay')) == 1, result
    [after] = await pages(hub)
    assert after['number'] > page['number'] and (await picture(hub, page['id'])).content == b'\xff\xd8 second'
    assert (await hub.owner('GET', f"{PREVIEW}/{page['id']}/text"))['text'] == 'Paid. Thank you.'


async def test_looking_reaches_no_browser_and_does_not_keep_the_page_open(hub):
    started = await hub.run([OPEN, LOOK], mode='start')
    session = hub.runtime.sessions[started['session_id']]
    used, calls = session.last_used, len(hub.page.calls)
    for _ in range(3):
        [page] = await pages(hub)
        await picture(hub, page['id'])
        await hub.owner('GET', f"{PREVIEW}/{page['id']}/text")
    assert (session.last_used, len(hub.page.calls)) == (used, calls)
    # A plan that runs now is neither waited for nor disturbed.
    async with session.lock:
        assert (await picture(hub, page['id'])).status_code == 200


async def test_what_was_seen_is_in_memory_only_and_reaches_no_model(hub):
    hub.page.text, hub.page.screenshot_bytes = 'only-the-owner-reads-this', b'\xff\xd8 only-the-owner-sees-this'
    started = await hub.run([OPEN, LOOK], mode='start')
    [page] = await pages(hub)
    assert (await picture(hub, page['id'])).content == hub.page.screenshot_bytes
    assert 'only-the-owner' not in json.dumps(started, default=str)         # what the agent is told
    kept = [path for path in hub.data.parent.rglob('*') if path.is_file() and b'only-the-owner' in path.read_bytes()]
    assert kept == []


async def test_each_step_of_a_plan_is_seen_while_the_plan_still_runs(hub):
    hub.page.on_click['#go'] = None
    waiting, go_on = asyncio.Event(), asyncio.Event()

    async def wait(_ms):
        waiting.set()
        await go_on.wait()

    hub.page.wait_for_timeout = wait
    asked = await hub.ask([OPEN, {'action': 'wait', 'timeout_ms': 10}, {'action': 'extract', 'selector': 'body'}])
    running = await hub.accept(asked['task_id'])
    await asyncio.wait_for(waiting.wait(), 5)
    [page] = await pages(hub)
    assert (page['id'], page['kind'], page['ended']) == (f"run-{asked['task_id']}", 'run', '')
    assert (await picture(hub, page['id'])).content == b'\xff\xd8 first'
    go_on.set()
    assert (await running)['ok'] is True
    [page] = await pages(hub)
    assert page['ended'] == 'finished' and 'refs' not in page       # its browser is gone, its last picture is not
    assert (await picture(hub, page['id'])).status_code == 200


async def test_only_the_owner_sees_a_page(hub):
    started = await hub.run([OPEN, LOOK], mode='start')
    sid = started['session_id']
    for headers in ({}, {'X-User-Token': USER}):
        for path in (PREVIEW, f'{PREVIEW}/{sid}/picture', f'{PREVIEW}/{sid}/text'):
            assert (await hub.http.get(path, headers=headers)).status_code in {401, 403}, path
        refused = await hub.http.post(f'/api/browser/sessions/{sid}/steps', headers=headers,
                                      json={'steps': [LOOK], 'expected_generation': 0})
        assert refused.status_code in {401, 403}
        assert (await hub.http.delete(f'{PREVIEW}/{sid}', headers=headers)).status_code in {401, 403}
    foreign = {**OWNER_HEADERS, 'Origin': 'https://elsewhere.example', 'Sec-Fetch-Site': 'cross-site'}
    assert (await hub.http.post(f'/api/browser/sessions/{sid}/steps', headers=foreign,
                                json={'steps': [LOOK], 'expected_generation': 0})).status_code == 403


async def test_a_step_for_a_page_that_changed_since_is_not_asked_for(hub):
    await hub.run([OPEN, LOOK], mode='start')
    [page] = await pages(hub)
    before = len(hub.queue.list(limit=50))
    old = await ask(hub, page, {'action': 'click', 'ref': page['refs'][0]['ref']}, generation=page['generation'] + 1)
    assert (old.status_code, old.json()['reason']) == (409, 'browser_session_changed')
    wrong = await ask(hub, page, {'action': 'click', 'selector': '#anything'})
    assert (wrong.status_code, wrong.json()['reason']) == (409, 'invalid_browser_step')
    await hub.owner('POST', f"/api/browser/sessions/{page['id']}/handoff",
                    {'paused': True, 'expected_generation': page['generation']})
    [held] = await pages(hub)
    assert held['paused'] is True
    assert (await ask(hub, held, LOOK)).json()['reason'] == 'browser_session_paused'
    assert len(hub.queue.list(limit=50)) == before


async def test_a_site_that_is_not_listed_is_refused_before_a_card_and_says_which_are(hub):
    for more in ({}, {'mode': 'start'}):
        refused = await hub.ask([{'action': 'navigate', 'url': 'http://elsewhere.example/'}], **more)
        assert refused['reason'] == 'browser_site_not_listed' and 'task_id' not in refused, refused
        assert 'fixture.browser.test' in refused['detail'] and 'NERVA_BROWSER_ALLOWED_DOMAINS' in refused['detail']
    started = await hub.run([OPEN, LOOK], mode='start')
    refused = await hub.ask([{'action': 'navigate', 'url': 'http://fixture.browser.test.elsewhere.example/'}],
                            mode='act', session_id=started['session_id'])
    assert refused['reason'] == 'browser_site_not_listed'
    # A listed one, but not the one this page was started on: the run would end the page, so it is said before.
    other = await hub.ask([{'action': 'navigate', 'url': ORIGIN.replace('fixture.browser', 'frame.other') + '/'}],
                          mode='act', session_id=started['session_id'])
    assert other['reason'] == 'browser_session_other_site' and other['detail']
    assert (await pages(hub))[0]['hosts'] == ['fixture.browser.test']
    assert (await hub.owner('GET', PREVIEW))['sites'] == ['fixture.browser.test', 'frame.other.test']


async def test_the_pane_is_told_why_no_page_can_be_opened(hub, monkeypatch):
    from agents.core import browser_runtime

    monkeypatch.setattr(browser_runtime, 'local_browser_ready', lambda **_kwargs: False)
    monkeypatch.setenv('JARVIS_PLAYWRIGHT_HOST', '0')
    found = await hub.owner('GET', PREVIEW)
    assert (found['available'], found['reason']) == (False, 'browser_switched_off')
    monkeypatch.setenv('JARVIS_PLAYWRIGHT_HOST', '1')
    hub.runtime.fixture_origin = None
    monkeypatch.setenv('JARVIS_BROWSER_ALLOWED_DOMAINS', '')
    found = await hub.owner('GET', PREVIEW)
    assert (found['reason'], found['sites']) == ('browser_allowlist_unavailable', [])


async def test_a_page_the_owner_closes_is_forgotten_and_one_that_ended_goes_after_its_time(hub, monkeypatch):
    monkeypatch.setattr(browser_preview, 'KEEP_SECONDS', 0.05)
    started = await hub.run([OPEN, LOOK], mode='start')
    sid = started['session_id']
    assert (await hub.http.delete(f'{PREVIEW}/{sid}', headers=OWNER_HEADERS)).json()['reason'] == 'browser_page_open'
    assert (await hub.owner('POST', f'/api/browser/sessions/{sid}/close', {}))['closed'] is True
    assert await pages(hub) == [] and (await picture(hub, sid)).status_code == 404
    run = await hub.ask([OPEN])
    await (await hub.accept(run['task_id']))
    assert hub.runtime.previews.pages[f"run-{run['task_id']}"].ended == 'finished'
    await hub.until(lambda: not hub.runtime.previews.pages, 2)

    monkeypatch.setattr(browser_preview, 'KEEP_SECONDS', 60)
    run = await hub.ask([OPEN])
    await (await hub.accept(run['task_id']))
    assert (await hub.owner('DELETE', f"{PREVIEW}/run-{run['task_id']}"))['forgotten'] is True
    assert await pages(hub) == []


async def test_a_page_that_ran_out_of_time_says_so(hub):
    started = await hub.run([OPEN, LOOK], mode='start')
    hub.runtime.sessions[started['session_id']].last_used -= 10_000
    async def ended():
        return [page for page in await pages(hub) if page['ended']]
    [page] = await hub.until(ended, 5)
    assert page['ended'] == 'time_is_up' and 'refs' not in page


async def test_a_page_that_cannot_be_pictured_stops_no_plan(hub, monkeypatch):
    async def broken(**_kwargs):
        raise RuntimeError('no picture')

    hub.page.screenshot = broken
    result = await hub.run([OPEN, {'action': 'extract', 'selector': 'body'}])
    assert result['ok'] is True and await pages(hub) == []

    async def slow(**_kwargs):
        await asyncio.sleep(30)

    monkeypatch.setattr(browser_preview, 'LOOK_SECONDS', 0.05)
    hub.page.screenshot = slow
    assert (await hub.run([OPEN]))['ok'] is True and await pages(hub) == []


async def test_a_page_cannot_hide_its_picture_by_breaking_its_words(hub):
    async def broken(*_args):
        raise RuntimeError('the page redefined document.body')

    hub.page.evaluate = broken
    await hub.run([OPEN, LOOK], mode='start')
    [page] = await pages(hub)
    assert (page['picture'], page['text_chars'], page['title']) == (True, 0, 'Example title')


async def test_a_dialog_is_shown_with_the_last_picture_of_its_page(hub):
    hub.page.on_click['#delete'] = ('confirm', 'Delete 3 files?')
    await hub.run([OPEN, {'action': 'click', 'selector': '#delete'}], mode='start')
    [page] = await pages(hub)
    assert page['dialog']['message'] == 'Delete 3 files?' and page['picture'] is True
    answer = await ask(hub, page, {'action': 'dialog', 'kind': 'confirm', 'message': 'Delete 3 files?',
                                   'answer': 'dismiss'}, LOOK)
    assert answer.status_code == 202, answer.text
    assert (await (await hub.accept(answer.json()['task_id'])))['ok'] is True
    [page] = await pages(hub)
    assert page['dialog'] is None and hub.page.dialogs[0].answered == ('dismiss',)


async def test_a_page_that_asks_something_while_it_loads_is_there_to_be_answered_and_closed(hub):
    async def goto(url, **_kwargs):
        hub.page.url = url
        await hub.page.asks('confirm', 'Accept?').closed.wait()

    hub.page.goto = goto
    started = await hub.run([OPEN, LOOK], mode='start')
    [page] = await pages(hub)                               # no picture of it can be taken yet
    assert (page['id'], page['picture'], page['ended']) == (started['session_id'], False, '')
    assert (page['address'], page['address_cut'], page['dialog']['message']) == (ORIGIN + '/bills', True, 'Accept?')
    assert (await hub.owner('GET', f"{PREVIEW}/{page['id']}/text"))['text'] == ''
    answer = await ask(hub, page, {'action': 'dialog', 'kind': 'confirm', 'message': 'Accept?', 'answer': 'accept'}, LOOK)
    assert (await (await hub.accept(answer.json()['task_id'])))['ok'] is True
    [after] = await pages(hub)
    assert after['picture'] is True and after['dialog'] is None and after['number'] > page['number']
    assert (await hub.owner('POST', f"/api/browser/sessions/{page['id']}/close", {}))['closed'] is True
    assert await pages(hub) == []


async def test_a_page_that_stays_open_is_there_also_without_a_picture(hub):
    async def broken(**_kwargs):
        raise RuntimeError('no picture')

    hub.page.screenshot = broken
    started = await hub.run([OPEN, LOOK], mode='start')
    [page] = await pages(hub)
    assert (page['id'], page['picture'], len(page['refs'])) == (started['session_id'], False, 2)


async def test_a_long_page_is_read_in_parts_and_a_cut_is_said(hub):
    hub.page.text = 'a' * 15_000 + 'ș' + 'z' * browser_preview.MAX_TEXT
    await hub.run([OPEN, LOOK], mode='start')
    [page] = await pages(hub)
    read, offset = '', 0
    while offset is not None:
        part = await hub.owner('GET', f"{PREVIEW}/{page['id']}/text?offset={offset}&limit=20000")
        assert part['offset'] == offset and part['truncated'] is True
        read, offset = read + part['text'], part['next_offset']
    assert read == hub.page.text[:browser_preview.MAX_TEXT]
    assert (await hub.http.get(f"{PREVIEW}/{page['id']}/text?limit=999999", headers=OWNER_HEADERS)).status_code == 422
