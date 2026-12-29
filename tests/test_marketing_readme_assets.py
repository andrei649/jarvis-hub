"""The marketing texts name only assets that exist and claims that are true today.

marketing/README.md's folder table may only name assets that exist (DRA-57).

The alpha-testing row used to advertise `jarvis-alpha-hook-vertical.mp4`, a video that is
owner-recorded and has never been in the repo, while hiding the assets that *are* there
(FAQ.md, screenshots/). Nothing else reads this file, so without this guard the index can
promise files again.

The second half reads every current marketing text: the agent count is the one in agents.yaml, the
channels are the adapters in the code, and nothing that was removed is offered. A new page in one of
the folders below is read without being listed. tests/test_o26_p3_6_landing_page.py holds the landing
page and the launch copy to more than that; its helpers are used here.
"""

import re
from pathlib import Path

import pytest
import yaml

from agents.core.memory.seed_graph import SEED_FACTS
from tests.test_o26_p3_6_landing_page import (
    CONDITIONAL_PROMISES,
    FEWER_QUESTIONS,
    STATUS,
    _channels,
    _is_true_floor,
    _read,
    _snippets,
)

ROOT = Path(__file__).resolve().parents[1]
README = ROOT / "marketing/README.md"


def _folder_table_rows() -> list[tuple[str, list[str]]]:
    """[(folder, [backticked tokens in the File column]), ...] from the folder table."""
    rows = []
    for line in README.read_text(encoding="utf-8").splitlines():
        match = re.match(r"^\|\s*\[`([^`]+)`\]\([^)]+\)\s*\|([^|]*)\|", line)
        if match:
            rows.append((match.group(1), re.findall(r"`([^`]+)`", match.group(2))))
    return rows


def test_every_file_named_in_the_folder_table_exists() -> None:
    rows = _folder_table_rows()
    assert len(rows) >= 6, rows
    for folder, tokens in rows:
        assert tokens, f"row for {folder} names no file"
        for token in tokens:
            target = ROOT / "marketing" / folder.rstrip("/") / token.rstrip("/")
            if token.endswith("/"):
                assert target.is_dir(), f"marketing/{folder}{token} named in marketing/README.md does not exist"
            else:
                assert target.is_file(), f"marketing/{folder}{token} named in marketing/README.md does not exist"


def test_alpha_testing_row_names_the_assets_that_are_actually_shipped() -> None:
    """The row must be *corrected*, not emptied — dropping the folder from the index would
    also make the first test pass."""
    rows = dict(_folder_table_rows())
    assert "alpha-testing/" in rows, "alpha-testing row disappeared from the index"
    tokens = set(rows["alpha-testing/"])
    assert {"INVITE_MESSAGE.md", "FAQ.md", "screenshots/"} <= tokens, tokens


def _first_screen() -> str:
    """What a visitor reads before the first rule of the project's README."""
    return (ROOT / "README.md").read_text(encoding="utf-8").split("\n---\n")[0]


def test_the_first_screen_of_the_readme_shows_the_product_and_says_that_it_is_demo_data() -> None:
    pictures = [(alt, link) for alt, link in re.findall(r"!\[([^\]]*)\]\(([^)]+)\)", _first_screen())
                if not link.startswith("http")]
    assert len(pictures) == 1, pictures
    alt, link = pictures[0]
    assert "demo data" in alt.lower() and "Today" in alt, alt
    assert link == "docs/brand/readme-hero.png"     # `node scripts/hud_footage.mjs --still` writes it there
    picture = (ROOT / link).read_bytes()
    assert picture[:8] == b"\x89PNG\r\n\x1a\n"
    width, height = (int.from_bytes(picture[at:at + 4], "big") for at in (16, 20))
    assert width >= 1400 and 1.3 < width / height < 2, (width, height)
    assert len(picture) < 1_000_000


def test_the_readme_keeps_the_todo_for_the_recording() -> None:
    assert "TODO(launch): demo GIF above the fold" in _first_screen()


