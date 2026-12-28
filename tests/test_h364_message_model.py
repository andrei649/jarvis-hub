"""H364: a model, a provider and an effort for one message, and nothing left of them after it.

The doors people use (``POST /chat``, ``POST /chat/stream``, the history consent and the terminal)
in front of a real hub with two loopback model servers. What a test says about a model is what
each server received.
"""
import asyncio
import contextlib
import io
import json

import httpx
import pytest
import pytest_asyncio

from agents.cli import nerva
from agents.cli.client import HubError
from agents.core import held_input, settings_db
from agents.core import session_runtime as runtime
from tests.test_h076_runtime_control import (  # noqa: F401
    SHARED,
    Cloud,
    hub,
    on_the_hub,
    running,
    saved_conversations,
)

OWNER, GUEST = {"X-Admin-Token": "owner-secret"}, {"X-User-Token": "guest-secret"}
DOORS = pytest.mark.parametrize("path", ["/chat", "/chat/stream"])


class Door:
    """The hub's HTTP address, and the conversations made on it."""

    def __init__(self, http, hub, checkpoints):  # noqa: F811
        self.http, self.hub, self.checkpoints = http, hub, checkpoints

    async def conversation(self, name):
        self.checkpoints.create_session_record(name)
        session = await self.hub.orch.memory.new_session(name)
        await self.hub.say("the first message", session=session)
        self.hub.lm.requests.clear()
        return session

    async def post(self, door, message, session, headers=OWNER, **body):
        return await self.http.post(door, headers=headers, json={
            "message": message, "agent": body.pop("agent", "jarvis"), "session_id": session, **body})

    async def say(self, door, message, session, **body):
        """The reply of an accepted message, as the page shows it."""
        answer = await self.post(door, message, session, **body)
        assert answer.status_code == 200, answer.text
        if door == "/chat":
            return answer.json()
        events = [json.loads(line[6:]) for line in answer.text.splitlines() if line.startswith("data: ")]
        end = next(event for event in events if event["type"] == "end")
        return {**end, "reply": end["text"]}


@pytest_asyncio.fixture(loop_scope="module")
async def door(hub, monkeypatch, tmp_path):  # noqa: F811
    from agents import web

    monkeypatch.setenv("JARVIS_ADMIN_TOKEN", "owner-secret")
    monkeypatch.setenv("JARVIS_USER_TOKEN", "guest-secret")
    with saved_conversations(hub, tmp_path) as checkpoints:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=web.app),
                                     base_url="http://localhost") as http:
            yield Door(http, hub, checkpoints)


# ── one message, and nothing after it ────────────────────────────────────────


@on_the_hub
@DOORS
async def test_a_model_sent_with_one_message_answers_it_and_the_next_one_is_as_before(door, hub, path):  # noqa: F811
    session = await door.conversation("one-message")
    chosen = await door.say(path, "only this one", session, provider="ollama", model="only-ollama")
    assert "answer from ollama" in chosen["reply"]
    assert [call["model"] for call in chosen["model_calls"]] == ["only-ollama"]     # the reply says who wrote it
    plain = await door.say(path, "and this one", session)
    assert "answer from lm-studio" in plain["reply"]
    assert (hub.ollama.models_asked, hub.lm.models_asked) == (["only-ollama"], [SHARED])
    store = runtime.default_store()
    assert [store.get(layer, session) for layer in ("once", "session", "global")] == [{}, {}, {}]
    assert not store.path.exists()                                    # nothing was saved to be left behind


@on_the_hub
async def test_it_goes_before_the_conversations_own_model_and_leaves_that_in_force(door, hub):  # noqa: F811
    session = await door.conversation("pinned")
    await door.say("/chat", "/model ollama:only-ollama", session)
    await door.say("/chat", "one", session, model="only-lm")
    await door.say("/chat", "two", session)
    assert (hub.lm.models_asked, hub.ollama.models_asked) == (["only-lm"], ["only-ollama"])


