"""H403 — the owner learns that a background review finished without sending another message.

Real orchestrator, review and app; only the model's answers are given (tests/test_h443_review_loop.py)."""

import sys
import time
from pathlib import Path

import pytest

repo_root = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(repo_root))
sys.path.insert(0, str(repo_root / "agents"))

from agents.core.learning.review_policy import ReviewNoticeStore  # noqa: E402
from tests.test_h443_review_loop import (  # noqa: E402,F401
    ADMIN,
    OWNER_WEB,
    _end_turn,
    _notices,
    _reply,
    _set,
    hub,
)

URL = "/api/learning/review-notices"
LINE = "Background review: User profile updated (+1) (conversation web-1)"


@pytest.fixture
def kept(hub):  # noqa: F811
    """The hub keeps its waiting summaries on disk, and ``start()`` is the hub starting again."""
    def start():
        hub.orch._review_notices = {}
        hub.orch._restore_review_notices(ReviewNoticeStore(hub.tmp / "learning" / "review_notices.json"))

    hub.start = start
    start()
    return hub


async def _review(hub, fact, session="web-1", channel="web"):  # noqa: F811
    hub.model.replies.append(_reply(user=[fact]))
    await _end_turn(hub, f"Remember: {fact}", "Noted.", session=session, channel=channel)


def waiting(hub):  # noqa: F811
    reply = hub.client.get(URL, headers=ADMIN)
    assert reply.status_code == 200 and "no-store" in reply.headers["cache-control"]
    return reply.json()["notices"]


def read(hub, notice):  # noqa: F811
    return hub.client.post(f"{URL}/{notice['id']}/read", headers=ADMIN, json={})


async def test_a_finished_review_is_there_to_read_with_no_further_message_and_after_a_restart(kept):
    began = time.time()
    await _review(kept, "prefers green tea")
    [notice] = waiting(kept)
    assert (notice["line"], notice["session_id"]) == (LINE, "web-1")
    assert began <= notice["finished_at"] <= time.time()
    assert waiting(kept) == [notice]                                   # looking uses nothing up
    kept.start()
    assert waiting(kept) == [notice]


async def test_what_was_read_on_a_page_is_not_said_again_in_chat_nor_after_a_restart(kept):
    await _review(kept, "prefers green tea")
    [notice] = waiting(kept)
    assert read(kept, notice).json() == {"ok": True, "waiting": True}
    assert read(kept, notice).json() == {"ok": True, "waiting": False}
    assert waiting(kept) == [] and await _notices(kept, OWNER_WEB, "web-1") == []
    kept.start()
    assert waiting(kept) == []


async def test_what_a_reply_already_said_is_gone_from_the_page(kept):
    await _review(kept, "prefers green tea")
    assert len(await _notices(kept, OWNER_WEB, "web-1")) == 1
    assert waiting(kept) == []


async def test_dismissing_one_does_not_take_a_newer_review_of_the_same_chat(kept):
    await _review(kept, "prefers green tea")
    [older] = waiting(kept)
    await _review(kept, "lives in Cluj")
    [newer] = waiting(kept)
    assert newer["id"] != older["id"]
    assert read(kept, older).json()["waiting"] is False
    assert waiting(kept) == [newer]
    await _review(kept, "has a cat", session="web-2")
    assert [row["session_id"] for row in waiting(kept)] == ["web-2", "web-1"]     # the newest first


async def test_the_owners_setting_decides_what_the_line_says(kept):
    await _review(kept, "prefers green tea")
    assert "green tea" not in waiting(kept)[0]["line"]
    _set(kept, "display.memory_notifications", "verbose")
    assert "green tea" in waiting(kept)[0]["line"]
    kept.orch._review_notices["web-1"].counts_only = True              # nobody was signed in there
    assert "green tea" not in waiting(kept)[0]["line"]
    _set(kept, "display.memory_notifications", "off")
    assert waiting(kept) == []


async def test_only_the_owner_reads_or_dismisses_them(kept):
    await _review(kept, "prefers green tea")
    [notice] = waiting(kept)
    assert kept.client.get(URL).status_code in (401, 403)
    assert kept.client.post(f"{URL}/{notice['id']}/read", json={}).status_code in (401, 403)
    assert kept.client.post(f"{URL}/{notice['id']}/read", headers={**ADMIN, "Sec-Fetch-Site": "cross-site"},
                            json={}).status_code == 403
    assert waiting(kept) == [notice]


async def test_a_summary_saved_by_an_earlier_version_can_be_dismissed(kept):
    await _review(kept, "prefers green tea")
    store = ReviewNoticeStore(kept.tmp / "learning" / "review_notices.json")
    number, data = store.snapshot(store.notices)
    for row in data["notices"]:
        del row["id"], row["finished_at"]
    store.write(number, data)
    kept.start()
    [notice] = waiting(kept)
    assert notice["line"] == LINE and notice["finished_at"] == 0
    assert read(kept, notice).json()["waiting"] is True and waiting(kept) == []
