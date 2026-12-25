"""The Spotify skill after a sign-in in the HUD: the shipped skill, installed and approved with
the real loader, over the real SpotifyPlugin. Only Spotify itself is a fake
(``tests/spotify_side.py``). The sign-in goes through the hub's own OAuth routes."""

import os
import sys
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
import pytest_asyncio
from fastapi import FastAPI
from fastapi.testclient import TestClient

repo_root = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(repo_root))
sys.path.insert(0, str(repo_root / "agents"))
sys.path.insert(0, str(repo_root / "tests"))

from agents.core import resilience, settings_db  # noqa: E402
from agents.core.plugins import oauth  # noqa: E402
from agents.core.plugins.spotify_plugin import SpotifyPlugin  # noqa: E402
from agents.core.routers import oauth as routes  # noqa: E402
from agents.core.routers._deps import admin_guard  # noqa: E402
from tests.spotify_side import NO_DEVICE, NO_PREMIUM, TRACK, connect_fake_spotify, refusal  # noqa: E402

PLAYING = {"is_playing": True, "device": {"name": "Kitchen"}, "progress_ms": 1000,
           "currently_playing_type": "track", "item": TRACK}
WHERE = "Connect, OAuth sign-ins"
AGAIN = "Connect, Integrations, deconectează Spotify"


async def _installed(folder, patch):
    """The shipped Spotify skill in the owner's folder, installed and approved as from the HUD."""
    from agents.core.skills import loader as loader_mod
    from agents.core.skills.approval import SkillApprovalStore
    from agents.core.skills.importer import SkillImporter
    from agents.core.skills.signing import source_snapshot

    target, source = folder / "skills", repo_root / "optional-skills" / "spotify"
    assert await SkillImporter(str(target)).import_repo_optional(source, "spotify", source_snapshot(source).fingerprint)
    patch.setattr(loader_mod, "SKILLS_DIR", target)
    patch.setattr(loader_mod, "_user_skills_dir", lambda: None)
    loader = loader_mod.SkillLoader(approval_store=SkillApprovalStore(folder / "approvals.json"))
    loader.kernel_gate = lambda payload: "grant"
    loader.discover()
    assert loader.approve_generated_skill("spotify", loader.pending_skill_fingerprint("spotify"))
    return loader


@pytest_asyncio.fixture(scope="module", loop_scope="module")
async def loader(tmp_path_factory):
    with pytest.MonkeyPatch.context() as patch:
        yield await _installed(tmp_path_factory.mktemp("installed"), patch)


@pytest.fixture
def spotify(monkeypatch, tmp_path, loader):
    side = connect_fake_spotify(monkeypatch, tmp_path)
    monkeypatch.setattr(loader.skills["Spotify"].module, "_plugin", None)
    for name, value in (("DB_PATH", tmp_path / "settings.db"), ("_initialized", False), ("_wal_set", False)):
        monkeypatch.setattr(settings_db, name, value)
    monkeypatch.setattr(routes, "get_orch", lambda: SimpleNamespace(plugins={}))
    monkeypatch.setattr(routes, "_cached_auth_urls", {})
    app = FastAPI()
    app.include_router(routes.router)
    app.dependency_overrides[admin_guard] = lambda: None
    for guard in routes.WRITE_GUARDS:
        app.dependency_overrides[guard.dependency] = lambda: None
    side.hud = TestClient(app)

    def sign_in():
        address = side.hud.get("/api/oauth/status").json()["spotify"]["auth_url"]
        state = parse_qs(urlsplit(address).query)["state"][0]
        answer = side.hud.get("/api/oauth/callback", params={"code": "c", "state": state})
        assert answer.status_code == 200 and "Spotify is connected" in answer.text
        side.asked.clear()

    async def say(text):
        """What a turn does with *text*: the command that takes it, or None for the model."""
        found = loader.parse_command(text)
        return found and await loader.get_skill(found[0]).execute(found[1], found[2], {"channel": "web"})

    side.sign_in, side.say, side.skills = sign_in, say, loader
    return side


