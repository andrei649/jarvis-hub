"""H438 — every management verb against one set of conversations, and the sweep's safe rules.

The set is one real store (checkpoints, transcripts, cost ledger, turn leases, routes, the
command line and the chat command); only the model's replies are written by the test. The same
filter must mean the same chats for list, stats, archive and prune, and a figure nobody
recorded must never make a chat cheap enough to delete.
"""
from __future__ import annotations

import re
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

from agents.core import cost_tracker, lifecycle_sweep, session_words
from agents.core.commands import Principal, build_default_registry
from agents.core.session_archive import default_backup_dir
from agents.core.session_import import import_turns
from tests.h058_access_fixture import user_tier_allowed  # noqa: F401 — fixture
from tests.test_h141_prune_selected import GUEST, OWNER, _cli, hub  # noqa: F401 — fixture

EXIT_OK, EXIT_USAGE, EXIT_AUTH = 0, 2, 4


def _usage(tokens, cost, *, basis="price_table"):
    return {"api_calls": 1, "input_tokens": tokens, "output_tokens": 0, "cache_read_tokens": None,
            "estimated_cost_usd": cost, "cost_basis": basis,
            "price_verified_at": "2026-12-01" if basis == "price_table" else None}


@pytest.fixture
async def chats(hub, monkeypatch):  # noqa: F811
    """trip: cloud, dear, 5 tools, pinned. bills: local, free. garden: Telegram, a model with no
    price. notes: imported from Hermes. blank: nothing in it. open-now is the one in use."""
    hub.orch._runtime_settings = {}
    hub.orch.audit, hub.orch.ingestion_watcher = None, None
    cost_tracker.reset()

    async def reply(sid, title, days_old, *, model=None, provider=None, spent=None, tools=None, **marks):
        await hub.chat(sid, "", title=title)
        await hub.orch.memory.add_turn(sid, "user", f"words of {sid}")
        await hub.orch.memory.add_turn(
            sid, "assistant", "answer", agent_id="jarvis", tools=tools,
            model_calls=[{"provider": provider, "model": model}] if model else None, reply_usage=spent)
        await hub.chat(sid, "", days_old=days_old, **marks)

    await reply("trip", "Trip to Rome", 100, model="sonnet-9", provider="anthropic", spent=_usage(9000, 1.5),
                tools=["web_search"] * 5, pinned=True)
    await reply("bills", "Bills", 50, model="qwen3.6:27b", provider="ollama", spent=_usage(400, 0, basis="local_zero"))
    await reply("garden", "Garden", 40, model="new-model", provider="openrouter", spent=_usage(700, None, basis="unknown"))
    hub.cp.note_telegram("garden")
    imported = import_turns(hub.cp, source="hermes", external_id="20260901_101010_abcdef", turns=[
        {"role": "user", "content": "from Hermes", "timestamp": "2026-09-01T10:00:00+00:00"},
        {"role": "assistant", "content": "answer", "timestamp": "2026-09-01T10:00:01+00:00"}],
        request_id="6f9619ff-8b86-4011-b42d-00c04fc96400")["session_id"]
    await hub.chat(imported, "", days_old=200)
    hub.notes = imported
    await hub.chat("blank", "", days_old=5)
    await hub.chat("open-now", "hello", title="Open", days_old=300)
    yield hub
    cost_tracker.reset()


def _named(hub, ids):  # noqa: F811
    """The imported chat has an id made for it: the tests call it ``notes``."""
    return ["notes" if sid == hub.notes else sid for sid in ids]


async def _say(orch, principal, text):
    return (await build_default_registry().dispatch(text, orch=orch, principal=principal)).reply


def _found(hub, **asked):  # noqa: F811
    answer = hub.post("/sessions/find", asked)
    assert answer.status_code == 200, answer.text
    assert answer.headers["cache-control"] == "no-store"
    return _named(hub, [row["session_id"] for row in answer.json()["chats"]])


# ── one filter, every verb ───────────────────────────────────────────────────────

