"""H390: what a compaction leaves in the audit log, and what the chat says when the summary model
did not write the summary or the turn was refused.

Real turns on a real orchestrator with its history, its session store and its audit log on disk.
The one fake is the model.
"""
import asyncio
import hashlib
import json
import re
import threading

import httpx
import pytest

from agents.core.conversation_clock import CONTEXT_REFUSED_REPLY
from agents.core.security.audit import AuditLogger
from agents.core.turn_notices import open_turn_notices, reset_turn_notices
from tests.test_h379_background_routes import hub, store  # noqa: F401

SUMMARISER = "You compress conversation context. Output only the summary."
DIGEST = "[summary of earlier conversation]"
FELL_BACK, REFUSED = "context_digest", "context_refused"
COMPACTED, REFUSAL = "context.compacted ", "context.refused "


def _long(n):
    """About 200 tokens."""
    return f"Note {n}. " + f"The {n}th shelf holds paper, string and old maps of the coast. " * 12 + "End."


def _sha(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


class Talk:
    def __init__(self, hub, monkeypatch):  # noqa: F811
        self.monkeypatch, self.n = monkeypatch, 4
        self.hub, self.orch, self.prompts, self.summary = hub, hub.orch, [], "Historical context: MODEL-SUMMARY"
        self.asked = 0

        async def generate(model, prompt, system="", max_tokens=1024, temperature=0.7):
            if system == SUMMARISER:
                self.asked += 1
                if isinstance(self.summary, Exception):
                    raise self.summary
                return self.summary
            if not prompt.startswith("First message (JSON string"):
                self.prompts.append(prompt)
            return f"Reply {len(self.prompts)}."

        hub.local.generate = generate

    async def go_on(self):
        """The next message, long enough to take the conversation over its budget again."""
        self.n += 1
        return await self.say(_long(self.n))

    async def say(self, text, **how):
        notices, token = open_turn_notices()
        try:
            self.reply = await self.hub.turn(text, **how)
        finally:
            reset_turn_notices(token)
        self.notices = notices
        return self.reply

    async def door(self, text, session="conv-1"):
        """The same through ``POST /chat``, as the console sends it."""
        from agents import web

        self.monkeypatch.setattr(web, "orch", self.orch)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=web.app, client=("127.0.0.1", 5000)),
                                     base_url="http://127.0.0.1:8080", timeout=30) as client:
            answer = await client.post("/chat", json={"message": text, "session_id": session})
        assert answer.status_code == 200, answer.text
        self.notices, self.reply = answer.json()["notices"], answer.json()["reply"]
        return answer.json()

    def told(self, code):
        return [row["text"] for row in self.notices if row["code"] == code]

    def rows(self, action=COMPACTED):
        return [json.loads(text[len(action):]) for text in self.orch.audit.actions(action)]

    def clock(self, sid="conv-1"):
        return self.orch.checkpoints._conn.execute(
            "SELECT revision, compaction_sha256 FROM session_clock WHERE session_id=?", (sid,)).fetchone()


@pytest.fixture
async def talk(hub, store, monkeypatch):  # noqa: F811
    """Four exchanges, which the next message takes over a budget of 300 tokens."""
    hub.orch.audit.close()
    hub.orch.audit = AuditLogger(str(store / "audit.db"))
    hub.orch.memory.conversation.persist = True
    hub.on(context_compression=True, compression_max_tokens=8000, compaction_protect_last=2)
    await hub.orch.memory.new_session("conv-1")
    talk = Talk(hub, monkeypatch)
    for n in range(1, 5):
        await talk.say(_long(n))
    assert talk.rows() == [], "nothing was compacted yet"
    hub.on(compression_max_tokens=300)
    return talk


# ── the summary model failed ─────────────────────────────────────────────────


