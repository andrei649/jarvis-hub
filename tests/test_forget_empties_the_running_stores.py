"""A forget on a running hub (chapter 15, ADV-016, ADV-017, ADV-031).

The sweep emptied each file under the data root while the hub went on holding the same text in
memory: the inbox, the rooms and the notes still answered with it after a forget that said
``ok``, and the next message wrote it all back to the disk.
"""
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from agents.core import data_purge
from agents.core.notes import NotesStore
from agents.core.rooms import RoomStore
from agents.core.routers import backup as backup_routes
from agents.core.routers import notes as notes_routes
from agents.core.run_history import RunHistory
from agents.core.security.capability import KillSwitch

# `agents/web.py` imports the inbox by its short name, so the hub's own is of another copy of the package.
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "agents"))
from core.channel_inbox import ChannelInboxStore  # noqa: E402

MARKER = "MARKER-of-a-person"


@pytest.fixture()
def hub(tmp_path, monkeypatch):
    root = tmp_path / "data"
    root.mkdir()
    monkeypatch.setenv("JARVIS_HOME", str(root))
    monkeypatch.setenv("JARVIS_KEY_DIR", str(tmp_path / "keys"))
    orch = SimpleNamespace(session_id="web", notes=NotesStore(root / "notes.json"),
                           rooms=RoomStore(root / "rooms.json", host_id="h"),
                           channel_inbox=ChannelInboxStore(root / "channel_inbox.json"),
                           run_history=RunHistory(root / "run_history.json"))
    orch.notes.set("web", MARKER)
    orch.rooms.create(MARKER, ["jarvis"])
    _write_from_a_chat(orch, MARKER)
    orch.run_history.record("gecko", MARKER, MARKER, route="local")
    app = FastAPI()
    for routes in (backup_routes, notes_routes):
        monkeypatch.setattr(routes, "get_orch", lambda: orch)
        app.include_router(routes.router)
    monkeypatch.setattr(notes_routes, "require_component",
                        lambda name, _message: (orch, getattr(orch, name), None))
    with TestClient(app, client=("127.0.0.1", 5000)) as client:
        yield SimpleNamespace(root=root, orch=orch, client=client)


def _write_from_a_chat(orch, text):
    assert orch.channel_inbox.record_inbound(
        "telegram", text, sender="Dana", metadata={"chat_id": "7", "user_id": "7", "chat_type": "private"})


def _still_there(root):
    return sorted(p.relative_to(root).as_posix() for p in root.rglob("*")
                  if p.is_file() and MARKER.encode() in p.read_bytes())


def test_what_the_hub_holds_is_forgotten_and_does_not_come_back(hub):
    held = {"notes.json", "rooms.json", "channel_inbox.json", "run_history.json"}
    assert held <= set(_still_there(hub.root))

    answer = hub.client.post("/api/admin/forget", json={"confirm": "FORGET", "backup_first": False})
    assert answer.status_code == 200 and answer.json()["ok"] is True, answer.text
    assert _still_there(hub.root) == []
    assert hub.client.get("/api/notes").json()["content"] == ""
    assert MARKER not in json.dumps([hub.orch.rooms.list(), hub.orch.channel_inbox.threads(),
                                     hub.orch.run_history.list("gecko")], default=str)

    # Each store writes its whole content on the next change, which is how the text came back.
    hub.client.put("/api/notes", json={"content": "a new note"})
    hub.orch.rooms.create("a new room", ["jarvis"])
    _write_from_a_chat(hub.orch, "a new message")
    hub.orch.run_history.record("gecko", "a new question", "a new answer", route="local")
    assert _still_there(hub.root) == []
    assert "a new note" in (hub.root / "notes.json").read_text(encoding="utf-8")


