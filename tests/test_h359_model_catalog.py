"""H359: a model is found by the name people use, in a checked list that works offline.

The hub, its routes, the command line and the chat commands are real. Only models.dev is a
stand-in, at the transport of the one request the owner can ask for; providers are loopback
servers. No test reads today's model names out of the list that ships.
"""
import ast
import asyncio
import io
import json
import urllib.error
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest

from agents.cli import nerva
from agents.cli.client import HubClient
from agents.core import settings_db
from agents.core.llm import catalog_identity, model_catalog, vision_catalog
from agents.core.llm.hermes_profiles import upstream_profile
from agents.core.llm.hermes_provider_table import ADOPTED_MODEL_PROVIDER_IDS
from agents.core.llm.providers import DEFAULT_REGISTRY, list_profiles
from agents.core.runtime_commands import choose_model
from agents.core.session_runtime import RuntimeChoiceError
from tests.test_h208_selected_model_proof import BASE, clean, save  # noqa: F401
from tests.test_h276_endpoint_switch import AUTH, ORIGIN, Provider, hub, turn  # noqa: F401
from tests.test_h360_provider_profiles_route import sent
from tests.test_settings_db import temp_db  # noqa: F401

CATALOG = "/api/llm/catalog"


def entry(name, family, released, canonical=None, **more):
    return {"name": name, "family": family, "release_date": released, "canonical_model_id": canonical,
            "modalities": {"input": ["text", "image"], "output": ["text"]}, "tool_call": True, "reasoning": True,
            "reasoning_options": [{"type": "effort", "values": ["high", "low"]}],
            "limit": {"context": 200_000, "output": 8_000}, "cost": {"input": 2, "output": 10}, **more}


def public():
    """A models.dev document: Opal 5.5 is one model at two providers, under three names."""
    return {
        "anthropic": {"models": {
            "opal-5-5": entry("Opal 5.5", "claude-opal", "2027-02-01", "anthropic/opal-5-5"),
            "opal-5-5-20270201": entry("Opal 5.5", "claude-opal", "2027-02-01"),
            "opal-5": entry("Opal 5", "claude-opal", "2027-01-01"),
            "opal-6": entry("Opal 6", "claude-opal", "2027-03-01", status="beta"),
            "opal-4": entry("Opal 4", "claude-opal", "2027-04-01", status="deprecated"),
            "opal-5-5-fast": entry("Opal 5.5 Fast", "claude-opal", "2027-05-01")}},
        "openrouter": {"api": "https://openrouter.ai/api/v1", "models": {
            "anthropic/opal-5.5": entry("Opal 5.5", "claude-opal", "2027-02-01", "anthropic/opal-5-5"),
            "anthropic/opal-5.5:free": entry("Opal 5.5 free", "claude-opal", "2027-02-01", "anthropic/opal-5-5"),
            "acme/quick-2-flash": entry("Quick 2 Flash", "quick-flash", "2027-01-01"),
            "zeta/swift-3-flash": entry("Swift 3 Flash", "swift-flash", "2027-02-01"),
            "acme/painter": entry("Painter", "painter", "2027-01-01", modalities={"input": ["text"], "output": ["image"]}),
            "acme/broken": {"name": "Broken"}}},
        # Somebody else's address under a key Nerva joins.
        "deepseek": {"api": "https://api.deepseek.invalid/v1", "models": {"ds": entry("DS", "ds", "2027-01-01")}},
    }


@pytest.fixture
def models_dev(monkeypatch):
    """models.dev, whose next answer a test sets; ``asked`` holds the requests it got."""
    site = SimpleNamespace(asked=[], answer=lambda: httpx.Response(200, json=public()))

    def respond(request):
        site.asked.append(request)
        return site.answer()

    monkeypatch.setattr(vision_catalog, "_metadata_transport_factory", lambda: httpx.MockTransport(respond))
    return site


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("JARVIS_HOME", str(tmp_path / "home"))
    return tmp_path / "home"


