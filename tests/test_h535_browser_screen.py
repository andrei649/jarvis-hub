"""H535 — a browser page on a TV or a tablet plays and shows what the owner approved, says so itself, and
goes back to what it did before.

The hub's routes, the approval queue, the kernel, the director and the driver are the real ones. The page
is a client that speaks the page's protocol over HTTP from a thread of its own, with a player that a test
can break; ``frontend/e2e/media-screen.spec.ts`` does the same with the real page in a real browser.
"""

from __future__ import annotations

import asyncio
import json
import re
import threading
import time
from pathlib import Path

import pytest

from agents.core import media_screens
from agents.core.routers import media_director as media_routes
from tests.test_media_present_approval_path import ADMIN, USER, _build
from tests.test_research_task_mediation import make_queue  # noqa: F401 - fixture


class Page:
    """The page of one screen. *player* says what its player does with a command: ``plays``, ``silent``
    (it never says anything), ``other`` (it plays another file), or the error it meets."""

    def __init__(self, client, key, *, player="plays", ident="page-one-0001"):
        self.client, self.key, self.player, self.ident = client, key, player, ident
        self.command, self.state, self.position, self.refused, self.got = None, "idle", 0.0, None, []
        self._end = threading.Event()
        self.thread = threading.Thread(target=self._run, daemon=True)
        self.thread.start()

    def _headers(self):
        return {"X-Nerva-Screen": self.key}

    def next(self, have):
        return self.client.get(f"/api/media/screen/next?page={self.ident}&have={have}", headers=self._headers())

    def say(self, state, command=None, **more):
        command = command or self.command
        body = {"page": self.ident, "seq": command["seq"] if command else 0, "state": state,
                "src": command["src"] if command else "", "position": self.position,
                "limit": command["limit"] if command else None, **more}
        return self.client.post("/api/media/screen/status", headers=self._headers(), json=body)

    def _run(self):
        while not self._end.is_set():
            answer = self.next(self.command["seq"] if self.command else 0)
            if answer.status_code != 200:
                self.refused = answer.json()["error"]
                return
            command = answer.json()["command"]
            if command is not None:
                self._follow(command)

    def _follow(self, command):
        if not command["seq"]:
            self.command, self.state = None, "idle"
            self.say("idle")
        elif self.player == "silent":
            self._end.wait(0.05)
        elif self.player in ("cannot_play", "sound_not_allowed"):
            self.say("error", command, error=self.player)
        else:
            if command["src"].startswith("api/"):
                self.got.append(self.client.get("/" + command["src"], headers={"Range": "bytes=0-3"}))
            self.command, self.position = command, command["position"]
            self.state = "paused" if command["paused"] else "playing"
            self.say(self.state, **({"src": "https://elsewhere.example/x.mp4"} if self.player == "other" else {}))

    def ends(self):
        self.state = "finished"
        self.say("finished")

    def close(self):
        self._end.set()
        self.thread.join(5)


@pytest.fixture
def hub(make_queue, monkeypatch, tmp_path):  # noqa: F811
    built = _build(make_queue, monkeypatch, tmp_path, "off")
    monkeypatch.setenv("JARVIS_MEDIA_DRIVERS", "local_file,browser_tab")
    monkeypatch.setenv("JARVIS_MEDIA_URL_ALLOWLIST", "films.example")
    monkeypatch.setattr(media_routes, "_director", None)
    monkeypatch.setattr(media_screens, "_hub", None)
    monkeypatch.setattr(media_screens, "POLL_SECONDS", 0.2)
    monkeypatch.setattr(media_screens.ScreenHub.ask, "__kwdefaults__", {"wait": 0.2})
    media_screens.hub().answer_seconds = 1.5
    pages = []

    def screen(name="Kitchen tablet", room="kitchen", **how):
        code = built.client.post("/api/media/screens", headers=ADMIN, json={"name": name, "room": room}).json()
        paired = built.client.post("/api/media/screen/pair", json={"code": code["code"]}).json()
        page = Page(built.client, paired["key"], **how)
        page.id = code["id"]
        pages.append(page)
        until(lambda: row(built, page.id)["connected"])
        return page

    built.screen, built.pages = screen, pages
    yield built
    for page in pages:
        page.close()


def until(done, seconds=5.0):
    end = time.monotonic() + seconds
    while not (found := done()):
        assert time.monotonic() < end, "it did not happen in time"
        time.sleep(0.005)
    return found


def row(hub, device_id):
    listed = hub.client.get("/api/media/screens", headers=USER).json()["screens"]
    return next(one for one in listed if one["id"] == device_id)


