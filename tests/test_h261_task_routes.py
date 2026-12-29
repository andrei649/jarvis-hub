"""H261: the owner sends each background task to the local server they chose for it.

Two servers run on this machine and offer a model under the same name. The choices are saved
through the owner's routes, the router finds its servers as at a real start, and the tasks'
real callers run, so the consent gate, the private request check and the egress ledger run too.
"""
import asyncio
import io
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace

import httpx
import pytest
from fastapi import FastAPI

from agents.cli.nerva import Context, main
from agents.core import commands, managed_scope, settings_db
from agents.core.learning import review_policy
from agents.core.llm import auxiliary_routes, auxiliary_text, egress
from agents.core.llm.base import LMStudioBackend, OllamaBackend, is_backend_failure_reply
from agents.core.llm.hybrid_router import HybridRouter
from agents.core.observability.egress_monitor import EgressMonitor
from agents.core.orchestrator import Orchestrator
from agents.core.routers import admin, multimodal

URL = "/api/admin/task-models"
ROUTES = "/api/model/auxiliary"
LISTS = "/api/admin/local-fallbacks"
SHARED = "shared-model"


class Server:
    """One local model server. ``status`` and ``hold`` decide how it answers."""

    def __init__(self, ollama):
        self.ollama, self.seen, self.status, self.hold = ollama, [], 200, None
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_args):
                pass

            def send(self, status, body):
                data = json.dumps(body).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def do_GET(self):
                self.send(200, {"models": [{"name": SHARED}]} if ollama else {"data": [{"id": SHARED}]})

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                if self.path == "/api/show":
                    return self.send(200, {"parameters": "num_ctx 8192"})
                outer.seen.append((body["model"], body["prompt"] if ollama else body["messages"][-1]["content"]))
                if outer.hold is not None:
                    outer.hold.wait(5)
                answer = ({"response": "from ollama", "done": True} if ollama else
                          {"choices": [{"message": {"content": "from lm studio"}, "finish_reason": "stop"}]})
                self.send(outer.status, answer if outer.status == 200 else {"error": "synthetic"})

        self.http = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.http.daemon_threads = True
        self.origin = f"http://127.0.0.1:{self.http.server_port}"
        self.running = threading.Thread(target=self.http.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
        self.running.start()

    @property
    def prompts(self):
        return [prompt for _, prompt in self.seen]

    def stop(self):
        if self.running is not None:
            self.http.shutdown()
            self.http.server_close()
            self.running.join(timeout=2)
            self.running = None


@pytest.fixture
async def desk(monkeypatch, tmp_path):
    for name in list(auxiliary_text._TASKS.values()):
        monkeypatch.setenv(name[0], "")
    # A cloud that could answer: whatever left for it would be in the egress ledger.
    monkeypatch.setenv("GEMINI_API_KEY", "synthetic-gemini")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "synthetic-anthropic")
    monkeypatch.setattr(settings_db, "DB_PATH", tmp_path / "settings.db")
    monkeypatch.setattr(settings_db, "_initialized", False)
    monkeypatch.setattr(settings_db, "_initialized_for_path", None)
    settings_db.init_db(force=True)
    ledger = EgressMonitor()
    monkeypatch.setattr(egress, "EGRESS_MONITOR", ledger)
    monkeypatch.setattr(auxiliary_routes, "_LAST", {})
    monkeypatch.setattr(auxiliary_routes, "_FAILED", {}, raising=False)
    studio, ollama = Server(False), Server(True)
    monkeypatch.setenv("JARVIS_LM_STUDIO_URL", studio.origin)
    monkeypatch.setenv("JARVIS_OLLAMA_URL", ollama.origin)

    router = HybridRouter()
    await router.detect()
    orch = Orchestrator.__new__(Orchestrator)
    orch.llm_router = router
    orch.get_setting = lambda _key, default=None: default
    monkeypatch.setattr(admin, "get_orch", lambda: orch)
    app = FastAPI()
    app.state.runtime_profile = ("default", "default")
    app.dependency_overrides[admin.admin_guard] = lambda: None
    app.include_router(admin.router)

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://testserver") as http:
        async def view(path=URL, **params):
            answer = await http.get(path, params=params)
            assert answer.status_code == 200, answer.text
            return answer.json()

        async def put(task, model, provider=None):
            body = {"revision": (await view())["revision"], "task": task, "model": model}
            return await http.put(URL, json=body if provider is None else {**body, "provider": provider})

        async def choose(task, model, provider=None):
            answer = await put(task, model, provider)
            assert answer.status_code == 200, answer.text
            return next(row for row in answer.json()["tasks"] if row["task"] == task)

        async def row(task, path=URL):
            return next(item for item in (await view(path))["tasks"] if item["task"] == task)

        async def title(prompt):
            return await orch._session_titler()(system="title", prompt=prompt)

        rig = SimpleNamespace(orch=orch, router=router, studio=studio, ollama=ollama, ledger=ledger, http=http,
                              view=view, put=put, choose=choose, row=row, title=title, review=orch._review_llm)
        try:
            yield rig
        finally:
            await router.aclose()
            studio.stop()
            ollama.stop()