FILTERS = [
    (["--older-than", "45"], ["bills", "trip", "notes", "open-now"]),
    (["--newer-than", "45"], ["blank", "garden"]),
    (["--older-than", "45", "--newer-than", "120"], ["bills", "trip"]),
    (["--source", "hermes"], ["notes"]),
    (["--title", "GARD"], ["garden"]),
    (["--model", "qwen"], ["bills"]),
    (["--provider", "Anthropic"], ["trip"]),
    (["--min-cost", "1"], ["trip"]),
    (["--max-cost", "0.5"], ["blank", "bills"]),       # garden, notes and open-now: no known cost
    (["--min-tokens", "500"], ["garden", "trip"]),
    (["--max-tokens", "500"], ["blank", "bills"]),
    (["--min-tool-calls", "5"], ["trip"]),
    (["--max-tool-calls", "0", "--older-than", "45"], ["bills", "open-now"]),   # an import keeps not every call
    (["--telegram", "only"], ["garden"]),
    (["--empty"], ["blank"]),
    (["--title", "nothing like it"], []),
]


async def test_one_filter_means_the_same_chats_for_list_stats_chat_and_prune(chats):
    orch = chats.orch
    owner = Principal(channel="web", admin=True)
    for words, expected in FILTERS:
        code, out, err = _cli(chats, "list", *words)
        assert code == EXIT_OK, err
        listed = _named(chats, [line.split("  ")[0] for line in out.splitlines()]) if expected else []
        assert listed == expected, (words, out)
        chosen = session_words.from_words(" ".join(f"'{word}'" for word in words))
        assert chats.post("/sessions/stats", chosen).json()["chats"] == len(expected), words
        review = chats.review(**chosen)
        assert set(_named(chats, [c["session_id"] for c in review["chats"] + review["skipped"]])) == set(expected)
        # What a rule keeps, whatever the filter says: the pinned chat and the open one.
        assert {(c["session_id"], c["reason"]) for c in review["skipped"]} == {
            (sid, reason) for sid, reason in (("trip", "pinned"), ("open-now", "in_use")) if sid in expected}
        said = await _say(orch, owner, "/sessions find " + " ".join(f"'{word}'" for word in words))
        said = said.replace(chats.notes, "notes")
        assert [sid for sid in expected if f"\n{sid}  " in said.split("\nThis conversation")[0]] == expected, said
        assert ("No chat matches." in said) is (not expected)


async def test_a_page_of_the_list_says_what_each_chat_used_and_how_many_more_there_are(chats):
    first = chats.post("/sessions/find", {"limit": 2}).json()
    assert ([row["session_id"] for row in first["chats"]], first["total"], first["next_offset"]) == (["blank", "garden"], 6, 2)
    garden = first["chats"][1]
    assert (garden["models"], garden["providers"], garden["tokens"], garden["cost_known"], garden["telegram"]) == (
        ["new-model"], ["openrouter"], 700, False, True)
    rest = chats.post("/sessions/find", {"limit": 100, "offset": 2}).json()
    assert _named(chats, [row["session_id"] for row in rest["chats"]]) == ["bills", "trip", "notes", "open-now"] and rest["next_offset"] is None
    trip = rest["chats"][1]
    assert (trip["cost_usd"], trip["cost_known"], trip["tool_calls"], trip["pinned"]) == (1.5, True, 5, True)
    code, out, _ = _cli(chats, "list", "--limit", "2")
    assert "4 more: repeat with --offset 2" in out and "700 tokens, cost not known" in out


async def test_the_ledger_is_counted_and_a_call_without_a_price_makes_the_cost_unknown(chats):
    cost_tracker.record("jarvis", 100, 100, model="qwen3.6:27b", route="local", session_id="bills")
    assert "bills" in _found(chats, max_cost_usd=0.5)
    cost_tracker.record("jarvis", 5000, 5000, model="a-model-nobody-priced", route="cloud", session_id="bills")
    assert "bills" not in _found(chats, max_cost_usd=0.5), "a chat with an unpriced call is not a cheap one"
    assert "bills" in _found(chats, min_tokens=10_200)
    cost_tracker._sessions.clear()                      # a restart reads the ledger from its file
    cost_tracker._state["loaded"] = False
    assert "bills" in _found(chats, min_tokens=10_200) and "bills" not in _found(chats, max_cost_usd=0.5)
    # A row from before such calls were counted says nothing about them: not known.
    del cost_tracker._sessions["bills"]["unpriced_calls"]
    assert "bills" not in _found(chats, max_cost_usd=0.5)


