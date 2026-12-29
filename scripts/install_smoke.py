"""Fast install smoke for ORIZONT 26 P2.5.

Default path: boot a real Orchestrator with one fake local LLM backend, verify
``/readyz`` through the FastAPI app, and run one deterministic chat turn. The
optional ``--dev`` flag runs the full pytest suite after the smoke succeeds.

``--answer-with MODEL`` asks more: it starts this copy as ``start.sh`` does, on a free port with an
empty data folder and without your ``.env``, sends one chat message, and passes only when that
Ollama model wrote the answer. No pretend model takes part:

    ollama pull qwen2.5:0.5b
    .venv/bin/python scripts/install_smoke.py --answer-with qwen2.5:0.5b
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
import tempfile
import time
import urllib.error
import urllib.request
import warnings
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from pathlib import Path
from types import SimpleNamespace

REPO_ROOT = Path(__file__).resolve().parent.parent
AGENTS_ROOT = REPO_ROOT / "agents"
FAKE_MODEL = "install-smoke-fake-model"
FAKE_BACKEND_NAME = "install-smoke-fake-local"
DEFAULT_REPLY = "Install smoke reply: Nerva is alive."
DEFAULT_USER_TEXT = "Install smoke: please answer from the fake local model."
OLLAMA_URL = "http://127.0.0.1:11434"
LIVE_USER_TEXT = "Say hello in one short sentence."
#: A small computer without a usable graphics chip reads the hub's instructions for minutes. This asks whether it
#: answers, not how fast.
LIVE_ANSWER_S = 900
#: The least context a chosen model may run with (``local_fitness.DEFAULT_FLOOR``). Ollama gives a small one 4,096.
LIVE_CONTEXT = 16_384


def _ensure_paths() -> None:
    for path in (REPO_ROOT, AGENTS_ROOT):
        text = str(path)
        if text not in sys.path:
            sys.path.insert(0, text)


def _quiet_optional_cli_warnings() -> None:
    """Keep the install smoke output focused on pass/fail.

    The orchestrator may warn about optional host capabilities (Docker/wasmtime)
    or locally-broken unsigned skills. Those are useful during normal debugging,
    but they are not install-smoke failures when `/readyz` and the fake turn pass.
    """
    import logging

    for name in ("jarvis.sandbox", "jarvis.skills", "jarvis.skills.loader"):
        logging.getLogger(name).setLevel(logging.ERROR)
    warnings.filterwarnings(
        "ignore",
        message=r".*starlette\.testclient.*deprecated.*",
        category=Warning,
    )


@contextmanager
def _temporary_env(updates: dict[str, str | None]) -> Iterator[None]:
    """*updates* while the block runs; a variable given as None is not set in it."""
    previous = {key: os.environ.get(key) for key in updates}
    for key, value in updates.items():
        if value is None:
            os.environ.pop(key, None)
        else:
            os.environ[key] = value
    try:
        yield
    finally:
        for key, value in previous.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value


@dataclass
class SmokeResult:
    ok: bool
    ready_status: int
    agents: int
    channels: int
    model: str
    reply: str
    elapsed_seconds: float


def _only_here(state_dir: Path) -> dict[str, str | None]:
    """The environment of the whole smoke. Its hub writes a conversation, costs and settings, and the
    owner's data folder may be full of real ones: every name that leads there is replaced (H623)."""
    names = ("HOME", "PROFILE", "MEMORY_DIR", "USER_HOME", "LLM_WARMUP", "TESTING")
    return {
        **{f"{spelling}_{name}": None for spelling in ("JARVIS", "NERVA") for name in names},
        "JARVIS_HOME": str(state_dir), "JARVIS_LLM_WARMUP": "0", "JARVIS_TESTING": "1",
    }


