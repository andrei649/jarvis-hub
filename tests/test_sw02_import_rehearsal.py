"""SW-02: a whole move from Hermes, interrupted, repeated and taken back, on a made-up profile.

The commands are read from the numbered steps in ``docs/hermes-preview.md`` (``#whole-move``) and run
as they stand there, in the interpreter of the rehearsal, which writes down every connection that would leave the
machine. What came over is counted through the routes of a real hub.
"""

from __future__ import annotations

import base64
import hashlib
import io
import json
import os
import re
import shlex
import sqlite3
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace

import pytest

from agents.cli import nerva
from agents.core import backup as bk
from agents.core import settings_db
from tests.support.hermes_profile_fixture import (
    APPROVALS,
    CONVERSATIONS,
    FACTS,
    SCHEDULES,
    SECRETS,
    SKILLS,
    hermes_profile,
)
from tests.support.rehearsal_hub import REPO, rehearsal

#: The tokenizer's public word list, which the hub looks for while it starts.
WORDS = "openaipublic.blob.core.windows.net"
#: Runs commands one after another in one process, as a person's window does, and stops at a failure.
RUN = """
import io, json, os, sys
from agents.cli import nerva
for words in json.loads(sys.argv[1]):
    out, err = io.StringIO(), io.StringIO()
    code = nerva.main(words, context=nerva.Context(environ=os.environ, out=out, err=err, inp=io.StringIO()))
    print(json.dumps([code, out.getvalue(), err.getvalue()]), flush=True)
"""
#: The same, ended by the system right after the first conversation is saved: no cleanup of any kind.
CUT_SHORT = """
import os, signal
from scripts import hermes_transfer
real = hermes_transfer.import_turns
def first_one_only(*args, **kwargs):
    real(*args, **kwargs)
    os.kill(os.getpid(), getattr(signal, "SIGKILL", signal.SIGTERM))
hermes_transfer.import_turns = first_one_only
""" + RUN


def steps() -> dict[int, list[str]]:
    """The commands of each numbered step of the guide."""
    text = (REPO / "docs/hermes-preview.md").read_text(encoding="utf-8").split('<a id="whole-move"></a>', 1)[1]
    found: dict[int, list[str]] = {}
    for line in text.split("\n## ", 2)[1].splitlines():
        if number := re.match(r"(\d+)\. ", line):
            found[int(number[1])] = re.findall(r"`nerva ([^`]+)`", line)
    return found


def hashes(root: Path) -> dict[str, str]:
    return {p.relative_to(root).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in root.rglob("*") if p.is_file()}


def content(root: Path) -> dict[str, object]:
    """Every file that an archive would hold: a database by its rows, since a copy of one has other bytes."""
    found: dict[str, object] = {}
    for path in bk._archivable_files(root)[0]:
        name = path.relative_to(root).as_posix()
        if name.startswith(("backups/", "security/")) or name == bk._MANIFEST_NAME or name.endswith(("-wal", "-shm")):
            continue
        if bk.is_state_db(path):
            with closing(sqlite3.connect(path)) as db:
                found[name] = sorted(db.iterdump())          # opening the settings makes its triggers anew, in another order
        else:
            found[name] = path.read_bytes()
    return found


def seen(hub) -> dict[str, list]:
    """What the profile holds, as its hub's own routes tell it."""
    skills = hub.json("GET", "/skills/imported")["imported"]
    waiting = hub.json("GET", "/api/skills/pending")["pending"]
    jobs = hub.json("GET", "/api/jobs")
    return {
        "conversations": sorted(row["title"] or row["id"] for row in hub.json("GET", "/sessions")["sessions"]),
        "skills": sorted((row["name"], row["source"], row["quarantined"]) for row in skills),
        "waiting skills": sorted(row["name"] for row in waiting),
        "facts": sorted(op["text"] for row in hub.json("GET", "/api/memory/proposals")["pending"] for op in row["operations"]),
        "cards": sorted(row["tool"] for row in hub.json("GET", "/api/actions/pending")["actions"]),
        "servers": sorted((row["name"], row["command"] or row["url"], row["connected"], row["imported"] or "")
                          for row in hub.json("GET", "/api/admin/mcp")["servers"]),
        "jobs": sorted((row["name"], row["runnable"], tuple(row["options"].get("deliver") or ()))
                       for row in jobs["jobs"]),
        "scheduled": jobs["scheduler"]["registered"],
        "runs": hub.json("GET", "/api/jobs/runs")["runs"],
    }


