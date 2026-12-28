"""H135 narrow user preference surface over an isolated real Settings DB."""
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / 'agents')]
from agents import web
from agents.core import settings_db

PATH = '/api/preferences/appearance'
TOKEN = 'appearance-test-only'


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(settings_db, 'DB_PATH', tmp_path / 'settings.db')
    monkeypatch.setattr(settings_db, '_initialized', False)
    monkeypatch.setattr(settings_db, '_wal_set', False)
    monkeypatch.setattr(web.app, 'dependency_overrides', {})
    monkeypatch.setattr(web, 'USER_TOKEN', TOKEN)
    monkeypatch.setenv('JARVIS_USER_TOKEN', TOKEN)
    return TestClient(web.app, headers={'X-User-Token': TOKEN})


def test_new_instance_defaults_are_not_an_explicit_motion_override(client):
    response = client.get(PATH)
    assert response.status_code == 200
    # Theme contract v1: a new instance lands on Ledger, dark.
    assert response.json() == {'revision': '0', 'sequence': 0, 'configured': False, 'theme': None, 'themes': [], 'pinned': [], 'preferences': {
        'accent': 'cyan', 'look': 'ledger', 'scheme': 'dark', 'density': 'normal', 'layout': 'standard',
        'motion': 'system', 'scanline': 'on', 'dotgrid': 'off', 'font': 'theme', 'lang': 'en', 'own_theme': 'off', 'tips': 'on'}}
    assert 'no-store' in response.headers['cache-control']


def test_explicit_choice_persists_for_a_fresh_client(client):
    saved = client.put(PATH, json={'accent': 'amber', 'density': 'compact'})
    assert saved.status_code == 200
    fresh = TestClient(web.app, headers={'X-User-Token': TOKEN}).get(PATH).json()
    assert fresh['preferences']['accent'] == 'amber'
    assert fresh['preferences']['density'] == 'compact'
    assert fresh['preferences']['motion'] == 'system'
    assert fresh['configured'] is True


def test_guard_denies_read_and_write_without_user_token(client):
    for method in ('get', 'put'):
        response = getattr(client, method)(PATH, headers={'X-User-Token': ''})
        assert response.status_code == 401


def test_unknown_values_coerce_but_unknown_keys_cannot_write_other_settings(client):
    assert client.put(PATH, json={'accent': 'stale-theme'}).status_code == 200
    assert client.get(PATH).json()['preferences']['accent'] == 'cyan'
    response = client.put(PATH, json={'cloud_fallback': 'always'})
    assert response.status_code == 422
    assert settings_db.get_value('llm', 'cloud_fallback') == 'on-demand'


def test_partial_updates_preserve_other_choices_and_motion_default(client):
    client.put(PATH, json={'accent':'violet', 'look':'graphite'})
    response = client.put(PATH, json={'density':'comfy'}).json()
    assert response['preferences']['accent'] == 'violet'
    assert response['preferences']['look'] == 'graphite'
    assert response['preferences']['motion'] == 'system'
    assert response['preferences']['density'] == 'comfy'


@pytest.mark.parametrize('body', [{'accent':'x'*33}, {'look':{'css':'body{}'}}, {'preferences':{'accent':'amber'}}, {'motion': True}])
def test_malformed_or_oversized_fields_are_refused(client, body):
    assert client.put(PATH, json=body).status_code == 422
    assert client.get(PATH).json()['configured'] is False


def test_stale_stored_document_cannot_expose_arbitrary_config(client):
    settings_db.put_category('appearance', {'preferences':{'accent':'retired', 'custom_css':'body{display:none}', 'motion':'lively'}})
    body = client.get(PATH).json()
    assert body['preferences']['accent'] == 'cyan'
    assert body['preferences']['motion'] == 'lively'
    assert 'custom_css' not in body['preferences']


def test_db_failure_is_unavailable_not_fake_default_success(client, monkeypatch):
    import sqlite3
    def fail():
        raise sqlite3.OperationalError('private storage path')
    monkeypatch.setattr(settings_db, 'get_conn', fail)
    for response in [client.get(PATH), client.put(PATH, json={'accent':'amber'})]:
        assert response.status_code == 503
        assert response.json() == {'error':'appearance preferences unavailable'}
        assert 'private storage path' not in response.text


def test_concurrent_partial_updates_keep_both_devices_choices(client):
    from concurrent.futures import ThreadPoolExecutor

    from agents.core.appearance import update_appearance
    client.get(PATH)
    with ThreadPoolExecutor(max_workers=2) as pool:
        for _ in range(8):
            responses = list(pool.map(update_appearance, [{'accent':'violet'}, {'look':'graphite'}]))
            assert all(response['configured'] for response in responses)
    prefs = client.get(PATH).json()['preferences']
    assert prefs['accent'] == 'violet' and prefs['look'] == 'graphite'


