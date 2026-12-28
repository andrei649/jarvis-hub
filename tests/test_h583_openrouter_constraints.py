"""H583: the owner's OpenRouter constraints hold on every request that reaches OpenRouter.

The hub is the real one and OpenRouter is an HTTP server on loopback, so each claim is read
off the body that server received. A constraint Nerva cannot apply is refused by name: when it
is written, and, when it stands in the store all the same, on the turn, which no other cloud
provider then answers.
"""
import base64
import importlib.util
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest

from agents.core import settings_db
from agents.core.llm.backend_factory import construct_backend
from agents.core.llm.egress import llm_async_client
from agents.core.llm.gemini import GeminiBackend
from agents.core.llm.hybrid_router import ProviderRoutingRefused
from tests.test_cloud_image import cloud, png  # noqa: F401
from tests.test_cloud_image_openrouter_krea import providers as image_providers  # noqa: F401
from tests.test_h276_endpoint_switch import AGENT, MODEL, Provider, hub, turn  # noqa: F401
from tests.test_h276_endpoint_switch import PATH as ENDPOINTS
from tests.test_h277_nous_vision_consumer import body as nous_body
from tests.test_h277_nous_vision_consumer import route as nous_route  # noqa: F401
from tests.test_h277_openrouter_vision_consumer import approved_body
from tests.test_h277_openrouter_vision_consumer import route as vision_route  # noqa: F401
from tests.test_h513_approval_judge_policy import SNAPSHOT, dh, grant, wire_judge  # noqa: F401
from tests.test_settings_db import temp_db  # noqa: F401

LLM = "/api/admin/settings/llm"
UPSTREAM_CHOICE = {"provider", "order", "only", "ignore", "sort", "data_collection", "require_parameters"}


def store(key, value):
    """A row written around the validator, as a damaged or hand-edited store would hold it."""
    settings_db.ensure_initialized()
    conn = settings_db.get_conn()
    try:
        assert conn.execute("UPDATE settings SET value=? WHERE category='llm' AND key=?",
                            (json.dumps(value), key)).rowcount == 1
        conn.commit()
    finally:
        conn.close()


@pytest.fixture
def openrouter(monkeypatch):
    server = Provider("openrouter")
    for name in ("OPENAI_API_KEY", "OPENAI_BASE_URL", "JARVIS_STRICT_LOCAL"):
        monkeypatch.setenv(name, "")
    monkeypatch.setenv("OPENROUTER_BASE_URL", server.url)
    monkeypatch.setenv("OPENROUTER_API_KEY", "or-synthetic-key-0001")
    yield server
    server.stop()


@pytest.fixture
def gemini(monkeypatch):
    """A Gemini key is on the hub as well; every call that reaches Gemini is recorded."""
    calls = []

    async def answer(self, *args, **kwargs):
        calls.append(args)
        return "answer from gemini"

    monkeypatch.setenv("GEMINI_API_KEY", "gemini-synthetic-key-0001")
    for name in ("generate", "generate_stream", "generate_tool_turn"):
        monkeypatch.setattr(GeminiBackend, name, answer)
    return calls


async def choose_openrouter(hub, **rows):  # noqa: F811
    settings_db.put_category("llm", {"compatible_provider": "openrouter", "compatible_model": MODEL,
                                     "cloud_fallback": "always"})
    for key, value in rows.items():
        store(key, value)
    router = hub.orch.llm_router
    router.gemini_api_key = "gemini-synthetic-key-0001"
    await router.detect()
    router.set_cloud_fallback_mode("always")
    return router


async def put(hub, **values):  # noqa: F811
    return await hub.app.put(LLM, json={"values": values, "acknowledge_training": True})


# ── vary the constraints, read the outbound body ────────────────────────────────


