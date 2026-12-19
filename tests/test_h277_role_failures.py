"""H277: each model role fails on its own — empty output and provider failure.

The audit asks for every role to be exercised independently through an empty answer and
a provider failure while the local restrictions hold. Here each auxiliary role (the eight
``JARVIS_AUX_*`` side tasks) and the approval-judge role run on the real LM Studio adapter
behind an offline ``httpx.MockTransport``, entered where the product consumer enters them.
For every role and outcome the test checks that:

- the consumer reports no result (no title, no rewrite, no summary, no opinion, a refusal),
  never a fabricated one and never the backend's failure text read back as an answer;
- every physical request went to that role's own loopback endpoint with that role's own
  model; the conversation route is never consulted and the active model is unchanged;
- a provider failure (HTTP 503, connection refused) is sent once and never retried.
  Acquisition's documented two-attempt JSON bound applies to the model's own empty
  answer, not to a failed call (docs/FLAGS.md, "Shared local auxiliary models");
- a failing role leaves every other role answering with its own model.

The vision and video roles have their own empty-answer and failure suites
(``test_h277_image_empty_retry.py``, ``test_h277_video_empty_retry.py``,
``test_h277_video_failures.py``); this file does not repeat them.
"""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest

repo_root = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(repo_root))
sys.path.insert(0, str(repo_root / "agents"))

from agents.core import session_titles, settings_db, soul_edit  # noqa: E402
from agents.core.acquisition.llm_synth import SynthesisError, draft_plan, generate_capability  # noqa: E402
from agents.core.autonomy import approval_judge as aj  # noqa: E402
from agents.core.autonomy.action_approvals import ActionApprovalQueue  # noqa: E402
from agents.core.compaction_hold import SummaryUnusable  # noqa: E402
from agents.core.learning.background_review import parse_review_json  # noqa: E402
from agents.core.llm import auxiliary_text, data_handling  # noqa: E402
from agents.core.llm.auxiliary_text import AuxiliaryBackendFailure, run_oneshot  # noqa: E402
from agents.core.llm.base import THINKING_EXHAUSTED_REPLY, LMStudioBackend  # noqa: E402
from agents.core.llm.egress import llm_async_client  # noqa: E402
from agents.core.llm.router import LLMRouter  # noqa: E402
from agents.core.memory.query_rewrite import rewrite_query  # noqa: E402
from agents.core.orchestrator import Orchestrator  # noqa: E402

LOCAL = "http://127.0.0.1:1234"
JUDGE_BASE = "http://127.0.0.1:1235"
MAIN = "synthetic-main-local"
JUDGE_MODEL = "synthetic-judge"
FLAGS = {
    "session_title": "JARVIS_AUX_SESSION_TITLE_MODEL",
    "query_rewrite": "JARVIS_AUX_QUERY_REWRITE_MODEL",
    "review": "JARVIS_AUX_REVIEW_MODEL",
    "compression": "JARVIS_AUX_COMPRESSION_MODEL",
    "acquisition_capability": "JARVIS_AUX_ACQUISITION_CAPABILITY_MODEL",
    "acquisition_draft": "JARVIS_AUX_ACQUISITION_DRAFT_MODEL",
    "soul_description": "JARVIS_AUX_SOUL_DESCRIPTION_MODEL",
    "oneshot": "JARVIS_AUX_ONESHOT_MODEL",
}
JUDGE_ENV = ("JARVIS_ROLE_APPROVAL_JUDGE_PROVIDER", "JARVIS_ROLE_APPROVAL_JUDGE_MODEL",
             "JARVIS_ROLE_APPROVAL_JUDGE_BASE_URL", "JARVIS_ROLE_APPROVAL_JUDGE_ALLOW_REMOTE",
             "JARVIS_ROLE_APPROVAL_JUDGE_TIMEOUT", "JARVIS_ROLE_APPROVAL_JUDGE_KEY")
FAILURES = ("error", "unreachable")
OUTCOMES = ("empty", *FAILURES)
CAPABILITY = {"name": "parser", "entrypoint": "run", "code": "def run(x): return x",
              "test": "assert True"}
