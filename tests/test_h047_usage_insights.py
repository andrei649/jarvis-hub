"""H047 — dated usage, the tools used most, how often each failed, and whether the measuring works.

One hub boots on a folder of its own with a loopback model server. The tool calls are ones a model
asks for in a chat, ended by the hub's own tools; the figures are read over HTTP, by the terminal
and in a chat.
"""

from __future__ import annotations

import contextlib
import io
import json
import multiprocessing
import os
import threading
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from agents.cli import nerva
from agents.core import checkpoint, cost_tracker, resource_pressure, settings_db
from agents.core.observability import tool_events, tool_stats
from agents.core.observability.tool_stats import ToolStats
from agents.core.persistence import write_behind
from tests.test_h066_chat_edit_permission import Hub, Model

OWNER = {"X-Admin-Token": "h047-owner"}
GUEST = {"X-User-Token": "h047-user"}


def day(back: int = 0) -> str:
    return (datetime.now(UTC) - timedelta(days=back)).date().isoformat()


def tool_call(name: str, number: int = 1, **args) -> dict:
    return {"tool_calls": [{"id": f"c{number}", "type": "function",
                            "function": {"name": name, "arguments": json.dumps(args)}}]}


class Measured(Hub):
    data: Path

    def chat(self, *script):
        self.model.script[:] = list(script)
        answer = self.client.post("/chat", headers=OWNER, json={"message": "look at my notes", "session_id": "h047"})
        assert answer.status_code == 200, answer.text

    def insights(self, days: int = 7) -> dict:
        answer = self.client.get(f"/api/analytics/insights?days={days}", headers=OWNER)
        assert answer.status_code == 200, answer.text
        return answer.json()

    def monitoring(self) -> dict:
        answer = self.client.get("/api/analytics/monitoring", headers=OWNER)
        assert answer.status_code == 200, answer.text
        return answer.json()

    def terminal(self, *argv) -> tuple[int, str]:
        hub = self

        class Client:
            def get(self, path):
                answer = hub.client.get(path, headers=OWNER)
                assert answer.status_code == 200, answer.text
                return answer.json()

        out = io.StringIO()
        context = nerva.Context(environ={}, out=out, err=io.StringIO(), inp=io.StringIO(), client_factory=lambda env: Client())
        return nerva.main(list(argv), context=context), out.getvalue()


@pytest.fixture(scope="module")
def booted(tmp_path_factory):
    from agents import web

    before, home = dict(os.environ), tmp_path_factory.mktemp("h047")
    root = home / "files"
    (root / "notes").mkdir(parents=True)
    (root / "notes" / "a.txt").write_text("bread and milk", encoding="utf-8")
    model = Model()
    with pytest.MonkeyPatch.context() as patch:
        for name, value in {
            "JARVIS_HOME": str(home / "data"), "JARVIS_FILE_TOOLS": "1", "JARVIS_FILE_ROOTS": str(root),
            "JARVIS_FILE_WRITE_ROOTS": "", "JARVIS_ADMIN_TOKEN": "h047-owner", "JARVIS_USER_TOKEN": "h047-user",
            "JARVIS_LM_STUDIO_URL": model.url, "JARVIS_LLM_WARMUP": "0", "GEMINI_API_KEY": "", "ANTHROPIC_API_KEY": "",
        }.items():
            patch.setenv(name, value)
        patch.setattr(settings_db, "DB_PATH", home / "settings.db")
        patch.setattr(checkpoint, "CHECKPOINT_DIR", home / "checkpoints")
        patch.setattr(resource_pressure, "_MONITOR", None)
        settings_db.init_db(force=True)
        settings_db.put_category("llm", {"tool_loop_enabled": True})
        settings_db.put_category("memory", {"session_titles": False})
        cost_tracker.reset()
        with TestClient(web.app) as client:
            hub = Measured(client, web.orch, root, model)
            hub.data = home / "data"
            client.portal.call(web.orch.heartbeat_scheduler.scheduler.pause)
            client.portal.call(web.orch.new_session, "h047")
            yield hub
    model.stop()
    cost_tracker.reset()
    os.environ.clear()
    os.environ.update(before)