def test_the_sample_on_the_filmed_home_page_names_no_real_client_and_no_real_person() -> None:
    """The picture and the demo clips are public, so what they show must be invented."""
    data = (ROOT / "frontend" / "src" / "data.ts").read_text(encoding="utf-8")
    docket = (ROOT / "frontend" / "src" / "docket" / "demo.ts").read_text(encoding="utf-8")
    home = "".join(re.search(rf"^const {name} = \[.+?^\];", data, re.S | re.M)[0] for name in ("SEED_MESSAGES", "CALENDAR"))
    assert "Northwind" in home and "Northwind" in docket
    real = {fact[1].split()[0]: fact[2] for fact in SEED_FACTS if fact[0] == "add_entity" and fact[2] != "City"}
    del real["Digitaholic"]     # the publisher, named in public
    assert set(real.values()) >= {"Person", "Organization"}
    for name, kind in real.items():
        assert not re.search(rf"\b{name}\b", home + docket), name
        assert kind != "Organization" or name not in data, name


ROSTER = yaml.safe_load(_read(ROOT / "agents/_system/agents.yaml"))
ACTIVE = {name: row for name, row in ROSTER["agents"].items() if row.get("status", "active") == "active"}

# Written on one day about that day. Each has to say so at its top, and is never pasted from.
RECORDS = {
    "marketing/brand-review/BRAND_REVIEW.md",
    "marketing/alpha-testing/2026-07-10-fb-response-triage.md",
    "docs/launch/install-friction-audit.md",
}
FOLDERS = ("marketing/**/*.md", "marketing/**/*.html", "docs/marketing/**/*.md", "docs/launch/*.md")
PASTED = sorted({path.relative_to(ROOT).as_posix() for glob in FOLDERS for path in ROOT.glob(glob)} - RECORDS
                | {"docs/BRAND_BOOK.md", "docs/GTM_PLAN.md"})
CURRENT = [*PASTED, "docs/FEATURES.md", "README.md", "GO_LIVE_PLAN.md"]
# These two say how the copy is made and tested, and the survey asks what a reader would want: no claims.
NO_CLAIMS = {"docs/marketing/FOOTAGE_RUNBOOK.md", "marketing/landing/README.md", "docs/launch/wtp-survey.md"}
CLAIMS = [rel for rel in CURRENT if rel not in NO_CLAIMS]


def _pieces(rel: str) -> list[str]:
    """What a reader takes as one statement: a paragraph, a list item, a table row, a heading."""
    if rel != "GO_LIVE_PLAN.md":
        return _snippets(ROOT / rel)
    # The rest of the plan is the release's checklist and its history.
    brief = _read(ROOT / rel).split("\n## 3. Marketing Brief\n")[1].split("\n### v1.0 Launch Checklist\n")[0]
    return [re.sub(r"[\s*]+", " ", line) for line in brief.splitlines() if line.strip()]


# Removed by owner decision: docs/decisions/2026-11-25-nerva-finish-line.md.
_GONE = re.compile(r"\b(discords?|slack|whatsapp|ntfy|google chat|worldview|signal layer|argus|hestia"
                   r"|house brain|creierul casei|camer(?:a|as|e|ele)\b(?! roll)|osint)\b", re.I)
_CHANNEL = r"(?:web(?: hud)?(?: \(sse\))?|hud web|voice|voce|telegram|discord|slack)"
_WORD_THAT_IS_ALSO_A_CHANNEL = r"(e-?mail|sms|matrix|signal|teams)"
_JOIN = r"\s*(?:[,/+&·]|\band\b|\bor\b|\bși\b|\bsau\b)\s*(?:(?:and|or|și|sau) )?"
_IN_A_CHANNEL_LIST = re.compile(rf"\b{_CHANNEL}{_JOIN}{_WORD_THAT_IS_ALSO_A_CHANNEL}\b"
                                rf"|\b{_WORD_THAT_IS_ALSO_A_CHANNEL}{_JOIN}{_CHANNEL}\b", re.I)
_A_PLACE_TO_POST = re.compile(r"\bdiscords\b|discord (?:server|communit|members)|(?:stand|stood) up|communit"
                              r"|changelog|newsletter|reshare|→ discord", re.I)
_A_WAY_TO_REACH_NERVA = re.compile(
    r"\b(?:telegram|slack|whatsapp|voice|voce|talk\w*|reach\w*|answer\w*|repl(?:y|ies)|messages? (?:it|her|him|jarvis)"
    r"|approv\w+|\d channels|bot)\b", re.I)
