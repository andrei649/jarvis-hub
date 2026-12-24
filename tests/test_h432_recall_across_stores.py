"""H432, H289, H431, H600 — the providers of search memory: a default that keeps what it is given,
the same answers from every store, and the life of the one outside the hub: chosen with the owner's
yes, used, off for a while, deleted from, exported, left and erased.

The embedding model is a stand-in on this machine that counts words, so two stores can be compared
number by number; Qdrant is ``tests/support/fake_qdrant.py``."""

import asyncio
import json
import sys
import unicodedata
from pathlib import Path

import httpx
import pytest

repo_root = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(repo_root))
sys.path.insert(0, str(repo_root / "agents"))

from agents.core import paths, settings_db  # noqa: E402
from agents.core.ingestion.embedder import Embedder, clear_process_cache  # noqa: E402
from agents.core.memory import providers  # noqa: E402
from agents.core.memory.manager import MemoryManager  # noqa: E402
from agents.core.observability.egress_monitor import EGRESS_MONITOR  # noqa: E402
from tests.support.fake_qdrant import FakeQdrant  # noqa: E402

FACTS = ["Cheia de rezervă a casei este la vecina Maria", "Centrala termică are revizia în octombrie",
         "Abonamentul la sala de sport expiră pe 14 martie", "The router password is on the yellow note",
         "Grandmother's recipe for cozonac needs seven eggs", "Mașina are anvelopele de iarnă în pivniță",
         "The dentist appointment moved to Thursday", "Contul de la bibliotecă este pe numele Anei"]
ASKED = {"unde este cheia de rezerva": 0, "cand are revizia centrala termica": 1, "cand expira abonamentul la sala": 2,
         "where is the router password": 3, "cozonac recipe eggs": 4, "anvelopele de iarna ale masinii": 5,
         "when is the dentist appointment": 6}
SIZE = 64


def _words(text):
    plain = "".join(c for c in unicodedata.normalize("NFKD", text.casefold()) if not unicodedata.combining(c))
    return "".join(c if c.isalnum() else " " for c in plain).split()


class Model:
    """A local embedding model that can be switched off: one number per word it has met."""

    def __init__(self):
        self.on, self.met, self.asked = True, {}, []

    def answer(self, request):
        text = json.loads(request.content)["input"]
        self.asked.append((str(request.url.host), text))
        if not self.on:
            return httpx.Response(503)
        vector = [0.0] * SIZE
        for word in _words(text):
            vector[self.met.setdefault(word[:5], len(self.met)) % SIZE] += 1.0
        return httpx.Response(200, json={"data": [{"embedding": vector}]})


