"""H664 — the advertised tool surface is a token budget.

Every tool the coordinator can register (every default-off one switched on, the registry
``tests/test_tool_surface.py`` pins: an upper bound on what an install registers) is
measured, and the surface is held to two ceilings, each counted in the units of the budget
it comes from:

* per tool, at characters / 4 over the provider spec (``tool_search.estimate_rows_tokens``:
  name, description and parameters, the arithmetic of the deferral budget): no tool may
  cost more than the whole deferred-tool listing a 32K local model is allowed
  (``ToolSearchConfig().budget(32_768)``, 1,638 tokens). The heaviest today is
  ``kanban_create`` (1,337);
* per offer, as the tool loop charges the tool array against its context budget
  (``estimate_tokens`` over the JSON of the provider specs, as ``AgentToolRuntime``
  computes its ``schema_tokens``: tiktoken's cl100k_base where it is installed, as in CI,
  otherwise its conservative character count): on that 32K model, with the automatic
  output reserve (``llm.max_tokens`` 0 = a quarter of the window), the tools the loop
  sends a posture resolved with default settings (its built-in tools direct, plus the
  tool-search bridge for 613 MCP tools) take at most three quarters of the loop's context
  budget (12,288 of 16,384 tokens), leaving the rest for the system prompt and the
  conversation. The owner at the HUD is the largest: 36 built-in tools and the bridge,
  10,894 tokens (10,071 at characters / 4).

Required operations are never what gives: under that pressure every built-in tool of every
posture is sent direct and byte-identical, every MCP tool stays reachable through the bridge,
and an offer that cannot fit (the owner's built-ins on an 8K model) is refused before the
model is called, whole, rather than sent with a tool missing.

A change that grows a tool past its ceiling, or the default owner offer past the room a
32K local model needs, fails here: growing the surface is then a reviewed decision, as a
changed schema already is in ``tests/_snapshots/tool_surface.json``. Run with ``-rP``, the
tests print what they measured: every tool's cost, heaviest first, and each posture's offer.
"""

import json
import sys
import tempfile
from pathlib import Path

repo_root = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(repo_root))
sys.path.insert(0, str(repo_root / "agents"))

import pytest  # noqa: E402

from agents.core import tool_profiles as tp  # noqa: E402
from agents.core.action_origin import bind_action_origin, reset_action_origin  # noqa: E402
from agents.core.agent_runtime import AgentToolRuntime  # noqa: E402
from agents.core.commands import Principal  # noqa: E402
from agents.core.kernel import plan_mode  # noqa: E402
from agents.core.llm.tokenizer import estimate_tokens  # noqa: E402
from agents.core.llm.tool_protocol import ToolSpec, ToolTurn  # noqa: E402
from agents.core.orchestrator import bind_turn_principal, reset_turn_principal  # noqa: E402
from agents.core.tool_loop_result import ToolLoopExitReason  # noqa: E402
from agents.core.tool_search import (  # noqa: E402
    BRIDGE_TOOL_NAMES,
    TOOL_SEARCH_NAME,
    ToolSearchConfig,
    estimate_rows_tokens,
    lookup,
    offer_specs,
    plan_disclosure,
)
from tests.test_h585_tool_search_scale import _call, _catalog  # noqa: E402
from tests.test_tool_surface import widest_orchestrator  # noqa: E402

AUTO = ToolSearchConfig.from_raw({"mode": "auto"})
#: The reference local model: Nerva's hot path is a local model with a 32K window.
REFERENCE_WINDOW = 32_768
#: What the loop reserves for the answer when ``llm.max_tokens`` is 0 (automatic).
AUTO_OUTPUT_RESERVE = REFERENCE_WINDOW // 4
#: No single tool may cost more than the whole deferred listing on the reference model.
PER_TOOL_CEILING = AUTO.budget(REFERENCE_WINDOW)
DEFAULTS = lambda key, default: default  # noqa: E731 — the settings a fresh install has


def _cost(rows):
    """What ``rows`` cost as provider specs at characters / 4 (``estimate_rows_tokens``), the
    arithmetic of the deferral budget the per-tool ceiling is."""
    return estimate_rows_tokens(rows)


