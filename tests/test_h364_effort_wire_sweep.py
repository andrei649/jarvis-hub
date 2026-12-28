"""H364 — no unsupported reasoning effort reaches a wire, under a per-turn scope.

"Think more" or "think less" is chosen per turn (``reasoning_scope``: the ``/chat``
``reasoning`` field and ``nerva chat --reasoning``), and a per-run model or provider
pin (``selection_scope``: scheduled jobs, delegated children, kanban workers) can move
that same turn onto a different model than the router would have picked. Either way
the level that leaves the machine must be one the *destination* wire accepts:

* a rung the wire lacks becomes the nearest weaker rung it has, never a stronger one;
* a request below the wire's weakest rung, or an "off" it cannot honour, is refused
  before a single request is sent, never retried without the control (that would hand
  the turn to the vendor default, which may think more than was asked);
* a wire with no declared vocabulary (an unknown model, or one declared empty) gets no
  reasoning control at all.

Every wire is swept over the whole ladder through the real adapters, with the HTTP
layer replaced by a recording transport. The accepted vocabularies below are written
out by hand from each vendor's contract instead of being read from
``agents.core.llm.reasoning_effort``: a table edit that widens a wire fails here
rather than being trusted.
"""

import json

import httpx
import pytest

from agents.core.llm.reasoning_effort import (
    LADDER,
    ReasoningEffortRefused,
    forget_reasoning_efforts,
)
from agents.core.llm.request_context import reasoning_scope, selected_reasoning

_RANK = {level: index for index, level in enumerate(LADDER)}
REQUESTS = (None, *LADDER)        # None: this turn asks for nothing
MAX_TOKENS = 16000

_FIVE = ("low", "medium", "high", "xhigh", "max")

# What each Anthropic wire takes in ``output_config.effort`` and how it thinks.
#   kind     adaptive: {"type": "adaptive"} beside the effort
#            effort:   the effort field alone, no thinking block
#            budget:   no effort field; {"type": "enabled", "budget_tokens": N}
#   off      None: "none" cannot be honoured (refuse) · "omit": leaving the block out
#            is already off · a rung: {"type": "disabled"} only alongside an effort no
#            stronger than it
#   sampling False: temperature/top_p/top_k are a 400 on this wire. True only says the
#            sampling parameters are not stripped for their own sake; whether a
#            non-default temperature may travel beside adaptive thinking on 4.6 is pinned
#            by test_reasoning_effort_ladder.py and is not decided by this sweep.
def _anthropic(efforts, kind, off, sampling):
    return {"efforts": efforts, "kind": kind, "off": off, "sampling": sampling}


_FOUR_SIX = ("low", "medium", "high", "max")
ANTHROPIC = {
    "claude-fable-5": _anthropic(_FIVE, "adaptive", None, False),
    "claude-mythos-5": _anthropic(_FIVE, "adaptive", None, False),
    "claude-opus-5": _anthropic(_FIVE, "adaptive", "high", False),
    "claude-sonnet-5": _anthropic(_FIVE, "adaptive", "high", False),
    "claude-opus-4-8": _anthropic(_FIVE, "adaptive", "omit", False),
    "claude-opus-4-7": _anthropic(_FIVE, "adaptive", "omit", False),
    "claude-opus-4-6": _anthropic(_FOUR_SIX, "adaptive", "omit", True),
    "claude-sonnet-4-6": _anthropic(_FOUR_SIX, "adaptive", "omit", True),
    "claude-opus-4-5": _anthropic(("low", "medium", "high"), "effort", "omit", True),
    "claude-sonnet-4-5": _anthropic((), "budget", "omit", True),
    "claude-haiku-4-5": _anthropic((), "budget", "omit", True),
    "claude-opus-4-1": _anthropic((), "budget", "omit", True),
    "claude-3-7-sonnet": _anthropic((), "budget", "omit", True),
    # Never heard of: the request it would have got before H364, nothing added.
    "claude-unreleased-9": _anthropic((), None, "omit", True),
}

