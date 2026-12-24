"""H426 — stopping the hub drains long-term memory writes: bounded, durable and accounted for.

With automatic turn indexing on (``MEMORY_EMBED_TURNS``) every saved turn is embedded and
stored for recall in the background, oldest first (H428). Hermes gives its queued memory
writes a bounded chance to land when it stops, rejects any submitted after the drain began,
and logs how many it abandoned (``shutdown_drain_state``). The hub's stop waited up to 5 s
and then said only "the rest are dropped": nothing said how many turns recall would miss,
and a turn embedding queued after that wait was still written, after the drain.

These tests drive ``Orchestrator.stop_channels`` with a real ``MemoryManager`` on the
profile's SQLite store, and read the store back as a fresh process would after a restart.
"""
from __future__ import annotations

import asyncio
import logging
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

repo_root = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(repo_root))
sys.path.insert(0, str(repo_root / "agents"))

from agents.core import lifecycle_budget, paths  # noqa: E402
from agents.core.ingestion.embedder import EMBEDDING_DIM, clear_process_cache  # noqa: E402
from agents.core.memory.manager import MemoryManager  # noqa: E402


@pytest.fixture
def profile(tmp_path, monkeypatch):
    root = tmp_path / "profile"
    root.mkdir()
    # Transcripts resolve the data root on every write; keep them in this test's profile.
    monkeypatch.setenv("JARVIS_HOME", str(root))
    monkeypatch.setattr(paths, "data_root", lambda environ=None: root)
    monkeypatch.setenv("EMBED_BACKEND", "hash")
    monkeypatch.setenv("EMBED_MODEL", "trial")
    monkeypatch.setenv("VECTOR_DIMENSION", str(EMBEDDING_DIM))
    monkeypatch.delenv("MEMORY_EMBED_TURNS", raising=False)
    clear_process_cache()
    yield root
    clear_process_cache()


def _manager() -> MemoryManager:
    """The memory of a hub on this profile: SQLite recall, kept across restarts."""
    return MemoryManager(graph_backend="memory", vector_backend="sqlite")


def _indexed_texts() -> list[str]:
    """What a fresh process finds in the profile's recall store."""
    return sorted(row["metadata"]["text"] for row in _manager().vectors.recent(100))


async def _noop(*_a, **_k):
    return None


def _hub(memory) -> object:
    """An orchestrator with only what stop_channels() and start_channels() touch."""
    from agents.core.orchestrator import Orchestrator

    orch = Orchestrator.__new__(Orchestrator)
    orch.channel_manager = SimpleNamespace(stop_all=_noop)
    orch.heartbeat_scheduler = SimpleNamespace(stop=lambda: None)
    orch.plugin_manager = SimpleNamespace(close_all=_noop)
    orch._settings_watcher_task = orch._autonomy_task = orch._learning_task = None
    orch.oracle_bridge = None
    orch.memory = memory
    return orch


def _slow_embedder(manager: MemoryManager, monkeypatch, *, gate: asyncio.Event | None = None,
                   delay: float = 0.05) -> asyncio.Event:
    """Each embedding takes *delay* (and waits for *gate*, when given). Returns an event set
    once the first embedding has started."""
    started = asyncio.Event()
    real = manager.embed

    async def embed(text):
        started.set()
        if gate is not None:
            await gate.wait()
        await asyncio.sleep(delay)
        return await real(text)

    monkeypatch.setattr(manager, "embed", embed)
    return started


def _queue(manager: MemoryManager, *texts: str) -> None:
    for text in texts:
        manager._queue_turn_embedding(text, {"role": "user", "session": "owner"})


async def test_stopping_the_hub_lands_every_queued_turn_embedding_on_disk(profile, monkeypatch):
    memory = _manager()
    _slow_embedder(memory, monkeypatch)
    _queue(memory, "the orchard opens in May", "the dentist is on Tuesday", "the boiler code is fake-0000")
    assert _indexed_texts() == []                     # queued, not yet written

    await _hub(memory).stop_channels()

    # Read back by a fresh manager, as the next boot would: every queued turn is on disk.
    assert _indexed_texts() == ["the boiler code is fake-0000", "the dentist is on Tuesday",
                                "the orchard opens in May"]
    assert memory.shutdown_drain_state == {"status": "drained", "queued": 3, "abandoned_writes": 0,
                                           "refused_late": 0}


