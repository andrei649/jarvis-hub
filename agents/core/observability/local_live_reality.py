"""V1 live contracts — this machine's own model server and its installed Chrome.

Both cases need the owner's hardware and no account. They are registered in the reality
harness as ``live=True``, so they are skipped unless ``JARVIS_REALITY_HARNESS=1``, and
``python -m agents.core.observability.reality_evidence --local-live`` runs them alone.

* ``local-model-live``: one real turn of a strictly local agent, through the hub's own
  router, guardrails and local-only gate, on the LM Studio or Ollama of this machine.
* ``installed-chrome-live``: one approved ``browser_run`` plan, through the tool surface,
  the Action Kernel, the approval queue and the worker, in the installed Chrome, on a page
  this file serves on 127.0.0.1.

Each case runs in a child process with its own temporary data folder. The child gets a short
list of environment variables, no key among them, and the two model server addresses, checked
to be loopback. In its own Python an audit hook (:class:`Isolation`) refuses to open the hub's
data folder or to connect to another machine. Chrome is a separate program: the browser rail
starts it with a table in which only the case's own page has an address.

A case that cannot run here answers ``not exercised on this host`` with a reason that starts
with ``owner_live_``; it never passes. Everything else that is not a pass is a failure.
"""

from __future__ import annotations

import asyncio
import json
import os
import subprocess  # nosec B404 - fixed argv, no shell, only this file's own child
import sys
import tempfile
from collections.abc import Iterable, Mapping
from pathlib import Path

from agents.core.observability.reality_types import RealityCase
from agents.core.paths import (
    app_root,
    data_root,
    install_root,
    is_frozen,
    profile_error,
    profiles_root,
    user_home,
)

MODEL_CASE, CHROME_CASE = "local-model-live", "installed-chrome-live"
MODEL_SECONDS = 240.0      # a large model may first have to be read from disk
CHROME_SECONDS = 90.0
_GRACE_SECONDS = 60.0      # the child's start, its imports and its clean-up
_ADDRESSES = (("JARVIS_LM_STUDIO_URL", "http://localhost:1234"),
              ("JARVIS_OLLAMA_URL", "http://localhost:11434"))
#: What the child inherits. Everything else stays behind: keys, proxies, hub settings.
_INHERITED = frozenset({
    "PATH", "HOME", "USERPROFILE", "HOMEDRIVE", "HOMEPATH", "USERNAME", "USER", "LOGNAME",
    "SYSTEMROOT", "SYSTEMDRIVE", "WINDIR", "COMSPEC", "PATHEXT", "TEMP", "TMP", "TMPDIR",
    "APPDATA", "LOCALAPPDATA", "PROGRAMDATA", "PROGRAMFILES", "PROGRAMFILES(X86)", "PROGRAMW6432",
    "LANG", "LC_ALL", "LC_CTYPE", "TZ", "XDG_RUNTIME_DIR", "LD_LIBRARY_PATH",
    "PYTHONPATH", "PYTHONHOME", "PYTHONPYCACHEPREFIX", "VIRTUAL_ENV",
})


def hub_data_roots(environ: Mapping[str, str] | None = None) -> list[Path]:
    """Where a hub's own data and keys are on this machine. Raises on a bad profile name."""
    env = os.environ if environ is None else environ
    refused = profile_error(env)
    if refused:
        raise RuntimeError(refused)
    default = {key: value for key, value in env.items()
               if key not in {"JARVIS_HOME", "JARVIS_MEMORY_DIR", "JARVIS_PROFILE"}}
    roots = [data_root(env), install_root(env), profiles_root(install_root(env)), install_root(default),
             install_root({}), app_root() / ".env",
             Path(env.get("JARVIS_KEY_DIR") or Path.home() / ".config" / "jarvis"), Path.home() / ".jarvis"]
    folder = user_home(env)
    return [*roots, folder] if folder is not None else roots


def _spellings(path) -> set[str]:
    """*path* as written and with its links followed, in the form the hook compares."""
    raw = os.path.abspath(os.fsdecode(path))
    return {os.path.normcase(raw), os.path.normcase(os.path.realpath(raw))}


_WINDOWS = os.name == "nt"


def _sqlite_file(address: str) -> str:
    """The file an sqlite ``file:`` address names; the hub's code opens many databases by one."""
    from urllib.parse import unquote

    path = address.removeprefix("file:").split("#", 1)[0].split("?", 1)[0]
    if path.startswith("//"):              # the machine's name, which is empty or localhost
        path = "/" + path[2:].partition("/")[2]
    path = unquote(path)
    return path[1:] if _WINDOWS and path[:1] == "/" and path[2:3] == ":" else path


