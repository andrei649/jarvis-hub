"""H357: each family of providers that Nerva has does its work through its registry, and through nothing else.

For every family the registry's entry is replaced by one that writes down what it is asked, and the work is asked
for where a person or an agent asks for it: a tool call, a route, an approved card, a turn. A name nobody has and
a provider that is not set up are refused by name, and nobody else is asked in their place.
"""
from __future__ import annotations

import argparse
import asyncio
import base64
import io
import json
import re
import shutil
import stat
from pathlib import Path

import pytest

from agents.cli import backends_cmd, nerva
from agents.core import browser_providers, context_engines, provider_families, settings_db
from agents.core.cloud_image_runtime import PROVIDER_NAMES
from agents.core.creative import video_providers
from agents.core.media_backends import registry as pictures
from agents.core.media_providers import PROVIDER_KINDS, ProviderRegistry
from agents.core.memory import provider_check, providers
from agents.core.memory.manager import MemoryManager
from agents.core.memory.store import InMemoryVectorStore
from agents.core.plugins import web_providers
from agents.core.voice import provider_registry as speech
from agents.core.voice import voice_capability
from tests.support.attached_browser import Controller, browser_hub
from tests.test_h379_background_routes import hub as turns  # noqa: F401
from tests.test_h379_background_routes import store  # noqa: F401
from tests.test_h443_review_loop import hub as recall_hub  # noqa: F401
from tests.test_h517_third_party_backends import FIXTURES, OWNER, PATH, booted, choose, hub  # noqa: F401
from tests.test_h613_piper_command_voice import _py

FAMILIES = "/api/admin/backends"
GUIDE = Path(__file__).resolve().parents[1] / "docs" / "PROVIDER_FAMILIES.md"


def families(hub):  # noqa: F811
    return {row["family"]: row for row in hub.call("GET", FAMILIES)["families"]}


def in_use(row):
    return [one["name"] for one in row["providers"] if one["in_use"]]


# ── search memory ────────────────────────────────────────────────────────────────


class KeepsNotes(providers.Provider):
    """A store of its own that writes down what it is asked."""

    def __init__(self, name):
        super().__init__(name, "a list in this test", keeps=True)
        object.__setattr__(self, "asked", [])

    def open(self, manager):
        asked = self.asked

        class Store(InMemoryVectorStore):
            def add(self, record_id, vector, metadata=None):
                asked.append(("add", metadata["text"]))
                return super().add(record_id, vector, metadata)

            def search(self, query, k=5):
                asked.append(("search", k))
                return super().search(query, k)

        asked.append(("open", self.name))
        return Store(dimension=manager._get_embedder().dimension if hasattr(manager._get_embedder(), "dimension") else 768)


@pytest.fixture
def recall(recall_hub, monkeypatch):  # noqa: F811
    """A hub whose search memory is opened again by ``start``, as a restart does."""
    monkeypatch.setenv("EMBED_BACKEND", "hash")
    monkeypatch.setenv("EMBED_CACHE_DIR", str(recall_hub.tmp / "embeddings"))
    monkeypatch.setenv("VECTOR_BACKEND", "")
    monkeypatch.delenv("VECTOR_DIMENSION", raising=False)

    def start():
        recall_hub.orch.memory = MemoryManager(graph_backend="memory")
        return recall_hub.orch.memory

    recall_hub.start = start
    return recall_hub


def test_search_memory_keeps_and_finds_through_the_store_of_that_name(recall, monkeypatch):
    mine = KeepsNotes("qdrant")
    monkeypatch.setattr(providers, "PROVIDERS", ProviderRegistry((mine,)))
    monkeypatch.setenv("VECTOR_BACKEND", "qdrant")
    recall.start()
    kept = recall.client.post("/api/memory/remember", json={"text": "The spare key is with Ana"})
    assert kept.status_code == 200, kept.text
    found = recall.client.get("/api/memory/search", params={"q": "The spare key is with Ana"}).json()["results"]
    assert any(hit["payload"]["metadata"]["text"] == "The spare key is with Ana" for hit in found if "vector" in hit["sources"])
    assert mine.asked[:2] == [("open", "qdrant"), ("add", "The spare key is with Ana")] and mine.asked[-1][0] == "search"


