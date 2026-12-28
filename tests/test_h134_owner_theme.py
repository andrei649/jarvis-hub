"""H134: the owner's theme and layout are in the page the hub sends, from its first byte.

Everything goes through the real app: the preference routes over an isolated settings database,
and the pages `/` and `/v2/...` a browser opens. What a browser then draws, frame by frame, is
frontend/e2e/appearance.spec.ts and frontend/src/test/first-look.test.ts.
"""
import html
import json
import re
import sqlite3
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / 'agents')]
from agents import web
from agents.core import owner_theme, settings_db

PREFERENCES = '/api/preferences/appearance'
THEME = '/api/preferences/appearance/theme'
TOKEN = 'owner-theme-test-only'
PAPER = {'name': 'Harbour', 'base': 'ledger', 'shape': 'soft', 'fonts': {'ui': 'system-sans', 'title': 'space-grotesk'},
         'colours': {'light': {'bg': '#F2F6FB', 'text': '#0b1420'}, 'dark': {'bg': '#0a1018'}}}


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(settings_db, 'DB_PATH', tmp_path / 'settings.db')
    monkeypatch.setattr(settings_db, '_initialized', False)
    monkeypatch.setattr(settings_db, '_wal_set', False)
    monkeypatch.setattr(web.app, 'dependency_overrides', {})
    monkeypatch.setattr(web, 'USER_TOKEN', TOKEN)
    monkeypatch.setenv('JARVIS_USER_TOKEN', TOKEN)
    monkeypatch.delenv('JARVIS_HUD', raising=False)
    return TestClient(web.app, headers={'X-User-Token': TOKEN})


def save(client, theme=PAPER, replaces=None):
    return client.put(THEME, json={'theme': theme, 'replaces': replaces})


def shell(path='/'):
    """The page as a browser that has never been here gets it: no storage, no sign-in."""
    response = TestClient(web.app).get(path)
    assert response.status_code == 200
    return response.text


def root_of(page):
    return dict(re.findall(r'([\w-]+)="([^"]*)"', re.search(r'<html\b[^>]*>', page)[0]))


def start_of(page):
    return json.loads(html.unescape(re.search(r'<meta name="nerva-appearance" content="([^"]*)"', page)[1]))


@pytest.mark.parametrize('path', ['/', '/v2', '/v2/console/appearance'])
def test_a_browser_that_was_never_here_gets_the_owners_theme_and_layout_in_the_page_itself(client, path):
    client.put(PREFERENCES, json={'scheme': 'light', 'layout': 'wide', 'density': 'compact', 'font': 'theme', 'motion': 'calm'})
    saved = save(client).json()
    page = shell(path)
    root = root_of(page)
    assert (root['data-look'], root['data-scheme'], root['data-layout'], root['data-density'], root['data-motion']) == (
        'ledger', 'light', 'wide', 'compact', 'calm')
    assert root['data-own-theme'] == saved['theme']['id'] and root['style'] == 'color-scheme:light'
    style = re.search(r'<style id="nerva-own-theme-sent">([^<]*)</style>', page)[1]
    assert style == saved['theme']['css']
    assert f'[data-own-theme="{saved["theme"]["id"]}"][data-scheme="light"]{{--n-bg:#f2f6fb;--n-text:#0b1420;}}' in style
    assert '<meta name="theme-color" content="#f2f6fb" />' in page
    # before the page's own stylesheet and program, so nothing can be drawn without them
    assert page.index(style) < page.index('rel="stylesheet"') and page.index('nerva-appearance') < page.index('type="module"')


@pytest.mark.parametrize(('look', 'scheme', 'shown', 'ground'), [
    ('briefing', 'light', 'light', None), ('atlas', 'dark', 'dark', None),
    ('obsidian', 'light', 'dark', '#04070e'), ('graphite', 'system', 'dark', '#0b0d11'), ('briefing', 'system', 'light', None)])
def test_a_built_in_look_is_in_the_page_too_in_a_scheme_it_has(client, look, scheme, shown, ground):
    client.put(PREFERENCES, json={'look': look, 'scheme': scheme})
    page = shell()
    assert (root_of(page)['data-look'], root_of(page)['data-scheme']) == (look, shown)
    assert 'data-own-theme' not in root_of(page)
    assert f'<meta name="theme-color" content="{ground or owner_theme.looks()[look][shown]["bg"]}" />' in page
    # `system` is left for the browser to answer, with what it needs to do so
    assert start_of(page)['paint']['scheme'] == scheme and start_of(page)['paint']['fallback'] in ('light', 'dark')


