"""H634: a local model is measured on this computer, an unsafe one is refused, and memory and speed are said.

The two servers are fakes on loopback with real sockets. They count a word as a token, and can drop the
start of a prompt without saying so, which is what makes a reported context window untrustworthy. The
hub's routes, router, settings store and terminal client are the real ones.
"""
import asyncio
import contextlib
import io
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace

import httpx
import pytest

from agents.core import settings_db
from agents.core.llm import local_fitness, local_model_inventory

GIB = 2**30
ADMIN = {"X-Admin-Token": "owner-door"}
WORDS_PER_TOKEN_HEAD = 9                       # what this fake's chat template adds


class Server:
    """Ollama or LM Studio, with one row for each installed model."""

    def __init__(self, kind):
        self.kind, self.models, self.sent, self.hold, self.plain = kind, {}, [], None, False
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_args):
                return

            def _answer(self, code, body):
                data = json.dumps(body).encode()
                with contextlib.suppress(OSError):          # a stopped measurement hangs up
                    self.send_response(code)
                    self.send_header("Content-Length", str(len(data)))
                    self.end_headers()
                    self.wfile.write(data)

            def do_GET(self):
                self._answer(*outer.get(self.path))

            def do_POST(self):
                self._answer(*outer.post(self.path, json.loads(self.rfile.read(int(self.headers["Content-Length"])))))

        self.http = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.http.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.http.server_port}"

    def add(self, name, *, size=4 * GIB, digest="d1", num_ctx=None, longest=131072, loaded=None, really=None,
            on_card=1.0, write_ns=20_000_000, forgets=False, error=None):
        self.models[name] = SimpleNamespace(size=size, digest=digest, num_ctx=num_ctx, longest=longest, loaded=loaded,
                                            really=really, on_card=on_card, write_ns=write_ns, forgets=forgets, error=error)

    def get(self, path):
        rows = self.models.items()
        if self.kind == "ollama" and path == "/api/tags":
            return 200, {"models": [{"name": n, "digest": m.digest, "size": m.size, "details": {}} for n, m in rows]}
        if self.kind == "ollama" and path == "/api/ps":
            return 200, {"models": [{"name": n, "digest": m.digest, "size": m.size + GIB, "context_length": m.loaded,
                                     "size_vram": int((m.size + GIB) * m.on_card)} for n, m in rows if m.loaded]}
        if self.kind == "lm-studio" and path == "/v1/models":
            return 200, {"data": [{"id": n} for n in self.models]}
        if self.plain:
            return 404, {}
        if self.kind == "lm-studio" and path == "/api/v0/models":
            return 200, {"data": [{"id": n, "type": "llm", "state": "loaded" if m.loaded else "not-loaded",
                                   "loaded_context_length": m.loaded, "max_context_length": m.longest} for n, m in rows]}
        if self.kind == "lm-studio" and path == "/api/v1/models":
            return 200, {"models": [{"type": "llm", "key": n, "size_bytes": m.size, "max_context_length": m.longest,
                                     "loaded_instances": [{"id": n, "config": {"context_length": m.loaded}}]
                                     if m.loaded else []} for n, m in rows]}
        return 404, {}

    def post(self, path, body):
        model = self.models[body["model"]]
        if path == "/api/show":
            return 200, {"parameters": f"num_ctx {model.num_ctx}" if model.num_ctx else "",
                         "model_info": {"fake.context_length": model.longest}}
        if self.hold is not None:
            self.hold.wait(20)
        prompt = body["prompt"] if self.kind == "ollama" else body["messages"][0]["content"]
        self.sent.append((path, body, prompt))
        if model.error:
            return 500, {"error": model.error}
        if self.kind == "ollama":
            model.loaded = min(body["options"].get("num_ctx") or model.loaded or 4096, model.longest)
        words = prompt.split()
        room = model.really or model.loaded
        if self.kind == "lm-studio" and len(words) + WORDS_PER_TOKEN_HEAD > room and not model.really:
            return 400, {"error": "the number of tokens is greater than the context length"}
        kept = words[-(room - WORDS_PER_TOKEN_HEAD):]
        text = " ".join(kept)
        said = [text.split(f"The {place} word is ")[1].split(".")[0] for place in ("first", "second")
                if f"The {place} word is " in text]
        reply = "The harbour woke slowly and the boats came in." if "Describe" in text else " and ".join(said)
        if model.forgets and "Describe" not in text:
            reply = "I cannot say."
        read, wrote = len(kept) + WORDS_PER_TOKEN_HEAD, 1 if self._limit(body) == 1 else 60
        if self.kind == "ollama":
            return 200, {"response": reply, "done": True, "prompt_eval_count": read, "eval_count": wrote,
                         "prompt_eval_duration": read * 1_000_000, "eval_duration": wrote * model.write_ns,
                         "load_duration": 2_000_000_000}
        return 200, {"choices": [{"message": {"content": reply}, "finish_reason": "stop"}],
                     "usage": {"prompt_tokens": read, "completion_tokens": wrote}}

    def _limit(self, body):
        return body["options"]["num_predict"] if self.kind == "ollama" else body["max_tokens"]