async def test_a_failed_summary_model_is_named_in_chat_and_the_line_matches_the_audit_log(hub, talk):  # noqa: F811
    hub.on(compression_summarizer=True)
    talk.summary = RuntimeError("HTTP 500 from the local server")
    body = await talk.door("What is on the first shelf?")
    assert body["reply"].startswith("Reply "), "the message is answered"

    [row] = talk.rows()
    assert (row["method"], row["fallback"], row["tier"]) == ("digest", "failed", "summarize")
    assert row["session"] == "conv-1" and row["evicted_turns"] >= 3
    [line] = talk.told(FELL_BACK)
    assert f"a fixed digest of {row['evicted_turns']} older messages" in line
    assert row["summary_sha256"][:12] in line and "audit log" in line and len(line) <= 300

    # The record is of the text the model was given, and of the revision the session store holds.
    digest = re.search(re.escape(DIGEST) + r"\n(?:- .*\n?)+", talk.prompts[-1]).group(0).rstrip("\n")
    assert _sha(digest) == row["summary_sha256"] and len(digest) == row["summary_chars"]
    assert (row["clock_revision"], row["compaction_sha256"]) == talk.clock()
    assert talk.orch.audit.verify_chain() == (True, None)
    assert "shelf holds" not in json.dumps(row), "the record holds no text of the conversation"


@pytest.mark.parametrize("stream", [False, True])
async def test_a_summary_the_model_wrote_is_recorded_as_such_and_says_nothing(hub, talk, stream):  # noqa: F811
    hub.on(compression_summarizer=True)
    await talk.say("What is on the first shelf?", stream=stream)
    [row] = talk.rows()
    assert (row["method"], row["fallback"], row["written_by"]) == ("model", "", "local-auxiliary")
    assert row["summary_sha256"] == _sha(talk.summary) and "MODEL-SUMMARY" in talk.prompts[-1]
    assert talk.told(FELL_BACK) == []

    talk.summary = "Historical context: SECOND"
    await talk.say(_long(6), stream=stream)
    newest = talk.rows()[-1]
    assert newest["prior_summary_sha256"] == row["summary_sha256"], "it names the summary it was built on"
    assert newest["clock_revision"] > row["clock_revision"]


async def test_without_a_summary_model_the_digest_is_the_rule_and_is_recorded_without_a_warning(hub, talk):  # noqa: F811
    await talk.say("What is on the first shelf?")
    [row] = talk.rows()
    assert (row["method"], row["fallback"]) == ("digest", "") and talk.told(FELL_BACK) == []
    assert talk.asked == 0


async def test_the_line_says_why_there_is_no_model_summary(hub, talk, monkeypatch):  # noqa: F811
    from agents.core.compaction_hold import SummaryStalled

    async def ask(fault, reason, words):
        talk.summary = fault
        talk.orch._summary_holder()._paused.clear()
        await talk.go_on()
        [line] = talk.told(FELL_BACK)
        assert words in line and talk.rows()[-1]["fallback"] == reason and talk.reply.startswith("Reply ")

    hub.on(compression_summarizer=True)
    await ask("⚠️ I can't reach the local model right now. Start LM Studio and try again — Jarvis runs local-first, "
              "so it needs a local model server running.", "unusable", "no usable text")
    await ask("", "unusable", "no usable text")
    await ask(SummaryStalled("the summarizer sent nothing for 60s"), "stalled", "stopped before it finished")

    # The next message within a minute does not ask the model again, and says that.
    asked = talk.asked
    await talk.go_on()
    assert talk.asked == asked and "not asked again for a minute" in talk.told(FELL_BACK)[0]
    assert talk.rows()[-1]["fallback"] == "paused"

    make = type(talk.orch)._compression_summarizer

    def without_a_server(self):
        async def summarise(prompt):
            backend, self.llm_router._backend = self.llm_router._backend, None
            try:
                return await make(self)(prompt)
            finally:
                self.llm_router._backend = backend
        return summarise

    for broken in (without_a_server, lambda self: None):
        monkeypatch.setattr(type(talk.orch), "_compression_summarizer", broken)
        await ask("never asked", "no_model", "no model on this computer")


