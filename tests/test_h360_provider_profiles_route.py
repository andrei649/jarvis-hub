"""H360: a provider is one declaration, and a choice can be tried before it is made.

"Acme Cloud" exists nowhere in the product. The tests add its ``ProviderProfile`` to the
shared table, as a build with that declaration has it, and then use only what the owner uses:
the Integrations page's routes, the model picker, the settings and the web chat. A real HTTP
server on loopback stands in for the vendor, so every claim is read off what reached it.
"""
import asyncio
import io
import json
import logging
import os
import sqlite3
import urllib.error
from dataclasses import replace

import pytest

from agents import web
from agents.cli import nerva
from agents.cli.client import HubClient
from agents.core import settings_db
from agents.core.llm import provider_probe, selection_proof
from agents.core.llm.backend_factory import BackendUnavailable, construct_backend
from agents.core.llm.hybrid_router import CloudBackendUnavailableError, LocalBackendUnavailableError
from agents.core.llm.job_selection import pinnable_providers
from agents.core.llm.providers import DEFAULT_REGISTRY, ProviderProfile, compatible_choices
from tests.test_h208_selected_model_proof import (  # noqa: F401
    BASE,
    choose,
    clean,
    cloud,
    cloud_mode,
    listed,
    prove,
    save,
)
from tests.test_h276_endpoint_switch import AGENT, AUTH, MODEL, ORIGIN, Provider, hub, turn  # noqa: F401
from tests.test_h361_provider_packages import _package as package_folder
from tests.test_h361_provider_packages import _stage as stage_package
from tests.test_h361_provider_packages import _store as signed_store
from tests.test_settings_db import temp_db  # noqa: F401

ACME, LARGE, KEY = "acme-cloud", "acme-large", "acme-synthetic-key-000000-7777"
#: The two settings that offer the declared providers.
CHOICES = (("llm", "compatible_provider", compatible_choices), ("autonomy", "subagent_provider", pinnable_providers))


def declare(monkeypatch, profile):
    """Add one declaration, and nothing else."""
    monkeypatch.setitem(DEFAULT_REGISTRY._profiles, profile.id, profile)
    monkeypatch.setattr(provider_probe, "POOLED", provider_probe.POOLED | {profile.id})
    for category, key, declared in CHOICES:
        monkeypatch.setitem(settings_db._SPEC[(category, key)], "opts", ["", *declared()])


@pytest.fixture
def acme(monkeypatch):
    server = Provider("acme")
    monkeypatch.setenv("ACME_CLOUD_API_KEY", "")
    monkeypatch.setenv("ACME_CLOUD_API_KEYS", "")
    monkeypatch.setattr(web.app.state, "runtime_profile", ("default", "default"), raising=False)
    declare(monkeypatch, ProviderProfile(
        id=ACME, display_name="Acme Cloud", backend_kind="openai-compatible", auth_type="bearer",
        auth_env="ACME_CLOUD_API_KEY", default_base_url=server.url, signup_url="https://acme.invalid/keys",
        capabilities=frozenset({"chat", "streaming", "cloud"}), fallback_models=(LARGE,),
        default_headers={"X-Acme-Region": "eu"}, fixed_temperature=0.3, default_aux_model="acme-small",
        data_policy="no-training", data_policy_note="Acme's terms"))
    yield server
    server.stop()


def sent(server):
    return [(row.headers["authorization"], row.body["model"]) for row in server.seen]


async def attempt(hub, body, name=ACME, status=200):  # noqa: F811
    response = await hub.app.post(f"{BASE}/model.{name}/try", json=body)
    assert response.status_code == status, response.text
    return response.json() if status != 200 else response.json()["trial"]


# ── one declaration is enough ────────────────────────────────────────────────────