@on_the_hub
async def test_a_provider_alone_means_the_model_the_hub_uses_there(door, hub):  # noqa: F811
    session = await door.conversation("provider-alone")
    hub.orch.llm_router.ollama_default_model = lambda: "only-ollama"
    try:
        await door.say("/chat", "hello", session, provider="ollama")
    finally:
        del hub.orch.llm_router.ollama_default_model
    await door.say("/chat", "hello", session, provider="lmstudio")
    assert (hub.ollama.models_asked, hub.lm.models_asked) == (["only-ollama"], [SHARED])


@on_the_hub
async def test_two_messages_answered_at_once_keep_their_own_models(door, hub):  # noqa: F811
    first, second = await door.conversation("left"), await door.conversation("right")
    for server in (hub.lm, hub.ollama):
        server.free.clear()
    turns = [asyncio.create_task(door.say("/chat", "left", first, model="only-lm")),
             asyncio.create_task(door.say("/chat/stream", "right", second, model="only-ollama"))]
    for _ in range(200):
        if hub.lm.requests and hub.ollama.requests:
            break
        await asyncio.sleep(0.02)
    for server in (hub.lm, hub.ollama):
        server.free.set()
    left, right = await asyncio.gather(*turns)
    assert "lm-studio" in left["reply"] and "ollama" in right["reply"]
    assert (hub.lm.models_asked, hub.ollama.models_asked) == (["only-lm"], ["only-ollama"])


@on_the_hub
async def test_a_reply_whose_reader_leaves_takes_its_model_with_it(door, hub):  # noqa: F811
    session = await door.conversation("left-early")
    hub.ollama.free.clear()
    turn = asyncio.create_task(door.post("/chat/stream", "long", session, model="only-ollama"))
    for _ in range(200):
        if hub.ollama.requests:
            break
        await asyncio.sleep(0.02)
    turn.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await turn
    hub.ollama.free.set()
    assert "lm-studio" in (await door.say("/chat", "next", session))["reply"]
    assert runtime._message_model.get() is None


@on_the_hub
async def test_work_a_message_leaves_behind_does_not_keep_its_model(hub):  # noqa: F811
    async def later(free):
        await free.wait()
        return runtime.resolve(hub.orch, channel="web", chat=None, session="s").model

    free = asyncio.Event()
    with runtime.message_model_scope({"provider": "ollama", "model": "only-ollama"}):
        assert runtime.resolve(hub.orch, channel="web", chat=None, session="s").label == "ollama:only-ollama"
        with runtime.hub_started():         # a wakeup the hub runs meanwhile is not the owner's message
            assert runtime.resolve(hub.orch, channel="web", chat=None, session="s").model == ""
        left = asyncio.create_task(later(free))
        await asyncio.sleep(0)
    free.set()
    assert await left == ""


# ── effort, on the wire of the model that was asked for ──────────────────────


@on_the_hub
@pytest.mark.parametrize("path,effort", [("/chat", level) for level in (
    "none", "minimal", "low", "medium", "high", "xhigh", "max", "ultra")] + [("/chat/stream", "none"), ("/chat/stream", "ultra")])
async def test_no_effort_reaches_a_wire_that_would_refuse_it(door, hub, path, effort):  # noqa: F811
    cloud = await Cloud().attach(hub.orch)
    hub.set("llm", chat_cloud_models=True)
    session = await door.conversation("efforts")
    said = await door.say(path, "think", session, model="gemini-2.5-pro", provider="google", reasoning=effort)
    # Gemini 2.5 Pro takes a token budget of 128 to 32,768 and cannot stop thinking.
    assert bool(cloud.wire) is (effort not in ("none", "minimal")), said["reply"]      # an empty answer is asked for again (H392)
    for body in cloud.wire:
        thinking = body.get("generationConfig", {}).get("thinkingConfig") or {}
        assert "thinkingLevel" not in thinking and 128 <= thinking.get("thinkingBudget", 0) <= 32_768, thinking
    assert cloud.wire or "The model was not asked: it cannot keep to the reasoning effort you asked for" in said["reply"]
    local = await door.say(path, "think here", session, model="only-ollama", reasoning=effort)
    sent = [row for row in hub.ollama.requests if row.get("model") == "only-ollama"]
    assert all(row.get("think") in (None, False) and "reasoning_effort" not in row for row in sent)
    assert sent or "effort" in local["reply"].lower(), local["reply"]


