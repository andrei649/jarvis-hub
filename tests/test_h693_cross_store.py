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

from agents.core import backup, data_purge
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


@pytest.mark.parametrize("damage", ["words", "pages", "file", "segments", "table"])
def test_every_kind_of_damage_is_found_by_the_search_that_meets_it(profile, damage):
    path = session_index.index_path(profile)
    if damage == "words":
        _run(path, "DELETE FROM turn_fts_data")
    elif damage == "pages":
        with closing(sqlite3.connect(path)) as conn:
            conn.execute("UPDATE turn_fts_data SET block = zeroblob(length(block)) WHERE id > 10")
            conn.commit()
    elif damage == "segments":                   # every row is there, no error, and no search finds one
        _run(path, "UPDATE turn_fts_data SET block = zeroblob(length(block)) WHERE id = 10")
    elif damage == "table":
        _run(path, "DROP TABLE turn_fts_docsize")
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


@pytest.mark.parametrize("damage", [
    "UPDATE turn_fts_data SET block = x'ff' WHERE id = 1", "DROP TABLE turn_fts_docsize",
    "UPDATE turn_fts_data SET block = zeroblob(length(block)) WHERE id > 10"])
def test_a_chat_forgotten_or_saved_behind_a_damaged_index_is_gone_or_kept_all_the_same(profile, damage):
    path = session_index.index_path(profile)
    persistence.save_memory("gone", [{"role": "user", "content": "the secret valve"}])
    assert len(_chats(profile, "valve")["hits"]) == 2
    _run(path, damage)
    (profile / "gone.json").unlink()
    session_index.forget_sessions(profile, ["gone"])
    assert not path.exists() or b"secret" not in path.read_bytes(), "the index does not keep the forgotten text"

    assert _chats(profile, "valve")["index"] in ("current", "damaged")
    assert _chats(profile, "valve")["index"] == "current"
    _run(path, damage)
    persistence.save_memory("new", [{"role": "user", "content": "a valve bought today"}])
    for _ in range(2):
        found = _chats(profile, "valve")
        assert {hit["session_id"] for hit in found["hits"]} == {"valves", "new"}
    assert found["index"] == "current"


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


# ── a write that meets the damage ───────────────────────────────────────────────
# FTS5 puts its pages down when the transaction commits, so a damaged index can refuse a sound write there.

BROKEN = {
    "structure": "UPDATE memory_fts_data SET block = zeroblob(length(block)) WHERE id = 10",
    "pages": "UPDATE memory_fts_data SET block = zeroblob(length(block)) WHERE id > 10",
    "averages": "UPDATE memory_fts_data SET block = x'ff' WHERE id = 1",
    "words": "DELETE FROM memory_fts_data",
}


def _write(facts, op):
    """One write by each door of the facts store; the text that must be gone afterwards."""
    row = asyncio.run(facts.get("home", "boiler"))["id"]
    if op == "new":
        asyncio.run(facts.upsert("home", "drawer", "the valve is in the drawer"))
        return None
    if op == "changed":
        asyncio.run(facts.upsert("home", "boiler", "the valve is in the drawer"))
    elif op == "changed_by_id":
        assert asyncio.run(facts.update_value_by_id(row, "the valve is in the drawer"))["id"] == row
    elif op == "deleted":
        assert asyncio.run(facts.delete("home", "boiler")) is True
    else:
        assert asyncio.run(facts.delete_by_id(row))["value"] == FACT
    return b"serviced"


@pytest.mark.parametrize("op", ["new", "changed", "changed_by_id", "deleted", "deleted_by_id"])
@pytest.mark.parametrize("broken", sorted(BROKEN))
def test_a_damaged_word_index_refuses_no_write_of_a_fact_and_keeps_none_of_its_old_text(profile, broken, op):
    facts = store.MemoryStore()
    for n in range(40):
        asyncio.run(facts.upsert("shelf", f"item{n}", f"jar number {n} holds screws"))
    _run(profile / "memory.db", BROKEN[broken])

    gone = _write(facts, op)
    kept = {row["key"]: row["value"] for rows in asyncio.run(facts.get_all()).values() for row in rows}
    assert len(kept) == 40 + {"new": 2, "changed": 1, "changed_by_id": 1}.get(op, 0)
    assert ("the valve is in the drawer" in kept.values()) == (not op.startswith("deleted"))
    asyncio.run(facts.upsert("shelf", "later", "a second write goes on"))
    assert [row["key"] for row in facts.search_bm25_sync("second")] == ["later"]
    on_disk = b"".join(path.read_bytes() for path in profile.glob("memory.db*"))
    assert gone is None or gone not in on_disk, "the word index does not keep what was changed or deleted"

    again = store.MemoryStore()
    assert _row(profile)[1]["facts"] == "current"
    assert [row["key"] for row in again.search_bm25_sync("drawer")] == [key for key in kept if "drawer" in kept[key]]
    assert len(again.search_bm25_sync("screws", 100)) == 40 and again._fts is True


def test_an_index_that_holds_every_fact_and_finds_none_is_not_trusted(profile):
    facts = store.MemoryStore()
    asyncio.run(facts.upsert("home", "tap", "the kitchen tap drips"))
    _run(profile / "memory.db", BROKEN["structure"])
    assert _row(profile)[1]["facts"] == "stale"
    assert [row["value"] for row in facts.search_bm25_sync("kitchen")] == ["the kitchen tap drips"]
    assert facts._fts is False
    again = store.MemoryStore()
    assert _row(profile)[1]["facts"] == "current" and again._fts is True
    # more than one word: only the word index answers that
    assert [row["key"] for row in again.search_bm25_sync("tap kitchen")] == ["tap"]