async def test_replies_saved_without_their_figures_are_never_vouched_for_by_later_calls(chats):
    await chats.chat("old", "dear work nobody measured", title="Old", days_old=90)
    cost_tracker.record("jarvis", 10, 10, model="qwen3.6:27b", route="local", session_id="old", purpose="background_review")
    asked = {"max_cost_usd": 0.5, "older_than_days": 45}
    assert _found(chats, **asked) == ["bills"] and _found(chats, max_tokens=500, older_than_days=45) == ["bills"]
    assert [row["session_id"] for row in chats.review(**asked)["chats"]] == ["bills"]


async def test_a_continued_chat_counts_each_reply_once_and_adds_what_its_parts_did(chats):
    from agents.core.session_continuation import create_continuation, prepare_session

    memory = chats.orch.memory
    child = (await create_continuation(chats.orch, "trip", "6f9619ff-8b86-4011-b42d-00c04fc964fe"))["session_id"]
    await prepare_session(chats.orch, child)
    await memory.add_turn(child, "user", "more")
    await memory.add_turn(child, "assistant", "done", agent_id="jarvis", tools=["read_file"] * 2,
                          model_calls=[{"provider": "anthropic", "model": "sonnet-9"}], reply_usage=_usage(1000, .5))
    row, = chats.post("/sessions/find", {"title": "rome"}).json()["chats"]
    assert (row["sessions"], row["tool_calls"], row["tokens"], row["cost_usd"]) == (2, 7, 10_000, 2.0)
    assert row["tokens_known"] and row["cost_known"]


async def test_a_filter_that_could_never_mean_anything_is_refused(chats):
    before = chats.ids()
    for bad in ({"min_cost_usd": 2, "max_cost_usd": 1}, {"older_than_days": 30, "newer_than_days": 30},
                {"title": "   "}, {"max_tokens": -1}, {"older_than_days": 0}, {"color": "red"}, {"max_cost_usd": True},
                {"min_tokens": "12"}):
        for path in ("/sessions/find", "/sessions/stats", "/sessions/prune/review"):
            assert chats.post(path, bad).status_code == 422, (path, bad)
    assert chats.post("/sessions/prune/review", {}).status_code == 422, "a rule must say which chats"
    assert chats.post("/sessions/prune/review", {"archived": "active"}).status_code == 422
    assert _cli(chats, "prune", "--only", "active")[0] == EXIT_USAGE
    assert _cli(chats, "archive", "bills", "--older-than", "3")[0] == EXIT_USAGE
    assert _cli(chats, "archive")[0] == EXIT_USAGE and _cli(chats, "list", "--limit", "0")[0] == EXIT_USAGE
    assert _cli(chats, "list", "--min-cost", "3", "--max-cost", "1")[0] == EXIT_USAGE
    assert _cli(chats, "list", "--max-cost", "nan")[0] == EXIT_USAGE
    assert chats.ids() == before


async def test_a_most_of_nothing_and_a_text_that_reads_any_are_rules_like_the_others(chats):
    assert chats.cp.rename_session("garden", "Any seeds")
    for words, body, expected in ((["--max-cost", "0"], {"max_cost_usd": 0}, ["blank", "bills"]),
                                  (["--max-tokens", "0"], {"max_tokens": 0}, ["blank"]),
                                  (["--title", "any"], {"title": "any"}, ["garden"])):
        assert _found(chats, **body) == expected
        assert chats.post("/sessions/find", body).json()["filter"] == body
        for verb in ("prune", "archive"):
            code, out, err = _cli(chats, verb, *words)
            assert code == EXIT_OK, err
            assert {line.split("  ")[0] for line in out.splitlines() if "last used" in line} == set(expected), out
    # "At least 0" is every chat, so by itself it is not a rule.
    for body in ({"min_cost_usd": 0}, {"min_tokens": 0}, {"min_tool_calls": 0}):
        assert chats.post("/sessions/prune/review", body).status_code == 422, body


