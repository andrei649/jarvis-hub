"""H601: an owner connects Spotify with their consent, proves on a device they choose that it plays
and pauses, and after a disconnect a play is refused before anything leaves the hub.

The sign-in, the check and the disconnect run through ``nerva accounts`` against the hub's real
app; the chat commands through the shipped skill. Only Spotify is a fake (``tests/spotify_side.py``),
with a player that keeps its own state."""
import io
import json
from types import SimpleNamespace

import httpx
import pytest
import pytest_asyncio
from fastapi.testclient import TestClient

from agents import web
from agents.cli.nerva import Context, main
from agents.core import app_state, estop
from agents.core.plugins import oauth, spotify_check
from agents.core.plugins.spotify_plugin import SpotifyPlugin
from agents.core.routers import oauth as routes
from tests.google_side import HUB, asked_of, come_back, provider_page
from tests.spotify_side import NO_PREMIUM, connect_fake_spotify
from tests.test_integrations_panel_routes import ADMIN, hub  # noqa: F401
from tests.test_spotify_skill import _installed

PHONE = {"id": "ph1", "name": "Test phone", "type": "Smartphone", "is_active": True}
DESK = {"id": "pc1", "name": "Desk", "type": "Computer", "is_active": False}
LOCKED = {"id": "tv1", "name": "TV", "type": "TV", "is_restricted": True}


@pytest_asyncio.fixture(scope="module", loop_scope="module")
async def loader(tmp_path_factory):
    with pytest.MonkeyPatch.context() as patch:
        yield await _installed(tmp_path_factory.mktemp("installed"), patch)


class InProcess:
    """The terminal's client over the hub's app in this process."""

    base_url = HUB

    def __init__(self, client):
        self.client = client

    def _answer(self, reply):
        assert reply.status_code == 200, reply.text
        return reply.json()

    def get(self, path):
        return self._answer(self.client.get(HUB + path, headers=ADMIN))

    def post(self, path, body=None, *, timeout=None):
        return self._answer(self.client.post(HUB + path, headers=ADMIN, json=body or {}))


@pytest.fixture
def spotify(hub, monkeypatch, tmp_path, loader):  # noqa: F811
    folder = tmp_path / "tokens"
    folder.mkdir()
    side = connect_fake_spotify(monkeypatch, folder)
    side.devices = [PHONE, DESK, LOCKED]
    side.stopped = False
    monkeypatch.setattr(estop, "is_engaged", lambda: side.stopped)
    monkeypatch.setattr(loader.skills["Spotify"].module, "_plugin", None)
    monkeypatch.setattr(spotify_check, "WAIT", 0)
    side.live = hub.orch.plugins["spotify"] = SpotifyPlugin(client_id="the-app", client_secret="the-app-key")
    monkeypatch.setattr(routes, "get_orch", lambda: hub.orch)
    monkeypatch.setattr(app_state, "get_orch", lambda: hub.orch)
    browser = TestClient(web.app)

    def sign_in():
        page = provider_page(browser, "spotify", headers=ADMIN)
        assert "user-modify-playback-state" in asked_of(page)["scope"]
        assert come_back(browser, page).status_code == 200
        side.asked.clear()

    async def say(text):
        found = loader.parse_command(text)
        return await loader.get_skill(found[0]).execute(found[1], found[2], {"channel": "web"})

    def check(*typed, args=(), out=None):
        said, err = io.StringIO(), io.StringIO()
        context = Context(environ={}, out=said, err=err, inp=io.StringIO("".join(f"{line}\n" for line in typed)),
                          client_factory=lambda _env: InProcess(browser))
        code = main(["accounts", "test-spotify", *args], context=context)
        return SimpleNamespace(code=code, out=said.getvalue(), err=err.getvalue())

    side.sign_in, side.say, side.check, side.rows = sign_in, say, check, hub.orch.audit.rows
    return side


def test_the_owner_hears_it_play_and_pause_on_the_chosen_device_and_a_disconnect_ends_it(spotify, tmp_path):
    spotify.sign_in()
    kept = tmp_path / "check.json"
    done = spotify.check("2", "y", "y", "y", "y", args=("--out", str(kept)))
    assert done.code == 0 and "Passed." in done.out, done.err
    assert "plays sound on Desk (Computer)" in done.out and "TV" not in done.out        # it takes no commands
    assert spotify.player() == [("GET", "devices"), ("GET", "devices"), ("PUT", "play"), ("PUT", "pause")]
    assert spotify.playing["device"] == DESK and spotify.playing["is_playing"] is False
    assert "A play is refused now, and nothing was sent to Spotify." in done.out
    assert "https://www.spotify.com/account/apps" in done.out                           # Spotify keeps its record
    assert oauth.connection_state("spotify") == "not_connected" and not spotify.live.access_token
    written = kept.read_text(encoding="utf-8")
    assert json.loads(written) == {
        "checked_at": json.loads(written)["checked_at"], "device_type": "Computer", "play_confirmed": True, "heard": True,
        "pause_confirmed": True, "silent": True, "refused_after_disconnect": True, "passed": True}
    assert not any(word in written for word in ("Weightless", "at-1", "rt-hud", "Desk", "pc1"))
    assert [row[0] for row in spotify.rows] == [
        "account_connected", "spotify_check", "spotify_check", "account_disconnected", "spotify_check"]