async def _build_fake_orchestrator(reply: str):
    _ensure_paths()
    from agents.core.config import JarvisConfig
    from agents.core.llm.base import LLMBackend
    from agents.core.llm.providers import get_profile
    from agents.core.orchestrator import Orchestrator

    class FakeBackend(LLMBackend):
        def __init__(self, text: str):
            self.profile = get_profile("lm-studio")
            self.base_url = "http://127.0.0.1:1234/v1"
            self.reply = text
            self.calls: list[dict] = []

        async def generate(
            self,
            model: str,
            prompt: str,
            system: str = "",
            max_tokens: int = 1024,
            temperature: float = 0.7,
        ) -> str:
            self.calls.append({
                "model": model,
                "prompt": prompt,
                "system": system,
                "max_tokens": max_tokens,
                "temperature": temperature,
            })
            return self.reply

    fake = FakeBackend(reply)
    orch = Orchestrator(JarvisConfig())

    async def _fake_detect() -> None:
        router = orch.llm_router
        router._backend = fake
        router._backend_name = FAKE_BACKEND_NAME
        router._detected_model = FAKE_MODEL
        router._local_model = FAKE_MODEL
        router._local_available = True
        router._ollama_available = False
        router._cloud_available = False
        router._claude_available = False

    orch.llm_router.detect = _fake_detect
    await orch.load_agents()
    return orch, fake


async def run_install_smoke(
    *,
    state_dir: Path | None = None,
    reply: str = DEFAULT_REPLY,
    user_text: str = DEFAULT_USER_TEXT,
) -> SmokeResult:
    started = time.perf_counter()
    owned_tmp: tempfile.TemporaryDirectory[str] | None = None
    if state_dir is None:
        owned_tmp = tempfile.TemporaryDirectory(
            prefix="jarvis-install-smoke-",
            ignore_cleanup_errors=True,
        )
        state_dir = Path(owned_tmp.name)
    else:
        state_dir.mkdir(parents=True, exist_ok=True)
    try:
        with _temporary_env(_only_here(state_dir)):      # from the first import to the last write
            return await _smoke(reply, user_text, started)
    finally:
        if owned_tmp is not None:
            owned_tmp.cleanup()


async def _smoke(reply: str, user_text: str, started: float) -> SmokeResult:
    orch = None
    try:
        orch, fake = await _build_fake_orchestrator(reply)
        from fastapi.testclient import TestClient

        from agents import web

        previous_orch = web.orch
        web.orch = orch
        try:
            client = TestClient(web.app)
            ready = client.get("/readyz")
            if ready.status_code != 200:
                raise RuntimeError(f"/readyz returned {ready.status_code}: {ready.text}")

            session_id = await orch.memory.new_session("install_smoke")
            actual_reply = await orch.handle_input(
                user_text,
                channel="web",
                session_id=session_id,
            )
            if actual_reply != reply:
                raise RuntimeError("fake LLM reply did not reach the chat turn")
            if not fake.calls or fake.calls[-1]["model"] != FAKE_MODEL:
                raise RuntimeError("chat turn did not use the fake local model")

            data = ready.json()
            return SmokeResult(
                ok=True,
                ready_status=ready.status_code,
                agents=int(data["checks"]["agents_loaded"]),
                channels=int(data["checks"]["channels"]),
                model=FAKE_MODEL,
                reply=actual_reply,
                elapsed_seconds=round(time.perf_counter() - started, 3),
            )
        finally:
            web.orch = previous_orch
    finally:
        if orch is not None:
            await orch.aclose()


def wrote_the_answer(body: dict, model: str) -> None:
    """Refuse a ``/chat`` reply that *model* on Ollama did not write. A turn that failed, or that something
    else answered, is a reply with text and status 200 as well, so only its receipt tells."""
    usage = body.get("usage") or {}
    called = sorted({f"{row['provider']}:{row['model']}" for row in usage.get("breakdown") or []})
    kind = (((body.get("outcome") or {}).get("completion")) or {}).get("kind")
    said = f"the turn ended as {kind!r}, asked {called or 'no model'} and said {str(body.get('reply'))[:300]!r}"
    if called != [f"ollama:{model}"] or usage.get("breakdown_truncated") is not False:
        raise RuntimeError(f"ollama:{model} did not answer alone: {said}")
    if kind != "answered" or not usage.get("output_tokens") or not str(body.get("reply") or "").strip():
        raise RuntimeError(f"ollama:{model} was asked and wrote no answer: {said}")