@pytest.fixture
def box(tmp_path, monkeypatch):
    """The hub's app over a real router, two servers, a fresh settings store and a known computer."""
    from agents import web
    from agents.core.llm.hybrid_router import HybridRouter
    from agents.core.runtime_commands import runtime

    monkeypatch.setattr(settings_db, "DB_PATH", tmp_path / "settings.db")
    monkeypatch.setattr(settings_db, "_initialized", False)
    monkeypatch.setattr(settings_db, "_wal_set", False)
    monkeypatch.setattr(local_fitness, "_path", lambda: tmp_path / "local_model_fitness.json")
    monkeypatch.setattr(local_fitness, "_facts", {})
    monkeypatch.setattr(local_fitness, "MEASURER", local_fitness.Measurer())
    monkeypatch.setattr(local_fitness, "_hardware", {
        "gpu": {"name": "Test Card", "kind": "nvidia", "vram_total_mb": 8192, "measured": True},
        "cpu_threads": 8, "ram_total_gb": 32.0})
    runtime.use_store(runtime.RuntimeChoiceStore(tmp_path / "runtime_choices.json"))
    ollama, lm = Server("ollama"), Server("lm-studio")
    monkeypatch.setenv("JARVIS_OLLAMA_URL", ollama.url)
    monkeypatch.setenv("JARVIS_LM_STUDIO_URL", lm.url)
    local_model_inventory.invalidate_local_model_inventory_cache()
    router = HybridRouter()
    rows = []
    orch = SimpleNamespace(llm_router=router, audit=SimpleNamespace(log=rows.append), agents={})
    monkeypatch.setattr(web, "orch", orch)
    monkeypatch.setattr(web, "ADMIN_TOKEN", "owner-door")
    ollama.add("daily", num_ctx=32768)
    settings_db.put_category("llm", {"backend_type": "ollama", "default_model": "daily"})

    @contextlib.asynccontextmanager
    async def client():
        await router.detect()
        transport = httpx.ASGITransport(app=web.app, client=("127.0.0.1", 5000))
        async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1:8080", headers=ADMIN) as http:
            yield http
        await router.aclose()

    yield SimpleNamespace(client=client, ollama=ollama, lm=lm, router=router, orch=orch, tmp=tmp_path)
    runtime.use_store(None)
    for server in (ollama, lm):
        server.http.shutdown()
        server.http.server_close()
    local_model_inventory.invalidate_local_model_inventory_cache()


async def _measure(http, model, provider="ollama"):
    started = await http.post("/api/models/local/measure", json={"model": model, "provider": provider})
    assert started.status_code == 202, started.text
    for _ in range(1000):
        run = (await http.get("/api/models/local/measure")).json()["run"]
        if run["status"] != "running":
            return run
        await asyncio.sleep(0.01)
    raise AssertionError(run)


async def _row(http, model, provider="ollama"):
    listing = (await http.get("/api/models/local")).json()
    return next(row for row in listing["models"] if (row["id"], row["provider"]) == (model, provider))


async def _switch(http, model, provider="ollama"):
    return await http.post("/api/models/local/switch", json={"model": model, "provider": provider})


async def test_a_model_that_silently_drops_the_start_of_a_long_prompt_is_measured_and_refused(box):
    box.ollama.add("liar", num_ctx=32768, really=9000)
    async with box.client() as http:
        assert (await _row(http, "liar"))["fitness"]["verdict"] == "unknown", "a reported window proves nothing"
        assert (await _measure(http, "liar"))["status"] == "done"
        fit = (await _row(http, "liar"))["fitness"]
        assert fit["context"]["reported"] == 32768 and fit["context"]["result"] == "cut"
        assert 8500 < fit["context"]["measured"] <= 9000, "what works, not half of it"

        refused = await _switch(http, "liar")
        body = refused.json()
        assert refused.status_code == 409 and body["error"] == "local_model_unsafe", body
        assert body["reason"] == "context_not_usable" and "32,768" in body["detail"]
        assert f"{fit['context']['measured']:,} tokens really work" in body["detail"]
    assert box.router.active_model == "daily" and settings_db.get_value("llm", "default_model") == "daily"
    assert all(body["options"]["num_ctx"] == 32768 for path, body, _ in box.ollama.sent if path == "/api/generate")


