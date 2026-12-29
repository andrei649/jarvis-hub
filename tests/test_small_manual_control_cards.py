"""Faults the writers of the manual met on approval cards and approved plans, through the hub's own routes."""
from __future__ import annotations

import copy
import io
import json
import re
from types import SimpleNamespace

import pytest

from agents.core.tool_arguments import problem
from tests.test_mediate_desktop_and_speak_cards import _approve, hub, screen  # noqa: F401 — fixtures
from tests.test_mediate_owner_approval_kinds import ADMIN, owner  # noqa: F401 — fixture
from tests.test_research_task_mediation import make_queue  # noqa: F401 — fixture
from tests.test_speak_tool import media_env  # noqa: F401 — fixture

OWNER_WORDS = re.compile(r"/approve (\d+) ([0-9a-f]{6})")


@pytest.fixture(autouse=True)
def _files(tmp_path, monkeypatch):
    """A folder the file tools may change, so that the hub offers them."""
    monkeypatch.setenv("JARVIS_FILE_TOOLS", "1")
    monkeypatch.setenv("JARVIS_FILE_ROOTS", str(tmp_path))


CLICK, TYPE = {"name": "Save"}, {"name": "Title", "text": "Ready"}


# ── a plan stops at the first step that did not succeed ──────────────────────

@pytest.mark.asyncio
async def test_after_a_failed_click_nothing_more_of_an_approved_plan_is_carried_out(hub, monkeypatch):  # noqa: F811
    works = hub.screen.perform

    async def perform(action, args):
        done = await works(action, args)
        return {"ok": False, "reason": "element_not_found"} if action == "click" else done

    monkeypatch.setattr(hub.screen, "perform", perform)
    asked = hub.client.post("/api/desktop/run", headers=ADMIN, json={"steps": [
        {"action": "click", "args": CLICK}, {"action": "type", "args": TYPE}, {"action": "type", "args": TYPE}]}).json()
    _approve(hub, asked["task_id"])
    await hub.worker.tick(limit=5)
    assert [name for name, _args in hub.screen.calls] == ["observe", "click"]
    answer = hub.queue.get(asked["task_id"]).result["result"]
    assert answer["ok"] is False
    assert [(row["action"], row["status"]) for row in answer["ran"]] == [
        ("click", "failed"), ("type", "not_run"), ("type", "not_run")]
    assert answer["ran"][0]["reason"] == "element_not_found"
    assert {row["reason"] for row in answer["ran"][1:]} == {"earlier_step_did_not_succeed"}


@pytest.mark.asyncio
@pytest.mark.parametrize("first, status", [
    ({"action": " "}, "failed"),                          # not an action
    ({"action": "click", "args": CLICK}, "blocked"),      # the owner did not agree to it
])
async def test_a_refused_step_stops_the_plan_like_a_failed_one(first, status):
    from agents.core.desktop_operator import GovernedDesktop, NullDesktopDriver

    driver = NullDesktopDriver()
    out = await GovernedDesktop(driver=driver).run([{"action": "screenshot"}, first, {"action": "screenshot"}])
    assert [row["status"] for row in out["ran"]] == ["ran", status, "not_run"]
    assert out["ok"] is False and [call["action"] for call in driver.calls] == ["screenshot"]


# ── no card for a call the tool cannot take ──────────────────────────────────

def _call(rig, tool, args):
    return rig.client.post("/api/toolrpc/call", headers=ADMIN, json={"tool": tool, "args": args}).json()


def _cards(rig):
    return [task.kind for task in rig.queue.list()]


def test_a_call_without_what_the_command_needs_is_refused_before_the_owner_is_asked(hub):  # noqa: F811
    # H219: the target may be left out; the command may not.
    answer = _call(hub, "terminal_run", {"target": "local-host"})
    assert answer["reason"] == "bad_args"
    assert answer["detail"] == "terminal_run needs 'command', which is missing. The owner was not asked and nothing ran."
    said = _call(hub, "terminal_run", {"command": "ls", "target": "local-host", "reason": "to look"})
    assert said["reason"] == "bad_args" and "no argument 'reason'" in said["detail"]
    late = _call(hub, "terminal_run", {"command": "ls", "target": "local-host", "timeout": "private words"})
    assert late["reason"] == "bad_args" and "takes integer for 'timeout'" in late["detail"]
    assert "private words" not in str(late)
    assert _cards(hub) == []
    # An optional argument that is null is one left out, and a call that fits still asks.
    good = _call(hub, "terminal_run", {"command": "ls", "target": "local-host", "cwd": None})
    assert good["reason"] == "approval_required", good
    assert _cards(hub) == ["toolrpc.terminal_run"]


