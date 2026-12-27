"""H312: ``scripts/media_acceptance.py`` asks a running hub for pictures and a video, waits for the
owner's yes and leaves a receipt. The hub's app answers on a real loopback socket.

The local run uses the computer of ``test_h515_gpu_handoff``: ComfyUI and LM Studio on sockets and
one graphics card. The paid runs use the signed queue of the cloud image and video tests, in which
the services are stand-ins behind the hub's own egress path: no request to one leaves the machine.
"""
from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
from types import SimpleNamespace

import pytest
import uvicorn

from agents.cli.client import HubClient
from scripts import media_acceptance
from tests.test_cloud_image import cloud  # noqa: F401 — the paid picture's queue and stand-in
from tests.test_h382_local_models import box  # noqa: F401
from tests.test_h515_gpu_handoff import CHAT, studio  # noqa: F401
from tests.test_hermes_video_generation import MP4, video  # noqa: F401

ADMIN, USER = "owner-door", "studio-user"


@contextlib.asynccontextmanager
async def served(monkeypatch, orch, queue, worker, *, says_yes=True):
    """The hub on a socket, and an owner who decides each card after it stood there for a moment.
    ``seen`` is what was sent to the hub, ``cards`` what the owner was shown."""
    from agents import web

    monkeypatch.setattr(web, "orch", orch)
    monkeypatch.setattr(web, "USER_TOKEN", USER)
    monkeypatch.setattr(web, "ADMIN_TOKEN", ADMIN)
    monkeypatch.setattr(web, "_admin_configured", lambda: True)
    monkeypatch.setattr(web, "_admin_credential_ok", lambda token: token == ADMIN)
    seen, cards = [], []

    async def watched(scope, receive, send):
        if scope["type"] == "http":
            seen.append((scope["method"], scope["path"]))
        await web.app(scope, receive, send)

    server = uvicorn.Server(uvicorn.Config(watched, host="127.0.0.1", port=0, lifespan="off", log_level="error"))
    serving = asyncio.create_task(server.serve())

    async def owner():
        while True:
            await asyncio.sleep(0.02)
            for task in queue.list(status="blocked"):
                if task.id not in [card.id for card in cards]:
                    cards.append(task)
                    if says_yes:
                        await asyncio.sleep(0.1)
                        await worker.apply_decision(task.id, "accept", decided_by="test owner")
                        await worker.tick()

    deciding = asyncio.create_task(owner())
    while not server.started:
        await asyncio.sleep(0.01)
    port = server.servers[0].sockets[0].getsockname()[1]
    client = HubClient(f"http://127.0.0.1:{port}", admin_token=ADMIN, user_token=USER)
    said = []

    async def run(*argv):
        return await asyncio.to_thread(media_acceptance.main, [*argv, "--poll", "0.03"], client=client, say=said.append)

    try:
        yield SimpleNamespace(run=run, seen=seen, cards=cards, said=said)
    finally:
        deciding.cancel()
        server.should_exit = True
        await asyncio.wait([serving, deciding], timeout=10)
        if deciding.done() and not deciding.cancelled():
            deciding.result()


async def test_one_local_edit_runs_over_a_real_socket_and_leaves_a_receipt(studio, monkeypatch, tmp_path):  # noqa: F811
    studio.chat_model()
    receipt = tmp_path / "receipt.json"
    async with served(monkeypatch, studio.orch, studio.queue, studio.worker) as hub:
        assert await hub.run("--receipt", str(receipt)) == 0, hub.said
    kept = json.loads(receipt.read_text(encoding="utf-8"))
    first, change = kept["steps"]
    assert kept["held"] and first["held"] and change["held"]
    assert (first["width"], first["height"]) == (512, 512) == (change["width"], change["height"])
    assert change["changed_from"] == first["sha256"] != change["sha256"]
    files = {hashlib.sha256(path.read_bytes()).hexdigest() for path in (studio.home / "media" / "generated").glob("*.png")}
    assert files == {first["sha256"], change["sha256"]}                     # what the hub really kept
    # Both pictures went through a card, and the chat model gave up the graphics card for each.
    assert [card.id for card in hub.cards] == [first["task_id"], change["task_id"]]
    assert first["chat_model"] == change["chat_model"] == f"Unloaded for this and loaded again: {CHAT}."
    assert studio.log.count(f"unload {CHAT}") == studio.log.count(f"load {CHAT}") == 2 and CHAT in studio.computer.held
    # Nothing in it tells who or where: no address, no door, no folder.
    assert not any(word in receipt.read_text(encoding="utf-8") for word in ("127.0.0.1", ADMIN, USER, str(tmp_path)))
    assert {path for method, path in hub.seen if method == "POST"} == {"/api/media/generate"}


async def test_a_change_that_spills_out_of_its_rectangle_is_found(studio, monkeypatch):  # noqa: F811
    from agents.core.media_backends import comfyui

    monkeypatch.setattr(comfyui, "_keep_region", lambda _original, generated, _box: generated)
    async with served(monkeypatch, studio.orch, studio.queue, studio.worker) as hub:
        assert await hub.run() == 1
    kept = json.loads(hub.said[-2])
    assert kept["held"] is False and [step["held"] for step in kept["steps"]] == [True, False]
    assert "outside the rectangle" in kept["steps"][1]["why"]