async def test_each_saved_privacy_and_fallback_constraint_is_in_the_next_message_sent(hub, openrouter):  # noqa: F811
    await choose_openrouter(hub)
    sent = []
    for change in (
        {},                                                                  # as shipped
        {"openrouter_data_collection": "allow"},
        {"openrouter_data_collection": "deny", "openrouter_order": ["anthropic", "google-vertex"]},
        {"openrouter_only": ["Anthropic", "deepinfra/turbo"]},               # no provider outside the list
        {"openrouter_ignore": ["together"], "openrouter_require_parameters": True},
        {"openrouter_sort": "latency", "openrouter_order": [], "openrouter_only": []},
    ):
        if change:
            saved = await put(hub, **change)
            assert saved.status_code == 200, saved.text
        for path in ("/chat", "/chat/stream"):
            before = len(openrouter.seen)
            await turn(hub, path)
            bodies = [request.body["provider"] for request in openrouter.seen[before:]]
            assert bodies and all(block == bodies[0] for block in bodies)
            sent.append(bodies[0])
    assert sent[::2] == sent[1::2] == [
        {"data_collection": "deny"},
        {"data_collection": "allow"},
        {"order": ["anthropic", "google-vertex"], "data_collection": "deny"},
        {"only": ["anthropic", "deepinfra/turbo"], "order": ["anthropic", "google-vertex"],
         "data_collection": "deny"},
        {"only": ["anthropic", "deepinfra/turbo"], "ignore": ["together"],
         "order": ["anthropic", "google-vertex"], "require_parameters": True, "data_collection": "deny"},
        {"sort": "latency", "ignore": ["together"], "require_parameters": True, "data_collection": "deny"},
    ]


# ── an unsupported constraint is refused by name ────────────────────────────────


@pytest.mark.parametrize("key,value", [
    ("openrouter_allow_fallbacks", False), ("openrouter_zdr", True), ("openrouter_max_price", {"prompt": 1}),
    ("openrouter_quantizations", ["fp8"]), ("openrouter_sort", "cheapest"),
    ("openrouter_data_collection", "maybe"), ("openrouter_only", ["anthropic", "not a slug"]),
])
async def test_saving_a_constraint_nerva_cannot_apply_is_refused_and_changes_nothing(hub, key, value):  # noqa: F811
    before = settings_db.get_category("llm")
    # A usable constraint in the same save is not kept either: half a policy is not the owner's.
    refused = await put(hub, **{"openrouter_ignore": ["together"], key: value})
    assert refused.status_code == 422, refused.text
    assert any(key in detail for detail in refused.json()["details"])
    assert settings_db.get_category("llm") == before


BROKEN = [
    ("openrouter_only", ["anthropic", "not a slug"]),
    ("openrouter_only", ""),             # empty in the wrong shape: not "no list"
    ("openrouter_only", None),
    ("openrouter_only", {}),
    ("openrouter_ignore", " , "),
    ("openrouter_order", 0),
    ("openrouter_sort", "cheapest"),
    ("openrouter_require_parameters", "yes"),
    ("openrouter_require_parameters", None),
    ("openrouter_data_collection", None),
    ("openrouter_data_collection", ""),
]


@pytest.mark.parametrize("key,value", BROKEN)
async def test_a_stored_constraint_that_cannot_be_applied_is_answered_by_no_cloud_provider(
        hub, openrouter, gemini, key, value):  # noqa: F811
    # one stored value per case: all of them in one test ran past the 90 s limit on the Windows lane
    shipped = settings_db.get_value("llm", key)
    for when in ("at start", "while running"):
        router = await choose_openrouter(hub, **({key: value} if when == "at start" else {}))
        store(key, value)
        answers = [json.dumps(await turn(hub, path), ensure_ascii=False) for path in ("/chat", "/chat/stream")]
        for answer in answers:
            assert "Nothing was sent" in answer and f"llm.{key}" in answer, (key, value, when, answer)
        assert openrouter.seen == [] and gemini == [], (key, value, when)
        if when == "at start":
            for ask in (router.select_backend, router.preview_backend):
                for agent in (AGENT, "athena"):
                    with pytest.raises(ProviderRoutingRefused, match=key):
                        ask(agent, "hello")
        store(key, shipped)