def test_a_store_nobody_has_leaves_search_memory_off_and_the_memory_page_says_why(recall, monkeypatch):
    opened = []
    for kind in (providers.SqliteProvider, providers.HubMemoryProvider, providers.QdrantProvider):
        monkeypatch.setattr(kind, "open", lambda self, manager: opened.append(self.name))
    monkeypatch.setenv("VECTOR_BACKEND", "chroma")
    memory = recall.start()
    assert memory.vector_backend == "off" and opened == []
    said = recall.client.get("/api/memory").json()["vector_problem"]
    assert "'chroma'" in said and "sqlite" in said and "search memory is off" in said
    assert provider_families._memory(recall.orch, {})["problem"] == said
    monkeypatch.setenv("VECTOR_BACKEND", "off")                # switched off on purpose is no problem
    assert recall.start().vector_problem() is None


def test_a_store_on_another_computer_is_not_ready_before_the_owner_agreed_to_its_address(recall, monkeypatch):
    monkeypatch.setenv("QDRANT_URL", "http://nas.example:6333")
    recall.start()
    row = {one["name"]: one for one in provider_families._memory(recall.orch, {})["providers"]}
    assert row["qdrant"]["ready"] is False and "nas.example:6333" in row["qdrant"]["reason"]
    assert row["qdrant"]["place"] == "a Qdrant service at nas.example:6333"
    assert [name for name, one in row.items() if one["in_use"]] == ["sqlite"]


def test_a_store_that_could_not_be_opened_is_named_with_what_is_missing(recall, monkeypatch):
    monkeypatch.setenv("VECTOR_BACKEND", "sqlite")
    monkeypatch.setenv("EMBED_BACKEND", "nonsense")
    assert recall.start().vector_backend is None
    row = provider_families._memory(recall.orch, {})
    assert row["chosen"] == "sqlite" and in_use(row) == []
    assert "'sqlite' could not be opened" in row["problem"] and "nothing is stored or found" in row["problem"]
    assert "EMBED_BACKEND" in next(one for one in row["providers"] if one["name"] == "sqlite")["reason"]


def test_every_list_of_stores_is_the_one_of_the_registry():
    names = [one.name for one in providers.PROVIDERS.list("memory")]
    setting = next(row for row in settings_db.DEFAULTS if (row["category"], row["key"]) == ("memory", "vector_backend"))
    assert sorted(setting["opts"]) == sorted(["environment", *names, "off"]) == sorted(provider_check.CHOICES)
    tree = nerva.build_parser()

    def choices(*words):
        at = tree
        for word in words:
            at = next(a for a in at._actions if isinstance(a, argparse._SubParsersAction)).choices[word]
        return next(a.choices for a in at._actions if a.dest in ("choice", "to"))

    assert sorted(choices("memory", "provider")) == sorted(provider_check.CHOICES)
    keeps = sorted(one.name for one in providers.PROVIDERS.list("memory") if one.keeps)
    assert sorted(choices("memory", "move")) == keeps == sorted(provider_check.KEPT)
    from agents.core.routers.memory_kg import MemoryMoveBody

    assert sorted(MemoryMoveBody.model_json_schema()["properties"]["provider"]["enum"]) == keeps


# ── web search ───────────────────────────────────────────────────────────────────


class Finder(web_providers.SearchProvider):
    name, tier = "finder", web_providers.TIER_FREE

    def __init__(self, ready=True):
        self.ready, self.asked = ready, []

    def configured(self, plugin):
        return self.ready

    async def search(self, client, plugin, query, max_results):
        self.asked.append((query, max_results, type(client).__name__))
        return [{"title": "Tides", "url": "https://example.org/tides", "snippet": "06:12"}]


@pytest.fixture
def finder():
    made = Finder()
    web_providers.register_search_provider(made)
    yield made
    web_providers.unregister_search_provider("finder")


def test_a_search_is_done_by_the_registered_backend_of_that_name_or_by_nobody(hub, finder, monkeypatch):  # noqa: F811
    monkeypatch.setenv("JARVIS_WEB_BACKEND", "finder")
    found = hub.tool("web_search", query="high water", max_results=2)["result"]
    assert found["provider"] == "finder" and finder.asked == [("high water", 2, "PluginHTTPClient")]
    assert in_use(families(hub)["web"]) == ["finder"]

    finder.ready = False
    assert hub.tool("web_search", query="low water")["result"]["detail"] == "backend_not_configured"
    monkeypatch.setenv("JARVIS_WEB_BACKEND", "nowhere")
    assert hub.tool("web_search", query="ebb")["result"]["detail"] == "unknown_backend"
    row = families(hub)["web"]
    assert "'nowhere'" in row["problem"] and "nothing is searched" in row["problem"] and in_use(row) == []
    assert len(finder.asked) == 1


