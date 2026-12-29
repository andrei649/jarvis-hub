"""Small faults of memory and saved chats that reviews found beside their own work: a damaged search file and
a Qdrant that never comes back are named when they stop the delete of a chat, with a way out that works; the
saved facts belong to one profile; a continued chat names the chats that hold its older messages.

Real stores, routes and commands. Qdrant is a closed port or a stand-in on this machine."""

import io
import re
import shutil
import socket

import pytest

from agents.cli import nerva
from agents.cli.client import HubError
from agents.core import settings_db
from agents.core.memory import providers, store
from agents.core.memory.sqlite_vectors import DamagedSearchFile, erase
from agents.core.session_continuation import create_continuation
from tests.support.fake_qdrant import FakeQdrant
from tests.test_context_compression_phase2 import _FakeRouter, _LocalBackend, _orch, _turn
from tests.test_h141_prune_selected import OWNER
from tests.test_h141_prune_selected import hub as prune_hub  # noqa: F401 - a fixture

GONE = "/api/memory/provider/gone"


class Client:
    def __init__(self, hub):
        self.hub = hub

    def _answer(self, reply):
        if reply.status_code >= 400:
            raise HubError(reply.status_code, reply.json().get("error", ""))
        return reply.json()

    def get(self, path):
        return self._answer(self.hub.get(path))

    def post(self, path, body, timeout=None):
        return self._answer(self.hub.post(path, body))


def command(hub, *words, typed=""):
    out, err = io.StringIO(), io.StringIO()
    ctx = nerva.Context(environ={}, out=out, err=err, inp=io.StringIO(typed), client_factory=lambda _env: Client(hub))
    return nerva.main(list(words), context=ctx), out.getvalue(), err.getvalue()


@pytest.fixture
def hub(prune_hub, monkeypatch, tmp_path):  # noqa: F811
    """The hub of the delete tests with an embedding that needs no model."""
    monkeypatch.setenv("EMBED_BACKEND", "hash")
    monkeypatch.setenv("EMBED_CACHE_DIR", str(tmp_path / "embeddings"))
    monkeypatch.setenv("VECTOR_BACKEND", "sqlite")
    monkeypatch.setenv("NERVA_PUBLIC_PROFILE", "1")
    before = {row["key"]: row["value"] for row in settings_db.get_category("memory")}
    prune_hub.restart()
    yield prune_hub
    settings_db.put_category("memory", {key: before[key] for key in ("vector_backend", "provider_consent")})


@pytest.fixture
def closed_port(monkeypatch):
    with socket.socket() as taken:                       # bound, never listening: nobody else can answer there
        taken.bind(("127.0.0.1", 0))
        host = f"127.0.0.1:{taken.getsockname()[1]}"
        monkeypatch.setenv("QDRANT_URL", f"http://{host}")
        yield host


# ── a damaged search file ────────────────────────────────────────────────────

@pytest.mark.parametrize("name", ["vectors.db", "waiting_for_qdrant.db"])
async def test_a_damaged_search_file_is_named_when_it_stops_the_delete_of_a_chat_and_the_way_out_works(hub, tmp_path, name):
    await hub.chat("a", "the words", title="Trip")
    path = hub.orch.memory._vector_path.with_name(name)
    path.write_bytes(b"this was a database once " * 400)

    single = hub.http.delete("/sessions/a?confirm=DELETE", headers=OWNER)
    assert single.status_code == 503 and single.json()["reason"] == "recall_unavailable"
    assert str(path) in single.json()["error"] and "damaged" in single.json()["error"]
    failed, = hub.prune(hub.review(session_ids=["a"])["chats"]).json()["failed"]
    assert failed["reason"] == "recall_unavailable" and failed["detail"] == single.json()["error"]
    code, _out, err = command(hub, "sessions", "delete", "a", "--yes")
    assert code == nerva.EXIT_FAILED and str(path) in err
    assert hub.ids() == {"a"} and hub.turns("a")["turns"][0]["content"] == "the words" and not hub.copies()

    aside = tmp_path / "aside"
    aside.mkdir()
    for beside in path.parent.glob(f"{name}*"):
        shutil.move(beside, aside / beside.name)
    hub.restart()
    assert command(hub, "sessions", "delete", "a", "--yes")[0] == nerva.EXIT_OK and hub.ids() == set()


def test_an_error_that_is_no_damage_is_not_called_damage(tmp_path):
    import sqlite3

    path = tmp_path / "vectors.db"
    with sqlite3.connect(path) as db:
        db.execute("CREATE TABLE vectors (id TEXT)")         # not the columns this store has
    with pytest.raises(sqlite3.OperationalError) as caught:
        erase(path, {"where": ["session", "a"]})
    assert not isinstance(caught.value, DamagedSearchFile)


