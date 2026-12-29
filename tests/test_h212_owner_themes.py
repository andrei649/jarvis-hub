"""H212: the owner installs a colour theme made for VS Code, uses it, and removes it without a trace.

Everything goes through the real app over an isolated settings database: the theme routes, the look
every browser reads, and the page the hub sends. The Marketplace is a transport in this process, so
the hub's way out, its kernel gate and its ledger are the real ones and no byte leaves.
"""
import copy
import io
import json
import re
import stat
import sys
import time
import zipfile
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / 'agents')]
from agents import web
from agents.core import owner_theme, settings_db, theme_import
from agents.core.autonomy.policy import AutonomyPolicy
from agents.core.routers import preferences
from agents.core.security.capability import KillSwitch

LOOK = '/api/preferences/appearance'
THEMES = f'{LOOK}/themes'
USER, ADMIN = {'X-User-Token': 'h212-guest'}, {'X-User-Token': 'h212-guest', 'X-Admin-Token': 'h212-owner'}
FJORD = {'name': 'Fjord Night', 'type': 'dark', 'colors': {
    'editor.background': '#101820', 'editor.foreground': '#d7e0e8', 'sideBar.background': '#0c1218',
    'input.background': '#18222c', 'editor.selectionBackground': '#ffffff22', 'focusBorder': '#5aa9d6',
    'errorForeground': '#00ff00', 'button.background': '#ffffff', 'list.errorForeground': '#101820'}}
LINEN = {'name': 'Linen', 'type': 'light', 'colors': {'editor.background': '#fbf6ec', 'editor.foreground': '#2b2620'}}


@pytest.fixture
def hub(tmp_path, monkeypatch):
    for name, value in (('DB_PATH', tmp_path / 'settings.db'), ('_initialized', False), ('_wal_set', False)):
        monkeypatch.setattr(settings_db, name, value)
    monkeypatch.setattr(web.app, 'dependency_overrides', {})
    for name, value in (('USER_TOKEN', 'h212-guest'), ('ADMIN_TOKEN', 'h212-owner')):
        monkeypatch.setattr(web, name, value)
        monkeypatch.setenv(f'JARVIS_{name}', value)
    monkeypatch.delenv('JARVIS_HUD', raising=False)
    monkeypatch.setattr(preferences, '_shown', type(preferences._shown)())
    return TestClient(web.app, headers=ADMIN)


def guest():
    return TestClient(web.app, headers=USER)


def shown(client, document, status=200):
    raw = document if isinstance(document, bytes) else json.dumps(document).encode()
    answer = client.put(f'{THEMES}/file', content=raw, headers={'Content-Type': 'application/octet-stream'})
    assert answer.status_code == status, answer.text
    return answer.json()


def install(client, document=FJORD):
    theme = shown(client, document)['themes'][0]
    answer = client.post(THEMES, json={'id': theme['id']})
    assert answer.status_code == 200, answer.text
    return theme


def use(client, theme):
    return client.put(f'{THEMES}/use', json={'id': theme['id']})


def kept():
    conn = settings_db.get_conn()
    try:
        return conn.execute("SELECT value FROM settings WHERE category='appearance' AND key='preferences'").fetchone()[0]
    finally:
        conn.close()


def page():
    text = TestClient(web.app).get('/').text
    return text, dict(re.findall(r'([\w-]+)="([^"]*)"', re.search(r'<html\b[^>]*>', text)[0]))


