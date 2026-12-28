"""H427 — a required pre-compression checkpoint counts only once its write was read back.

With ``memory.compression_checkpoint_required`` on, a checkpoint provider that raised kept the
transcript, but one that merely returned counted as landed. The transcript archive decides what
it already holds from an index it keeps in memory, so when its file was emptied or replaced under
a running hub it wrote nothing, returned, and the summary replaced turns the file no longer held.
Now a checkpoint provider's ``verify_pre_compress`` must answer ``True`` after its write (the
archive reads its file again from disk), and in the hub a provider that offers no such read-back
does not count.
"""
from __future__ import annotations

import sys
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

repo_root = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(repo_root))
sys.path.insert(0, str(repo_root / "agents"))

from agents.core.context_compressor import ContextCompressor
from agents.core.memory import precompress as pc
from agents.core.memory.precompress import CheckpointAborted, TranscriptArchive
from tests.test_h427_precompress_checkpoint import LONG, TURNS, _Audit, _Provider, _store, _stub

NOT_READ_BACK = "transcript_archive failed the pre-compress checkpoint: CheckpointUnverified"
NOTHING_LANDED = "No active memory provider completed pre-compress checkpoint API v2"


class _Verifying(_Provider):
    """A checkpoint provider that can read its write back; ``answer`` is what the read-back says."""

    def __init__(self, name="v", answer=True):
        super().__init__(name)
        self.answer, self.read_backs = answer, []

    async def verify_pre_compress(self, messages, *, session_id="", checkpoint_api_version=0):
        self.read_backs.append({"messages": messages, "session": session_id, "version": checkpoint_api_version,
                                "after_writes": len(self.calls)})
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer


# ── the stated check: an archive emptied under a running hub ─────────────────────

async def test_when_required_an_emptied_archive_keeps_the_transcript_and_the_next_checkpoint_writes_again(tmp_path):
    audit, archive = _Audit(), TranscriptArchive(tmp_path)

    async def checkpoint():
        return await pc.run_checkpoint([archive], TURNS[:2], TURNS, required=True, session_id="s", audit=audit)

    await checkpoint()
    archive.path_for("s").write_bytes(b"")                 # emptied while the index in memory still lists them
    with pytest.raises(CheckpointAborted) as err:
        await checkpoint()
    assert str(err.value) == NOT_READ_BACK and archive.read("s") == []
    assert (await checkpoint())["verified"] == ["transcript_archive"]      # written again, then read back
    assert [r["content"] for r in archive.read("s")] == ["turn 0", "turn 1"]
    assert [row[0] for row in audit.rows] == [pc.AUDIT_CHECKPOINT, pc.AUDIT_ABORT, pc.AUDIT_CHECKPOINT]
    assert [row[1].get("archived") for row in audit.rows] == [2, None, 2]
    assert audit.rows[1][1] == {"session": "s", "evicted": 2, "provider": "transcript_archive",
                                "reason": NOT_READ_BACK, "required": True}


async def test_in_the_hub_a_required_checkpoint_is_read_back_before_turns_are_summarised_away(tmp_path):
    from agents.core.orchestrator import Orchestrator

    manager, archive, audit = _store(tmp_path), TranscriptArchive(tmp_path / "arch"), _Audit()
    pc.set_default_providers([archive])                     # what a hub runs when nothing was registered
    try:
        stub = _stub(manager, required=True, audit=audit)
        out = await Orchestrator._history_for_prompt(stub, 10)
        assert "[summary of earlier conversation]" in out and manager.clock_snapshot("a").revision == 1
        evicted = [t["content"] for t in LONG[2:-6]]
        assert [r["content"] for r in archive.read("a")] == evicted

        archive.path_for("a").write_bytes(b"")              # emptied under the running hub
        out = await Orchestrator._history_for_prompt(stub, 10)
        assert "[summary" not in out and all(t["content"] in out for t in LONG)
        assert audit.rows[-1] == (pc.AUDIT_ABORT, {"session": "a", "evicted": len(evicted), "required": True,
                                                   "provider": "transcript_archive", "reason": NOT_READ_BACK})
        assert manager.clock_snapshot("a").revision == 1    # nothing committed

        out = await Orchestrator._history_for_prompt(stub, 10)      # the next turn writes them again
        assert "[summary of earlier conversation]" in out and manager.clock_snapshot("a").revision == 2
        assert [r["content"] for r in archive.read("a")] == evicted
        assert audit.rows[-1][0] == pc.AUDIT_CHECKPOINT and audit.rows[-1][1]["archived"] == len(evicted)
        assert audit.rows[-1][1]["verified"] == ["transcript_archive"]
    finally:
        pc.set_default_providers(None)
        manager.close()


