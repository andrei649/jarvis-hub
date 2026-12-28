"""H630 — from an empty data folder to a first task that a chosen local model did.

One real hub (``serve.py`` in its own process) on an empty folder, stopped and started once,
with a stand-in Ollama that gets two models and has loaded neither. The owner does what the
first-run window does, through the routes it calls. The answers of that hub are kept in
``_fixtures/first_run_journey.json``; frontend/src/test/first-run-steps.test.tsx draws them.
"""
import json
import os
from pathlib import Path
from types import SimpleNamespace

import pytest

from agents.core import first_run
from tests.support.selection_world import Hub, Wire

pytestmark = pytest.mark.timeout(240)

NEWEST, CHOSEN = "harbor:7b", "pocket:1b"
SCREEN, FUNNEL, POSTURE = "/api/onboarding/command-center", "/api/onboarding/funnel", "/api/onboarding/posture"
SAVED = Path(__file__).resolve().parent / "_fixtures" / "first_run_journey.json"
#: An empty profile: no key, no bot, no account.
EMPTY = {"TELEGRAM_BOT_TOKEN": None, "TELEGRAM_ALLOWED_USER_IDS": None, "AUTONOMY_OWNER_CHAT_ID": None}
DONE = {"step": "test_chat", "event": "complete"}


def action(screen, key):
    return next(row for row in screen["first_actions"] if row["key"] == key)


def _keep(seen):
    """``KEEP_FIRST_RUN=1`` writes the answers again after the window's data changed."""
    if os.environ.get("KEEP_FIRST_RUN"):
        SAVED.write_text(json.dumps({name: getattr(seen, name) for name in ("before", "models", "chosen", "reply", "after")},
                                    indent=1, sort_keys=True) + "\n", encoding="utf-8")


@pytest.fixture(scope="module")
def run(tmp_path_factory):
    home = tmp_path_factory.mktemp("first-run") / "home"
    home.mkdir(mode=0o700)
    wire = Wire()
    seen, hubs = SimpleNamespace(wire=wire), []
    try:
        hub = Hub(home, wire, EMPTY)
        hubs.append(hub)
        seen.before = hub.get(SCREEN)
        seen.claimed = hub.call("POST", FUNNEL, DONE)                   # before anything answered
        seen.beacon = hub.call("POST", "/api/analytics/event", {"name": "funnel.test_chat.complete"})
        wire.install(CHOSEN)                                            # the owner's own ``ollama pull``
        wire.install(NEWEST)
        wire.installed.append("nomic-embed-text:latest")                # it cannot answer a message
        seen.models = hub.until(lambda: next(iter(        # the hub remembers an empty list for a few seconds
            found for found in [hub.get("/api/models/local")] if found["models"]), None), "no model was listed")
        seen.switched = hub.post("/api/models/local/switch", {"model": CHOSEN, "provider": "ollama"})
        seen.chosen = hub.get(SCREEN)
        seen.asked_before = list(wire.asked)
        task = action(seen.chosen, "first_task")
        seen.reply = hub.post("/chat", {"message": f"{task['ask']}\n\n{task['note']}"})
        seen.asked = list(wire.asked)
        seen.elsewhere = hub.call("POST", FUNNEL, {**DONE, "session_id": "session_" + "0" * 32})
        seen.recorded = hub.call("POST", FUNNEL, {**DONE, "session_id": seen.reply["session_id"]})
        seen.after = hub.get(SCREEN)
        seen.posture = hub.post(POSTURE, {"posture": "companion_wave1"})
        seen.unknown = hub.call("POST", POSTURE, {"posture": "everything"})
        seen.back = hub.post(POSTURE, {"posture": "off"})
        seen.audit = [row["summary"] for row in hub.get("/api/admin/audit?limit=50")["rows"]]
        hub.stop()
        hub = Hub(home, wire, EMPTY)
        hubs.append(hub)
        seen.restarted = hub.get(SCREEN)
        seen.kept = hub.get(f"/sessions/{seen.reply['session_id']}/view")["turns"]
        _keep(seen)
        yield seen
    finally:
        for hub in hubs:
            hub.stop()
        wire.shutdown()
        wire.server_close()