def test_a_change_made_elsewhere_is_in_the_next_page_and_counts_as_newer(client):
    first = start_of(shell())
    assert first['configured'] is False and first['sequence'] == 0
    save(client)
    second = start_of(shell())
    client.put(PREFERENCES, json={'layout': 'centred'})
    third = shell()
    assert root_of(third)['data-layout'] == 'centred'
    assert first['sequence'] < second['sequence'] < start_of(third)['sequence']


def test_the_page_before_sign_in_names_neither_the_theme_nor_one_that_is_not_on_screen(client):
    saved = save(client).json()
    assert saved['theme']['name'] == 'Harbour'
    assert 'Harbour' not in shell()
    client.put(PREFERENCES, json={'look': 'atlas'})
    page = shell()
    assert root_of(page)['data-look'] == 'atlas' and saved['theme']['id'] not in page


HOSTILE = ['#fff;}body{display:none', '#ffffff}</style><script>alert(1)</script>', 'url(https://example.com/x)', 'var(--n-stop)',
           'red', '#fff', '#ffffff80', '#ffffff\n', ' #ffffff', '#fffff\u0665', '', None, 7, {'x': '#ffffff'}, ['#ffffff']]


@pytest.mark.parametrize('value', HOSTILE)
def test_a_theme_value_can_never_leave_its_css_declaration(client, value):
    before = shell()
    assert save(client, {**PAPER, 'colours': {'dark': {'bg': value}}}).status_code == 422
    assert shell() == before
    # and not when it is already in the database, whoever wrote it there
    settings_db.put_category('appearance', {'preferences': {'own_theme': 'on', 'look': 'atlas', '_theme': {
        'id': '0123456789ab', **PAPER, 'colours': {'dark': {'bg': value}}}}})
    page = shell()
    assert re.search(r'<style id="nerva-own-theme-sent">(.*?)</style>', page, re.S)[1] == ''
    assert root_of(page)['data-look'] == 'atlas' and 'data-own-theme' not in root_of(page)


@pytest.mark.parametrize('change', [
    {'name': ''}, {'name': '  '}, {'name': 'x' * 41}, {'name': 'a\u202eb'}, {'name': 'a\u200bb'}, {'name': 'a\x00b'},
    {'base': 'obsidian'}, {'base': 'nope'}, {'base': '../ledger'}, {'shape': '4px'}, {'fonts': {'ui': 'url(x)'}}, {'fonts': {'mono': 'barlow'}},
    {'colours': {'sepia': {}}}, {'colours': {'dark': {'accent': '#ffffff'}}}, {'colours': {'dark': {'stop': '#101010'}}},
    {'colours': {'dark': {'bad': '#ffffff'}}}, {'colours': {'dark': {'bg;}': '#ffffff'}}}, {'css': 'body{}'}, {'assets': {}}])
def test_only_the_offered_fields_roles_and_choices_make_a_theme(client, change):
    # accent, stop and the states carry meaning (a signature, a danger), so they are not offered
    assert save(client, {**PAPER, **change}).status_code == 422
    assert client.get(PREFERENCES).json()['theme'] is None


def test_a_theme_that_would_hide_words_or_the_stop_is_refused_with_the_pair_and_the_contrast(client):
    refused = save(client, {**PAPER, 'colours': {'dark': {'bg': '#d8410a', 'text': '#c8c8c8'}}})
    assert refused.status_code == 422
    problems = refused.json()['problems']
    assert {'kind': 'contrast', 'scheme': 'dark', 'role': 'text', 'on': 'bg', 'ratio': pytest.approx(2.5, abs=.5), 'needs': 4.5} in problems
    assert any(p['role'] == 'stop' and p['on'] == 'bg' for p in problems)
    assert client.get(PREFERENCES).json()['preferences']['own_theme'] == 'off'


def test_an_ordinary_button_cannot_be_made_to_look_like_the_signature(client):
    seal = owner_theme.looks()['ledger']['dark']['accent']
    refused = save(client, {**PAPER, 'colours': {'dark': {'primary': seal, 'on-primary': '#0a0a0a'}}})
    assert {'kind': 'alike', 'scheme': 'dark', 'role': 'primary', 'on': 'accent'} in refused.json()['problems']
    # nor through the words, whose colour Console's buttons take
    seal = owner_theme.looks()['console']['dark']['accent']
    refused = save(client, {'name': 'Mine', 'base': 'console', 'colours': {'dark': {'text': seal}}})
    assert refused.status_code == 422
    assert {'kind': 'alike', 'scheme': 'dark', 'role': 'primary', 'on': 'accent'} in refused.json()['problems']


def test_every_offered_start_makes_a_theme_as_it_is(client):
    kept = None
    for base in client.get(THEME).json()['catalogue']['bases']:
        saved = save(client, {'name': 'Mine', 'base': base}, kept)
        assert saved.status_code == 200, (base, saved.json())
        kept = saved.json()['theme']['id']
        assert root_of(shell())['data-look'] == base