async def test_two_tasks_use_two_servers_that_share_one_model_name(desk):
    title = await desk.choose("session_title", SHARED, "lm-studio")
    review = await desk.choose("review", SHARED, "ollama")
    assert (title["provider"], title["origin"]) == ("lm-studio", desk.studio.origin)
    assert (review["provider"], review["origin"]) == ("ollama", desk.ollama.origin)

    answers = await asyncio.gather(desk.title("name this chat"), desk.review("private review"))
    assert answers == ["from lm studio", "from ollama"]
    assert desk.studio.seen == [(SHARED, "name this chat")]
    assert desk.ollama.seen == [(f"{SHARED}:latest:local", "private review")]

    # The other way round, without a restart.
    await desk.choose("session_title", SHARED, "ollama")
    await desk.choose("review", SHARED, "lm-studio")
    assert await desk.title("second chat") == "from ollama"
    assert await desk.review("second review") == "from lm studio"
    assert desk.studio.prompts == ["name this chat", "second review"]
    assert desk.ollama.prompts == ["private review", "second chat"]


async def test_a_failed_private_task_names_its_endpoint_and_goes_nowhere_else(desk):
    await desk.choose("session_title", SHARED, "lm-studio")
    await desk.choose("review", SHARED, "ollama")
    assert (await desk.row("review"))["failures"] == []
    desk.ollama.status = 503
    assert is_backend_failure_reply(await desk.review("refused review"))
    first = (await desk.row("review"))["failures"][0]
    assert (first["provider"], first["place"], first["reason"]) == ("ollama", desk.ollama.origin, "HTTP 503")

    desk.ollama.stop()
    before = list(desk.studio.seen)
    assert is_backend_failure_reply(await desk.review("lost review"))
    assert desk.studio.seen == before, "a private review was sent to the other server"
    last = (await desk.row("review"))["failures"][0]
    assert {key: last[key] for key in ("provider", "model", "place", "reason")} == {
        "provider": "ollama", "model": f"{SHARED}:latest:local", "place": desk.ollama.origin,
        "reason": "connection failed"}
    assert last["at"] > 0
    # The panel with every background task shows the same row; the other task is untouched.
    shown = await desk.row("review", ROUTES)
    assert shown["failures"][0] == last
    assert (shown["provider"], shown["base_url"]) == ("ollama", desk.ollama.origin)
    assert await desk.title("still fine") == "from lm studio"
    assert (await desk.row("session_title"))["failures"] == []
    assert desk.router._cloud_available and desk.router._claude_available
    assert desk.ledger.snapshot()["external_egress_total"] == 0
    assert "lost review" not in json.dumps([await desk.view(), await desk.view(ROUTES)])