async def test_without_a_yes_nothing_is_made_and_the_script_says_so(studio, monkeypatch):  # noqa: F811
    async with served(monkeypatch, studio.orch, studio.queue, studio.worker, says_yes=False) as hub:
        assert await hub.run("--wait", "0.3") == 3
    assert studio.log == [] and hub.cards[0].status == "blocked"
    assert any("waits for your yes" in line for line in hub.said)


@pytest.mark.parametrize("answers", [True, False])
async def test_a_paid_picture_is_only_proposed_and_costs_one_request_after_the_yes(cloud, monkeypatch, answers):  # noqa: F811
    monkeypatch.setenv("JARVIS_HOME", str(cloud.root))
    orch = SimpleNamespace(cloud_images=cloud.runtime, autonomy_queue=cloud.queue)
    async with served(monkeypatch, orch, cloud.queue, cloud.worker, says_yes=answers) as hub:
        code = await hub.run("--no-local", "--provider", "openai", *(() if answers else ("--wait", "0.3")))
    assert code == (0 if answers else 3), hub.said
    assert len(cloud.requests) == (1 if answers else 0)
    assert not any("decision" in path for _method, path in hub.seen)        # it never says yes itself
    assert "api.openai.com" in json.dumps(hub.cards[0].payload)             # the card names who gets the text
    if answers:
        step = json.loads(hub.said[-2])["steps"][0]
        assert step["held"] and step["made_by"] == "openai" and (step["width"], step["height"]) == (1024, 1024)
        assert "fixture-credential" not in "".join(hub.said)


def _with_tools(video):  # noqa: F811
    from agents.core.autonomy_coordinator import AutonomyCoordinator

    orch = SimpleNamespace(agents={}, autonomy=video.worker, autonomy_queue=video.queue, cloud_videos=video.runtime,
                           intent_log=None, secret_broker=None)
    AutonomyCoordinator(orch)._wire_agent_tool_runtime(action_kernel=video.worker.kernel_gate)
    return orch


async def test_a_paid_video_is_ordered_over_the_hub_and_its_file_comes_back_whole(video, monkeypatch):  # noqa: F811
    monkeypatch.setenv("JARVIS_HOME", str(video.root))
    async with served(monkeypatch, _with_tools(video), video.queue, video.worker) as hub:
        assert await hub.run("--no-local", "--video") == 0, hub.said
    step = json.loads(hub.said[-2])["steps"][0]
    assert step["held"] and step["sha256"] == hashlib.sha256(MP4).hexdigest() and step["mime"] == "video/mp4"
    assert step["cost_usd"]["usd"] == pytest.approx(0.30)
    assert "up to $0.30" in hub.cards[0].title                              # what the owner said yes to
    assert [request.method for request in video.requests].count("POST") == 1


async def test_a_video_the_owner_does_not_want_or_that_has_no_service_costs_nothing(video, monkeypatch):  # noqa: F811
    monkeypatch.setenv("JARVIS_HOME", str(video.root))
    orch = _with_tools(video)
    async with served(monkeypatch, orch, video.queue, video.worker, says_yes=False) as hub:
        assert await hub.run("--no-local", "--video", "--wait", "0.2") == 3
        monkeypatch.delenv("JARVIS_VIDEO_PROVIDER")
        assert await hub.run("--no-local", "--video") == 2
    assert "no service is chosen for videos" in hub.said[-1] and video.requests == []


@pytest.mark.parametrize(("body", "why"), [
    ({"kind": "image", "duration": 5}, "duration requires a video"),
    ({"kind": "video", "cloud": True, "steps": 5}, "a video takes a prompt"),
    ({"kind": "video", "cloud": True, "duration": 31}, ""),
    ({"kind": "video", "cloud": True, "model": "no/such-model"}, "")])
async def test_a_video_request_that_does_not_fit_makes_no_card(video, monkeypatch, body, why):  # noqa: F811
    import httpx

    from agents import web

    monkeypatch.setattr(web, "orch", _with_tools(video))
    monkeypatch.setattr(web, "USER_TOKEN", USER)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=web.app), base_url="http://127.0.0.1") as app:
        answer = await app.post("/api/media/generate", headers={"X-User-Token": USER}, json={"prompt": "a fox", **body})
    assert answer.status_code == 422 and why in answer.text and video.queue.list() == [] and video.requests == []


async def test_a_hub_that_goes_away_leaves_a_receipt_without_its_address(studio, monkeypatch):  # noqa: F811
    async with served(monkeypatch, studio.orch, studio.queue, studio.worker, says_yes=False) as hub:
        plain, calls = HubClient.get, []

        def gone(self, path):
            calls.append(path)
            if len(calls) > 2:
                self.base_url = "http://127.0.0.1:9"
            return plain(self, path)

        monkeypatch.setattr(HubClient, "get", gone)
        assert await hub.run() == 1
    kept = hub.said[-2]
    assert json.loads(kept)["steps"][0]["why"] == "the hub did not answer" and "127.0.0.1" not in kept


async def test_it_says_what_is_missing_instead_of_starting(studio, monkeypatch):  # noqa: F811
    monkeypatch.setenv("JARVIS_LOCAL_IMAGE_GENERATION", "0")
    async with served(monkeypatch, studio.orch, studio.queue, studio.worker) as hub:
        assert await hub.run() == 2
        assert await hub.run("--no-local") == 2
    assert "LOCAL_IMAGE_SETUP.md" in hub.said[0] and hub.cards == []
    said = []
    assert await asyncio.to_thread(media_acceptance.main, [], client=HubClient("http://127.0.0.1:9"), say=said.append) == 2
    assert said[0].startswith("Not started")
