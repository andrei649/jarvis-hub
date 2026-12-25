"""Choosing a model, from an empty machine to a second start: which model answers, and what a
saved reply says about it.

One real hub on one data folder, started twice (``tests/support/selection_world.py``). Its
owner uses the routes the Model Setup card and the model menu call, the ``nerva`` command and a
Telegram chat. The model servers and Telegram are stand-ins on loopback, and every claim about
the model that was used is also read off the request the stand-in received.
"""
import json
import re
from pathlib import Path
from types import SimpleNamespace

import pytest

from tests.support.selection_world import SYNTHETIC, Hub, Wire

pytestmark = pytest.mark.timeout(240)

DOWNLOADED, OTHER = "pocket:1b", "harbor:7b"
PLAN, PULL, SWITCH = "/api/onboarding/model-plan", "/api/onboarding/model-pull", "/api/models/local/switch"
#: The saved replies as the chat page gets them; frontend/src/test/two-model-replies.test.tsx draws them.
SAVED = Path(__file__).resolve().parent / "_fixtures" / "two_model_replies.json"


def download(hub, model):
    """Ask for *model*, accept the card in the terminal, and wait until the download has ended."""
    before = hub.get(PLAN)["pull"]["job"]
    status, asked = hub.call("POST", PULL, {"model": model})
    assert (status, asked["status"]) == (202, "queued"), asked
    assert hub.get(PLAN)["pull"]["waiting"] == {
        "task_id": asked["task_id"], "model": model, "accepted": False}
    asked_before = len(hub.wire.pulls)
    hub.cli("approvals", "accept", str(asked["task_id"]))

    def ended():
        job = hub.get(PLAN)["pull"]["job"]
        return job if job and job != before and job["status"] != "running" else None

    job = hub.until(ended, "the accepted download did not end")
    assert len(hub.wire.pulls) == asked_before + 1 and job["model"] == model
    return job


def offered(hub):
    return [row["id"] for row in hub.get("/api/models/local")["models"] if row["available"]]


def choose(hub, model):
    assert hub.post(SWITCH, {"model": model}) == {"ok": True, "active": model, "provider": "ollama"}


def say(hub, text):
    return hub.post("/chat", {"message": text, "agent": "jarvis"})


def saved_turns(hub, session):
    keep = ("role", "content", "agent_id", "model_calls", "reply_usage")
    turns = hub.get(f"/sessions/{session}/view")["turns"]
    return [{key: turn[key] for key in keep if key in turn} for turn in turns]


@pytest.fixture(scope="module")
def world(tmp_path_factory):
    home = tmp_path_factory.mktemp("selection") / "home"
    home.mkdir(mode=0o700)
    wire = Wire()
    seen = SimpleNamespace(home=home, wire=wire, hubs=[])

    def start():
        seen.hubs.append(Hub(home, wire))
        return seen.hubs[-1]

    seen.start = start
    try:
        yield seen
    finally:
        for hub in seen.hubs:
            hub.stop()
        wire.shutdown()
        wire.server_close()


@pytest.fixture(scope="module")
def first(world):
    """The first run: a download that breaks off, the same one again, then two models in turn."""
    hub, wire = world.start(), world.wire
    seen = SimpleNamespace(empty=offered(hub), before=hub.get("/api/onboarding/command-center")["model"])
    wire.break_download = True
    seen.broken = download(hub, DOWNLOADED)
    seen.offered_after_break, seen.refused = offered(hub), hub.call("POST", SWITCH, {"model": DOWNLOADED})
    wire.install(OTHER)                          # the owner's own ``ollama pull``
    wire.break_download = False
    seen.finished = download(hub, DOWNLOADED)
    seen.offered, seen.installed = offered(hub), hub.get(PLAN)["ollama"]["models"]
    choose(hub, DOWNLOADED)
    seen.replies = [say(hub, "Good morning, hub.")]
    choose(hub, OTHER)
    seen.replies.append(say(hub, "And once more, please."))
    choose(hub, DOWNLOADED)
    seen.asked = list(wire.asked)
    seen.session = seen.replies[0]["session_id"]
    seen.saved = saved_turns(hub, seen.session)
    # The other model is updated, and Ollama lists the newest first: a lost choice would show it.
    wire.installed.sort(key=[OTHER, DOWNLOADED].index)
    # For the second run: agents without a policy of their own take the cloud route when there is one.
    # A title for a new chat would be one more request to a model.
    for category, values in (("llm", {"cloud_fallback": "always"}), ("memory", {"session_titles": False})):
        assert hub.call("PUT", f"/api/admin/settings/{category}", {"values": values})[0] == 200
    hub.stop()
    return seen


@pytest.fixture(scope="module")
def second(world, first):
    """The hub started again on the same data folder."""
    return world.start()


