"""Faults that the writers of the manual met in a chat, each through the hub a person talks to.

One booted hub, one model server on loopback that answers what a test puts in ``hub.say``, and
no other host: the search provider and the weather service are replaced where a request would leave."""
from __future__ import annotations

import json
import os
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

OWNER = {"X-Admin-Token": "manual-chat-owner", "X-User-Token": "manual-chat-user"}
NO_ANSWER = "I finished that turn without an answer to send."


class _Model(ThreadingHTTPServer):
    """An OpenAI-compatible model server that says ``self.say`` and keeps what it was asked."""

    daemon_threads = True

    def __init__(self):
        self.say, self.asked = "an answer", []
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def _send(self, data, kind="application/json"):
                self.send_response(200)
                self.send_header("Content-Type", kind)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def do_GET(self):
                self._send(json.dumps({"data": [{"id": "local-model"}], "models": []}).encode())

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
                outer.asked.append(body)
                message = {"role": "assistant", "content": outer.say}
                usage = {"prompt_tokens": 3, "completion_tokens": 2}
                if body.get("stream"):
                    chunk = {"choices": [{"index": 0, "delta": message, "finish_reason": "stop"}], "usage": usage}
                    return self._send(f"data: {json.dumps(chunk)}\n\ndata: [DONE]\n\n".encode(), "text/event-stream")
                return self._send(json.dumps({"choices": [
                    {"index": 0, "message": message, "finish_reason": "stop"}], "usage": usage}).encode())

        super().__init__(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.serve_forever, args=(0.02,), daemon=True).start()


@pytest.fixture(scope="module")
def booted(tmp_path_factory):
    from agents import web
    from agents.core import checkpoint, settings_db
    from agents.core.memory import session_index

    before, home, model = dict(os.environ), tmp_path_factory.mktemp("manual_chat"), _Model()
    with pytest.MonkeyPatch.context() as patch:
        for name, value in {
            "JARVIS_HOME": str(home / "data"), "JARVIS_USER_HOME": str(home / "own"),
            "JARVIS_ADMIN_TOKEN": OWNER["X-Admin-Token"], "JARVIS_USER_TOKEN": OWNER["X-User-Token"],
            "JARVIS_LM_STUDIO_URL": f"http://127.0.0.1:{model.server_address[1]}", "JARVIS_LLM_WARMUP": "0",
            "GEMINI_API_KEY": "", "ANTHROPIC_API_KEY": "",
        }.items():
            patch.setenv(name, value)
        patch.setattr(settings_db, "DB_PATH", home / "settings.db")
        patch.setattr(checkpoint, "CHECKPOINT_DIR", home / "checkpoints")
        settings_db.init_db(force=True)
        settings_db.put_category("memory", {"session_titles": False})
        patch.setattr(session_index, "index_session", lambda *_a, **_k: None)
        with TestClient(web.app) as client:
            client.portal.call(web.orch.heartbeat_scheduler.scheduler.pause)
            yield SimpleNamespace(client=client, orch=web.orch, model=model, settings=settings_db)
    model.shutdown()
    model.server_close()
    os.environ.clear()
    os.environ.update(before)


@pytest.fixture
def hub(booted, monkeypatch):
    booted.model.say = "an answer"
    booted.model.asked.clear()
    booted.searched = []

    async def ask(provider, query, max_results):
        booted.searched.append(query)
        return [{"title": "A page", "url": "https://page.example/p", "snippet": "324 metres", "tainted": True}]

    plugin = booted.orch.plugins["websearch"]
    plugin._search_cache.clear()
    monkeypatch.setattr(plugin, "_ask", ask)
    yield booted
    booted.settings.put_category("llm", {"tool_loop_enabled": False})


def _reply(hub, path, message, **more) -> dict:
    """What the page shows for one message: the text, and the lines beside it."""
    answer = hub.client.post(path, headers=OWNER, json={"message": message, **more})
    assert answer.status_code == 200, answer.text
    if path == "/chat":
        return answer.json()
    events = [json.loads(line[5:]) for line in answer.text.splitlines() if line.startswith("data:") and line[5:].strip() != "[DONE]"]
    end = next(event for event in reversed(events) if event.get("type") == "end")
    return {**end, "reply": end.get("text") or end.get("reply") or ""}