def test_an_empty_profile_chooses_a_local_model_and_that_model_does_the_first_task(run):
    assert run.before["wizard"]["completed"] == [] and run.before["model"]["ready"] is False
    held = action(run.before, "first_task")
    assert (held["ready"], held["reason"]) == (False, "model not loaded")
    offered = [row["id"] for row in run.models["models"] if first_run.can_answer(row)]
    assert offered == [NEWEST, CHOSEN]                      # neither is loaded; the embedding model is not offered
    assert run.switched["active"] == CHOSEN
    # Ollama loads a model at its first message: the task is not held until somebody loads it by hand.
    assert run.chosen["model"]["reason"] == "configured_not_resident" and run.chosen["model"]["loads_on_use"] is True
    assert "loads with the first message" in run.chosen["wizard"]["hint"]
    task = action(run.chosen, "first_task")
    assert (task["ready"], task["reason"]) == (True, None)
    assert run.asked_before == [] and [row[2] for row in run.asked] == [CHOSEN]
    assert run.reply["reply"] == f"{CHOSEN} answers." and run.reply["outcome"]["completion"]["kind"] == "answered"
    assert run.reply["model_calls"] == [{"provider": "ollama", "model": CHOSEN}]


def test_the_first_task_counts_as_done_only_when_a_model_reply_is_saved(run):
    for status, said in (run.claimed, run.elsewhere):
        assert (status, said["reason"]) == (409, "no_model_reply"), said
    # The page-view counter takes a name from anybody and writes to the same table.
    assert run.beacon[0] == 422 and "/api/onboarding/funnel" in str(run.beacon[1])
    assert run.recorded == (200, {"ok": True, "recorded": "funnel.test_chat.complete"})
    assert "test_chat" not in run.chosen["wizard"]["completed"] and "test_chat" in run.after["wizard"]["completed"]


def test_every_optional_integration_of_an_empty_profile_is_shown_as_not_connected(run):
    for screen in (run.before, run.restarted):
        rows = screen["optional_integrations"]
        assert {row["id"] for row in rows} >= {"telegram", "gmail", "google-calendar", "spotify", "cloud-model"}
        assert {row["state"] for row in rows} == {"disconnected"}, rows
        assert all(row["reason"] and row["page"].startswith("/v2/") for row in rows)
    # They are optional: with none of them the task was done.
    assert action(run.restarted, "first_task")["ready"] is True


def test_the_choice_the_reply_and_the_finished_step_are_there_after_a_restart(run):
    assert run.restarted["model"]["selected_model"] == CHOSEN
    assert "test_chat" in run.restarted["wizard"]["completed"]
    assert [(turn["role"], turn["content"]) for turn in run.kept][-1] == ("assistant", f"{CHOSEN} answers.")


def test_choosing_how_much_is_on_returns_a_receipt_of_every_setting_it_changed(run):
    rows = {row["name"]: row for row in run.posture["settings"]}
    assert rows.pop("product.posture") == {"name": "product.posture", "before": "off", "after": "companion_wave1",
                                           "changed": True, "source": "chosen"}
    assert set(rows) == first_run.product_posture.FORCED_NAMES
    assert all((row["after"], row["source"]) == (True, "product.posture:companion_wave1") for row in rows.values())
    assert run.unknown[0] == 422
    assert run.posture["audited"] is True
    kept = [line for line in run.audit if line.startswith("first run: posture companion_wave1")]
    assert len(kept) == 1 and all(f"{name}=True" in kept[0] for name in rows), run.audit
    back = {row["name"]: row["after"] for row in run.back["settings"]}
    assert back == {row["name"]: row["before"] for row in run.posture["settings"]}


def test_the_answers_the_first_run_window_is_drawn_from_are_the_ones_this_hub_gave(run):
    """The screen's own test reads this file, so nothing in it may be what a hub no longer says.
    After such a change run this file once with KEEP_FIRST_RUN=1."""
    saved = json.loads(SAVED.read_text(encoding="utf-8"))
    for name in ("before", "chosen", "after"):
        told, kept = getattr(run, name), saved[name]
        for part in ("install", "model", "wizard"):
            assert set(kept[part]) <= set(told[part]), (name, part)
        assert action(told, "first_task") == action(kept, "first_task")
        rows = {row["id"]: row for row in told["optional_integrations"]}
        assert all(rows.get(row["id"]) == row for row in kept["optional_integrations"]), name
        assert (told["model"]["reason"], told["wizard"]["hint"]) == (kept["model"]["reason"], kept["wizard"]["hint"])
    assert [(row["id"], row["provider"]) for row in run.models["models"]] == [
        (row["id"], row["provider"]) for row in saved["models"]["models"]]
    assert (run.reply["reply"], run.reply["model_calls"]) == (saved["reply"]["reply"], saved["reply"]["model_calls"])
