"""H031: choose a built-in provider and model, and edit the fallback order, from the CLI.

The real command runs against the real hub application. Only the providers are fakes.
"""
import asyncio
import io
import json
import urllib.error

import httpx
import pytest

from agents.cli import nerva
from agents.cli.client import HubClient
from agents.core import managed_scope, settings_db
from agents.core.llm import provider_models, provider_probe
from agents.core.llm.fallback_settings import read_local_fallbacks
from tests.test_h374_provider_chain import (
    CLAUDE,
    GEMINI,
    HAIKU,
    booted,  # noqa: F401 - the pytest fixture that hub shares
    claude_reply,
    claude_row,
    gemini_row,
    hub,  # noqa: F401 - the pytest fixture
    local_reply,
    local_row,
)

BUILTIN = "/api/admin/llm/builtin-models"


@pytest.fixture
async def cli(hub, monkeypatch):  # noqa: F811
    """Run ``nerva`` in a thread; its HTTP client reaches the hub application in-process."""
    for name in ("ANTHROPIC_API_KEY", "OPENROUTER_API_KEY"):
        monkeypatch.setenv(name, "synthetic-key")
    monkeypatch.setenv("DEEPINFRA_API_KEY", "set-first")
    monkeypatch.delenv("DEEPINFRA_API_KEY")
    monkeypatch.setattr(hub.web.app.state, "runtime_profile", ("default", "default"), raising=False)

    async def no_list(*_args):                      # H377 asks the provider what it has; none answers here
        return provider_models.Listing(problem="the provider could not be reached")

    async def no_answer(profile, *_args):
        return provider_probe._result(profile, "unreachable")
    monkeypatch.setattr(provider_models, "_ask", no_list)
    monkeypatch.setattr(provider_probe, "_send", no_answer)
    loop = asyncio.get_running_loop()
    seen = []

    def dial(request, timeout=30.0):
        async def call():
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=hub.web.app),
                                         base_url="http://127.0.0.1:8080") as http:
                return await http.request(request.get_method(), request.full_url, content=request.data,
                                          headers=dict(request.header_items()))
        if hub.before_call:
            hub.before_call(request)
        response = asyncio.run_coroutine_threadsafe(call(), loop).result(60)
        seen.append((request.get_method(), request.selector, response.status_code))
        body = io.BytesIO(response.content)
        if response.status_code >= 400:
            raise urllib.error.HTTPError(request.full_url, response.status_code, "refused", {}, body)
        return body

    async def run(*args, answers="", token="owner-value"):
        out, err = io.StringIO(), io.StringIO()
        ctx = nerva.Context(environ={}, inp=io.StringIO(answers), out=out, err=err,
                            client_factory=lambda _: HubClient("http://127.0.0.1:8080", admin_token=token,
                                                               opener=dial))
        code = await asyncio.to_thread(nerva.main, list(args), context=ctx)
        return code, out.getvalue(), err.getvalue()

    hub.before_call = None
    hub.cli, hub.calls = run, seen
    hub.puts = lambda: [row for row in seen if row[0] == "PUT"]
    return hub


async def number(cli, provider, model=None):
    code, out, err = await cli.cli("model", "--json")
    assert code == 0, err
    rows = json.loads(out)["choices"]
    return 1 + next(i for i, row in enumerate(rows)
                    if (row["kind"], row["provider"], row["model"]) == ("builtin", provider, model))


async def test_the_menu_lists_built_in_cloud_models_and_what_still_needs_a_key(cli):
    code, out, err = await cli.cli("model", "--json")
    assert code == 0, err
    data = json.loads(out)
    built = [row for row in data["choices"] if row["kind"] == "builtin"]
    claude = next(row for row in built if row["model"] == CLAUDE)
    assert claude["provider"] == "anthropic" and claude["active"] is True
    assert claude["host"] == "api.anthropic.com" and claude["data_policy"] == "no-training"
    assert {"anthropic", "openrouter"} <= {row["provider"] for row in built}
    assert "deepinfra" in data["needs_setup"] and "deepinfra" not in {row["provider"] for row in built}
    assert "synthetic-key" not in out
    code, out, _ = await cli.cli("model")
    assert "(type a model ID)" in out and "Built-in providers without a key" in out and "deepinfra" in out
    assert not cli.puts() and cli.sent == []