def test_an_index_a_search_could_not_read_is_named_and_made_again_at_the_next_start(profile):
    """One damaged page of many: opening the store does not come across it, the search does."""
    with closing(sqlite3.connect(profile / "memory.db")) as conn:
        conn.executemany("INSERT INTO memory (category, key, value) VALUES ('box', ?, ?)",
                         [(f"n{n}", f"boil{n:05d}") for n in range(3000)])
        conn.commit()
    store.MemoryStore()
    _run(profile / "memory.db", "UPDATE memory_fts_data SET block = zeroblob(length(block)) WHERE id = "
                                "(SELECT min(id) FROM memory_fts_data WHERE id > (SELECT max(id) >> 37 FROM "
                                "memory_fts_data) << 37)")
    facts = store.MemoryStore()
    assert facts._fts is True and _row(profile)[1]["facts"] == "current", "nobody has read that page yet"
    assert [row["value"] for row in facts.search_bm25_sync("boil00000")] == ["boil00000"]
    assert _row(profile) == ("warn", {"chats": "current", "facts": "stale"})
    again = store.MemoryStore()
    assert _row(profile)[1]["facts"] == "current"
    assert [row["value"] for row in again.search_bm25_sync("boil00000")] == ["boil00000"] and again._fts is True


def test_a_write_refused_for_its_own_reason_leaves_the_index_alone(profile, monkeypatch):
    facts = store.MemoryStore()
    _run(profile / "memory.db", "CREATE TRIGGER no BEFORE INSERT ON memory WHEN new.key = 'no' "
                                "BEGIN SELECT RAISE(ABORT, 'refused'); END")
    with pytest.raises(sqlite3.IntegrityError, match="refused"):
        asyncio.run(facts.upsert("home", "no", "never kept"))

    real = facts._conn

    def hurried():
        conn = real()
        conn.execute("PRAGMA busy_timeout = 0")
        return conn

    monkeypatch.setattr(facts, "_conn", hurried)
    with closing(sqlite3.connect(profile / "memory.db")) as other:
        other.execute("BEGIN IMMEDIATE")
        with pytest.raises(sqlite3.OperationalError, match="locked"):
            asyncio.run(facts.upsert("home", "later", "another program is writing"))
        other.rollback()
    assert _row(profile)[1]["facts"] == "current" and facts._fts is True
    asyncio.run(facts.upsert("home", "later", "now it is written"))
    assert [row["key"] for row in facts.search_bm25_sync("written")] == ["later"] and facts._fts is True


@pytest.mark.parametrize("broken", sorted(BROKEN))
def test_a_backup_made_while_the_facts_index_is_damaged_verifies_and_restores_every_fact(profile, tmp_path, broken):
    facts = store.MemoryStore()
    for n in range(40):
        asyncio.run(facts.upsert("shelf", f"item{n}", f"jar number {n} holds screws"))
    _run(profile / "memory.db", BROKEN[broken])
    made = backup.create_backup(source_root=str(profile), out_dir=str(tmp_path / "out"), encrypt=False)
    report = backup.verify_backup(made["archive"])
    assert report["ok"] and report["dbs"]["memory.db"] == "ok"
    assert backup.restore_backup(made["archive"], str(tmp_path / "restored"))["ok"]
    restored = store.MemoryStore(tmp_path / "restored" / "memory.db")
    assert len(restored.search_bm25_sync("screws", 100)) == 40 and restored._fts is True


def test_a_store_of_another_program_is_backed_up_as_it_is(profile, tmp_path):
    """Its tables may bear the names of the facts store's; they are the owner's data all the same."""
    (profile / "notes").mkdir()
    _run(profile / "notes" / "memory.db", "CREATE TABLE memory (id INTEGER PRIMARY KEY)",
         "CREATE TABLE memory_fts (words)", "INSERT INTO memory_fts VALUES ('only here')")
    made = backup.create_backup(source_root=str(profile), out_dir=str(tmp_path / "out"), encrypt=False)
    assert backup.restore_backup(made["archive"], str(tmp_path / "restored"))["ok"]
    with closing(sqlite3.connect(tmp_path / "restored" / "notes" / "memory.db")) as conn:
        assert conn.execute("SELECT words FROM memory_fts").fetchall() == [("only here",)]


def test_a_search_for_several_words_still_finds_the_fact_without_the_index(profile):
    facts = store.MemoryStore()
    asyncio.run(facts.upsert("home", "roof", "repaired in March"))
    assert [row["key"] for row in facts.search_bm25_sync("boiler March")] == ["boiler", "roof"]
    _run(profile / "memory.db", "DELETE FROM memory_fts")
    for search in (facts.search_bm25_sync, facts._search_sync):
        found = search("boiler March", 5)
        assert [row["key"] for row in found] == ["boiler", "roof"], "the fact with most of the words comes first"
        assert set(found[0]) == set(asyncio.run(facts.get("home", "boiler")))
    assert facts._fts is False and facts.search_bm25_sync("chimney sweep") == []


def test_erasing_everything_is_not_refused_by_a_damaged_facts_index(profile):
    for broken in sorted(BROKEN):
        asyncio.run(store.MemoryStore().upsert("home", "boiler", FACT))
        _run(profile / "memory.db", BROKEN[broken])
        report = data_purge.purge_data(str(profile), backup_first=False)
        assert not report.get("not_erased"), broken
        assert asyncio.run(store.MemoryStore().get_all()) == {}
        assert b"serviced" not in (profile / "memory.db").read_bytes()