_ABOUT_ANOTHER_PRODUCT = re.compile(r"\b(?:khoj|openclaw|getjarvis\.eu|omi)\b", re.I)
_ABOUT_US = re.compile(r"\b(?:nerva|jarvis|we|our|ours)\b", re.I)
_SAID_TO_BE_GONE = re.compile(r"\b(?:removed|retired) (?:on )?20\d\d-\d\d-\d\d", re.I)


def _offers_something_removed(piece: str) -> list[str]:
    """The removed channels and products *piece* offers to the reader."""
    if _SAID_TO_BE_GONE.search(piece) or (_ABOUT_ANOTHER_PRODUCT.search(piece) and not _ABOUT_US.search(piece)):
        return []
    found = [match[1].lower() for match in _GONE.finditer(piece)]
    if _A_PLACE_TO_POST.search(piece) and not _A_WAY_TO_REACH_NERVA.search(piece):
        found = [name for name in found if not name.startswith("discord")]
    if re.search(r"\bVision\b", piece):      # the agent's own role in agents.yaml
        found = [name for name in found if name != "osint"]
    return found + [(match[1] or match[2]).lower() for match in _IN_A_CHANNEL_LIST.finditer(piece)]


_NUMBERS = {"three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8, "trei": 3, "patru": 4, "cinci": 5,
            "șase": 6, "șapte": 7, "fourteen": 14, "fifteen": 15, "sixteen": 16, "seventeen": 17, "eighteen": 18,
            "șaisprezece": 16, "șaptesprezece": 17}
_NUMBER = r"\b(\d{1,3}|" + "|".join(_NUMBERS) + r")"
_AGENTS = re.compile(_NUMBER + r"[ -](?:de )?(?:(?:specialist|speciali[sz]ed|active|ai|local|different)[ -])*"
                     r"(?:agents?|agenți|agenti|specialists|specialiști)\b|\bagents \| (\d+)", re.I)
_CHANNELS = re.compile(_NUMBER + r"[ -](?:messaging )?(?:channels?|canale)\b|\bchannels \| (\d+)", re.I)
_BENCH = re.compile(r"\bbench of (\d+)|(\d+) (?:promotable )?bench\b", re.I)


def _counted(pattern: re.Pattern, piece: str) -> list[int]:
    piece = re.sub(r"\btier\)? — \d agents", "", piece)      # the roster's own headings
    found = [next(group for group in match.groups() if group) for match in pattern.finditer(piece)]
    return [int(number) if number.isdigit() else _NUMBERS[number.lower()] for number in found]


@pytest.mark.parametrize("sentence", [
    "Talking over web/voice/Telegram/Discord/ Slack/email.",
    "Where it stands: 7 channels (web HUD, voice, Telegram, Discord, Slack, email).",
    "Nerva answers you on Discord.",
    "Talk to Nerva from your community's Discord server.",
    "Approve it on Discord, then read the changelog.",
    "Channels: web, voice, Telegram and email",
    "Channels: SMS, Telegram",
    "| Companion product | WorldView | The 4D globe. |",
    "Argus watches the news for you.",
    "Topics: `voice-assistant`, `osint`",
    "Next: the house brain and camera intelligence.",
    "Unlike Khoj, Nerva also has a WhatsApp client.",
])
def test_the_check_finds_a_removed_channel_or_product(sentence):
    assert _offers_something_removed(sentence)


@pytest.mark.parametrize("sentence", [
    "Seed YouTubers + newsletters; stand up Discord; schedule the teaser arc.",
    "Discord stood up, ready to open day one.",
    "Convert the spike → Discord; open a public changelog; keep building in public.",
    "| Weekly | One real improvement | X + changelog + Discord |",
    "| When earned | Reshare community YouTube tutorials / setups | X + Discord |",
    "Communities: r/LocalLLaMA, HN, lobste.rs, relevant Discords.",
    "Stark drafts your email and reads your calendar.",
    "The support matrix is Windows 11, Linux and macOS.",
    "Khoj has Obsidian, desktop and WhatsApp clients.",
    "Vision — Deep Researcher + OSINT. Cited synthesis.",
    "House brain — removed 2026-11-25 by owner decision.",
    "Channels: web, voice and Telegram.",
])
def test_the_check_leaves_a_community_server_and_a_true_sentence_alone(sentence):
    assert _offers_something_removed(sentence) == []


