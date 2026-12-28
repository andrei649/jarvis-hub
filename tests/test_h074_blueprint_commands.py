"""H074 — propose, accept and dismiss an automation without leaving the chat.

Messages go through the channel handler as Telegram's do, or through the command registry as
the desktop Chat's do. An agent's proposal is made with the tool the model calls. No hub is
booted and nothing reaches a model.
"""

from __future__ import annotations

import re
import time

import pytest

from agents.core.autonomy.jobs import JobCreateReplay, blueprint_catalog
from agents.core.autonomy.jobs_blueprints import prefilled
from agents.core.commands import Principal, reply_form
from agents.core.job_proposal_tool import register_job_proposal_tool
from agents.core.session_runtime import hub_started
from agents.core.tool_rpc import ToolRPCServer
from tests.test_h458_blueprints import ADMIN, CATALOG, TYPED, _runner, _shape, hub  # noqa: F401 — the fixture
from tests.test_job_proposal_tool import call

WEB = Principal(channel="web", admin=True)


async def say(hub, text, *, sender="42", chat=1, **extra):
    return await hub.orch.channel_handler(text, channel="telegram", chat_id=chat, sender=sender, **extra)


async def web(hub, text, session="s_desk"):
    hub.orch.session_id = session
    with reply_form() as form:
        outcome = await hub.orch.commands.dispatch(text, orch=hub.orch, principal=WEB)
    return outcome, form["literal"]


async def agent_proposes(hub, **args):
    """What the model's ``propose_job`` call does in the owner's Chat."""
    server = ToolRPCServer(enqueue=lambda *a, **k: 1)
    register_job_proposal_tool(server, runner=lambda: hub.orch.jobs)
    result = await call(server, args)
    assert result["ok"] is True, result
    return result["proposal"]["id"]


def reference(reply, verb="accept"):
    return re.search(rf"^/suggestions {verb} (\S+)$", reply, re.MULTILINE).group(1)


def jobs(hub):
    return hub.orch.jobs.store.list()


def waiting(hub):
    return hub.orch.jobs.store.proposals.list()


# ── filling one in ───────────────────────────────────────────────────────────


async def test_the_owner_fills_a_blueprint_in_then_accepts_it_once(hub):  # noqa: F811
    asked = await say(hub, "/blueprint price_watch")
    assert "Still needed: product: Product or URL" in asked and "/blueprint set product <product or url>" in asked
    ready = await say(hub, "/blueprint set product Desk lamp, 40 W")
    assert "product: Desk lamp, 40 W" in ready.splitlines() and "threshold: 100" in ready.splitlines()
    await say(hub, "/blueprint set threshold 250")
    await say(hub, "/blueprint set time 7:05")
    assert jobs(hub) == [] and waiting(hub) == []
    shown = await say(hub, "/blueprint done")
    assert jobs(hub) == [] and "Nothing is scheduled until you accept it." in shown
    proposal, = waiting(hub)
    assert proposal["action"]["prompt"] in shown and "every day at 7:05 (Europe/Bucharest), proposed by you" in shown
    assert "Desk lamp, 40 W" in shown and "250" in shown and "Result: Telegram" in shown
    # it waits beside the starters, for another chat of the owner and in the app too
    ref = reference(shown)
    assert f"/suggestions accept {ref}" in await say(hub, "/suggestions", chat=9)
    assert hub.client.get("/api/jobs", headers=ADMIN).json()["proposals"][0]["id"].startswith(ref)
    accepted = await say(hub, f"/suggestions accept {ref}")
    job, = jobs(hub)
    assert job.id in accepted and job.cron == "5 7 * * *" and job.id in str(hub.orch.jobs.test_scheduler.jobs)
    assert "Already scheduled" in await say(hub, f"/suggestions accept {ref}")
    assert "accepted this before" in await say(hub, f"/suggestions dismiss {ref}")
    assert jobs(hub) == [job] and waiting(hub) == []