def test_every_gated_tool_of_the_running_hub_refuses_what_its_schema_does_not_know(hub):  # noqa: F811
    server = hub.orch.tool_rpc
    gated = [name for name, spec in server._tools.items() if spec["gated"]]
    assert {"terminal_run", "desktop_run", "file_write", "file_delete", "channel_send", "speak"} <= set(gated)
    for name in gated:
        answer = _call(hub, name, {"not_a_word_of_it": 1})
        assert answer["ok"] is False and answer["reason"] != "approval_required", (name, answer)
        assert server._argument_problem(name, server._tools[name], {"not_a_word_of_it": 1}, {}), name
    assert _cards(hub) == []


@pytest.mark.asyncio
async def test_a_tool_of_an_outside_server_is_held_to_its_own_schema():
    from agents.core.tool_rpc import ToolRPCServer

    asked = []
    server = ToolRPCServer(enqueue=lambda *a, **k: asked.append(k["payload"]["args"]) or len(asked))
    server.register_tool("srv_send", lambda args: args, gated=True, description="", input_schema={
        "type": "object", "required": ["to"], "properties": {"to": {"type": "string", "pattern": "^(a+)+$"}}})
    server._mcp_targets["srv_send"] = ("srv", "send")
    server._tools["srv_send"]["classifier"] = lambda _args: {"class": "write"}
    assert "needs 'to'" in (await server.handle({"tool": "srv_send", "args": {}}))["detail"]
    assert "takes string" in (await server.handle({"tool": "srv_send", "args": {"to": 3}}))["detail"]
    assert asked == []
    # Its schema leaves other names open, and its regular expressions are not run here.
    call = {"to": "a" * 60 + "!", "note": "x"}
    assert (await server.handle({"tool": "srv_send", "args": copy.deepcopy(call)}))["reason"] == "approval_required"
    assert asked == [call]


@pytest.mark.parametrize("schema, value, wrong", [
    ({"type": "integer", "maximum": 5}, 6, "too large (at most 5)"),
    ({"type": "integer"}, 5.0, None),
    ({"type": "integer"}, True, "takes integer"),
    ({"type": ["string", "null"]}, None, None),
    ({"type": "array", "maxItems": 1, "items": {"type": "string"}}, ["a", "b"], "too long (at most 1)"),
    ({"type": "array", "items": {"type": "object", "required": ["n"]}}, [{"n": 1}, {}], "needs '[1].n'"),
    ({"enum": ["a"]}, "b", "does not know that value"),
    ({"type": "string", "pattern": "^/"}, "x", "does not take that form"),
    ({"type": "unheard-of", "anyOf": 3, "required": 7, "properties": []}, {"x": 1}, None),
    ("not a schema", 1, None),
])
def test_a_schema_is_read_as_far_as_it_is_understood(schema, value, wrong):
    found = problem(schema, value)
    assert (found is None) if wrong is None else (found is not None and wrong in found), found


# ── what can be taken back of one request ────────────────────────────────────

def _list(card):
    """What ``nerva approvals list`` prints for *card*."""
    from agents.cli.nerva import Context, main

    out = io.StringIO()
    client = SimpleNamespace(base_url="http://127.0.0.1:1", get=lambda _path: {"pending": [card]})
    assert main(["approvals", "list"], context=Context(environ={}, out=out, err=out,
                                                       client_factory=lambda _env: client)) == 0
    return out.getvalue()


def _asked(rig, tool, args):
    task_id = _call(rig, tool, args)["task_id"]
    [card] = [row for row in rig.client.get("/autonomy/approvals", headers=ADMIN).json()["pending"] if row["id"] == task_id]
    return task_id, card


async def _chat(orch, words):
    from agents.core.approval_commands import approve_command

    principal = SimpleNamespace(channel="telegram", admin=True, scope="dm", sender="42", chat="123")
    return await approve_command(SimpleNamespace(orch=orch, principal=principal, name="approve", args=words))