async def test_a_task_reaches_lm_studio_while_the_chat_stays_on_ollama(desk):
    settings_db.put_category("llm", {"backend_type": "ollama"})
    await desk.router.detect()
    assert type(desk.router.local_backend) is OllamaBackend
    await desk.choose("review", SHARED, "lm-studio")
    assert await desk.review("private review") == "from lm studio"
    assert await desk.review("again") == "from lm studio"
    assert desk.ollama.seen == []
    own = desk.router.task_backend("lm-studio")
    assert type(own) is LMStudioBackend and own is desk.router.task_backend("lm-studio")
    # A new detection replaces the connection, which a run under way may still use; the next run opens its own.
    await desk.router.detect()
    assert not own.client.is_closed and desk.router.task_backend("lm-studio") is not own
    assert await desk.review("after a reconnect") == "from lm studio"
    last = desk.router.task_backend("lm-studio")
    await desk.router.aclose()
    assert last.client.is_closed and own.client.is_closed


async def test_a_server_that_starts_later_is_used_by_the_next_run(desk):
    desk.router._ollama_available = False          # what the last probe found
    await desk.choose("review", SHARED, "ollama")
    assert await desk.review("the server is back") == "from ollama"
    assert desk.studio.seen == []


async def test_a_chosen_server_that_is_not_on_this_machine_gets_nothing(desk):
    await desk.choose("review", SHARED, "ollama")
    await desk.choose("session_title", SHARED, "ollama")
    desk.router.ollama_url = "http://192.0.2.7:11434"
    desk.router._ollama_backend.base_url = desk.router.ollama_url
    for task, run in (("review", desk.review), ("session_title", desk.title)):
        with pytest.raises(RuntimeError, match="not on this machine"):
            await run("private")
        failed = (await desk.row(task))["failures"][0]
        assert failed["place"] == "http://192.0.2.7:11434" and "not on this machine" in failed["reason"]
        assert (await desk.row(task))["origin"] is None
    assert desk.studio.seen == [] and desk.ollama.seen == []
    refused = await desk.put("compression", SHARED, "ollama")
    assert refused.status_code == 422 and refused.json()["error"] == "server_not_local"
    servers = {row["provider"]: row["origin"] for row in (await desk.view())["servers"]}
    assert servers == {"lm-studio": desk.studio.origin, "ollama": None}


async def test_a_model_without_a_server_follows_the_chat_as_before(desk):
    chosen = await desk.choose("review", SHARED)
    assert (chosen["provider"], chosen["origin"]) == (None, desk.studio.origin)
    assert settings_db.get_value("llm", "auxiliary_models") == {"review": SHARED}
    assert await desk.review("one") == "from lm studio"
    settings_db.put_category("llm", {"backend_type": "ollama"})
    await desk.router.detect()
    assert await desk.review("two") == "from ollama"
    await desk.choose("review", SHARED, "lm-studio")
    assert (await desk.choose("review", None))["source"] == "active model"
    assert settings_db.get_value("llm", "auxiliary_models") == {}
    assert await desk.review("three") == "from ollama"


async def test_an_administrator_or_the_environment_decides_before_the_profile(desk, monkeypatch):
    await desk.choose("review", "mine", "ollama")
    monkeypatch.setenv("JARVIS_AUX_REVIEW_MODEL", "from-launch")
    assert await desk.review("launch") == "from lm studio" and desk.studio.seen[-1][0] == "from-launch"
    row = await desk.row("review")
    assert (row["source"], row["provider"], row["origin"]) == ("environment", None, desk.studio.origin)
    original = managed_scope.setting_pin
    monkeypatch.setattr(managed_scope, "setting_pin", lambda cat, key, current=None:
                        ({"review": {"provider": "ollama", "model": "theirs"}}, "policy")
                        if (cat, key) == ("llm", "auxiliary_models") else original(cat, key, current))
    assert await desk.review("policy") == "from ollama" and desk.ollama.seen[-1][0] == "theirs:latest:local"
    assert (await desk.put("review", SHARED, "lm-studio")).status_code == 409


