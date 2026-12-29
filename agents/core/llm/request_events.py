"""The lifecycle events of one model request: it leaves, it is answered, it fails (H567).

:func:`watch_requests` wraps ``send`` of a model client (every one is made by
``egress.llm_async_client``), and ``wire_witness.show_wire_request`` says when the request
really leaves, after every check of the hub. So a request that the hub's own rules keep here
is told to nobody, and one that left has exactly one end:

* ``model.completed``: the server answered, and a streamed answer was read to its end;
* ``model.failed``: ``timeout``, ``connection``, ``http_error`` (with its status), ``stopped``
  (the hub ended it: a Stop, a time limit) or ``error``.

Only a request for an answer counts. A listing, an embedding or an empty prompt that loads a
model is not one. The events hold names, ids and times, never a prompt, an answer, an address
or an error's text. Nothing here waits or raises.
"""

from __future__ import annotations

import asyncio
import json
import logging
import sys
import time
import uuid
from contextvars import ContextVar
from typing import Any

import httpx

logger = logging.getLogger("jarvis.llm.request_events")

_ATTEMPT: ContextVar[_Attempt | None] = ContextVar("model_request_attempt", default=None)


def _reason(exc: BaseException | None) -> str:
    if isinstance(exc, (asyncio.CancelledError, GeneratorExit)):
        return "stopped"
    if isinstance(exc, (TimeoutError, httpx.TimeoutException)):
        return "timeout"
    if isinstance(exc, httpx.TransportError):
        return "connection"
    return "error"


def _loads_a_model(request: Any) -> bool:
    """Ollama loads or unloads a model for an ``/api/generate`` with nothing to answer."""
    if not str(request.url.path).endswith("/api/generate") or len(request.content) > 100_000:
        return False
    body = json.loads(request.content)
    return isinstance(body, dict) and not body.get("prompt") and not body.get("images")


class _Attempt:
    """One call of ``send``: a redirect inside it is still the same request."""

    def __init__(self, backend: str) -> None:
        self.backend = backend
        self.started = 0.0
        self.names: dict[str, Any] | None = None     # None until the request leaves
        self.ended = False

    def left(self, request: Any) -> None:
        from agents.core.memory.manager import TURN_MARK
        from agents.core.turn_usage import _generation_request, _wire_model, who_asks

        from .request_context import current_session

        if self.names is not None or not _generation_request(request) or _loads_a_model(request):
            return
        self.started = time.monotonic()
        self.names = {"request_id": uuid.uuid4().hex, "turn_id": TURN_MARK.get(), "session_id": current_session(),
                      "agent_id": who_asks()[0] or None, "provider": self.backend, "model": _wire_model(request)}
        self._tell("model.requested")

    def end(self, *, reason: str | None = None, http_status: int | None = None) -> None:
        if self.names is None or self.ended:
            return
        self.ended = True
        took = {"http_status": http_status, "duration_ms": int((time.monotonic() - self.started) * 1000)}
        if reason is None:
            self._tell("model.completed", **took)
        else:
            self._tell("model.failed", reason=reason, **took)

    def _tell(self, event: str, **fields: Any) -> None:
        from agents.core.extensions.events import tell

        tell(event, **self.names, **fields)


def request_left(request: Any) -> None:
    """The request passed every check and is handed to the network now."""
    attempt = _ATTEMPT.get()
    if attempt is None:
        return
    try:
        attempt.left(request)
    except Exception as exc:  # noqa: BLE001 - watching a request never stops it
        logger.warning("a model request could not be told of (type=%s)", type(exc).__name__)


def watch_requests(client: httpx.AsyncClient, backend: str) -> None:
    """Tell the lifecycle events of every request that *client* sends for an answer."""
    send = client.send

    async def watched(request, *, stream: bool = False, **options):
        attempt, around = _Attempt(backend), sys.exc_info()[1]
        token = _ATTEMPT.set(attempt)
        try:
            response = await send(request, stream=stream, **options)
        except BaseException as exc:
            attempt.end(reason=_reason(exc))
            raise
        finally:
            _ATTEMPT.reset(token)
        status = response.status_code
        if status >= 300:
            attempt.end(reason="http_error", http_status=status)
        elif not stream:
            attempt.end(http_status=status)
        elif attempt.names is not None:
            close = response.aclose

            async def aclose() -> None:
                # A reader that leaves with an error of its own did not get the answer. One that
                # was in flight before the request (a retry inside ``except``) says nothing of it.
                found = sys.exc_info()[1]
                failed = found is not None and found is not around
                attempt.end(reason=_reason(found) if failed else None, http_status=status)
                await close()

            response.aclose = aclose
        return response

    client.send = watched


__all__ = ["request_left", "watch_requests"]