async def shown(hub, name, page, **more):
    """Ask for a file on the page's screen, approve the card, and answer what became of it."""
    return (await hub.approve(hub.present(hub.file(name), target=page.id, **more))).result


# ── it plays, and the page's own word is the proof ───────────────────────────


async def test_an_approved_file_plays_on_the_screen_and_the_page_itself_confirms_it(hub):
    page = hub.screen()
    result = await shown(hub, "film.mp4", page, duration_seconds=30)
    assert result["status"] == "ok" and result["verified"] is True
    [clip] = page.got
    assert (clip.status_code, clip.content, clip.headers["content-type"]) == (206, b"synt", "video/mp4")
    assert page.command["limit"] == 30 and page.state == "playing"
    [session] = hub.sessions()
    assert session["live"]["state"] == "playing"
    assert "film.mp4" not in json.dumps(page.command), "the room does not read the name of the file"


@pytest.mark.parametrize("player, reason", [
    ("silent", "screen_not_answering"), ("cannot_play", "screen_cannot_play_it"),
    ("sound_not_allowed", "screen_sound_not_started")])
async def test_nothing_is_said_to_play_when_the_page_does_not_say_so(hub, player, reason):
    page = hub.screen(player=player)
    assert await shown(hub, "song.mp3", page) == {"status": "failed", "reason": reason}
    assert hub.sessions() == []


async def test_a_page_that_plays_something_else_is_not_verified(hub):
    page = hub.screen(player="other")
    result = await shown(hub, "film.mp4", page)
    assert result["status"] == "ok" and result["verified"] is False


# ── back to what it was ──────────────────────────────────────────────────────


async def test_restore_brings_the_film_back_where_it_was_cut_and_says_that_it_is_there(hub):
    page = hub.screen()
    await shown(hub, "film.mp4", page)
    film = page.command["src"]
    page.position = 61.5
    page.say("playing")
    spoken = await shown(hub, "notice.wav", page, mode="announce", urgency="high")
    assert spoken["verified"] is True and page.command["src"] != film
    page.ends()
    result = (await hub.approve(hub.restore(page.id))).result
    assert (result["status"], result["restored"], result["verified"]) == ("ok", "previous_session", True)
    assert page.command["position"] == 61.5 and page.command["kind"] == "video"
    # Nothing was there before the film: the next restore empties the screen, and the page says so.
    result = (await hub.approve(hub.restore(page.id))).result
    assert (result["restored"], result["verified"]) == ("idle", True)
    assert page.command is None and hub.sessions() == []


async def test_a_restore_from_the_beginning_is_not_called_back_in_its_place(hub):
    page = hub.screen()
    await shown(hub, "film.mp4", page)
    page.position = 61.5
    page.say("playing")
    await shown(hub, "notice.wav", page, mode="announce", urgency="high")
    follow = page._follow
    page._follow = lambda command: follow({**command, "position": 0.0})
    result = (await hub.approve(hub.restore(page.id))).result
    assert result["restored"] == "previous_session" and result["verified"] is False


async def test_what_cannot_be_shown_leaves_the_screen_as_it_was(hub):
    page = hub.screen()
    await shown(hub, "film.mp4", page)
    kept = page.command
    page.player = "cannot_play"
    failed = await shown(hub, "broken.mp4", page, urgency="high")
    assert failed == {"status": "failed", "reason": "screen_cannot_play_it"}
    page.say("playing")
    assert page.command is kept and hub.sessions()[0]["live"]["state"] == "playing"
    assert hub.sessions()[0]["content"]["value"].endswith("film.mp4")
    assert hub.client.get("/" + kept["src"]).status_code == 200, "its file still loads"


async def test_a_finished_film_leaves_the_screen_at_once(hub):
    page = hub.screen()
    await shown(hub, "film.mp4", page)
    seq = page.command["seq"]
    page.close()
    screens = media_screens.hub()
    asking = asyncio.create_task(screens.ask(page.id, page.ident, seq, wait=5.0))
    await asyncio.sleep(0.02)
    page.ends()
    began = time.monotonic()
    assert await asking == {"seq": 0} and time.monotonic() - began < 1.0
    assert hub.client.get("/" + page.command["src"]).status_code == 404, "its ticket ends with it"


# ── etiquette ────────────────────────────────────────────────────────────────


