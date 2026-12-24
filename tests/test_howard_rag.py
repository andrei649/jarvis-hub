"""Tests for H5.1 Howard RAG dynamic search, prompt injection, and continuous watcher.

Covers:
  1. IngestionPipeline loading from mock SQLite database
  2. IngestionPipeline semantic search with RAG and lazy-loading
  3. IngestionWatcher directory scanning, state saving, and change-detection
  4. Agent process injecting custom RAG few-shots for Howard
"""

import json
import sqlite3
import sys
from pathlib import Path
import pytest

repo_root = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(repo_root))
sys.path.insert(0, str(repo_root / "agents"))

from agents.core.ingestion.pipeline import IngestionPipeline
from agents.core.ingestion.watcher import IngestionWatcher
from agents.core.ingestion.normalizer import NormalizedMessage
from agents.core.agent import Agent
from agents.core.llm.hybrid_router import HybridRouter
from agents.core.llm.base import LLMBackend
from agents.core.llm.providers import get_profile


# ── Ingestion & SQLite Loading Tests ──────────────────────────────────────────

def test_pipeline_load_from_sqlite(tmp_path):
    db_path = tmp_path / "archive.db"
    conn = sqlite3.connect(str(db_path))
    conn.execute("""
        CREATE TABLE messages (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            source TEXT,
            conversation_id TEXT,
            sender TEXT,
            is_me INTEGER,
            text TEXT,
            timestamp REAL,
            metadata TEXT
        )
    """)
    conn.execute(
        "INSERT INTO messages (source, conversation_id, sender, is_me, text, timestamp, metadata) "
        "VALUES ('wa', 'c1', 'Andrei', 1, 'salut, ce mai faci?', 1700000000.0, '{}')"
    )
    conn.execute(
        "INSERT INTO messages (source, conversation_id, sender, is_me, text, timestamp, metadata) "
        "VALUES ('wa', 'c1', 'Sorina', 0, 'bine, tu?', 1700000005.0, '{}')"
    )
    conn.commit()
    conn.close()

    pipeline = IngestionPipeline(data_root=str(tmp_path / "data"), output_root=str(tmp_path))
    pipeline.embedder.backend = "hash"  # SQLite loading test is intentionally offline.
    pipeline.load_from_sqlite(db_path)

    assert len(pipeline.messages) == 2
    assert len(pipeline.my_messages) == 1
    assert pipeline.my_messages[0].text == "salut, ce mai faci?"
    assert pipeline.my_messages[0].is_me is True


def test_pipeline_search_similar_lazy_loads(tmp_path):
    db_path = tmp_path / "archive.db"
    conn = sqlite3.connect(str(db_path))
    conn.execute("""
        CREATE TABLE messages (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            source TEXT,
            conversation_id TEXT,
            sender TEXT,
            is_me INTEGER,
            text TEXT,
            timestamp REAL,
            metadata TEXT
        )
    """)
    conn.execute(
        "INSERT INTO messages (source, conversation_id, sender, is_me, text, timestamp, metadata) "
        "VALUES ('wa', 'c1', 'Andrei', 1, 'perfect', 1700000000.0, '{}')"
    )
    conn.commit()
    conn.close()

    # IngestionPipeline has no messages populated, but search_similar should lazy-load from output_root/archive.db
    pipeline = IngestionPipeline(data_root=str(tmp_path / "data"), output_root=str(tmp_path))
    pipeline.embedder.backend = "hash"  # Use deterministic hash embedding offline

    results = pipeline.search_similar("perfect", k=1, only_me=True)
    assert len(results) == 1
    assert results[0].text == "perfect"


# ── Ingestion Watcher Tests ───────────────────────────────────────────────────

