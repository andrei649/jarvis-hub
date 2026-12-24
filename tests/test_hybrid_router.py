"""Tests for hybrid LLM router: tokenizer, backend selection, agent policies."""

import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

repo_root = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(repo_root))
sys.path.insert(0, str(repo_root / "agents"))

from core.llm.tokenizer import estimate_tokens, estimate_messages
from core.llm.hybrid_router import (
    DEFAULT_DEEP_MODEL,
    HybridRouter,
    LocalBackendUnavailableError,
    CloudBackendUnavailableError,
    POLICY_LOCAL,
    POLICY_CLOUD,
    POLICY_CLAUDE,
    POLICY_AUTO,
    LOCAL_ONLY_AGENTS,
    CLOUD_ONLY_AGENTS,
    CLAUDE_AGENTS,
    LOCAL_MAX_TOKENS,
    FLASH_MAX_TOKENS,
)
from core.llm.base import LLMBackend
from core.llm.howard_model import Installed
from core.llm.job_selection import SelectionError, selection_scope
from agents.core.turn_notices import open_turn_notices, reset_turn_notices


class FakeBackend(LLMBackend):
    async def generate(self, *a, **kw):
        return "fake"


# ── Tokenizer ──────────────────────────────────────────────────────────


def test_estimate_tokens_empty():
    # "" → 0 tokens with a real tokenizer (tiktoken), 1 with the char fallback (len//4 + 1)
    assert estimate_tokens("") in (0, 1)


def test_estimate_tokens_short():
    count = estimate_tokens("hello world")
    assert count >= 1


def test_estimate_tokens_long():
    count = estimate_tokens("word " * 1000)
    assert count > 0


@pytest.mark.asyncio
async def test_local_backend_aclose_closes_pool():
    """BUG-7: local backends close their httpx pool via aclose()."""
    from core.llm.base import LMStudioBackend, OllamaBackend

    b = LMStudioBackend()
    await b.aclose()
    assert b.client.is_closed
    o = OllamaBackend()
    await o.aclose()
    assert o.client.is_closed


@pytest.mark.asyncio
async def test_router_aclose_closes_active_backend():
    """BUG-7: LLMRouter.aclose() closes the active backend's client pool."""
    from core.llm.router import LLMRouter
    from core.llm.base import LMStudioBackend

    r = LLMRouter()
    r._backend = LMStudioBackend()
    client = r._backend.client
    await r.aclose()
    assert client.is_closed and r._backend is None


def test_estimate_tokens_different_inputs():
    short = estimate_tokens("test")
    medium = estimate_tokens("hello world this is a test" * 10)
    long_text = estimate_tokens("word " * 5000)
    assert short < medium
    assert medium < long_text


def test_estimate_messages_empty():
    assert estimate_messages([]) == 0


def test_estimate_messages_single():
    count = estimate_messages([{"role": "user", "content": "hello"}])
    assert count > 0


def test_estimate_messages_multiple():
    msgs = [
        {"role": "user", "content": "hello"},
        {"role": "assistant", "content": "hi there"},
    ]
    single = estimate_messages(msgs[:1])
    both = estimate_messages(msgs)
    assert both > single


# ── HybridRouter init ─────────────────────────────────────────────────


def test_hybrid_router_init():
    router = HybridRouter(gemini_api_key="")
    assert router.gemini_api_key == ""
    assert not router._local_available
    assert not router._cloud_available


def test_hybrid_router_init_with_key():
    router = HybridRouter(gemini_api_key="test-key")
    assert router.gemini_api_key == "test-key"


# ── Agent policies ────────────────────────────────────────────────────


def test_get_agent_policy_local():
    router = HybridRouter()
    for aid in LOCAL_ONLY_AGENTS:
        assert router.get_agent_policy(aid) == POLICY_LOCAL


def test_get_agent_policy_claude():
    router = HybridRouter()
    for aid in CLAUDE_AGENTS:
        assert router.get_agent_policy(aid) == POLICY_CLAUDE


def test_get_agent_policy_cloud():
    router = HybridRouter()
    for aid in CLOUD_ONLY_AGENTS:
        assert router.get_agent_policy(aid) == POLICY_CLOUD


def test_athena_registry_cannot_remove_cloud_only_policy(monkeypatch):
    import core.llm.hybrid_router as hr

    monkeypatch.setattr(hr, "_registry_policies", lambda: {"athena": "local"})
    assert HybridRouter().get_agent_policy("athena") == POLICY_CLOUD


def test_get_agent_policy_auto():
    router = HybridRouter()
    assert router.get_agent_policy("jarvis") == POLICY_AUTO
    assert router.get_agent_policy("unknown-agent") == POLICY_AUTO


# ── No backends available ─────────────────────────────────────────────


def test_name_no_backends():
    router = HybridRouter()
    assert router.name == "none"


def test_backend_raises_when_none():
    router = HybridRouter()
    with pytest.raises(RuntimeError):
        _ = router.backend


def test_select_backend_raises_when_none():
    router = HybridRouter()
    with pytest.raises(RuntimeError):
        router.select_backend("jarvis", "hello")


def test_select_backend_policy_local_no_local():
    router = HybridRouter()
    with pytest.raises(LocalBackendUnavailableError):
        router.select_backend("frigga", "hello")


def test_select_backend_policy_cloud_no_cloud():
    router = HybridRouter()
    with pytest.raises(RuntimeError):
        router.select_backend("vision", "hello")


# ── Only local available ──────────────────────────────────────────────


def test_select_backend_local_only_short_prompt(monkeypatch):
    router = HybridRouter()
    router._local_available = True
    router._backend = FakeBackend()
    router._backend_name = "lm-studio"
    backend, model, route = router.select_backend("jarvis", "short prompt")
    assert route == "local"