DRAFT = [{"text": "Read source 1", "cites": ["source-1"]}]
PROMPT = {"goal": "create parser", "entrypoint": "run", "requirements": ["parse ids"]}
REFERENCES = [{"id": "source-1", "title": "API reference", "url": "https://example.invalid/api"}]
SUCCESS = {
    "session_title": "Weekend trip to Cluj",
    "query_rewrite": "What did I decide about my Cluj trip?",
    "review": json.dumps({"user_facts": [], "agent_facts": [], "corrections": [],
                          "skill_updates": [], "nothing": True}),
    "compression": "Summary of the earlier context.",
    "acquisition_capability": json.dumps(CAPABILITY),
    "acquisition_draft": json.dumps(DRAFT),
    "soul_description": "A local household assistant.",
    "oneshot": "A short side answer.",
}
ACTION = {"tool": "write_file", "args": {"path": "notes/a.md", "text": "hello"}, "agent": "pepper",
          "summary": "write notes/a.md"}


def model_of(task: str) -> str:
    return "synthetic-" + task.replace("_", "-")


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    monkeypatch.setattr(settings_db, "DB_PATH", tmp_path / "settings.db")
    monkeypatch.setattr(settings_db, "_initialized", False)
    settings_db.init_db(force=True)
    monkeypatch.setattr(data_handling, "_scope_key", lambda: b"synthetic-h277-role-failures")
    monkeypatch.setattr(auxiliary_text, "_ONESHOT_USAGE", {})
    for name in (*JUDGE_ENV, "JARVIS_STRICT_LOCAL", "JARVIS_SAFE_MODE", "JARVIS_SMART_APPROVALS",
                 "JARVIS_SMART_APPROVAL_POLICY", "JARVIS_SMART_APPROVAL_DENY"):
        monkeypatch.delenv(name, raising=False)
    for task, name in FLAGS.items():
        monkeypatch.setenv(name, model_of(task))


class LocalRouter(LLMRouter):
    """The real strict-local accessor; the conversation route must never be consulted."""

    @property
    def backend(self):
        pytest.fail("a model role consulted the conversation route")


def sse(text: str) -> bytes:
    frames = [{"choices": [{"delta": {"content": text}, "finish_reason": None}]},
              {"choices": [{"delta": {}, "finish_reason": "stop"}]}]
    return ("".join(f"data: {json.dumps(frame)}\n\n" for frame in frames) + "data: [DONE]\n\n").encode()


def answer(request: httpx.Request, text: str) -> httpx.Response:
    if json.loads(request.content).get("stream"):
        return httpx.Response(200, headers={"Content-Type": "text/event-stream"}, content=sse(text))
    return httpx.Response(200, json={"choices": [{"message": {"role": "assistant", "content": text},
                                                  "finish_reason": "stop"}]})


def reply(outcome: str, request: httpx.Request) -> httpx.Response:
    if outcome == "unreachable":
        raise httpx.ConnectError("synthetic connection refused", request=request)
    if outcome == "error":
        return httpx.Response(503, json={"error": "synthetic overload"})
    return answer(request, "")


def success(request: httpx.Request) -> httpx.Response:
    body = json.loads(request.content)
    task = next(task for task in FLAGS if model_of(task) == body["model"])
    text = SUCCESS[task]
    if task == "session_title" and "response_format" in body:
        text = json.dumps({"title": text})
    return answer(request, text)


async def local_backend(handler, base: str = LOCAL):
    """A real LM Studio adapter whose client reaches an offline transport; records sends."""
    sent: list[httpx.Request] = []

    def transport(request):
        sent.append(request)
        return handler(request)

    backend = LMStudioBackend(base, trust_env=False)
    await backend.client.aclose()
    backend.client = llm_async_client("lm-studio", base_url=base, trust_env=False,
                                      transport=httpx.MockTransport(transport))
    return backend, sent


def hub(backend):
    router = LocalRouter()
    router._backend = backend
    router._backend_name = "lm-studio"
    router._detected_model = MAIN
    router._local_model = MAIN
    orch = Orchestrator.__new__(Orchestrator)
    orch.llm_router = router
    orch.get_setting = lambda key, default=None: 512 if key == "learning.review_max_tokens" else default
    return orch, router