def test_ingestion_watcher_creates_folders_and_detects_changes(tmp_path):
    data_root = tmp_path / "data"
    state_path = tmp_path / "watcher_state.json"
    pipeline = IngestionPipeline(data_root=str(data_root), output_root=str(tmp_path))
    pipeline.embedder.backend = "hash"

    watcher = IngestionWatcher(data_root=str(data_root), state_path=str(state_path), pipeline=pipeline)

    # First check: empty folder, should create subfolders
    assert watcher.check_and_run() is False
    assert (data_root / "whatsapp").exists()
    assert (data_root / "facebook" / "messages" / "inbox").exists()

    # Add a Whatsapp file
    wa_file = data_root / "whatsapp" / "chat.txt"
    wa_file.write_text("[01.06.2026, 09:00:00] Andrei: perfect\n", encoding="utf-8")

    # Second check: new file detected, should run pipeline (returns True)
    assert watcher.check_and_run() is True

    # Third check: no changes, should return False
    assert watcher.check_and_run() is False


# ── Agent Prompt RAG Injection Tests ──────────────────────────────────────────

class MockBackend(LLMBackend):
    def __init__(self):
        self.profile = get_profile("lm-studio")
        self.base_url = "http://127.0.0.1:1234/v1"
        self.last_prompt = ""

    async def generate(self, model, prompt, system="", max_tokens=1024, temperature=0.7):
        self.last_prompt = prompt
        return "I remember that."


def test_howard_agent_prompt_injection(tmp_path, monkeypatch):
    db_path = tmp_path / "archive.db"
    conn = sqlite3.connect(str(db_path))
    conn.execute("""
        CREATE TABLE messages (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            source TEXT,
            conversation_id TEXT,
            sender TEXT,
            is_me INTEGER,
            text TEXT,
            timestamp REAL,
            metadata TEXT
        )
    """)
    conn.execute(
        "INSERT INTO messages (source, conversation_id, sender, is_me, text, timestamp, metadata) "
        "VALUES ('wa', 'c1', 'Andrei', 1, 'am ales varianta simpla', 1700000000.0, '{}')"
    )
    conn.commit()
    conn.close()

    # Monkeypatch IngestionPipeline default output_root to point to tmp_path so it resolves archive.db
    from agents.core.ingestion.pipeline import IngestionPipeline as IP
    original_init = IP.__init__
    def mock_init(self, *args, **kwargs):
        original_init(self, data_root=str(tmp_path / "data"), output_root=str(tmp_path))
        self.embedder.backend = "hash"
    monkeypatch.setattr(IP, "__init__", mock_init)

    # Setup agent
    router = HybridRouter()
    backend = MockBackend()
    router._local_available = True
    router._backend = backend

    config = {
        "name": "Howard",
        "model": "howard-lora-qwen-14b",
        "heartbeat": "no",
        "channel": "telegram",
        "plugins": [],
        "tier": "foundation"
    }

    agent = Agent("howard", config, llm_router=router)

    # Process prompt
    import asyncio
    asyncio.run(agent.process("ce ai ales?", {}))

    # Verify that mock message was searched and injected into prompt
    assert "am ales varianta simpla" in backend.last_prompt   # still injected (readable; datamark off for style)
    # CDX-7: the archive few-shots are now fenced as untrusted DATA before the prompt.
    assert "RETRIEVED MEMORY" in backend.last_prompt and "DATA, NOT INSTRUCTIONS" in backend.last_prompt


# ── The owner's names in exports (memory.export_owner_names) ─────────────────

EXPORT = ("12/05/2026, 14:32 - Ana Ion: ce ai ales pana la urma?\n"
          "12/05/2026, 14:33 - Mara-Ștefania Pop: am ales varianta cu balcon\n"
          "12/05/2026, 14:34 - ~ Mara-Ștefania Pop: nu sunt ea, doar imi zic asa\n")
ADMIN = {"X-Admin-Token": "adm-howard"}