def test_select_backend_local_only_long_prompt_truncated(monkeypatch):
    router = HybridRouter()
    router._local_available = True
    router._backend = FakeBackend()
    router._backend_name = "lm-studio"
    long_prompt = "word " * (LOCAL_MAX_TOKENS * 4)
    backend, model, route = router.select_backend("jarvis", long_prompt)
    assert route == "local-fallback"


def test_select_backend_local_only_policy_local(monkeypatch):
    router = HybridRouter()
    router._local_available = True
    router._backend = FakeBackend()
    # O26-P0.5 (F5): the deep slot needs EVIDENCE the model is actually served —
    # a deep-think agent on a box without it falls through to normal routing.
    router._served_models = {DEFAULT_DEEP_MODEL}
    backend, model, route = router.select_backend("frigga", "hello")
    # frigga is a deep-think agent — routes to local-deep slot (model present)
    assert route == "local-deep"


def test_select_backend_local_only_policy_cloud_fallback(monkeypatch):
    router = HybridRouter()
    router._local_available = True
    router._backend = FakeBackend()
    backend, model, route = router.select_backend("vision", "hello")
    assert route == "local-fallback"


@pytest.mark.parametrize("entrypoint", ["select_backend", "preview_backend", "get_route_name"])
def test_athena_without_cloud_never_selects_usable_local(entrypoint):
    router = HybridRouter()
    router._local_available = True
    router._backend = FakeBackend()
    with pytest.raises(CloudBackendUnavailableError, match="strict-cloud"):
        getattr(router, entrypoint)("athena", "hello")


def test_athena_disallowed_cloud_does_not_use_local(monkeypatch):
    router = HybridRouter(gemini_api_key="test")
    router._local_available = router._cloud_available = True
    router._backend, router._gemini_backend = FakeBackend(), FakeBackend()
    monkeypatch.setattr(router, "_cloud_permitted", lambda: False)
    with pytest.raises(CloudBackendUnavailableError, match="strict-cloud"):
        router.select_backend("athena", "hello")


# ── Only cloud available ──────────────────────────────────────────────


def test_select_backend_cloud_only_short_prompt(monkeypatch):
    router = HybridRouter(gemini_api_key="test")
    router._cloud_available = True
    router._gemini_backend = FakeBackend()
    backend, model, route = router.select_backend("jarvis", "short")
    assert route == "cloud-flash"


def test_select_backend_cloud_only_long_prompt(monkeypatch):
    router = HybridRouter(gemini_api_key="test")
    router._cloud_available = True
    router._gemini_backend = FakeBackend()
    long_prompt = "word " * (LOCAL_MAX_TOKENS * 4)
    backend, model, route = router.select_backend("jarvis", long_prompt)
    assert route == "cloud-flash"


def test_select_backend_cloud_only_policy_cloud(monkeypatch):
    router = HybridRouter(gemini_api_key="test")
    router._cloud_available = True
    router._gemini_backend = FakeBackend()
    backend, model, route = router.select_backend("athena", "hello")
    assert route == "cloud"


@pytest.mark.asyncio
async def test_athena_uses_synthetic_cloud_backend_without_local_generation():
    router = HybridRouter(gemini_api_key="test")
    local, cloud = FakeBackend(), FakeBackend()
    router._local_available = router._cloud_available = True
    router._backend, router._gemini_backend = local, cloud
    backend, model, route = router.select_backend("athena", "hello")
    assert (backend, model, route) == (cloud, router._gemini_model, "cloud")
    assert await backend.generate(model, "hello") == "fake"


def test_athena_job_provider_pin_cannot_substitute_local():
    router = HybridRouter(gemini_api_key="test")
    router._local_available = router._cloud_available = True
    router._backend, router._gemini_backend = FakeBackend(), FakeBackend()
    router._backend.context_window = lambda _model: 8192
    router._backend_name = "lm-studio"
    with selection_scope({"provider": "lm-studio"}), pytest.raises(CloudBackendUnavailableError, match="strict-cloud"):
        router.select_backend("athena", "hello")


@pytest.mark.parametrize("override", ["active-model", "job-pin"])
def test_athena_local_committee_override_is_refused(monkeypatch, override):
    router = HybridRouter(gemini_api_key="test")
    router._local_available = router._cloud_available = True
    router._backend, router._gemini_backend = FakeBackend(), FakeBackend()
    monkeypatch.setattr(router, "resolve_moa_preset", lambda *_: (FakeBackend(), "moa:local", "local-moa"))
    if override == "active-model":
        router._local_model = "moa:local"
        with pytest.raises(CloudBackendUnavailableError, match="strict-cloud"):
            router.select_backend("athena", "hello")
    else:
        with selection_scope({"model": "moa:local"}), pytest.raises(CloudBackendUnavailableError, match="strict-cloud"):
            router.select_backend("athena", "hello")


@pytest.mark.parametrize("member_route", ["local", "cloud"])
def test_athena_committee_members_obey_cloud_only_route(monkeypatch, member_route):
    router = HybridRouter(gemini_api_key="test")
    router._cloud_available = True
    committee = SimpleNamespace(_proposers=[("one", FakeBackend(), "model", member_route)], _agg_route="cloud")
    router._local_model = "moa:team"
    monkeypatch.setattr(router, "resolve_moa_preset", lambda *_: (committee, "moa:team", "hybrid-moa"))
    if member_route == "local":
        with pytest.raises(CloudBackendUnavailableError, match="strict-cloud"):
            router.select_backend("athena", "hello")
    else:
        assert router.select_backend("athena", "hello") == (committee, "moa:team", "hybrid-moa")


