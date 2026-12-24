"""H377: see what a provider's models cost and can do, choose one, and probe the choice.

The routes the Integrations page calls and the ``nerva model`` command, in front of a real hub.
Loopback servers stand in for the vendors, so every claim about what was asked, with which key
and that nothing was generated is read off what reached them.
"""
import asyncio
import io
import json
import urllib.error

import httpx
import pytest

from agents import web
from agents.cli import nerva
from agents.cli.client import HubClient
from agents.core import settings_db
from agents.core.llm import model_catalog, model_facts, provider_models, provider_probe
from agents.core.llm.egress import llm_async_client
from agents.core.llm.model_facts import about
from tests.test_h208_selected_model_proof import BASE, FIRST, USER, clean, save  # noqa: F401
from tests.test_h276_endpoint_switch import AUTH, ORIGIN, Provider, _Handler, hub  # noqa: F401
from tests.test_settings_db import temp_db  # noqa: F401

OPUS, CHEAP = "anthropic/claude-opus-4.6", "deepseek/deepseek-v9"


def openrouter_row(model, prompt="0.000005", completion="0.000025", reads=("text", "image"), writes=("text",)):
    return {"id": model, "name": model, "context_length": 200_000,
            "architecture": {"input_modalities": list(reads), "output_modalities": list(writes)},
            "pricing": {"prompt": prompt, "completion": completion}, "supported_parameters": ["tools", "temperature"]}


class _Vendor(_Handler):
    def do_GET(self):
        self.server.asked.append((self.path, {k.lower(): v for k, v in self.headers.items()}))
        if self.path.split("?")[0].endswith("/key"):
            if "authorization" not in self.server.asked[-1][1]:
                return self.send_error(401)
            return self._send({"data": {"label": "a key"}})
        if isinstance(self.server.listing, bytes):
            self.send_response(200)
            self.send_header("Content-Length", str(len(self.server.listing)))
            self.end_headers()
            return self.wfile.write(self.server.listing)
        return self._send(self.server.listing)


@pytest.fixture
def vendor(monkeypatch):
    """One server that speaks for every vendor of a test; nothing dials a real one."""
    server = Provider("vendor")
    server.RequestHandlerClass, server.asked = _Vendor, []
    server.listing = {"data": [openrouter_row(OPUS), openrouter_row(CHEAP, "0.0000002", "0.0000008", reads=("text",)),
                               openrouter_row("openrouter/auto", "-1", "-1"),
                               openrouter_row("acme/paint-1", writes=("image",))]}
    monkeypatch.setenv("OPENROUTER_BASE_URL", server.url)
    monkeypatch.setattr(provider_probe, "ANTHROPIC_MODELS_URL", f"{server.url}/models")
    monkeypatch.setattr(provider_probe, "GEMINI_MODELS_URL", f"{server.url}/models")
    monkeypatch.setattr(web.app.state, "runtime_profile", ("default", "default"), raising=False)
    provider_models.reset()
    provider_probe.reset()
    yield server
    server.stop()
    provider_models.reset()
    provider_probe.reset()


async def row(hub, name):  # noqa: F811
    listing = (await hub.app.get(BASE)).json()["integrations"]
    return next(r for r in listing if r["id"] == f"model.{name}")


async def post(hub, path, body, status=200):  # noqa: F811
    response = await hub.app.post(f"{BASE}/{path}", json=body)
    assert response.status_code == status, response.text
    return response.json()


def facts(rows, model):
    return next(r["about"] for r in rows if r["model"] == model)


# ── see, choose, probe ───────────────────────────────────────────────────────