@pytest.fixture
def hub(booted, monkeypatch):
    """The booted hub with nothing measured yet, and a counter that starts like a new process."""
    booted.stats = booted.data / "tool_stats.json"
    tool_stats.TOOL_STATS.flush()
    booted.stats.unlink(missing_ok=True)
    assert tool_events.TOOL_EVENTS._outcomes is tool_stats.TOOL_STATS, "the hub's own trail feeds the counter"
    fresh = ToolStats()
    monkeypatch.setattr(tool_stats, "TOOL_STATS", fresh)
    monkeypatch.setattr(tool_events.TOOL_EVENTS, "_outcomes", fresh)
    booted.orch.loop_detector.reset()
    booted.patch = monkeypatch

    def restart():
        """What a new process has: the file, and nothing in memory."""
        assert tool_stats.TOOL_STATS.flush()
        tool_events.TOOL_EVENTS.clear()
        again = ToolStats()
        monkeypatch.setattr(tool_stats, "TOOL_STATS", again)
        monkeypatch.setattr(tool_events.TOOL_EVENTS, "_outcomes", again)

    booted.restart = restart
    yield booted
    fresh.flush()
    booted.stats.unlink(missing_ok=True)


def ended(tool: str, status: str = "ok", **more) -> None:
    """One call's end, as the tool loop hands it to the trail."""
    tool_events.TOOL_EVENTS.record({"event": "tool_result" if status == "ok" else "tool_failed", "agent_id": "jarvis",
                                    "tool": tool, "call_id": "c", "status": status, **more})


# ── what the loop did, by day, after a restart ───────────────────────────────


def test_the_calls_of_a_chat_are_counted_by_day_and_tool_with_their_failure_rate_after_a_restart(hub):
    notes = hub.root / "notes"
    hub.chat(tool_call("file_read", 1, path=str(notes / "a.txt")), tool_call("file_read", 2, path=str(notes / "gone.txt")),
             tool_call("file_list", 3, path=str(notes)))
    hub.chat(tool_call("file_write", 4, path=str(notes / "b.txt"), content="x"))
    hub.restart()

    found = hub.insights(7)
    assert found["missing"] == []
    outcomes = found["tool_outcomes"]
    rows = {row["tool"]: row for row in outcomes["by_tool"]}
    read, write = rows["file_read"], rows["file_write"]
    assert (read["calls"], read["failed"], read["failure_rate"], read["last_failed"]) == (2, 1, 0.5, day())
    assert sum(item["count"] for item in read["reasons"]) == 1 and read["reasons"][0]["reason"]
    assert (rows["file_list"]["calls"], rows["file_list"]["failed"], rows["file_list"]["failure_rate"]) == (1, 0, 0.0)
    # It waits for the owner: it neither worked nor failed.
    assert (write["calls"], write["failed"], write["waiting"], write["failure_rate"]) == (0, 0, 1, None)
    assert outcomes["by_tool"][0]["tool"] == "file_read", "the tool called most comes first"
    assert (outcomes["calls"], outcomes["failed"], outcomes["waiting"]) == (3, 1, 1)
    days = outcomes["by_day"]
    assert [row["day"] for row in days] == [day(back) for back in range(6, -1, -1)]
    assert [row["recorded"] for row in days] == [False] * 6 + [True] and days[-1]["failure_rate"] == round(1 / 3, 6)
    assert outcomes["counted_since"][:10] == day()
    # The same period's usage carries its days too.
    assert found["by_day"][-1]["day"] == day() and found["by_day"][-1]["calls"] >= 2
    assert "gone.txt" not in hub.stats.read_text(encoding="utf-8"), "no argument is kept"


def test_only_the_days_of_the_period_count_and_each_day_keeps_its_own_failures(hub):
    for back, results in ((40, ["ok", "tool_timeout"]), (3, ["tool_timeout", "tool_timeout"]), (0, ["ok", "ok"])):
        hub.patch.setattr(tool_stats, "_today", lambda back=back: day(back))
        for status in results:
            ended("web_fetch", status)
        hub.restart()
    week, quarter = hub.insights(7)["tool_outcomes"], hub.insights(90)["tool_outcomes"]
    assert (week["calls"], week["failed"], week["failure_rate"]) == (4, 2, 0.5)
    assert {row["day"]: row["failure_rate"] for row in week["by_day"] if row["recorded"]} == {day(3): 1.0, day(): 0.0}
    assert (quarter["calls"], quarter["failed"]) == (6, 3)
    assert quarter["by_tool"][0]["reasons"] == [{"reason": "tool_timeout", "count": 3}]