async def test_a_wedged_embedder_cannot_hold_the_stop_and_the_dropped_turns_are_counted(
        profile, monkeypatch, caplog):
    monkeypatch.setattr(lifecycle_budget, "MEMORY_DRAIN_BUDGET", 0.2, raising=False)
    memory = _manager()
    answer = asyncio.Event()
    started = _slow_embedder(memory, monkeypatch, gate=answer, delay=0)
    _queue(memory, "first turn", "second turn", "third turn")
    await asyncio.wait_for(started.wait(), 3)

    began = time.monotonic()
    with caplog.at_level(logging.WARNING, logger="jarvis.memory"):
        await _hub(memory).stop_channels()
    assert time.monotonic() - began < 3.0             # the budget, not the embedder, ends the wait

    assert memory.shutdown_drain_state == {"status": "timed_out", "queued": 3, "abandoned_writes": 3,
                                           "refused_late": 0}
    assert any("3 of 3 queued turn embedding(s)" in record.getMessage() for record in caplog.records)

    answer.set()                                      # the embedder answers after the stop
    await asyncio.wait_for(memory.flush_embeddings(), 5)
    assert _indexed_texts() == []                     # nothing was written after the drain


async def test_a_turn_that_ends_while_the_stop_drains_keeps_its_transcript_but_is_never_indexed(
        profile, monkeypatch):
    # A budget the test does not race: the drain ends when the embedder answers.
    monkeypatch.setattr(lifecycle_budget, "MEMORY_DRAIN_BUDGET", 20.0, raising=False)
    memory = _manager()
    memory.embed_turns = True                         # MEMORY_EMBED_TURNS on
    answer = asyncio.Event()
    started = _slow_embedder(memory, monkeypatch, gate=answer, delay=0)
    _queue(memory, "queued before the stop")
    await asyncio.wait_for(started.wait(), 3)         # the embedder holds the one queued write

    stop = asyncio.create_task(_hub(memory).stop_channels())
    try:
        deadline = time.monotonic() + 3
        while (memory.shutdown_drain_state or {}).get("status") != "draining":
            assert time.monotonic() < deadline, "the stop never began its drain"
            await asyncio.sleep(0.01)
        # A turn the stop left running (a chat lane it abandoned) finishes during the drain.
        await memory.add_turn("owner", "user", "a reply that finished during the drain")
        assert memory.shutdown_drain_state["status"] == "draining"   # still inside the drain's wait
    finally:
        answer.set()                                  # the embedder answers; the drain ends
        await asyncio.wait_for(stop, 5)
    await asyncio.wait_for(memory.flush_embeddings(), 5)

    # Read back as the next boot would: only the write queued before the stop is on disk.
    assert _indexed_texts() == ["queued before the stop"]
    assert memory.shutdown_drain_state == {"status": "drained", "queued": 1, "abandoned_writes": 0,
                                           "refused_late": 1}
    # The turn itself is saved: the next boot reopens it from the transcript.
    restarted = _manager()
    assert [turn.content for turn in restarted.conversation.sessions["owner"]] == [
        "a reply that finished during the drain"]


async def test_a_turn_that_ends_after_the_drain_keeps_its_transcript_but_is_not_indexed(
        profile, monkeypatch, caplog):
    memory = _manager()
    memory.embed_turns = True                         # MEMORY_EMBED_TURNS on
    await _hub(memory).stop_channels()
    assert memory.shutdown_drain_state["status"] == "drained"

    with caplog.at_level(logging.WARNING, logger="jarvis.memory"):
        await memory.add_turn("owner", "user", "a reply that finished after the stop")
    await asyncio.wait_for(memory.flush_embeddings(), 5)

    assert _indexed_texts() == []                     # nothing reached the store after the drain
    assert memory.shutdown_drain_state["refused_late"] == 1
    assert any("turn embedding refused" in record.getMessage() for record in caplog.records)
    # The turn itself is saved: the next boot reopens it from the transcript.
    restarted = _manager()
    assert [turn.content for turn in restarted.conversation.sessions["owner"]] == [
        "a reply that finished after the stop"]


async def test_channels_that_start_again_on_the_same_hub_index_turns_again(profile, monkeypatch):
    from unittest.mock import AsyncMock

    from agents.core.channels import outbound_safety

    monkeypatch.setenv("JARVIS_TESTING", "1")                  # no learning loop
    monkeypatch.setattr(outbound_safety, "install_known_secret_redactor", lambda *a, **k: None)
    memory = _manager()
    hub = _hub(memory)
    hub.channel_manager = SimpleNamespace(channels={}, stop_all=_noop, start_all=_noop)
    hub.heartbeat_scheduler = SimpleNamespace(stop=lambda: None, start=lambda _orch: None)
    hub._settings_watcher_loop = AsyncMock()
    hub._autonomy = SimpleNamespace(wire=lambda: None, loop=AsyncMock(), watch_boards=AsyncMock())
    hub._scheduler = SimpleNamespace(schedule_all=lambda: None)
    hub._runtime_settings = {}
    hub.components = SimpleNamespace(summary=lambda: {})

    await hub.stop_channels()
    _queue(memory, "refused while stopped")
    assert memory.shutdown_drain_state["refused_late"] == 1

    await hub.start_channels()                                # a same-instance channel restart
    try:
        _queue(memory, "indexed after the restart")
        await asyncio.wait_for(memory.flush_embeddings(), 5)
        assert _indexed_texts() == ["indexed after the restart"]
    finally:
        await hub.stop_channels()