def _model_saw(hub) -> str:
    return json.dumps(hub.model.asked)


# ── an answer that claims a deed ─────────────────────────────────────────────


@pytest.mark.parametrize("path", ["/chat", "/chat/stream"])
@pytest.mark.parametrize("message", [
    "python3 -m http.server",                         # one specialist, not Jarvis
    "check my email inbox and draft a strategy",      # several, and a merge
])
def test_a_message_the_model_did_not_answer_is_not_answered_as_done(hub, path, message):
    hub.model.say = ""
    got = _reply(hub, path, message)
    assert got["reply"].startswith(NO_ANSWER), got["reply"]


def test_what_jarvis_said_stands_when_the_other_agents_said_nothing():
    import asyncio

    from agents.core.agent import Agent

    jarvis = Agent.__new__(Agent)
    jarvis.id, jarvis.llm_router = "jarvis", None
    for said, want in (({"jarvis": "It is noon.", "friday": ""}, "It is noon."), ({"friday": ""}, ""), ({}, ""),
                       ({"jarvis": "x", "friday": "Rain."}, "[friday]: Rain.")):
        assert asyncio.run(jarvis.synthesize(said, None)) == want


# ── a message sent out by a word in it ───────────────────────────────────────


@pytest.mark.parametrize("path", ["/chat", "/chat/stream"])
def test_with_the_tools_off_no_word_sends_a_message_to_the_search_service(hub, path):
    for message in ("Find the height of the Eiffel tower", "Caută pe net prețul unui ceainic",
                    "Search the web for kettles", "do some research on heat pumps"):
        got = _reply(hub, path, message)
        assert got["reply"] == "an answer" and not got.get("notices")
    assert hub.searched == []


@pytest.mark.parametrize("path", ["/chat", "/chat/stream"])
def test_with_the_tools_on_only_the_question_is_sent_and_the_answer_shows_it(hub, path):
    hub.settings.put_category("llm", {"tool_loop_enabled": True})
    got = _reply(hub, path, "My name is Ada and I live on Elm Street.\nFind the height of the Eiffel tower, and tell it "
                            "to my sister. My bank is Elm Bank.")
    assert hub.searched == ["the height of the Eiffel tower"]
    assert [row["text"] for row in got["notices"] if row["code"] == "web_searched"] == [
        "Searched the web for: the height of the Eiffel tower"]
    assert "324 metres" in _model_saw(hub)


def test_a_search_that_gave_nothing_is_not_shown_as_one_that_did(hub, monkeypatch):
    hub.settings.put_category("llm", {"tool_loop_enabled": True})

    async def down(*_args):
        raise OSError("unreachable")

    monkeypatch.setattr(hub.orch.plugins["websearch"], "_ask", down)
    got = _reply(hub, "/chat", "Find the best kettle")
    assert [row["text"] for row in got["notices"] if row["code"] == "web_searched"] == [
        "A web search for this gave no result: the best kettle"]


def test_with_the_tools_on_a_sentence_that_asks_for_no_search_sends_none(hub):
    hub.settings.put_category("llm", {"tool_loop_enabled": True})
    for message in ("I can't find my keys", "Research shows that naps help, do you agree?",
                    "Find the mistake in this sentence: he go home", "Search my notes for kettle"):
        _reply(hub, "/chat", message)
    assert hub.searched == []


def test_a_search_never_goes_out_for_a_bare_it_for_the_owners_own_things_or_with_what_to_do_next(hub):
    """"Google it" names nothing, an email of Ada is on no search service, and what the owner does
    with the answer, or why, is not the question."""
    hub.settings.put_category("llm", {"tool_loop_enabled": True})
    for message in ("What is the latest on Tesla? Search online", "google it", "Find out", "find and replace foo with bar",
                    "Find the email from Ada about the divorce", "Search the vault for soup", "Caută în notițe ceainic"):
        _reply(hub, "/chat", message)
    assert hub.searched == []
    for message in ("Find a restaurant in Cluj and book it for me under Ada Pop", "Find a kettle and email it to ada@page.example",
                    "Find a flight to Rome because Ada is ill", "Find the address of Elm Bank, they owe me 500 euro",
                    "Search the web for my notes app"):
        _reply(hub, "/chat", message)
    assert hub.searched == ["a restaurant in Cluj", "a kettle", "a flight to Rome", "the address of Elm Bank", "my notes app"]