class Move:
    """The guide's steps, on one rehearsal."""

    def __init__(self, hub, copy) -> None:
        self.hub, self.copy, self.steps = hub, copy, steps()
        self.values = {"NAME": hub.profile, "NERVA_DATA": str(hub.data), "FOLDER_WITH_HERMES": str(copy.home)}

    def commands(self, *numbers: int, **changes: str) -> list[list[str]]:
        """The steps' commands with their capitals filled in. *changes*: ``only`` and ``ids``."""
        out = []
        for command in (line for number in numbers for line in self.steps[number]):
            words = shlex.split(command)
            if "HERMES_ID" in words:
                place = words.index("--session")
                words[place:place + 2] = [word for one in changes["ids"].split() for word in ("--session", one)]
            if "--only" in words and "only" in changes:
                words[words.index("--only") + 1] = changes["only"]
            for name, value in self.values.items():
                words = [re.sub(rf"\b{name}\b", lambda _match, value=value: value, word) for word in words]
            assert not [word for word in words if re.fullmatch(r"[A-Z_]{4,}", word) and word != "RESTORE"], words
            out.append(words)
        return out

    def run(self, commands: list[list[str]], program: str = RUN) -> list[str]:
        """What each command that ended said. All of them have to work, unless the program is cut short."""
        done = self.hub.run("-c", program, json.dumps(commands))
        said = [json.loads(line) for line in done.stdout.splitlines()]
        if program == RUN:
            assert [done.returncode, *(row[0] for row in said)] == [0] * (len(commands) + 1), (said, done.stderr)
        else:
            assert done.returncode, "it was not cut short"
        return [row[1] for row in said]


#: What the owner has before: a server and a skill of their own, each with a name that Hermes has too.
OWN_SERVER = [{"name": "tracker", "transport": "stdio", "command": "own-tracker", "trust": "read-only"}]
OWN_SKILL = "---\nname: pack-list\ndescription: My own list.\n---\n# mine\n"
BEFORE = {"conversations": [], "skills": [], "waiting skills": [], "facts": [], "cards": [],
          "servers": [("tracker", "own-tracker", False, "")], "jobs": [], "scheduled": [], "runs": []}


