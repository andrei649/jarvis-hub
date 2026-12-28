"""H598: the owner stops a picture, sees where one comes from, and asks again after a provider failed.

Everything goes through the hub's routes, queue, worker and Action Kernel. The local pictures come from
a ComfyUI of the real shape on a loopback socket; the providers are transports that answer, fail or hang.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
from types import SimpleNamespace

import httpx
import pytest
from fastapi import FastAPI

from agents import web
from agents.core import image_cancel
from agents.core.media_backends.comfyui import ComfyUIBackend
from agents.core.routers import _component, autonomy, multimodal
from tests.support.fake_comfyui import FakeComfyUI
from tests.test_cloud_image import cloud as cloud
from tests.test_cloud_image import png
from tests.test_h382_local_models import box as box
from tests.test_h486_denial_counting import _observed, _tally, _turn
from tests.test_h515_gpu_handoff import CHAT
from tests.test_h515_gpu_handoff import OWNER as STUDIO_OWNER
from tests.test_h515_gpu_handoff import studio as studio
from tests.test_image_mediation_composition import composed as composed

USER = {"X-User-Token": "picture-user"}
OWNER = {**USER, "X-Admin-Token": "picture-owner"}


async def until(check, what):
    for _ in range(500):
        if check():
            return
        await asyncio.sleep(0.01)
    raise AssertionError(f"never happened: {what}")


class Hub:
    """The hub's own routes over one rig, and its worker."""

    def __init__(self, client, orch, worker, queue):
        self.client, self.orch, self.worker, self.queue = client, orch, worker, queue

    async def propose(self, **body):
        answer = await self.client.post("/api/media/generate", headers=OWNER, json={"kind": "image", **body})
        assert answer.status_code == 202, answer.text
        return answer.json()["task_id"]

    async def approve(self, number):
        answer = await self.client.post(f"/autonomy/tasks/{number}/decision", headers=OWNER, json={"action": "accept"})
        assert answer.status_code == 200, answer.text

    async def make(self, **body):
        number = await self.propose(**body)
        await self.approve(number)
        await self.worker.tick()
        return number

    async def read(self, number, what=""):
        answer = await self.client.get(f"/api/media/generation-tasks/{number}{what}", headers=OWNER)
        assert answer.status_code == 200, answer.text
        return answer.json()

    async def press(self, number, what, headers=OWNER):
        return await self.client.post(f"/api/media/generation-tasks/{number}/{what}", headers=headers)


def served(monkeypatch, orch):
    monkeypatch.setattr(web, "USER_TOKEN", "picture-user")
    monkeypatch.setattr(web, "ADMIN_TOKEN", "picture-owner")
    for module in (_component, autonomy, multimodal):
        monkeypatch.setattr(module, "get_orch", lambda: orch)
    app = FastAPI()
    app.include_router(multimodal.router)
    app.include_router(autonomy.router)
    return httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url="http://test")


@pytest.fixture
async def here(composed, monkeypatch):
    """Pictures made on this computer, without and with enforced mediation."""
    from agents.core import image_generation_runtime

    monkeypatch.setattr(image_cancel, "_running", {})
    comfy = FakeComfyUI()
    monkeypatch.setattr(image_generation_runtime, "ComfyUIBackend", ComfyUIBackend)
    monkeypatch.setenv("JARVIS_COMFYUI_URL", comfy.url)
    async with served(monkeypatch, composed.orch) as client:
        hub = Hub(client, composed.orch, composed.worker, composed.queue)
        hub.comfy, hub.root, hub.coordinator, hub.kernel = comfy, composed.root, composed.coordinator, composed.kernel
        try:
            yield hub
        finally:
            comfy.close()


@pytest.fixture
async def paid(cloud, monkeypatch):
    """The same routes over a paid provider."""
    monkeypatch.setenv("JARVIS_HOME", str(cloud.root))
    monkeypatch.setattr(image_cancel, "_running", {})
    orch = SimpleNamespace(autonomy=cloud.worker, autonomy_queue=cloud.queue, cloud_images=cloud.runtime)
    async with served(monkeypatch, orch) as client:
        hub = Hub(client, orch, cloud.worker, cloud.queue)
        hub.cloud, hub.root = cloud, cloud.root
        yield hub


def pictures(root):
    return sorted((root / "media" / "generated").glob("*.png"))


