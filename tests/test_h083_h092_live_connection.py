"""H083 and H092: ``nerva channels trial telegram --all`` proves on the running bot that formatting, topics and the
command menu are what Telegram stored, and that a lost connection waits, comes back and can be paused and resumed.

The hub, the command and the wire are real (see ``test_h018_h070_telegram_delivery_proof``). Telegram is a stand-in
on loopback that parses what it is sent, so each part can be broken and must then be the one that fails.
"""
from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import pytest

from agents.core.channels import line, live_check, live_trial, live_trial_steps
from tests import test_h018_h070_telegram_delivery_proof as proof
from tests.support.telegram_live import GROUP, OWNER, SPEED, TOPIC, Phone, hurry
from tests.support.telegram_setup import GOOD, nerva
from tests.test_h018_h070_telegram_delivery_proof import ADMIN, words

world = proof.world
PATH = "/api/admin/channels/telegram/trial"
TOPICS = ("--topic-chat", str(GROUP))


@pytest.fixture(scope="module", autouse=True)
def _phone():
    patch = pytest.MonkeyPatch()
    patch.setattr(proof, "BotApi", Phone)
    yield
    patch.undo()


@pytest.fixture
def hub(_phone, world, monkeypatch):
    world.api.sent.clear()
    world.api.script.clear()
    world.api.calm()
    hurry(monkeypatch, world.adapter)
    yield world
    assert world.adapter.line.watch is None and not world.adapter.line.is_cut


def check(hub, *argv, **options):
    code, out, err = nerva(hub.client, "channels", "trial", "telegram", *argv, **options)
    return code, out, err


def report_of(hub, *argv):
    code, out, err = check(hub, "--json", *argv)
    report = json.loads(out)
    assert code == (0 if report["ok"] else 1), err
    return report, {step["step"]: step for step in report["steps"]}


def test_the_whole_check_passes_and_its_report_shows_the_loss_the_waits_and_what_telegram_stored(hub, tmp_path):
    kept = tmp_path / "trial.json"
    before = len(hub.api.polled)
    code, out, err = check(hub, "--all", *TOPICS, "--out", str(kept))

    assert code == 0, out + err
    assert "The check is complete: every step passed." in out and "verified as api.telegram.org" in out
    assert "You press a button" in err and "cut off from Telegram" in err       # said before it begins
    report = json.loads(kept.read_text(encoding="utf-8"))
    assert report["ok"] is report["complete"] is True and report["mode"] == "live"
    assert [step["step"] for step in report["steps"]] == list(live_trial.STEPS)
    steps = {step["step"]: step["checks"] for step in report["steps"]}

    lost, waited, back = steps["reconnect"][:3]
    assert lost["losses"] == 4 and lost["answers"] == 0 and lost["state"] == "retrying"
    for announced, really, rung in zip(waited["announced_s"], waited["waited_s"], (1, 2, 5, 10), strict=True):
        assert rung * 0.8 <= announced <= rung * 1.2 and really >= announced * 0.9 - 0.2
    assert back["state"] == "healthy" and back["offline_s"] >= 14
    # Telegram saw it too: for all that time nobody asked it anything.
    polled = hub.api.polled[before:]
    assert max(later - earlier for earlier, later in zip(polled, polled[1:], strict=False)) * SPEED >= 13
    assert steps["pause"][0]["pause"] == "paused" and len(steps["pause"]) == 3

    # The menu Telegram holds was compared with the published one, for both kinds of reader.
    everyone, own = steps["menu"][1:]
    assert own["held"] > everyone["held"] > 0 and own["missing"] == own["unknown"] == 0
    # In the group: one message in the topic, and the answer to the command beside it.
    in_group = [body for method, body, _files in hub.api.sent if body["chat_id"] == GROUP and method == "sendMessage"]
    assert len(in_group) >= 2 and {body["message_thread_id"] for body in in_group} == {TOPIC}

    for private in (GOOD, GOOD.split(":")[1], str(OWNER), str(GROUP), "slanted words", "Line 01"):
        assert private not in kept.read_text(encoding="utf-8")
    assert hub.client.get("/status").json()["gateway"].get("trouble") is None
    audit = json.dumps(hub.client.get("/api/admin/audit?limit=50", headers=ADMIN).json())
    assert "delivery check, live: addressed-send passed" in audit, audit
    assert "reconnect passed, pause passed, topics passed" in audit, audit
    assert "paused" in audit and "resumed" in audit         # the owner's own /platform, with its rows


