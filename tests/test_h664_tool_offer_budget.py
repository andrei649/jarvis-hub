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

Required operations are never what gives: with default settings every built-in tool of every
posture is sent direct and byte-identical on that model, and every MCP tool stays reachable
through the bridge. The loop holds every offer to the ceiling when it runs: with the board on, or
on an 8K model, Nerva's own tools go behind the bridge too, a family at a time, while the
required ones stay direct and none is lost. That holds too when the model server pins no window
(LM Studio, most Ollama models): the size it says is loaded counts, or else the listed or
estimated one. A model so small that even that does not fit is refused before it is called when
its window is reported, rather than sent with a tool missing.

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

import httpx  # noqa: E402
import pytest  # noqa: E402

from agents.core import tool_profiles as tp  # noqa: E402
from agents.core.action_origin import bind_action_origin, reset_action_origin  # noqa: E402
from agents.core.agent_runtime import AgentToolRuntime  # noqa: E402
from agents.core.commands import Principal  # noqa: E402
from agents.core.kernel import plan_mode  # noqa: E402
from agents.core.llm.base import LMStudioBackend, OllamaBackend  # noqa: E402
from agents.core.llm.effective_window import forget_loaded, read_window  # noqa: E402
from agents.core.llm.tokenizer import estimate_tokens  # noqa: E402
from agents.core.llm.tool_protocol import ToolCall, ToolSpec, ToolTurn  # noqa: E402
from agents.core.orchestrator import bind_turn_principal, reset_turn_principal  # noqa: E402
from agents.core.tool_loop_result import ToolLoopExitReason  # noqa: E402
from agents.core.tool_rpc import offer_for_model  # noqa: E402
from agents.core.tool_search import (  # noqa: E402
    BRIDGE_TOOL_NAMES,
    CARD_TOOLS,
    GIVES_WAY,
    REQUIRED_TOOLS,
    TOOL_CALL_NAME,
    TOOL_DESCRIBE_NAME,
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
        with offer_for_model("local-model"):          # some tools speak to one family of models in its own form (H296)
            rows = [dict(row) for row in orch.tool_rpc.tools()]
        yield orch.tool_rpc, rows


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

    def __init__(self, window, script=()):
        self.window, self.script = window, list(script)
        self.calls = []

    def context_window(self, _model):
        return self.window

    async def generate_tool_turn(self, **kwargs):
        self.calls.append({**kwargs, "messages": [dict(row) for row in kwargs["messages"]]})
        if self.script:
            name, arguments = self.script.pop(0)
            return ToolTurn(tool_calls=(ToolCall(f"call-{len(self.calls)}", name, json.dumps(arguments), arguments),),
                            finish_reason="tool_calls")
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


async def _owner_turn(server, window, *, settings=DEFAULTS, script=(), mode="auto", backend=None, model="local-model"):
    resolver = tp.ToolProfileResolver(settings=settings,
                                      principal=lambda: Principal(channel="web", admin=True),
                                      origin=lambda: "generated")
    runtime = AgentToolRuntime(server, enabled=lambda: True, tool_profile=resolver,
                               tool_search=lambda: {"mode": mode})
    backend = backend or _LocalModel(window, script)
    events = []
    principal = bind_turn_principal(Principal(channel="web", admin=True))
    origin = bind_action_origin("generated")
    try:
        result = await runtime.run_result(agent_id="jarvis", backend=backend, model=model,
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
    """On a 4K local model even the required tools leave no room. Nothing is trimmed or dropped
    to make them fit: the turn is refused before the model is called. The same goes for an 8K
    model when the owner switched the tool search off, which asks for every tool direct."""
    server, rows = with_mcp
    owner = _posture(rows, "operator", "owner")
    assert _loop_cost(_specs(owner)) > _loop_budget(8192, 8192 // 4)
    for window, mode in ((4096, "auto"), (8192, "off")):
        result, backend, _events = await _owner_turn(server, window, mode=mode)
        assert result.exit_reason is ToolLoopExitReason.CONTEXT_REFUSED, window
        assert backend.calls == []


# ── over the ceiling: Nerva's own tools follow, and none is lost ─────────────


def _board_on(key, default):
    return True if key == "llm.kanban" else default


@pytest.mark.parametrize(("window", "settings"), [(REFERENCE_WINDOW, _board_on), (8192, DEFAULTS), (8192, _board_on)],
                         ids=["the board on 32K", "8K", "the board on 8K"])
async def test_an_offer_over_the_ceiling_keeps_the_required_tools_and_loses_none(with_mcp, window, settings):
    server, rows = with_mcp
    owner = _posture(rows, "operator", "owner", settings)
    ceiling = _loop_budget(window, window // 4) * 3 // 4
    direct = plan_disclosure([*owner, *_catalog()], AUTO, window_tokens=window)
    assert _loop_cost(offer_specs(direct)) > ceiling, "the case is about an offer that is too large"
    result, backend, events = await _owner_turn(server, window, settings=settings)
    assert result.exit_reason is ToolLoopExitReason.MODEL_RESPONSE and result.reply == "done"
    sent = {spec.name: spec for spec in backend.calls[0]["tools"]}
    by_name = {row["name"]: row for row in owner}
    if window == REFERENCE_WINDOW:
        assert _loop_cost(sent.values()) <= ceiling
    else:       # not even the required tools fit under it there: nothing else is sent beside them
        assert set(sent) == (REQUIRED_TOOLS & set(by_name)) | BRIDGE_TOOL_NAMES
    for name in REQUIRED_TOOLS & set(by_name):
        assert (sent[name].description, sent[name].input_schema) == (
            by_name[name]["description"], by_name[name]["input_schema"])
    disclosed = next(event for event in events if event.get("event") == "tool_disclosure")
    assert disclosed["offer_tokens"] == _loop_cost(sent.values()) and disclosed["ceiling"] == ceiling
    mine = len(set(sent) - BRIDGE_TOOL_NAMES)
    assert (disclosed["direct"], disclosed["deferred_builtin"]) == (mine, len(owner) - mine)
    assert disclosed["direct"] + disclosed["deferred"] == len(owner) + len(_catalog())
    # Each of Nerva's own that left is named where the model reads about the bridge.
    listing = sent[TOOL_SEARCH_NAME].description
    assert all(name in listing for name in set(by_name) - set(sent))


class _Server:
    """What LM Studio and Ollama answer on the wire. Neither pins a window for a model: at most
    they list the size it is *loaded* with."""

    def __init__(self, kind, model, loaded):
        self.kind, self.model, self.loaded, self.sent = kind, model, loaded, []
        self.backend = kind(base_url="http://127.0.0.1:9")
        self.unused = self.backend.client
        self.backend.client = httpx.AsyncClient(
            base_url="http://127.0.0.1:9", transport=httpx.MockTransport(self.answer))

    def answer(self, request):
        path = request.url.path
        if path == "/api/ps":
            return httpx.Response(200, json={"models": [
                {"name": self.model, "model": self.model, "context_length": self.loaded}] if self.loaded else []})
        if path == "/api/v0/models":
            return httpx.Response(200, json={"data": [
                {"id": self.model, "type": "llm", "state": "loaded",
                 "loaded_context_length": self.loaded}] if self.loaded else []})
        if path == "/api/show":
            return httpx.Response(200, json={"parameters": ""})
        body = json.loads(request.content)
        self.sent.append(body["tools"])
        answer = {"role": "assistant", "content": "done"}
        if self.kind is OllamaBackend:
            return httpx.Response(200, json={"message": answer, "done": True, "done_reason": "stop"})
        return httpx.Response(200, json={"choices": [{"index": 0, "finish_reason": "stop", "message": answer}]})


@pytest.mark.parametrize("kind", [LMStudioBackend, OllamaBackend])
@pytest.mark.parametrize(("model", "loaded", "settings", "reads"), [
    ("mystery-7b", REFERENCE_WINDOW, _board_on, REFERENCE_WINDOW),
    ("mystery-7b", 8192, DEFAULTS, 8192),
    ("llama3", None, DEFAULTS, 8192),
    ("mystery-7b", None, _board_on, 32_000),
], ids=["loaded with 32K", "loaded with 8K", "a family of 8K", "nobody knows"])
async def test_a_model_whose_server_pins_no_window_is_held_to_the_size_it_reads(
        with_mcp, kind, model, loaded, settings, reads):
    server, rows = with_mcp
    forget_loaded()
    local = _Server(kind, model, loaded)
    try:
        window = await read_window(local.backend, model)
        assert window.tokens is None and window.capacity(model).tokens == reads
        result, _backend, events = await _owner_turn(server, None, settings=settings, backend=local.backend, model=model)
    finally:
        await local.backend.client.aclose()
        await local.unused.aclose()
        forget_loaded()
    assert result.exit_reason is ToolLoopExitReason.MODEL_RESPONSE and result.reply == "done"
    disclosed = next(event for event in events if event.get("event") == "tool_disclosure")
    owner = {row["name"] for row in _posture(rows, "operator", "owner", settings)}
    sent = {row["function"]["name"] for row in local.sent[0]}
    ceiling = _loop_budget(reads, reads // 4) * 3 // 4
    assert disclosed["ceiling"] == ceiling
    assert disclosed["offer_tokens"] <= ceiling or sent == (REQUIRED_TOOLS & owner) | BRIDGE_TOOL_NAMES
    assert sent >= REQUIRED_TOOLS & owner and owner - sent, "the case is about an offer that is too large"
    listing = next(row["function"]["description"] for row in local.sent[0] if row["function"]["name"] == TOOL_SEARCH_NAME)
    assert all(name in listing for name in owner - sent)


async def test_a_model_nobody_knows_the_size_of_still_gets_every_default_tool_direct(with_mcp):
    server, rows = with_mcp
    result, backend, _events = await _owner_turn(server, None)
    assert result.exit_reason is ToolLoopExitReason.MODEL_RESPONSE
    assert {spec.name for spec in backend.calls[0]["tools"]} - BRIDGE_TOOL_NAMES == {
        row["name"] for row in _posture(rows, "operator", "owner")}


async def test_with_the_board_on_a_32k_model_finds_and_creates_a_card(with_mcp):
    """The costliest tool of all is behind the bridge there, and works as if it were not: the
    same handler, under its own name, with its own arguments, and reading about it does not
    make the turn a doubtful one."""
    server, _rows = with_mcp
    reached, real = [], server._tools["kanban_create"]["handler"]

    async def handler(args):
        reached.append(dict(args))
        return {"id": "t_1"}

    server._tools["kanban_create"]["handler"] = handler
    script = [(TOOL_SEARCH_NAME, {"query": "create a new task on the board"}),
              (TOOL_DESCRIBE_NAME, {"name": "kanban_create"}),
              (TOOL_CALL_NAME, {"name": "kanban_create", "arguments": {"title": "Water the plants"}})]
    try:
        _result, backend, events = await _owner_turn(server, REFERENCE_WINDOW, settings=_board_on, script=script)
    finally:
        server._tools["kanban_create"]["handler"] = real
    assert "kanban_create" not in {spec.name for spec in backend.calls[0]["tools"]}
    answers = [row["content"] for row in backend.calls[-1]["messages"] if row.get("role") == "tool"]
    found, described = json.loads(answers[0]), json.loads(answers[1])
    assert "kanban_create" in {row["name"] for row in found["result"]["matches"]}
    schema = next(row["input_schema"] for row in server.tools() if row["name"] == "kanban_create")
    assert described["result"]["input_schema"] == schema
    asked = [event for event in events if event.get("tool") == "kanban_create"]
    assert asked and reached == [{"title": "Water the plants"}], events


def test_a_turn_on_a_card_keeps_the_cards_own_tools_direct(widest):
    _server, rows = widest
    offer = [row for row in rows if row["name"] in REQUIRED_TOOLS or row["name"].startswith("kanban_")]
    plan = plan_disclosure(offer, AUTO, window_tokens=8192, ceiling=1, required=REQUIRED_TOOLS | CARD_TOOLS)
    assert plan.core_names() == {row["name"] for row in offer} & (REQUIRED_TOOLS | CARD_TOOLS)
    assert set(plan.catalog.names()) == {row["name"] for row in offer} - plan.core_names()


def test_the_order_in_which_tools_give_way_is_fixed_and_covers_a_tool_nobody_listed(widest):
    _server, rows = widest
    assert not {name for family in GIVES_WAY for name in family} & (REQUIRED_TOOLS | CARD_TOOLS)
    assert {row["name"] for row in rows} >= REQUIRED_TOOLS, "a required tool that no longer exists"
    new = {"name": "brand_new", "description": "x" * 9000, "input_schema": {"type": "object", "properties": {}}}
    whole = offer_specs(plan_disclosure([*rows, new], AUTO, window_tokens=REFERENCE_WINDOW))
    seen = []
    for ceiling in range(estimate_rows_tokens(_spec_rows(whole)), 0, -400):
        plan = plan_disclosure([*rows, new], AUTO, window_tokens=REFERENCE_WINDOW, ceiling=ceiling)
        again = plan_disclosure([*rows, new], AUTO, window_tokens=REFERENCE_WINDOW, ceiling=ceiling)
        assert offer_specs(plan) == offer_specs(again)
        gone = set(plan.catalog.names()) if plan.catalog else set()
        assert not seen or seen[-1] <= gone                       # a lower ceiling only moves more
        assert not gone & REQUIRED_TOOLS and gone | plan.core_names() == {row["name"] for row in [*rows, new]}
        seen.append(gone)
    assert "brand_new" in seen[-1] and seen[-1] | REQUIRED_TOOLS == {row["name"] for row in [*rows, new]}