def test_athena_active_local_committee_is_refused(monkeypatch):
    import core.llm.moa as moa

    router = HybridRouter(gemini_api_key="test")
    router._local_available = router._cloud_available = True
    router._backend, router._gemini_backend = FakeBackend(), FakeBackend()
    monkeypatch.setattr(moa, "get_active_preset_name", lambda: "team")
    monkeypatch.setattr(moa, "get_preset", lambda _name: SimpleNamespace(is_pure_local=True))
    monkeypatch.setattr(router, "resolve_moa_preset", lambda *_: (FakeBackend(), "moa:team", "local-moa"))
    with pytest.raises(CloudBackendUnavailableError, match="strict-cloud"):
        router.select_backend("athena", "hello")


@pytest.mark.parametrize("destination", ["loopback", "lan"])
def test_athena_refuses_known_local_custom_compatible_endpoint(destination):
    router = HybridRouter(gemini_api_key="test")
    router._cloud_available = True
    router._gemini_backend = FakeBackend()
    custom = FakeBackend()
    custom._custom_endpoint_runtime = SimpleNamespace(endpoint=SimpleNamespace(destination_class=destination))
    router._compatible_backend, router._compatible_model = custom, "custom-model"
    with pytest.raises(CloudBackendUnavailableError, match="strict-cloud"):
        router.select_backend("athena", "hello")


@pytest.mark.parametrize("url", ["http://127.0.0.1:1234/v1", "http://modelbox.lan:1234/v1",
                                "http://127.0.0.1:1234/custom/inference",
                                "http://modelbox.lan:1234/custom/inference"])
@pytest.mark.parametrize("provider_id", ["openai-compatible", "openrouter"])
def test_athena_refuses_known_local_legacy_compatible_endpoint(url, provider_id):
    router = HybridRouter(gemini_api_key="test")
    router._cloud_available = True
    router._gemini_backend = FakeBackend()
    compatible = FakeBackend()
    compatible.base_url = url
    router._compatible_backend, router._compatible_model = compatible, "custom-model"
    router._compatible_provider_id = provider_id
    with pytest.raises(CloudBackendUnavailableError, match="strict-cloud"):
        router.select_backend("athena", "hello")


@pytest.mark.parametrize("provider_id", ["openai-compatible", "openrouter"])
def test_athena_accepts_public_legacy_compatible_endpoint_with_custom_path(provider_id):
    router = HybridRouter(gemini_api_key="test")
    router._cloud_available = True
    router._gemini_backend = FakeBackend()
    compatible = FakeBackend()
    compatible.base_url = "https://models.example.com/custom/inference"
    router._compatible_backend, router._compatible_model = compatible, "custom-model"
    router._compatible_provider_id = provider_id
    assert router.select_backend("athena", "hello") == (
        compatible, "custom-model", "cloud-compatible")


@pytest.mark.parametrize("agent_id,destination", [("athena", "public"), ("jarvis", "loopback")])
def test_custom_compatible_keeps_per_agent_routing(agent_id, destination):
    router = HybridRouter(gemini_api_key="test")
    router._cloud_available = True
    router._gemini_backend = FakeBackend()
    custom = FakeBackend()
    custom._custom_endpoint_runtime = SimpleNamespace(endpoint=SimpleNamespace(destination_class=destination))
    router._compatible_backend, router._compatible_model = custom, "custom-model"
    assert router.select_backend(agent_id, "hello") == (custom, "custom-model", "cloud-compatible")


def test_athena_direct_committee_resolution_refuses_local_member(monkeypatch):
    import core.llm.moa as moa

    router = HybridRouter(gemini_api_key="test")
    router._cloud_available = True
    committee = SimpleNamespace(_proposers=[("local", FakeBackend(), "qwen", "local")], _agg_route="cloud")
    monkeypatch.setattr(moa, "build_moa_backend", lambda *_: (committee, "moa:team", "hybrid-moa"))
    with pytest.raises(CloudBackendUnavailableError, match="strict-cloud"):
        router.resolve_moa_preset("athena", "team")


def test_athena_committee_refuses_known_local_compatible_member(monkeypatch):
    router = HybridRouter(gemini_api_key="test")
    router._cloud_available = True
    router._local_model = "moa:team"
    custom = FakeBackend()
    custom._custom_endpoint_runtime = SimpleNamespace(endpoint=SimpleNamespace(destination_class="loopback"))
    committee = SimpleNamespace(_proposers=[("custom", custom, "model", "cloud-compatible")], _agg_route="cloud")
    monkeypatch.setattr(router, "resolve_moa_preset", lambda *_: (committee, "moa:team", "hybrid-moa"))
    with pytest.raises(CloudBackendUnavailableError, match="strict-cloud"):
        router.select_backend("athena", "hello")


def test_select_backend_strict_local_never_cloud(monkeypatch):
    """NON-NEGOTIABLE (MOONSHOT §5.1): strict-local agents fail closed — even with a
    cloud backend ready, frigga must never be routed off the machine."""
    router = HybridRouter(gemini_api_key="test")
    router._cloud_available = True
    router._gemini_backend = FakeBackend()
    with pytest.raises(LocalBackendUnavailableError, match="strict-local"):
        router.select_backend("frigga", "hello")


@pytest.mark.parametrize("agent_id,prompt", [
    ("jarvis", "hello"),
    ("jarvis", "word " * (LOCAL_MAX_TOKENS * 4)),
    ("vision", "research task"),
], ids=["short-auto", "long-auto", "claude-policy"])
@pytest.mark.parametrize("entrypoint", ["preview_backend", "select_backend"])
def test_strict_local_switch_uses_native_backend_or_refuses(monkeypatch, agent_id, prompt, entrypoint):
    monkeypatch.setenv("JARVIS_STRICT_LOCAL", "1")
    router = HybridRouter(gemini_api_key="test", anthropic_api_key="test")
    router._cloud_available = router._claude_available = True
    router._gemini_backend = router._claude_backend = FakeBackend()
    router.set_cloud_fallback_mode("always")
    with pytest.raises(LocalBackendUnavailableError):
        getattr(router, entrypoint)(agent_id, prompt)
    router._local_available = True
    router._backend = FakeBackend()
    assert getattr(router, entrypoint)(agent_id, prompt) == (
        router._backend, router._local_model, "local")


