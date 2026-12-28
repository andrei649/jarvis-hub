"""The learning loop's state is readable: whether it is on, when it last reviewed a turn, and
why the last one was not reviewed (no local model, the daily limit, an answer cut off, …).

Driven through the real turn bookkeeping, reviewer, settings store and routes of the H443 hub;
only the local model's transport is a double. The second half checks that the phone guide names
the HTTPS steps the composer's microphone message points at.
"""

from __future__ import annotations

import asyncio
import re
import time
from datetime import date
from pathlib import Path
from types import SimpleNamespace

import pytest

from agents.core import estop
from agents.core.learning import background_review as br
from tests.test_h443_review_loop import (  # noqa: F401 — `hub` is the fixture
    ADMIN,
    CHAT_MODEL,
    GUEST_WEB,
    OWNER_WEB,
    _end_turn,
    _reply,
    _set,
    _turn_context,
    hub,
)

ROOT = Path(__file__).resolve().parent.parent
CUT_OFF = '{"user_facts": ["prefers gre'


class _NoLocalModel:
    """The router's fail-closed local property, with nothing behind it."""

    active_model = CHAT_MODEL

    @property
    def local_backend(self):
        raise RuntimeError("no local backend")


def _panel(hub):
    """What the Self-improvement panel is given about the learning loop."""
    reply = hub.client.get("/api/self-improvement/status", headers=ADMIN)
    assert reply.status_code == 200, reply.text
    return reply.json()["cognition"]


def _review(hub):
    """What the Cognition panel is given."""
    reply = hub.client.get("/api/cognition/learning", headers=ADMIN)
    assert reply.status_code == 200, reply.text
    return reply.json()["review"]


async def test_a_loop_that_is_on_and_has_reviewed_nothing_says_so(hub):
    assert _panel(hub) == {"enabled": True, "review_enabled": True, "available": True, "reviews_today": 0,
                           "cut_offs_today": 0, "daily_budget": 20, "last_review_at": None, "last_review": None}


@pytest.mark.parametrize("off,shown", [("cognition.enabled", (False, False)),
                                       ("cognition.review_enabled", (True, False))])
async def test_the_status_says_which_switch_keeps_the_loop_off(hub, off, shown):
    _set(hub, off, False)
    await _end_turn(hub, "tea", "Noted.")
    state = _panel(hub)
    assert (state["enabled"], state["review_enabled"]) == shown
    assert state["last_review"] is None and state["reviews_today"] == 0


def test_the_loop_reads_on_as_soon_as_the_bundle_has_answered(hub):
    _set(hub, "cognition.enabled", False)
    assert hub.client.post("/api/self-improvement/enable", headers=ADMIN).status_code == 200
    assert _panel(hub)["review_enabled"] is True


async def test_a_review_that_ran_says_when_and_how_much_it_kept_and_no_fact(hub):
    before = time.time()
    hub.model.replies.append(_reply(user=["prefers green tea"]))
    await _end_turn(hub, "I only drink green tea", "Noted.")
    reply = hub.client.get("/api/self-improvement/status", headers=ADMIN)
    state = reply.json()["cognition"]
    assert state["last_review"]["ran"] is True and state["last_review"]["reason"] == ""
    assert state["last_review"]["kept"] == 1 and state["last_review"]["trigger"] == "turn"
    assert before <= state["last_review_at"] == state["last_review"]["ts"] <= time.time()
    assert state["reviews_today"] == 1 and "green tea" not in reply.text


async def test_with_no_local_model_both_screens_are_told_why_and_when(hub):
    await _end_turn(hub, "first", "Noted.")
    reviewed = _panel(hub)["last_review_at"]
    hub.orch.llm_router = _NoLocalModel()
    before = time.time()
    await _end_turn(hub, "tea", "Noted.")
    for state in (_panel(hub), _review(hub)):
        outcome = state.get("last_review") or state["last_outcome"]
        assert (outcome["ran"], outcome["reason"]) == (False, "llm_error") and outcome["ts"] >= before
        assert state["last_review_at"] == reviewed            # the last one that did run is not lost


