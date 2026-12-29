"""H495: one planted credential, walked through a running hub, ends in no file and on no screen.

One hub boots on a folder of its own with a loopback model server. The credential is planted the
ways it really arrives: typed in a chat, read from a file by a tool, repeated by the model, inside
a call that waits for approval, in a job and in what the job answered, in a mission, a room, a
note, a feedback message, a request to the OpenAI-compatible API, and what the owner sets up: a
workshop board, a research report, a watchlist, a data space, a webhook, a payment mandate and more
(``_SET_UP``). Two are planted: one with a vendor's shape, and one that only its name
(``SERVICE_PASSWORD``) makes a credential, with quotes around it and without.

Then every byte below the hub's folder is read, file names included, and every list a screen
reads (``_NOT_READ`` and ``_ITS_OWNER`` name the exceptions). What has to keep working is checked beside it: the approved call wrote the real value, the
job asked the model with it, the note reads back as it was typed, undo gives the file back.

``test_every_store_is_named_here`` and ``test_every_file_the_hub_writes_is_named_here`` list the
hub's stores and the modules that write files: a new one has to say what it does.
"""
from __future__ import annotations

import base64
import contextlib
import json
import os
import re
import sqlite3
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from agents.core import checkpoint, settings_db
from agents.core.persistence import JsonStore
from agents.core.security import log_redaction, store_scrub, store_seal
from agents.core.security.store_scrub import holds_credential, scrub_stored_text
from tests.test_h066_chat_edit_permission import Hub, Model

CORE = Path(__file__).resolve().parent.parent / "agents" / "core"
# Assembled, never written out: a key-shaped literal in a file is what push protection refuses.
BODY = "Zq9Walker7"
KEY = "sk-ant-" + BODY * 4
PLAIN = "blue-harbour-" + "walnut-4471"          # no vendor shape: only its name says what it is
QUOTED = f'export SERVICE_PASSWORD="{PLAIN}" && ./deploy'      # the ordinary way to write it in a command
DOTENV = f"SERVICE_PASSWORD={PLAIN}\nPROVIDER_KEY={KEY}\n"
OWNER = {"X-Admin-Token": "h495-owner"}


def leaks(root: Path) -> list[str]:
    """Where a planted credential can still be read below *root*, by name or by content."""
    found = []
    for path in sorted(root.rglob("*")):
        for what in (BODY, PLAIN):
            if what.lower() in path.name.lower():
                found.append(f"the name of {path.relative_to(root)}")
            if path.is_file() and what.lower().encode() in path.read_bytes().lower():
                found.append(f"{path.relative_to(root)} holds {what}")
    return found


def readable(text: str) -> bool:
    return any(what.lower() in text.lower() for what in (BODY, PLAIN))


def tool_call(name: str, args: dict) -> dict:
    return {"tool_calls": [{"id": "c1", "type": "function",
                            "function": {"name": name, "arguments": json.dumps(args)}}]}


class Walk(Hub):
    def say_in(self, text: str, *, script=(), session="walk", route="/chat"):
        self.model.script[:] = list(script)
        answer = self.client.post(route, headers=OWNER, json={"message": text, "session_id": session})
        assert answer.status_code == 200, answer.text
        return answer

    def post(self, path: str, body: dict, headers=OWNER) -> dict:
        answer = self.client.post(path, headers=headers, json=body)
        assert answer.status_code in (200, 201), (path, answer.text)
        return answer.json()

    def get(self, path: str) -> dict:
        answer = self.client.get(path, headers=OWNER)
        assert answer.status_code == 200, (path, answer.text)
        return answer.json()

    def asked(self, since: int) -> str:
        """What the model server was sent from request *since* on."""
        return json.dumps(self.model.requests[since:], ensure_ascii=False)


@contextlib.contextmanager
def walked(home: Path):
    """A hub on a folder of its own below *home*, after the walk."""
    from agents import web
    from agents.core.openai_api.store import get_store

    before = dict(os.environ)
    root = home / "files"
    (root / "notes").mkdir(parents=True)
    model = Model()
    with pytest.MonkeyPatch.context() as patch:
        for name, value in {
            "JARVIS_HOME": str(home / "data"), "JARVIS_FILE_TOOLS": "1", "JARVIS_FILE_ROOTS": str(root),
            "JARVIS_FILE_WRITE_ROOTS": "", "JARVIS_ADMIN_TOKEN": "h495-owner", "JARVIS_USER_TOKEN": "h495-user",
            "JARVIS_LM_STUDIO_URL": model.url, "JARVIS_LLM_WARMUP": "0", "GEMINI_API_KEY": "",
            "ANTHROPIC_API_KEY": "", "JARVIS_ACTION_KERNEL": "1", "JARVIS_CODE_GUIDANCE": "1", "JARVIS_MEDIA_DIRECTOR": "1",
        }.items():
            patch.setenv(name, value)
        patch.setattr(settings_db, "DB_PATH", home / "data" / "settings.db")
        patch.setattr(checkpoint, "CHECKPOINT_DIR", home / "data" / "checkpoints")
        (home / "data").mkdir()
        settings_db.init_db(force=True)
        settings_db.put_category("llm", {"tool_loop_enabled": True, "kanban": True})
        settings_db.put_category("openai_api", {"enabled": True})
        with TestClient(web.app) as client:
            walk = Walk(client, web.orch, root, model)
            walk.data = home / "data"
            # A few stores fixed their path when they were imported, below the suite's own folder.
            walk.fixed = Path(before["JARVIS_HOME"])
            client.portal.call(walk.orch.new_session, "walk")
            _plant(walk, get_store())
            yield walk
            client.portal.call(walk.orch.new_session)       # the next file in this process starts without these notes
    model.stop()
    os.environ.clear()
    os.environ.update(before)


@pytest.fixture(scope="module")
def hub(tmp_path_factory):
    with walked(tmp_path_factory.mktemp("h495")) as walk:
        yield walk


ASSIGNED = f'SERVICE_PASSWORD="{PLAIN}"'
BOTH = f"{QUOTED}\nand {KEY}"
#: What the owner sets up on a screen, with both credentials in every text it takes.
_SET_UP = [
    ("POST", "/api/workshop/boards", {"title": f"board {KEY}", "goal": BOTH, "instructions": BOTH}),
    ("POST", "/api/research/reports", {"question": f"what does {BOTH}", "sources": [
        {"ref": f"notes/{KEY}", "label": QUOTED, "text": f"The shop opens at nine. {BOTH}"}]}),
    ("POST", "/api/market/watchlist/saved", {"symbol": "ABC", "low": 1, "note": BOTH}),
    ("POST", "/api/memory/spaces", {"name": ASSIGNED, "sources": [KEY]}),
    ("POST", "/api/memory/spaces/assign", {"agent": "jarvis", "space": ASSIGNED}),
    ("POST", "/api/webhooks", {"name": KEY, "target": "jarvis", "target_type": "agent", "prompt": BOTH, "description": QUOTED}),
    ("POST", "/api/payments/mandates", {"payees": [QUOTED, KEY], "per_payment_cap": 5, "total_cap": 9}),
    ("POST", "/api/admin/widgets", {"title": KEY, "greeting": BOTH}),
    ("POST", "/api/kg/entities", {"name": QUOTED, "type": "tool", "properties": {"password": PLAIN, "note": BOTH, "n": 1}}),
    ("POST", "/api/kg/relations", {"source": QUOTED, "relation": "opens", "target": KEY}),
    ("POST", "/api/kg/facts", {"subject": KEY, "predicate": "opens", "object": QUOTED}),
    ("POST", "/api/a2a/peers", {"peer_id": "other", "name": BOTH}),
    ("POST", "/api/gateways", {"label": ASSIGNED, "kind": "remote", "url": "https://hub.example.test"}),
    ("PUT", "/api/llm/moa/presets/walk", {"proposers": ["local:a", "local:b"], "aggregator": "local:c", "description": QUOTED}),
    ("POST", "/api/media/devices", {"id": "tv", "name": QUOTED, "kind": "tv"}),
    ("PUT", "/api/sync/device", {"label": QUOTED}),
    ("POST", "/api/sync/peers", {"peer_id": "p1", "label": QUOTED, "url": "https://p.example.test"}),
    ("POST", "/api/satellites/register", {"satellite_id": "s1", "meta": {"note": BOTH}}),
    ("POST", "/api/arena/run", {"query": BOTH, "agents": ["jarvis", "howard"]}),
    ("POST", "/api/kanban/boards", {"slug": "walk", "name": QUOTED, "description": BOTH}),
    ("POST", "/api/kanban/command", {"argv": ["create", BOTH]}),
    ("PUT", "/api/notes", {"content": BOTH}),
    ("POST", "/api/vault", {"name": QUOTED, "data_base64": "YWJj"}),
    ("POST", "/api/subagents/pause", {"reason": BOTH}), ("POST", "/api/subagents/resume", {}),
    ("POST", "/api/security/kill-switch", {"scope": "walk", "engage": True, "reason": BOTH}),
    ("POST", "/api/workflows", {"id": f"say_{KEY}_{PLAIN}_ok", "name": QUOTED, "steps": [
        {"id": "a", "agent_id": "jarvis", "prompt_template": BOTH}]}),
    ("POST", "/autonomy/tasks", {"agent": "steve", "kind": "demo.x", "title": QUOTED,
                                 "payload": {"command": QUOTED, "argv": ["curl", "-u", f"bob:{PLAIN}"]}}),
    ("POST", "/api/jobs", {"name": QUOTED, "schedule_text": "every day at 8:00", "first_run": False,
                           "options": {"deliver": []}, "action": {"type": "ask", "agent": "jarvis", "prompt": BOTH}}),
]