def test_the_search_asks_the_agent_that_answers_and_its_tools(hub, monkeypatch):
    hub.settings.put_category("llm", {"tool_loop_enabled": True})
    offered = hub.orch.agent_tool_runtime.offered_names
    monkeypatch.setattr(hub.orch.agent_tool_runtime, "offered_names",
                        lambda agent: offered(agent) - ({"web_search"} if agent == "frigga" else set()))
    _reply(hub, "/chat", "Find the best kettle", agent="frigga")
    assert hub.searched == []
    _reply(hub, "/chat", "Find the best kettle", agent="vision")
    assert hub.searched == ["the best kettle"]


def test_a_stored_value_in_the_question_is_not_sent(hub, monkeypatch):
    hub.settings.put_category("llm", {"tool_loop_enabled": True})
    broker = SimpleNamespace(redact=lambda text: text.replace("hunter22", "***"))
    monkeypatch.setattr(hub.orch.tool_rpc, "_secrets", broker)
    _reply(hub, "/chat", "Find who uses hunter22")
    assert hub.searched == []


def test_the_weather_service_gets_the_place_and_not_the_rest_of_the_message(hub, monkeypatch):
    asked = []

    async def get_weather(place=""):
        asked.append(place)
        return "sunny"

    monkeypatch.setattr(hub.orch.plugins["weather"], "get_weather", get_weather)
    for message in ("what's the weather in New York, my sister Ada lives there", "Cum e vremea la Brașov mâine?",
                    "will it rain or is the weather fine tomorrow", "weather in St. Moritz and tell Ada about it",
                    "weather in Paris where my sister lives", "weather in Rome tell Ada I am ill", "Weather in Ulm. My name is Ada",
                    "vremea în București pentru mâine", "weather in new york when ada lands", "weather in Rio de Janeiro Saturday",
                    "what is the weather in Paris, Texas?"):
        _reply(hub, "/chat", message)
    assert asked == ["New York", "Brașov", "", "St. Moritz", "Paris", "Rome", "Ulm", "București", "new york", "Rio de Janeiro",
                     "Paris, Texas"]


# ── an ordinary sentence taken for a skill's command ─────────────────────────


def _taken(hub, text):
    found = hub.orch.skills.parse_command(text)
    return found and (found[1], found[2])


def test_an_ordinary_sentence_goes_to_an_agent_and_not_to_a_skill(hub):
    for message in ("Check my security logs for a strange login", "Status of my order, please?",
                    "Services in our town are awful", "Ports are blocked at the hotel, what can I do",
                    "Devices my kids could use at school", "Brief me on the meeting", "Brief summary of War and Peace",
                    "Disk drives or tapes for a backup?", "RAM trucks: are they reliable?", "Threats in an email I got"):
        got = _reply(hub, "/chat", message)
        assert got["reply"] == "an answer", message


@pytest.mark.parametrize("text, want", [
    ("check ollama", ("check", "ollama")), ("Check the ollama service?", ("check", "the ollama service?")),
    ("check postgres", None), ("cpu usage", ("cpu", "usage")), ("disk /", ("disk", "/")), ("disk usage", ("disk", "usage")),
    ("services", ("services", "")), ("services running", ("services", "running")), ("status now", ("status", "now")), ("firewall status", ("firewall", "status")),
    ("ports open now", ("ports", "open now")), ("brief Cluj", ("brief", "cluj")), ("brief", ("brief", "")),
    ("brief New York", ("brief", "new york")),
])
def test_what_a_built_in_skill_was_asked_for_it_still_does(hub, text, want):
    assert _taken(hub, text) == want


def test_disk_keeps_the_path_it_was_asked_for(hub, monkeypatch):
    module = next(s for s in hub.orch.skills.skills.values() if s.path.name == "system_monitor").module
    monkeypatch.setattr(module, "_collect_disks", lambda ps, path=None: [{"error": f"asked for {path}"}])
    assert [_reply(hub, "/chat", text)["reply"] for text in ("disk /", "disk usage", "disk")] == [
        "Error: asked for /", "Error: asked for None", "Error: asked for None"]