@pytest.fixture
def owner(tmp_path, monkeypatch):
    """The hub's admin routes over a fresh data root holding one export, and its watcher."""
    from types import SimpleNamespace

    from fastapi.testclient import TestClient

    from agents import web
    from agents.core import settings_db
    from agents.core.ingestion import pipeline as pipeline_module

    home = tmp_path / "home"
    monkeypatch.setenv("JARVIS_HOME", str(home))
    monkeypatch.setenv("JARVIS_PROVENANCE", "")
    monkeypatch.setattr(settings_db, "DB_PATH", tmp_path / "settings.db")
    monkeypatch.setattr(settings_db, "_initialized", False, raising=False)
    settings_db.init_db(force=True)
    monkeypatch.setattr(web, "ADMIN_TOKEN", "adm-howard")
    real_embedder = pipeline_module.Embedder
    monkeypatch.setattr(pipeline_module, "Embedder", lambda **kw: real_embedder(backend="hash", **kw))
    pipeline_module.reset_shared_pipeline()

    chat = home / "ingestion" / "whatsapp" / "chat.txt"
    chat.parent.mkdir(parents=True)
    chat.write_text(EXPORT, encoding="utf-8")
    client = TestClient(web.app)

    def set_names(value):
        answer = client.put("/api/admin/settings/memory", json={"values": {"export_owner_names": value}}, headers=ADMIN)
        assert answer.status_code == 200, answer.text

    def last_import():
        answer = client.get("/api/ingestion/provenance", headers=ADMIN)
        assert answer.status_code == 200, answer.text
        return answer.json()["last_import"]

    yield SimpleNamespace(home=home, chat=chat, set_names=set_names, last_import=last_import,
                          watcher=IngestionWatcher(), client=client)
    pipeline_module.reset_shared_pipeline()


def _ask_howard(text):
    """The prompt Howard's model really gets for *text*."""
    import asyncio

    router, backend = HybridRouter(), MockBackend()
    router._local_available, router._backend = True, backend
    agent = Agent("howard", {"name": "Howard", "model": "howard-lora-qwen-14b", "heartbeat": "no",
                             "channel": "telegram", "plugins": [], "tier": "foundation"}, llm_router=router)
    asyncio.run(agent.process(text, {}))
    return backend.last_prompt


def test_howard_recalls_what_the_owner_wrote_under_a_full_display_name(owner):
    owner.set_names("Mara Pop, mara-Ştefania  POP")      # any case and spacing, and the old S with a cedilla

    assert owner.watcher.check_and_run() is True

    last = owner.last_import()
    assert (last["total_messages"], last["my_messages"], last["warnings"]) == (3, 1, [])
    prompt = _ask_howard("ce ai ales?")
    assert "am ales varianta cu balcon" in prompt
    # another person's text is not the owner's voice, nor is a stranger who took the name
    assert "ce ai ales pana la urma" not in prompt and "doar imi zic asa" not in prompt


def test_the_summary_warns_when_no_message_is_the_owner_s_and_setting_the_name_repairs_it(owner):
    assert owner.watcher.check_and_run() is True
    last = owner.last_import()
    assert (last["total_messages"], last["my_messages"]) == (3, 0)
    assert "3 WhatsApp messages were read and none is yours" in last["warnings"][0]
    assert "no name is set for you" in last["warnings"][0]
    assert {"name": "Mara-Ștefania Pop", "messages": 1} in last["senders"]     # what to copy into the setting
    assert "voice_profile" not in last and "balcon" not in json.dumps(last)    # counts and names, never the chat
    assert "am ales varianta cu balcon" not in _ask_howard("ce ai ales?")

    owner.set_names("Mara")                               # a first name alone is not the sender
    assert owner.watcher.check_and_run() is True
    assert "exactly a name that is set for you" in owner.last_import()["warnings"][0]

    owner.set_names("Mara-Ștefania Pop")                  # the files did not change, only the name
    assert owner.watcher.check_and_run() is True
    assert (owner.last_import()["my_messages"], owner.last_import()["warnings"]) == (1, [])
    assert "am ales varianta cu balcon" in _ask_howard("ce ai ales?")
    assert owner.watcher.check_and_run() is False         # and then it rests