async def test_a_chosen_built_in_model_is_stored_audited_and_used_by_the_next_turn(cli, monkeypatch):
    router = cli.orch.llm_router
    # The harness replaces detection; this case needs the real reload. No local server answers.
    for name in ("JARVIS_LM_STUDIO_URL", "JARVIS_OLLAMA_URL"):
        monkeypatch.setenv(name, "http://127.0.0.1:9")
    monkeypatch.setattr(router, "detect", type(router).detect.__get__(router))
    pick = await number(cli, "anthropic")
    code, out, err = await cli.cli("model", "--pick", answers=f"{pick}\n{HAIKU}\naccept\n")
    assert code == 0, err + out
    assert "Hub confirmed the selection." in out and "leave this machine" in out
    assert settings_db.get_value("llm", "claude_model") == HAIKU
    assert router._claude_model == HAIKU
    assert any("claude_model" in row.content_preview for row in cli.orch.audit.query(limit=20))
    # The rebuilt adapter reaches the fake provider, as the first one did.
    from agents.core.llm.egress import llm_async_client

    async def transport(request):
        cli.answered = json.loads(request.content)["model"]
        return claude_reply()

    await router._claude_backend.client.aclose()
    router._claude_backend.client = llm_async_client("anthropic", transport=httpx.MockTransport(transport))
    cli.clients.append(router._claude_backend)
    assert (await cli.ask())["said"] == "claude answer" and cli.answered == HAIKU


async def test_a_model_whose_vendor_may_train_on_prompts_needs_a_second_yes(cli):
    pick = await number(cli, "openrouter")
    typed = f"{pick}\nvendor/model:free\naccept\n"
    code, out, _ = await cli.cli("model", "--pick", answers=typed + "no\n")
    assert code == 0 and "Cancelled." in out and "train" in out
    assert not settings_db.get_value("llm", "compatible_model")
    code, out, err = await cli.cli("model", "--pick", answers=typed + "accept\n")
    assert code == 0, err + out
    assert settings_db.get_value("llm", "compatible_provider") == "openrouter"
    assert settings_db.get_value("llm", "compatible_model") == "vendor/model:free"
    assert any(row.action_taken == "model_training_consent" for row in cli.orch.audit.query(limit=20))


@pytest.mark.parametrize("answers", ["", "\n", "{n}\n", "{n}\n\n", "{n}\nclaude-x\nno\n", "999\n"])
async def test_nothing_is_written_until_the_choice_is_accepted(cli, answers):
    pick = await number(cli, "anthropic")
    await cli.cli("model", "--pick", answers=answers.format(n=pick))
    assert not cli.puts() and settings_db.get_value("llm", "claude_model") == CLAUDE


async def test_a_choice_changed_elsewhere_during_the_review_is_not_overwritten(cli):
    pick = await number(cli, "anthropic")

    def elsewhere(request):
        if request.get_method() == "PUT":
            settings_db.put_category("llm", {"claude_model": "claude-from-the-hud"})

    cli.before_call = elsewhere
    code, _, err = await cli.cli("model", "--pick", answers=f"{pick}\n{HAIKU}\naccept\n")
    assert code != 0 and "409" in err
    assert settings_db.get_value("llm", "claude_model") == "claude-from-the-hud"


async def test_the_route_refuses_a_guest_a_missing_key_a_pin_and_malformed_input(cli, monkeypatch):
    owner = {"X-Admin-Token": "owner-value"}
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=cli.web.app),
                                 base_url="http://testserver") as http:
        for headers in ({}, {"X-User-Token": "guest-value"}):
            assert (await http.get(BUILTIN, headers=headers)).status_code in (401, 403)
            assert (await http.put(BUILTIN, headers=headers, json={})).status_code in (401, 403)
        view = (await http.get(BUILTIN, headers=owner)).json()

        async def put(provider, model, **extra):
            return await http.put(BUILTIN, headers=owner, json={
                "revision": view["revision"], "provider": provider, "model": model, **extra})

        refused = await put("deepinfra", "vendor/model")
        assert refused.status_code == 409 and refused.json()["error"] == "provider_not_configured"
        for provider, model in (("nobody", "m"), ("anthropic", "/etc/hosts"), ("anthropic", " x"),
                                ("anthropic", "a\nb"), ("ollama", "m")):
            assert (await put(provider, model)).status_code == 422
        assert (await put("anthropic", HAIKU, confirm_expensive=1)).status_code == 422
        monkeypatch.setattr(managed_scope, "setting_pin", lambda cat, key, current=None:
                            (CLAUDE, "managed") if (cat, key) == ("llm", "claude_model") else None)
        view = (await http.get(BUILTIN, headers=owner)).json()
        assert next(row for row in view["providers"] if row["provider"] == "anthropic")["managed"] is True
        assert (await put("anthropic", HAIKU)).status_code == 409
    assert settings_db.get_value("llm", "claude_model") == CLAUDE