def _plant(hub: Walk, api_keys) -> None:
    from agents.core.routers import workflows

    notes = hub.folder
    at = len(hub.model.requests)
    hub.say_in(f"my key is {KEY}, and\n{DOTENV}", script=[{"content": f"I will use {KEY}"}])
    hub.first_asked = hub.asked(at)
    at = len(hub.model.requests)
    hub.streamed = hub.say_in("and now?", script=[{"content": f"Still {KEY}, as you said"}], route="/chat/stream").text
    hub.second_asked = hub.asked(at)

    (notes / "settings.txt").write_text(DOTENV, encoding="utf-8")
    hub.say_in("read my settings", script=[
        tool_call("file_read", {"path": str(notes / "settings.txt")}), {"content": f"It says {DOTENV}"}])

    # The approved call: it replaces a file that already held a credential, so undo has a copy.
    (notes / "out.txt").write_text(f"OLD_{DOTENV}", encoding="utf-8")
    hub.asked_to_write = hub.say_in("write the settings", script=[
        tool_call("file_write", {"path": str(notes / "out.txt"), "content": DOTENV}),
        {"content": "I asked."}]).text
    [hub.card] = hub.get("/autonomy/approvals")["pending"]
    hub.accepted = hub.post(f"/autonomy/tasks/{hub.card['id']}/decision",
                            {"action": "accept", "reason": f"because {KEY}"})
    hub.tick()

    hub.waiting = hub.post("/autonomy/tasks", {
        "agent": "steve", "kind": "demo.deploy", "title": f"deploy with {KEY}",
        "payload": {"command": f"curl -H 'x-api-key: {KEY}' https://api.example.test", "password": PLAIN,
                    "region": "north", "tries": 1}})["task"]
    job = hub.post("/api/jobs", {
        "name": "nightly", "schedule_text": "every day at 9:00", "first_run": False, "options": {"deliver": []},
        "action": {"type": "ask", "agent": "jarvis", "prompt": f"check the service with {KEY}"}})["job"]
    hub.job_id = job["id"]
    at = len(hub.model.requests)
    hub.model.script[:] = [{"content": f"The job answers {DOTENV}"}]

    async def fire():
        return await hub.orch.jobs.fire(hub.job_id, force=True)

    assert hub.client.portal.call(fire).status == "ok"
    hub.job_asked = hub.asked(at)

    hub.post("/api/missions", {"title": f"move to {KEY}", "goal": DOTENV, "plan": [f"use {KEY}"]})
    room = hub.post("/api/rooms", {"name": f"room {KEY}", "description": DOTENV})["room"]["id"]
    hub.model.script[:] = [{"content": f"The room hears {KEY}"}]
    hub.post(f"/api/rooms/{room}/message", {"message": f"hello {KEY}"})
    steps = [{"id": "a", "agent_id": "jarvis", "prompt_template": f"use {KEY} on {{input}}"}]
    hub.post("/api/workflows", {"id": "h495", "name": "deploy", "steps": steps})
    hub.model.script[:] = [{"content": f"The step says {KEY}"}]
    at = len(hub.model.requests)
    hub.ran = hub.post("/api/workflows/run", {"pipeline_id": "h495", "input": f"the shop, {DOTENV}"})
    hub.step_asked = hub.asked(at)
    hub.workflows = workflows._wf_store()._file("h495")
    hub.post("/api/feedback", {"kind": "bug", "message": f"it printed {KEY}"})
    hub.note = hub.post("/api/notes/docs", {"title": f"The key is {KEY}"})["id"]
    bearer = {"Authorization": "Bearer " + api_keys.issue("walk", owner=True)[0]}
    served = hub.client.get("/v1/models", headers=bearer).json()["data"][0]["id"]
    hub.model.script[:] = [{"content": f"Answer with {KEY}"}]
    hub.post("/v1/responses", {"model": served, "input": f"use {KEY}", "store": True}, bearer)
    hub.board_card = hub.post("/api/kanban/tasks", {"title": f"card {KEY}", "body": DOTENV, "triage": True})["task"]["id"]
    hub.post(f"/api/kanban/tasks/{hub.board_card}/comments", {"body": f"tried {KEY}"})
    hub.model.script[:] = [{"content": f"The helper found {KEY}"}]
    hub.helper = hub.client.post("/api/subagents/spawn", headers=OWNER, json={
        "agent": "jarvis", "task": f"look with {KEY}", "wait": True})
    hub.model.script[:] = [{"content": f"On the phone: {KEY}"}]
    hub.client.portal.call(lambda: hub.orch.handle_input(f"from the phone {KEY}", channel="telegram", session_id="walk"))
    hub.say_in(f"/title about {KEY}")
    hub.say_in(f"/plan use {KEY}", script=[{"content": f"1. Use {KEY}"}])
    hub.say_in(json.dumps({"env": QUOTED}), script=[
        tool_call("file_write", {"path": str(notes / "quoted.txt"), "content": ASSIGNED + "\n"}),
        {"content": f"I asked to write {QUOTED}"}])
    hub.replies = {}
    for verb, path, body in _SET_UP:
        answer = hub.client.request(verb, path, headers=OWNER, json=body)
        assert answer.status_code in (200, 201, 202), (path, answer.text)
        hub.replies.setdefault(path, answer)
        if path == "/api/subagents/pause":
            hub.paused = leaks(hub.data)
    hub.exported = hub.post("/api/admin/export", {})
    hub.client.portal.call(hub.orch.memory.flush_embeddings)


# ── the whole walk ───────────────────────────────────────────────────────────


def test_the_planted_credential_is_in_no_file_of_the_hub_and_in_no_file_name(hub):
    from agents.core import feedback_store

    assert leaks(hub.data) == [] and leaks(hub.fixed) == [] and hub.paused == []
    # Each of these was written by the walk: the file holds the text around the credential, and
    # in its place a mask (nobody needs the credential there) or its ciphertext (somebody does).
    masked = ["walk.json", "walk.jsonl", hub.orch.run_history.path, "learning/jarvis.jsonl", "exports"]
    sealed = ["workshop_studio", "research_reports", "market", "data_spaces.json", "webhooks.json", "kanban/kanban/boards/walk",
              "e2e_sync_state.json", hub.queue.db_path, hub.orch.jobs.store._path, hub.orch.missions.db_path, hub.orch.rooms.path,
              feedback_store._db.path, "notes.db", hub.workflows]
    for names, mark in ((masked, b"[REDACTED:"), (sealed, b"[sealed:")):
        for name in names:
            path = next((root / name for root in (hub.data, hub.fixed) if (root / name).exists()), hub.data / name)
            files = [path, path.with_name(path.name + "-wal")] if path.suffix == ".db" else (
                [path] if path.is_file() else sorted(path.rglob("*.json")))
            assert any(mark in file.read_bytes() for file in files if file.exists()), name
    # And the copy undo keeps of the replaced file.
    assert any(p.read_bytes().startswith(b"nerva-sealed-file:1:")
               for p in (hub.data / "file_tools").rglob("*") if p.is_file())


#: Streams, and routes that spend a second or more on something with no text of a person in it.
_NOT_READ = ("stream", "events", "/api/codeintel", "/api/admin/ops/update", "/api/oracle", "/api/admin/mcp/catalog",
             "/openapi.json", "/docs", "/redoc")
#: The owner's own documents in the editor that saves them back, and the names in their vault.
_ITS_OWNER = ("/api/notes/docs", "/api/notes", "/api/vault")


def test_no_list_a_screen_reads_shows_it(hub):
    paths = sorted(path for path, ops in hub.client.app.openapi()["paths"].items()
                   if "get" in ops and "{" not in path and not any(part in path for part in _NOT_READ))
    assert len(paths) > 250
    showing = []
    for path in [*paths, f"/api/jobs/{hub.job_id}", f"/autonomy/tasks/{hub.waiting['id']}/preview",
                 "/sessions/walk/transcript", f"/api/kanban/tasks/{hub.board_card}"]:
        answer = hub.client.get(path, headers=OWNER, params={"session_id": "walk"})
        if readable(answer.text) and path not in _ITS_OWNER:
            showing.append(path)
    assert showing == []
    # They did show the rows, with a mask in them.
    for path in ("/autonomy/approvals", "/autonomy/tasks", "/api/jobs", "/api/jobs/inbox", "/api/missions",
                 "/api/rooms", "/api/kanban/board", "/tasks", "/sessions", "/autonomy/brief", "/api/workshop/boards",
                 "/api/research/reports", "/api/market/watchlist/saved", "/api/memory/spaces", "/api/webhooks",
                 "/api/payments/mandates", "/api/admin/widgets", "/api/kg/entities", "/api/kg/facts/as-of",
                 "/api/a2a/peers", "/api/gateways", "/api/llm/moa/presets", "/api/sync", "/api/satellites",
                 "/api/kanban/boards", "/api/security/kill-switch/details", "/api/media/devices", "/api/admin/audit"):
        assert "[REDACTED:" in json.dumps(hub.get(path)), path
    assert not readable(hub.asked_to_write) and not readable(hub.helper.text)
    for path, answer in hub.replies.items():                # what was typed comes back masked, but in its editor
        assert not readable(answer.text) or path in (*_ITS_OWNER, "/api/workshop/boards"), path
    # What is shown once, or is what the thing is addressed by, is shown.
    assert hub.replies["/api/webhooks"].json()["token"] and hub.replies["/api/a2a/peers"].json()["secret"]
    assert hub.replies["/api/admin/widgets"].json()["widget"]["token"] in [row["token"] for row in hub.get("/api/admin/widgets")["widgets"]]
    for reply in (json.dumps(hub.ran), hub.streamed, json.dumps(hub.card), json.dumps(hub.accepted), json.dumps(hub.waiting)):
        assert not readable(reply) and "[REDACTED:" in reply


