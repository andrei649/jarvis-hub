"""H062 — a channel NAME resolves to its destination: the home channel and declared names.

The owner declares a name from the chat it should mean (``/sethome``, ``/channels name dev``)
or in Settings; sends, scheduled jobs, the daily brief and ``nerva send`` then address it.
Names come only from the owner: a chat's title, which anybody in it can set, is never one.
"""

from __future__ import annotations

import io

import pytest

from agents.cli import nerva
from agents.core import settings_db
from agents.core.autonomy.jobs import JobRunner, JobStore
from tests.h062_fixture import OWNER_CHAT, hub, say, web_app

GROUP = -1009876
DEV = {"dev": {"channel": "telegram", "chat_id": GROUP, "thread_id": 7}}
HOME = {"home": {"channel": "telegram", "chat_id": GROUP}}


@pytest.fixture
def rig(tmp_path, monkeypatch):
    return lambda settings=None: hub(tmp_path, monkeypatch, settings)


async def post(orch, monkeypatch, **body):
    async with web_app(orch, monkeypatch) as client:
        return await client.post("/api/channels/send", json={"text": "build is green", **body})


# ── sending to a name ────────────────────────────────────────────────────────

@pytest.mark.parametrize("spelling", ["#dev", "dev", "#DEV", " #dev "])
async def test_a_send_to_a_declared_name_reaches_its_chat_and_topic(rig, monkeypatch, spelling):
    orch, telegram, _ = rig({"channels.directory": DEV})
    reply = await post(orch, monkeypatch, channel=spelling)
    assert reply.status_code == 200, reply.text
    assert reply.json()["channel"] == "telegram" and reply.json()["name"] == "#dev"
    assert telegram.sent == [("build is green", {"chat_id": GROUP, "message_thread_id": 7})]
    event, fields = orch.action_audit.events[-1]
    assert event == "channel.send" and fields["name"] == "#dev" and fields["delivered"] is True


async def test_an_unknown_name_is_refused_and_the_refusal_lists_the_known_ones(rig, monkeypatch):
    orch, telegram, _ = rig({"channels.directory": DEV})
    reply = await post(orch, monkeypatch, channel="#ops")
    assert reply.status_code == 422
    assert "#ops" in reply.json()["error"] and "#dev" in reply.json()["error"]
    assert telegram.sent == []


async def test_with_no_names_declared_the_refusal_says_how_to_declare_one(rig, monkeypatch):
    orch, telegram, _ = rig()
    reply = await post(orch, monkeypatch, channel="#dev")
    assert reply.status_code == 422 and "/channels name" in reply.json()["error"]
    assert telegram.sent == []


async def test_the_home_channel_takes_what_nerva_sends_to_telegram_on_its_own(rig, monkeypatch):
    orch, telegram, _ = rig({"channels.directory": HOME})
    assert (await post(orch, monkeypatch, channel="telegram")).status_code == 200
    assert telegram.sent[-1][1] == {"chat_id": GROUP}


async def test_without_a_home_the_owner_chat_stays_the_destination(rig, monkeypatch):
    orch, telegram, _ = rig({"channels.directory": DEV})
    assert (await post(orch, monkeypatch, channel="telegram")).status_code == 200
    assert telegram.sent[-1][1] == {"chat_id": OWNER_CHAT}


async def test_a_home_entry_that_cannot_be_read_is_refused_not_sent_elsewhere(rig, monkeypatch):
    orch, telegram, _ = rig()
    orch._runtime_settings["channels.directory"] = {"home": {"channel": "telegram", "chat_id": "nope"}}
    reply = await post(orch, monkeypatch, channel="telegram")
    assert reply.status_code == 422 and "channels.directory" in reply.json()["error"]
    assert telegram.sent == []


async def test_the_targets_route_lists_the_names(rig, monkeypatch):
    orch, _, _ = rig({"channels.directory": {**DEV, **HOME}})
    async with web_app(orch, monkeypatch) as client:
        body = (await client.get("/api/channels/targets")).json()
    assert {row["name"]: (row["channel"], row["ready"]) for row in body["names"]} == {
        "#dev": ("telegram", True), "#home": ("telegram", True)}
    assert [row["channel"] for row in body["targets"]] == ["telegram", "web", "voice"]