async def test_the_owner_builds_an_order_in_the_terminal_and_a_failed_turn_follows_it(cli):
    code, _, err = await cli.cli("config", "fallbacks", "add", "anthropic", HAIKU)
    assert code != 0 and "--accept-cloud" in err and "api.anthropic.com" in err
    assert read_local_fallbacks() == []
    for args in (["gemini", GEMINI, "--accept-cloud"], ["anthropic", HAIKU, "--accept-cloud"],
                 ["lm-studio", "http://127.0.0.1:1234", "backup"]):
        code, _, err = await cli.cli("config", "fallbacks", "add", *args)
        assert code == 0, err
    assert (await cli.cli("config", "fallbacks", "move", "2", "1"))[0] == 0
    assert read_local_fallbacks() == [claude_row(), gemini_row(), local_row()]
    code, out, _ = await cli.cli("config", "fallbacks", "list")
    assert code == 0 and f"1. anthropic {HAIKU} (cloud, api.anthropic.com)" in out
    assert "3. lm-studio http://127.0.0.1:1234 backup" in out

    cli.answers = {"anthropic": 529, "gemini": 429, "lm-studio": lambda row: local_reply(stream=row.stream)}
    payload = await cli.ask()
    assert payload["said"] == "local answer"
    assert cli.wires() == [("anthropic", CLAUDE), ("anthropic", HAIKU), ("gemini", GEMINI),
                           ("lm-studio", "backup")]
    assert [row[0] for row in cli.ledger if row[0].startswith("llm:")] == [
        "llm:anthropic", "llm:anthropic", "llm:gemini", "llm:lm-studio"]


async def test_the_edit_menu_changes_the_whole_order_with_one_confirmation(cli):
    settings_db.put_category("llm", {"local_fallbacks": [local_row("one"), local_row("two")]})
    steps = f"add gemini {GEMINI}\nmove 3 1\nremove 2\nnonsense\nremove 9\nadd nobody m\nsave\n"
    code, out, _ = await cli.cli("config", "fallbacks", "edit", answers=steps + "no\n")
    assert code == 0 and "Cancelled." in out
    assert read_local_fallbacks() == [local_row("one"), local_row("two")]
    code, out, err = await cli.cli("config", "fallbacks", "edit", answers=steps + "accept\n")
    assert code == 0, err
    assert "generativelanguage.googleapis.com" in out and "Not understood." in out
    assert "choose a position from 1 to 2" in out and "unknown provider" in out
    assert read_local_fallbacks() == [gemini_row(), local_row("two")]
    # Enter cancels, and an order that changed meanwhile is not overwritten.
    assert (await cli.cli("config", "fallbacks", "edit", answers="remove 1\n\n"))[0] == 0
    assert read_local_fallbacks() == [gemini_row(), local_row("two")]


async def test_an_order_changed_during_the_edit_is_not_overwritten(cli):
    settings_db.put_category("llm", {"local_fallbacks": [local_row("one")]})

    class Answers(io.StringIO):
        def readline(self, *args):
            line = super().readline(*args)
            if line == "save\n":
                settings_db.put_category("llm", {"local_fallbacks": [local_row("hud")]})
            return line

    out, err = io.StringIO(), io.StringIO()
    code = await asyncio.to_thread(nerva.main, ["config", "fallbacks", "edit"], context=nerva.Context(
        environ={}, inp=Answers("remove 1\nsave\n"), out=out, err=err))
    assert code != 0 and "changed while you were editing" in err.getvalue()
    assert read_local_fallbacks() == [local_row("hud")]


async def test_a_training_model_in_the_order_needs_the_same_flag_as_a_primary_one(cli):
    add = ["config", "fallbacks", "add", "openrouter", "vendor/model:free", "--accept-cloud"]
    code, _, err = await cli.cli(*add)
    assert code != 0 and "--acknowledge-training" in err and read_local_fallbacks() == []
    assert (await cli.cli(*add, "--acknowledge-training"))[0] == 0
    assert read_local_fallbacks()[0]["model"] == "vendor/model:free"