async def test_trying_openrouter_before_choosing_it_is_held_to_them_too(hub, openrouter):  # noqa: F811
    address = "/api/admin/integrations/model.openrouter/try"
    store("openrouter_only", ["anthropic"])
    tried = await hub.app.post(address, json={"model": MODEL, "send": True})
    assert tried.status_code == 200, tried.text
    assert [request.body["provider"] for request in openrouter.seen] == [
        {"only": ["anthropic"], "data_collection": "deny"}]
    store("openrouter_only", None)
    refused = await hub.app.post(address, json={"model": MODEL, "send": True})
    assert refused.status_code == 409 and "llm.openrouter_only" in refused.text, refused.text
    assert len(openrouter.seen) == 1


async def test_correcting_the_stored_constraint_brings_openrouter_back_without_a_restart(
        hub, openrouter, gemini):  # noqa: F811
    router = await choose_openrouter(hub, openrouter_only="")
    assert router.settings_moved() is False                  # at rest while nothing changed
    await turn(hub)
    page = (await hub.app.get("/api/admin/integrations")).json()["in_use"]
    assert "llm.openrouter_only" in next(row for row in page if row["id"] == "cloud")["problem"]
    saved = await put(hub, openrouter_only=["anthropic"])
    assert saved.status_code == 200, saved.text
    await turn(hub)
    assert openrouter.seen[-1].body["provider"] == {"only": ["anthropic"], "data_collection": "deny"}
    assert gemini == [] and router.settings_moved() is False


async def test_constraints_that_cannot_be_read_are_not_taken_for_absent_ones(
        hub, openrouter, gemini, monkeypatch):  # noqa: F811
    router = await choose_openrouter(hub, openrouter_only=["anthropic"])

    def unreadable(*_args, **_kwargs):
        raise settings_db.SettingsUnreadable("private diagnostics")

    monkeypatch.setattr(settings_db, "read_setting", unreadable)
    monkeypatch.setattr(settings_db, "read_settings", unreadable)
    answer = await router._compatible_backend.generate(MODEL, "hi")
    assert "cannot be read" in answer and "private diagnostics" not in answer
    await router.detect()
    router.set_cloud_fallback_mode("always")
    with pytest.raises(ProviderRoutingRefused, match="cannot be read"):
        router.select_backend(AGENT, "hello")
    assert openrouter.seen == [] and gemini == []


async def test_choosing_the_route_reads_the_six_constraints_with_one_query(hub, openrouter, monkeypatch):  # noqa: F811
    """It is asked on the hub's event loop, for each message and each preview of a route."""
    router = await choose_openrouter(hub, openrouter_only=["anthropic"])
    opened, connect = [], settings_db.get_conn
    monkeypatch.setattr(settings_db, "get_conn", lambda: opened.append(1) or connect())
    backend = router._compatible_backend
    assert backend.provider_block == {"only": ["anthropic"], "data_collection": "deny"} and len(opened) == 1
    router._check_routing_refusal("cloud", backend)
    assert len(opened) == 2
    store("openrouter_only", None)
    with pytest.raises(ProviderRoutingRefused, match="llm.openrouter_only"):
        router.preview_backend(AGENT, "hello")


async def test_athena_is_told_why_when_openrouter_is_the_only_cloud_provider(hub, openrouter):  # noqa: F811
    router = await choose_openrouter(hub, openrouter_data_collection="")
    router.gemini_api_key = ""
    await router.detect()
    router.set_cloud_fallback_mode("always")
    with pytest.raises(ProviderRoutingRefused, match="llm.openrouter_data_collection"):
        router.select_backend("athena", "hello")
    # A strictly local agent keeps its own reason: it was never going to OpenRouter.
    with pytest.raises(RuntimeError) as local:
        router.select_backend("frigga", "hello")
    assert not isinstance(local.value, ProviderRoutingRefused)


# ── the same constraints on the other ways to OpenRouter ────────────────────────


