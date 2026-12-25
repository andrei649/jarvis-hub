"""H277 — the main and the deep model, each through an empty answer and a provider failure, over the
real chat routes; what stays on this computer stays on it, and one role that fails leaves the others
on their own endpoint with their own model.

The eight side tasks and the approval judge are in ``test_h277_role_failures.py``, the image and the
video role in ``test_h277_media_role_failures.py``. The hub, its adapters and the two cloud providers are the ones of
``test_h374_provider_chain.py``: real adapters over a recorded transport.
"""
from __future__ import annotations

import json

import httpx
import pytest

from agents.core import settings_db
from agents.core.channels.outbound_safety import EMPTY_TURN_REPLY
from agents.core.llm import vlm
from agents.core.llm.egress import llm_async_client
from agents.core.orchestrator import is_failed_turn_reply
from agents.core.routers import multimodal
from tests.test_h277_role_failures import (  # noqa: F401
    ACTION,
    JUDGE_BASE,
    JUDGE_MODEL,
    ActionApprovalQueue,
    aj,
    answer,
    drain,
)
from tests.test_h277_video_analysis import rig as video_rig  # noqa: F401
from tests.test_h277_video_provider_chain import approved_run
from tests.test_h374_provider_chain import booted, claude_reply, gemini_reply, hub, local_reply  # noqa: F401
from tests.test_h513_interactive_local_vision import PNG

#: Both agents are strictly local. Frigga is one of the agents that use the deep model.
ROLES = {"main": ("ultron", "first"), "deep": ("frigga", "deep-one")}
PATHS = ("/chat", "/chat/stream")
EYES, FILM = "http://127.0.0.1:1301", "http://127.0.0.1:1302"


def _reasoned(sent):
    if not sent.stream:
        return httpx.Response(200, json={"choices": [
            {"message": {"content": "", "reasoning_content": "PRIVATE-THOUGHT"}, "finish_reason": "length"}]})
    frame = {"choices": [{"delta": {"reasoning_content": "PRIVATE-THOUGHT"}, "finish_reason": "length"}]}
    return httpx.Response(200, text=f"data: {json.dumps(frame)}\n\ndata: [DONE]\n\n")


def _refused(_sent):
    raise httpx.ConnectError("connection refused")


OUTCOMES = {
    "blank": (lambda sent: local_reply("", stream=sent.stream), EMPTY_TURN_REPLY),
    "spaces": (lambda sent: local_reply(" \n ", stream=sent.stream), EMPTY_TURN_REPLY),
    "only thought": (_reasoned, "spent its whole answer budget thinking"),
    "error": (503, "hit an error and couldn't answer"),
    "unreachable": (_refused, "can't reach the local LM Studio model"),
}


@pytest.fixture
def chat(hub, monkeypatch):  # noqa: F811
    monkeypatch.setenv("JARVIS_DEEP_MODEL", "deep-one")
    hub.orch.llm_router._deep_model = "deep-one"
    hub.answers.update({"gemini": lambda sent: gemini_reply(stream=sent.stream), "anthropic": lambda _sent: claude_reply(),
                        "ollama": lambda sent: local_reply("from the other local server", stream=sent.stream)})
    return hub


@pytest.mark.parametrize("path", PATHS)
@pytest.mark.parametrize("outcome", OUTCOMES)
@pytest.mark.parametrize("role", ROLES)
async def test_a_role_without_an_answer_says_so_and_sends_nothing_anywhere_else(chat, role, outcome, path):
    agent, model = ROLES[role]
    chat.answers["lm-studio"], words = OUTCOMES[outcome]
    got = await chat.ask(agent=agent, path=path)
    assert words in got["said"] and "PRIVATE-THOUGHT" not in json.dumps(got)
    # H392: a model that said nothing at all is asked once more; any other failure is not repeated.
    asked = [("lm-studio", model)] * (2 if outcome in ("blank", "spaces") else 1)
    assert [(row.provider, row.model) for row in chat.sent] == asked, "only on its own route"
    assert (got.get("outcome") or {}).get("completion", {"kind": "failed"})["kind"] == "failed"
    assert is_failed_turn_reply(agent, got["said"]), "nothing takes it for an answer"
    stored = await chat.orch.memory.get_history(chat.sid)
    assert stored[-1]["role"] == "assistant" and stored[-1]["content"].strip(), "no blank turn is kept"

    # The next message, with the model back, is answered by the same role.
    chat.sent.clear()
    chat.answers["lm-studio"] = lambda sent: local_reply("Four.", stream=sent.stream)
    assert (await chat.ask(agent=agent, path=path))["said"] == "Four."
    assert [(row.provider, row.model) for row in chat.sent] == [("lm-studio", model)]


