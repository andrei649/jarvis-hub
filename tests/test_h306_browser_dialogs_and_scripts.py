"""H306 — the owner approves how a page's dialog is answered and which script reads or changes it.

The page is played (``tests/support/browser_page.py``); the same with a real Chrome is in ``test_h616_browser_chromium.py``.
"""
from __future__ import annotations

import asyncio
import json

import pytest

from agents.core import browser_dialogs, browser_preview, browser_scripts
from agents.core.autonomy.dry_run import browser_request
from agents.core.browser_runtime import BrowserPlanRefused, validate_browser_plan
from tests.support.attached_browser import OWNER_HEADERS, USER
from tests.support.browser_page import ORIGIN, own_browser

pytestmark = pytest.mark.asyncio

OPEN = {'action': 'navigate', 'url': ORIGIN + '/'}
DELETE = {'action': 'click', 'selector': '#delete'}
ASKS = ('confirm', 'Delete 3 files?')
YES = {'action': 'dialog', 'kind': 'confirm', 'message': 'Delete 3 files?', 'answer': 'accept'}
READ = {'action': 'extract', 'selector': 'body'}


@pytest.fixture
async def hub(tmp_path, monkeypatch):
    monkeypatch.setattr(browser_dialogs, 'OPEN_SECONDS', 0.05)
    async with own_browser(tmp_path, monkeypatch) as made:
        made.page.on_click['#delete'] = ASKS
        yield made


async def in_session(hub, *steps):
    """A session with *steps* done in it: its id, and how that went."""
    result = await hub.run([OPEN, *steps], mode='start')
    return result['session_id'], result


# ── one run ──────────────────────────────────────────────────────────────────────

async def test_an_approved_answer_is_given_to_the_dialog_the_card_quotes_and_the_plan_goes_on(hub):
    steps = [OPEN, DELETE, YES, READ]
    asked = await hub.ask(steps)
    card = dict(browser_request(hub.queue.get(asked['task_id'])))
    assert card['step 3'] == ('dialog ' + json.dumps({'answer': 'accept', 'kind': 'confirm', 'message': 'Delete 3 files?'}))
    assert hub.page.dialogs == []
    result = await (await hub.accept(asked['task_id']))
    assert result['ok'] is True, result
    assert [box.answered for box in hub.page.dialogs] == [('accept',)]
    assert result['trace'][1]['result'] == {'clicked': '#delete', 'waits_for_dialog': True}
    assert result['trace'][2]['result'] == {
        'answered': 'accept', 'kind': 'confirm', 'url': OPEN['url'], 'stopped_step': 'finished'}
    assert result['trace'][3]['result']['text'] == 'words of the page' and 'dialog' not in result


@pytest.mark.parametrize('words', [('confirm', 'Delete all 3000 files?'), ('prompt', 'Delete 3 files?')])
async def test_a_dialog_that_says_something_else_is_not_answered_and_nothing_after_it_runs(hub, words):
    hub.page.on_click['#delete'] = words
    result = await hub.run([OPEN, DELETE, YES, READ])
    assert (result['ok'], result['reason'], result['stopped_at']) == (False, 'browser_dialog_changed', 3), result
    assert result['dialog'] == {'kind': words[0], 'message': words[1], 'untrusted': True}
    assert [box.answered for box in hub.page.dialogs] == [None]
    assert not any(call[0] == 'inner_text' for call in hub.page.calls)


async def test_a_run_that_says_nothing_of_a_dialog_cancels_it_as_before_and_now_says_so(hub):
    result = await hub.run([OPEN, DELETE, READ])
    assert result['ok'] is True and hub.page.dialogs[0].answered == ('dismiss',)
    assert result['trace'][1]['dialogs_closed'] == [
        {'kind': 'confirm', 'message': 'Delete 3 files?', 'answer': 'dismiss', 'untrusted': True}]


