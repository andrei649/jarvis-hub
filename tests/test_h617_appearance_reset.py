"""H617: back to Nerva's own look in one step, also where an administrator set a part of it."""
import os
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / 'agents')]
from agents import web
from agents.core import env_config, managed_scope, settings_db

PATH = '/api/preferences/appearance'
TOKEN = 'appearance-reset-test-only'
#: What "Reset the look" of the page sends (frontend/src/appearance.ts): every look choice, not the language.
RESET = {'font': 'theme', 'accent': 'cyan', 'look': 'ledger', 'scheme': 'dark', 'density': 'normal', 'layout': 'standard',
         'motion': 'system', 'scanline': 'on', 'dotgrid': 'off', 'own_theme': 'off'}


@pytest.fixture
def hub(tmp_path, monkeypatch):
    """A client of the real route, and the folder where an administrator pins settings."""
    monkeypatch.setattr(settings_db, 'DB_PATH', tmp_path / 'settings.db')
    monkeypatch.setattr(settings_db, '_initialized', False)
    monkeypatch.setattr(settings_db, '_wal_set', False)
    monkeypatch.setattr(settings_db, '_LAST_VALID_PIN', {})
    monkeypatch.setattr(web.app, 'dependency_overrides', {})
    monkeypatch.setattr(web, 'USER_TOKEN', TOKEN)
    monkeypatch.setenv('JARVIS_USER_TOKEN', TOKEN)
    directory = tmp_path / 'etc-nerva'
    directory.mkdir()
    monkeypatch.setenv('NERVA_MANAGED_DIR', str(directory))
    monkeypatch.delenv('JARVIS_MANAGED_DIR', raising=False)
    monkeypatch.setattr(managed_scope, '_TRUST_ANY_OWNER_FOR_TESTS', True)
    saved = env_config.pinned_environment()
    managed_scope.invalidate()
    yield TestClient(web.app, headers={'X-User-Token': TOKEN}), directory
    env_config.pin_environment(saved)
    managed_scope.invalidate()
    os.environ.pop('JARVIS_MANAGED_DIR', None)


def _pin(directory: Path, **choices: str) -> None:
    lines = ''.join(f'    {key}: "{value}"\n' for key, value in choices.items())
    (directory / 'config.yaml').write_text('appearance:\n  preferences:\n' + lines, encoding='utf-8')
    managed_scope.invalidate()


def test_a_reset_reaches_every_browser_and_keeps_the_language_and_the_owners_theme(hub):
    client, _directory = hub
    theme = {'name': 'Harbour', 'base': 'atlas', 'colours': {'dark': {'bg': '#101820'}}}
    made = client.put(PATH + '/theme', json={'theme': theme, 'replaces': None})
    assert made.status_code == 200, made.text
    changed = {'lang': 'ro', 'font': 'system-mono', 'density': 'compact', 'scheme': 'light', 'layout': 'wide',
               'accent': 'violet', 'motion': 'calm', 'scanline': 'off', 'dotgrid': 'on'}
    before = client.put(PATH, json=changed).json()
    assert before['preferences'] == {**before['preferences'], **changed, 'own_theme': 'on'}

    assert client.put(PATH, json={**RESET, '_revision': before['revision']}).status_code == 200

    other = TestClient(web.app, headers={'X-User-Token': TOKEN})
    after = other.get(PATH).json()
    assert after['preferences'] == {**after['preferences'], **RESET, 'lang': 'ro'}
    assert [kept['name'] for kept in after['themes']] == ['Harbour']        # still there to use again
    page = other.get('/v2').text
    assert 'data-look="ledger"' in page and 'data-font="theme"' in page and 'data-density="normal"' in page


def test_a_page_is_told_which_choices_an_administrator_made(hub):
    client, directory = hub
    assert client.get(PATH).json()['pinned'] == []
    _pin(directory, font='system-serif', look='atlas')
    assert client.get(PATH).json()['pinned'] == ['font', 'look']


def test_a_reset_works_beside_a_choice_of_an_administrator(hub):
    client, directory = hub
    client.put(PATH, json={'look': 'graphite', 'font': 'system-mono', 'density': 'compact'})
    _pin(directory, font='system-serif')
    rest = {key: value for key, value in RESET.items() if key != 'font'}

    answer = client.put(PATH, json=rest)
    assert answer.status_code == 200, answer.text
    assert answer.json()['preferences'] == {**answer.json()['preferences'], **rest, 'font': 'system-serif'}

    (directory / 'config.yaml').unlink()
    managed_scope.invalidate()
    assert client.get(PATH).json()['preferences']['font'] == 'system-mono'    # what the owner had chosen before


@pytest.mark.parametrize('stored', [{}, {'font': 'system-mono'}])
def test_a_pinned_choice_is_still_refused_whatever_was_chosen_before(hub, stored):
    client, directory = hub
    if stored:
        client.put(PATH, json=stored)
    _pin(directory, font='system-serif')
    for wanted in ('jetbrains-mono', 'system-mono', 'theme'):
        refused = client.put(PATH, json={'font': wanted, 'density': 'compact'})
        assert (refused.status_code, refused.json()['error']) == (409, 'managed')
    assert client.get(PATH).json()['preferences']['density'] == 'normal'      # nothing of the refused write was kept
    assert client.put(PATH, json={'font': 'system-serif', 'density': 'comfy'}).status_code == 200