@pytest.mark.parametrize("fault, step, said", [
    ("entities", "rich", "Telegram did not store this formatting: bold, code, italic, pre, text_link."),
    ("words", "rich", "The long text did not arrive whole and in order"),
    ("button", "rich", "The message with a button did not arrive as it was sent."),
    ("menu", "menu", "The menu Telegram holds for your own chat is not the one Nerva published."),
    ("topic", "topics", "The message to the topic did not arrive in that topic."),
    ("no-topics", "topics", "Telegram opened no topic in that group (HTTP 400)."),
])
def test_exactly_the_step_fails_whose_part_telegram_got_wrong(hub, fault, step, said):
    hub.api.fault = fault
    report, steps = report_of(hub, "--steps", "rich,menu,topics", *TOPICS)
    assert [name for name, row in steps.items() if row["status"] != "passed"] == [step]
    assert any(said in row["says"] and not row["ok"] for row in steps[step]["checks"]), steps[step]
    assert report["ok"] is report["complete"] is False


def test_formatting_that_telegram_refuses_is_not_passed_as_plain_words(hub):
    hub.api.script["sendMessage"] = [(400, "Bad Request: can't parse entities")]
    _report, steps = report_of(hub, "--steps", "rich")
    assert steps["rich"]["detail"] == "Telegram refused the formatting, and the message went out as plain words."


@pytest.mark.parametrize("name, said", [
    ("rich", "The button was not pressed within"), ("reconnect", "The button was not pressed within"),
    ("topics", "No command of yours arrived from that topic within")])
def test_without_the_owner_at_the_phone_a_step_is_not_passed(hub, monkeypatch, name, said):
    monkeypatch.setattr(live_trial_steps, "OWNER_SECONDS", 4.0)
    hub.api.present = False
    _report, steps = report_of(hub, "--steps", name, *(TOPICS if name == "topics" else ()))
    assert steps[name]["status"] == "failed"
    assert [said in row["says"] for row in steps[name]["checks"] if not row["ok"]] == [True]


def test_a_press_of_somebody_else_is_not_the_owners(hub):
    hub.api.presser = OWNER + 1
    _report, steps = report_of(hub, "--steps", "rich")
    assert steps["rich"]["detail"] == "The button was pressed by somebody else."


def test_a_bot_that_does_not_wait_longer_after_each_failure_fails_the_check(hub, monkeypatch):
    from agents.core.channels.reconnect import Backoff

    monkeypatch.setattr(hub.adapter, "_backoff", Backoff((3.0,), jitter=0))     # the flat wait of before H100
    _report, steps = report_of(hub, "--steps", "reconnect")
    assert steps["reconnect"]["detail"] == "It did not wait as the reconnect steps say."
    assert steps["reconnect"]["checks"][1]["announced_s"] == [3.0] * 4


def test_the_check_waits_for_the_ladder_to_be_at_its_foot_and_does_not_blame_the_bot(hub, monkeypatch):
    # A loss of its own a moment ago: the next wait would be a long one, and the check would misread it.
    monkeypatch.setattr(live_trial_steps, "HEALTHY_AFTER", 1.0)
    monkeypatch.setattr(live_trial_steps, "SLACK_SECONDS", 3.0)
    hub.adapter._ladder().rung = 4
    _report, steps = report_of(hub, "--steps", "reconnect")
    assert "lost by itself a moment ago" in steps["reconnect"]["detail"] and not hub.api.sent


def test_a_command_answered_outside_its_topic_fails_the_step(hub, monkeypatch):
    from agents.core.channels.telegram import TelegramChannel

    plain = TelegramChannel._topic_args
    # What the hub answers in a turn loses its topic; the check's own message still has it.
    monkeypatch.setattr(TelegramChannel, "_topic_args",
                        lambda self, cid: plain(self, cid) if not self._lanes.usage()["running"] else {})
    monkeypatch.setattr(live_trial_steps, "SLACK_SECONDS", 10.0)
    _report, steps = report_of(hub, "--steps", "topics", *TOPICS)
    assert steps["topics"]["detail"] == "Your command was answered outside the topic it came from."


# ── a cut never outlives the check ───────────────────────────────────────────