@pytest.fixture
def world(tmp_path, monkeypatch):
    root = tmp_path / "profile"
    root.mkdir()
    monkeypatch.setattr(paths, "data_root", lambda environ=None: root)
    monkeypatch.setattr(settings_db, "DB_PATH", root / "settings.db", raising=False)
    monkeypatch.setenv("NERVA_PUBLIC_PROFILE", "1")
    monkeypatch.setenv("EMBED_BACKEND", "lmstudio")
    monkeypatch.setenv("EMBED_MODEL", "counting")
    monkeypatch.setenv("VECTOR_DIMENSION", str(SIZE))
    for name in ("VECTOR_BACKEND", "QDRANT_COLLECTION", "JARVIS_PROFILE", "NERVA_PROFILE"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(providers, "RETRY_S", 0.0)             # ask a service that was off again at once
    model = Model()
    with FakeQdrant() as qdrant, httpx.Client(base_url="http://127.0.0.1:1234",
                                              transport=httpx.MockTransport(model.answer)) as client:
        monkeypatch.setenv("QDRANT_URL", qdrant.url)
        monkeypatch.setattr(Embedder, "from_env", lambda cache_dir=None: Embedder(
            backend="lmstudio", model="counting", http_client=client, max_retries=0, dimension=SIZE))
        clear_process_cache()
        model.qdrant, model.root, model.client = qdrant, root, client
        yield model
    clear_process_cache()


def hub(backend=None):
    clear_process_cache()
    return MemoryManager(graph_backend="memory", vector_backend=backend)


async def tell(memory, facts=FACTS):
    return [await memory.remember(text, metadata={"source": "test"}) for text in facts]


async def answers(memory):
    """The best answer to each question, by its text."""
    return [(await memory.recall(question, top_k=3))[0].payload["metadata"]["text"] for question in ASKED]


async def scored(memory):
    """What answers each question at all, with its score."""
    return {q: sorted((round(h.payload["score"], 4), h.payload["metadata"]["text"]) for h in await memory.recall(q, top_k=8)
                      if h.payload["score"] > 0) for q in ASKED}


RIGHT = [FACTS[n] for n in ASKED.values()]


@pytest.mark.parametrize("backend", ["memory", "sqlite", "qdrant"])
def test_every_store_gives_the_same_answers_with_the_same_scores(world, backend):
    async def run():
        memory = hub(backend)
        await tell(memory)
        first = await scored(memory)
        assert await answers(memory) == RIGHT
        reference = hub("memory")
        await tell(reference)
        assert first == await scored(reference)
        assert await answers(hub(backend)) == RIGHT if backend != "memory" else len(hub(backend).vectors) == 0
    asyncio.run(run())


def test_the_default_keeps_what_it_is_given_and_finds_it_without_any_model(world):
    async def run():
        world.on = False                                     # a new install: no embedding model yet
        memory = hub()
        assert memory.vector_backend == "sqlite"
        assert all(await tell(memory))
        again = hub()                                        # the hub starts again
        assert await answers(again) == RIGHT and {row["id"] for row in again.vectors.every()} and not world.qdrant.asked

        world.on = True                                      # the model arrives: the texts get their vectors
        await again.recall("anything")
        await again._refill
        assert again.vectors.waiting() == [] and await answers(again) == RIGHT
        assert all(row["vector"] for row in again.vectors.every())
    asyncio.run(run())


def test_texts_are_not_sent_to_a_model_on_another_computer_on_their_own(world):
    async def run():
        world.on = False
        await tell(hub())
        memory = hub()
        world.on, world.client.base_url = True, "http://192.168.1.20:1234"
        memory._embedding_namespace = memory._get_embedder()._cache_identity()     # as after a restart with that address
        world.asked.clear()
        await memory.recall("where is the router password")
        await asyncio.sleep(0)
        assert not [text for _host, text in world.asked if text in FACTS] and memory._refill is None
        assert len(memory.vectors.waiting()) == len(FACTS)
    asyncio.run(run())


def test_moving_copies_compares_switches_and_erases_and_moving_back_leaves_nothing_outside(world):
    async def run():
        memory = hub()
        ids = await tell(memory)
        moved = await memory.move_search_memory("qdrant")
        assert (moved["from"], moved["to"], moved["copied"], moved["erased"]) == ("sqlite", "qdrant", 8, True)
        assert moved["asked"] == moved["same"] == 8 and set(world.qdrant.records()) == set(ids)
        assert await answers(memory) == RIGHT and await answers(hub()) == RIGHT      # now, and after a restart
        assert settings_db.get_value("memory", "vector_backend") == "qdrant"
        from agents.core.memory.sqlite_vectors import _connection
        with _connection(world.root / "vector_memory" / "vectors.db", create=False) as conn:
            assert conn.execute("SELECT count(*) FROM vectors").fetchone()[0] == 0

        back = await memory.move_search_memory("sqlite")
        assert back["copied"] == 8 and back["erased"] and world.qdrant.records() == {} and "jarvis_memory" not in world.qdrant.sizes
        assert await answers(hub()) == RIGHT and providers.Places().rows() == {}
    asyncio.run(run())


@pytest.mark.parametrize("broken", ["PUT /points", "POST /points/search"])
def test_a_move_that_fails_changes_nothing(world, broken):
    async def run():
        memory = hub()
        await tell(memory)
        world.qdrant.refuse.add(broken)
        with pytest.raises(RuntimeError, match="did not arrive|answers differently"):
            await memory.move_search_memory("qdrant")
        assert memory.vector_backend == "sqlite" and await answers(memory) == RIGHT
        assert settings_db.get_value("memory", "vector_backend") == "environment"
    asyncio.run(run())


def test_while_the_service_is_off_memory_works_here_alone_and_it_gets_the_rest_later(world):
    async def run():
        memory = hub("qdrant")
        await tell(memory, FACTS[:4])
        broken = {"GET /collection", "PUT /points", "POST /points/search"}
        world.qdrant.refuse |= broken                        # the service is off
        late = await tell(memory, FACTS[4:])
        assert all(late) and (await memory.recall("cozonac recipe eggs"))[0].payload["metadata"]["text"] == FACTS[4]
        assert "kept in a file on this computer" in memory.vector_problem() and "4 of your texts" in memory.vector_problem()
        assert (await hub("qdrant").recall("dentist appointment"))[0].payload["metadata"]["text"] == FACTS[6]   # a restart too
        world.qdrant.refuse -= broken
        assert await answers(memory) == RIGHT and memory.vector_problem() is None
        assert len(world.qdrant.records()) == 8 and len(memory.vectors.local) == 0
    asyncio.run(run())


def test_a_deletion_reaches_the_service_even_when_it_was_off_or_has_been_left(world):
    async def run():
        memory = hub("qdrant")
        ids = await tell(memory)
        world.qdrant.refuse.add("POST /points/delete")
        [row] = [r for r in memory.vectors.recent(20) if r["id"] == ids[3]]
        with pytest.raises(RuntimeError, match="still holds it"):
            await memory.change_vector(ids[3], row["vector_revision"], None)
        assert ids[3] in world.qdrant.records()
        assert FACTS[3] not in [h.payload["metadata"]["text"] for h in await memory.recall("where is the router password")]
        world.qdrant.refuse.clear()
        await hub("qdrant").recall("anything")               # the next start pays first
        assert ids[3] not in world.qdrant.records() and len(world.qdrant.records()) == 7

        # Left without a move: the service still holds texts, and a forget reaches them there.
        here = hub("sqlite")
        world.qdrant.refuse.add("DELETE /collection")
        with pytest.raises(RuntimeError, match="still holds search memory you left there"):
            await here._forget_where_left({"all": True})
        world.qdrant.refuse.clear()
        await here.recall("anything")
        await here._tidying
        assert world.qdrant.records() == {} and providers.Places().rows() == {}
    asyncio.run(run())


def test_a_forget_of_everything_is_still_owed_to_a_service_after_a_restart(world, monkeypatch):
    from types import SimpleNamespace

    from starlette.testclient import TestClient

    import agents.web as web
    from agents.core import data_purge

    monkeypatch.setattr(data_purge, "data_root", lambda environ=None: world.root)
    monkeypatch.setattr(web, "ADMIN_TOKEN", "t")
    asyncio.run(tell(hub("qdrant")))
    world.qdrant.refuse.add("DELETE /collection")
    monkeypatch.setattr(web, "orch", SimpleNamespace(memory=hub("sqlite")))
    reply = TestClient(web.app, headers={"X-Admin-Token": "t"}).post("/api/admin/forget", json={"confirm": "FORGET"}).json()
    assert any("it is deleted as soon as it answers" in line for line in reply["not_erased"]), reply
    world.qdrant.refuse.clear()

    async def restarted():
        here = hub("sqlite")
        await here.recall("anything")
        await here._tidying
        assert world.qdrant.records() == {}
    asyncio.run(restarted())


def test_a_service_on_another_computer_gets_nothing_before_the_owner_agrees_to_its_address(world, monkeypatch):
    async def run():
        monkeypatch.setenv("QDRANT_URL", "http://nas.example:6333")
        settings_db.put_category("memory", {"vector_backend": "qdrant"})
        EGRESS_MONITOR.reset()
        memory = hub()
        await tell(memory)
        assert await answers(memory) == RIGHT and "you have not agreed" in memory.vector_problem()
        assert not [e for e in EGRESS_MONITOR.snapshot()["recent"] if e["plugin"] == "search-memory"]
        settings_db.put_category("memory", {"provider_consent": "nas.example:6333"})
        assert providers.refusal("qdrant") is None
        monkeypatch.setenv("QDRANT_URL", "http://other.example:6333")
        assert "other.example:6333" in providers.refusal("qdrant")        # the yes was for one address
    asyncio.run(run())


def test_each_request_to_the_service_is_in_the_record_of_what_leaves(world):
    EGRESS_MONITOR.reset()
    asyncio.run(tell(hub("qdrant"), FACTS[:1]))
    seen = [e for e in EGRESS_MONITOR.snapshot()["recent"] if e["plugin"] == "search-memory"]
    assert seen and all(e["host"] == "127.0.0.1" and e["local"] and e["port"] == world.qdrant.port for e in seen)


def test_two_profiles_on_one_service_never_read_each_other(world, monkeypatch):
    async def run():
        await tell(hub("qdrant"), FACTS[:1])
        monkeypatch.setenv("JARVIS_PROFILE", "studio")
        studio = hub("qdrant")
        assert studio.vectors.collection == "jarvis_memory_studio"
        assert not [h for h in await studio.recall("cheia de rezerva") if "vector" in h.sources]
        assert "holds 1 texts in jarvis_memory" in studio.vector_problem()      # older versions shared it: say so
        await tell(studio, FACTS[1:2])
        assert len(world.qdrant.records()) == 1 and len(world.qdrant.records("jarvis_memory_studio")) == 1
        studio.vectors.clear()
        assert len(world.qdrant.records()) == 1
    asyncio.run(run())


def test_the_providers_are_the_hubs_own_and_say_what_they_need(world, monkeypatch):
    monkeypatch.setenv("QDRANT_URL", "http://user:pass@nas.example:6333")
    rows = {row["name"]: row for row in providers.listed("sqlite", providers.Places())}
    assert list(rows) == ["sqlite", "memory", "qdrant"] and rows["sqlite"]["in_use"]
    assert rows["qdrant"]["needs"] == ["QDRANT_URL"] and rows["qdrant"]["other_computer"]
    assert "pass" not in json.dumps(rows) and rows["qdrant"]["address"] == "nas.example:6333"
    assert not rows["memory"]["kept_after_restart"] and rows["sqlite"]["kept_after_restart"]
