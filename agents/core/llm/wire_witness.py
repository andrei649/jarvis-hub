"""wire_witness.py — one observer may look at the model request that is about to leave (H208).

"The selected model uses the key I just saved" is a claim about a request, not about a
setting: a router built before the key changed goes on sending the old one while every view
of the settings shows the new. So the check on the Integrations page (``selection_proof``)
reads the request itself, at the last point where it is whole: after the hub's policy hooks
and with its authentication header on.

The four places a model request leaves from call :func:`show_wire_request`: the shared
request hook (``egress._recorder``), the named-endpoint transport, the signed-package
transport and the ChatGPT-plan transport. Outside a :func:`watching` block nobody looks.
It is also where ``request_events`` learns that a request leaves (H567).
The observer runs in the task that sends, is given the request and nothing else, and must
not keep it: the header is still on it. A failing observer never touches the request.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any

from .request_events import request_left

logger = logging.getLogger("jarvis.wire_witness")

_OBSERVER: ContextVar[Callable[[Any], None] | None] = ContextVar("model_wire_observer", default=None)


@contextmanager
def watching(observe: Callable[[Any], None]) -> Iterator[None]:
    """*observe* sees each model request this block sends."""
    token = _OBSERVER.set(observe)
    try:
        yield
    finally:
        _OBSERVER.reset(token)


def show_wire_request(request: Any) -> None:
    request_left(request)
    observe = _OBSERVER.get()
    if observe is None:
        return
    try:
        observe(request)
    except Exception as exc:  # noqa: BLE001 — looking at a request never stops it
        logger.warning("a model request could not be looked at (type=%s)", type(exc).__name__)


__all__ = ["show_wire_request", "watching"]