async def test_a_stopped_run_names_the_server_that_did_not_answer(desk):
    await desk.choose("review", SHARED, "ollama")
    desk.ollama.hold = threading.Event()
    try:
        with pytest.raises(TimeoutError):
            await asyncio.wait_for(desk.review("slow"), 0.3)
    finally:
        desk.ollama.hold.set()
    failed = (await desk.row("review"))["failures"][0]
    assert (failed["place"], failed["reason"]) == (desk.ollama.origin, "stopped before it answered")
    assert desk.studio.seen == []


async def test_no_local_server_at_all_is_said_as_such(desk):
    settings_db.put_category("llm", {"backend_type": "ollama"})
    desk.ollama.stop()
    await desk.router.detect()
    with pytest.raises(RuntimeError):
        await desk.review("private")
    failed = (await desk.row("review"))["failures"][0]
    assert failed["place"] == "" and failed["reason"] == "no local model server is connected"


async def test_image_reading_that_fails_names_its_endpoint_beside_the_text_tasks(desk, monkeypatch):
    for name in ("JARVIS_ROLE_VISION_PROVIDER", "JARVIS_ROLE_VISION_MODEL", "JARVIS_ROLE_VISION_BASE_URL",
                 "JARVIS_VLM_PRESET", "JARVIS_VLM_KEY"):
        monkeypatch.setenv(name, "")
    monkeypatch.setenv("JARVIS_VLM_BACKEND", "lmstudio")
    monkeypatch.setenv("JARVIS_VLM_MODEL", "sees")
    monkeypatch.setenv("JARVIS_VLM_URL", f"{desk.studio.origin}/v1")
    app = FastAPI()
    app.dependency_overrides[multimodal.user_guard] = lambda: None
    app.include_router(multimodal.router)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://testserver") as http:
        async def look():
            return await http.post("/api/vlm/describe", json={"prompt": "private picture"})

        assert (await look()).status_code == 200
        assert (await desk.row("vision", ROUTES))["failures"] == []
        desk.studio.status = 503
        assert (await look()).status_code == 502
        desk.studio.stop()
        assert (await look()).status_code == 502
    shown = (await desk.row("vision", ROUTES))["failures"]
    assert [(row["model"], row["place"], row["reason"]) for row in shown] == [
        ("sees", desk.studio.origin, "connection failed")]
    assert "private picture" not in json.dumps(shown) and desk.ollama.seen == []


async def test_a_server_the_hub_has_not_connected_to_is_named_with_its_address(desk):
    await desk.choose("review", SHARED, "ollama")
    held, desk.router._ollama_backend = desk.router._ollama_backend, None     # as while the hub looks for its servers
    try:
        with pytest.raises(RuntimeError, match="no connection to Ollama"):
            await desk.review("private")
    finally:
        desk.router._ollama_backend = held
    assert (await desk.row("review"))["failures"][0]["place"] == desk.ollama.origin
    assert desk.studio.seen == []


async def test_a_repeated_failure_is_one_row_and_one_warning(desk, caplog):
    await desk.choose("review", SHARED, "ollama")
    desk.ollama.status = 500
    with caplog.at_level("WARNING", logger="jarvis.llm.auxiliary_routes"):
        for _ in range(3):
            await desk.review("private words")
    assert len((await desk.row("review"))["failures"]) == 1
    said = [record.getMessage() for record in caplog.records if "review" in record.getMessage()]
    assert len(said) == 1 and desk.ollama.origin in said[0] and "private words" not in said[0]


async def test_a_value_that_is_not_a_model_name_is_not_repeated(desk, monkeypatch, caplog):
    leaked = "sk-" + "a1B2" * 12
    monkeypatch.setenv("JARVIS_AUX_REVIEW_MODEL", leaked)
    desk.studio.status = 500
    await desk.review("private")
    row = auxiliary_routes.last_failures("review")[0]
    assert (row["model"], row["place"]) == ("", desk.studio.origin)
    assert not any(leaked in record.getMessage() for record in caplog.records if "background task" in record.getMessage())


