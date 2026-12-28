"""H515: a picture made on this computer gets the graphics card from the chat model and gives it back.

The computer of ``test_h382_local_models`` (one card, LM Studio and Ollama on real loopback sockets,
a loaded model really takes memory) gets a ComfyUI beside them that needs the same card: with a chat
model loaded its job ends out of memory, as the real one does. Proposal, approval and result go through
the hub's routes, queue, worker, Action Kernel and controllers; ``studio.log`` is the order of events.
"""
from __future__ import annotations

import asyncio
import dataclasses
import hashlib
import io
import json
import threading
from types import SimpleNamespace

import httpx
import pytest
from PIL import Image, ImageChops

from agents.core import settings_db
from agents.core.autonomy.executor import TaskExecutor
from agents.core.autonomy.policy import AutonomyPolicy
from agents.core.autonomy.queue import TaskQueue
from agents.core.autonomy.worker import AutonomyWorker
from agents.core.autonomy_coordinator import AutonomyCoordinator
from agents.core.kernel.binding import make_action_kernel
from agents.core.llm import gpu_handoff
from agents.core.llm.local_keys import origin_of
from agents.core.llm.model_manager import ModelManager
from agents.core.media_backends.comfyui import ComfyUIConfig
from tests.support.fake_comfyui import FakeComfyUI
from tests.test_h382_local_models import ADMIN, GIB, box  # noqa: F401 — the computer and its two servers

CHAT = "qwen-chat"
OWNER = {**ADMIN, "X-User-Token": "studio-user"}


class CardMemory:
    """ComfyUI's model on the same card as the chat models."""

    def __init__(self, computer):
        self.computer = computer

    def take(self, size):
        if self.computer.card - sum(card for card, _ in self.computer.held.values()) < size:
            return False
        self.computer.held["comfyui"] = (size, 0)
        return True

    def give_back(self):
        self.computer.drop("comfyui")


