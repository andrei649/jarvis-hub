"""H583 — the owner's OpenRouter routing constraints on every supported request path.

The ``llm.openrouter_*`` rows steer which upstream provider may serve an OpenRouter
request (``tests/test_openrouter_provider_routing.py`` covers the object itself).
This file drives the real router against a temporary settings store and inspects
the outbound request bodies on an in-memory transport; nothing leaves the machine.

* Privacy (``data_collection`` deny / allow) and fallback constraints (``order`` with
  OpenRouter's fallbacks after it; ``order`` with ``only`` and no fallback outside
  the list), changed live, reach the plain, streamed and tool-turn text paths
  identically, and equal what the vision path sends for the same rows.
* A constraint Nerva does not support is refused by name before anything is sent,
  and the owner cannot store one.
* A row the settings validator would refuse (an empty or wrong-typed value written
  around it) or a row the hub cannot read refuses the request on the text paths, as
  it already does on the vision path, instead of sending it without the constraint.
* What the owner sees (docs/TROUBLESHOOTING.md): in a chat turn the H513 data-handling
  check reads the same rows before dispatch and refuses first, naming the row, with an
  error the chat's refusal handlers do not catch (the HUD shows its generic error); a
  refusal at start keeps the OpenRouter route off after the repair until the router
  detects again (a hub restart).
"""

from __future__ import annotations

import io
import json
import sys
from pathlib import Path
from unittest.mock import AsyncMock

repo_root = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(repo_root))
sys.path.insert(0, str(repo_root / "agents"))

import httpx  # noqa: E402
import pytest  # noqa: E402

from agents.core import settings_db  # noqa: E402
from agents.core.llm import vision_openrouter  # noqa: E402
from agents.core.llm.egress import llm_async_client  # noqa: E402
from agents.core.llm.openrouter import OPENROUTER_BASE, OpenRouterBackend  # noqa: E402
from agents.core.llm.provider_routing import ProviderRoutingInvalid  # noqa: E402

_MODEL = "acme/model-a"
_OK = {"choices": [{"message": {"content": "ok"}, "finish_reason": "stop"}]}
_ERROR = "[OpenRouter error]"
_ORDER = ["anthropic", "google-vertex"]

# Fallback constraints, as stored rows and as the object OpenRouter receives.
_FALLBACK = (
    # Try these first; OpenRouter may still fall back to any other upstream.
    ({"openrouter_order": _ORDER, "openrouter_only": []}, {"order": _ORDER}),
    # The same order, and no fallback outside it.
    ({"openrouter_order": _ORDER, "openrouter_only": _ORDER}, {"order": _ORDER, "only": _ORDER}),
)


@pytest.fixture
def temp_settings(tmp_path, monkeypatch):
    monkeypatch.setattr(settings_db, "DB_PATH", tmp_path / "settings.db")
    monkeypatch.setattr(settings_db, "_initialized", False)
    monkeypatch.setattr(settings_db, "_wal_set", False)
    monkeypatch.setenv("JARVIS_HOME", str(tmp_path / "data"))
    return tmp_path