async def test_the_owner_sees_prices_and_abilities_then_chooses_a_model_and_probes_it(hub, vendor):  # noqa: F811
    # Before anything is set up, and without asking anyone: what this hub knows itself.
    card = await row(hub, "anthropic")
    sonnet = facts(card["model_facts"], "claude-sonnet-4-6")
    assert sonnet == {**model_catalog.about("anthropic", "claude-sonnet-4-6"),           # its name and dates (H359)
                      "context_tokens": model_catalog.window("anthropic", "claude-sonnet-4-6"),
                      "vision": True, "tools": True, "efforts": ["low", "medium", "high", "max"],
                      "input_usd": 3.0, "output_usd": 15.0, "price_checked": model_catalog.current().as_of[:10]}      # read after the table (H369)
    assert vendor.asked == []

    # OpenRouter says what it has, with its own prices. Its list is public: no key goes with the read.
    await save(hub, "model.openrouter", FIRST)
    got = await post(hub, "model.openrouter/models", {})
    assert [r["model"] for r in got["models"]] == [OPUS, CHEAP, "openrouter/auto"]        # nothing that only paints
    opus, cheap, auto = (r["about"] for r in got["models"])
    assert (opus["input_usd"], opus["output_usd"], opus["vision"], opus["tools"], opus["price_from"]) == (5.0, 25.0, True, True, "provider")
    assert (cheap["input_usd"], cheap["vision"]) == (0.2, False)
    assert (auto["input_usd"], auto["output_usd"]) == (None, None)                          # "it depends" is not a price
    ((path, headers),) = vendor.asked
    assert path == "/v1/models" and "authorization" not in headers and FIRST not in json.dumps(headers)

    chosen = {"model": CHEAP, "acknowledge_training": True, "confirm_expensive": True}
    await post(hub, "model.openrouter/use", chosen)
    assert settings_db.compatible_pair_state()[1:] == ("openrouter", CHEAP)
    assert hub.orch.llm_router._compatible_model == CHEAP
    card = await row(hub, "openrouter")
    assert (card["chosen_model"], card["model_facts"][0]["model"], card["any_model"]) == (CHEAP, CHEAP, True)

    probed = (await post(hub, "model.openrouter/test", {"model": CHEAP}))["test"]
    assert (probed["ok"], probed["model_listed"]) == (True, True) and f"It lists {CHEAP}." in probed["message"]
    with_key = [asked for asked, sent in vendor.asked if sent.get("authorization") == f"Bearer {FIRST}"]
    assert with_key == ["/v1/key"]                                                          # one read proved the key
    assert vendor.seen == []                                                                # nothing was generated


async def test_a_mistyped_model_is_found_when_it_is_chosen_and_never_corrected_silently(hub, vendor):  # noqa: F811
    await save(hub, "model.openrouter", FIRST)
    typo = "anthropic/claude-opus-4-6"
    await post(hub, "model.openrouter/use", {"model": typo, "acknowledge_training": True, "confirm_expensive": True})
    probed = (await post(hub, "model.openrouter/test", {"model": typo}))["test"]
    assert (probed["ok"], probed["model_listed"], probed["closest"]) == (True, False, [OPUS])
    assert f"does not list {typo}" in probed["message"] and f"Closest in its list: {OPUS}" in probed["message"]
    assert settings_db.compatible_pair_state()[2] == typo                                   # the owner's to change
    # A variant that OpenRouter applies to a listed model is not a typo; one of its own models is.
    for model, listed in ((f"{OPUS}:nitro", True), (f"{OPUS}:free", False), ("nobody/nothing", False)):
        assert (await post(hub, "model.openrouter/test", {"model": model}))["test"]["model_listed"] is listed
    assert vendor.seen == []