@pytest.mark.parametrize("budget,turns,reason,today", [(1, 2, "daily_budget", 1), (0, 1, "reviews_off", 0)])
async def test_a_turn_past_the_daily_limit_says_the_limit_stopped_it(hub, budget, turns, reason, today):
    _set(hub, "learning.review_daily_budget", budget)
    for n in range(turns):
        await _end_turn(hub, f"turn {n}", "Noted.")
    assert len(hub.model.prompts) == today
    for state in (_panel(hub), _review(hub)):
        assert (state["reviews_today"], state["daily_budget"]) == (today, budget)
        assert (state.get("last_review") or state["last_outcome"])["reason"] == reason


async def test_an_answer_cut_off_is_named_also_once_it_has_used_up_the_day(hub):
    _set(hub, "learning.review_daily_budget", 1)
    hub.model.replies.append(CUT_OFF)
    await _end_turn(hub, "tea", "Noted.")
    assert _panel(hub)["last_review"]["reason"] == "review_unparsed" and _panel(hub)["cut_offs_today"] == 1
    await _end_turn(hub, "more tea", "Noted.")
    assert _panel(hub)["last_review"]["reason"] == "daily_budget_cut_off"


async def test_a_message_that_stopped_the_review_is_named(hub):
    hub.model.gate = asyncio.Event()
    await _end_turn(hub, "one", "Noted.", wait=False)
    while not hub.model.prompts:
        await asyncio.sleep(0.005)
    await hub.orch.cancel_background_review("web-1")          # what the next message does first
    assert _panel(hub)["last_review"]["reason"] == "superseded" and _panel(hub)["reviews_today"] == 0


@pytest.mark.parametrize("steps", [0, 1, 2])
async def test_a_message_that_stopped_the_review_before_the_model_was_asked_is_named_too(hub, steps):
    await _end_turn(hub, "one", "Noted.")
    ran = _panel(hub)["last_review"]
    assert ran["ran"] is True and len(hub.model.prompts) == 1
    await _end_turn(hub, "two", "Noted.", wait=False)
    for _ in range(steps):
        await asyncio.sleep(0)
    assert await hub.orch.cancel_background_review("web-1") is True and len(hub.model.prompts) == 1
    state = _panel(hub)
    assert (state["last_review"]["ran"], state["last_review"]["reason"]) == (False, "superseded")
    assert state["last_review_at"] == ran["ts"] and state["reviews_today"] == 1


async def test_a_review_that_kept_its_facts_is_not_called_stopped(hub, monkeypatch):
    """Cancelled after the pass, while its summary is saved: it did run."""
    waits = asyncio.Event()

    async def slow():
        waits.set()
        await asyncio.sleep(30)

    monkeypatch.setattr(hub.orch, "_save_review_notices", slow)
    hub.model.replies.append(_reply(user=["prefers green tea"]))
    await _end_turn(hub, "I only drink green tea", "Noted.", wait=False)
    await asyncio.wait_for(waits.wait(), 10)
    assert await hub.orch.cancel_background_review("web-1") is True
    assert _panel(hub)["last_review"]["ran"] is True


@pytest.mark.parametrize("reason", ["images", "imported"])
async def test_a_conversation_that_is_never_reviewed_is_named(hub, monkeypatch, reason):
    conversation = hub.orch.memory.conversation
    if reason == "imported":
        monkeypatch.setitem(conversation.foreign_origins, "web-1", object())
    else:
        monkeypatch.setitem(conversation.sessions, "web-1", [SimpleNamespace(media=["photo"])])
    await _end_turn(hub, "a guest's word", "Noted.", principal=GUEST_WEB)
    assert _panel(hub)["last_review"] is None
    assert await _end_turn(hub, "tea", "Noted.") is None and not hub.model.prompts
    assert _panel(hub)["last_review"]["reason"] == reason


async def test_a_reply_that_was_an_error_message_is_named(hub):
    """With no model at all the reply itself is the hub's error text: there is nothing to review."""
    await _end_turn(hub, "tea", "[Error: no model is loaded]")
    assert not hub.model.prompts and _panel(hub)["last_review"]["reason"] == "reply_failed"