@pytest.mark.parametrize("settings", [None, "router"])
async def test_a_generic_profile_at_openrouters_address_carries_them_too(temp_db, monkeypatch, settings):  # noqa: F811
    """OPENAI_BASE_URL may name OpenRouter: the address decides who may see the prompt."""
    settings_db.put_category("llm", {"openrouter_only": ["anthropic"]})
    bodies = []

    def answer(request):
        bodies.append(json.loads(request.content))
        return httpx.Response(200, json={"choices": [{"message": {"content": "ok"}, "finish_reason": "stop"}]})

    for base in ("https://openrouter.ai/api/v1", "https://openrouter.ai.example.test/v1", "https://api.openai.com/v1"):
        from agents.core.llm.hybrid_router import HybridRouter
        backend = construct_backend("openai-compatible", model=MODEL, api_key="k", base_url=base,
                                    settings=HybridRouter._admin_setting if settings else None)
        await backend.aclose()
        backend.client = llm_async_client("openai-compatible", base_url=base, transport=httpx.MockTransport(answer))
        assert await backend.generate(MODEL, "hi") == "ok"
        await backend.aclose()
    assert [body.get("provider") for body in bodies] == [
        {"only": ["anthropic"], "data_collection": "deny"}, None, None]


async def test_the_hubs_generic_provider_at_openrouters_address_is_held_to_them(hub, gemini, monkeypatch):  # noqa: F811
    monkeypatch.setenv("OPENAI_API_KEY", "or-synthetic-key-0001")
    monkeypatch.setenv("OPENAI_BASE_URL", "https://openrouter.ai/api/v1")
    settings_db.put_category("llm", {"compatible_provider": "openai-compatible", "compatible_model": MODEL,
                                     "openrouter_only": ["anthropic"]})
    router = hub.orch.llm_router
    router.gemini_api_key = "gemini-synthetic-key-0001"
    await router.detect()
    backend = router._compatible_backend
    # The key given for this address goes to this address, not to the profile's usual host.
    assert str(backend.client.base_url) == "https://openrouter.ai/api/v1/"
    assert backend.provider_block == {"only": ["anthropic"], "data_collection": "deny"}
    store("openrouter_only", "")
    await router.detect()
    router.set_cloud_fallback_mode("always")
    with pytest.raises(ProviderRoutingRefused, match="llm.openrouter_only"):
        router.select_backend(AGENT, "hello")
    assert gemini == []


async def test_the_owners_own_endpoint_at_openrouters_address_is_held_to_them(hub):  # noqa: F811
    created = await hub.app.post(ENDPOINTS, json={
        "key": "alpha", "name": "Alpha", "base_url": "https://openrouter.ai/api/v1", "model": MODEL,
        "auth_type": "none", "data_policy": "unknown", "grant_destination": True})
    assert created.status_code == 200, created.text
    settings_db.put_category("llm", {"openrouter_ignore": ["together"]})
    listing = (await hub.app.get(ENDPOINTS)).json()
    used = await hub.app.put(f"{ENDPOINTS}/alpha/activate", json={
        "expected_revision": listing["endpoints"][0]["revision"], "expected_choice_epoch": listing["choice_epoch"],
        "acknowledge_unknown_price": True, "acknowledge_data_policy": True, "grant_destination": True})
    assert used.status_code == 200, used.text
    backend = hub.orch.llm_router._compatible_backend
    assert backend.profile.id == "custom:alpha"
    assert backend.provider_block == {"ignore": ["together"], "data_collection": "deny"}
    store("openrouter_ignore", " , ")
    with pytest.raises(ProviderRoutingRefused, match="llm.openrouter_ignore"):
        hub.orch.llm_router.select_backend(AGENT, "hello")


