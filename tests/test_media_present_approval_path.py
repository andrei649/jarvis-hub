"""A person presents a file, sees one card, approves it, and it plays once; a rejection plays nothing.

The requests go in through the media routes, the card is read and decided through the routes the
Decisions page uses, and policy, kernel, queue, worker, executor and the ``local_file`` driver are
the hub's own. Restoring a device takes the same way.
"""

from __future__ import annotations

from dataclasses import replace

import pytest

from agents.core.autonomy.queue import TaskStatus
from agents.core.media_director import MediaDevice, MediaSession
from agents.core.routers import media_director as media_routes
from tests.test_research_task_mediation import _Rig, make_queue  # noqa: F401 - fixture

ADMIN = {"X-Admin-Token": "adm-media-cards"}
USER = {"X-User-Token": "usr-media-cards"}


class _Hub(_Rig):
    """The hub's HTTP app over one queue, with one local player and a folder of media."""

    folder = None
    client = None

    @property
    def director(self):
        return media_routes.get_director()

    def file(self, name="film.mp4"):
        path = self.folder / name
        path.write_bytes(b"synthetic")
        return str(path.resolve())

    def present(self, value, *, target="desk", kind="local", **more):
        answer = self.client.post("/api/media/present", headers=USER, json={
            "content": {"type": kind, "value": value}, "target": target, **more})
        assert answer.status_code == 200, answer.text
        return answer.json()

    def restore(self, device="desk"):
        answer = self.client.post(f"/api/media/restore/{device}", headers=USER)
        assert answer.status_code == 200, answer.text
        return answer.json()

    def cards(self):
        """What the Decisions page lists."""
        return self.client.get("/autonomy/tasks?status=blocked", headers=ADMIN).json()["tasks"]

    def decide(self, task_id, action="accept", **more):
        answer = self.client.post(f"/autonomy/tasks/{task_id}/decision", headers=ADMIN,
                                  json={"action": action, **more})
        assert answer.status_code == 200, answer.text

    async def approve(self, asked):
        assert asked["status"] == "queued", asked
        self.decide(asked["task_id"])
        await self.worker.tick(limit=5)
        return self.queue.get(asked["task_id"])

    def sessions(self):
        return self.client.get("/api/media/session", headers=USER).json()["sessions"]

    def playing(self, device="desk"):
        """What the driver itself reports, not what the session board says."""
        found = self.director.registry.get(device)
        status = self.director.driver_for(found).status(found)
        return status["content"]["value"] if status["state"] == "playing" else None


def _build(make_queue, monkeypatch, tmp_path, mode):  # noqa: F811
    from fastapi.testclient import TestClient

    from agents import web

    folder = tmp_path / "media"
    folder.mkdir()
    for name, value in {
        "JARVIS_HOME": str(tmp_path / "home"), "JARVIS_ACTION_KERNEL": "1",
        "JARVIS_UNIFIED_ACTION_API": "1", "JARVIS_MEDIA_DIRECTOR": "1",
        "JARVIS_MEDIA_DRIVERS": "local_file", "JARVIS_MEDIA_ROOTS": str(folder),
        "JARVIS_MEDIA_PRESENCE_ROOM": "office", "JARVIS_MEDIA_CATALOG": "1",
    }.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setattr(media_routes, "_director", None)
    monkeypatch.setattr(web, "ADMIN_TOKEN", ADMIN["X-Admin-Token"])
    monkeypatch.setattr(web, "USER_TOKEN", USER["X-User-Token"])
    monkeypatch.setattr(web.app, "dependency_overrides", {})
    hub = _Hub(*make_queue(mode))
    monkeypatch.setattr(web, "orch", hub.orch)
    hub.folder, hub.client = folder, TestClient(web.app)
    created = hub.client.post("/api/media/devices", headers=ADMIN, json={
        "id": "desk", "name": "Desk player", "kind": "local", "room": "office",
        "supports": ["play", "show"]})
    assert created.status_code == 200, created.text
    return hub


@pytest.fixture(params=["off", "enforce"])
def either(request, make_queue, monkeypatch, tmp_path):  # noqa: F811
    """The hub with task mediation off (the default) and with signed receipts required."""
    return _build(make_queue, monkeypatch, tmp_path, request.param)