@pytest.mark.parametrize("entrypoint", ["preview_backend", "select_backend"])
def test_strict_local_switch_refuses_cloud_only_agent(monkeypatch, entrypoint):
    monkeypatch.setenv("JARVIS_STRICT_LOCAL", "1")
    router = HybridRouter(gemini_api_key="test")
    router._local_available = router._cloud_available = True
    router._backend, router._gemini_backend = FakeBackend(), FakeBackend()
    with pytest.raises(CloudBackendUnavailableError):
        getattr(router, entrypoint)("athena", "hello")


def test_strict_local_switch_keeps_howard_deep_and_job_pins(monkeypatch):
    monkeypatch.setenv("JARVIS_STRICT_LOCAL", "1")
    router = HybridRouter(gemini_api_key="test")
    router._local_available = router._ollama_available = router._cloud_available = True
    router._backend, router._ollama_backend, router._gemini_backend = (
        FakeBackend(), FakeBackend(), FakeBackend())
    router._backend_name = "lm-studio"
    router._served_models = {DEFAULT_DEEP_MODEL}
    assert router.select_backend("howard", "hello") == (
        router._ollama_backend, router.get_howard_model(), "ollama-howard")
    assert router.select_backend("frigga", "hello") == (
        router._backend, DEFAULT_DEEP_MODEL, "local-deep")
    with selection_scope({"provider": "gemini"}), pytest.raises(SelectionError):
        router.select_backend("jarvis", "hello")


def test_registry_llm_policy_is_honored(monkeypatch):
    """agents.yaml is the canonical registry — its llm_policy must drive routing
    (here veronica is registered `claude` but is absent from the in-code CLAUDE_AGENTS set)."""
    import core.llm.hybrid_router as hr

    assert "veronica" not in hr.CLAUDE_AGENTS
    monkeypatch.setattr(hr, "_registry_policies", lambda: {"veronica": "claude"})
    router = HybridRouter(anthropic_api_key="test")
    assert router.get_agent_policy("veronica") == "claude"
    router._claude_available = True
    router._claude_backend = FakeBackend()
    backend, model, route = router.select_backend("veronica", "hello")
    assert route == "claude"


def test_registry_cannot_override_local_only(monkeypatch):
    """The LOCAL_ONLY security floor is code-enforced: a (mis)edited registry entry
    can never pull a strict-local agent to the cloud."""
    import agents.core.llm.hybrid_router as hr

    monkeypatch.setattr(hr, "_registry_policies", lambda: {"frigga": "cloud"})
    router = HybridRouter()
    assert router.get_agent_policy("frigga") == "local"


# ── Both backends available ───────────────────────────────────────────


def test_select_backend_both_short_prompt_uses_local(monkeypatch):
    router = HybridRouter(gemini_api_key="test")
    router._local_available = True
    router._backend = FakeBackend()
    router._cloud_available = True
    router._gemini_backend = FakeBackend()
    backend, model, route = router.select_backend("jarvis", "short")
    assert route == "local"


def test_select_backend_both_long_prompt_uses_cloud(monkeypatch):
    router = HybridRouter(gemini_api_key="test")
    router._local_available = True
    router._backend = FakeBackend()
    router._cloud_available = True
    router._gemini_backend = FakeBackend()
    long_prompt = "word " * (LOCAL_MAX_TOKENS * 4)
    backend, model, route = router.select_backend("jarvis", long_prompt)
    assert route == "cloud-flash"


# ── Route name ────────────────────────────────────────────────────────


def test_get_route_name(monkeypatch):
    router = HybridRouter()
    router._local_available = True
    router._backend = FakeBackend()
    assert router.get_route_name("jarvis", "hello") in ("local",)


def test_name_with_backends(monkeypatch):
    router = HybridRouter(gemini_api_key="test")
    router._backend_name = "lm-studio"
    router._local_available = True
    router._cloud_available = True
    assert "lm-studio" in router.name
    assert "gemini" in router.name


# ── Gemini caching integration ────────────────────────────────────────


def test_gemini_build_payload_with_cache():
    from core.llm.auth_rotation import AuthLease
    from core.llm.gemini_context import GeminiRequestBinding

    gb = GeminiBackend(api_key="test")
    binding = GeminiRequestBinding(
        lease=AuthLease(profile_id="gemini-test", api_key="test"),
        cache_name="cachedContents/abc123",
    )
    with gb.request_scope(binding):
        payload = gb._build_payload("hello", system="be helpful")
    assert "cachedContent" in payload
    assert payload["cachedContent"] == "cachedContents/abc123"
    assert "systemInstruction" not in payload


def test_gemini_build_payload_without_cache():
    gb = GeminiBackend(api_key="test")
    payload = gb._build_payload("hello", system="be helpful")
    assert "cachedContent" not in payload
    assert "systemInstruction" in payload


# ── Gemini backend unit tests (no network) ────────────────────────────

from core.llm.gemini import GeminiBackend
from core.llm.provider_errors import GEMINI_DEGRADED_REPLY


def test_gemini_build_url_generate():
    gb = GeminiBackend(api_key="test")
    url = gb._build_url("gemini-2.5-flash", streaming=False)
    assert "generateContent" in url
    assert "?key=" not in url


def test_gemini_build_url_stream():
    gb = GeminiBackend(api_key="test")
    url = gb._build_url("gemini-2.5-flash", streaming=True)
    assert "streamGenerateContent" in url
    assert url.endswith("?alt=sse")
    assert "?key=" not in url


def test_gemini_build_payload_with_system():
    gb = GeminiBackend(api_key="test")
    payload = gb._build_payload("hello", system="be helpful")
    assert "systemInstruction" in payload
    assert payload["systemInstruction"]["parts"][0]["text"] == "be helpful"


