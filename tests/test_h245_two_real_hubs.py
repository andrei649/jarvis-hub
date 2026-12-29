"""H245, H085, H246, H475, H658 with two hubs a person runs: what one says to the other goes over HTTP between two processes."""
from __future__ import annotations

import json
import time
from contextlib import contextmanager

import pytest

from tests.support.fake_openai_server import FakeOpenAIServer
from tests.support.rehearsal_hub import rehearsal
from tests.support.telegram_sink import TelegramSink

pytestmark = pytest.mark.timeout(480)


@contextmanager
def two_hubs(folder, *, laptop_settings: str = "", settings: str = ""):
    """An installation with two profiles. Each runs its own hub, with its own data, keys and model server."""
    with (FakeOpenAIServer() as model, FakeOpenAIServer() as other,
          rehearsal(folder, profile="home", model=model, seconds=440) as home):
        laptop = home.beside("laptop")
        home.model, laptop.model = model, other
        env = laptop.data / ".env"
        env.write_text(env.read_text(encoding="utf-8").replace(model.url, other.url) + laptop_settings, encoding="utf-8")
        for hub in (home, laptop):
            with (hub.data / ".env").open("a", encoding="utf-8") as env:
                env.write("JARVIS_ROOM_PEERS=1\n" + settings)
            hub.start()
            # An accepted card waits for the worker's next look: every minute, unless the owner sets less.
            hub.json("PUT", "/api/admin/settings/system", {"values": {"autonomy_tick": 15}})
        yield home, laptop


def accept(hub, card: int, kind: str, status: str) -> None:
    """The owner accepts the card, and the hub's worker does what it says."""
    code, answer = hub.request("POST", f"/autonomy/tasks/{card}/decision", {"action": "accept"})
    assert code == 200, answer
    end = time.monotonic() + 100                      # the first look is a minute after the start
    while (now := hub.json("GET", "/api/room-peers")[kind][-1]["status"]) != status:
        assert time.monotonic() < end, (now, hub.last_lines())
        time.sleep(0.2)


def join(home, laptop, room: str, permissions: list[str]) -> str:
    """The laptop is invited to the room at home, by its owner's hand on both sides. Its link."""
    asked = home.json("POST", "/api/room-peers/invitations", {
        "room_id": room, "member_id": "laptop", "permissions": permissions, "target_url": f"http://127.0.0.1:{home.port}"})
    accept(home, asked["task_id"], "invitations", "approved")
    bundle = home.json("POST", f"/api/room-peers/invitations/{asked['invitation']['id']}/bundle", {})
    link = laptop.json("POST", "/api/room-peers/links", {"bundle": bundle["bundle"]})["link"]
    member = home.json("GET", "/api/room-peers")["members"][-1]
    assert member["key_fingerprint"] == laptop.json("GET", "/api/room-peers")["key_fingerprint"]
    accept(home, member["confirm_task_id"], "members", "active")
    return link["id"]


def said(hub, room: str) -> list[str]:
    return [row["text"] for row in hub.json("GET", f"/api/rooms/{room}/history")["history"]]


@pytest.fixture(scope="module")
def pair(tmp_path_factory):
    """Two hubs for the stories that need nothing special of them; each makes a room of its own."""
    with two_hubs(tmp_path_factory.mktemp("pair")) as hubs:
        yield hubs