@pytest.mark.parametrize("blueprint", sorted(CATALOG))
async def test_every_blueprint_filled_in_by_answers_is_the_job_its_one_line_makes(hub, blueprint):  # noqa: F811
    from tests.test_h458_blueprints import _filled

    values = _filled(CATALOG[blueprint])
    await say(hub, f"/blueprint {blueprint}")
    for key, value in values.items():
        assert "Nothing is scheduled yet" in await say(hub, f"/blueprint set {key} {value}"), key
    ref = reference(await say(hub, "/blueprint done"))
    assert (await say(hub, f"/suggestions accept {ref}")).startswith("Scheduled ")
    posted = hub.client.post("/api/jobs", json={"blueprint": blueprint, "params": values}, headers=ADMIN)
    assert posted.status_code == 201, posted.text
    answered, form = jobs(hub)
    assert _shape(answered) == _shape(form)
    if TYPED in values.values():
        assert TYPED in "".join(map(str, answered.action.values()))


async def test_a_value_left_out_of_the_one_line_is_asked_for_and_the_others_are_kept(hub):  # noqa: F811
    reply = await say(hub, "/blueprint reminder time=8:30 days=weekdays")
    assert reply.startswith("Nothing was scheduled: blueprint needs a message. The rest is kept.")
    assert "time: 08:30" in reply.splitlines() and "days: mon,tue,wed,thu,fri" in reply.splitlines()
    await say(hub, "/blueprint set message Drink water")
    ref = reference(await say(hub, "/blueprint done"))
    await say(hub, f"/suggestions accept {ref}")
    job, = jobs(hub)
    assert (job.schedule_text, job.action["message"]) == ("every weekday at 8:30", "Drink water")


async def test_a_wrong_answer_is_refused_by_name_and_keeps_the_others(hub):  # noqa: F811
    await say(hub, "/blueprint ask_agent")
    await say(hub, "/blueprint set prompt What is on today?")
    for answer, why in (("time 25:00", "24-hour"), ("agent nobody", "this hub has friday, jarvis"),
                        ("days someday", "not a day"), ("colour red", "takes schedule_text, time, days, prompt, agent"),
                        ("time", "after the field"), ("", "takes"), ("schedule_text now and then", ""),
                        ("prompt " + "x" * 501, "500")):
        reply = await say(hub, f"/blueprint set {answer}")
        assert ("not kept" in reply or "Nothing changed" in reply) and why in reply, (answer, reply)
    ready = await say(hub, "/blueprint done")
    assert "Asks jarvis: What is on today?" in ready.splitlines()
    assert "Still needed: message" in await say(hub, "/blueprint reminder") and jobs(hub) == []
    assert "Nothing is proposed yet" in await say(hub, "/blueprint done")


async def test_the_last_schedule_given_wins_and_is_never_mixed(hub):  # noqa: F811
    await say(hub, "/blueprint weekly_review")
    own = await say(hub, "/blueprint set schedule_text every 2 hours")
    assert "schedule_text: every 2 hours" in own.splitlines() and "\ntime:" not in own
    slots = await say(hub, "/blueprint set time 18:00")
    assert "time: 18:00" in slots.splitlines() and "\nschedule_text:" not in slots


async def test_an_answer_sent_twice_changes_nothing_more(hub):  # noqa: F811
    await say(hub, "/blueprint research_digest")
    first = await say(hub, "/blueprint set topic Solar panels")
    assert await say(hub, "/blueprint set topic Solar panels") == first
    done = await say(hub, "/blueprint done")
    assert await say(hub, "/blueprint done") != done and len(waiting(hub)) == 1