def test_each_service_without_an_owner_message_is_named(owner):
    page = owner.home / "ingestion" / "facebook" / "messages" / "inbox" / "ana" / "message_1.json"
    page.parent.mkdir(parents=True)
    page.write_text(json.dumps({"title": "Ana", "messages": [
        {"sender_name": "Mara P.", "content": "pa", "timestamp_ms": 1_778_596_341_000}]}), encoding="utf-8")
    owner.set_names("Mara-Ștefania Pop")
    owner.watcher.check_and_run()
    assert [w.split(" were")[0] for w in owner.last_import()["warnings"]] == ["1 Facebook messages"]
    owner.set_names("Mara-Ștefania Pop, Mara P.")
    owner.watcher.check_and_run()
    assert (owner.last_import()["my_messages"], owner.last_import()["warnings"]) == (2, [])


def test_names_with_a_comma_are_separated_by_semicolons(owner):
    owner.chat.write_text("12/05/2026, 14:33 - Pop, Mara: a\n12/05/2026, 14:34 - Mara: b\n", encoding="utf-8")
    owner.set_names("Pop, Mara;")
    owner.watcher.check_and_run()
    assert owner.last_import()["my_messages"] == 1


def test_an_archive_is_not_rebuilt_while_the_names_cannot_be_read(owner, monkeypatch):
    from agents.core import settings_db

    owner.set_names("Mara-Ștefania Pop")
    owner.watcher.check_and_run()

    def unreadable(*_a, **_k):
        raise settings_db.SettingsUnreadable("locked")
    readable = settings_db.read_setting
    monkeypatch.setattr(settings_db, "read_setting", unreadable)
    assert owner.watcher.check_and_run() is False
    owner.chat.write_text(EXPORT + "12/05/2026, 14:35 - Ana Ion: ok\n", encoding="utf-8")
    assert owner.watcher.check_and_run() is False         # not read as "nobody is the owner"
    assert "am ales varianta cu balcon" in _ask_howard("ce ai ales?")

    monkeypatch.setattr(settings_db, "read_setting", readable)
    assert owner.watcher.check_and_run() is True          # the file that waited is read
    assert (owner.last_import()["total_messages"], owner.last_import()["my_messages"]) == (4, 1)


def test_an_archive_from_before_the_setting_is_read_again_only_once_a_name_is_set(owner):
    owner.watcher.check_and_run()
    summary = owner.home / "archive" / "ingestion_summary.json"
    old = json.loads(summary.read_text(encoding="utf-8"))
    for key in ("owner_names", "senders", "warnings"):
        del old[key]
    summary.write_text(json.dumps(old), encoding="utf-8")
    assert owner.watcher.check_and_run() is False
    owner.set_names("Mara-Ștefania Pop")
    assert owner.watcher.check_and_run() is True
    assert owner.last_import()["my_messages"] == 1


def test_reading_again_does_not_count_anything_twice(owner):
    owner.chat.write_text(EXPORT + "12/05/2026, 14:35 - Mara-Ștefania Pop: am decis sa iau un bmw\n", encoding="utf-8")
    owner.set_names("Mara-Ștefania Pop")
    owner.watcher.check_and_run()
    archive = owner.home / "archive"
    first = [json.loads((archive / f).read_text(encoding="utf-8")) for f in ("knowledge.json", "voice_profile.json")]
    assert first[0]["entities"]["bmw"]["mentions"] == 1
    owner.set_names("Mara-Ștefania Pop, Mara P.")
    assert owner.watcher.check_and_run() is True
    assert first == [json.loads((archive / f).read_text(encoding="utf-8")) for f in ("knowledge.json", "voice_profile.json")]


def test_the_last_import_is_for_the_owner_only(owner):
    owner.watcher.check_and_run()
    assert owner.client.get("/api/ingestion/provenance").status_code in (401, 403)