@pytest.mark.parametrize("sentence, count", [
    ("17 agents. One system.", 17), ("a 17-agent cabinet", 17), ("Seventeen specialist agents", 17),
    ("17 specialists across 4 tiers", 17), ("17 agenți specialiști lucrează", 17), ("| Active agents | 18 (+ 14 bench) |", 18),
    ("16 specialized AI agents", 16),
])
def test_an_agent_count_is_read_in_every_form_the_copy_uses(sentence, count):
    assert _counted(_AGENTS, sentence) == [count]


@pytest.mark.parametrize("sentence", ["7 channels", "seven messaging channels", "a 7-channel assistant", "7 canale"])
def test_a_channel_count_is_read_in_every_form_the_copy_uses(sentence):
    assert _counted(_CHANNELS, sentence) == [7]


def test_every_marketing_folder_is_read():
    assert {"marketing/landing/index.html", "docs/marketing/ANNOUNCEMENT.md", "marketing/content/SOCIAL_SUMMARY.md",
            "marketing/content/CONTENT_CALENDAR.md", "marketing/proof/competitor-comparison.md",
            "marketing/proof/seo-landing.md", "docs/launch/reddit-posts.md"} <= set(PASTED)
    assert len(_pieces("GO_LIVE_PLAN.md")) > 40
    assert set(PASTED) >= NO_CLAIMS
    for rel in RECORDS:
        head = " ".join(_read(ROOT / rel).split()[:120])
        assert "Dated record" in head and "do not paste from it" in head, rel


@pytest.mark.parametrize("rel", CURRENT)
def test_no_current_marketing_text_offers_a_removed_channel_or_product(rel):
    assert [(found, piece[:120]) for piece in _pieces(rel) if (found := _offers_something_removed(piece))] == []


@pytest.mark.parametrize("rel", CURRENT)
def test_every_agent_and_channel_count_is_the_one_the_product_has(rel):
    wrong = []
    for pattern, true in ((_AGENTS, len(ACTIVE)), (_CHANNELS, len(_channels())), (_BENCH, len(ROSTER["bench"]))):
        wrong += [(count, piece[:120]) for piece in _pieces(rel) for count in _counted(pattern, piece) if count != true]
    assert wrong == []


def test_the_brand_book_lists_the_agents_that_are_active():
    (row,) = [piece for piece in _pieces("docs/BRAND_BOOK.md") if piece.startswith("| Individual agents")]
    listed = re.findall(r"\w+", row.split("|")[2])
    assert sorted(listed) == sorted(agent["name"] for agent in ACTIVE.values())


_TESTS = re.compile(r"(\d[\d.,]*\d)(\+?) (?:de )?(?:automated |automate |offline |backend |Python )*(?:tests|teste)\b", re.I)
_ROUTES = re.compile(r"(\d[\d.,]*\d)(\+?) (?:HTTP |API )?(?:routes|rute)\b", re.I)


_INTERFACE_TESTS = re.compile(r"(\d[\d.,]*\d)(\+?) for the interface\b", re.I)
_MOBILE_TESTS = re.compile(r"(\d[\d.,]*\d)(\+?) mobile\b", re.I)


# README.md is left out: scripts/status_sync.py writes the exact counts into it.
@pytest.mark.parametrize("rel", [rel for rel in CURRENT if rel != "README.md"])
def test_a_test_or_route_count_in_the_copy_is_a_floor_that_still_holds(rel):
    wrong = []
    tests = STATUS["tests"]
    for pattern, true in ((_TESTS, tests["backend"]), (_INTERFACE_TESTS, tests["frontend"]),
                          (_MOBILE_TESTS, tests["mobile"]), (_ROUTES, STATUS["routes"])):
        for piece in _pieces(rel):
            wrong += [piece[:120] for number, plus in pattern.findall(piece)
                      if not plus or not _is_true_floor(int(re.sub(r"\D", "", number)), true)]
    assert wrong == []


def test_the_product_sheet_states_the_interface_and_mobile_counts_the_check_reads():
    sheet = " ".join(_pieces("docs/FEATURES.md"))
    assert _INTERFACE_TESTS.search(sheet) and _MOBILE_TESTS.search(sheet)