# ── pictures and videos ──────────────────────────────────────────────────────────


def test_a_picture_is_made_by_the_registered_backend_only_after_the_yes(hub, monkeypatch):  # noqa: F811
    asked = []

    class Recording(pictures.OpenAIImageProvider):
        async def generate(self, config, prompt, options, *, guard, backend_factories):
            asked.append((self.kind, self.name, prompt))
            return await super().generate(config, prompt, options, guard=guard, backend_factories=backend_factories)

    monkeypatch.setattr(pictures, "OpenAIImageProvider", Recording)
    hub.register("image")
    body = {"kind": "image", "prompt": "a red kite", "width": 64, "height": 64}
    refused = hub.client.post("/api/media/generate", headers=OWNER, json={**body, "backend": "nowhere"})
    assert refused.status_code >= 400 and "backend_not_configured" in refused.text, refused.text
    no, yes = (hub.client.post("/api/media/generate", headers=OWNER, json={**body, "prompt": prompt}).json()["task_id"]
               for prompt in ("never", "a red kite"))
    hub.call("POST", f"/autonomy/tasks/{no}/decision", {"action": "reject"})
    assert asked == [] and hub.requests() == []
    done = hub.say_yes(yes)
    assert done.result["status"] == "ok", done.result
    assert asked == [("image", "elsewhere", "a red kite")] and len(hub.requests()) == 1
    row = {one["name"]: one for one in families(hub)["image"]["providers"]}
    assert row["elsewhere"]["source"] == "yours" and set(PROVIDER_NAMES.values()) < set(row)
    assert row["fal"]["ready"] is False and row["fal"]["place"] == "fal.run"


def test_a_video_is_made_by_the_registered_provider_only_after_the_yes(hub, monkeypatch):  # noqa: F811
    asked = []

    def generate(self, prompt, **options):
        asked.append((self.name, prompt))
        film = b"\0\0\0\x18ftypmp42\0\0\0\0mp42isom" + b"\0" * 64
        return {"success": True, "video": "data:video/mp4;base64," + base64.b64encode(film).decode()}

    monkeypatch.setattr(type(video_providers.registry().get_provider("fal")), "generate", generate)
    monkeypatch.setenv("JARVIS_VIDEO_PROVIDER", "fal")
    monkeypatch.setenv("FAL_KEY", "")
    refused = hub.tool("video_generate", prompt="a kite")                       # chosen, and without its key
    assert refused["ok"] is False and "task_id" not in refused, refused
    assert next(one for one in families(hub)["video"]["providers"] if one["name"] == "fal")["ready"] is False

    monkeypatch.setenv("FAL_KEY", "h357-fixture")
    no, yes = (hub.tool("video_generate", prompt=prompt)["task_id"] for prompt in ("never", "a kite"))
    hub.call("POST", f"/autonomy/tasks/{no}/decision", {"action": "reject"})
    assert asked == []
    done = hub.say_yes(yes)
    assert done.result["status"] == "ok" and asked == [("fal", "a kite")], done.result

    monkeypatch.setenv("JARVIS_VIDEO_PROVIDER", "nowhere")
    refused = hub.tool("video_generate", prompt="a kite")
    assert refused["ok"] is False and "task_id" not in refused, refused
    row = families(hub)["video"]
    assert "'nowhere'" in row["problem"] and in_use(row) == [] and len(asked) == 1


# ── speech ───────────────────────────────────────────────────────────────────────