def test_an_image_sent_to_openrouter_under_the_custom_name_carries_them(vision_route, monkeypatch):  # noqa: F811
    monkeypatch.setenv("JARVIS_ROLE_VISION_PROVIDER", "openai-compatible")
    monkeypatch.setenv("JARVIS_ROLE_VISION_BASE_URL", "https://openrouter.ai/api/v1")
    monkeypatch.setenv("JARVIS_ROLE_VISION_KEY", "or-synthetic-key-0001")
    store("openrouter_ignore", ["together"])
    from tests.test_composer_vision import DESCRIBE, PNG, STATUS
    status = vision_route.client.get(STATUS).json()
    assert status["configured"], status
    request = {"prompt": "What is shown?", "images": [PNG], "remote_ack": True,
               "expected_destination": status["destination"], "expected_binding": status["binding"]}
    sent = vision_route.client.post(DESCRIBE, json=request)
    assert sent.status_code == 200, sent.text
    assert json.loads(vision_route.sent[0].content)["provider"] == {
        "ignore": ["together"], "data_collection": "deny"}
    store("openrouter_ignore", ["another"])                   # what was reviewed is what may run
    assert vision_route.client.post(DESCRIBE, json=request).status_code == 409
    assert len(vision_route.sent) == 1


@pytest.mark.parametrize("key,value", BROKEN)
def test_an_image_is_not_sent_under_a_constraint_that_cannot_be_applied(vision_route, key, value):  # noqa: F811
    from tests.test_composer_vision import DESCRIBE, STATUS
    request = approved_body(vision_route)
    store(key, value)
    assert vision_route.client.get(STATUS).json()["configured"] is False
    assert vision_route.client.post(DESCRIBE, json=request).status_code in (409, 503)
    assert vision_route.sent == []


def test_the_explicit_openrouter_image_role_still_carries_them(vision_route):  # noqa: F811
    from tests.test_composer_vision import DESCRIBE
    assert vision_route.client.post(DESCRIBE, json=approved_body(vision_route)).status_code == 200
    assert json.loads(vision_route.sent[0].content)["provider"] == {"data_collection": "deny"}


def test_a_video_sent_to_openrouter_under_the_compatible_name_is_bound_to_them(temp_db, monkeypatch):  # noqa: F811
    from agents.core.llm.video_policy import describe_video_data_target
    for name, value in (("PROVIDER", "openai-compatible"), ("MODEL", "vendor/video"), ("KEY", "or-synthetic-key-0001"),
                        ("BASE_URL", "https://openrouter.ai/api/v1"), ("ALLOW_REMOTE", "1")):
        monkeypatch.setenv(f"JARVIS_ROLE_VIDEO_{name}", value)
    settings_db.put_category("llm", {"openrouter_only": ["anthropic"]})
    bound = describe_video_data_target()
    assert json.loads(bound.provider_block) == {"only": ["anthropic"], "data_collection": "deny"}
    assert bound.policy == "unknown"
    monkeypatch.setenv("JARVIS_ROLE_VIDEO_BASE_URL", "https://models.example.test/v1")
    assert describe_video_data_target().provider_block == ""


@pytest.mark.parametrize("temperature_refused", [False, True])
async def test_the_approval_judge_at_openrouters_address_is_held_to_them(
        dh, monkeypatch, temperature_refused):  # noqa: F811
    """The judge is sent the tool, its arguments and the summary of what waits for approval."""
    bodies = []

    def answer(request):
        bodies.append(json.loads(request.content))
        if temperature_refused and "temperature" in bodies[-1]:
            return httpx.Response(400, json={"error": {"message": "Unsupported parameter: temperature",
                                                       "param": "temperature", "code": "unsupported_parameter"}})
        return httpx.Response(200, json={"choices": [{"message": {"content": '{"risk": 4, "why": "Review"}'}}]})

    async def ask(endpoint="https://openrouter.ai/api/v1"):
        judge, _ = await wire_judge(monkeypatch, endpoint=endpoint, handler=answer)
        return await judge.score(SNAPSHOT, judge.status())

    async def refused():
        before = len(bodies)
        with pytest.raises(dh.DataHandlingRefused):
            await ask()
        assert len(bodies) == before

    settings_db.put_category("llm", {"openrouter_only": ["anthropic"]})
    await wire_judge(monkeypatch, endpoint="https://openrouter.ai/api/v1")
    grant(dh)
    assert (await ask())["score"] == 4
    assert len(bodies) == (2 if temperature_refused else 1)
    assert all(body["provider"] == {"only": ["anthropic"], "data_collection": "deny"} for body in bodies)
    # Other limits are another destination: the owner's consent was for the ones shown.
    settings_db.put_category("llm", {"openrouter_only": []})
    await refused()
    grant(dh)
    assert (await ask())["score"] == 4 and bodies[-1]["provider"] == {"data_collection": "deny"}
    store("openrouter_only", "")
    await refused()
    # A server that is not OpenRouter does not know the object, whatever the rows hold.
    await wire_judge(monkeypatch, endpoint="https://openrouter.ai.example.test/v1")
    grant(dh)
    assert (await ask("https://openrouter.ai.example.test/v1"))["score"] == 4 and "provider" not in bodies[-1]