# ── (1) the sign-in made in the HUD is the one that is used ──────────────────

async def test_after_a_sign_in_in_the_hud_a_person_plays_pauses_skips_and_sees_what_is_playing(spotify):
    said = await spotify.say("play_focus weightless")
    assert WHERE in said and ".env" not in said and spotify.asked == []      # not signed in yet
    spotify.sign_in()
    spotify.playing = PLAYING
    assert await spotify.say("play_focus weightless") == "Pun „Weightless” — Marconi Union. 🎧"
    assert "pauză" in await spotify.say("pause") and "piesă" in await spotify.say("skip")
    assert await spotify.say("now_playing") == "Acum: „Weightless” — Marconi Union."
    assert {(host, bearer) for host, _m, _p, bearer in spotify.asked} == {("api.spotify.com", "at-1")}
    assert spotify.player() == [("PUT", "play"), ("PUT", "pause"), ("POST", "next")]


async def test_a_disconnect_in_the_hud_ends_it_and_a_new_sign_in_counts_at_once(spotify, monkeypatch):
    monkeypatch.setenv("SPOTIFY_REFRESH_TOKEN", "rt-env")
    spotify.sign_in()
    assert "pauză" in await spotify.say("pause")
    assert spotify.hud.post("/api/oauth/spotify/disconnect").json()["was_connected"] is True
    spotify.asked.clear()
    # What .env holds comes back at the next start, as the panel says, not in the next message.
    assert WHERE in await spotify.say("pause") and spotify.asked == []
    spotify.sign_in()
    assert "pauză" in await spotify.say("pause")


async def test_an_ended_sign_in_is_renewed_once_and_one_spotify_ended_says_to_sign_in_again(spotify):
    spotify.sign_in()
    spotify.good.clear()
    assert "pauză" in await spotify.say("pause")
    assert spotify.renewed_with == ["rt-hud"] and oauth.load_token("spotify")["access_token"] == "at-2"
    assert oauth.load_token("spotify")["refresh_token"] == "rt-hud"
    assert "piesă" in await spotify.say("skip") and spotify.renewed_with == ["rt-hud"]
    spotify.good.clear()
    spotify.renews.clear()
    said = await spotify.say("pause")
    assert "expirat" in said and AGAIN in said
    # The panel still calls it connected, so the way out starts with a disconnect.
    assert spotify.hud.post("/api/oauth/spotify/disconnect").json()["was_connected"] is True
    spotify.sign_in()
    assert "pauză" in await spotify.say("pause")


@pytest.mark.parametrize("fault", [httpx.Response(503), httpx.ConnectError("no route"), httpx.Response(429)])
async def test_a_spotify_that_is_down_is_not_called_a_missing_sign_in(spotify, fault):
    spotify.sign_in()
    spotify.good.clear()
    spotify.down = fault
    said = await spotify.say("pause")
    assert "nu răspunde acum" in said and "onectează" not in said
    spotify.down = None
    resilience._circuit_breakers.clear()                      # a minute later
    assert "pauză" in await spotify.say("pause")


# ── (5) what .env holds ──────────────────────────────────────────────────────

@pytest.mark.parametrize("access", ["", "at-from-last-week"])
async def test_a_refresh_token_set_only_in_env_renews_an_expired_or_absent_token(spotify, monkeypatch, access):
    monkeypatch.setenv("SPOTIFY_ACCESS_TOKEN", access)
    monkeypatch.setenv("SPOTIFY_REFRESH_TOKEN", "rt-env")
    assert "pauză" in await spotify.say("pause") and "piesă" in await spotify.say("skip")
    assert spotify.renewed_with == ["rt-env"]
    spotify.good.clear()                                      # an hour later
    assert "pauză" in await spotify.say("pause") and spotify.renewed_with == ["rt-env"] * 2
    assert oauth.has_token("spotify") is False                # the panel shows the sign-ins made there