# ── a Qdrant that is gone ────────────────────────────────────────────────────

async def test_a_qdrant_that_never_started_can_be_given_up_and_then_the_chat_is_deleted(hub, monkeypatch, closed_port):
    monkeypatch.setenv("VECTOR_BACKEND", "qdrant")
    hub.restart()
    await hub.chat("a", "the words", title="Trip")
    refused = hub.http.delete("/sessions/a?confirm=DELETE", headers=OWNER).json()
    assert refused["reason"] == "recall_unavailable" and f"Qdrant at {closed_port} may still hold it" in refused["error"]
    # While it is the store in use it is not given up: new texts would go there.
    code, _out, err = command(hub, "memory", "provider", "--gone", closed_port, "--yes")
    assert code == nerva.EXIT_FAILED and "Choose another store first" in err

    monkeypatch.setenv("VECTOR_BACKEND", "sqlite")           # `nerva memory provider sqlite` and a restart
    hub.restart()
    code, _out, err = command(hub, "sessions", "delete", "a", "--yes")
    assert code == nerva.EXIT_FAILED and "may still hold search memory you left there" in err and hub.ids() == {"a"}
    way_out = re.search(r"nerva (memory provider --gone [\w.:]+\w)", err)[1].split()
    code, out, _err = command(hub, *way_out, typed="no\n")
    assert code == nerva.EXIT_FAILED and "nothing was changed" in out and providers.Places().rows()
    code, out, _err = command(hub, *way_out, typed="yes\n")
    assert code == nerva.EXIT_OK and "you have to" in out and "1 deletion it never did" in out
    assert command(hub, "sessions", "delete", "a", "--yes")[0] == nerva.EXIT_OK and hub.ids() == set()

    hub.restart()                                            # and it stays given up
    await hub.chat("b", "more words")
    assert command(hub, "sessions", "delete", "b", "--yes")[0] == nerva.EXIT_OK
    assert hub.post(GONE, {"address": closed_port}).status_code == 404


async def test_a_service_that_answers_is_not_given_up_and_does_what_it_owed(hub, monkeypatch):
    with FakeQdrant() as qdrant:
        monkeypatch.setenv("QDRANT_URL", qdrant.url)
        monkeypatch.setenv("VECTOR_BACKEND", "qdrant")
        hub.restart()
        await hub.chat("a", "the words")
        for name, sid in (("one", "a"), ("two", "b")):
            assert await hub.orch.memory.remember(f"text {name}", metadata={"session": sid})
        monkeypatch.setenv("VECTOR_BACKEND", "sqlite")
        hub.restart()
        qdrant.refuse.add("POST /points/delete")
        assert "still holds search memory you left there" in hub.http.delete(
            "/sessions/a?confirm=DELETE", headers=OWNER).json()["error"]
        host = providers.host_of(qdrant.url)
        said = hub.post(GONE, {"address": host})
        assert said.status_code == 409 and "refused a deletion" in said.json()["error"]
        qdrant.refuse.clear()
        said = hub.post(GONE, {"address": f"{host}/jarvis_memory"})
        assert said.status_code == 409 and "deleted there now" in said.json()["error"]
        assert [row["payload"]["text"] for row in qdrant.records().values()] == ["text two"]
        assert providers.Places().rows(), "the place is remembered: it still has the other text"
        qdrant.refuse.add("GET /collection")                 # it runs, and does not let this profile in any more
        assert hub.post(GONE, {"address": host}).status_code == 200 and not providers.Places().rows()
        assert len(qdrant.records()) == 1, "nothing is erased there"


def test_only_the_owner_gives_a_service_up_and_not_in_safe_mode(hub, monkeypatch, closed_port):
    from agents.core import safe_mode

    providers.Places().note("qdrant", f"http://{closed_port}", "jarvis_memory")
    hub.restart()
    assert hub.post(GONE, {"address": closed_port}, headers={"X-User-Token": "guest-secret"}).status_code in (401, 403)
    monkeypatch.setattr(safe_mode, "enabled", lambda: True)
    assert hub.post(GONE, {"address": closed_port}).status_code == 409 and providers.Places().rows()


@pytest.mark.parametrize("words", [("qdrant", "--gone", "h:1"), ("--revoke", "--gone", "h:1"), ("sqlite", "--yes")])
def test_the_words_that_give_a_service_up_stand_alone(hub, words):
    assert command(hub, "memory", "provider", *words)[0] == nerva.EXIT_USAGE