# ── what it may not do ───────────────────────────────────────────────────────


@on_the_hub
@DOORS
async def test_a_message_that_cannot_have_its_model_is_refused_before_anything_is_kept_or_sent(  # noqa: F811
        door, hub, monkeypatch, path):  # noqa: F811
    cloud = await Cloud().attach(hub.orch)
    session = await door.conversation("refusals")
    before = await hub.orch.memory.get_history(session)

    async def refused(status, says, headers=OWNER, **body):
        answer = await door.post(path, "a private question", session, headers, **body)
        assert answer.status_code == status and says in answer.text, answer.text
        if status == 409:
            assert answer.json()["detail"].endswith("Nothing was sent.")

    gemini = {"provider": "gemini", "model": "gemini-2.5-pro"}
    await refused(409, "llm.chat_cloud_models is off", **gemini)
    hub.set("llm", chat_cloud_models=True)
    for agent in ("frigga", "ultron"):
        await refused(409, f"{agent} answers only on this machine", agent=agent, **gemini)
    await refused(409, "howard always works with his own local model", agent="howard", model="only-lm")
    await refused(409, "Installed: ", model="no-such-model")
    await refused(409, f"ollama:{SHARED}", model=SHARED)                 # on both servers: say which
    await refused(409, "no provider named nobody", provider="nobody", model="m")
    await refused(409, "not this hub's cloud provider", provider="openrouter", model="a/b")
    # Another name people use for a provider means that provider (H359).
    await refused(409, "OpenRouter is not this hub's cloud provider", provider="Open-Router", model="a/b")
    await refused(409, "Anthropic is not set up", provider="claude", model="claude-opus-4-6")
    await refused(409, "Mixture-of-Agents", model="moa:council")
    monkeypatch.setenv("JARVIS_STRICT_LOCAL", "1")
    await refused(409, "strictly local", **gemini)
    monkeypatch.setenv("JARVIS_STRICT_LOCAL", "")
    for wrong in ("", "two words", "x" * 300, "-x", "a\nb"):
        await refused(422, "", model=wrong)
    hub.set("memory", guest_conversations="shared")
    await refused(403, "message_model_owner_required", GUEST, model="only-ollama")
    assert cloud.wire == [] == hub.lm.requests == hub.ollama.requests
    assert await hub.orch.memory.get_history(session) == before


@on_the_hub
async def test_a_command_the_hub_answers_itself_is_never_held_up_by_the_model_sent_with_it(door, hub):  # noqa: F811
    session = await door.conversation("commands")
    for command in ("/status", "/model", "/queue", "/btw"):
        answer = await door.post("/chat", command, session, model="no-such-model")
        assert answer.status_code == 200 and "no model named" not in answer.text
    answer = await door.post("/chat", "/retry", session, model="no-such-model")          # this one asks a model
    assert answer.status_code == 409
    await door.say("/chat", "/retry", session, model="only-ollama")
    assert hub.ollama.models_asked == ["only-ollama"] and hub.lm.requests == []


@on_the_hub
async def test_a_model_that_goes_down_after_the_check_refuses_the_message_and_no_other_answers(door, hub, monkeypatch):  # noqa: F811
    session = await door.conversation("down")
    cloud = await Cloud().attach(hub.orch)
    hub.set("llm", chat_cloud_models=True, cloud_fallback="always")
    hub.orch.llm_router.set_cloud_fallback_mode("always")
    hub.orch.llm_router._ollama_available = False              # its own watcher noticed; the server list has not

    async def gone(_url):                                      # and the one look for it finds nothing either
        return False

    monkeypatch.setattr(hub.orch.llm_router, "_check", gone)
    reply = (await door.say("/chat", "private", session, model="only-ollama"))["reply"]
    assert "Nothing was sent: Ollama is not running" in reply and "sent with this message" in reply
    assert "without one" in reply and "/model default" not in reply
    assert cloud.wire == [] == hub.lm.requests