@pytest.mark.asyncio
async def test_a_file_change_says_that_the_old_file_is_kept_and_a_command_does_not(hub, tmp_path, monkeypatch):  # noqa: F811
    monkeypatch.setenv("JARVIS_TASK_MEDIATION", "enforce")
    task_id, card = _asked(hub, "file_write", {"path": str(tmp_path / "notes.txt"), "content": "new"})
    listed, chat = _list(card), await _chat(hub.orch, str(task_id))
    assert "restorable" in listed and "IRREVERSIBLE" not in listed and "nerva checkpoints restore" in listed
    assert "Effect: restorable." in chat and "nerva checkpoints restore" in chat and "cannot be undone" not in chat
    preview = hub.client.get(f"/api/autonomy/tasks/{task_id}/preview", headers=ADMIN).json()
    assert "restorable" in preview["summary"] and "IRREVERSIBLE" not in preview["summary"]
    # Its tier is what it was: who may approve it, and where, does not change.
    assert card["reversible"] is False and card["risk_tier"] == 3 and "kept as a checkpoint" in card["rollback"]["description"]

    command, card = _asked(hub, "terminal_run", {"target": "local-host", "command": "touch x"})
    assert "IRREVERSIBLE" in _list(card) and "cannot be undone" in await _chat(hub.orch, str(command))

    from agents.core import owner_language

    monkeypatch.setattr(owner_language, "of_the_pages", lambda: owner_language.ROMANIAN)
    chat = await _chat(hub.orch, str(task_id))
    assert "Efect: se poate reface." in chat and "Anulare: Fișierul de dinaintea" in chat and "nerva checkpoints restore" in chat
    assert "nu se poate anula" in await _chat(hub.orch, str(command))


def test_where_a_restore_is_switched_off_the_card_says_so_by_name(hub, tmp_path, monkeypatch):  # noqa: F811
    _task_id, card = _asked(hub, "file_delete", {"path": str(tmp_path / "notes.txt")})
    monkeypatch.setenv("JARVIS_ACTION_KERNEL", "0")
    [card] = hub.client.get("/autonomy/approvals", headers=ADMIN).json()["pending"]
    assert card["kept_copy"]["label"] == "copy kept" and card["kept_copy"]["restorable"] is False
    listed = _list(card)
    assert "set NERVA_ACTION_KERNEL=1 in the hub's .env and restart the hub" in listed and "restorable" not in listed


@pytest.mark.asyncio
@pytest.mark.parametrize("kernel, mode, named", [
    ("0", "off", "NERVA_ACTION_KERNEL=1 and NERVA_TASK_MEDIATION=enforce"),
    ("1", "off", "NERVA_TASK_MEDIATION=enforce"), ("0", "enforce", "NERVA_ACTION_KERNEL=1")])
async def test_a_refused_restore_names_the_switches_it_needs(monkeypatch, kernel, mode, named):
    from agents.core.commands import Principal, build_default_registry

    monkeypatch.setenv("JARVIS_ACTION_KERNEL", kernel)
    orch = SimpleNamespace(autonomy=None, autonomy_queue=SimpleNamespace(mediation_mode=mode), session_id="s")
    said = await build_default_registry().dispatch("/checkpoints restore 1 --execute", orch=orch,
                                                   principal=Principal(channel="web", admin=True))
    told = json.loads(said.reply)
    assert told["reason"] == "approval_executor_unavailable"
    assert f"set {named} in the hub's .env and restart the hub" in told["detail"]


# ── the start of a worker of the board, approved in a chat ───────────────────

@pytest.mark.asyncio
async def test_a_board_worker_is_shown_in_a_chat_and_approved_there(tmp_path, monkeypatch):
    from tests.test_hermes_kanban_dispatcher import OWNER, create, fixture_runtime

    board, orch, _settings, _seen, _calls = fixture_runtime(tmp_path, monkeypatch)
    create(board, title="Sort the invoices", body="Read each invoice and write a table.")
    ref = str((await board.request(OWNER))["queued"][0]["queue_id"])
    shown = await _chat(orch, ref)
    for words in ("Sort the invoices", "Read each invoice and write a table.", "Asked by: jarvis", "board: default",
                  "workspace.path: / ", "not shown, but covered by the code: ", "input_sha256"):
        assert words in shown, shown
    assert "REDACTED" not in shown and "cannot be approved here" not in shown
    code = OWNER_WORDS.search(shown).group(2)
    assert "not this request" in await _chat(orch, f"{ref} 000000")
    assert (await _chat(orch, f"{ref} {code}")).startswith(f"Approved request {ref}")
    assert orch.autonomy_queue.get(int(ref)).status == "approved"