def inside(path, roots: Iterable) -> bool:
    """Whether *path* is one of *roots* or lies under one."""
    bases = {base for root in roots for base in _spellings(root)}
    return any(_depth(name, bases) for name in _spellings(path))


def _depth(path: str, roots: Iterable[str]) -> int:
    """How much of *path* the closest of *roots* covers; 0 when it is under none."""
    return max((len(root) for root in roots
                if path == root or path.startswith(root.rstrip(os.sep) + os.sep)), default=0)


class Isolation:
    """An audit hook: *protected* folders cannot be opened and other machines cannot be reached.

    A folder in *allowed* may lie inside a protected one (the application, the case's own
    scratch folder): the closest folder decides.
    """

    _FILES = frozenset({"open", "sqlite3.connect", "os.listdir", "os.scandir", "os.mkdir",
                        "os.remove", "os.rename", "os.rmdir", "os.truncate", "os.link",
                        "os.symlink", "os.chmod"})
    _TWO_FILES = frozenset({"os.rename", "os.link", "os.symlink"})     # elsewhere the second is a mode

    def __init__(self, protected: Iterable, allowed: Iterable) -> None:
        self._protected = {name for path in protected for name in _spellings(path)}
        self._allowed = {name for path in allowed for name in _spellings(path)}
        self.opened = 0

    def install(self) -> None:
        sys.addaudithook(self._hook)

    def _hook(self, event: str, args: tuple) -> None:
        if event in self._FILES:
            if any(self._is_protected(arg) for arg in args[:2 if event in self._TWO_FILES else 1]):
                self.opened += 1
                raise PermissionError("the reality case may not open the hub's data")
        elif event == "socket.connect":
            address = args[1]
            if isinstance(address, tuple) and not _loopback(address[0]):
                raise PermissionError("the reality case may only reach this machine")
        elif event == "socket.getaddrinfo" and not _loopback(args[0]):
            raise PermissionError("the reality case may only reach this machine")

    def _is_protected(self, value) -> bool:
        if not isinstance(value, (str, bytes, os.PathLike)):
            return False
        text = os.fsdecode(value)
        # As written and with every link followed: a folder on the way may be a link, inside an
        # allowed folder too.
        for path in _spellings(_sqlite_file(text) if text.startswith("file:") else text):
            blocked = _depth(path, self._protected)
            if blocked and blocked >= _depth(path, self._allowed):
                return True
        return False


def _loopback(host) -> bool:
    import ipaddress

    if host is None or host in ("", b""):
        return True                     # this machine, as a server or a wildcard asks for it
    name = (host.decode("ascii", "replace") if isinstance(host, bytes) else str(host)).lower().rstrip(".")
    if name == "localhost":
        return True
    try:
        return ipaddress.ip_address(name.split("%", 1)[0]).is_loopback
    except ValueError:
        return False


# ── the parent's side: start the child, read its one answer ───────────────────────────

def _not_exercised(reason: str, detail: str) -> dict:
    return {"passed": False, "detail": f"not exercised on this host: {detail}",
            "metadata": {"status": "degraded", "reason": f"owner_live_{reason}"}}


def _failed(detail: str, **metadata) -> dict:
    return {"passed": False, "detail": detail, "metadata": {"status": "failed", **metadata}}


def _passed(detail: str, **metadata) -> dict:
    return {"passed": True, "detail": detail, "metadata": {"status": "passed", "locality": "local", **metadata}}


def _child_environment(home: Path, extra: Mapping[str, str]) -> dict[str, str]:
    env = {key: value for key, value in os.environ.items() if key.upper() in _INHERITED}
    return {**env, "JARVIS_HOME": str(home / "memory"), "JARVIS_USER_HOME": str(home),
            "JARVIS_KEY_DIR": str(home / "keys"), "JARVIS_STRICT_LOCAL": "1",
            "PYTHONUTF8": "1", "NO_PROXY": "*", **extra}