@on_the_hub
@DOORS
async def test_a_skill_or_plan_with_a_cloud_model_is_refused_with_the_true_reason(door, hub, path):  # noqa: F811
    """The web chat sends a cloud model the owner's plain message only (chat_cloud_history)."""
    cloud = await Cloud().attach(hub.orch)
    hub.set("llm", chat_cloud_models=True)
    session = await door.conversation("commands-in-the-cloud")
    for message, more in (("/plan a trip", {}), ("/retry", {}), ("hello", {"preload_skills": ["weather-intel"]})):
        answer = await door.post(path, message, session, provider="gemini", model="gemini-2.5-pro", **more)
        assert answer.status_code == 409, answer.text
        assert "answered only by a local model" in answer.json()["detail"]
    await door.say(path, "/plan a trip", session, model="only-ollama")
    assert hub.ollama.models_asked == ["only-ollama"] and cloud.wire == [] == hub.lm.requests


@on_the_hub
async def test_a_model_that_ollama_runs_in_its_own_cloud_is_not_taken_for_a_local_one(door, hub):  # noqa: F811
    from agents.core.llm.local_model_inventory import get_local_model_inventory

    session = await door.conversation("ollama-cloud")
    away = "gpt-oss:120b-cloud"
    hub.ollama.models += [away, "nomic-embed-text"]
    try:
        for body in ({"model": away}, {"model": away, "provider": "ollama"}):
            answer = await door.post("/chat", "a private question", session, **body)
            assert answer.status_code == 409 and "Ollama runs" in answer.text and "llm.chat_cloud_models is off" in answer.text
        assert "Ollama runs" in (await door.say("/chat", f"/model ollama:{away}", session))["reply"]
        await get_local_model_inventory(force_refresh=True)
        offered = (await door.http.get("/api/chat/models", headers=OWNER)).json()["local"]
        assert {"only-ollama"} <= {row["model"] for row in offered} and not {away, "nomic-embed-text"} & {
            row["model"] for row in offered}
        assert hub.ollama.requests == [] == hub.lm.requests

        hub.set("llm", chat_cloud_models=True)
        await door.say("/chat", "a public question", session, model=away)
        assert hub.ollama.models_asked == [away]
        answer = await door.post("/chat", "a private question", session, agent="frigga", model=away)
        assert answer.status_code == 409 and "frigga answers only on this machine" in answer.text
        assert "always a local model" in (await door.say("/chat", f"/model ollama:{away} --global", session))["reply"]
    finally:
        hub.ollama.models[-2:] = []
        await get_local_model_inventory(force_refresh=True)


@pytest_asyncio.fixture(loop_scope="module")
async def away(hub, monkeypatch):  # noqa: F811
    """Two models of this Ollama that its cloud runs: one says so in its name, one only in the list."""
    from agents.core.llm.howard_model import Installed

    names = {"tagged": "gpt-oss:120b-cloud", "renamed": "my-own-name"}
    rows = [{"name": name} for name in hub.ollama.models] + [{"name": names["renamed"], "remote_host": "https://ollama.com"}]
    monkeypatch.setattr(hub.orch.llm_router, "_ollama_installed", Installed.from_rows(rows))
    return names


@on_the_hub
@DOORS
@pytest.mark.parametrize("name", ["tagged", "renamed"])
@pytest.mark.parametrize("saved", ["conversation", "agent"])
async def test_a_saved_choice_that_ollama_runs_in_its_cloud_is_held_to_the_owners_switches_at_each_message(
        door, hub, away, monkeypatch, path, name, saved):  # noqa: F811
    session, model = await door.conversation("saved-in-the-cloud"), away[name]
    choice = {"provider": "ollama", "model": model}
    if saved == "conversation":
        runtime.default_store().update("session", session, model=choice)
    else:
        hub.set("llm", agent_overrides={"jarvis": choice})
    reply = (await door.say(path, "a private question", session))["reply"]
    assert f"Nothing was sent: Ollama runs {model} in its own cloud" in reply and "llm.chat_cloud_models is off" in reply
    assert hub.ollama.requests == [] == hub.lm.requests

    hub.set("llm", chat_cloud_models=True)
    assert "answer from ollama" in (await door.say(path, "a public question", session))["reply"]
    assert hub.ollama.models_asked == [model]
    monkeypatch.setenv("JARVIS_STRICT_LOCAL", "1")
    assert "strictly local" in (await door.say(path, "a private question", session))["reply"]
    assert len(hub.ollama.requests) == 1 and hub.lm.requests == []