def test_what_the_owner_approved_ran_with_the_real_value(hub):
    task = hub.queue.get(hub.card["id"])
    assert task.status == "done" and (hub.folder / "out.txt").read_text(encoding="utf-8") == DOTENV
    assert task.payload["args"]["content"] == DOTENV               # the running hub has it, exactly
    assert KEY in hub.job_asked and KEY in hub.step_asked           # so did the job's question, and the step's


def test_the_model_reads_a_typed_credential_in_its_own_turn_and_not_in_the_next(hub):
    assert KEY in hub.first_asked and PLAIN in hub.first_asked
    assert not readable(hub.second_asked) and "[REDACTED:" in hub.second_asked


def test_the_export_masks_every_store_and_says_how_many(hub):
    text = Path(hub.exported["export"]).read_text(encoding="utf-8")
    document = json.loads(text)
    assert not readable(text) and "[sealed:" not in text
    assert document["credentials_masked"] == hub.exported["credentials_masked"] > 5
    titles = [row["title"] for row in document["databases"]["autonomy.db"]["tasks"]]
    assert "deploy with [REDACTED:sealed]" in titles
    assert document["databases"]["notes.db"]["docs"][0]["title"] == "The key is [REDACTED:sealed]"


def test_a_note_reads_back_exactly_as_it_was_typed(hub):
    assert [doc["title"] for doc in hub.get("/api/notes/docs")["docs"]] == [f"The key is {KEY}"]


def test_undo_gives_back_a_file_whose_copy_was_encrypted(tmp_path, data):
    from agents.core.checkpoint_payloads import CheckpointPayloadStore
    from agents.core.file_tools import SnapshotStore

    target, old = tmp_path / "service.txt", DOTENV.encode() + b"\x00\xff"
    target.write_bytes(old)
    snapshots = SnapshotStore(tmp_path / "snapshots")
    kept = snapshots.take_captured(target, existed=True, data=old, mode=0o600)
    assert leaks(tmp_path / "snapshots") == []
    assert snapshots.load(kept.ref) == kept and snapshots.blob(kept) == old
    if os.name == "posix":
        payloads = CheckpointPayloadStore(snapshots)
        ref = payloads.put_blob(old)
        assert payloads.put_blob(old) == ref and payloads.blob(ref, len(old)) == old     # the same copy again
        assert payloads.inventory()["complete"] is True and leaks(tmp_path / "snapshots") == []


def test_a_result_too_large_for_the_model_is_kept_without_its_credentials(tmp_path):
    from agents.core.tool_result_store import ToolResultStore, preview_envelope

    result = {"ok": True, "result": {"lines": ["a line"] * 50, "env": DOTENV, "url": f"postgres://u:{PLAIN}@db/x"}}
    encoded = json.dumps(result)
    kept = ToolResultStore(tmp_path).spill(encoded, tool="web_extract")
    body = Path(kept.path).read_text(encoding="utf-8")
    assert not readable(body) and json.loads(body)["result"]["lines"] == ["a line"] * 50
    assert kept.stored_bytes == len(body.encode()) and kept.masked
    assert "are masked as [REDACTED:...]" in preview_envelope(encoded, tool="web_extract", ok=True, reason=None, spill=kept)
    plain = ToolResultStore(tmp_path).spill(json.dumps({"ok": True}), tool="web_extract")
    assert Path(plain.path).read_text(encoding="utf-8") == json.dumps({"ok": True}) and not plain.masked


# ── an edit of what was shown masked ─────────────────────────────────────────


def test_an_edit_on_the_card_keeps_the_credentials_the_card_did_not_show(hub):
    task_id, shown = hub.waiting["id"], hub.waiting["payload"]
    before = hub.queue.get(task_id).payload
    moved = {**shown, "region": shown["password"]}
    refused = hub.client.post(f"/autonomy/tasks/{task_id}/decision", headers=OWNER,
                              json={"action": "edit", "payload": moved})
    assert refused.status_code == 409 and "where there was no credential" in refused.json()["error"]
    assert hub.queue.get(task_id).payload == before and hub.queue.get(task_id).status == "blocked"

    edited = {**shown, "command": shown["command"] + " --retry 3", "tries": 3}
    answer = hub.post(f"/autonomy/tasks/{task_id}/decision", {"action": "edit", "payload": edited})
    assert not readable(json.dumps(answer))
    assert hub.queue.get(task_id).payload == {
        **before, "command": before["command"] + " --retry 3", "tries": 3}
    assert KEY in before["command"] and before["password"] == PLAIN
    assert leaks(hub.data) == []


def test_an_edit_of_a_job_keeps_the_credential_in_its_prompt(hub):
    shown = hub.get(f"/api/jobs/{hub.job_id}")["job"]["action"]
    assert "[REDACTED:" in shown["prompt"] and not readable(shown["prompt"])
    answer = hub.client.patch(f"/api/jobs/{hub.job_id}", headers=OWNER,
                              json={"action": {**shown, "prompt": shown["prompt"] + " twice"}})
    assert answer.status_code == 200, answer.text
    assert hub.orch.jobs.store.get(hub.job_id).action["prompt"] == f"check the service with {KEY} twice"
    refused = hub.client.patch(f"/api/jobs/{hub.job_id}", headers=OWNER, json={"name": "[REDACTED:anthropic_key]"})
    assert refused.status_code == 422 and "where there was no credential" in refused.json()["error"]


def test_an_edit_of_a_workflow_keeps_the_credential_in_its_step(hub):
    from agents.core.routers import workflows

    [shown] = [row for row in hub.get("/api/workflows")["workflows"] if row["id"] == "h495"]
    assert "[REDACTED:" in shown["steps"][0]["prompt_template"]
    answer = hub.client.put("/api/workflows/h495", headers=OWNER, json={**shown, "name": "ship"})
    assert answer.status_code == 200 and not readable(answer.text), answer.text
    saved = workflows._wf_store().get("h495")
    assert saved["name"] == "ship" and saved["steps"][0]["prompt_template"] == f"use {KEY} on {{input}}"
    refused = hub.client.put("/api/workflows/h495", headers=OWNER, json={**shown, "name": "[REDACTED:x]"})
    assert refused.status_code == 422 and "where there was no credential" in refused.json()["detail"]


def test_an_edit_of_a_board_card_keeps_the_credential_in_its_text(hub):
    path = f"/api/kanban/tasks/{hub.board_card}"
    shown = hub.get(path)["task"]
    answer = hub.client.patch(path, headers=OWNER, json={"title": "the shop", "body": shown["body"] + "REGION=north\n"})
    assert answer.status_code == 200 and not readable(answer.text), answer.text
    boards = list((hub.data / "kanban").rglob("kanban.db"))
    held = []
    for board in boards:
        conn = sqlite3.connect(board, factory=store_seal.SealedConnection)
        held += conn.execute("SELECT title,body FROM tasks").fetchall()
        conn.close()
    assert ("the shop", DOTENV + "REGION=north\n") in held
    refused = hub.client.patch(path, headers=OWNER, json={"title": shown["title"]})
    assert refused.status_code == 400 and "where there was no credential" in refused.text