def test_the_invite_attaches_a_picture_of_todays_product():
    """The captures of 2026-07-08 show 15 agents, the World button and real names: they are a record."""
    pack = ROOT / "marketing/alpha-testing"
    invite = _read(pack / "INVITE_MESSAGE.md")
    pictures = re.findall(r"\]\((\S+\.png)\)", invite)
    assert pictures and all((pack / picture).is_file() for picture in pictures)
    assert "screenshots/" not in invite
    (listed,) = [piece for piece in _pieces("marketing/alpha-testing/README.md") if "`screenshots/`" in piece]
    (row,) = [piece for piece in _pieces("marketing/README.md") if "`screenshots/`" in piece]
    for text in (listed, row):
        assert "2026-07-08" in text and "do not attach" in text


# What a reader may be told only together with what has to be switched on, beyond the landing page's own list.
CONDITIONS = {
    **CONDITIONAL_PROMISES,
    "the nightly pass is part of living memory": (
        r"nightly|(?:every|each) night|noapte", r"opt-in|switch(?:ed)? .{0,20}on|\bpornești\b"),
    "o modificare se vede doar cu o cheie": (r"nu-l poate rescrie|devine detectabil", r"NERVA_AUDIT_KEY"),
}
# Untrue however it is said: Frigga is kept from cloud models, not from the network; an approval on the phone
# is two taps; no share of the work was ever measured; 1.0 is out.
NEVER_SAID = {
    "the family agent and the internet": (
        r"never touch\w* the (?:internet|cloud)|nu atinge niciodată|zero network|never make network"),
    "one tap": r"\bone-tap\b",
    "a share of the work": r"\b(?:99|80) ?% of (?:\w+ )?tasks|\b(?:the|for) (?:daily |hard |heavy )?(?:99|80|20|1) ?%",
    "a version before 1.0": r"\bpre-1\.0\b|\bv0\.11|road to 1\.0|până la 1\.0|inainte de 1\.0",
    "an old licence": r"Python, MIT\b|\bMIT[- ]licen[cs]ed",
    "an install that runs the test suite": r"(?:runs?|running) (?:the|its own) (?:test )?suite",
}


@pytest.mark.parametrize("rel", CLAIMS)
def test_a_text_that_is_pasted_says_what_has_to_be_switched_on(rel):
    pieces = _pieces(rel)
    unsaid = [(promise, piece[:160]) for promise, (wanted, condition) in CONDITIONS.items() for piece in pieces
              if re.search(wanted, piece, re.I) and not re.search(condition, piece, re.I)]
    assert unsaid == []


@pytest.mark.parametrize("rel", CLAIMS)
def test_a_text_that_is_pasted_makes_no_claim_known_to_be_untrue(rel):
    pieces = _pieces(rel)
    untrue = [(claim, piece[:160]) for claim, words in NEVER_SAID.items() for piece in pieces
              if re.search(words, piece)]
    untrue += [("asks less", piece[:160]) for piece in pieces
               if FEWER_QUESTIONS.search(piece) or re.search(r"nu te mai întreb", piece)]
    assert untrue == []


_SCREEN_QUESTION = re.compile(r"\bscreen[- ](?:reflex|question)\b|\bask\w* about (?:your|the) screen|\bquestions? about (?:your|the) screen", re.I)
_CAPTURE_OR_KEY_MISSING = re.compile(
    r"screen[- ](?:grab|capture)[^.;|]*(?:gated|left|pending|missing|remain|permission|wiring)"
    r"|(?:remain|left|pending|missing|gated)[^.;|]*screen[- ](?:grab|capture)"
    r"|screen reflex(?: */ *| and )connectors\b[^.;|]*(?:cores? built|pending)"
    r"|\b(?:a|no|the) (?:key|hotkey)\b(?![^.;|]*(?:outside the browser|every program))[^.;|]*(?:missing|left|pending|gated)", re.I)


def _screen_key() -> str:
    """The default key of the screen question, as displayChord in shortcuts.ts writes it on Windows and Linux."""
    chord, = re.findall(r"id: 'session\.screen'[^}]*chord: '([^']+)'", _read(ROOT / "frontend/src/shortcuts.ts"))
    return "+".join({"mod": "Ctrl"}.get(part, part.capitalize()) for part in chord.split("+"))


