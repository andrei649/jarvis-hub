"""web_helpers.py — pure, stateless web helpers (CLN-3 shared kernel, layer 0).

Extracted from the agents/web.py god-object so the per-domain routers in
`core/routers/` can import them directly instead of reaching back into `web`
(`from agents import web; web._nocache_json(...)`). These functions hold no app
or orchestrator state, so this module imports nothing from `web` and can be
imported by any router with no cycle.

`web.py` re-exports these under their original private names
(`_nocache_json`/`_mask_secret`) for backward compatibility, so every existing
call site — and any test that references them — keeps working unchanged.
"""

from __future__ import annotations

import asyncio
import html
import json
import logging
import re
from collections.abc import Callable, Coroutine
from typing import Any

from fastapi import Request, Response
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute

logger = logging.getLogger("jarvis.web")


async def read_bounded_body(request: Request, limit: int) -> bytes | None:
    """Read at most limit bytes, including for requests sent without Content-Length."""
    declared = request.headers.get("content-length", "")
    if declared.isascii() and declared.isdigit():
        try:
            if int(declared) > limit:
                return None
        except ValueError:
            return None
    body = bytearray()
    async for chunk in request.stream():
        if len(body) + len(chunk) > limit:
            return None
        body.extend(chunk)
    return bytes(body)


class SendableJSONResponse(JSONResponse):
    """JSON with text another program wrote. Half a surrogate pair is legal in JSON and has no
    UTF-8 form: it is sent as "?", so one such name does not take the whole answer away."""

    def render(self, content: Any) -> bytes:
        return json.dumps(content, ensure_ascii=False, allow_nan=False,
                          separators=(",", ":")).encode("utf-8", "replace")


def nocache_json(content: dict, status_code: int = 200) -> JSONResponse:
    """A JSONResponse with no-store cache headers (the ubiquitous API responder)."""
    return SendableJSONResponse(
        content=content,
        status_code=status_code,
        headers={"Cache-Control": "no-cache, no-store, must-revalidate"},
    )


def shown_json(payload: Any, status_code: int = 200) -> JSONResponse:
    """:func:`nocache_json` for an answer that carries what people typed or a program printed:
    its credentials are masked (H495). Not for the editor of a text that is saved back, unless
    the route that saves it puts the masks back (``store_seal.restore_edit``)."""
    from agents.core.security.log_redaction import scrub_record

    try:
        text = json.dumps(payload)
    except (TypeError, ValueError, RecursionError):
        text = ""                        # the scrub says what becomes of what JSON cannot hold
    if len(text) <= _MASKED_AT_ONCE:
        return nocache_json(scrub_record(payload), status_code=status_code)
    return _MaskedWhenSent(text, status_code)


#: Up to this many characters an answer is masked where it is made; a longer one in a thread.
_MASKED_AT_ONCE = 4096


class _MaskedWhenSent(SendableJSONResponse):
    """A long :func:`shown_json`: masking it takes up to a second, so it is done in a thread, when it
    is sent, and the hub answers others meanwhile. *text* is the payload as it was when the route
    made it. Whoever reads ``body`` before that gets the masked one too, never the plain one."""

    def __init__(self, text: str, status_code: int) -> None:
        self._plain: str | None = None
        super().__init__(content=None, status_code=status_code,
                         headers={"Cache-Control": "no-cache, no-store, must-revalidate"})
        del self.headers["content-length"]           # of the empty answer; the masked one brings its own
        self._plain = text

    @property
    def body(self) -> bytes:
        plain = self._plain
        if plain is not None:
            from agents.core.security.log_redaction import scrub_record

            self.body = self.render(scrub_record(json.loads(plain)))
        return self._shown

    @body.setter
    def body(self, value: bytes) -> None:
        self._shown, self._plain = value, None
        if hasattr(self, "raw_headers"):
            self.headers["content-length"] = str(len(value))

    async def __call__(self, scope, receive, send) -> None:
        await asyncio.to_thread(lambda: self.body)
        await super().__call__(scope, receive, send)


class MaskedRoute(APIRoute):
    """A route whose JSON answers have their credentials masked (H495), for a router that
    returns plain dicts: ``APIRouter(route_class=MaskedRoute)``. See :func:`shown_json`."""

    def get_route_handler(self) -> Callable[[Request], Coroutine[Any, Any, Response]]:
        answer = super().get_route_handler()

        async def masked(request: Request) -> Response:
            from agents.core.security.store_scrub import scrub_stored_text

            response = await answer(request)
            if isinstance(response, JSONResponse):
                def mask() -> tuple[str, str]:          # a long answer is first masked when its body is read
                    text = bytes(response.body).decode("utf-8")
                    return text, scrub_stored_text(text)

                text, shown = await asyncio.to_thread(mask)
                if shown != text:
                    response.body = shown.encode("utf-8")
                    response.headers["content-length"] = str(len(response.body))
            return response

        return masked