async def test_the_model_of_a_provider_with_its_own_setting_is_chosen_here_too(hub, vendor):  # noqa: F811
    vendor.listing = {"data": [{"id": "claude-haiku-4-5-20251001"}, {"id": "claude-sonnet-4-6"}], "has_more": False}
    await save(hub, "model.anthropic", "sk-ant-synthetic-0001")
    before = settings_db.compatible_pair_state()
    await post(hub, "model.anthropic/use", {"model": "claude-haiku-4-5"})
    assert settings_db.get_value("llm", "claude_model") == "claude-haiku-4-5" == hub.orch.llm_router._claude_model
    assert settings_db.compatible_pair_state() == before
    probed = (await post(hub, "model.anthropic/test", {"model": "claude-haiku-4-5"}))["test"]
    assert probed["model_listed"] is True                                                   # listed under its dated ID
    assert vendor.asked[-1][0] == "/v1/models?limit=1000" and vendor.asked[-1][1]["x-api-key"] == "sk-ant-synthetic-0001"

    provider_models.reset()
    vendor.listing = {"models": [
        {"name": "models/gemini-2.5-pro", "inputTokenLimit": 1_048_576, "supportedGenerationMethods": ["generateContent"]},
        {"name": "models/gemini-9-ultra", "inputTokenLimit": 9, "supportedGenerationMethods": ["generateContent"]},
        {"name": "models/embed-1", "supportedGenerationMethods": ["embedContent"]}]}
    await save(hub, "model.gemini", "gemini-synthetic-key-0001", acknowledge_training=True)
    card = await row(hub, "gemini")
    assert card["any_model"] is False and "gemini-2.5-pro" in card["models"]
    # The settings take three Gemini models; one they would refuse is not offered and not stored.
    assert [r["model"] for r in (await post(hub, "model.gemini/models", {}))["models"]] == ["gemini-2.5-pro"]
    refused = await post(hub, "model.gemini/use", {"model": "gemini-9-ultra", "acknowledge_training": True}, status=422)
    assert refused["error"] == "model_refused"
    assert settings_db.get_value("llm", "gemini_model") == "gemini-2.5-flash"
    await post(hub, "model.gemini/use", {"model": "gemini-2.5-pro"})
    assert settings_db.get_value("llm", "gemini_model") == "gemini-2.5-pro" == (await row(hub, "gemini"))["chosen_model"]
    assert vendor.seen == []


# ── what is not known is said to be unknown ──────────────────────────────────

def test_a_fact_nobody_recorded_is_unknown_and_never_free_or_no():
    # These two are free on the owner's machine, and that is what the price table says of them.
    for model in ("google/gemma-4-12b", "qwen3:7b", "openai/gpt-5:free", "acme/unheard-of"):
        said = about("openrouter", model)
        assert (said["input_usd"], said["output_usd"], said["price_checked"]) == (None, None, None), model
        assert said["vision"] is said["tools"] is None
    assert about("deepseek", "deepseek-v4-pro")["input_usd"] is None
    assert about("nobody", "m") is None
    assert about("gemini", "gemini-2.5-pro")["efforts"] == ["low", "medium", "high"]


def test_the_hubs_model_list_fills_what_nerva_has_not_recorded_and_says_the_size_and_a_newer_price(monkeypatch):
    monkeypatch.delenv("OPENROUTER_BASE_URL", raising=False)
    def model(name, prices, efforts=(), context=1_000_000):
        return model_catalog.Model(name, name.title(), f"acme/{name}", "acme", "2027-01-01", "", context, 1, True, True, True,
                                   efforts, *prices)

    held = model_catalog.Catalog("2027-06-01T00:00:00+00:00", "refreshed", {
        "anthropic": (model("claude-sonnet-4-6", (99.0, 99.0), ("low",)),),
        "openrouter": (model("priced", (2.0, 10.0), ("high",)), model("plan", (0.0, 0.0)), model("half", (2.0, None)),
                     model("gift:free", (0.0, 0.0)))})
    monkeypatch.setattr(model_catalog, "current", lambda: held)
    own, shown = about("anthropic", "claude-sonnet-4-6"), model_facts.facts("anthropic", "claude-sonnet-4-6")
    # H369: the size a turn plans with, and the price of a list read after Nerva's table was checked.
    assert shown["name"] == "Claude-Sonnet-4-6" and {key: shown[key] for key in own} == {
        **own, "context_tokens": 1_000_000, "input_usd": 99.0, "output_usd": 99.0, "price_checked": "2027-06-01"}

    def cost(name):
        said = model_facts.facts("openrouter", name)
        return said["input_usd"], said["output_usd"], said["price_checked"]

    said = model_facts.facts("openrouter", "priced")
    assert (said["context_tokens"], said["vision"], said["tools"], said["efforts"]) == (1_000_000, True, True, ["high"])
    assert cost("priced") == (2.0, 10.0, "2027-06-01")                  # the day of the list, not of Nerva's own prices
    assert cost("plan") == cost("half") == (None, None, None)          # a 0 there can be a subscription
    assert cost("gift:free") == (0.0, 0.0, "2027-06-01")
    assert model_facts.facts("openrouter", "plan")["efforts"] is None    # it reasons; no level is named
    assert model_facts.facts("openrouter", "nobody-lists-this") == about("openrouter", "nobody-lists-this")
    assert model_facts.facts("nobody", "m") is None