def test_a_theme_installs_activates_and_leaves_no_trace_when_removed(hub):
    hub.put(LOOK, json={'look': 'atlas', 'scheme': 'light'})
    before = hub.get(LOOK).json()
    theme = shown(hub, FJORD)['themes'][0]
    assert (theme['name'], theme['scheme']) == ('Fjord Night', 'dark')
    assert hub.get(LOOK).json() == before, 'reading a file keeps nothing'

    installed = hub.post(THEMES, json={'id': theme['id']}).json()
    assert installed['themes'] == [{'id': theme['id'], 'name': 'Fjord Night', 'made': False}]
    assert installed['preferences'] == before['preferences'] and installed['theme'] is None, 'installing is not using'

    assert use(hub, theme).status_code == 200
    elsewhere = guest().get(LOOK).json()        # another browser, another person
    assert elsewhere['theme']['id'] == theme['id'] and elsewhere['theme']['css'] == theme['css']
    assert elsewhere['preferences']['own_theme'] == 'on'
    text, root = page()
    # A theme for the dark is shown dark, also where the owner's scheme is light, and that choice stays.
    assert (root['data-own-theme'], root['data-look'], root['data-scheme']) == (theme['id'], 'ledger', 'dark')
    assert '--n-bg:#101820;' in text and 'content="#101820"' in text and 'Fjord' not in text
    assert elsewhere['preferences']['scheme'] == 'light'

    assert hub.delete(THEMES, params={'id': theme['id']}).status_code == 200
    after = guest().get(LOOK).json()
    assert after['preferences'] == before['preferences'] and after['theme'] is None and after['themes'] == []
    text, root = page()
    assert (root['data-look'], root['data-scheme']) == ('atlas', 'light') and 'data-own-theme' not in root
    assert theme['id'] not in kept() and '#101820' not in kept() and '_installed' not in kept() and '_chosen' not in kept()
    assert hub.delete(THEMES, params={'id': theme['id']}).status_code == 404
    assert use(hub, theme).status_code == 404


def test_state_stop_and_signature_colours_cannot_be_changed(hub):
    theme = shown(hub, FJORD)['themes'][0]
    colours = dict(re.findall(r'--n-([\w-]+):(#[0-9a-f]{6});', theme['css']))
    assert colours and not colours.keys() & {
        'accent', 'accent-text', 'accent-wash', 'on-accent', 'stop', 'on-stop', 'ok', 'warn', 'bad', 'info', 'cloud',
        'ok-wash', 'warn-wash', 'bad-wash'}
    assert set(colours) <= set(owner_theme.ROLES)
    assert '#00ff00' not in theme['css'] and theme['unused'] == 3
    assert (colours['bg'], colours['sheet'], colours['text']) == ('#101820', '#0c1218', '#d7e0e8')
    # the wash of a selection is laid on the page: a colour of a theme here is never partly clear
    assert colours['selection'] == '#30373e'


HOSTILE = ['#fff;}body{display:none', '#101820}</style><script>alert(1)</script>', 'url(https://example.com/x)', 'var(--n-stop)',
           'rgb(0,0,0)', '#12', '#1234567', 'red', 7, None, ['#ffffff'], {'a': 1}, '#ffffff' + ' ' * 90_000]


@pytest.mark.parametrize('value', HOSTILE)
def test_only_a_plain_colour_is_taken_from_a_file(hub, value):
    document = copy.deepcopy(FJORD)
    document['colors']['sideBar.background'] = value
    document['name'] = '\u202eDark</style>\u200b\nnight ' + 'x' * 80
    theme = shown(hub, document)['themes'][0]
    assert re.fullmatch(r'(?::is\(:root,\.n-theme-scope\)\[data-look\]\[data-own-theme="[0-9a-f]{12}"\]\[data-scheme="dark"\]'
                        r'\{(?:--n-[a-z0-9-]+:#[0-9a-f]{6};)+\})', theme['css'])
    assert theme['name'].startswith('Dark</style> night xx') and len(theme['name']) == owner_theme.NAME_LIMIT
    assert theme['unread'] == ([] if value is None else ['sideBar.background'])
    document['colors']['editor.background'] = value
    assert shown(hub, document, 422) == {'error': 'no_background'}


@pytest.mark.parametrize('colours', [
    {'editor.background': '#5a5a5a', 'editor.foreground': '#777777'},
    {'editor.background': '#fd6c48', 'editor.foreground': '#fd6c48', 'focusBorder': '#fd6c48', 'input.border': '#fd6c48'},
    {'editor.background': '#0e1210', 'editor.foreground': '#9dc3a3', 'focusBorder': '#fd6c48', 'descriptionForeground': '#db959c',
     'list.inactiveSelectionBackground': '#0e1210', 'editor.selectionBackground': '#ffffff'},
    {'editor.background': '#c72500'}, {'editor.background': '#0000ff', 'editor.foreground': '#ff0000'},
    {'editor.background': '#fff', 'editor.foreground': '#fff', 'focusBorder': '#c72500', 'panel.border': '#c72500'}])
