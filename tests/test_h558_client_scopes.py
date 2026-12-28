"""H558, H559 — a program that is not Nerva's gets the tools its token was made for, and no other.

One hub, as a person runs it, with the read and write tools on. The programs are processes of
their own: ``plain`` is a small client of the tests, ``sdk`` the official MCP SDK, which needs
NERVA_MCP_SDK_PYTHON (the CI job ``mcp-independent-peer`` sets it). Each comes in by the hub's
address and through the stdio bridge.
"""

from __future__ import annotations

import json
import sqlite3
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
import yaml

from tests.support.rehearsal_hub import rehearsal
from tests.test_h651_mcp_independent_clients import KINDS, Model, Place

pytestmark = pytest.mark.timeout(290)   # two starts of a real hub

ROOT = Path(__file__).resolve().parents[1]
READS = {"route_codeintel_search", "route_dashboard", "route_memory_search", "route_status"}
WRITES = {"route_memory_remember"}
EVENTS = {"events_poll", "events_wait"}
INBOX = {"conversations_list", "conversation_read", "approvals_list", "approval_respond"}
#: What each token opens, written out by hand.
OPENS = {
    "mcp:read": READS,
    "mcp:events": EVENTS,
    "mcp": {"ask_jarvis"} | READS | WRITES,
    "mcp:owner": {"ask_jarvis"} | READS | WRITES | EVENTS | INBOX,
}
#: One call of each kind of tool.
EACH = (("ask_jarvis", {"text": "Is the kettle on?"}), ("route_status", {}), ("route_memory_remember", {"text": ""}),
        ("approvals_list", {}), ("events_poll", {}))


@pytest.fixture(scope="module")
def place(tmp_path_factory):
    folder = tmp_path_factory.mktemp("h558")
    with Model() as model, rehearsal(folder, model=model, seconds=280) as hub:
        with (hub.data / ".env").open("a", encoding="utf-8") as env:
            env.write("JARVIS_MCP_ROUTE_TOOLS=1\nJARVIS_MCP_MUTATING_TOOLS=1\n")
        hub.start()
        there = Place(hub, model, folder)
        there.inbound("on", "--agents", "jarvis")
        yield there


def token(place, scope: str, subject: str = "peer") -> str:
    """The two narrow kinds as the owner makes them, the others at the route."""
    if scope in ("mcp:read", "mcp:events"):
        made = place.inbound("token", subject, "--may", scope.removeprefix("mcp:"))
        assert made["scopes"] == [scope]
        return made["token"]
    return place.hub.json("POST", "/api/mcp/token", {"subject": subject, "scopes": [scope], "ttl": 3600})["token"]


def card(place) -> int:
    task = place.hub.json("POST", "/autonomy/tasks",
                          {"agent": "jarvis", "kind": "delete_file", "title": "the secret plan"})["task"]
    assert task["status"] == "blocked"
    return task["id"]


def ask(place, kind, way, token, tool, **arguments) -> dict:
    """One tool of one visit, which has to answer."""
    [[failed, text]] = place.visit(kind, way, token, (tool, arguments))["answers"]
    assert failed is False, text
    return json.loads(text)


@pytest.mark.parametrize("kind", KINDS)
@pytest.mark.parametrize("scope", OPENS)
def test_an_independent_program_sees_and_opens_exactly_what_its_token_is_for(place, kind, scope):
    place.python(kind)
    way = "stdio" if scope == "mcp:events" else "http"
    seen = place.visit(kind, way, token(place, scope), *EACH)
    assert set(seen["tools"]) == OPENS[scope] and len(seen["tools"]) == len(OPENS[scope])
    for (tool, _), (failed, text) in zip(EACH, seen["answers"], strict=True):
        if tool not in OPENS[scope]:
            assert failed is True and ("outside what this token was made for" in text or "requires the owner" in text), tool
        else:
            assert "this token" not in text and "requires the owner" not in text, (tool, text)


def test_a_call_outside_the_scope_is_written_down(place):
    place.visit("plain", "http", token(place, "mcp:read", "nosy"), ("ask_jarvis", {"text": "Hello?"}))
    with sqlite3.connect(next(place.hub.data.rglob("audit.db"))) as log:
        [table] = [name for (name,) in log.execute("SELECT name FROM sqlite_master WHERE type='table'")
                   if "action_taken" in {column[1] for column in log.execute(f"PRAGMA table_info({name})")}]
        assert log.execute(f"SELECT COUNT(*) FROM {table} WHERE action_taken='mcp ask_jarvis (refused-scope)'").fetchone()[0]


@pytest.mark.parametrize("kind", KINDS)
def test_an_independent_program_waits_for_a_card_over_the_bridge(place, kind):
    place.python(kind)
    key = token(place, "mcp:events", f"{kind}-watch")
    cursor = ask(place, kind, "http", key, "events_poll")["cursor"]
    made = []
    # The card comes while the program waits: the visit itself takes less than the wait may.
    later = threading.Timer(3.0, lambda: made.append(card(place)))
    later.start()
    began = time.monotonic()
    page = ask(place, kind, "stdio", key, "events_wait", cursor=cursor, timeout_s=50)
    later.join()
    assert [(e["event"], e["card_id"], e["status"]) for e in page["events"]] == [("approval.queued", made[0], "blocked")]
    assert time.monotonic() - began < 45 and "secret" not in json.dumps(page)


def test_a_program_that_comes_back_after_a_restart_misses_nothing_and_answers_nothing_twice(place):
    key, hub = token(place, "mcp:owner", "desk"), place.hub
    cursor = ask(place, "plain", "http", key, "events_poll")["cursor"]
    number = card(place)
    answer = {"card_id": number, "decision": "deny", "request_id": f"h558-lost-{number}"}
    assert ask(place, "plain", "http", key, "approval_respond", **answer)["ok"] is True     # and this reply is lost
    # A program waits while the hub is stopped: it gets an answer, and does not hold the hub up.
    latest = ask(place, "plain", "http", key, "events_poll")["cursor"]
    with ThreadPoolExecutor(1) as pool:
        waiting = pool.submit(ask, place, "plain", "http", key, "events_wait", cursor=latest, timeout_s=200)
        time.sleep(3.0)
        began = time.monotonic()
        hub.stop()
        assert time.monotonic() - began < 9            # the server would give it ten seconds
        assert waiting.result(30)["events"] == []
    hub.start(port=hub.port)

    again = ask(place, "plain", "stdio", key, "approval_respond", **answer)
    assert (again["replayed"], again["task"]["id"], again["task"]["status"]) == (True, number, "rejected")
    events = ask(place, "plain", "http", key, "events_poll", cursor=cursor)["events"]
    assert [(e["event"], e["status"]) for e in events if e.get("card_id") == number] == [
        ("approval.queued", "blocked"), ("approval.resolved", "rejected")]


def test_ci_runs_these_trials_against_the_official_sdk():
    workflow = yaml.safe_load((ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8"))
    script = "\n".join(str(step.get("run", "")) for step in workflow["jobs"]["mcp-independent-peer"]["steps"])
    assert f"tests/{Path(__file__).name}" in script
