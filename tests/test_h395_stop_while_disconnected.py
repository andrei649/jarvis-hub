"""H395 — Stop pressed while the page is disconnected ends the turn, and nothing later runs by itself.

The whole journey over the real routes, with no option turned on: a reply is being written, its page
is gone, a correction and two more messages were sent, the person presses Stop, and the hub is
restarted. What was visible is there, the correction went to no model, both messages wait, and the
chosen one is sent once however often it is asked for.
"""
import asyncio
import time

from agents.cli import repl
from agents.cli.client import HubError
from tests.test_h060_hold_after_stop import OWNER, SID, hub, terminal, texts  # noqa: F401 - hub and terminal are fixtures
from tests.test_h064_lifecycle_commands import rig, users  # noqa: F401 - rig is a fixture
from tests.test_h140_reattach_after_reload import send_then_lose_the_page
from tests.test_h678_incomplete_turns import PART, SLOW, chat, cut, resumed  # noqa: F401 - chat is a fixture

TURN = "a" * 32


async def test_a_disconnected_turn_is_stopped_and_only_what_is_resumed_by_hand_runs_once(chat):  # noqa: F811
    await send_then_lose_the_page(chat, message=SLOW, frames=2, session=SID, **OWNER)
    await asyncio.wait_for(chat.running.wait(), 4)
    steered = (await chat.post("/chat/steer", {"message": "not that notebook", "turn_id": TURN})).json()
    assert steered["ok"] is True and steered["steering"]["position"] == 1
    behind = asyncio.create_task(chat.say("first follow-up", turn="2" * 32))
    await asyncio.sleep(0.05)
    assert await chat.stop(turn_id=TURN) == {"ok": True, "interrupted": 1, "held": True}
    assert (await behind)["held"] | {"id": ""} == {"state": "held", "id": "", "number": 1, "waiting": 1}
    second = (await chat.say("second follow-up", turn="3" * 32))["held"]
    assert (second["state"], second["number"]) == ("held", 2)

    chat.restart()
    assert cut(await resumed(chat)) == [(SLOW, PART.rstrip())]
    shown = await chat.held()
    assert shown["paused"] is True
    assert texts(shown) == [(1, "first follow-up", "held"), (2, "second follow-up", "held")]
    assert chat.asked == [SLOW], "neither the restart nor opening the chat sent anything"

    ask = {"text": "second follow-up", "held_id": second["id"]}
    replies = await asyncio.gather(chat.say(**ask, turn="4" * 32), chat.say(**ask, turn="5" * 32))
    replies.append(await chat.say(**ask, turn="4" * 32))            # and once more, after a lost answer
    assert sorted(reply.get("held", {}).get("state", "ran") for reply in replies) == ["already_sent", "already_sent", "ran"]
    assert chat.asked == [SLOW, "second follow-up"]
    assert await users(chat.orch, SID) == [SLOW, "second follow-up"]
    assert not any("not that notebook" in prompt for prompt in chat.prompts)
    assert texts(await chat.held()) == [(1, "first follow-up", "held")]

    # Resume is explicit too: new messages run, and the one that waits stays the person's choice.
    assert (await chat.post("/chat/held/resume", {"session_id": SID})).json()["paused"] is False
    assert (await chat.say("a new one"))["reply"].endswith("answer")
    assert texts(await chat.held()) == [(1, "first follow-up", "held")] and len(chat.asked) == 3


async def test_what_is_typed_in_the_terminal_while_a_stop_waits_for_the_hub_is_sent_only_by_hand(chat, terminal, monkeypatch):  # noqa: F811
    monkeypatch.setattr(repl, "STOP_RETRY_EVERY", 0.6)
    terminal.submit(SLOW)
    await asyncio.wait_for(chat.running.wait(), 5)
    terminal.submit("typed before")
    with monkeypatch.context() as cut_off:
        def no_answer(path, *args, **kwargs):
            if path != "/chat/interrupt":
                return post(path, *args, **kwargs)
            terminal.wire.loop.call_soon_threadsafe(chat.finish.set)    # the reply ends by itself: a late Stop pauses nothing
            time.sleep(0.6)
            raise HubError(502, "bad gateway")                          # what a proxy says for a hub out of reach

        post = terminal.wire.post
        cut_off.setattr(terminal.wire, "post", no_answer)
        await asyncio.to_thread(terminal.on_ctrl_c, "")
    await terminal.shows("beside the blue one")
    # The hub is back before the Stop is offered again.
    terminal.submit("typed after")
    terminal.release_queue()                # the Enter that sent the line
    await terminal.shows("2 queued message(s) held: Enter sends them")
    assert chat.asked == [SLOW] and [item.message for item in terminal.queue] == ["typed before", "typed after"]
    terminal.release_queue()
    for _ in range(200):
        if len(chat.asked) == 3:
            break
        await asyncio.sleep(0.02)
    assert chat.asked == [SLOW, "typed before", "typed after"]