# ── cancel ───────────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("approved", [False, True])
async def test_a_picture_that_waits_or_is_approved_is_cancelled_before_anything_is_sent(here, approved):
    number = await here.propose(prompt="a boat")
    if approved:
        await here.approve(number)
    stopped = await here.press(number, "cancel")
    assert stopped.status_code == 200, stopped.text
    assert stopped.json()["state"] == "cancelled"
    assert stopped.json()["note"] == "Cancelled before it was sent. Nothing was made."
    assert (await here.worker.tick())["ran"] == 0 and here.comfy.log == []
    # No yes brings it back, and a second press finds what the first did.
    late = await here.client.post(f"/autonomy/tasks/{number}/decision", headers=OWNER, json={"action": "accept"})
    assert late.status_code >= 400
    assert (await here.press(number, "cancel")).json()["state"] == "cancelled"
    # Nor is it the owner's "no" in the week's figures and on Today's receipt.
    from agents.core.day_report import build_day_report
    from agents.core.observability.north_star import compute_north_star

    week, today = compute_north_star(here.queue), build_day_report(None, here.queue)
    assert (week["raw"]["rejected"], week["proposal_funnel"]["rejected"], week["guardrails_ok"]) == (0, 0, True)
    assert today["counts"]["rejected"] == 0 and [row["status"] for row in today["actions"]] == ["not_counted"]


async def test_a_picture_being_made_is_cancelled_and_only_its_own_job_is_ended(here):
    here.comfy.finish.clear()
    number = await here.propose(prompt="a boat")
    await here.approve(number)
    working = asyncio.create_task(here.worker.tick())
    await until(lambda: len(here.comfy.running) == 1 and "prompt" in here.comfy.log, "the job in ComfyUI")
    mine = here.comfy.running[0]
    await asyncio.sleep(0.05)
    here.comfy.running.append("somebody-elses-job")
    stopped = await here.press(number, "cancel")
    assert stopped.json()["state"] == "cancelled", stopped.text
    assert "ended the job" in stopped.json()["note"]
    # The worker itself goes on, and the task is settled.
    assert (await asyncio.wait_for(working, 5))["ran"] == 1
    assert here.queue.get(number).status == "done"
    assert [line for line in here.comfy.log if "interrupt" in line] == [f"interrupt {mine}"]
    assert here.comfy.running == ["somebody-elses-job"]
    assert pictures(here.root) == []
    assert here.queue.all_capability_outcome_stats() == {}
    # A hub that starts again does not make it, and the next picture is made as ever.
    here.coordinator._wire_agent_tool_runtime(action_kernel=here.worker.kernel_gate)
    here.comfy.running.clear()
    here.comfy.finish.set()
    assert (await here.worker.tick())["ran"] == 0
    assert (await here.read(await here.make(prompt="another boat")))["state"] == "ready"
    assert here.comfy.log.count("prompt") == 2


async def test_a_job_that_still_waits_in_the_image_program_is_taken_out_of_its_queue(here):
    here.comfy.finish.clear()
    here.comfy.running.append("somebody-elses-job")
    number = await here.propose(prompt="a boat")
    await here.approve(number)
    working = asyncio.create_task(here.worker.tick())
    await until(lambda: len(here.comfy.running) == 2, "the job in ComfyUI")
    mine = here.comfy.running[1]
    await asyncio.sleep(0.05)
    assert (await here.press(number, "cancel")).json()["state"] == "cancelled"
    await asyncio.wait_for(working, 5)
    assert f"delete {[mine]}" in here.comfy.log and not any("interrupt" in line for line in here.comfy.log)


async def test_a_cancel_while_the_job_is_being_handed_over_still_ends_that_job(here):
    here.comfy.finish.clear()
    here.comfy.answer_after.clear()
    number = await here.propose(prompt="a boat")
    await here.approve(number)
    working = asyncio.create_task(here.worker.tick())
    await until(lambda: here.comfy.running, "the job in ComfyUI")
    pressed = asyncio.create_task(here.press(number, "cancel"))
    await until(lambda: any((here.root / "media" / "image_approvals").glob("*.cancel")), "the marker")
    assert (await here.read(number))["state"] == "cancelling"
    await asyncio.sleep(0.05)
    here.comfy.answer_after.set()                       # only now does ComfyUI say the job's number
    assert (await asyncio.wait_for(pressed, 5)).json()["note"].startswith("Cancelled. The image program has ended")
    await asyncio.wait_for(working, 5)
    assert here.comfy.running == [] and "stopped" in here.comfy.log


async def test_an_image_program_that_goes_on_is_said_and_its_picture_is_not_kept(here, monkeypatch):
    from agents.core.image_generation_runtime import LocalImageRuntime

    monkeypatch.setattr(LocalImageRuntime, "_STOP_SECONDS", 0.3)
    here.comfy.finish.clear()
    here.comfy.deaf = True
    number = await here.propose(prompt="a boat")
    await here.approve(number)
    working = asyncio.create_task(here.worker.tick())
    await until(lambda: here.comfy.running, "the job in ComfyUI")
    await asyncio.sleep(0.05)
    stopped = (await here.press(number, "cancel")).json()
    assert stopped["state"] == "cancelled" and "did not confirm" in stopped["note"]
    here.comfy.finish.set()
    await asyncio.wait_for(working, 5)
    await until(lambda: "drawn" in here.comfy.log, "ComfyUI's late picture")
    assert pictures(here.root) == [] and (await here.read(number))["state"] == "cancelled"