def test_an_edit_of_what_the_owner_set_up_keeps_the_credentials_it_did_not_show(hub):
    """A webhook, a graph entity, a committee, a gateway and a board, each changed as its list shows it."""
    from agents.core.hub_gateways import registry
    from agents.core.routers.webhooks import _get_webhook_store

    def send(verb: str, path: str, body: dict, status: int = 200) -> str:
        answer = hub.client.request(verb, path, headers=OWNER, json=body)
        assert answer.status_code == status, (path, answer.text)
        assert not readable(answer.text), path
        return answer.text

    hook = hub.replies["/api/webhooks"].json()["id"]
    [row] = [row for row in hub.get("/api/webhooks")["webhooks"] if row["id"] == hook]
    send("PATCH", f"/api/webhooks/{hook}", {"prompt": row["prompt"] + "\nthanks", "description": row["description"]})
    kept = _get_webhook_store().get(hook)
    assert (kept["prompt"], kept["description"]) == (BOTH + "\nthanks", QUOTED)
    assert "where there was no credential" in send("PATCH", f"/api/webhooks/{hook}", {"description": "[REDACTED:x]"}, 422)

    [entity] = [row for row in hub.get("/api/kg/entities")["entities"] if "n" in row["properties"]]
    assert not readable(json.dumps(entity)) and entity["properties"]["n"] == 1
    send("POST", "/api/kg/entities", {"name": entity["name"], "type": "tool", "properties": {**entity["properties"], "n": 2}})
    graph = hub.orch.memory.graph
    assert graph.get_entity(QUOTED)["properties"] == {"password": PLAIN, "note": BOTH, "n": 2}
    assert graph.get_entity(entity["name"]) is None                     # no second one under the masked name
    assert hub.client.delete(f"/api/kg/entities/{entity['name']}", headers=OWNER).status_code == 200
    assert graph.get_entity(QUOTED) is None

    [preset] = [row for row in hub.get("/api/llm/moa/presets")["presets"] if row["name"] == "walk"]
    send("PUT", "/api/llm/moa/presets/walk", {"proposers": ["local:a", "local:d"], "aggregator": "local:c",
                                              "description": preset["description"] + " (nights)"})
    from agents.core.llm.moa import list_presets

    assert [row.description for row in list_presets() if row.name == "walk"] == [QUOTED + " (nights)"]
    gate = hub.replies["/api/gateways"].json()["gateway"]
    send("PUT", f"/api/gateways/{gate['id']}", {"label": gate["label"], "expected_revision": gate["revision"]})
    assert registry().get(gate["id"])["label"] == ASSIGNED

    [board] = [row for row in hub.get("/api/kanban/boards")["boards"] if row["slug"] == "walk"]
    send("PATCH", "/api/kanban/boards/walk", {"name": board["name"], "description": board["description"] + " x"})
    text = next((hub.data / "kanban").rglob("walk/board.json")).read_text(encoding="utf-8")
    assert not readable(text) and json.loads(store_seal.open_text(text))["description"] == BOTH + " x"
    [watch] = hub.get("/api/market/watchlist/saved")["watches"]
    send("POST", "/api/market/watchlist/saved", {"symbol": "ABC", "low": 2, "note": watch["note"]})
    from agents.core.market.watchlist_store import WatchlistStore

    assert {key: WatchlistStore().get("ABC")[key] for key in ("low", "note")} == {"low": 2.0, "note": BOTH}
    send("PUT", "/api/sync/device", {"label": hub.get("/api/sync")["device_label"]})
    assert hub.orch.e2e_sync.status()["device_label"] == QUOTED
    [device] = [row for row in hub.get("/api/media/devices")["devices"] if row["id"] == "tv"]
    send("POST", "/api/media/devices", {"id": "tv", "name": device["name"], "kind": "tv", "room": "hall"})
    send("POST", "/api/media/devices", {"id": "new", "name": device["name"], "kind": "tv"}, 422)
    [row] = hub.get("/api/memory/spaces")["spaces"]
    send("POST", "/api/memory/spaces", {"name": row["space"], "sources": row["sources"]})
    from agents.core.routers.data_spaces import _data_spaces_store

    assert _data_spaces_store().list_spaces() == [{"space": ASSIGNED, "sources": [KEY]}]
    space = hub.get("/api/memory/spaces")["spaces"][0]["space"]
    assert "[REDACTED:" in space and hub.client.delete(f"/api/memory/spaces/{space}", headers=OWNER).status_code == 200
    assert leaks(hub.data) == []


def test_a_room_with_a_credential_in_it_can_still_be_handed_to_another_hub(hub, tmp_path, monkeypatch):
    """The log page is what the other hub checks against its digests, so the owner gets it word for word."""
    from agents.core.rooms import RoomStore

    room = next(row["id"] for row in hub.get("/api/rooms")["rooms"] if "[REDACTED:" in row["name"])
    path, other = f"/api/rooms/{room}/log-page", RoomStore(tmp_path / "rooms.json", host_id="other")
    assert other.replicate(room, hub.get(path))["applied"] == 2
    assert other.history(room)[0]["text"] == f"hello {KEY}" and leaks(tmp_path) == []
    from agents import web
    from agents.core.routers import _deps

    for guard in (web._user_guard, _deps.user_guard):
        monkeypatch.delitem(web.app.dependency_overrides, guard, raising=False)        # the real door
    monkeypatch.setattr(web, "ADMIN_TOKEN", "h495-owner")
    monkeypatch.setattr(web, "USER_TOKEN", "h495-user")
    guest = hub.client.get(path, headers={"X-User-Token": "h495-user"})
    assert guest.status_code == 200 and not readable(guest.text) and "[REDACTED:" in guest.text


def test_a_message_with_a_credential_can_still_be_sent_again(hub):
    """``/retry`` runs only what the owner sent. The conversation holds the masked text."""
    from agents.core import own_messages

    typed = f"my key is {KEY}, and\n{DOTENV}"
    [kept] = [turn["content"] for turn in hub.client.portal.call(hub.orch.memory.get_history, "walk")
              if turn["role"] == "user" and turn["content"].startswith("my key is")]
    assert not readable(kept)
    for text in (typed, kept):
        assert own_messages.holds(hub.orch.checkpoints, "walk", text)
    assert not own_messages.holds(hub.orch.checkpoints, "walk", "something else")


# ── a restart, another key, and rows from before ─────────────────────────────


@pytest.fixture
def data(tmp_path, monkeypatch):
    monkeypatch.setenv("JARVIS_HOME", str(tmp_path))
    monkeypatch.setenv("JARVIS_SECRET_KEY", "")
    return tmp_path


def _queue(data: Path):
    from agents.core.autonomy import TaskQueue

    return TaskQueue(db_path=str(data / "autonomy.db")).initialize()


async def test_a_task_survives_a_restart_and_does_not_run_without_the_key(data, monkeypatch):
    from agents.core.autonomy import AutonomyWorker

    payload = {"command": f"deploy {KEY}", "risk_tier": 3, "nested": [{"password": PLAIN, "n": 1.5, "ok": None}]}
    queue = _queue(data)
    task_id = queue.enqueue("steve", "demo.run", f"run {KEY}", payload)
    first = queue.execution_fingerprint(queue.get(task_id))
    queue.close()
    assert leaks(data) == []

    queue = _queue(data)
    task = queue.get(task_id)
    assert (task.title, task.payload) == (f"run {KEY}", payload)
    assert queue.execution_fingerprint(task) == first
    queue.close()

    monkeypatch.setenv("JARVIS_SECRET_KEY", "another passphrase")
    ran = []

    async def execute(task):
        ran.append(task.payload)
        return {"ok": True}

    queue = _queue(data)
    try:
        monkeypatch.setattr(store_seal, "_ciphers", {})
        monkeypatch.setattr(store_seal, "_marks", {})
        assert queue.get(task_id).unopened() and not readable(json.dumps(queue.get(task_id).to_view()))
        worker = AutonomyWorker(queue, executor=execute)
        queue.transition(task_id, "blocked")
        await worker.apply_decision(task_id, "accept", decided_by="owner")
        for _ in range(4):
            await worker.tick()
        task = queue.get(task_id)
        assert ran == [] and task.status == "failed"
        assert "a key this hub no longer has" in json.dumps(task.result)
    finally:
        queue.close()


def test_a_task_that_cannot_be_encrypted_is_refused_and_not_stored(data, monkeypatch):
    from agents.core.autonomy.queue import TaskQueueError

    queue = _queue(data)
    try:
        def no_key():
            raise OSError("read-only")

        monkeypatch.setattr(store_seal, "_own_mark", no_key)
        with pytest.raises(TaskQueueError, match="could not encrypt it, so it was not stored"):
            queue.enqueue("steve", "demo.run", "run", {"command": f"deploy {KEY}"})
        assert queue.list() == [] and leaks(data) == []
        assert queue.enqueue("steve", "demo.run", "run", {"command": "deploy"})     # nothing to encrypt
    finally:
        queue.close()


def test_rows_from_before_are_encrypted_at_the_next_start_and_read_the_same(data):
    queue = _queue(data)
    task_id = queue.enqueue("steve", "demo.run", "run", {"command": "deploy"})
    queue.close()
    payload = json.dumps({"command": f"deploy {KEY}"})
    with sqlite3.connect(data / "autonomy.db") as raw:              # as the version before wrote it
        raw.execute("UPDATE tasks SET title=?,payload=?,result=? WHERE id=?",
                    (f"run {KEY}", payload, json.dumps({"output": DOTENV}), task_id))
        raw.execute("DELETE FROM sealed_so_far")
    raw.close()
    assert leaks(data)

    queue = _queue(data)
    task = queue.get(task_id)
    assert (task.title, json.dumps(task.payload), task.result) == (f"run {KEY}", payload, {"output": DOTENV})
    queue.close()
    assert leaks(data) == []