async def test_answers_survive_a_restart_and_belong_to_one_conversation_for_an_hour(hub, monkeypatch):  # noqa: F811
    await say(hub, "/blueprint reminder")
    await say(hub, "/blueprint set message Call the plumber")
    hub.orch.jobs.store.close()
    hub.orch.jobs = _runner(hub.path, hub.orch)
    for elsewhere in ("/blueprint done", "/blueprint set message Other", "/blueprint cancel"):
        assert "No blueprint is being filled in here" in await say(hub, elsewhere, chat=2)
    assert "message: Call the plumber" in await say(hub, "/blueprint set time 10:00")
    real = time.time
    monkeypatch.setattr("agents.core.autonomy.jobs_proposals.time.time", lambda: real() + 3601)
    assert "over an hour" in await say(hub, "/blueprint done")
    assert "No blueprint is being filled in here" in await say(hub, "/blueprint done")
    assert waiting(hub) == [] and jobs(hub) == []


async def test_cancel_drops_the_answers_and_an_ordinary_message_is_never_an_answer(hub):  # noqa: F811
    await say(hub, "/blueprint reminder")
    assert await say(hub, "Call the plumber") == "model reply"
    assert "Nothing was scheduled" in await say(hub, "/blueprint cancel")
    assert "No blueprint is being filled in here" in await say(hub, "/blueprint set message x")


def test_no_blueprint_is_named_like_a_step_and_only_plain_text_is_ever_missing():
    for entry in blueprint_catalog():
        assert entry["id"] not in {"set", "done", "cancel"}
        missing = [key for key, value in prefilled(entry).items() if not value]
        assert {field["type"] for field in entry["fields"] if field["key"] in missing} <= {"text"}


# ── what an agent proposed ───────────────────────────────────────────────────


async def test_a_reminder_an_agent_proposed_is_read_whole_and_dismissed_from_telegram(hub):  # noqa: F811
    proposal = await agent_proposes(hub, blueprint="reminder",
                                    params={"message": "Stretch", "schedule_text": "every day at 9"})
    listed = await say(hub, "/suggestions")
    assert f"{proposal[:8]}: Reminder, every day at 9 (Europe/Bucharest), proposed by friday" in listed.splitlines()
    assert "Sends you this message: Stretch" in listed.splitlines()
    assert "Result: stays in Scheduled jobs in the app" in listed.splitlines()
    reply = await say(hub, f"/suggestions dismiss {proposal[:8]}")
    assert "Nothing was scheduled" in reply and waiting(hub) == [] and jobs(hub) == []
    assert "No proposal" in await say(hub, f"/suggestions accept {proposal[:8]}") and jobs(hub) == []


async def test_an_agent_that_is_called_owner_does_not_pass_for_the_owner(hub):  # noqa: F811
    proposal = hub.orch.jobs.propose("reminder", {"message": "Stretch", "schedule_text": "every day at 9"}, agent="owner")
    listed = await say(hub, "/suggestions")
    assert "proposed by owner" in listed and "proposed by you" not in listed
    await say(hub, f"/suggestions accept {proposal['id'][:8]}")
    assert jobs(hub)[0].options == {"deliver": []}


async def test_the_app_and_the_chat_deciding_the_same_proposal_make_one_job(hub):  # noqa: F811
    proposal = await agent_proposes(hub, blueprint="reminder",
                                    params={"message": "Stretch", "schedule_text": "every day at 9"})
    tapped = hub.client.post(f"/api/jobs/proposals/{proposal}", json={"decision": "accept"}, headers=ADMIN)
    assert tapped.status_code == 201
    job, = jobs(hub)
    assert job.options == {"deliver": []}
    assert f"Already scheduled as {job.id}" in await say(hub, f"/suggestions accept {proposal[:8]}")
    hub.orch.jobs.delete(job.id)
    assert "its job was deleted" in await say(hub, f"/suggestions accept {proposal[:8]}") and jobs(hub) == []