async def test_a_good_model_is_filled_to_its_window_and_its_memory_and_speed_are_explained(box):
    box.ollama.add("good", num_ctx=32768, size=8 * GIB, on_card=0.5)
    async with box.client() as http:
        assert (await _measure(http, "good"))["status"] == "done"
        fit = (await _row(http, "good"))["fitness"]
        assert (await _switch(http, "good")).json() == {"ok": True, "active": "good", "provider": "ollama"}
    assert fit["verdict"] == "ok" and fit["context"] == {
        "reported": 32768, "measured": 32768, "tried": 32768, "result": "worked"}
    assert max(len(prompt.split()) for *_, prompt in box.ollama.sent) > 32768 * 0.95, "the window was really filled"
    assert fit["speed"] == {"writes": 50.0, "reads": 1000.0, "clock": "server", "load_seconds": 2.0}
    assert fit["memory"] == {"file_bytes": 8 * GIB, "used_bytes": 9 * GIB, "gpu_bytes": 9 * GIB // 2}
    said = " ".join(fit["explanation"])
    assert "9.0 GiB while loaded, of which 1.0 GiB is for the context" in said
    assert "50% is on the graphics card; the rest is in ordinary memory, which is slower" in said
    assert "writes 50 tokens a second (timed by the server): an answer of 200 words takes about 5 s" in said


async def test_a_small_window_and_a_model_larger_than_the_computer_are_refused_without_measuring(box):
    box.ollama.add("small", num_ctx=4096)
    box.ollama.add("short", longest=8192)
    box.ollama.add("huge", size=60 * GIB)
    box.lm.add("tiny-window", loaded=4096)
    async with box.client() as http:
        for name, provider, code, words in (
                ("small", "ollama", "context_below_minimum", "Set llm.ollama_num_ctx to 16384 or more"),
                ("short", "ollama", "context_below_minimum", "Choose a model with a longer context"),
                ("huge", "ollama", "model_too_large", "Choose a smaller model"),
                ("tiny-window", "lm-studio", "context_below_minimum", "Reload it in LM Studio")):
            refused = await _switch(http, name, provider)
            assert refused.status_code == 409 and refused.json()["reason"] == code, (name, refused.text)
            assert words in refused.json()["remedy"]
        # The minimum is the owner's: lowered, the small window may be chosen.
        low = await http.put("/api/admin/settings/llm", json={"values": {"min_context_tokens": 1024}})
        assert low.status_code == 422, "below what any job can run with"
        assert (await http.put("/api/admin/settings/llm", json={"values": {"min_context_tokens": 4096}})).status_code == 200
        assert (await _switch(http, "small")).status_code == 200
        assert (await _switch(http, "huge")).status_code == 409
    assert box.ollama.sent == [] and box.lm.sent == [], "no model was asked anything"


async def test_every_other_way_to_choose_a_local_model_refuses_it_too(box, monkeypatch):
    box.ollama.add("liar", num_ctx=32768, really=9000)
    async with box.client() as http:
        await _measure(http, "liar")
        edits = {"default_model": "liar", "howard_model": "liar", "auxiliary_models": {"review": "liar"}, "local_fallbacks": [
            {"provider": "ollama", "origin": box.ollama.url, "model": "liar"}]}
        before = {key: settings_db.get_value("llm", key) for key in edits}
        for key, value in edits.items():
            for how in ("write", "import"):
                answer = (await http.put("/api/admin/settings/llm", json={"values": {key: value}}) if how == "write"
                          else await http.post("/api/admin/settings/import", json={"settings": {"llm": {key: value}},
                                               "confirm_expensive": True, "acknowledge_training": True}))
                body = answer.json()
                assert answer.status_code == 409 and body["error"] == "local_model_unsafe", (key, how, body)
                assert body["needs"] == [], "there is nothing to confirm"
        dry = (await http.post("/api/admin/settings/import", json={
            "settings": {"llm": {"default_model": "liar"}}, "dry_run": True})).json()
        assert [row["guard"] for row in dry["guards"]] == ["local_fitness"]
        assert {key: settings_db.get_value("llm", key) for key in edits} == before

        # The two reviewed editors of the console, which write under the settings lock.
        from agents import web
        monkeypatch.setattr(web.app.state, "runtime_profile", ("default", "default"), raising=False)
        for path, more in (("task-models", {"task": "review", "model": "liar"}),
                                ("local-fallbacks", {"rows": edits["local_fallbacks"], "acknowledge_context": True})):
            shown = (await http.get(f"/api/admin/{path}")).json()
            answer = await http.put(f"/api/admin/{path}", json={"revision": shown["revision"], **more})
            assert (answer.status_code, answer.json()["error"]) == (409, "local_model_unsafe"), answer.text
        assert {key: settings_db.get_value("llm", key) for key in edits} == before

        # A chat's /model and an agent's own model go through one chooser.
        from agents.core.runtime_commands import choose_model, runtime
        with pytest.raises(runtime.RuntimeChoiceError, match="liar is not safe to choose.*Nothing changed"):
            await choose_model(box.orch, "ollama:liar", "session")
        assert await choose_model(box.orch, "ollama:daily", "session") == {"provider": "ollama", "model": "daily"}

        # A job's pin, with the provider named or not.
        from agents.core.routers.jobs import _guard_pin
        flags = SimpleNamespace(confirm_expensive=True, acknowledge_training=True)
        for pin in ({"model": "liar", "provider": "ollama"}, {"model": "liar"}):
            assert (await _guard_pin(pin, flags)).status_code == 409
        assert await _guard_pin({"model": "daily", "provider": "ollama"}, flags) is None

        # A sub-agent's model, and a background task's: it needs less context, not a false one.
        box.orch.subagents = SimpleNamespace()              # refused before one is started
        spawned = await http.post("/api/subagents/spawn", json={"task": "x", "model": "liar"})
        assert spawned.status_code == 409 and spawned.json()["error"] == "local_model_unsafe", spawned.text
        box.ollama.add("small", num_ctx=4096)
        local_model_inventory.invalidate_local_model_inventory_cache()
        assert (await http.put("/api/admin/settings/llm", json={"values": {"auxiliary_models": {"review": "small"}}})
                ).status_code == 200


async def test_a_board_task_cannot_be_given_an_unsafe_model_in_the_console_by_a_command_or_by_an_agent(box, monkeypatch):
    from agents.core.kanban import cli, tools
    from agents.core.kanban.context import KanbanContext, kanban_scope
    from agents.core.routers import kanban

    box.orch.get_setting = lambda key, default=None: True if key == "llm.kanban" else default
    for module in (kanban, cli):
        monkeypatch.setattr(module, "data_path", lambda name: box.tmp / name)
    box.ollama.add("liar", num_ctx=32768, really=9000)
    async with box.client() as http:
        await _measure(http, "liar")

        async def models():
            board = (await http.get("/api/kanban/board")).json()
            return {task["title"]: (task["model_override"], task["status"], task["priority"])
                    for column in board["columns"] for task in column["tasks"]}

        made = await http.post("/api/kanban/tasks", json={"title": "one", "model_override": "daily"})
        assert made.status_code == 200, made.text
        task = made.json()["task"]["id"]
        before = await models()
        pin = {"model_override": "liar"}
        for answer in (
                await http.post("/api/kanban/tasks", json={"title": "two", **pin}),
                await http.post("/api/kanban/tasks", json={"title": "two", **pin, "provider_override": "ollama"}),
                await http.patch(f"/api/kanban/tasks/{task}", json={**pin, "priority": 5, "status": "blocked"}),
                await http.post("/api/kanban/tasks/bulk", json={"ids": [task], **pin, "priority": 5})):
            assert answer.status_code == 409 and "liar is not safe to choose" in answer.json()["detail"], answer.text
        for argv in (["set-model", task, "liar"], ["create", "two", "--model", "liar"]):
            said = (await http.post("/api/kanban/command", json={"argv": argv})).json()
            assert said["reason"] == "local_model_unsafe" and "tokens really work" in json.dumps(said), said
            assert not said["ok"]

        def by_an_agent(model):
            with kanban_scope(KanbanContext(box.tmp / "kanban", "owner", can_mutate=True)):
                return json.loads(tools._handle_create({"title": "three", "assignee": "jarvis", "model": model}))

        assert "liar is not safe to choose" in (await asyncio.to_thread(by_an_agent, "liar"))["error"]
        assert await models() == before, "nothing of a refused change is kept"

        assert (await asyncio.to_thread(by_an_agent, "daily"))["ok"]
        # A task that has the model already can still be edited, and be given a cloud model.
        with monkeypatch.context() as earlier:                    # chosen before it was measured
            earlier.setattr(local_fitness, "judge", lambda *_: None)
            assert (await http.patch(f"/api/kanban/tasks/{task}", json=pin)).status_code == 200
        assert (await http.patch(f"/api/kanban/tasks/{task}", json={**pin, "priority": 7})).status_code == 200
        cloud = {"model_override": "gemini-3.1-pro", "provider_override": "gemini"}
        assert (await http.patch(f"/api/kanban/tasks/{task}", json=cloud)).status_code == 200


async def test_a_committee_cannot_be_given_or_started_with_an_unsafe_local_model(box, monkeypatch):
    from agents.cli.nerva import EXIT_FAILED, EXIT_OK, Context, main
    from agents.core.llm import moa

    monkeypatch.setattr(moa, "data_root", lambda: box.tmp)
    box.ollama.add("liar", num_ctx=32768, really=9000)
    url = "/api/llm/moa/presets/council"

    def terminal(*argv):
        out = io.StringIO()
        code = main(["moa", *argv, "--offline"], context=Context(
            environ={}, out=out, err=out, inp=io.StringIO(), client_factory=lambda _env: pytest.fail("no hub is asked")))
        return code, out.getvalue()

    async with box.client() as http:
        early = {"proposers": ["liar", "claude"], "aggregator": "gemini"}
        assert (await http.put("/api/llm/moa/presets/early", json=early)).status_code == 200, "not measured yet"
        await _measure(http, "liar")
        for spec in ("liar", "local:liar", "ollama:liar"):
            for body in ({"proposers": [spec, "claude"], "aggregator": "gemini"},
                         {"proposers": ["claude", "gemini"], "aggregator": spec}):
                refused = await http.put(url, json=body)
                assert (refused.status_code, refused.json()["error"]) == (409, "local_model_unsafe"), refused.text
                assert "liar is not safe to choose" in refused.json()["detail"]
        code, text = await asyncio.to_thread(terminal, "set", "council", "--proposers", "claude,ollama:liar",
                                             "--aggregator", "gemini")
        assert code == EXIT_FAILED and "liar is not safe to choose" in text, text
        assert [preset.name for preset in moa.list_presets()] == ["early"]

        # One that was saved before the measurement cannot be made the one that answers every chat.
        started = await http.post("/api/llm/moa/active", json={"name": "early"})
        assert (started.status_code, started.json()["error"]) == (409, "local_model_unsafe"), started.text
        code, text = await asyncio.to_thread(terminal, "activate", "early")
        assert code == EXIT_FAILED and "liar is not safe to choose" in text, text
        assert moa.get_active_preset_name() is None
        assert (await http.put("/api/llm/moa/presets/early", json={**early, "timeout_s": 60})).status_code == 200, (
            "a preset that has the model already can still be edited")

        good = {"proposers": ["ollama:daily", "local-deep"], "aggregator": "local"}
        assert (await http.put(url, json=good)).status_code == 200
        assert (await http.post("/api/llm/moa/active", json={"name": "council"})).status_code == 200
        assert (await asyncio.to_thread(terminal, "activate", "council"))[0] == EXIT_OK


async def test_the_terminal_refuses_the_same_choice_with_the_hub_down(box):
    from agents.cli.nerva import EXIT_FAILED, EXIT_OK, Context, main

    box.ollama.add("liar", num_ctx=32768, really=9000)
    async with box.client() as http:
        await _measure(http, "liar")

    def config(*argv):
        out = io.StringIO()
        code = main(["config", *argv], context=Context(environ={}, out=out, err=out, inp=io.StringIO(),
                                                       client_factory=lambda _env: pytest.fail("no hub is asked")))
        return code, out.getvalue()

    code, text = await asyncio.to_thread(config, "set", "llm.default_model", "liar")
    assert code == EXIT_FAILED and "tokens really work" in text and "not changed" in text and "rerun" not in text
    assert settings_db.get_value("llm", "default_model") == "daily"
    code, text = await asyncio.to_thread(config, "set", "llm.ollama_num_ctx", "4096")
    assert code == EXIT_FAILED and "4,096 tokens" in text, text
    # The way out that the refusal names works: a window the server really keeps, measured again.
    settings_db.put_category("llm", {"min_context_tokens": 8192})
    code, text = await asyncio.to_thread(config, "set", "llm.ollama_num_ctx", "8900")
    assert code == EXIT_OK, text
    async with box.client() as http:
        await _measure(http, "liar")
        assert (await _row(http, "liar"))["fitness"]["verdict"] == "ok"
        assert (await _switch(http, "liar")).status_code == 200


async def test_a_measurement_is_stale_once_the_model_the_window_or_the_computer_changes(box, monkeypatch):
    box.ollama.add("liar", num_ctx=32768, really=9000)
    async with box.client() as http:
        await _measure(http, "liar")
        kept = box.ollama.models["liar"]
        for change, back, why in (
                (lambda: setattr(kept, "digest", "d2"), lambda: setattr(kept, "digest", "d1"), "model"),
                (lambda: settings_db.put_category("llm", {"ollama_num_ctx": 65536}),
                 lambda: settings_db.put_category("llm", {"ollama_num_ctx": 0}), "window"),
                (lambda: local_fitness._hardware.update(ram_total_gb=64.0),
                 lambda: local_fitness._hardware.update(ram_total_gb=32.0), "machine")):
            change()
            local_model_inventory.invalidate_local_model_inventory_cache()
            fit = (await _row(http, "liar"))["fitness"]
            assert (fit["verdict"], fit["code"]) == ("unknown", "measurement_stale") and why in fit["stale"], fit
            back()
            local_model_inventory.invalidate_local_model_inventory_cache()
            assert (await _row(http, "liar"))["fitness"]["verdict"] == "unsafe"


async def test_the_model_in_use_is_marked_but_never_blocks_the_owner(box):
    box.ollama.models["daily"].num_ctx = 8192
    async with box.client() as http:
        row = await _row(http, "daily")
        assert row["configured"] and row["fitness"]["verdict"] == "unsafe"
        for values in ({"default_model": "daily", "temperature": 0.4}, {"temperature": 0.5}):
            answer = await http.put("/api/admin/settings/llm", json={"values": values})
            assert answer.status_code == 200, answer.text
        assert (await _switch(http, "daily")).status_code == 200


async def test_lm_studio_is_measured_by_the_clock_and_its_refusals_are_told_apart(box):
    box.lm.add("steady", loaded=32768)
    box.lm.add("overstated", loaded=32768, really=20000)
    async with box.client() as http:
        assert (await _measure(http, "steady", "lm-studio"))["status"] == "done"
        assert (await _measure(http, "overstated", "lm-studio"))["status"] == "done"
        steady = (await _row(http, "steady", "lm-studio"))["fitness"]
        overstated = (await _row(http, "overstated", "lm-studio"))["fitness"]
        assert (await _switch(http, "overstated", "lm-studio")).status_code == 409
    assert steady["verdict"] == "ok" and steady["context"]["measured"] == 32768
    assert steady["speed"]["clock"] == "nerva" and steady["speed"]["writes"] > 0
    assert "does not say what it takes once loaded" in " ".join(steady["explanation"])
    # Another server in LM Studio's place names no window.
    box.lm.plain = True
    box.lm.add("elsewhere", loaded=65536)
    async with box.client() as http:
        assert (await _measure(http, "elsewhere", "lm-studio"))["status"] == "done"
        fit = (await _row(http, "elsewhere", "lm-studio"))["fitness"]
    assert (fit["verdict"], fit["context"]["reported"], fit["context"]["measured"]) == ("ok", None, 16384)

    # A server that names no window is measured to the minimum; a higher minimum needs a new measurement.
    record = next(iter(local_fitness.records().values()))
    record["context"].update(reported=None, measured=16384, tried=16384)
    assert local_fitness.assess(None, record)["verdict"] == "ok"
    assert local_fitness.assess(None, record, floor=32768)["code"] == "measured_below_minimum"
    record["context"].update(measured=6000, result="refused")
    said = local_fitness.assess(None, record)["reason"]
    assert said == "the server refused a prompt of 16,384 tokens: 6,000 tokens really work", "it reported nothing"
    assert overstated["verdict"] == "unsafe", "enough for the minimum, but long conversations would lose their start"
    assert 19000 < overstated["context"]["measured"] <= 20000 and "20" in overstated["remedy"]


async def test_one_measurement_at_a_time_and_a_stopped_one_saves_nothing(box):
    box.ollama.hold = threading.Event()
    async with box.client() as http:
        first = await http.post("/api/models/local/measure", json={"model": "daily", "provider": "ollama"})
        assert first.status_code == 202 and first.json()["run"]["status"] == "running"
        second = await http.post("/api/models/local/measure", json={"model": "daily", "provider": "ollama"})
        assert second.status_code == 409 and second.json()["error"] == "measurement_running"
        for _ in range(500):                                     # until the request is at the server
            if box.router and (await http.get("/api/models/local/measure")).json()["run"]["step"] == "speed":
                break
        stopped = (await http.delete("/api/models/local/measure")).json()
        assert stopped["stopped"] is True and stopped["run"]["status"] == "cancelled"
        box.ollama.hold.set()
        assert (await http.delete("/api/models/local/measure")).json()["stopped"] is False
        assert (await _row(http, "daily"))["fitness"]["code"] == "not_measured"
        box.ollama.hold = None
        assert (await _measure(http, "daily"))["status"] == "done"
        del http.headers["X-Admin-Token"]
        for method in ("GET", "POST", "DELETE"):
            assert (await http.request(method, "/api/models/local/measure", json={})).status_code in (401, 403)


async def test_a_measurement_that_cannot_be_made_says_why_and_is_not_a_verdict(box):
    box.ollama.add("too-big", error="model requires more system memory (70 GiB) than is available (20 GiB)")
    box.ollama.add("forgetful", num_ctx=32768, forgets=True)
    async with box.client() as http:
        gone = await _measure(http, "not-installed")
        assert (gone["status"], gone["code"]) == ("failed", "not_available")
        big = await _measure(http, "too-big")
        assert (big["status"], big["code"]) == ("failed", "not_enough_memory"), big
        assert "70 GiB" not in big["detail"], "the server's own text is not repeated"
        assert (await _row(http, "too-big"))["fitness"]["verdict"] == "unknown"
        # Everything arrived, but the model cannot use it: that is a verdict.
        assert (await _measure(http, "forgetful"))["status"] == "done"
        assert (await _row(http, "forgetful"))["fitness"]["context"]["result"] == "lost"
        assert (await _switch(http, "forgetful")).status_code == 409


async def test_a_window_too_slow_to_fill_is_reported_as_far_as_it_was_filled(box, monkeypatch):
    box.ollama.add("slow", num_ctx=65536)
    real = local_fitness._try_size

    async def slow(client, facts, size, *rest):
        if size > 16384:
            await asyncio.sleep(5)
        return await real(client, facts, size, *rest)

    monkeypatch.setattr(local_fitness, "_try_size", slow)
    monkeypatch.setattr(local_fitness, "CONTEXT_LIMIT_SECONDS", 1.5)
    async with box.client() as http:
        assert (await _measure(http, "slow"))["status"] == "done"
        fit = (await _row(http, "slow"))["fitness"]
    assert (fit["verdict"], fit["code"]) == ("ok", "measured_partly")
    assert fit["context"]["measured"] == 16384 and "ran out of time" in fit["reason"]


async def test_the_terminal_measures_a_model_explains_it_and_is_told_why_a_choice_is_refused(box, monkeypatch):
    from agents.cli import model_picker
    from agents.cli.client import HubError
    from agents.cli.nerva import EXIT_FAILED, EXIT_OK, Context, main

    monkeypatch.setattr(model_picker, "POLL_SECONDS", 0.01)
    box.ollama.add("liar", num_ctx=32768, really=20000)
    box.lm.add("daily", loaded=32768)
    loop = asyncio.get_running_loop()

    async with box.client() as http:
        class Hub:
            base_url = "http://127.0.0.1:8080"

            def request(self, method, path, body=None):
                if path == "/api/status/runtime":
                    return {"profile": "default", "scope": "default"}
                answer = asyncio.run_coroutine_threadsafe(http.request(method, path, json=body), loop).result(30)
                if answer.status_code >= 400:
                    raise HubError(answer.status_code, answer.json().get("detail") or "")
                return answer.json()

            def get(self, path):
                return self.request("GET", path)

        async def nerva(*argv, typed=""):
            out = io.StringIO()
            code = await asyncio.to_thread(main, ["model", *argv], context=Context(
                environ={}, out=out, err=out, inp=io.StringIO(typed), client_factory=lambda _env: Hub()))
            return code, out.getvalue()

        code, text = await nerva("--measure", "daily")
        assert code == EXIT_FAILED and "on both servers" in text
        code, text = await nerva("--measure", "ollama:liar")
        assert code == EXIT_OK, text
        assert "Filling " in text and "Not safe to choose" in text and "Speed: writes 50 tokens" in text
        code, text = await nerva()
        line = next(row for row in text.splitlines() if "ollama  liar" in row)
        assert code == EXIT_OK and "Not safe to choose" in text, text
        code, text = await nerva("--pick", typed=line.split(".")[0].strip() + "\nselect\n")
        assert code == EXIT_FAILED and "liar is not safe to choose" in text and "Set llm.ollama_num_ctx to" in text
        assert "unconfirmed" not in text
    assert settings_db.get_value("llm", "default_model") == "daily"


async def test_a_settings_write_cannot_give_an_unsafe_model_to_an_agent_a_channel_or_a_chat(box):
    box.ollama.add("liar", num_ctx=32768, really=9000)
    liar = {"provider": "ollama", "model": "liar"}
    async with box.client() as http:
        await _measure(http, "liar")
        for key, value in (("agent_overrides", {"friday": liar}), ("agent_overrides", {"friday": {"channels": {"telegram": liar}}}),
                           ("channel_overrides", {"telegram": liar}), ("channel_overrides", {"telegram:42": liar})):
            for answer in (await http.put("/api/admin/settings/llm", json={"values": {key: value}}),
                           await http.post("/api/admin/settings/import", json={"settings": {"llm": {key: value}}})):
                assert (answer.status_code, answer.json().get("error")) == (409, "local_model_unsafe"), (key, answer.text)
            assert settings_db.get_value("llm", key) == {}
        # One that is saved already never stops another change to the same table.
        settings_db.put_category("llm", {"channel_overrides": {"telegram": liar}})
        more = {"telegram": liar, "voice": {"provider": "ollama", "model": "daily"}}
        assert (await http.put("/api/admin/settings/llm", json={"values": {"channel_overrides": more}})).status_code == 200


@pytest.mark.parametrize("backend", ["lm-studio", "auto"])
async def test_the_ollama_window_does_not_refuse_a_model_that_lm_studio_runs(box, backend):
    box.lm.add("good", loaded=32768)
    settings_db.put_category("llm", {"backend_type": backend, "ollama_num_ctx": 8192})
    rows = [{"provider": "lm-studio", "origin": box.lm.url, "model": "good"}]
    async with box.client() as http:
        for values in ({"default_model": "good"}, {"local_fallbacks": rows}):
            answer = await http.put("/api/admin/settings/llm", json={"values": {**values, "ollama_num_ctx": 8192}})
            assert answer.status_code == 200, answer.text


async def test_giving_the_default_name_to_another_server_is_a_choice_too(box):
    box.lm.add("daily", loaded=4096)
    async with box.client() as http:
        for backend in ("lm-studio", "auto"):
            answer = await http.put("/api/admin/settings/llm", json={"values": {"backend_type": backend}})
            assert (answer.status_code, answer.json().get("reason")) == (409, "context_below_minimum"), answer.text
        box.lm.models["daily"].loaded = 32768
        assert (await http.put("/api/admin/settings/llm", json={"values": {"backend_type": "lm-studio"}})).status_code == 200


async def test_a_measurement_that_ran_out_of_time_does_not_make_a_too_large_model_choosable(box, monkeypatch):
    async def endless(*_args):
        await asyncio.sleep(20)

    box.ollama.add("huge", size=60 * GIB, num_ctx=32768)
    monkeypatch.setattr(local_fitness, "_try_size", endless)
    monkeypatch.setattr(local_fitness, "CONTEXT_LIMIT_SECONDS", 0.2)
    async with box.client() as http:
        assert (await _measure(http, "huge"))["status"] == "done"
        assert (await _switch(http, "huge")).json().get("reason") == "model_too_large"


@pytest.mark.parametrize("needs,said,verdict,result", [
    (700, "", "ok", "worked"), (5000, "", "unknown", "unanswered"), (5000, "I will list some boats.", "unsafe", "lost")])
async def test_a_model_that_is_still_thinking_at_its_limit_is_not_said_to_have_lost_the_prompt(
        box, monkeypatch, needs, said, verdict, result):
    real = Server.post

    def thinking(self, path, body):
        code, answer = real(self, path, body)
        limit = body.get("options", {}).get("num_predict", 0)
        if path == "/api/generate" and "first word" in body["prompt"] and limit < needs:
            answer.update(response=said, thinking="Let me see what is asked of me.", eval_count=limit)
        return code, answer

    monkeypatch.setattr(Server, "post", thinking)
    box.ollama.add("thinker", num_ctx=32768)
    async with box.client() as http:
        assert (await _measure(http, "thinker"))["status"] == "done"
        fit = (await _row(http, "thinker"))["fitness"]
    assert (fit["verdict"], fit["context"]["result"]) == (verdict, result), fit


async def test_a_model_that_lm_studio_loads_for_the_measurement_is_filled_to_the_window_it_then_names(box, monkeypatch):
    real = Server.post

    def loads(self, path, body):
        self.models[body["model"]].loaded = self.models[body["model"]].loaded or 32768
        return real(self, path, body)

    monkeypatch.setattr(Server, "post", loads)
    box.lm.add("asleep")
    async with box.client() as http:
        assert (await _measure(http, "asleep", "lm-studio"))["status"] == "done"
        fit = (await _row(http, "asleep", "lm-studio"))["fitness"]
    assert (fit["verdict"], fit["context"]["reported"], fit["context"]["measured"]) == ("ok", 32768, 32768)


async def test_a_model_that_was_measured_here_fits_whatever_the_sum_says(box):
    box.ollama.add("spread", size=60 * GIB, num_ctx=32768)
    async with box.client() as http:
        assert (await _switch(http, "spread")).json()["reason"] == "model_too_large"
        assert (await _measure(http, "spread"))["status"] == "done"
        assert (await _switch(http, "spread")).status_code == 200


def test_every_graphics_card_counts_toward_what_fits(monkeypatch):
    from agents.core import hardware

    monkeypatch.setattr(hardware.shutil, "which", lambda name: name)
    monkeypatch.setattr(hardware, "_run_argv", lambda argv: (0, "Card A, 1, 24000, 0\nCard B, 1, 24000, 0\n"))
    gpu = hardware.detect_gpu(probes=(hardware._probe_nvidia,))
    assert (gpu["vram_total_mb"], gpu["vram_all_cards_mb"]) == (24000, 48000)
    monkeypatch.setattr(local_fitness, "_hardware", {"gpu": gpu, "cpu_threads": 8, "ram_total_gb": 16.0})
    assert local_fitness._too_large("http://127.0.0.1:1", 55 * GIB) is None
    assert local_fitness._too_large("http://127.0.0.1:1", 65 * GIB) is not None
    assert local_fitness._too_large("http://192.168.1.9:1", 65 * GIB) is None, "another computer: unknown here"


@pytest.mark.parametrize("damage", ["{", "[]", '{"records": {"k": {"server": "ollama", "context": {}}}}'])
async def test_a_damaged_record_file_is_no_evidence_and_stops_nothing(box, damage):
    box.ollama.add("other", num_ctx=32768)
    (box.tmp / "local_model_fitness.json").write_text(damage, encoding="utf-8")
    async with box.client() as http:
        assert (await _row(http, "other"))["fitness"]["code"] == "not_measured"
        assert (await http.put("/api/admin/settings/llm", json={"values": {"default_model": "other"}})).status_code == 200
        assert (await _measure(http, "other"))["status"] == "done"
        assert (await _row(http, "other"))["fitness"]["verdict"] == "ok"