async def test_an_alert_is_closed_and_noted_even_where_a_question_is_held(hub):
    hub.page.on_click['#save'] = ('alert', 'Saved')
    result = await hub.run([OPEN, {'action': 'click', 'selector': '#save'}, DELETE, YES])
    assert result['ok'] is True, result
    assert [box.answered for box in hub.page.dialogs] == [('accept',), ('accept',)]
    assert [row.get('dialogs_closed', [{}])[0].get('message') for row in result['trace']] == [None, 'Saved', None, None]


async def test_a_dialog_step_without_a_dialog_answers_nothing_and_says_so(hub):
    result = await hub.run([OPEN, YES, READ])
    assert (result['reason'], result['stopped_at']) == ('browser_no_dialog', 2) and result['detail'], result


# ── a session ────────────────────────────────────────────────────────────────────

async def test_a_session_holds_the_dialog_until_the_owner_approves_an_answer_to_it(hub):
    hub.page.on_click['#delete'] = ('prompt', 'Name of the folder?', 'New folder')
    sid, result = await in_session(hub, DELETE)
    shown = {'kind': 'prompt', 'message': 'Name of the folder?', 'offered_text': 'New folder', 'untrusted': True}
    assert result['ok'] is True and result['dialog'] == shown, result
    # Any other step would stand still behind it, so no card is raised for one.
    refused = await hub.ask([{'action': 'read_js', 'script': '1'}], mode='act', session_id=sid)
    assert refused['reason'] == 'browser_dialog_open' and '"dialog"' in refused['detail'], refused
    wrong = {'action': 'dialog', 'kind': 'prompt', 'message': 'Name?', 'answer': 'accept'}
    assert (await hub.ask([wrong], mode='act', session_id=sid))['reason'] == 'browser_dialog_changed'
    seen = await hub.run([{'action': 'snapshot'}], mode='act', session_id=sid)
    assert seen['trace'][0]['result']['dialog'] == seen['dialog'] == shown
    assert hub.page.dialogs[0].answered is None
    answer = {'action': 'dialog', 'kind': 'prompt', 'message': 'Name of the folder?', 'answer': 'accept', 'text': 'Bills'}
    result = await hub.run([answer, {'action': 'snapshot'}], mode='act', session_id=sid)
    assert result['ok'] is True and 'dialog' not in result, result
    assert hub.page.dialogs[0].answered == ('accept', 'Bills')
    assert result['trace'][0]['result']['stopped_step'] == 'finished'
    assert result['trace'][1]['result']['observation'] == 'structured_ui'


@pytest.mark.parametrize('before', [[], [{'action': 'snapshot'}]])
async def test_a_yes_to_one_dialog_is_no_yes_to_a_later_one_with_the_same_words(hub, before):
    sid, _result = await in_session(hub, DELETE)
    first = await hub.ask([YES], mode='act', session_id=sid)
    second = await hub.ask([*before, YES], mode='act', session_id=sid)
    # The page asks the same again, right after the first answer.
    result = await (await hub.accept(first['task_id']))
    assert result['ok'] is True and hub.page.dialogs[0].answered == ('accept',)
    hub.page.asks(*ASKS)
    await (await hub.accept(second['task_id']))
    assert hub.queue.get(second['task_id']).result['reason'] == 'browser_dialog_changed'
    assert hub.page.dialogs[1].answered is None and sid in hub.runtime.sessions


@pytest.mark.parametrize('before', [[], [{'action': 'wait', 'timeout_ms': 50}]])
async def test_a_yes_to_an_answered_dialog_does_not_wait_for_the_next_one_with_the_same_words(hub, monkeypatch, before):
    monkeypatch.setattr(browser_dialogs, 'OPEN_SECONDS', 2)
    sid, _result = await in_session(hub, DELETE)
    first = await hub.ask([YES], mode='act', session_id=sid)
    second = await hub.ask([*before, YES], mode='act', session_id=sid)
    assert (await (await hub.accept(first['task_id'])))['ok'] is True
    asks_again = asyncio.get_running_loop().call_later(0.6, hub.page.asks, *ASKS)
    await (await hub.accept(second['task_id']))
    assert hub.queue.get(second['task_id']).result['reason'] == 'browser_no_dialog'
    asks_again.cancel()
    assert [box.answered for box in hub.page.dialogs] in ([('accept',)], [('accept',), None])
    assert sid in hub.runtime.sessions


