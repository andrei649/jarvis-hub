"""Small faults that reviews of other work had found by 2026-12-28, each with the case that shows it."""
from __future__ import annotations

import re
from pathlib import Path
from types import SimpleNamespace

import pytest

from tests.support.attached_browser import (
    BROKER,
    HOST,
    OWNER_HEADERS,
    USER,
    Controller,
    browser_hub,
)
from tests.test_browser_runtime import _ORIGIN as FRESH
from tests.test_browser_runtime import recording_rig  # noqa: F401 - a hub whose fresh browser is a stand-in
from tests.test_h246_peer_task_in_the_owners_browser import (  # noqa: F401 - with a real orchestrator and guards
    hub as chat_hub,
)
from tests.test_h246_peer_task_in_the_owners_browser import site  # noqa: F401

REPO = Path(__file__).resolve().parents[1]
ORIGIN = f"http://{HOST}:45678"
STEPS = [{"action": "navigate", "url": ORIGIN + "/account"}, {"action": "type", "selector": "#note", "text": "hi"}]


@pytest.fixture
async def hub(tmp_path, monkeypatch):
    async with browser_hub(tmp_path, monkeypatch, ORIGIN, serve=False) as made:
        yield made


# ── who may name a browser the owner attached ────────────────────────────────


@pytest.mark.asyncio
async def test_only_the_owner_is_offered_the_attached_browsers_and_may_ask_for_one(chat_hub, site):  # noqa: F811
    guest = {"X-User-Token": USER}

    async def offered(headers):
        rows = (await chat_hub.http.get("/api/toolrpc/tools", headers=headers)).json()["tools"]
        return next(row for row in rows if row["name"] == "browser_run")["input_schema"]["properties"]

    async def ask(headers, **more):
        body = {"tool": "browser_run", "args": {"steps": [{"action": "navigate", "url": site.origin + "/account"}], **more}}
        return (await chat_hub.http.post("/api/toolrpc/call", headers=headers, json=body)).json()

    async with Controller(chat_hub):
        assert (await offered(OWNER_HEADERS))["browser"]["enum"] == ["work"]
        assert "browser" not in await offered(guest)
        refused = [await ask(guest, browser=name) for name in ("work", "home")]
        assert refused[0] == refused[1], "the answer says nothing of which browsers there are"
        assert refused[0]["reason"] == "attached_browser_owner_only" and 'Leave "browser" out' in refused[0]["detail"]
        assert chat_hub.queue.pending_decisions() == []
        for headers, more in ((guest, {}), (OWNER_HEADERS, {"browser": "work"})):       # the way out, and the owner's
            asked = await ask(headers, **more)
            assert asked["reason"] == "approval_required", asked
        assert "work" not in (await chat_hub.http.get(BROKER, headers=guest)).text


# ── /approve of a browser plan ───────────────────────────────────────────────


async def approve_in_chat(orch, words: str) -> str:
    from agents.core.approval_commands import approve_command

    owner = SimpleNamespace(admin=True, scope="dm", channel="telegram", sender="7", chat="7")
    return await approve_command(SimpleNamespace(name="approve", args=words, orch=orch, principal=owner))


@pytest.mark.asyncio
async def test_a_plan_for_an_attached_browser_is_read_and_approved_in_a_chat(hub):
    async with Controller(hub) as browser:
        for _ in range(3):                      # the digests differ each time, and so does what they look like
            asked = await hub.ask(STEPS, browser="work")
            shown = await approve_in_chat(hub.orch, str(asked["task_id"]))
            assert "browser: work" in shown and '"text": "hi"' in shown and "#note" in shown
            assert "REDACTED" not in shown and "cannot be approved here" not in shown
            assert "not shown, but covered by the code: " in shown
        code = re.search(rf"/approve {asked['task_id']} ([0-9a-f]{{6}})", shown).group(1)
        assert "Approved request" in await approve_in_chat(hub.orch, f"{asked['task_id']} {code}")
        await hub.worker.tick()
        assert hub.result(asked["task_id"])["ok"] is True and browser.done == ["navigate", "type"]