@pytest.mark.parametrize("typed", [("1", "n"), ("1",), ("",), ("7",)])
def test_nothing_plays_before_the_owner_says_yes(spotify, typed):
    spotify.sign_in()
    done = spotify.check(*typed)
    assert done.code == 1 and ("PUT", "play") not in spotify.player() and spotify.playing is None


@pytest.mark.parametrize("instead", [
    None, {"is_playing": True, "device": PHONE, "progress_ms": 9000, "frozen": True}, {"is_playing": True, "device": DESK, "progress_ms": 0}],
    ids=["nothing happens", "the position stands still", "another device plays"])
def test_a_request_that_spotify_took_and_no_device_carried_out_is_not_called_playing(spotify, instead):
    spotify.sign_in()
    spotify.deaf = True
    spotify.playing = instead
    done = spotify.check("y", "n", args=("--device", "ph1"))
    assert done.code == 1 and "does not report that the device plays" in done.err and "Not passed." in done.out


def test_a_pause_that_the_device_did_not_carry_out_is_not_called_paused(spotify, monkeypatch):
    spotify.sign_in()
    room = spotify._room

    def ignores_a_pause(request, what):
        spotify.deaf = what == "/pause"
        return room(request, what)

    monkeypatch.setattr(spotify, "_room", ignores_a_pause)
    done = spotify.check("y", "y", "n", args=("--device", "ph1"))
    assert ("PUT", "pause") in spotify.player() and spotify.playing["is_playing"]
    assert done.code == 1 and "still reports that it plays" in done.err and "is paused" not in done.out


def test_sound_the_owner_does_not_hear_does_not_pass_and_is_paused_all_the_same(spotify):
    spotify.sign_in()
    done = spotify.check("y", "n", "y", "n", args=("--device", "ph1"))
    assert done.code == 1 and spotify.playing["is_playing"] is False
    assert oauth.connection_state("spotify") == "connected"                              # the disconnect was declined


def test_the_check_says_what_is_missing(spotify):
    assert "connect it first" in spotify.check().err and spotify.asked == []             # not signed in
    spotify.sign_in()
    assert "does not list that device" in spotify.check(args=("--device", "gone")).err
    spotify.devices = [LOCKED]
    assert "Spotify lists no device" in spotify.check().err
    spotify.answer = NO_PREMIUM
    assert "Premium account" in spotify.check(args=("--device", "ph1")).err


# ── in a chat ────────────────────────────────────────────────────────────────

async def test_an_account_connected_in_the_browser_plays_and_pauses_from_chat_until_it_is_disconnected(spotify):
    spotify.sign_in()
    spotify.playing = {"is_playing": False, "device": PHONE, "item": None, "progress_ms": 0}
    assert "Pun „Weightless”" in await spotify.say("play_focus weightless")
    assert spotify.playing["is_playing"] and spotify.playing["device"] == PHONE
    assert "pauză" in await spotify.say("pause") and not spotify.playing["is_playing"]
    oauth.forget_token("spotify")
    spotify.asked.clear()
    assert "nu e conectat" in await spotify.say("play_focus weightless") and spotify.asked == []


async def test_the_emergency_stop_keeps_every_change_from_the_player_and_says_so(spotify):
    spotify.sign_in()
    spotify.playing = {"is_playing": True, "device": PHONE, "item": {"name": "x"}, "progress_ms": 0}
    spotify.stopped = True
    for said in ("play_focus weightless", "pause", "skip", "resume_playback"):
        assert "Oprirea de urgență" in await spotify.say(said)
    assert "Acum: „x”" in await spotify.say("now_playing")                                # reading goes on
    assert spotify.player() == [] and spotify.playing["is_playing"]
    assert "emergency stop is on" in spotify.check("y", args=("--device", "ph1")).err
    spotify.stopped = False
    assert "pauză" in await spotify.say("pause")


async def test_with_the_action_kernel_on_a_halted_hub_sends_nothing_to_spotify(spotify, monkeypatch):
    """The skill's own way to Spotify is no way around the kernel: each request asks it."""
    from agents.core import http_client
    from agents.core.kernel import Decision, Verdict
    from agents.core.kernel.binding import make_egress_kernel_hook

    spotify.sign_in()
    asked = []

    def kernel(action, **_):
        asked.append((action.kind, action.payload["plugin"], action.payload["method"]))
        return Decision(Verdict.DENY, reason="halted")

    monkeypatch.setenv("JARVIS_ACTION_KERNEL", "1")
    monkeypatch.setattr(http_client, "_EGRESS_KERNEL_HOOK", make_egress_kernel_hook(lambda: kernel))
    assert await spotify.say("pause") and spotify.asked == []
    assert ("plugin.egress", "spotify", "PUT") in asked


async def test_a_spotify_that_ended_the_sign_in_is_not_shown_as_connected(spotify):
    spotify.sign_in()
    spotify.good.clear()
    spotify.renews.clear()
    assert "a expirat sau a fost revocată" in await spotify.say("pause")
    assert oauth.connection_state("spotify") == "revoked"
    spotify.down = httpx.Response(503)
    assert oauth.connection_state("spotify") == "revoked"
    spotify.down = None
    spotify.renews.add("rt-hud")
    spotify.sign_in()
    assert oauth.connection_state("spotify") == "connected"