def test_a_call_answered_with_an_earlier_result_is_no_new_call(hub):
    from agents.core.agent_runtime import AgentToolRuntime
    from agents.core.llm.tool_protocol import ToolCall

    runtime = AgentToolRuntime(hub.orch.tool_rpc)

    async def replayed():
        import asyncio

        return await runtime._execute_one(
            ToolCall(id="c9", name="file_read", arguments={}), overflow=False, gated=False, offered=True,
            approval_lock=asyncio.Lock(), approval_state={}, agent_id="jarvis",
            event_sink=tool_events.TOOL_EVENTS.record, same_as="c1")

    result, _content = hub.client.portal.call(replayed)
    assert result["status"] == "already_answered"
    row, = hub.insights()["tool_outcomes"]["by_tool"]
    assert (row["calls"], row["repeated"], row["failure_rate"]) == (0, 1, None)


# ── hostile and large input ──────────────────────────────────────────────────


def test_a_name_or_reason_that_is_no_identifier_or_holds_a_key_is_not_written_down(hub):
    key = "sk-ant-" + "Zq9Walker7" * 4
    ended(f"tool {key}")
    ended(key)
    ended("", "ok")
    ended("mcp__shop__buy", f"could not open /home/x with {key}")
    ended("mcp__shop__buy", key)
    outcomes = hub.insights()["tool_outcomes"]
    assert {row["tool"]: row["calls"] for row in outcomes["by_tool"]} == {"(unnamed tool)": 3, "mcp__shop__buy": 2}
    assert outcomes["by_tool"][1]["reasons"] == [{"reason": "other", "count": 2}]
    assert "Walker" not in hub.stats.read_text(encoding="utf-8")


def test_more_tools_and_reasons_than_are_kept_are_counted_together_and_none_is_lost(hub):
    for number in range(tool_stats.MAX_TOOLS + 40):
        ended(f"tool_{number}")
    for number in range(tool_stats.MAX_REASONS + 9):
        ended("tool_0", f"reason_{number}")
    outcomes = hub.insights()["tool_outcomes"]
    rows = {row["tool"]: row for row in outcomes["by_tool"]}
    assert len(rows) == tool_stats.MAX_TOOLS + 1 and rows["(other tools)"]["calls"] == 40
    assert outcomes["calls"] == tool_stats.MAX_TOOLS + 40 + tool_stats.MAX_REASONS + 9
    assert sum(item["count"] for item in rows["tool_0"]["reasons"]) == tool_stats.MAX_REASONS + 9


def _count_in_another_process(home: str, times: int) -> None:
    os.environ["JARVIS_HOME"] = home
    stats = ToolStats()
    for _ in range(times):
        stats.count({"event": "tool_result", "tool": "file_read", "status": "ok"})
        assert stats.flush()


def test_two_programs_on_one_data_folder_lose_no_call(hub):
    """A terminal turn and the hub count at the same time."""
    save = write_behind.WriteBehind._save

    def slow(path, document):                   # leaves the other program time to write between this read and this write
        time.sleep(0.01)
        save(path, document)

    hub.patch.setattr(write_behind.WriteBehind, "_save", staticmethod(slow))
    other = multiprocessing.get_context("spawn").Process(target=_count_in_another_process, args=(str(hub.data), 40))
    other.start()
    here = 0
    while other.is_alive():
        ended("file_read")
        here += 1
        tool_stats.TOOL_STATS.flush()
    other.join(60)
    assert other.exitcode == 0
    assert hub.insights()["tool_outcomes"]["calls"] == here + 40


def test_a_report_made_while_the_counts_are_being_written_has_them_all(hub):
    """The writer has taken them from memory and the file does not have them yet."""
    save, writing, go_on = write_behind.WriteBehind._save, threading.Event(), threading.Event()

    def held(path, document):
        writing.set()
        assert go_on.wait(10)
        save(path, document)

    hub.patch.setattr(write_behind.WriteBehind, "_save", staticmethod(held))
    ended("file_read")
    assert writing.wait(10)
    threading.Timer(0.2, go_on.set).start()
    assert tool_stats.TOOL_STATS.report(1)["calls"] == 1


# ── is the measuring working ─────────────────────────────────────────────────