@pytest.mark.parametrize("key,value,reason", [("autonomy.mode", "off", "approvals_off"),
                                              ("learning.review_tools", [], "no_tools")])
async def test_a_setting_that_pauses_the_loop_is_named(hub, key, value, reason):
    _set(hub, key, value)
    await _end_turn(hub, "tea", "Noted.")
    assert not hub.model.prompts and _panel(hub)["last_review"]["reason"] == reason


async def test_the_emergency_stop_is_named(hub):
    estop.engage(reason="test")
    await _end_turn(hub, "tea", "Noted.")
    assert not hub.model.prompts and _panel(hub)["last_review"]["reason"] == "paused"


async def test_a_guest_turn_and_a_turn_that_only_waits_its_turn_leave_the_state_as_it_was(hub):
    hub.orch.llm_router, router = _NoLocalModel(), hub.orch.llm_router
    await _end_turn(hub, "tea", "Noted.")
    state = _panel(hub)
    hub.orch.llm_router = router
    await _end_turn(hub, "hello", "[Error: no model]", principal=GUEST_WEB, session="web-guest")
    _set(hub, "learning.review_cadence", "every_n_turns")
    await _end_turn(hub, "one", "Noted.")                     # counted toward the next pass, not refused
    assert not hub.model.prompts and _panel(hub) == state and state["last_review"]["reason"] == "llm_error"


async def test_yesterdays_count_is_not_shown_as_todays(hub, monkeypatch):
    await _end_turn(hub, "tea", "Noted.")
    assert _panel(hub)["reviews_today"] == 1

    class _Tomorrow(date):
        @classmethod
        def today(cls):
            return cls(2999, 1, 1)

    monkeypatch.setattr(br, "date", _Tomorrow)
    assert (_panel(hub)["reviews_today"], _review(hub)["reviews_today"]) == (0, 0)
    assert _panel(hub)["last_review"]["ran"] is True


async def test_a_review_the_owner_asked_for_is_told_apart(hub):
    with _turn_context(OWNER_WEB, "web", "web-1"):
        scope = hub.orch._review_scope("web", "web-1")
    assert (await hub.orch.reviewer.run_on_demand("user: I drink tea", scope=scope))["ran"] is True
    assert _panel(hub)["last_review"]["trigger"] == "refine"


def test_a_hub_without_its_cognition_says_unavailable_not_off_by_choice(hub, monkeypatch):
    monkeypatch.setattr(hub.orch, "cognition", None)
    assert _panel(hub) == {"enabled": False, "review_enabled": False, "available": False}


# ── the phone guide ─────────────────────────────────────────────────────────

def test_the_place_the_microphone_message_names_holds_the_https_steps():
    strings = (ROOT / "frontend/src/home/talk/strings.ts").read_text(encoding="utf-8")
    named = re.findall(r"voiceNeedsHttps: '([^']*)'", strings)
    assert len(named) == 2 and all("HTTPS" in text and "docs/PHONE_ACCESS.md" in text for text in named)
    guide = (ROOT / "docs/PHONE_ACCESS.md").read_text(encoding="utf-8")
    browser_step = guide.split("**Browser:**", 1)[1].split("**Mobile app**", 1)[0]
    assert "microphone" in browser_step and "(#https-for-the-microphone)" in browser_step
    section = guide.split("## HTTPS for the microphone\n", 1)[1].split("\n## ", 1)[0]
    for needed in ("tailscale serve", "tls internal", "JARVIS_ALLOWED_HOSTS", "JARVIS_TRUSTED_PROXIES", "JARVIS_USER_TOKEN"):
        assert needed in section, needed


PHONE_PAGES = ("docs/PHONE_ACCESS.md", "docs/MANUAL_TESTING.md", "docs/test-manual/13-scenarios-and-chaos.md")
# A device other than the hub's computer never sees the browser's prompt: frontend/src/api/client.ts opens the sign-in
# screen there. "the prompt" of a chat turn is another word, so only one that asks for the token counts.
_TOKEN_PROMPT = re.compile(r"\btoken\b[^.;|]*\bat the (?:browser )?prompt\b|\bprompt(?:s|ed)?\b(?: \w+){0,3} for (?:the |its |your )?"
                           r"`?(?:X-User-Token|(?:user |guest )?token)|\b401\b[^.;|]*\bprompts?\b", re.I)