def test_encrypting_earlier_rows_does_not_start_a_page_monitor_over(data):
    from agents.core.autonomy.jobs import JobStore

    store = JobStore(data / "jobs.db")
    job = store.create(name="watch", schedule_text="every day at 9", action={"type": "ask", "prompt": "look", "deliver": False})
    store.close()
    with sqlite3.connect(data / "jobs.db") as raw:                  # as the version before wrote it
        raw.execute("UPDATE jobs SET action=json_set(action,'$.prompt',?)", (f"look with {KEY}",))
        raw.execute("DELETE FROM sealed_so_far")
        before = raw.execute("SELECT * FROM job_monitor_generations").fetchall()
    raw.close()
    assert leaks(data)
    store = JobStore(data / "jobs.db")
    assert store.get(job.id).action["prompt"] == f"look with {KEY}"
    assert [tuple(row) for row in store._conn.execute("SELECT * FROM job_monitor_generations")] == before
    store._conn.execute("UPDATE jobs SET name='other'")             # an edit still does
    assert store._conn.execute("SELECT generation FROM job_monitor_generations").fetchone()[0] == before[0][1] + 1
    store._conn.commit()
    store.close()
    assert leaks(data) == []


def test_a_conversation_from_before_is_masked_where_it_is_read(data, monkeypatch):
    from agents.core.memory import persistence

    monkeypatch.setattr(persistence, "MEMORY_DIR", data)
    (data / "old.json").write_text(json.dumps({"session_id": "old", "revision": 3, "turns": [
        {"role": "user", "content": f"it is {BOTH}", "timestamp": 1.0}]}), encoding="utf-8")
    loaded = persistence.load_memory_snapshot("old")
    assert not readable(json.dumps(loaded)) and loaded["revision"] == 3
    assert loaded["turns"][0]["content"].startswith("it is export SERVICE_PASSWORD=") and loaded["turns"][0]["timestamp"] == 1.0


# ── the database still compares ──────────────────────────────────────────────


def test_a_rule_that_forbids_a_path_holds_when_the_path_has_a_credential_in_it(data, monkeypatch):
    from agents.core.permission_ledger import PermissionLedger

    folder = f"/srv/api_key={PLAIN}/files"
    ledger = PermissionLedger(data / "permissions.db", enabled=True)
    ledger.deny("file_root", folder)
    ledger.deny("file_root", f"/srv/token={KEY}/x")
    assert leaks(data) == []
    with sqlite3.connect(data / "permissions.db") as raw:           # and one the version before wrote
        [(sealed,)] = raw.execute("SELECT key FROM grants WHERE key LIKE '/srv/token=%'").fetchall()
        raw.execute("UPDATE grants SET key=? WHERE key=?", (store_seal.open_text(sealed), sealed))
        raw.execute("DELETE FROM sealed_so_far")
    raw.close()

    def held(rules) -> list[str]:
        return [rules.check_required("file_root", path) for path in (folder, f"/srv/token={KEY}/x", "/srv/other")]

    assert held(ledger) == ["deny", "deny", "ask"] and ledger.denied_path(Path(folder) / "a.txt")
    restarted = PermissionLedger(data / "permissions.db", enabled=True)
    assert held(restarted) == ["deny", "deny", "ask"] and leaks(data) == []
    # Without the key the rule still forbids what it can be about, and nothing else.
    monkeypatch.setenv("JARVIS_SECRET_KEY", "another passphrase")
    monkeypatch.setattr(store_seal, "_ciphers", {})
    monkeypatch.setattr(store_seal, "_marks", {})
    lost = PermissionLedger(data / "permissions.db", enabled=True)
    assert held(lost) == ["deny", "deny", "ask"]


def test_the_check_before_mediation_reads_a_signed_card_with_a_credential_as_it_was_signed(tmp_path, monkeypatch):
    """``nerva doctor`` rehearses the queue's start on a copy, also for another profile's folder."""
    from tests.test_mediation_preflight import ON, Install

    install = Install(tmp_path, monkeypatch)
    queue = install.queue("enforce")
    install.signed_card(queue, monkeypatch, text=QUOTED)
    queue.close()
    assert leaks(install.data) == []
    before = install.files()
    monkeypatch.setenv("JARVIS_HOME", str(tmp_path / "elsewhere"))
    monkeypatch.setattr(store_seal, "_ciphers", {})
    monkeypatch.setattr(store_seal, "_marks", {})
    row = install.row(**ON)
    assert (row.status, row.data["problems"]) == ("ok", []), row
    assert install.files() == before and not (tmp_path / "elsewhere").exists()


def test_a_job_can_be_deleted_while_a_change_with_a_credential_waits(data):
    from agents.core.autonomy.jobs import JobStore

    store = JobStore(data / "jobs.db")
    try:
        action = {"type": "ask", "prompt": "check", "deliver": False}
        first, second = (store.create(name=name, schedule_text="every day at 9", action=action) for name in ("a", "b"))
        asked = {"prompt": f'check with curl -H "x-api-key: {PLAIN}" https://api.example.test'}
        proposal = store.proposals.propose_change("edit", first.id, asked, agent="jarvis")
        again = store.proposals.propose_change("edit", first.id, asked, agent="jarvis")
        assert again["id"] == proposal["id"]                        # the same one, not a second
        assert leaks(data) == []
        assert store.delete(second.id) is True and store.proposals.get(proposal["id"]) is not None
        assert store.delete(first.id) is True and store.proposals.get(proposal["id"]) is None
    finally:
        store.close()


def test_a_database_finds_the_same_text_again(data):
    with sqlite3.connect(data / "x.db", factory=store_seal.SealedConnection) as conn:
        conn.execute("CREATE TABLE t (k TEXT UNIQUE, v TEXT)")
        for n in ("1", "2"):
            conn.execute("INSERT INTO t VALUES (?,?) ON CONFLICT(k) DO UPDATE SET v=excluded.v", (QUOTED, n))
        assert conn.execute("SELECT k,v FROM t WHERE k=?", (QUOTED,)).fetchall() == [(QUOTED, "2")]
        assert conn.execute("SELECT v FROM t WHERE k IN (?,?)", ("other text", QUOTED)).fetchall() == [("2",)]
        assert conn.execute("UPDATE t SET v='3' WHERE k IS ?", (QUOTED,)).rowcount == 1
        assert conn.execute("DELETE FROM t WHERE k=:k", {"k": QUOTED}).rowcount == 1
    conn.close()


def test_nothing_is_written_while_the_hubs_own_credentials_cannot_be_read(data, monkeypatch):
    """Every text would count as one, and a status that is sealed is a row that no query finds again."""
    from agents.core.channels import outbound_safety

    def fails(_text):
        raise OSError("the store of keys cannot be read")

    with sqlite3.connect(data / "x.db", factory=store_seal.SealedConnection) as conn:
        conn.execute("CREATE TABLE tasks (id INTEGER PRIMARY KEY, status TEXT)")
        conn.execute("INSERT INTO tasks (status) VALUES (?)", ("approved",))
        with monkeypatch.context() as patch:
            patch.setattr(outbound_safety, "_known_redactor", fails)
            for write in ("INSERT INTO tasks (status) VALUES (?)", "UPDATE tasks SET status = ?",
                          "DELETE FROM tasks WHERE status = ?"):
                with pytest.raises(store_seal.SealUnavailable, match="could not be read"):
                    conn.execute(write, ("finished",))
            assert conn.execute("SELECT id FROM tasks WHERE status = ?", ("approved",)).fetchall() == [(1,)]
        assert conn.execute("SELECT id FROM tasks WHERE status = 'approved'").fetchall() == [(1,)]
        conn.execute("UPDATE tasks SET status = ?", ("finished",))
        assert conn.execute("SELECT id FROM tasks WHERE status = 'finished'").fetchall() == [(1,)]


@pytest.mark.parametrize("value", [{"password": 44712233, "n": 1}, {"secret": {"a": [1, "x"]}, "n": 1}, {"a": {"api_key": ["x", 2]}}])
def test_a_named_value_that_is_no_text_is_sealed_and_masked_whole(data, value):
    for text in (json.dumps(value), json.dumps({"inner": json.dumps(value), "n": 2}), json.dumps(value, indent=2)):
        sealed, kept = store_seal.seal_text(text), scrub_stored_text(text)
        assert store_seal.open_text(sealed) == text and "[sealed-json:" in sealed and "44712233" not in sealed + kept
        assert json.loads(sealed).keys() == json.loads(kept).keys() == json.loads(text).keys()
    deep = "[" * 400 + json.dumps({"password": PLAIN}) + "]" * 400       # not walked: encrypted as one value
    assert not readable(store_seal.seal_text(deep)) and store_seal.open_text(store_seal.seal_text(deep)) == deep
    assert not readable(scrub_stored_text(deep)) and json.loads(store_seal.seal_text(deep))


def test_a_workflow_file_saved_under_an_id_with_a_credential_gets_another_name(data):
    from agents.core.workflows.storage import WorkflowStore

    steps = [{"id": "a", "agent_id": "jarvis", "prompt_template": "go"}]
    store, ident = WorkflowStore(data / "workflows"), f"say_{KEY}_ok"
    old = data / "workflows" / f"{ident}.json"
    old.write_text(json.dumps({"id": ident, "name": "old", "steps": steps}), encoding="utf-8")
    assert store.get(ident)["name"] == "old" and not old.exists()
    store.save({"id": ident, "name": "new", "steps": steps})
    assert leaks(data) == [] and store.get(ident)["name"] == "new" and store.delete(ident) and store.get(ident) is None