# ── the CLI ──────────────────────────────────────────────────────────────────

class _Hub:
    """The hub as the CLI sees it: what it was posted, and what it answers."""

    def __init__(self, names):
        self.names, self.posted = names, []

    def get(self, path):
        if path == "/api/channels/targets":
            return {"targets": [{"channel": "telegram", "ready": True, "reason": ""}], "names": self.names}
        return {"enabled": True, "threads": []}

    def post(self, path, payload, timeout=None):
        self.posted.append((path, payload))
        return {"ok": True, "audited": True, "channel": "telegram", "name": "#dev"}


def cli(argv, client):
    out, err = io.StringIO(), io.StringIO()
    ctx = nerva.Context({}, out=out, err=err, inp=io.StringIO())
    ctx.client = lambda *a, **k: client
    return nerva.main(argv, context=ctx), out.getvalue(), err.getvalue()


def test_the_cli_sends_to_a_name_and_lists_the_names():
    client = _Hub([{"name": "#dev", "channel": "telegram", "ready": True, "reason": ""}])
    code, out, err = cli(["send", "--channel", "#dev", "hello"], client)
    assert code == nerva.EXIT_OK, err
    assert client.posted[0][1]["channel"] == "#dev" and "sent to #dev" in out
    code, out, _ = cli(["send", "--list"], client)
    assert code == nerva.EXIT_OK and "--channel '#dev'" in out
    code, out, _ = cli(["send", "--list", "#dev"], client)
    assert code == nerva.EXIT_OK and "#dev" in out
    code, _, err = cli(["send", "--list", "#ops"], client)
    assert code == nerva.EXIT_FAILED and "#ops" in err


@pytest.mark.parametrize("name", ["#", "#a b", "##dev", "#dev;rm", "#" + "x" * 40])
def test_the_cli_refuses_a_malformed_name_before_contacting_the_hub(name):
    client = _Hub([])
    code, _, err = cli(["send", "--channel", name, "hello"], client)
    assert code == nerva.EXIT_USAGE and "--channel" in err and client.posted == []


# ── scheduled output ─────────────────────────────────────────────────────────

def runner(orch, tmp_path, quiet=False):
    return JobRunner(JobStore(tmp_path / "jobs.db"), orch=orch, scheduler=lambda: None, quiet=lambda: quiet)


async def test_a_job_delivers_to_a_named_channel(rig, tmp_path):
    orch, telegram, _ = rig({"channels.directory": DEV})
    jobs = runner(orch, tmp_path)
    job = jobs.create(name="standup", schedule_text="0 9 * * *",
                      action={"type": "remind", "message": "standup in five"}, options={"deliver": ["#dev"]})
    run = await jobs.fire(job.id)
    assert run.status == "ok" and "#dev" in run.summary
    text, kwargs = telegram.sent[-1]
    assert text == "standup in five"
    assert (kwargs["chat_id"], kwargs["message_thread_id"]) == (GROUP, 7)


async def test_a_job_to_an_undeclared_name_fails_and_says_so(rig, tmp_path):
    orch, telegram, _ = rig()
    jobs = runner(orch, tmp_path)
    job = jobs.create(name="standup", schedule_text="0 9 * * *",
                      action={"type": "remind", "message": "standup"}, options={"deliver": ["#dev"]})
    run = await jobs.fire(job.id)
    assert run.status != "ok" and "#dev" in run.summary and telegram.sent == []


def test_the_job_picker_lists_the_names_and_says_which_cannot_receive(rig, tmp_path, monkeypatch):
    orch, telegram, _clock = rig({"channels.directory": DEV})
    targets = runner(orch, tmp_path).text_delivery.targets
    names = {row["id"]: row for row in targets()}
    assert names["#dev"] == {"id": "#dev", "label": "#dev", "ready": True, "reason": None}
    assert names["telegram"]["ready"] is True

    monkeypatch.setattr(telegram, "delivery_state", lambda: (False, "The channel stopped."))
    names = {row["id"]: row for row in targets()}
    assert (names["#dev"]["ready"], names["#dev"]["reason"]) == (False, "The channel stopped.")
    # A settings store that cannot be read leaves the channels listed, as not ready.
    monkeypatch.setattr(orch, "get_setting", lambda *_: 1 / 0)
    assert [(row["id"], row["ready"]) for row in targets()] == [("telegram", False)]