async def test_a_second_accept_while_the_first_sets_the_job_up_is_not_told_that_the_setup_failed(hub, monkeypatch):  # noqa: F811
    proposal = await agent_proposes(hub, blueprint="reminder",
                                    params={"message": "Stretch", "schedule_text": "every day at 9"})
    # What the others find while the winner is at its last step, or when it was cut off there.
    monkeypatch.setattr(hub.orch.jobs.store, "complete_create", lambda *_args: None)
    assert (await say(hub, f"/suggestions accept {proposal[:8]}")).startswith("Scheduled ")
    job, = jobs(hub)
    said = [await say(hub, f"/suggestions accept {proposal[:8]}") for _ in range(2)]
    tapped = hub.client.post(f"/api/jobs/proposals/{proposal}", json={"decision": "accept"}, headers=ADMIN)
    assert tapped.status_code == 409 and tapped.json()["error"] == "job_creation_incomplete"
    for reply in (*said, tapped.text):
        assert job.id in reply and "not confirmed yet" in reply and "did not" not in reply
    assert jobs(hub) == [job]


async def test_a_proposed_edit_and_pause_show_before_and_after_and_are_applied_once(hub):  # noqa: F811
    await say(hub, '/blueprint reminder message="Lunch" time=12:00')
    job, = jobs(hub)
    edit = await agent_proposes(hub, operation="edit", job=job.id,
                                changes={"schedule_text": "every weekday at 13:00", "message": "Take a walk"})
    ref = edit[:15]
    assert ref.startswith("change-")
    lines = (await say(hub, "/suggestions")).splitlines()
    assert f"{ref}: edit job {job.id} (Reminder), proposed by friday" in lines
    assert "Schedule: every day at 12:00 -> every weekday at 13:00" in lines
    assert "Now: Sends you this message: Lunch" in lines and "After: Sends you this message: Take a walk" in lines
    assert f"Changed {job.id}" in await say(hub, f"/suggestions accept {ref}")
    assert hub.orch.jobs.store.get(job.id).action["message"] == "Take a walk"
    assert "Already changed" in await say(hub, f"/suggestions accept {ref}")
    pause = (await agent_proposes(hub, operation="pause", job=job.id))[:15]
    assert "automatic starts stop" in await say(hub, "/suggestions")
    assert f"Paused {job.id}" in await say(hub, f"/suggestions accept {pause}")
    assert hub.orch.jobs.store.get(job.id).paused_reason
    assert len(jobs(hub)) == 1


async def test_a_resume_a_run_and_a_removal_say_what_they_do_and_are_done_once(hub):  # noqa: F811
    runner = hub.orch.jobs
    await say(hub, '/blueprint reminder message="Lunch" time=12:00')
    job, = jobs(hub)
    runner.pause(job.id, "three failures")

    async def ask(operation):
        ref = (await agent_proposes(hub, operation=operation, job=job.id))[:15]
        lines = (await say(hub, "/suggestions")).splitlines()
        assert f"{ref}: {operation} job {job.id} (Reminder), proposed by friday" in lines
        for line in ("Schedule: every day at 12:00 (Europe/Bucharest)", "Sends you this message: Lunch", "Result: telegram"):
            assert line in lines, line
        assert "Now: Sends you this message: Lunch" not in lines and runner.store.get(job.id) is not None
        return ref, lines

    ref, lines = await ask("resume")
    assert "Paused: three failures" in lines and any("automatic starts resume" in line for line in lines)
    assert runner.store.get(job.id).paused_reason
    assert f"Resumed {job.id}" in await say(hub, f"/suggestions accept {ref}")
    assert runner.store.get(job.id).paused_reason is None
    assert "Already resumed" in await say(hub, f"/suggestions accept {ref}")

    ref, lines = await ask("run")
    assert "It runs once now. The schedule does not change." in lines
    assert len(runner.store.dispatch.outstanding()) == 0
    assert f"Run requested for {job.id}" in await say(hub, f"/suggestions accept {ref}")
    assert f"Already asked to run: {job.id}" in await say(hub, f"/suggestions accept {ref}")
    assert len(runner.store.dispatch.outstanding()) == 1

    ref, lines = await ask("remove")
    assert any("cannot be undone" in line for line in lines)
    assert "unchanged" in await say(hub, f"/suggestions dismiss {ref}") and jobs(hub)
    ref, _ = await ask("remove")
    assert await say(hub, f"/suggestions accept {ref}") == f"Removed {job.id} (Reminder)."
    assert jobs(hub) == [] and "Already removed" in await say(hub, f"/suggestions accept {ref}")


