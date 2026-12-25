"""
spotify/main.py — Jerome's Spotify control skill (H2.5).

Loader-pattern skill (skills/<name>/SKILL.md + main.py). Wraps the existing
SpotifyPlugin (agents/core/plugins/spotify_plugin.py) so Jerome can control
playback by voice/chat, with the Spotify sign-in made in the Console.

Commands (see get_commands), also reached in plain words (see plain_request):
  play_focus <query>   — play the best match: a track, "album …" or "playlist …"
  resume_playback      — go on with what was playing
  pause                — pause playback
  skip                 — next track
  now_playing          — what's playing right now
"""

import logging
import re
import unicodedata

logger = logging.getLogger("jarvis.skills.spotify")

#: The skill's name, as its page and a share with guests spell it.
NAME = "Spotify"

_plugin = None


def _get_plugin():
    """The skill's own SpotifyPlugin (cached per process): it follows the sign-in stored by the
    Console; what `.env` holds is only an override."""
    global _plugin
    if _plugin is not None:
        return _plugin
    try:
        from agents.core.env_config import env_str
        from agents.core.plugins.spotify_plugin import SpotifyPlugin
    except ImportError:
        from core.env_config import env_str
        from core.plugins.spotify_plugin import SpotifyPlugin
    _plugin = SpotifyPlugin(
        client_id=env_str("SPOTIFY_CLIENT_ID"),
        client_secret=env_str("SPOTIFY_CLIENT_SECRET"),
        access_token=env_str("SPOTIFY_ACCESS_TOKEN"),
        refresh_token=env_str("SPOTIFY_REFRESH_TOKEN"),
    )
    return _plugin


def get_commands() -> list[str]:
    return ["play_focus", "resume_playback", "pause", "skip", "now_playing"]


# ── ce răspunde Spotify, pe înțelesul omului ─────────────────────────────────

_NOT_CONNECTED = ("Spotify nu e conectat. În Consolă, la Connect, OAuth sign-ins, conectează Spotify, "
                  "apoi cere din nou.")
# Only this page can end a sign-in that still shows as connected.
_AGAIN = ("În Consolă, la Connect, Integrations, deconectează Spotify dacă apare conectat, apoi conectează-l "
          "din nou.")
_REFUSALS = {
    "no_active_device": "Niciun dispozitiv Spotify nu e activ. Deschide Spotify pe telefon sau pe calculator, "
                        "pornește ceva acolo o secundă, apoi cere din nou.",
    "premium_required": "Spotify permite controlul redării din alte aplicații doar cu un cont Premium.",
    "not_registered": "Contul tău Spotify nu e adăugat la aplicația ta Spotify. Adaugă-l pe "
                      "developer.spotify.com/dashboard, la User Management.",
    "not_possible_now": "Spotify spune că nu se poate face acum: poate e deja pe pauză sau nu urmează nicio piesă.",
    "emergency_stop": "Oprirea de urgență e activă, așa că nu am cerut nimic la Spotify. Reia întâi activitatea.",
    "sign_in_expired": f"Autentificarea la Spotify a expirat sau a fost revocată. {_AGAIN}",
    "scope_missing": f"Autentificarea la Spotify nu are permisiunea necesară. {_AGAIN}",
}


def _why(failure: dict | None) -> str:
    if not failure:
        return "Spotify nu răspunde acum. Încearcă din nou."
    known = _REFUSALS.get(failure.get("reason") or failure.get("class"))
    if known:
        return known
    try:
        from agents.core.connector_failures import in_romanian
    except ImportError:
        from core.connector_failures import in_romanian
    return in_romanian(failure)


def _shared_with_this_turn() -> bool:
    """The owner's own turns, or a guest the owner shared the skill with."""
    try:
        from agents.core.security.credential_scope import KIND_SKILL, allowed
    except ImportError:
        from core.security.credential_scope import KIND_SKILL, allowed
    return allowed(KIND_SKILL, NAME)


def _for_an_agent_that_stays_here(context: dict | None) -> bool:
    try:
        from agents.core.llm.hybrid_router import LOCAL_ONLY_AGENTS
    except ImportError:
        from core.llm.hybrid_router import LOCAL_ONLY_AGENTS
    return (context or {}).get("agent") in LOCAL_ONLY_AGENTS