async def test_a_film_is_not_cut_into_and_is_out_of_the_way_once_it_has_ended(hub):
    page = hub.screen()
    await shown(hub, "film.mp4", page)
    refused = hub.present(hub.file("other.mp4"), target=page.id)
    assert (refused["status"], refused["reason"]) == ("refused", "session_etiquette")
    before = hub.worker.budget.remaining()
    page.ends()
    assert (await shown(hub, "other.mp4", page))["verified"] is True
    assert hub.worker.budget.remaining() == before, "nothing was interrupted"
    # What had ended is not what a restore brings back.
    result = (await hub.approve(hub.restore(page.id))).result
    assert result["restored"] == "idle"


@pytest.mark.parametrize("name", ["page.html", "drawing.svg", "film.mkv", "notes.txt", "archive.zip", "noending"])
async def test_what_no_browser_plays_is_refused_before_anybody_is_asked(hub, name):
    page = hub.screen()
    answer = hub.present(hub.file(name), target=page.id)
    assert (answer["status"], answer["reason"]) == ("refused", "unsupported_media_type")
    assert hub.cards() == []


async def test_a_screen_that_went_away_is_said_to_be_away(hub, monkeypatch):
    page = hub.screen()
    await shown(hub, "film.mp4", page)
    page.close()
    monkeypatch.setattr(media_screens, "AWAY_SECONDS", 0.0)
    assert row(hub, page.id) == {**row(hub, page.id), "paired": True, "connected": False, "state": "unreachable"}
    assert hub.sessions()[0]["live"] == {"state": "unreachable", "reason": "screen_not_connected"}
    answer = hub.present(hub.file("other.mp4"), target=page.id, urgency="high")
    assert (answer["status"], answer["reason"]) == ("refused", "screen_not_connected")


# ── a restart, a reload, a second page ───────────────────────────────────────


async def test_a_restart_of_the_hub_keeps_the_key_what_plays_and_the_way_back(hub, monkeypatch):
    page = hub.screen()
    await shown(hub, "film.mp4", page)
    page.position = 12.0
    page.say("playing")
    monkeypatch.setattr(media_routes, "_director", None)
    monkeypatch.setattr(media_screens, "_hub", None)
    media_screens.hub().answer_seconds = 1.5
    until(lambda: row(hub, page.id)["connected"])
    page.say("playing")
    assert page.command["kind"] == "video" and hub.sessions()[0]["live"]["position_seconds"] == 12.0
    assert (await shown(hub, "notice.wav", page, mode="announce", urgency="high"))["verified"] is True
    assert (await hub.approve(hub.restore(page.id))).result["verified"] is True
    assert page.command["position"] == 12.0


async def test_a_reloaded_page_goes_on_where_it_was_and_the_one_before_it_ends(hub):
    page = hub.screen()
    await shown(hub, "film.mp4", page)
    page.position = 33.0
    page.say("playing")
    second = Page(hub.client, page.key, ident="page-two-0002")
    hub.pages.append(second)
    until(lambda: second.command)
    assert second.command["position"] == 33.0
    until(lambda: page.refused)
    assert page.refused == "screen_taken_over" and page.say("playing").status_code == 409


# ── who may do what ──────────────────────────────────────────────────────────


def test_a_code_works_once_and_a_wrong_or_late_one_never(hub, monkeypatch):
    asked = hub.client.post("/api/media/screens", headers=ADMIN, json={"name": "TV"}).json()
    pair = lambda code: hub.client.post("/api/media/screen/pair", json={"code": code})  # noqa: E731
    assert pair("AAAA-AAAA").status_code == 403
    typed = asked["code"].lower().replace("-", " ")
    assert pair(typed).status_code == 200 and pair(typed).status_code == 403
    again = hub.client.post("/api/media/screens", headers=ADMIN, json={"id": asked["id"]}).json()
    now = time.monotonic() + media_screens.CODE_SECONDS + 1
    monkeypatch.setattr(media_screens.hub(), "_now", lambda: now)
    assert pair(again["code"]).status_code == 403


def test_guessing_ends_the_codes_that_wait(hub):
    asked = hub.client.post("/api/media/screens", headers=ADMIN, json={"name": "TV"}).json()
    for _ in range(media_screens.MAX_WRONG_CODES):
        assert media_screens.hub().pair("ZZZZ-ZZZZ") is None
    assert hub.client.post("/api/media/screen/pair", json={"code": asked["code"]}).status_code == 403