async def test_a_name_moved_after_a_failure_stops_the_old_retry(rig, tmp_path):
    """A retry goes to the chat the output was prepared for, or nowhere."""
    from agents.core.channels.delivery_ledger import note_send_failure

    orch, telegram, _ = rig({"channels.directory": DEV})
    jobs = runner(orch, tmp_path)
    job = jobs.create(name="standup", schedule_text="0 9 * * *",
                      action={"type": "remind", "message": "standup"}, options={"deliver": ["#dev"]})

    async def refused(_text, **_kwargs):
        note_send_failure(status=429)
        return False

    telegram.send = refused
    await jobs.fire(job.id)
    row = jobs.store.deliveries.list()[0]
    assert row["status"] == "unsent" and jobs.text_delivery.public(row)["can_retry"] is True
    orch._runtime_settings["channels.directory"] = {"dev": {"channel": "telegram", "chat_id": -555}}
    assert jobs.text_delivery.public(row)["can_retry"] is False


@pytest.mark.parametrize("target", ["#", "#a b", "##dev", "dev!"])
def test_a_job_refuses_a_malformed_name(rig, tmp_path, target):
    orch, _, _ = rig()
    with pytest.raises(ValueError, match="deliver"):
        runner(orch, tmp_path).create(name="x", schedule_text="0 9 * * *",
                                      action={"type": "remind", "message": "m"}, options={"deliver": [target]})


async def test_the_daily_brief_goes_to_the_home_channel(rig, monkeypatch):
    from agents.core import scheduler_service
    from agents.core.scheduler_service import SchedulerService

    orch, telegram, _ = rig({"channels.directory": {"home": DEV["dev"]}})
    orch.autonomy_queue = object()
    monkeypatch.setattr(scheduler_service, "build_evening_retro", lambda _queue: "Three things got done.")
    service = SchedulerService.__new__(SchedulerService)
    service._orch = orch
    assert await service.run_daily_digest("evening") is None
    assert telegram.sent == [("Three things got done.", {"chat_id": GROUP, "message_thread_id": 7})]


# ── declaring a name from the chat ───────────────────────────────────────────

async def test_sethome_makes_this_chat_the_home_and_off_undoes_it(rig, monkeypatch):
    orch, telegram, _ = rig()
    reply = await say(orch, "/sethome", chat=GROUP, topic=7, chat_type="supergroup")
    assert "home" in reply.lower() and "everyone in this group" in reply.lower()
    assert settings_db.get_value("channels", "directory") == {"home": DEV["dev"]}
    assert orch.audit.events and "channels.directory" in orch.audit.events[-1].content_preview
    await post(orch, monkeypatch, channel="telegram")
    assert telegram.sent[-1][1] == {"chat_id": GROUP, "message_thread_id": 7}
    assert "owner chat" in (await say(orch, "/sethome off"))
    await post(orch, monkeypatch, channel="telegram")
    assert telegram.sent[-1][1] == {"chat_id": OWNER_CHAT}


async def test_channels_names_lists_and_forgets_a_chat(rig, monkeypatch):
    orch, telegram, _ = rig()
    assert "#dev" in await say(orch, "/channels name Dev", chat=GROUP, topic=7, chat_type="supergroup")
    assert (await post(orch, monkeypatch, channel="#dev")).status_code == 200
    assert telegram.sent[-1][1] == {"chat_id": GROUP, "message_thread_id": 7}
    assert "#dev" in await say(orch, "/channels")
    in_group = await say(orch, "/channels", chat=GROUP, chat_type="supergroup")
    assert "#dev" in in_group and str(GROUP) not in in_group, "a group is not shown the owner's chat ids"
    assert "#dev" in await say(orch, "/channels forget #dev")
    assert settings_db.get_value("channels", "directory") == {}
    assert (await post(orch, monkeypatch, channel="#dev")).status_code == 422