def cli_for(hub):  # noqa: F811
    loop = asyncio.get_running_loop()

    def dial(request, timeout=30.0):
        response = asyncio.run_coroutine_threadsafe(hub.app.request(
            request.get_method(), request.full_url, content=request.data, headers=dict(request.header_items())), loop).result(60)
        if response.status_code >= 400:
            raise urllib.error.HTTPError(request.full_url, response.status_code, "refused", {}, io.BytesIO(response.content))
        return io.BytesIO(response.content)

    async def run(*args, answers=""):
        out, err = io.StringIO(), io.StringIO()
        context = nerva.Context(environ={}, inp=io.StringIO(answers), out=out, err=err, client_factory=lambda _: HubClient(
            ORIGIN, admin_token=AUTH["X-Admin-Token"], opener=dial))
        return await asyncio.to_thread(nerva.main, ["model", *args], context=context), out.getvalue(), err.getvalue()
    return run


# ── the list that ships ──────────────────────────────────────────────────────────

def test_a_hub_that_was_never_online_has_a_checked_list_of_every_joined_provider(home, monkeypatch):
    def no_network(*_args, **_kwargs):
        raise AssertionError("the network was used")

    monkeypatch.setattr(vision_catalog, "_metadata_transport_factory", no_network)
    held = model_catalog.current()
    assert (held.origin, held.problem) == ("shipped", "") and held.as_of
    assert set(held.providers) == set(catalog_identity.CATALOG_KEYS)
    for provider, models in held.providers.items():
        for model in models:
            assert model_catalog.resolve(provider, model.id) == model.id      # an ID always means itself
            assert model_catalog.choice(provider, model.id) == model.id       # also where the hub sends only some
    # Models are grouped across providers, so one search shows several places that serve one.
    assert any(len(row["offers"]) > 3 for row in model_catalog.find("claude")["models"])
    assert not home.exists()                                                  # reading writes nothing


def test_the_desktop_build_carries_the_list():
    """PyInstaller packs only the data files its recipe names."""
    root = Path(__file__).resolve().parents[1]
    recipe = ast.parse((root / "packaging/nerva.spec").read_text(encoding="utf-8"))
    datas = next(node.value for node in recipe.body if isinstance(node, ast.Assign)
                 and any(isinstance(target, ast.Name) and target.id == "datas" for target in node.targets))
    name = repr(model_catalog.BUNDLED.name)
    entry = next((ast.unparse(row) for row in datas.elts if name in ast.unparse(row)), "")
    assert entry.endswith("os.path.join('agents', 'core', 'llm'))"), "the desktop build has no model list"


def test_every_provider_name_means_one_declared_provider_and_every_adopted_name_is_known():
    ids = {profile.id for profile in list_profiles()}
    for alias, provider in catalog_identity.PROVIDER_ALIASES.items():
        assert provider in ids and alias not in ids, alias
        assert catalog_identity.provider_id(alias.upper()) == provider
    for provider in ADOPTED_MODEL_PROVIDER_IDS:
        for alias in upstream_profile(provider).aliases:
            assert catalog_identity.provider_id(alias) == provider, alias
    assert catalog_identity.provider_id("nobody") is None and catalog_identity.provider_id("") is None
    members = [member for _id, _label, routes in catalog_identity.PROVIDER_GROUPS for member in routes]
    assert len(members) == len(set(members)) and set(members) <= ids
    # The registry itself takes no alias, so a signed package may still use such a name.
    with pytest.raises(KeyError):
        DEFAULT_REGISTRY.get("claude")


# ── names ────────────────────────────────────────────────────────────────────────

@pytest.fixture
def listed(home, monkeypatch):
    held = model_catalog.Catalog("2027-06-01T00:00:00+00:00", "refreshed", model_catalog.read_public(public()))
    monkeypatch.setattr(model_catalog, "current", lambda: held)
    return held