async def test_a_picture_that_was_made_is_not_cancelled_and_stays(here):
    number = await here.make(prompt="a boat")
    late = await here.press(number, "cancel")
    assert late.status_code == 409 and late.json()["reason"] == "already_over"
    assert (await here.read(number))["state"] == "ready" and len(pictures(here.root)) == 1
    assert not list((here.root / "media" / "image_approvals").glob("*.cancel"))


async def test_a_cancel_against_a_picture_just_published_says_that_it_is_kept(here, monkeypatch):
    """The stop comes after the picture was published and before the task says so."""
    from agents.core.media_gen import MediaGenManager

    kept = asyncio.Event()

    async def slow(self, kind, prompt, opts, made=MediaGenManager._generate_local):
        out = await made(self, kind, prompt, opts)
        kept.set()
        await asyncio.sleep(0.3)
        return out

    monkeypatch.setattr(MediaGenManager, "_generate_local", slow)
    number = await here.propose(prompt="a boat")
    await here.approve(number)
    working = asyncio.create_task(here.worker.tick())
    await asyncio.wait_for(kept.wait(), 5)
    late = await here.press(number, "cancel")
    await asyncio.wait_for(working, 5)
    assert late.status_code == 409 and late.json()["reason"] == "already_made"
    assert (await here.read(number))["state"] == "ready"


async def test_a_stop_from_another_process_keeps_the_picture_out(here, monkeypatch):
    """That process cannot reach the running job, only the marker that this one reads."""
    here.comfy.finish.clear()
    number = await here.propose(prompt="a boat")
    await here.approve(number)
    working = asyncio.create_task(here.worker.tick())
    await until(lambda: here.comfy.running, "the job in ComfyUI")
    with monkeypatch.context() as elsewhere:
        elsewhere.setattr(image_cancel, "_running", {})
        assert (await here.press(number, "cancel")).json()["state"] == "cancelled"
    here.comfy.finish.set()
    await asyncio.wait_for(working, 5)
    assert pictures(here.root) == [] and (await here.read(number))["state"] == "cancelled"
    assert here.queue.get(number).result["result"]["detail"] == image_cancel.CANCELLED


async def test_a_stop_after_the_hub_was_ended_in_the_middle_is_final(here):
    """The row still says running; nobody makes the picture any more."""
    number = await here.propose(prompt="a boat")
    await here.approve(number)
    here.queue.transition(number, "running") if here.queue.mediation_mode == "off" else \
        here.queue.claim_mediated(number, execution_id="4c1c2f34-0000-4000-8000-000000000001")
    stopped = (await here.press(number, "cancel")).json()
    assert stopped["state"] == "cancelled" and stopped["note"] == "Cancelled before it was sent. Nothing was made."
    here.queue.reap_stuck_running(0, now=4e9)
    assert (await here.read(number))["state"] == "cancelled"


async def test_the_worker_being_stopped_is_not_the_owners_cancel(here):
    here.comfy.finish.clear()
    number = await here.propose(prompt="a boat")
    await here.approve(number)
    working = asyncio.create_task(here.worker.tick())
    await until(lambda: here.comfy.running, "the job in ComfyUI")
    working.cancel()
    with pytest.raises(asyncio.CancelledError):
        await working
    assert (await here.read(number))["state"] == "generating"
    assert all(run.over.is_set() and not run.asked for run in image_cancel._running.values())


async def test_only_the_owner_cancels_asks_again_and_reads_the_origin(here):
    number = await here.propose(prompt="a boat")
    for path in ("cancel", "again"):
        assert (await here.press(number, path, headers=USER)).status_code == 401
        assert (await here.press(9999, path)).status_code == 404
    for path in (f"generation-tasks/{number}", f"generated/{'a' * 32}"):
        assert (await here.client.get(f"/api/media/{path}/provenance", headers=USER)).status_code == 401
    assert here.queue.get(number).status == "blocked"


@pytest.mark.parametrize("sent", [False, True])
async def test_a_paid_picture_is_cancelled_says_what_may_be_charged_and_is_never_sent_again(paid, sent):
    arrived = asyncio.Event()

    async def provider(request):
        paid.cloud.requests.append(request)
        arrived.set()
        await asyncio.Event().wait()

    paid.cloud.runtime.transport_factory = lambda _target: httpx.MockTransport(provider)
    number = await paid.propose(prompt="a boat", cloud=True)
    await paid.approve(number)
    if sent:
        working = asyncio.create_task(paid.worker.tick())
        await asyncio.wait_for(arrived.wait(), 5)
    stopped = (await paid.press(number, "cancel")).json()
    assert stopped["state"] == "cancelled" and stopped["resume_available"] is False
    assert ("may still finish the picture and charge for it" in stopped["note"]) is sent
    assert ("Nothing was made or charged" in stopped["note"]) is not sent
    if sent:
        assert (await asyncio.wait_for(working, 5))["ran"] == 1
    await paid.worker.tick()
    assert len(paid.cloud.requests) == int(sent) and pictures(paid.root) == []
    assert paid.queue.all_capability_outcome_stats() == {}


