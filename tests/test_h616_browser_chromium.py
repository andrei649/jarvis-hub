"""H616 — native dialogs, a frame that changes, a look at the page and what follows it, and control that comes back
after a disconnect: with a real Chrome, on a site that lives as long as one test.

Skipped without Playwright and Chrome; ``h246-chromium-native.yml`` has both and fails when a case is skipped.
"""
from __future__ import annotations

import asyncio
import contextlib
import io
from types import SimpleNamespace

import pytest

from tests.support.attached_browser import (
    ACCOUNT,
    NEEDS_CHROMIUM,
    attached_program,
    browser_hub,
    chromium_ready,
    sign_in_site,
)
from tests.support.image_model import image_model, sent_pictures, sent_words

pytestmark = [pytest.mark.asyncio, pytest.mark.skipif(not chromium_ready(), reason=NEEDS_CHROMIUM)]

PAGES = {
    '/': """<title>Folder</title><style>body{margin:0;background:#fff}#box{width:600px;height:400px;background:#e00}</style>
        <button id=delete onclick="this.textContent = confirm('Delete 3 files?') ? 'deleted' : 'kept'">delete</button>
        <button id=later onclick="setTimeout(() => this.textContent = 'P:' + prompt('Name of the folder?', 'New'), 80)">name</button>
        <button id=twice onclick="this.textContent = confirm('one?') + '/' + confirm('two?')">twice</button>
        <button id=say onclick="alert('Saved'); this.textContent = 'said'">say</button><div id=box></div>
        <input id=draft aria-label=Draft><iframe id=part src="/part?one"></iframe>""",
    '/leaving': """<title>Draft</title><button id=write onclick="this.textContent = 'written'">write</button>
        <script>addEventListener('beforeunload', (e) => { e.preventDefault(); e.returnValue = 'x' })</script>""",
    '/part?one': "<button onclick=\"this.textContent = 'one done'\">Part one</button>",
    '/part?two': "<button onclick=\"this.textContent = 'two done'\">Part two</button>",
}


@contextlib.asynccontextmanager
async def disposable_site():
    asked: list[str] = []

    async def respond(reader, writer):
        with contextlib.suppress(OSError, TimeoutError, asyncio.IncompleteReadError, ValueError):
            head = (await asyncio.wait_for(reader.readuntil(b'\r\n\r\n'), 5)).decode('latin1')
            path = head.split()[1]
            asked.append(path)
            raw = ('<!doctype html>' + PAGES.get(path, 'nothing')).encode()
            writer.write(b'HTTP/1.1 200 OK\r\nContent-Type: text/html\r\nConnection: close\r\nContent-Length: '
                         + str(len(raw)).encode() + b'\r\n\r\n' + raw)
            await writer.drain()
        writer.close()

    server = await asyncio.start_server(respond, '127.0.0.1', 0)
    port = server.sockets[0].getsockname()[1]
    try:
        yield SimpleNamespace(origin=f'http://fixture.browser.test:{port}', asked=asked)
    finally:
        server.close()


@contextlib.asynccontextmanager
async def real_browser(tmp_path, monkeypatch):
    async with disposable_site() as site, browser_hub(tmp_path, monkeypatch, site.origin, serve=False) as hub:
        async def run(steps, **more):
            asked = await hub.ask(steps, **more)
            assert asked.get('reason') == 'approval_required', asked
            return await (await hub.accept(asked['task_id']))

        async def start(*steps, path='/'):
            result = await run([{'action': 'navigate', 'url': site.origin + path}, *steps], mode='start')
            assert result.get('session_id'), result

            async def act(*more):
                return await run(list(more), mode='act', session_id=result['session_id'])

            return result, act

        hub.site, hub.run, hub.start = site, run, start
        try:
            yield hub
        finally:
            for sid in list(hub.runtime.sessions):
                await hub.runtime.close_owner_session(sid)
            assert hub.runtime.journal.entries() == []       # no Chrome and no profile of it is left


def click(selector):
    return {'action': 'click', 'selector': selector}


def answer(kind, message, said, **more):
    return {'action': 'dialog', 'kind': kind, 'message': message, 'answer': said, **more}


def read(selector):
    return {'action': 'read_js', 'script': f"document.querySelector('{selector}').textContent"}


