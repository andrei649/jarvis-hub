"""Safe Ollama lifecycle control for Jarvis.

The controller owns only fixed local operations:

* ``ollama serve`` via argv and ``create_subprocess_exec`` (never a shell);
* load/pin through ``POST /api/generate`` with an empty prompt;
* unload through the same endpoint with ``keep_alive=0``.

It repeats the system-control permission and host-contract checks as defence in
depth.  The conversational entry point additionally performs identity, Action
Kernel and durable audit preflight immediately before calling this controller.
All I/O is injectable for hermetic tests.
"""

from __future__ import annotations

import asyncio
import logging
import re
from typing import Any
from urllib.parse import urlparse

from ..automation_contracts import contract_denial
from ..autonomy.remediation import (
    HOST_CONTROL_CONTRACT,
    HOST_CONTROL_CONTRACT_KIND,
    ExecFn,
    ProbeFn,
    _default_exec,
    _default_probe,
)
from .gpu_handoff import busy_reason

logger = logging.getLogger("jarvis.llm.ollama_control")

_MODEL_RE = re.compile(r"^[A-Za-z0-9._/:@\-]{1,200}$")


class OllamaController:
    def __init__(
        self,
        *,
        ollama_bin: str = "ollama",
        server_url: str | None = None,
        router=None,
        capacity=None,
        permission_gate=None,
        enabled: bool = True,
        exec_fn: ExecFn | None = None,
        probe_fn: ProbeFn | None = None,
        client: Any = None,
        timeout: float = 60.0,
        verify_attempts: int = 8,
        verify_delay: float = 0.75,
    ) -> None:
        self.ollama_bin = ollama_bin
        self._server_url = server_url
        self.router = router
        # H382: what measures the memory around a load and an unload (local_capacity.LocalCapacity).
        self.capacity = capacity
        self.permission_gate = permission_gate
        self.enabled = bool(enabled)
        self._exec_fn = exec_fn or _default_exec
        self._probe_fn = probe_fn or _default_probe
        self.timeout = timeout
        self.verify_attempts = verify_attempts
        self.verify_delay = verify_delay
        self._owns_client = client is None
        self._client = client
        self._client_url = self.server_url
        self._retired: list[Any] = []

    @property
    def server_url(self) -> str:
        """The server the hub uses now (its router's), unless this controller was given one."""
        return str(self._server_url or getattr(self.router, "ollama_url", None) or "http://localhost:11434").rstrip("/")

    def set_enabled(self, value: bool) -> None:
        self.enabled = bool(value)

    async def status(self) -> dict:
        online = self._probe()
        result = {
            "online": online,
            "enabled": self.enabled,
            "server_url": self.server_url,
            "active_models": [],
            "status": "ok",
        }
        if not online:
            return result
        try:
            result["active_models"] = await self._active_models()
        except RuntimeError as exc:
            result.update(
                status="unknown",
                active_models=None,
                reason=str(exc),
            )
        return result

    async def active_models(self) -> list[str]:
        """Return a fully validated residency snapshot without causing an effect."""
        return await self._active_models()

    async def start_server(self, agent: str = "jarvis") -> dict:
        if not self.enabled:
            return self._done("disabled", "start_server", reason="Ollama control is disabled")
        blocked = self._gate(agent, "start_server")
        if blocked:
            return blocked
        if self._probe():
            return self._done("ok", "start_server", already_running=True, online=True)
        from .model_setup import is_loopback_url

        if not is_loopback_url(self.server_url):
            return self._done("failed", "start_server", reason="Ollama is set to another computer; start it there")
        blocked = self._contract_blocked("ollama.start", "start_server", agent=agent)
        if blocked:
            return blocked
        try:
            result = await self._exec_fn(
                [self.ollama_bin, "serve"], self.timeout, True
            )
        except Exception as exc:
            return self._done("failed", "start_server", reason=str(exc))
        recovered = await self._verify()
        return self._done(
            "ok" if recovered else "failed",
            "start_server",
            online=recovered,
            exit_code=result.exit_code,
            output=((result.stdout or result.stderr) or "")[:500],
        )

    async def load_model(self, model: str, agent: str = "jarvis", *, make_room: bool = False,
                         refresh: bool = True, context: int = 0, keep_alive: int = -1,
                         again: bool = False) -> dict:
        """Load *model* when it fits the memory that is free now (H382). *make_room*: the owner
        asked that loaded models are unloaded for it, as few as it takes. Without *refresh* the
        router is left alone: looking for its servers again closes the client of every answer
        that is under way. *context* and *keep_alive* load it again as it was (H515): with that
        many tokens, for that many seconds. *again*: it was loaded a moment ago, see
        ``LocalCapacity.plan``."""
        if not self.enabled:
            return self._done("disabled", "load_model", model=model,
                              reason="Ollama control is disabled")
        blocked = self._gate(agent, "load_model")
        if blocked:
            return blocked
        if not _MODEL_RE.fullmatch(model or ""):
            return self._done("rejected", "load_model", model=model,
                              reason=f"invalid model id: {model!r}")
        if waiting := busy_reason():
            return self._done("failed", "load_model", model=model, reason=waiting)
        blocked = self._contract_blocked(
            "ollama.load", "load_model", agent=agent, model=model
        )
        if blocked:
            return blocked
        if not self._probe():
            return self._done(
                "failed",
                "load_model",
                model=model,
                reason="Ollama server is not running; authorize and start it first",
            )
        if self.capacity is None:
            return await self._load(model, refresh, context, keep_alive)
        async with self.capacity.lock:
            async def unload(victim: str) -> bool:
                return (await self._unload(victim, agent)).get("status") == "ok"

            load = await self.capacity.before_load("ollama", model, unload=unload if make_room else None,
                                                   in_use=getattr(self.router, "active_model", None) or "", again=again)
            if load.refused:
                return self._done("no_room", "load_model", model=model, **load.refusal())
            result = await self._load(model, refresh, context, keep_alive)  # one that is loaded already is kept loaded from now on
            if result["status"] != "ok":
                return {**result, "unloaded": list(load.unloaded)} if load.unloaded else result
            found = await self.capacity.after_load("ollama", load)
        if found["resident"] is False:
            return self._done("failed", "load_model", model=model, capacity=found["capacity"], unloaded=list(load.unloaded),
                              reason="Ollama said it loaded the model, but does not list it as loaded")
        return {**result, **found}

    async def _load(self, model: str, refresh: bool = True, context: int = 0, keep_alive: int = -1) -> dict:
        from .local_fitness import _saved_num_ctx

        # With the window the chats ask for: another one would load the model again at the first message.
        window = context or await asyncio.to_thread(_saved_num_ctx)
        try:
            response = await self._http_client().post("/api/generate", json={
                "model": model,
                "prompt": "",
                "keep_alive": keep_alive,
                "stream": False,
                **({"options": {"num_ctx": window}} if window else {}),
            })
            response.raise_for_status()
        except Exception as exc:
            return self._done("failed", "load_model", model=model, reason=str(exc))
        if refresh:
            await self._refresh_router()
        return self._done("ok", "load_model", model=model)

    async def unload_model(
        self, model: str | None = None, agent: str = "jarvis", *, refresh: bool = True
    ) -> dict:
        if self.capacity is None:
            return await self._unload(model, agent, refresh)
        async with self.capacity.lock:
            before = await self.capacity.before_unload("ollama")
            result = await self._unload(model, agent, refresh)
            if result["status"] != "ok":
                return result
            found = await self.capacity.after_unload("ollama", before, (model,) if model else ())
        if found["resident"]:
            return self._done("failed", "unload_model", model=model, capacity=found["capacity"],
                              reason="Ollama said it unloaded the model, but still lists it as loaded")
        return {**result, **found}

    async def _unload(self, model: str | None, agent: str, refresh: bool = True) -> dict:
        if not self.enabled:
            return self._done("disabled", "unload_model", model=model,
                              reason="Ollama control is disabled")
        blocked = self._gate(agent, "unload_model")
        if blocked:
            return blocked
        if model and not _MODEL_RE.fullmatch(model):
            return self._done("rejected", "unload_model", model=model,
                              reason=f"invalid model id: {model!r}")
        if waiting := busy_reason():
            return self._done("failed", "unload_model", model=model, reason=waiting)
        blocked = self._contract_blocked(
            "ollama.unload", "unload_model", agent=agent, model=model or ""
        )
        if blocked:
            return blocked
        if not self._probe():
            return self._done("failed", "unload_model", model=model,
                              reason="Ollama server is not running")
        if model:
            targets = [model]
        else:
            try:
                targets = await self._active_models()
            except RuntimeError as exc:
                return self._done(
                    "failed", "unload_model", model=None, reason=str(exc)
                )
        for target in targets:
            if not _MODEL_RE.fullmatch(target or ""):
                return self._done("rejected", "unload_model", model=target,
                                  reason=f"invalid active model id: {target!r}")
            try:
                response = await self._http_client().post("/api/generate", json={
                    "model": target,
                    "prompt": "",
                    "keep_alive": 0,
                    "stream": False,
                })
                response.raise_for_status()
            except Exception as exc:
                return self._done("failed", "unload_model", model=target, reason=str(exc))
        if refresh:
            await self._refresh_router()
        return self._done("ok", "unload_model", model=model, unloaded=targets)

    async def aclose(self) -> None:
        if not self._owns_client:
            return
        for client in (*self._retired, self._client):
            closer = getattr(client, "aclose", None)
            if callable(closer):
                await closer()

    def _gate(self, agent: str, action: str) -> dict | None:
        if self.permission_gate is not None and not self.permission_gate.check_call(
            "system-control", agent
        ):
            return self._done(
                "blocked", action,
                reason=f"agent '{agent}' not permitted for system-control",
            )
        return None

    def _contract_blocked(
        self, contract_action: str, action: str, *, agent: str, model: str = ""
    ) -> dict | None:
        try:
            decision = HOST_CONTROL_CONTRACT.evaluate({
                "kind": HOST_CONTROL_CONTRACT_KIND,
                "action": contract_action,
                "agent": agent,
                "provider": "ollama",
                "model": model,
                "target": model or self.server_url,
                "server_url": self.server_url,
            })
        except Exception:
            logger.warning("Ollama host-control contract failed", exc_info=True)
            return self._done("blocked", action, reason="contract_error")
        reason = contract_denial(decision)
        if reason:
            return self._done("blocked", action, reason=reason)
        return None

    def _probe(self) -> bool:
        parsed = urlparse(self.server_url)
        try:
            return bool(self._probe_fn(parsed.hostname or "localhost", parsed.port or 11434))
        except Exception:
            logger.warning("Ollama probe failed", exc_info=True)
            return False

    async def _verify(self) -> bool:
        for _ in range(max(1, self.verify_attempts)):
            if self._probe():
                return True
            await asyncio.sleep(self.verify_delay)
        return False

    async def _active_models(self) -> list[str]:
        try:
            response = await self._http_client().get("/api/ps")
            response.raise_for_status()
            payload = response.json() or {}
            if not isinstance(payload, dict):
                raise ValueError("response is not an object")
            rows = payload.get("models", [])
            if not isinstance(rows, list):
                raise ValueError("models is not a list")
            names = []
            for row in rows:
                if not isinstance(row, dict):
                    raise ValueError("model entry is not an object")
                name = str(row.get("name") or row.get("model") or "").strip()
                if name:
                    if not _MODEL_RE.fullmatch(name):
                        raise ValueError("active model id is invalid")
                    names.append(name)
            return names
        except Exception as exc:
            logger.warning("Ollama active-model listing failed", exc_info=True)
            raise RuntimeError("active model inventory is unavailable") from exc

    def _http_client(self):
        """Create the pooled localhost client only when an HTTP operation needs it."""
        if self._owns_client and (self._client is None or self._client_url != self.server_url):
            import httpx

            from agents.core.outbound import client_options

            from .local_keys import authorize

            if self._client is not None:                # the owner gave Ollama another address
                self._retired = [*self._retired, self._client]
            self._client_url = self.server_url
            self._client = httpx.AsyncClient(base_url=self._server_url or self.server_url, timeout=self.timeout,
                                             event_hooks={"request": [authorize]},
                                             **client_options(base_url=self._server_url or self.server_url))
        return self._client

    async def _refresh_router(self) -> None:
        refresh = getattr(self.router, "detect", None)
        if callable(refresh):
            try:
                await refresh()
            except Exception:
                logger.warning("Ollama router refresh failed", exc_info=True)

    @staticmethod
    def _done(status: str, action: str, **extra) -> dict:
        return {"status": status, "action": action, "provider": "ollama", **extra}