@on_the_hub
@pytest.mark.parametrize("name", ["tagged", "renamed"])
@pytest.mark.parametrize("allowed", [False, True], ids=["off", "on"])
async def test_an_agent_that_works_only_here_never_answers_through_ollamas_cloud(door, hub, away, name, allowed):  # noqa: F811
    session = await door.conversation("frigga-here")
    runtime.default_store().update("session", session, model={"provider": "ollama", "model": away[name]})
    hub.set("llm", chat_cloud_models=allowed)
    reply = (await door.say("/chat", "a family question", session, agent="frigga"))["reply"]
    assert "answer from lm-studio" in reply and hub.ollama.requests == []
    answer = await door.post("/chat", "a family question", session, agent="frigga", provider="ollama", model=away[name])
    assert answer.status_code == 409 and hub.ollama.requests == []


@on_the_hub
@pytest.mark.parametrize("allowed", [False, True], ids=["off", "on"])
async def test_nor_does_an_agent_that_the_registry_keeps_here(door, hub, away, monkeypatch, allowed):  # noqa: F811
    from agents.core.llm import hybrid_router

    shipped = hybrid_router._registry_policies()
    monkeypatch.setattr(hybrid_router, "_registry_policies", lambda: {**shipped, "steve": "local"})
    session = await door.conversation("steve-here")
    runtime.default_store().update("session", session, model={"provider": "ollama", "model": away["tagged"]})
    hub.set("llm", chat_cloud_models=allowed)
    reply = (await door.say("/chat", "a question", session, agent="steve"))["reply"]
    assert "answer from lm-studio" in reply and hub.ollama.requests == []


@on_the_hub
async def test_a_setting_that_gives_such_an_agent_a_model_of_ollamas_cloud_is_refused(hub):  # noqa: F811
    problems = settings_db.validate_category("llm", {"agent_overrides": {
        "frigga": {"provider": "ollama", "model": "gpt-oss:120b-cloud"}}})
    assert "frigga works only on this machine" in str(problems)


@on_the_hub
async def test_the_history_consent_is_for_the_model_the_message_is_sent_with(door, hub):  # noqa: F811
    cloud = await Cloud().attach(hub.orch)
    hub.set("llm", chat_cloud_models=True)
    session = await door.conversation("consent")
    gemini = {"provider": "gemini", "model": "gemini-2.5-pro"}
    ask = {"session_id": session, "agent": "jarvis", "message": "next"}
    preview = "/api/chat/cloud-history/preview"
    assert (await door.http.post(preview, headers=OWNER, json=ask)).status_code == 409       # a local model: nothing to ask
    answer = await door.http.post(preview, headers=OWNER, json={**ask, **gemini})
    assert answer.status_code == 200, answer.text
    choice = answer.json()
    assert (choice["provider"], choice["model"]) == ("gemini", "gemini-2.5-pro")

    # The consent holds for that model only, and without it the earlier message stays here.
    other = await door.post("/chat", "next", session, cloud_history=choice, provider="gemini", model="gemini-2.5-flash")
    assert other.status_code == 409 and cloud.wire == []
    await door.say("/chat", "next", session, cloud_history=choice, **gemini)
    assert "the first message" in json.dumps(cloud.wire[-1])
    await door.say("/chat/stream", "alone", session, **gemini)
    assert "the first message" not in json.dumps(cloud.wire[-1])


@on_the_hub
async def test_choosing_a_cloud_model_in_chat_says_what_it_costs(door, hub):  # noqa: F811
    from agents.core.llm.cost_estimator import price_row

    await Cloud().attach(hub.orch)
    hub.set("llm", chat_cloud_models=True)
    session = await door.conversation("price")
    said = (await door.say("/chat", "/model gemini:gemini-2.5-pro", session))["reply"]
    price = price_row("gemini", "gemini-2.5-pro")                 # what the turn will be counted with (H369)
    assert f"List price ${price['input']:g} in, ${price['output']:g} out per million tokens (checked {price['checked']})" in said
    said = (await door.say("/chat", "/model gemini:gemini-0-unheard", session))["reply"]
    assert "Nerva has no price for it." in said and "$" not in said


