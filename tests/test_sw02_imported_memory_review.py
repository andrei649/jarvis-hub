"""SW-02: facts that `nerva import apply` queued are read, approved and rejected in the one memory review.

"A person can read each imported fact with its source file and approve or reject it, after which
an approved fact is found in a new chat and a rejected one never is." The first test is that
sentence on the hub a person runs; the others are its edges, on the hub's own routes and commands.
"""

from __future__ import annotations

import asyncio
import io
import json
import os
import sqlite3
import sys
from contextlib import closing
from pathlib import Path

import pytest

repo_root = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(repo_root))
sys.path.insert(0, str(repo_root / "agents"))

from agents.cli import nerva  # noqa: E402
from agents.core.commands import build_default_registry  # noqa: E402
from agents.core.learning import memory_proposals as mp  # noqa: E402
from agents.core.learning.memory_proposals import MemoryProposalStore  # noqa: E402
from tests.support.fake_openai_server import FakeOpenAIServer  # noqa: E402
from tests.support.rehearsal_hub import rehearsal  # noqa: E402
from tests.test_h443_review_loop import (  # noqa: E402,F401
    ADMIN,
    OWNER_TELEGRAM,
    OWNER_WEB,
    _rings,
    hub,
)

KEEP, DROP, LATER = "Favourite editor: Vim", "The spare key is under the blue pot", "Likes short answers"


def _hermes(home: Path, *lines: str) -> Path:
    source = home / ".hermes" / "memories" / "MEMORY.md"
    source.parent.mkdir(parents=True, exist_ok=True)
    source.write_text("# Memory\n\n" + "\n".join(lines) + "\n", encoding="utf-8")
    return source


def _apply(environ, home: Path, *source: str) -> str:
    """`nerva import apply` for the installs in *home*, into the profile *environ* selects."""
    out = io.StringIO()
    code = nerva.main(["import", "apply", *(source or ("--from", "hermes")), "--home", str(home), "--only", "memory"],
                      context=nerva.Context(environ=environ, out=out, err=out))
    assert code == 0, out.getvalue()
    return out.getvalue()


@pytest.mark.timeout(240)          # two starts of a real hub, the first without compiled files
def test_an_imported_fact_is_read_with_its_file_and_only_the_approved_one_reaches_a_new_chat(tmp_path):
    source = _hermes(tmp_path / "copy", f"- {KEEP}", f"- {DROP}", f"- {LATER}")
    with FakeOpenAIServer() as model, rehearsal(tmp_path, model=model) as real:
        profile = {"JARVIS_HOME": str(real.folder / "data"), "JARVIS_PROFILE": real.profile}
        said = _apply(profile, tmp_path / "copy")
        assert (real.data / "imports" / "imports.db").is_file()
        assert "3 queued" in said and "nerva memory pending" in said

        real.start()
        real.json("PUT", "/api/admin/settings/cognition", {"values": {"enabled": True, "memory_enabled": True}})
        waiting = {row["operations"][0]["text"]: row for row in real.json("GET", "/api/memory/proposals")["pending"]}
        assert set(waiting) == {KEEP, DROP, LATER}
        assert all(row["imported"] == [{"source": "hermes", "file": str(source)}] for row in waiting.values())
        listed = real.json("POST", "/chat", {"message": "/memory pending"})["reply"]
        for text, row in waiting.items():
            assert text in listed and row["id"] in listed
        assert str(source) in listed
        said = real.json("POST", "/chat", {"message": f"/memory approve {waiting[KEEP]['id']}"})["reply"]
        assert "approved, 1 written" in said
        answer = real.json("POST", f"/api/memory/proposals/{waiting[DROP]['id']}/decide", {"approved": False})
        assert answer["status"] == "rejected"
        real.stop()

        assert "1 already_approved, 1 already_pending, 1 already_rejected" in _apply(profile, tmp_path / "copy")
        real.start()
        (left,) = real.json("GET", "/api/memory/proposals")["pending"]
        assert left["operations"][0]["text"] == LATER, "a decided fact is not asked about again"
        seen = len(model.requests)
        real.json("POST", "/chat", {"message": "/new"})
        real.json("POST", "/chat", {"message": "Which editor do I like?"})
        prompts = json.dumps([sent["body"] for sent in model.requests[seen:]])
        assert "Which editor do I like?" in prompts and KEEP in prompts
        assert "blue pot" not in prompts and LATER not in prompts