def test_a_known_service_is_checked_however_it_is_named(hub, monkeypatch):
    module = next(s for s in hub.orch.skills.skills.values() if s.path.name == "system_monitor").module
    monkeypatch.setattr(module, "_check_service", lambda name, cfg: {"status": "up", "port": cfg["port"], "name": name})
    assert _reply(hub, "/chat", "Check the ollama service?")["reply"] == "ollama: UP on port 11434"


@pytest.mark.parametrize("skill, command, yes, no", [
    ("health", "summary", ["7", "7 days", "3 zile"], ["of this article", "please, of chapter 2"]),
    ("health", "analyze", ["7, 8, 6.5"], ["this text", "2024, what a year"]),
    ("calendar", "today", ["please", "schedule"], ["I feel tired", "was awful"]),
    ("calendar", "free", ["tomorrow at 3pm?", "mâine la 15:30"], ["the hostages", "software for photos"]),
    ("content", "draft", ["linkedin|Hello|Text"], ["a letter to my landlord"]),
    ("email_triage", "triage", ["invoices", "unread from Ada"], ["these bug reports for me", "means what in a hospital"]),
])
def test_an_optional_skill_leaves_an_ordinary_sentence_to_an_agent(skill, command, yes, no):
    import importlib.util
    from pathlib import Path

    from agents.core.skills import loader

    source = Path(__file__).resolve().parents[1] / "optional-skills" / skill / "main.py"
    spec = importlib.util.spec_from_file_location(f"optional_{skill}", source)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    held = SimpleNamespace(module=module, name=skill)
    assert all(loader._takes(held, command, args) for args in yes)
    assert not any(loader._takes(held, command, args) for args in no)


# ── nothing to verify ────────────────────────────────────────────────────────


def test_a_skill_that_is_only_a_page_has_nothing_to_verify_and_did_not_fail(hub, tmp_path, monkeypatch):
    import io

    from agents.cli.nerva import Context, main
    from agents.core.skills.loader import Skill

    page = tmp_path / "meeting-action-items"
    page.mkdir()
    (page / "SKILL.md").write_text("# Meeting action items\n\n> Lists who does what.\n", encoding="utf-8")
    broken = tmp_path / "broken"
    broken.mkdir()
    (broken / "main.py").write_text("raise RuntimeError\n", encoding="utf-8")
    for folder in (page, broken):
        monkeypatch.setitem(hub.orch.skills.skills, folder.name, Skill(folder.name, folder, {}))

    class Client:
        def post(self, path, body):
            answer = hub.client.post(path, headers=OWNER, json=body)
            assert answer.status_code == 200, answer.text
            return answer.json()

    def run(*argv):
        out, err = io.StringIO(), io.StringIO()
        code = main(["skills", "verify", *argv],
                    context=Context(environ={}, out=out, err=err, inp=io.StringIO(), client_factory=lambda _: Client()))
        return code, out.getvalue()

    code, said = run("meeting-action-items")
    assert code == 0 and "nothing to verify" in said and "no commands of its own" in said and "FAILED" not in said
    code, said = run("meeting-action-items", "--json")
    assert code == 0 and json.loads(said)["passed"] is None
    code, said = run("broken")                        # its program is there and did not load
    assert code == 1 and "FAILED" in said


# ── the two settings of drafted skills ───────────────────────────────────────


def _learned(hub, words):
    """The model ends its answer with the note that asks Nerva to keep a skill of it."""
    hub.model.say = f"Sorted. [learn: {words} | open the list, sort it | sort_it]"
    before = set(hub.orch.skills.skills)
    _reply(hub, "/chat", "hello, sort the list")
    offered = "[learn:" in _model_saw(hub)
    hub.model.asked.clear()
    return set(hub.orch.skills.skills) - before, offered


def test_nerva_drafts_skills_by_itself_only_while_the_owner_lets_it(hub):
    put = hub.settings.put_category
    try:
        put("skills", {"auto_generate": False})
        assert _learned(hub, "sort the shopping list") == (set(), False)
        put("skills", {"auto_generate": True, "max_skills": 1})
        first, offered = _learned(hub, "sort the shopping list")
        assert len(first) == 1 and offered
        assert _learned(hub, "sort the guest list") == (set(), False)          # one is kept already
        put("skills", {"max_skills": 0})                                        # no limit
        assert len(_learned(hub, "sort the guest list")[0]) == 1
        put("skills", {"auto_generate": False})                                 # what is asked for is still written
        asked = hub.orch.skills.generate_skill("jarvis", "sort the reading list", ["open it"],
                                               write_origin="assistant_tool", procedure_agents=["jarvis"])
        assert asked
        assert not hub.orch.skills.generate_skill("review", "sort the wine list", ["open it"],
                                                  write_origin="background_review", procedure_agents=["all"])
    finally:
        put("skills", {"auto_generate": True, "max_skills": 50})