def test_what_is_handed_out_from_a_store_is_masked(data):
    """A board that is exported, and the feedback packet for a partner."""
    from scripts.export_partner_feedback import _masked

    board = data / "kanban.db"
    with sqlite3.connect(board, factory=store_seal.SealedConnection) as conn:
        conn.execute("CREATE TABLE tasks (id TEXT PRIMARY KEY, title TEXT, body TEXT, n INTEGER)")
        conn.execute("INSERT INTO tasks VALUES ('a',?,?,1)", (f"card {KEY}", json.dumps({"password": PLAIN, "n": 1})))
        conn.execute("INSERT INTO tasks VALUES ('b','plain','text',2)")
    conn.close()
    copy = sqlite3.connect(board)
    assert store_seal.mask_database(copy) == 1
    rows = copy.execute("SELECT title,body FROM tasks ORDER BY id").fetchall()
    copy.close()
    assert rows == [("card [REDACTED:sealed]", '{"password": "[REDACTED:secret_field]", "n": 1}'), ("plain", "text")]
    assert not readable(_masked(f"it printed {DOTENV}"))


def test_a_board_archive_holds_no_credential_and_its_files_still_arrive(data, monkeypatch):
    """What the board keeps encrypted is masked in the archive, not opened; a file that has a
    credential in its name comes under another one, and its card still finds it."""
    import tarfile

    from agents.core.kanban.upstream import kanban_db as kb
    from tests.test_h685_board_move import _export, _import, _rows, _scope

    monkeypatch.setenv("JARVIS_FILE_ROOTS", str(data))
    old, new = data / "old", data / "new"
    old.mkdir()
    new.mkdir()
    with _scope(old), kb.connect_closing() as conn:
        card = kb.create_task(conn, title=f"card {KEY}", body=DOTENV, assignee="jarvis", triage=True)
        kb.add_comment(conn, card, "owner", QUOTED)
        kb.store_attachment_bytes(conn, card, f"{KEY}.txt", b"first")
        kb.store_attachment_bytes(conn, card, "plain.txt", b"second")
        kb.write_board_metadata(kb.DEFAULT_BOARD, name="Autumn", description=f"with {KEY}")
        with kb.write_txn(conn):
            conn.execute("UPDATE tasks SET last_failure_error = ? WHERE id = ?", (f"pid 7 said {KEY}", card))
    archive = _export(old)
    with tarfile.open(archive) as tar:
        tar.extractall(data / "opened", filter="data")
    assert leaks(data / "opened") == []
    assert b"[sealed" not in (data / "opened" / "kanban.db").read_bytes()

    got = _import(archive, new)
    assert got["counts"]["attachments"] == 2 and got["warnings"] == []
    [row] = _rows(new, "SELECT title, body FROM tasks", got["board"])
    assert row["title"].startswith("card [REDACTED:") and not readable(json.dumps(row))
    with _scope(new, got["board"]), kb.connect_closing(board=got["board"]) as conn:
        assert [Path(file.stored_path).read_bytes() for file in kb.list_attachments(conn, card)] == [b"first", b"second"]


async def test_a_signed_row_from_before_is_masked_where_it_is_shown(data, monkeypatch):
    import sys
    from types import SimpleNamespace

    from agents.core.routers.security import audit_intent
    from agents.core.security import anchor

    log = anchor.IntentLog(path=data / "intent_log.json", secret_key="k")
    with monkeypatch.context() as earlier:
        earlier.setattr(anchor, "scrub_record", lambda value: value)
        log.record("tool_rpc", "toolrpc.execute", why=f"failed with {KEY}", metadata={"argv": ["x", DOTENV]})
    monkeypatch.setitem(sys.modules, "agents.web", SimpleNamespace(orch=SimpleNamespace(intent_log=log)))
    shown = (await audit_intent(limit=10)).body.decode()
    assert leaks(data) and not readable(shown) and "[REDACTED:" in shown
    assert json.loads(shown)["verify"]["ok"] is True


# ── text that arrives in pieces ──────────────────────────────────────────────


def test_a_stream_kept_on_disk_masks_a_credential_that_came_in_two_chunks(tmp_path):
    from agents.core.tool_result_store import ToolResultStore

    store = ToolResultStore(tmp_path)
    for text in (f"start\n{DOTENV}end\n", "x" * 40_000 + f"\n{DOTENV}" + "y" * 40_000 + "\nend\n"):
        cut = text.index(BODY) + 4
        stream = store.open_stream(tool="execute_code")
        for piece in (text[:cut], text[cut:]):
            stream.write(piece.encode())
        kept = stream.close()
        body = Path(kept.path).read_text(encoding="utf-8")
        assert not readable(body) and body.startswith(text[:5]) and body.endswith("end\n")
        assert kept.masked and kept.stored_bytes == len(body.encode())
    stream = store.open_stream(tool="execute_code")
    raw = "plain é\n".encode() + b"\xff\xfe\x00 not text\n"
    stream.write(raw)
    assert Path(stream.close().path).read_bytes() == raw            # and nothing else is touched


async def test_a_saved_message_is_compared_without_a_check_of_the_whole_conversation(tmp_path, monkeypatch):
    """Twice in each streamed turn, with the database locked: a second for a long chat."""
    from agents.core.memory import interrupted, persistence

    monkeypatch.setattr(persistence, "MEMORY_DIR", tmp_path)
    monkeypatch.setattr(persistence, "scrub_record", lambda _value: pytest.fail("the conversation was checked"))
    row = {"role": "user", "content": "my key is [REDACTED:x]", "timestamp": 1.0}
    (tmp_path / "chat.json").write_text(json.dumps({"session_id": "chat", "instance_id": "i", "turns": [row]}))
    draft = interrupted.Capture(None, "chat", "i")
    assert draft._durable(row) and not draft._durable({**row, "content": "other"})


async def test_a_reply_cut_off_keeps_no_part_of_a_credential(tmp_path, monkeypatch):
    from agents.core.checkpoint import CheckpointManager
    from agents.core.memory import conversation, interrupted, persistence
    from agents.core.memory.manager import MemoryManager

    monkeypatch.setattr(persistence, "MEMORY_DIR", tmp_path)
    monkeypatch.setattr(conversation, "MEMORY_DIR", tmp_path)
    checkpoints = CheckpointManager(str(tmp_path / "checkpoints.db"))
    checkpoints.initialize()
    try:
        memory = MemoryManager(graph_backend="memory")
        memory.set_checkpoint_manager(checkpoints)
        checkpoints.create_session_record("cut")
        await memory.new_session("cut")
        await memory.add_turn("cut", "user", "earlier", channel="web")
        instance = memory.conversation.instances.get("cut")
        with interrupted.Capture(checkpoints, "cut", instance) as draft:
            await memory.add_turn("cut", "user", "what is it", channel="web")
            for piece in ("Your se", "rvice uses ", KEY[:12], KEY[12:30], KEY[30:], " and the pass", "word is ",
                          PLAIN[:9], PLAIN[9:], " there. The next one is sk-ant-Zq", "9Wal"):
                await draft.push(piece)
        assert await memory.conversation.settled("cut")         # H426: its end is written behind the message
        text = "".join(row[0] for row in checkpoints._conn.execute(
            "SELECT body FROM session_reply_fragments ORDER BY part"))
    finally:
        checkpoints.close()
    assert text.startswith("Your service uses [REDACTED:anthropic_key] and the password is [REDACTED:")
    assert text.rstrip().endswith("The next one is") and "sk-ant" not in text and PLAIN[:9] not in text


# ── what counts as a credential, and what does not ───────────────────────────


#: How a credential is written in ordinary text. {V} is the credential, in quotes or not.
_FORMS = (
    "SERVICE_PASSWORD={V}", "export GH_TOKEN={V} && ./go", "$env:SERVICE_PASSWORD = {V}", "SERVICE_PASSWORD: {V}",
    "DB_PASSWORD_PROD={V}", "DBPASS={V}", "set -x GH_TOKEN {V}", "setx GH_TOKEN {V}", 'os.environ["GH_TOKEN"] = {V}',
    "db_password: {V}", "password => {V}", "password := {V}", "the password is {V}", "machine host login bob password {V}",
    "My API key is {V}", "api key: {V}", "parola: {V}", "pass: {V}",
    "tool --api-key {V} run", "tool --password={V}", "curl -u bob:{V} https://api.example.test", "curl -u {bob}:{V} x",
    "curl -ubob:{V} https://api.example.test", "mysql -p{V} shop", "sshpass -p {V} ssh host", "redis-cli -a {V} ping",
    "docker login -u bob -p {V} host", "openssl rsa -passin pass:{V}",
    "**Password:** {V}", "**Password**: {V}", "`password`: {V}", "- **SERVICE_PASSWORD** = {V}", "the password is **{V}**",
)
_WHOLE = (
    f'curl -u "bob:{PLAIN}" https://x', f"curl -H 'x-api-key: {PLAIN}' https://x", f'curl -H "x-api-key: {PLAIN}" https://x',
    f"https://bob:{PLAIN}@host.example/x", f"<password>{PLAIN}</password>", f"Authorization: Bearer {PLAIN}",
    json.dumps({"password": PLAIN}), json.dumps({"inner": json.dumps({"access_token": PLAIN})}), f"'password' => '{PLAIN}'",
    json.dumps({"env": [{"name": "SERVICE_PASSWORD", "value": PLAIN}]}), json.dumps(["tool", "--api-key", PLAIN]),
    json.dumps(["curl", "-u", f"bob:{PLAIN}", "https://x"]), json.dumps(["sshpass", "-p", PLAIN, "ssh", "host"]),
    json.dumps([["Authorization", PLAIN]]),
    f"-----BEGIN PGP PRIVATE KEY BLOCK-----\n{PLAIN}\n-----END PGP PRIVATE KEY BLOCK-----",
    f"{KEY[:20]}\u200b{KEY[20:]}", f"{KEY[:20]}\x1b[31m{KEY[20:]}", base64.b64encode(f"key {KEY}".encode()).decode(),
    f"SERVICE_PASSWORD={PLAIN[:4]}'{PLAIN[4:]}", f"SERVICE_PASSWORD={PLAIN[:4]}({PLAIN[4:]}", f"PASSWORD=Abcdefg'{PLAIN}",
)