# On the hub's computer the token is asked for as well, as long as one is set (agents/web.py _authorize_user).
_NO_TOKEN_ON_LOCALHOST = re.compile(r"not required (?:from|on) localhost|(?<!non-)localhost[^.;|]*\b(?:with(?:out)? (?:no |a |the |any )?token"
                                    r"|needs? no token|no token (?:is )?(?:needed|required)|is exempt)", re.I)


def _sent_wrong(text: str) -> list[str]:
    """The sentences of *text* that say either; one that names an unset token is about another case."""
    said = re.split(r"(?<=[.;|])\s", " ".join(text.replace("*", "").split()))
    return [line for line in said if _TOKEN_PROMPT.search(line)
            or (_NO_TOKEN_ON_LOCALHOST.search(line) and not re.search(r"\bunset\b|\bno `?JARVIS_USER_TOKEN", line))]


def test_the_browser_step_names_the_buttons_that_the_sign_in_screen_draws():
    screen = (ROOT / "frontend/src/owner-sign-in.tsx").read_text(encoding="utf-8")
    choose, = re.findall(r"choose\('guest'\)\} style=\{link\}>([^<{]+)</button>", screen)
    use, = re.findall(r"guest \? '([^']+)' : 'SIGN IN'", screen)
    guide = (ROOT / "docs/PHONE_ACCESS.md").read_text(encoding="utf-8")
    step = " ".join(guide.split("**Browser:**", 1)[1].split("**Mobile app**", 1)[0].split())
    assert step.index("sign-in screen") < step.index(f"**{choose}**") < step.index(f"**{use}**")
    row = next(line for line in (ROOT / PHONE_PAGES[2]).read_text(encoding="utf-8").splitlines() if "| JRN-061 |" in line)
    checklist = (ROOT / PHONE_PAGES[1]).read_text(encoding="utf-8").split("**User-guarded endpoints (HF-1)**")[1].split("\n- [ ]")[0]
    for text in (row, " ".join(checklist.split())):
        assert f"**{choose}**" in text and f"**{use}**" in text


@pytest.mark.parametrize("page", PHONE_PAGES)
def test_no_page_sends_a_phone_to_a_prompt_or_frees_localhost_from_a_token_that_is_set(page):
    assert _sent_wrong((ROOT / page).read_text(encoding="utf-8")) == []


@pytest.mark.parametrize("sentence", [
    "The first 401 prompts once for\n`X-User-Token`; the HUD remembers it.",
    "The token can stay; with a loopback bind it is simply not required from localhost.",
    "Open the HUD from the phone, enter the token at the prompt, and confirm chat works.",
    "Localhost still works with no token.",
    "| JRN-061 | User token | Enter the user token at the prompt; send a chat turn |",
])
def test_each_of_the_sentences_that_were_wrong_is_found(sentence):
    assert _sent_wrong(sentence)


def test_the_link_beside_the_message_opens_that_section_in_the_hub(hub):
    link = (ROOT / "frontend/src/mic-secure.ts").read_text(encoding="utf-8")
    slug, anchor = re.search(r"/v2/console/docs\?doc=([a-z-]+)#([a-z-]+)'", link).groups()
    listed = {doc["slug"]: doc for doc in hub.client.get("/api/help/docs", headers=ADMIN).json()["docs"]}
    assert anchor in [section["anchor"] for section in listed[slug]["sections"]]


def test_the_phone_check_sheet_has_ten_lines_the_owner_can_fill_in():
    text = (ROOT / "docs/MANUAL_TESTING.md").read_text(encoding="utf-8")
    sheet = text.split("### Physical phone check sheet", 1)[1].split("\n---", 1)[0]
    rows = re.findall(r"^\| (\d+) \|.*\|$", sheet, re.M)
    assert rows == [str(n) for n in range(1, 11)]
    assert all(row.rstrip().endswith("| ☐ |") or row.rstrip().endswith("| |")
               for row in sheet.splitlines() if re.match(r"\| \d+ \|", row))