@pytest.mark.parametrize("path", PATHS)
@pytest.mark.parametrize("outcome", OUTCOMES)
async def test_with_cloud_fallback_off_no_agent_leaves_the_computer_when_its_model_fails(chat, outcome, path):
    settings_db.put_category("llm", {"cloud_fallback": "never"})
    chat.orch.llm_router.set_cloud_fallback_mode("never")
    chat.answers["lm-studio"], words = OUTCOMES[outcome]
    got = await chat.ask(agent="jarvis", path=path)
    assert words in got["said"]
    assert {row.provider for row in chat.sent} == {"lm-studio"}


async def test_a_channel_and_the_web_say_the_same_of_a_blank_answer(chat):
    from agents.core.channels import outbound_safety

    chat.answers["lm-studio"] = OUTCOMES["blank"][0]
    web = await chat.ask(agent="ultron")
    reply = await chat.orch.handle_input("What is two plus two?", channel="voice", agent_override="ultron",
                                         session_id=chat.sid)
    assert web["said"] == reply == outbound_safety.EMPTY_TURN_REPLY


# ── the callers that take a turn's reply for a result ───────────────────────────────

@pytest.mark.parametrize("outcome", OUTCOMES)
async def test_no_caller_of_a_turn_takes_a_failed_model_for_its_result(chat, monkeypatch, tmp_path, outcome):
    """A note, a workflow, a crew, a comparison, an MCP client and a program with an API key."""
    from agents.core.notes import NotesStore
    from agents.core.openai_api import policy
    from agents.core.openai_api.store import OpenAIApiStore, set_store
    from agents.core.workflows.engine import WorkflowEngine
    from agents.core.workflows.pipeline import Pipeline, WorkflowStep

    monkeypatch.setattr(chat.orch, "notes", NotesStore(tmp_path / "notes.json"))
    chat.orch.notes.set(chat.orch.session_id, "Three chairs, not four.")
    settings_db.put_category("openai_api", {"enabled": True})
    store = OpenAIApiStore(tmp_path / "openai_api.db")
    set_store(store)
    policy.GATE.reset()
    key, _ = store.issue("client", owner=True)
    chat.answers["lm-studio"], words = OUTCOMES[outcome]
    steps = [WorkflowStep("first", "ultron", "{_input}"), WorkflowStep("second", "", "After: {first}", ["first"])]
    transport = httpx.ASGITransport(app=chat.web.app, client=("127.0.0.1", 5000))
    try:
        async with httpx.AsyncClient(transport=transport, base_url="http://localhost",
                                     headers={"X-Admin-Token": "owner-value"}) as http:
            note = await http.post("/api/notes/rewrite", json={"save": True})
            crew = (await http.post("/api/workflows/hierarchical", json={
                "goal": "Count.", "max_retries": 0, "crew": [{"agent": "ultron", "prompt": "{_goal}"}]})).json()
            arena = await http.post("/api/arena/run", json={"query": "Count.", "agents": ["ultron", "frigga"]})
        async with httpx.AsyncClient(transport=transport, base_url="http://localhost",
                                     headers={"Authorization": f"Bearer {key}"}) as program:
            asked = {"model": "nerva/ultron", "messages": [{"role": "user", "content": "Count."}]}
            whole = await program.post("/v1/chat/completions", json=asked)
            stream = await program.post("/v1/chat/completions", json={**asked, "stream": True})
        flow = await WorkflowEngine(chat.orch).run(Pipeline("p", "p", "", steps), "Count.")
        tool = await chat.web._build_mcp_server().call_tool("ask_ultron", {"text": "Count."})
    finally:
        set_store(None)
        policy.GATE.reset()

    assert note.status_code == 503 and words in note.json()["error"]
    assert chat.orch.notes.get(chat.orch.session_id) == "Three chairs, not four.", "the note is the owner's"
    assert flow["_ok"] is False and flow["_errors"] == ["first"] and words in flow["first"]
    assert crew["ok"] is False and crew["members"][0]["ok"] is False and words in crew["members"][0]["output"]
    assert all(row["response"].startswith("[error:") for row in arena.json()["match"]["entries"])
    assert tool["isError"] is True
    assert whole.status_code in (502, 503) and "choices" not in whole.json()
    assert '"error"' in stream.text and words not in "".join(
        choice["delta"].get("content") or "" for line in stream.text.split("\n\n") if line.startswith("data: {")
        for choice in json.loads(line[6:]).get("choices", []))
    assert {row.provider for row in chat.sent if row.model in ("first", "deep-one")} == {"lm-studio"}