async def test_a_yes_that_waits_is_not_given_to_another_dialog_that_took_the_place_of_the_approved_one(hub):
    sid, _result = await in_session(hub, DELETE)
    asked = await hub.ask([{'action': 'console'}, YES], mode='act', session_id=sid)
    driver = hub.runtime.sessions[sid].driver
    look = driver.console

    async def replaced():           # the frame that asked is taken away, and another one asks the same
        seen = await look()
        await hub.page.dialogs[0].dismiss()
        driver.dialogs.forget()
        hub.page.asks(*ASKS)
        return seen

    driver.console = replaced
    result = await (await hub.accept(asked['task_id']))
    assert (result['reason'], result['stopped_at']) == ('browser_dialog_changed', 2), result
    assert hub.page.dialogs[1].answered is None


async def test_a_page_that_floods_a_plan_with_alerts_does_not_end_it(hub, monkeypatch):
    # The picture for the owner's preview is one more call into this page, which would set off its alerts too.
    monkeypatch.setattr(browser_preview, 'CHANGES', frozenset())

    async def noisy():
        for _ in range(6):
            hub.page.asks('alert', '\U0001F600' * 300)

    hub.page.moves = noisy
    result = await hub.run([OPEN, *[{'action': 'click', 'selector': '#save'}] * 15])
    del hub.page.moves
    assert result['ok'] is True and len(json.dumps(result['trace'], ensure_ascii=False).encode()) <= 20_000, result
    told = [len(row.get('dialogs_closed', [])) + row.get('more_dialogs_closed', 0) for row in result['trace'][1:]]
    assert told == [6] * 15, told


async def test_a_dialog_that_opens_before_an_approved_step_stops_it_and_keeps_the_session(hub):
    sid, _result = await in_session(hub)
    asked = await hub.ask([READ], mode='act', session_id=sid)
    hub.page.asks(*ASKS)
    result = await (await hub.accept(asked['task_id']))
    assert (result['ok'], result['reason'], result['stopped_at']) == (False, 'browser_dialog_open', 1), result
    assert result['session_id'] == sid and result['dialog']['message'] == ASKS[1]
    assert (await hub.run([YES], mode='act', session_id=sid))['ok'] is True


async def test_a_dialog_that_opens_while_a_step_reads_ends_the_step_at_once(hub):
    sid, _result = await in_session(hub)

    async def opens_first(_self=None):
        hub.page.asks(*ASKS)
        await type(hub.page).moves(hub.page)

    hub.page.moves = opens_first
    result = await hub.run([READ], mode='act', session_id=sid)
    del hub.page.moves
    assert (result['reason'], result['stopped_at']) == ('browser_dialog_open', 1), result
    waited = await hub.run([{'action': 'wait', 'timeout_ms': 30_000}, YES], mode='act', session_id=sid)
    assert waited['ok'] is True and waited['trace'][0]['result'] == {'waited': 'dialog'}, waited


async def test_a_dialog_longer_than_a_card_shows_can_only_be_dismissed(hub):
    words = 'Agree? ' + 'x' * 2_000
    hub.page.on_click['#delete'] = ('confirm', words)
    sid, result = await in_session(hub, DELETE)
    shown = result['dialog']['message']
    assert len(shown) == browser_dialogs.MAX_MESSAGE and result['dialog']['message_truncated'] is True
    refused = await hub.ask([{**YES, 'message': shown}], mode='act', session_id=sid)
    assert refused['reason'] == 'browser_dialog_too_long', refused
    result = await hub.run([{**YES, 'message': shown, 'answer': 'dismiss'}], mode='act', session_id=sid)
    assert result['ok'] is True and hub.page.dialogs[0].answered == ('dismiss',)


async def test_nothing_is_answered_after_the_emergency_stop(hub):
    sid, _result = await in_session(hub, DELETE)
    asked = await hub.ask([YES], mode='act', session_id=sid)
    await hub.worker.apply_decision(asked['task_id'], 'accept', decided_by='owner')
    hub.kill.engage(reason='stop')
    await hub.worker.tick()
    assert hub.page.dialogs[0].answered is None


