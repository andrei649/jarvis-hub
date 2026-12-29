"""H600, H289, H431 — the owner takes back the yes to a memory service on another computer: nothing
more is sent from that moment, what is already there can still be deleted, exported and brought back,
and leaving the service takes the yes back too.

Qdrant is a stand-in on loopback; ``elsewhere`` makes the hub treat its address as another computer."""

import asyncio
import json
import sys
from pathlib import Path

import pytest

repo_root = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(repo_root))
sys.path.insert(0, str(repo_root / "agents"))

from agents.cli.client import HubError  # noqa: E402
from agents.core import managed_scope, paths, settings_db  # noqa: E402
from agents.core.data_export import export_data  # noqa: E402
from agents.core.memory import provider_check, providers  # noqa: E402
from agents.core.memory.manager import MemoryManager  # noqa: E402
from agents.core.memory.qdrant_store import QdrantVectorStore  # noqa: E402
from tests.test_h443_review_loop import ADMIN, hub  # noqa: E402,F401
from tests.test_h600_move_search_memory import MOVE, Client, _own_settings, command  # noqa: E402,F401
from tests.test_h605_memory_across_providers import NEW, OLD, qdrant, world  # noqa: E402,F401

pytestmark = pytest.mark.parametrize("world", ["sqlite"], indirect=True)
SETTINGS = "/api/admin/settings/memory"
#: The calls that carry a text, or the question of a search.
SENDS = {"PUT /points", "POST /points/search"}


@pytest.fixture
def elsewhere(world, monkeypatch):  # noqa: F811
    from agents.core import env_provenance

    monkeypatch.setattr(providers, "leaves_this_computer", lambda url: True)
    monkeypatch.setattr(env_provenance, "load_hub_env", lambda: None)
    monkeypatch.setattr(providers, "RETRY_S", 0.0)
    return f"127.0.0.1:{world.qdrant.port}"


@pytest.fixture
def agreed(world, elsewhere):  # noqa: F811
    """One text is at the service, with the owner's yes."""
    world.remember(OLD)
    assert command(world, "move", "qdrant", "--yes", "--allow", elsewhere)[0] == 0
    assert len(world.qdrant.records()) == 1 and consent() == elsewhere
    world.qdrant.asked.clear()
    return elsewhere


def consent():
    return settings_db.get_value("memory", "provider_consent", "")


def sent(world):  # noqa: F811
    return [call for call in world.qdrant.asked if call in SENDS]


def qdrant_row(world):  # noqa: F811
    return next(row for row in world.client.get("/api/memory/providers").json()["providers"] if row["name"] == "qdrant")


def by_the_command(world):  # noqa: F811
    code, out, _err = command(world, "provider", "--revoke")
    assert code == 0 and "Nothing more is sent to 127.0.0.1" in out and "nerva memory move sqlite" in out


def by_the_page(world):  # noqa: F811
    assert world.client.put(SETTINGS, json={"values": {"provider_consent": ""}}).status_code in (401, 403)
    assert world.client.put(SETTINGS, json={"values": {"provider_consent": ""}}, headers=ADMIN).status_code == 200


@pytest.mark.parametrize("withdraw", [by_the_command, by_the_page])
def test_from_the_moment_the_yes_is_taken_back_nothing_more_is_sent_and_memory_works_here(world, agreed, withdraw):  # noqa: F811
    assert qdrant_row(world)["agreed"] == "setting"
    withdraw(world)                                                      # the hub was not restarted
    world.remember(NEW)
    assert NEW in [row["text"] for row in world.recalled(NEW)]
    assert sent(world) == [] and len(world.qdrant.records()) == 1 and qdrant_row(world)["agreed"] == ""
    problem = world.client.get("/api/memory").json()["vector_problem"]
    assert "you have not agreed" in problem and "nerva memory move sqlite" in problem and "1 of your texts" in problem

    assert command(world, "provider", "qdrant", "--allow", agreed)[0] == 0          # a new yes: it gets what waited
    assert {row["text"] for row in world.recalled(OLD)} >= {OLD, NEW} and len(world.qdrant.records()) == 2


def test_what_is_there_is_still_deleted_after_the_yes_is_taken_back(world, agreed):  # noqa: F811
    by_the_command(world)
    assert world.hub.orch.memory.vectors.remove_where("source", "the rental contract") == 1
    assert world.qdrant.records() == {} and sent(world) == []