async def test_a_prompt_that_cannot_fit_is_refused_while_the_archive_does_not_read_back(tmp_path):
    from agents.core.conversation_clock import CompactionClockRefused
    from agents.core.orchestrator import Orchestrator

    manager, archive = _store(tmp_path), TranscriptArchive(tmp_path / "arch")
    roomy = _stub(manager, required=True, providers=[archive])
    assert "[summary of earlier conversation]" in await Orchestrator._history_for_prompt(roomy, 10)
    archive.path_for("a").write_bytes(b"")
    used = sum(ContextCompressor.estimate_tokens(t["content"]) for t in LONG)
    tight = _stub(manager, required=True, providers=[archive], window=used)
    with pytest.raises(CompactionClockRefused):
        await Orchestrator._history_for_prompt(tight, 10)
    # The same message sent again: the turns are written again, read back, and the summary is used.
    assert "[summary of earlier conversation]" in await Orchestrator._history_for_prompt(tight, 10)
    assert [r["content"] for r in archive.read("a")] == [t["content"] for t in LONG[2:-6]]
    manager.close()


# ── the contract ─────────────────────────────────────────────────────────────────

async def test_when_required_a_checkpoint_counts_once_its_write_was_read_back():
    audit, provider = _Audit(), _Verifying("archive")
    got = await pc.run_checkpoint([provider], TURNS[1:3], TURNS, required=True, session_id="s1", audit=audit)
    assert got == {"evicted": 2, "providers": ["archive"], "failed": [], "verified": ["archive"]}
    # Asked once, after the write, with exactly the evicted turns.
    assert provider.read_backs == [{"messages": TURNS[1:3], "session": "s1", "version": 2, "after_writes": 1}]
    assert audit.rows == [(pc.AUDIT_CHECKPOINT, {"session": "s1", "evicted": 2, "archived": 2,
                                                 "providers": ["archive"], "failed": [], "required": True,
                                                 "verified": ["archive"]})]


@pytest.mark.parametrize("answer", [False, None, 1, "yes", {"ok": True}])
async def test_when_required_a_read_back_that_does_not_confirm_aborts_at_once(answer, caplog):
    audit, unsure, later = _Audit(), _Verifying("archive", answer), _Verifying("later")
    with pytest.raises(CheckpointAborted) as err:
        await pc.run_checkpoint([unsure, later], TURNS[:2], TURNS, required=True, session_id="s", audit=audit)
    assert str(err.value) == "archive failed the pre-compress checkpoint: CheckpointUnverified"
    assert isinstance(err.value.__cause__, pc.CheckpointUnverified)
    assert unsure.calls and unsure.read_backs and later.calls == []     # it wrote and could not prove it
    assert audit.rows == [(pc.AUDIT_ABORT, {"session": "s", "evicted": 2, "provider": "archive",
                                            "reason": str(err.value), "required": True})]
    assert any("stays uncompressed" in r.getMessage() for r in caplog.records)


async def test_when_required_a_read_back_that_raises_aborts():
    provider = _Verifying("archive", OSError("unreadable"))
    with pytest.raises(CheckpointAborted) as err:
        await pc.run_checkpoint([provider], TURNS[:1], TURNS, required=True)
    assert str(err.value) == "archive failed the pre-compress checkpoint: OSError"
    assert isinstance(err.value.__cause__, OSError)


async def test_a_read_back_that_is_not_callable_fails_closed():
    provider = SimpleNamespace(checkpoint_api_version=2, name="x", verify_pre_compress=True,
                               on_pre_compress=lambda messages: None)
    with pytest.raises(CheckpointAborted) as err:
        await pc.run_checkpoint([provider], TURNS[:1], TURNS, required=True)
    assert str(err.value) == "x failed the pre-compress checkpoint: TypeError"


