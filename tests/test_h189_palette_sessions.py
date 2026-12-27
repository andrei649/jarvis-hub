"""H189 - what the Ctrl K palette asks the hub: the sessions a typed or pasted text could mean.

The store is a real one and the question goes through the real route; the palette's side is
frontend/src/nav/entity-search.test.tsx.
"""
from __future__ import annotations

import pytest

from tests.h058_access_fixture import user_tier_allowed  # noqa: F401 - fixture
from tests.test_h141_prune_selected import GUEST, OWNER, hub  # noqa: F401 - fixture
from tests.test_h440_review3 import _continue


def _ask(hub, text, **more):  # noqa: F811
    return hub.http.post("/sessions/resolve", headers=OWNER, json={"selector": text, "suggest": True, **more})


def _ids(hub, text):  # noqa: F811
    answer = _ask(hub, text)
    assert answer.status_code == 200, answer.text
    assert answer.headers["cache-control"] == "no-store"
    return [row["session_id"] for row in answer.json()["sessions"]]


@pytest.fixture
async def store(hub):  # noqa: F811
    for sid, title, days in (("old-atlas", "Atlas", 400), ("s-budget", "Budget for the Atlas trip", 3),
                             ("s-start", "Atlas maps", 90), ("s-meeting", "Ședință cu echipa Încredere", 200),
                             ("s-other", "Groceries", 1)):
        await hub.chat(sid, f"words of {sid}", title=title, days_old=days)
    await hub.chat("s-kept", "x", title="Atlas of 2024", days_old=500, archived=True)
    return hub


async def test_a_title_is_found_in_the_whole_store_best_match_first_whatever_accents_and_order(store):
    assert _ids(store, "atlas") == ["old-atlas", "s-start", "s-kept", "s-budget"]
    assert _ids(store, "trip  ATLAS") == ["s-budget"]
    assert _ids(store, "sedinta incred") == ["s-meeting"]
    assert _ids(store, "at") == ["s-start", "old-atlas", "s-kept", "s-budget"], "a short word only starts a word"
    assert _ids(store, "la") == [] and _ids(store, "nothing like it") == [] and _ids(store, "%") == []
    row = next(row for row in _ask(store, "atlas").json()["sessions"] if row["session_id"] == "s-kept")
    assert row["archived"] is True and row["session_instance"] and row["last_activity"].startswith("20")


async def test_a_pasted_id_is_found_and_the_answer_says_how_many_it_left_out(store):
    assert _ids(store, " old-atlas ") == ["old-atlas"]
    assert _ids(store, "s-meetin") == ["s-meeting"], "eight characters of the start are enough"
    assert _ids(store, "s-meeti") == [], "fewer are not an id"
    for n in range(60):
        await store.chat(f"many-{n:02d}", "", title=f"Copy {n:02d}", days_old=n + 1)
    body = _ask(store, "copy").json()
    assert body["total"] == 60 and [r["session_id"] for r in body["sessions"]] == [f"many-{n:02d}" for n in range(50)]


async def test_the_name_of_an_earlier_part_leads_to_where_the_conversation_now_is(store):
    part = _continue(store.cp, "s-budget")
    assert store.cp.rename_session(part, "Lisbon in May")
    row, = _ask(store, "budget").json()["sessions"]
    assert (row["session_id"], row["title"], row["names"]) == (part, "Lisbon in May", ["Budget for the Atlas trip"])
    assert _ids(store, "s-budget") == ["s-budget"], "its own id still names the earlier part"


async def test_a_visitors_conversation_is_found_by_its_whole_id_only(store, monkeypatch):
    from agents.core import session_selectors

    rows = session_selectors._rows

    def marked(checkpoints, **kw):
        found = rows(checkpoints, **kw)
        found.by_id["s-start"]["strangers"] = True
        return found

    monkeypatch.setattr(session_selectors, "_rows", marked)
    assert "s-start" not in _ids(store, "atlas maps") and _ids(store, "s-start") == ["s-start"]


async def test_only_the_owner_may_ask_and_a_bad_question_is_refused(store):
    asked = store.http.post("/sessions/resolve", headers=GUEST, json={"selector": "atlas", "suggest": True})
    assert asked.status_code in (401, 403) and "atlas" not in asked.text.lower()
    for text in ("", "   ", "x" * 129):
        assert _ask(store, text).status_code == 400
    assert _ask(store, "atlas", nonsense=1).status_code == 422
    # without `suggest` the route still opens exactly one, or says which it could be
    plain = store.http.post("/sessions/resolve", headers=OWNER, json={"selector": "old-atlas"})
    assert plain.status_code == 200 and plain.json()["session_id"] == "old-atlas"