def _written(text: str) -> dict[str, str]:
    """*text* as it is, and the ways it stands in a store: in a JSON text, in one inside another,
    with every special character escaped, and quoted in the middle of a sentence."""
    once = json.dumps({"n": 1, "command": f"first\n{text}\nlast"}, ensure_ascii=False)
    return {"plain": text, "json": once, "ascii": json.dumps({"n": 1, "command": [text, "é"]}),
            "string": json.dumps(text), "twice": json.dumps({"n": 1, "payload": once}, indent=1),
            "quoted": f"it answered {once} and stopped", "twice quoted": f"it said {json.dumps(once)}"}


@pytest.mark.parametrize("text", [
    f"Your password is `{PLAIN}`.", f"password: `{PLAIN}`", f"**API key:** `{PLAIN}`", f"SERVICE_PASSWORD=`{PLAIN}`",
    f"- `SERVICE_PASSWORD`: `{PLAIN}`"])
def test_a_credential_is_found_the_way_a_model_writes_it(text, data):
    _check(text)


@pytest.mark.parametrize("quote", ["", '"', "'"], ids=["bare", "double", "single"])
@pytest.mark.parametrize("form", _FORMS)
def test_a_credential_is_found_by_its_place_in_every_quote_and_inside_json(form, quote, data):
    _check(form.replace("{V}", f"{quote}{PLAIN}{quote}").replace("{bob}", f"{quote}bob{quote}"))


@pytest.mark.parametrize("text", _WHOLE, ids=lambda text: text[:24])
def test_a_credential_is_found_by_its_shape_or_its_name_and_inside_json(text, data):
    _check(text)


def _check(text: str) -> None:
    for how, written in _written(text).items():
        kept, sealed = scrub_stored_text(written), store_seal.seal_text(written)
        for result in (kept, sealed):
            assert not readable(result) and KEY[20:] not in result and PLAIN[4:] not in result, (how, result)
        assert "[REDACTED:" in kept and scrub_stored_text(kept) == kept, (how, kept)
        assert store_seal.open_text(sealed) == written, how
        assert store_seal.seal_text(written) == sealed, how                 # the same each time
        if "quoted" not in how and how != "plain" or written[0] in "{[":
            assert type(json.loads(kept)) is type(json.loads(sealed)) is type(json.loads(written)), how
            shown = json.dumps(log_redaction.scrub_record(json.loads(written)))
            assert not readable(shown) and PLAIN[4:] not in shown, (how, shown)
        if how == "json":
            assert "first" in kept and "last" in kept and '"n": 1' in kept, kept      # and nothing else is gone


_NO_CREDENTIAL = (
    "token = get_token()", 'os.environ["API_KEY"]', "API_KEY=$KEY", "API_KEY=<your key>", "max_tokens=512",
    "tokens: 12345678", "git push -u origin:main", "rsync -u host:/srv/a1 .", "docker run --user 1000:1000 img", "docker run -u app:app img", "run it with -u 1000:1000",
    "COMPASS=north12", "BYPASS=route66x", "TOKEN: ERC20 standard", "PASS: test_h495_store", "PWD=/home/a1/work",
    '["docker", "run", "--user", "1000:1000", "img"]', 'PASSWORD="$DB_PASSWORD"', "password: required", "password reset at 10:30", "SORT_KEY=name", "api_key: str = None", "PRIMARY KEY(id, digest)",
    "the token is **one-use**, expires", "**Password:** **required**", "`token`: `string`", "PASSWORD=`cat /run/secret`",
    '["CF-Access-Client-Secret", "X-Edge"]', '["api_key", "model"]', '{"required": ["token", "channel_name"]}',
    "https://example.com:8080/a@b", "3d8dc3d7ccef58090212ad85f1713657f1fb99aa", "5f2b6c1e-9a47-4d3e-8b21-7c6f0e4d9a12",
    "/home/a/projects/nerva/agents/core/security/store_seal.py", '{"secret_names": ["openai"], "token_count": 12}')


@pytest.mark.parametrize("text", _NO_CREDENTIAL)
def test_what_is_no_credential_stays_as_it_is(text):
    assert scrub_stored_text(text) == text == store_seal.seal_text(text)


def test_a_credential_is_found_among_a_hundred_other_texts_that_are_read_with_it(data):
    others = [*_NO_CREDENTIAL, *(json.dumps({"path": f"/srv/{n}", "said": [n, "words of it"]}) for n in range(100))]
    assert holds_credential(others) is False
    for text in [form.replace("{V}", PLAIN).replace("{bob}", "bob") for form in _FORMS] + list(_WHOLE):
        for how, written in _written(text).items():
            assert holds_credential([*others[:60], written, *others[60:]]) is True, (how, written)


def test_a_batch_of_rows_is_read_once_and_only_the_row_with_a_credential_is_sealed(data, monkeypatch):
    """One event writes a row for each of a hundred monitors. A search in each of them took six times as
    long as the rest of the work."""
    reads, read = [], store_scrub._read_plain
    monkeypatch.setattr(store_scrub, "_read_plain",         # the hub of this file has threads that read other texts
                        lambda text: ("/srv/project-" in text and reads.append(1), read(text))[1])
    rows = [[n, f"/srv/project-{n}", json.dumps({"said": f"the words of {n}"})] for n in range(450)]
    with sqlite3.connect(data / "x.db", factory=store_seal.SealedConnection) as conn:
        conn.execute("CREATE TABLE t (n INTEGER, path TEXT, body TEXT)")
        conn.executemany("INSERT INTO t VALUES (?,?,?)", (row for row in rows))          # read as they are asked for
        assert len(reads) <= 3
        rows[300][2] = json.dumps({"command": QUOTED})
        conn.execute("DELETE FROM t")
        conn.executemany("INSERT INTO t VALUES (:n,:path,:body)", [dict(zip(("n", "path", "body"), row, strict=True)) for row in rows])
        assert conn.execute("SELECT n,path,body FROM t ORDER BY n").fetchall() == [tuple(row) for row in rows]
    conn.close()
    with sqlite3.connect(data / "x.db") as conn:                                          # as it is in the file
        assert [n for n, body in conn.execute("SELECT n,body FROM t") if "[sealed" in body] == [300]
    conn.close()
    assert leaks(data) == []


def test_sealing_is_exact_whatever_the_text(data):
    for text in (KEY, DOTENV * 40, f'{{"a": "postgres://u:{PLAIN}@db", "b": [1, "{KEY}"]}}', f"x{KEY}\x00é{KEY}",
                 f"-----BEGIN PRIVATE KEY-----\n{PLAIN}", "[REDACTED:x] " + KEY, f"{KEY[:20]}\u200b{KEY[20:]}"):
        sealed = store_seal.seal_text(text)
        assert not readable(sealed) and store_seal.open_text(sealed) == text
        assert store_seal.open_text(store_seal.seal_text(sealed)) == sealed      # what looks sealed is only text
        if text.startswith("{"):
            assert json.loads(sealed)["b"][0] == 1


@pytest.mark.parametrize("library", [True, False], ids=["cryptography", "without it"])
def test_the_same_text_is_encrypted_the_same_way_and_only_with_the_same_key(tmp_path, monkeypatch, library):
    from agents.core import secrets

    if not library:
        monkeypatch.setattr(secrets, "_HAS_CRYPTOGRAPHY", False)
    first, second = (secrets.SecretStore(tmp_path / name / "s.enc") for name in ("a", "b"))
    for text in ("", "x" * 16, f"é{KEY}"):
        token = first.encrypt_same(text)
        assert token == first.encrypt_same(text) != second.encrypt_same(text) and first.decrypt_value(token) == text
    with pytest.raises(secrets.SecretStoreError):
        second.decrypt_value(token)


