"""Governed direct command through real SSE runner; no LLM/server/network."""
import json
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from agents import web
from agents.core import session_transition as transition
from agents.core.checkpoint import CheckpointManager
from agents.core.commands import Principal
from agents.core.orchestrator import Orchestrator


class CommandOrch:
    def __init__(self, mode='success'):
        self.session_id = self._session_id_default = 'global-existing'
        self.mode = mode
        self.memory = SimpleNamespace(conversation=SimpleNamespace(instances={}))
        self.created = 0

    @asynccontextmanager
    async def turn_lease(self, session_id=None):
        yield self.mode != 'busy'

    async def _slash_access_denial(self, command):
        return None

    async def new_session(self, requested):
        if self.mode == 'failed':
            raise OSError('fixture unavailable')
        self.created += 1
        self.session_id = 'global-existing' if self.mode == 'same' else 'fresh-session'
        return self.session_id

    async def handle_input_stream(self, message, **kwargs):
        result = await Orchestrator._direct_session_command(self, message, 'web', None)
        if self.mode == 'concurrent':
            self.session_id = 'another-global'
        return result


async def events(orch, *, admin=True, message='/new', refused=None):
    return [json.loads(chunk.removeprefix('data: ').strip())
            async for chunk in web._chat_event_stream(orch, message, 'jarvis', None,
                principal=Principal(channel='web', admin=admin), refused=refused)]


@pytest.mark.asyncio
async def test_successful_governed_new_has_exact_marker(monkeypatch):
    from agents.core import session_loops
    monkeypatch.setattr(session_loops, 'migrate_session', lambda *args: None)
    orch = CommandOrch()
    final = (await events(orch))[-1]
    assert final['session_id'] == 'fresh-session'
    assert final['session_transition'] == {'command': 'new', 'session_id': 'fresh-session'}
    assert orch.created == 1


@pytest.mark.asyncio
@pytest.mark.parametrize('mode,admin', [('success', False), ('busy', True), ('failed', True), ('same', True), ('concurrent', True)])
async def test_refused_or_unconfirmed_new_has_no_proof(monkeypatch, mode, admin):
    from agents.core import session_loops
    monkeypatch.setattr(session_loops, 'migrate_session', lambda *args: None)
    orch = CommandOrch(mode)
    final = (await events(orch, admin=admin))[-1]
    assert 'session_transition' not in final
    if not admin or mode == 'busy':
        assert orch.created == 0
    # Existing global ID differs from the mobile's gone ID but is not creation proof.
    assert final['session_id'] != 'gone'


@pytest.mark.asyncio
async def test_failure_after_new_session_does_not_publish_partial_success(monkeypatch):
    from agents.core import session_loops
    def fail(*args):
        raise ValueError('migration failed')
    monkeypatch.setattr(session_loops, 'migrate_session', fail)
    orch = CommandOrch()
    final = (await events(orch))[-1]
    assert orch.created == 1
    assert 'session_transition' not in final


@pytest.mark.asyncio
async def test_early_busy_refusal_has_no_proof():
    orch = CommandOrch()
    final = (await events(orch, refused='busy'))[-1]
    assert orch.created == 0
    assert 'session_transition' not in final


@pytest.mark.asyncio
async def test_reset_does_not_earn_new_marker(monkeypatch):
    from agents.core import session_loops
    monkeypatch.setattr(session_loops, 'migrate_session', lambda *args: None)
    final = (await events(CommandOrch(), message='/reset'))[-1]
    assert 'session_transition' not in final


@pytest.mark.asyncio
@pytest.mark.parametrize('command', ['/new', '/reset', '/undo'])
@pytest.mark.parametrize('replace_after_creation', [False, True])
async def test_direct_command_end_carries_its_created_instance(monkeypatch, command, replace_after_creation):
    from agents.core import session_loops
    orch = CommandOrch()
    orch.checkpoints = CheckpointManager(':memory:')
    orch.checkpoints.initialize()
    orch.checkpoints.create_session_record('global-existing')
    orch.memory.get_history = AsyncMock(return_value=[{'role': 'user', 'content': 'undo me'}])
    original_new = orch.new_session
    created = []

    async def create(requested):
        sid = await original_new(requested)
        orch.checkpoints.create_session_record(sid)
        from agents.core.session_continuation import current_instance
        instance = current_instance(orch.checkpoints, sid)
        created.append(instance)
        transition.capture_created_session(sid, instance)
        return sid

    def migrate(*args):
        if replace_after_creation:
            with orch.checkpoints._lock, orch.checkpoints._conn:
                orch.checkpoints._conn.execute(
                    "UPDATE sessions SET instance_id = 'replacement' WHERE id = 'fresh-session'")
                orch.checkpoints._conn.execute(
                    "UPDATE session_history_instances SET instance_id = 'replacement' WHERE session_id = 'fresh-session'")

    monkeypatch.setattr(session_loops, 'migrate_session', migrate)
    orch.new_session = create
    try:
        final = (await events(orch, message=command))[-1]
        instance = orch.checkpoints._conn.execute(
            "SELECT instance_id FROM sessions WHERE id='fresh-session'").fetchone()[0]
        assert final['session_id'] == 'fresh-session'
        assert final['session_instance'] == created[0]
        if replace_after_creation:
            assert instance != created[0]
        assert ('session_transition' in final) is (command == '/new')
    finally:
        orch.checkpoints.close()


def test_invalid_ids_and_closed_scope_cannot_record_proof():
    sink, token = transition.open_session_transition()
    try:
        transition.record_new_session('old', 'invalid/id')
        assert sink.finish('invalid/id') is None
        transition.record_new_session('old', 'fresh')
        assert sink.finish('fresh') is None
    finally:
        transition.reset_session_transition(token)


@pytest.mark.asyncio
async def test_concurrent_streams_do_not_share_creation_proof(monkeypatch):
    import asyncio

    from agents.core import session_loops
    monkeypatch.setattr(session_loops, 'migrate_session', lambda *args: None)
    good, refused = await asyncio.gather(events(CommandOrch()), events(CommandOrch(), admin=False))
    assert good[-1]['session_transition']['session_id'] == 'fresh-session'
    assert 'session_transition' not in refused[-1]
