"""H245, H085 with two hubs a person runs: what one says to the other goes over HTTP between two processes."""
from __future__ import annotations

import json
import time
from contextlib import contextmanager

import pytest

from tests.support.fake_openai_server import FakeOpenAIServer
from tests.support.rehearsal_hub import rehearsal

pytestmark = pytest.mark.timeout(480)


@contextmanager
def two_hubs(folder):
    """An installation with two profiles. Each runs its own hub, with its own data and keys."""
    with FakeOpenAIServer() as model, rehearsal(folder, profile="home", model=model, seconds=440) as home:
        laptop = home.beside("laptop")
        for hub in (home, laptop):
            with (hub.data / ".env").open("a", encoding="utf-8") as env:
                env.write("JARVIS_ROOM_PEERS=1\n")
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
    (member,) = home.json("GET", "/api/room-peers")["members"]
    assert member["key_fingerprint"] == laptop.json("GET", "/api/room-peers")["key_fingerprint"]
    accept(home, member["confirm_task_id"], "members", "active")
    return link["id"]


def said(hub, room: str) -> list[str]:
    return [row["text"] for row in hub.json("GET", f"/api/rooms/{room}/history")["history"]]


def test_a_room_outlives_the_hub_that_held_it_and_goes_back_to_it(tmp_path):
    with two_hubs(tmp_path) as (home, laptop):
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
        assert laptop.json("POST", f"/api/rooms/{room}/promote", {"confirm": True, "expected_epoch": 1})["authority_epoch"] == 2
        laptop.json("POST", f"/api/rooms/{room}/message", {"message": "I booked it"})

        home.start(port=port)
        assert laptop.json("POST", f"/api/room-peers/links/{link}/sync")["link"]["copy"]["problem"] == ""
        assert said(home, room) == said(laptop, room) and "I booked it" in said(home, room)
        status, answer = home.request("POST", f"/api/rooms/{room}/message", {"message": "I am back"})
        assert (status, json.loads(answer)["error"]) == (409, "room_not_authority")
        # The way back.
        assert home.json("POST", f"/api/rooms/{room}/promote", {"confirm": True, "expected_epoch": 2})["authority_epoch"] == 3
        home.json("POST", f"/api/rooms/{room}/message", {"message": "I am back"})
        assert laptop.json("POST", f"/api/room-peers/links/{link}/sync")["link"]["copy"]["role"] == "replica"
        assert said(laptop, room) == said(home, room) and "I am back" in said(laptop, room)
