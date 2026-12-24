"""H693 — a damaged search index costs no message, no fact and no silent miss, in either store.

The saved chats and the facts each keep a word index of their own beside the text. Here both are
damaged in one profile, behind the running product: writes go on, searches still find what was
saved and say that the index did not answer, ``nerva doctor`` names both, and a profile restored
from a verified backup has both in step again. Everything is a synthetic profile on disk.
"""
import asyncio
import json
import sqlite3
from contextlib import closing

import pytest

from agents.core import backup
from agents.core.memory import index_health, persistence, session_index, session_search, store
from scripts import doctor

CHAT, FACT = "the plumber left the spare valve behind", "the boiler was serviced in March"


@pytest.fixture
def profile(tmp_path, monkeypatch):
    root = tmp_path / "home"
    root.mkdir()
    monkeypatch.setattr(persistence, "MEMORY_DIR", root)
    monkeypatch.setattr(store, "DEFAULT_DB_PATH", root / "memory.db")
    persistence.save_memory("valves", [{"role": "user", "content": CHAT}, {"role": "assistant", "content": "Noted."}])
    asyncio.run(store.MemoryStore().upsert("home", "boiler", FACT))
    return root


def _chats(root, word):
    return session_search.search_sessions(word, directory=root)


def _facts(word):
    return [row["value"] for row in store.MemoryStore().search_bm25_sync(word)]


def _row(root):
    check = doctor.check_search_indexes(root, {"JARVIS_HOME": str(root)})
    return check.status, dict(part.split(" ") for part in check.detail.split(", "))


def _files(root):
    return {path.name: (path.stat().st_size, path.stat().st_mtime_ns) for path in root.iterdir()}


def _run(path, *statements):
    with closing(sqlite3.connect(path)) as conn:
        for statement in statements:
            conn.execute(statement)
        conn.commit()


def test_both_indexes_damaged_at_once_lose_nothing_and_say_so(profile, tmp_path):
    archive = backup.create_backup(source_root=str(profile), out_dir=str(tmp_path / "out"), encrypt=False)["archive"]
    assert backup.verify_backup(archive)["ok"]
    assert _chats(profile, "valve")["index"] == "current"
    assert _row(profile) == ("ok", {"chats": "current", "facts": "current"})

    facts = store.MemoryStore()
    _run(session_index.index_path(profile), "DELETE FROM turn_fts")
    _run(profile / "memory.db", "DELETE FROM memory_fts")
    before = _files(profile)
    assert _row(profile) == ("warn", {"chats": "stale", "facts": "stale"})
    assert _files(profile) == before, "the doctor only reads, and leaves no file behind"

    # canonical writes go on in both stores while the indexes are broken
    persistence.save_memory("later", [{"role": "user", "content": "and the valve is in the drawer"}])
    asyncio.run(facts.upsert("home", "drawer", "the valve is in the drawer"))
    assert json.loads((profile / "later.json").read_text(encoding="utf-8"))["turns"][0]["content"].endswith("drawer")
    assert asyncio.run(facts.get("home", "drawer"))["value"] == "the valve is in the drawer"

    # a search finds old and new text, and names the index it could not trust
    found = _chats(profile, "valve")
    assert {hit["session_id"] for hit in found["hits"]} == {"valves", "later"}
    assert found["index"] == "damaged" and found["engine"] == "scan"
    assert [row["value"] for row in facts.search_bm25_sync("boiler")] == [FACT]

    # the next use of each makes its index again
    again = _chats(profile, "valve")
    assert again["index"] == "current" and again["engine"] == "fts5" and len(again["hits"]) == 2
    assert _facts("boiler") == [FACT]
    assert _row(profile) == ("ok", {"chats": "current", "facts": "current"})

    # and a verified backup brings both back in another folder
    restored = tmp_path / "restored"
    assert backup.restore_backup(archive, str(restored))["ok"]
    assert _chats(restored, "valve")["hits"][0]["session_id"] == "valves"
    assert _chats(restored, "valve")["index"] == "current"
    assert index_health.report(restored, facts=restored / "memory.db") == {"chats": "current", "facts": "current"}


@pytest.mark.parametrize("damage", ["words", "pages", "file"])
def test_every_kind_of_damage_is_found_by_the_search_that_meets_it(profile, damage):
    path = session_index.index_path(profile)
    if damage == "words":
        _run(path, "DELETE FROM turn_fts_data")
    elif damage == "pages":
        with closing(sqlite3.connect(path)) as conn:
            conn.execute("UPDATE turn_fts_data SET block = zeroblob(length(block)) WHERE id > 10")
            conn.commit()
    else:
        path.write_bytes(b"not a database" * 400)
    assert _row(profile)[0] == "warn" or damage == "pages"
    found = _chats(profile, "valve")
    assert [hit["session_id"] for hit in found["hits"]] == ["valves"] and found["index"] == "damaged"
    assert _chats(profile, "valve")["index"] == "current"


def test_a_forgotten_chat_does_not_come_back_with_the_new_index(profile):
    persistence.save_memory("gone", [{"role": "user", "content": "the secret valve"}])
    assert len(_chats(profile, "valve")["hits"]) == 2
    _run(session_index.index_path(profile), "DELETE FROM turn_fts")
    (profile / "gone.json").unlink()
    for state in ("damaged", "current"):
        found = _chats(profile, "valve")
        assert found["index"] == state and [hit["session_id"] for hit in found["hits"]] == ["valves"]
    assert b"secret valve" not in session_index.index_path(profile).read_bytes()


def test_a_long_history_says_that_its_index_is_still_being_filled(profile, monkeypatch):
    for n in range(4):
        persistence.save_memory(f"more{n}", [{"role": "user", "content": f"valve number {n}"}])
    _run(session_index.index_path(profile), "DELETE FROM turn_fts")
    assert _chats(profile, "valve")["index"] == "damaged"
    monkeypatch.setattr(session_search, "MAX_INDEX_SECONDS", -1.0)       # no time to index anything
    found = _chats(profile, "valve")
    assert found["index"] == "filling" and len(found["hits"]) == 5, "made again, and every match is there"


def test_a_search_that_needs_no_index_or_cannot_have_one_says_that(profile, monkeypatch):
    assert _chats(profile, "!!")["index"] == "unused"

    def refuse(*_a, **_k):
        raise session_index.IndexUnavailable("locked", busy=True)

    monkeypatch.setattr(session_index, "open_index", refuse)
    found = _chats(profile, "valve")
    assert found["index"] == "unavailable" and len(found["hits"]) == 1


def test_the_doctor_reads_a_store_whose_hub_stopped_badly_without_touching_it(profile):
    """A write-ahead log without its shared file: a plain read-only open would leave files behind."""
    path = profile / "memory.db"
    with closing(sqlite3.connect(path)) as conn:
        conn.execute("PRAGMA wal_autocheckpoint=0")
        conn.execute("INSERT INTO memory (category, key, value) VALUES ('home', 'late', 'written last')")
        conn.commit()
        log = path.with_name("memory.db-wal").read_bytes()
        body = path.read_bytes()
    for name in ("memory.db-wal", "memory.db-shm"):
        path.with_name(name).unlink(missing_ok=True)
    path.write_bytes(body)
    path.with_name("memory.db-wal").write_bytes(log)
    before = _files(profile)
    assert index_health.report(profile)["facts"] == "stale", "the fact in the log is not in the index"
    assert _files(profile) == before