async def _with_spotify(work, context: dict | None) -> str:
    """The sentence *work(plugin)* returns, or why Spotify could not be used. "" leaves the
    message to the model: what is written to an agent that works only on this computer stays here."""
    if _for_an_agent_that_stays_here(context):
        return ""
    if not _shared_with_this_turn():
        return f"[skill:{NAME}] uses the owner's credentials, which are not shared with guests"
    plugin = _get_plugin()
    try:
        # Asked each time: the account may have been connected or disconnected since.
        if not await plugin.connected():
            return _NOT_CONNECTED
        return await work(plugin)
    except Exception as e:
        logger.warning("Spotify request failed (type=%s)", type(e).__name__)
        return _why(e.public() if hasattr(e, "public") else None)


# ── comenzile ────────────────────────────────────────────────────────────────

_ALBUM = r"albumul|album"
_PLAYLIST = r"playlistul|playlist"
_SONG = r"song|track|tune|piesa|melodia|cantecul"
_ARTICLE = r"(?:(?:the|my|a|an) )?"


def _wanted(query: str) -> tuple[str, str]:
    """What kind of thing *query* names, and its name: "the album Rumours" → album, Rumours."""
    folded = _fold(query)
    if by := re.match(r"(?:(?:a|an|some|any) )?(?:music|songs?|tracks?|tunes?) by (?=\S)", folded):
        return "track", query[by.end():]                       # "a song by Queen" names only Queen
    for kind, words in (("album", _ALBUM), ("playlist", _PLAYLIST), ("track", _SONG)):
        first = re.match(rf"{_ARTICLE}(?:{words}) (?=\S)", folded)
        if first:
            return kind, query[first.end():]
        if kind != "track" and (last := re.fullmatch(rf"{_ARTICLE}(\S.*) (?:{words})", folded)):
            return kind, query[last.start(1):last.end(1)]
    return "track", query


async def play_focus(args: str, context: dict = None) -> str:
    """`play_focus <query>` — search and play the best matching track, album or playlist."""
    kind, query = _wanted(" ".join((args or "").split()).strip("\"'“”„ ") or "focus")

    async def work(plugin) -> str:
        results = await plugin.search(query, limit=5, kind=kind)
        if not results:
            return f"Nu am găsit nimic pentru „{query}”."
        best = results[0]
        await plugin.play(context_uri=best["uri"])
        suffix = f" — {best['artist']}" if best.get("artist") else ""
        return f"Pun „{best.get('name') or query}”{suffix}. 🎧"

    return await _with_spotify(work, context)


async def resume_playback(args: str = "", context: dict = None) -> str:
    async def work(plugin) -> str:
        await plugin.play()
        return "Redau mai departe. ▶"

    return await _with_spotify(work, context)


async def pause(args: str = "", context: dict = None) -> str:
    async def work(plugin) -> str:
        await plugin.pause()
        return "Am pus pauză."

    return await _with_spotify(work, context)


async def skip(args: str = "", context: dict = None) -> str:
    async def work(plugin) -> str:
        await plugin.next_track()
        return "Următoarea piesă. ⏭"

    return await _with_spotify(work, context)


async def now_playing(args: str = "", context: dict = None) -> str:
    async def work(plugin) -> str:
        state = await plugin.get_playback()
        if not state["track"]:
            return ("Spotify redă ceva, dar nu spune ce (poate o reclamă)." if state["is_playing"]
                    else "Nu se redă nimic acum.")
        suffix = f" — {state['artist']}" if state["artist"] else ""
        return f"{'Acum' if state['is_playing'] else 'Pe pauză'}: „{state['track']}”{suffix}."

    return await _with_spotify(work, context)


async def handle(cmd: str, args: str, context: dict = None) -> str:
    dispatch = {
        "play_focus": play_focus, "resume_playback": resume_playback, "pause": pause,
        "skip": skip, "now_playing": now_playing,
    }
    fn = dispatch.get(cmd)
    if fn:
        return await fn(args, context)
    return f"[spotify] comandă necunoscută: {cmd}"