def test_gemini_build_payload_without_system():
    gb = GeminiBackend(api_key="test")
    payload = gb._build_payload("hello")
    assert "systemInstruction" not in payload


def test_gemini_build_payload_params():
    gb = GeminiBackend(api_key="test")
    payload = gb._build_payload("hello", max_tokens=2048, temperature=0.5)
    cfg = payload["generationConfig"]
    assert cfg["maxOutputTokens"] == 2048
    assert cfg["temperature"] == 0.5


def test_gemini_extract_text_normal():
    gb = GeminiBackend(api_key="test")
    data = {"candidates": [{"content": {"parts": [{"text": "Hello there"}]}}]}
    assert gb._extract_text(data) == "Hello there"


def test_gemini_extract_text_multiple_parts():
    gb = GeminiBackend(api_key="test")
    data = {"candidates": [{"content": {"parts": [{"text": "Hello"}, {"text": " world"}]}}]}
    assert gb._extract_text(data) == "Hello world"


def test_gemini_extract_text_no_candidates():
    gb = GeminiBackend(api_key="test")
    assert gb._extract_text({}) == ""


def test_gemini_extract_text_empty_candidates():
    gb = GeminiBackend(api_key="test")
    assert gb._extract_text({"candidates": []}) == ""


@pytest.mark.asyncio
async def test_gemini_generate_network_error(monkeypatch):
    async def mock_post(*a, **kw):
        raise Exception("connection refused")

    monkeypatch.setattr("httpx.AsyncClient.post", mock_post)
    gb = GeminiBackend(api_key="test")
    result = await gb.generate("gemini-2.5-flash", "hello")
    assert result == GEMINI_DEGRADED_REPLY


@pytest.mark.asyncio
async def test_gemini_generate_stream_network_error(monkeypatch):
    class MockACM:
        async def __aenter__(self):
            raise Exception("stream failed")

        async def __aexit__(self, *a):
            pass

    monkeypatch.setattr("httpx.AsyncClient.stream", lambda *a, **kw: MockACM())
    gb = GeminiBackend(api_key="test")
    result = await gb.generate_stream("gemini-2.5-flash", "hello")
    assert result == GEMINI_DEGRADED_REPLY


@pytest.mark.asyncio
async def test_gemini_generate_stream_http_error(monkeypatch):
    """S4: stream should handle HTTP errors without crashing."""

    class MockResponse:
        status_code = 403

        async def aiter_lines(self):
            yield 'data: {"error": "forbidden"}'
            if False:
                yield

        def raise_for_status(self):
            raise Exception("HTTP 403 Forbidden")

    def mock_stream(*a, **kw):
        class MockACM:
            async def __aenter__(self):
                return MockResponse()

            async def __aexit__(self, *a):
                pass

            async def aclose(self):
                pass

        return MockACM()

    monkeypatch.setattr("httpx.AsyncClient.stream", mock_stream)
    gb = GeminiBackend(api_key="test")
    result = await gb.generate_stream("gemini-2.5-flash", "hello")
    assert result == GEMINI_DEGRADED_REPLY


# ── CloudLLMPlugin Gemini support ─────────────────────────────────────

from core.plugins.cloud_llm import CloudLLMPlugin


@pytest.mark.asyncio
async def test_cloud_llm_gemini_unavailable():
    plugin = CloudLLMPlugin()
    result = await plugin.generate("hello", agent_id="jarvis")
    assert "unavailable" in result


@pytest.mark.asyncio
async def test_cloud_llm_gemini_denied():
    plugin = CloudLLMPlugin(gemini_key="test")
    result = await plugin.generate("hello", agent_id="unknown")
    assert "denied" in result


@pytest.mark.asyncio
async def test_cloud_llm_gemini_network_error(monkeypatch):
    async def mock_post(*a, **kw):
        raise Exception("api error")

    monkeypatch.setattr("httpx.AsyncClient.post", mock_post)
    plugin = CloudLLMPlugin(gemini_key="test")
    result = await plugin.generate("hello", "", agent_id="jarvis")
    assert result == GEMINI_DEGRADED_REPLY


def test_cloud_llm_available_with_gemini():
    plugin = CloudLLMPlugin(gemini_key="test")
    assert plugin.available


# ── S0.1 Model Tiering: Claude API for heavy agents ────────────────────


def test_claude_init():
    router = HybridRouter(anthropic_api_key="sk-ant-test")
    assert router.anthropic_api_key == "sk-ant-test"
    assert not router._claude_available


def test_claude_available_after_detect(monkeypatch):
    router = HybridRouter(anthropic_api_key="sk-ant-test")
    router._local_available = True
    router._backend = FakeBackend()
    router._backend_name = "lm-studio"
    router._claude_available = True
    router._claude_backend = FakeBackend()
    assert router._claude_available


def test_claude_agent_policy():
    router = HybridRouter()
    assert router.get_agent_policy("vision") == POLICY_CLAUDE
    assert router.get_agent_policy("steve") == POLICY_CLAUDE


def test_claude_select_backend_for_vision(monkeypatch):
    router = HybridRouter(anthropic_api_key="sk-ant-test")
    router._local_available = True
    router._backend = FakeBackend()
    router._backend_name = "lm-studio"
    router._cloud_available = True
    router._gemini_backend = FakeBackend()
    router._claude_available = True
    router._claude_backend = FakeBackend()
    backend, model, route = router.select_backend("vision", "research task")
    assert route == "claude"
    assert model == "claude-sonnet-4-6"


def test_claude_select_backend_for_steve(monkeypatch):
    router = HybridRouter(anthropic_api_key="sk-ant-test")
    router._local_available = True
    router._backend = FakeBackend()
    router._claude_available = True
    router._claude_backend = FakeBackend()
    backend, model, route = router.select_backend("steve", "system check")
    assert route == "claude"


