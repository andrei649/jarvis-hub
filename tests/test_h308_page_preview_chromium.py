"""H308, H541, H216 — the preview of a page with a real Chrome: the picture is of the page as the last approved step
left it, looking asks the site for nothing, and a page that a restart closed can be opened again.

Skipped without Playwright and Chrome; ``h246-chromium-native.yml`` has both and fails when a case is skipped.
"""
from __future__ import annotations

import io

import pytest

from agents.core import browser_preview
from tests import test_h616_browser_chromium as chromium
from tests.support.attached_browser import (
    NEEDS_CHROMIUM,
    OWNER_HEADERS,
    browser_hub,
    chromium_ready,
)

pytestmark = [pytest.mark.asyncio, pytest.mark.skipif(not chromium_ready(), reason=NEEDS_CHROMIUM)]

PREVIEW = '/api/browser/preview'
ORDER = """<title>Order</title><style>body{margin:0;background:#e00}</style>
    <input id=name aria-label=Name><input type=password aria-label=Pin value=typed-pin>
    <button id=send onclick="document.body.style.background='#00e'; said.textContent='Sent for ' + document.querySelector('#name').value">Send</button>
    <p id=said>Local fixture</p><p style="display:none">not shown</p>"""


async def colour(hub, page_id: str) -> tuple[int, int, int]:
    from PIL import Image

    shown = await hub.http.get(f'{PREVIEW}/{page_id}/picture', headers=OWNER_HEADERS)
    assert shown.status_code == 200, shown.text
    with Image.open(io.BytesIO(shown.content)) as picture:
        assert picture.format == 'JPEG' and picture.width >= 800
        return picture.convert('RGB').getpixel((picture.width - 5, picture.height - 5))


async def test_the_owner_watches_reads_and_drives_a_real_page(tmp_path, monkeypatch):
    monkeypatch.setitem(chromium.PAGES, '/order', ORDER)
    async with chromium.real_browser(tmp_path, monkeypatch) as hub:
        await hub.start({'action': 'snapshot'}, path='/order')
        [page] = (await hub.owner('GET', PREVIEW))['pages']
        assert (page['title'], page['address']) == ('Order', hub.site.origin + '/order')
        red, _green, blue = await colour(hub, page['id'])
        assert red > 180 and blue < 60
        read = (await hub.owner('GET', f"{PREVIEW}/{page['id']}/text"))['text']
        assert 'Local fixture' in read and 'not shown' not in read and 'typed-pin' not in read

        asked = list(hub.site.asked)
        refs = {ref['name']: ref['ref'] for ref in page['refs']}
        answer = await hub.http.post(f"/api/browser/sessions/{page['id']}/steps", headers=OWNER_HEADERS, json={
            'expected_generation': page['generation'], 'steps': [
                {'action': 'type', 'ref': refs['Name'], 'text': 'Ada'},
                {'action': 'click', 'ref': refs['Send']}, {'action': 'snapshot'}]})
        assert answer.status_code == 202, answer.text
        assert (await colour(hub, page['id']))[0] > 180         # nothing is done before the yes
        result = await (await hub.accept(answer.json()['task_id']))
        assert result['ok'] is True, result
        red, _green, blue = await colour(hub, page['id'])
        assert blue > 180 and red < 60
        assert 'Sent for Ada' in (await hub.owner('GET', f"{PREVIEW}/{page['id']}/text"))['text']
        assert hub.site.asked == asked


async def test_a_page_that_a_restart_closed_is_opened_again_with_one_card(tmp_path, monkeypatch):
    for path in ('/order', '/order?key=private'):
        monkeypatch.setitem(chromium.PAGES, path, ORDER)

    async def open_page(hub, url: str) -> dict:
        asked = await hub.ask([{'action': 'navigate', 'url': url}, {'action': 'snapshot'}], mode='start')
        assert asked['reason'] == 'approval_required', asked
        assert (await (await hub.accept(asked['task_id'])))['ok'] is True
        return (await hub.owner('GET', PREVIEW))['pages'][0]

    async with chromium.disposable_site() as site:
        (tmp_path / 'one').mkdir()
        async with browser_hub(tmp_path / 'one', monkeypatch, site.origin, serve=False) as hub:
            before = await open_page(hub, site.origin + '/order?key=private')
            first = (await hub.owner('GET', PREVIEW))['hub_run']
            await hub.runtime.close_owner_session(before['id'])
        # Another start of the hub has another word of its own; the spec that restarts a real one reads both.
        monkeypatch.setattr(browser_preview, 'HUB_RUN', 'f' * 16)
        (tmp_path / 'two').mkdir()
        async with browser_hub(tmp_path / 'two', monkeypatch, site.origin, serve=False) as hub:
            answer = await hub.owner('GET', PREVIEW)
            assert answer['pages'] == [] and answer['hub_run'] != first
            for ending in ('picture', 'text'):
                gone = await hub.http.get(f"{PREVIEW}/{before['id']}/{ending}", headers=OWNER_HEADERS)
                assert (gone.status_code, gone.json()['reason']) == (404, 'browser_page_not_kept')
            again = await open_page(hub, before['address'])         # what the pane remembers: no query
            assert again['title'] == before['title'] and site.asked[-1] == '/order'
            assert (await colour(hub, again['id']))[0] > 180
            await hub.runtime.close_owner_session(again['id'])
