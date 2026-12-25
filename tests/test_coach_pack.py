"""0.43 — Learning Coach pack: SM-2 spaced repetition, session builder, curriculum planner."""

import json
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from agents.core import coach
from agents.core.routers import coach as coach_routes
from agents.core.routers._deps import user_guard


# ── SM-2 spaced repetition ────────────────────────────────────────────────────
def test_first_successful_review_is_one_day():
    out = coach.review({"id": "a"}, quality=5, now_day=10)
    assert out["repetitions"] == 1 and out["interval"] == 1
    assert out["due_day"] == 11 and out["lapsed"] is False
    assert out["ease"] >= 2.5  # a perfect grade nudges ease up


def test_second_review_is_six_days_then_scales_by_ease():
    c = coach.review({"id": "a"}, 5, now_day=0)      # reps=1, interval=1
    c = coach.review(c, 4, now_day=1)                 # reps=2, interval=6
    assert c["repetitions"] == 2 and c["interval"] == 6
    c2 = coach.review(c, 4, now_day=7)                # reps=3, interval=round(6*ease)
    assert c2["repetitions"] == 3 and c2["interval"] == round(6 * c["ease"])


def test_lapse_resets_and_floors_ease():
    c = coach.review({"id": "a", "repetitions": 5, "interval": 40, "ease": 1.3}, quality=1, now_day=3)
    assert c["repetitions"] == 0 and c["interval"] == 1 and c["lapsed"] is True
    assert c["ease"] == 1.3  # never drops below the SM-2 floor


def test_review_does_not_mutate_input():
    original = {"id": "a", "repetitions": 2, "interval": 6, "ease": 2.5}
    coach.review(original, 5, now_day=0)
    assert original == {"id": "a", "repetitions": 2, "interval": 6, "ease": 2.5}


# ── session builder ───────────────────────────────────────────────────────────
def test_build_session_splits_due_and_new_with_honest_counts():
    cards = [
        {"id": "due1", "repetitions": 2, "due_day": 5},
        {"id": "due2", "repetitions": 1, "due_day": 9},     # not yet due at now_day=8
        {"id": "new1"}, {"id": "new2"}, {"id": "new3"},
    ]
    s = coach.build_session(cards, now_day=8, new_limit=2)
    assert [c["id"] for c in s["due"]] == ["due1"]
    assert [c["id"] for c in s["new"]] == ["new1", "new2"]   # capped at new_limit
    assert s["counts"] == {"due_total": 1, "due_selected": 1,
                           "new_total": 3, "new_selected": 2, "deferred": 1}


def test_never_reviewed_card_is_treated_as_new_not_due():
    s = coach.build_session([{"id": "x"}], now_day=0, new_limit=0)
    assert s["new"] == [] and s["counts"]["new_total"] == 1   # deferred by the cap, not lost


# ── curriculum planner ────────────────────────────────────────────────────────
def test_curriculum_orders_by_prereqs_and_splits():
    topics = [
        {"id": "c", "prereqs": ["b"]},
        {"id": "b", "prereqs": ["a"]},
        {"id": "a"},
        {"id": "d", "prereqs": ["a"]},
    ]
    out = coach.plan_curriculum(topics, per_session=2)
    order = [t["id"] for t in out["order"]]
    assert order.index("a") < order.index("b") < order.index("c")
    assert order.index("a") < order.index("d")
    assert out["session_count"] == 2 and len(out["sessions"][0]) == 2


def test_curriculum_reports_cycles_and_unknown_prereqs_honestly():
    topics = [
        {"id": "x", "prereqs": ["y"]},
        {"id": "y", "prereqs": ["x"]},         # cycle
        {"id": "z", "prereqs": ["ghost"]},     # unknown prereq
    ]
    out = coach.plan_curriculum(topics)
    assert set(out["cycles"]) == {"x", "y"}                 # surfaced, not dropped
    assert {"topic": "z", "missing_prereq": "ghost"} in out["unknown_prereqs"]
    assert {t["id"] for t in out["order"]} == {"x", "y", "z"}  # every topic still planned


# ── cards with a question and an answer ───────────────────────────────────────
FLOW = json.loads((Path(__file__).parent / "fixtures" / "coach_deck_transfer.json").read_text(encoding="utf-8"))


@pytest.fixture(scope="module")
def client():
    app = FastAPI()
    app.include_router(coach_routes.router)
    app.dependency_overrides[user_guard] = lambda: None
    return TestClient(app)


def test_a_fact_becomes_a_card_whose_typed_answers_set_the_next_due_date(client):
    """The answers recorded here are what ``coach.test.tsx`` replays to the panel, which then
    moves the deck to a fresh browser and compares the due date."""
    made = client.post("/api/coach/card", json={"fact": FLOW["fact"]})
    assert made.status_code == 200 and made.json() == FLOW["made"]
    card = made.json()["card"]
    for step in FLOW["reviews"]:
        got = client.post("/api/coach/answer", json={
            "card": card, "answer": step["typed"], "now_day": step["now_day"]})
        assert got.status_code == 200 and got.json() == step["response"]
        card = got.json()["card"]
    # The grade is the one the owner could have given by hand: the same schedule follows.
    by_hand = FLOW["made"]["card"]
    for step in FLOW["reviews"]:
        by_hand = client.post("/api/coach/review", json={
            "card": by_hand, "quality": step["response"]["quality"], "now_day": step["now_day"]}).json()
    assert by_hand == card and card["due_day"] == 20007
    # The moved card is due on that day and not before.
    for day, due in ((20006, 0), (20007, 1)):
        session = client.post("/api/coach/session", json={"cards": [card], "now_day": day}).json()
        assert session["counts"]["due_total"] == due