async def test_a_declared_provider_is_set_up_checked_chosen_and_answers_chats_by_its_declaration_alone(hub, acme):  # noqa: F811
    rows = {row["name"]: row for row in (await hub.app.get(BASE)).json()["integrations"] if row["kind"] == "model"}
    card = rows[ACME]
    assert (card["display_name"], card["selectable"], card["models"], card["key_page"]) == (
        "Acme Cloud", True, [LARGE], "https://acme.invalid/keys")
    assert card["key"]["names"] == ["ACME_CLOUD_API_KEY"] and card["facts"]["data_policy"] == "no-training"

    await save(hub, f"model.{ACME}", KEY)
    response = await hub.app.post(f"{BASE}/model.{ACME}/test", json={})
    assert response.status_code == 200, response.text
    checked = response.json()["test"]
    assert checked["verdict"] in ("ok", "not_proven") and acme.models[0]["Authorization"] == f"Bearer {KEY}"
    report = await hub.app.post("/api/admin/llm/providers/probe", json={"report": True, "provider": ACME})
    assert report.status_code == 200 and "Acme Cloud" in report.text, report.text

    # The model picker offers it with its address, and writes the choice.
    view = (await hub.app.get("/api/admin/llm/builtin-models")).json()
    offered = next(row for row in view["providers"] if row["provider"] == ACME)
    # The declared model first, then what the account's own list named when the key was tested (H680).
    assert offered["configured"] is True and [m["model"] for m in offered["models"]] == [LARGE, MODEL]
    chosen = await hub.app.put("/api/admin/llm/builtin-models", json={
        "revision": view["revision"], "provider": ACME, "model": LARGE, "confirm_expensive": True})
    assert chosen.status_code == 200, chosen.text

    row = await listed(hub)
    assert (row["provider"], row["name"], row["model"], row["ready"]) == (ACME, "Acme Cloud", LARGE, True)
    assert (await prove(hub))["verdict"] == "proven"
    answered = await turn(hub)
    assert "answer from acme" in json.dumps(answered)
    # What the declaration says about its requests is what left.
    assert set(sent(acme)) == {(f"Bearer {KEY}", LARGE)}
    assert {(row.headers["x-acme-region"], row.body["temperature"]) for row in acme.seen} == {("eu", 0.3)}


async def test_a_declared_provider_can_be_a_fallback_a_helper_and_a_job_pin(hub, acme):  # noqa: F811
    from agents.core.llm.auxiliary_routes import provider_choices, route_backend
    from agents.core.llm.fallback_settings import cloud_fallback_providers, provider_host
    from agents.core.llm.job_selection import validate_pins

    await save(hub, f"model.{ACME}", KEY)
    host = acme.url.split("//")[1].split("/")[0]
    catalog = (await hub.app.get("/api/admin/local-fallbacks?include_models=true")).json()["cloud"]
    assert {"provider": ACME, "name": "Acme Cloud", "host": host, "models": [LARGE]} in catalog
    assert ACME in cloud_fallback_providers() and provider_host(ACME) == host
    helper = next(row for row in provider_choices() if row["id"] == ACME)
    assert (helper["text"], helper["default_model"], helper["configured"]) == (True, "acme-small", True)
    assert await route_backend(hub.orch.llm_router, ACME, "acme-small").generate("acme-small", "hello")
    assert sent(acme) == [(f"Bearer {KEY}", "acme-small")]
    validate_pins({"provider": ACME, "model": LARGE})
    assert settings_db.validate_category("autonomy", {"subagent_provider": ACME}) == []


async def test_a_declaration_never_takes_a_strictly_local_agent_to_the_cloud(hub, acme):  # noqa: F811
    await save(hub, f"model.{ACME}", KEY)
    await choose(hub, ACME, LARGE)
    router = hub.orch.llm_router
    assert router.select_backend(AGENT, "hello")[2] == "cloud-compatible"
    for agent in ("frigga", "ultron", "howard"):
        with pytest.raises(LocalBackendUnavailableError):
            router.select_backend(agent, "hello")
    # Its address is on this machine, so the agent that uses only a cloud is refused too.
    with pytest.raises(CloudBackendUnavailableError):
        router.select_backend("athena", "hello")
    assert acme.seen == []


async def test_an_older_install_is_offered_a_newly_declared_provider(hub, acme):  # noqa: F811
    with sqlite3.connect(settings_db.DB_PATH) as conn:
        conn.execute("UPDATE settings SET opts='[\"\", \"openrouter\"]' WHERE key='compatible_provider'")
    settings_db._init_db_fenced()
    for category, key, declared in CHOICES:
        row = next(r for r in settings_db.get_category(category) if r["key"] == key)
        assert row["opts"] == ["", *declared()] and ACME in row["opts"]