@pytest.mark.parametrize(("provider", "typed", "exact"), [
    ("anthropic", "opal-5-5", "opal-5-5"),
    ("anthropic", "Opal 5.5", "opal-5-5"),                       # its name; the undated ID
    ("anthropic", "anthropic/opal-5.5", "opal-5-5"),             # as another provider writes it
    ("anthropic", "OPAL-5-5-20270201", "opal-5-5-20270201"),
    ("anthropic", "opal", "opal-5-5"),                           # the family: newest, not beta, retired or "fast"
    ("anthropic", "opal-latest", "opal-5-5"),
    ("anthropic", "claude-opal", "opal-5-5"),
    ("openrouter", "opal", "anthropic/opal-5.5"),                # not the :free variant
    ("openrouter", "anthropic/opal-5.5:free", "anthropic/opal-5.5:free"),
    ("openrouter", "swift-flash", "zeta/swift-3-flash"),
    ("openrouter", "brand/new-model:nitro", "brand/new-model:nitro"),   # unknown: left as typed
    ("openrouter", "Painter", "Painter"),                        # does not answer in text
    ("deepseek", "DS", "DS"),                                    # not joined: another host
    ("nobody", "opal", "opal"),
    ("anthropic", "", ""),
])
def test_a_name_means_one_exact_model(listed, provider, typed, exact):
    assert model_catalog.resolve(provider, typed) == exact


def test_a_name_that_fits_several_models_is_never_guessed(listed):
    with pytest.raises(model_catalog.AmbiguousModel) as said:
        model_catalog.resolve("openrouter", "flash")
    assert said.value.candidates == ("acme/quick-2-flash", "zeta/swift-3-flash")
    # A provider limited to some models resolves only among them.
    assert model_catalog.resolve("openrouter", "flash", allowed=("acme/quick-2-flash",)) == "acme/quick-2-flash"
    assert model_catalog.resolve("anthropic", "opal", allowed=("opal-4",)) == "opal-4"


@pytest.mark.parametrize("address", [None, "", 7, "http://openrouter.ai/api/v1", "https://openrouter.ai.other.invalid/v1",
                                     "https://openrouter.ai@other.invalid/v1", "https://other.invalid/openrouter.ai", "https://["])
def test_a_provider_is_joined_only_at_its_reviewed_address(address):
    payload = public()
    assert set(model_catalog.read_public(payload)) == {"anthropic", "openrouter"}
    payload["openrouter"]["api"] = address
    assert set(model_catalog.read_public(payload)) == {"anthropic"}
    # Anthropic has no address there; one that appears has not been reviewed.
    payload["anthropic"]["api"] = "https://api.anthropic.invalid/v1"
    assert model_catalog.read_public(payload) == {}


def test_the_model_whose_whole_name_was_typed_is_listed_first(listed):
    found = [row["model"] for row in model_catalog.find("anthropic: opal 5")["models"]]
    assert found[0] == "anthropic/opal-5" and "anthropic/opal-5-5" in found       # not the newer one


# ── refreshing, and what a bad list does ─────────────────────────────────────────

async def test_a_refresh_asks_once_for_the_public_list_and_a_bad_one_changes_nothing(home, models_dev):
    before = model_catalog.summary()
    for answer in (httpx.Response(503), httpx.Response(200, content=b"<html>"), httpx.Response(200, json=[]),
                   httpx.Response(200, json={"acme": {"models": {}}})):
        models_dev.answer = lambda answer=answer: answer
        done = await model_catalog.refresh()
        assert done["ok"] is False and "stays in use" in done["detail"]
        assert model_catalog.summary() == before
    models_dev.answer = lambda: httpx.Response(200, json=public())
    done = await model_catalog.refresh()
    request = models_dev.asked[-1]
    assert (request.method, str(request.url), request.content) == ("GET", "https://models.dev/api.json", b"")
    assert not {"authorization", "cookie"} & set(request.headers)
    held = model_catalog.current()
    assert done["ok"] and held.origin == "refreshed" and len(models_dev.asked) == 5
    # A list that lost most of a provider, or has it at another address, does not replace what was there.
    assert {"anthropic", "openrouter", "deepseek", "zai"} <= set(done["kept"])
    shipped = model_catalog.parse(model_catalog.BUNDLED.read_bytes(), "shipped")
    assert held.providers["deepseek"] == shipped.providers["deepseek"]