# ── the edges, on the hub's own routes and commands ──────────────────────────

def _import(hub, *lines):  # noqa: F811
    source = _hermes(hub.tmp / "copy", *lines)
    return source, _apply(dict(os.environ), hub.tmp / "copy")


def _body(hub):  # noqa: F811
    return hub.client.get("/api/memory/proposals", headers=ADMIN).json()


def _texts(hub):  # noqa: F811
    return {" ".join(op["text"] for op in row["operations"]): row["id"] for row in _body(hub)["pending"]}


def _decide(hub, pid, approved=True):  # noqa: F811
    return hub.client.post(f"/api/memory/proposals/{pid}/decide", json={"approved": approved}, headers=ADMIN).json()


def _say(hub, text, who=OWNER_WEB):  # noqa: F811
    return asyncio.run(build_default_registry().dispatch(text, orch=hub.orch, principal=who)).reply


def _restart(hub):  # noqa: F811
    hub.store = hub.orch.memory_proposals = MemoryProposalStore(hub.ledger)


def test_an_import_beside_a_running_hub_is_listed_and_the_card_carries_no_fact_or_path(hub):  # noqa: F811
    assert _body(hub)["pending"] == [] and not (hub.tmp / "imports").exists()
    source, said = _import(hub, f"- {KEEP}")
    assert "1 imported fact waits for you" in said
    (row,) = _body(hub)["pending"]
    assert (row["origin"], row["reason"], row["tainted"]) == ("memory_import", "imported_memory", True)
    (card,) = hub.queue.list("pending")
    assert "Vim" not in json.dumps(card) and str(source.parent) not in json.dumps(card)
    assert _rings(hub) == ([], []) and _body(hub)["pending"] == [row], "reading the list again asks nothing new"


def test_the_card_in_the_decision_inbox_decides_an_imported_fact_too(hub):  # noqa: F811
    _import(hub, f"- {KEEP}", f"- {DROP}")
    ids = _texts(hub)
    for text, approved in ((KEEP, True), (DROP, False)):
        card = hub.store.get(ids[text])["card"]
        assert hub.client.post(f"/api/actions/{card}/decide", json={"approved": approved},
                               headers=ADMIN).status_code == 200
    assert _rings(hub)[1] == [KEEP]
    _restart(hub)
    assert _texts(hub) == {} and _rings(hub)[1] == [KEEP]


def test_a_fact_that_could_not_be_saved_still_waits(hub):  # noqa: F811
    hub.settings.put_category("memory", {"core_enabled": False})
    hub.orch.load_runtime_settings()
    _import(hub, f"- {KEEP}")
    first = _texts(hub)[KEEP]
    reply = _decide(hub, first)
    assert reply["status"] == "failed" and reply["proposal"]["operations"][0]["outcome"] == "memory_off"
    said = _say(hub, f"/memory approve {_texts(hub)[KEEP]}")
    assert "it still waits for you" in said
    hub.settings.put_category("memory", {"core_enabled": True})
    hub.orch.load_runtime_settings()
    assert _decide(hub, _texts(hub)[KEEP])["applied"] is True
    assert _texts(hub) == {} and _rings(hub)[1] == [KEEP]


def test_many_facts_come_a_few_at_a_time_and_approve_all_never_covers_one(hub):  # noqa: F811
    lines = [f"note number {n}" for n in range(30)]
    _import(hub, *(f"- {line}" for line in lines))
    body = _body(hub)
    assert len(body["pending"]) == 20 and body["imports"] == {"waiting": 10}
    assert "10 more imported" in _say(hub, "/memory pending")
    said = _say(hub, "/memory approve all")
    assert "one by one" in said and _rings(hub) == ([], [])
    said = _say(hub, "/memory reject all")
    assert said.count("rejected, nothing written") == 20
    assert set(_texts(hub)) == set(lines[20:]) and _body(hub)["imports"] == {"waiting": 0}