def test_a_place_that_was_only_configured_becomes_a_sure_one_once_a_text_goes_there():
    places = providers.Places()
    places.note("qdrant", "http://h:1", "c", seen=False)
    assert providers.holding(places.rows()["h:1/c"]) == "may still hold"
    places.note("qdrant", "http://h:1", "c")
    places.note("qdrant", "http://h:1", "c", seen=False)
    assert providers.holding(providers.Places().rows()["h:1/c"]) == "still holds"
    assert providers.holding({"provider": "qdrant"}) == "still holds"          # written by an earlier version


# ── the saved facts of a profile ─────────────────────────────────────────────

async def test_a_named_profile_neither_shows_nor_deletes_the_saved_facts_of_another(hub, monkeypatch, tmp_path):
    def shown():
        return hub.get("/api/memory/profile").json()

    checkout = tmp_path / "checkout" / "memory.db"
    monkeypatch.setattr(store, "_IN_THE_CHECKOUT", checkout)
    await store.MemoryStore(checkout).upsert("home", "boiler", "in the cellar")
    assert shown()["home"][0]["value"] == "in the cellar", "an installation that has them there keeps them"

    monkeypatch.setenv("JARVIS_PROFILE", "studio")
    assert shown() == {}
    row, = (await store.MemoryStore(checkout).get_all())["home"]
    entry = f"/api/dashboard/today/entries/learning:{row['id']}"
    assert hub.http.delete(entry, headers=OWNER).status_code == 404
    await store.MemoryStore().upsert("work", "desk", "by the window")
    assert shown()["work"][0]["value"] == "by the window"
    assert (tmp_path / "data-profiles" / "studio" / "memory.db").is_file()

    monkeypatch.delenv("JARVIS_PROFILE")
    assert set(shown()) == {"home"} and hub.http.delete(entry, headers=OWNER).status_code == 200 and shown() == {}


async def test_a_new_installation_keeps_its_saved_facts_in_the_data_folder(hub, monkeypatch, tmp_path):
    monkeypatch.setattr(store, "_IN_THE_CHECKOUT", tmp_path / "nowhere" / "memory.db")
    assert hub.get("/api/memory/profile").json() == {}
    assert (hub.root / "memory.db").is_file() and not (tmp_path / "nowhere").exists()


# ── the older messages of a continued chat ───────────────────────────────────

async def test_the_list_of_chats_names_where_the_older_messages_of_a_continued_one_are(hub, tmp_path):
    await hub.chat("first", "question 0", title="Novel")
    for n in range(1, 60):
        await hub.orch.memory.add_turn("first", "user", f"question {n}")
        await hub.orch.memory.add_turn("first", "assistant", f"answer {n}", agent_id="jarvis")
    second = (await create_continuation(hub.orch, "first", "11111111-1111-4111-8111-111111111111"))["session_id"]
    third = (await create_continuation(hub.orch, second, "22222222-2222-4222-8222-222222222222"))["session_id"]
    await hub.chat("alone", "hello")

    code, out, _err = command(hub, "sessions", "history", "--limit", "1000")
    lines = {line.split()[0]: line for line in out.splitlines()}
    assert code == nerva.EXIT_OK and set(lines) == {third, "alone"}, "the parts before are in no line of their own"
    assert lines[third].endswith(f"[continues {second}, first]") and "continues" not in lines["alone"]

    def exported(sid):
        file = tmp_path / f"{sid}.json"
        assert command(hub, "sessions", "transcript", sid, "--all", "-o", str(file))[0] == nerva.EXIT_OK
        return file.read_text(encoding="utf-8")

    assert '"question 0"' not in exported(third)
    named = re.search(r"\[continues ([^\]]+)\]", lines[third])[1].split(", ")
    assert any('"question 0"' in exported(sid) for sid in named)


# ── the protected first messages ─────────────────────────────────────────────

async def test_the_protected_first_messages_are_in_every_prompt_also_while_no_summary_can_be_written():
    class _Down(_LocalBackend):
        down = True

        async def generate(self, *args, **kwargs):
            if self.down:
                raise ConnectionError("the summary model is off")
            return await super().generate(*args, **kwargs)

    backend = _Down()
    first = [_turn("user", "GOAL ONE " + "z" * 900), _turn("assistant", "GOAL TWO " + "z" * 900)]
    settings = {"memory.context_compression": True, "memory.compression_keep_first": 2, "memory.compression_summarizer": True}
    orch = _orch([*first, *(_turn("user", f"topic {n} " + "q" * 1200) for n in range(9))], settings, router=_FakeRouter(local=backend))
    for round_ in range(6):
        backend.down = round_ < 3
        shown = await orch._history_for_prompt(10)
        assert (shown.count("GOAL ONE"), shown.count("GOAL TWO")) == (1, 1), round_
        orch.memory.turns += [_turn("user", f"later {round_} " + "q" * 1200), _turn("assistant", f"reply {round_} " + "a" * 1200)]