def test_a_long_text_is_checked_in_time_that_grows_with_its_length():
    import time

    for text in ('password="' * 12_000, "\\" * 120_000 + "key", "curl -u" * 20_000, "-u a:" * 20_000, "a-" * 60_000 + "key", "token" * 30_000, "password " * 15_000, '\\"' * 60_000 + "secret"):
        started = time.process_time()           # its own time: other work of the machine is not counted
        scrub_stored_text(text)
        assert time.process_time() - started < 5


def test_a_scanner_that_fails_shows_and_stores_no_text(data, monkeypatch):
    from agents.core.channels import outbound_safety

    def boom(*_args):
        raise RuntimeError("scanner down")

    monkeypatch.setattr(outbound_safety, "redact_secrets", boom)
    assert scrub_stored_text(f"x {KEY}") == log_redaction.REDACTION_UNAVAILABLE
    assert log_redaction.scrub_record({"a": [KEY]}) == log_redaction.REDACTION_UNAVAILABLE
    sealed = store_seal.seal_text(f"x {KEY}")                       # a store loses nothing: it encrypts it whole
    assert not readable(sealed) and store_seal.open_text(sealed) == f"x {KEY}"


# ── the list of stores ───────────────────────────────────────────────────────

#: SQLite files the hub opens without sealing what it writes, and why nothing of a person's text
#: is in them, or what keeps it instead. The Workspace product has its own store and its own rules.
_UNSEALED = {
    "artifact_store.py": "kinds, sizes and digests of files", "autonomy/queue.py": "", "autonomy/mediation_preflight.py": "copies into memory to read",
    "backup.py": "copies files as they are",
    "channels/route_targets.py": "ids of chats", "channels/session_reset.py": "ids and times",
    "checkpoint_inventory.py": "reads", "checkpoint_maintenance.py": "ids and digests",
    "checkpoint_operations.py": "paths and digests", "checkpoint_selection.py": "reads",
    "checkpoint_session_diff.py": "reads", "data_export.py": "reads; what it writes is masked",
    "data_purge.py": "deletes", "e2e_sync.py": "encrypted whole", "file_checkpoint_history.py": "paths and digests",
    "idempotency.py": "keys, digests and ids", "ingestion/pipeline.py": "the owner's imported archive",
    "learning/imported_memory.py": "one connection reads a status; the other seals",
    "kanban/transfer.py": "reads, or masks the copy it hands out", "kernel/dogfood.py": "scrubs each row",
    "llm/cloud_ledger.py": "providers, models, counts and amounts",
    "llm/nous_credentials.py": "encrypted", "llm/quota.py": "numbers", "memory/session_index.py": "indexes masked conversations",
    "memory/index_health.py": "reads",
    "memory/sqlite_vectors.py": "the manager masks what is remembered", "memory/store.py": "the manager masks what is remembered",
    "memory/vault_sync.py": "an index of the owner's own notes", "observability/egress_monitor.py": "hosts and counts",
    "paused_clone.py": "edits a copy", "retention.py": "deletes", "routers/admin.py": "reads",
    "security/audit.py": "scrubs each row before it is hashed", "security/browser_session.py": "digests",
    "security/token_store.py": "digests", "settings_db.py": "encrypts its credential settings",
    "skills/marketplace.py": "skill packages, scanned before they are kept",
    "skills/publish_targets.py": "repositories, digests, numbers and the name of a key", "voice/provider_store.py": "names and commands",
    "workspace/db.py": "the Workspace product",
}
#: ``JsonStore`` seals unless a store turns it off. These do, and why.
_UNSEALED_JSON = {
    "RunHistory": "written from the masked turn", "TieredMemory": "written from the masked turn",
    "CoreMemory": "masks each fact", "KeyedStore": "written from the masked turn", "DecayMemory": "scores",
    "EntityStore": "written from the masked turn", "IntentLog": "scrubs each entry before it is signed",
    "TransparencyAnchor": "digests", "KillSwitch": "must always save; its reason is masked",
}


def test_every_store_is_named_here():
    """A new store fails this until it seals (``factory=SealedConnection``, ``sealed = True``) or
    is listed above with its reason."""
    opened, off = set(), set()
    for path in sorted(CORE.rglob("*.py")):
        source, name = path.read_text(encoding="utf-8"), path.relative_to(CORE).as_posix()
        for call in re.finditer(r"sqlite3\.connect\(|connect_fn=sqlite3\.connect", source):
            here = source[call.start():call.start() + 260].split("\n\n")[0]
            if (":memory:" not in here[:40] and "SealedConnection" not in here and "?mode=ro" not in here
                    and source[:call.start()].rsplit("\n", 1)[-1].lstrip()[:1] != "`"):
                opened.add(name)
        for match in re.finditer(r"^class (\w+)\(JsonStore\):\n", source, re.M):
            if re.search(r"^    sealed = False", source[match.end():].split("\nclass ")[0], re.M):
                off.add(match.group(1))
    known = {name for name, why in _UNSEALED.items() if why}
    assert sorted(opened - known - {"kanban/upstream/hermes_state_wal.py", "kanban/upstream/sqlite_runtime.py",
                                    "security/store_seal.py"}) == []
    assert off == set(_UNSEALED_JSON) and JsonStore.sealed is True


#: Modules that write a file below the data folder and neither seal nor mask, by why they need not.
_WRITES_NO_TEXT = {
    "names, ids, paths, digests, numbers or times": """acp/sessions.py autonomy/consent_head_store.py
        autonomy/mediation_head_store.py autonomy/jobs_wake.py boot_refusal.py codeintel/lsp/trust.py cost_tracker.py desktop_session.py extensions/activation_hints.py
        extensions/catalog.py extensions/consent.py extensions/descriptors.py extensions/manifest_catalog.py extensions/submission.py first_action.py hub_update.py
        hub_update_apply.py uninstall_app.py image_generation_runtime.py image_origin.py cloud_image_runtime.py ingestion/embedder.py install_identity.py
        kanban/dispatcher.py lifecycle_ledger.py plugin_permissions.py media_backend_catalog.py llm/gpu_handoff.py llm/live_models.py llm/local_fitness.py llm/model_catalog.py llm/nous_models.py llm/providers/install_service.py llm/tokenizer.py mcp/process_guard.py migration_plan.py
        mcp/token_registry.py observability/benchmark.py observability/evidence_receipt.py persistence/write_behind.py
        observability/local_live_reality.py observability/operator_benchmark.py observability/reality_evidence.py
        profile_endpoint.py resource_pressure.py security/command_content_scanner.py security/credential_scope.py
        security/dep_audit.py skills/approval.py skills/pinned_update.py skills/taps.py skins.py tls_trust.py verify/config.py
        channels/live_trial.py channels/turn_progress.py credential_states.py autonomy/log_scanner.py file_checkpoint_history.py exec_cache.py storage_failure.py""",
    "encrypted whole, or each credential of it": """acquisition/audit.py acquisition/managed_signing.py
        acquisition/package_store.py acquisition/promotion.py acquisition/quarantine.py acquisition/resolver.py
        acquisition/store.py plugins/oauth.py secrets.py vault.py""",
    "pictures, sound, video, programs and packages": """agent_card.py artifact_store.py browser_recording.py creative/export_render.py
        creative/video_generation.py mcp/resources.py reply_attachments.py security/secret_sources/install.py skills/loader.py
        skills/marketplace.py skills/mutation_ledger.py voice/clip_tool.py voice/kokoro_local.py voice/local_providers.py
        voice/pipeline.py voice/wake_setup.py ui_plugins/store.py""",
    "what comes here is masked already": """day_report.py diagnostic_commands.py session_copy.py""",
    "copies, moves or empties files of the hub as they are": """backup.py data_purge.py memory/vault_sync.py paused_clone.py
        profile_bundle_import.py session_archive.py paths.py""",
    "the owner's own notes, in their own vault": "routers/jarvis_os.py",
    "a discarded file back into the owner's project; its receipts are a sealed JsonStore": "git_actions.py",
    "a public page of the hub about itself": "identity_manifest.py",
    "the Oracle session, refreshed by its site": "plugins/oracle_bridge.py",
    "seals through SQLite": "autonomy/preferences.py",
    "the Workspace product": "workspace/config.py",
}
_WRITE = re.compile(r"os\.replace\(|\.replace\([\w.]*path\)|\.write_text\(|\.write_bytes\(|atomic_(?:private_write|write_json)\("
                    r"|\.open\(\s*[\"'][wax]|\bopen\([^()\n]*[\"'][wax]b?\+?[\"']|os\.fdopen\([^\n]*[\"'][wa]|json\.dump\(")


def test_every_file_the_hub_writes_is_named_here():
    """A new module that writes below the data folder fails this until it seals or masks, or is
    listed above with its reason."""
    raw = set()
    for path in CORE.rglob("*.py"):
        source = path.read_text(encoding="utf-8")
        if (re.search(r"\bdata_(?:path|root)\(|\bmemory_dir\(\)", source) and _WRITE.search(source)
                and not re.search(r"seal_text|scrub_stored_text|scrub_record|scrub_credentials|sealed=True|seal_file", source)):
            raw.add(path.relative_to(CORE).as_posix())
    named = {name for names in _WRITES_NO_TEXT.values() for name in names.split()}
    assert sorted(raw - named) == []
    assert [name for name in sorted(named) if not (CORE / name).is_file()] == []