def test_speech_goes_to_the_registered_program_of_that_name_or_to_nobody(hub, monkeypatch):  # noqa: F811
    import core.voice.provider_registry as as_the_hub_imports_it

    asked = []
    say, hear = speech.CommandProvider.synthesize, speech.CommandProvider.hear

    async def synthesize(self, text, *args, **more):
        asked.append((self.kind, self.name, text))
        return await say(self, text, *args, **more)

    async def listen(self, audio, *args, **more):
        asked.append((self.kind, self.name, len(audio)))
        return await hear(self, audio, *args, **more)

    for module in (speech, as_the_hub_imports_it):
        monkeypatch.setattr(module.CommandProvider, "synthesize", synthesize)
        monkeypatch.setattr(module.CommandProvider, "hear", listen)
    program = hub.home / "speech-h357.py"
    shutil.copyfile(FIXTURES / "speech.py", program)
    program.chmod(stat.S_IRUSR | stat.S_IWUSR | stat.S_IRGRP | stat.S_IROTH)
    for side, words in (("tts", ["--say", "{text_file}", "--to", "{output}"]), ("stt", ["--hear", "{audio}"])):
        card = hub.call("POST", "/api/admin/voice/commands", {
            "side": side, "provider_id": "parrot", "argv": [_py(), str(program), *words],
            **({"voice_capability": "stock"} if side == "tts" else {})}, status=202)
        assert hub.say_yes(card["pending"]).result["status"] == "ok"

    def speak(voice):
        return hub.client.post("/tts", headers=OWNER, json={"text": "good morning", "voice": voice, "lang": "en"})

    def listen_with(name):
        hub.call("PUT", "/api/admin/settings/voice", {"values": {"stt_engine": "command", "stt_command_provider": name}})
        return hub.client.post("/api/voice/stt?lang=en", headers=OWNER, content=b"RIFF" + b"\0" * 96)

    try:
        assert speak("provider:parrot").content[:4] == b"RIFF"
        assert listen_with("parrot").json()["text"] == "heard 100 bytes elsewhere"
        assert asked == [("tts", "parrot", "good morning"), ("stt", "parrot", 100)]
        row = families(hub)["stt"]
        assert in_use(row) == ["parrot"] and row["problem"] == ""
        assert speak("provider:nobody").status_code >= 400
        assert not (listen_with("nobody").json().get("text") or "").startswith("heard")
        row = families(hub)["stt"]
        assert "'nobody'" in row["problem"] and in_use(row) == [] and len(asked) == 2
    finally:
        hub.call("PUT", "/api/admin/settings/voice", {"values": {"stt_engine": "auto", "stt_command_provider": ""}})


def test_a_chosen_voice_that_is_not_heard_is_named_with_the_reason(hub):  # noqa: F811
    def spoken_with(voice):
        hub.call("PUT", "/api/admin/settings/voice", {"values": {"tts_voice": voice}})
        return families(hub)["tts"]

    try:
        for voice in ("provider:nobody", "a-voice-nobody-has", "elevenlabs"):       # gone, unknown, without a consent
            row = spoken_with(voice)
            assert row["chosen"] == voice and voice in row["problem"], row
            assert in_use(row) == [], "another voice would read the reply, or none"
        assert spoken_with("en-US-GuyNeural")["problem"] == ""
    finally:
        assert spoken_with("auto")["problem"] == ""


@pytest.mark.parametrize(("mode", "whisper", "named", "does_it"), [
    ("auto", True, "", ["whisper"]), ("auto", True, "parrot", ["whisper"]), ("whisper", True, "parrot", ["whisper"]),
    ("auto", False, "", ["command"]), ("auto", False, "parrot", ["parrot"]), ("command", True, "parrot", ["parrot"])])
def test_the_list_names_the_one_that_writes_speech_down(monkeypatch, mode, whisper, named, does_it):
    from agents.core.routers import media_backends, voice
    from agents.core.voice import local_providers

    monkeypatch.setattr(local_providers, "stt_mode", lambda: mode)
    monkeypatch.setattr(local_providers, "selected_stt_provider", lambda: named or None)
    monkeypatch.setattr(local_providers, "command_status", lambda side: {"configured": True, "ready": True, "reason": ""})
    monkeypatch.setattr(voice, "whisper_load_error", lambda: None)
    monkeypatch.setattr(media_backends, "_speech", lambda side: [{"name": "parrot", "reason": ""}])
    assert in_use(provider_families._heard(None, {"has_whisper": whisper})) == does_it


# ── the browser ──────────────────────────────────────────────────────────────────


class PaperBrowser(browser_providers.BrowserProvider):
    """A browser on paper: it opens nothing and writes down what it is told."""

    def __init__(self, name="paper"):
        self.id, self.asked = name, []

    @property
    def name(self):
        return self.id

    def missing(self):
        return ""

    def driver(self, *, transport, allow_private_urls):
        self.asked.append("driver")
        return _PaperDriver(self.asked)


class _PaperDriver:
    requires_kernel = True
    profile_dir = profile_identity = owned_browser_identity = None

    def __init__(self, asked):
        self.asked, self.bound = asked, set()

    def set_transport(self, transport):
        self.bound.add("transport")

    def set_url_guard(self, guard):
        self.bound.add("url")

    def set_execution_guard(self, guard):
        self.bound.add("approval")

    def set_ownership_observer(self, observer):
        self.bound.add("journal")

    async def navigate(self, *, url):
        assert self.bound == {"transport", "url", "approval", "journal"}, "the runtime binds its guards first"
        self.asked.append(url)
        return {"url": url}

    async def extract(self, *, selector):
        return {"text": "words on paper"}

    async def close(self):
        self.asked.append("closed")