def test_a_room_outlives_the_hub_that_held_it_and_goes_back_to_it(pair):
    home, laptop = pair
    room = home.json("POST", "/api/rooms", {"name": "Trip"})["room"]["id"]
    home.json("POST", f"/api/rooms/{room}/message", {"message": "Lisbon in May?"})
    link = join(home, laptop, room, ["follow", "stand_in"])
    copied = laptop.json("PUT", f"/api/room-peers/links/{link}/follow", {"on": True})["link"]["copy"]
    assert (copied["role"], copied["epoch"], copied["problem"]) == ("replica", 1, "") and said(laptop, room) == said(home, room)
    status, answer = laptop.request("POST", f"/api/rooms/{room}/message", {"message": "a copy takes no message"})
    assert (status, json.loads(answer)["error"]) == (409, "room_not_authority")

    port = home.port
    home.kill()
    assert laptop.json("POST", f"/api/room-peers/links/{link}/sync")["link"]["copy"]["problem"] == "transport_failed"
    status, answer = laptop.request("POST", f"/api/rooms/{room}/promote", {"confirm": True, "expected_epoch": 7})
    assert (status, json.loads(answer)["error"]) == (409, "stale_epoch")
    # H475: home may only be out of reach, and the laptop cannot tell. The owner can.
    status, answer = laptop.request("POST", f"/api/rooms/{room}/promote", {"confirm": True, "expected_epoch": 1})
    assert (status, json.loads(answer)["error"]) == (409, "holder_may_write")
    assert laptop.json("POST", f"/api/rooms/{room}/promote", {
        "confirm": True, "expected_epoch": 1, "holder_off": True})["authority_epoch"] == 2
    laptop.json("POST", f"/api/rooms/{room}/message", {"message": "I booked it"})

    # Home starts again, and the laptop's next round may come before or after this: home takes no message either way.
    home.start(port=port)
    status, answer = home.request("POST", f"/api/rooms/{room}/message", {"message": "I am back"})
    assert status == 409 and json.loads(answer)["error"] in ("holder_unconfirmed", "room_not_authority", "room_fenced"), answer
    assert laptop.json("POST", f"/api/room-peers/links/{link}/sync")["link"]["copy"]["problem"] == ""
    assert not [one["name"] for one in home.json("GET", "/api/rooms")["rooms"] if "only here" in one["name"]]
    assert said(home, room) == said(laptop, room) and "I booked it" in said(home, room)
    status, answer = home.request("POST", f"/api/rooms/{room}/message", {"message": "I am back"})
    assert (status, json.loads(answer)["error"]) == (409, "room_not_authority")
    # The way back: home waits for the laptop's next round, half a minute at most, and the laptop lets go first.
    assert home.json("POST", f"/api/rooms/{room}/promote", {"confirm": True, "expected_epoch": 2})["authority_epoch"] == 3
    home.json("POST", f"/api/rooms/{room}/message", {"message": "I am back"})
    assert laptop.json("POST", f"/api/room-peers/links/{link}/sync")["link"]["copy"]["role"] == "replica"
    assert said(laptop, room) == said(home, room) and "I am back" in said(laptop, room)


def test_h658_two_running_hubs_exchange_messages_in_order_until_the_member_is_revoked(pair):
    home, laptop = pair
    # What the laptop is never to see: another room, an earlier message, what home knows about its owner, the room's description.
    other = home.json("POST", "/api/rooms", {"name": "Private"})["room"]["id"]
    home.json("POST", f"/api/rooms/{other}/message", {"message": "MARK-OTHER-ROOM"})
    home.json("POST", "/chat", {"message": "Remember this: MARK-MEMORY is the code of the garage"})
    room = home.json("POST", "/api/rooms", {"name": "Trip", "agents": ["jarvis", "friday"]})["room"]["id"]
    home.json("POST", f"/api/rooms/{room}/message", {"message": "MARK-EARLIER"})
    link = join(home, laptop, room, ["message", "read"])
    path = f"/api/room-peers/links/{link}/messages"
    assert laptop.json("GET", path)["said"] == []

    # Two messages, the first of them sent twice, while home answers slowly.
    asked = len(home.model.requests)
    # The member's conversation goes on, so the second question comes with the first; the newest word decides.
    home.model.reply = lambda _system, prompt: (time.sleep(0.4), "re bravo" if "bravo" in prompt else "re alpha")[1]
    one = laptop.json("POST", path, {"text": "@friday alpha", "client_event_id": "event-0001"})["message"]
    assert laptop.json("POST", path, {"text": "@friday alpha", "client_event_id": "event-0001"})["message"]["seq"] == one["seq"]
    two = laptop.json("POST", path, {"text": "bravo", "client_event_id": "event-0002"})["message"]
    assert two["seq"] > one["seq"]
    said: list[dict] = []

    def all_there():
        said.extend(laptop.json("GET", f"{path}?after={said[-1]['seq'] if said else 0}&wait=5")["said"])
        return len(said) >= 4

    until(laptop, all_there)
    assert [row["seq"] for row in said] == sorted({row["seq"] for row in said}) and len(said) == 4
    assert [(row["text"], row["from"]) for row in said if row["from"]["kind"] == "member"] == [
        (text, {"kind": "member", "name": "laptop", "you": True}) for text in ("@friday alpha", "bravo")]
    answers = [row for row in said if row["from"]["kind"] == "agent"]
    assert [(row["answers"], row["from"]["name"]) for row in answers] == [(one["seq"], "friday"), (two["seq"], "jarvis")]
    assert "re alpha" in answers[0]["text"] and "re bravo" in answers[1]["text"]
    read = json.dumps([row["body"] for row in home.model.requests[asked:]], ensure_ascii=False)
    assert "MARK-" not in json.dumps(said) and "MARK-" not in read and "alpha" in read

    # Revoked while an answer is being written and the laptop waits for it: it gets neither, and home keeps the room.
    home.model.reply = lambda _system, _prompt: (time.sleep(3), "MARK-LATE")[1]
    laptop.json("POST", path, {"text": "three", "client_event_id": "event-0003"})
    member = home.json("GET", "/api/room-peers")["members"][-1]
    home.json("DELETE", f"/api/room-peers/members/{member['id']}")
    for method, body in (("GET", None), ("POST", {"text": "four", "client_event_id": "event-0004"})):
        status, answer = laptop.request(method, path, body)
        assert status in (403, 409) and json.loads(answer)["reason"] in ("membership_revoked", "link_revoked"), answer
        assert b"MARK-LATE" not in answer
    assert laptop.json("GET", "/api/room-peers")["links"][-1]["status"] == "revoked"
    kept = [row["text"] for row in home.json("GET", f"/api/rooms/{room}/history")["history"]]
    assert "three" in kept and "four" not in kept


