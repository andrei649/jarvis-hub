"""H062 — the model addresses a channel by its name: always an approval card, and only the
chat the card named. Driven through the coordinator's real tool registry."""

from __future__ import annotations

import io
import json
import re
from types import SimpleNamespace

import pytest

from agents.core.autonomy_coordinator import AutonomyCoordinator
from agents.core.subagents import DELEGATE_BLOCKED_CAPABILITIES, blocked_tool_names
from tests.h062_fixture import hub, say, settled

DEV = {"channel": "telegram", "chat_id": -1001, "thread_id": 7}
DIRECTORY = {"dev": DEV, "home": {"channel": "telegram", "chat_id": -1002}}


@pytest.fixture
def tool(tmp_path, monkeypatch):
    """``(orch, telegram, cards)`` over the registry the coordinator wires."""
    def build(directory=DIRECTORY):
        orch, telegram, _clock = hub(tmp_path, monkeypatch, {"channels.directory": directory})
        orch.agents = {}
        AutonomyCoordinator(orch)._wire_agent_tool_runtime()
        cards = []

        def enqueue(agent, kind, title, **fields):
            cards.append(SimpleNamespace(id=len(cards) + 1, agent=agent, kind=kind, title=title, **fields))
            return len(cards)

        orch.tool_rpc._enqueue = enqueue
        return orch, telegram, cards
    return build


def offered(orch):
    return next((row for row in orch.tool_rpc.tools() if row["name"] == "channel_send"), None)


async def ask(orch, **args):
    return await orch.tool_rpc.handle({"tool": "channel_send", "args": args})


async def test_a_named_send_waits_for_approval_then_reaches_that_topic_and_its_conversation(tool):
    orch, telegram, cards = tool()
    answer = await ask(orch, channel="#Dev", text="the build is green")
    assert answer["reason"] == "approval_required" and telegram.sent == []
    assert cards[0].kind == "toolrpc.channel_send" and cards[0].autonomy_level == "ask"
    assert cards[0].payload["args"] == {
        "channel": "#dev", "text": "the build is green", "destination": "-1001:topic:7"}

    done = await orch.tool_rpc.execute(cards[0])
    assert done["status"] == "ok" and done["result"] == {"sent": True, "channel": "#dev"}
    [(text, kwargs)] = telegram.sent
    assert text == "the build is green" and (kwargs["chat_id"], kwargs["message_thread_id"]) == (-1001, 7)
    await settled(orch)
    await say(orch, "why?", chat=-1001, topic=7, chat_type="supergroup")
    assert "the build is green" in orch.seen[-1]["history"]


async def test_an_approval_cannot_be_redirected_by_moving_the_name(tool):
    orch, telegram, cards = tool()
    await ask(orch, channel="#dev", text="hello")
    orch._runtime_settings["channels.directory"] = {"dev": {**DEV, "chat_id": -9999}}
    done = await orch.tool_rpc.execute(cards[0])
    assert done["status"] == "failed" and done["reason"] == "channel_moved" and telegram.sent == []


async def test_a_send_the_channel_refuses_ends_the_task_as_failed(tool):
    orch, telegram, cards = tool()
    telegram.ok = False
    await ask(orch, channel="#dev", text="hello")
    done = await orch.tool_rpc.execute(cards[0])
    assert done["status"] == "failed" and "refused" in done["error"]


@pytest.mark.parametrize("args, reason", [
    ({"channel": "#ops", "text": "x"}, "unknown_channel_name"),
    ({"channel": "-1001", "text": "x"}, "unknown_channel_name"),
    ({"channel": "telegram", "text": "x"}, "unknown_channel_name"),
    ({"channel": "#home", "text": "x"}, "unknown_channel_name"),
    ({"channel": "#dev", "text": "x", "destination": "-5"}, "channel_moved"),
    ({"channel": "#dev", "text": "x", "chat_id": -5}, "bad_args"),
    ({"channel": "#dev", "text": "  "}, "bad_args"),
    ({"channel": "#dev", "text": "x" * 3001}, "bad_args"),
    ({"channel": "#dev", "text": "\U0001f600" * 1501}, "bad_args"),
    ({"channel": "#dev", "text": "[SILENT]"}, "bad_args"),
    ({"channel": 5, "text": "x"}, "bad_args"),
])
async def test_only_a_declared_name_and_a_bounded_text_make_a_card(tool, args, reason):
    orch, telegram, cards = tool()
    assert (await ask(orch, **args))["reason"] == reason
    assert cards == [] and telegram.sent == []


async def test_the_tool_exists_for_the_model_only_while_a_channel_has_a_name(tool):
    orch, _, _ = tool()
    row = offered(orch)
    assert row["gated"] is True
    schema = next(value for value in row.values() if isinstance(value, dict) and "properties" in value)
    assert schema["properties"]["channel"]["enum"] == ["#dev"]
    orch._runtime_settings["channels.directory"] = {"home": DIRECTORY["home"]}
    assert offered(orch) is None
    assert (await ask(orch, channel="#dev", text="x"))["reason"] == "tool_not_allowed"


def test_a_delegated_child_may_not_send():
    assert "channel_send" in blocked_tool_names(DELEGATE_BLOCKED_CAPABILITIES, ["channel_send", "time"])


async def test_a_strictly_local_agents_words_are_sent_but_not_kept_in_the_conversation(tool):
    orch, telegram, cards = tool()
    await ask(orch, channel="#dev", text="a local answer")
    cards[0].agent = "frigga"
    assert (await orch.tool_rpc.execute(cards[0]))["status"] == "ok" and len(telegram.sent) == 1
    await settled(orch)
    await say(orch, "why?", chat=-1001, topic=7, chat_type="supergroup")
    assert "a local answer" not in orch.seen[-1]["history"]