def test_other_requests_keep_their_places_and_no_imported_fact_is_counted_as_lost(hub):  # noqa: F811
    for n in range(mp.MAX_PENDING - 3):
        hub.store.propose([{"target": "memory", "text": f"held {n}"}], origin="background_review", session_id="s",
                          reason="write_approval", tainted=n < mp.MAX_UNTRUSTED - 2)
    _import(hub, "- one", "- two", "- three")
    body = _body(hub)
    assert sum(row["origin"] == "memory_import" for row in body["pending"]) == 2
    assert body["imports"] == {"waiting": 1} and body["stats"]["dropped_at_cap"] == 0


def test_a_long_line_is_one_decision_and_is_saved_whole_or_not_at_all(hub):  # noqa: F811
    long = " ".join(f"word{n}" for n in range(90))
    _import(hub, f"- {long}")
    (shown, pid), = _texts(hub).items()
    assert shown == long and len(long) > 300
    for n in range(8):
        hub.living.core.put(f"{n} " + "x" * 230)
    before = _rings(hub)
    reply = _decide(hub, pid)
    assert reply["status"] == "failed" and _rings(hub) == before
    hub.living.core.clear()
    assert _decide(hub, _texts(hub)[long])["applied"] is True
    assert " ".join(_rings(hub)[1]) == long


def test_the_line_is_shown_as_it_was_written_and_separators_are_no_facts(hub):  # noqa: F811
    _import(hub, "Limbă preferată: română", "§", "---", "- **Name**: Ana Test")
    assert set(_texts(hub)) == {"Limbă preferată: română", "**Name**: Ana Test"}


def test_what_the_import_leaves_out_is_said(hub):  # noqa: F811
    _source, said = _import(hub, *(f"- item {n}" for n in range(203)), "x" * 3000)
    assert "memory lines 203 to 206 of " in said and "not imported (at most 200 facts are read" in said


def test_the_same_line_from_two_installs_is_one_question_with_both_files(hub):  # noqa: F811
    home = hub.tmp / "copy"
    hermes = _hermes(home, f"- {KEEP}")
    claw = home / ".openclaw" / "workspace" / "MEMORY.md"
    claw.parent.mkdir(parents=True)
    claw.write_text(f"- {KEEP}\n", encoding="utf-8")
    _apply(dict(os.environ), home, "--from", "all")
    (row,) = _body(hub)["pending"]
    assert {item["file"] for item in row["imported"]} == {str(hermes), str(claw)}
    assert _decide(hub, row["id"], False)["status"] == "rejected"
    _restart(hub)
    assert _texts(hub) == {} and _rings(hub) == ([], [])


def test_the_same_line_in_two_projects_of_one_assistant_names_both_files(hub):  # noqa: F811
    files = [hub.tmp / "copy" / ".claude" / "projects" / name / "memory" / "MEMORY.md" for name in ("one", "two")]
    for file in files:
        file.parent.mkdir(parents=True)
        file.write_text(f"- {KEEP}\n- {KEEP}\n", encoding="utf-8")
    assert "1 queued" in _apply(dict(os.environ), hub.tmp / "copy", "--from", "claude-code")
    (row,) = _body(hub)["pending"]
    assert sorted(item["file"] for item in row["imported"]) == [str(file) for file in files]
    said = _say(hub, "/memory pending")
    assert all(f"from claude-code: {file}" in said for file in files)
    assert _decide(hub, row["id"], False)["status"] == "rejected" and _texts(hub) == {}