@pytest.mark.timeout(400)            # two starts of a real hub, the first without compiled files
def test_the_whole_move_is_cut_short_repeated_counted_on_a_real_hub_and_taken_back(tmp_path):
    copy = hermes_profile(tmp_path / "copy")
    source = hashes(copy.home)
    with rehearsal(tmp_path, profile="trial", seconds=380) as hub:
        move = Move(hub, copy)
        assert sorted(move.steps) == [1, 2, 3, 4, 5, 6]
        own = hub.data / "skills" / "pack-list" / "SKILL.md"
        own.parent.mkdir(parents=True)
        own.write_text(OWN_SKILL, encoding="utf-8")
        move.run([["-p", hub.profile, "config", "set", "mcp.servers", json.dumps(OWN_SERVER)]])
        at_backup, quiet = content(hub.data), len(hub.outgoing())

        # ── the way back, and the preview: counts, conflicts, what has no place here, and where it would go ──
        (made, counted, plan, review) = move.run(move.commands(1, 2))
        move.values["ARCHIVE_NAME"] = re.search(r"jarvis-backup-\S+?\.enc", made)[0]
        for name, count in {"persona": 2, "memory": 1, "skills": 2, "conversations": 2, "mcp": 2, "schedules": 3}.items():
            assert re.search(rf"^  {name} +found={count} previewable={count} ", counted, re.MULTILINE), counted
        assert re.search(r"^  skills .*conflicts=1 ", counted, re.MULTILINE), counted
        assert f"into {hub.data}" in plan and "1 skipped, 1 would_import" in plan and "3 would_queue" in plan
        assert re.search(r"MCP server tracker: not imported \(.*\)", plan) and "MCP server notes: would be imported" in plan
        assert "not carried over: the value of env.NOTES_API_KEY, sampling" in plan
        assert plan.count("delivered there to: telegram:990062099") == 3 and "1 token left behind" in plan
        assert all(f"{ident}  selectable" in review for ident in CONVERSATIONS)
        move.values["REVIEW_SHA256"] = re.search(r"Review SHA-256: (\w+)", review)[1]
        assert content(hub.data) == at_backup, "looking changes nothing"

        # ── bring it over: ended by the system after the first conversation, then again, then once more ──
        ids = " ".join(CONVERSATIONS)
        assert move.run(move.commands(3, ids=ids), CUT_SHORT) == []
        (arrived, *again) = move.run([*move.commands(4), *move.commands(3, 2, 3, 4, ids=ids)])
        [receipt] = [line for line in arrived.splitlines() if line.startswith("chat_")]
        moved, _, _, plan, _, moved_again, _, receipts = again
        assert moved == moved_again and len(set(re.findall(r"as (session_\w+)", moved))) == 2
        assert receipt in receipts and len(re.findall(r"^chat_", receipts, re.MULTILINE)) == 2, receipts
        assert "3 already_pending" in plan and "1 already_there" in plan and "3 already_there" in plan
        assert hub.outgoing()[quiet:] == [], "no command of the import tries to leave this machine"

        # ── what the hub has now: one record for each item, nothing live, none of what stays behind ──
        hub.start()
        assert seen(hub) == {
            "conversations": [f"Hermes · {title}" for title, _ in CONVERSATIONS.values()],
            "skills": [("tidy-notes", "hermes", True)], "waiting skills": ["tidy-notes"],       # pack-list stays the owner's
            "facts": sorted(FACTS), "cards": ["memory.write_proposal"] * len(FACTS),
            "servers": [("notes", "notes-server --port 9", False, "hermes"), *BEFORE["servers"]],
            "jobs": sorted((name, False, ()) for name in SCHEDULES), "scheduled": [], "runs": [],
        }
        for row in hub.json("GET", "/sessions")["sessions"]:
            if row["title"] == "Hermes · Harbor trip":
                turns = json.dumps(hub.json("GET", f"/sessions/{row['id']}/transcript"))
                assert "The ferry site wants" in turns and "what a tool answered" not in turns
        hub.stop()
        assert own.read_text(encoding="utf-8") == OWN_SKILL
        written = b"".join(p.read_bytes() for p in hub.folder.rglob("*") if p.is_file() and hub.checkout not in p.parents
                           and hub.folder / "python" not in p.parents)
        for value in (*SECRETS.values(), *APPROVALS.values()):
            for form in (value.encode(), base64.b64encode(value.encode()).rstrip(b"=")[:-1]):
                assert form not in written, value

        # ── back, and a clean start for everything but one conversation ──
        quiet = len(hub.outgoing())
        (restored,) = move.run(move.commands(6))
        assert "made since the backup were removed" in restored, restored
        assert content(hub.data) == at_backup
        move.run(move.commands(3, ids="chat_garden", only="persona"))        # the same review still covers it
        assert hub.outgoing()[quiet:] == []
        hub.start()
        assert seen(hub) == {**BEFORE, "conversations": ["Hermes · Garden plan"]}
        hub.stop()
        assert {row["host"] for row in hub.outgoing()} <= {WORDS}
    assert hashes(copy.home) == source