def test_a_message_to_the_bot_of_one_hub_is_answered_by_the_other(tmp_path):
    """Ana writes to the bot of the laptop. Home, which has no bot, answers; the laptop's own model is never asked."""
    ana = 1000
    with TelegramSink(tmp_path) as sink:
        chat = sink.chat(ana)
        settings = sink.settings(token="1:rehearsal") + f"TELEGRAM_ALLOWED_USER_IDS={ana}\nAUTONOMY_OWNER_CHAT_ID={ana}\n"
        with two_hubs(tmp_path, laptop_settings=settings) as (home, laptop):
            room = home.json("POST", "/api/rooms", {"name": "Family", "description": "Speak for home."})["room"]["id"]
            link = join(home, laptop, room, ["message"])
            given = laptop.json("PUT", f"/api/room-peers/links/{link}/chats", {"chats": [{"channel": "telegram", "chat": str(ana)}]})
            assert given["link"]["chats"] == [{"channel": "telegram", "chat": str(ana)}]
            sent, asked = len(chat.lines()), len(laptop.model.requests)
            sink.say(ana, "When does the train leave?")
            end = time.monotonic() + 90
            while len(chat.lines()) <= sent:
                assert time.monotonic() < end, (home.last_lines(), laptop.last_lines())
                time.sleep(0.2)
            history = home.json("GET", f"/api/rooms/{room}/history")["history"]
            assert [(row["role"], row["agent"]) for row in history] == [("user", "laptop"), ("assistant", "jarvis")]
            assert history[0]["text"] == "When does the train leave?" and history[1]["text"][:40] in chat.lines()[sent]
            read = json.dumps([row["body"] for row in home.model.requests], ensure_ascii=False)
            assert "Speak for home." in read and "When does the train leave?" in read
            assert "train" not in json.dumps([row["body"] for row in list(laptop.model.requests)[asked:]], ensure_ascii=False)

            # Home is gone: Ana reads that, and the laptop does not answer in its place.
            home.kill()
            sent = len(chat.lines())
            sink.say(ana, "And the next one?")
            end = time.monotonic() + 90
            while len(chat.lines()) <= sent:
                assert time.monotonic() < end, laptop.last_lines()
                time.sleep(0.2)
            assert "cannot be reached now, so your message was not delivered" in chat.lines()[sent]
            assert "next one" not in json.dumps([row["body"] for row in list(laptop.model.requests)[asked:]], ensure_ascii=False)


def test_a_conversation_goes_on_at_the_other_hub_and_comes_back(tmp_path):
    with two_hubs(tmp_path) as (home, laptop):
        room = home.json("POST", "/api/rooms", {"name": "Home"})["room"]["id"]
        link = join(home, laptop, room, ["sessions"])
        laptop.json("POST", "/chat", {"message": "We think of Lisbon"})
        trip = laptop.json("GET", "/sessions/page")["sessions"][0]["id"]
        given = laptop.json("POST", "/api/room-peers/conversations", {"session_id": trip, "link_id": link})["conversation"]
        assert (given["state"], given["epoch"]) == ("away", 1)
        (there,) = home.json("GET", "/api/room-peers/conversations")["conversations"]
        asked = len(laptop.model.requests)
        assert "is at Home now" in laptop.json("POST", "/chat", {"message": "And May?", "session_id": trip})["reply"]
        assert len(laptop.model.requests) == asked                    # no model saw it

        home.json("POST", "/chat", {"message": "Booked for May", "session_id": there["session_id"]})
        read = json.dumps(home.model.requests[-1]["body"], ensure_ascii=False)
        assert "We think of Lisbon" in read and "Booked for May" in read
        # The laptop is started again meanwhile: the conversation is still at home.
        port = laptop.port
        laptop.kill()
        laptop.start(port=port)
        assert "is at Home now" in laptop.json("POST", "/chat", {"message": "And May?", "session_id": trip})["reply"]
        back = laptop.json("POST", f"/api/room-peers/conversations/{trip}/back", {})["conversation"]
        assert (back["state"], back["epoch"]) == ("back", 2)
        laptop.json("POST", "/chat", {"message": "So what did we book?", "session_id": back["came_back_as"]})
        read = json.dumps(laptop.model.requests[-1]["body"], ensure_ascii=False)
        assert "We think of Lisbon" in read and "Booked for May" in read
        assert "went back to the hub it came from" in home.json(
            "POST", "/chat", {"message": "More?", "session_id": there["session_id"]})["reply"]



