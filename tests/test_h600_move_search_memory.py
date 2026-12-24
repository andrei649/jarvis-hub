"""H600, H289 — the owner's side of a memory provider: the list, the yes to an address, the move with
``nerva memory move`` and on the page's route, and the export that names what it could not read."""

import io
import json
import sys
from pathlib import Path

import pytest

repo_root = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(repo_root))
sys.path.insert(0, str(repo_root / "agents"))

from agents.cli import nerva  # noqa: E402
from agents.cli.client import HubError  # noqa: E402
from agents.core import paths, settings_db  # noqa: E402
from agents.core.data_export import export_data  # noqa: E402
from agents.core.memory.bitemporal import BiTemporalKG  # noqa: E402
from agents.core.memory.graph import InMemoryGraph  # noqa: E402
from agents.core.memory.incremental import IncrementalKGUpdater  # noqa: E402
from tests.test_h443_review_loop import ADMIN, hub  # noqa: E402,F401
from tests.test_h605_memory_across_providers import NEW, OLD, qdrant, world  # noqa: E402,F401

MOVE = "/api/memory/provider/move"
pytestmark = pytest.mark.parametrize("world", ["sqlite"], indirect=True)


@pytest.fixture(autouse=True)
def _own_settings(world):  # noqa: F811
    before = {row["key"]: row["value"] for row in settings_db.get_category("memory")}
    yield
    settings_db.put_category("memory", {key: before[key] for key in ("vector_backend", "provider_consent")})


class Client:
    """The command line's connection to the hub of this test, with the owner's key."""

    def __init__(self, world):  # noqa: F811
        self.world = world

    def _answer(self, reply):
        if reply.status_code >= 400:
            raise HubError(reply.status_code, reply.json().get("error", ""))
        return reply.json()

    def get(self, path):
        return self._answer(self.world.client.get(path, headers=ADMIN))

    def post(self, path, body, timeout=None):
        return self._answer(self.world.client.post(path, json=body, headers=ADMIN))


def command(world, *words, typed=""):  # noqa: F811
    out, err = io.StringIO(), io.StringIO()
    ctx = nerva.Context(environ={}, out=out, err=err, inp=io.StringIO(typed), client_factory=lambda _env: Client(world))
    return nerva.main(["memory", *words], context=ctx), out.getvalue(), err.getvalue()


def test_only_the_owner_moves_it_and_the_command_says_what_was_checked(world):  # noqa: F811
    world.remember(OLD)
    world.remember(NEW)
    assert world.client.post(MOVE, json={"provider": "qdrant"}).status_code in (401, 403)
    code, out, _err = command(world, "move", "qdrant", typed="no\n")
    assert code != 0 and "nothing was moved" in out and world.qdrant.records() == {}

    code, out, _err = command(world, "move", "qdrant", typed="yes\n")
    assert code == 0 and "moved from sqlite to qdrant: 2 texts, 2 of 2 searches answered the same" in out
    assert "The old copy is erased" in out and len(world.qdrant.records()) == 2
    listed = world.client.get("/api/memory/providers").json()
    row = next(row for row in listed["providers"] if row["name"] == "qdrant")
    assert listed["in_use"] == "qdrant" and row["in_use"] and row["holds"][0]["deletions_owed"] == 0
    assert world.client.get("/api/memory").json()["vector_backend"] == "qdrant"

    assert command(world, "move", "qdrant", "--yes")[0] != 0                       # it is already there
    code, out, _err = command(world, "move", "sqlite", "--yes")
    assert code == 0 and world.qdrant.records() == {}
    moved = [r for r in world.hub.orch.intent_log.records if r["action"] == "memory.move"] \
        if hasattr(world.hub.orch.intent_log, "records") else None
    assert moved is None or (len(moved) == 2 and OLD not in json.dumps(moved))


def test_a_service_on_another_computer_needs_its_address_repeated(world, monkeypatch):  # noqa: F811
    world.remember(OLD)
    monkeypatch.setenv("QDRANT_URL", "http://nas.example:6333")
    reply = world.client.post(MOVE, json={"provider": "qdrant"}, headers=ADMIN)
    assert reply.status_code == 409 and reply.json()["reason"] == "consent_needed"
    assert reply.json()["address"] == "nas.example:6333"
    reply = world.client.post(MOVE, json={"provider": "qdrant", "allow": "other.example:6333"}, headers=ADMIN)
    assert reply.json()["reason"] == "other_address" and settings_db.get_value("memory", "provider_consent", "") == ""
    code, _out, err = command(world, "provider", "qdrant", "--allow", "other.example:6333")
    assert code != 0 and "QDRANT_URL points at nas.example:6333" in err
    assert command(world, "provider", "sqlite", "--allow", "nas.example:6333")[0] != 0
    assert world.recalled(OLD)[0]["text"] == OLD


def test_the_export_has_the_texts_of_every_place_and_names_the_one_it_could_not_read(world, tmp_path):  # noqa: F811
    root = paths.data_root()
    world.remember(OLD)
    first = export_data(out_dir=tmp_path / "one")
    assert first["search_memory_texts"] == 1 and first["search_memory_complete"]
    assert command(world, "move", "qdrant", "--yes")[0] == 0
    second = export_data(source_root=root, out_dir=tmp_path / "two")
    [row] = json.loads(Path(second["export"]).read_text(encoding="utf-8"))["search_memory"]["texts"]
    assert row["metadata"]["text"] == OLD and row["kept_in"].endswith("/jarvis_memory")
    world.qdrant.refuse.add("POST /points/scroll")
    third = export_data(source_root=root, out_dir=tmp_path / "three")
    assert third["search_memory_texts"] == 0 and not third["search_memory_complete"]
    assert command(world, "move", "sqlite", "--yes")[0] != 0                      # nothing is lost to a broken copy
    world.qdrant.refuse.clear()
    assert command(world, "move", "sqlite", "--yes")[0] == 0


def test_what_was_learned_is_on_the_map_again_after_a_restart(world, tmp_path):  # noqa: F811
    timeline = tmp_path / "timeline.json"
    before = IncrementalKGUpdater(InMemoryGraph(), bitemporal=BiTemporalKG(timeline))
    before._bt.add_fact("Ana", "works_at", "Clinica Nord", valid_from=100.0)
    before._bt.add_fact("Ana", "works_at", "Clinica Sud", valid_from=200.0)
    graph = InMemoryGraph()                                                        # the default map starts empty
    graph.add_entity("Ana", "Person", {"note": "kept as the owner edited it"})
    after = IncrementalKGUpdater(graph, bitemporal=BiTemporalKG(timeline))
    assert after.redraw() == 1
    assert [(r["relation"], r["target"]) for r in graph.get_relations("Ana", "outgoing")] == [("works_at", "Clinica Sud")]
    assert graph.get_entity("Ana")["properties"] == {"note": "kept as the owner edited it"}
    assert after.redraw() == 1 and len(graph.get_relations("Ana", "outgoing")) == 1