async def test_a_damaged_or_older_saved_list_gives_way_to_the_one_that_shipped(home, models_dev):
    assert (await model_catalog.refresh())["ok"]
    saved = model_catalog._saved_path()
    good = saved.read_bytes()
    for bad in (good.replace(b'"schema":1', b'"schema":9'), good[:-200], good.replace(b"200000", b"900000", 1), b"",
                good.replace(b"Claude", b"Clawde", 1), b"[" * 100_000):
        assert bad != good
        saved.write_bytes(bad)
        held = model_catalog.current()
        assert held.origin == "shipped" and "refreshed list cannot be used" in held.problem, bad[:40]
        assert held.models("anthropic")
    old = model_catalog.dump("2020-01-01T00:00:00+00:00", {"zai": ()})
    saved.write_bytes(old)
    assert (model_catalog.current().origin, model_catalog.current().problem) == ("shipped", "")
    saved.write_bytes(good)
    assert model_catalog.current().origin == "refreshed"


# ── the owner's doors ────────────────────────────────────────────────────────────

async def test_the_owner_finds_a_model_by_name_tries_it_and_chooses_the_exact_one(hub, models_dev, monkeypatch):  # noqa: F811
    server = Provider("openrouter")
    try:
        monkeypatch.setitem(DEFAULT_REGISTRY._profiles, "openrouter", replace(
            DEFAULT_REGISTRY.get("openrouter"), default_base_url=server.url))
        monkeypatch.setattr(model_catalog, "CATALOG_KEYS", {
            **catalog_identity.CATALOG_KEYS, "openrouter": ("openrouter", "openrouter.ai")})
        monkeypatch.setattr(model_catalog, "KEEP_BELOW", 0.0)            # the small list stands alone
        monkeypatch.setattr(hub.app._transport.app.state, "runtime_profile", ("default", "default"), raising=False)
        key = "or-synthetic-first-key-000000-1111"
        await save(hub, "model.openrouter", key)
        run = cli_for(hub)

        code, out, err = await run("--refresh-catalog")
        assert code == 0 and "refreshed from models.dev" in out, err
        code, out, err = await run("--find", "opal 5.5")
        assert code == 0, err
        assert "Opal 5.5  (anthropic/opal-5-5, released 2027-02-01)" in out
        # The provider with a key is first, each with its own ID for the same model.
        assert out.index("openrouter  anthropic/opal-5.5  key set") < out.index("anthropic  opal-5-5  no key")
        assert "reads 200,000 tokens" in out and "effort low/high" in out and "list price $2 in, $10 out" in out
        assert (await run("--find", "claude: opal"))[1].count("openrouter") == 0
        code, _out, err = await run("--find", "no-such-model")
        assert code == 1 and "no model with that name" in err

        # Trying takes the names and says what they mean; nothing is chosen by a name.
        code, out, err = await run("--try", "open-router", "opal")
        assert code == 0 and "anthropic/opal-5.5" in out, err
        pair = settings_db.compatible_pair_state()
        for body in ({"model": "opal"}, {"model": "opal", "acknowledge_training": True, "confirm_expensive": True}):
            response = await hub.app.post(f"{BASE}/model.openrouter/use", json=body)
            said = response.json()
            assert (response.status_code, said["error"], said["model"]) == (409, "model_alias", "anthropic/opal-5.5")
        response = await hub.app.post(f"{BASE}/model.openrouter/use", json={"model": "flash"})
        assert response.status_code == 409 and response.json()["candidates"] == ["acme/quick-2-flash", "zeta/swift-3-flash"]
        view = (await hub.app.get("/api/admin/llm/builtin-models")).json()
        response = await hub.app.put("/api/admin/llm/builtin-models", json={
            "revision": view["revision"], "provider": "openrouter", "model": "opal"})
        assert response.status_code == 409 and response.json()["model"] == "anthropic/opal-5.5"
        assert settings_db.compatible_pair_state() == pair and server.seen == []

        # The menu takes the name, shows the exact model before the owner accepts it, and it answers.
        async def typed_row():
            rows = json.loads((await run("--json"))[1])["choices"]
            return 1 + next(i for i, row in enumerate(rows) if (row["provider"], row["model"]) == ("openrouter", None))

        code, out, err = await run("--pick", answers=f"{await typed_row()}\nOpal 5.5\naccept\naccept\n")
        assert code == 0 and '"model": "anthropic/opal-5.5"' in out, err + out
        assert settings_db.get_value("llm", "compatible_model") == "anthropic/opal-5.5"
        await turn(hub)
        assert set(sent(server)) == {(f"Bearer {key}", "anthropic/opal-5.5")}
        code, _out, err = await run("--pick", answers=f"{await typed_row()}\nflash\naccept\n")
        assert code == 1 and "acme/quick-2-flash, zeta/swift-3-flash" in err

        # /model and an agent's own model use the same names; the reply has the exact one.
        settings_db.put_category("llm", {"chat_cloud_models": True})
        hub.orch.load_runtime_settings()
        assert await choose_model(hub.orch, "openrouter:opal", "session") == {
            "provider": "openrouter", "model": "anthropic/opal-5.5"}
        assert await choose_model(hub.orch, "Open-Router:opal", "once") == {
            "provider": "openrouter", "model": "anthropic/opal-5.5"}
        with pytest.raises(RuntimeChoiceError, match="no model named open-router:7b on this hub"):
            await choose_model(hub.orch, "open-router:7b", "session")         # as a local model is written
        with pytest.raises(RuntimeChoiceError, match="acme/quick-2-flash, zeta/swift-3-flash.*Nothing changed"):
            await choose_model(hub.orch, "openrouter:flash", "session")

        # At an address of the owner's own the list says nothing: a name there is an ID.
        monkeypatch.setenv("OPENROUTER_BASE_URL", server.url.replace("127.0.0.1", "localhost"))
        means = (await hub.app.get(CATALOG, params={"provider": "openrouter", "name": "opal"})).json()["means"]
        assert (means["model"], means["about"], means["candidates"]) == ("opal", None, [])
        assert "openrouter" not in {offer["provider"] for row in model_catalog.find("opal")["models"] for offer in row["offers"]}
    finally:
        server.stop()


async def test_only_the_administrator_reads_or_refreshes_the_list_and_a_failure_says_so(hub, models_dev):  # noqa: F811
    guest = {"X-Admin-Token": "", "X-User-Token": "endpoint-switch-user"}
    assert (await hub.app.get(CATALOG, headers=guest)).status_code in (401, 403)
    assert (await hub.app.post(f"{CATALOG}/refresh", headers=guest)).status_code in (401, 403)
    assert models_dev.asked == []
    view = (await hub.app.get(CATALOG, params={"find": "claude", "provider": "Claude", "name": ""})).json()
    assert view["origin"] == "shipped" and view["find"]["models"] and view["means"]["provider"] == "anthropic"
    assert (await hub.app.get(CATALOG, params={"provider": "nobody", "name": "m"})).json()["means"]["provider"] == ""
    assert (await hub.app.get(CATALOG, params={"find": "x" * 201})).status_code == 422
    assert models_dev.asked == []                                       # reading never asks models.dev
    models_dev.answer = lambda: httpx.Response(500)
    failed = await hub.app.post(f"{CATALOG}/refresh")
    assert failed.status_code == 502 and "stays in use" in failed.json()["detail"]