def test_claude_unavailable_falls_back_to_cloud(monkeypatch):
    router = HybridRouter(gemini_api_key="test")
    router._cloud_available = True
    router._gemini_backend = FakeBackend()
    router._claude_available = False
    backend, model, route = router.select_backend("vision", "research")
    assert route == "cloud-fallback"
    assert model == "gemini-2.5-flash"


def test_claude_unavailable_falls_back_to_local(monkeypatch):
    router = HybridRouter()
    router._local_available = True
    router._backend = FakeBackend()
    router._backend_name = "lm-studio"
    router._claude_available = False
    router._cloud_available = False
    backend, model, route = router.select_backend("steve", "system check")
    assert route == "local-fallback"


def test_get_model_claude_agent():
    router = HybridRouter(anthropic_api_key="sk-ant-test")
    router._claude_available = True
    router._local_available = True
    assert router.get_model("vision") == "claude-sonnet-4-6"
    assert router.get_model("steve") == "claude-sonnet-4-6"


def test_get_model_light_agent():
    router = HybridRouter()
    router._local_available = True
    assert router.get_model("jarvis") == "qwen3:7b"
    assert router.get_model("friday") == "qwen3:7b"


def test_get_model_claude_unavailable():
    router = HybridRouter()
    router._claude_available = False
    router._local_available = True
    assert router.get_model("vision") == "qwen3:7b"


def test_name_includes_claude():
    router = HybridRouter(anthropic_api_key="sk-ant-test")
    router._backend_name = "lm-studio"
    router._local_available = True
    router._cloud_available = True
    router._gemini_backend = FakeBackend()
    router._claude_available = True
    router._claude_backend = FakeBackend()
    assert "lm-studio" in router.name
    assert "claude" in router.name
    assert "gemini" in router.name


# ── Anthropic backend unit tests (no network) ──────────────────────────

from core.llm.anthropic import ClaudeBackend


def test_claude_backend_headers():
    cb = ClaudeBackend(api_key="sk-ant-test")
    headers = cb._headers()
    assert headers["x-api-key"] == "sk-ant-test"
    assert "anthropic-version" in headers


def test_claude_backend_build_messages():
    cb = ClaudeBackend(api_key="sk-ant-test")
    msgs = cb._build_messages("hello", system="be helpful")
    assert msgs[0]["role"] == "user"
    assert msgs[0]["content"] == "hello"


@pytest.mark.asyncio
async def test_claude_generate_network_error(monkeypatch):
    async def mock_post(*a, **kw):
        raise Exception("connection refused")

    monkeypatch.setattr("httpx.AsyncClient.post", mock_post)
    cb = ClaudeBackend(api_key="sk-ant-test")
    result = await cb.generate("claude-sonnet-4-20250514", "hello")
    assert "Claude API error" in result


@pytest.mark.asyncio
async def test_claude_generate_stream_network_error(monkeypatch):
    class MockACM:
        async def __aenter__(self):
            raise Exception("stream failed")

        async def __aexit__(self, *a):
            pass

    monkeypatch.setattr("httpx.AsyncClient.stream", lambda *a, **kw: MockACM())
    cb = ClaudeBackend(api_key="sk-ant-test")
    result = await cb.generate_stream("claude-sonnet-4-20250514", "hello")
    assert "Claude API stream error" in result


# ── Strict-local Howard + the llm.cloud_fallback knob (2026-06-10 audit) ──────


def test_howard_strict_local_never_cloud():
    """Howard (the digital twin) is LOCAL_ONLY — with both local backends down and
    cloud ready, routing must fail closed, never spill the archive to Gemini."""
    router = HybridRouter(gemini_api_key="test")
    router._cloud_available = True
    router._gemini_backend = FakeBackend()
    with pytest.raises(LocalBackendUnavailableError, match="strict-local"):
        router.select_backend("howard", "hello")


def _howard_router(*installed, model="howard-lora-qwen-14b"):
    """A router whose Ollama lists *installed*, with a cloud ready that Howard must not use."""
    router = HybridRouter(gemini_api_key="test")
    router._cloud_available = True
    router._gemini_backend = FakeBackend()
    router._ollama_available = True
    router._ollama_backend = FakeBackend()
    router._backend_name = "ollama"
    router._backend, router._local_available = FakeBackend(), True
    router._howard_model, router._local_model = model, "gemma3:12b"
    router._ollama_installed = Installed.from_rows({"name": name} for name in installed)
    return router


def _howard_answer(router):
    """(backend, model, route) of one Howard turn, and the notes the owner sees under it."""
    notices, token = open_turn_notices()
    try:
        return router.select_backend("howard", "hello"), [notice["text"] for notice in notices]
    finally:
        reset_turn_notices(token)


def test_howard_uses_an_installed_local_model_and_says_so_when_ollama_does_not_have_his():
    router = _howard_router("qwen3:8b", "gemma3:12b")
    (backend, model, route), (note,) = _howard_answer(router)
    assert (backend, model, route) == (router._ollama_backend, "gemma3:12b", "ollama-howard")
    assert "howard-lora-qwen-14b is not installed" in note and "gemma3:12b" in note
    # What the rest of the hub reports as Howard's model is the one that answers.
    assert router.get_model("howard") == router.get_howard_model() == "gemma3:12b"


@pytest.mark.parametrize("chosen, listed", [
    ("jarvis-agentic", "jarvis-agentic:latest"), ("Qwen3:8B", "qwen3:8b"),
    ("hf.co/team/howard:Q4_K_M", "hf.co/team/howard:q4_k_m")])
def test_howard_keeps_the_chosen_model_however_ollama_spells_it(chosen, listed):
    (_backend, model, _route), notes = _howard_answer(_howard_router("gemma3:12b", listed, model=chosen))
    assert model == chosen and notes == []