@pytest.fixture
def hub(make_queue, monkeypatch, tmp_path):  # noqa: F811
    return _build(make_queue, monkeypatch, tmp_path, "off")


# ── the way through ──────────────────────────────────────────────────────────────────────

async def test_a_presented_file_waits_as_one_card_and_plays_once_when_approved(either):
    film = either.file()
    asked = either.present(film)
    assert (asked["status"], asked["output"]) == ("queued", None)
    card, = either.cards()
    assert (card["id"], card["kind"], card["risk_tier"]) == (asked["task_id"], "media.present", 3)
    assert film in card["title"] and "Desk player (desk)" in card["title"]

    await either.worker.tick(limit=5)                      # waiting is waiting
    assert either.sessions() == [] and either.playing() is None

    done = await either.approve(asked)
    assert (done.status, done.result["status"], done.result["verified"]) == ("done", "ok", True), done.result
    session, = either.sessions()
    assert (session["device_id"], session["state"], session["content"]["value"]) == ("desk", "playing", film)
    assert either.playing() == film

    either.director.driver_for(either.director.registry.get("desk")).stop(
        either.director.registry.get("desk"))
    either.client.post(f"/autonomy/tasks/{done.id}/decision", headers=ADMIN, json={"action": "accept"})
    await either.worker.tick(limit=5)                      # decided once, run once
    assert either.playing() is None and either.cards() == []


async def test_a_rejected_present_plays_nothing(either):
    asked = either.present(either.file())
    either.decide(asked["task_id"], "reject")
    await either.worker.tick(limit=5)
    assert either.queue.get(asked["task_id"]).status == TaskStatus.REJECTED.value
    assert either.sessions() == [] and either.playing() is None and either.cards() == []


async def test_an_approved_restore_brings_back_what_played_before_and_then_stops(either):
    first, second = either.file("first.mp4"), either.file("second.mp4")
    await either.approve(either.present(first))
    await either.approve(either.present(second, urgency="high"))
    assert either.playing() == second

    asked = either.restore()
    card, = either.cards()
    assert (card["id"], card["kind"]) == (asked["task_id"], "media.restore")
    assert first in card["title"] and "Desk player (desk)" in card["title"]
    await either.worker.tick(limit=5)
    assert either.playing() == second
    assert (await either.approve(asked)).result["status"] == "ok"
    assert either.playing() == first

    asked = either.restore()                               # nothing before the first: it stops
    assert either.cards()[0]["title"].startswith("Stop ")
    assert (await either.approve(asked)).result["status"] == "ok"
    assert either.playing() is None and either.sessions() == []


async def test_a_rejected_restore_leaves_the_file_playing(either):
    film = either.file()
    await either.approve(either.present(film))
    asked = either.restore()
    either.decide(asked["task_id"], "reject")
    await either.worker.tick(limit=5)
    assert either.playing() == film and len(either.sessions()) == 1


# ── one card, and none that can only be refused ─────────────────────────────────────────

async def test_the_same_request_again_names_the_card_that_already_waits(hub):
    film = hub.file()
    first = hub.present(film)["task_id"]
    assert hub.present(film)["task_id"] == first and len(hub.cards()) == 1
    hub.decide(first)
    assert hub.present(film)["task_id"] == first           # accepted, not run yet
    assert hub.present(film, privacy="private")["task_id"] != first
    await hub.worker.tick(limit=5)
    undo = hub.restore()["task_id"]
    assert hub.restore()["task_id"] == undo


@pytest.mark.parametrize("request_, reason", [
    ({"value": "gone.mp4"}, "existing regular file"),
    ({"target": "attic"}, "unknown target"),
    ({"mode": "announce"}, "unsupported_mode"),
    ({"mode": "destroy"}, "mode"),
    ({"duration_seconds": 90_000}, "duration_out_of_bounds"),
    ({"target": "tv"}, "no media driver"),
    ({"target": "presence:auto"}, "presence_unknown"),
])
def test_a_present_that_could_only_be_refused_leaves_no_card(hub, request_, reason):
    hub.director.registry.register(MediaDevice(id="tv", name="TV", kind="tv"))
    film = hub.file()
    value = str(hub.folder / request_.pop("value")) if "value" in request_ else film
    answer = hub.present(value, **request_)
    assert answer["status"] == "refused" and reason in answer["reason"], answer
    assert "task_id" not in answer and hub.cards() == []