def test_a_cut_ends_by_itself_and_with_the_check_and_with_a_new_start_of_the_bot(hub, monkeypatch):
    now = [100.0]
    lone = line.Line(clock=lambda: now[0])
    lone.cut(10_000)
    now[0] += line.MAX_CUT_S - 1
    assert lone.is_cut
    now[0] += 2
    assert not lone.is_cut

    # The step fails in the middle of the loss: the line is whole again.
    async def breaks(*_args):
        assert hub.adapter.line.is_cut
        raise RuntimeError("a fault of the check")

    with monkeypatch.context() as patch:
        patch.setattr(live_trial_steps, "_platform", breaks)
        _report, steps = report_of(hub, "--steps", "pause")
    assert "RuntimeError" in steps["pause"]["detail"] and not hub.adapter.line.is_cut

    # The bot is connected anew while its line is cut: the new start is not cut.
    async def reopened():
        hub.adapter.line.cut(60)
        await hub.adapter.stop()
        await hub.adapter.start()
        return hub.adapter.line.is_cut, hub.adapter.health_snapshot()["state"]

    assert hub.client.portal.call(reopened)[0] is False


def test_a_hub_that_stops_or_an_emergency_stop_ends_the_check_and_says_so(hub, monkeypatch):
    from agents.core import estop

    held = iter([False, False, True])
    monkeypatch.setattr(estop, "is_engaged", lambda: next(held, True))
    _report, steps = report_of(hub, "--steps", "menu,topics", *TOPICS)
    assert [steps[name]["status"] for name in ("menu", "topics")] == ["passed", "skipped"]
    assert "emergency stop" in steps["topics"]["detail"] and not hub.api.sent
    monkeypatch.setattr(estop, "is_engaged", lambda: False)

    monkeypatch.setattr(hub.orch.channel_manager, "_platform_stopping", True)
    hub.api.present = False
    _report, steps = report_of(hub, "--steps", "rich")
    assert steps["rich"]["detail"].startswith("The hub stopped, or the bot was connected anew")


def test_the_line_is_not_cut_under_an_answer_that_is_being_written(hub, monkeypatch):
    monkeypatch.setattr(live_trial_steps, "SLACK_SECONDS", 2.0)
    release = []

    async def busy():
        release.append(asyncio.Event())
        hub.adapter.run_in_session(OWNER, release[0].wait)

    hub.client.portal.call(busy)
    try:
        _report, steps = report_of(hub, "--steps", "reconnect,pause")
        assert {row["status"] for row in steps.values()} == {"skipped"} and not hub.api.sent
        assert all("answering somebody" in row["detail"] for row in steps.values())
    finally:
        hub.client.portal.call(release[0].set)


def test_nothing_is_cut_or_sent_without_the_admin_and_the_command_refuses_what_makes_no_sense(hub, tmp_path):
    assert hub.client.post(PATH, json={"steps": ["reconnect"]}).status_code == 401
    for body in ({"steps": ["topics"], "topic_chat": OWNER}, {"topic_chat": "-100"}, {"steps": ["topics"], "topic_id": 1}):
        assert hub.client.post(PATH, json=body, headers=ADMIN).status_code == 422
    for argv, why in ((("--all", "--topic-chat", "5"), "negative"), (("--all", "--topic-id", "5"), "goes with --topic-chat"),
                      (TOPICS, "goes with --all"), (("--all", "--out", str(tmp_path / "no" / "t.json")), "cannot be written")):
        code, _out, err = check(hub, *argv)
        assert code == 2 and why in err
    assert not hub.api.sent

    # Without a group the check says that it is not complete, and which step was left out.
    code, out, _err = check(hub, "--steps", "topics")
    assert code == 1 and "topics: skipped" in out and "--topic-chat" in out


def test_a_menu_telegram_says_no_to_is_not_reported_as_published():
    from agents.core.channels.telegram import TelegramChannel

    def accepted(status_ok, body):
        return TelegramChannel._method_accepted(SimpleNamespace(is_success=status_ok, json=lambda: body))

    assert accepted(True, {"ok": True}) and not accepted(True, {"ok": False}) and not accepted(False, {"ok": True})


def test_a_decision_card_of_a_turn_in_a_topic_arrives_in_that_topic(hub):
    async def card():
        with hub.adapter._in_topic(GROUP, TOPIC):
            await hub.adapter.send_card(GROUP, {"text": "Approve?"})
        await hub.adapter.send_card(OWNER, {"text": "Approve?"})

    hub.client.portal.call(card)
    assert [body.get("message_thread_id") for _m, body, _f in hub.api.sent] == [TOPIC, None]
    assert words(hub.api.sent) == "Approve?\nApprove?"


def test_the_command_offers_the_steps_the_hub_has():
    from agents.cli import channels as command

    assert command.TRIAL_STEPS == live_trial.STEPS and command.TRIAL_DEFAULT == live_trial.DEFAULT_STEPS
    assert live_check.TICK_S * SPEED < live_trial_steps.LOSSES