@pytest.mark.parametrize("fact,answer,question,expected", [
    ("Water boils at 100 °C at sea level.", "100 °C", "Water boils at ____ at sea level.", "100 °C"),
    ("Paris is Paris, not parishes", "paris", "____ is ____, not parishes", "Paris"),
    ("Mitochondrion: the powerhouse of the cell", "", "Mitochondrion: ____", "the powerhouse of the cell"),
    ("Capitala României este București.", "", "Capitala României este ____", "București"),
])
def test_a_fact_is_blanked_at_the_answer(client, fact, answer, question, expected):
    card = client.post("/api/coach/card", json={"fact": fact, "answer": answer}).json()["card"]
    assert (card["question"], card["answer"]) == (question, expected)
    assert expected not in card["id"]


@pytest.mark.parametrize("fact,answer,why", [
    ("Water boils at 100 degrees", "", "type the part to ask for"),
    ("Water boils at 100 degrees", "212", "does not contain"),
    ("Paris", "Paris", "nothing is left"),
    ("Who is Ada Lovelace?", "", "a question, not a fact"),
    ("   ", "", "no fact"),
])
def test_a_fact_that_gives_no_card_is_refused_with_the_way_out(client, fact, answer, why):
    refused = client.post("/api/coach/card", json={"fact": fact, "answer": answer})
    assert refused.status_code == 400 and why in refused.json()["detail"]


@pytest.mark.parametrize("expected,typed,quality,verdict", [
    ("Canberra", "  CANBERRA! ", 5, "correct"),
    ("Canberra", "it is Canberra", 5, "correct"),
    ("București", "Bucuresti", 4, "almost"),          # accents
    ("Canberra", "Camberra", 4, "almost"),            # one letter
    ("Canberra", "Canebrra", 4, "almost"),            # two letters swapped
    ("the powerhouse of the cell", "powerhouse", 2, "partly"),
    ("hypertension", "hypotension", 1, "wrong"),      # close spelling, another word
    ("Paris", "not Paris", 2, "partly"),
    ("not flammable", "flammable", 2, "partly"),
    ("1914", "1915", 1, "wrong"),
    ("10000000", "10000001", 1, "wrong"),
    ("-5", "5", 2, "partly"),
    ("3.14", "314", 1, "wrong"),
    ("C++", "C", 2, "partly"),
    ("A", "a", 5, "correct"),
    ("東京", "京都", 1, "wrong"),
    # A one-letter name is not an article: another key, another blood group.
    ("E minor", "A minor", 2, "partly"),
    ("E minor", "it is e minor", 5, "correct"),
    ("O negative", "A negative", 2, "partly"),
    ("O negative", "negative", 2, "partly"),
    ("IT security", "security", 2, "partly"),
    ("a mammal", "mammal", 5, "correct"),
    ("mammal", "a mammal", 5, "correct"),
    ("the powerhouse", "a powerhouse", 5, "correct"),
    # A sign or an exponent changes the answer.
    ("≤ 5", "≥ 5", 2, "partly"),
    ("√2", "2", 2, "partly"),
    ("±5", "5", 2, "partly"),
    ("∞", "0", 1, "wrong"),
    ("10²", "102", 1, "wrong"),
    ("H₂O", "H2O", 4, "almost"),
    # A mark that is a letter's vowel or consonant is not an accent.
    ("की", "का", 1, "wrong"),
    ("か", "が", 1, "wrong"),
    ("Canberra", "  ", 0, "no answer"),
    ("Canberra", "?!", 0, "no answer"),
])
def test_a_typed_answer_is_graded_on_the_0_to_5_scale(client, expected, typed, quality, verdict):
    got = client.post("/api/coach/answer", json={
        "card": {"id": "x", "answer": expected}, "answer": typed, "now_day": 10}).json()
    assert (got["quality"], got["verdict"], got["expected"]) == (quality, verdict, expected)
    assert got["card"]["last_quality"] == quality and got["card"]["due_day"] == 11


def test_a_card_that_cannot_be_graded_is_refused_not_scheduled(client):
    for card in ({"id": "old", "label": "no answer kept"}, {"id": "x", "answer": "?"},
                 {"id": "x", "answer": ["Canberra"]}, {"id": "x", "answer": "a" * 1001},
                 {"id": "x", "answer": "a", "ease": "often"}, {"id": "x", "answer": "a", "interval": None}):
        refused = client.post("/api/coach/answer", json={"card": card, "answer": "a"})
        assert refused.status_code == 400 and refused.json()["detail"], card
    assert client.post("/api/coach/answer", json={"card": {}, "answer": "a" * 1001}).status_code == 422