@pytest.fixture
async def studio(box, tmp_path, monkeypatch):  # noqa: F811
    from agents import web

    home = tmp_path / "home"
    monkeypatch.setenv("JARVIS_HOME", str(home))
    log, answering, answer_now = [], threading.Event(), threading.Event()
    comfy = FakeComfyUI(memory=CardMemory(box.computer), needs=14 * GIB, log=log)
    for name, value in {"JARVIS_LOCAL_IMAGE_GENERATION": "1", "JARVIS_COMFYUI_CHECKPOINT": "sd-v1.safetensors",
                        "JARVIS_COMFYUI_URL": comfy.url, "JARVIS_ACTION_KERNEL": "1",
                        "JARVIS_SYSTEM_PROFILE": "balanced"}.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setattr(web, "USER_TOKEN", "studio-user")
    monkeypatch.setattr(gpu_handoff, "_card", gpu_handoff._Card())

    # Both servers put what they are told into the same log; LM Studio loads a model it is asked for.
    context, plain = {}, box.lm.answer

    def lm_answer(path, body):
        if path == "/v1/chat/completions":
            log.append(f"asked {body['model']}")
            answering.set()
            if box.lm.slow:
                answer_now.wait(20)
            if body["model"] not in box.computer.held:
                log.append(f"loads {body['model']} for an answer")
                box.computer.load(body["model"], box.lm.models[body["model"]] + GIB // 2)
        if path == "/api/v1/models":
            return 200, {"models": [{"type": "llm", "key": key, "size_bytes": size, "loaded_instances": [
                {"id": name, "config": {"context_length": context.get(name, 4096)}}
                for name in box.computer.held if box.lm.names.get(name, name) == key]} for key, size in box.lm.models.items()]}
        if path == "/api/v0/models":
            return 200, {"data": [{"id": name, "type": "llm", "state": "loaded" if name in box.computer.held else "not-loaded",
                                   "max_context_length": 65536} for name in {**box.lm.models, **box.lm.names}
                                  if name in box.computer.held or name in box.lm.models]}
        return plain(path, body)

    box.lm.slow, box.lm.names, box.lm.answer, box.lm.models = False, {}, lm_answer, {CHAT: 15 * GIB}
    ollama_plain = box.ollama.answer

    def ollama_answer(path, body):
        if path == "/api/generate" and not body["prompt"]:
            log.append(f"{'unload' if body['keep_alive'] == 0 else 'load'} {body['model']}")
            box.ollama.told.append(body)
        return ollama_plain(path, body)

    box.ollama.answer, box.ollama.told = ollama_answer, []
    lms = SimpleNamespace(calls=[], fault=None)

    async def run_lms(argv, _timeout, _detach):
        from agents.core.autonomy.remediation import ExecResult

        lms.calls.append(argv[1:])
        log.append(" ".join(argv[1:3]))
        if lms.fault is not None and (told := lms.fault(argv)) is not None:
            return told
        if argv[1] == "load":
            name = argv[argv.index("--identifier") + 1] if "--identifier" in argv else argv[2]
            if "--context-length" in argv:
                context[name] = int(argv[argv.index("--context-length") + 1])
            box.computer.load(name, box.lm.models[argv[2]] + GIB // 2)
        else:
            box.computer.drop(argv[2])
        return ExecResult(exit_code=0, stdout="ok")

    box.orch.lmstudio._exec_fn = run_lms
    settings_db.put_category("llm", {"lm_studio_url": box.lm.url, "ollama_url": box.ollama.url})
    await box.router.detect()
    queue = TaskQueue(str(tmp_path / "queue.db")).initialize()
    worker = AutonomyWorker(queue, policy=AutonomyPolicy())
    vars(box.orch).update(autonomy=worker, autonomy_queue=queue, intent_log=None, kill_switch=None,
                          budget_ledger=None, loop_detector=None, capabilities=None)
    denied = []
    kernel = make_action_kernel(box.orch)

    def watched(action, **options):
        for hook in denied:
            if (decision := hook(action)) is not None:
                return decision
        return kernel(action, **options)

    coordinator = AutonomyCoordinator(box.orch)
    coordinator._wire_agent_tool_runtime(action_kernel=watched)
    worker.executor = TaskExecutor().register("tool.rpc", coordinator._approved_image_tool_rpc_execute).execute

    async def approved(**body):
        proposed = await box.app.post("/api/media/generate", headers=OWNER, json={"kind": "image", "cloud": False, **body})
        assert proposed.status_code == 202, proposed.text
        number = proposed.json()["task_id"]
        yes = await box.app.post(f"/autonomy/tasks/{number}/decision", headers=OWNER, json={"action": "accept"})
        assert yes.status_code == 200, yes.text
        return number

    async def view(number):
        return (await box.app.get(f"/api/media/generation-tasks/{number}", headers=OWNER)).json()

    async def picture(**body):
        number = await approved(prompt="a blue boat", width=256, height=256, **body) if "reference" not in body \
            else await approved(prompt="now it snows", **body)
        await worker.tick()
        return SimpleNamespace(number=number, view=await view(number), result=queue.get(number).result["result"])

    def chat_model(name=CHAT, tokens=16_384, **more):
        context[name] = tokens
        box.computer.load(name, 15 * GIB + GIB // 2)

    yield SimpleNamespace(box=box, app=box.app, orch=box.orch, router=box.router, computer=box.computer, comfy=comfy,
                          log=log, lms=lms, context=context, picture=picture, approved=approved, view=view, worker=worker,
                          queue=queue, chat_model=chat_model, denied=denied, home=home, coordinator=coordinator,
                          answering=answering, answer_now=answer_now)
    answer_now.set()
    await asyncio.gather(*gpu_handoff._going_on, return_exceptions=True)
    comfy.close()
    queue.close()


async def _bytes(studio, artifact):
    got = await studio.app.get(f"/api/media/generated/{artifact['id']}", headers=OWNER)
    assert got.status_code == 200, got.text
    return got.content


# ── the handoff ──────────────────────────────────────────────────────────────────

async def test_an_approved_local_edit_unloads_the_chat_model_and_puts_it_back(studio):
    first = await studio.picture()
    assert first.view["state"] == "ready", (first.view, first.result)
    before = await _bytes(studio, first.view["artifact"])
    studio.chat_model()
    studio.router.set_active_model(CHAT)
    studio.log.clear()
    studio.lms.calls.clear()

    region = {"x": 64, "y": 32, "width": 96, "height": 64, "sha256": hashlib.sha256(before).hexdigest()}
    edit = await studio.picture(reference=first.view["artifact"]["id"], strength=40, region=region)

    assert studio.log == [f"unload {CHAT}", "upload", "prompt", "drawn", "free", f"load {CHAT}"]
    assert studio.lms.calls[-1] == ["load", CHAT, "-y", "--context-length", "16384"]           # as it was
    assert CHAT in studio.computer.held and "comfyui" not in studio.computer.held
    assert studio.router.active_model == CHAT
    receipt = edit.result["handoff"]
    assert {**receipt, "ms": 0} == {"state": "restored", "unloaded": [CHAT], "restored": [CHAT], "not_restored": [],
                                    "why": "", "ms": 0}
    assert edit.view["state"] == "ready" and edit.view["note"] == f"Unloaded for this and loaded again: {CHAT}."
    assert not gpu_handoff.record_path().exists()
    # The edit is a picture of its own: only the rectangle changed, and the first one is untouched.
    after = await _bytes(studio, edit.view["artifact"])
    changed = ImageChops.difference(*(Image.open(io.BytesIO(data)).convert("RGB") for data in (before, after))).getbbox()
    assert changed == (64, 32, 160, 96) and edit.view["artifact"]["id"] != first.view["artifact"]["id"]
    assert await _bytes(studio, first.view["artifact"]) == before


async def test_without_the_handoff_the_same_picture_has_no_room(studio):
    settings_db.put_category("llm", {"gpu_handoff": False})
    studio.chat_model()
    made = await studio.picture()
    assert studio.log == ["prompt", "out of memory"] and made.view["state"] == "failed"
    assert "handoff" not in made.result and "note" not in made.view


async def test_ollama_gets_its_model_back_with_the_context_and_the_time_it_had(studio):
    from datetime import UTC, datetime, timedelta

    studio.box.ollama.models = {"gemma:latest": 15 * GIB}
    studio.computer.load("gemma:latest", 16 * GIB)
    plain = studio.box.ollama.answer
    leaves = (datetime.now(UTC) + timedelta(minutes=4)).isoformat()

    def answer(path, body):
        code, said = plain(path, body)
        for row in said.get("models", ()) if path == "/api/ps" else ():
            row.update(expires_at=leaves, context_length=24_576)
        return code, said

    studio.box.ollama.answer = answer
    made = await studio.picture()
    assert made.view["state"] == "ready", made.result
    assert studio.log == ["unload gemma:latest", "prompt", "drawn", "free", "load gemma:latest"]
    back = studio.box.ollama.told[-1]
    assert back["options"] == {"num_ctx": 24_576} and 60 <= back["keep_alive"] <= 240


async def test_a_model_loaded_under_a_name_of_its_own_comes_back_under_it(studio):
    studio.box.lm.names["my-helper"] = CHAT
    studio.chat_model("my-helper", 8192)
    made = await studio.picture()
    assert made.result["handoff"]["restored"] == ["my-helper"], made.result
    assert studio.lms.calls == [["unload", "my-helper"],
                                ["load", CHAT, "-y", "--context-length", "8192", "--identifier", "my-helper"]]


@pytest.mark.parametrize("other", ["my-helper", f"{CHAT}:2"])
@pytest.mark.parametrize("first", [False, True])
async def test_a_model_loaded_twice_comes_back_twice(studio, other, first):
    studio.box.lm.models = {CHAT: 6 * GIB}
    studio.box.lm.names[other] = CHAT
    for name, tokens in ((CHAT, 4096), (other, 8192)):
        studio.context[name] = tokens
        studio.computer.load(name, 6 * GIB + GIB // 2)
    studio.router.set_active_model(other if first else CHAT)        # it comes back first
    made = await studio.picture()
    assert made.result["handoff"]["state"] == "restored", made.result
    assert {CHAT, other} <= set(studio.computer.held) and studio.context[other] == 8192


@pytest.mark.parametrize("fault", ["job", "gone", "denied"])
async def test_the_chat_model_comes_back_however_the_picture_ends(studio, monkeypatch, fault):
    from agents.core.kernel import Decision, Verdict

    studio.chat_model()
    if fault == "job":
        studio.comfy.needs = 40 * GIB
    elif fault == "gone":
        studio.comfy.forget_job = True
        plain = ComfyUIConfig.from_env.__func__
        monkeypatch.setattr(ComfyUIConfig, "from_env", classmethod(
            lambda cls, env=None, **more: dataclasses.replace(plain(cls, env, **more), timeout=0.5, poll_interval=0.02)))
    else:                                       # stopped between the unload and the picture
        asked = []
        studio.denied.append(lambda action: Decision(Verdict.DENY, reason="halted", tier=3)
                             if action.payload.get("effect") == "local_image" and (asked.append(1) or len(asked) > 1) else None)
    made = await studio.picture()
    assert made.view["artifact"] is None and made.result["ok"] is False
    assert made.result["reason"] == {"job": "generation_failed", "denied": "kernel_denied",
                                     "gone": "generation_timeout_submission_may_continue"}[fault]
    assert studio.log[0] == f"unload {CHAT}" and studio.log[-1] == f"load {CHAT}"
    assert CHAT in studio.computer.held and made.result["handoff"]["state"] == "restored"
    if fault == "denied":
        assert "prompt" not in studio.log


async def test_a_lost_answer_waits_for_the_job_before_the_model_comes_back(studio):
    studio.chat_model()
    studio.comfy.lose_answer = True
    studio.comfy.finish.clear()
    number = await studio.approved(prompt="a blue boat")
    run = asyncio.create_task(studio.worker.tick())
    await _until(lambda: "prompt" in studio.log)
    await asyncio.sleep(0.3)
    assert studio.log[-1] == "prompt" and CHAT not in studio.computer.held      # the job still has the card
    studio.comfy.finish.set()
    await run
    assert studio.queue.get(number).result["result"]["reason"] == "submission_unknown"
    assert studio.log[-3:] == ["drawn", "free", f"load {CHAT}"] and studio.log.count("prompt") == 1


async def test_a_cancelled_picture_still_gives_the_model_back(studio):
    studio.chat_model()
    studio.comfy.finish.clear()
    await studio.approved(prompt="a blue boat")
    run = asyncio.create_task(studio.worker.tick())
    await _until(lambda: "prompt" in studio.log)
    run.cancel()
    await asyncio.wait([run], timeout=5)
    assert run.done()                           # the stop is not held up by the reload
    assert CHAT not in studio.computer.held and gpu_handoff.record_path().exists()
    studio.comfy.finish.set()
    await asyncio.gather(*gpu_handoff._going_on)
    assert CHAT in studio.computer.held and not gpu_handoff.record_path().exists()


async def test_a_picture_cancelled_while_the_model_is_being_unloaded_gives_it_back_too(studio):
    studio.chat_model()
    plain, told, read = studio.orch.lmstudio._exec_fn, asyncio.Event(), asyncio.Event()

    async def slow(argv, timeout, detach):
        if argv[1] == "unload":
            told.set()                          # the program runs on, whoever waits for it
            await read.wait()
        return await plain(argv, timeout, detach)

    studio.orch.lmstudio._exec_fn = slow
    await studio.approved(prompt="a blue boat")
    run = asyncio.create_task(studio.worker.tick())
    await asyncio.wait_for(told.wait(), 10)
    run.cancel()
    await asyncio.wait([run], timeout=5)
    assert run.done() and gpu_handoff.record_path().exists()
    read.set()
    await asyncio.gather(*gpu_handoff._going_on)
    assert studio.log == [f"unload {CHAT}", "free", f"load {CHAT}"] and CHAT in studio.computer.held
    assert not gpu_handoff.record_path().exists() and gpu_handoff.busy_reason() == ""


async def test_a_model_that_will_not_go_stops_the_picture_before_anything_is_sent(studio):
    from agents.core.autonomy.remediation import ExecResult

    studio.chat_model()
    studio.lms.fault = lambda argv: ExecResult(exit_code=0, stdout="ok") if argv[1] == "unload" else None
    studio.box.orch.lmstudio.capacity._wait = 0.0
    made = await studio.picture()
    assert made.result["reason"] == "gpu_unload_failed" and "prompt" not in studio.log
    assert made.view["state"] == "refused" and "did not unload" in made.view["note"]
    assert not list((studio.home / "media" / "image_approvals").glob("*.attempt"))      # the yes is not used up
    assert CHAT in studio.computer.held and gpu_handoff.busy_reason() == ""


async def test_no_model_is_unloaded_for_an_image_program_that_is_not_there(studio):
    studio.chat_model()
    number = await studio.approved(prompt="a blue boat")
    studio.comfy.close()
    await studio.worker.tick()
    made = await studio.view(number)
    assert made["state"] == "refused" and "does not answer" in made["note"]
    assert studio.lms.calls == [] and CHAT in studio.computer.held


@pytest.mark.parametrize("why", ["switched off", "no lms"])
async def test_a_server_that_cannot_be_controlled_leaves_the_picture_as_it_was(studio, why):
    studio.chat_model()
    studio.comfy.needs = 6 * GIB                # there is room for both
    if why == "switched off":
        studio.orch.lmstudio.set_enabled(False)
    else:
        def missing(_argv):
            raise FileNotFoundError(2, "No such file or directory")
        studio.lms.fault = missing
    made = await studio.picture()
    assert made.view["state"] == "ready", made.result
    assert made.result["handoff"]["state"] == "not_coordinated"
    assert ("disabled" if why == "switched off" else "is not installed") in made.view["note"]
    assert "free" not in studio.log and CHAT in studio.computer.held


@pytest.mark.parametrize("server", ["lm-studio", "ollama"])
@pytest.mark.parametrize("taken_meanwhile", [False, True])
async def test_a_model_that_used_the_memory_kept_for_the_system_comes_back_unless_it_is_gone(
        studio, monkeypatch, server, taken_meanwhile):
    monkeypatch.setattr(gpu_handoff, "ROOM_SECONDS", 0.0)
    name = CHAT if server == "lm-studio" else "big:latest"
    (studio.box.lm if server == "lm-studio" else studio.box.ollama).models = {name: 51 * GIB}
    studio.computer.load(name, 51 * GIB + GIB // 2)     # 24 GiB on the card, all but half a GiB of the rest
    studio.comfy.finish.clear()
    number = await studio.approved(prompt="a blue boat")
    run = asyncio.create_task(studio.worker.tick())
    await _until(lambda: "prompt" in studio.log)
    if taken_meanwhile:
        studio.computer.idle_ram += 4 * GIB             # another program
    studio.comfy.finish.set()
    await run
    receipt = studio.queue.get(number).result["result"]["handoff"]
    if taken_meanwhile:
        assert receipt["state"] == "not_restored" and name not in studio.computer.held
        assert "needs 51" in receipt["not_restored"][0]["reason"] and studio.log[-1] == "free"
    else:
        assert receipt["restored"] == [name] and name in studio.computer.held, receipt
        studio.computer.drop(name)                      # asked for by hand it is refused: a tenth stays free
        controller = studio.orch.lmstudio if server == "lm-studio" else studio.orch.ollama
        by_hand = await controller.load_model(name)
        assert by_hand["status"] == "no_room" and name not in studio.computer.held, by_hand


# ── answers and pictures take turns ──────────────────────────────────────────────

async def _until(done, seconds=10):
    async with asyncio.timeout(seconds):
        while not done():
            await asyncio.sleep(0.01)


@pytest.mark.parametrize("ends", [True, False])
async def test_a_picture_waits_for_a_model_that_is_being_loaded_by_hand(studio, monkeypatch, ends):
    plain, told, go_on = studio.orch.lmstudio._exec_fn, asyncio.Event(), asyncio.Event()

    async def slow(argv, timeout, detach):
        if argv[1] == "load" and not told.is_set():
            told.set()
            await go_on.wait()
        return await plain(argv, timeout, detach)

    studio.orch.lmstudio._exec_fn = slow
    if not ends:
        monkeypatch.setattr(gpu_handoff, "BUSY_SECONDS", 0.2)
    by_hand = asyncio.create_task(studio.orch.lmstudio.load_model(CHAT))
    await asyncio.wait_for(told.wait(), 10)
    number = await studio.approved(prompt="a blue boat", width=256, height=256)
    run = asyncio.create_task(studio.worker.tick())
    if ends:
        await asyncio.sleep(0.4)
        assert "prompt" not in studio.log and not run.done()
    else:
        await run
        assert "prompt" not in studio.log and "still answering or being loaded" in (await studio.view(number))["note"]
    go_on.set()
    assert (await by_hand)["status"] == "ok"
    await run
    if ends:
        assert studio.log == [f"load {CHAT}", f"unload {CHAT}", "prompt", "drawn", "free", f"load {CHAT}"]
    assert CHAT in studio.computer.held and gpu_handoff.busy_reason() == ""


@pytest.mark.parametrize("streamed", [False, True])
async def test_a_picture_waits_for_the_answer_that_is_being_written(studio, streamed):
    studio.chat_model()
    studio.box.lm.slow = True
    backend = studio.router.local_backend
    chat = asyncio.create_task(backend.generate_stream(CHAT, "hello", on_token=lambda _t: None) if streamed
                               else backend.generate(CHAT, "hello"))
    await asyncio.to_thread(studio.answering.wait, 5)
    number = await studio.approved(prompt="a blue boat")
    run = asyncio.create_task(studio.worker.tick())
    await asyncio.sleep(0.4)
    assert studio.log == [f"asked {CHAT}"]
    studio.answer_now.set()
    assert await chat == "ready"
    await run
    assert studio.log[1] == f"unload {CHAT}" and (await studio.view(number))["state"] == "ready"


async def test_an_answer_asked_for_during_a_picture_waits_and_finds_its_model_loaded(studio):
    from agents.core.turn_notices import open_turn_notices, reset_turn_notices

    studio.chat_model()
    studio.comfy.finish.clear()
    await studio.approved(prompt="a blue boat")
    run = asyncio.create_task(studio.worker.tick())
    await _until(lambda: "prompt" in studio.log)
    notices, token = open_turn_notices()
    try:
        chat = asyncio.create_task(studio.router.local_backend.generate(CHAT, "hello"))
        await asyncio.sleep(1.1)
        assert not chat.done() and f"asked {CHAT}" not in studio.log
        # Nobody loads or unloads a model beside the picture by hand either.
        refused = await studio.app.post("/api/llm/load", headers=OWNER, json={"model": CHAT})
        assert refused.status_code >= 400 and "a picture is being made" in refused.text
        studio.comfy.finish.set()
        assert await chat == "ready"
    finally:
        reset_turn_notices(token)
    await run
    assert studio.log[-2:] == [f"load {CHAT}", f"asked {CHAT}"]
    assert [row["code"] for row in notices] == ["waited_for_picture"] and "This answer waited" in notices[0]["text"]


@pytest.mark.parametrize("elsewhere", ["https://models.example.com", "http://127.0.0.1:4000"])
async def test_a_waiting_answer_goes_before_the_next_picture_and_one_from_elsewhere_never_waits(studio, elsewhere):
    from agents.core.llm.egress import llm_async_client

    studio.chat_model()
    studio.comfy.finish.clear()
    for _ in range(2):
        await studio.approved(prompt="a blue boat")
    run = asyncio.create_task(studio.worker.tick())
    await _until(lambda: "prompt" in studio.log)
    other = llm_async_client("openai-compatible", transport=httpx.MockTransport(lambda _request: httpx.Response(200, json={})))
    assert (await asyncio.wait_for(other.post(f"{elsewhere}/v1/chat/completions", json={"model": "m"}), 2)).status_code == 200
    await other.aclose()
    chat = asyncio.create_task(studio.router.local_backend.generate(CHAT, "hello"))
    await _until(lambda: gpu_handoff._card.waiting == 1)
    studio.comfy.finish.set()
    await asyncio.gather(run, chat)
    first = [f"unload {CHAT}", "prompt", "drawn", "free", f"load {CHAT}"]
    assert studio.log == [*first, f"asked {CHAT}", *first]


async def test_a_model_that_ollama_runs_in_its_cloud_does_not_wait_and_holds_up_no_picture(studio):
    from agents.core.llm.egress import llm_async_client

    client = llm_async_client("ollama", base_url=studio.box.ollama.url)
    gpu_handoff._card.picture, gpu_handoff._card.origins = object(), frozenset({origin_of(studio.box.ollama.url)})
    asked = {"messages": [], "prompt": "hello", "stream": False}
    assert (await asyncio.wait_for(client.post("/api/generate", json={"model": "gpt-oss:120b-cloud", **asked}), 5)).is_success
    async with client.stream("POST", "/api/generate", json={"model": "gpt-oss:120b-cloud", **asked}):
        assert gpu_handoff._card.answering == {}
    held = asyncio.create_task(client.post("/api/generate", json={"model": "gpt-oss:120b", **asked}))
    await _until(lambda: gpu_handoff._card.waiting == 1)
    gpu_handoff._card.picture = None
    await held
    await client.aclose()


async def test_an_answer_with_little_time_left_goes_ahead_and_a_busy_model_refuses_the_picture(studio, monkeypatch):
    studio.chat_model()
    monkeypatch.setattr("agents.core.llm.turn_retry.turn_seconds_left", lambda: 1.0)
    studio.comfy.finish.clear()
    await studio.approved(prompt="a blue boat")
    run = asyncio.create_task(studio.worker.tick())
    await _until(lambda: "prompt" in studio.log)
    assert await asyncio.wait_for(studio.router.local_backend.generate(CHAT, "hello"), 5) == "ready"
    studio.comfy.finish.set()
    await run

    studio.box.lm.slow, studio.log[:] = True, []
    studio.answering.clear()
    monkeypatch.setattr(gpu_handoff, "BUSY_SECONDS", 0.3)
    chat = asyncio.create_task(studio.router.local_backend.generate(CHAT, "hello"))
    await asyncio.to_thread(studio.answering.wait, 5)
    made = await studio.picture()
    assert made.result["reason"] == "gpu_busy" and studio.log == [f"asked {CHAT}"]
    assert made.view["state"] == "refused" and "still answering" in made.view["note"]
    studio.answer_now.set()
    await chat


async def test_a_picture_waits_for_another_one_however_long_it_takes(studio, monkeypatch):
    monkeypatch.setattr(gpu_handoff, "BUSY_SECONDS", 0.2)
    studio.chat_model()
    studio.comfy.finish.clear()
    await studio.approved(prompt="a blue boat")
    run = asyncio.create_task(studio.worker.tick())
    await _until(lambda: "prompt" in studio.log)

    async def second():
        async with gpu_handoff.for_picture(studio.orch) as handoff:
            assert CHAT not in studio.computer.held
        return handoff.receipt

    other = asyncio.create_task(second())
    await asyncio.sleep(0.6)
    assert not other.done()
    studio.comfy.finish.set()
    await run
    assert (await other)["restored"] == [CHAT] and CHAT in studio.computer.held


async def test_a_request_that_fails_or_is_dropped_is_not_counted_as_an_answer(studio):
    client = studio.router.local_backend.client
    async with client.stream("POST", "/v1/chat/completions", json={"model": CHAT}):
        assert sum(gpu_handoff._card.answering.values()) == 1
    assert gpu_handoff._card.answering == {}
    studio.box.lm.http.shutdown()
    studio.box.lm.http.server_close()
    with pytest.raises(httpx.HTTPError):
        await client.post("/v1/chat/completions", json={"model": CHAT})
    assert gpu_handoff._card.answering == {}
    gpu_handoff._card.picture, gpu_handoff._card.origins = object(), frozenset({origin_of(studio.box.lm.url)})
    held = asyncio.create_task(client.post("/v1/chat/completions", json={"model": CHAT}))
    await _until(lambda: gpu_handoff._card.waiting == 1)
    held.cancel()
    await asyncio.wait([held])
    assert gpu_handoff._card.waiting == 0 and gpu_handoff._card.answering == {}


async def test_the_model_manager_loads_nothing_beside_a_picture(studio):
    manager: ModelManager = studio.router.model_manager
    manager._enabled = True
    studio.chat_model()
    studio.comfy.finish.clear()
    await studio.approved(prompt="a blue boat")
    run = asyncio.create_task(studio.worker.tick())
    await _until(lambda: "prompt" in studio.log)
    loads = asyncio.create_task(studio.router.ensure_resident(CHAT, "local"))
    await asyncio.sleep(0.3)
    assert not loads.done()
    studio.comfy.finish.set()
    await asyncio.gather(run, loads)
    assert studio.log.count(f"load {CHAT}") == 1 and manager.is_resident(CHAT)


# ── the hub stops in the middle ──────────────────────────────────────────────────

async def test_a_hub_killed_with_the_model_unloaded_loads_it_at_its_next_start(studio, monkeypatch):
    from agents.core.orchestrator import Orchestrator

    studio.chat_model()
    studio.comfy.finish.clear()
    killed = pytest.MonkeyPatch()
    killed.setattr(gpu_handoff.GpuHandoff, "_finish", _killed)
    await studio.approved(prompt="a blue boat")
    run = asyncio.create_task(studio.worker.tick())
    await _until(lambda: "prompt" in studio.log)
    run.cancel()
    await asyncio.wait([run])
    killed.undo()
    assert CHAT not in studio.computer.held
    assert "blue boat" not in gpu_handoff.record_path().read_text(encoding="utf-8")
    studio.comfy.finish.set()
    await _until(lambda: "drawn" in studio.log)
    monkeypatch.setattr(gpu_handoff, "_card", gpu_handoff._Card())          # the new process
    studio.log.clear()
    await Orchestrator._warm_local_models(studio.orch, False)
    assert studio.log == ["free", f"load {CHAT}"] and CHAT in studio.computer.held
    assert studio.lms.calls[-1][-2:] == ["--context-length", "16384"]
    assert not gpu_handoff.record_path().exists()
    await Orchestrator._warm_local_models(studio.orch, False)               # and then never again
    assert studio.log == ["free", f"load {CHAT}"]


async def test_a_hub_started_again_while_the_picture_is_still_drawn_waits_for_it(studio, monkeypatch):
    from agents.core.orchestrator import Orchestrator

    studio.chat_model()
    studio.comfy.finish.clear()
    killed = pytest.MonkeyPatch()
    killed.setattr(gpu_handoff.GpuHandoff, "_finish", _killed)
    await studio.approved(prompt="a blue boat")
    run = asyncio.create_task(studio.worker.tick())
    await _until(lambda: "prompt" in studio.log)
    run.cancel()
    await asyncio.wait([run])
    killed.undo()
    monkeypatch.setattr(gpu_handoff, "_card", gpu_handoff._Card())          # the new process
    studio.log.clear()
    start = asyncio.create_task(Orchestrator._warm_local_models(studio.orch, False))
    await asyncio.sleep(0.5)
    assert studio.log == [] and not start.done()
    studio.comfy.finish.set()
    await start
    assert studio.log == ["drawn", "free", f"load {CHAT}"] and CHAT in studio.computer.held


async def _killed(_self, *, wait=True):
    return


@pytest.mark.parametrize("record", [
    "not json", "{}", json.dumps({"version": 1, "at": 0, "job": "1", "program": "", "models": []}),
    json.dumps({"version": 1, "at": 9e12, "job": "1", "program": "http://192.0.2.7:8188", "models": []}),
    json.dumps({"version": 1, "at": 9e12, "job": "1", "program": "",
                "models": [{"server": "lm-studio", "model": "a b; rm", "key": "x", "context": 1, "expires": ""}]}),
    json.dumps({"version": 1, "at": 9e12, "job": "1", "program": "",
                "models": [{"server": "elsewhere", "model": "x", "key": "x", "context": 1, "expires": ""}]})])
async def test_a_record_that_cannot_be_trusted_loads_nothing_and_goes(studio, record):
    path = gpu_handoff.record_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(record, encoding="utf-8")
    assert await gpu_handoff.finish_interrupted(studio.orch) is None
    assert studio.log == [] and not path.exists()


async def test_what_does_not_come_back_is_said(studio):
    from agents.core.autonomy.remediation import ExecResult

    studio.chat_model()
    studio.lms.fault = lambda argv: ExecResult(exit_code=1, stderr="no") if argv[1] == "load" else None
    made = await studio.picture()
    assert made.view["state"] == "ready" and made.result["handoff"]["state"] == "not_restored"
    assert made.view["note"].startswith(f"Not loaded again: {CHAT}.")
    # The way out it names works: the next message has the server load it.
    assert await studio.router.local_backend.generate(CHAT, "hello") == "ready" and CHAT in studio.computer.held