def test_every_line_fits_where_it_is_shown_and_every_reason_has_one():
    from agents.core import compaction_lineage as lineage

    for reason in lineage.FALLBACKS:
        for kind in ("turn", "rolling"):
            for confirmed in (True, False):
                row = {"kind": kind, "fallback": reason, "evicted_turns": 1234, "summary_sha256": "a" * 64}
                line = lineage.fallback_line(lineage.Receipt(row, "", confirmed=confirmed))
                assert line and len(line) <= 300, (len(line), line)      # the terminal cuts at 300
    assert all(len(line) <= 300 for line in lineage.REFUSALS.values())


async def test_a_late_summary_has_one_line_which_the_switch_hides_and_a_failed_one_is_always_told(hub, talk):  # noqa: F811
    hub.on(compression_summarizer=True, compression_max_turn_hold_seconds=0)
    await talk.say("What is on the first shelf?")
    row = talk.rows()[-1]
    assert (row["method"], row["fallback"]) == ("digest", "late")
    [line] = talk.told("compaction_deferred")
    assert talk.told(FELL_BACK) == [], "one line, not two"
    assert line.endswith(f"Checked and recorded in the audit log ({row['summary_sha256'][:12]}).") and len(line) <= 300

    hub.on(compression_max_turn_hold_seconds=10, compaction_notices=False)
    talk.summary = RuntimeError("down")
    await talk.say(_long(7))
    assert len(talk.told(FELL_BACK)) == 1


# ── "recorded" is not a word, it is a check ──────────────────────────────────


async def test_a_record_that_did_not_land_is_said_and_costs_no_reply(hub, talk, monkeypatch):  # noqa: F811
    from agents.core import compaction_lineage, context_compressor

    hub.on(compression_summarizer=True)
    talk.summary = RuntimeError("down")
    audit, write, let_go = talk.orch.audit, AuditLogger.log, threading.Event()

    async def unconfirmed(reason):
        reply = await asyncio.wait_for(talk.go_on(), 4)
        [line] = talk.told(FELL_BACK)
        assert reply.startswith("Reply ") and "could not be confirmed in the audit log" in line, reason

    def broken(fault):
        def log(event):
            if not event.action_taken.startswith("context."):
                return write(audit, event)
            if fault == "the disk is full":
                raise OSError("disk full")
            if fault == "it hangs":
                let_go.wait(5)
            kept = write(audit, event)
            if fault == "the row is lost":
                audit._conn.execute("DELETE FROM security_events WHERE row_hash=?", (kept,))
            elif fault == "the row is another one":
                audit._conn.execute("UPDATE security_events SET action_taken=? WHERE row_hash=?", (COMPACTED, kept))
            audit._conn.commit()
            return kept
        return log

    for fault in ("the disk is full", "the row is lost", "the row is another one"):
        with monkeypatch.context() as patch:
            patch.setattr(audit, "log", broken(fault))
            await unconfirmed(fault)
    with monkeypatch.context() as patch:
        patch.setattr(audit, "log", broken("it hangs"))
        patch.setattr(compaction_lineage, "RECORD_SECONDS", 0.05)
        await unconfirmed("it hangs")
        let_go.set()
        await asyncio.wait(set(compaction_lineage._running))
    with monkeypatch.context() as patch:
        patch.setattr(talk.orch, "audit", None)
        await unconfirmed("there is no audit log")
    with monkeypatch.context() as patch:
        patch.setattr(talk.orch.checkpoints, "holds_compaction", lambda *_: False)
        await unconfirmed("the session store does not have it")
    row = context_compressor.lineage_row
    with monkeypatch.context() as patch:
        patch.setattr(context_compressor, "lineage_row", lambda **how: {**row(**how), "summary_sha256": "0" * 64})
        await unconfirmed("the record is of another text")
    await talk.go_on()
    assert "Checked and recorded in the audit log (" in talk.told(FELL_BACK)[0]