def test_stale_revision_cannot_overwrite_an_acknowledged_newer_choice(client):
    revision = client.get(PATH).json()['revision']
    saved = client.put(PATH, json={'accent': 'violet', '_revision': revision})
    assert saved.status_code == 200
    stale = client.put(PATH, json={'accent': 'amber', '_revision': revision})
    assert stale.status_code == 409
    assert client.get(PATH).json()['preferences']['accent'] == 'violet'
    assert client.put(PATH, json={'look': 'graphite', '_revision': saved.json()['revision']}).status_code == 200


@pytest.mark.parametrize('font', ['theme', 'system-sans', 'system-serif', 'system-mono', 'jetbrains-mono'])
def test_font_choices_persist_without_changing_other_axes(client, font):
    client.put(PATH, json={'accent': 'violet', 'motion': 'system'})
    saved = client.put(PATH, json={'font': font})
    assert saved.status_code == 200
    prefs = client.get(PATH).json()['preferences']
    assert prefs['font'] == font and prefs['accent'] == 'violet'
    client.put(PATH, json={'look': 'graphite'})
    assert client.get(PATH).json()['preferences']['font'] == font


def test_stale_font_coerces_and_cas_protects_new_choice(client):
    first = client.get(PATH).json()
    assert first['preferences']['font'] == 'theme'
    saved = client.put(PATH, json={'font': 'system-serif', '_revision': first['revision']}).json()
    assert client.put(PATH, json={'font': 'system-mono', '_revision': first['revision']}).status_code == 409
    assert client.get(PATH).json()['preferences']['font'] == 'system-serif'
    assert client.put(PATH, json={'font': 'url(https://example.com/font)', '_revision': saved['revision']}).json()['preferences']['font'] == 'theme'


@pytest.mark.parametrize('look', ['ledger', 'presence', 'briefing', 'workbench', 'threshold', 'console', 'atlas', 'obsidian', 'graphite'])
def test_every_theme_round_trips_for_a_fresh_client(client, look):
    assert client.put(PATH, json={'look': look}).status_code == 200
    fresh = TestClient(web.app, headers={'X-User-Token': TOKEN}).get(PATH).json()
    assert fresh['preferences']['look'] == look
    assert fresh['configured'] is True


def test_a_retired_or_unknown_look_coerces_to_the_default_theme(client):
    assert client.put(PATH, json={'look': 'paper-ii'}).json()['preferences']['look'] == 'ledger'
    settings_db.put_category('appearance', {'preferences': {'look': 'cobalt', 'accent': 'amber'}})
    body = client.get(PATH).json()['preferences']
    assert body['look'] == 'ledger' and body['accent'] == 'amber'


def test_an_explicit_classic_choice_is_kept_and_not_migrated(client):
    # Only the browser cache migrates an old default; a stored server choice of obsidian is the owner's.
    settings_db.put_category('appearance', {'preferences': {'look': 'obsidian'}})
    assert client.get(PATH).json()['preferences']['look'] == 'obsidian'


@pytest.mark.parametrize('scheme', ['dark', 'light', 'system'])
def test_scheme_is_accepted_and_persists_without_changing_other_axes(client, scheme):
    client.put(PATH, json={'look': 'atlas', 'accent': 'violet'})
    saved = client.put(PATH, json={'scheme': scheme})
    assert saved.status_code == 200
    prefs = TestClient(web.app, headers={'X-User-Token': TOKEN}).get(PATH).json()['preferences']
    assert prefs['scheme'] == scheme and prefs['look'] == 'atlas' and prefs['accent'] == 'violet'


def test_unknown_scheme_coerces_to_dark_and_a_missing_one_reads_as_dark(client):
    client.put(PATH, json={'look': 'briefing'})
    assert client.get(PATH).json()['preferences']['scheme'] == 'dark'   # stored document without a scheme
    assert client.put(PATH, json={'scheme': 'sepia'}).json()['preferences']['scheme'] == 'dark'
    assert client.get(PATH).json()['preferences']['scheme'] == 'dark'
    assert client.put(PATH, json={'scheme': 'x' * 33}).status_code == 422
    assert client.put(PATH, json={'scheme': {'css': 'body{}'}}).status_code == 422


def test_scheme_is_protected_by_the_revision_like_every_other_field(client):
    first = client.get(PATH).json()
    saved = client.put(PATH, json={'scheme': 'light', '_revision': first['revision']})
    assert saved.status_code == 200
    assert client.put(PATH, json={'scheme': 'system', '_revision': first['revision']}).status_code == 409
    assert client.get(PATH).json()['preferences']['scheme'] == 'light'


def test_language_is_an_appearance_preference_limited_to_translated_codes(client):
    # H221: the HUD language syncs with the other display choices; an untranslated
    # code coerces to the default instead of leaving the HUD without strings.
    assert client.put(PATH, json={'lang': 'ro'}).status_code == 200
    fresh = TestClient(web.app, headers={'X-User-Token': TOKEN}).get(PATH).json()
    assert fresh['preferences']['lang'] == 'ro'
    assert client.put(PATH, json={'lang': 'xx'}).status_code == 200
    assert client.get(PATH).json()['preferences']['lang'] == 'en'