# Gemini: 2.5 speaks token budgets (with a per-model floor), 3.x speaks thinking
# levels; an unknown model gets nothing.
_THREE = ("low", "medium", "high")
GEMINI = {
    "gemini-2.5-pro": {"levels": _THREE, "kind": "budget", "floor": 128},
    "gemini-2.5-flash": {"levels": _THREE, "kind": "budget", "floor": 512},
    "gemini-3.1-pro": {"levels": _THREE, "kind": "level"},
    "gemini-3-flash-preview": {"levels": ("minimal", *_THREE), "kind": "level"},
    "gemini-unreleased-9": {"levels": (), "kind": None},
}

# OpenAI-compatible wires take only what the owner declared for the model.
COMPATIBLE = {
    "declared": {"m": ["minimal", "low", "medium", "high"]},
    "narrow": {"m": ["medium", "high"]},
    "empty": {"m": []},
    "undeclared": {},
}

# xAI Responses: exact Grok 4.5 / 4.6 only.
XAI = {
    "grok-4.6": ("low", "medium", "high", "xhigh"),
    "grok-4.5": ("low", "medium", "high"),
    "grok-unreleased-9": (),
}


@pytest.fixture(autouse=True)
def _clean_registry():
    """No catalog declaration from another test may widen or silence a wire here."""
    forget_reasoning_efforts()
    yield
    forget_reasoning_efforts()


def nearest_weaker(requested, accepted):
    """The strongest accepted rung no stronger than *requested* (None: none is)."""
    fitting = [level for level in accepted if _RANK[level] <= _RANK[requested]]
    return max(fitting, key=_RANK.__getitem__) if fitting else None


def _recording_client(reply):
    seen = []

    def handler(request):
        seen.append(json.loads(request.content))
        return reply(seen[-1])

    return httpx.AsyncClient(transport=httpx.MockTransport(handler),
                             base_url="https://fixture.invalid"), seen


def _anthropic_reply(payload):
    if payload.get("stream"):
        return httpx.Response(200, text='data: {"type":"message_stop"}\n\n')
    return httpx.Response(200, json={"content": [{"type": "text", "text": "ok"}],
                                     "stop_reason": "end_turn"})


def _gemini_reply(stream):
    def reply(payload):
        body = {"candidates": [{"content": {"parts": [{"text": "ok"}]}, "finishReason": "STOP"}]}
        return (httpx.Response(200, text="data: " + json.dumps(body) + "\n\n") if stream
                else httpx.Response(200, json=body))
    return reply


def _compatible_reply(payload):
    return httpx.Response(200, json={"choices": [{"message": {"content": "ok"},
                                                  "finish_reason": "stop"}]})


def _call_kwargs(method, model):
    kwargs = {"model": model, "max_tokens": MAX_TOKENS}
    if method == "generate_tool_turn":
        kwargs.update(messages=[{"role": "user", "content": "hi"}], tools=[])
    else:
        kwargs["prompt"] = "hi"
    if method == "generate_stream":
        kwargs["on_token"] = lambda text: None
    return kwargs


async def _send(backend, method, model, requested, seen):
    """One turn under *requested*: ('sent', payload) or ('refused', None)."""
    try:
        with reasoning_scope(requested):
            await getattr(backend, method)(**_call_kwargs(method, model))
    except ReasoningEffortRefused:
        assert seen == [], "a refused level must be refused before anything is sent"
        return "refused", None
    assert len(seen) == 1, "one turn is one request: no silent retry without the control"
    return "sent", seen.pop()


METHODS = ("generate", "generate_stream", "generate_tool_turn")


# ── Anthropic ────────────────────────────────────────────────────────────────