@pytest.mark.parametrize("listing,says", [
    (b"<html>sign in</html>", "something else than a model list"),
    ({"message": "hello"}, "something else than a model list"),
    (b"[" + b" " * (provider_models.MAX_BYTES + 1), "too large"),
], ids=["page", "other-json", "huge"])
async def test_a_list_that_cannot_be_read_settles_nothing_about_a_model(hub, vendor, listing, says):  # noqa: F811
    await save(hub, "model.openrouter", FIRST)
    vendor.listing = listing
    refused = await post(hub, "model.openrouter/models", {}, status=409)
    assert says in refused["detail"]
    probed = (await post(hub, "model.openrouter/test", {"model": OPUS}))["test"]
    assert probed["ok"] is True and probed["model_listed"] is None and "is not known" in probed["message"]


def test_a_partial_or_hostile_list_is_read_for_what_it_is():
    part = provider_models.read("anthropic", {"data": [{"id": "claude-a"}], "has_more": True})
    assert provider_models.lists(part, "claude-a") is True and provider_models.lists(part, "claude-b") is None
    odd = provider_models.read("openrouter", {"data": [
        None, 7, {"id": 3}, {"id": "<img src=x>"}, {"id": "a b"}, {"id": "x" * 400}, {"name": "acme/ok"},
        {"id": "acme/odd", "context_length": "lots", "pricing": {"prompt": "nan", "completion": "inf"}, "architecture": 4}]})
    assert odd.rows == {"acme/ok": {}, "acme/odd": {}}
    assert provider_models.read("x", "text") is None and provider_models.read("x", {"data": {}}) is None
    many = provider_models.read("x", [{"id": f"m{n}"} for n in range(provider_models.MAX_MODELS + 5)])
    assert len(many.rows) == provider_models.MAX_MODELS and provider_models.lists(many, "zz") is None


async def test_an_adopted_providers_list_is_read_only_at_its_own_address(hub, vendor, monkeypatch):  # noqa: F811
    monkeypatch.setenv("DEEPSEEK_API_KEY", "ds-synthetic-key-0001")
    asked = []

    def factory(backend, **options):
        def answer(request):
            asked.append((str(request.url), request.headers.get("authorization")))
            return httpx.Response(200, json={"data": [{"id": "deepseek-flash"}]})
        return llm_async_client(backend, transport=httpx.MockTransport(answer), **options)

    got = await provider_models.listing("deepseek", client_factory=factory)
    assert list(got.rows) == ["deepseek-flash"]
    ((url, sent),) = asked
    assert url.startswith("https://api.deepseek.com/") and url.endswith("/models") and sent == "Bearer ds-synthetic-key-0001"
    monkeypatch.setattr(provider_models, "_request", lambda profile, key: ("https://elsewhere.invalid/models", {
        "Authorization": f"Bearer {key}"}))
    provider_models.reset()
    count = len(asked)
    assert (await provider_models.listing("deepseek", client_factory=factory)).problem and len(asked) == count