def until(hub, look, seconds: float = 100):
    end = time.monotonic() + seconds
    while not (found := look()):
        assert time.monotonic() < end, hub.last_lines()
        time.sleep(0.2)
    return found


def waits(hub, kind: str) -> dict:
    """The card of this kind that waits for the owner of *hub*."""
    return until(hub, lambda: next((row for row in hub.json("GET", "/autonomy/tasks?status=blocked")["tasks"] if row["kind"] == kind), None))


def test_a_task_for_another_hub_is_answered_there_and_told_in_the_chat_that_asked(tmp_path):
    """H246: the laptop's agent asks the hub at home, both owners decide, and the answer comes back into the chat."""
    with two_hubs(tmp_path, settings="JARVIS_A2A_ENABLED=1\n") as (home, laptop):
        secret = home.json("POST", "/api/a2a/peers", {"peer_id": "laptop", "name": "Laptop"})["secret"]
        laptop.json("POST", "/api/a2a/peers", {"peer_id": "home", "name": "Home"})
        laptop.json("PUT", "/api/a2a/peers/home/outbound", {
            "url": f"http://127.0.0.1:{home.port}", "token": secret, "known_as": "laptop", "allow_lan": True})
        assert laptop.json("GET", "/api/a2a/peers")["peers"][0]["outbound"]["auth"] == "signed"
        for hub in (home, laptop):
            hub.json("PUT", "/api/admin/settings/llm", {"values": {"tool_loop_enabled": True}})

        call = {"name": "a2a_call", "arguments": json.dumps({"agent": "home", "message": "What do I pack for Lisbon?"})}
        laptop.model.tool_choice = lambda payload: None if any(row.get("role") == "tool" for row in payload["messages"]) else {
            "index": 0, "finish_reason": "tool_calls", "message": {"role": "assistant", "content": "", "tool_calls": [
                {"id": "call-1", "type": "function", "function": call}]}}
        laptop.json("POST", "/chat", {"message": "Ask home what to pack"})
        chat = laptop.json("GET", "/sessions/page")["sessions"][0]["id"]
        card = waits(laptop, "toolrpc.a2a_call")
        assert "Lisbon" in json.dumps(card["payload"]) and home.json("GET", "/api/a2a/inbox")["inbox"] == []
        laptop.json("POST", f"/autonomy/tasks/{card['id']}/decision", {"action": "accept"})

        card = waits(home, "a2a.task")
        assert "Laptop asks jarvis: What do I pack for Lisbon?" in card["title"]
        home.model.reply = lambda _system, _prompt: "An umbrella."
        # The hub at home is started again before its owner decides: the task still waits.
        port = home.port
        home.kill()
        home.start(port=port)
        home.json("POST", f"/autonomy/tasks/{card['id']}/decision", {"action": "accept"})
        row = until(laptop, lambda: next((row for row in laptop.json("GET", "/api/a2a/sent")["sent"] if row["state"] == "done"), None))
        assert row["reply"] == "An umbrella."
        asked = next(request["body"] for request in reversed(home.model.requests) if "What do I pack for Lisbon?" in json.dumps(request["body"]))
        offered = {tool["function"]["name"] for tool in asked.get("tools") or []}
        assert offered <= {"echo", "time", "todo"}, offered              # a guest from outside
        told = until(laptop, lambda: next((turn["content"] for turn in laptop.json("GET", f"/sessions/{chat}/transcript")["turns"]
                                           if "An umbrella." in turn["content"]), None))
        assert told.startswith('Home answered the task "What do I pack for Lisbon?"') and "\n> An umbrella." in told