async def test_the_owner_reads_the_open_dialog_on_the_page_and_a_guest_does_not(hub):
    sid, _result = await in_session(hub, DELETE)
    rows = (await hub.owner('GET', '/api/browser/sessions'))['sessions']
    assert rows[0]['dialog'] == {'kind': 'confirm', 'message': 'Delete 3 files?', 'offered_text': '', 'message_truncated': False}
    guest = await hub.http.get('/api/browser/sessions', headers={'X-User-Token': USER})
    assert guest.status_code in (401, 403) and 'Delete' not in guest.text
    asked = await hub.ask([{'action': 'snapshot'}], mode='act', session_id=sid)
    await (await hub.accept(asked['task_id']))
    task = await hub.http.get(f"/api/browser/tasks/{asked['task_id']}", headers=OWNER_HEADERS)
    assert task.json()['dialog']['message'] == 'Delete 3 files?'


# ── scripts ──────────────────────────────────────────────────────────────────────

async def test_a_read_runs_the_approved_text_and_chrome_ends_it_when_it_would_change_anything(hub):
    script = "document.title // %s %d {0}"
    asked = await hub.ask([OPEN, {'action': 'read_js', 'script': script}])
    assert dict(browser_request(hub.queue.get(asked['task_id'])))['step 2'] == 'read_js ' + json.dumps({'script': script})
    result = await (await hub.accept(asked['task_id']))
    sent = hub.page.scripts[0]
    assert sent['method'] == 'Runtime.evaluate' and script in sent['expression']
    assert sent['throwOnSideEffect'] is True and sent['timeout'] == browser_scripts.MAX_SCRIPT_MS
    assert result['trace'][1]['result'] == {'observation': 'javascript', 'kind': 'string', 'text': 'read',
                                            'truncated': False, 'untrusted': True, 'url': OPEN['url']}
    hub.page.script = lambda _source: {'result': {}, 'exceptionDetails': {
        'text': 'Uncaught', 'exception': {'description': 'EvalError: Possible side-effect in debug-evaluate\n at x'}}}
    result = await hub.run([OPEN, {'action': 'read_js', 'script': 'document.title = 1'}, DELETE])
    assert (result['reason'], result['stopped_at']) == ('browser_script_would_change_page', 2)
    assert 'execute_js' in result['detail'] and not hub.page.dialogs


async def test_a_script_that_changes_the_page_crosses_the_kernel_as_a_mutation(hub, monkeypatch):
    seen = []
    authorizer = hub.runtime.authorizer
    monkeypatch.setattr(hub.runtime, 'authorizer', lambda action, **more: (seen.append(action), authorizer(action, **more))[1])
    script = "document.title = 'done'; return document.title"
    result = await hub.run([OPEN, {'action': 'execute_js', 'script': script}])
    assert result['ok'] is True, result
    assert hub.page.scripts[0]['throwOnSideEffect'] is False and script in hub.page.scripts[0]['expression']
    step = next(action for action in seen if action.kind == 'browser.step')
    assert (step.payload['action'], step.payload['args']) == ('execute_js', {'script': script})


async def test_what_a_script_returns_or_throws_is_cut_and_a_failure_keeps_the_session(hub):
    hub.page.script = lambda _source: {'result': {'value': {'kind': 'string', 'text': 'ä' * 50_000, 'length': 50_000}}}
    sid, _result = await in_session(hub)
    steps = [{'action': 'read_js', 'script': 'x'}] * 3
    result = await hub.run(steps, mode='act', session_id=sid)
    assert result['ok'] is True, result
    assert len(json.dumps(result['trace'], ensure_ascii=False).encode()) <= 20_000
    assert [row['result']['truncated'] for row in result['trace']] == [True, True, True]
    assert len(result['trace'][0]['result']['text']) == browser_scripts.MAX_RESULT_CHARS
    hub.page.script = lambda _source: {'exceptionDetails': {'exception': {'description': 'Error: ' + 'y' * 5_000}}}
    result = await hub.run([{'action': 'execute_js', 'script': 'throw 1'}, READ], mode='act', session_id=sid)
    assert (result['reason'], result['stopped_at']) == ('browser_script_failed', 1)
    assert len(result['error']) == browser_scripts.MAX_ERROR_CHARS and sid in hub.runtime.sessions