def run_live_answer(model: str, *, ollama_url: str = OLLAMA_URL, state_dir: Path | None = None) -> SmokeResult:
    """Start this copy for real, send one message, and return what *model* answered."""
    _ensure_paths()
    from scripts import bootstrap, install_acceptance

    started = time.perf_counter()
    with tempfile.TemporaryDirectory(prefix="nerva-live-answer-", ignore_cleanup_errors=True) as owned:
        state = Path(state_dir or owned).resolve()
        log: list[str] = []
        hub = SimpleNamespace(port=install_acceptance._free_port(), log=log.append, env={
            **bootstrap.subprocess_env(install_acceptance._env(state / "home")),
            "JARVIS_HOME": str(state / "data"), "PYTHON_DOTENV_DISABLED": "1",
            # A small model likes to end with "[learn: ...]", and the draft of that skill goes to the program's
            # own folder unless there is a folder of the owner.
            "JARVIS_USER_HOME": str(state / "home"),
            "JARVIS_OLLAMA_URL": ollama_url,
            "JARVIS_LM_STUDIO_URL": "http://127.0.0.1:9",       # it would be asked before Ollama
        })

        def ask(method: str, path: str, body: dict | None = None, wait: float = 30) -> dict:
            request = urllib.request.Request(  # nosec B310 - this computer's own port
                f"http://127.0.0.1:{hub.port}{path}", method=method, headers={"Content-Type": "application/json"},
                data=None if body is None else json.dumps(body).encode())
            try:
                with install_acceptance._direct().open(request, timeout=wait) as reply:
                    return json.loads(reply.read())
            except urllib.error.HTTPError as refused:
                raise RuntimeError(f"{path} answered {refused.code}: {refused.read(2000).decode('utf-8', 'replace')}") from refused

        try:
            with install_acceptance._Hub(hub, REPO_ROOT):
                checks = ask("GET", "/readyz")["checks"]
                ask("PUT", "/api/admin/settings/agents", {"values": {"agent_timeout_seconds": LIVE_ANSWER_S}})
                # As an owner chooses a model in Settings. Without a choice the hub takes the first one Ollama lists.
                ask("PUT", "/api/admin/settings/llm", {"values": {"ollama_num_ctx": LIVE_CONTEXT}})
                ask("PUT", "/api/admin/settings/llm", {"values": {"default_model": model}})
                body = ask("POST", "/chat", {"message": LIVE_USER_TEXT}, LIVE_ANSWER_S + 60)
                wrote_the_answer(body, model)
        except Exception as exc:
            raise RuntimeError(f"{exc}\n{''.join(log)[-4000:]}") from exc
    return SmokeResult(ok=True, ready_status=200, agents=int(checks["agents_loaded"]), channels=int(checks["channels"]),
                       model=model, reply=body["reply"], elapsed_seconds=round(time.perf_counter() - started, 3))


def run_dev_suite() -> int:
    import pytest

    return pytest.main([
        "tests/",
        "-n",
        "auto",
        "--dist",
        "loadfile",
        "--timeout=90",
        "-q",
        "--tb=short",
    ])


async def _async_main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run Nerva install smoke.")
    parser.add_argument("--state-dir", type=Path, default=None,
                        help="Optional smoke state directory; defaults to a temp dir.")
    parser.add_argument("--dev", action="store_true",
                        help="After the fast smoke, run the full pytest suite.")
    parser.add_argument("--json", action="store_true",
                        help="Print machine-readable JSON.")
    parser.add_argument("--answer-with", metavar="MODEL",
                        help="Start this copy for real and require one answer from this model, named as `ollama list` shows it.")
    parser.add_argument("--ollama", metavar="URL", default=OLLAMA_URL,
                        help=f"With --answer-with: where Ollama listens (default {OLLAMA_URL}).")
    args = parser.parse_args(argv)

    _quiet_optional_cli_warnings()
    if args.answer_with:
        result = await asyncio.to_thread(run_live_answer, args.answer_with, ollama_url=args.ollama,
                                         state_dir=args.state_dir)
    else:
        result = await run_install_smoke(state_dir=args.state_dir)
    payload = asdict(result)
    if args.json:
        print(json.dumps(payload, indent=2, sort_keys=True))
    else:
        print(
            "Install smoke passed: "
            f"{result.agents} agents, /readyz {result.ready_status}, "
            f"{'answer' if args.answer_with else 'fake turn'} via {result.model} in {result.elapsed_seconds}s"
        )

    if args.dev:
        return run_dev_suite()
    return 0


def main(argv: list[str] | None = None) -> int:
    try:
        return asyncio.run(_async_main(argv))
    except Exception as exc:
        print(f"Install smoke failed: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
