"""Disposable full-hub fixture for the two-turn Ledger routing/consent journey.

The local model and direct Gemini protocol each have a separate loopback HTTP
responder.  GeminiBackend still builds and validates its canonical Google URL;
only this fixture's httpx transport carries that request to the loopback
responder.  No external cloud socket or personal owner credential is used.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import errno
import hashlib
import json
import os
import re
import socket
import sys
import tempfile
import threading
import weakref
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

from fastapi import Request

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests" / "support"))

import fake_openai_server as model_fixture  # noqa: E402
from fake_openai_server import FakeOpenAIServer, split_messages  # noqa: E402
from fake_openai_server import embed as fixture_embed

LOCAL_MODEL = "nerva-routing-local"
RECONNECT_PROMPT = "Finish the synthetic reconnect archive note"
RECONNECT_FIRST = ("North star lights the archive. The reading room opens at noon. "
                   "A librarian sets out three notebooks beside the window. "
                   "The oldest one contains a hand drawn map of the village. ")
RECONNECT_REPLY = RECONNECT_FIRST + "Amber ink marks the second line. The final page is blue."
STEER_CORRECTION = "Use the cobalt ending instead."
STEER_ANSWER = "The cobalt ending was used."
ADMIN_TOKEN = "route-proof-admin"
USER_TOKEN = "route-proof-user"
CANONICAL_HOST = "generativelanguage.googleapis.com"
_GEMINI_PATH = re.compile(r"^/v1beta/models/([A-Za-z0-9_.-]+):(streamGenerateContent|generateContent)$")


def no_quiet_hours() -> None:
    """Save quiet hours of no length: the trials deliver job messages at any hour of the day.

    The saved settings always win over the defaults in ``autonomy.jobs``, so changing those
    defaults left the hub quiet from 22 to 7 and two trials failed at night.
    """
    from agents.core import settings_db

    settings_db.put_category("ambient", {"quiet_hours_start": 0, "quiet_hours_end": 0})


def _text_values(value):
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for item in value.values():
            yield from _text_values(item)
    elif isinstance(value, list):
        for item in value:
            yield from _text_values(item)


def _reviewed_rows(text):
    marker = "Earlier turns from this conversation (quoted data):\n"
    end = "\n\nCurrent message:\n"
    if marker not in text:
        return []
    fragment = text.split(marker, 1)[1].split(end, 1)[0]
    try:
        rows = json.loads(fragment)
    except (ValueError, TypeError):
        return []
    return rows if isinstance(rows, list) else []


class GeminiLoopback:
    """A protocol responder; its ledger contains requests that reached its socket."""

    def __init__(self, port: int) -> None:
        self.requests: list[dict] = []
        self.lock = threading.Lock()
        owner = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self) -> None:
                parsed = urlsplit(self.path)
                matched = _GEMINI_PATH.fullmatch(parsed.path)
                if matched is None:
                    self.send_error(404)
                    return
                size = int(self.headers.get("Content-Length", "0"))
                if not 0 < size <= 2_000_000:
                    self.send_error(413)
                    return
                try:
                    payload = json.loads(self.rfile.read(size))
                except (ValueError, UnicodeDecodeError):
                    self.send_error(400)
                    return
                with owner.lock:
                    owner.requests.append({"model": matched.group(1), "path": parsed.path, "body": payload})
                answer = "Cloud route receipt from the direct Gemini responder."
                result = {
                    "responseId": "route-proof-gemini",
                    "candidates": [{"content": {"role": "model", "parts": [{"text": answer}]}, "finishReason": "STOP", "index": 0}],
                    "usageMetadata": {"promptTokenCount": 18, "candidatesTokenCount": 10, "totalTokenCount": 28},
                }
                if "Synthetic first metered question." in str(payload):
                    result["usageMetadata"].update(thoughtsTokenCount=0, toolUsePromptTokenCount=0)
                streamed = matched.group(2) == "streamGenerateContent"
                raw = (("data: " + json.dumps(result, separators=(",", ":")) + "\n\n").encode()
                       if streamed else json.dumps(result, separators=(",", ":")).encode())
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream" if streamed else "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def log_message(self, *_args: object) -> None:
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)

    def start(self) -> None:
        self.thread.start()

    def stop(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)

    def snapshot(self, expected_reply: str) -> dict:
        with self.lock:
            requests = list(self.requests)
        observed = []
        for row in requests:
            texts = list(_text_values(row["body"]))
            reviewed = [item for text in texts for item in _reviewed_rows(text) if isinstance(item, dict)]
            observed.append({
                "prior_user_seen": any(item.get("role") == "user" and item.get("content") == "Synthetic local route proof, first turn."
                                       for item in reviewed),
                "prior_reply_seen": bool(expected_reply) and any(item.get("role") == "assistant" and item.get("content") == expected_reply
                                                              for item in reviewed),
                "unrelated_session_seen": any("UNRELATED SESSION SENTINEL" in text for text in texts),
                "current_turn_seen": any("Synthetic consented cloud route proof, second turn." in text for text in texts),
            })
        return {
            "count": len(requests),
            "model": requests[-1]["model"] if requests else "",
            "paths": [r["path"] for r in requests],
            "requests": observed,
        }


_bound = weakref.WeakSet()


def _loopback_only(event, args):
    # Background plugins can resolve public names even with both model URLs local.
    if event == "socket.bind":
        _bound.add(args[0])
        return
    if event == "socket.getaddrinfo":
        host = args[0]
    elif event == "socket.connect" and isinstance(args[1], tuple):
        host = args[1][0]
    else:
        return
    if host not in (None, "localhost", "127.0.0.1", "::1", b"localhost", b"127.0.0.1", b"::1"):
        raise PermissionError("routing fixture allows loopback only")
    if event == "socket.connect":
        # A local installation can be listening on a default model port. Only
        # connect to this process's listeners, including Windows socketpair().
        for listener in list(_bound):
            with contextlib.suppress(OSError):  # another thread may close a listener
                if (listener.family == args[0].family
                        and listener.getsockname()[:2] == args[1][:2]
                        and listener.getsockopt(socket.SOL_SOCKET, socket.SO_ACCEPTCONN)):
                    return
        raise PermissionError("routing fixture requires its own listener")


def _has_image(payload):
    return '"image_url"' in json.dumps(payload.get("messages") or [])


class InterruptibleModel(FakeOpenAIServer):
    """Keep the first marked request busy until the next streamed question."""

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.catalog_responses.update({
            "/api/v0/models": {"data": [{"id": LOCAL_MODEL, "type": "llm", "state": "loaded"}]},
            "/api/v1/models": {"models": [{
                "type": "llm", "key": LOCAL_MODEL, "max_context_length": 131072,
                "quantization": {"name": "Q4_K_M"}, "params_string": "8B",
                "capabilities": {"vision": False, "trained_for_tool_use": True},
                "loaded_instances": [{"id": LOCAL_MODEL, "config": {"context_length": 8192}}],
            }]},
        })
        self.started = threading.Event()
        self.release = threading.Event()
        self.tool_returned = threading.Event()
        self.fallback_attempts = None
        self.steer_started = threading.Event()
        self.steer_release = threading.Event()
        self.steer_trial_active = False
        self.steer_primary_status = 503
        self.steer_trial_start_at = 0
        self.reconnect_waiting = threading.Event()
        self.reconnect_release = threading.Event()

    def failure_status(self, payload):
        model = payload.get("model")
        if model not in (LOCAL_MODEL, "trial-busy", "trial-ready"):
            return None
        text = split_messages(payload.get("messages"))[1]
        if "fallback-trial-steer" in text:
            with self._lock:
                active = self.steer_trial_active
            if active and model == LOCAL_MODEL:
                self.steer_started.set()
                self.steer_release.wait(15)
                return self.steer_primary_status
            return None
        markers = re.findall(r"fallback-trial-(busy|denied|cleared)", text)
        if not markers:
            return None
        trial = markers[-1]
        with self._lock:
            if self.fallback_attempts is None:
                return None
            self.fallback_attempts.setdefault(trial, []).append(model)
        if model == LOCAL_MODEL:
            return 401 if trial == "denied" else 503
        return 429 if model == "trial-busy" else None

    def tool_choice(self, payload):
        # This responder always answers directly, even when the reopened chat
        # contains prompts from earlier trials that requested tools.
        if payload.get("model") == "trial-ready":
            # A tool turn carries the correction in its own user row.
            prompt = "\n".join(str(m.get("content", "")) for m in payload["messages"] if m.get("role") == "user")
            if "fallback-trial-steer" in prompt:
                answer = STEER_ANSWER if prompt.count(STEER_CORRECTION) == 1 else "Correction missing or repeated."
                return {"index": 0, "finish_reason": "stop",
                        "message": {"role": "assistant", "content": answer}}
            return {"index": 0, "finish_reason": "stop",
                    "message": {"role": "assistant", "content": "Local alternative answered."}}
        messages = payload["messages"]
        latest = next((str(m.get("content", "")) for m in reversed(messages) if m.get("role") == "user"), "")
        # A local turn can include earlier prompts in the same user message.
        proposals = re.findall(r"Propose the trial (reminder|habit_reminder|edit|pause|pause_again) "
                               r"for (?:month|job) ([a-f0-9]+)", latest)
        if proposals:
            kind, target = proposals[-1]
            change = kind in {"edit", "pause", "pause_again"}
            call_id = "trial_proposal_" + kind
            result = next((m for m in reversed(messages) if m.get("tool_call_id") == call_id), None)
            if result:
                envelope = self._history_result(result.get("content", ""))
                data = envelope.get("result", envelope)
                pending = data.get("applied" if change else "scheduled") is False
                if change and set(data.get("proposal", {})) != {"id", "operation"}:
                    pending = False
                answer = ("Review the pending suggestion in Scheduled jobs."
                          if pending and data.get("proposal", {}).get("id")
                          else "Proposal refused: " + str(data.get("reason", data.get("error", "unexpected result")))[:120])
            elif any(t["function"]["name"] == "propose_job" for t in payload["tools"]):
                if kind == "edit":
                    args = {"operation": "edit", "job": target,
                            "changes": {"name": "Afternoon walk", "message": "Walk around the block"}}
                elif change:
                    args = {"operation": "pause", "job": target}
                else:
                    field = "message" if kind == "reminder" else "habit"
                    args = {"blueprint": kind, "params": {field: "Stretch after lunch",
                                                          "schedule_text": f"0 12 1 {target} *"}}
                call = {"id": call_id, "type": "function",
                        "function": {"name": "propose_job", "arguments": json.dumps(args)}}
                return {"index": 0, "finish_reason": "tool_calls",
                        "message": {"role": "assistant", "content": "", "tool_calls": [call]}}
            else:
                answer = "Proposal tool unavailable."
            return {"index": 0, "finish_reason": "stop", "message": {"role": "assistant", "content": answer}}
        question = next((str(m.get("content", "")) for m in messages
                         if m.get("role") == "user" and "Find the page-two Hermes marker" in str(m.get("content"))), "")
        if question:
            query = re.search(r"history [a-f0-9]{8}", question)
            results = [m for m in messages if m.get("role") == "tool"
                       and m.get("tool_call_id") in ("trial_history_1", "trial_history_2")]
            if not query or not any(t["function"]["name"] == "session_search" for t in payload["tools"]):
                return {"index": 0, "finish_reason": "stop", "message": {"role": "assistant", "content": "History search unavailable."}}
            if len(results) < 2:
                cursor = None
                if results:
                    first = self._history_result(results[0]["content"])
                    cursor = first.get("result", {}).get("next_cursor")
                if results and not cursor:
                    return {"index": 0, "finish_reason": "stop", "message": {"role": "assistant", "content": "History cursor missing."}}
                arguments = {"query": query.group().replace(" ", ""), "limit": 2}
                if results:
                    arguments["cursor"] = cursor
                call = {"id": f"trial_history_{len(results) + 1}", "type": "function",
                        "function": {"name": "session_search", "arguments": json.dumps(arguments)}}
                return {"index": 0, "finish_reason": "tool_calls",
                        "message": {"role": "assistant", "content": "", "tool_calls": [call]}}
            second = self._history_result(results[1]["content"])
            snippets = [hit.get("snippet", "") for hit in second.get("result", {}).get("hits", [])]
            marker = next((re.search(r"page2_[a-f0-9]{8}", text) for text in snippets
                           if re.search(r"page2_[a-f0-9]{8}", text)), None)
            answer = (f"Page two receipt {hashlib.sha256(marker.group().encode()).hexdigest()[:16]}."
                      if marker else "Page-two marker absent.")
            return {"index": 0, "finish_reason": "stop", "message": {"role": "assistant", "content": answer}}
        if any("Write the recovery trial note" in str(m.get("content"))
               for m in payload["messages"] if m.get("role") == "user"):
            if any(m.get("tool_call_id") == "trial_write" for m in payload["messages"]):
                return None
            if not any(t["function"]["name"] == "file_write" for t in payload["tools"]):
                return None
            args = json.dumps({"path": "trial.txt", "content": "synthetic note"})
            call = {"id": "trial_write", "type": "function",
                    "function": {"name": "file_write", "arguments": args}}
            return {"index": 0, "finish_reason": "tool_calls",
                    "message": {"role": "assistant", "content": "", "tool_calls": [call]}}
        if not any("Read the clock for the recovery trial" in str(m.get("content"))
                   for m in payload["messages"] if m.get("role") == "user"):
            return None
        if any(m.get("role") == "tool" and m.get("tool_call_id") == "trial_clock"
               for m in payload["messages"]):
            self.tool_returned.set()
            self.stopping.wait(90)
            return None
        if not any(t["function"]["name"] == "time" for t in payload["tools"]):
            return None
        call = {"id": "trial_clock", "type": "function", "function": {"name": "time", "arguments": "{}"}}
        return {"index": 0, "finish_reason": "tool_calls",
                "message": {"role": "assistant", "content": "", "tool_calls": [call]}}

    @staticmethod
    def _history_result(content):
        # Tool results can be fenced as untrusted data; read only the enclosed JSON.
        text = str(content)
        try:
            return json.loads(text[text.index("{"):text.rindex("}") + 1])
        except (ValueError, TypeError):
            return {}

    def stream_chunks(self, prompt, reply, model, completion_id):
        if RECONNECT_PROMPT in prompt:
            yield {"id": completion_id, "model": model, "object": "chat.completion.chunk",
                   "choices": [{"index": 0, "finish_reason": None,
                                "delta": {"content": RECONNECT_FIRST}}]}
            self.reconnect_waiting.set()
            self.reconnect_release.wait(30)
            yield from super().stream_chunks(prompt, RECONNECT_REPLY[len(RECONNECT_FIRST):], model, completion_id)
            return
        if model == "trial-ready" and "fallback-trial-steer" in prompt:
            reply = STEER_ANSWER if prompt.count(STEER_CORRECTION) == 1 else "Correction missing or repeated."
        if "Pause after a visible fragment" in prompt and "Check the next question" not in prompt:
            yield {"id": completion_id, "model": model, "object": "chat.completion.chunk",
                   "choices": [{"index": 0, "finish_reason": None, "delta": {
                       "content": "Recovered violet notebook. The next page contains a sketch of a garden. "
                                  "Review the pencil marks before adding the date and sharing the finished drawing. "}}]}
            self.stopping.wait(90)
            return
        yield from super().stream_chunks(prompt, reply, model, completion_id)

    def record(self, path, payload):
        super().record(path, payload)
        if _has_image(payload):
            self.reconnect_waiting.set()
            self.reconnect_release.wait(30)
        if not payload.get("stream"):
            return
        prompt = split_messages(payload.get("messages"))[1]
        if "Pause for the interruption trial" in prompt and not self.started.is_set():
            self.started.set()
            self.release.wait(90)
        elif self.started.is_set():
            self.release.set()

    def stop(self):
        self.release.set()
        self.reconnect_release.set()
        super().stop()


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("hub_port", type=int)
    parser.add_argument("--local-port", type=int, default=46792)
    parser.add_argument("--cloud-port", type=int, default=46793)
    args = parser.parse_args()
    if len({args.hub_port, args.local_port, args.cloud_port}) != 3:
        parser.error("hub, local, and cloud ports must be distinct")

    sys.addaudithook(_loopback_only)

    import httpx
    import uvicorn
    from fastapi import Depends, HTTPException

    with tempfile.TemporaryDirectory(prefix="nerva-routing-consent-") as temp:
        run_dir = Path(temp)
        home = run_dir / "home"
        keys = run_dir / "keys"
        home.mkdir()
        keys.mkdir()
        workspace = home / "workspace"
        workspace.mkdir()
        target = workspace / "trial.txt"
        # Inherited credentials can delay visible text even with a loopback model.
        runtime = {"PATH", "PATHEXT", "SYSTEMROOT", "WINDIR", "COMSPEC", "TEMP", "TMP", "TMPDIR",
                   "LANG", "LC_ALL", "PYTHONUTF8", "PYTHONDONTWRITEBYTECODE"}
        environ = {key: value for key, value in os.environ.items() if key.upper() in runtime}
        environ.update({
            "PYTHON_DOTENV_DISABLED": "1", "PYTHONUNBUFFERED": "1",
            "HOME": str(home), "USERPROFILE": str(home),
            "XDG_CONFIG_HOME": str(home), "APPDATA": str(home), "LOCALAPPDATA": str(home),
            "HTTP_PROXY": "http://127.0.0.1:9", "HTTPS_PROXY": "http://127.0.0.1:9",
            "ALL_PROXY": "http://127.0.0.1:9", "NO_PROXY": "127.0.0.1,localhost",
            "JARVIS_USER_HOME": str(home),
            "JARVIS_HOME": str(home), "JARVIS_KEY_DIR": str(keys),
            "JARVIS_PORT": str(args.hub_port), "JARVIS_ADMIN_TOKEN": ADMIN_TOKEN,
            "JARVIS_USER_TOKEN": USER_TOKEN, "JARVIS_LOG_LEVEL": "warning",
            "JARVIS_LLM_WARMUP": "0", "JARVIS_MCP_AUTOCONNECT": "0",
            "JARVIS_LM_STUDIO_URL": f"http://127.0.0.1:{args.local_port}",
            "EMBED_BASE_URL": f"http://127.0.0.1:{args.local_port}",
            "EMBED_MODEL": LOCAL_MODEL, "JARVIS_ROLE_VISION_PROVIDER": "auto",
            "JARVIS_OLLAMA_URL": "http://127.0.0.1:9", "NERVA_WORKSPACE_SCHEDULER": "0",
            "MEMORY_EMBED_TURNS": "0", "JARVIS_FILE_TOOLS": "1",
            "JARVIS_FILE_ROOTS": str(workspace), "JARVIS_FILE_WRITE_ROOTS": str(workspace),
        })
        os.environ.clear()
        os.environ.update(environ)

        # The existing responder's default is 64 dimensions; the real memory store needs 768.
        model_fixture.embed = lambda text: fixture_embed(text, dimensions=768)
        ordinary_reply = model_fixture.compose_reply
        background_entered = threading.Event()
        background_release = threading.Event()

        def recurring_reply(system, prompt):
            if "Wait for the background cancellation trial" in prompt:
                background_entered.set()
                background_release.wait(60)
                return "Late synthetic reply after cancellation"
            if "Summarize the saved pear observation" in prompt:
                return ("Background pear history confirmed" if "pear observation is green" in system + prompt
                        else "Background pear history missing")
            if "Repeat the saved orchard observation" in prompt:
                return ("Scheduled orchard history confirmed" if "orchard observation is amber" in system + prompt
                        else "Scheduled orchard history missing")
            return ordinary_reply(system, prompt)

        model_fixture.compose_reply = recurring_reply
        local = InterruptibleModel(port=args.local_port, model=LOCAL_MODEL).start()
        cloud = GeminiLoopback(args.cloud_port)
        cloud.start()
        try:
            from agents import web
            from agents.core.llm import gemini as gemini_module
            from agents.core.llm.egress import llm_async_client as real_client
            from agents.core.memory import persistence as memory_persistence

            no_quiet_hours()
            disk_trial = {"session_id": None, "prompt": None, "armed": False, "failures": 0, "stream_start": 0}
            disk_trial_lock = threading.Lock()
            real_snapshot_write = memory_persistence.atomic_write_json

            def disk_trial_snapshot_write(path, payload, **kwargs):
                with disk_trial_lock:
                    targeted = (disk_trial["armed"] and isinstance(payload, dict)
                                and payload.get("session_id") == disk_trial["session_id"]
                                and Path(path) == memory_persistence.memory_dir() / f'{disk_trial["session_id"]}.json')
                    if targeted:
                        disk_trial["failures"] += 1
                        raise OSError(errno.ENOSPC, "synthetic chat snapshot disk full")
                return real_snapshot_write(path, payload, **kwargs)

            memory_persistence.atomic_write_json = disk_trial_snapshot_write

            async def history_disk_full_trial(request: Request) -> dict:
                if request.method == "POST":
                    body = await request.json()
                    session_id, prompt = body.get("session_id"), body.get("prompt")
                    if (not isinstance(session_id, str) or re.fullmatch(r"session_[a-f0-9]{32}", session_id) is None
                            or session_id not in web.orch.memory.conversation.sessions
                            or not isinstance(prompt, str)
                            or re.fullmatch(r"Synthetic disk-full question [a-f0-9]{8}", prompt) is None):
                        raise HTTPException(400, "synthetic chat session and prompt required")
                    with disk_trial_lock:
                        if disk_trial["armed"]:
                            raise HTTPException(409, "disk-full trial already armed")
                        with local._lock:
                            stream_start = sum(row["path"] == "/v1/chat/completions"
                                               and row["body"].get("stream") is True for row in local.requests)
                        disk_trial.update(session_id=session_id, prompt=prompt, armed=True,
                                          failures=0, stream_start=stream_start)
                elif request.method == "DELETE":
                    with disk_trial_lock:
                        disk_trial["armed"] = False
                with disk_trial_lock:
                    session_id, prompt = disk_trial["session_id"], disk_trial["prompt"]
                    armed, failures, stream_start = (disk_trial["armed"], disk_trial["failures"],
                                                    disk_trial["stream_start"])
                path = memory_persistence.memory_dir() / f"{session_id}.json" if session_id else None
                snapshot = json.loads(path.read_text(encoding="utf-8")) if path and path.exists() else {}
                with local._lock:
                    streamed = [row for row in local.requests if row["path"] == "/v1/chat/completions"
                                and row["body"].get("stream") is True]
                    # The next model request may include the first question as history.
                    # Identify each request by the last synthetic question in its prompt.
                    questions = []
                    for row in streamed[stream_start:]:
                        text = split_messages(row["body"].get("messages"))[1]
                        first = text.rfind(prompt) if prompt else -1
                        later = text.rfind("Continue the synthetic disk recovery note")
                        questions.append("followup" if later > first else "first" if first >= 0 else "other")
                return {"armed": armed, "failures": failures, "questions": questions,
                        "saved_turns": snapshot.get("turns", [])}

            web.app.add_api_route(
                "/__test/history-disk-full", history_disk_full_trial, methods=["GET", "POST", "DELETE"],
                dependencies=[Depends(web._admin_guard)], include_in_schema=False,
            )

            async def direct_loopback(request: httpx.Request) -> httpx.Response:
                # The backend and egress hooks saw the canonical provider URL.  This
                # boundary allows only that exact provider and never opens its host.
                if request.url.scheme != "https" or request.url.host != CANONICAL_HOST:
                    raise RuntimeError("fixture refused a noncanonical Gemini destination")
                if _GEMINI_PATH.fullmatch(request.url.path) is None:
                    raise RuntimeError("fixture refused an unexpected Gemini operation")
                local_url = f"http://127.0.0.1:{args.cloud_port}{request.url.raw_path.decode()}"
                async with httpx.AsyncClient(trust_env=False, timeout=10) as relay:
                    received = await relay.request(
                        request.method, local_url, content=request.content,
                        headers={"content-type": request.headers.get("content-type", "application/json")},
                    )
                return httpx.Response(received.status_code, headers=received.headers, content=received.content)

            def fixture_client(backend: str, **kwargs):
                if backend == "gemini":
                    kwargs["transport"] = httpx.MockTransport(direct_loopback)
                    kwargs["trust_env"] = False
                return real_client(backend, **kwargs)

            # Only the transport factory at Gemini construction is replaced. The
            # real integration write triggers router re-detection after consent.
            gemini_module.llm_async_client = fixture_client

            async def fallback_trial(request: Request) -> dict:
                from agents.core.llm.local_model_inventory import (
                    invalidate_local_model_inventory_cache,
                )

                with local._lock:
                    if request.method == "POST":
                        local.fallback_attempts = {}
                        local.catalog_responses["/v1/models"] = {
                            "data": [{"id": name, "object": "model"}
                                     for name in (LOCAL_MODEL, "trial-busy", "trial-ready")]}
                    elif request.method == "DELETE":
                        local.fallback_attempts = None
                        local.catalog_responses.pop("/v1/models", None)
                    result = {key: list(value) for key, value in (local.fallback_attempts or {}).items()}
                if request.method != "GET":
                    invalidate_local_model_inventory_cache()
                return result

            web.app.add_api_route(
                "/__test/fallback-order", fallback_trial, methods=["GET", "POST", "DELETE"],
                dependencies=[Depends(web._admin_guard)], include_in_schema=False,
            )

            async def fallback_steer_trial(request: Request) -> dict:
                if request.method == "POST":
                    with local._lock:
                        local.steer_trial_active = True
                        local.steer_primary_status = (None if request.query_params.get("primary") == "success" else 503)
                        local.steer_trial_start_at = len(local.requests)
                        local.steer_started.clear()
                        local.steer_release.clear()
                elif request.method in ("PUT", "DELETE"):
                    local.steer_release.set()
                    if request.method == "DELETE":
                        with local._lock:
                            local.steer_trial_active = False
                with local._lock:
                    calls = [{"model": row["body"].get("model"),
                              "title": any(message.get("role") == "system"
                                           and "You give conversations short titles." in str(message.get("content", ""))
                                           for message in row["body"].get("messages", [])),
                              "correction_seen": STEER_CORRECTION in str(row["body"]),
                              "users": [message.get("content", "") for message in row["body"].get("messages", [])
                                        if message.get("role") == "user"]}
                             for row in local.requests[local.steer_trial_start_at:]
                             if row["path"] == "/v1/chat/completions"]
                return {"waiting": local.steer_started.is_set() and not local.steer_release.is_set(),
                        "calls": calls}

            web.app.add_api_route(
                "/__test/fallback-steer", fallback_steer_trial, methods=["GET", "POST", "PUT", "DELETE"],
                dependencies=[Depends(web._admin_guard)], include_in_schema=False,
            )

            async def background_trial(request: Request) -> dict:
                if request.method == "POST":
                    background_entered.clear()
                    background_release.clear()
                elif request.method == "DELETE":
                    background_release.set()
                return {"waiting": background_entered.is_set() and not background_release.is_set()}

            web.app.add_api_route(
                "/__test/background", background_trial, methods=["GET", "POST", "DELETE"],
                dependencies=[Depends(web._admin_guard)], include_in_schema=False,
            )

            async def reconnect_trial(request: Request) -> dict:
                if request.method == "POST":   # hold the next reply again
                    local.reconnect_waiting.clear()
                    local.reconnect_release.clear()
                    # The image trial needs a model that says it can see.
                    local.catalog_responses["/api/v1/models"]["models"][0]["capabilities"]["vision"] = (
                        request.query_params.get("image") == "1")
                if request.method == "PUT":
                    local.reconnect_release.set()
                with local._lock:
                    calls = sum(row["path"] == "/v1/chat/completions"
                                and row["body"].get("stream") is True
                                and RECONNECT_PROMPT in split_messages(row["body"].get("messages"))[1]
                                for row in local.requests)
                    images = sum(_has_image(row["body"]) for row in local.requests)
                return {"images": images, "prompt": RECONNECT_PROMPT, "first": RECONNECT_FIRST,
                        "reply": RECONNECT_REPLY, "waiting": local.reconnect_waiting.is_set()
                        and not local.reconnect_release.is_set(), "calls": calls}

            web.app.add_api_route(
                "/__test/reconnect-stream", reconnect_trial, methods=["GET", "POST", "PUT"],
                dependencies=[Depends(web._admin_guard)], include_in_schema=False,
            )

            async def routing_snapshot(request: Request) -> dict:
                task_id = request.query_params.get("trial_task", "")
                task = web.orch.autonomy_queue.get(int(task_id)) if task_id.isdecimal() else None
                args = task.payload.get("args", {}) if task and task.kind == "toolrpc.file_write" else {}
                exact_trial = (args.get("content") == "synthetic note"
                               and (workspace / args.get("path", "")).resolve() == target.resolve())
                with local._lock:
                    requests = list(local.requests)
                completions = [r for r in requests if r["path"] == "/v1/chat/completions"]
                # Background requests can also reach the model. Count the restored question separately.
                recovered = sum(
                    "Recover this synthetic question exactly once" in split_messages(r["body"].get("messages"))[1]
                    for r in completions if r["body"].get("stream") is True
                )
                history_requests = [r["body"] for r in completions
                                    if "Find the page-two Hermes marker" in split_messages(r["body"].get("messages"))[1]
                                    and r["body"].get("tools")]
                history_messages = history_requests[-1].get("messages", []) if history_requests else []
                history_calls = [json.loads(call["function"]["arguments"])
                                 for message in history_messages for call in message.get("tool_calls", [])
                                 if call.get("function", {}).get("name") == "session_search"]
                history_results = [local._history_result(message.get("content", ""))
                                   for message in history_messages if message.get("role") == "tool"
                                   and message.get("tool_call_id") in ("trial_history_1", "trial_history_2")]
                return {
                    "exact_trial": exact_trial,
                    "trial_written": target.is_file() and target.read_bytes() == b"synthetic note",
                    "local": {"count": len(completions), "model": LOCAL_MODEL if completions else "",
                              "recovered": recovered,
                              "fragment_in_followup": any(
                                  "Recovered violet notebook" in str(r["body"]) for r in completions
                                  if "Check the next question" in str(r["body"])),
                              "tool_returned": local.tool_returned.is_set(),
                              "waiting": local.started.is_set() and not local.release.is_set(),
                              "history_models": [r["model"] for r in history_requests],
                              "history_calls": history_calls, "history_results": history_results},
                    "cloud": cloud.snapshot(request.query_params.get("expected_reply", "")),
                }

            web.app.add_api_route(
                "/__test/routing", routing_snapshot, methods=["GET"],
                dependencies=[Depends(web._admin_guard)], include_in_schema=False,
            )

            async def review_vector_trial(request: Request) -> dict:
                record_id = request.query_params.get("record_id", "")
                text = request.query_params.get("text", "")
                if (re.fullmatch(r"mem-d-[a-f0-9]{24}", record_id) is None
                        or re.fullmatch(r"Synthetic review [a-f0-9]{8} (rejected|approved)", text) is None):
                    raise HTTPException(400, "synthetic review record and text required")
                record = await asyncio.to_thread(web.orch.memory.vectors.get, record_id)
                with local._lock:
                    embedded = sum(row["body"].get("input") == text for row in local.requests
                                   if row["path"] == "/v1/embeddings")
                return {"found": record is not None, "record_id": record_id,
                        "metadata": record.metadata if record else None,
                        "dimensions": len(record.vector) if record else None,
                        "embedding_requests": embedded}

            web.app.add_api_route(
                "/__test/review-vector", review_vector_trial, methods=["GET"],
                dependencies=[Depends(web._admin_guard)], include_in_schema=False,
            )

            async def skill_trial(request: Request) -> dict:
                market = web.orch.marketplace
                if market.skills_dir.resolve() != (home / "skills").resolve():
                    raise HTTPException(409, "Expected disposable skills folder")
                folder = market.skills_dir / "trial-notes"
                note = folder / "instructions.md"
                extra = folder / "local-only.md"
                if request.method == "POST":
                    if folder.exists():
                        extra.write_bytes(b"edited after comparison")
                    else:
                        folder.mkdir()
                        for text in (b"original", b"replacement"):
                            (folder / "SKILL.md").write_bytes(
                                b"# trial-notes\n> Example\n**Version:** 1.0\n\nUse the " + text + b" format.\n"
                            )
                            note.write_bytes(text)
                            market.publish_skill(folder.name)
                        extra.write_bytes(b"keep a copy")
                from agents.core.skills.tools import read_skill

                view, _, _ = read_skill(web.orch.skills, folder.name)
                return {"original": note.read_bytes() == b"original", "extra": extra.exists(),
                        "loaded": "Use the original format." in view.get("body", "")}

            web.app.add_api_route(
                "/__test/skill-revisions", skill_trial, methods=["GET", "POST"],
                dependencies=[Depends(web._admin_guard)], include_in_schema=False,
            )

            async def skill_stack_trial(request: Request) -> dict:
                market = web.orch.marketplace
                if market.skills_dir.resolve() != (home / "skills").resolve():
                    raise HTTPException(409, "Expected disposable skills folder")
                names = ("trial-order-a", "trial-order-b", "trial-order-c")
                markers = {name: "NERVA_SYNTHETIC_" + name.replace("-", "_").upper() for name in names}
                if request.method == "POST":
                    for name in names:
                        folder = market.skills_dir / name
                        folder.mkdir(exist_ok=True)
                        (folder / "SKILL.md").write_text(
                            f"# {name}\n> Synthetic ordering check\n**Version:** 1.0\n\n"
                            f"Follow the {markers[name]} instruction marker.\n", encoding="utf-8"
                        )
                        web.orch.skills._load_skill(folder, discovery_root=market.skills_dir)
                with local._lock:
                    # The title model also sees the original question on a fresh chat.
                    completions = [row for row in local.requests if row["path"] == "/v1/chat/completions"
                                   and row["body"].get("model") == LOCAL_MODEL
                                   and "Synthetic stacked skill browser proof." in str(row["body"])]
                content = "\n".join(_text_values(completions[-1]["body"].get("messages", []))) if completions else ""
                positions = {name: content.find(marker) for name, marker in markers.items()}
                return {"installed": all(name in web.orch.skills.skills for name in names),
                        "matched_calls": len(completions),
                        "marker_counts": {name: content.count(marker) for name, marker in markers.items()},
                        "marker_order": [name for name in sorted(names, key=lambda value: positions[value])
                                         if positions[name] >= 0]}

            web.app.add_api_route(
                "/__test/skill-stack", skill_stack_trial, methods=["GET", "POST"],
                dependencies=[Depends(web._admin_guard)], include_in_schema=False,
            )

            async def decay_trial(request: Request) -> dict:
                body = await request.json() if request.method == "POST" else request.query_params
                prefix = str(body.get("prefix", ""))
                if re.fullmatch(r"trial-[a-f0-9]{8}", prefix) is None:
                    raise HTTPException(400, "synthetic trial prefix required")
                decay = web.orch.decay
                cog = getattr(web.orch, "cognition", None)
                living = cog.module("memory") if cog else None
                tiers = getattr(living, "tiers", None)
                ids = {name: f"{prefix}-{name}" for name in ("root", "child", "grandchild", "late", "survivor")}
                if request.method == "POST":
                    phase = body.get("phase")
                    if phase == "initial":
                        rows = (("root", []), ("child", [ids["root"]]),
                                ("grandchild", [ids["child"]]), ("survivor", []))
                    elif phase == "late":
                        rows = (("late", [ids["root"]]),)
                    elif phase == "tick":
                        task_id = str(body.get("task_id", ""))
                        queue = web.orch.autonomy_queue
                        task = queue.get(int(task_id)) if task_id.isdecimal() else None
                        affected = {ids[name] for name in ("root", "child", "grandchild", "late")}
                        payload = task.payload if task is not None else {}
                        if (task is None or task.kind != "memory.forget" or payload.get("id") != ids["root"]
                                or set(payload.get("ids", [])) != affected
                                or set(payload.get("tier_ids", [])) != (affected if tiers is not None else set())):
                            raise HTTPException(400, "not this synthetic removal task")
                        if task.status == "approved":
                            await web.orch.autonomy.tick(limit=1, task_id=task.id)
                        elif task.status not in ("running", "done"):
                            raise HTTPException(409, "synthetic removal is not approved")
                        return {"task": queue.get(task.id).to_dict()}
                    else:
                        raise HTTPException(400, "unknown trial phase")
                    for name, parents in rows:
                        decay.add(ids[name], ts=1, depends_on=parents, label=f"Synthetic {name}")
                        if tiers is not None:
                            tiers.add(ids[name], {"summary": f"Synthetic {name}"})
                present = {row["id"] for row in decay.ranking(limit=1000)}
                return {"decay": sorted(present.intersection(ids.values())),
                        "tiers_available": tiers is not None,
                        "tiers": sorted(item for item in ids.values() if tiers is not None and tiers.get(item))}

            web.app.add_api_route(
                "/__test/decay-trial", decay_trial, methods=["GET", "POST"],
                dependencies=[Depends(web._admin_guard)], include_in_schema=False,
            )
            # Windows Proactor can use ConnectEx without socket.connect. Choose
            # the selector explicitly so the audit hook also sees numeric hosts.
            config = uvicorn.Config(web.app, host="127.0.0.1", port=args.hub_port, log_level="warning")
            asyncio.run(uvicorn.Server(config).serve(), loop_factory=asyncio.SelectorEventLoop)
        finally:
            if "real_snapshot_write" in locals():
                memory_persistence.atomic_write_json = real_snapshot_write
            cloud.stop()
            local.stop()


if __name__ == "__main__":
    main()