def test_a_deletion_it_could_not_do_then_is_done_when_it_answers_although_nothing_else_goes_there(world, agreed):  # noqa: F811
    by_the_command(world)
    world.qdrant.refuse.add("POST /points/delete")
    with pytest.raises(providers.DeletedLater):
        world.hub.orch.memory.vectors.remove_where("source", "the rental contract")
    assert "owes 1 deletion" in world.client.get("/api/memory").json()["vector_problem"]
    world.qdrant.refuse.clear()
    world.start()
    world.hub.orch.memory = MemoryManager(graph_backend="memory")        # a restart, with the yes still taken back
    assert world.recalled(OLD) == [] and world.qdrant.records() == {} and sent(world) == []


def test_it_is_exported_and_brought_back_without_a_new_yes_and_erased_there(world, agreed, tmp_path):  # noqa: F811
    by_the_command(world)
    world.remember(NEW)
    done = export_data(source_root=paths.data_root(), out_dir=tmp_path / "out")
    texts = json.loads(Path(done["export"]).read_text(encoding="utf-8"))["search_memory"]["texts"]
    assert done["search_memory_complete"] and OLD in [row["metadata"]["text"] for row in texts]
    code, out, err = command(world, "move", "sqlite", "--yes")
    assert code == 0 and "moved from qdrant to sqlite: 2 texts\n" in out, err
    assert sent(world) == [] and world.qdrant.records() == {}
    assert {row["text"] for row in world.recalled(OLD)} >= {OLD, NEW}


def test_leaving_the_service_takes_the_yes_back_and_coming_back_needs_a_new_one(world, agreed):  # noqa: F811
    assert command(world, "move", "sqlite", "--yes")[0] == 0
    assert consent() == ""
    assert world.client.post(MOVE, json={"provider": "qdrant"}, headers=ADMIN).json()["reason"] == "consent_needed"


def test_a_choice_or_a_move_that_fails_does_not_leave_a_yes_behind(world, elsewhere):  # noqa: F811
    world.remember(OLD)
    world.qdrant.refuse.add("GET /collection")
    code, _out, err = command(world, "provider", "qdrant", "--allow", elsewhere)
    assert code != 0 and "Nothing was changed" in err and consent() == ""
    reply = world.client.post(MOVE, json={"provider": "qdrant", "allow": elsewhere}, headers=ADMIN)
    assert reply.status_code == 502 and "Nothing was changed" in reply.json()["error"] and consent() == ""


def test_a_move_that_fails_after_copying_takes_back_what_it_sent_and_keeps_what_was_there(world, elsewhere):  # noqa: F811
    world.remember(OLD)
    size = world.hub.orch.memory.vectors.dimension
    QdrantVectorStore(world.qdrant.url, "jarvis_memory", size).add("before", [1.0] * size, {"text": NEW})
    world.qdrant.refuse.add("POST /points/search")                       # every text arrives, no question is answered
    reply = world.client.post(MOVE, json={"provider": "qdrant", "allow": elsewhere}, headers=ADMIN)
    assert reply.status_code == 502 and list(world.qdrant.records()) == ["before"]
    assert [row["text"] for row in world.recalled(OLD)] == [OLD] and consent() == ""


def test_a_failed_move_that_cannot_take_back_what_it_sent_owes_it_and_pays_later(world, elsewhere):  # noqa: F811
    world.remember(OLD)
    world.remember(NEW)
    world.qdrant.refuse |= {"POST /points/search", "POST /points/delete"}
    assert world.client.post(MOVE, json={"provider": "qdrant", "allow": elsewhere}, headers=ADMIN).status_code == 502
    assert len(world.qdrant.records()) == 2 and qdrant_row(world)["holds"][0]["deletions_owed"] == 2
    world.qdrant.refuse.clear()
    memory = world.hub.orch.memory
    assert providers.settle_left(memory.vectors, memory._places) == []       # what the hub does now and then
    assert world.qdrant.records() == {} and len(list(memory.vectors.every())) == 2


def test_taking_back_says_when_there_is_nothing_to_take_back_or_the_environment_still_agrees(world, elsewhere, monkeypatch):  # noqa: F811
    code, out, _err = command(world, "provider", "--revoke")
    assert code == 0 and "agreed to no address" in out
    assert command(world, "provider", "qdrant", "--revoke", "--allow", elsewhere)[0] != 0
    monkeypatch.setenv("VECTOR_BACKEND", "qdrant")
    settings_db.put_category("memory", {"vector_backend": "environment", "provider_consent": elsewhere})
    code, _out, err = command(world, "provider", "--revoke")
    assert code != 0 and "VECTOR_BACKEND" in err and "nerva memory move sqlite" in err and consent() == ""
    world.hub.orch.memory = MemoryManager(graph_backend="memory")
    assert qdrant_row(world)["agreed"] == "environment"
    assert "have not agreed" not in command(world, "provider")[1]        # the check says what the hub does