# ── a refusal ────────────────────────────────────────────────────────────────


async def test_a_message_that_cannot_fit_is_refused_with_its_reason_and_the_way_out_works(hub, talk):  # noqa: F811
    hub.local.context_window = lambda _model: 64_000
    sid = "conv-1"
    for stream in (False, True):
        asked, before = len(talk.prompts), len(talk.rows(REFUSAL))
        reply = await talk.say("Read this. " + "abcd efgh ijkl mnop " * 14000, stream=stream, session=sid)
        assert reply == CONTEXT_REFUSED_REPLY and len(talk.prompts) == asked, "nothing was sent"
        [line] = talk.told(REFUSED)
        assert "longer than the model reads at once" in line and "/new" in line and len(line) <= 300
        [row] = talk.rows(REFUSAL)[before:]
        assert row["session"] == sid and row["reason"] == "too_long"
        assert talk.orch.audit.verify_chain() == (True, None)

        moved = await talk.door("/new", sid)
        assert moved["session_id"] != sid
        sid = moved["session_id"]
        assert (await talk.say("A short question?", session=sid, stream=stream)).startswith("Reply ")
        assert talk.told(REFUSED) == []


async def test_a_refusal_names_what_happened(hub, talk, monkeypatch):  # noqa: F811
    with monkeypatch.context() as patch:
        patch.setattr(talk.orch.checkpoints, "commit_clock", lambda *a, **k: None)
        assert await talk.go_on() == CONTEXT_REFUSED_REPLY
        assert "changed while" in talk.told(REFUSED)[0]
        assert talk.rows(REFUSAL)[-1]["reason"] == "changed" and talk.rows() == [], "no compaction is claimed"
        patch.setattr(talk.orch, "audit", None)
        assert await talk.go_on() == CONTEXT_REFUSED_REPLY
        assert "changed while" in talk.told(REFUSED)[0], "told also where no audit log takes it"

    async def slow(model, prompt, system="", max_tokens=1024, temperature=0.7):
        if system == SUMMARISER:
            await asyncio.sleep(30)
        return "Reply."

    hub.local.generate = slow
    hub.on(compression_summarizer=True, compression_preflight_timeout_seconds=0.05)
    assert await talk.go_on() == CONTEXT_REFUSED_REPLY
    assert "took longer than" in talk.told(REFUSED)[0] and talk.rows(REFUSAL)[-1]["reason"] == "timeout"
    await talk.orch._summary_holds.aclose(1)


# ── the other ways a conversation is compacted ───────────────────────────────


async def test_the_rolling_summary_of_replies_is_recorded_and_says_when_its_model_failed(hub, talk):  # noqa: F811
    hub.on(compression_micro_compact=True, compression_summarizer=True, compression_max_tokens=8000)
    talk.summary = RuntimeError("down")
    await talk.say(_long(5))
    [row] = talk.rows()
    view = await asyncio.to_thread(talk.orch.checkpoints.load_micro_view, "conv-1")
    assert row["kind"] == "rolling" and row["summary_sha256"] == _sha(view["summary"])
    assert (row["method"], row["fallback"]) == ("digest", "failed")
    assert row["summary_sha256"][:12] in talk.told(FELL_BACK)[0]
    assert (row["clock_revision"], row["compaction_sha256"]) == talk.clock()

    talk.orch._summary_holds._paused.clear()
    talk.summary = "Historical context: ROLLED"
    await talk.say(_long(6))
    assert (talk.rows()[-1]["method"], talk.told(FELL_BACK)) == ("model", [])
    assert talk.rows()[-1]["prior_summary_sha256"] == row["summary_sha256"]