def test_an_adapter_that_cannot_carry_them_is_not_pointed_at_openrouter(temp_db, monkeypatch):  # noqa: F811
    from agents.core.autonomy.approval_judge import describe_data_target
    from agents.core.llm.backend_factory import BackendUnavailable
    for provider in ("lm-studio", "ollama", "anthropic"):
        with pytest.raises(BackendUnavailable, match="chat completions only"):
            construct_backend(provider, model="m", api_key="k", base_url="https://openrouter.ai/api/v1")
    for name, value in (("PROVIDER", "lm-studio"), ("MODEL", "m"), ("KEY", "or-synthetic-key-0001"),
                        ("BASE_URL", "https://openrouter.ai/api"), ("ALLOW_REMOTE", "1")):
        monkeypatch.setenv(f"JARVIS_ROLE_APPROVAL_JUDGE_{name}", value)
    assert describe_data_target() is None
    monkeypatch.setenv("JARVIS_ROLE_APPROVAL_JUDGE_BASE_URL", "https://judge.example.test")
    assert describe_data_target() is not None


# ── pictures made through OpenRouter ────────────────────────────────────────────


async def _picture(images, model):
    images.state.response = lambda: httpx.Response(200, json=(
        {"data": [{"b64_json": base64.b64encode(png((640, 512))).decode()}]} if model == "openai/gpt-image-2" else
        {"choices": [{"message": {"images": [{"image_url": {
            "url": "data:image/png;base64," + base64.b64encode(png((640, 512))).decode()}}]}}]}))
    return images.runtime.submit("blue square", {"backend": "openrouter", "model": model}, "user")


@pytest.mark.parametrize("model", ["openai/gpt-5.4-image-2", "openai/gpt-image-2"])
async def test_a_picture_is_made_under_the_constraints_the_owner_approved(
        temp_db, image_providers, model):  # noqa: F811
    images = image_providers
    settings_db.put_category("llm", {"openrouter_only": ["openai"], "openrouter_sort": "price"})
    wanted = {"sort": "price", "only": ["openai"], "data_collection": "deny"}
    task_id = await _picture(images, model)
    assert images.queue.get(task_id).payload["image"]["provider_routing"] == wanted     # on the card
    await images.worker.apply_decision(task_id, "accept", decided_by="test owner")
    await images.worker.tick()
    assert images.queue.get(task_id).result["status"] == "ok", images.queue.get(task_id).result
    assert [json.loads(request.content)["provider"] for request in images.requests] == [wanted]

    # Changed after the card was shown: the approval no longer covers what would be sent.
    task_id = await _picture(images, model)
    settings_db.put_category("llm", {"openrouter_data_collection": "allow"})
    await images.worker.apply_decision(task_id, "accept", decided_by="test owner")
    await images.worker.tick()
    assert images.queue.get(task_id).status != "done" and len(images.requests) == 1