async def test_every_native_dialog_is_answered_as_approved_and_the_page_goes_on(tmp_path, monkeypatch):
    async with real_browser(tmp_path, monkeypatch) as hub:
        # One run: each answer right after the click that asks for it, one of them a moment later.
        result = await hub.run([
            {'action': 'navigate', 'url': hub.site.origin + '/'},
            click('#delete'), answer('confirm', 'Delete 3 files?', 'dismiss'), read('#delete'),
            click('#delete'), answer('confirm', 'Delete 3 files?', 'accept'), read('#delete'),
            click('#later'), answer('prompt', 'Name of the folder?', 'accept', text='Bills'), read('#later'),
            click('#twice'), answer('confirm', 'one?', 'accept'), answer('confirm', 'two?', 'dismiss'), read('#twice'),
            click('#say'), read('#say'),
        ])
        assert result['ok'] is True, result
        texts = [row['result']['text'] for row in result['trace'] if row['action'] == 'read_js']
        assert texts == ['kept', 'deleted', 'P:Bills', 'true/false', 'said'], result
        assert result['trace'][11]['result']['stopped_step'] == 'waiting'
        assert [row['dialogs_closed'] for row in result['trace'] if 'dialogs_closed' in row] == [
            [{'kind': 'alert', 'message': 'Saved', 'answer': 'accept', 'untrusted': True}]]

        # Leaving a page that asks first: the page stays, then the owner lets it go.
        started, act = await hub.start(click('#write'), path='/leaving')
        assert started['ok'] is True, started
        result = await act({'action': 'navigate', 'url': hub.site.origin + '/'})
        assert result['dialog']['kind'] == 'beforeunload' and '/' not in hub.site.asked[-1:], result
        result = await act(answer('beforeunload', result['dialog']['message'], 'dismiss'), read('#write'))
        assert result['trace'][1]['result']['text'] == 'written', result
        assert (await act({'action': 'navigate', 'url': hub.site.origin + '/'}))['dialog']['kind'] == 'beforeunload'
        result = await act(answer('beforeunload', '', 'accept'), read('title'))
        assert result['ok'] is True and result['trace'][0]['result']['url'] == hub.site.origin + '/', result
        assert result['trace'][1]['result']['text'] == 'Folder'


async def test_a_dialog_waits_longer_than_a_click_may_take_and_the_click_still_ends(tmp_path, monkeypatch):
    from agents.core import browser_playwright, browser_scripts

    made = browser_playwright.PlaywrightBrowserDriver.from_env
    monkeypatch.setattr(browser_playwright.PlaywrightBrowserDriver, 'from_env',
                        classmethod(lambda _cls, **more: made(**more, timeout_ms=1_500)))
    async with real_browser(tmp_path, monkeypatch) as hub:
        started, act = await hub.start(click('#delete'))
        assert started['dialog']['message'] == 'Delete 3 files?', started
        await asyncio.sleep(2)
        result = await act(answer('confirm', 'Delete 3 files?', 'accept'), read('#delete'))
        assert result['ok'] is True and result['trace'][0]['result']['stopped_step'] == 'finished', result
        assert result['trace'][1]['result']['text'] == 'deleted'
        # So does a script, which without a dialog may only take a moment.
        monkeypatch.setattr(browser_scripts, 'MAX_SCRIPT_MS', 500)
        asks = await act({'action': 'execute_js', 'script': "document.title = String(confirm('sure?'))"})
        assert asks['dialog']['message'] == 'sure?', asks
        await asyncio.sleep(2)
        result = await act(answer('confirm', 'sure?', 'accept'), read('title'))
        assert result['ok'] is True and result['trace'][1]['result']['text'] == 'true', result
        assert (await act({'action': 'execute_js', 'script': 'while (true) {}'}))['reason'] == 'browser_script_timeout'
        assert (await act(read('title')))['trace'][0]['result']['text'] == 'true'