def test_a_damaged_count_is_named_kept_as_it_is_and_never_shown_as_zero(hub):
    ended("file_read")
    hub.restart()
    torn = hub.stats.read_text(encoding="utf-8")[:-40]
    hub.stats.write_text(torn, encoding="utf-8")
    ended("file_read", "tool_timeout")

    found = hub.insights()
    assert found["missing"] == ["tool_outcomes"] and found["tool_outcomes"] is None
    assert found["usage"] is not None, "the rest is still shown"
    row = {row["name"]: row for row in found["monitoring"]["records"]}["tool_outcomes"]
    assert found["monitoring"]["status"] == row["status"] == "degraded"
    assert "tool_stats.json" in row["detail"] and "only in memory until then: 1" in row["detail"]
    assert hub.stats.read_text(encoding="utf-8") == torn, "the only copy is not replaced"
    code, shown = hub.terminal("monitoring", "status")
    assert code == 1 and "Move it away" in shown
    code, shown = hub.terminal("insights", "--days", "7")
    assert code == 1 and "not read: how tool calls ended" in shown and "needs a look: how tool calls ended" in shown

    # The way out it names works, and the call made meanwhile is there.
    hub.stats.rename(hub.stats.with_name("aside.json"))
    found = hub.insights()
    assert found["missing"] == [] and found["tool_outcomes"]["failed"] == 1
    assert {row["name"]: row["status"] for row in found["monitoring"]["records"]}["tool_outcomes"] == "ok"
    hub.stats.with_name("aside.json").unlink()


def test_the_state_of_every_record_is_told_and_what_is_wrong_with_it(hub):
    hub.client.portal.call(hub.orch._scheduler.run_pressure_tick)
    ended("file_read")
    found = hub.monitoring()
    rows = {row["name"]: row for row in found["records"]}
    assert set(rows) == {"cost_ledger", "tool_outcomes", "size_comparison", "run_history", "network_ledger", "tool_trail", "traces",
                         "trace_history", "trace_export", "computer_watch", "hub_parts"}
    kept = {name: row["status"] for name, row in rows.items() if name != "hub_parts"}
    assert set(kept.values()) == {"ok"}, rows
    assert found["exported"] is False and rows["tool_outcomes"]["since"][:10] == day()
    assert rows["tool_outcomes"]["last"] and rows["computer_watch"]["last"] and rows["tool_trail"]["kept"] == "memory"

    hub.patch.setitem(cost_tracker._state, "failed", True)
    hub.patch.setattr(hub.orch, "tracer", None)
    hub.patch.setattr(resource_pressure.monitor(), "sampled_at", 1_000_000.0)
    hub.patch.setitem(hub.orch.components.status, "tracer", "failed")
    hub.patch.setattr(hub.orch, "run_history", None)
    found = hub.monitoring()
    rows = {row["name"]: row for row in found["records"]}
    assert found["status"] == "degraded"
    bad = {name for name, row in rows.items() if row["status"] == "degraded"}
    assert {"cost_ledger", "traces", "computer_watch", "hub_parts", "run_history"} <= bad and "tool_outcomes" not in bad
    assert "tracer" in rows["hub_parts"]["detail"] and "restart the hub" in rows["cost_ledger"]["detail"]
    assert all(rows[name]["detail"] for name in bad)


def test_a_check_that_breaks_is_reported_and_the_others_still_answer(hub):
    class Broken:
        def __getattr__(self, name):
            raise RuntimeError("no")

    hub.patch.setattr(hub.orch, "run_history", Broken())
    rows = {row["name"]: row for row in hub.monitoring()["records"]}
    assert rows["run_history"]["status"] == "degraded" and "could not be checked" in rows["run_history"]["detail"]
    assert rows["cost_ledger"]["status"] == "ok"


# ── where it is read ─────────────────────────────────────────────────────────


