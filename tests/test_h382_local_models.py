"""H382: a local model server gets its own key and nobody else does, and a load or an unload is decided by
the memory measured on this computer and checked against it afterwards.

One fake computer with a graphics card, ordinary memory and two servers on loopback (LM Studio's protocol
and Ollama's, real sockets). A loaded model really takes memory there: the card's tool, the system's
figures and the servers' lists all read the same state, so a wrong figure or a wrong order shows. The
hub's routes, router, settings, key store, controllers and model manager are the real ones.
"""
import asyncio
import contextlib
import io
import json
import os
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace

import httpx
import pytest

from agents.core import hardware, integration_keys, settings_db
from agents.core.autonomy.remediation import ExecResult
from agents.core.llm import local_capacity, local_fitness, local_keys, local_model_inventory
from tests.test_h277_selected_ollama import _review, selected  # noqa: F401 — the composer's image turn

GIB = 2**30
ADMIN = {"X-Admin-Token": "owner-door"}
BASE = "/api/admin/integrations"
KEY = "sk-local-synthetic-key-000-ABCD"
OTHER_KEY = "sk-local-synthetic-key-111-EFGH"
NAMES = ("JARVIS_LM_STUDIO_API_KEY", "NERVA_LM_STUDIO_API_KEY", "JARVIS_OLLAMA_API_KEY", "NERVA_OLLAMA_API_KEY",
         "JARVIS_LM_STUDIO_URL", "NERVA_LM_STUDIO_URL", "JARVIS_OLLAMA_URL", "NERVA_OLLAMA_URL",
         "JARVIS_VRAM_TOTAL_MB", "NERVA_VRAM_TOTAL_MB")


class Computer:
    """What is free: each loaded model goes on the card while it fits, else in ordinary memory."""

    def __init__(self, card=24 * GIB, ram=32 * GIB):
        self.card, self.ram, self.idle_ram, self.held = card, ram, 4 * GIB, {}
        self.lag, self.leaving = 0, []      # a model that is gone holds its memory for *lag* more readings

    def drop(self, name):
        if (size := self.held.pop(name, None)) is not None:
            self.leaving.append([self.lag, size])

    def load(self, name, size):
        on_card = min(size, self.card - sum(card for card, _ in self.held.values()))
        self.held[name] = (on_card, size - on_card)

    def smi(self, argv, timeout=5.0):
        assert argv[0] == "nvidia-smi"
        if not self.card:
            return 9, ""
        self.leaving = [[left - 1, size] for left, size in self.leaving if left > 0]
        used = sum(card for card, _ in (*self.held.values(), *(size for _, size in self.leaving)))
        return 0, f"Test Card, {used // 2**20}, {self.card // 2**20}, 3\n"

    def memory(self):
        used = self.idle_ram + sum(ram for _, ram in (*self.held.values(), *(size for _, size in self.leaving)))
        return SimpleNamespace(total=self.ram, available=self.ram - used)