def test_every_setting_that_offers_a_provider_is_read_from_the_declarations():
    for category, key, declared in CHOICES:
        assert settings_db._SPEC[(category, key)]["opts"] == ["", *declared()]
    assert {"openrouter", "deepinfra", "xai", "chatgpt-plan", "deepseek"} <= set(compatible_choices())
    assert not {"gemini", "anthropic", "nous", "ollama"} & set(compatible_choices())
    assert {"ollama", "gemini", "xai", "deepseek"} <= set(pinnable_providers())
    assert "chatgpt-plan" not in pinnable_providers()


# ── a declaration that cannot be honoured ────────────────────────────────────────

async def test_a_chosen_provider_no_declaration_has_is_refused_and_no_other_cloud_takes_its_chats(hub, monkeypatch, caplog):  # noqa: F811
    monkeypatch.setenv("GEMINI_API_KEY", "gemini-synthetic-key-0000001")
    with sqlite3.connect(settings_db.DB_PATH) as conn:
        conn.execute("UPDATE settings SET value='\"gone-provider\"' WHERE key='compatible_provider'")
        conn.execute("UPDATE settings SET value='\"some-model\"' WHERE key='compatible_model'")
    settings_db._changed(None, None)
    caplog.set_level(logging.ERROR)
    router = hub.orch.llm_router
    await router.detect()
    router.set_cloud_fallback_mode("always")
    assert router._compatible_backend is None and router._gemini_backend is not None
    assert "Provider gone-provider refused: no declared provider" in caplog.text
    with pytest.raises(LocalBackendUnavailableError):
        router.select_backend(AGENT, "hello")


@pytest.mark.parametrize("like", ["anthropic", "gemini", "xai", "openai-responses"])
def test_a_key_declared_for_one_vendor_is_never_sent_to_the_vendor_whose_dialect_it_speaks(monkeypatch, like):
    """Those adapters dial one fixed address, so a declaration of another one is refused."""
    declare(monkeypatch, replace(
        DEFAULT_REGISTRY.get(like), id=ACME, display_name="Acme", auth_env="ACME_CLOUD_API_KEY", env_vars=(),
        default_base_url="https://api.acme.invalid/v1", model_setting="compatible_model"))
    with pytest.raises(BackendUnavailable, match="requires its fixed authority"):
        construct_backend(ACME, model="gpt-4.1", api_key=KEY)


def test_a_host_that_takes_one_protocol_admits_the_dialect_a_declaration_names_and_no_other(monkeypatch):
    fields = {"id": ACME, "display_name": "Acme", "backend_kind": "openai-compatible", "auth_type": "bearer",
              "auth_env": "ACME_CLOUD_API_KEY", "capabilities": frozenset({"chat", "cloud"})}
    declare(monkeypatch, ProviderProfile(**fields, default_base_url="https://eu.api.openai.com/v1"))
    assert construct_backend(ACME, model=LARGE, api_key=KEY).base_url == "https://eu.api.openai.com/v1"
    declare(monkeypatch, ProviderProfile(**fields, default_base_url="https://api.anthropic.com/v1"))
    with pytest.raises(BackendUnavailable, match="accepts only anthropic_messages"):
        construct_backend(ACME, model=LARGE, api_key=KEY)


@pytest.mark.parametrize("wrong", [{"model_setting": "../x"}, {"model_setting": "acme_model"}, {"stands_alone": 1}, {"default_headers": {"Authorization": "x"}},
                                   {"id": "Acme Cloud"}, {"data_policy": "trust me"}])
def test_an_invalid_declaration_is_refused_when_it_is_written(wrong):
    with pytest.raises(ValueError):
        ProviderProfile(**{"id": ACME, "display_name": "Acme", "backend_kind": "openai-compatible", **wrong})


# ── a choice tried before it is made ─────────────────────────────────────────────

