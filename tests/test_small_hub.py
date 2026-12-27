"""Small faults of the hub that reviewers met beside their own work, each with the case that shows it.

One real hub over its HTTP address answers the page's routes and the terminal's own commands."""
from __future__ import annotations

import contextlib
import re
import time

import pytest

from agents.cli import nerva
from agents.core import settings_db
from agents.core.llm import cloud_ledger
from agents.core.llm.tool_protocol import ToolCall
from agents.core.tool_search import (
    TOOL_SEARCH_NAME,
    ToolCatalog,
    ToolSearchConfig,
    lookup,
    plan_disclosure,
)
from tests.test_h076_runtime_control import hub, on_the_hub, running  # noqa: F401
from tests.test_h364_message_model import OWNER, door  # noqa: F401
from tests.test_h385_portal_account import address, terminal  # noqa: F401
from tests.test_h585_tool_search_scale import _catalog, _mcp_row

USAGE = "/api/admin/nous-portal/usage"


# ── every request that used the account ──────────────────────────────────────


def _requests(count: int) -> list[str]:
    """*count* requests of the account, four in each moment, and one of somebody else's; newest first."""
    now, day = time.time(), time.strftime("%Y-%m-%d", time.gmtime())
    rows = [(f"r{n:04d}", now - n // 4) for n in range(count)]
    assert cloud_ledger.standing() is not None                      # makes the file
    with contextlib.closing(cloud_ledger._open_file(make=True)) as db, db:
        db.executemany("INSERT INTO requests (id, day, at, provider, model, kind, task, state, purpose, agent, cost_usd)"
                       " VALUES (?, ?, ?, ?, 'm', 'generation', '', 'settled', 'chat', 'jarvis', 0.001)",
                       [(name, day, at, "nous") for name, at in rows] + [("other", day, now - 3, "openai")])
    return [name for name, _at in rows]


@on_the_hub
async def test_the_owner_can_list_every_request_of_the_account_over_http_page_by_page(door):  # noqa: F811
    names = _requests(250)

    async def page(**query):
        answer = await door.http.get(USAGE, params=query, headers=OWNER)
        assert answer.status_code == 200, answer.text
        return answer.json()

    seen, total, report = [], 250, await page()
    while True:
        seen += [row["id"] for row in report["requests"]]
        assert (report["total"], report["older"], report["cost_usd"]) == (total, 250 - len(seen), pytest.approx(0.25))
        if not report["older"]:
            break
        if len(seen) == 100:                                        # one more is made while he reads
            with contextlib.closing(cloud_ledger._open_file(make=True)) as db, db:
                db.execute("INSERT INTO requests (id, day, at, provider, model, kind, task, state) SELECT 'new', day, at + 60,"
                           " provider, model, kind, task, state FROM requests WHERE id = 'r0000'")
            total = 251
        report = await page(before=seen[-1])
    assert seen == names
    # Any page size cuts a moment in two somewhere and still loses and repeats nothing.
    three = await page(limit=3)
    assert [row["id"] for row in three["requests"]] == ["new", *names[:2]]
    assert [row["id"] for row in (await page(limit=3, before=names[1]))["requests"]] == names[2:5]
    assert (await page(before=names[-1]))["requests"] == []


@on_the_hub
@pytest.mark.parametrize("before", ["r9999", "other", "' OR 1=1 --"])
async def test_a_page_after_a_request_that_is_not_the_accounts_is_refused(door, before):  # noqa: F811
    _requests(5)
    answer = await door.http.get(USAGE, params={"before": before}, headers=OWNER)
    assert answer.status_code == 404 and answer.json()["reason"] == "unknown_request"
    assert (await door.http.get(USAGE, params={"before": before})).status_code in (401, 403)


@on_the_hub
async def test_the_terminal_ends_a_list_with_the_command_for_the_older_requests(door, terminal):  # noqa: F811
    _requests(150)
    first = await terminal("portal", "usage", "--days", "7")
    assert first.code == nerva.EXIT_OK, first.err
    following = re.search(r"… and 50 older: nerva (portal usage --days 7 --before r0099)$", first.out.strip())
    assert following, first.out[-300:]
    rest = await terminal(*following[1].split())
    assert rest.code == nerva.EXIT_OK and "older" not in rest.out and rest.out.count(" · m · ") == 50
    assert "150 request(s)" in rest.out                             # the sums stay those of the whole period
    assert "Nothing older" in (await terminal("portal", "usage", "--before", "r0149")).out
    wrong = await terminal("portal", "usage", "--before", "nobody&days=1")
    assert wrong.code != nerva.EXIT_OK and "No request of this account has that id" in wrong.err


# ── a card of one tool that holds another ────────────────────────────────────


@on_the_hub
async def test_a_card_runs_only_the_tool_that_its_kind_names(door, hub):  # noqa: F811
    """The owner's own request over HTTP can say the two apart: accepted, edited, or let through
    without a question because of a kind that sounds harmless, it runs neither."""
    server, ran = hub.orch.tool_rpc, []

    def note(name):
        async def handler(args):
            ran.append((name, args))
            return {"ok": True}
        return handler

    names = ("small_hub_delete", "small_hub_delete_all")
    for name in names:
        server.register_tool(name, note(name), gated=True, description="A tool of this test.",
                             input_schema={"type": "object", "properties": {"text": {"type": "string"}}})

    async def card(kind, tool, edited=None):
        filed = await door.http.post("/autonomy/tasks", headers=OWNER, json={
            "agent": "jarvis", "kind": kind, "title": "a note", "payload": {"tool": tool, "args": {"text": "x"}}})
        assert filed.status_code == 200, filed.text
        task = filed.json()["task"]
        asked = task["status"] == "blocked"
        if asked:
            for decision in ([{"action": "edit", "payload": edited}] if edited else []) + [{"action": "accept"}]:
                said = await door.http.post(f"/autonomy/tasks/{task['id']}/decision", headers=OWNER, json=decision)
                assert said.status_code == 200, said.text
        await hub.orch.autonomy.tick()
        return asked, hub.orch.autonomy_queue.get(task["id"]).result

    try:
        for kind, asks in (("toolrpc.mcp__mail__send", False), ("toolrpc.note", False), ("toolrpc.mcp__mail__delete", True),
                           ("toolrpc.small_hub_delete", True), ("ToolRPC.small_hub_delete_all", True), ("toolrpc", True),
                           ("toolrpc.small_hub_delete_all.x", True)):
            asked, refused = await card(kind, "small_hub_delete_all")
            assert asked is asks, kind
            assert refused["reason"] == "approval_tool_mismatch" and "Nothing ran" in refused["detail"], (kind, refused)
        asked, swapped = await card("toolrpc.small_hub_delete", "small_hub_delete",
                                    edited={"tool": "small_hub_delete_all", "args": {"text": "x"}})
        assert asked and swapped["reason"] == "approval_tool_mismatch" and ran == []
        assert (await card("toolrpc.small_hub_delete", "small_hub_delete")) == (True, {
            "status": "ok", "tool": "small_hub_delete", "result": {"ok": True}})
        assert ran == [("small_hub_delete", {"text": "x"})]
    finally:
        for name in names:
            server._tools.pop(name, None)


# ── a turn of the terminal ───────────────────────────────────────────────────


@on_the_hub
async def test_the_model_reads_the_terminals_advice_only_in_a_turn_of_nerva_chat(door, hub, terminal):  # noqa: F811
    hub.set("llm", tool_loop_enabled=True)
    said = await terminal("chat", "hello")
    assert said.code == nerva.EXIT_OK and "answer from lm-studio" in said.out, said.err
    assert "You are in a plain terminal (CLI)" in hub.last_prompt(hub.lm)
    await door.say("/chat", "hello", await door.conversation("on-the-page"))
    assert "You are in a plain terminal (CLI)" not in hub.last_prompt(hub.lm)


# ── finding a tool by a plain request ────────────────────────────────────────

_MORE = {
    "github": {"list_pull_requests": "List pull requests in a GitHub repository.",
               "get_pull_request": "Get details of one pull request.",
               "close_issue": "Close an issue."},
    "gmail": {"send_message": "Send an email message from the account.", "search_threads": "Search threads in Gmail.",
              "trash_message": "Move a message to the trash."},
    "todoist": {"add_task": "Add a task to a project.", "list_tasks": "List the tasks of a project.",
                "complete_task": "Mark a task as done."},
    "files": {"write_file": "Write a file.", "read_file": "Read a file."},
    "browser": {"open_page": "Open a page in the browser.", "open_tabs": "Open several tabs.", "close_tab": "Close a tab."},
}
#: A request and the tool it means; "first" where the tool has to come before all others.
_WANTED = [
    ("open pull requests in the repository", "github__list_pull_requests", True),
    ("show me the open pull requests", "github__list_pull_requests", True),
    ("which pull requests are open", "github__list_pull_requests", True),
    ("closed issues of the repository", "github__list_issues", True),
    ("open tasks in the project", "todoist__list_tasks", True),
    ("write an email to Ana", "gmail__send_message", False),
    ("write a mail to my boss", "gmail__send_message", False),
    ("compose an email", "gmail__send_message", True),
    # … and what those words found before
    ("open a pull request for my branch", "github__create_pull_request", True),
    ("merge the open pull request", "github__merge_pull_request", True),
    ("close the issue", "github__close_issue", True),
    ("open the page", "browser__open_page", True),
    ("open tabs", "browser__open_tabs", True),
    ("open these tabs", "browser__open_tabs", True),
    ("write a file", "files__write_file", True),
    ("write the notes to a file", "files__write_file", True),
    ("send an email to Ana", "gmail__send_message", True),
    ("create a github issue", "github__create_issue", True),
]


@pytest.fixture(scope="module")
def offer():
    rows = _catalog() + [_mcp_row(server, tool, text) for server, tools in _MORE.items() for tool, text in tools.items()]
    return plan_disclosure(rows, ToolSearchConfig.from_raw({"mode": "on"}), window_tokens=32_768)


@pytest.mark.parametrize("request_, tool, first", _WANTED, ids=[row[0] for row in _WANTED])
def test_a_plain_request_finds_its_tool_among_six_hundred_others(offer, request_, tool, first):
    answer = lookup(ToolCall(id="1", name=TOOL_SEARCH_NAME, arguments={"query": request_}), offer)
    found = [row["name"] for row in answer["result"]["matches"]]
    assert f"mcp__{tool}" in (found[:1] if first else found), found


def test_a_tool_that_sends_email_does_not_hide_the_one_that_writes_a_file():
    """Among a few tools "email" is the rare word, and only a tool that has it would be shown."""
    rows = [_mcp_row(server, tool, text) for server, tools in _MORE.items() for tool, text in tools.items()]
    few = plan_disclosure(rows, ToolSearchConfig.from_raw({"mode": "on"}), window_tokens=32_768)
    for request_, first in (("write the email to a file", "files__write_file"), ("write the mail into a file", "files__write_file"),
                            ("write an email to Ana", "gmail__send_message")):
        answer = lookup(ToolCall(id="1", name=TOOL_SEARCH_NAME, arguments={"query": request_}), few)
        assert answer["result"]["matches"][0]["name"] == f"mcp__{first}", (request_, answer["result"]["matches"])


def test_a_built_in_tool_that_sends_does_not_hide_the_one_that_writes_a_file():
    rows = [{"name": "post_out", "gated": True, "input_schema": {}, "description": "Send an email, with a file if there is one."},
            _mcp_row("files", "write_file", "Write a file.")]
    found = ToolCatalog(rows).search("write the email to a file")
    assert "mcp__files__write_file" in [entry.name for entry in found]


def test_a_tool_that_opens_what_it_describes_comes_before_the_one_that_lists_it():
    """Its name says "app" and its description "application": "open applications" is still a request to open."""
    rows = [_mcp_row("desktop", "list_apps", "List the applications of this computer."),
            _mcp_row("desktop", "open_app", "Open an application of this computer."),
            _mcp_row("desktop", "open_dashboard", "Open the dashboard, which shows applications, issues and pull requests."),
            *(_mcp_row(server, tool, text) for server, tools in _MORE.items() for tool, text in tools.items())]
    for more in ([], _catalog()):
        offer = plan_disclosure(rows + more, ToolSearchConfig.from_raw({"mode": "on"}), window_tokens=32_768)
        for request_, first in (("open applications", "desktop__open_app"), ("open three applications", "desktop__open_app"),
                                ("list applications", "desktop__list_apps"), ("open pull requests", "github__list_pull_requests")):
            answer = lookup(ToolCall(id="1", name=TOOL_SEARCH_NAME, arguments={"query": request_}), offer)
            assert answer["result"]["matches"][0]["name"] == f"mcp__{first}", (request_, answer["result"]["matches"])


def test_open_before_a_plural_that_no_tool_knows_is_still_a_request_to_open():
    """No tool lists "maps" or "settings": the tool that opens an application is what can serve these."""
    rows = [_mcp_row("desktop", "list_apps", "List the applications of this computer."),
            _mcp_row("desktop", "open_app", "Open an application of this computer."),
            *(_mcp_row(server, tool, text) for server, tools in _MORE.items() for tool, text in tools.items())]
    for more in ([], _catalog()):
        catalog = ToolCatalog(rows + more)
        for request_ in ("open maps", "open settings", "open sticky notes"):
            assert "mcp__desktop__open_app" in [entry.name for entry in catalog.search(request_)], request_
        assert catalog.search("closed issues and open closes")      # a state word in the noun's place
    # Known by its other name is known: these are to be listed.
    mail = ToolCatalog([*rows, _mcp_row("post", "list_emails", "List the emails of an inbox.")])
    assert mail.search("open mails")[0].name == "mcp__post__list_emails"