def _run_child(case: str, seconds: float, extra: Mapping[str, str], model: str = "") -> dict:
    if is_frozen():
        return _not_exercised("needs_a_checkout", "the packaged app cannot start this case; "
                              "run the command from a source checkout")
    try:
        protected = [str(root) for root in hub_data_roots()]
    except RuntimeError as exc:
        return _failed(str(exc))
    with tempfile.TemporaryDirectory(prefix="nerva-reality-", ignore_cleanup_errors=True) as made:
        home = Path(made).resolve()       # Windows: the long form, which the browser journal needs
        question = home / "case.json"
        answer = home / "answer.json"
        question.write_text(json.dumps({"case": case, "seconds": seconds, "protected": protected,
                                        "model": model}), encoding="utf-8")
        try:
            done = subprocess.run(  # noqa: S603  # nosec B603 - this interpreter, a fixed module, no shell
                [sys.executable, "-m", "agents.core.observability.local_live_reality", str(home)],
                cwd=app_root(), env=_child_environment(home, extra), stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, timeout=seconds + _GRACE_SECONDS,
                check=False)
        except subprocess.TimeoutExpired:
            return _failed(f"no result within {int(seconds + _GRACE_SECONDS)} seconds")
        try:
            result = json.loads(answer.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            last = done.stderr.decode("utf-8", "replace").strip().splitlines()[-1:] or ["no output"]
            return _failed(f"the case stopped without a result: {last[0][:300]}")
    return result if isinstance(result, dict) else _failed("the case gave an unreadable result")


def _model_environment(overrides: Mapping[str, str]) -> dict[str, str]:
    """The two model server addresses for the child. ValueError names one that is not here."""
    from agents.core.env_alias import preferred_name
    from agents.core.env_config import env_str
    from agents.core.llm.model_roles import public_local_origin

    env = {}
    for name, default in _ADDRESSES:
        origin = public_local_origin((overrides.get(name) or env_str(name).strip() or default).strip())
        if not origin:
            raise ValueError(preferred_name(name))
        env[name] = origin
    return env


def _model_probe(overrides: Mapping[str, str]):
    async def probe() -> dict:
        try:
            env = _model_environment(overrides)
        except ValueError as exc:
            return _not_exercised(
                "model_address_not_loopback",
                f"{exc} is not an http address of this computer and this case reaches only this one; "
                "set it to the http://127.0.0.1 address of the model server here, or unset it")
        return await asyncio.to_thread(_run_child, MODEL_CASE, MODEL_SECONDS, env, overrides.get("model") or "")

    return probe


async def _chrome_probe() -> dict:
    env = {"JARVIS_ACTION_KERNEL": "1", "JARVIS_UNIFIED_ACTION_API": "1", "JARVIS_PLAYWRIGHT_HOST": "1",
           "JARVIS_PLAYWRIGHT_BROWSER": "chromium"}
    return await asyncio.to_thread(_run_child, CHROME_CASE, CHROME_SECONDS, env)


def local_live_cases(overrides: Mapping[str, str] | None = None) -> list[RealityCase]:
    """The two cases. *overrides* may name the model (``model``) and either server address
    (``JARVIS_LM_STUDIO_URL``, ``JARVIS_OLLAMA_URL``); without them the environment decides."""
    metadata = {"mode": "owner-live", "promotable": False}
    return [
        RealityCase(
            "component:llm_router", MODEL_CASE,
            "a strictly local agent's turn is answered by the model server on this machine",
            _model_probe(dict(overrides or {})), live=True, metadata=dict(metadata)),
        RealityCase(
            "tool:browser_run", CHROME_CASE,
            "an approved browser plan runs once in the installed Chrome on a loopback page",
            _chrome_probe, live=True, metadata=dict(metadata)),
    ]


# ── the child's side ──────────────────────────────────────────────────────────────────

_IN_CHILD = False


def fixture_page_allowed() -> bool:
    """True only in the child process of these cases: the browser rail may open their own
    loopback page there. A hub never is that process."""
    return _IN_CHILD


async def _model_case(home: Path, wanted: str = "") -> dict:
    import shutil

    from agents.core.agent import Agent
    from agents.core.llm.base import is_degraded_reply
    from agents.core.llm.hybrid_router import HybridRouter
    from agents.core.security.guardrails import GuardrailsEngine
    from agents.core.turn_usage import turn_usage_scope

    # The shipped persona and contract, so that the owner's own overlays are not read.
    souls = home / "souls"
    (souls / "ultron").mkdir(parents=True)
    shutil.copyfile(app_root() / "agents" / "ultron" / "SOUL.md", souls / "ultron" / "SOUL.local.md")
    shutil.copyfile(app_root() / "agents" / "_identity" / "IDENTITY.md", souls / "IDENTITY.local.md")

    if wanted:
        from agents.core import settings_db

        settings_db.init_db()             # this case's own, in the temporary folder
        settings_db.put_category("llm", {"default_model": wanted})
    router = HybridRouter()
    try:
        await router.detect()
        provider = router.local_backend_name
        server = {"lm-studio": router.lm_studio_url, "ollama": router.ollama_url}.get(provider)
        if server is None:
            return _not_exercised(
                "model_server_missing",
                f"no model server gave its model list at {router.lm_studio_url} or {router.ollama_url}; "
                "start LM Studio's server or Ollama, or give its address")
        served = sorted(router._served_models)
        if not served:
            return _not_exercised("model_missing", f"{provider} at {server} offers no model; add one there")
        if wanted and wanted not in served:
            return _not_exercised("model_missing", f"{provider} at {server} does not offer {wanted}; it has "
                                  + ", ".join(served[:5]))
        agent = Agent("ultron", {"name": "Ultron"}, router)
        agent.guardrails = GuardrailsEngine(backend=None)
        with turn_usage_scope() as usage:
            reply = await agent.process("Reply with one short sentence: are you ready?",
                                        {"session_id": "reality-local-model"})
        receipt = usage.snapshot()
    finally:
        await router.aclose()
    calls = receipt["breakdown"]
    facts = {"provider": provider, "server": server, "model": receipt["model"],
             "api_calls": receipt["api_calls"], "input_tokens": receipt["input_tokens"],
             "output_tokens": receipt["output_tokens"], "cost_basis": receipt["cost_basis"]}
    if is_degraded_reply(reply) or not str(reply or "").strip():
        return _failed(f"{provider} at {server} gave no usable answer with {receipt['model']}; name another "
                       "model with --model if that one is not for chat", **facts)
    # "local_zero" is counted from the address of each request; a server that reports no
    # token counts gives "unknown", and then the local-only gate alone vouches for it.
    if (not calls or any(call["provider"] != provider for call in calls)
            or receipt["cost_basis"] not in {"local_zero", "unknown"}):
        return _failed("the turn's receipt does not say it stayed on this machine", **facts)
    return _passed(f"{receipt['model']} on {provider} at {server} answered, local", **facts)


_PAGE = ('<!doctype html><title>Reality page</title><h1 id="heading">{word}</h1>'
         '<button id="go" onclick="fetch(\'/clicked\').then(() => document.body.insertAdjacentHTML('
         '\'beforeend\', \'<span id=done>done</span>\'))">Go</button>')


async def _serve_page(word: str, clicks: list[str]):
    async def respond(reader, writer):
        try:
            head = (await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), 10)).decode("latin1")
            path = (head.split(" ", 2) + ["", ""])[1]
            if path == "/clicked":
                clicks.append(path)
            body = _PAGE.format(word=word).encode() if path == "/" else b"ok"
            writer.write(b"HTTP/1.1 200 OK\r\nContent-Type: text/html\r\nConnection: close\r\n"
                         b"Content-Length: %d\r\n\r\n" % len(body) + body)
            await writer.drain()
        except (TimeoutError, asyncio.IncompleteReadError, ConnectionError):
            return                        # the browser opened a connection and did not use it
        finally:
            writer.close()

    return await asyncio.start_server(respond, "127.0.0.1", 0)