class Server:
    """``shape``: "lm-studio", "ollama", or a server of LM Studio's protocol with only the common part of it."""

    def __init__(self, shape, computer):
        self.shape, self.computer, self.key, self.models, self.seen, self.sticky = shape, computer, "", {}, [], False
        self.silent = False                 # does not say which models are loaded
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_args):
                return

            def _handle(self):
                raw = self.rfile.read(int(self.headers.get("Content-Length") or 0))
                given = self.headers.get("Authorization") or ""
                outer.seen.append((self.path, given))
                code, body, kind = 401, {"error": "Invalid API key"}, "application/json"
                if not outer.key or given == f"Bearer {outer.key}":
                    code, body = outer.answer(self.path, json.loads(raw) if raw else None)
                if isinstance(body, str):
                    data, kind = body.encode(), "text/event-stream"
                else:
                    data = json.dumps(body).encode()
                with contextlib.suppress(OSError):
                    self.send_response(code)
                    self.send_header("Content-Type", kind)
                    self.send_header("Content-Length", str(len(data)))
                    self.end_headers()
                    self.wfile.write(data)

            do_GET = do_POST = _handle

        self.http = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.http.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.http.server_port}"

    def loaded(self):
        return [name for name in self.models if name in self.computer.held]

    def answer(self, path, body):
        rows, held = self.models.items(), self.computer.held
        if path == "/v1/chat/completions":
            usage = {"prompt_tokens": 7, "completion_tokens": 1, "total_tokens": 8}
            if body.get("stream"):
                return 200, "".join(f"data: {json.dumps(part)}\n\n" for part in (
                    {"choices": [{"index": 0, "delta": {"content": "ready"}, "finish_reason": None}]},
                    {"choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}], "usage": usage})) + "data: [DONE]\n\n"
            return 200, {"model": body["model"], "usage": usage, "choices": [
                {"index": 0, "finish_reason": "stop", "message": {"role": "assistant", "content": "ready"}}]}
        if path == "/v1/models":
            if self.shape == "vllm":
                return 200, {"object": "list", "data": [
                    {"id": name, "object": "model", "created": 1, "owned_by": "vllm", "root": name, "parent": None,
                     "max_model_len": 32768, "permission": []} for name in self.models]}
            if self.shape == "llama.cpp":
                return 200, {"models": [{"name": name, "model": name, "type": "model"} for name in self.models],
                             "object": "list", "data": [
                                 {"id": name, "object": "model", "created": 1, "owned_by": "llamacpp",
                                  "meta": {"n_ctx_train": 32768, "size": size}} for name, size in rows]}
        if self.shape == "lm-studio":
            if path == "/v1/models":
                return 200, {"data": [{"id": name} for name in self.models]}
            if path == "/api/v0/models":
                return 200, {"data": [{"id": name, "type": "llm", "state": "loaded" if name in held else "not-loaded",
                                       "max_context_length": 65536} for name in self.models]}
            if path == "/api/v1/models":
                return 200, {"models": [{"type": "llm", "key": name, "size_bytes": size, "max_context_length": 65536,
                                         "loaded_instances": []} for name, size in rows]}
        if self.shape == "ollama":
            if path == "/api/tags":
                return 200, {"models": [{"name": name, "digest": "d1", "size": size, "details": {}} for name, size in rows]}
            if path == "/api/ps" and self.silent:
                return 500, {}
            if path == "/api/ps":
                return 200, {"models": [{"name": name, "digest": "d1", "size": sum(held[name]), "size_vram": held[name][0]}
                                        for name in self.loaded()]}
            if path == "/api/show":
                return 200, {"parameters": "", "model_info": {"fake.context_length": 65536}}
            if path == "/api/generate":
                if body["prompt"]:
                    return 200, {"model": body["model"], "response": "ready", "done": True, "done_reason": "stop"}
                name = body["model"] if ":" in body["model"] else f"{body['model']}:latest"
                if body["keep_alive"] == 0:
                    if not self.sticky:
                        self.computer.drop(name)
                    return 200, {"model": body["model"], "response": "", "done": True, "done_reason": "unload"}
                if name not in held:                 # loaded, a model takes more than its file
                    self.computer.load(name, self.models[name] + GIB)
                return 200, {"model": body["model"], "response": "", "done": True, "done_reason": "load"}
        return 404, {}


@pytest.fixture
async def box(tmp_path, monkeypatch):
    from agents import web
    from agents.core.llm.hybrid_router import HybridRouter
    from agents.core.llm_control import wire_local_models

    for name in NAMES:
        monkeypatch.setenv(name, "")
        monkeypatch.delenv(name)
    computer = Computer()
    monkeypatch.setattr(hardware, "_run_argv", computer.smi)
    monkeypatch.setattr(hardware, "_gpu_cache", None)
    monkeypatch.setattr(hardware.shutil, "which", lambda name: "x" if name == "nvidia-smi" and computer.card else None)
    monkeypatch.setattr(hardware.platform, "system", lambda: "Linux")
    monkeypatch.setattr("psutil.virtual_memory", computer.memory)
    monkeypatch.setattr(local_fitness, "_hardware", None)
    monkeypatch.setattr(local_fitness, "_path", lambda: tmp_path / "local_model_fitness.json")
    monkeypatch.setattr(local_capacity, "_seen", {})
    monkeypatch.setattr(integration_keys, "_PLACED", {})
    monkeypatch.setattr(integration_keys, "_ORIGINS", {})
    monkeypatch.setattr(integration_keys, "_store_path", lambda: tmp_path / "security" / "secrets.enc")
    monkeypatch.setattr(settings_db, "DB_PATH", tmp_path / "settings.db")
    monkeypatch.setattr(settings_db, "_initialized", False)
    monkeypatch.setattr(settings_db, "_wal_set", False)
    local_model_inventory.invalidate_local_model_inventory_cache()
    lm, ollama = Server("lm-studio", computer), Server("ollama", computer)
    # Saved as an earlier start left them; the hub accepts them through its own page below.
    settings_db.put_category("llm", {"lm_studio_url": lm.url, "ollama_url": ollama.url})
    router = HybridRouter()
    audit = []
    orch = SimpleNamespace(llm_router=router, audit=SimpleNamespace(log=audit.append), agents={}, plugins={},
                           permission_gate=SimpleNamespace(check_call=lambda *_: True), security=None)
    monkeypatch.setattr(web, "orch", orch)
    monkeypatch.setattr(web, "_admin_configured", lambda: True)
    monkeypatch.setattr(web, "_admin_credential_ok", lambda token: token == ADMIN["X-Admin-Token"])
    ran = []

    async def lms(argv, _timeout, _detach):
        ran.append(argv[1:])
        if argv[1] == "load":
            computer.load(argv[2], lm.models[argv[2]] + GIB // 2)
        elif argv[1] == "unload":
            for name in lm.loaded() if argv[2] == "--all" else [argv[2]]:
                computer.drop(name)
        return ExecResult(exit_code=0, stdout="ok")

    wire_local_models(orch)
    orch.lmstudio._exec_fn = lms
    orch.lmstudio.capacity._wait = 0.0
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=web.app), base_url="http://127.0.0.1",
                                 headers=ADMIN, timeout=60) as app:
        yield SimpleNamespace(app=app, orch=orch, router=router, lm=lm, ollama=ollama, computer=computer, ran=ran,
                              audit=audit, store=tmp_path / "security" / "secrets.enc")
    await router.aclose()
    await orch.ollama.aclose()
    for server in (lm, ollama):
        server.http.shutdown()
        server.http.server_close()
    integration_keys.reset_for_tests()
    for name in NAMES:
        os.environ.pop(name, None)


async def _save(box, **body):
    return await box.app.put(f"{BASE}/local", json=body)


async def _row(box, key="lm_studio_url"):
    return next(row for row in (await box.app.get(BASE)).json()["local"] if row["key"] == key)


# ── the key of a local server ────────────────────────────────────────────────────

@pytest.mark.parametrize("shape", ["lm-studio", "vllm", "llama.cpp"])
async def test_a_server_that_asks_for_a_key_is_found_listed_and_answers_once_it_has_one(box, shape):
    box.lm.shape, box.lm.key, box.lm.models = shape, KEY, {"the-only-model": 4 * GIB}
    assert (await _save(box, lm_studio_url=box.lm.url)).json()["applied"] == "now"
    row = await _row(box)
    assert (row["answers"], row["asks_for_key"], row["access"]["set"]) == (False, True, False)

    saved = await _save(box, lm_studio_key=KEY)
    assert saved.status_code == 200 and saved.json()["applied"] == "now", saved.text
    row = await _row(box)
    assert (row["answers"], row["asks_for_key"]) == (True, False)
    assert row["access"] == {**row["access"], "set": True, "sent": True, "source": "hub", "hint": "…ABCD", "why_not": ""}
    assert KEY not in saved.text and KEY not in (await box.app.get(BASE)).text
    assert KEY not in box.store.read_text(encoding="utf-8")
    assert not any(KEY in str(vars(event)) for event in box.audit)

    # The only model it serves is the one chats use, and a real call through that route is answered.
    assert box.router.active_model == "the-only-model" and box.router.local_backend_name == "lm-studio"
    proof = (await box.app.post(f"{BASE}/proof", json={"route": "local"})).json()["proof"]
    assert proof["verdict"] == "proven", proof
    assert [given for path, given in box.lm.seen if path == "/v1/chat/completions"] == [f"Bearer {KEY}"]
    said = []
    await box.router.local_backend.generate_stream("the-only-model", "hello", on_token=said.append)
    assert "".join(said) == "ready"
    listed = (await box.app.get("/api/models/local")).json()["models"]
    assert [row["available"] for row in listed if row["id"] == "the-only-model"] == [True]

    # Taken out, it is not sent any more, by a client that was open all along either.
    assert (await _save(box, lm_studio_key="")).status_code == 200
    box.lm.seen.clear()
    assert (await box.app.post("/api/admin/llm/test")).json()["results"][0]["status"] == 401
    assert box.lm.seen and not any(given for _path, given in box.lm.seen)


async def test_a_key_goes_to_the_address_it_was_given_for_and_nowhere_else(box):
    box.lm.models = {"a": GIB}
    box.ollama.models = {"b": GIB}
    assert (await _save(box, lm_studio_url=box.lm.url, lm_studio_key=KEY)).status_code == 200
    await box.app.get("/api/models/local")
    assert {given for _path, given in box.lm.seen[-3:]} == {f"Bearer {KEY}"}
    assert box.ollama.seen and not any(given for _path, given in box.ollama.seen)      # asked in the same round

    # The address changes by another way in (the terminal, an import): the new server never sees the key.
    other = Server("lm-studio", box.computer)
    other.models = {"c": GIB}
    try:
        settings_db.put_category("llm", {"lm_studio_url": other.url})
        await box.router.detect()
        assert box.router.active_model == "c"
        await box.app.get("/api/models/local")
        await box.router.local_backend.generate("c", "hello")
        assert len(other.seen) > 4 and not any(given for _path, given in other.seen)
        row = await _row(box)
        assert row["access"]["sent"] is False and "enter it again" in row["access"]["why_not"]
        assert local_keys.origin_of(box.lm.url) in row["access"]["why_not"]
        # The way out it names works.
        assert (await _save(box, lm_studio_key=OTHER_KEY)).status_code == 200
        assert (await _row(box))["access"]["sent"] is True
        assert other.seen[-1][1] == f"Bearer {OTHER_KEY}"
    finally:
        other.http.shutdown()
        other.http.server_close()


async def test_the_address_survives_a_restart_with_the_key(box):
    await _save(box, lm_studio_key=KEY)
    os.environ.pop("JARVIS_LM_STUDIO_API_KEY")
    integration_keys._PLACED.clear()
    integration_keys._ORIGINS.clear()
    assert local_keys.key_for(box.lm.url) == ""
    assert integration_keys.apply_stored() == ["JARVIS_LM_STUDIO_API_KEY"]
    assert local_keys.key_for(box.lm.url + "/v1") == KEY and local_keys.key_for(box.ollama.url) == ""


async def test_a_key_in_the_environment_belongs_to_the_address_in_the_environment(box, monkeypatch):
    monkeypatch.setenv("JARVIS_LM_STUDIO_API_KEY", KEY)
    assert local_keys.key_for(box.lm.url) == ""                # a saved setting does not move it
    assert local_keys.key_for("http://127.0.0.1:1234/v1") == KEY
    assert "JARVIS_LM_STUDIO_URL" in (await _row(box))["access"]["why_not"]
    monkeypatch.setenv("JARVIS_LM_STUDIO_URL", box.lm.url)
    assert local_keys.key_for(box.lm.url) == KEY
    refused = await _save(box, lm_studio_key=OTHER_KEY)
    assert refused.status_code == 409 and refused.json()["error"] == "env_managed"


@pytest.mark.parametrize(("url", "sent"), [
    ("http://localhost:1234", True), ("http://192.168.1.20:8000", True), ("https://models.example.com", True),
    ("http://models.example.com", False), ("http://203.0.113.9:8000", False), ("ftp://localhost:1234", False), ("nonsense", False)])
def test_a_key_travels_unencrypted_only_on_this_computer_and_its_network(monkeypatch, url, sent):
    monkeypatch.setenv("JARVIS_LM_STUDIO_API_KEY", KEY)
    monkeypatch.setenv("JARVIS_LM_STUDIO_URL", url)
    assert bool(local_keys.authorization(url)) is sent


@pytest.mark.parametrize("bad", ["two words", "caf\u00e9-key", "x" * 5000])
async def test_a_value_that_is_no_key_is_refused_without_repeating_it(box, bad):
    refused = await _save(box, lm_studio_key=bad)
    assert refused.status_code == 422 and bad not in refused.text and not (await _row(box))["access"]["set"]


async def test_the_judge_the_vision_role_and_recall_vectors_at_that_server_use_its_key(box):
    from agents.core.autonomy.approval_judge import JudgeStatus, _judge_key
    from agents.core.ingestion import embedding_policy
    from agents.core.llm.egress import llm_sync_client
    from agents.core.llm.vision_policy import authorization

    await _save(box, lm_studio_key=KEY)
    assert _judge_key(JudgeStatus(True, provider="lm-studio", base_url=box.lm.url)) == KEY
    assert _judge_key(JudgeStatus(True, provider="ollama", base_url=box.ollama.url)) == ""
    assert authorization(box.lm.url + "/v1", "") == f"Bearer {KEY}"
    assert authorization(box.lm.url + "/v1", "own") == "Bearer own" and authorization(box.ollama.url, "") == ""
    with (llm_sync_client("lm-studio", base_url=box.lm.url, trust_env=False) as client,
          embedding_policy.request_scope(client, "lm-studio", "vectors")):
        await asyncio.to_thread(client.post, "/v1/embeddings", json={"model": "vectors", "input": "x"})
    assert box.lm.seen[-1] == ("/v1/embeddings", f"Bearer {KEY}")


def test_an_image_question_to_ollama_carries_its_key_and_only_its_key(selected, monkeypatch):  # noqa: F811
    monkeypatch.setenv("JARVIS_OLLAMA_API_KEY", KEY)
    sent = selected.client.post("/api/vlm/composer/selected-chat", json=_review(selected))
    assert sent.status_code == 200, sent.text
    assert selected.calls[-1].headers["Authorization"] == f"Bearer {KEY}"


async def test_an_agent_that_waits_for_the_key_says_so_and_where_to_enter_it(box):
    from agents.core.agent_readiness import _local_down

    box.lm.key = KEY
    await _save(box, lm_studio_url=box.lm.url)
    reason = _local_down(box.router, only="lm-studio")
    assert "asks for a key" in reason["detail"] and reason["fix"] is not None
    assert "asks for a key" not in _local_down(box.router, only="ollama")["detail"]


def test_the_terminal_stores_the_key_with_no_hub_running_for_the_address_in_use(tmp_path, monkeypatch):
    from agents.cli import nerva
    from agents.core import env_provenance

    for name in NAMES:
        monkeypatch.setenv(name, "")
        monkeypatch.delenv(name)
    monkeypatch.setenv("JARVIS_HOME", str(tmp_path / "data"))
    monkeypatch.setattr(env_provenance, "REPO_ENV_FILE", tmp_path / "absent.env")
    monkeypatch.setattr(integration_keys, "_PLACED", {})
    monkeypatch.setattr(integration_keys, "_ORIGINS", {})
    monkeypatch.setattr(settings_db, "_field_cipher", None)
    monkeypatch.setattr(nerva, "_typed_secret", lambda name, ctx: KEY)
    (tmp_path / "home").mkdir()
    (tmp_path / "home" / ".env").write_text("NERVA_LM_STUDIO_URL=http://192.168.1.20:8000\n", encoding="utf-8")
    out, err = io.StringIO(), io.StringIO()

    def run(*argv):
        env = {"JARVIS_HOME": str(tmp_path / "data"), "JARVIS_USER_HOME": str(tmp_path / "home"), "JARVIS_TESTING": "1"}
        return nerva.main([*argv], context=nerva.Context(environ=env, out=out, err=err, client_factory=lambda _env: None))

    try:
        assert run("config", "set", "NERVA_LM_STUDIO_API_KEY") == 0, err.getvalue()
        assert run("config", "env", "--credentials") == 0
        assert KEY not in out.getvalue() + err.getvalue() and "LM Studio on this computer or network" in out.getvalue()
        integration_keys.reset_for_tests()
        integration_keys.apply_stored()
        monkeypatch.setenv("JARVIS_LM_STUDIO_URL", "http://192.168.1.20:8000")         # what the hub's start loads
        assert local_keys.key_for("http://192.168.1.20:8000/v1") == KEY and local_keys.key_for("http://localhost:1234") == ""
    finally:
        integration_keys.reset_for_tests()
        for name in NAMES:
            os.environ.pop(name, None)


def test_the_other_names_of_a_local_server_mean_its_profile():
    from agents.core.llm.catalog_identity import provider_id
    from agents.core.llm.providers import get_profile

    for name in ("lmstudio", "local", "vllm", "llamacpp", "VLLM"):
        assert get_profile(name).id == "lm-studio" == provider_id(name)
    assert get_profile("ollama").id == "ollama"


# ── loading and unloading against the memory measured now ────────────────────────

async def _load(box, model, **body):
    return await box.app.post("/api/llm/load", json={"model": model, **body})


async def test_a_load_is_checked_against_free_memory_and_measured_afterwards(box):
    box.lm.models = {"small": 8 * GIB, "large": 15 * GIB, "huge": 80 * GIB}
    box.computer.ram = 8 * GIB                                  # little beside the 24 GiB card
    await _save(box, lm_studio_url=box.lm.url)
    done = await _load(box, "small")
    assert done.status_code == 200, done.text
    body = done.json()
    assert (body["resident"], body["capacity"]["needed_bytes"], body["capacity"]["needed_from"]) == (True, 8 * GIB, "file")
    before, after = body["capacity"]["before"]["card_free_bytes"], body["capacity"]["after"]["card_free_bytes"]
    assert (before, before - after, body["capacity"]["changed_bytes"]) == (24 * GIB, 8.5 * GIB, 8.5 * GIB)
    assert "It takes 8.5 GiB" in body["detail"] and "15.5 GiB on the graphics card" in body["detail"]

    # It fits beside the first one until something else takes memory: the free memory counts, not the total.
    box.computer.held["a game"] = (4 * GIB, 0)
    ran = len(box.ran)
    refused = await _load(box, "large")
    assert refused.status_code == 409 and refused.json()["status"] == "no_room"
    assert refused.json()["unload"] == ["small"] and "Unload small (8.0 GiB) first" in refused.json()["reason"]
    assert len(box.ran) == ran and box.lm.loaded() == ["small"]              # nothing was started, nothing unloaded

    # No room even with every model gone: said before anything is unloaded, also when room may be made.
    refused = await _load(box, "huge", make_room=True)
    assert refused.status_code == 409 and refused.json()["unload"] == [] and "80.0 GiB" in refused.json()["reason"]
    assert len(box.ran) == ran and box.lm.loaded() == ["small"]

    done = (await _load(box, "large", make_room=True)).json()
    assert done["unloaded"] == ["small"] and box.lm.loaded() == ["large"] and done["resident"] is True
    assert box.ran[ran:] == [["unload", "small"], ["load", "large", "-y"]]
    again = (await _load(box, "large")).json()
    assert again["already_loaded"] is True and box.ran[ran + 2:] == []       # not a second copy

    gone = (await box.app.post("/api/llm/unload", json={"model": "large"})).json()
    assert gone["resident"] is False and gone["capacity"]["changed_bytes"] == -15.5 * GIB
    assert "15.5 GiB came back" in gone["detail"]


async def test_only_as_many_models_go_as_it_takes_and_the_one_in_use_goes_last(box):
    box.lm.models = {"in-use": 6 * GIB, "two": 2 * GIB, "nine": 9 * GIB, "next": 10 * GIB}
    box.computer.ram = 4 * GIB
    await _save(box, lm_studio_url=box.lm.url)
    box.router.set_active_model("in-use")
    for name in ("in-use", "two", "nine"):
        assert (await _load(box, name)).status_code == 200
    done = (await _load(box, "next", make_room=True)).json()
    assert done["unloaded"] == ["nine"] and set(box.lm.loaded()) == {"in-use", "two", "next"}


async def test_a_card_that_gives_the_memory_back_a_moment_later_costs_no_further_model(box):
    box.lm.models = {"in-use": 6 * GIB, "b": 6 * GIB, "c": 6 * GIB, "next": 8 * GIB}
    box.computer.ram, box.computer.lag = 8 * GIB, 4
    await _save(box, lm_studio_url=box.lm.url)
    box.router.set_active_model("in-use")
    for name in ("in-use", "b", "c"):
        assert (await _load(box, name)).status_code == 200
    done = await _load(box, "next", make_room=True)
    assert done.status_code == 200, done.json()["reason"]
    assert len(done.json()["unloaded"]) == 1 and len(box.lm.loaded()) == 3 and "in-use" in box.lm.loaded()
    gone = (await box.app.post("/api/llm/unload", json={"model": "next"})).json()
    assert gone["capacity"]["changed_bytes"] == -8.5 * GIB


async def test_a_load_that_fails_after_it_made_room_leaves_the_chats_their_model(box):
    box.lm.models = {"another": 3 * GIB, "chosen": 6 * GIB, "x": 13 * GIB, "bad": 14 * GIB}
    box.computer.ram = 5 * GIB
    await _save(box, lm_studio_url=box.lm.url)
    for name in ("chosen", "x"):
        assert (await _load(box, name)).status_code == 200
    box.router.set_active_model("chosen")
    works = box.orch.lmstudio._exec_fn

    async def no_load(argv, timeout, detach):
        return ExecResult(exit_code=1, stdout="no") if argv[1] == "load" else await works(argv, timeout, detach)

    box.orch.lmstudio._exec_fn = no_load
    failed = await _load(box, "bad", make_room=True)
    assert failed.status_code == 502 and failed.json()["unloaded"] == ["x"]
    assert box.router.active_model == "chosen"


@pytest.mark.parametrize(("shortage", "gone"), [(1, ["b"]), (3, ["c"]), (8, ["d"]), (10, ["d", "c"]), (15, ["d", "c", "b"]),
                                                 (17, ["d", "in-use"])])
def test_the_fewest_models_go(shortage, gone):
    held = tuple(local_capacity.Held("ollama", name, size) for name, size in
                 (("in-use", 9), ("b", 2), ("c", 5), ("d", 8), ("unknown", None)))
    assert [row.model for row in local_capacity._enough(shortage, held, "in-use")] == gone


async def test_a_server_that_only_says_it_loaded_or_unloaded_is_not_believed(box):
    box.lm.models = {"a": GIB}
    await _save(box, lm_studio_url=box.lm.url)

    async def says_so(argv, _timeout, _detach):
        return ExecResult(exit_code=0, stdout="ok")

    works = box.orch.lmstudio._exec_fn
    box.orch.lmstudio._exec_fn = says_so
    failed = await _load(box, "a")
    assert failed.status_code == 502 and "does not list it as loaded" in failed.json()["reason"]
    box.orch.lmstudio._exec_fn = works
    assert (await _load(box, "a")).status_code == 200
    box.orch.lmstudio._exec_fn = says_so
    failed = await box.app.post("/api/llm/unload", json={"model": "a"})
    assert failed.status_code == 502 and "still lists it as loaded" in failed.json()["reason"]


async def test_a_second_copy_does_not_make_an_unload_a_failure(box):
    box.lm.models = {"a": GIB, "a:2": GIB}
    await _save(box, lm_studio_url=box.lm.url)
    box.computer.load("a", GIB)
    box.computer.load("a:2", GIB)
    gone = await box.app.post("/api/llm/unload", json={"model": "a"})
    assert gone.status_code == 200 and box.lm.loaded() == ["a:2"]


async def test_a_server_on_another_computer_is_not_loaded_or_measured_here(box):
    box.router.lm_studio_url = "http://192.168.1.20:1234"
    box.orch.lmstudio._probe_fn = lambda *_: True
    box.orch.lmstudio._models_fn = lambda: (_ for _ in ()).throw(OSError)
    refused = await _load(box, "a")
    assert refused.status_code == 502 and "another computer" in refused.json()["reason"] and box.ran == []
    seen = await local_capacity.look("lm-studio")
    assert "runs on another computer" in seen.why_not and seen.memory.room is None
    box.router.ollama_url = "http://192.168.1.20:11434"
    box.orch.ollama._probe_fn = lambda *_: False
    assert "another computer" in (await box.orch.ollama.start_server())["reason"]


async def test_two_loads_at_once_do_not_count_on_the_same_free_memory(box):
    box.lm.models = {"one": 13 * GIB}
    box.ollama.models = {"two:latest": 13 * GIB}
    box.computer.ram = 4 * GIB
    await _save(box, lm_studio_url=box.lm.url)
    first, second = await asyncio.gather(box.orch.lmstudio.load_model("one"), box.orch.ollama.load_model("two"))
    assert {first["status"], second["status"]} == {"ok", "no_room"}
    done, refused = (first, second) if first["status"] == "ok" else (second, first)
    assert f"holds {done['model']}" in refused["reason"] and "unload it there first" in refused["reason"]
    assert len(box.lm.loaded() + box.ollama.loaded()) == 1


async def test_the_chat_loads_and_unloads_ollama_models_by_the_same_measure(box, monkeypatch):
    from agents.core.llm_control import run_llm_control

    monkeypatch.setattr("agents.core.llm_control.authorize_local_model_lifecycle", lambda *_a, **_k: None)
    box.ollama.key, box.computer.ram = KEY, 4 * GIB
    box.ollama.models = {"small:latest": 8 * GIB, "large:latest": 17 * GIB}
    await _save(box, ollama_url=box.ollama.url, ollama_key=KEY)
    said = await run_llm_control(box.orch, "ollama.load", "small")
    assert "Loaded and running small" in said and "It takes 9.0 GiB" in said and "15.0 GiB on the graphics card" in said
    said = await run_llm_control(box.orch, "ollama.load", "large")
    assert "could not load large" in said and "Unload small:latest (9.0 GiB) first" in said
    assert box.ollama.loaded() == ["small:latest"]
    said = await run_llm_control(box.orch, "ollama.unload", "small")
    assert said.startswith("Unloaded, sir.") and "9.0 GiB came back" in said
    assert "Loaded and running large" in await run_llm_control(box.orch, "ollama.load", "large")
    box.ollama.sticky = True
    assert "still lists it as loaded" in await run_llm_control(box.orch, "ollama.unload", "large")


async def test_what_cannot_be_measured_is_said_and_does_not_stop_a_load(box, monkeypatch):
    box.lm.models = {"a": 500 * GIB}
    await _save(box, lm_studio_url=box.lm.url)
    monkeypatch.setattr("psutil.virtual_memory", lambda: (_ for _ in ()).throw(OSError("no")))
    done = await _load(box, "a")
    assert done.status_code == 200 and done.json()["capacity"]["known"] is False
    assert "could not be measured" in done.json()["detail"]


async def test_a_server_that_does_not_say_what_is_loaded_is_not_judged_by_it(box):
    box.ollama.models, box.computer.ram = {"a:latest": 14 * GIB, "b:latest": 15 * GIB}, 8 * GIB
    await _save(box, ollama_url=box.ollama.url)
    assert (await box.orch.ollama.load_model("a"))["status"] == "ok"
    box.ollama.silent = True
    done = await box.orch.ollama.load_model("b")            # as before: Ollama itself makes the room
    assert done["status"] == "ok" and done["capacity"]["known"] is False
    assert "does not say which models are loaded" in done["detail"]


async def test_a_card_nerva_cannot_read_is_the_owners_to_state(box, monkeypatch):
    box.computer.card, box.lm.models = 0, {"a": 40 * GIB}
    await _save(box, lm_studio_url=box.lm.url)
    refused = await _load(box, "a")
    assert refused.status_code == 409 and "NERVA_VRAM_TOTAL_MB" in refused.json()["reason"]
    monkeypatch.setenv("JARVIS_VRAM_TOTAL_MB", str(48 * 1024))
    assert (await _load(box, "a")).status_code == 200


async def test_the_list_of_local_models_says_what_is_free_now(box):
    box.lm.models = {"a": GIB}
    await _save(box, lm_studio_url=box.lm.url)
    box.computer.held["a game"] = (4 * GIB, 0)
    memory = (await box.app.get("/api/models/local")).json()["memory"]
    assert (memory["card_total_bytes"], memory["card_free_bytes"]) == (24 * GIB, 20 * GIB)


# ── the model manager ────────────────────────────────────────────────────────────

@pytest.mark.parametrize("server", ["lm-studio", "ollama"])
async def test_the_model_manager_evicts_by_measured_sizes_and_never_the_model_in_flight(box, server):
    fake = box.lm if server == "lm-studio" else box.ollama
    names = [f"m{n}:latest" if server == "ollama" else f"m{n}" for n in range(4)]
    fake.models = {names[0]: 7 * GIB, names[1]: 7 * GIB, names[2]: 9 * GIB, names[3]: 5 * GIB}
    box.computer.ram = 16 * GIB
    settings_db.put_category("llm", {"backend_type": server})
    await box.router.detect()
    manager = box.router.model_manager
    manager._enabled = True
    # Loaded by hand, outside Nerva: it counts, and it is the first to go.
    box.computer.load(names[0], 7 * GIB)
    async with manager.using(names[1]):
        await box.router.ensure_resident(names[1], "local")
        assert fake.loaded() == [names[0], names[1]]
        manager._read_at = None
        await box.router.ensure_resident(names[2], "local-deep")
        assert sorted(fake.loaded()) == [names[1], names[2]]            # not the one that answers now
        await box.router.ensure_resident("gpt-4o", "cloud")
    assert box.computer.memory().available == 12 * GIB                  # nothing spilled off the card
    assert not manager.used_mb() > 24 * 1024


@pytest.mark.parametrize("server", ["lm-studio", "ollama"])
async def test_the_model_manager_leaves_the_route_of_the_answer_it_loads_for(box, server):
    fake = box.lm if server == "lm-studio" else box.ollama
    names = [f"m{n}:latest" for n in range(4)]
    fake.models = dict.fromkeys(names, 5 * GIB)
    box.computer.lag = 4
    settings_db.put_category("llm", {"backend_type": server})
    await box.router.detect()
    box.router.set_active_model(names[3])
    box.router.model_manager._enabled = True
    for name in names[:3]:
        box.computer.load(name, 6 * GIB)
    backend = box.router.local_backend                      # an answer has its route before its model is loaded
    async with box.router.model_manager.using(names[3]):
        await box.router.ensure_resident(names[3], "local")
        assert len(fake.loaded()) == 3 and names[3] in fake.loaded()         # one went, not more
        assert box.router.local_backend is backend and box.router.active_model == names[3]
        assert await backend.generate(names[3], "hello") == "ready"
