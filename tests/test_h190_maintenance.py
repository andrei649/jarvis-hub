"""H190 — the upkeep a Command Center offers: what each operation is said to do is what it does, and
each one that erases or changes something asks the Action Kernel first.

The page's list is ``frontend/src/panels/maintenance-operations.json``. Real here: the web app and
its guards, the kernel with its stop switch, the audit log, the conversations with their files, the
hub's session store and the long-term memory. Set by hand: the credential, the data folder."""

import asyncio
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from starlette.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "agents"))

import agents.web as web  # noqa: E402
from agents.core import backup, codeintel, data_purge, paths  # noqa: E402
from agents.core.autonomy.policy import AutonomyPolicy  # noqa: E402
from agents.core.capability_manifests import manifest_for_action  # noqa: E402
from agents.core.checkpoint import CheckpointManager  # noqa: E402
from agents.core.kernel.registry import Mediation, classify  # noqa: E402
from agents.core.memory import conversation as conversation_mod  # noqa: E402
from agents.core.memory import persistence  # noqa: E402
from agents.core.memory.manager import MemoryManager  # noqa: E402
from agents.core.security.audit import AuditLogger  # noqa: E402
from agents.core.security.capability import CapabilityBroker, KillSwitch  # noqa: E402
from agents.core.skills import curator_operations  # noqa: E402

OPERATIONS = json.loads((ROOT / "frontend/src/panels/maintenance-operations.json").read_text(encoding="utf-8"))
CLEAR = "/api/admin/memory/clear"


class Hub:
    def __init__(self, root, monkeypatch):
        self.root, self.patch = root, monkeypatch
        self.http = TestClient(web.app, headers={"X-Admin-Token": "t"})
        self.audit = AuditLogger(str(root / "audit.db"))
        self.stop = KillSwitch(root / "kill.json")
        self.store = CheckpointManager(str(root / "checkpoints.db"))
        self.memory = MemoryManager(vector_backend="off")
        self.memory.set_checkpoint_manager(self.store)
        self.store.initialize()
        self.orch = SimpleNamespace(
            memory=self.memory, checkpoints=self.store, audit=self.audit, kill_switch=self.stop,
            capabilities=CapabilityBroker(), autonomy_policy=AutonomyPolicy(), intent_log=None,
            entities=None, decay=None, bitemporal=None, session_id="")
        monkeypatch.setattr(web, "orch", self.orch)

    def say(self, session, text):
        asyncio.run(self.memory.conversation.add_turn(session, "user", text))
        asyncio.run(self.memory.conversation.settled(session))

    def open(self):
        return set(self.memory.conversation.sessions)

    def rows(self):
        return [e.action_taken for e in self.audit.query(limit=50) if e.action_taken == "session_memory_clear"]


@pytest.fixture
def hub(tmp_path, monkeypatch):
    data = tmp_path / "data"
    data.mkdir()
    monkeypatch.setattr(paths, "data_root", lambda environ=None: data)
    monkeypatch.setattr(data_purge, "data_root", lambda environ=None: data)
    monkeypatch.setattr(backup, "data_root", lambda environ=None: data)
    monkeypatch.setattr(conversation_mod, "MEMORY_DIR", data)
    monkeypatch.setattr(persistence, "MEMORY_DIR", data)
    monkeypatch.setattr(web, "ADMIN_TOKEN", "t")
    monkeypatch.setenv("JARVIS_ACTION_KERNEL", "1")
    monkeypatch.setenv("JARVIS_BACKUP_KEY", "maintenance-test-only")
    made = Hub(data, monkeypatch)
    yield made
    made.audit.close()
    made.store.close()


def test_the_list_names_a_real_owner_route_and_the_kernel_knows_each_kind():
    guards = json.loads((ROOT / "tests/_snapshots/route_auth.json").read_text(encoding="utf-8"))
    for op in OPERATIONS:
        assert guards.get(op["route"]) == "admin", op["id"]
        for kind in op["kinds"]:
            manifest = manifest_for_action(kind)
            assert manifest is not None and classify(kind) is Mediation.KERNEL, (op["id"], kind)
            if manifest.rollback.mode == "none":
                assert op["undo"] == "no", (op["id"], "the page promises an undo the hub does not have")
        if op["undo"] != "nothing" or op["asks"] != "press":
            assert op["kinds"], (op["id"], "changes something and names no kernel kind")


def test_every_maintenance_operation_of_the_kernel_is_on_the_list():
    mine = {op["id"] for op in OPERATIONS if "admin.maintenance" in op["kinds"]}
    assert mine == set(manifest_for_action("admin.maintenance").supports)


def test_what_the_curator_does_can_be_undone_as_the_page_says():
    assert {op["undo"] for op in OPERATIONS if op["group"] == "curator"} == {"yes"}
    changes = set(curator_operations.MUTATIONS) - {"backup"}
    assert changes == curator_operations._UNDOABLE


@pytest.mark.parametrize(("path", "body"), [
    (CLEAR, {}), ("/api/admin/forget", {"confirm": "FORGET"}),
    ("/api/memory/reset", {"confirm": "RESET"}), ("/api/codeintel/reindex", {})])
