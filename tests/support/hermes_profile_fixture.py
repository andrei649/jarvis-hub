"""A made-up Hermes profile with something of every kind that an import reads, and of what it must not take.

``hermes_profile(folder)`` writes ``folder/.hermes``. Two conversations with a tool row, a persona
in two files, three facts, two skills (one with a second file), two MCP servers and three
schedules, two of them live. Beside them are the things that stay behind: keys in ``.env``, in a
server's variables, in its header and in one message, and the permissions that Hermes keeps in
``config.yaml`` and in its pairing file. Every value is made up and is spelled like nothing else, so
that a search of a folder for it proves something.
"""

from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path

#: Where each made-up key stands.
SECRETS = {
    "dotenv": "sample-dotenv-value-6104",
    "server variable": "sample-variable-value-6105",
    "server header": "sample-header-value-6106",
    "message": "ghp_" + "Zq81Hx7Vt27Lm93Rk" * 2 + "Aa",
}
#: What Hermes was allowed to do and who was let in.
APPROVALS = {"command": "sample-allowed-command-6201", "person": "990062021"}

PERSONA = {"SOUL.md": "Answer in short sentences.\n", "memories/USER.md": "- The owner works on weekdays\n"}
FACTS = ("Favourite editor: Vim", "The pump is serviced in May", "Likes short answers")
SKILLS = {"tidy-notes": "Tidy a folder of notes.", "pack-list": "Write a packing list."}
CONVERSATIONS = {
    "chat_garden": ("Garden plan", ["When do I plant the beans?", "In the second half of May."]),
    "chat_harbor": ("Harbor trip", [f"The ferry site wants {SECRETS['message']} from me.", "Keep that to yourself."]),
}
SERVERS = ("notes", "tracker")
SCHEDULES = ("morning summary", "half-hour look", "one more look")


@dataclass(frozen=True)
class HermesProfile:
    home: Path          # what ``nerva import --home`` takes
    root: Path          # the ``.hermes`` folder in it


def _job(ident: str, name: str, **fields) -> dict:
    return {"id": ident, "name": name, "prompt": f"Write the {name}.", "skills": [], "skill": None,
            "schedule": {"kind": "cron", "expr": "*/5 * * * *", "display": "*/5 * * * *"},
            "schedule_display": "*/5 * * * *", "repeat": {"times": None, "completed": 2}, "enabled": True,
            "state": "scheduled", "created_at": "2026-08-01T08:00:00+00:00", "last_run_at": None,
            "deliver": "telegram:990062099", "origin": None, "model": None, **fields}


def _database(path: Path) -> None:
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("CREATE TABLE sessions (id TEXT PRIMARY KEY, started_at REAL, title TEXT, hidden INTEGER DEFAULT 0)")
        db.execute("CREATE TABLE messages (id INTEGER PRIMARY KEY, session_id TEXT, role TEXT, content TEXT, "
                   "timestamp REAL, active INTEGER, tool_calls TEXT, tool_call_id TEXT, display_kind TEXT, "
                   "display_metadata TEXT, _compressed_summary INTEGER DEFAULT 0)")
        for number, (ident, (title, said)) in enumerate(CONVERSATIONS.items()):
            start = 1764547200.0 + 1000 * number
            db.execute("INSERT INTO sessions(id, started_at, title) VALUES (?,?,?)", (ident, start, title))
            rows = [*zip(("user", "assistant"), said, strict=True), ("tool", "what a tool answered")]
            db.executemany("INSERT INTO messages(session_id, role, content, timestamp, active) VALUES (?,?,?,?,1)",
                           [(ident, role, text, start + place) for place, (role, text) in enumerate(rows)])


def hermes_profile(folder: Path) -> HermesProfile:
    root = folder / ".hermes"
    config = {
        "command_allowlist": [APPROVALS["command"]],
        "approvals": {"mode": "off"},
        "mcp_servers": {
            "notes": {"command": "notes-server", "args": ["--port", "9"], "enabled": True,
                      "env": {"NOTES_API_KEY": SECRETS["server variable"]}, "sampling": {"enabled": True}},
            "tracker": {"url": "https://tracker.example.invalid/mcp",
                        "headers": {"Authorization": f"Bearer {SECRETS['server header']}"}},
        },
    }
    files = {
        ".env": f"NOTES_API_KEY={SECRETS['dotenv']}\n",
        "memories/MEMORY.md": "# Memory\n\n" + "".join(f"- {fact}\n" for fact in FACTS),
        "pairing/telegram-approved.json": json.dumps({APPROVALS["person"]: {"user_name": "somebody"}}),
        # JSON is YAML too, so the file holds exactly these values.
        "config.yaml": json.dumps(config),
        "cron/jobs.json": json.dumps({"jobs": [
            _job("aaaaaaaaaaaa", SCHEDULES[0]),
            _job("bbbbbbbbbbbb", SCHEDULES[1], schedule={"kind": "interval", "minutes": 30, "display": "every 30m"}),
            _job("cccccccccccc", SCHEDULES[2], enabled=False, state="paused")]}),
        "skills/tidy-notes/references/order.md": "By month, then by name.\n",
        **PERSONA,
        **{f"skills/{name}/SKILL.md": f"---\nname: {name}\ndescription: {about}\n---\n# {name}\n{about}\n"
           for name, about in SKILLS.items()},
    }
    for name, text in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(text.encode("utf-8"))
    _database(root / "state.db")
    return HermesProfile(home=folder, root=root)