def check_anthropic(model, requested, outcome, payload):
    wire = ANTHROPIC[model]
    efforts, kind, off = wire["efforts"], wire["kind"], wire["off"]
    if outcome == "refused":
        # Only two reasons are legitimate: below the weakest rung, or an "off"
        # this family has no way to say.
        assert requested is not None, f"{model}: refused a turn that asked for nothing"
        if requested == "none":
            assert off is None, f"{model}: 'none' is expressible here and was refused"
        else:
            assert kind in ("adaptive", "effort") and nearest_weaker(requested, efforts) is None, (
                f"{model}: {requested!r} has a weaker accepted rung and was refused")
        return
    effort = (payload.get("output_config") or {}).get("effort")
    thinking = payload.get("thinking")
    if not wire["sampling"]:
        for key in ("temperature", "top_p", "top_k"):
            assert key not in payload, f"{model}: {key} is a 400 on this wire"
    if requested is None or kind is None:
        assert effort is None and thinking is None, (
            f"{model}: a turn that asked for nothing / an unknown model got {effort!r} {thinking!r}")
        return
    if requested == "none":
        if off == "omit":
            assert effort is None and thinking is None, f"{model}: off is the absent block"
        else:
            assert thinking == {"type": "disabled"}, f"{model}: off must be said here"
            assert effort in efforts and _RANK[effort] <= _RANK[off], (
                f"{model}: disabled thinking travels only with an effort <= {off}, got {effort!r}")
        return
    if kind == "budget":
        assert effort is None, f"{model}: no effort field exists on a budget-only wire"
        assert thinking is not None and thinking.get("type") == "enabled"
        assert 1024 <= thinking["budget_tokens"] < MAX_TOKENS
        for key in ("temperature", "top_k"):
            assert key not in payload, f"{model}: a thinking budget does not travel with {key}"
        return
    expected = nearest_weaker(requested, efforts)
    assert effort == expected, f"{model}: asked {requested!r}, wire took {effort!r}, expected {expected!r}"
    if kind == "adaptive":
        assert thinking == {"type": "adaptive"}
    else:
        assert thinking is None, f"{model}: this build sends no thinking block on an effort-only wire"


@pytest.mark.parametrize("method", METHODS)
@pytest.mark.parametrize("model", sorted(ANTHROPIC))
async def test_anthropic_wires_take_only_their_own_rungs(model, method):
    from agents.core.llm.anthropic import ClaudeBackend

    for requested in REQUESTS:
        client, seen = _recording_client(_anthropic_reply)
        backend = ClaudeBackend("fixture")
        await backend.client.aclose()
        backend.client = client
        try:
            outcome, payload = await _send(backend, method, model, requested, seen)
            check_anthropic(model, requested, outcome, payload)
            assert backend.reasoning_effort == ""
        finally:
            await client.aclose()


# ── Gemini ───────────────────────────────────────────────────────────────────


def check_gemini(model, requested, outcome, payload):
    wire = GEMINI[model]
    levels, kind = wire["levels"], wire["kind"]
    if outcome == "refused":
        assert requested is not None and kind is not None
        assert nearest_weaker(requested, levels) is None, (
            f"{model}: {requested!r} has a weaker accepted level and was refused")
        return
    config = payload["generationConfig"]
    thinking = config.get("thinkingConfig")
    if requested is None or kind is None:
        assert thinking is None, f"{model}: asked for nothing / unknown model, got {thinking!r}"
        return
    expected = nearest_weaker(requested, levels)
    assert expected is not None, f"{model}: {requested!r} is below the floor and was sent"
    if kind == "level":
        assert thinking == {"thinkingLevel": expected}
    else:
        assert set(thinking) == {"thinkingBudget"}, f"{model}: 2.5 takes budgets, not levels"
        assert wire["floor"] <= thinking["thinkingBudget"] < config["maxOutputTokens"]


@pytest.mark.parametrize("method", METHODS)
@pytest.mark.parametrize("model", sorted(GEMINI))
async def test_gemini_wires_take_only_their_own_levels(model, method):
    from agents.core.llm.gemini import GeminiBackend

    for requested in REQUESTS:
        client, seen = _recording_client(_gemini_reply(method == "generate_stream"))
        backend = GeminiBackend("fixture")
        await backend.client.aclose()
        backend.client = client
        try:
            outcome, payload = await _send(backend, method, model, requested, seen)
            check_gemini(model, requested, outcome, payload)
            assert backend.reasoning_effort == ""
        finally:
            await client.aclose()