def test_an_emergency_stop_refuses_the_operation_and_nothing_changes(hub, monkeypatch, path, body):
    monkeypatch.setattr(codeintel, "reindex", lambda: pytest.fail("the index was rebuilt"))
    erased = []
    living = SimpleNamespace(core=SimpleNamespace(clear=lambda: erased.append("core") or 0),
                             user_core=SimpleNamespace(clear=lambda: erased.append("user") or 0))
    monkeypatch.setattr("agents.core.routers.memory_kg._memory_module", lambda orch: living)
    hub.say("talk-1", "the red kettle")
    hub.stop.engage("global", "test")
    got = hub.http.post(path, json=body)
    assert got.status_code == 403 and got.json()["error"].startswith("kernel denied"), got.text
    assert hub.open() == {"talk-1"} and hub.rows() == [] and erased == []
    assert "red kettle" in (hub.root / "talk-1.jsonl").read_text(encoding="utf-8")
    assert not backup.pre_forget_dir(hub.root).exists()


def test_the_open_conversations_are_closed_with_one_audit_row_and_the_saved_ones_load_again(hub):
    hub.say("talk-1", "the red kettle")
    hub.say("talk-2", "the blue cup")
    with hub.store._lock, hub.store._conn as db:
        db.execute("INSERT INTO held_inputs(id,session_id,instance,scope,number,request_id,text,agent,options,"
                   "surface,state,created_at,changed_at) VALUES('h1','talk-2','i','s',1,'r','later','','{}','web','waiting',0,0)")
    got = hub.http.post(CLEAR, json={})
    assert (got.status_code, got.json()["closed"], got.json()["left_open"]) == (200, 2, 0), got.text
    assert hub.open() == set() and hub.rows() == ["session_memory_clear"]
    assert hub.store._conn.execute("SELECT COUNT(*) FROM held_inputs").fetchone()[0] == 0    # gone for good
    again = asyncio.run(hub.memory.conversation.get_history("talk-1"))
    assert [turn["content"] for turn in again] == ["the red kettle"]


def test_a_message_after_the_clear_is_added_to_the_saved_conversation_not_saved_over_it(hub):
    hub.say("talk-1", "the red kettle")
    assert hub.http.post(CLEAR, json={}).status_code == 200
    hub.say("talk-1", "the blue cup")
    saved = json.loads((hub.root / "talk-1.json").read_text(encoding="utf-8"))
    assert [turn["content"] for turn in saved["turns"]] == ["the red kettle", "the blue cup"]


def test_a_conversation_the_disk_does_not_hold_whole_stays_open(hub):
    hub.say("talk-1", "the red kettle")
    (hub.root / "talk-1.json").unlink()
    got = hub.http.post(CLEAR, json={}).json()
    assert (got["closed"], got["left_open"]) == (0, 1) and hub.open() == {"talk-1"}


def test_a_saved_conversation_with_a_picture_stays_open_and_is_counted(hub):
    picture = {"kind": "image", "count": 1, "model": "local-vision", "backend": "ollama", "local": True}
    asyncio.run(hub.memory.conversation.add_turn("talk-1", "user", "what is this", media=picture))
    asyncio.run(hub.memory.conversation.settled("talk-1"))
    assert "what is this" in (hub.root / "talk-1.json").read_text(encoding="utf-8")
    got = hub.http.post(CLEAR, json={}).json()
    assert (got["closed"], got["left_open"]) == (0, 1) and hub.open() == {"talk-1"}


def test_the_hub_keeps_its_current_conversation_while_the_open_ones_are_closed(hub, monkeypatch):
    hub.say("talk-1", "the red kettle")
    hub.say("talk-2", "the blue cup")
    conversation, seen = hub.memory.conversation, []
    conversation.current_session_id = "talk-1"
    read = conversation._read_saved

    async def watched(session):
        seen.append(conversation.current_session_id)      # what another door would read meanwhile
        return await read(session)

    monkeypatch.setattr(conversation, "_read_saved", watched)
    assert hub.http.post(CLEAR, json={}).json()["closed"] == 2
    assert seen == ["talk-1", "talk-1"] and conversation.current_session_id == "talk-1"


def test_a_clear_that_cannot_be_audited_is_not_made(hub):
    hub.say("talk-1", "the red kettle")
    hub.orch.audit = None
    got = hub.http.post(CLEAR, json={})
    assert (got.status_code, got.json()["reason"]) == (503, "audit_unavailable")
    assert hub.open() == {"talk-1"}


def test_the_purge_contract_can_refuse_the_clear(hub, monkeypatch):
    hub.say("talk-1", "the red kettle")
    monkeypatch.setattr(data_purge, "purge_contract_denial",
                        lambda **asked: "unknown_source" if asked["source"] == "api.admin.memory.clear" else None)
    got = hub.http.post(CLEAR, json={})
    assert (got.status_code, got.json()["error"]) == (403, "contract denied: unknown_source")
    assert hub.open() == {"talk-1"} and hub.rows() == []


def test_a_guest_cannot_clear(hub):
    hub.say("talk-1", "the red kettle")
    assert TestClient(web.app).post(CLEAR, json={}).status_code in (401, 403)
    assert hub.open() == {"talk-1"}


def test_a_forget_keeps_the_one_copy_the_page_promises_and_the_next_replaces_it(hub):
    for said in ("the red kettle", "the blue cup"):
        hub.say("talk-1", said)
        got = hub.http.post("/api/admin/forget", json={"confirm": "FORGET"})
        assert got.status_code == 200, got.text
        assert not (hub.root / "talk-1.jsonl").exists()
        assert len([p for p in backup.pre_forget_dir(hub.root).iterdir() if p.is_file()]) == 1