# ── a clean start for one kind: the guide's commands in this process ─────────────────────

def kept(root: Path) -> dict[str, int]:
    """How many records of each kind stand in the stores of a profile that no hub has opened."""
    def rows(name: str, query: str) -> int:
        if not (root / name).exists():
            return 0
        with closing(sqlite3.connect(root / name)) as db:
            return db.execute(query).fetchone()[0]

    return {
        "conversations": rows("checkpoints/checkpoints.db", "SELECT COUNT(*) FROM session_imports"),
        "skills": len(list(root.glob("skills/*/SKILL.md"))),
        "persona": len(list(root.glob("imports/hermes/persona_preview.md"))),
        "memory": rows("imports/imports.db", "SELECT COUNT(*) FROM pending_memory"),
        "mcp": len(settings_db.read_raw_setting("mcp", "servers")[1] or []) if (root / "settings.db").exists() else 0,
        "schedules": rows("autonomy/jobs.db", "SELECT COUNT(*) FROM jobs"),
    }


ALL = {"conversations": 2, "skills": 2, "persona": 1, "memory": 3, "mcp": 2, "schedules": 3}


@pytest.fixture
def profile(tmp_path, monkeypatch):
    """The folder of a profile, and the commands of the guide for it."""
    data = tmp_path / "data"
    data.mkdir()
    monkeypatch.setenv("JARVIS_HOME", str(data))
    monkeypatch.setenv("JARVIS_PROFILE", "")
    monkeypatch.setattr(settings_db, "DB_PATH", data / "settings.db")

    def run(*words: str) -> str:
        out, err = io.StringIO(), io.StringIO()
        code = nerva.main(["import", *words], context=nerva.Context(environ=dict(os.environ), out=out, err=err))
        assert code == 0, err.getvalue()
        return out.getvalue()

    def bring(copy, *kinds: str) -> None:
        if "conversations" in kinds:
            roots = ("--source-root", str(copy.root), "--destination-root", str(data))
            review = re.search(r"Review SHA-256: (\w+)", run("transfer-hermes", "review", *roots))[1]
            chosen = [word for ident in CONVERSATIONS for word in ("--session", ident)]
            run("transfer-hermes", "apply", *roots, *chosen, "--confirm", review)
        if only := ",".join(kind for kind in kinds if kind != "conversations"):
            run("apply", "--from", "hermes", "--home", str(copy.home), "--only", only)

    return SimpleNamespace(data=data, run=run, bring=bring)


@pytest.mark.parametrize("skipped", ALL)
def test_a_kind_that_is_left_out_starts_empty_and_the_others_arrive(profile, tmp_path, skipped):
    profile.bring(hermes_profile(tmp_path / "copy"), *(kind for kind in ALL if kind != skipped))
    assert kept(profile.data) == {**ALL, skipped: 0}
    if skipped == "memory":
        assert not (profile.data / "imports" / "imports.db").exists()


def test_a_plan_says_which_facts_are_there_already_and_writes_nothing(profile, tmp_path):
    copy = hermes_profile(tmp_path / "copy")
    plan = ("plan", "--from", "hermes", "--home", str(copy.home), "--only", "memory")
    assert "3 would_queue" in profile.run(*plan) and list(profile.data.iterdir()) == []
    profile.bring(copy, "memory")
    with closing(sqlite3.connect(profile.data / "imports" / "imports.db")) as db:
        assert db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        db.execute("UPDATE pending_memory SET status='rejected' WHERE rowid=1")
        db.commit()
        before = hashes(profile.data)                      # while another program has the file open
        assert "2 already_pending, 1 already_rejected" in profile.run(*plan)
        assert set(hashes(profile.data)) == set(before)
    before = hashes(profile.data)
    assert "2 already_pending, 1 already_rejected" in profile.run(*plan) and hashes(profile.data) == before
