"""H495: a folder that a hub wrote before it masked credentials holds none any more, soon after the first start.

The walk of ``test_h495_store_scrub`` fills a folder, and :func:`age` makes it one of the version before: each
mask and each encrypted part is the credential again, in every file and every database. A hub is started on it in a
process of its own, as after an update.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import threading
import time
from contextlib import closing
from fnmatch import fnmatch
from pathlib import Path

import pytest

from agents.core.memory import persistence, session_index
from agents.core.memory.session_undo import undo_last_exchange
from agents.core.security import earlier_text, store_seal
from agents.core.security.store_scrub import MASK
from tests.test_h011_rewind_boot_lifecycle import context  # noqa: F401
from tests.test_h495_store_scrub import KEY, leaks, walked

REPO = Path(__file__).resolve().parents[1]
#: Signed or chained: a row that changes would break the proof that nobody changed one. It is masked where it is shown.
SIGNED = ("audit.db", "intents", "intent_log", "secrets.enc", "vault")


def _raw(text: str) -> str:
    return MASK.sub(KEY, store_seal.open_text(text))


def age(root: Path) -> None:
    """Every text of the folder as the version before had written it. The key that opens it is the folder's own."""
    for path in sorted(root.rglob("*")):
        if not path.is_file() or any(name in str(path.relative_to(root)) for name in SIGNED):
            continue
        head = path.read_bytes()[:16]
        if head.startswith(b"SQLite format 3"):
            _age_database(path)
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            continue
        if (raw := _raw(text)) != text:
            path.write_text(raw, encoding="utf-8")
    earlier_text.again(root)                # it knew nothing of any of this
    for path in root.glob("session_index.db*"):
        path.unlink()
    for path in root.glob("*.json"):        # the words of the chats, as they were
        session_index.index_session(root, path.stem)


def _age_database(path: Path) -> None:
    with closing(sqlite3.connect(path)) as conn:
        conn.setconfig(sqlite3.SQLITE_DBCONFIG_ENABLE_TRIGGER, False)
        for table in store_seal._tables(conn):
            name = '"' + table.replace('"', '""') + '"'
            columns = [column[1] for column in conn.execute(f"PRAGMA table_info({name})").fetchall()]
            for rowid, *row in conn.execute(f"SELECT rowid,* FROM {name}").fetchall():
                if changed := store_seal._changed(tuple(row), columns, _raw):
                    sets = ",".join(f'"{column}"=?' for column in changed)
                    try:
                        conn.execute(f"UPDATE {name} SET {sets} WHERE rowid=?", (*changed.values(), rowid))
                    except sqlite3.DatabaseError as exc:
                        print("not aged", path.name, table, exc)
        conn.execute("DROP TABLE IF EXISTS sealed_so_far")
        conn.commit()


def make_old(home: str) -> None:
    """In a process of its own: a hub, the walk, and its folder made one of the version before."""
    old = Path(home) / "old"
    with walked(Path(home)) as hub:
        for root in (hub.fixed, hub.data):
            shutil.copytree(root, old, dirs_exist_ok=True, ignore=shutil.ignore_patterns("*.lock", "*-shm"))
        age(old)


def start_updated() -> None:
    """In a process of its own: the hub of this version on that folder, until it has gone through it."""
    from fastapi.testclient import TestClient

    from agents import web
    from agents.core.paths import data_root

    earlier_text._SHARE = 0.9
    until = time.monotonic() + 60
    with TestClient(web.app):
        while time.monotonic() < until and not earlier_text.finished(data_root()):
            time.sleep(0.1)
    print("finished", earlier_text.finished(data_root()))


@pytest.fixture(scope="module")
def after(tmp_path_factory):
    home = tmp_path_factory.mktemp("h495_before")
    old = home / "old"

    def run(call: str, **more: str) -> str:
        env = {name: value for name, value in os.environ.items() if name != "JARVIS_CONFIG"}
        done = subprocess.run([sys.executable, "-c", f"from tests.test_h495_text_from_before import *; {call}"], cwd=REPO, capture_output=True,
                              text=True, timeout=100, env={**env, "HTTPS_PROXY": "http://127.0.0.1:9", "JARVIS_LLM_WARMUP": "0", **more})
        assert done.returncode == 0, done.stderr[-3000:]
        return done.stdout

    run(f"make_old({str(home)!r})", JARVIS_HOME=str(home / "fixed"))
    held = leaks(old)
    said = run("start_updated()", JARVIS_HOME=str(old), JARVIS_LM_STUDIO_URL="http://127.0.0.1:9", JARVIS_OLLAMA_URL="http://127.0.0.1:9")
    assert "finished True" in said
    return old, held, leaks(old)


def test_an_updated_hub_leaves_no_credential_in_what_the_version_before_wrote(after):
    old, held, left = after
    assert len(held) > 40 and left == []
    assert json.loads((old / "security" / "earlier_text.json").read_text(encoding="utf-8")) == {
        "version": 1, "stores": True, "passed": [], "chats": True, "databases": True}


