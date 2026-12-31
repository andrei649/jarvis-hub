"""H231: one line means the same command in the chat and in the quickbar.

Both doors of one booted hub are asked the same line: ``POST /chat`` answers it and
``POST /api/quickbar/resolve`` says what it would be. The quickbar runs nothing.
"""

from __future__ import annotations

import re

import pytest

from tests.slash_hub import GUEST, OWNER, booted, real_doors


@pytest.fixture(scope="module")
def hub(tmp_path_factory):
    with booted(tmp_path_factory.mktemp("h231")) as client:
        yield client


@pytest.fixture(autouse=True)
def _doors():
    real_doors()


@pytest.fixture
def started(hub, monkeypatch):
    """The commands whose handler ran, in order."""
    from agents.core.commands import CommandRegistry

    ran: list[str] = []
    monkeypatch.setattr(CommandRegistry, "_started", staticmethod(lambda canonical: ran.append(canonical.lower())))
    return ran


def chat(hub, line, who=OWNER):
    reply = hub.post("/chat", json={"message": line}, headers=who)
    assert reply.status_code == 200, reply.text
    return reply.json()["reply"]


def plan(hub, line, who=OWNER):
    reply = hub.post("/api/quickbar/resolve", json={"text": line}, headers=who)
    assert reply.status_code == 200, reply.text
    return reply.json()["plan"]


def commands_of(plan):
    return [choice["command"] for choice in plan.get("choices", ()) if choice["kind"] == "command"]


def offered(reply):
    """The commands an unknown-command reply of the chat names, in its order."""
    return re.findall(r"(/[\w-]+(?: [\w-]+)?) \(", reply)


@pytest.mark.parametrize("line", ["/sesion", "/summary", "/memroy", "/unpuase", "/s", "/stadnup", "/tidy-dsk",
                                  "/mornin", "/frobnicat", "/sesion last week"])
def test_an_ambiguous_command_offers_the_same_choices_in_chat_and_quickbar(hub, started, line):
    names = offered(chat(hub, line))
    found = plan(hub, line)
    assert names and commands_of(found) == names
    assert found["kind"] == "unresolved" and started == []


def test_a_choice_keeps_what_was_typed_after_the_name(hub):
    assert plan(hub, "/sesion last week")["choices"][0]["line"] == "/sessions last week"
    assert plan(hub, "/mornin read it")["choices"][0]["line"] == "/bundle morning read it"


def test_a_line_close_to_nothing_offers_nothing_in_either(hub):
    assert offered(chat(hub, "/xyzzyq")) == []
    found = plan(hub, "/xyzzyq")
    assert found["kind"] == "unresolved" and found["choices"] == [] and "xyzzyq" in found["reason"]


@pytest.mark.parametrize("line,name", [
    ("/status", "status"), ("/STATUS", "status"), ("/me", "whoami"), ("/nerva whoami", "whoami"),
    ("/reload_skills", "reload_skills"), ("/reload-skills", "reload_skills"), ("/v", "version")])
def test_an_exact_name_or_alias_is_the_command_the_chat_runs(hub, started, line, name):
    found = plan(hub, line)
    assert (found["kind"], found["name"], found["line"]) == ("command", name, line) and started == []
    chat(hub, line)
    assert started == [name]


@pytest.mark.parametrize("line,origin,command", [
    ("/standup", "quick", "/standup"), ("/morning look", "bundle", "/bundle morning"),
    ("/tidy-desk now", "skill", "/tidy-desk"), ("/tidy_desk now", "skill", "/tidy-desk")])
def test_the_owners_own_names_are_commands_in_the_quickbar_too(hub, line, origin, command):
    found = plan(hub, line)
    assert (found["kind"], found["origin"], found["command"], found["line"]) == ("command", origin, command, line)


def test_a_name_that_is_a_page_and_a_command_is_asked_about_not_picked(hub):
    found = plan(hub, "/memory")
    assert found["kind"] == "ambiguous"
    assert [(c["kind"], c.get("command")) for c in found["choices"]] == [
        ("command", "/memory"), ("navigate", "open memory")]
    assert plan(hub, "open memory")["kind"] == "navigate"           # the words that settle it
    # A page takes no words after its name, so these are the command in both places.
    assert plan(hub, "/memory pending")["name"] == "memory"
    assert plan(hub, "/artifacts")["kind"] == "navigate"            # only a page
    assert plan(hub, "/friday hello")["kind"] == "summon"           # only an agent


def test_a_page_with_a_name_close_to_the_line_is_offered_after_the_commands(hub):
    choices = plan(hub, "/memroy")["choices"]
    kinds = [choice["kind"] for choice in choices]
    assert kinds == sorted(kinds) and choices[-1]["mode"] == "memory"


@pytest.mark.parametrize("line", ["/aprovals", "/restrat", "/memroy", "/tidy-dsk", "/mornin", "/frobnicat"])
def test_a_guest_learns_no_owner_command_in_either(hub, line):
    assert offered(chat(hub, line, GUEST)) == [] == commands_of(plan(hub, line, GUEST))


def test_an_owner_command_a_guest_names_is_refused_in_the_chats_words(hub, started):
    found = plan(hub, "/restart", GUEST)
    assert found["kind"] == "unresolved" and found["reason"] == chat(hub, "/restart", GUEST)
    assert plan(hub, "/memory", GUEST)["kind"] == "navigate"        # the page is still theirs
    assert plan(hub, "/memory pending", GUEST)["reason"] == chat(hub, "/memory pending", GUEST)    # no page has words
    assert started == []


def test_the_name_after_nerva_is_the_one_that_is_unknown(hub):
    assert "/foo" in chat(hub, "/nerva foo") and plan(hub, "/nerva foo")["reason"] == "unknown command /foo"
    assert commands_of(plan(hub, "/nerva sesion")) == offered(chat(hub, "/nerva sesion"))


def test_a_skills_own_words_are_not_put_into_the_suggestion(hub):
    """Its author wrote them, and the reply is stored as the hub's own."""
    assert "IGNORE" not in chat(hub, "/tidy-dsk") + str(plan(hub, "/tidy-dsk"))


def test_a_command_added_while_the_hub_runs_is_found_by_both(hub):
    from agents.core.commands import SlashCommand

    added = hub.orch.commands.register(SlashCommand("zebra", "count stripes", lambda _ctx: "counted"))
    try:
        assert offered(chat(hub, "/zebrra")) == ["/zebra"] == commands_of(plan(hub, "/zebrra"))
        assert plan(hub, "/zebra")["name"] == "zebra"
    finally:
        hub.orch.commands.unregister(added)
    assert plan(hub, "/zebra")["kind"] == "unresolved"


def test_pages_still_open_when_the_commands_have_not_started(hub, monkeypatch):
    monkeypatch.setattr(hub.orch, "commands", None)
    assert plan(hub, "/memory")["kind"] == "navigate"
    found = plan(hub, "/status")
    assert (found["kind"], found["code"]) == ("unresolved", "commands_unavailable")