@pytest.mark.asyncio
async def test_so_is_one_for_a_page_that_stays_open(recording_rig):  # noqa: F811
    rig = recording_rig

    async def in_chat(args) -> dict:
        asked = await rig.orch.tool_rpc.handle({"tool": "browser_run", "args": args}, actor="jarvis")
        shown = await approve_in_chat(rig.orch, str(asked["task_id"]))
        assert "REDACTED" not in shown, shown
        return await rig.approve(asked["task_id"])

    started = await in_chat({"mode": "start", "steps": [{"action": "navigate", "url": FRESH + "/"}]})
    assert (await in_chat({"mode": "close", "session_id": started["session_id"]}))["ok"] is True


@pytest.mark.asyncio
async def test_a_plan_that_types_a_key_is_still_no_request_for_a_chat(hub):
    key = "sk-" + "A1b2C3d4" * 6
    async with Controller(hub):
        asked = await hub.ask([*STEPS, {"action": "type", "selector": "#key", "text": key}], browser="work")
        shown = await approve_in_chat(hub.orch, str(asked["task_id"]))
        assert key not in shown and "it holds something that looks secret" in shown and "cannot be approved here" in shown


@pytest.mark.parametrize("change", [
    {"_binding": {"head": "sk-" + "A1b2C3d4" * 6}}, {"_binding": {"nonce": ["0" * 32], "else": "9f86d081884c7d659a2feaa0c55ad015"}},
    {"_binding": {}, "head": "9f86d081884c7d659a2feaa0c55ad015a3bf4f1b2b0b822cd15d6c15b0f00a08"},
], ids=["no digest", "a name nobody knows", "outside the binding"])
def test_only_what_the_hub_made_is_left_out_and_everything_else_is_there_to_read(change):
    from agents.core.autonomy.approval_contract import scope_lines

    card = {"store": "task", "tool": "browser_run", "agent": "jarvis", "args": {"steps": [], **change}, "request": {}}
    lines, partial = scope_lines(card)
    names = {*change, *change["_binding"]} - {"_binding"}
    left_out = [line for line in lines if line.startswith("not shown")]
    if "head" in change:                        # a digest under a name the hub gives to none of its arguments
        assert left_out == [] and partial and any(line.startswith("head: ") for line in lines)
    else:
        assert left_out == [] and all(any(name in line for line in lines) for name in names)
        assert partial == ("it holds something that looks secret" if "sk-" in str(change) or "else" in names else None)


# ── what a page says ─────────────────────────────────────────────────────────


def test_the_publish_routes_say_that_the_owner_publishes_by_hand():
    from agents.core.routers import creative

    source = Path(creative.__file__).read_text(encoding="utf-8")
    assert "OAuth" not in source and "docs/OWNER_TASKS.md" not in source
    assert all("by hand" in text for text in (creative.__doc__, creative.PublishBody.__doc__))


def test_the_knowledge_page_counts_no_agents():
    page = (REPO / "apps" / "jarvis-os" / "public" / "index.html").read_text(encoding="utf-8")
    assert "agent cabinet docs" in page and re.findall(r"\b\d+[ -]agents?\b", page) == []


@pytest.mark.parametrize("sheet", ["marketing/proof/competitor-comparison.md", "marketing/competitive-brief/COMPETITIVE_BRIEF.md"])
def test_the_partial_mark_of_bee_for_learning_preferences_says_who_claims_it_and_where(sheet):
    text = (REPO / sheet).read_text(encoding="utf-8")
    row = next(line for line in text.splitlines() if line.startswith("| Preference learning"))
    head = next(line for line in text.splitlines() if line.startswith("|") and "Amazon Bee" in line and "Khoj" in line)
    assert row.split("|")[head.split("|").index(" Amazon Bee ")].strip() == "◐"
    said = re.sub(r"\s+", " ", text)
    assert "own claim" in said and "patterns, preferences and relationships" in said and "read on 2026-12-28" in said