async def test_a_reply_that_kept_only_its_first_200_tool_names_has_no_known_count(chats):
    await chats.orch.memory.add_turn("bills", "assistant", "done", agent_id="jarvis", tools=["read_file"] * 300)
    assert "bills" in _found(chats, min_tool_calls=200) and "bills" not in _found(chats, max_tool_calls=250)


async def test_a_visitors_conversation_is_not_counted_with_the_owners(chats):
    await chats.chat("ch_widget_abc", "a stranger's words")
    assert "ch_widget_abc" not in _found(chats, limit=100) and _found(chats, visitors=True) == ["ch_widget_abc"]
    assert chats.post("/sessions/stats", {}).json()["chats"] == 6
    assert chats.post("/sessions/stats", {"visitors": True}).json()["chats"] == 1
    # The review of a delete and the bulk archive mean the same ones, never both kinds at once.
    await chats.chat("ch_widget_abc", "", days_old=60)
    mine, theirs = chats.review(older_than_days=45), chats.review(older_than_days=45, visitors=True)
    assert _named(chats, [row["session_id"] for row in mine["chats"]]) == ["notes", "bills"]
    assert [row["session_id"] for row in theirs["chats"]] == ["ch_widget_abc"]
    assert chats.post("/sessions/prune/review", {"session_ids": ["bills"], "visitors": True}).status_code == 422
    assert _cli(chats, "archive", "bills", "--visitors")[0] == EXIT_USAGE == _cli(chats, "prune", "bills", "--visitors")[0]
    for verb in ("archive", "prune"):
        out = _cli(chats, verb, "--older-than", "45", "--visitors")[1]
        assert "ch_widget_abc" in out and "Bills" not in out
        assert _cli(chats, *out.strip().splitlines()[-1].split()[2:])[0] == EXIT_OK
    assert "ch_widget_abc" not in chats.ids() and "bills" in chats.ids()


# ── each verb ────────────────────────────────────────────────────────────────────

async def test_stats_count_the_store_and_say_what_is_not_known(chats):
    got = chats.post("/sessions/stats", {}).json()
    assert (got["chats"], got["pinned"], got["archived"], got["telegram"]) == (6, 1, 0, 1)
    assert got["by_source"] == {"native": 5, "hermes": 1} and got["by_model"]["sonnet-9"] == 1
    assert (got["cost_usd"], got["tokens"], got["cost_unknown"]) == (1.5, 10_100, 3)
    assert got["database_bytes"] > 0 < got["transcript_bytes"] and got["deletes_kept"] == 0
    assert got["sweep"]["archive_after_days"] == 0 == got["sweep"]["delete_after_days"], "no sweep runs unless it is turned on"
    code, out, _ = _cli(chats, "stats")
    assert code == EXIT_OK and "6 chats in 6 sessions" in out and "archives nothing, deletes nothing" in out
    assert "$1.5000 or more" in out


async def test_archive_by_filter_archives_only_what_was_reviewed(chats):
    code, out, _ = _cli(chats, "archive", "--older-than", "45")
    assert code == EXIT_OK and "kept: trip" in out and "Nothing was archived yet" in out
    assert _found(chats, archived="archived") == []
    command = out.strip().splitlines()[-1].split()[2:]
    await chats.chat("late", "hi", title="Late", days_old=60)
    code, _, err = _cli(chats, *command)
    assert code == 1 and "not the ones you reviewed" in err and _found(chats, archived="archived") == []
    command = _cli(chats, "archive", "--older-than", "45")[1].strip().splitlines()[-1].split()[2:]
    code, _, err = _cli(chats, *command)
    assert code == EXIT_OK, err
    assert set(_found(chats, archived="archived")) == {"bills", "notes", "late"}
    assert chats.turns("bills")["turns"], "an archived chat keeps every message"
    # /sessions/unarchive, one at a time, brings one back.
    assert _cli(chats, "unarchive", "bills")[0] == EXIT_OK
    assert "bills" not in _found(chats, archived="archived")