async def test_a_stop_from_another_process_between_the_answer_of_a_provider_and_its_picture(paid, monkeypatch):
    """FAL answers with an address, and the hub looks for a stop before it fetches the picture there."""
    from agents.core import subagent_approvals
    from agents.core.plugin_gate import BUILTIN_PLUGINS

    monkeypatch.setattr(BUILTIN_PLUGINS["cloud-image-fal"], "enabled", True)
    monkeypatch.setattr(paid.cloud.runtime, "fal_key", lambda: "fixture-credential")
    arrived, answer = asyncio.Event(), asyncio.Event()

    async def provider(request):
        paid.cloud.requests.append(request)
        arrived.set()
        await answer.wait()
        return httpx.Response(200, json={"images": [{"url": "https://v3.fal.media/files/result.png"}]})

    paid.cloud.runtime.transport_factory = lambda _target: httpx.MockTransport(provider)
    number = await paid.propose(prompt="a boat", cloud=True, backend="fal")
    await paid.approve(number)
    working = asyncio.create_task(paid.worker.tick())
    await asyncio.wait_for(arrived.wait(), 5)
    with monkeypatch.context() as elsewhere:
        elsewhere.setattr(image_cancel, "_running", {})
        assert (await paid.press(number, "cancel")).json()["state"] == "cancelled"
    answer.set()
    await asyncio.wait_for(working, 5)
    shown = await paid.read(number)
    assert shown["state"] == "cancelled" and "may still finish the picture and charge for it" in shown["note"]
    [(said, _result)] = subagent_approvals.decisions(paid.queue, [{"task_id": number}])
    assert said["outcome"] == "cancelled"
    assert [request.method for request in paid.cloud.requests] == ["POST"] and pictures(paid.root) == []
    assert paid.queue.all_capability_outcome_stats() == {}      # nor is it a failure of the provider


@pytest.fixture
async def krea(paid, monkeypatch):
    from agents.core.plugin_gate import BUILTIN_PLUGINS

    monkeypatch.setattr(BUILTIN_PLUGINS["cloud-image-krea"], "enabled", True)
    monkeypatch.setattr(paid.cloud.runtime, "krea_key", lambda: "fixture-credential")
    paid.cloud.state.response = lambda: httpx.Response(200, json={"job_id": "durable-job"})
    return paid


async def test_a_cancelled_krea_job_is_not_continued_later(krea):
    polling = asyncio.Event()

    async def waits(_seconds):
        polling.set()
        await asyncio.Event().wait()

    krea.cloud.runtime.poll_sleep = waits
    number = await krea.propose(prompt="a boat", cloud=True, backend="krea")
    await krea.approve(number)
    working = asyncio.create_task(krea.worker.tick())
    await asyncio.wait_for(polling.wait(), 5)
    stopped = (await krea.press(number, "cancel")).json()
    await working
    assert stopped["state"] == "cancelled" and stopped["resume_available"] is False and "charge" in stopped["note"]
    more = await krea.client.post("/api/media/generate", headers=OWNER, json={
        "kind": "image", "cloud": True, "backend": "krea", "prompt": "", "resume_task_id": number})
    assert more.status_code == 422 and [request.method for request in krea.cloud.requests] == ["POST"]


async def test_cancelling_the_look_at_a_saved_krea_job_leaves_that_job_to_be_continued(krea):
    async def hub_ends(_seconds):
        raise asyncio.CancelledError

    krea.cloud.runtime.poll_sleep = hub_ends
    number = await krea.propose(prompt="a boat", cloud=True, backend="krea")
    await krea.approve(number)
    with pytest.raises(asyncio.CancelledError):
        await krea.worker.tick()
    look = await krea.propose(prompt="", cloud=True, backend="krea", resume_task_id=number)
    stopped = (await krea.press(look, "cancel")).json()
    assert stopped["state"] == "cancelled" and "can still be continued" in stopped["note"] and "charged" not in stopped["note"]
    assert (await krea.read(number))["resume_available"] is True
    # Asked again, it is the same look at the same job, and the picture tells of the request that started it.
    again = (await krea.press(look, "again")).json()["task_id"]
    assert krea.queue.get(again).payload["image"]["resume"]["task_id"] == number

    async def at_once(_seconds):
        return None

    krea.cloud.runtime.poll_sleep = at_once
    krea.cloud.state.response = iter((
        httpx.Response(200, json={"job_id": "durable-job", "status": "completed",
                                  "result": {"url": "https://api.krea.ai/results/durable-job.png"}}),
        httpx.Response(200, content=png((640, 512))))).__next__
    await krea.approve(again)
    await krea.worker.tick()
    origin = await krea.read(again, "/provenance")
    assert (origin["recorded"], origin["task_id"], origin["provider"], origin["prompt"]) == (True, number, "krea", "a boat")
    assert [request.method for request in krea.cloud.requests] == ["POST", "GET", "GET"]