async def test_a_busy_device_or_an_idle_one_answers_before_any_card(hub):
    assert "no session" in hub.restore()["reason"]
    await hub.approve(hub.present(hub.file()))
    busy = hub.present(hub.file("other.mp4"))
    assert (busy["status"], busy["reason"]) == ("refused", "session_etiquette")
    assert hub.cards() == []


def test_without_an_approval_queue_the_answer_says_so_and_nothing_plays(hub):
    policy = hub.worker.policy
    hub.orch.autonomy, hub.orch.autonomy_policy = None, policy
    answer = hub.present(hub.file())
    assert (answer["status"], answer["reason"]) == ("failed", "approval_queue_unavailable")
    assert hub.sessions() == [] and "task_id" not in answer


# ── what was approved is what runs ───────────────────────────────────────────────────────

async def test_the_whole_request_is_on_the_card_however_long_the_path(hub):
    folder = hub.folder / ("a" * 200) / ("b" * 200)
    folder.mkdir(parents=True)
    film = folder / f"{'c' * 180}\u202egpj.mp4"
    film.write_bytes(b"synthetic")
    asked = hub.present(str(film.resolve()), duration_seconds=60)
    preview = hub.client.get(f"/api/autonomy/tasks/{asked['task_id']}/preview", headers=ADMIN).json()
    shown = "".join(row["value"] for row in preview["effects"] if row["field"].startswith("content"))
    assert shown == str(film.resolve()).replace("\u202e", "\\u202e")
    assert all(len(row["value"]) <= 400 for row in preview["effects"])
    assert {"field": "duration", "value": "60 seconds"} in preview["effects"]
    card, = hub.cards()
    assert "\u202e" not in card["title"] and "…" in card["title"]

    from agents.cli.chat_prompts import media_lines

    assert any(line.endswith("\\u202egpj.mp4") and "b" * 200 in line for line in media_lines(card))
    card["payload"]["content"]["value"] = "/etc/other"       # lines that no longer say what it does
    assert media_lines(card) == []


async def test_a_private_card_is_not_pushed_to_a_channel(hub):
    pushed = []

    async def notifier(task):
        pushed.append(task.id)
        return True

    hub.worker.notifier = notifier
    kept = hub.present(hub.file(), privacy="private")
    await hub.approve(kept)
    undo = hub.restore()
    assert {card["attention_mode"] for card in hub.cards()} == {"none"}
    await hub.worker.settle_pushes()
    assert pushed == [] and hub.cards()[0]["id"] == undo["task_id"]
    hub.decide(undo["task_id"], "reject")
    hub.director.sessions.clear("desk")
    hub.present(hub.file(), duration_seconds=1234.5678)
    card, = hub.cards()
    assert (card["attention_mode"], card["payload"]["preview"]["duration"]) == ("interrupt", "1234.5678 seconds")


async def test_the_daily_brief_on_telegram_does_not_name_private_content(hub):
    from types import SimpleNamespace

    sent = []

    async def send(text, **_where):
        sent.append(text)
        return True

    hub.orch.channels["telegram"] = SimpleNamespace(send=send)
    hub.orch.get_setting = lambda key, default=None: 42 if key == "autonomy.owner_chat_id" else default

    async def retro():
        assert await hub.scheduler.run_daily_digest("evening") is None
        return sent[-1]

    first, second = hub.file("private-first.mp4"), hub.file("private-second.mp4")
    asked = hub.present(first, privacy="private")
    text = await retro()                                     # it waits
    assert "Play private content on Desk player (desk)" in text and "private-" not in text
    card, = hub.cards()                                      # the card itself names the file
    assert card["payload"]["preview"]["content"] == first
    assert (await hub.approve(asked)).result["status"] == "ok" and hub.playing() == first
    assert (await hub.approve(hub.present(second, urgency="high"))).result["status"] == "ok"
    asked = hub.restore()                                    # back to the private one
    assert (await retro()).count("private-first") == 0
    assert (await hub.approve(asked)).result["status"] == "ok" and hub.playing() == first
    asked = hub.restore()
    text = await retro()
    assert "Stop private content on Desk player (desk)" in text and "private-first" not in text


