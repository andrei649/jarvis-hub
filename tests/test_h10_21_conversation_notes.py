"""Tests for H10.21 — Conversation Notes."""
import json
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

repo_root = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(repo_root))

from agents.core.notes import NotesStore, MAX_LEN
from tests.test_h076_runtime_control import hub, on_the_hub, running  # noqa: E402, F401 — fixtures
from tests.test_h260_agent_overrides import http  # noqa: E402, F401 — the owner over HTTP


# ── store ────────────────────────────────────────────────────────────────────

def test_set_get_clear_persistence(tmp_path):
    p = tmp_path / "n.json"
    s = NotesStore(path=p)
    assert s.get("sess1") == ""
    s.set("sess1", "remember: be concise")
    assert NotesStore(path=p).get("sess1") == "remember: be concise"   # persisted
    assert s.clear("sess1") is True
    assert s.get("sess1") == "" and s.clear("sess1") is False


def test_length_capped(tmp_path):
    s = NotesStore(path=tmp_path / "n.json")
    saved = s.set("x", "a" * (MAX_LEN + 500))
    assert len(saved["content"]) == MAX_LEN


def test_context_for_renders_block_or_empty(tmp_path):
    s = NotesStore(path=tmp_path / "n.json")
    assert s.context_for("x") == ""                       # empty → no block
    s.set("x", "key facts")
    block = s.context_for("x")
    assert block.startswith("[Session notes]") and "key facts" in block and block.endswith("\n\n")


# ── endpoints + injection ────────────────────────────────────────────────────

def test_notes_endpoints_and_injection():
    from agents import web
    with TestClient(web.app) as c:
        if getattr(web.orch, "notes", None) is None:
            return
        sid = getattr(web.orch, "session_id", "web")
        web.orch.notes.clear(sid)

        assert c.get("/api/notes").json()["content"] == ""
        put = c.put("/api/notes", json={"content": "always reply in French"})
        assert put.status_code == 200
        assert c.get("/api/notes").json()["content"] == "always reply in French"

        # injection: the note is prepended to the chat message
        captured = {}

        async def fake_handle(message, channel="web", agent_override=None):
            captured["msg"] = message
            return "ok"
        orig = web.orch.handle_input
        web.orch.handle_input = fake_handle
        try:
            r = c.post("/chat", json={"message": "hello"})
            assert r.status_code == 200
            assert "[Session notes]" in captured["msg"] and "always reply in French" in captured["msg"]
            assert captured["msg"].endswith("hello")
        finally:
            web.orch.handle_input = orig

        assert c.delete("/api/notes").json()["cleared"] is True


def test_rewrite_endpoint():
    from agents import web
    with TestClient(web.app) as c:
        if getattr(web.orch, "notes", None) is None:
            return
        sid = getattr(web.orch, "session_id", "web")
        web.orch.notes.clear(sid)
        # empty note → 400
        assert c.post("/api/notes/rewrite", json={}).status_code == 400
        web.orch.notes.set(sid, "msgy notes here")

        async def fake_handle(message, channel="web", agent_override=None):
            return "CLEAN NOTES"
        orig = web.orch.handle_input
        web.orch.handle_input = fake_handle
        try:
            r = c.post("/api/notes/rewrite", json={"save": True})
            assert r.status_code == 200 and r.json()["rewritten"] == "CLEAN NOTES"
            assert r.json()["saved"] is True
            assert web.orch.notes.get(sid) == "CLEAN NOTES"     # saved back
        finally:
            web.orch.handle_input = orig
        web.orch.notes.clear(sid)


# ── the default rewrite, as a real hub sends it to its model (page-humanizer) ─

DRAFT = (
    "ok so, honest version: Mara and I burned 3 evenings on the porch heater. it hums. it does NOT heat.\n"
    "we owe Teodor 420 lei by 14 March, i promised, no wriggling out.\n"
    "\n"
    "ps the green valve is a liar - ignore it, part no. KX-118 is the real one"
)
FAITHFUL = (
    "Honest version: Mara and I burned 3 evenings on the porch heater. It hums. It does NOT heat.\n\n"
    "- We owe Teodor 420 lei by 14 March. I promised, no wriggling out.\n"
    "- The green valve is a liar, ignore it. Part no. KX-118 is the real one."
)
DETAILS = ("Mara", "3 evenings", "NOT heat", "Teodor", "420 lei", "14 March", "I promised", "liar", "KX-118")