async def test_a_dead_value_in_env_does_not_stand_in_the_way_of_the_sign_in(spotify, monkeypatch):
    monkeypatch.setenv("SPOTIFY_ACCESS_TOKEN", "at-from-last-week")
    monkeypatch.setenv("SPOTIFY_REFRESH_TOKEN", "rt-revoked")
    said = await spotify.say("pause")
    assert "expirat" in said and AGAIN in said
    spotify.sign_in()
    assert "pauză" in await spotify.say("pause")
    spotify.good.clear()
    assert "piesă" in await spotify.say("skip") and spotify.renewed_with[-1] == "rt-hud"


async def test_a_value_written_as_a_reference_to_a_stored_secret_is_never_sent_as_the_key(spotify, monkeypatch):
    monkeypatch.setenv("SPOTIFY_ACCESS_TOKEN", "{{secret:nobody-stored-this}}")
    spotify.sign_in()
    assert "pauză" in await spotify.say("pause")
    assert {bearer for *_rest, bearer in spotify.asked} == {"at-1"}


async def test_a_sign_in_that_cannot_be_read_is_not_sent_to_spotify(spotify):
    spotify.sign_in()
    raw = oauth._token_path("spotify")
    raw.write_text('{"_encrypted": true, "access_token": "zz", "refresh_token": "zz"}', encoding="utf-8")
    assert WHERE in await spotify.say("pause") and spotify.asked == []
    assert await oauth.refresh_spotify_token() is None and spotify.asked == []


# ── (2) what is sent to play ─────────────────────────────────────────────────

@pytest.mark.parametrize("asked, kind, query, body, name", [
    ("play_focus “Weightless”", "track", "Weightless", {"uris": ["spotify:track:1"]}, "Weightless"),
    ("play the album Rumours", "album", "Rumours", {"context_uri": "spotify:album:2"}, "Rumours"),
    ("play a song by Marconi Union", "track", "Marconi Union", {"uris": ["spotify:track:1"]}, "Weightless"),
    ("play_focus the deep focus playlist", "playlist", "deep focus", {"context_uri": "spotify:playlist:3"}, "Deep Focus")])
async def test_a_track_is_sent_as_uris_and_an_album_or_a_playlist_as_a_context(spotify, asked, kind, query, body, name):
    spotify.sign_in()
    assert name in await spotify.say(asked)
    assert spotify.searched == [(query, kind)] and spotify.sent == [body]


async def test_nothing_found_plays_nothing(spotify):
    spotify.sign_in()
    spotify.found["track"] = []
    assert "Nu am găsit nimic" in await spotify.say("play_focus zzxxy") and spotify.player() == []


# ── (3) what is playing ──────────────────────────────────────────────────────

@pytest.mark.parametrize("answer, said", [
    (PLAYING, "Acum: „Weightless” — Marconi Union."),
    ({**PLAYING, "is_playing": False}, "Pe pauză: „Weightless” — Marconi Union."),
    ({**PLAYING, "device": None, "item": {**TRACK, "artists": [{"name": "A"}, {"name": "B"}]}}, "Acum: „Weightless” — A, B."),
    ({**PLAYING, "currently_playing_type": "episode",
      "item": {"type": "episode", "name": "Ep. 1", "show": {"name": "A Show"}}}, "Acum: „Ep. 1” — A Show."),
    ({**PLAYING, "currently_playing_type": "ad", "item": None}, "Spotify redă ceva, dar nu spune ce (poate o reclamă)."),
    ({"is_playing": False, "item": None}, "Nu se redă nimic acum."), (None, "Nu se redă nimic acum.")])
async def test_now_playing_reads_the_answer_spotify_gives(spotify, answer, said):
    spotify.sign_in()
    spotify.playing = answer
    assert await spotify.say("now_playing") == said


async def test_an_answer_that_cannot_be_read_is_not_called_silence(spotify):
    spotify.sign_in()
    spotify.answer = httpx.Response(200, text="<html>a captive portal</html>")
    assert "nu răspunde acum" in await spotify.say("now_playing")
    assert "nu răspunde acum" in await spotify.say("play_focus weightless")