def _loop_cost(specs):
    """What the tool loop charges ``specs`` against its context budget: the expression
    ``AgentToolRuntime`` computes its ``schema_tokens`` with."""
    return estimate_tokens(json.dumps([spec.as_openai() for spec in specs]))


def _spec_rows(specs):
    return [{"name": spec.name, "description": spec.description, "input_schema": spec.input_schema}
            for spec in specs]


def _specs(rows):
    return [ToolSpec(name=row["name"], description=row["description"], input_schema=row["input_schema"])
            for row in rows]


def _loop_budget(window, reserve):
    """The tool loop's own context budget for a known window (``_context_budget``)."""
    runtime = AgentToolRuntime(object(), enabled=lambda: False)
    return runtime._context_budget("local-model", reserve, window)


#: The tools a default posture is sent may take three quarters of the loop's budget on the
#: reference model, counted as the loop counts them (``_loop_cost``); the last quarter is
#: the system prompt's and the conversation's.
OFFER_CEILING = _loop_budget(REFERENCE_WINDOW, AUTO_OUTPUT_RESERVE) * 3 // 4


@pytest.fixture(autouse=True)
def _isolated(monkeypatch, tmp_path):
    monkeypatch.setenv("JARVIS_HOME", str(tmp_path / "home"))
    monkeypatch.delenv("JARVIS_ACTION_KERNEL", raising=False)
    previous = plan_mode.set_default_store(plan_mode.PlanModeStore(tmp_path / "plan_mode.json"))
    yield
    plan_mode.set_default_store(previous)


@pytest.fixture(scope="module")
def widest():
    """The coordinator's real registry, every default-off tool on, and the server."""
    with tempfile.TemporaryDirectory() as root, widest_orchestrator(root) as orch:
        yield orch.tool_rpc, [dict(row) for row in orch.tool_rpc.tools()]


def _posture(rows, surface, principal, settings=DEFAULTS):
    offered, _withheld = tp.resolve_tools(rows, posture=tp.ToolPosture(surface, principal),
                                          settings=settings)
    return [dict(row) for row in offered]


# ── measured per tool ─────────────────────────────────────────────────────────


def test_every_registered_tool_is_measured_and_within_the_per_tool_ceiling(widest):
    _server, rows = widest
    measured = {row["name"]: _cost([row]) for row in rows}
    assert len(measured) == len(rows) >= 50
    assert all(tokens > 0 for tokens in measured.values())
    print(f"Each tool at characters / 4, heaviest first (ceiling {PER_TOOL_CEILING:,}):")
    for name, tokens in sorted(measured.items(), key=lambda item: (-item[1], item[0])):
        print(f"  {tokens:>6,}  {name}")
    over = {name: tokens for name, tokens in measured.items() if tokens > PER_TOOL_CEILING}
    assert over == {}, (
        f"Each tool's schema is a budget: at most {PER_TOOL_CEILING} tokens (the whole deferred "
        f"listing of a 32K local model). Over it: {over}")
    # The per-tool figures are the offer's own: they add up to what the array costs.
    assert abs(sum(measured.values()) - _cost(rows)) <= len(rows)


# ── the offer of every posture ────────────────────────────────────────────────


@pytest.mark.parametrize(("surface", "principal"), tp.POSTURES)
def test_each_default_posture_leaves_a_32k_local_model_room_and_keeps_every_tool(
        widest, surface, principal):
    _server, rows = widest
    core = _posture(rows, surface, principal)
    catalog = _catalog()
    disclosure = plan_disclosure([*core, *catalog], AUTO, window_tokens=REFERENCE_WINDOW)
    sent = offer_specs(disclosure)
    sent_tokens = _loop_cost(sent)
    measured = (f"{surface}/{principal}: {len(core)} built-in tools and the bridge cost "
                f"{sent_tokens:,} tokens as the loop counts them ({_cost(_spec_rows(sent)):,} at "
                f"characters / 4)")
    print(f"{measured}; ceiling {OFFER_CEILING:,}")
    assert sent_tokens <= OFFER_CEILING, (
        f"{measured}; a 32K local model has {OFFER_CEILING:,} for them before the system "
        f"prompt and the conversation")
    # Required operations are not what gives: every built-in tool of the posture is sent
    # direct and unchanged, in order, and only the bridge follows it.
    assert [(spec.name, spec.description, spec.input_schema) for spec in sent[:len(core)]] == [
        (row["name"], row["description"], row["input_schema"]) for row in core]
    assert {spec.name for spec in sent[len(core):]} == BRIDGE_TOOL_NAMES
    # Every MCP tool stays reachable, by name, through the bridge.
    assert disclosure.catalog is not None
    assert set(disclosure.catalog.names()) == {row["name"] for row in catalog}
    for row in catalog[::101]:
        found = lookup(_call(TOOL_SEARCH_NAME, {"query": row["name"]}), disclosure)
        assert found["result"]["matches"][0]["name"] == row["name"]