async def test_a_provider_is_tried_with_a_real_call_while_the_chosen_one_keeps_answering(hub, cloud, acme):  # noqa: F811
    await save(hub, "model.openrouter", "or-synthetic-first-key-000000-1111")
    await save(hub, f"model.{ACME}", KEY)
    await choose(hub, "openrouter")
    router = hub.orch.llm_router
    before = (router._compatible_backend, router._compatible_model, settings_db.compatible_pair_state())

    look = await attempt(hub, {"model": LARGE})
    assert (look["provider"], look["model"], look["dialect"], look["used"]) == (ACME, LARGE, "chat_completions", True)
    assert look["host"] == acme.url.split("//")[1].split("/")[0]
    assert look["key"] == {"kind": "key", "name": "ACME_CLOUD_API_KEY", "hint": "…7777"}
    assert look["now"] == {"name": "OpenRouter", "model": MODEL} and "use it" in look["when"]
    assert "frigga" in look["when"] and "every agent except" in look["when"]
    assert look["proof"] is None and acme.seen == cloud.seen == []         # looking sends nothing

    tried = await attempt(hub, {"model": LARGE, "send": True})
    assert (tried["proof"]["verdict"], tried["proof"]["sent"]) == ("proven", 1), tried
    (one,) = acme.seen
    assert (one.headers["authorization"], one.body["model"]) == (f"Bearer {KEY}", LARGE)
    assert [m["content"] for m in one.body["messages"]] == [selection_proof.SYSTEM, selection_proof.MESSAGE]
    assert KEY not in json.dumps(tried)

    # Nothing was chosen: the same adapter, model and saved pair, and the next chat goes there.
    assert (router._compatible_backend, router._compatible_model, settings_db.compatible_pair_state()) == before
    await turn(hub)
    assert len(acme.seen) == 1 and cloud.seen


async def test_a_trial_that_cannot_answer_says_why_and_sends_nothing(hub, acme, monkeypatch):  # noqa: F811
    refused = await attempt(hub, {"model": LARGE, "send": True}, status=409)
    assert refused["error"] == "not_ready" and "No key is set for Acme Cloud (ACME_CLOUD_API_KEY)" in refused["detail"]
    await save(hub, f"model.{ACME}", KEY)
    cloud_mode(hub, "never")
    refused = await attempt(hub, {"model": LARGE, "send": True}, status=409)
    assert "No chat uses Acme Cloud" in refused["detail"] and "llm.cloud_fallback" in refused["detail"]
    cloud_mode(hub, "always")
    monkeypatch.setenv("JARVIS_STRICT_LOCAL", "1")
    refused = await attempt(hub, {"model": LARGE, "send": True}, status=409)
    assert "strictly local" in refused["detail"]
    monkeypatch.setenv("JARVIS_STRICT_LOCAL", "")
    assert acme.seen == []
    acme.status = 401
    proof = (await attempt(hub, {"model": LARGE, "send": True}))["proof"]
    assert (proof["ok"], proof["verdict"]) == (False, "auth")


async def test_a_trial_names_the_provider_that_would_still_answer_and_the_models_that_can_be_chosen(hub, acme, monkeypatch):  # noqa: F811
    await save(hub, f"model.{ACME}", KEY)
    await choose(hub, ACME, LARGE)
    await save(hub, "model.gemini", "gemini-synthetic-key-0000001", acknowledge_training=True)
    refused = await attempt(hub, {"model": "gemini-2.5-flash"}, name="gemini", status=409)
    assert "Acme Cloud is chosen and goes before Google Gemini" in refused["detail"]
    await save(hub, "model.xai", "xai-synthetic-key-00000001", same_key=True)
    refused = await attempt(hub, {"model": "grok-1"}, name="xai", status=409)
    assert "xAI Grok (Responses) takes only grok-4.5 and grok-4.6 here" in refused["detail"]
    assert (await hub.app.post(f"{BASE}/model.nobody/try", json={"model": "m"})).status_code == 404
    assert (await hub.app.post(f"{BASE}/model.{ACME}/try", json={"model": "m", "send": "yes"})).status_code == 422
    guest = await hub.app.post(f"{BASE}/model.{ACME}/try", json={"model": LARGE},
                               headers={"X-Admin-Token": "", "X-User-Token": "endpoint-switch-user"})
    assert guest.status_code in (401, 403) and acme.seen == []


