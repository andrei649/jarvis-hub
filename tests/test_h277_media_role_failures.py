"""H277 — the image and the video model, each through an empty answer and a provider failure with the
settings a new installation has: one request, to the role's own local endpoint, and no invented answer.

The retry settings are off here; what they add when the owner turns them on is in
``test_h277_image_empty_retry.py``, ``test_h277_video_retry.py`` and ``test_h277_video_empty_retry.py``.
"""
from __future__ import annotations

import asyncio
import json

import httpx
import pytest

from agents.core.llm import vlm
from agents.core.llm.egress import llm_async_client
from tests.test_h277_image_empty_retry import NATIVE, reply
from tests.test_h277_selected_composer import _bind_local
from tests.test_h277_video_analysis import rig as video_rig  # noqa: F401
from tests.test_h277_video_provider_chain import approved_run
from tests.test_h277_vision_auto_consumer import route  # noqa: F401
from tests.test_h277_xai_image import _body, _preview
from tests.test_h513_interactive_local_vision import invoke
from tests.test_h513_interactive_local_vision import rig as image_rig

EYES, FILM = "http://127.0.0.1:1301", "http://127.0.0.1:1302"
COMPLETIONS = "/v1/chat/completions"


def _refused(request):
    raise httpx.ConnectError("private-address refused", request=request)


OUTCOMES = {
    "blank": lambda _request: reply(""),
    "spaces": lambda _request: reply(" \n "),
    "error": lambda _request: httpx.Response(503, text="private-provider-body"),
    "unreachable": _refused,
}


class _Server:
    """Answers as told and keeps what was asked."""

    def __init__(self, outcome):
        self.outcome, self.asked = outcome, []

    def __call__(self, request):
        self.asked.append((str(request.url), json.loads(request.content)["model"]))
        return self.outcome(request)

    def client(self, name, **kwargs):
        return llm_async_client(name, transport=httpx.MockTransport(self), **kwargs)


@pytest.fixture(autouse=True)
def default_budgets(monkeypatch):
    for name in ("VISION_EMPTY_RETRIES", "VIDEO_EMPTY_RETRIES", "VIDEO_TRANSIENT_RETRIES", "VIDEO_FALLBACKS"):
        monkeypatch.setenv(f"JARVIS_ROLE_{name}", "")
    # A cloud account is there to be used by mistake.
    monkeypatch.setenv("GEMINI_API_KEY", "synthetic")
    monkeypatch.setenv("OPENROUTER_API_KEY", "synthetic")


@pytest.mark.parametrize("consumer", ["describe", "screen"])
@pytest.mark.parametrize("outcome", OUTCOMES)
async def test_an_image_without_an_answer_is_reported_after_one_request_to_the_image_model(
        monkeypatch, outcome, consumer):
    elsewhere = image_rig(monkeypatch, config=vlm.VLMConfig("lmstudio", EYES + "/v1", "eyes", "", True))
    server = _Server(OUTCOMES[outcome])
    monkeypatch.setattr(vlm, "VLMBackend", lambda **kwargs: NATIVE(client=server.client(
        "vlm", base_url=kwargs["base_url"], auth=httpx.Auth(), trust_env=False), **kwargs))

    failed = await invoke(consumer)
    body = json.loads(failed.body)
    # The screen route answers in its own words; the other one with an error status.
    assert body["ok"] is False and failed.status_code == (200 if consumer == "screen" else 502)
    assert body["reason"] == ("VLM produced no answer" if consumer == "screen" else "vision_inference_failed")
    assert "response" not in body and "answer" not in body and body.get("generated") is not True
    assert "private-" not in failed.body.decode()
    assert server.asked == [(EYES + COMPLETIONS, "eyes")] and elsewhere.sent == []

    server.outcome = lambda _request: reply("A blue door.")
    again = await invoke(consumer)
    assert again.status_code == 200 and "A blue door." in again.body.decode()
    assert server.asked == [(EYES + COMPLETIONS, "eyes")] * 2


@pytest.mark.parametrize("outcome", OUTCOMES)
async def test_a_video_without_an_answer_is_reported_after_one_request_to_the_video_model(
        video_rig, monkeypatch, outcome):  # noqa: F811
    monkeypatch.setenv("JARVIS_ROLE_VIDEO_BASE_URL", FILM)
    server = _Server(OUTCOMES[outcome])
    video_rig.video.model_client_factory = server.client

    failed = await approved_run(video_rig)
    assert failed["status"] != "ok" and failed["result"]["ok"] is False
    assert not failed["result"].get("analysis")
    assert "private-" not in json.dumps(failed)
    assert server.asked == [(FILM + COMPLETIONS, "local-video")]

    server.outcome = lambda _request: reply("A cat jumps.")
    again = await approved_run(video_rig)
    assert again["status"] == "ok" and again["result"]["analysis"] == "A cat jumps."
    assert server.asked == [(FILM + COMPLETIONS, "local-video")] * 2


def test_an_image_sent_in_a_chat_without_an_answer_keeps_nothing_and_asks_only_the_chat_model(
        route, monkeypatch, tmp_path):  # noqa: F811
    orch, backend, sid = _bind_local(monkeypatch, tmp_path)
    server = _Server(None)
    monkeypatch.setattr(vlm, "llm_async_client", server.client)

    def send():
        server.asked.clear()
        return route.client.post("/api/vlm/composer/chat-prepared", json=_body(_preview(route, sid), sid))

    try:
        for outcome in OUTCOMES.values():
            server.outcome = outcome
            failed = send()
            assert failed.status_code == 502 and "response" not in failed.json()
            assert "private-" not in failed.text
            assert server.asked == [("http://127.0.0.1:1234" + COMPLETIONS, "local/vision")]
            assert asyncio.run(orch.memory.get_history(sid)) == []
        server.outcome = lambda _request: reply("A blue square.")
        assert send().json()["response"] == "A blue square."
        assert [row["content"] for row in asyncio.run(orch.memory.get_history(sid))][1:] == ["A blue square."]
    finally:
        asyncio.run(backend.aclose())