# ── through the real loop ─────────────────────────────────────────────────────


class _LocalModel:
    supports_tools = True

    def __init__(self, window):
        self.window = window
        self.calls = []

    def context_window(self, _model):
        return self.window

    async def generate_tool_turn(self, **kwargs):
        self.calls.append(kwargs)
        return ToolTurn(content="done", finish_reason="stop")


@pytest.fixture(scope="module")
def with_mcp(widest):
    """The widest registry with a 613-tool MCP server attached."""
    server, rows = widest

    async def handler(args):
        return {"done": True}

    names = {row["name"] for row in rows}
    for row in _catalog():
        if row["name"] not in names:
            server.register_tool(row["name"], handler, untrusted_output=True, risk="read_only",
                                 description=row["description"], input_schema=row["input_schema"])
    return server, rows


async def _owner_turn(server, window):
    resolver = tp.ToolProfileResolver(settings=DEFAULTS,
                                      principal=lambda: Principal(channel="web", admin=True),
                                      origin=lambda: "generated")
    runtime = AgentToolRuntime(server, enabled=lambda: True, tool_profile=resolver,
                               tool_search=lambda: {"mode": "auto"})
    backend = _LocalModel(window)
    events = []
    principal = bind_turn_principal(Principal(channel="web", admin=True))
    origin = bind_action_origin("generated")
    try:
        result = await runtime.run_result(agent_id="jarvis", backend=backend, model="local-model",
                                          prompt="What is on my list today?", system="You are Nerva.",
                                          max_tokens=0, temperature=0.0, event_sink=events.append)
    finally:
        reset_action_origin(origin)
        reset_turn_principal(principal)
    return result, backend, events


async def test_the_owner_on_a_32k_local_model_gets_every_built_in_tool_and_the_bridge(with_mcp):
    server, rows = with_mcp
    result, backend, events = await _owner_turn(server, REFERENCE_WINDOW)
    assert result.exit_reason is ToolLoopExitReason.MODEL_RESPONSE and result.reply == "done"
    sent = backend.calls[0]["tools"]
    owner = _posture(rows, "operator", "owner")
    by_name = {row["name"]: row for row in owner}
    direct = [spec for spec in sent if spec.name not in BRIDGE_TOOL_NAMES]
    assert [spec.name for spec in direct] == [row["name"] for row in owner]
    for spec in direct:
        assert (spec.description, spec.input_schema) == (by_name[spec.name]["description"],
                                                         by_name[spec.name]["input_schema"])
    assert {spec.name for spec in sent} - set(by_name) == BRIDGE_TOOL_NAMES
    assert _loop_cost(sent) <= OFFER_CEILING, (_loop_cost(sent), OFFER_CEILING)
    disclosed = next(event for event in events if event.get("event") == "tool_disclosure")
    assert (disclosed["direct"], disclosed["deferred"]) == (len(owner), len(_catalog()))


async def test_an_offer_that_cannot_fit_is_refused_whole_not_sent_with_a_tool_missing(with_mcp):
    """The owner's built-in tools alone cost more than an 8K local model's whole loop
    budget. Nothing is trimmed or dropped to make them fit: the turn is refused before the
    model is called. (A later narrowing may make such an offer fit only by keeping every
    tool reachable.)"""
    server, rows = with_mcp
    window = 8192
    owner = _posture(rows, "operator", "owner")
    assert _loop_cost(_specs(owner)) > _loop_budget(window, window // 4)
    result, backend, _events = await _owner_turn(server, window)
    assert result.exit_reason is ToolLoopExitReason.CONTEXT_REFUSED
    assert backend.calls == []