@pytest.fixture
def notebook(hub, http, monkeypatch, tmp_path):  # noqa: F811
    monkeypatch.setattr(hub.orch, "notes", NotesStore(tmp_path / "notes.json"))
    return http


@on_the_hub
async def test_the_default_rewrite_asks_the_model_to_keep_the_facts_and_the_voice_and_returns_them(hub, notebook):  # noqa: F811
    assert (await notebook.put("/api/notes", json={"content": DRAFT})).status_code == 200
    hub.lm.script = [FAITHFUL]
    got = (await notebook.post("/api/notes/rewrite", json={})).json()

    asked = [m["content"] for m in hub.lm.requests[0]["messages"] if m["role"] == "user"][-1]
    assert DRAFT in asked                                       # the whole draft, line breaks and all
    assert "Respond as Jarvis." in asked                        # the instruction itself calls no specialist in
    rules = asked.partition(DRAFT)[0]
    for rule in ("Keep every fact, name, number, date and commitment",
                 "Keep the author's own voice", "Do not add anything", "same language"):
        assert rule in rules, rule

    assert got == {"ok": True, "rewritten": FAITHFUL, "saved": False}
    assert all(detail in got["rewritten"] for detail in DETAILS)
    assert (await notebook.get("/api/notes")).json()["content"] == DRAFT        # kept: nobody asked to save

    hub.lm.script = [FAITHFUL]
    got = (await notebook.post("/api/notes/rewrite", json={"save": True})).json()
    assert got["saved"] is True
    assert (await notebook.get("/api/notes")).json()["content"] == FAITHFUL


@pytest.mark.parametrize("line, writer", [
    ("email Ana before the meeting: 3 chairs, not 4!!", "Pepper"),
    ("family budget: 900 lei, email it to Ana before the meeting", "Frigga"),     # strictly local, so she does
])
@on_the_hub
async def test_a_note_about_a_specialists_topic_is_rewritten_once_and_never_summed_up_after(
        hub, notebook, line, writer):  # noqa: F811
    draft = f"{DRAFT}\n{line}"
    await notebook.put("/api/notes", json={"content": draft})
    hub.lm.script, hub.ollama.script = [FAITHFUL], [FAITHFUL]
    got = (await notebook.post("/api/notes/rewrite", json={})).json()
    calls = hub.lm.requests + hub.ollama.requests
    assert len(calls) == 1 and got["rewritten"] == FAITHFUL
    sent = json.dumps(calls[0], ensure_ascii=False)
    assert json.dumps(draft, ensure_ascii=False)[1:-1] in sent and f"Respond as {writer}." in sent


@pytest.mark.parametrize("line", ["", "email Ana before the meeting: 3 chairs"], ids=["Jarvis", "a specialist"])
@pytest.mark.parametrize("answer", [None, "[handoff:friday]"], ids=["a failed call", "a hand-off alone"])
@on_the_hub
async def test_an_answer_that_is_no_rewrite_never_replaces_the_note(hub, notebook, answer, line):  # noqa: F811
    draft = f"{DRAFT}\n{line}".strip()
    await notebook.put("/api/notes", json={"content": draft})
    hub.lm.script = [answer] * 8
    got = await notebook.post("/api/notes/rewrite", json={"save": True})
    assert (await notebook.get("/api/notes")).json()["content"] == draft
    assert got.status_code == 503 and got.json()["ok"] is False and got.json()["error"]


@pytest.mark.parametrize("line", ["", "email Ana before the meeting: 3 chairs"], ids=["Jarvis", "a specialist"])
@on_the_hub
async def test_a_hand_off_beside_the_rewrite_is_not_written_into_the_note(hub, notebook, line):  # noqa: F811
    await notebook.put("/api/notes", json={"content": f"{DRAFT}\n{line}"})
    hub.lm.script = [f"{FAITHFUL}\n[handoff:friday]"]
    got = (await notebook.post("/api/notes/rewrite", json={"save": True})).json()
    assert got["rewritten"] == FAITHFUL and len(hub.lm.requests) == 1
    assert (await notebook.get("/api/notes")).json()["content"] == FAITHFUL