async def test_an_approved_plan_runs_in_the_registered_browser_of_that_name_or_in_none(tmp_path, monkeypatch):
    origin = "http://fixture.browser.test:45678"
    paper, chromium = PaperBrowser(), PaperBrowser("chromium")
    monkeypatch.setattr(browser_providers, "REGISTRY", ProviderRegistry((paper, chromium)))
    monkeypatch.setenv("JARVIS_PLAYWRIGHT_BROWSER", "paper")
    steps = [{"action": "navigate", "url": origin + "/account"}, {"action": "extract", "selector": "#balance"}]
    async with browser_hub(tmp_path, monkeypatch, origin, serve=False) as hub:  # noqa: F811
        asked = await hub.ask(steps)
        assert paper.asked == [], "nothing before the yes"
        result = await asyncio.wait_for(await hub.accept(asked["task_id"]), 10)
        assert result["ok"] is True and "words on paper" in json.dumps(result), result
        assert paper.asked == ["driver", origin + "/account", "closed"]

        # A yes given while one browser was named is not a yes for another.
        asked = await hub.ask(steps)
        monkeypatch.setenv("JARVIS_PLAYWRIGHT_BROWSER", "chromium")
        result = await asyncio.wait_for(await hub.accept(asked["task_id"]), 10)
        assert result.get("ok") is not True, result

        monkeypatch.setenv("JARVIS_PLAYWRIGHT_BROWSER", "netscape")
        asked = await hub.ask(steps)
        result = await asyncio.wait_for(await hub.accept(asked["task_id"]), 10)
        assert result == {"ok": False, "reason": "browser_engine_unsupported"}
        assert len(paper.asked) == 3 and chromium.asked == []

        async with Controller(hub, name="work"):
            row = provider_families._browser(hub.orch, {})
        assert "'netscape'" in row["problem"] and in_use(row) == []
        assert [one["name"] for one in row["providers"] if one["source"] == "yours"] == ["work"]


def test_the_browser_tool_is_not_ready_with_a_browser_nobody_has(monkeypatch):
    from types import SimpleNamespace

    from agents.core.browser_runtime import missing_for_browser

    for name in ("JARVIS_PLAYWRIGHT_HOST", "JARVIS_UNIFIED_ACTION_API", "JARVIS_ACTION_KERNEL"):
        monkeypatch.setenv(name, "1")
    monkeypatch.setenv("JARVIS_BROWSER_ALLOWED_DOMAINS", "example.org")
    monkeypatch.setattr(browser_providers, "REGISTRY", ProviderRegistry((PaperBrowser(),)))
    queue = SimpleNamespace(mediation_mode="enforce")
    for name, code in (("paper", ""), ("netscape", "browser_engine_unsupported")):
        monkeypatch.setenv("JARVIS_PLAYWRIGHT_BROWSER", name)
        assert missing_for_browser(kernel=lambda action: action, queue=queue) == code


# ── long conversations ───────────────────────────────────────────────────────────


async def test_a_turn_asks_the_registered_context_engine_of_that_name(turns, monkeypatch):  # noqa: F811
    asked = []

    class Recording(context_engines.Recent):
        def select(self, window, saved, budget):
            asked.append((self.question, len(saved)))
            return super().select(window, saved, budget)

    async def generate(model, prompt, system="", max_tokens=1024, temperature=0.7):
        return "Fine."

    monkeypatch.setitem(context_engines.ENGINES, "recent", Recording)
    turns.local.generate = generate
    turns.on(context_compression=True, context_engine="recent")
    await turns.orch.memory.new_session("conv-1")
    await turns.turn("Good morning")
    await turns.turn("And the tides?")
    assert asked and asked[-1][0] == "And the tides?"
    row = provider_families._context(turns.orch, {})
    assert in_use(row) == ["recent"] and row["problem"] == ""
    turns.on(context_engine="oracle")
    row = provider_families._context(turns.orch, {})
    assert "'oracle'" in row["problem"] and in_use(row) == ["summary"]
    turns.on(context_compression=False)
    assert in_use(provider_families._context(turns.orch, {})) == []


# ── the list, and the selection that is written down ─────────────────────────────