# ── where a picture comes from ───────────────────────────────────────────────────

async def test_an_edit_of_an_edit_tells_its_words_service_model_sources_and_approval(here):
    prompts = ["a boat", "make it night", "add a moon"]
    numbers, made = [], []
    for prompt in prompts:
        body = {"prompt": prompt, **({"reference": made[-1], "strength": 40} if made else {"seed": 7})}
        numbers.append(await here.make(**body))
        made.append((await here.read(numbers[-1]))["artifact"]["id"])
    for index, artifact in enumerate(made):
        origin = (await here.client.get(f"/api/media/generated/{artifact}/provenance", headers=OWNER)).json()
        assert origin == await here.read(numbers[index], "/provenance")
        data = (await here.client.get(f"/api/media/generated/{artifact}", headers=OWNER)).content
        assert origin["recorded"] is True and origin["sha256"] == hashlib.sha256(data).hexdigest()
        assert (origin["where"], origin["provider"], origin["model"]) == ("local", "comfyui", "sd-v1.safetensors")
        assert origin["prompt"] == prompts[index] and origin["task_id"] == numbers[index]
        assert origin["approved_by"] == "admin" and origin["approved_at"] and origin["made_at"] and origin["asked_by"]
        if index:
            source = pictures(here.root)[0].parent / f"{made[index - 1]}.png"
            assert origin["sources"] == [{"id": made[index - 1], "url": None,
                                          "sha256": hashlib.sha256(source.read_bytes()).hexdigest()}]
            assert origin["options"]["strength"] == 40
        else:
            assert origin["sources"] == [] and origin["options"]["seed"] == 7


async def test_a_paid_picture_tells_its_provider_and_model(paid):
    number = await paid.make(prompt="a boat", cloud=True, size="1024x1024", quality="medium")
    artifact = (await paid.read(number))["artifact"]["id"]
    origin = (await paid.client.get(f"/api/media/generated/{artifact}/provenance", headers=OWNER)).json()
    assert (origin["recorded"], origin["where"], origin["provider"], origin["model"]) == (True, "cloud", "openai", "gpt-image-1.5")
    assert origin["prompt"] == "a boat" and origin["options"]["quality"] == "medium"
    assert origin["approved_by"] == "admin" and "fixture-credential" not in json.dumps(origin)
    # The gallery names the picture, so that its origin can be read there too.
    [row] = (await paid.client.get("/api/media/catalog", headers=OWNER)).json()["items"]
    assert row["artifact_id"] == artifact


async def test_an_origin_that_was_not_recorded_is_said_and_never_guessed(here):
    number = await here.make(prompt="a boat")
    artifact = (await here.read(number))["artifact"]["id"]
    [record] = (here.root / "media" / "image_origin").glob("*.json")
    whole = record.read_text(encoding="utf-8")
    assert "a boat" not in whole                        # the words stay in the task

    async def origin():
        return (await here.client.get(f"/api/media/generated/{artifact}/provenance", headers=OWNER)).json()

    for broken in ("", "{", json.dumps({**json.loads(whole), "sha256": "0" * 64}), "[]"):
        record.write_text(broken, encoding="utf-8")
        found = await origin()
        assert found["recorded"] is False and found["prompt"] is None and "not recorded" in found["note"], broken
        # Asked by its task, the request's own words are there, and it still says what is missing.
        by_task = await here.read(number, "/provenance")
        assert by_task["prompt"] == "a boat" and by_task["recorded"] is False and by_task["model"] is None
    # A record that names another request than the one kept under that number is not believed for its words.
    record.write_text(json.dumps({**json.loads(whole), "binding": "0" * 64}), encoding="utf-8")
    found = await origin()
    assert found["recorded"] is True and found["prompt"] is None and "no longer kept" in found["note"]
    assert (await here.client.get(f"/api/media/generated/{'b' * 32}/provenance", headers=OWNER)).status_code == 404


async def test_a_credential_in_the_words_is_masked_where_the_origin_is_shown(here):
    key = "sk-" + "proj-" + "A1b2C3d4" * 6
    number = await here.make(prompt=f"a boat named {key}")
    assert key not in json.dumps(await here.read(number, "/provenance"))


# ── after a provider failed ──────────────────────────────────────────────────────