async def test_what_the_review_replays_is_measured_on_its_own_server(desk):
    await desk.choose("review", SHARED, "lm-studio")
    assert desk.router.active_model == SHARED
    assert review_policy.replay_mode(desk.router) == "full"
    await desk.choose("review", SHARED, "ollama")
    assert review_policy.replay_mode(desk.router) == "digest", "another server has not read this conversation"
    desk.router.task_backend("ollama")._context_windows[SHARED] = 9000
    small = review_policy.replay_budget(desk.router, 512)
    desk.router.task_backend("ollama")._context_windows[SHARED] = 64000
    assert review_policy.replay_budget(desk.router, 512) > small


async def test_a_new_skill_needs_only_the_server_of_its_own_steps(desk, monkeypatch):
    from agents.core.routers import acquisition

    monkeypatch.setenv("SEARXNG_URL", "")
    monkeypatch.setattr(acquisition, "get_orch", lambda: desk.orch)
    settings_db.put_category("llm", {"backend_type": "ollama"})
    desk.ollama.stop()
    await desk.router.detect()

    def refusal():
        return acquisition._drive_seams()[2].body.decode()

    assert "local_llm_required" in refusal()
    await desk.choose("acquisition_draft", SHARED, "lm-studio")
    assert "local_llm_required" in refusal(), "the second step still has no server"
    await desk.choose("acquisition_capability", SHARED, "lm-studio")
    assert "searxng_backend_required" in refusal()


async def test_the_side_question_uses_its_own_server_and_tells_the_owner_which_one_failed(desk, monkeypatch):
    await desk.choose("oneshot", SHARED, "ollama")
    budget = await auxiliary_text.resolve_btw_fork_budget(desk.router)
    assert budget == auxiliary_text.btw_fork_budget_chars(desk.router, window=8192)
    turns = [{"role": "user", "content": "hello"}, {"role": "assistant", "content": "hi"}]

    async def history(*_args, **_kw):
        return turns

    memory = SimpleNamespace(get_history=history, history=history, conversation=SimpleNamespace(
        get_history=history, history=history))
    orch = SimpleNamespace(llm_router=desk.router, session_id="s", memory=memory, on_shared_session=lambda: False)

    async def ask(admin_):
        principal = commands.Principal(channel="web", sender="someone", admin=admin_)
        return await commands._btw(commands.CommandContext(orch=orch, principal=principal, name="btw",
                                                           args="what did I say?"))

    assert await ask(True) == "from ollama"
    assert desk.studio.seen == []
    desk.ollama.stop()
    said = await ask(True)
    assert said.startswith(commands._BTW_NO_MODEL) and desk.ollama.origin in said and "connection failed" in said
    assert await ask(False) == commands._BTW_NO_MODEL, "a guest is not told this machine's addresses"
    # A question that was never sent does not repeat an older failure.
    monkeypatch.setenv("JARVIS_AUX_ONESHOT_MODEL", "bad\nname")
    assert await ask(True) == commands._BTW_NO_MODEL


async def test_the_fallback_list_starts_from_the_server_of_the_task(desk):
    await desk.choose("review", SHARED, "ollama")
    listed = await desk.view(LISTS, task="review")
    assert (listed["provider"], listed["origin"], listed["primary"]) == ("ollama", desk.ollama.origin, SHARED)
    rows = [{"provider": "ollama", "origin": desk.ollama.origin, "model": "second"}]
    saved = await desk.http.put(LISTS, params={"task": "review"}, json={
        "revision": listed["revision"], "rows": rows, "acknowledge_context": True})
    assert saved.status_code == 200, saved.text
    # A row on the other server is one the owner wrote down; it is asked only after the choice.
    rows.append({"provider": "lm-studio", "origin": desk.studio.origin, "model": SHARED})
    settings_db.put_category("llm", {"auxiliary_fallbacks": {"review": rows}})
    desk.ollama.stop()
    assert await desk.review("private") == "from lm studio"
    failures = (await desk.row("review"))["failures"]
    assert [(row["model"], row["place"]) for row in failures] == [
        ("second:latest:local", desk.ollama.origin), (f"{SHARED}:latest:local", desk.ollama.origin)]