REGISTERED = {
    "memory": lambda: {one.name for one in providers.PROVIDERS.list()},
    "web": lambda: {*web_providers.search_providers(), web_providers.PORTAL_PROVIDER.name},
    "image": lambda: {"comfyui", *PROVIDER_NAMES.values()},
    "video": lambda: set(video_providers.PROVIDERS),
    "tts": lambda: set(voice_capability.BACKENDS) - {"provider"},
    "stt": lambda: {"whisper", "server", "command"},
    "browser": lambda: {one.name for one in browser_providers.REGISTRY.list()},
    "context": lambda: set(context_engines.ENGINES),
}


def test_the_list_has_every_registered_provider_asks_none_of_them_and_is_the_owners(hub, monkeypatch):  # noqa: F811
    from agents.core.http_client import PluginHTTPClient

    dialled = []

    async def request(self, *args, **more):
        dialled.append(args)
        raise AssertionError("nobody is asked")

    monkeypatch.setattr(PluginHTTPClient, "get", request)
    monkeypatch.setattr(PluginHTTPClient, "post", request)
    hub.register("web", path="/find", models=())
    found = families(hub)
    assert list(found) == list(REGISTERED) == list(provider_families.READERS) == list(backends_cmd.FAMILIES)
    for family, names in REGISTERED.items():
        row = found[family]
        assert {one["name"] for one in row["providers"] if one["source"] == "nerva"} == names(), family
        assert row["change"] and all(one["place"] and one["ready"] is not bool(one["reason"]) for one in row["providers"]), row
    own = next(one for one in found["web"]["providers"] if one["name"] == "elsewhere")
    assert own["source"] == "yours" and own["ready"] is False and own["place"] == f"{hub.base}/find"
    assert hub.requests() == [] and dialled == []
    assert hub.client.get(FAMILIES, headers={"X-Admin-Token": "wrong"}).status_code in {401, 403}


def test_a_family_that_cannot_be_read_says_so_and_hides_no_other(hub, monkeypatch):  # noqa: F811
    def broken(*_args):
        raise RuntimeError("no")

    monkeypatch.setitem(provider_families.READERS, "video", broken)
    found = families(hub)
    assert found["video"]["providers"] == [] and "cannot be read" in found["video"]["problem"]
    assert found["web"]["providers"]


def test_the_terminal_shows_the_same_list(hub, monkeypatch):  # noqa: F811
    monkeypatch.setenv("JARVIS_WEB_BACKEND", "nowhere")

    class Client:
        def get(self, path):
            return hub.call("GET", path)

    def command(*words):
        out = io.StringIO()
        ctx = nerva.Context(environ={}, out=out, err=out, inp=io.StringIO(), client_factory=lambda _env: Client())
        assert nerva.main(["backends", *words], context=ctx) == 0, out.getvalue()
        return out.getvalue()

    whole = command()
    assert all(title in whole for title in backends_cmd.FAMILIES.values())
    web = command("web")
    assert "Web search · nowhere" in web and "! There is no search backend called 'nowhere'" in web
    assert "tavily [not ready] api.tavily.com" in web and "Videos" not in web
    assert [row["family"] for row in json.loads(command("web", "--json"))["families"]] == ["web"]


def test_the_written_selection_names_exactly_the_families_and_providers_there_are():
    text = GUIDE.read_text(encoding="utf-8")
    selected = text.split("## What Nerva has", 1)[1].split("\n## ", 1)[0]
    rows = {cells[0].strip("` "): set(re.findall(r"`([^`]+)`", cells[1]))
            for cells in (line.strip("|").split("|") for line in selected.splitlines() if line.startswith("| `"))}
    assert rows == {family: names() for family, names in REGISTERED.items()}
    left_out = text.split("## What it leaves out", 1)[1].split("\n## ", 1)[0]
    for name in ("Honcho", "Mem0", "Supermemory", "Browserbase", "Browser Use", "Keenable", "Chronos", "sign-in"):
        assert name in left_out, name
    assert {"image", "video", "tts", "stt", "browser", "web", "terminal", "memory"} == PROVIDER_KINDS
    # The decision that the page quotes is the one on record.
    decision = (GUIDE.parent / "decisions" / "2026-11-25-nerva-finish-line.md").read_text(encoding="utf-8")
    quotes = re.findall(r"“([^”]+)”", left_out)
    assert len(quotes) >= 3 and all(quote in " ".join(decision.split()) for quote in quotes)