async def test_a_title_with_quotes_or_a_dash_comes_back_the_same_in_the_printed_command(chats):
    import shlex

    assert chats.cp.rename_session("bills", "--empty 'x' $(id)")
    out = _cli(chats, "prune", "--title=--empty 'x' $(id)")[1]
    words = shlex.split(out.strip().splitlines()[-1])
    assert words[:3] == ["nerva", "sessions", "prune"] and "--title=--empty 'x' $(id)" in words
    assert _cli(chats, *words[2:])[0] == EXIT_OK and "bills" not in chats.ids()


async def test_rename_pin_delete_and_undelete_act_on_the_same_set(chats):
    code, _, err = _cli(chats, "browse")
    assert code == EXIT_USAGE and "needs a terminal" in err, "browse is the interactive history"
    code, out, _ = _cli(chats, "pinned")
    assert code == EXIT_OK and out.startswith("trip  ") and len(out.splitlines()) == 1
    assert _cli(chats, "pin", "garden")[0] == EXIT_OK and _cli(chats, "unpin", "trip")[0] == EXIT_OK
    assert _found(chats, pinned=True) == ["garden"]
    assert chats.http.patch("/sessions/bills/title", json={"title": "Invoices"}, headers=OWNER).status_code == 200
    assert _found(chats, title="invoices") == ["bills"]
    code, out, _ = _cli(chats, "delete", "bills")
    assert code == EXIT_OK and "Nothing was deleted yet" in out and "nerva sessions delete bills --yes" in out
    assert "bills" in chats.ids()
    code, out, _ = _cli(chats, "delete", "bills", "--yes")
    assert code == EXIT_OK and "bills" not in chats.ids()
    undo = re.search(r"undelete (b-[0-9a-f]{16})", out).group(1)
    assert _cli(chats, "undelete", undo)[0] == EXIT_OK and _found(chats, title="invoices") == ["bills"]
    code, _, err = _cli(chats, "delete", "open-now", "--yes")
    assert code == 1 and "open now" in err and "open-now" in chats.ids()


async def test_a_deleted_conversation_takes_its_continued_parts_with_it(chats):
    from agents.core.session_continuation import create_continuation

    child = (await create_continuation(chats.orch, "bills", "6f9619ff-8b86-4011-b42d-00c04fc964ff"))["session_id"]
    assert _found(chats, older_than_days=45, source="native") == ["trip", "open-now"], "its age is its latest part's"
    assert _cli(chats, "delete", "bills", "--yes")[0] == EXIT_OK
    assert not {"bills", child} & chats.ids()


async def test_only_the_owner_manages_conversations(chats, user_tier_allowed):  # noqa: F811
    for path in ("/sessions/find", "/sessions/stats"):
        for headers in (GUEST, {}):
            assert chats.post(path, {}, headers).status_code in (401, 403)
    assert _cli(chats, "list", admin=False)[0] == EXIT_AUTH == _cli(chats, "stats", admin=False)[0]
    # A guest the owner lets list conversations: the verbs are still the owner's.
    guest = Principal(channel="web", admin=False)
    for text in ("/sessions find --title trip", "/sessions stats", "/sessions archive bills", "/sessions pin bills"):
        said = await _say(chats.orch, guest, text)
        assert "Only the owner" in said and "Rome" not in said
    assert not chats.meta("bills").get("archived_at") and not chats.meta("bills").get("pinned_at")