async def test_the_command_line_tries_a_model_and_leaves_the_choice_alone(hub, acme):  # noqa: F811
    loop = asyncio.get_running_loop()

    def dial(request, timeout=30.0):
        response = asyncio.run_coroutine_threadsafe(hub.app.request(
            request.get_method(), request.full_url, content=request.data, headers=dict(request.header_items())), loop).result(60)
        if response.status_code >= 400:
            raise urllib.error.HTTPError(request.full_url, response.status_code, "refused", {}, io.BytesIO(response.content))
        return io.BytesIO(response.content)

    async def run(*args):
        out, err = io.StringIO(), io.StringIO()
        context = nerva.Context(environ={}, inp=io.StringIO(""), out=out, err=err, client_factory=lambda _: HubClient(
            ORIGIN, admin_token=AUTH["X-Admin-Token"], opener=dial))
        return await asyncio.to_thread(nerva.main, ["model", *args], context=context), out.getvalue(), err.getvalue()

    pair = settings_db.compatible_pair_state()
    code, _out, err = await run("--try", ACME, LARGE)
    assert code == 1 and "Nothing was sent. No key is set for Acme Cloud (ACME_CLOUD_API_KEY)" in err
    await save(hub, f"model.{ACME}", KEY)
    code, out, err = await run("--try", ACME, LARGE)
    assert code == 0 and "If you choose it: Acme Cloud  acme-large" in out and "Add --send" in out, err
    assert acme.seen == [] and KEY not in out
    code, out, _err = await run("--try", ACME, LARGE, "--send")
    assert code == 0 and "Proven." in out and sent(acme) == [(f"Bearer {KEY}", LARGE)]
    code, _out, err = await run("--try", "nobody", "m")
    assert code == 1 and "no such provider: nobody" in err
    assert (await run("--send"))[0] != 0
    assert settings_db.compatible_pair_state() == pair


# ── signed packages from an earlier build ────────────────────────────────────────

@pytest.mark.skipif(os.name != "posix", reason="POSIX provider package store")
def test_a_package_signed_before_a_declaration_field_existed_still_loads_and_a_changed_one_does_not(tmp_path, monkeypatch):
    from agents.core.kernel import Decision, Verdict
    from agents.core.llm.providers import packages

    monkeypatch.setenv("JARVIS_ACTION_KERNEL", "1")
    kept, added = packages._profile_payload, ("model_setting", "closed_models", "stands_alone")

    def of_an_earlier_build(profile):
        return {name: value for name, value in kept(profile).items() if name not in added}

    def store(provision=False):
        return signed_store(tmp_path, provision=provision, authorizer=lambda action: Decision(Verdict.GRANT, tier=3))

    monkeypatch.setattr(packages, "_profile_payload", of_an_earlier_build)
    artifact = stage_package(store(provision=True), package_folder(tmp_path)).artifact_id
    monkeypatch.setattr(packages, "_profile_payload", kept)
    record = store().inspect(artifact)
    assert not set(added) & set(record.manifest["profile"]) and record.profile.model_setting == "compatible_model"

    profile, signed = record.profile, record.manifest["profile"]
    assert packages._same_declaration(profile, signed)
    assert not packages._same_declaration(replace(profile, stands_alone=True), signed)
    assert not packages._same_declaration(replace(profile, display_name="Other"), signed)


# ── what an earlier build stored, and what cannot be chosen ──────────────────────

@pytest.mark.parametrize("provider", ["gemini", "anthropic"])
async def test_an_acknowledgment_given_before_the_address_was_declared_still_counts(hub, monkeypatch, provider):  # noqa: F811
    from types import SimpleNamespace

    from agents.core.llm import data_handling

    def scope():
        backend = construct_backend(provider, model="", api_key="synthetic-key-0000000001",
                                    base_url=DEFAULT_REGISTRY.get(provider).default_base_url or "")
        return data_handling.resolve(SimpleNamespace(), backend, backend.model).scope

    now = scope()
    monkeypatch.setattr("agents.core.llm.backend_factory._at_home", lambda _name, _base: None)
    monkeypatch.setitem(DEFAULT_REGISTRY._profiles, provider,
                        replace(DEFAULT_REGISTRY.get(provider), default_base_url=None))
    assert now and now == scope()


async def test_a_model_the_settings_would_refuse_is_not_shown_as_one_that_would_answer(hub):  # noqa: F811
    await save(hub, "model.gemini", "gemini-synthetic-key-0000001", acknowledge_training=True)
    for model in ("no-such-model", "../../x"):
        for send in (False, True):
            refused = await attempt(hub, {"model": model, "send": send}, name="gemini", status=422)
            assert refused["error"] == "model_refused" and "gemini_model" in refused["detail"]
    assert (await attempt(hub, {"model": "gemini-2.5-flash"}, name="gemini"))["used"] is True