async def _chrome_case(home: Path) -> dict:
    import hashlib
    import hmac
    import importlib.util
    import secrets
    from types import SimpleNamespace

    from agents.core.browser_runtime import _chrome_binary

    if any(importlib.util.find_spec(name) is None for name in ("playwright", "psutil")):
        return _not_exercised("browser_library_missing", "Playwright for Python is not installed here; run "
                              "python -m pip install -r requirements-browser.txt")
    if not _chrome_binary():
        return _not_exercised("browser_missing", "Google Chrome or Chromium is not installed here")

    from agents.core.autonomy.executor import TaskExecutor
    from agents.core.autonomy.mediation import DetachedHMACSigner, MonotonicHeadAnchor
    from agents.core.autonomy.policy import AutonomyPolicy
    from agents.core.autonomy.queue import TaskQueue
    from agents.core.autonomy.worker import AutonomyWorker
    from agents.core.autonomy_coordinator import AutonomyCoordinator
    from agents.core.kernel.binding import make_action_kernel
    from agents.core.security.capability import KillSwitch

    key, head = secrets.token_bytes(32), {"value": None}

    def advance(before, after) -> bool:
        if head["value"] != before:
            return False
        head["value"] = after
        return True

    signer = DetachedHMACSigner(lambda body: hmac.new(key, body, hashlib.sha256).hexdigest())
    word, clicks = f"ready-{secrets.token_hex(4)}", []
    server = await _serve_page(word, clicks)
    port = server.sockets[0].getsockname()[1]
    origin = f"http://fixture.browser.test:{port}"      # the browser is told it is 127.0.0.1
    queue = TaskQueue(str(home / "queue.db"), mediation_mode="enforce", mediation_signer=signer,
                      mediation_head_anchor=MonotonicHeadAnchor(lambda: head["value"], advance),
                      mediation_scope="global").initialize()
    try:
        worker = AutonomyWorker(queue, policy=AutonomyPolicy())
        orch = SimpleNamespace(agents={}, autonomy=worker, autonomy_queue=queue, intent_log=None,
                               kill_switch=KillSwitch(home / "kill.json"), capabilities=None,
                               budget_ledger=None, loop_detector=None, permission_gate=None)
        worker.bind_mediation(make_action_kernel(orch), signer)
        coordinator = AutonomyCoordinator(orch)
        coordinator._wire_agent_tool_runtime(action_kernel=worker.kernel_gate, _browser_fixture_origin=origin)
        executor = TaskExecutor(execution_guard=worker.execution_allowed)
        executor.register("toolrpc.browser_run", coordinator._approved_desktop_tool_rpc_execute)
        worker.executor = executor.execute
        if not orch.tool_rpc.allows("browser_run"):
            return _failed("the browser tool did not register on this machine")
        runtime = orch.tool_rpc._tools["browser_run"]["handler"].__self__

        proposal = await orch.tool_rpc.handle({"tool": "browser_run", "args": {"steps": [
            {"action": "navigate", "url": origin + "/"},
            {"action": "extract", "selector": "#heading"},
            {"action": "click", "selector": "#go"},
            {"action": "wait", "selector": "#done", "timeout_ms": 10_000},
        ]}})
        if proposal.get("reason") != "approval_required":
            return _failed(f"the plan was not held for approval: {proposal.get('reason')}")
        await worker.tick()                                # nothing may run before the decision
        early = bool(clicks) or runtime.last_browser_identity is not None
        # The person who started this command is the owner; the queue is this case's own.
        await worker.apply_decision(proposal["task_id"], "accept", decided_by="owner")
        await worker.tick()
        done = queue.get(proposal["task_id"]).result or {}
    finally:
        queue.close()
        server.close()
    result = done.get("result") or {}
    trace = result.get("trace") or []
    profile = runtime.last_profile
    facts = {"browser": Path(_chrome_binary()).name, "server": f"http://127.0.0.1:{port}", "clicks": len(clicks),
             "steps": len(trace), "started_before_approval": early,
             "profile_removed": profile is not None and not Path(profile).exists()}
    read = str((trace[1].get("result") or {}).get("text", "")) if len(trace) > 1 else ""
    if done.get("status") != "ok" or result.get("ok") is not True:
        why = result.get("reason") or done.get("reason") or "no reason given"
        return _failed(f"the approved plan did not finish: {why}", **facts)
    if early or read != word or len(clicks) != 1 or len(trace) != 4 or not facts["profile_removed"]:
        return _failed("the plan ran, but not as approved", **facts)
    return _passed(f"{facts['browser']} opened the page, read it and clicked once after approval, local", **facts)