# ── (4) each refusal has its own sentence ────────────────────────────────────

REFUSALS = [
    (NO_DEVICE, "Niciun dispozitiv Spotify nu e activ"), (NO_PREMIUM, "Premium"),
    (refusal(404, "Device not found", ""), "Niciun dispozitiv Spotify nu e activ"),
    (refusal(403, "Player command failed: Restriction violated"), "nu se poate face acum"),
    (httpx.Response(403, text="User not registered in the Developer Dashboard"), "User Management"),
    (refusal(403, "Insufficient client scope", ""), "nu are permisiunea"), (refusal(429, "API rate limit exceeded"), "nu răspunde acum")]


@pytest.mark.parametrize("command", ["play_focus weightless", "pause", "skip", "resume_playback"])
@pytest.mark.parametrize("answer, sentence", REFUSALS)
async def test_every_refusal_is_said_in_its_own_plain_sentence(spotify, command, answer, sentence):
    spotify.sign_in()
    spotify.answer = answer
    said = await spotify.say(command)
    assert sentence in said and "HTTP" not in said and "{" not in said
    assert [other for _a, other in REFUSALS if other != sentence and other in said] == []


async def test_a_skip_that_may_have_been_made_is_not_sent_twice(spotify):
    spotify.sign_in()
    spotify.answer = httpx.ReadTimeout("slow")
    said = await spotify.say("skip")
    assert "S-ar putea" in said and spotify.player() == [("POST", "next")]


async def test_what_is_searched_and_the_sign_in_stay_out_of_the_log(spotify, caplog):
    caplog.set_level("DEBUG")
    spotify.sign_in()
    await spotify.say("play_focus a private wish")
    spotify.answer = NO_PREMIUM
    await spotify.say("play_focus a private wish")
    assert "private" not in caplog.text and "at-1" not in caplog.text and "rt-hud" not in caplog.text


# ── whose Spotify it is ──────────────────────────────────────────────────────

async def test_a_guest_does_not_use_the_owners_spotify_until_it_is_shared(spotify, tmp_path):
    from agents.core.commands import Principal
    from agents.core.orchestrator import bind_turn_principal, reset_turn_principal
    from agents.core.security import credential_scope

    spotify.sign_in()
    credential_scope.set_ledger_path_for_tests(tmp_path / "shares.json")
    credential_scope.set_mac_key_for_tests(lambda: b"k" * 32)
    turn = bind_turn_principal(Principal(channel="telegram", sender="7", admin=False))
    try:
        said = await spotify.say("play weightless")
        assert "not shared with guests" in said and spotify.asked == []
        credential_scope.share("skill", "Spotify")
        assert "Weightless" in await spotify.say("play weightless")
    finally:
        reset_turn_principal(turn)
        credential_scope.set_ledger_path_for_tests(None)
        credential_scope.set_mac_key_for_tests(None)


# ── (6) plain words, through the real SkillLoader.parse_command ──────────────