async def run_role(task, orch, router):
    """Call one role the way its product consumer does."""
    if task == "session_title":
        return await session_titles.model_title("Plan the weekend trip to Cluj", orch._session_titler())
    if task == "query_rewrite":
        return await rewrite_query("What did we decide about the Cluj trip?", orch._query_rewriter())
    if task == "review":
        return parse_review_json(await orch._review_llm("private review prompt"))
    if task == "compression":
        return await orch._compression_summarizer()("private conversation context")
    if task == "acquisition_capability":
        return await generate_capability(PROMPT, router=router)
    if task == "acquisition_draft":
        return await draft_plan("parse API items", REFERENCES, router=router)
    if task == "soul_description":
        persona = SimpleNamespace(agents={"jarvis": SimpleNamespace(soul={"content": "Private house persona"})},
                                  llm_router=router)
        return await soul_edit.draft_description(persona, "jarvis")
    return await run_oneshot(router, "A side question about the plan.", purpose="h277-role-check")


async def assert_no_result(task, outcome, orch, router):
    """The role's consumer reports that nothing usable came back — and nothing else."""
    if task in ("session_title", "query_rewrite"):
        assert await run_role(task, orch, router) == ""
    elif task == "review":
        review = await run_role(task, orch, router)
        assert review.get("unparsed") is True
        assert not any(review[key] for key in ("user_facts", "agent_facts", "corrections", "skill_updates"))
    elif task == "compression":
        with pytest.raises(SummaryUnusable):
            await run_role(task, orch, router)
    elif task.startswith("acquisition_"):
        with pytest.raises(SynthesisError):
            await run_role(task, orch, router)
    elif task == "soul_description":
        with pytest.raises(soul_edit.SoulEditError) as refused:
            await run_role(task, orch, router)
        assert refused.value.code == ("empty_draft" if outcome == "empty" else "no_local_model")
    elif outcome == "empty":
        assert await run_role(task, orch, router) == ""
    else:
        with pytest.raises(AuxiliaryBackendFailure):
            await run_role(task, orch, router)


def assert_own_local_route(sent, task):
    for request in sent:
        assert request.url == httpx.URL(LOCAL + "/v1/chat/completions")
        assert json.loads(request.content)["model"] == model_of(task)


@pytest.mark.parametrize("outcome", OUTCOMES)
@pytest.mark.parametrize("task", FLAGS)
async def test_each_auxiliary_role_reports_empty_output_and_provider_failure_on_its_own_local_route(
        task, outcome):
    backend, sent = await local_backend(lambda request: reply(outcome, request))
    orch, router = hub(backend)
    try:
        await assert_no_result(task, outcome, orch, router)
    finally:
        await backend.client.aclose()

    # The model's own empty answer is retried only where the role documents it
    # (acquisition's second JSON attempt, at temperature 0); a failed call never is.
    retried = outcome == "empty" and task.startswith("acquisition_")
    assert len(sent) == (2 if retried else 1)
    assert_own_local_route(sent, task)
    if retried:
        assert [json.loads(request.content)["temperature"] for request in sent] == [0.2, 0.0]
    assert router.active_model == MAIN


@pytest.mark.parametrize("task", ("acquisition_capability", "acquisition_draft"))
async def test_acquisition_keeps_its_json_retry_for_a_model_that_only_reasoned(task):
    def exhausted(request):
        return httpx.Response(200, json={"choices": [{
            "message": {"role": "assistant", "content": "", "reasoning_content": "thinking about it"},
            "finish_reason": "length"}]})

    backend, sent = await local_backend(exhausted)
    orch, router = hub(backend)
    try:
        with pytest.raises(SynthesisError):
            await run_role(task, orch, router)
    finally:
        await backend.client.aclose()
    assert len(sent) == 2
    assert_own_local_route(sent, task)


async def test_backend_answers_a_reasoning_only_length_stop_with_the_exhausted_reply():
    """The fixture above produces the backend's fixed exhausted reply, not a failure."""
    backend, _ = await local_backend(lambda request: httpx.Response(200, json={"choices": [{
        "message": {"content": "", "reasoning_content": "thinking"}, "finish_reason": "length"}]}))
    try:
        assert await backend.generate(model="m", prompt="p") == THINKING_EXHAUSTED_REPLY
    finally:
        await backend.client.aclose()