def test_a_theme_nothing_could_be_read_on_is_changed_until_it_can_and_says_what_changed(hub, colours):
    theme = shown(hub, {'colors': colours})['themes'][0]
    assert theme['changed'] and all(change['from'] != change['to'] for change in theme['changed'])
    assert all(change['from'] in [f'#{v[1] * 2}{v[2] * 2}{v[3] * 2}' if len(v) == 4 else v for v in colours.values()]
               for change in theme['changed'])
    hub.post(THEMES, json={'id': theme['id']})
    assert use(hub, theme).json()['preferences']['own_theme'] == 'on'
    # judged by what every theme of the owner is held to, and no neutral colour passes for one with a meaning
    own = dict(re.findall(r'--n-([\w-]+):(#[0-9a-f]{6});', theme['css']))
    fixed = theme_import._fixed(theme['scheme'])
    assert owner_theme.unreadable({'base': 'ledger', 'colours': {theme['scheme']: own}}) == []
    for role in ('text', 'text-2', 'text-3', 'focus', 'rule', 'rule-field', 'bg-3', 'selection'):
        assert min(owner_theme.apart(own[role], fixed[sign]) for sign in ('accent', 'stop', 'ok', 'warn', 'bad', 'info', 'cloud')) >= .05


def test_a_small_change_of_a_colour_is_named_too(hub):
    theme = shown(hub, {'colors': {'editor.background': '#2e3440', 'editor.foreground': '#d8dee9'}})['themes'][0]
    drawn = re.search(r'--n-bg:(#[0-9a-f]{6});', theme['css'])[1]
    assert drawn != '#2e3440' and {'role': 'bg', 'from': '#2e3440', 'to': drawn} in theme['changed']


def test_a_file_as_vs_code_writes_it_is_read_with_its_comments_and_trailing_commas(hub):
    raw = b'\xef\xbb\xbf// a // comment\n{ /* "colors": { */ "name": "Sea // glass, }", "colors": {"editor.background": "#101820", // dark\n }, }'
    assert shown(hub, raw)['themes'][0]['name'] == 'Sea // glass, }'


@pytest.mark.parametrize(('raw', 'why'), [
    (b'', 'not_a_theme'), (b'[]', 'not_a_theme'), (b'\xff\xfe{}', 'not_a_theme'), (b'{"colors": []}', 'not_a_theme'),
    (b'[' * 200_000, 'not_a_theme'), (b'{"a":' + b'"\\"' * 200_000, 'not_a_theme'), (b'/*' * 300_000, 'not_a_theme'),
    (b'{"include": "./dark.json", "colors": {}}', 'no_background'), (b'<?xml version="1.0"?><plist/>', 'not_a_theme'),
    (b'{"colors": {"editor.background": "#101820"}}' + b' ' * theme_import.THEME_LIMIT, 'too_large'),
    (b'x' * (theme_import.PACKAGE_LIMIT + 1), 'too_large'), (b'PK\x03\x04 and then nothing', 'unsafe_archive')])
def test_a_file_that_is_no_theme_is_refused_at_once_with_the_reason(hub, raw, why):
    started = time.process_time()
    assert shown(hub, raw, 422) == {'error': why}
    assert time.process_time() - started < 3


# ── a package ──────────────────────────────────────────────────────
def vsix(files=None, themes=({'label': 'Fjord', 'path': './themes/fjord.json'},), **about):
    package = {'name': 'fjord-theme', 'publisher': 'northern', 'version': '1.4.0', 'license': 'MIT',
               'main': './evil.js', 'activationEvents': ['*'], 'contributes': {'themes': list(themes)}, **about}
    out = io.BytesIO()
    with zipfile.ZipFile(out, 'w', zipfile.ZIP_DEFLATED) as archive:
        archive.writestr('extension/package.json', json.dumps(package))
        for name, content in {'extension/themes/fjord.json': json.dumps(FJORD), 'extension/LICENSE.txt': 'MIT. Copyright.',
                              'extension/evil.js': 'throw 1', **(files or {})}.items():
            archive.writestr(name, content)
    return out.getvalue()


@pytest.fixture
def market(hub, tmp_path, monkeypatch):
    """The Marketplace as a transport behind the hub's real way out."""
    state = SimpleNamespace(answer=lambda _request: httpx.Response(200, content=vsix()), asked=[], audit=[], stopped=KillSwitch(tmp_path / 'halt.json'))
    orch = SimpleNamespace(
        kill_switch=state.stopped, autonomy=SimpleNamespace(policy=AutonomyPolicy()), intent_log=SimpleNamespace(
            record=lambda actor, action, *_args, **_named: state.audit.append(action)))
    monkeypatch.setattr(web, 'orch', orch, raising=False)
    made = preferences._market_client

    def serve(request):
        state.asked.append((request.method, request.headers['host'], request.url.path, request.content))
        return state.answer(request)

    def client(orch):
        out = made(orch)
        out._resolver = lambda host, *, mode: (['93.184.216.34'], None)
        out.use_transport(lambda _target: httpx.MockTransport(serve))
        out.circuit_breaker.record_success()
        return out
    monkeypatch.setattr(preferences, '_market_client', client)
    return state