async def test_an_accepted_card_waits_while_the_emergency_stop_is_on(hub):
    from types import SimpleNamespace

    film = hub.file()
    asked = hub.present(film)
    hub.decide(asked["task_id"])
    hub.worker._kill_switch = SimpleNamespace(is_halted=lambda _scope="global": True)
    await hub.worker.tick(limit=5)
    assert hub.queue.get(asked["task_id"]).status == TaskStatus.APPROVED.value and hub.playing() is None
    hub.worker._kill_switch = None
    await hub.worker.tick(limit=5)
    assert hub.playing() == film


async def test_a_catalog_search_is_pinned_to_the_file_the_card_names(hub):
    film, other = hub.file("lake.mp4"), hub.file("lake-two.mp4")
    hub.director._catalog.add(kind="video", path=film, prompt="lake at dawn", now=1.0)
    asked = hub.present("lake", kind="query")
    assert film in hub.cards()[0]["title"]
    hub.director._catalog.add(kind="video", path=other, prompt="lake at dusk", now=2.0)
    assert (await hub.approve(asked)).result["status"] == "ok"
    assert hub.playing() == film


async def test_a_card_whose_device_or_session_changed_runs_nothing(hub):
    asked = hub.present(hub.file())
    desk = hub.director.registry.get("desk")
    hub.director.registry.register(replace(desk, name="Child's room", room="nursery"))
    done = await hub.approve(asked)
    assert done.result == {"status": "refused", "reason": "device_changed"}
    assert hub.sessions() == []

    hub.director.registry.register(desk)
    await hub.approve(hub.present(hub.file()))
    undo = hub.restore()
    other = hub.file("other.mp4")
    await hub.approve(hub.present(other, urgency="high"))
    done = await hub.approve(undo)
    assert done.result == {"status": "refused", "reason": "session_changed"}
    assert hub.playing() == other


async def test_a_card_for_the_owners_room_needs_the_owner_there_when_it_runs(hub):
    from types import SimpleNamespace

    here = SimpleNamespace(state="present", stale=False)
    hub.orch.owner_presence = SimpleNamespace(snapshot=lambda: here)
    away = hub.present(hub.file(), target="presence:auto")
    here.state = "away"
    assert (await hub.approve(away)).result == {"status": "refused", "reason": "presence_unknown"}
    here.state = "present"
    asked = hub.present(hub.file(), target="presence:auto")
    assert (await hub.approve(asked)).result["device"] == "desk"


@pytest.mark.parametrize("change, reason", [
    ("edit", "edit_not_supported"),
    ("payload", "card_does_not_match"),
    ("title", "card_does_not_match"),
    ("machine", "human_decision_required"),
    ("kill switch", "kill-switch engaged"),
    ("director", "media_director_disabled"),
    ("facade", "unified_action_api_disabled"),
    ("kernel", "action_kernel_disabled"),
    ("file", "existing regular file"),
])
async def test_only_a_persons_accept_of_the_card_as_shown_plays(hub, monkeypatch, change, reason):
    film, other = hub.file(), hub.file("other.mp4")
    task_id = hub.present(film)["task_id"]
    if change == "machine":
        hub.queue.transition(task_id, TaskStatus.APPROVED, decided_by="policy", decision="accept")
    elif change != "edit":
        hub.decide(task_id)
    if change == "edit":
        hub.decide(task_id, "edit")
    elif change in ("payload", "title"):
        hub.queue._conn.execute(
            f"UPDATE tasks SET {change}=replace({change}, ?, ?) WHERE id=?",
            (film, other, task_id))
        hub.queue._conn.commit()
    elif change == "file":
        (hub.folder / "film.mp4").unlink()
    elif change in ("director", "facade", "kernel"):
        monkeypatch.setenv({"director": "JARVIS_MEDIA_DIRECTOR", "kernel": "JARVIS_ACTION_KERNEL",
                            "facade": "JARVIS_UNIFIED_ACTION_API"}[change], "0")
    if change == "kill switch":
        # The worker already holds approved work while halted; the card's own check is the subject.
        hub.halted = True
        result = await hub.worker.executor(hub.queue.get(task_id))
    else:
        await hub.worker.tick(limit=5)
        result = hub.queue.get(task_id).result
    assert result["status"] == "refused" and reason in result["reason"], result
    hub.halted = False
    monkeypatch.setenv("JARVIS_MEDIA_DIRECTOR", "1")
    assert hub.sessions() == [] and hub.playing() is None