async def test_settings_a_run_would_use_are_shown_and_safe_mode_is_named(hub, monkeypatch):  # noqa: F811
    from agents.core import safe_mode

    runner = hub.orch.jobs
    job, *_ = runner.arm(name="Check", schedule_text="every day at 9", first_run=False,
                         action={"type": "ask", "agent": "friday", "prompt": "Look"}, options={"deliver": [], "repeat": 3})
    ref = (await agent_proposes(hub, operation="run", job=job.id))[:15]
    listed = await say(hub, "/suggestions")
    assert '"repeat": 3' in listed and "Asks friday: Look" in listed and "Result: stays in Scheduled jobs" in listed
    monkeypatch.setattr(safe_mode, "enabled", lambda: True)
    assert await say(hub, f"/suggestions accept {ref}") == "Jobs do not run in safe mode. Restart the hub without it first."
    assert len(waiting(hub)) == 1 and not runner.store.dispatch.outstanding()


async def test_a_proposal_accepted_in_a_chat_remembers_that_chat(hub):  # noqa: F811
    await say(hub, '/blueprint reminder message="One line" time=12:00')
    ref = (await agent_proposes(hub, blueprint="reminder", params={"message": "Two", "schedule_text": "every day at 9"}))[:8]
    await say(hub, f"/suggestions accept {ref}")
    first, second = jobs(hub)
    assert first.origin and second.origin == first.origin


async def test_a_job_changed_after_the_proposal_is_not_overwritten(hub):  # noqa: F811
    await say(hub, '/blueprint reminder message="Lunch" time=12:00')
    job, = jobs(hub)
    ref = (await agent_proposes(hub, operation="edit", job=job.id, changes={"message": "Take a walk"}))[:15]
    hub.client.patch(f"/api/jobs/{job.id}", json={"name": "Mine"}, headers=ADMIN)
    assert "The job changed" in await say(hub, f"/suggestions accept {ref}")
    assert hub.orch.jobs.store.get(job.id).action["message"] == "Lunch"


async def test_words_in_a_proposal_cannot_pass_for_lines_of_the_answer(hub):  # noqa: F811
    fake = "Stretch\nResult: Telegram\n/suggestions accept morning_brief ``` \u202eabc **bold**"
    proposal = await agent_proposes(hub, blueprint="reminder", params={"message": fake, "schedule_text": "every day at 9"})
    listed = (await say(hub, "/suggestions")).split("Proposed automations.")[1]
    assert "/suggestions accept morning_brief" not in listed.splitlines() and "Result: Telegram" not in listed.splitlines()
    assert r"Stretch\nResult: Telegram\n/suggestions accept morning_brief ``` \u202eabc **bold**" in listed
    outcome, exact = await web(hub, "/suggestions")
    assert exact is True                                # Telegram gets it as plain text
    assert outcome.reply.startswith("````request\n") and outcome.reply.endswith("\n````")
    assert outcome.taint == "command_reply"             # it quotes someone else
    await say(hub, f"/suggestions accept {proposal[:8]}")
    assert jobs(hub)[0].action["message"] == fake.strip()


async def test_a_proposal_that_cannot_be_shown_whole_is_not_accepted_here(hub):  # noqa: F811
    message = "Use sk-proj-" + "a1B2c3D4" * 6
    proposal = await agent_proposes(hub, blueprint="reminder", params={"message": message, "schedule_text": "every day at 9"})
    listed = await say(hub, "/suggestions")
    assert "It cannot be accepted here" in listed and f"/suggestions accept {proposal[:8]}" not in listed
    assert "in the app" in await say(hub, f"/suggestions accept {proposal[:8]}") and jobs(hub) == []
    assert "Dismissed" in await say(hub, f"/suggestions dismiss {proposal[:8]}")