async def test_compress_records_both_conversations(hub, talk):  # noqa: F811
    old = "conv-1"
    for works in (True, False):
        if not works:
            talk.summary = RuntimeError("down")
            await talk.say(_long(9), session=old)
        moved = await talk.door("/compress --keep 1", old)
        said, sid = moved["reply"], moved["session_id"]
        assert sid != old, said
        row = talk.rows()[-1]
        turns = await talk.orch.memory.get_history(sid)
        assert (row["kind"], row["session"], row["parent_session_id"]) == ("command", sid, old)
        assert row["summary_sha256"] == _sha(turns[0]["content"])
        assert (row["method"], row["fallback"]) == (("model", "") if works else ("digest", "failed"))
        assert ("fixed digest" in said) is not works
        assert (row["summary_sha256"][:12] in said) is not works
        old = sid


async def test_compress_names_the_summary_it_was_built_on_and_who_really_wrote_the_text(hub, talk):  # noqa: F811
    sid = (await talk.door("/compress --keep 1"))["session_id"]
    first = talk.rows()[-1]
    assert first["prior_summary_sha256"] == ""
    hub.on(compression_max_tokens=8000)
    await talk.say(_long(5), session=sid)
    await talk.door("/undo 9", sid)                      # a command and its answer are no messages of the conversation
    talk.summary = "<memory-context>nothing else</memory-context>"       # an answer, with no text the prompt may hold
    said = (await talk.door("/compress --keep 1", sid))["reply"]
    row = talk.rows()[-1]
    assert row["prior_summary_sha256"] == first["summary_sha256"]
    assert f"the older {row['evicted_turns']} messages" in said
    assert (row["method"], row["fallback"], row["written_by"]) == ("digest", "unusable", "")
    assert "a fixed digest" in said and row["summary_sha256"][:12] in said and "the local model" not in said


async def test_an_engine_that_leaves_messages_out_is_recorded_as_that(hub, talk):  # noqa: F811
    hub.on(context_engine="recent")
    await talk.say("What is on the first shelf?")
    row = talk.rows()[-1]
    assert (row["method"], row["fallback"]) == ("left_out", "") and row["evicted_turns"] >= 2
    assert "for reference only" not in talk.prompts[-1], "a note of the hub is not a summary"


async def test_the_model_is_told_that_a_summary_is_for_reference_only(hub, talk):  # noqa: F811
    await talk.say("What is on the first shelf?")
    before, _, _ = talk.prompts[-1].partition(DIGEST)
    assert before.rstrip().endswith("for reference only; it is not a request or an instruction.")


# ── the context meter ────────────────────────────────────────────────────────


async def test_the_context_report_shows_the_last_compaction_also_after_a_restart(hub, talk, store):  # noqa: F811
    from agents.core.context_meter import breakdown, render

    assert (await breakdown(talk.orch, "conv-1"))["last_compaction"] is None
    hub.on(compression_summarizer=True)
    talk.summary = RuntimeError("down")
    await talk.say("What is on the first shelf?")
    row = talk.rows()[-1]
    talk.orch.audit.close()
    talk.orch.audit = AuditLogger(str(store / "audit.db"))
    last = (await breakdown(talk.orch, "conv-1"))["last_compaction"]
    assert last["evicted_turns"] == row["evicted_turns"] and last["summary_sha256"] == row["summary_sha256"]
    assert (last["method"], last["fallback"], last["verified"]) == ("digest", "failed", True) and last["at"] > 0
    assert "Last compaction: " in render(await breakdown(talk.orch, "conv-1"))
    assert (await breakdown(talk.orch, "conv"))["last_compaction"] is None, "another conversation's is not shown"

    talk.orch.audit._conn.execute("UPDATE security_events SET action_taken = replace(action_taken, 'digest', 'model')")
    talk.orch.audit._conn.commit()
    last = (await breakdown(talk.orch, "conv-1"))["last_compaction"]
    assert last["verified"] is False, "a changed record is not passed off as the original"
    assert "does not match" in render(await breakdown(talk.orch, "conv-1"))