async def test_a_key_that_is_missing_shared_or_not_the_owners_to_use_is_sent_nowhere(hub, vendor):  # noqa: F811
    refused = await post(hub, "model.anthropic/models", {}, status=409)
    assert "no usable key is set" in refused["detail"]
    probed = (await post(hub, "model.anthropic/test", {"model": "claude-opus-4-6"}))["test"]
    assert probed["verdict"] == "not_configured" and "model_listed" not in probed
    # The prices of a provider can be read before a key is made there.
    assert (await post(hub, "model.openrouter/models", {}))["models"]
    count = len(vendor.asked)
    await save(hub, "model.alibaba", "dashscope-synthetic-0001", same_key=True)
    refused = await post(hub, "model.alibaba-cn/models", {}, status=409)
    assert refused["error"] == "shared_key"
    guest = await hub.app.post(f"{BASE}/model.openrouter/models", json={}, headers=USER)
    assert guest.status_code in (401, 403)
    foreign = await hub.app.post(f"{BASE}/model.openrouter/models", json={}, headers={"Sec-Fetch-Site": "cross-site"})
    assert foreign.status_code == 403
    assert (await hub.app.post(f"{BASE}/search.exa/models", json={})).status_code == 404
    assert len(vendor.asked) == count


# ── the terminal ─────────────────────────────────────────────────────────────

@pytest.fixture
async def terminal(hub, vendor):  # noqa: F811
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


async def test_the_terminal_shows_prices_chooses_a_model_and_checks_it_with_the_provider(hub, vendor, terminal):  # noqa: F811
    await save(hub, "model.openrouter", FIRST)
    await save(hub, "model.anthropic", "sk-ant-synthetic-0001")
    code, out, err = await terminal()
    assert code == 0, err
    reads = model_catalog.window("anthropic", "claude-sonnet-4-6")
    assert (f"list price $3 in, $15 out per million tokens (checked {model_catalog.current().as_of[:10]}), context {reads:,} tokens, "
            "images yes, tools yes, effort low/medium/high/max") in out
    rows = json.loads((await terminal("--json"))[1])["choices"]
    number = 1 + next(i for i, r in enumerate(rows) if (r["provider"], r["model"]) == ("openrouter", None))

    code, out, err = await terminal("--pick", answers=f"{number}\n{CHEAP}\naccept\naccept\n")
    assert code == 0, (out, err)
    assert "list price $0.2 in, $0.8 out per million tokens, context 200,000 tokens, images no" in out
    assert "Accept the displayed price" in out
    assert "Hub confirmed the selection." in out and "nothing was generated" in out and f"It lists {CHEAP}." in out
    assert settings_db.compatible_pair_state()[1:] == ("openrouter", CHEAP)

    code, out, _err = await terminal("--pick", answers=f"{number + 1}\nanthropic/claude-opus-4-6\nno\n")
    assert code == 0 and f"openrouter does not list anthropic/claude-opus-4-6. It has: {OPUS}" in out and "Cancelled." in out
    assert vendor.seen == [] and FIRST not in out


async def test_a_check_that_fails_leaves_the_choice_and_says_so(hub, vendor, terminal):  # noqa: F811
    await save(hub, "model.anthropic", "sk-ant-synthetic-0001")
    rows = json.loads((await terminal("--json"))[1])["choices"]
    number = 1 + next(i for i, r in enumerate(rows) if (r["provider"], r["model"]) == ("anthropic", "claude-sonnet-4-6"))
    vendor.status = 401
    code, out, err = await terminal("--pick", answers=f"{number}\naccept\naccept\n")
    assert code == 0 and "Hub confirmed the selection." in out and "rejected the key" in out, (out, err)