def test_howard_does_not_take_another_tag_for_his_model():
    (_backend, model, _route), notes = _howard_answer(_howard_router("qwen3:4b", model="qwen3:8b"))
    assert model == "qwen3:4b" and len(notes) == 1


def test_howard_takes_the_default_model_of_lm_studio_before_another_one_of_ollama():
    router = _howard_router("tiny:1b")
    router._backend_name, router._served_models, router._local_model = "lm-studio", {"big-local"}, "big-local"
    (backend, model, route), (note,) = _howard_answer(router)
    assert (backend, model, route) == (router._backend, "big-local", "local-fallback")
    assert "big-local" in note
    # A caller that names Ollama still gets a model that Ollama has.
    assert router.ollama_default_model() == "tiny:1b"


def test_howard_says_so_when_ollama_is_not_running():
    router = _howard_router()
    router._ollama_available, router._ollama_installed, router._backend_name = False, None, "lm-studio"
    (backend, model, route), (note,) = _howard_answer(router)
    assert (backend, model, route) == (router._backend, "gemma3:12b", "local-fallback")
    assert "Ollama was not running" in note and "Start Ollama" in note


@pytest.mark.parametrize("model", ["gpt-oss:120b-cloud", "kimi-k2:cloud"])
def test_howard_never_uses_a_cloud_model_of_ollama_even_a_stored_one(model):
    router = _howard_router("gemma3:12b", model, model=model)
    (_backend, used, _route), (note,) = _howard_answer(router)
    assert used == "gemma3:12b" and "cloud, which Howard never uses" in note
    router._ollama_installed = None            # the list could not be read: still not that one
    with pytest.raises(LocalBackendUnavailableError):
        router.select_backend("howard", "hello")


def test_howard_passes_over_models_that_cannot_chat_or_are_not_approved(monkeypatch):
    router = _howard_router("nomic-embed-text:latest", "qwen3:8b", "phi4:14b")
    assert _howard_answer(router)[0][1] == "qwen3:8b"
    monkeypatch.setattr(router, "approved_models", lambda agent: ["phi4:14b"])
    assert _howard_answer(router)[0][1] == "phi4:14b"


def test_cloud_fallback_never_keeps_oversize_local():
    """/admin llm.cloud_fallback=never: auto agents must not spill to cloud even
    when the prompt outgrows the local window — degrade locally instead."""
    router = HybridRouter(gemini_api_key="test")
    router._cloud_available = True
    router._gemini_backend = FakeBackend()
    router._local_available = True
    router._backend = FakeBackend()
    router.set_cloud_fallback_mode("never")
    long_prompt = "word " * (LOCAL_MAX_TOKENS * 4)
    backend, model, route = router.select_backend("jarvis", long_prompt)
    assert route == "local-fallback"


def test_cloud_fallback_never_without_local_raises():
    router = HybridRouter(gemini_api_key="test")
    router._cloud_available = True
    router._gemini_backend = FakeBackend()
    router.set_cloud_fallback_mode("never")
    with pytest.raises(RuntimeError):
        router.select_backend("jarvis", "hello")


def test_cloud_fallback_always_prefers_cloud():
    router = HybridRouter(gemini_api_key="test")
    router._cloud_available = True
    router._gemini_backend = FakeBackend()
    router._local_available = True
    router._backend = FakeBackend()
    router.set_cloud_fallback_mode("always")
    backend, model, route = router.select_backend("jarvis", "short prompt")
    assert route == "cloud-flash"


def test_cloud_fallback_on_demand_is_default_and_unchanged():
    router = HybridRouter(gemini_api_key="test")
    router._cloud_available = True
    router._gemini_backend = FakeBackend()
    router._local_available = True
    router._backend = FakeBackend()
    assert router._cloud_fallback_mode == "on-demand"
    backend, model, route = router.select_backend("jarvis", "short prompt")
    assert route == "local"


def test_cloud_fallback_mode_validates_input():
    router = HybridRouter()
    router.set_cloud_fallback_mode("bogus")
    assert router._cloud_fallback_mode == "on-demand"
    router.set_cloud_fallback_mode("NEVER ")
    assert router._cloud_fallback_mode == "never"


# ── Configurable routing thresholds (/admin: hybrid_local_max / hybrid_flash_max)


def test_routing_thresholds_default_to_constants():
    router = HybridRouter()
    assert router._local_max == LOCAL_MAX_TOKENS
    assert router._flash_max == FLASH_MAX_TOKENS


def test_set_local_max_positive():
    router = HybridRouter()
    router.set_local_max(200000)
    assert router._local_max == 200000


def test_set_local_max_zero_means_unlimited():
    router = HybridRouter()
    router.set_local_max(0)
    assert router._local_max == sys.maxsize
    router.set_flash_max(-5)
    assert router._flash_max == sys.maxsize


def test_set_local_max_bad_value_falls_back_to_default():
    router = HybridRouter()
    router.set_local_max("not-a-number")
    assert router._local_max == LOCAL_MAX_TOKENS
    router.set_flash_max(None)
    assert router._flash_max == FLASH_MAX_TOKENS


def _mock_net(monkeypatch, router, *, respond, model="loaded-model"):
    """Mock the network probes used by detect(): respond(url)->bool."""
    checked = []

    async def fake_check(url):
        checked.append(url)
        return respond(url)

    async def fake_fetch(url, kind):
        return model

    monkeypatch.setattr(router, "_check", fake_check)
    monkeypatch.setattr(router, "_fetch_loaded_model", fake_fetch)
    return checked