def test_the_terminal_and_the_chat_say_the_same_figures(hub):
    from agents.core.commands import Principal

    cost_tracker.record("jarvis", 1000, 200, model="claude-sonnet-5", route="cloud-claude", provider_usage=True)
    ended("file_read")
    ended("file_read", "file_not_found")
    ended("terminal_run", "approval_required")
    code, shown = hub.terminal("insights", "--days", "7")
    assert "tool failures (counted since " in shown and "2 calls, 1 failed (50%), 1 more waited for your approval" in shown
    assert f"file_read: 2 calls, 1 failed (50%); file_not_found 1; last on {day()}" in shown
    assert f"  {day()}: " in shown and "nothing recorded on 6 other days" in shown and "\nmonitoring: " in shown
    code, shown = hub.terminal("insights", "--json")
    assert code == 0 and json.loads(shown)["tool_outcomes"]["failed"] == 1

    code, shown = hub.terminal("monitoring")
    assert "how tool calls ended (since " in shown and "sends its measurements to no collector" in shown
    code, shown = hub.terminal("monitoring", "status", "--json")
    assert json.loads(shown)["records"] and code == (0 if json.loads(shown)["status"] == "ok" else 1)

    async def ask():
        owner = Principal(channel="web", sender="owner", admin=True)
        return await hub.orch.commands.dispatch("/insights 7", orch=hub.orch, principal=owner)

    assert "Tool calls that failed: 1 of 2: file_read (1 of 2)." in hub.client.portal.call(ask).reply
    from agents.core import owner_language

    hub.patch.setattr(owner_language, "of_the_pages", lambda: owner_language.ROMANIAN)
    reply = hub.client.portal.call(ask).reply
    assert "Apeluri de unelte eșuate: 1 din 2: file_read (1 din 2)." in reply and "Tool calls" not in reply


def test_every_record_of_the_monitoring_has_a_romanian_name_in_the_chat():
    from agents.core import session_commands
    from agents.core.observability import monitoring

    assert set(session_commands._RECORDS_RO) == set(monitoring._SOURCES)


def test_a_guest_reads_neither(hub):
    for path in ("/api/analytics/insights", "/api/analytics/monitoring"):
        assert hub.client.get(path, headers=GUEST).status_code in (401, 403)
        assert hub.client.get(path).status_code in (401, 403)


def test_forget_me_takes_the_counts_along_with_what_waited_to_be_written(hub, tmp_path):
    from agents.core import data_purge

    hub.patch.setenv("JARVIS_HOME", str(tmp_path))
    ended("file_read")
    assert tool_stats.TOOL_STATS.flush() and (tmp_path / "tool_stats.json").exists()
    hub.patch.setattr(write_behind, "WRITE_AFTER", 60.0)
    ended("file_read")                          # counted, not written yet
    assert data_purge.purge_data(str(tmp_path), backup_first=False)["ok"] is True
    tool_stats.TOOL_STATS.flush()
    assert "file_read" not in (tmp_path / "tool_stats.json").read_text(encoding="utf-8")
    assert tool_stats.TOOL_STATS.health()["error"] is None
    ended("file_list")                          # what comes after it is new
    assert [row["tool"] for row in tool_stats.TOOL_STATS.report(1)["by_tool"]] == ["file_list"]


# ── H143: tokens and cost by period, with their source and what is not certain ───────────────


@pytest.fixture
def ledgers(hub, tmp_path):
    """The hub with an empty cost ledger and an empty ledger of cloud requests."""
    from agents.core.llm import cloud_ledger

    stored = hub.data / "cost_usage.json"
    aside = stored.read_bytes() if stored.exists() else None
    cost_tracker.reset()
    stored.unlink(missing_ok=True)
    hub.requests = tmp_path / "requests.db"
    cloud_ledger.set_path(hub.requests)

    def on(back):
        hub.patch.setattr(cost_tracker, "_today", lambda: day(back))

    def request(back, state, cost=None, bound=None, basis=""):
        with contextlib.closing(cloud_ledger._open_file()) as conn:
            conn.execute("INSERT INTO requests (id, day, at, provider, model, kind, task, state, cost_usd, bound_usd, basis)"
                         " VALUES (hex(randomblob(8)), ?, 0, 'anthropic', 'claude-sonnet-5', '', '', ?, ?, ?, ?)",
                         (day(back), state, cost, bound, basis))

    hub.on, hub.request = on, request
    yield hub
    cloud_ledger.set_path(None)
    cost_tracker.reset()
    stored.unlink(missing_ok=True)
    if aside is not None:
        stored.write_bytes(aside)


def _a_month(hub):
    """Three days that are counted, one older that is an amount only, one nobody measured."""
    hub.on(20)
    cost_tracker.record("jarvis", 100, 10, model="claude-sonnet-5", route="cloud-claude", provider_usage=False)
    hub.on(2)
    cost_tracker.record("jarvis", 1000, 200, model="claude-sonnet-5", route="cloud-claude", provider_usage=True)
    cost_tracker.record("jarvis", 500, 50, model="qwen3.6:27b", route="local", provider_usage=True)
    cost_tracker.record("jarvis", 40, 4, model="a-model-nobody-priced", route="cloud-other")
    hub.on(1)
    cost_tracker.record_unmeasured("jarvis", calls=2)
    hub.on(0)
    cost_tracker.record("jarvis", 300, 30, model="qwen3.6:27b", route="local", provider_usage=False)
    path = hub.data / "cost_usage.json"
    stored = json.loads(path.read_text(encoding="utf-8"))
    stored["daily"][day(5)] = 0.75                  # from before models were kept by day
    path.write_text(json.dumps(stored), encoding="utf-8")