# ── cuvinte obișnuite ────────────────────────────────────────────────────────
# "Play", "pause" and "skip" are ordinary words, so a message is taken only when all of it reads as
# a request about music; anything else goes to the model. The patterns see the text without
# diacritics, one character for one, so what was typed can be cut out of the original.

_MUSIC = r"music|song|track|tune|playback|playlist|spotify|muzica|piesa|melodia|cantecul"
_HELLO = (r"(?:(?:hey|hi|ok|okay|salut) )?(?:(?:nerva|jarvis|jerome),? )?"
          r"(?:(?:can|could|would|will) you (?:please )?|please |te rog,? (?:sa )?|poti sa )?")
_BYE = r"(?:,? (?:please|for me|te rog|pentru mine))*[ .!?]*"
_NOW = r"(?: (?:now|right now|currently|on spotify|acum|pe spotify))*"

_FIXED = tuple((command, re.compile(f"{_HELLO}(?:{words}){_NOW}{_BYE}")) for command, words in (
    ("now_playing",
     r"now_playing|now playing|what(?:'s| is) (?:currently |now )?playing|what(?:'s| is) (?:this|that) (?:song|track|tune)(?: called)?"
     r"|(?:what|which) (?:song|track|tune|music) is (?:this|that|playing|on)"
     r"|ce (?:canta|se aude|se reda)|ce (?:piesa|melodie|muzica) (?:e|este|canta|se aude|se reda)(?: asta| aceasta)?"),
    ("pause",
     rf"pause|stop playing|(?:pause|stop|stop playing) (?:(?:the|this) )?(?:{_MUSIC})|(?:pune )?pauza la (?:{_MUSIC})|pune pauza"
     rf"|(?:opreste|pune pe pauza) (?:{_MUSIC})"),
    ("skip",
     r"skip|(?:skip|next) (?:(?:to )?(?:the |this )?(?:next )?)?(?:song|track|tune)"
     r"|(?:play|go to|put on) (?:the )?next (?:song|track|tune)|play (?:the )?next(?: one)?"
     r"|(?:(?:treci la|pune) )?urmatoarea (?:piesa|melodie)|(?:piesa|melodia) urmatoare"
     r"|(?:sari|treci) (?:peste )?(?:piesa|melodia)(?: asta| aceasta)?"),
    ("resume_playback",
     rf"resume_playback|play|(?:resume|continue|unpause) (?:the )?(?:{_MUSIC})|play (?:(?:me|us) )?something"
     rf"|play (?:(?:me|us) )?(?:(?:some|any|the|this|my|a) )?(?:{_MUSIC}|album|playlist)|put on (?:the |some )?music"
     r"|(?:pune|reia|continua|da drumul la) (?:niste |ceva )?muzica"),
))
_PLAY = re.compile(rf"{_HELLO}(?:(play)(?: me| us)?|put on|pune) (\S.*?)((?: on| pe) spotify)?{_BYE}")
_NAMED = re.compile(rf"(?:(?:the|this|my|some|niste) )?(?:{_MUSIC}|album|albumul|playlistul)(?: de| by)? "
                    r"(?!(?:de )?(?:video|game|quiz|box|player|theory|lesson|store|schimb|rezerva)s?\b"
                    r"|again$|(?:pe|la|in(?! the\b)) )\S")
#: What the page says to write when a title is taken for something else: the rest is the title.
_THE_SONG = re.compile(r"the (?:song|track) (?!again$)\S")