def test_what_is_said_about_the_screen_question_names_its_key_and_calls_nothing_missing_that_is_there():
    key, spoken = _screen_key(), {}
    for rel in CURRENT:
        for piece in _pieces(rel):
            # The row about another product, and its column in a table, say nothing about Nerva.
            if _SCREEN_QUESTION.search(piece) and not (piece.startswith("|") and "getjarvis.eu |" in piece[:20]):
                spoken.setdefault(rel, []).append(piece)
    assert {"marketing/proof/competitor-comparison.md", "marketing/proof/seo-landing.md"} <= set(spoken)
    for rel, pieces in spoken.items():
        for piece in pieces:
            assert key in piece, (rel, piece[:200])
            assert not _CAPTURE_OR_KEY_MISSING.search(piece), (rel, _CAPTURE_OR_KEY_MISSING.search(piece)[0])


@pytest.mark.parametrize("sentence", [
    "screen-grab + hotkey owner-gated",
    "what remains is host wiring (screen-capture permission, OAuth setup)",
    "screen capture and OAuth are the wiring that is left.",
    "The screen reflex and connectors have cores built, host wiring pending",
    'Screen reflex / connectors = "core built, host wiring pending,"',
    "The hotkey is still missing.",
])
def test_each_of_the_old_sentences_about_the_screen_question_is_found(sentence):
    assert _CAPTURE_OR_KEY_MISSING.search(sentence)


COMPARISON = "marketing/proof/competitor-comparison.md"
CHECKED = "2026-07-11"


def _tables(text: str) -> list[list[list[str]]]:
    blocks = re.findall(r"(?m)(?:^\|.*\n)+", text)
    return [[[re.sub(r"[*]", "", cell).strip() for cell in line.strip().strip("|").split("|")]
             for line in block.splitlines() if not re.match(r"^\|[\s:|-]+\|$", line)] for block in blocks]


def test_the_comparison_sheet_says_which_outside_facts_were_last_checked_and_when():
    sheet = _read(ROOT / COMPARISON)
    before, after = sheet.split(f"\n## Outside facts last checked on {CHECKED}\n")
    listed, after = after.split("\n## ", 1)
    ((head, *facts),) = _tables(listed)
    assert head == ["Product", "What this sheet says about it", "Read in"]
    said = {product: fact for product, fact, _source in facts}
    comparisons = _tables(before + after)
    assert len(comparisons) == 2
    for header, *rows in comparisons:
        for column, product in enumerate(header[1:], 1):
            if product == "Nerva":
                continue
            assert product in said, f"{product} is compared, and no dated line says what was checked"
            for row in rows:
                for figure in re.findall(r"\$[\d–]+|\d+\+|\d+ requests a week", row[column]):
                    assert figure in said[product], (product, figure)
    # The products the prose compares with are listed too.
    assert {name for name in ("OpenClaw", "Khoj", "Omi", "getjarvis.eu", "Amazon Bee") if name in before + after} <= set(said)
    for product, _fact, source in facts:
        ((day, target),) = re.findall(r"^\[note of (\S+)\]\((\S+)\)$", source)
        note = (ROOT / COMPARISON).parent / target
        assert note.name.startswith(day) and day < CHECKED, source
        assert product.split("/")[0] in _read(note), (product, source)


def test_a_line_about_another_product_carries_the_date_of_its_check_when_it_is_copied():
    """The tables, the superlative and the answers are copied without the rest of the sheet."""
    sheet = _read(ROOT / COMPARISON)
    for part in ("## The one-sentence position", "## Head-to-head", "## The wider field"):
        section = sheet.split(part)[1].split("\n## ")[0]
        assert f"last checked on {CHECKED}" in re.sub(r"\s+", " ", section), part
    fact = r"infostealer|their cloud, holding|is cloud SaaS|ships without"
    answers = [piece for rel in (COMPARISON, "marketing/proof/seo-landing.md") for piece in _pieces(rel)
               if re.search(fact, piece) and not piece.startswith("|")]
    assert len(answers) >= 3
    assert [piece for piece in answers if CHECKED not in piece] == []
