"""The owner picks Howard's Ollama model in /admin, and Howard never leaves this machine.

A real HTTP server on loopback stands in for Ollama and answers 404 for a model it does not
hold, as Ollama does. The owner saves the setting over the /admin route; every reply is read
off ``POST /chat`` or ``/chat/stream`` and off what the fake server was asked for.
"""
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace

import pytest

from agents.core import settings_db
from agents.core.agent import Agent
from agents.core.agent_opinions import run_opinions
from agents.core.autonomy.jobs import JobRunner, JobStore
from agents.core.llm import local_turn
from agents.core.llm.hybrid_router import LocalBackendUnavailableError
from agents.core.llm.local_model_inventory import invalidate_local_model_inventory_cache
from agents.core.llm.model_config import DEFAULT_LOCAL_MODEL, HOWARD_OLLAMA_MODEL
from tests.test_h276_endpoint_switch import hub  # noqa: F401
from tests.test_settings_db import temp_db  # noqa: F401

SETTINGS = "/api/admin/settings/llm"


class Ollama(ThreadingHTTPServer):
    """An Ollama with *installed* models; ``asked`` holds each model a reply was wanted from."""

    daemon_threads = True

    def __init__(self, *installed):
        self.installed, self.asked, self.listings = list(installed), [], 0
        super().__init__(("127.0.0.1", 0), _Handler)
        threading.Thread(target=self.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()

    @property
    def url(self):
        return f"http://127.0.0.1:{self.server_address[1]}"

    def rows(self):
        return [row if isinstance(row, dict) else {"name": row} for row in self.installed]


class _Handler(BaseHTTPRequestHandler):
    def log_message(self, *_args):
        pass

    def _send(self, payload, status=200):
        data = json.dumps(payload).encode()
        self.send_response(status)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        if self.path == "/api/tags":
            self.server.listings += 1
        self._send({"models": self.server.rows()} if self.path == "/api/tags" else {"models": []})

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if self.path not in ("/api/generate", "/api/chat"):
            return self._send({})
        name = str(body["model"]).removesuffix(":local")
        self.server.asked.append(name)
        if name not in {row["name"] for row in self.server.rows()}:
            return self._send({"error": f"model '{name}' not found"}, 404)
        text = f"answer from {name}"
        self._send({"response": text, "message": {"role": "assistant", "content": text}, "done": True})


@pytest.fixture
async def rig(hub, monkeypatch):  # noqa: F811
    """The hub with a local Ollama, Howard, and a cloud key that must not matter."""
    for name in ("JARVIS_DEEP_MODEL", "JARVIS_ROLE_DEEP_MODEL"):    # a deep model would answer for Frigga
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("JARVIS_LM_STUDIO_URL", "http://127.0.0.1:9")
    monkeypatch.setenv("JARVIS_OLLAMA_URL", "")
    server = Ollama("qwen3:8b", "gemma3:12b", "phi4:14b")
    hub.orch.agents["howard"] = Agent("howard", {}, hub.orch.llm_router)
    settings_db.put_category("llm", {"backend_type": "ollama", "ollama_url": server.url,
                                     "default_model": "gemma3:12b"})
    await hub.orch.llm_router.detect()
    try:
        yield SimpleNamespace(app=hub.app, orch=hub.orch, router=hub.orch.llm_router, ollama=server)
    finally:
        server.shutdown()
        server.server_close()


def howard_asked(rig):
    """The models asked for, without the one the hub titles a new conversation with."""
    return set(rig.ollama.asked) - {DEFAULT_LOCAL_MODEL}


async def pick(rig, model):
    response = await rig.app.put(SETTINGS, json={"values": {"howard_model": model}})
    assert response.status_code == 200, response.text
    return response.json()


async def ask(rig, path="/chat", agent="howard"):
    """What the owner sees: the reply, and the notes under it."""
    response = await rig.app.post(path, json={"message": "What did I say about boats?", "agent": agent,
                                              "session_id": "selected"})
    assert response.status_code == 200, response.text
    if path == "/chat":
        reply = response.json()
    else:
        frames = [json.loads(line[6:]) for line in response.text.splitlines() if line.startswith("data: ")]
        reply, = [frame for frame in frames if frame["type"] == "end"]
    return reply.get("reply") or reply.get("text") or "", [n["text"] for n in reply.get("notices") or []]


async def test_the_model_the_owner_picks_in_admin_answers_as_howard_from_the_next_message(rig):
    rows = (await rig.app.get("/api/admin/settings")).json()["llm"]
    row, = [row for row in rows if row["key"] == "howard_model"]
    assert row["value"] == HOWARD_OLLAMA_MODEL and "Howard" in row["label"]

    for path, model in (("/chat", "qwen3:8b"), ("/chat/stream", "phi4:14b")):
        rig.ollama.asked.clear()
        assert (await pick(rig, model))["applied"] == "now"
        reply, notes = await ask(rig, path)
        assert f"answer from {model}" in reply and notes == []
        assert howard_asked(rig) == {model}
    # Only Howard moved: another agent keeps the default local model.
    assert rig.router.select_backend("frigga", "hi")[1] == "gemma3:12b"
    # What cannot be his is refused, and the last choice stays.
    for bad in ("gpt-oss:120b-cloud", "kimi-k2:cloud", "a model", "http://x", "m" * 114, "-rf"):
        refused = await rig.app.put(SETTINGS, json={"values": {"howard_model": bad}})
        assert refused.status_code == 422 and "howard_model" in refused.text, bad
    assert settings_db.get_value("llm", "howard_model") == "phi4:14b"


async def test_howard_answers_with_an_installed_model_and_says_so_until_his_own_is_installed(rig):
    for path in ("/chat", "/chat/stream"):
        rig.ollama.asked.clear()
        reply, notes = await ask(rig, path)
        assert "answer from gemma3:12b" in reply           # the owner's default local model
        assert howard_asked(rig) == {"gemma3:12b"}
        note, = notes
        for part in (HOWARD_OLLAMA_MODEL, "not installed", "gemma3:12b", "llm.howard_model"):
            assert part in note, note
    # `ollama create` while the hub runs: the next message uses it, and there is nothing to say.
    rig.ollama.installed.append(f"{HOWARD_OLLAMA_MODEL}:latest")
    rig.router._ollama_listed_at -= 60
    reply, notes = await ask(rig)
    assert f"answer from {HOWARD_OLLAMA_MODEL}:latest" in reply and notes == []
    # `ollama rm`, and the default model gone as well: one that is left, with the note.
    rig.ollama.installed[:] = ["nomic-embed-text:latest", "qwen3:8b"]
    rig.router._ollama_listed_at -= 60
    reply, (note,) = await ask(rig, "/chat/stream")
    assert "answer from qwen3:8b" in reply and "qwen3:8b" in note


async def test_howard_is_refused_with_the_reason_and_no_cloud_is_asked_when_nothing_local_can_answer(rig, monkeypatch):
    class Cloud:
        async def aclose(self):
            pass

        def __getattr__(self, name):
            raise AssertionError(f"Howard reached a cloud ({name})")

    rig.ollama.installed[:] = [{"name": "nomic-embed-text:latest"}, {"name": "gpt-oss:120b-cloud"},
                               {"name": "renamed:latest", "remote_host": "https://ollama.com:443"}]
    await rig.router.detect()
    monkeypatch.setattr(rig.router, "_gemini_backend", Cloud())
    monkeypatch.setattr(rig.router, "_cloud_available", True)
    rig.router.set_cloud_fallback_mode("always")
    for path in ("/chat", "/chat/stream"):
        reply, (note,) = await ask(rig, path)
        assert "answer from" not in reply and "No local language model" in reply
        assert HOWARD_OLLAMA_MODEL in note and "Nothing was sent to a cloud" in note
    assert howard_asked(rig) == set()


async def test_the_model_list_marks_what_cannot_answer_as_howard(rig):
    rig.ollama.installed += ["nomic-embed-text:latest", {"name": "renamed:latest", "remote_host": "https://ollama.com:443"}]
    invalidate_local_model_inventory_cache()
    rows = (await rig.app.get("/api/models/local")).json()["models"]
    invalidate_local_model_inventory_cache()
    marks = {row["id"]: (row.get("cloud", False), row.get("embedding", False))
             for row in rows if row["provider"] == "ollama"}
    assert marks == {"gemma3:12b": (False, False), "phi4:14b": (False, False), "qwen3:8b": (False, False),
                     "nomic-embed-text:latest": (False, True), "renamed:latest": (True, False)}


async def test_a_comparison_and_a_scheduled_job_say_it_too(rig, tmp_path):
    rig.orch.agents["frigga"] = Agent("frigga", {}, rig.router)
    first, second = await run_opinions(rig.router, "Boats?", ["howard", "frigga"], allow_cloud=False)
    assert first["ok"] and "answer from gemma3:12b" in first["text"]
    assert HOWARD_OLLAMA_MODEL in first["note"] and "note" not in second

    sent = []

    async def send(text, channel, destination=None):
        sent.append(text)
        return "telegram"

    runner = JobRunner(JobStore(tmp_path / "jobs.db"), orch=rig.orch, scheduler=lambda: None, quiet=lambda: False)
    runner._deliver = lambda text, channel, **_kw: send(text, channel)
    job = runner.store.create(name="boats", schedule_text="every day at 9:00",
                              action={"type": "ask", "agent": "howard", "prompt": "Boats?"})
    _summary, kept = await runner._ask(job, job.action)
    message, = sent
    assert message.startswith("answer from gemma3:12b") and HOWARD_OLLAMA_MODEL in message
    assert HOWARD_OLLAMA_MODEL not in kept             # the saved output is the answer alone


async def test_with_bank_figures_howard_stays_on_this_computer_and_no_note_names_a_model_that_did_not_answer(
        rig, monkeypatch):
    noted = []
    monkeypatch.setattr("agents.core.turn_notices.record_turn_notice", lambda kind, text, *_a: noted.append(text))
    with local_turn.scope():
        local_turn.hold()
        backend, model, route = rig.router.select_backend("howard", "Boats?")
        assert (backend, model, route) == (rig.router._ollama_backend, "gemma3:12b", "ollama-howard")
        note, = noted
        assert "The local model gemma3:12b was used" in note
        noted.clear()
        monkeypatch.setattr(rig.router._ollama_backend, "base_url", "http://192.168.1.20:11434")
        with pytest.raises(LocalBackendUnavailableError, match="not on this computer"):
            rig.router.select_backend("howard", "Boats?")
    assert noted == []


@pytest.mark.parametrize("main_server", ["ollama", "lm-studio"])
async def test_a_job_pinned_to_ollama_alone_names_the_model_that_really_answered(rig, tmp_path, monkeypatch, main_server):
    answers = "gemma3:12b"
    if main_server == "lm-studio":          # Howard's stand-in there is not what the pin leads to
        class Elsewhere:
            async def aclose(self):
                pass

            def __getattr__(self, name):
                raise AssertionError(f"the job pinned to Ollama reached LM Studio ({name})")

        monkeypatch.setattr(rig.router, "_backend_name", "lm-studio")
        monkeypatch.setattr(rig.router, "_backend", Elsewhere())
        monkeypatch.setattr(rig.router, "_served_models", {"big-local"})
        monkeypatch.setattr(rig.router, "_local_model", "big-local")
        monkeypatch.setattr(rig.router._ollama_backend, "context_window", lambda model=None: 8192)
        answers = "qwen3:8b"
    sent = []

    async def deliver(text, _channel, **_kw):
        sent.append(text)
        return "telegram"

    runner = JobRunner(JobStore(tmp_path / "jobs.db"), orch=rig.orch, scheduler=lambda: None, quiet=lambda: False)
    runner._deliver = deliver
    job = runner.store.create(name="boats", schedule_text="every day at 9:00", options={"provider": "ollama"},
                              action={"type": "ask", "agent": "howard", "prompt": "Boats?"})
    await runner._ask(job, job.action)
    message = sent.pop()
    assert message.startswith(f"answer from {answers}")
    assert f"{HOWARD_OLLAMA_MODEL} is not installed" in message and f"The local model {answers} was used" in message
    # His own, installed since the list was last read, answers this run, with nothing to add.
    rig.ollama.installed.append(f"{HOWARD_OLLAMA_MODEL}:latest")
    monkeypatch.setattr(rig.router._ollama_backend, "context_window", lambda model=None: 8192)
    rig.router._ollama_listed_at -= 60
    await runner._ask(job, job.action)
    assert sent.pop() == f"answer from {HOWARD_OLLAMA_MODEL}:latest"