async def _router(monkeypatch, stored, *, before_detect=None):
    """HybridRouter.detect() over the temporary store, OpenRouter as the compatible route."""
    from agents.core.llm.hybrid_router import HybridRouter
    from agents.core.llm.router import LLMRouter

    monkeypatch.setenv("OPENROUTER_API_KEY", "or-test-key")
    for name in ("OPENROUTER_BASE_URL", "OPENAI_BASE_URL", "GEMINI_API_KEY", "GEMINI_API_KEYS",
                 "ANTHROPIC_API_KEY", "ANTHROPIC_API_KEYS"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(LLMRouter, "detect", AsyncMock())
    monkeypatch.setattr(HybridRouter, "_check", AsyncMock(return_value=False))
    settings_db.put_category("llm", {"compatible_provider": "openrouter",
                                     "compatible_model": _MODEL, **stored})
    if before_detect is not None:
        before_detect()
    router = HybridRouter()
    await router.detect()
    return router


def _wire(bodies):
    """The real egress client over an in-memory transport that records every body."""
    def handler(request):
        bodies.append(json.loads(request.content))
        return httpx.Response(200, json=_OK)

    return llm_async_client("openrouter", base_url=OPENROUTER_BASE,
                            transport=httpx.MockTransport(handler))


def _capture(backend):
    bodies = []
    backend.client = _wire(bodies)
    return bodies


async def _every_text_path(backend):
    """One request on each text path: plain, streamed, tool turn. Their answers."""
    plain = await backend.generate(_MODEL, "hi")
    streamed = await backend.generate_stream(_MODEL, "hi")
    turn = await backend.generate_tool_turn(_MODEL, [{"role": "user", "content": "hi"}], [])
    return plain, streamed, turn.content


def _unreadable_routing_rows(monkeypatch):
    """The store cannot be read and the hub holds no earlier value of the routing rows:
    ``settings_db.get_value`` raises ``SettingsUnreadable`` for them, as it does then."""
    real = settings_db.get_value

    def get_value(category, key, default=None):
        if category == "llm" and key.startswith("openrouter_"):
            raise settings_db.SettingsUnreadable("Settings store is unreadable")
        return real(category, key, default)

    monkeypatch.setattr(settings_db, "get_value", get_value)
    return real


# ── privacy and fallback constraints, varied, on every path ─────────────────


async def test_privacy_and_fallback_constraints_reach_every_text_path_and_match_vision(
        temp_settings, monkeypatch):
    router = await _router(monkeypatch, {})
    backend = router._compatible_backend
    bodies = _capture(backend)
    for privacy in ("deny", "allow"):
        for rows, fallback in _FALLBACK:
            change = {"openrouter_data_collection": privacy, **rows}
            assert settings_db.validate_category("llm", change) == []
            settings_db.put_category("llm", change)
            before = len(bodies)
            assert await _every_text_path(backend) == ("ok", "ok", "ok")
            expected = {**fallback, "data_collection": privacy}
            assert [body["provider"] for body in bodies[before:]] == [expected] * 3
            # The vision path reads the same rows and sends the same object.
            assert vision_openrouter.current_provider_block() == expected
    assert len(bodies) == 12
    await router.aclose()


# ── an unsupported constraint is refused ────────────────────────────────────

_UNSUPPORTED = [("zdr", True), ("allow_fallbacks", False), ("max_price", {"prompt": 1}),
                ("quantizations", ["fp8"])]


@pytest.mark.parametrize("constraint,value", _UNSUPPORTED)
def test_an_unsupported_constraint_is_refused_by_name(constraint, value):
    bodies = []
    with pytest.raises(ProviderRoutingInvalid, match=f"unsupported.*{constraint}"):
        OpenRouterBackend(api_key="k", client=_wire(bodies),
                          provider_routing={"data_collection": "deny", constraint: value})
    assert bodies == []


@pytest.mark.parametrize("constraint,value", _UNSUPPORTED)
async def test_an_unsupported_constraint_from_a_live_reader_sends_nothing(constraint, value, caplog):
    knobs = {"data_collection": "deny"}
    bodies = []
    backend = OpenRouterBackend(api_key="k", client=_wire(bodies),
                                provider_routing=lambda: dict(knobs))
    assert await backend.generate(_MODEL, "hi") == "ok"
    knobs[constraint] = value
    assert await _every_text_path(backend) == (_ERROR,) * 3
    await backend.aclose()
    assert len(bodies) == 1
    refusals = [r.getMessage() for r in caplog.records if "refused before sending" in r.getMessage()]
    assert len(refusals) == 3
    assert all("unsupported" in line and constraint in line for line in refusals)


def test_the_owner_cannot_store_an_unsupported_constraint(temp_settings):
    from agents.cli.nerva import EXIT_FAILED, Context, main

    out, err = io.StringIO(), io.StringIO()
    ctx = Context(environ={}, out=out, err=err, inp=io.StringIO(""),
                  client_factory=lambda env: None)
    assert main(["config", "set", "llm.openrouter_zdr", "true"], context=ctx) == EXIT_FAILED
    assert "not a declared setting" in err.getvalue()
    # The HUD write path leaves it out and names it; nothing is stored.
    assert settings_db.put_category("llm", {"openrouter_zdr": True}) == (0, ["openrouter_zdr"])
    assert settings_db.read_setting("llm", "openrouter_zdr") == (False, None)


# ── a malformed or unreadable row refuses the request, as on the vision path ─

_MALFORMED = [
    ("openrouter_only", False), ("openrouter_only", ""), ("openrouter_ignore", None),
    ("openrouter_order", 0), ("openrouter_data_collection", ""),
    ("openrouter_require_parameters", 0),
]


@pytest.mark.parametrize("key,value", _MALFORMED)
async def test_a_row_the_validator_refuses_refuses_every_text_path(
        temp_settings, monkeypatch, caplog, key, value):
    router = await _router(monkeypatch, {"openrouter_only": ["anthropic"]})
    backend = router._compatible_backend
    bodies = _capture(backend)
    assert settings_db.validate_category("llm", {key: value})      # the settings page refuses it
    settings_db.put_category("llm", {key: value})                  # written around the validator
    assert await _every_text_path(backend) == (_ERROR,) * 3
    assert bodies == []
    assert f"llm.{key}" in caplog.text
    with pytest.raises(ValueError):                                # the vision path refuses it too
        vision_openrouter.current_provider_block()
    # Repaired through the validated path, the next request carries the constraint again.
    default = next(d["value"] for d in settings_db.DEFAULTS
                   if d["category"] == "llm" and d["key"] == key)
    repair = {key: default, "openrouter_only": ["anthropic"]}
    assert settings_db.validate_category("llm", repair) == []
    settings_db.put_category("llm", repair)
    assert await backend.generate(_MODEL, "hi") == "ok"
    assert bodies[0]["provider"] == {"only": ["anthropic"], "data_collection": "deny"}
    await router.aclose()


@pytest.mark.parametrize("key,value", _MALFORMED)
async def test_in_a_chat_turn_the_data_handling_check_refuses_the_malformed_row_first(
        temp_settings, monkeypatch, key, value):
    """A HUD chat turn runs the H513 data-handling check before dispatch, and the check
    reads the same rows (``data_handling.resolve`` asks the backend for its live object).
    A malformed row stops the turn there, naming the row, and nothing is sent. The error
    is no ``DataHandlingRefused`` or other ``RuntimeError``, so the stream's refusal
    handlers let it through and the HUD shows its generic error; the security posture
    (the Trust page) lists no data-handling provider until the row is repaired."""
    from agents.core.commands import Principal
    from agents.core.llm import data_handling
    from agents.core.orchestrator import bind_turn_principal, reset_turn_principal
    from agents.core.routers.security import _data_handling_posture

    monkeypatch.setattr(data_handling, "_scope_key", lambda: b"synthetic-h583-scope-key")
    router = await _router(monkeypatch, {"openrouter_only": ["anthropic"]})
    backend = router._compatible_backend
    bodies = _capture(backend)
    token = bind_turn_principal(Principal(channel="web", admin=True))     # the owner at the HUD
    try:
        def check(**kw):
            return router.check_data_handling(backend, _MODEL, "cloud", **kw)

        def posture_providers():
            return [row["provider"] for row in _data_handling_posture(router)["providers"]]

        assert check(actual_use=False)["provider"] == "openrouter"
        assert "openrouter" in posture_providers()
        assert settings_db.validate_category("llm", {key: value})      # the settings page refuses it
        settings_db.put_category("llm", {key: value})                  # written around the validator
        with pytest.raises(ProviderRoutingInvalid, match=rf"^llm\.{key}: ") as refused:
            check(actual_use=False)                                    # the check before dispatch
        assert not isinstance(refused.value, RuntimeError)
        with pytest.raises(ProviderRoutingInvalid, match=rf"^llm\.{key}: "):
            check()                                                    # the check before the send
        assert bodies == []
        assert posture_providers() == []
        # Repaired while the hub runs: the next turn passes the check, with no restart.
        default = next(d["value"] for d in settings_db.DEFAULTS
                       if d["category"] == "llm" and d["key"] == key)
        repair = {key: default, "openrouter_only": ["anthropic"]}
        assert settings_db.validate_category("llm", repair) == []
        settings_db.put_category("llm", repair)
        assert check(actual_use=False)["provider"] == "openrouter"
        assert "openrouter" in posture_providers()
    finally:
        reset_turn_principal(token)
    assert bodies == []
    await router.aclose()


@pytest.mark.parametrize("key,value", _MALFORMED[:2])
async def test_a_malformed_row_at_start_leaves_openrouter_off(temp_settings, monkeypatch, caplog,
                                                              key, value):
    router = await _router(monkeypatch, {key: value})
    assert router._compatible_backend is None
    assert "provider routing" in caplog.text.lower()
    # Repaired through the validated path, the route stays off: nothing builds it again
    # until the router detects (a hub restart does).
    repair = {key: ["anthropic"]}
    assert settings_db.validate_category("llm", repair) == []
    settings_db.put_category("llm", repair)
    assert router._compatible_backend is None
    await router.detect()
    backend = router._compatible_backend
    assert isinstance(backend, OpenRouterBackend)
    bodies = _capture(backend)
    assert await backend.generate(_MODEL, "hi") == "ok"
    assert bodies[0]["provider"] == {"only": ["anthropic"], "data_collection": "deny"}
    await router.aclose()


async def test_unreadable_routing_rows_refuse_instead_of_sending_without_them(
        temp_settings, monkeypatch, caplog):
    router = await _router(monkeypatch, {"openrouter_ignore": ["together"]})
    backend = router._compatible_backend
    bodies = _capture(backend)
    real = _unreadable_routing_rows(monkeypatch)
    assert await _every_text_path(backend) == (_ERROR,) * 3
    assert bodies == []
    assert "cannot be read" in caplog.text
    assert "Settings store" not in caplog.text                     # no store detail in the log
    # Readable again: the next request carries the owner's constraint.
    monkeypatch.setattr(settings_db, "get_value", real)
    assert await backend.generate(_MODEL, "hi") == "ok"
    assert bodies[0]["provider"] == {"ignore": ["together"], "data_collection": "deny"}
    await router.aclose()


async def test_routing_rows_unreadable_at_start_leave_openrouter_off(temp_settings, monkeypatch,
                                                                     caplog):
    readable = []
    router = await _router(monkeypatch, {"openrouter_ignore": ["together"]},
                           before_detect=lambda: readable.append(_unreadable_routing_rows(monkeypatch)))
    assert router._compatible_backend is None
    assert "provider routing" in caplog.text.lower()
    # Readable again, the route stays off until the router detects (a hub restart).
    monkeypatch.setattr(settings_db, "get_value", readable[0])
    assert router._compatible_backend is None
    await router.detect()
    backend = router._compatible_backend
    assert isinstance(backend, OpenRouterBackend)
    bodies = _capture(backend)
    assert await backend.generate(_MODEL, "hi") == "ok"
    assert bodies[0]["provider"] == {"ignore": ["together"], "data_collection": "deny"}
    await router.aclose()