async def test_characters_outside_the_basic_plane_are_neither_miscounted_nor_cut_in_half(hub):
    sid, _result = await in_session(hub)

    async def returned(text, length):
        hub.page.script = lambda _source: {'result': {'value': {'kind': 'string', 'text': text, 'length': length}}}
        result = await hub.run([{'action': 'read_js', 'script': 'x'}], mode='act', session_id=sid)
        assert result['ok'] is True, result
        return result['trace'][0]['result']['text'], result['trace'][0]['result']['truncated']

    assert await returned('\U0001F600' * 10, 20) == ('\U0001F600' * 10, False)     # two units each in the page
    assert await returned('a\ud83d', 3) == ('a\ufffd', True)
    hub.page.script = lambda _source: {'exceptionDetails': {'exception': {'description': 'Error: \ud83d'}}}
    result = await hub.run([{'action': 'read_js', 'script': 'x'}], mode='act', session_id=sid)
    assert (result['reason'], result['error']) == ('browser_script_failed', 'Error: \ufffd') and sid in hub.runtime.sessions


async def test_a_script_that_leaves_its_page_says_so_and_keeps_the_session(hub):
    def arrives():
        hub.page.url = ORIGIN + '/next'
        hub.page.handlers['framenavigated'](hub.page.main_frame)

    def leaves(_source):
        asyncio.get_running_loop().call_later(0.1, arrives)         # told a moment after the script ended
        raise RuntimeError('CDPSession.send: Protocol error (Runtime.evaluate): Inspected target navigated or closed')

    sid, _result = await in_session(hub)
    hub.page.script = leaves
    result = await hub.run([{'action': 'execute_js', 'script': "location.href = '/next'; await done"}], mode='act', session_id=sid)
    assert result['ok'] is True and result['trace'][0]['result']['left_page'] is True, result
    assert result['trace'][0]['result']['url'] == ORIGIN + '/next' and sid in hub.runtime.sessions


# ── what is refused before a card ────────────────────────────────────────────────

@pytest.mark.parametrize('step', [
    {**YES, 'answer': 'maybe'}, {**YES, 'kind': 'alert'}, {**YES, 'message': None}, {**YES, 'message': 'x' * 1_001},
    {**YES, 'text': 'for a confirm'}, {**YES, 'extra': 1}, {'action': 'dialog', 'answer': 'accept'},
    {**YES, 'kind': 'prompt', 'answer': 'dismiss', 'text': 'x'},
    {'action': 'read_js', 'script': ' '}, {'action': 'read_js', 'script': 'x' * 4_001}, {'action': 'execute_js'},
    {'action': 'execute_js', 'script': '1', 'arg': 1}, {'action': 'vision', 'question': ''},
    {'action': 'vision', 'question': 'x' * 1_001}, {'action': 'cdp', 'method': 'Page.navigate'},
])
async def test_a_malformed_step_is_refused_before_a_card(step):
    with pytest.raises(BrowserPlanRefused):
        validate_browser_plan({'steps': [OPEN, step]})


@pytest.mark.parametrize('step', [YES, {'action': 'read_js', 'script': '1'}, {'action': 'execute_js', 'script': '1'},
                                  {'action': 'vision', 'question': 'What is this?'}])
async def test_a_browser_somebody_attached_never_gets_such_a_step(hub, step):
    refused = await hub.ask([step], browser='work')
    assert refused['reason'] == 'attached_browser_own_steps_only' and refused['detail'], refused
    made = await hub.owner('POST', '/api/browser/broker/sessions', {'label': 'extension'})
    answer = await hub.http.post(f"/api/browser/broker/sessions/{made['session']['session_id']}/steps",
                                 headers=OWNER_HEADERS, json={'step': step})
    assert answer.status_code == 422 and answer.json()['error'] == 'unsupported_action', answer.text