def test_a_period_says_how_many_counts_are_the_providers_own_and_what_is_not_known(ledgers):
    _a_month(ledgers)
    week, month = ledgers.insights(7), ledgers.insights(30)
    assert month["missing"] == []
    days = {row["day"]: row for row in month["by_day"]}
    mixed = days[day(2)]
    assert (mixed["calls"], mixed["provider_usage_calls"], mixed["estimated_calls"], mixed["usage_source_unknown_calls"]) == (3, 2, 0, 1)
    assert mixed["tokens_by_place"] == {"local": 550, "cloud": 1244, "unknown": 0} and mixed["unpriced_calls"] == 1
    # An amount without tokens is not a day of zero tokens, and an unrecorded day is not a day of zero cost.
    old, silent, lost = days[day(5)], days[day(9)], days[day(1)]
    assert (old["recorded"], old["tokens_recorded"], old["legacy_usd"], old["cost_usd"]) == (True, False, 0.75, 0.75)
    assert (silent["recorded"], silent["tokens_recorded"]) == (False, False)
    assert (lost["recorded"], lost["tokens_recorded"], lost["unmeasured_calls"]) == (True, False, 2)

    total = month["usage"]
    assert {name: total[name] for name in ("calls", "provider_usage_calls", "estimated_calls", "usage_source_unknown_calls",
                                           "unpriced_calls", "unmeasured_calls", "legacy_usd", "recorded_days", "days_without_tokens")} == {
        "calls": 5, "provider_usage_calls": 2, "estimated_calls": 2, "usage_source_unknown_calls": 1, "unpriced_calls": 1,
        "unmeasured_calls": 2, "legacy_usd": 0.75, "recorded_days": 5, "days_without_tokens": 2}
    assert week["usage"]["calls"] == 4 and week["usage"]["estimated_calls"] == 1, "the day 20 days ago is not of this week"
    local = {row["model"]: row for row in month["by_model"]}["qwen3.6:27b"]
    assert (local["calls"], local["provider_usage_calls"], local["estimated_calls"], local["input_tokens"]) == (2, 1, 1, 800)


def test_what_no_provider_confirmed_is_shown_as_the_most_it_can_add(ledgers):
    ledgers.request(1, "settled", cost=0.40)
    ledgers.request(3, "settled", cost=0.10, basis="charged")
    ledgers.request(1, "open", bound=0.25)
    ledgers.request(1, "refused")
    ledgers.request(12, "settled", cost=9.0)
    assert ledgers.insights(7)["cloud_requests"] == {
        "requests": 3, "cost_usd": 0.5, "unconfirmed_requests": 1, "unconfirmed_usd": 0.25, "unpriced_requests": 0, "charged_requests": 1}
    assert ledgers.insights(30)["cloud_requests"]["cost_usd"] == 9.5
    _code, shown = ledgers.terminal("insights", "--days", "7")
    assert "cloud providers counted $0.5000 for 3 requests; 1 request not confirmed, up to $0.2500 more" in shown


def test_a_ledger_of_cloud_requests_that_cannot_be_read_is_named(ledgers):
    ledgers.requests.write_bytes(b"not a database" * 100)
    _a_month(ledgers)
    found = ledgers.insights(7)
    assert found["missing"] == ["cloud_requests"] and found["cloud_requests"] is None and found["usage"]["calls"] == 4


def test_the_terminal_says_the_source_and_the_gaps_of_a_period(ledgers):
    _a_month(ledgers)
    code, shown = ledgers.terminal("insights", "--days", "30")
    assert code == 0, shown
    assert "token counts: 2 of 5 calls from the provider, 2 estimated here, 1 of unknown source" in shown
    assert "$0.7500 of the cost is from days kept as an amount only" in shown
    assert f"  {day(5)}: tokens not recorded, $0.7500" in shown and f"  {day(1)}: tokens not recorded" in shown
    assert "nothing recorded on 25 other days" in shown