async def test_an_image_program_that_is_not_running_sends_nothing_and_can_be_asked_again(here, monkeypatch):
    comfy = here.comfy.url
    monkeypatch.setenv("JARVIS_COMFYUI_URL", "http://127.0.0.1:9")
    number = await here.make(prompt="a boat", seed=11, steps=9)
    failed = await here.read(number)
    assert failed["state"] == "refused" and failed["note"].startswith("Not started: the image program does not answer")
    monkeypatch.setenv("JARVIS_COMFYUI_URL", comfy)
    again = await here.press(number, "again")
    assert again.status_code == 202, again.text
    fresh = again.json()["task_id"]
    # A new request: it waits for its own yes, with exactly the words and settings of the first.
    assert fresh != number and (await here.read(fresh))["state"] == "awaiting_approval"
    assert (await here.worker.tick())["ran"] == 0 and here.comfy.log == []
    old, new = (here.queue.get(task).payload["args"] for task in (number, fresh))
    assert {**old, "_binding": None} == {**new, "_binding": None} and old["_binding"] != new["_binding"]
    await here.approve(fresh)
    await here.worker.tick()
    assert (await here.read(fresh))["state"] == "ready" and (await here.read(number))["state"] == "refused"
    assert (await here.press(fresh, "again")).status_code == 409


async def test_a_job_that_comfyui_refuses_failed_and_says_what_to_check(here):
    here.comfy.refuse = True
    number = await here.make(prompt="a boat")
    failed = await here.read(number)
    assert failed["state"] == "failed" and "model file" in failed["note"]
    assert (await here.press(number, "again")).status_code == 202


@pytest.mark.parametrize("answer, state, words", [
    (lambda: httpx.Response(500, json={"error": "PRIVATE"}), "failed", None),
    (lambda: (_ for _ in ()).throw(httpx.ConnectError("PRIVATE")), "failed", "nothing was sent and nothing is charged"),
    (lambda: (_ for _ in ()).throw(httpx.ReadTimeout("PRIVATE")), "uncertain", None),
])
async def test_a_failed_provider_is_tried_again_only_with_a_new_approval(paid, answer, state, words):
    good, paid.cloud.state.response = paid.cloud.state.response, answer
    number = await paid.make(prompt="a boat", cloud=True, quality="high")
    failed = await paid.read(number)
    assert failed["state"] == state and "PRIVATE" not in json.dumps(failed)
    assert words is None or words in failed["note"]
    paid.cloud.state.response = good
    await paid.worker.tick()
    assert len(paid.cloud.requests) == 1                # it never tries again by itself
    fresh = (await paid.press(number, "again")).json()["task_id"]
    await paid.worker.tick()
    assert len(paid.cloud.requests) == 1
    assert paid.queue.get(fresh).payload["image"]["body"] == paid.queue.get(number).payload["image"]["body"]
    await paid.approve(fresh)
    await paid.worker.tick()
    assert (await paid.read(fresh))["state"] == "ready" and len(paid.cloud.requests) == 2


@pytest.mark.parametrize("backend, model", [
    ("fal", "fal-ai/flux-2/klein/9b"), ("openrouter", "openai/gpt-image-2"), ("xai", "grok-imagine-image"),
    ("krea", "krea-2-medium")])
async def test_every_provider_that_says_no_is_shown_as_failed(paid, monkeypatch, backend, model):
    from agents.core.plugin_gate import BUILTIN_PLUGINS

    monkeypatch.setattr(BUILTIN_PLUGINS[f"cloud-image-{backend}"], "enabled", True)
    for name in ("fal_key", "openrouter_key", "xai_key", "krea_key"):
        monkeypatch.setattr(paid.cloud.runtime, name, lambda: "fixture-credential")
    paid.cloud.state.response = lambda: httpx.Response(503, json={})
    number = await paid.make(prompt="a boat", cloud=True, backend=backend, model=model)
    assert (await paid.read(number))["state"] == "failed", paid.queue.get(number).result


async def test_words_from_outside_stay_words_from_outside_when_they_are_asked_again(here):
    from agents.core.action_origin import bind_action_origin, reset_action_origin

    token = bind_action_origin("inbound")
    try:
        number = (await here.orch.tool_rpc.handle({"tool": "image_generate", "args": {"prompt": "a boat"}}))["task_id"]
    finally:
        reset_action_origin(token)
    await here.press(number, "cancel")
    fresh = here.queue.get((await here.press(number, "again")).json()["task_id"])
    assert fresh.origin == "inbound" and fresh.payload["tainted"] is True


async def test_a_request_nobody_answered_in_time_does_not_look_like_a_picture_that_may_exist(here):
    number = await here.propose(prompt="a boat")
    here.queue._conn.execute("UPDATE tasks SET approval_deadline_at='2020-01-01T00:00:00+00:00' WHERE id=?", (number,))
    here.queue._conn.commit()
    here.queue.expire_pending_approvals()
    shown = await here.read(number)
    assert shown["state"] == "refused" and "Nothing was sent" in shown["note"]


# ── the settings that are published ──────────────────────────────────────────────