# ── one chat, one file ───────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_a_chat_with_an_undo_in_its_past_goes_on_after_its_file_was_masked(context):  # noqa: F811
    """The database holds the digest of such a chat's file, and refuses a save when they do not agree."""
    memory, checkpoints, root = context
    sid = await memory.new_session("undone")
    for role, content in (("user", "my key is here"), ("assistant", "noted"), ("user", "forget this"), ("assistant", "done")):
        await memory.add_turn(sid, role, content)
    await undo_last_exchange(memory, sid, checkpoints.clock_snapshot(sid))
    path = root / f"{sid}.json"
    document = json.loads(path.read_text(encoding="utf-8"))
    assert document["rewound"] is True
    document["turns"][0]["content"] = f"my key is {KEY}"                # as the version before had it, and its digest
    path.write_text(json.dumps(document, ensure_ascii=False, indent=2), encoding="utf-8")
    checkpoints._conn.execute("UPDATE session_history_rewinds SET snapshot_sha256=? WHERE session_id=?", (persistence.snapshot_digest(document), sid))
    checkpoints._conn.commit()
    age = path.stat().st_mtime_ns
    assert persistence.mask_earlier_chat(sid, checkpoints) is True
    assert KEY not in path.read_text(encoding="utf-8") and 0 < path.stat().st_mtime_ns - age < 1_000_000       # as old as it was
    assert persistence.mask_earlier_chat(sid, checkpoints) is False
    restarted = type(memory)()
    restarted.set_checkpoint_manager(checkpoints)
    assert await restarted.resume_session(sid)
    await restarted.add_turn(sid, "user", "and on we go")
    kept = [turn["content"] for turn in json.loads(path.read_text(encoding="utf-8"))["turns"]]
    assert kept == ["my key is [REDACTED:anthropic_key]", "noted", "and on we go"]
    # A file that is not the one the database knows is not for this to settle.
    document["turns"][0]["content"] = f"other {KEY}"
    path.write_text(json.dumps(document), encoding="utf-8")
    with pytest.raises(RuntimeError, match="meanwhile"):
        persistence.mask_earlier_chat(sid, checkpoints)


def test_what_is_said_while_a_chats_log_is_masked_is_not_lost(tmp_path, monkeypatch):
    from agents.core.memory.conversation import ConversationMemory

    monkeypatch.setattr(persistence, "MEMORY_DIR", tmp_path)
    monkeypatch.setattr("agents.core.memory.conversation.MEMORY_DIR", tmp_path)
    log = tmp_path / "talk.jsonl"
    log.write_text(json.dumps({"role": "user", "content": f"it is {KEY}"}) + "\n" + json.dumps({"role": "assistant", "content": "ăâ ok"}, ensure_ascii=False) + "\n"
                   + '{"role": "user", "content": "cut off ' + KEY, encoding="utf-8")
    masked = persistence._masked_line

    def meanwhile(line):
        if log.stat().st_size < 400:
            ConversationMemory._append_log_dict(None, "talk", {"role": "user", "content": "said meanwhile"})
        return masked(line)

    monkeypatch.setattr(persistence, "_masked_line", meanwhile)
    assert persistence.mask_earlier_chat("talk") is True
    text = log.read_text(encoding="utf-8")
    assert KEY not in text and "said meanwhile" in text and '"ăâ ok"' in text and text.startswith('{"role": "user", "content": "it is [REDACTED:')


def test_a_start_checks_as_much_as_fits_and_the_next_one_goes_on(tmp_path, monkeypatch):
    monkeypatch.setenv("JARVIS_HOME", str(tmp_path))
    (tmp_path / "notes.json").write_text(json.dumps({"note": f"password={KEY}"}), encoding="utf-8")
    (tmp_path / "webhooks.json").write_text(json.dumps({"note": f"it is {KEY}", "more": "x" * 90}), encoding="utf-8")
    (tmp_path / "their_own.json").write_text(json.dumps({"note": f"it is {KEY}"}), encoding="utf-8")
    (tmp_path / "run_history.json").symlink_to(tmp_path / "their_own.json")
    clock = iter([0, 0, 9, 9, 9])
    monkeypatch.setattr(earlier_text.time, "monotonic", lambda: next(clock))
    assert earlier_text.before_stores(tmp_path) is False
    assert KEY not in (tmp_path / "notes.json").read_text(encoding="utf-8") and KEY in (tmp_path / "webhooks.json").read_text(encoding="utf-8")
    monkeypatch.undo()
    monkeypatch.setenv("JARVIS_HOME", str(tmp_path))
    assert earlier_text.before_stores(tmp_path) is True
    assert store_seal.open_text((tmp_path / "webhooks.json").read_text(encoding="utf-8")) == json.dumps({"note": f"it is {KEY}", "more": "x" * 90})
    assert KEY in (tmp_path / "their_own.json").read_text(encoding="utf-8")          # not a file of the hub's
    # What cannot be encrypted now stays as it is, and is tried again; the hub starts.
    earlier_text.again(tmp_path)
    (tmp_path / "webhooks.json").write_text(json.dumps({"note": f"it is {KEY}"}), encoding="utf-8")

    def refuse(_text):
        raise store_seal.SealUnavailable("no key")

    monkeypatch.setattr(earlier_text, "seal_text", refuse)
    assert earlier_text.before_stores(tmp_path) is False and KEY in (tmp_path / "webhooks.json").read_text(encoding="utf-8")
    monkeypatch.undo()
    assert earlier_text.before_stores(tmp_path) is True and KEY not in (tmp_path / "webhooks.json").read_text(encoding="utf-8")