def test_what_the_hub_shows_of_its_last_work_is_forgotten(hub, monkeypatch):
    """The traces, the runs of workflows, the last reflection, the sub-agents and the advisors of a
    committee are in memory only: no file is emptied for them, and each page went on showing them."""
    from agents.core.autonomy.reflection import DailyReflector
    from agents.core.llm import moa
    from agents.core.observability.tracer import Tracer
    from agents.core.routers import analytics, mesh, workflows
    from agents.core.subagents import SubAgentManager
    from agents.core.workflows.engine import WorkflowEngine

    orch, client = hub.orch, hub.client
    for routes in (analytics, mesh, workflows):
        monkeypatch.setattr(routes, "get_orch", lambda: orch)
        client.app.include_router(routes.router)
    orch.get_setting = lambda _key, default=None: default
    orch.tracer, orch.workflow_engine = Tracer(), WorkflowEngine(orch)
    orch.reflector = DailyReflector.__new__(DailyReflector)
    orch.reflector._last_run, orch.reflector._last_result = None, {"lessons": [MARKER]}
    orch.subagents = SubAgentManager()
    orch.tracer.record({"text": MARKER, "text_preview": MARKER})
    orch.workflow_engine.recent_runs.append({"pipeline_id": "p", "steps": [{"input_preview": MARKER}]})
    child = {"id": "c", "task": MARKER, "status": "running", "finished_at": None, "result": None}
    orch.subagents._spawns["c"] = child
    monkeypatch.setitem(moa._LAST_RUNS, "web", {"text": MARKER})
    pages = ("/api/traces", "/api/workflows/traces", "/api/reflection/status", "/api/subagents")
    assert [page for page in pages if MARKER in client.get(page).text] == list(pages)

    forget = {"confirm": "FORGET", "backup_first": False}
    answer = client.post("/api/admin/forget", json=forget).json()
    assert answer["ok"] is False and "1 still running" in " ".join(answer["not_erased"]), answer
    child.update(status="done", finished_at=1.0)
    answer = client.post("/api/admin/forget", json=forget).json()
    assert answer["ok"] is True, answer
    assert [page for page in pages if MARKER in client.get(page).text] == [] and moa.last_run("web") is None


def test_a_room_joined_after_a_forget_outlives_a_restart(tmp_path):
    """The hub signs with the keys it holds until it stops. Emptied in the store too, the next save wrote
    them away, and the hub that started next had others than the one the room had let in."""
    from agents.core.room_peers import RoomPeerService

    def start():
        return RoomPeerService(state_path=tmp_path / "room_peers.json", key_path=tmp_path / "room_peers_keys.json",
                               hub_id="h")

    before = start()
    before._keys.data["link_grants"]["old"] = MARKER
    before._keys.save()
    data_purge.purge_data(str(tmp_path), backup_first=False)
    before._keys.data["link_grants"]["new"] = "a grant"
    before._keys.save()                                 # what joining a room does
    after = start()
    assert after.public_key == before.public_key
    assert after._keys.data["link_grants"] == {"new": "a grant"}


def test_the_archive_made_first_still_holds_what_was_forgotten(hub, tmp_path):
    from agents.core import backup

    answer = hub.client.post("/api/admin/forget", json={"confirm": "FORGET"}).json()
    backup.restore_backup(answer["backup"]["archive"], str(tmp_path / "back"))
    assert "notes.json" in _still_there(tmp_path / "back")


def test_a_store_that_is_busy_is_named_and_not_called_erased(hub, monkeypatch):
    monkeypatch.setattr(data_purge, "STORE_LOCK_WAIT_S", 0.05)
    with hub.orch.notes._lock:
        answer = hub.client.post("/api/admin/forget", json={"confirm": "FORGET", "backup_first": False}).json()
    assert answer["ok"] is False
    assert any("notes.json" in line for line in answer["not_erased"]), answer["not_erased"]


def test_a_forget_does_not_lift_the_stop(hub):
    """The stop file was emptied with the rest, so the next start came up with the stop lifted."""
    stop = KillSwitch(hub.root / "kill_switch.json")
    stop.engage(reason="the owner stopped everything")
    assert hub.client.post("/api/admin/forget", json={"confirm": "FORGET", "backup_first": False}).json()["ok"] is True
    assert stop.is_halted()
    assert KillSwitch(hub.root / "kill_switch.json").is_halted()


def test_the_command_does_not_erase_behind_a_running_hub(hub, monkeypatch, capsys):
    """It reaches the files only: the hub would answer with the old text and write it back."""
    asked = []
    monkeypatch.setattr(data_purge._install_identity, "hub_lock_held_elsewhere",
                        lambda root: asked.append(root) or True)
    assert data_purge._main(["--confirm", "--no-backup", "--source-root", str(hub.root)]) == 1
    assert "stop Nerva" in capsys.readouterr().out and "notes.json" in _still_there(hub.root)
    monkeypatch.setattr(data_purge._install_identity, "hub_lock_held_elsewhere", lambda root: False)
    assert data_purge._main(["--confirm", "--no-backup", "--source-root", str(hub.root)]) == 0
    assert asked == [hub.root] and _still_there(hub.root) == []


def test_a_store_of_another_folder_is_left_alone(hub, tmp_path):
    other = NotesStore(tmp_path / "elsewhere" / "notes.json")
    other.set("web", "not part of this root")
    hub.client.post("/api/admin/forget", json={"confirm": "FORGET", "backup_first": False})
    assert other.get("web") == "not part of this root"