def _tries():
    """Every setting that a proposal can carry, with values inside and outside what is published."""
    from agents.core.image_tool_dispatcher import INPUT_SCHEMA

    found = {name: list(INPUT_SCHEMA["properties"][name]["enum"]) for name in ("size", "quality", "resolution", "background", "creativity")}
    return {**found, "resolution": [*found["resolution"], "4K"], "aspect_ratio_exact": ["1:1", "16:9", "19.5:9", "5:4", "auto", "7:3"],
            "output_compression": [0, 100, 101], "seed": [0, 2**63 - 1, -1], "steps": [1, 40, 41, 0]}


async def test_the_published_settings_are_exactly_what_each_provider_takes(paid, monkeypatch):
    from agents.core import cloud_image_runtime as cloud_module
    from agents.core.media_backends import deepinfra_image

    catalog = {"black-forest-labs/FLUX-1-schnell": {}}
    monkeypatch.setattr(paid.cloud.runtime, "catalog", lambda: catalog)
    monkeypatch.setattr(paid.cloud.runtime, "deepinfra_key", lambda: "fixture-credential")
    monkeypatch.setattr(cloud_module, "_references_with_digests", lambda _root, refs: ["0" * 64 for _ in refs])
    shown = (await paid.client.get("/api/media", headers=OWNER)).json()["cloud_image"]["providers"]
    assert deepinfra_image.model_capabilities(catalog)
    plugins = {name: plugin for plugin, name in cloud_module.PROVIDER_NAMES.items()}
    assert set(shown) == set(plugins)

    def takes(provider, model, kind, **setting):
        source = "https://fal.media/a.png" if provider == "fal" else "a" * 32
        options = {"backend": provider, "model": model, **({"references": [source]} if kind == "edit" else {}), **setting}
        try:
            return cloud_module._normalize_body(plugins[provider], "a boat", options, paid.root, catalog=catalog)
        except ValueError:
            return None

    checked = 0
    for provider, row in shown.items():
        for model in row["models"] or list(catalog):
            controls = row["controls"].get(model) or row["controls"]["*"]
            for kind in ("create", "edit"):
                assert (takes(provider, model, kind) is not None) is (kind in controls), (provider, model, kind)
                for name, values in _tries().items() if kind in controls else ():
                    control = controls[kind].get(name)
                    for value in values:
                        listed = control is not None and (value in control if isinstance(control, list)
                                                          else control["min"] <= value <= control["max"])
                        body = takes(provider, model, kind, **{name: value})
                        if provider == "fal" and kind == "edit" and name == "size" and control is None:
                            sent = cloud_module.fal_image.normalize_request("a boat", {
                                key: body[key] for key in ("model", "size", "references")} | {"backend": "fal"})["body"]
                            assert not {"image_size", "aspect_ratio"} & set(sent)      # said on the page: it has no effect
                            continue
                        assert (body is not None) is listed, (provider, model, kind, name, value)
                        checked += 1
    assert checked > 1000
    # The two names that are taken beside the table are said on the page, for each provider that takes them.
    from scripts.gen_image_controls import page

    sections = {part.split("\n", 1)[0]: part for part in page().split("\n## ")}
    for provider, title in {"krea": "Krea", "deepinfra": "DeepInfra", "openai": "OpenAI", "openai-codex": "Codex sign-in",
                            "fal": "FAL", "openrouter": "OpenRouter", "xai": "xAI"}.items():
        model = (shown[provider]["models"] or list(catalog))[0]
        assert (takes(provider, model, "create", aspect_ratio="square") is not None) is ("`aspect_ratio`" in sections[title]), provider
        assert takes(provider, model, "create", n=2) is None, provider


@pytest.mark.parametrize("protocol", ["comfyui", "openai_images"])
def test_the_published_settings_of_this_computer_are_what_it_takes(protocol, monkeypatch, tmp_path):
    from agents.core.media_backends import registry
    from agents.core.media_backends.comfyui import ImageGenerationError

    env = {"JARVIS_LOCAL_IMAGE_GENERATION": "1", "JARVIS_COMFYUI_CHECKPOINT": "m.safetensors",
           "JARVIS_LOCAL_IMAGE_PROVIDERS": json.dumps({"studio": {"protocol": "openai_images", "url": "http://127.0.0.1:9000", "models": ["m"]}})}
    row = next(row for row in registry.configuration_status(env)["backends"] if row["protocol"] == protocol)
    config = registry.resolve_config({"backend": row["id"]}, env, output_root=tmp_path)
    tries = {"width": [64, 512, 1024, 1088, 100], "height": [64, 1024, 0], "steps": [1, 40, 41], "seed": [0, 2**63 - 1, -1],
             "strength": [1, 100, 0, 101], "upscale": [2, 4]}
    for kind, start in (("create", {}), ("edit", {"reference": "a" * 32})):
        for name, values in tries.items() if kind in row["controls"] else ():
            control = row["controls"][kind].get(name)
            for value in values:
                listed = control is not None and (value in control if isinstance(control, list) else
                                                  control["min"] <= value <= control["max"] and not value % control.get("step", 1))
                try:
                    registry.normalize_options("a boat", {**start, name: value}, config)
                    taken = True
                except ImageGenerationError:
                    taken = False
                assert taken is listed, (kind, name, value)
    assert ("edit" in row["controls"]) is row["edit"]