PLAIN = {
    "play Weightless": ("play_focus", "Weightless"),
    "Hey Nerva, can you play Weightless by Marconi Union on Spotify, please?": ("play_focus", "Weightless by Marconi Union"),
    "Please play the song Stay With Me": ("play_focus", "the song Stay With Me"),
    "play Mr. Brightside": ("play_focus", "Mr. Brightside"),
    "play Wicked Game": ("play_focus", "Wicked Game"),
    "play Video Killed the Radio Star": ("play_focus", "Video Killed the Radio Star"),
    "play With or Without You": ("play_focus", "With or Without You"),
    "put on the album Rumours": ("play_focus", "the album Rumours"),
    "pune piesa Hoții de Vise": ("play_focus", "piesa Hoții de Vise"),
    "pune Hoții de Vise pe Spotify, te rog": ("play_focus", "Hoții de Vise"),
    "pause": ("pause", ""), "Pause the music.": ("pause", ""), "stop the music": ("pause", ""), "oprește muzica": ("pause", ""),
    "pune pauză": ("pause", ""), "skip": ("skip", ""), "skip this song": ("skip", ""), "next song please": ("skip", ""),
    "următoarea piesă": ("skip", ""), "play the next track": ("skip", ""),
    "what is playing": ("now_playing", ""), "What's playing right now?": ("now_playing", ""),
    "What’s playing on Spotify?": ("now_playing", ""), "what song is this?": ("now_playing", ""), "ce cântă acum?": ("now_playing", ""),
    "play the next one": ("skip", ""), "what's this song called?": ("now_playing", ""), "stop playing": ("pause", ""),
    "play Part of Your World": ("play_focus", "Part of Your World"), "play the game of love": ("play_focus", "the game of love"),
    "play a song": ("resume_playback", ""), "pune ceva muzică": ("resume_playback", ""), "pune muzică de relaxare": ("play_focus", "muzică de relaxare"),
    # What the page says to write when a title is taken for something else that is played.
    "play the song Video Games": ("play_focus", "the song Video Games"), "play the song Monopoly": ("play_focus", "the song Monopoly"),
    "play_focus Stop! In the Name of Love": ("play_focus", "Stop! In the Name of Love"),
    "play me Weightless": ("play_focus", "Weightless"), "can you play us some jazz?": ("play_focus", "some jazz"),
    "play me a song": ("resume_playback", ""), "play Up Around the Bend": ("play_focus", "Up Around the Bend"),
    "play Against the Wind": ("play_focus", "Against the Wind"), "play As It Was": ("play_focus", "As It Was"),
    "play": ("resume_playback", ""), "resume the music": ("resume_playback", ""), "play some music": ("resume_playback", ""),
}
NOT_MUSIC = [
    "play chess with me", "let's play a game", "play a word game", "can you play chess?", "play the devil's advocate on this plan",
    "play devil's advocate", "play a role in the meeting", "play it safe", "play the recording from yesterday", "play tic tac toe",
    "play the video", "play with the numbers in the budget", "play back the voicemail", "play store reviews of our app",
    "play Weightless and then write the report", "play Weightless. Then tell me the weather", "Play button does nothing on the page",
    "play Weightless on YouTube", "playful colors for the kitchen", "don't play anything",
    "pause the deployment", "pause the backup until tomorrow", "skip the meeting tomorrow", "skip step 3", "stop the server",
    "next steps for the project", "what is playing at the cinema tonight?", "what is playing havoc with the server?",
    "what is this", "what song did Max sing at school?", "resume the backup", "my resume",
    "play the customer in a sales call", "play dnd with me", "play twenty questions", "play the part of a recruiter",
    "play out this scenario", "play a scenario where the server fails", "pune piesa pe listă", "pune muzica în prezentare", "put on a jacket",
    "play monopoly with me", "play scrabble", "play truth or dare", "play uno tonight", "play against me", "play as a pirate",
    "play up the good parts of the report", "play down the risk", "play by the rules", "play to my strengths", "play me the recording",
    "play that song again", "pune piesa de schimb în coș",
    "pune lapte pe listă", "pune un reminder la 5", "oprește serverul", "ce cântă copiii la serbare?",
    "summarise this:\nplay Weightless", "play " + "very " * 60 + "long",
]


@pytest.mark.parametrize("text", PLAIN)
async def test_plain_words_about_music_run_the_skill(spotify, text):
    assert spotify.skills.parse_command(text) == ("Spotify", *PLAIN[text])


@pytest.mark.parametrize("text", NOT_MUSIC)
def test_a_sentence_that_is_not_about_music_goes_to_the_model(spotify, text):
    assert spotify.skills.parse_command(text) is None