def fetch(hub, extension='northern.fjord-theme', status=200):
    answer = hub.post(f'{THEMES}/fetch', json={'extension': extension})
    assert answer.status_code == status, answer.text
    return answer.json()


@pytest.mark.parametrize(('typed', 'version'), [
    ('northern.fjord-theme', 'latest'), (' ext install northern.fjord-theme@1.4.0 ', '1.4.0'),
    ('https://marketplace.visualstudio.com/items?itemName=Northern.Fjord-Theme&ssr=false#overview', 'latest')])
def test_a_marketplace_theme_is_read_not_run_and_says_where_it_is_from(hub, market, tmp_path, monkeypatch, typed, version):
    monkeypatch.chdir(tmp_path)
    hub.get(LOOK)
    before = sorted(path.name for path in tmp_path.rglob('*'))
    found = fetch(hub, typed)
    (method, host, path, _body), = market.asked
    assert (method, host) == ('GET', 'marketplace.visualstudio.com')
    assert path.lower() == f'/_apis/public/gallery/publishers/northern/vsextensions/fjord-theme/{version}/vspackage'
    assert market.audit == ['authorize:plugin.egress']
    assert (found['extension'], found['version'], found['licence'], found['terms']) == ('northern.fjord-theme', '1.4.0', 'MIT', 'MIT. Copyright.')
    theme, = found['themes']
    assert theme['name'] == 'Fjord' and 'theme' not in theme
    hub.post(THEMES, json={'id': theme['id']})
    assert hub.get(THEMES).json()['themes'][0]['from'] == {
        'source': 'marketplace', 'extension': 'northern.fjord-theme', 'version': '1.4.0', 'licence': 'MIT'}
    assert len(market.asked) == 1, 'what is installed is what was shown, not a second answer of the Marketplace'
    assert sorted(path.name for path in tmp_path.rglob('*')) == before, 'nothing of the package is written to the disk'


def test_a_package_with_several_themes_offers_each_and_names_the_ones_it_cannot_read(hub):
    entries = [{'label': 'Fjord', 'path': './themes/fjord.json'}, {'label': '%linen%', 'path': 'themes/linen.json'},
               {'label': 'Old', 'path': './themes/old.tmTheme'}, {'label': 'Gone', 'path': './themes/gone.json'}, 'not one',
               {'label': 'Out', 'path': '../../../etc/passwd'}, {'label': 'Big', 'path': './themes/big.json'}]
    found = shown(hub, vsix({'extension/themes/linen.json': json.dumps(LINEN), 'extension/themes/old.tmTheme': '<plist/>',
                             'extension/themes/big.json': ' ' * (theme_import.THEME_LIMIT + 1)}, entries))
    assert [(theme['name'], theme['scheme']) for theme in found['themes']] == [('Fjord', 'dark'), ('linen', 'light')]
    assert [entry['name'] for entry in found['left']] == ['Old', 'Gone', 'Out', 'Big']
    assert found['source'] == 'file' and found['more'] == 0


def bomb():
    return vsix({'extension/zeros.bin': b'\0' * (101 * 1024 * 1024)})


def link():
    out = io.BytesIO(vsix())
    with zipfile.ZipFile(out, 'a') as archive:
        info = zipfile.ZipInfo('extension/themes/link.json')
        info.external_attr = (stat.S_IFLNK | 0o777) << 16
        archive.writestr(info, '/etc/passwd')
    return out.getvalue()


@pytest.mark.parametrize(('package', 'why'), [
    (bomb, 'unsafe_archive'), (link, 'unsafe_archive'), (lambda: vsix({'../../outside.json': '{}'}), 'unsafe_archive'),
    (lambda: vsix(themes=()), 'no_themes'), (lambda: vsix(contributes=[]), 'no_themes')])
def test_a_package_that_is_not_what_it_should_be_is_refused(hub, package, why):
    assert shown(hub, package(), 422) == {'error': why}