# ── the owner's Obsidian notes ───────────────────────────────────────────────


ORDINARY = {
    "Aliases.md": "aliases:\n  - Mum's soup\n  - \"The: soup\"\n  - '[[Soup]]'\n  - [[Soup]]\ncssclasses:\n- wide\n- soup-page",
    "Dinner.md": "title: Dinner (2024)\ntags:\n  - food/soup",
    "Salt.md": "title: Salt & pepper, what now?! It's fine\ncreated: 2026-12-24 10:30",
    "Empty.md": "aliases:\ntags: []\nup: [[Soup]]",
}
#: What stays out: a header that hides its privacy label, or that could be read two ways.
WITHHELD = {
    "Private.md": "privacy: private", "PrivateList.md": "privacy:\n  - private", "PrivateItem.md": "aliases:\n  - privacy: private",
    "PrivateTag.md": "!!str privacy: private", "PrivateAnchor.md": "&a privacy: private",
    "PrivateAfterList.md": "aliases:\n  - soup\nprivacy: private", "Block.md": "summary: |\n  soup with leeks",
    "Map.md": "title: Dinner: the plan (2024)", "Merge.md": "title: *other", "ListAfterValue.md": "aliases: soup\n  - more (soup)",
}


@pytest.fixture
def notes(tmp_path, monkeypatch):
    from agents.core.routers import jarvis_os

    root = tmp_path / "Vault"
    root.mkdir()
    for name, header in {**ORDINARY, **WITHHELD}.items():
        (root / name).write_text(f"---\n{header}\n---\n\nkettleword in {name}\n", encoding="utf-8")
    monkeypatch.setenv(jarvis_os.VAULT_ENV, str(root))
    engine = jarvis_os._engine()
    engine.invalidate_brain_cache()
    yield root
    engine.invalidate_brain_cache()


def test_ordinary_obsidian_notes_are_read_and_the_ones_that_cannot_be_are_named(hub, notes):
    graph = hub.client.get("/api/os/brain", headers=OWNER).json()
    seen = {node.get("relPath") for node in graph["nodes"]}
    assert set(ORDINARY) <= seen and not seen & set(WITHHELD)
    assert next(n for n in graph["nodes"] if n.get("relPath") == "Dinner.md")["title"] == "Dinner (2024)"
    status = hub.client.get("/api/os/status", headers=OWNER).json()
    unread = {row["path"] for row in status["unreadNotes"]}
    assert {"Block.md", "Map.md", "Merge.md", "ListAfterValue.md"} <= unread <= set(WITHHELD)
    assert not [name for name in unread if name.startswith("Private")]     # only counted, also in the graph
    assert len(unread) == status["filterReasons"]["format"] and "unreadNotes" not in graph["indexStatus"]
    for name in WITHHELD:
        assert hub.client.get("/api/os/brain/note", params={"relPath": name}, headers=OWNER).status_code == 404


def test_the_owners_notes_come_before_nervas_own_documents(hub, notes, monkeypatch):
    monkeypatch.setenv("JARVIS_OS_REPOSITORY_DOCS", "1")
    # A note that shares its name with a document of Nerva, and one that says the words once.
    (notes / "README.md").write_text("# Mine\n\nfastapi hub, said once\n", encoding="utf-8")
    (notes / "Other.md").write_text("# Other\n\nmy fastapi hub\n", encoding="utf-8")
    found = hub.client.get("/api/os/brain/retrieve", params={"q": "nerva fastapi hub"}, headers=OWNER).json()["attachments"]
    assert len(found) == 4
    first = {row["name"]: row["text"] for row in found[:2]}
    assert set(first) == {"README.md", "Other.md"} and "said once" in first["README.md"]


# ── what the program says of itself ──────────────────────────────────────────