def test_texts_an_earlier_version_put_there_are_exported_moved_and_deleted_too(world, tmp_path):  # noqa: F811
    size = world.hub.orch.memory.vectors.dimension
    QdrantVectorStore(world.qdrant.url, "jarvis_memory", size).add("before", [1.0] * size, {"text": OLD, "source": "a chat"})
    assert providers.Places().rows() == {}                               # no version before this one wrote it down
    world.backend = "qdrant"
    world.start()
    done = export_data(source_root=paths.data_root(), out_dir=tmp_path / "out")
    assert world.recalled(OLD) and [row["id"] for row in world.hub.orch.memory.vectors.every()] == ["before"]
    done = export_data(source_root=paths.data_root(), out_dir=tmp_path / "again")
    assert done["search_memory_texts"] == 1
    assert world.hub.orch.memory.vectors.remove_where("source", "a chat") == 1 and world.qdrant.records() == {}


def test_a_deletion_before_the_service_first_answers_is_owed_not_called_done(world):  # noqa: F811
    size = world.hub.orch.memory.vectors.dimension
    QdrantVectorStore(world.qdrant.url, "jarvis_memory", size).add("before", [1.0] * size, {"text": OLD, "source": "a chat"})
    world.backend = "qdrant"
    world.qdrant.refuse.add("GET /collection")
    world.start()
    with pytest.raises(providers.DeletedLater):
        world.hub.orch.memory.vectors.remove_where("source", "a chat")
    with pytest.raises(RuntimeError):
        list(world.hub.orch.memory.vectors.every())                      # an export or a move does not call it empty
    world.qdrant.refuse.clear()
    world.start()
    assert world.recalled(OLD) == [] and world.qdrant.records() == {}


def test_a_service_never_agreed_to_is_not_even_asked(world, elsewhere):  # noqa: F811
    settings_db.put_category("memory", {"vector_backend": "qdrant"})
    memory = world.hub.orch.memory = MemoryManager(graph_backend="memory")
    world.remember(NEW)
    assert memory.vectors.is_current("other", "x") is False and memory.vectors.remove_where("source", "nobody") == 0
    assert memory.vectors.records_where("source", "nobody") == [] and len(list(memory.vectors.every())) == 1
    memory.vectors.clear()
    assert world.qdrant.asked == [] and provider_check.why_not("qdrant") is not None


def test_without_the_file_beside_it_the_service_also_gets_nothing_once_the_yes_is_taken_back(world, agreed, monkeypatch):  # noqa: F811
    def broken(self, beside=""):
        raise OSError("the disk is full")

    monkeypatch.setattr(MemoryManager, "_init_sqlite", broken)
    memory = MemoryManager(graph_backend="memory")
    assert isinstance(memory.vectors, QdrantVectorStore)
    size = memory.vectors.dimension
    memory.vectors.add("one", [1.0] * size, {"text": NEW})
    settings_db.put_category("memory", {"provider_consent": ""})
    world.qdrant.asked.clear()
    memory.vectors.add("two", [1.0] * size, {"text": NEW})
    assert memory.vectors.search([1.0] * size) == [] and sent(world) == [] and "two" not in world.qdrant.records()


def test_the_command_does_not_say_it_stopped_when_the_running_hub_was_started_with_the_yes(world, elsewhere, monkeypatch):  # noqa: F811
    """The hub's own environment names Qdrant. The saved choice, or this terminal's environment, says otherwise."""
    monkeypatch.setenv("VECTOR_BACKEND", "qdrant")
    settings_db.put_category("memory", {"vector_backend": "environment"})
    world.hub.orch.memory = MemoryManager(graph_backend="memory")
    assert command(world, "provider", "qdrant", "--allow", elsewhere)[0] == 0
    assert qdrant_row(world)["agreed"] == "environment"                  # so the page offers no withdrawal either
    monkeypatch.setenv("VECTOR_BACKEND", "")
    code, out, err = command(world, "provider", "--revoke")
    assert code != 0 and "Nothing more is sent" not in out and "VECTOR_BACKEND" in err and consent() == ""
    world.remember(NEW)
    assert sent(world) != []                                             # what the command said is so

    def no_hub(self, path):
        raise HubError(0, "the hub is not running")

    settings_db.put_category("memory", {"provider_consent": elsewhere})
    monkeypatch.setattr(Client, "get", no_hub)
    code, out, _err = command(world, "provider", "--revoke")
    assert code == 0 and "the hub is not running" in out and "VECTOR_BACKEND" in out