def _child_main(home: Path) -> int:
    global _IN_CHILD
    _IN_CHILD = True
    question = json.loads((home / "case.json").read_text(encoding="utf-8"))
    guard = Isolation(question["protected"], [home, app_root(), sys.prefix, sys.base_prefix])
    guard.install()
    seconds = float(question["seconds"])

    async def run() -> dict:
        async with asyncio.timeout(seconds):
            if question["case"] == MODEL_CASE:
                return await _model_case(home, question["model"])
            return await _chrome_case(home)

    try:
        result = asyncio.run(run())
    except TimeoutError:
        result = _failed(f"no result within {int(seconds)} seconds")
    except Exception as exc:  # noqa: BLE001 - a broken rail is this case's answer
        result = _failed(f"{type(exc).__name__}: {exc}"[:300])
    result["metadata"]["hub_data_opened"] = guard.opened > 0
    if guard.opened:
        result.update(passed=False, detail="the case tried to open the hub's data and was refused")
    (home / "answer.json").write_text(json.dumps(result), encoding="utf-8")
    return 0


if __name__ == "__main__":  # pragma: no cover - the child process's entry
    # The module other code imports must be the one that knows it is the child.
    from agents.core.observability import local_live_reality

    sys.exit(local_live_reality._child_main(Path(sys.argv[1])))