def _nerva(hub, *argv, typed=""):
    """`nerva …` in this process, with the hub's routes behind it."""
    import io

    from agents.cli.nerva import Context, main

    class Client:
        def __getattr__(self, method):
            def ask(path, *body, **_more):
                answer = getattr(hub.client, method)(path, headers=OWNER, **({"json": body[0]} if body else {}))
                assert answer.status_code == 200, answer.text
                return answer.json()
            return ask

    out, err = io.StringIO(), io.StringIO()
    code = main(list(argv), context=Context(environ={}, out=out, err=err, inp=io.StringIO(typed),
                                            client_factory=lambda _: Client()))
    return code, out.getvalue(), err.getvalue()


def test_a_remote_server_is_refused_with_its_switch_before_the_question(hub, monkeypatch):
    monkeypatch.setenv("JARVIS_MCP_HTTP_CLIENT", "0")
    for more in ((), ("--yes",)):
        code, out, err = _nerva(hub, "mcp", "install", "linear", *more, typed="y\n")
        assert code == 1 and "mcp.linear.app" in out and "Start it" not in out
        assert "remote MCP servers are switched off" in err and "JARVIS_MCP_HTTP_CLIENT=1" in err
    monkeypatch.setenv("JARVIS_MCP_HTTP_CLIENT", "1")
    code, out, _err = _nerva(hub, "mcp", "install", "linear", typed="n\n")
    assert "Start it and list its tools? [y/N]" in out and "not installed" in out


def test_the_help_of_the_board_speaks_of_nerva_alone():
    import argparse

    from agents.core.kanban.cli_parser import build_parser

    root = argparse.ArgumentParser(prog="nerva")
    pages, todo = [], [build_parser(root.add_subparsers())]
    while todo:
        parser = todo.pop()
        pages.append(parser.format_help())
        for action in parser._actions:
            if isinstance(action, argparse._SubParsersAction):
                todo += set(action.choices.values())
    text = "\n".join(pages)
    assert len(pages) > 40 and "docs/manual/board.md" in pages[0]
    for foreign in ("hermes", "nousresearch", "gateway start"):
        assert foreign not in text.lower(), foreign


def test_the_board_names_the_agents_of_this_hub_in_nervas_words(hub, monkeypatch):
    setting = hub.orch.get_setting
    monkeypatch.setattr(hub.orch, "get_setting", lambda key, *more: key == "llm.kanban" or setting(key, *more))
    for argv in (["init"], ["assignees"]):
        answer = hub.client.post("/api/kanban/command", headers=OWNER, json={"argv": argv}).json()
        assert answer.get("ok") is True, answer
        said = answer["output"]
        assert "hermes" not in said.lower() and "gateway" not in said
    assert "jarvis" in said


def test_labels_claim_only_what_the_program_does():
    from agents.core import credential_catalog, host_probe, settings_db

    assert "PyGObject with AT-SPI on Linux" in host_probe.REFUSAL_HINTS["desktop_dependency_unavailable"]
    gmail = next(row for row in credential_catalog._REST if row.id == "account.gmail")
    assert "draft" not in str(gmail)
    label = next(row["label"] for row in settings_db.DEFAULTS if (row["category"], row["key"]) == ("pets", "image_backend"))
    assert "same built-in drawing" in label and "none asks a picture model" in label


def test_the_three_drawing_sets_of_a_companion_are_what_the_page_says(hub):
    drawn = [hub.client.post("/api/pets/hatch/generate", headers=OWNER, json={"prompt": "a small owl", "image_backend": name}).json()
             for name in ("procedural-pixel", "svg-synth", "local-vlm")]
    assert [len(job["drafts"]) for job in drawn] == [4, 4, 4]
    assert hub.model.asked == []                              # no model was asked for a picture


def test_the_files_page_is_told_why_it_has_no_folder(hub, tmp_path, monkeypatch):
    for listed, value in ((False, ""), (True, str(tmp_path / "missing"))):
        monkeypatch.setenv("JARVIS_FILE_BROWSER_DIRS", value)
        got = hub.client.get("/api/files/roots", headers=OWNER).json()
        assert got["listed"] is listed and got["separator"] == os.pathsep and got["supported"] is True
        assert got["roots"] == [] or not listed