# ── a message that waits ─────────────────────────────────────────────────────


@on_the_hub
async def test_a_message_that_waits_in_a_stopped_chat_goes_out_with_its_model(door, hub, tmp_path):  # noqa: F811
    session = await door.conversation("held")
    held_input.pause(hub.orch, session, held_input.OWNER, surface="web")
    kept = await door.say("/chat", "later", session, model="only-ollama", reasoning="none")
    assert kept["held"]["state"] == "held" and hub.ollama.requests == []
    sent = await door.say("/chat/stream", "/queue send 1", session)
    assert "answer from ollama" in sent["reply"] and hub.ollama.models_asked == ["only-ollama"]
    added = await door.post("/chat", "later", session, held_id=kept["held"]["id"], model="only-lm")
    assert added.status_code == 422                              # it is sent as it was written
    await door.say("/chat", "and now", session)
    assert hub.lm.models_asked == [SHARED]
    # The model sent with "/queue send" is not added to a message that was written without one.
    hub.lm.requests.clear()
    held_input.pause(hub.orch, session, held_input.OWNER, surface="web")
    await door.say("/chat", "as written", session)
    assert "lm-studio" in (await door.say("/chat", "/queue send 2", session, model="only-ollama"))["reply"]
    assert hub.lm.models_asked == [SHARED] and hub.ollama.models_asked == ["only-ollama"]


@on_the_hub
async def test_a_message_sent_on_from_a_chat_app_keeps_the_model_it_waited_with(door, hub):  # noqa: F811
    session = await door.conversation("held-elsewhere")

    async def from_telegram():
        entry = held_input.Entry(hub.orch, held_input.OWNER, "/queue send 1", surface="telegram")
        assert entry.admit(session) is None
        with entry.running():
            reply = await hub.orch._channel_reply(entry, "telegram", None)
        entry.give_back()
        return reply

    held_input.hold(hub.orch, session, held_input.OWNER, "from the desktop", surface="web",
                    options={"model": "only-ollama"})
    hub.ollama.models.remove("only-ollama")
    try:
        assert "no model named only-ollama" in await from_telegram()       # refused, and it still waits
    finally:
        hub.ollama.models.append("only-ollama")
    assert hub.lm.requests == [] == hub.ollama.requests
    assert "answer from ollama" in await from_telegram()


@on_the_hub
async def test_the_composer_is_told_what_can_be_chosen_and_why_a_cloud_model_cannot(door, hub):  # noqa: F811
    from agents.core.llm.cost_estimator import price_row
    from agents.core.llm.local_model_inventory import get_local_model_inventory

    await get_local_model_inventory(force_refresh=True)
    await Cloud().attach(hub.orch)
    offered = (await door.http.get("/api/chat/models", headers=OWNER)).json()
    assert {"provider": "ollama", "model": "only-ollama"} in [
        {key: row[key] for key in ("provider", "model")} for row in offered["local"]]
    (gemini,) = offered["cloud"]
    assert gemini["provider"] == "gemini" and "llm.chat_cloud_models is off" in gemini["problem"]
    pro = next(row["about"] for row in gemini["models"] if row["model"] == "gemini-2.5-pro")
    price = price_row("gemini", "gemini-2.5-pro")                 # what a turn is counted with (H369)
    assert (pro["input_usd"], pro["output_usd"], pro["vision"], pro["efforts"]) == (
        price["input"], price["output"], True, ["low", "medium", "high"])
    hub.set("llm", chat_cloud_models=True)
    offered = (await door.http.get("/api/chat/models", headers=OWNER)).json()
    assert offered["cloud"][0]["problem"] == ""
    # What is offered is taken as it is written.
    session = await door.conversation("offered")
    for row in (offered["local"][0], {"provider": "gemini", "model": gemini["models"][0]["model"]}):
        assert (await door.post("/chat", "hi", session, provider=row["provider"], model=row["model"])).status_code == 200
    guest = await door.http.get("/api/chat/models", headers=GUEST)
    assert guest.status_code in (401, 403)


