"""H663: the owner turns tips off once, and an agent that points at the page is told that nothing was shown.

What a person sees (when a tip comes, and when it does not) is frontend/src/test/tips.test.tsx.
"""
import sqlite3
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / 'agents')]
from agents import web
from agents.core import appearance, settings_db
from agents.core import pointer_tool as pt
from agents.core.canvas import CanvasStore
from agents.core.routers import canvas as canvas_route
from agents.core.tool_rpc import ToolRPCServer

PATH = '/api/preferences/appearance'
TOKEN = 'tips-test-only'
TIP = {'target': 'decisions', 'caption': 'This waits for you'}
TOUR = {'title': 'Around', 'steps': [TIP, {'target': 'console', 'caption': 'Find a page'}]}


@pytest.fixture
def hub(tmp_path, monkeypatch):
    """The real preference route and the tool as a hub registers it, on one canvas."""
    monkeypatch.setattr(settings_db, 'DB_PATH', tmp_path / 'settings.db')
    monkeypatch.setattr(settings_db, '_initialized', False)
    monkeypatch.setattr(settings_db, '_wal_set', False)
    monkeypatch.setattr(web.app, 'dependency_overrides', {})
    monkeypatch.setattr(web, 'USER_TOKEN', TOKEN)
    monkeypatch.setenv('JARVIS_USER_TOKEN', TOKEN)
    store = CanvasStore(tmp_path / 'canvas.json')
    monkeypatch.setattr(canvas_route, 'get_orch', lambda: None)
    monkeypatch.setattr(canvas_route, '_canvas_store', store)
    server = ToolRPCServer()
    pt.register_pointer_tool(server, canvas=lambda: store, posture=lambda: 'operator/owner', origin=lambda: 'generated')
    return TestClient(web.app, headers={'X-User-Token': TOKEN}), server, store


async def _point(server, args):
    reply = await server.handle({'tool': 'canvas_point', 'args': args})
    assert reply['ok'] is True, reply
    return reply['result']


async def test_the_agent_is_told_when_tips_are_off(hub):
    client, server, store = hub
    assert client.get(PATH).json()['preferences']['tips'] == 'on'          # as shipped
    assert (await _point(server, TIP))['ok'] is True
    assert client.put(PATH, json={'tips': 'off'}).json()['preferences']['tips'] == 'off'
    kept = store.list()
    for args in (TIP, TOUR):
        answer = await _point(server, args)
        assert (answer['ok'], answer['reason']) == (False, 'tips_off')
        assert 'nothing was shown' in answer['detail']
    assert store.list() == kept
    client.put(PATH, json={'tips': 'on'})
    assert (await _point(server, TOUR))['ok'] is True


async def test_a_setting_that_cannot_be_read_is_never_answered_with_shown(hub, monkeypatch):
    _client, server, store = hub

    def fail():
        raise sqlite3.OperationalError('private storage path')

    monkeypatch.setattr(settings_db, 'get_conn', fail)
    answer = await _point(server, TIP)
    assert (answer['ok'], answer['reason']) == (False, 'tips_unknown')
    assert 'nothing was shown' in answer['detail'] and 'private' not in str(answer)
    assert store.list() == []


async def test_a_success_says_that_the_tip_waits_for_a_quiet_moment(hub):
    _client, server, _store = hub
    said = (await _point(server, TIP))['shown']
    assert 'waits' in said and 'not busy' in said and 'ten minutes' in said


def test_a_program_that_posts_a_tip_itself_is_refused_too(hub):
    client, _server, store = hub
    body = {'type': 'tip', 'payload': TIP}
    assert client.post('/api/canvas/post', json=body).status_code == 200
    client.put(PATH, json={'tips': 'off'})
    for kind, payload in (('tip', TIP), ('tour', TOUR)):
        refused = client.post('/api/canvas/post', json={'type': kind, 'payload': payload})
        assert (refused.status_code, refused.json()['reason']) == (409, 'tips_off')
    assert client.post('/api/canvas/post', json={'type': 'text', 'payload': {'body': 'a note'}}).status_code == 200
    assert [element['type'] for element in store.list()] == ['text', 'tip']


def test_another_value_keeps_tips_as_shipped_and_a_look_leaves_them_alone(hub):
    client, _server, _store = hub
    client.put(PATH, json={'tips': 'off'})
    assert client.put(PATH, json={'look': 'atlas'}).json()['preferences']['tips'] == 'off'
    assert client.put(PATH, json={'tips': 'sometimes'}).json()['preferences']['tips'] == 'on'
    assert appearance.OPTIONS['tips'] == ('on', 'off')