def test_a_yes_taken_back_while_a_move_runs_stays_taken_back_when_the_move_fails(world, elsewhere, monkeypatch):  # noqa: F811
    world.remember(OLD)
    world.remember(NEW)
    settings_db.put_category("memory", {"provider_consent": elsewhere})
    real = QdrantVectorStore.add_verified

    def then_the_owner_withdraws(self, *args):
        real(self, *args)
        settings_db.put_category("memory", {"provider_consent": ""})

    monkeypatch.setattr(QdrantVectorStore, "add_verified", then_the_owner_withdraws)
    reply = world.client.post(MOVE, json={"provider": "qdrant", "allow": elsewhere}, headers=ADMIN)
    assert reply.status_code == 502 and consent() == "" and world.qdrant.records() == {}


def test_a_failed_move_also_brings_back_what_had_waited_here_for_the_service(world, elsewhere):  # noqa: F811
    settings_db.put_category("memory", {"vector_backend": "qdrant"})
    world.hub.orch.memory = MemoryManager(graph_backend="memory")
    world.remember(NEW)                                                  # it waits: there is no yes
    settings_db.put_category("memory", {"vector_backend": "sqlite"})
    memory = world.hub.orch.memory = MemoryManager(graph_backend="memory")
    world.remember(OLD)
    world.qdrant.refuse.add("POST /points/search")
    assert world.client.post(MOVE, json={"provider": "qdrant", "allow": elsewhere}, headers=ADMIN).status_code == 502
    waits = list(memory._init_sqlite("qdrant").every())
    assert world.qdrant.records() == {} and [(row["metadata"]["text"], bool(row["vector"])) for row in waits] == [(NEW, True)]


def test_a_text_written_again_after_the_yes_was_taken_back_comes_home_once_in_its_new_form(world, agreed):  # noqa: F811
    memory = world.hub.orch.memory
    [record_id] = world.qdrant.records()
    by_the_command(world)
    assert asyncio.run(memory.remember(NEW, record_id=record_id, metadata={"source": "a chat"})) == record_id
    code, out, err = command(world, "move", "sqlite", "--yes")
    assert code == 0 and ": 1 texts" in out, err
    assert [row["text"] for row in world.recalled(NEW)] == [NEW] and world.qdrant.records() == {}


def test_a_text_the_service_still_has_to_delete_is_not_brought_back_by_a_move(world, agreed):  # noqa: F811
    world.remember(NEW, source="a chat")
    world.qdrant.refuse.add("POST /points/delete")
    with pytest.raises(providers.DeletedLater):
        world.hub.orch.memory.vectors.remove_where("source", "the rental contract")
    by_the_command(world)
    command(world, "move", "sqlite", "--yes")
    assert [row["text"] for row in world.recalled(OLD)] == [NEW] and world.qdrant.records() == {}


def test_an_administrators_pin_of_the_yes_is_named_and_does_not_keep_search_memory_there(world, agreed, monkeypatch, tmp_path):  # noqa: F811
    pins = tmp_path / "managed"
    pins.mkdir()
    (pins / "config.yaml").write_text(f"memory:\n  provider_consent: '{agreed}'\n", encoding="utf-8")
    monkeypatch.setattr(managed_scope, "_TRUST_ANY_OWNER_FOR_TESTS", True)      # the test's user owns its folder
    monkeypatch.setattr(settings_db, "_LAST_VALID_PIN", {})
    monkeypatch.setenv("NERVA_MANAGED_DIR", str(pins))
    managed_scope.invalidate()
    code, out, err = command(world, "provider", "--revoke")
    assert code != 0 and "Nothing more is sent" not in out and "provider_consent" in err
    code, _out, err = command(world, "move", "sqlite", "--yes")
    assert code == 0 and world.qdrant.records() == {}, err
    monkeypatch.delenv("NERVA_MANAGED_DIR")
    managed_scope.invalidate()