@pytest.mark.asyncio
async def test_detect_honors_custom_lm_studio_url(monkeypatch):
    monkeypatch.delenv("JARVIS_LM_STUDIO_URL", raising=False)
    monkeypatch.delenv("JARVIS_OLLAMA_URL", raising=False)
    router = HybridRouter(gemini_api_key="")
    monkeypatch.setattr(
        router,
        "_admin_setting",
        lambda key, default: {"lm_studio_url": "http://box:9999", "backend_type": "auto"}.get(
            key, default
        ),
    )
    checked = _mock_net(monkeypatch, router, respond=lambda u: "box:9999" in u)
    await router.detect()
    assert router.lm_studio_url == "http://box:9999"
    assert router._backend_name == "lm-studio"
    assert router._backend.base_url == "http://box:9999"
    assert any("box:9999/v1/models" in u for u in checked)


@pytest.mark.asyncio
async def test_detect_env_urls_override_admin_settings_and_howard(monkeypatch):
    """Process env can isolate every local backend, including Howard's Ollama."""
    monkeypatch.setenv("JARVIS_LM_STUDIO_URL", "http://127.0.0.1:9")
    monkeypatch.setenv("JARVIS_OLLAMA_URL", "http://127.0.0.1:10")
    router = HybridRouter(gemini_api_key="")
    monkeypatch.setattr(
        router,
        "_admin_setting",
        lambda key, default: {
            "lm_studio_url": "http://live-admin:1234",
            "ollama_url": "http://live-admin:11434",
            "backend_type": "auto",
        }.get(key, default),
    )
    checked = _mock_net(monkeypatch, router, respond=lambda _url: False)

    await router.detect()

    assert router.lm_studio_url == "http://127.0.0.1:9"
    assert router.ollama_url == "http://127.0.0.1:10"
    assert router._ollama_backend.base_url == "http://127.0.0.1:10"
    assert "http://127.0.0.1:9/v1/models" in checked
    assert checked.count("http://127.0.0.1:10/api/tags") == 2
    assert not any("live-admin" in url for url in checked)


@pytest.mark.asyncio
async def test_backend_type_pins_ollama_skips_lm_studio(monkeypatch):
    router = HybridRouter(gemini_api_key="")
    monkeypatch.setattr(
        router, "_admin_setting", lambda key, default: {"backend_type": "ollama"}.get(key, default)
    )
    checked = _mock_net(monkeypatch, router, respond=lambda u: True)  # everything would respond
    await router.detect()
    assert router._backend_name == "ollama"
    # LM Studio must not even be probed for backend selection when pinned to ollama
    assert not any("/v1/models" in u for u in checked)


@pytest.mark.asyncio
async def test_gemini_model_wired_into_backend_and_route(monkeypatch):
    router = HybridRouter(gemini_api_key="test-key")
    monkeypatch.setattr(
        router,
        "_admin_setting",
        lambda key, default: {"gemini_model": "gemini-2.5-pro"}.get(key, default),
    )
    _mock_net(monkeypatch, router, respond=lambda u: False)  # no local backend
    await router.detect()
    assert router._gemini_model == "gemini-2.5-pro"
    assert router._gemini_backend is not None
    assert router._gemini_backend.model == "gemini-2.5-pro"
    # a cloud-policy agent's route carries the configured model
    _, model, route = router.select_backend("athena", "hi")
    assert route == "cloud" and model == "gemini-2.5-pro"


def test_unlimited_local_keeps_long_prompt_on_local():
    # With the local threshold lifted (0 = unlimited), a prompt that would
    # normally exceed LOCAL_MAX_TOKENS stays on the clean local path instead of
    # degrading to the truncated "local-fallback" tier.
    router = HybridRouter()
    router._local_available = True
    router._backend = FakeBackend()
    router._backend_name = "lm-studio"
    long_prompt = "word " * (LOCAL_MAX_TOKENS * 4)
    # default threshold → fallback tier
    _, _, route_default = router.select_backend("jarvis", long_prompt)
    assert route_default == "local-fallback"
    # unlimited → clean local tier
    router.set_local_max(0)
    _, _, route_unlimited = router.select_backend("jarvis", long_prompt)
    assert route_unlimited in ("local", "local-deep")


# ── Availability flags carry the time they were measured (NEW-1) ──────────────
#
# `detect()` runs at boot and on an admin reconnect — never on a timer — so every
# flag it sets goes stale silently. `/readyz` used to publish the configured
# backend NAME inside a dict called `checks`, which a monitor reads as "the LLM
# check passed" whether or not anything is up. The endpoint can only tell fresh
# from stale if the router records when it last actually probed.

@pytest.mark.asyncio
async def test_probe_age_is_none_before_the_first_detect():
    """Never probed must be distinguishable from probed-and-found-nothing."""
    router = HybridRouter(gemini_api_key="")
    assert router.probe_age_seconds() is None


@pytest.mark.asyncio
async def test_detect_stamps_the_probe_time_when_a_backend_is_found(monkeypatch):
    monkeypatch.delenv("JARVIS_LM_STUDIO_URL", raising=False)
    monkeypatch.delenv("JARVIS_OLLAMA_URL", raising=False)
    router = HybridRouter(gemini_api_key="")
    monkeypatch.setattr(router, "_admin_setting", lambda key, default: default)
    _mock_net(monkeypatch, router, respond=lambda u: "1234" in u)
    await router.detect()
    assert router._local_available is True
    age = router.probe_age_seconds()
    assert age is not None and age < 5.0


@pytest.mark.asyncio
async def test_detect_stamps_the_probe_time_when_nothing_is_up(monkeypatch):
    """The case that matters: no backend found is still a MEASUREMENT, and must
    be stamped. Otherwise a box with the LLM down looks 'never probed' forever."""
    monkeypatch.delenv("JARVIS_LM_STUDIO_URL", raising=False)
    monkeypatch.delenv("JARVIS_OLLAMA_URL", raising=False)
    router = HybridRouter(gemini_api_key="")
    monkeypatch.setattr(router, "_admin_setting", lambda key, default: default)
    _mock_net(monkeypatch, router, respond=lambda u: False)
    await router.detect()
    assert router._local_available is False
    age = router.probe_age_seconds()
    assert age is not None and age < 5.0