# ── OpenAI-compatible (OpenRouter and a plain compatible endpoint) ───────────


def check_compatible(vendor, declared, requested, outcome, payload):
    if outcome == "refused":
        assert requested is not None and declared, "only a declared vocabulary can refuse"
        assert nearest_weaker(requested, declared) is None
        return
    carried = {key: payload[key] for key in ("reasoning", "reasoning_effort", "thinking")
               if key in payload}
    if requested is None or not declared:
        assert carried == {}, f"{vendor}: undeclared / empty / unasked turn carried {carried}"
        return
    expected = nearest_weaker(requested, declared)
    assert expected is not None, f"{vendor}: {requested!r} is below the declared floor and was sent"
    if vendor == "openrouter":
        assert carried == {"reasoning": {"effort": expected}}
    else:
        assert carried == {"reasoning_effort": expected}


@pytest.mark.parametrize("method", METHODS)
@pytest.mark.parametrize("vocabulary", sorted(COMPATIBLE))
@pytest.mark.parametrize("vendor", ["openrouter", "compatible"])
async def test_compatible_wires_take_only_the_declared_rungs(vendor, vocabulary, method):
    from agents.core.llm.openrouter import OpenRouterBackend
    from agents.core.llm.providers import ProviderProfile

    declarations = COMPATIBLE[vocabulary]
    declared = tuple(level for level in LADDER if level in declarations.get("m", ()))
    for requested in REQUESTS:
        client, seen = _recording_client(_compatible_reply)
        profile = ProviderProfile(vendor, vendor, "openai-compatible",
                                  capabilities={"reasoning-effort"})
        backend = OpenRouterBackend(client=client, profile=profile,
                                    effort_declarations=declarations)
        try:
            outcome, payload = await _send(backend, method, "m", requested, seen)
            check_compatible(vendor, declared, requested, outcome, payload)
        finally:
            await client.aclose()


# ── xAI Responses ────────────────────────────────────────────────────────────


def _xai_completed(payload):
    return httpx.Response(200, json={
        "status": "completed",
        "output": [{"type": "message", "id": "message-one", "status": "completed", "role": "assistant",
                    "content": [{"type": "output_text", "text": "ok"}]}],
        "usage": {"input_tokens": 10, "input_tokens_details": {"cached_tokens": 0},
                  "output_tokens": 2, "output_tokens_details": {"reasoning_tokens": 0}}})


@pytest.mark.parametrize("method", ["generate", "generate_tool_turn"])
@pytest.mark.parametrize("model", sorted(XAI))
async def test_xai_wire_takes_only_the_grok_rungs(model, method):
    from agents.core.llm.provider_replay import replay_scope
    from agents.core.llm.request_context import session_scope
    from agents.core.llm.responses_dialect import ResponsesRefused
    from agents.core.llm.xai import XAIBackend

    accepted = XAI[model]
    for requested in REQUESTS:
        seen = []
        backend = XAIBackend("fixture", transport=httpx.MockTransport(
            lambda request, seen=seen: seen.append(json.loads(request.content))
            or _xai_completed(None)))
        try:
            # A tool turn on this wire runs inside the turn's replay scope, as in production.
            with session_scope("h364"), replay_scope():
                if not accepted:
                    # A Grok id the adapter does not list is refused whole, before sending.
                    with pytest.raises(ResponsesRefused):
                        await _send(backend, method, model, requested, seen)
                    assert seen == []
                    continue
                outcome, payload = await _send(backend, method, model, requested, seen)
        finally:
            await backend.aclose()
        if outcome == "refused":
            assert requested is not None and accepted
            assert nearest_weaker(requested, accepted) is None
            continue
        carried = payload.get("reasoning")
        if requested is None or not accepted:
            assert carried is None, f"{model}: carried {carried!r}"
        else:
            assert carried == {"effort": nearest_weaker(requested, accepted)}