def test_a_download_that_breaks_off_is_reported_and_offers_nothing_until_it_is_finished(first):
    assert first.empty == [] and first.before["ready"] is False
    assert (first.broken["status"], first.broken["reason"]) == ("failed", "download_interrupted")
    assert 0 < first.broken["bytes_completed"] < first.broken["bytes_total"]
    assert first.offered_after_break == []
    assert first.refused == (404, {"error": f"model '{DOWNLOADED}' not available locally", "available": []})
    assert (first.finished["status"], first.finished["reason"]) == ("done", "")
    assert set(first.offered) == set(first.installed) == {DOWNLOADED, OTHER}
    assert first.replies[0]["reply"] == f"{DOWNLOADED} answers."


def test_after_a_restart_the_chosen_model_is_active_and_each_earlier_reply_names_its_own(first, second):
    assert first.asked == [(f"127.0.0.1:{second.wire.port}", "/api/generate", model) for model in (DOWNLOADED, OTHER)]
    models = second.get("/api/models/local")
    assert models["active"] == DOWNLOADED                 # the last choice, not the newest model on the list
    assert [row["id"] for row in models["models"]] == [OTHER, DOWNLOADED]
    assert second.get("/memory")["session"] == first.session
    turns = saved_turns(second, first.session)
    assert turns == first.saved == json.loads(SAVED.read_text(encoding="utf-8"))["turns"]
    replies = [turn for turn in turns if turn["role"] == "assistant"]
    assert [reply["model_calls"] for reply in replies] == [
        [{"provider": "ollama", "model": model}] for model in (DOWNLOADED, OTHER)]


def used(hub, send):
    """What one message resolved to: the server and model asked, the saved reply's receipt, the
    route in the agent's run history and the address in the network ledger."""
    def ledger():
        return [row for row in hub.get("/api/admin/network/calls")["recent"] if row["plugin"].startswith("llm:")]

    asked, runs, before = len(hub.wire.asked), hub.get("/api/agents/jarvis/history")["runs"], len(ledger())
    session = send()
    run = hub.until(lambda: next(iter(
        row for row in hub.get("/api/agents/jarvis/history")["runs"][:1] if row not in runs), None),
        "the message was not answered")
    (host, path, model), = hub.wire.asked[asked:]
    assert run["output_preview"] == f"{model} answers."
    reply = hub.until(lambda: next(iter(
        turn for turn in saved_turns(hub, session())[-1:] if turn["role"] == "assistant"), None),
        "the reply was not saved")
    call, = reply["model_calls"]
    rows = ledger()
    row, = rows[:len(rows) - before]
    assert call["model"] == model
    return {"provider": call["provider"], "model": model, "route": run["route"], "path": path,
            "host": host, "ledger": (row["plugin"], row["host"], row.get("port"))}


def in_terminal(hub):
    def send():
        session = json.loads(hub.cli("chat", "Good morning, hub.", "--json"))["session_id"]
        return lambda: session
    return used(hub, send)


def in_telegram(hub):
    def send():
        hub.wire.message("Good morning, hub.")
        return lambda: next(row["id"] for row in hub.get("/sessions")["sessions"]
                            if re.match("ch_telegram_", row["id"]))
    return used(hub, send)


def test_the_terminal_and_a_telegram_chat_use_the_same_selected_provider_and_the_same_default(second):
    def listed():
        return json.loads(second.cli("provider", "custom", "list"))

    here, port = f"127.0.0.1:{second.wire.port}", second.wire.port
    default = {"provider": "ollama", "model": DOWNLOADED, "route": "local", "path": "/api/generate",
               "host": here, "ledger": ("llm:ollama", "127.0.0.1", port)}
    second.cli("provider", "custom", "create", "--key", "synth", "--name", "Synth", "--base-url",
               f"{second.wire.url}/v1", "--model", SYNTHETIC, "--auth-type", "none", "--data-policy", "local")
    row = listed()
    second.cli("provider", "custom", "activate", "synth", "--revision", str(row["endpoints"][0]["revision"]),
               "--choice-epoch", str(row["choice_epoch"]), "--acknowledge-unknown-price")
    terminal, telegram = in_terminal(second), in_telegram(second)
    assert terminal == telegram == {
        "provider": "custom:synth", "model": SYNTHETIC, "route": "cloud-compatible",
        "path": "/v1/chat/completions", "host": here, "ledger": ("llm:custom:synth", "127.0.0.1", port)}

    second.cli("provider", "custom", "clear", "--choice-epoch", str(listed()["choice_epoch"]))
    assert listed()["active"] is None
    terminal, telegram = in_terminal(second), in_telegram(second)
    assert terminal == telegram == default