async def test_chrome_itself_keeps_a_read_from_changing_or_sending_anything(tmp_path, monkeypatch):
    async with real_browser(tmp_path, monkeypatch) as hub:
        _started, act = await hub.start()
        for script in ("document.title = 'x'", "fetch('/sent')", "document.querySelector('#say').click()", "alert(1)",
                       "window.mark = 1", "localStorage.setItem('a', '1')", "document.cookie = 'a=b'",
                       "new Image().src = '/sent'", "navigator.sendBeacon('/sent')", "location.assign('/sent')",
                       "eval('window.mark = 1')", "1); window.mark = 1; (1"):
            result = await act({'action': 'read_js', 'script': script})
            assert result['reason'] in {'browser_script_would_change_page', 'browser_script_failed'}, (script, result)
        assert (await act({'action': 'read_js', 'script': 'while (true) {}'}))['reason'] == 'browser_script_failed'
        endless = await act({'action': 'read_js', 'script': '(() => { while (true) {} })()'})
        assert endless['reason'] == 'browser_script_timeout', endless
        state = await act({'action': 'read_js', 'script': "({title: document.title, mark: typeof window.mark, "
                                                          "cookie: document.cookie, kept: [1, 'ä']})"})
        assert state['trace'][0]['result']['text'] == '{"title":"Folder","mark":"undefined","cookie":"","kept":[1,"ä"]}', state
        assert '/sent' not in hub.site.asked
        # The approved change does change it, waits for its promise, and may open a dialog too.
        result = await act({'action': 'execute_js', 'script': (
            "await new Promise((done) => setTimeout(done, 20));\ndocument.title = 'changed'; return document.title")})
        assert result['trace'][0]['result']['text'] == 'changed', result
        result = await act({'action': 'execute_js', 'script': "document.title = String(confirm('sure?'))"},
                           answer('confirm', 'sure?', 'accept'), read('title'))
        assert result['ok'] is True and result['trace'][2]['result']['text'] == 'true', result
        result = await act({'action': 'execute_js', 'script': 'await new Promise(() => {})'})
        assert result['reason'] == 'browser_script_timeout' and (await act(read('title')))['ok'] is True
        # Half an emoji at the cut, and a script that goes to another page of the site, end by name too.
        result = await act({'action': 'read_js', 'script': "'a'.repeat(3999) + '\U0001F600'"})
        assert result['ok'] is True and result['trace'][0]['result']['text'][-2:] == 'a\ufffd', result
        result = await act({'action': 'execute_js', 'script': "location.href = '/leaving'; await new Promise(() => {})"}, read('title'))
        assert result['ok'] is True and result['trace'][0]['result']['url'] == hub.site.origin + '/leaving', result
        assert result['trace'][0]['result']['left_page'] is True and result['trace'][1]['result']['text'] == 'Draft', result


async def test_a_reference_into_a_frame_ends_with_the_frame_and_the_new_one_can_be_used(tmp_path, monkeypatch):
    async with real_browser(tmp_path, monkeypatch) as hub:
        started, act = await hub.start({'action': 'snapshot'})

        def ref(result, name):
            found = [row['ref'] for row in result['trace'][-1]['result']['refs'] if row['name'] == name]
            assert len(found) == 1, (name, result)
            return found[0]

        old = ref(started, 'Part one')
        assert (await act({'action': 'click', 'ref': old}))['ok'] is True
        # The frame goes to another page: the old reference is refused, whatever has its place now.
        moved = await act({'action': 'execute_js', 'script': (
            "const part = document.querySelector('#part');\n"
            "await new Promise((done) => { part.onload = done; part.src = '/part?two' }); return part.src")})
        assert moved['trace'][0]['result']['text'].endswith('/part?two'), moved
        seen = await act({'action': 'snapshot'})
        new = ref(seen, 'Part two')
        assert new != old and (await act({'action': 'click', 'ref': new}))['ok'] is True
        seen = await act({'action': 'snapshot'})
        used = ref(seen, 'two done')
        # The frame is taken off the page while the owner reads the card for it.
        gone = await act({'action': 'execute_js', 'script': "document.querySelector('#part').remove()"}, {'action': 'snapshot'})
        assert not any(row['name'] == 'two done' for row in gone['trace'][1]['result']['refs']), gone
        assert (await act({'action': 'click', 'ref': used}))['reason'] == 'stale_browser_ref'