# ── a per-run model pin moves the turn; the clamp follows the turn ───────────


def _router(backend, configured_model, route):
    """A governed router whose own policy picks *configured_model* on *backend*."""
    from agents.core.llm.hybrid_router import HybridRouter

    router = HybridRouter.__new__(HybridRouter)
    router._select_backend_inner = lambda agent, prompt: (backend, configured_model, route)
    router._enforce_approved_models = lambda *args: None
    router._compatible_backend = None
    router._backend_name = "lm-studio"
    router._local_available = False
    router._ollama_backend = None
    router._ollama_available = False
    return router


PINS = [
    # (provider, route, configured model, pinned model)
    ("anthropic", "claude", "claude-opus-4-7", "claude-opus-4-5"),     # xhigh/max -> <= high
    ("anthropic", "claude", "claude-opus-4-5", "claude-opus-4-7"),     # the other way round
    ("anthropic", "claude", "claude-opus-4-7", "claude-sonnet-4-5"),   # effort -> budget only
    ("gemini", "cloud-flash", "gemini-3-flash-preview", "gemini-3.1-pro"),   # loses "minimal"
    ("gemini", "cloud-flash", "gemini-3.1-pro", "gemini-2.5-flash"),          # levels -> budgets
]


@pytest.mark.parametrize("provider,route,configured,pinned", PINS)
async def test_a_pinned_turn_is_fitted_to_the_pinned_wire_not_the_configured_one(
        provider, route, configured, pinned):
    from agents.core.llm.anthropic import ClaudeBackend
    from agents.core.llm.gemini import GeminiBackend
    from agents.core.llm.job_selection import SelectionError, current_selection, selection_scope

    for requested in REQUESTS:
        if provider == "anthropic":
            client, seen = _recording_client(_anthropic_reply)
            backend = ClaudeBackend("fixture", model=configured, reasoning_effort="max")
        else:
            client, seen = _recording_client(_gemini_reply(False))
            backend = GeminiBackend("fixture", model=configured, reasoning_effort="high")
        configured_effort = backend.reasoning_effort
        await backend.client.aclose()
        backend.client = client
        router = _router(backend, configured, route)
        try:
            with selection_scope({"model": pinned, "provider": provider}):
                scoped, model, selected_route = router.select_backend("jarvis", "hi")
                assert (model, selected_route) == (pinned, route)
                try:
                    with reasoning_scope(requested):
                        await scoped.generate(model=model, prompt="hi", max_tokens=MAX_TOKENS)
                    outcome, payload = "sent", seen.pop()
                except ReasoningEffortRefused:
                    assert seen == []
                    outcome, payload = "refused", None
                assert seen == []
                assert payload is None or payload.get("model", pinned) == pinned
            # The turn without a reasoning choice inherits the backend's own setting —
            # still clamped for the pinned model, never for the configured one.
            effective = requested if requested is not None else configured_effort
            if provider == "anthropic":
                check_anthropic(pinned, effective, outcome, payload)
            else:
                check_gemini(pinned, effective, outcome, payload)
            # Both scopes closed with the turn: nothing about the pin or the level stuck.
            assert current_selection() is None
            assert selected_reasoning("unset") == "unset"
            assert backend.reasoning_effort == configured_effort
            assert backend.model == configured
            assert router.select_backend("jarvis", "hi")[1] == configured
            with pytest.raises(SelectionError):
                await scoped.generate(model=pinned, prompt="late", max_tokens=MAX_TOKENS)
            assert seen == []
        finally:
            await client.aclose()


def test_every_family_the_table_knows_is_swept_against_a_hand_written_answer():
    """A family added to the capability table without an entry above would reach the
    wire unchecked; this names it instead."""
    from agents.core.llm.reasoning_effort import _ANTHROPIC_TABLE

    swept = {model for model in ANTHROPIC if ANTHROPIC[model]["kind"] is not None}
    uncovered = {pattern for pattern, _ in _ANTHROPIC_TABLE
                 if not any(model.startswith(pattern) for model in swept)}
    assert uncovered == set()