def test_leaving_the_theme_keeps_it_and_deleting_it_brings_the_earlier_look_back(client):
    client.put(PREFERENCES, json={'look': 'console'})
    saved = save(client).json()
    assert root_of(shell())['data-look'] == 'ledger'            # the look the theme starts from
    # an older client that knows no such theme chooses a look
    assert client.put(PREFERENCES, json={'look': 'atlas'}).json()['preferences']['own_theme'] == 'off'
    assert client.put(PREFERENCES, json={'own_theme': 'on'}).json()['theme']['id'] == saved['theme']['id']
    assert client.delete(THEME, params={'id': 'ffffffffffff'}).status_code == 409
    gone = client.delete(THEME, params={'id': saved['theme']['id']}).json()
    assert gone['theme'] is None and gone['preferences']['look'] == 'atlas' and gone['preferences']['own_theme'] == 'off'
    assert root_of(shell())['data-look'] == 'atlas'
    assert client.put(PREFERENCES, json={'own_theme': 'on'}).json()['preferences']['own_theme'] == 'off'    # there is none


def test_two_windows_editing_the_theme_cannot_overwrite_each_other(client):
    first = save(client).json()['theme']['id']
    second = save(client, {**PAPER, 'name': 'Second'}, first)
    assert second.status_code == 200
    late = save(client, {**PAPER, 'name': 'Late'}, first)
    assert late.status_code == 409 and save(client, PAPER, None).status_code == 409
    assert client.get(THEME).json()['theme']['name'] == 'Second'
    # a change of another setting in between is not a conflict, and keeps the theme
    client.put(PREFERENCES, json={'density': 'comfy'})
    assert save(client, {**PAPER, 'name': 'Third'}, second.json()['theme']['id']).json()['preferences']['density'] == 'comfy'


def test_a_theme_that_an_update_made_unreadable_is_kept_for_repair_and_not_shown(client, monkeypatch):
    saved = save(client).json()['theme']['id']
    looks = json.loads(json.dumps(owner_theme.looks()))
    looks['ledger']['dark']['text'] = '#20242a'
    monkeypatch.setattr(owner_theme, 'looks', lambda: looks)
    assert 'data-own-theme' not in root_of(shell())
    client.put(PREFERENCES, json={'density': 'compact'})        # a write in between does not lose it
    kept = client.get(THEME).json()
    assert kept['theme']['id'] == saved and any(p['role'] == 'text' for p in kept['problems'])
    repaired = save(client, {**PAPER, 'colours': {'dark': {'bg': '#0a1018', 'text': '#e8edf2'}}}, saved)
    assert repaired.status_code == 200 and root_of(shell())['data-own-theme'] == repaired.json()['theme']['id']


def test_a_look_fixed_by_the_administrator_stays_on_screen(client, monkeypatch):
    save(client)
    pinned = settings_db._pinned
    monkeypatch.setattr(settings_db, '_pinned', lambda category, key, value: {**value, 'look': 'workbench'}
                        if (category, key) == ('appearance', 'preferences') else pinned(category, key, value))
    page = shell()
    assert root_of(page)['data-look'] == 'workbench' and 'data-own-theme' not in root_of(page)
    assert client.get(PREFERENCES).json()['preferences']['own_theme'] == 'off'


def test_the_page_opens_in_its_built_look_when_the_settings_cannot_be_read(client, monkeypatch):
    save(client)

    def broken():
        raise sqlite3.OperationalError('database is locked')
    monkeypatch.setattr(settings_db, 'get_conn', broken)
    page = shell()
    assert root_of(page)['data-look'] == 'ledger' and '<meta name="nerva-appearance"' not in page
    assert client.get(THEME).status_code == 503 and save(client).status_code == 503


def test_the_theme_routes_ask_for_the_users_key(client):
    stranger = TestClient(web.app)
    assert stranger.get(THEME).status_code == 401
    assert save(stranger).status_code == 401
    assert stranger.delete(THEME, params={'id': '0123456789ab'}).status_code == 401


def test_the_looks_the_hub_knows_are_those_of_the_stylesheets():
    from scripts import gen_appearance_bases as bases

    assert bases.main(['--check']) == 0
    faces = ''.join((ROOT / 'frontend/src' / name).read_text(encoding='utf-8') for name in ('theme/fonts.css', 'styles.css'))
    served = set(re.findall(r"@font-face\s*\{\s*font-family:\s*['\"]([^'\"]+)", faces))
    named = {re.match(r'"([^"]+)"', stack)[1] for key, (_kind, _name, stack) in owner_theme.FONTS.items() if not key.startswith('system-')}
    assert named <= served, 'a face in the list is one the hub serves itself'