@pytest.mark.asyncio
@pytest.mark.parametrize("where", ["body", "folder", "checksum"])
async def test_a_board_card_that_holds_a_real_secret_stays_out_of_the_chat(tmp_path, monkeypatch, where):
    from agents.core.autonomy import approval_contract, worker_card
    from tests.test_hermes_kanban_dispatcher import OWNER, create, fixture_runtime

    secret = "sk-" + "A1b2C3d4" * 6
    board, orch, _settings, _seen, _calls = fixture_runtime(tmp_path, monkeypatch)
    create(board, body=f"Sign in with {secret}" if where == "body" else "work")
    ref = str((await board.request(OWNER))["queued"][0]["queue_id"])
    card = approval_contract.view(orch, ref)
    if where == "folder":                      # a key with slashes in it is no folder name
        card["args"]["workspace_spec"]["path"] = "/srv/wJalrXUtnFEMI/K7MDENG/bPxRfiCYzEXAMPLEKEY"
    if where == "checksum":
        card["args"]["input_sha256"] = secret  # only what is shaped as a checksum is left out as one
    assert worker_card.fields(card, approval_contract._masked) is not None
    lines, partial = approval_contract.scope_lines(card)
    assert partial == "it holds something that looks secret" and secret not in "\n".join(lines)
    if where == "body":
        said = await _chat(orch, ref)
        assert "cannot be approved here" in said and secret not in said


@pytest.mark.parametrize("folder, shown", [
    ("/home/ana/Documents/MyCoolProject", True), ("/home/ana/Documents/PhDThesisDraft/figures", True),
    ("/home/tester/tmp/jt.aB3dEf/kanban/workspaces/t_9d2b6a35", True),       # a temporary folder's short random part
    ("/srv/wJalrXUtnFEMI/K7MDENG/bPxRfiCYzEXAMPLEKEY", False), ("/srv/q7Rt2LmZx9Kd/Wn4bV8sYp3Hc6Jf", False)])
def test_a_folder_named_in_words_is_shown_and_one_that_is_a_key_is_not(folder, shown):
    from agents.core.autonomy.approval_contract import _masked
    from agents.core.autonomy.worker_card import _folder

    assert _masked(folder) != folder                                    # the scanner alone hides every one of them
    told = _folder(folder, _masked)
    assert (_masked(told) == told) is shown
    assert told.replace(" / ", "/").lstrip("/ ") == folder.lstrip("/")


# ── the language of the card Telegram gets ───────────────────────────────────

@pytest.mark.asyncio
@pytest.mark.parametrize("lang, labels, head", [
    (None, ["Show the request", "Refuse", "Later"], "Decision needed"),
    ("en", ["Show the request", "Refuse", "Later"], "Decision needed"),
    ("ro", ["Arată cererea", "Resping", "Amân"], "Decizie necesară")])
async def test_the_telegram_card_speaks_the_language_chosen_in_the_app(tmp_path, monkeypatch, lang, labels, head):
    from agents.core.appearance import update_appearance
    from tests.approval_contract_fixture import OWNER_CHAT, buttons, make_hub

    monkeypatch.setenv("AUTONOMY_OWNER_CHAT_ID", str(OWNER_CHAT))
    phone = make_hub(tmp_path, monkeypatch)
    try:
        if lang:
            update_appearance({"lang": lang})
        channel = await phone.telegram()
        await phone.worker.notifier(phone.queue.get(phone.ask()))
        card = phone.sent[-1]
        assert [label.split(" ", 1)[1] for label in buttons(card)] == labels
        assert head in card["text"]
        other = "Fără limită de timp" if lang != "ro" else "No time limit"
        assert other not in card["text"]
        await channel.client.aclose()
    finally:
        phone.close()


def test_both_languages_of_the_card_say_the_same_things():
    from agents.core.autonomy.inbox import WORDS

    assert set(WORDS["en"]) == set(WORDS["ro"])
    for key in ("same", "suspect_tail", "cut"):
        assert "{n}" in WORDS["en"][key] and "{n}" in WORDS["ro"][key]