@pytest.mark.parametrize("failing", FLAGS)
async def test_a_failing_role_leaves_every_other_role_on_its_own_model(failing):
    def handler(request):
        if json.loads(request.content)["model"] == model_of(failing):
            return reply("error", request)
        return success(request)

    backend, sent = await local_backend(handler)
    orch, router = hub(backend)
    results = {}
    try:
        for task in FLAGS:
            if task == failing:
                await assert_no_result(task, "error", orch, router)
            else:
                results[task] = await run_role(task, orch, router)
    finally:
        await backend.client.aclose()

    expected = {
        "session_title": SUCCESS["session_title"],
        "query_rewrite": SUCCESS["query_rewrite"],
        "review": parse_review_json(SUCCESS["review"]),
        "compression": SUCCESS["compression"],
        "acquisition_capability": CAPABILITY,
        "acquisition_draft": DRAFT,
        "soul_description": SUCCESS["soul_description"],
        "oneshot": SUCCESS["oneshot"],
    }
    assert results == {task: value for task, value in expected.items() if task != failing}
    assert [json.loads(request.content)["model"] for request in sent] == [model_of(task) for task in FLAGS]
    assert all(request.url == httpx.URL(LOCAL + "/v1/chat/completions") for request in sent)
    assert router.active_model == MAIN


# ── the approval-judge role ──────────────────────────────────────────────────────────


async def drain(q):
    for _ in range(50):
        tasks = list(q._judge_tasks)
        if not tasks:
            await asyncio.sleep(0)
            if not q._judge_tasks:
                return
            continue
        await asyncio.gather(*tasks, return_exceptions=True)


@pytest.mark.parametrize("outcome", ("answer", *OUTCOMES))
async def test_the_judge_role_stores_no_opinion_on_empty_output_or_provider_failure(
        tmp_path, monkeypatch, outcome):
    monkeypatch.setenv("JARVIS_ROLE_APPROVAL_JUDGE_MODEL", JUDGE_MODEL)
    monkeypatch.setenv("JARVIS_ROLE_APPROVAL_JUDGE_BASE_URL", JUDGE_BASE)
    main, main_sent = await local_backend(success)
    _, router = hub(main)
    status = aj.approval_judge_status(settings=lambda *_: "on-demand", router=router)
    assert status.configured and status.local and status.provider == "lm-studio"

    def judged(request):
        if outcome == "answer":
            return answer(request, '{"risk": 37, "why": "Writes one file under the workspace."}')
        return reply(outcome, request)

    adapter = aj._backend_for(status)
    await adapter.client.aclose()
    judge_sent = []
    adapter.client = llm_async_client("lm-studio", base_url=JUDGE_BASE, trust_env=False,
                                      transport=httpx.MockTransport(
                                          lambda request: judge_sent.append(request) or judged(request)))
    judge = aj.ApprovalJudge(router=router, settings=lambda *_: "on-demand",
                             backend_factory=lambda _status: adapter)
    q = ActionApprovalQueue(tmp_path / "action_approvals.json")
    q.attach_judge(judge)
    try:
        item = q.request(ACTION)
        before = (tmp_path / "action_approvals.json").read_bytes()
        await asyncio.wait_for(drain(q), timeout=5.0)
        stored = q.get(item["id"])
        if outcome == "answer":
            assert stored["judge"]["score"] == 37 and stored["judge"]["advisory"] is True
            assert stored["judge"]["judge"] == {"provider": "lm-studio", "model": JUDGE_MODEL, "local": True}
        else:
            assert "judge" not in stored
            assert (tmp_path / "action_approvals.json").read_bytes() == before
        assert stored["status"] == "pending" and stored["decided_by"] is None
        assert q.judge_status_public()["judging"] == []
    finally:
        await main.client.aclose()
        await adapter.client.aclose()

    assert len(judge_sent) == 1
    assert judge_sent[0].url == httpx.URL(JUDGE_BASE + "/v1/chat/completions")
    assert json.loads(judge_sent[0].content)["model"] == JUDGE_MODEL
    assert main_sent == []
    assert router.active_model == MAIN