def error_json(exc, status_code: int, public_message: str, *, extra: dict | None = None, log=None) -> JSONResponse:
    """CWE-209-safe error response.

    Logs the *full* exception detail server-side and returns ONLY a controlled,
    static `public_message` to the client — never the raw exception text, which
    can carry stack traces, filesystem paths, or other internal detail. `extra`
    preserves any additional response keys the endpoint's contract requires
    (e.g. ``{"ok": False}`` or ``{"results": []}``); it must not contain
    exception-derived values.
    """
    (log or logger).warning("request error [%s] (%s): %s", public_message, status_code, exc)
    body = dict(extra or {})
    body["error"] = public_message
    return nocache_json(body, status_code=status_code)


# Anything outside this conservative identifier charset is dropped before a
# user-supplied value is echoed back into a response body.
_REFLECT_UNSAFE = re.compile(r"[^A-Za-z0-9._:@/-]")


def safe_reflect(value, *, max_len: int = 100) -> str:
    """Sanitize a user-supplied identifier for safe echo into a response.

    Endpoints sometimes reflect a path/query value back ("trace '<id>' not
    found", or a correlation key in a success body). Echoing raw input is a
    reflected-XSS / response-splitting taint sink (CWE-79/-116). This truncates,
    strips anything outside a conservative identifier charset, then HTML-escapes
    — the escape both clears the taint and neutralizes any residual markup,
    while valid identifiers (the realistic inputs) pass through unchanged.
    """
    cleaned = _REFLECT_UNSAFE.sub("", str(value)[:max_len])
    return html.escape(cleaned, quote=True)


def logsafe(value: object) -> str:
    """Neutralize newlines so untrusted values can't forge log records (CWE-117).

    A value containing CR/LF logged verbatim could inject fake log lines;
    stripping the line breaks is the standard log-injection remediation. Use at
    every log site that interpolates request-controlled data.
    """
    return str(value).replace("\r", " ").replace("\n", " ")


def mask_secret(value: str) -> str:
    """What /api/admin/env shows for a credential variable: the settings views' mask when it
    is set, and nothing of the value (no characters, no length)."""
    return "••••••" if value else ""


# ── Bounded backend reads on the request path (NEW-4) ─────────────────────────
#
# A manual QA run against a live box found four HUD routes that hung INDEFINITELY
# when the memory/graph backends (Qdrant, Neo4j) were down: the handler awaited a
# backend call with no deadline, the backend never answered, and the request never
# returned. The HUD spinner span forever with no error — the worst failure mode,
# because it is indistinguishable from "still loading".
#
# Two rules follow, and the helpers below exist to make both cheap:
#   1. Every backend reach on a request path gets a deadline.
#   2. A timeout is REPORTED, never absorbed into a plausible-looking zero. A
#      handler that catches the timeout and returns `{"entities": 0}` has turned a
#      dead backend into a confident wrong answer — the fabrication this codebase
#      keeps having to root out. Use `degraded()` so the body says it does not know.

# Default deadline for a backend read on the request path. Long enough that a
# healthy local Qdrant/Neo4j/sqlite call never trips it, short enough that a HUD
# panel reports a problem instead of hanging.
BACKEND_TIMEOUT_S = 5.0


class BackendTimeout(Exception):
    """A backend on the request path did not answer within its budget.

    Carries `what` so the handler can name the backend in its degraded response
    without interpolating anything request-controlled.
    """

    def __init__(self, what: str, seconds: float):
        self.what = what
        self.seconds = seconds
        super().__init__(f"{what} did not answer within {seconds}s")


async def bounded(awaitable, *, what: str, seconds: float = BACKEND_TIMEOUT_S):
    """Await `awaitable` with a hard deadline, raising `BackendTimeout` past it.

    Prefer this over a bare `await` for anything that leaves the process: a memory
    store, a graph, a model server, a subprocess. `asyncio.wait_for` cancels the
    inner task on expiry, so a wedged backend cannot keep the handler's slot.

    Raises `BackendTimeout` (not `asyncio.TimeoutError`) so a caller's existing
    broad `except Exception` cannot silently reclassify a dead backend as an empty
    one — the distinction has to reach the response body.
    """
    import asyncio

    try:
        return await asyncio.wait_for(awaitable, timeout=seconds)
    except TimeoutError as exc:  # asyncio.TimeoutError is an alias of this on 3.11+
        logger.warning("backend read timed out after %.1fs: %s", seconds, logsafe(what))
        raise BackendTimeout(what, seconds) from exc


def degraded(body: dict, *, what: str, reason: str, status_code: int = 200) -> JSONResponse:
    """A response whose values could not be measured, and which says so.

    The keys the client expects are still present (so a panel does not crash on a
    missing field), but `available: false` and `degraded` tell it these are
    placeholders, not readings. Render them as unknown — never as zero.
    """
    return nocache_json(
        {
            **body,
            "available": False,
            "degraded": {"source": what, "reason": reason},
        },
        status_code=status_code,
    )