async def test_a_fallback_row_on_the_chosen_server_is_reachable_when_the_chat_is_not_on_it(desk):
    settings_db.put_category("llm", {"backend_type": "ollama"})
    await desk.router.detect()
    await desk.choose("session_title", SHARED, "lm-studio")
    settings_db.put_category("llm", {"auxiliary_fallbacks": {"session_title": [
        {"provider": "lm-studio", "origin": desk.studio.origin, "model": "second"}]}})
    assert (await desk.view(LISTS, task="session_title"))["notes"] == [""]
    desk.studio.status = 503
    assert is_backend_failure_reply(await desk.title("chat"))
    assert [model for model, _ in desk.studio.seen] == [SHARED, "second"]
    assert desk.ollama.seen == []


@pytest.mark.parametrize("value", [
    {"provider": "anthropic", "model": "claude"}, {"provider": "ollama"}, {"provider": "ollama", "model": ""},
    {"provider": "ollama", "model": "x" * 257}, {"provider": "ollama", "model": "m", "base_url": "http://192.0.2.7"},
    {"provider": ["ollama"], "model": "m"}, {"provider": "OLLAMA", "model": "m"}, {"provider": "ollama", "model": 3},
])
async def test_only_a_local_server_and_a_model_can_be_named(desk, value):
    assert settings_db.validate_category("llm", {"auxiliary_models": {"review": value}})
    if "base_url" not in value and value.get("model"):
        view = await desk.view()
        answer = await desk.http.put(URL, json={"revision": view["revision"], "task": "review", **value})
        assert answer.status_code == 422
    assert settings_db.get_value("llm", "auxiliary_models") == {}


def terminal(*args, typed=""):
    out, err = io.StringIO(), io.StringIO()
    code = main(list(args), context=Context(environ={"PYTHON_DOTENV_DISABLED": "1"}, out=out, err=err, inp=io.StringIO(typed)))
    return code, out.getvalue(), err.getvalue()


async def test_the_terminal_chooses_and_shows_the_server_of_a_task(desk, monkeypatch):
    monkeypatch.setattr("agents.core.llm.local_fitness.prepare_sync", lambda *_a, **_kw: None)
    key = "llm.auxiliary_models.review"
    code, _, err = terminal("config", "set", key, '{"provider": "ollama", "model": "123"}')
    assert code == 0, err
    assert settings_db.get_value("llm", "auxiliary_models") == {"review": {"provider": "ollama", "model": "123"}}
    code, out, _ = terminal("config", "task-models")
    assert code == 0 and "123 on Ollama (profile)" in out
    listed = json.loads(terminal("config", "task-models", "--json")[1])
    assert next(row for row in listed if row["task"] == "review")["provider"] == "ollama"
    assert await desk.review("private") == "from ollama"

    assert terminal("config", "task-models", "--edit", typed="1\ntitle\nlm-studio\n")[0] == 0
    assert terminal("config", "task-models", "--edit", typed="2\nplain\n\n")[0] == 0
    code, _, err = terminal("config", "task-models", "--edit", typed="4\nplain\nopenai\n")
    assert code != 0 and "lm-studio" in err
    assert settings_db.get_value("llm", "auxiliary_models") == {
        "review": {"provider": "ollama", "model": "123"}, "session_title": {"provider": "lm-studio", "model": "title"},
        "query_rewrite": "plain"}
    assert terminal("config", "set", key, '{"provider": "openai", "model": "x"}')[0] != 0
    assert terminal("config", "unset", key)[0] == 0
    assert "review" not in settings_db.get_value("llm", "auxiliary_models")