@pytest.mark.parametrize('typed', ['fjord-theme', '../../x.y', 'https://example.com/items?itemName=a.b', 'a.b/../../c', 'a.b?x=1', 'a..b',
                                   'http://marketplace.visualstudio.com/items?itemName=a.b', 'a.b@latest/../..'])
def test_only_the_name_of_an_extension_is_asked_for(hub, market, typed):
    assert fetch(hub, typed, 422) == {'error': 'bad_reference'} and market.asked == []


def test_the_marketplace_is_not_asked_when_the_kernel_says_no_and_a_file_still_works(hub, market):
    market.stopped.engage()
    assert fetch(hub, status=403) == {'error': 'egress_denied'}
    assert hub.post(f'{THEMES}/search', json={'text': 'nord'}).json() == {'error': 'egress_denied'}
    assert market.asked == []
    assert shown(hub, vsix())['themes'][0]['name'] == 'Fjord'


def test_a_hub_without_a_connection_does_not_say_that_it_is_not_allowed(hub, market, monkeypatch):
    made = preferences._market_client

    def offline(orch):
        client = made(orch)
        client._resolver = lambda host, *, mode: ([], f'DNS resolution failed for {host}')
        return client
    monkeypatch.setattr(preferences, '_market_client', offline)
    assert fetch(hub, status=502) == {'error': 'no_answer'} and market.asked == []


@pytest.mark.parametrize(('answer', 'status', 'why'), [
    (httpx.Response(404), 404, 'not_found'), (httpx.Response(302, headers={'location': 'https://example.com/x.vsix'}), 502, 'no_answer'),
    (httpx.Response(500, text='their words'), 502, 'no_answer'), (httpx.Response(200, text='<html>sign in</html>'), 422, 'not_a_theme'),
    (httpx.Response(200, content=b'x' * (theme_import.PACKAGE_LIMIT + 1)), 422, 'too_large'),
    (httpx.Response(200, content=vsix(name='another')), 422, 'other_extension')])
def test_an_answer_that_is_not_the_extension_asked_for_is_refused(hub, market, answer, status, why):
    market.answer = lambda _request: answer
    assert fetch(hub, status=status) == {'error': why}
    assert len(market.asked) == 1 and hub.get(LOOK).json()['themes'] == []


def test_a_search_names_theme_extensions_as_plain_text(hub, market):
    market.answer = lambda _request: httpx.Response(200, json={'results': [{'extensions': [
        {'publisher': {'publisherName': 'northern'}, 'extensionName': 'fjord-theme', 'displayName': 'Fjord\u202e', 'shortDescription': 'Cold\nand calm'},
        {'publisher': {'publisherName': '../x'}, 'extensionName': 'y'}]}]})
    answer = hub.post(f'{THEMES}/search', json={'text': 'fjord'})
    assert answer.json() == {'found': [{'extension': 'northern.fjord-theme', 'name': 'Fjord', 'about': 'Cold and calm'}]}
    (method, host, _path, body), = market.asked
    assert (method, host) == ('POST', 'marketplace.visualstudio.com')
    assert {'filterType': 5, 'value': 'Themes'} in json.loads(body)['filters'][0]['criteria']
    market.answer = lambda _request: httpx.Response(200, text='{"results": []}')
    assert hub.post(f'{THEMES}/search', json={'text': 'fjord'}).json() == {'error': 'no_answer'}


# ── who, and what lies beside it ───────────────────────────────────
def test_a_guest_can_choose_an_installed_theme_and_nothing_else(hub, market):
    theme = install(hub)
    other = guest()
    assert use(other, theme).status_code == 200
    for refused in (other.put(f'{THEMES}/file', content=json.dumps(LINEN)), other.post(f'{THEMES}/fetch', json={'extension': 'a.b'}),
                    other.post(f'{THEMES}/search', json={'text': 'x'}), other.post(THEMES, json={'id': theme['id']}),
                    other.delete(THEMES, params={'id': theme['id']})):
        assert refused.status_code in (401, 403), refused.text
    assert market.asked == [] and [one['id'] for one in other.get(THEMES).json()['themes']] == [theme['id']]
    assert TestClient(web.app).get(THEMES).status_code in (401, 403)