# ── one role down, the others up ────────────────────────────────────────────────────

class _Others:
    """The image, the video and the judge role, each on an endpoint of its own."""

    def __init__(self, chat, video_rig, monkeypatch, tmp_path):  # noqa: F811
        self.chat, self.seen, self.down, self.tmp = chat, [], set(), tmp_path
        monkeypatch.setenv("JARVIS_ROLE_APPROVAL_JUDGE_MODEL", JUDGE_MODEL)
        monkeypatch.setenv("JARVIS_ROLE_APPROVAL_JUDGE_BASE_URL", JUDGE_BASE)
        monkeypatch.setattr(vlm, "resolve_vlm_config",
                            lambda *_a, **_k: vlm.VLMConfig("lmstudio", EYES + "/v1", "eyes", "", True))
        native = vlm.VLMBackend

        def eyes(**kwargs):
            return native(client=llm_async_client("vlm", base_url=kwargs["base_url"], auth=httpx.Auth(), trust_env=False,
                                                  transport=httpx.MockTransport(self._serve("vision", "A blue door."))), **kwargs)

        monkeypatch.setattr(vlm, "VLMBackend", eyes)
        monkeypatch.setenv("JARVIS_ROLE_VIDEO_BASE_URL", FILM)
        self.film = video_rig
        self.film.video.model_client_factory = lambda name, **kwargs: llm_async_client(
            name, transport=httpx.MockTransport(self._serve("video", "A cat jumps.")), **kwargs)

    def _serve(self, role, text):
        def handle(request):
            self.seen.append((role, str(request.url.copy_with(path="", query=None)).rstrip("/"),
                              json.loads(request.content)["model"]))
            return httpx.Response(503) if role in self.down else answer(request, text)
        return handle

    async def vision(self):
        reply = await multimodal.vlm_describe(multimodal.VLMDescribeBody(
            prompt="what is this?", images=["data:image/png;base64," + PNG]))
        body = json.loads(reply.body)
        return body.get("response") if reply.status_code == 200 and body.get("ok") else None

    async def video(self):
        return (await approved_run(self.film))["result"].get("analysis")

    async def approval_judge(self):
        router = self.chat.orch.llm_router
        status = aj.approval_judge_status(settings=lambda *_: "on-demand", router=router)
        adapter = aj._backend_for(status)
        await adapter.client.aclose()
        adapter.client = llm_async_client("lm-studio", base_url=JUDGE_BASE, trust_env=False, transport=httpx.MockTransport(
            self._serve("approval_judge", '{"risk": 12, "why": "Writes one file."}')))
        queue = ActionApprovalQueue(self.tmp / f"cards-{len(self.seen)}.json")
        queue.attach_judge(aj.ApprovalJudge(router=router, settings=lambda *_: "on-demand", backend_factory=lambda _s: adapter))
        item = queue.request(ACTION)
        await drain(queue)
        await adapter.client.aclose()
        return (queue.get(item["id"]).get("judge") or {}).get("score")

    async def text(self, role):
        return (await self.chat.ask(agent=ROLES[role][0]))["said"]


@pytest.mark.parametrize("down", ["main", "deep", "vision", "video", "approval_judge"])
async def test_one_role_that_fails_leaves_the_others_on_their_own_endpoint(
        chat, video_rig, monkeypatch, tmp_path, down):  # noqa: F811
    others = _Others(chat, video_rig, monkeypatch, tmp_path)
    others.down.add(down)
    broken = ROLES.get(down, ("", None))[1]
    chat.answers["lm-studio"] = lambda sent: httpx.Response(503) if sent.model == broken else local_reply(
        f"from {sent.model}", stream=sent.stream)
    said = {"main": await others.text("main"), "deep": await others.text("deep"),
            "vision": await others.vision(), "video": await others.video(), "approval_judge": await others.approval_judge()}
    healthy = {"main": "from first", "deep": "from deep-one", "vision": "A blue door.",
               "video": "A cat jumps.", "approval_judge": 12}
    failed = said.pop(down)
    assert said == {role: value for role, value in healthy.items() if role != down}
    assert failed is None or "hit an error and couldn't answer" in failed
    assert [(row.provider, row.model) for row in chat.sent] == [("lm-studio", "first"), ("lm-studio", "deep-one")]
    assert others.seen == [("vision", EYES, "eyes"), ("video", FILM, "local-video"),
                           ("approval_judge", JUDGE_BASE, JUDGE_MODEL)]