async def test_when_not_required_nothing_is_read_back():
    audit, provider = _Audit(), _Verifying("archive", answer=False)
    got = await pc.run_checkpoint([provider], TURNS[:2], TURNS, required=False, audit=audit)
    assert got == {"evicted": 2, "providers": ["archive"], "failed": []}      # the answer it always gave
    assert provider.read_backs == []
    assert audit.rows == [(pc.AUDIT_CHECKPOINT, {"session": "", "evicted": 2, "archived": 2,
                                                 "providers": ["archive"], "failed": [], "required": False})]


async def test_the_read_back_gets_the_evicted_turns_whatever_was_done_to_an_earlier_copy():
    class _ChangesItsCopy(_Verifying):
        async def on_pre_compress(self, messages, **kwargs):
            messages[0]["content"] = "changed"
            del messages[1:]

        async def verify_pre_compress(self, messages, **kwargs):
            self.read_backs.append([dict(m) for m in messages])
            messages[0]["content"] = "changed again"
            return True

    first, second = _ChangesItsCopy("a"), _ChangesItsCopy("b")
    await pc.run_checkpoint([first, second], TURNS[:2], TURNS, required=True)
    assert first.read_backs == [TURNS[:2]] and second.read_backs == [TURNS[:2]]


async def test_a_synchronous_read_back_runs_off_the_event_loop():
    seen = {}

    class _Sync:
        checkpoint_api_version = 2

        def on_pre_compress(self, messages):
            return None

        def verify_pre_compress(self, messages, session_id=""):
            seen["thread"], seen["session"] = threading.get_ident(), session_id
            return True

    got = await pc.run_checkpoint([_Sync()], TURNS[:1], TURNS, required=True, session_id="s")
    assert got["verified"] == ["_Sync"]
    assert seen["thread"] != threading.get_ident() and seen["session"] == "s"


async def test_a_provider_on_an_old_contract_is_not_asked_to_read_back():
    old = _Verifying("old", answer=False)
    old.checkpoint_api_version = 1
    got = await pc.run_checkpoint([old, _Verifying("good")], TURNS[:1], TURNS, required=True)
    assert got["providers"] == ["good"] and got["verified"] == ["good"] and old.read_backs == []


async def test_verified_only_a_provider_that_cannot_read_back_sees_the_turns_and_does_not_count(caplog):
    audit, plain = _Audit(), _Provider("plain")
    with pytest.raises(CheckpointAborted) as err:
        await pc.run_checkpoint([plain], TURNS[:1], TURNS, required=True, session_id="s", audit=audit,
                                verified_only=True)
    assert str(err.value) == NOTHING_LANDED and plain.calls
    assert audit.rows == [(pc.AUDIT_ABORT, {"session": "s", "evicted": 1, "provider": "", "required": True,
                                            "reason": NOTHING_LANDED})]
    assert any("plain" in r.getMessage() and "read-back" in r.getMessage() for r in caplog.records)   # says why

    got = await pc.run_checkpoint([plain, _Verifying("archive")], TURNS[:1], TURNS, required=True,
                                  verified_only=True)
    assert got == {"evicted": 1, "providers": ["archive"], "failed": [], "verified": ["archive"]}


async def test_verified_only_a_failing_checkpoint_still_aborts_at_once():
    bad, later = _Provider("plain", RuntimeError("disk")), _Verifying("archive")
    with pytest.raises(CheckpointAborted) as err:
        await pc.run_checkpoint([bad, later], TURNS[:1], TURNS, required=True, verified_only=True)
    assert str(err.value) == "plain failed the pre-compress checkpoint: RuntimeError" and later.calls == []


async def test_verified_only_means_nothing_while_the_checkpoint_is_not_required():
    got = await pc.run_checkpoint([_Provider("plain")], TURNS[:1], TURNS, required=False, verified_only=True)
    assert got == {"evicted": 1, "providers": ["plain"], "failed": []}


# ── the transcript archive ───────────────────────────────────────────────────────

def test_the_archive_declares_a_read_back():
    assert callable(getattr(TranscriptArchive, "verify_pre_compress", None))