async def test_play_a_track_starts_it_and_what_is_playing_names_it(spotify):
    spotify.sign_in()
    spotify.playing = PLAYING
    assert "Weightless" in await spotify.say("Play Weightless, please")
    assert spotify.searched == [("Weightless", "track")] and spotify.sent == [{"uris": ["spotify:track:1"]}]
    assert await spotify.say("what is playing?") == "Acum: „Weightless” — Marconi Union."
    assert "Redau" in await spotify.say("play") and spotify.sent[-1] == {}


def test_a_skill_switched_off_leaves_plain_words_to_the_model_and_its_command_still_says_why(spotify, monkeypatch):
    from agents.core.skills import switches

    monkeypatch.setattr(switches, "off_reason", lambda skill, channel=None: "everywhere")
    assert spotify.skills.parse_command("play weightless") is None
    assert spotify.skills.parse_command("play_focus weightless")[1] == "play_focus"


@pytest.mark.parametrize("answer", [RuntimeError("broken"), ("delete_everything", ""), ("pause",), "pause", ("pause", 7)])
def test_a_skill_cannot_take_a_sentence_for_a_command_it_does_not_declare(spotify, monkeypatch, answer):
    def plain_request(_text):
        if isinstance(answer, Exception):
            raise answer
        return answer

    monkeypatch.setattr(spotify.skills.skills["Spotify"].module, "plain_request", plain_request)
    assert spotify.skills.parse_command("play weightless") is None


# ── a whole turn, plain and streamed ─────────────────────────────────────────

@pytest_asyncio.fixture(scope="module", loop_scope="module")
async def booted(tmp_path_factory):
    from golden_harness import make_golden_orchestrator

    before = dict(os.environ)
    with pytest.MonkeyPatch.context() as patch:
        yield await make_golden_orchestrator(patch, tmp_path_factory.mktemp("turns"))
    os.environ.clear()
    os.environ.update(before)


@pytest.mark.parametrize("mode", ["plain", "stream"])
async def test_a_chat_message_plays_music_without_a_model_and_another_reaches_the_model(booted, spotify, monkeypatch, mode):
    from agents.core.commands import Principal
    from agents.core.orchestrator import bind_turn_principal, reset_turn_principal

    orch, model = booted
    monkeypatch.setattr(orch, "skills", spotify.skills)
    spotify.sign_in()
    sent = []

    async def turn(text, agent=None):
        sid = await orch.memory.new_session(f"spotify_{mode}")
        if mode == "plain":
            return await orch.handle_input(text, channel="web", session_id=sid, agent_override=agent)
        return await orch.handle_input_stream(text, channel="web", on_token=sent.append, session_id=sid, agent_override=agent)

    owner = bind_turn_principal(Principal(channel="web", sender="owner", admin=True))
    try:
        model.calls.clear()
        assert "Weightless" in await turn("Play Weightless")
        assert model.calls == [] and spotify.player() == [("PUT", "play")]
        await turn("play chess with me")
        assert model.calls and spotify.player() == [("PUT", "play")]
        # What is written to an agent that works only on this computer does not reach Spotify.
        spotify.asked.clear()
        for text in ("Play a private song title", "pause"):
            model.calls.clear()
            await turn(text, "frigga")
            assert model.calls and spotify.asked == []
    finally:
        reset_turn_principal(owner)


# ── the page a person reads ──────────────────────────────────────────────────

def test_the_skill_page_declares_the_commands_and_how_to_ask(loader):
    skill = loader.skills["Spotify"]
    assert "jerome" in skill.manifest["agents"]
    assert {c["command"] for c in skill.commands_meta} == set(skill.commands)
    page = skill.view_files["SKILL.md"].decode()
    assert "play <track>" in page and "what is playing" in page and WHERE in page


async def test_an_unknown_command_is_named(loader):
    assert "necunoscută" in await loader.skills["Spotify"].module.handle("bogus", "")


def test_the_plugin_is_configured_only_with_a_token_or_a_way_to_renew():
    assert not SpotifyPlugin().configured
    assert SpotifyPlugin(refresh_token="r", client_id="i", client_secret="s").configured