def test_what_was_remembered_before_is_masked_and_still_found(tmp_path):
    from agents.core.memory.sqlite_vectors import SQLiteVectorStore

    store = SQLiteVectorStore(tmp_path / "vector_memory" / "vectors.db", "words", dimension=2)
    store.add("a", [1.0, 0.0], {"text": f"the key of the shop is {KEY}", "session_id": "s"})
    store.add("b", [0.0, 1.0], {"text": "it opens at nine", "session_id": "s"})
    assert leaks(tmp_path) != [] and earlier_text._databases(tmp_path, threading.Event()) is True
    assert leaks(tmp_path) == []
    assert store.get("a").metadata["text"] == "the key of the shop is [REDACTED:anthropic_key]" and store.get("b").metadata["text"] == "it opens at nine"
    assert store.search([1.0, 0.0], 1)[0]["id"] == "a" and store.search_words("shop", 1)[0]["id"] == "a"


def test_a_restored_backup_is_checked_again(tmp_path, monkeypatch):
    from agents.core import backup

    live, out = tmp_path / "live", tmp_path / "live" / "backups"
    monkeypatch.setenv("JARVIS_HOME", str(live))
    monkeypatch.setenv("JARVIS_KEY_DIR", str(tmp_path / "keys"))
    live.mkdir()
    (live / "notes.json").write_text(json.dumps({"note": KEY}), encoding="utf-8")
    made = backup.create_backup(source_root=str(live), out_dir=str(out))
    archive = made["archive"] if isinstance(made, dict) else str(made)
    earlier_text.before_stores(live)
    earlier_text._note(live, chats=True, databases=True)
    assert earlier_text.finished(live) and KEY not in (live / "notes.json").read_text(encoding="utf-8")
    backup.restore_backup(archive, str(live), force=True)
    assert not earlier_text.finished(live) and KEY in (live / "notes.json").read_text(encoding="utf-8")


# ── every store is in the lists ──────────────────────────────────────────────

#: Writers of encrypted text whose files need no second look: written anew in each run, or whole.
_NOT_LISTED = {
    "channels/redelivery.py": "lives for the minutes until a reply was delivered", "checkpoint_payloads.py": "copies of files, encrypted whole",
    "file_tools.py": "copies of files, encrypted whole", "channels/packages.py": "switches and page marks, no text of anybody",
    "persistence/json_store.py": "the base class", "security/store_seal.py": "seals",
    "autonomy/reflection.py": "learning/ and reflection/, by its owner", "learning/memory_proposals.py": "learning/", "learning/review_policy.py": "learning/",
    "skills/batch.py": "learning/", "skills/consolidation.py": "learning/", "skills/proposals.py": "learning/", "skills/usage.py": "learning/",
    "autonomy/tech_scout.py": "named by the orchestrator", "cognition/memory.py": "named by the orchestrator", "cognition/store.py": "a base class",
    "security/anchor.py": "signed", "security/earlier_text.py": "this", "memory/decay.py": "scores", "e2e_sync.py": "its state is listed; what it sends is encrypted whole",
}


def test_every_file_of_a_store_that_encrypts_is_in_the_list():
    """A new store fails this until its file is in ``earlier_text.SEALED`` or it is named above with the reason: an
    older copy of it can come back from a backup."""
    core, unlisted = REPO / "agents" / "core", []
    for path in sorted(core.rglob("*.py")):
        name, source = path.relative_to(core).as_posix(), path.read_text(encoding="utf-8")
        if name in _NOT_LISTED or not re.search(r"\(JsonStore\)|sealed=True|\bseal_text\(", source):
            continue
        files = {"/".join(re.findall(r"[\"']([^\"']+)[\"']", args)) for args in re.findall(r"data_path\(([^()]*)\)", source)}
        files = {file for file in files if file and not file.startswith("security/secrets")}
        listed = (*earlier_text.SEALED, *earlier_text.MASKED)
        if files and not any(place.split("*")[0].rstrip("/").startswith(file.split(".")[0]) or fnmatch(file, place) for file in files for place in listed):
            unlisted.append((name, sorted(files)))
    assert unlisted == []


def test_every_place_in_the_lists_is_one_the_hub_writes():
    """A folder that is spelled otherwise in the list would never be looked at."""
    core = REPO / "agents" / "core"
    source = "\n".join(path.read_text(encoding="utf-8") for path in core.rglob("*.py") if path.name != "earlier_text.py")
    named = {part for place in (*earlier_text.SEALED, *earlier_text.MASKED, *earlier_text.DATABASES) for part in place.split("/") if "*" not in part}
    assert sorted(part for part in named if not re.search(rf"[\"'/]{re.escape(part)}[\"'/]", source)) == []