async def test_a_look_at_the_page_is_followed_by_an_approved_step_and_a_second_look(tmp_path, monkeypatch):
    from PIL import Image

    with image_model(monkeypatch) as model:
        async with real_browser(tmp_path, monkeypatch) as hub:
            started, act = await hub.start({'action': 'vision', 'question': 'What colour is the big box?'})
            assert started['trace'][1]['result']['text'] == model.says, started
            assert sent_words(model.seen[0]) == 'What colour is the big box?'

            def box():
                shot = Image.open(io.BytesIO(sent_pictures(model.seen[-1])[0])).convert('RGB')
                return shot.getpixel((shot.width // 4, shot.height // 4))

            red = box()
            assert red[0] > 200 and red[1] < 40, red            # the page itself, not an empty picture
            model.says = 'The box is green now.'
            result = await act({'action': 'execute_js', 'script': "document.querySelector('#box').style.background = '#0c0'"},
                               {'action': 'vision', 'question': 'And now?'}, {'action': 'snapshot'})
            assert result['ok'] is True and result['trace'][1]['result']['text'] == 'The box is green now.', result
            green = box()
            assert green[1] > 180 and green[0] < 40, green


async def test_a_browser_that_ends_by_itself_is_said_so_and_a_new_one_can_start(tmp_path, monkeypatch):
    import psutil

    async with real_browser(tmp_path, monkeypatch) as hub:
        started, act = await hub.start()
        session = hub.runtime.sessions[started['session_id']]
        asked = await hub.ask([{'action': 'wait', 'timeout_ms': 20_000}], mode='act', session_id=session.id)
        running = await hub.accept(asked['task_id'])
        await hub.until(lambda: session.active_task is not None)
        await asyncio.sleep(0.3)
        psutil.Process(session.driver.owned_browser_identity[0]).kill()
        result = await running
        assert result['reason'] == 'browser_disconnected' and result['detail'], result
        assert hub.runtime.sessions == {} and hub.runtime.ready()
        _started, act = await hub.start()
        assert (await act(read('title')))['trace'][0]['result']['text'] == 'Folder'


async def test_the_owner_who_lost_the_connection_takes_the_paused_session_up_again(tmp_path, monkeypatch):
    async with real_browser(tmp_path, monkeypatch) as hub:
        started, act = await hub.start(click('#delete'))
        sid = started['session_id']
        waiting = await hub.ask([answer('confirm', 'Delete 3 files?', 'accept')], mode='act', session_id=sid)
        path = f'/api/browser/sessions/{sid}/handoff'
        await hub.owner('POST', path, {'paused': True, 'expected_generation': started['generation']})
        await hub.http.aclose()                                 # the owner's page is gone, the session is not
        import httpx

        from agents import web
        hub.http = httpx.AsyncClient(transport=httpx.ASGITransport(app=web.app), base_url=hub.base, timeout=30)
        row = (await hub.owner('GET', '/api/browser/sessions'))['sessions'][0]
        assert row['paused'] is True and row['dialog']['message'] == 'Delete 3 files?'
        refused = await hub.ask([answer('confirm', 'Delete 3 files?', 'accept')], mode='act', session_id=sid)
        assert refused['reason'] == 'browser_session_paused'
        await hub.owner('POST', path, {'paused': False, 'expected_generation': row['generation']})
        await (await hub.accept(waiting['task_id']))            # approved for the time before the pause
        assert hub.runtime.sessions[sid].driver.dialogs.open is not None
        result = await act(answer('confirm', 'Delete 3 files?', 'dismiss'), read('#delete'))
        assert result['ok'] is True and result['trace'][1]['result']['text'] == 'kept', result


async def test_a_browser_that_disconnects_while_the_owner_has_it_comes_back_free_for_the_next_plan(tmp_path, monkeypatch):
    async with sign_in_site() as site, browser_hub(tmp_path, monkeypatch, site.origin) as hub:
        async def run(steps):
            asked = await hub.ask(steps, browser='work')
            assert asked['reason'] == 'approval_required', asked
            return await hub.accept(asked['task_id'])

        open_account = [{'action': 'navigate', 'url': site.origin + '/account'},
                        {'action': 'wait', 'selector': '#balance', 'timeout_ms': 5000},
                        {'action': 'extract', 'selector': '#balance'}]
        async with attached_program(hub, tmp_path) as program:
            running = await run(open_account)
            await hub.until(lambda: any('GET /sign-in' in line for line in site.seen), 20)
            await hub.owner('POST', f'{program.path}/takeover', {'ttl_s': 600})
            await program.owner_signs_in(site)
        # The program ended in the owner's hands: the plan ends by name and does not wait for the ten minutes.
        result = await asyncio.wait_for(running, 10)
        assert result['reason'] == 'attached_browser_detached' and ACCOUNT not in str(result), result
        async with attached_program(hub, tmp_path) as program:
            row = (await hub.browsers())[0]
            assert row['takeover_active'] is False, row
            result = await (await run(open_account))
            assert result['ok'] is True and result['trace'][2]['result']['text'] == ACCOUNT, (result, program.said)