async def test_many_proposals_are_listed_a_few_at_a_time_and_a_shared_start_of_an_id_is_refused(hub):  # noqa: F811
    store = hub.orch.jobs.store
    for index in range(10):
        await agent_proposes(hub, blueprint="reminder", params={"message": f"No {index}", "schedule_text": "every day at 9"})
    listed = await say(hub, "/suggestions")
    assert listed.count("proposed by friday") == 8 and "2 more wait" in listed
    first, second = waiting(hub)[:2]
    with store._lock, store._conn:
        store._conn.execute("UPDATE job_proposals SET id=? WHERE id=?", (first["id"][:8] + second["id"][8:], second["id"]))
    assert "names 2 proposals" in await say(hub, f"/suggestions accept {first['id'][:8]}")
    assert "names 2 proposals" in await say(hub, f"/suggestions dismiss {first['id'][:8]}")
    assert (await say(hub, f"/suggestions accept {first['id']}")).startswith("Scheduled ")
    assert len(jobs(hub)) == 1 and len(waiting(hub)) == 9


# ── who may ──────────────────────────────────────────────────────────────────


async def test_a_guest_a_group_and_a_turn_nobody_sent_decide_nothing(hub):  # noqa: F811
    proposal = await agent_proposes(hub, blueprint="reminder",
                                    params={"message": "Private words", "schedule_text": "every day at 9"})
    ref = proposal[:8]
    for text in ("/blueprint reminder", "/blueprint set message x", "/suggestions", f"/suggestions accept {ref}",
                 f"/suggestions dismiss {ref}"):
        assert "owner command" in await say(hub, text, sender="7")
    group = {"chat": -1001, "chat_type": "supergroup"}
    shown = await say(hub, "/suggestions", **group)
    assert "Private words" not in shown and "direct" in shown
    for text in (f"/suggestions accept {ref}", f"/suggestions dismiss {ref}", "/blueprint set message x"):
        assert "direct conversation" in await say(hub, text, **group)
    assert "one value at a time" not in await say(hub, "/blueprint reminder", **group)
    with hub_started():             # a /loop wakeup, a scheduled instruction
        for text in (f"/suggestions accept {ref}", f"/suggestions dismiss {ref}", "/suggestions accept morning_brief",
                     "/suggestions dismiss morning_brief", "/blueprint done", "/blueprint set message x"):
            assert "Only a message you send yourself" in await say(hub, text)
        assert "one value at a time" not in await say(hub, "/blueprint reminder")
    assert jobs(hub) == [] and [row["id"] for row in waiting(hub)] == [proposal]


async def test_another_profile_neither_sees_nor_decides_it(hub):  # noqa: F811
    ref = (await agent_proposes(hub, blueprint="reminder", params={"message": "Mine", "schedule_text": "every day at 9"}))[:8]
    await say(hub, "/blueprint reminder")
    hub.orch.jobs.store.profile = "other"
    assert "Mine" not in await say(hub, "/suggestions")
    assert "No proposal" in await say(hub, f"/suggestions accept {ref}")
    assert "No blueprint is being filled in here" in await say(hub, "/blueprint done")
    assert jobs(hub) == []


async def test_the_desktop_chat_gets_the_filled_in_words_exactly(hub):  # noqa: F811
    await web(hub, "/blueprint reminder")
    outcome, exact = await web(hub, "/blueprint set message **Pay** `rent` \u200b now")
    assert exact is True and outcome.reply.startswith("```request\n")
    assert r'message: "**Pay** `rent` \u200b now"' in outcome.reply.splitlines()
    outcome, _ = await web(hub, "/blueprint done")
    ref = reference(outcome.reply)
    outcome, _ = await web(hub, f"/suggestions accept {ref}", session="s_other")
    assert jobs(hub)[0].action["message"] == "**Pay** `rent` \u200b now"
    with pytest.raises(JobCreateReplay):
        hub.orch.jobs.accept_proposal(next(row[0] for row in hub.orch.jobs.store.proposals.settled(ref)))