async def test_a_guest_can_neither_set_the_home_nor_name_a_channel(rig):
    orch, _, _ = rig()
    for text in ("/sethome", "/channels name dev", "/channels forget home", "/channels"):
        reply = await say(orch, text, chat=GROUP, sender=777, chat_type="supergroup")
        assert "owner" in reply.lower() or "not" in reply.lower()
    assert settings_db.get_value("channels", "directory", {}) == {}
    assert orch.audit.events == [] or all(
        "channels.directory" not in event.content_preview for event in orch.audit.events)


@pytest.mark.parametrize("name", ["telegram", "voice", "web", "home", "bad name", "#", "é", "x" * 32])
async def test_a_reserved_or_malformed_name_is_refused(rig, name):
    orch, _, _ = rig()
    reply = await say(orch, f"/channels name {name}")
    assert "nothing changed" in reply.lower()
    assert settings_db.get_value("channels", "directory", {}) == {}


async def test_a_name_in_use_is_not_moved_silently(rig):
    orch, _, _ = rig({"channels.directory": DEV})
    reply = await say(orch, "/channels name dev")
    assert "already" in reply and "nothing changed" in reply.lower()
    assert settings_db.get_value("channels", "directory") == DEV


async def test_a_managed_directory_is_not_changed_from_chat(rig, monkeypatch):
    from agents.core.managed_scope import ManagedRefused

    orch, _, _ = rig()

    def refuse(*_args, **_kwargs):
        raise ManagedRefused("channels.directory is set by your administrator")

    monkeypatch.setattr(settings_db, "put_category", refuse)
    reply = await say(orch, "/sethome")
    assert "administrator" in reply and "nothing changed" in reply.lower()
    assert "NOT SAVED" in orch.audit.events[-1].content_preview


async def test_a_failed_save_is_reported_and_the_old_home_stays(rig, monkeypatch):
    orch, _, _ = rig({"channels.directory": HOME})
    monkeypatch.setattr(settings_db, "put_category", lambda *_a, **_k: (_ for _ in ()).throw(OSError("disk")))
    reply = await say(orch, "/sethome")
    assert "nothing changed" in reply.lower()
    assert orch.get_setting("channels.directory") == HOME


async def test_the_command_needs_a_telegram_chat(rig):
    from agents.core.commands import Principal

    orch, _, _ = rig()
    outcome = await orch.commands.dispatch("/sethome", orch=orch, principal=Principal(channel="web", admin=True))
    assert "Telegram" in outcome.reply
    assert settings_db.get_value("channels", "directory", {}) == {}


# ── the setting ──────────────────────────────────────────────────────────────

@pytest.mark.parametrize("value", [
    [], "x", {"Dev": DEV["dev"]}, {"telegram": DEV["dev"]}, {"dev": {}}, {"dev": {"channel": "slack", "chat_id": 1}},
    {"dev": {"channel": "telegram", "chat_id": 0}}, {"dev": {"channel": "telegram", "chat_id": True}},
    {"dev": {"channel": "telegram", "chat_id": "123"}}, {"dev": {"channel": "telegram", "chat_id": 10 ** 20}},
    {"dev": {"channel": "telegram", "chat_id": 1, "thread_id": -1}},
    {"dev": {"channel": "telegram", "chat_id": 1, "extra": 2}},
    {f"n{i}": {"channel": "telegram", "chat_id": 1} for i in range(65)},
])
def test_the_settings_write_refuses_a_malformed_directory(value):
    assert settings_db.validate_category("channels", {"directory": value})


def test_the_settings_write_accepts_a_directory_and_the_empty_default():
    for value in ({}, DEV, {**DEV, **HOME}):
        assert settings_db.validate_category("channels", {"directory": value}) == []


async def test_two_names_declared_at_once_are_both_kept(rig):
    import asyncio

    orch, _, _ = rig()
    await asyncio.gather(say(orch, "/channels name one", chat=GROUP, topic=1, chat_type="supergroup"),
                         say(orch, "/channels name two", chat=GROUP, topic=2, chat_type="supergroup"))
    assert set(settings_db.get_value("channels", "directory")) == {"one", "two"}