def test_an_installed_theme_and_the_owners_own_do_not_overwrite_or_remove_each_other(hub):
    fjord, linen = install(hub), install(hub, LINEN)
    own = hub.put(f'{LOOK}/theme', json={'theme': {'name': 'Mine', 'base': 'atlas'}, 'replaces': None}).json()['theme']
    assert own['schemes'] == ['dark', 'light']
    assert [one['name'] for one in hub.get(THEMES).json()['themes']] == ['Mine', 'Fjord Night', 'Linen']
    use(hub, linen)
    assert hub.delete(THEMES, params={'id': fjord['id']}).json()['theme']['id'] == linen['id'], 'another one stays in use'
    assert hub.delete(f'{LOOK}/theme', params={'id': own['id']}).json()['theme']['id'] == linen['id']
    own = hub.put(f'{LOOK}/theme', json={'theme': {'name': 'Mine', 'base': 'atlas'}, 'replaces': None}).json()
    assert own['theme']['name'] == 'Mine' and own['preferences']['own_theme'] == 'on'
    gone = hub.delete(THEMES, params={'id': linen['id']}).json()
    assert gone['theme']['name'] == 'Mine' and gone['preferences']['own_theme'] == 'on'
    use(hub, {'id': own['theme']['id']})
    assert hub.delete(f'{LOOK}/theme', params={'id': own['theme']['id']}).json()['preferences']['own_theme'] == 'off'


def test_removing_the_one_in_use_goes_to_the_last_look_and_keeps_the_owners_own_theme(hub):
    hub.put(LOOK, json={'look': 'atlas'})
    own = hub.put(f'{LOOK}/theme', json={'theme': {'name': 'Mine', 'base': 'briefing'}, 'replaces': None}).json()['theme']
    fjord = install(hub)
    use(hub, fjord)
    left = hub.delete(THEMES, params={'id': fjord['id']}).json()
    assert (left['preferences']['look'], left['preferences']['own_theme'], page()[1]['data-look']) == ('atlas', 'off', 'atlas')
    assert left['theme']['id'] == own['id'] and use(hub, own).json()['preferences']['own_theme'] == 'on'


def test_installing_twice_keeps_one_and_the_hub_says_when_it_is_full(hub):
    assert install(hub)['id'] == install(hub)['id'] and len(hub.get(THEMES).json()['themes']) == 1
    for at in range(31):
        install(hub, {'name': f'No {at}', 'colors': {'editor.background': '#101820'}})
    more = shown(hub, LINEN)['themes'][0]
    full = hub.post(THEMES, json={'id': more['id']})
    assert (full.status_code, full.json()) == (409, {'error': 'full', 'limit': 32})
    assert install(hub), 'one that is already there is no thirty-third'
    assert len(hub.get(THEMES).json()['themes']) == 32


def test_a_theme_that_was_never_shown_or_was_shown_before_a_restart_is_not_installed(hub):
    theme = shown(hub, FJORD)['themes'][0]
    assert hub.post(THEMES, json={'id': '0' * 12}).status_code == 410
    preferences._shown.clear()      # what a restart leaves of it
    assert hub.post(THEMES, json={'id': theme['id']}).status_code == 410
    assert hub.get(LOOK).json()['themes'] == []


def test_a_row_written_past_the_routes_puts_nothing_else_than_a_theme_into_the_page(hub):
    bad = {'id': 'abcdefabcdef', 'name': 'x', 'base': 'ledger', 'colours': {'dark': {'stop': '#101010'}}, 'fonts': {}, 'shape': 'theme'}
    fine = {**bad, 'id': 'abcdefabcde0', 'colours': {}}
    settings_db.put_category('appearance', {'preferences': {'own_theme': 'on', 'look': 'atlas', '_chosen': bad['id'],
                                                            '_installed': [{'theme': bad}, 'x', {'theme': 3}, {'theme': fine, 'source': 4}]}})
    seen = hub.get(LOOK).json()
    assert seen['theme'] is None and seen['preferences']['own_theme'] == 'off' and page()[1]['data-look'] == 'atlas'
    assert [one['id'] for one in hub.get(THEMES).json()['themes']] == [fine['id']]
    assert use(hub, fine).json()['preferences']['own_theme'] == 'on' and page()[1]['data-look'] == 'ledger'


def test_a_look_that_an_administrator_fixed_stays_on_the_page(hub, monkeypatch):
    theme = install(hub)
    monkeypatch.setattr(settings_db, '_pinned', lambda _category, _key, value: {**value, 'look': 'briefing'})
    assert use(hub, theme).json()['preferences']['own_theme'] == 'off'
    assert page()[1]['data-look'] == 'briefing'