def test_a_line_that_an_earlier_version_queued_says_that_it_may_be_cut_and_a_separator_is_not_asked(hub):  # noqa: F811
    """That version kept no line of its own, took "---" for a fact and cut a line at 500 characters."""
    long = ("The boiler is serviced in " + "May and again in " * 40)[:500]
    source, _said = _import(hub, f"- {KEEP}", "- \u00a7x", f"- {long}", f"- {'y' * 499}")
    with closing(sqlite3.connect(hub.tmp / "imports" / "imports.db")) as db:
        db.execute("DELETE FROM imported_line")
        db.execute("UPDATE pending_memory SET object = '---' WHERE object = '\u00a7x'")
        db.commit()
    rows = {" ".join(op["text"] for op in row["operations"]): row["imported"][0]["file"] for row in _body(hub)["pending"]}
    assert len(rows) == 3 and "---" not in rows
    assert [text.replace(" ", "") for text, file in rows.items() if file != str(source)] == [long.replace(" ", "")]
    (note,) = {file.removeprefix(str(source)) for file in rows.values()} - {""}
    assert "cut lines at 500 characters" in note and note in _say(hub, "/memory pending")
    assert _body(hub)["imports"] == {"waiting": 0}


def test_a_decision_the_import_queue_did_not_hear_of_is_not_asked_again(hub, monkeypatch):  # noqa: F811
    from agents.core.learning import imported_memory

    _import(hub, f"- {DROP}")
    pid = _texts(hub)[DROP]

    def busy(self, *args, **kwargs):
        raise sqlite3.OperationalError("database is locked")

    with monkeypatch.context() as patch:
        patch.setattr(imported_memory.PendingMemoryStore, "transition", busy)
        assert _decide(hub, pid, False)["status"] == "rejected"
        _restart(hub)
        assert _texts(hub) == {}
    assert _texts(hub) == {}
    rows = imported_memory.PendingMemoryStore(hub.tmp / "imports" / "imports.db").list()
    assert [row["status"] for row in rows] == ["rejected"]


def test_an_undecided_fact_survives_a_lost_ledger_and_its_time_limit(hub):  # noqa: F811
    _import(hub, f"- {KEEP}")
    first = _texts(hub)[KEEP]
    hub.ledger.unlink()
    _restart(hub)
    second = _texts(hub)[KEEP]
    hub.store._now = lambda: mp._default_now() + mp.PENDING_TTL_S + 60
    _body(hub)
    assert set(_texts(hub)) == {KEEP} and len({first, second, _texts(hub)[KEEP]}) == 3
    assert _rings(hub) == ([], [])


def test_a_forget_ends_what_an_import_left_waiting(hub):  # noqa: F811
    _import(hub, f"- {KEEP}")
    pid = _texts(hub)[KEEP]
    hub.store.clear_memory(hub.queue)
    assert _texts(hub) == {}, "the queue file is erased a moment later: nothing in between asks again"
    assert _decide(hub, pid)["ok"] is False and _rings(hub) == ([], [])


def test_a_damaged_import_file_is_said_and_stops_nothing_else(hub):  # noqa: F811
    (hub.tmp / "imports").mkdir()
    (hub.tmp / "imports" / "imports.db").write_bytes(b"not a database at all" * 100)
    hub.store.propose([{"target": "memory", "text": "held"}], origin="background_review", session_id="s",
                      reason="write_approval")
    body = _body(hub)
    assert [row["origin"] for row in body["pending"]] == ["background_review"]
    assert body["imports"] == {"error": "unreadable"}
    assert "imports.db" in _say(hub, "/memory pending")


def test_telegram_gets_the_id_and_where_to_read_it_and_a_group_or_guest_nothing(hub):  # noqa: F811
    _import(hub, f"- {KEEP}")
    pid = _texts(hub)[KEEP]
    said = _say(hub, "/memory pending", OWNER_TELEGRAM)
    assert pid in said and "Vim" not in said and "MEMORY.md" not in said and "Long-Term Memory" in said
    assert hub.client.get("/api/memory/proposals").status_code in (401, 403)


def test_the_terminal_shows_the_file_and_the_line(hub):  # noqa: F811
    source, _said = _import(hub, f"- {KEEP}")

    class Client:
        def get(self, path):
            return hub.client.get(path, headers=ADMIN).json()

    out = io.StringIO()
    assert nerva.main(["memory", "pending"], context=nerva.Context(
        environ=dict(os.environ), out=out, err=out, client_factory=lambda _env: Client())) == 0
    assert KEEP in out.getvalue() and f"hermes: {source}" in out.getvalue()