async def test_the_image_api_refuses_the_one_constraint_it_has_no_field_for(
        temp_db, image_providers, monkeypatch):  # noqa: F811
    from fastapi.testclient import TestClient

    from agents import web
    images = image_providers
    monkeypatch.setattr(web, "USER_TOKEN", "user-token")
    monkeypatch.setattr(web, "orch", SimpleNamespace(cloud_images=images.runtime))
    settings_db.put_category("llm", {"openrouter_require_parameters": True})

    def ask(model):
        return TestClient(web.app).post("/api/media/generate", headers={"X-User-Token": "user-token"}, json={
            "kind": "image", "cloud": True, "backend": "openrouter", "model": model, "prompt": "blue square"})

    refused = ask("openai/gpt-image-2")
    assert refused.status_code == 422 and "llm.openrouter_require_parameters" in refused.json()["reason"]
    assert images.queue.list() == [] and images.requests == []
    # The way out it names works: a model served through chat takes the constraint.
    accepted = ask("openai/gpt-5.4-image-2")
    assert accepted.status_code == 202, accepted.text
    payload = images.queue.get(accepted.json()["task_id"]).payload
    assert payload["image"]["provider_routing"]["require_parameters"] is True


# ── the Nous Portal takes no such object ────────────────────────────────────────


@pytest.mark.parametrize("wire,path", [("chat", "/chat/completions"), ("native", "/messages")])
def test_neither_nous_wire_is_sent_a_routing_object_and_the_person_is_told(nous_route, monkeypatch, wire, path):  # noqa: F811
    """The Portal answers one with HTTP 400 (Hermes 59b2aeef6c7a), and picks the upstream itself."""
    from tests.test_composer_vision import DESCRIBE, STATUS
    monkeypatch.setenv("JARVIS_NOUS_ANTHROPIC_WIRE", wire)
    settings_db.put_category("llm", {"openrouter_only": ["anthropic"], "openrouter_require_parameters": True})
    request = nous_body(nous_route)
    assert "llm.openrouter_* limits do not apply" in nous_route.client.get(STATUS).json()["data_policy_note"]
    assert nous_route.client.post(DESCRIBE, json=request).status_code == 200
    sent, = nous_route.inference
    assert sent.url.path.endswith(path) and not UPSTREAM_CHOICE & set(json.loads(sent.content))


# ── the standalone Jarvis OS server ─────────────────────────────────────────────


def test_the_standalone_server_keeps_notes_from_providers_that_store_them(monkeypatch, tmp_path):
    folder = Path(__file__).resolve().parent.parent / "apps" / "jarvis-os"
    monkeypatch.setattr(sys, "path", [str(folder), *sys.path])
    spec = importlib.util.spec_from_file_location("jarvis_os_h583", folder / "server.py")
    server = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(server)
    monkeypatch.setattr(server, "CONFIG_PATH", tmp_path / "config.json")
    monkeypatch.setattr(server, "retrieve_vault_context", lambda *a, **k: ("A NOTE", []))
    bodies = []

    class Answer:
        def __enter__(self):
            return self

        def __exit__(self, *_exc):
            return False

        def read(self):
            return json.dumps({"choices": [{"message": {"content": '{"reply": "ok"}'}}]}).encode()

    class Opener:
        def open(self, request, timeout=None):
            bodies.append(json.loads(request.data))
            return Answer()

    monkeypatch.setattr(server, "_model_opener", Opener)
    with pytest.raises(ValueError, match="openrouterDataCollection"):
        server.save_config({"openrouterDataCollection": "maybe"})

    def ask(**changes):
        server.save_config({"preferredProvider": "openrouter", "cloudConsent": True, "openrouterKey": "k", **changes})
        server.call_llm("hello", "test", {}, server.load_config())
        return bodies[-1].get("provider")

    assert ask() == {"data_collection": "deny"}
    assert ask(openrouterDataCollection="allow") == {"data_collection": "allow"}
    (tmp_path / "config.json").write_text(json.dumps({
        **json.loads((tmp_path / "config.json").read_text(encoding="utf-8")),
        "openrouterDataCollection": "nonsense"}), encoding="utf-8")
    server.call_llm("hello", "test", {}, server.load_config())
    assert bodies[-1]["provider"] == {"data_collection": "deny"}
    assert ask(openrouterDataCollection="deny", openrouterUrl="https://models.example.test/v1/chat/completions") is None