def test_the_page_about_the_settings_is_written_from_the_same_table():
    from scripts import gen_image_controls

    assert gen_image_controls.PAGE.read_text(encoding="utf-8") == gen_image_controls.page(), \
        "run python scripts/gen_image_controls.py"


# ── the graphics card and the chat ───────────────────────────────────────────────

async def test_the_chat_model_comes_back_after_a_cancel_and_the_task_says_so(studio):
    studio.chat_model()
    studio.comfy.finish.clear()
    number = await studio.approved(prompt="a blue boat")
    working = asyncio.create_task(studio.worker.tick())
    await until(lambda: studio.comfy.running, "the job in ComfyUI")
    await asyncio.sleep(0.05)
    assert CHAT not in studio.computer.held
    stopped = (await studio.app.post(f"/api/media/generation-tasks/{number}/cancel", headers=STUDIO_OWNER)).json()
    await working
    assert stopped["state"] == "cancelled" and stopped["note"] == (
        f"Cancelled. The image program has ended the job, and no picture was kept. Unloaded for this and loaded again: {CHAT}.")
    assert studio.log[-3:] == ["stopped", "free", f"load {CHAT}"] and CHAT in studio.computer.held


async def test_a_chat_learns_that_its_picture_was_cancelled_and_that_is_not_counted_as_a_no(here, monkeypatch):
    """H486 ends a turn after repeated refusals. Taking a request back is no refusal, and no failure."""
    from agents.core.approval_outcomes import bind_approval_turn, close_approval_turn

    monkeypatch.delenv("JARVIS_SMART_DENIAL_BREAKER_THRESHOLD", raising=False)

    async def asked():
        context = _turn()
        token = bind_approval_turn(context)
        try:
            answer = await here.orch.tool_rpc.handle({"tool": "image_generate", "args": {"prompt": "a boat"}}, actor="jarvis")
        finally:
            close_approval_turn(context, token)
        return answer["task_id"]

    waiting, running, refused = await asked(), await asked(), await asked()
    await here.press(waiting, "cancel")
    here.comfy.finish.clear()
    await here.approve(running)
    working = asyncio.create_task(here.worker.tick())
    await until(lambda: here.comfy.running, "the job in ComfyUI")
    await here.press(running, "cancel")
    await working
    assert _tally(here.queue) == []
    await here.client.post(f"/autonomy/tasks/{refused}/decision", headers=OWNER, json={"action": "reject"})
    assert _tally(here.queue) == [1]
    assert {row["task_id"]: row["outcome"] for row in _observed(here.queue)} == {
        waiting: "cancelled_by_owner", running: "cancelled_by_owner", refused: "rejected"}


async def test_a_sub_agent_todays_receipt_and_the_chat_say_that_the_picture_was_cancelled(here, monkeypatch):
    """Waiting, being made here, and being made by a hub in another process: never "refused", "failed" or "done"."""
    from agents.core import subagent_approvals, turn_events
    from agents.core.day_report import build_day_report

    waiting, running, elsewhere = [await here.propose(prompt=f"boat {number}") for number in range(3)]
    await here.press(waiting, "cancel")
    for number in (running, elsewhere):
        here.comfy.finish.clear()
        await here.approve(number)
        working = asyncio.create_task(here.worker.tick())
        await until(lambda: here.comfy.running, "the job in ComfyUI")
        with monkeypatch.context() as process:
            if number == elsewhere:
                process.setattr(image_cancel, "_running", {})
            assert (await here.press(number, "cancel")).json()["state"] == "cancelled"
        here.comfy.finish.set()
        await asyncio.wait_for(working, 5)
    numbers = (waiting, running, elsewhere)

    settled = subagent_approvals.decisions(here.queue, [{"task_id": number} for number in numbers])
    assert [said["outcome"] for said, _result in settled] == ["cancelled"] * 3
    told = subagent_approvals.continuation(settled)
    assert told.count("The owner cancelled it, and no picture was kept.") == 3
    assert "refused" not in told and "failed" not in told

    receipt = build_day_report(None, here.queue)
    assert {row["status"] for row in receipt["actions"]} == {"not_counted"}
    assert (receipt["counts"]["rejected"], receipt["counts"]["failed"], receipt["counts"]["accepted"]) == (0, 0, 0)

    kept = json.dumps({"rows": [{"kind": "approval", "task_id": number, "born": here.queue.get(number).created_at}
                                for number in numbers]})
    assert [row["status"] for row in turn_events._as_shown(kept, here.queue)["events"]] == ["cancelled"] * 3