def test_the_archive_reads_its_file_back(tmp_path):
    archive = TranscriptArchive(tmp_path)
    assert archive.verify_pre_compress(TURNS[:1], session_id="s") is False        # never written
    archive.on_pre_compress(TURNS[:2], session_id="s")
    assert archive.verify_pre_compress(TURNS[:2], session_id="s") is True
    assert archive.verify_pre_compress(TURNS[:3], session_id="s") is False        # one of them is not there
    assert archive.verify_pre_compress(TURNS[:2], session_id="other") is False    # another session's file
    assert archive.verify_pre_compress(TURNS[:2], session_id="s", evidence_messages=TURNS,
                                       require_checkpoint=True, checkpoint_api_version=2) is True


def test_the_archive_does_not_take_its_index_for_the_file(tmp_path):
    """The file is emptied under a running hub while the index kept in memory still lists the turns."""
    archive = TranscriptArchive(tmp_path)
    archive.on_pre_compress(TURNS[:2], session_id="s")
    archive.path_for("s").write_bytes(b"")
    archive.on_pre_compress(TURNS[:2], session_id="s")                             # answers from the index
    assert archive.verify_pre_compress(TURNS[:2], session_id="s") is False        # the file answers
    assert archive.read("s") == []                                                 # reading back writes nothing
    assert archive.on_pre_compress(TURNS[:2], session_id="s") == {"archived": 2, "known": 2}   # written again
    assert archive.verify_pre_compress(TURNS[:2], session_id="s") is True
    assert [r["content"] for r in archive.read("s")] == ["turn 0", "turn 1"]


@pytest.mark.parametrize("damage", ["removed", "replaced", "cut"])
def test_a_file_that_no_longer_holds_the_turns_does_not_read_back(tmp_path, damage):
    archive = TranscriptArchive(tmp_path / "arch")
    archive.on_pre_compress(TURNS[:2], session_id="s")
    path = archive.path_for("s")
    if damage == "removed":
        path.unlink()
    elif damage == "replaced":                         # an older copy put back over the file
        older = TranscriptArchive(tmp_path / "older")
        older.on_pre_compress(TURNS[2:], session_id="s")
        path.write_bytes(older.path_for("s").read_bytes())
    else:                                              # the last record cut short
        path.write_bytes(path.read_bytes()[:-20])
    assert archive.verify_pre_compress(TURNS[:2], session_id="s") is False
    assert archive.verify_pre_compress(TURNS[:1], session_id="s") is (damage == "cut")


def test_a_file_that_cannot_be_read_is_an_error_never_a_yes(tmp_path):
    archive = TranscriptArchive(tmp_path)
    archive.path_for("s").mkdir(parents=True)                                      # a folder where the file belongs
    with pytest.raises(OSError):
        archive.verify_pre_compress(TURNS[:1], session_id="s")


# ── the hub ──────────────────────────────────────────────────────────────────────

async def test_in_the_hub_a_registered_provider_that_cannot_read_its_write_back_does_not_count(tmp_path):
    from agents.core.orchestrator import Orchestrator

    manager, audit, plain = _store(tmp_path), _Audit(), _Provider("memory")
    out = await Orchestrator._history_for_prompt(_stub(manager, required=True, providers=[plain], audit=audit), 10)
    assert "[summary" not in out and plain.calls            # it saw the turns, which proves nothing
    assert audit.rows == [(pc.AUDIT_ABORT, {"session": "a", "evicted": 2, "provider": "", "required": True,
                                            "reason": NOTHING_LANDED})]
    assert manager.clock_snapshot("a").revision == 0
    out = await Orchestrator._history_for_prompt(_stub(manager, required=False, providers=[plain]), 10)
    assert "[summary of earlier conversation]" in out       # without the requirement: best effort, as before
    manager.close()


async def test_in_the_hub_a_registered_provider_that_reads_its_write_back_counts(tmp_path):
    from agents.core.orchestrator import Orchestrator

    manager, audit, provider = _store(tmp_path), _Audit(), _Verifying("memory")
    out = await Orchestrator._history_for_prompt(_stub(manager, required=True, providers=[provider], audit=audit), 10)
    assert "[summary of earlier conversation]" in out and manager.clock_snapshot("a").revision == 1
    assert provider.read_backs and provider.read_backs[0]["session"] == "a"
    assert audit.rows[-1][0] == pc.AUDIT_CHECKPOINT and audit.rows[-1][1]["verified"] == ["memory"]
    manager.close()