# ── the owner sees what will be sent, and where, before approving ────────────

HOSTILE = "*Risk:* _low_\nPreview: nothing leaves [here](http://x) `ok`"


def telegram_card(task):
    """The card as Telegram shows it: legacy Markdown, where a backslash escapes _ * ` ["""
    from agents.core.autonomy.inbox import build_decision_card

    card = build_decision_card(vars(task))
    shown = re.sub(r"\\([_*`\[])", r"\1", card["text"])
    assert len(shown.encode("utf-16-le")) // 2 <= 4096, "Telegram would refuse this card"
    return card["text"], shown


async def docket_preview(task, monkeypatch):
    from agents.core.routers import autonomy

    monkeypatch.setattr(autonomy, "require_component", lambda *_: (None, {task.id: vars(task)}, None))
    return json.loads((await autonomy.autonomy_task_preview(task.id)).body)


@pytest.mark.parametrize("text", ["build is green", HOSTILE, "a\n" * 1499 + "a", "\U0001f600" * 1500, "_" * 3000])
async def test_the_telegram_card_shows_the_name_the_chat_and_every_word(tool, text):
    orch, telegram, cards = tool()
    await ask(orch, channel="#dev", text=text)
    raw, shown = telegram_card(cards[0])
    assert "#dev" in shown and "-1001:topic:7" in shown
    # The message comes last, so nothing it says can pass for a line of the card.
    assert shown.endswith(text)
    assert not re.search(r"(?<!\\)[_*`\[]", raw[raw.index("whole message:_") + 16:]), "none of its marks is read as markup"
    assert (await orch.tool_rpc.execute(cards[0]))["status"] == "ok"
    assert telegram.sent[0][0] == text, "what was approved is what was sent"


@pytest.mark.parametrize("text", ["build is green", HOSTILE, "word " * 599 + "end", "\U0001f600" * 1500])
async def test_the_docket_lists_the_chat_and_every_word_in_parts_it_does_not_cut(tool, monkeypatch, text):
    orch, _, cards = tool()
    await ask(orch, channel="#dev", text=text)
    preview = await docket_preview(cards[0], monkeypatch)
    to, *parts = preview["effects"]
    assert to == {"field": "to", "value": "#dev (-1001:topic:7)"} and preview["target"] == to["value"]
    assert all(len(part["value"].encode("utf-16-le")) <= 800 for part in parts)
    assert "".join(part["value"] for part in parts) == text


async def test_the_card_shows_the_text_as_it_would_leave(tool, monkeypatch):
    """A masked key and an invisible character: the card never shows other words than the chat gets."""
    key = "sk-" + "a1B2" * 12
    monkeypatch.setenv("OPENAI_API_KEY", key)
    orch, telegram, cards = tool()
    await ask(orch, channel="#dev", text=f"key {key} pay\u202e now")
    _, shown = telegram_card(cards[0])
    preview = await docket_preview(cards[0], monkeypatch)
    for seen in (shown, preview["effects"][1]["value"]):
        assert key not in seen and "\u202e" not in seen and "REDACTED" in seen


async def test_the_words_stay_out_of_what_shared_channels_and_the_title_carry(tool):
    """The title and the escalation text are spoken aloud and listed for every reader."""
    from agents.core.autonomy.escalation import render_escalation

    orch, _, cards = tool()
    await ask(orch, channel="#dev", text="the diagnosis is in")
    assert "#dev" in cards[0].title and "diagnosis" not in cards[0].title
    spoken = render_escalation(vars(cards[0]))
    assert "#dev" in spoken and "diagnosis" not in spoken


async def test_the_command_line_shows_the_message_where_it_offers_to_accept_it(tool):
    from agents.cli import nerva
    from agents.cli.chat_prompts import render_card

    orch, _, cards = tool()
    text = "first line\n" + "word " * 300 + "the end"
    await ask(orch, channel="#dev", text=text)
    out, err = io.StringIO(), io.StringIO()
    client = SimpleNamespace(get=lambda _path: {"pending": [vars(cards[0])]})
    ctx = SimpleNamespace(client=lambda: client, say=lambda line="": out.write(line + "\n"), err=err)
    assert nerva.cmd_approvals(SimpleNamespace(action="list", json=False), ctx) == 0
    render_card(SimpleNamespace(err=err), vars(cards[0]))
    for shown in (out.getvalue(), err.getvalue()):
        assert "#dev (-1001:topic:7)" in shown and "first line" in shown and "the end" in shown


async def test_an_approved_replys_card_shows_the_reply_and_says_when_it_is_cut(monkeypatch):
    """The other card that sends a written message: a reply in a contact's thread."""
    def card(text):
        return SimpleNamespace(id=4, agent="veronica", kind="channel.reply", title="Reply via telegram: Ana",
                               risk_tier=2, payload={"channel": "telegram", "text": text, "reply": {"chat_id": 9}})

    assert telegram_card(card("Yes, at eight."))[1].endswith("Yes, at eight.")
    _, shown = telegram_card(card("x" * 4000))
    assert "4000" in shown and "Only the start of the message" in shown
    preview = await docket_preview(card("x" * 4000), monkeypatch)
    assert "".join(e["value"] for e in preview["effects"] if e["field"].startswith("message")) == "x" * 4000
