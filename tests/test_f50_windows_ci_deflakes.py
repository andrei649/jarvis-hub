"""F50 deterministic regressions for Windows CI IEEE-754 deadline and microsecond clock rounding."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from types import SimpleNamespace

import httpx
import pytest

from agents.core import file_tools
from agents.core.agent import Agent
from agents.core.file_tools import FileScope, FileTools
from agents.core.learning.memory_proposals import MemoryProposalStore
from agents.core.llm.base import OllamaBackend


@pytest.mark.asyncio
async def test_ollama_primary_read_wait_clamps_ieee754_ulp_overshoot_at_wall_seconds(monkeypatch):
    """Crossing 2**12=4096s uptime, (t0 + 450) - t0 == 450.00000000000045 > 450 without clamping."""
    t0 = 3700.0000003
    assert (t0 + 450) - t0 > 450  # reproduce exact IEEE-754 1-ULP overshoot from Windows CI

    loop = asyncio.get_running_loop()
    monkeypatch.setattr(loop, "time", lambda: t0)

    waits: list[dict] = []

    def answer(request: httpx.Request) -> httpx.Response:
        waits.append(request.extensions["timeout"])
        return httpx.Response(200, json={"response": "ok", "done": True})

    backend = OllamaBackend(trust_env=False)
    await backend.aclose()
    backend.client = httpx.AsyncClient(
        transport=httpx.MockTransport(answer),
        base_url=backend.base_url,
        timeout=httpx.Timeout(120, connect=5, pool=10),
    )
    agent = Agent.__new__(Agent)
    agent.id = "jarvis"
    agent._checkpoint_manager = None
    agent.tool_runtime = None
    agent.llm_router = SimpleNamespace(check_data_handling=lambda _b, _m: None)
    try:
        out = await agent.generate_response(
            backend, "alias:latest", "hello", "system", 64, 0.2, wall_seconds=450,
        )
        assert out == "ok"
        assert 120 < waits[0]["read"] <= 450
    finally:
        await backend.aclose()


@pytest.mark.asyncio
async def test_file_search_regex_worker_clamps_ieee754_ulp_overshoot_at_max_search_seconds(
    tmp_path, monkeypatch,
):
    """Crossing 2**9=512s uptime, (t0 + 10.0) - t0 == 10.000000000000057 > 10.0 without clamping."""
    t0 = 505.0000001
    assert (t0 + 10.0) - t0 > 10.0  # reproduce exact IEEE-754 1-ULP overshoot from Windows CI

    root = tmp_path / "ws"
    root.mkdir()
    (root / "x.txt").write_text("needle\n", encoding="utf-8")

    monkeypatch.setattr(file_tools.time, "monotonic", lambda: t0)
    seen: dict = {}
    real_run = file_tools.subprocess.run

    def spy(argv, *args, **kwargs):
        seen["timeout"] = kwargs["timeout"]
        return real_run(argv, *args, **kwargs)

    monkeypatch.setattr(file_tools.subprocess, "run", spy)
    out = await FileTools(FileScope([root]), max_bytes=100_000).search_files(
        {"pattern": "need.e", "regex": True},
    )
    assert out["ok"] is True and len(out["matches"]) == 1
    assert 0 < seen["timeout"] <= file_tools.MAX_SEARCH_SECONDS


def test_memory_proposal_store_session_clean_accepts_same_microsecond_turns_without_ulp_drift(
    tmp_path,
):
    """Same-microsecond admission and turn timestamps never read as predating admission."""
    base = datetime(2026, 12, 6, 17, 42, 15, tzinfo=UTC)
    current = {"dt": base}
    store = MemoryProposalStore(
        tmp_path / "proposals.json",
        now=lambda: current["dt"].timestamp(),
    )
    for idx, us in enumerate((0, 1, 7, 13, 436367, 999999)):
        sid = f"s-{idx}"
        current["dt"] = base.replace(microsecond=us)
        assert store.admit(sid) is True
        same_tick = [{"timestamp": current["dt"].isoformat()}]
        assert store.session_clean(sid, same_tick) is True, (us, current["dt"].isoformat())
        if us > 0:
            earlier = [{"timestamp": base.replace(microsecond=us - 1).isoformat()}]
            assert store.session_clean(sid, earlier) is False