# What else is played, and the ways to say it that no song title needs. Such a word counts when
# the message ends there or goes on as a sentence does, so "Video Killed the Radio Star" is a song.
_THINGS = (r"games?|match|round|chess|checkers|cards|poker|blackjack|bingo|sudoku|tetris|minecraft|fortnite|football|soccer"
           r"|tennis|basketball|golf|hockey|rugby|cricket|baseball|volleyball|darts|snooker|trivia|charades|hangman"
           r"|tic[- ]tac[- ]toe|hide and seek|catch|tag|piano|guitar|violin|drums?|radio|news|sounds?|alarm"
           r"|along|around|nice|dumb|fair|dirty|safe|possum|hooky|video games?|board games?|dnd|dungeons (?:and|&) dragons|wordle"
           r"|\S+ questions|adventure|rock,? paper,? scissors|lottery|odds|scenario|tricks?|pranks?|jokes?|beep|back"
           r"|scrabble|monopoly|uno|solitaire|mahjong|backgammon|battleships?|connect four|truth or dare|would you rather|d&d"
           r"|rummy|go fish|ping[- ]pong|roblox|valorant"
           r"|customer|client|interviewer|recruiter|candidate|host|doctor|matchmaker")
_FILES = (r"videos?|movies?|films?|clips?|trailers?|episodes?|recordings?|voicemails?|messages?|memos?|audio|files?"
          r"|animations?|slideshows?|demos?|tutorials?|presentations?|podcasts?")
_GOES_ON = (r"with|against|on|for|to|in|at|again|together|tonight|today|tomorrow|now|and|or|from|until|before|after|about"
            r"|when|where|while|as|if|is|are|does|doesn't|please")
_SOME = r"(?:(?:a|an|the|some|my|our|your|this|that|another|one) (?:\S+ ){0,2}?)?"
_NOT_MUSIC = re.compile(
    rf"{_SOME}(?:{_THINGS})(?: (?:{_GOES_ON})\b.*|[,.!?].*)?$"
    rf"|{_SOME}(?:{_FILES})(?: (?:{_GOES_ON}|of|that|i|we|you)\b.*|[,.!?].*)?$"
    r"|(?:\S+ ){1,3}(?:role|part)\b|(?:role|part in)\b|(?:the )?devil'?s advocate\b|it\b|(?:this|that|these|those|them)(?: one)?$"
    r"|(?:store|button|station|console|framework|services|mode|date|area|group|school|time)\b|(?:back|out) (?:the|my|that|this)\b"
    r"|with (?:me|us|him|her|them|it|my|the|a|an|this|that|these|those|your|our|some|words|numbers|colou?rs)\b"
    r"|against (?:me|you|us|him|her|them)\b|as an? |(?:up|down) (?:the|this|that|my|our|your) |by the rules\b"
    r"|to (?:win|lose|(?:my|our|your|his|her|their) strengths?)\b|(?:the|that|this) (?:song|track|one) again$"
    r"|.*\bon (?:(?:the|my) )?(?:youtube|netflix|tv|apple music|screen)\b"
    r"|.*\b(?:and|then) (?:then )?(?:tell|remind|write|send|open|turn|set|show|call|email|explain|make|create|add|check"
    r"|summari[sz]e|translate)\b")
_TWO_SENTENCES = re.compile(r"(?<!\bmr)(?<!\bdr)(?<!\bst)(?<!\bft)(?<!\bvs)(?<!\bmrs)(?<!\bfeat)[.!?;] \S")


def _fold(text: str) -> str:
    """*text* in lower case without diacritics, with the same number of characters."""
    out = []
    for char in text:
        plain = "".join(c for c in unicodedata.normalize("NFKD", char.lower()) if not unicodedata.combining(c))
        out.append(plain if len(plain) == 1 else char)
    return "".join(out).replace("’", "'")


def plain_request(text: str) -> tuple[str, str] | None:
    """The command a message in plain words asks for, or None when it is not about music."""
    if "\n" in text:
        return None
    text = " ".join(unicodedata.normalize("NFC", text).split())
    folded = _fold(text)
    if named := re.match(r"play_focus (?=\S)", folded):
        return "play_focus", text[named.end():]
    for command, words in _FIXED:
        if words.fullmatch(folded):
            return command, ""
    asked = _PLAY.fullmatch(folded)
    if not asked or _TWO_SENTENCES.search(folded):
        return None
    play, what, on_spotify = asked.groups()
    named = on_spotify or _NAMED.match(what) or (play and _THE_SONG.match(what))
    if not named and (not play or _NOT_MUSIC.match(what)):
        return None
    return "play_focus", text[asked.start(2):asked.end(2)]