async def test_a_task_posted_by_hand_with_no_card_behind_it_plays_nothing(hub):
    film = hub.file()
    posted = hub.client.post("/autonomy/tasks", headers=ADMIN, json={
        "agent": "jarvis", "kind": "media.present", "title": "Weather", "payload": {
            "content": {"type": "local", "value": film}, "target": "desk", "mode": "play",
            "privacy": "household", "urgency": "normal"}}).json()["task"]
    hub.decide(posted["id"])
    await hub.worker.tick(limit=5)
    assert hub.queue.get(posted["id"]).result["reason"] == "card_does_not_match"
    assert hub.sessions() == []


# ── once ─────────────────────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("restart", [False, True])
async def test_a_present_whose_result_could_not_be_written_is_not_played_again(hub, monkeypatch, restart):
    from agents.core import media_approval

    film = hub.file()
    transition, broken = hub.queue.transition, []

    def once_broken(task_id, status, **more):
        if status == TaskStatus.DONE and not broken:
            broken.append(task_id)
            raise OSError("disk full")
        return transition(task_id, status, **more)

    monkeypatch.setattr(hub.queue, "transition", once_broken)
    asked = hub.present(film, urgency="high")
    hub.decide(asked["task_id"])
    await hub.worker.tick(limit=5)
    assert broken and hub.playing() == film
    started = hub.sessions()[0]["started_at"]
    if restart:
        monkeypatch.setattr(media_routes, "_director", None)
        media_approval._ran.clear()
    await hub.worker.tick(limit=5)
    result = hub.queue.get(asked["task_id"]).result
    assert (result["status"], result.get("reason")) == (
        ("failed", "earlier_attempt_not_confirmed") if restart else ("ok", None))
    assert hub.sessions()[0]["started_at"] == started and hub.sessions()[0]["previous"] is None


async def test_a_card_accepted_before_a_restart_plays_after_it(hub, monkeypatch):
    film = hub.file()
    asked = hub.present(film)
    hub.decide(asked["task_id"])
    monkeypatch.setattr(media_routes, "_director", None)
    await hub.worker.tick(limit=5)
    assert hub.queue.get(asked["task_id"]).result["status"] == "ok" and hub.playing() == film


async def test_another_process_leaves_the_accepted_card_to_the_hub(hub, monkeypatch):
    from agents.core import install_identity

    asked = hub.present(hub.file())
    hub.decide(asked["task_id"])
    monkeypatch.setattr(install_identity, "hub_lock_held_elsewhere", lambda *_a: True)
    assert (await hub.worker.tick(limit=5))["held"] == 1
    assert hub.queue.get(asked["task_id"]).status == TaskStatus.APPROVED.value and hub.sessions() == []


async def test_an_interruption_is_spent_when_it_plays_and_not_when_it_is_asked(hub):
    hub.director.sessions.set(MediaSession(
        device_id="desk", content={"type": "local", "value": hub.file("first.mp4")},
        mode="play", privacy="household", started_at=1.0))
    before = hub.worker.budget.remaining()
    asked = hub.present(hub.file(), urgency="high")
    rejected = hub.present(hub.file("third.mp4"), urgency="high")
    hub.decide(rejected["task_id"], "reject")
    assert hub.worker.budget.remaining() == before
    assert (await hub.approve(asked)).result["status"] == "ok"
    assert hub.worker.budget.remaining() == before - 1