async def test_a_screens_key_opens_its_own_commands_and_nothing_else(hub):
    page, other = hub.screen(), hub.screen("Attic TV", "attic")
    await shown(hub, "private.mp4", page, privacy="private")
    assert other.command is None
    key = {"X-Nerva-Screen": page.key}
    for path in ("/api/media/session", "/api/media/screens", "/api/media/devices", "/autonomy/tasks"):
        assert hub.client.get(path, headers=key).status_code == 401, path
    wrong = hub.client.get("/api/media/screen/next?page=page-one-0001", headers={"X-Nerva-Screen": "x" * 43})
    assert wrong.status_code == 401 and hub.client.get("/api/media/screen/clip/" + "x" * 32).status_code == 404
    stored = (Path(media_screens.hub().path)).read_text(encoding="utf-8")
    assert page.key not in stored and "private.mp4" not in json.dumps(row(hub, page.id))


@pytest.mark.parametrize("how", ["unpaired", "device removed", "paired again"])
async def test_a_screen_the_owner_takes_away_goes_dark_and_its_clip_ends(hub, how):
    page = hub.screen()
    await shown(hub, "film.mp4", page)
    clip = page.command["src"]
    if how == "paired again":
        code = hub.client.post("/api/media/screens", headers=ADMIN, json={"id": page.id}).json()["code"]
        assert hub.client.post("/api/media/screen/pair", json={"code": code}).status_code == 200
    else:
        where = "screens" if how == "unpaired" else "devices"
        assert hub.client.delete(f"/api/media/{where}/{page.id}", headers=ADMIN).status_code == 200
        assert hub.client.get("/" + clip).status_code == 404
    until(lambda: page.refused)
    assert page.refused == "screen_not_paired"


async def test_a_clip_that_left_the_media_folder_is_not_served(hub, tmp_path):
    page = hub.screen()
    await shown(hub, "film.mp4", page)
    outside = tmp_path / "outside.mp4"
    outside.write_bytes(b"secret")
    film = hub.folder / "film.mp4"
    film.unlink()
    film.symlink_to(outside)
    assert hub.client.get("/" + page.command["src"]).status_code == 404


def test_only_the_owner_adds_or_removes_a_screen(hub):
    for headers in ({}, USER):
        assert hub.client.post("/api/media/screens", headers=headers, json={"name": "TV"}).status_code in (401, 403)
        assert hub.client.delete("/api/media/screens/tv", headers=headers).status_code in (401, 403)
    assert hub.client.get("/api/media/screens").status_code == 401


def test_the_page_loads_media_from_the_hub_and_the_allowed_sites_only(hub):
    answer = hub.client.get("/screen")
    policy = dict(part.strip().split(" ", 1) for part in answer.headers["content-security-policy"].split(";"))
    assert policy["default-src"] == "'none'" and "unsafe" not in policy["script-src"]
    assert policy["media-src"].split()[:3] == ["'self'", "https://films.example", "https://*.films.example"]
    assert "*" not in policy["media-src"].split() and policy["frame-ancestors"] == "'none'"


def test_the_page_is_written_for_the_browser_of_an_older_tv(hub):
    """One such sign and an older browser runs nothing of the script; the trial with the real browser
    (``media-screen.spec.ts``) takes the newer functions away."""
    page = hub.client.get("/screen").text
    script = page.split("<script>")[1].split("</script>")[0]
    assert not re.findall(r"\?\.\D|\?\?|\|\|=|&&=|\.replaceChildren|AbortSignal", script)
    assert "too old for this page" in page.split("<script>")[0], "what stands there when it does not run"


def test_with_the_driver_off_nothing_pairs_and_the_answer_says_what_to_set(hub, monkeypatch):
    monkeypatch.setenv("JARVIS_MEDIA_DRIVERS", "local_file")
    monkeypatch.setattr(media_routes, "_director", None)
    listed = hub.client.get("/api/media/screens", headers=USER).json()
    assert listed["enabled"] is False and "browser_tab" in listed["hint"]
    assert hub.client.post("/api/media/screens", headers=ADMIN, json={"name": "TV"}).status_code == 409
    assert hub.client.post("/api/media/screen/pair", json={"code": "AAAA-AAAA"}).status_code == 404
    assert hub.client.get("/api/media/screen/next?page=page-one-0001").status_code == 404


def test_pause_and_resume_reach_the_page(hub):
    page = hub.screen()
    device = hub.director.registry.get(page.id)
    driver = hub.director.driver_for(device)
    assert driver.pause(device)["reason"] == "nothing_playing"
    assert driver.play(device, {"type": "url", "value": "https://films.example/a.mp4?x=1"})["ok"] is True
    page.position = 7.0
    page.say("playing")
    assert driver.pause(device) == {"ok": True, "state": "paused"} and driver.status(device)["position_seconds"] == 7.0
    assert driver.resume(device) == {"ok": True, "state": "playing"}