async def test_the_chat_command_pins_and_archives_and_never_deletes(chats):
    owner = Principal(channel="telegram", sender="1", admin=True)

    async def say(text):
        return await _say(chats.orch, owner, text)

    assert "is archived" in await say("/sessions archive Bills") and chats.meta("bills")["archived_at"]
    assert "back in the list" in await say("/sessions unarchive bills") and not chats.meta("bills").get("archived_at")
    assert "This chat is pinned" in await say("/sessions pin") and chats.meta("open-now")["pinned_at"]
    assert "No chat goes by that name" in await say("/sessions pin nowhere")
    # A phone turns two dashes into one long one.
    assert "No chat matches." in await say("/sessions pinned --title nowhere"), "one is pinned, only not that one"
    assert "\nbills  Bills" in await say("/sessions find \u2014title bills")
    assert "was not understood" in await say("/sessions find --older-than soon")
    assert "not understood" in await say("/sessions stats --min-cost 3 --max-cost 1")
    before = chats.ids()
    assert "Console" in await say("/sessions delete bills") and chats.ids() == before
    assert "Recent sessions" in await say("/sessions")


# ── the sweep ────────────────────────────────────────────────────────────────────

async def test_a_delete_compacts_the_database_at_most_once_in_the_interval(chats, monkeypatch):
    ran = []
    real = type(chats.cp).vacuum
    monkeypatch.setattr(type(chats.cp), "vacuum", lambda self: ran.append(1) or real(self))
    assert _cli(chats, "delete", "bills", "--yes")[0] == EXIT_OK and len(ran) == 1
    state = chats.cp.get_state(lifecycle_sweep.SWEEP_STATE)["value"]
    assert state["last_vacuum_at"] and state["vacuum_pending"] == []
    answer = chats.http.delete("/sessions/garden?confirm=DELETE", headers=OWNER)
    assert answer.status_code == 200 and len(ran) == 1, "the interval has not passed"
    assert chats.cp.get_state(lifecycle_sweep.SWEEP_STATE)["value"]["vacuum_pending"] == ["checkpoints"]
    assert chats.post("/sessions/stats", {}).json()["sweep"]["waiting_to_compact"] is True
    # A delete that removed nothing asks for nothing, and the owner can turn it off.
    chats.orch._runtime_settings = {"retention.min_vacuum_interval_days": 0, "retention.vacuum_after_prune": False}
    assert _cli(chats, "delete", "blank", "--yes")[0] == EXIT_OK and len(ran) == 1


async def test_the_sweep_does_nothing_until_it_is_turned_on_and_then_keeps_to_its_rules(chats, monkeypatch):
    monkeypatch.setattr(lifecycle_sweep, "_ours", lambda _root: True)
    orch, before = chats.orch, chats.ids()
    assert (await lifecycle_sweep.run_sweep(orch))["_scheduler_status"] == "skipped"
    assert _found(chats, archived="archived") == [] and chats.ids() == before

    orch._runtime_settings = {"memory.auto_archive_days": 30}
    now = datetime.now(UTC)
    # Started long ago, used yesterday: a chat is as old as its latest message.
    await orch.memory.add_turn("garden", "user", "again")
    report = await lifecycle_sweep.run_sweep(orch, now=now.timestamp())
    assert set(_named(chats, report["archived"])) == {"bills", "notes"}, "not the pinned, the open, the used or the young one"
    assert chats.ids() == before, "the sweep archived and deleted nothing"
    # The marker is in the database: another process on the same data does not sweep again.
    other = SimpleNamespace(**{**orch.__dict__, "get_setting": orch.get_setting, "live_session_ids": lambda: set()})
    assert (await lifecycle_sweep.run_sweep(other, now=now.timestamp() + 60))["reason"] == "not_due"
    # Deleting by age needs a person's approval first, whatever the settings say.
    orch._runtime_settings = {"memory.auto_archive_days": 30, "retention.enabled": True, "retention.conversation_ttl_days": 40}
    later = now + timedelta(days=60)
    report = await lifecycle_sweep.run_sweep(orch, now=later.timestamp())
    assert report["retention"] == "awaiting_approval" and chats.ids() == before
    assert chats.post("/sessions/stats", {}).json()["sweep"]["delete_awaits_approval"] is True
    assert not list(default_backup_dir().glob("*"))