# ── the terminal ─────────────────────────────────────────────────────────────


OLDER_HUB = HubError(422, "model: Extra inputs are not permitted")


class Terminal:
    """``nerva chat`` in front of a hub that answers what the test says."""

    def __init__(self, refuse=None):
        self.bodies, self.refuse, self.base_url = [], refuse, "http://127.0.0.1:8080"

    def post(self, path, body=None, **_kwargs):
        assert path == "/chat"
        self.bodies.append(body)
        if self.refuse is not None:
            raise self.refuse
        return {"reply": "fine", "pending_approvals": []}

    def run(self, *args):
        out, err = io.StringIO(), io.StringIO()
        context = nerva.Context(environ={}, inp=io.StringIO(""), out=out, err=err, client_factory=lambda _env: self)
        return nerva.main(["chat", *args], context=context), out.getvalue(), err.getvalue()


def test_nerva_chat_sends_a_model_and_a_provider_for_this_message_only():
    terminal = Terminal()
    assert terminal.run("hello", "--model", "qwen3:8b", "--provider", "ollama", "--reasoning", "none")[0] == 0
    assert terminal.run("hello", "--provider", "gemini")[0] == 0
    assert terminal.run("hello")[0] == 0
    assert terminal.bodies == [
        {"message": "hello", "reasoning": "none", "model": "qwen3:8b", "provider": "ollama"},
        {"message": "hello", "provider": "gemini"}, {"message": "hello"}]


def test_nerva_chat_says_why_a_model_was_refused():
    why = "There is no model named x on this hub's local servers. Nothing was sent."
    code, out, err = Terminal(HubError(409, why)).run("hello", "--model", "x")
    assert code != 0 and why in err and out == ""


def test_nerva_chat_names_the_reason_when_an_older_hub_does_not_know_the_option():
    code, _out, err = Terminal(OLDER_HUB).run("hello", "--model", "x")
    assert code != 0 and "this hub does not take a model for one message" in err
    code, _out, err = Terminal(HubError(422, "model: String should match pattern")).run("hello", "--model", "a b")
    assert code != 0 and "does not take a model" not in err


def test_an_image_question_refuses_a_chat_model(tmp_path):
    terminal = Terminal()
    picture = tmp_path / "a.png"
    picture.write_bytes(b"\x89PNG\r\n\x1a\n")
    for flag in (("--model", "x"), ("--provider", "ollama")):
        code, _out, err = terminal.run("what is this", "--image", str(picture), *flag)
        assert code == nerva.EXIT_USAGE and f"{flag[0]} does not apply to an image turn" in err
    assert terminal.bodies == []


def test_an_interactive_chat_sends_its_model_with_every_message_and_says_so():
    from agents.cli.repl import Outgoing, Repl

    terminal, out = Terminal(), io.StringIO()
    context = nerva.Context(environ={}, inp=io.StringIO(""), out=out, err=out, client_factory=lambda _env: terminal)
    chat = Repl(context, model="qwen3:8b", provider="ollama", history=False)
    chat._chat_turn(Outgoing("one"), None, 0, "turn-1")
    chat._chat_turn(Outgoing("two"), None, 0, "turn-2")
    assert [(b["message"], b["provider"], b["model"]) for b in terminal.bodies] == [
        ("one", "ollama", "qwen3:8b"), ("two", "ollama", "qwen3:8b")]
    terminal.refuse = OLDER_HUB
    chat._chat_turn(Outgoing("three"), None, 0, "turn-3")
    assert "this hub does not take a model for one message" in out.getvalue()
    terminal.refuse = None
    chat._chat_turn(Outgoing("/model status"), None, 0, "turn-4")
    chat._chat_turn(Outgoing("/model gemini:gemini-2.5-pro"), None, 0, "turn-5")      # the newer word
    chat._chat_turn(Outgoing("four"), None, 0, "turn-6")
    assert ["model" in b for b in terminal.bodies[-3:]] == [True, False, False]
    assert "no longer apply" in out.getvalue()
