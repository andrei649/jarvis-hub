"""Tell the page when a change failed because the hub's disk is full (H210).

Two ways a write that ran out of space reaches a client, and both must name the cause:

* the exception reaches the hub's last handler, which asks :func:`is_disk_full` about it;
* the route caught it and answered its own 5xx ("preferences unavailable"). Hundreds of
  handlers do that and the exception is gone, so :class:`StorageFailureMiddleware` asks the
  disk itself and puts the answer in a header beside the route's unchanged reply.

The question is asked only after a failed write. Nothing here names a path or repeats an
exception's text.
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import uuid

from agents.core.paths import data_root
from agents.core.turn_notices import is_disk_full

HEADER = "X-Nerva-Storage-Full"
STATUS = 507
CODE = "JARVIS-STORAGE-FULL"
MESSAGE = ("The hub ran out of storage space, so this change may not have been saved. "
           "Free some space on the machine that runs the hub, then check the change and try again.")
WRITES = frozenset({"POST", "PUT", "PATCH", "DELETE"})

#: Random, so that a compressing or deduplicating filesystem has to find room for all of it.
_CHECK_BYTES = 64 * 1024


def payload() -> dict[str, str]:
    return {"code": CODE, "category": "storage", "severity": "error", "message": MESSAGE}


def storage_is_full() -> bool:
    """Whether the data folder has no room for a small file. False when that cannot be told
    (a missing folder, no permission): only a full disk may be reported as one."""
    try:
        path = data_root() / f".storage-check-{uuid.uuid4().hex}.tmp"
    except (OSError, RuntimeError):
        return False
    try:
        with open(path, "xb") as handle:
            handle.write(os.urandom(_CHECK_BYTES))
            handle.flush()
            os.fsync(handle.fileno())
    except OSError as exc:
        return is_disk_full(exc)
    finally:
        with contextlib.suppress(OSError):
            path.unlink()
    return False


async def caused(method: str, exc: BaseException) -> bool:
    """Whether *exc*, which failed a request, is a full disk: by its own type, or, for a
    write whose store hid the first error behind another one, by asking the disk."""
    return is_disk_full(exc) or (method in WRITES and await asyncio.to_thread(storage_is_full))


class StorageFailureMiddleware:
    """Adds :data:`HEADER` to a failed write's 5xx answer while the disk is full.

    Plain ASGI: a streamed reply passes through untouched, and only the headers of a
    failed write wait for the check.
    """

    def __init__(self, app) -> None:
        self.app = app

    async def __call__(self, scope, receive, send) -> None:
        if scope["type"] != "http" or scope["method"] not in WRITES:
            await self.app(scope, receive, send)
            return

        async def answer(message) -> None:
            if (message["type"] == "http.response.start" and message["status"] >= 500
                    and await asyncio.to_thread(storage_is_full)):
                message = {**message, "headers": [*message.get("headers", ()), (HEADER.lower().encode(), b"1")]}
            await send(message)

        await self.app(scope, receive, answer)


__all__ = ["CODE", "HEADER", "MESSAGE", "STATUS", "StorageFailureMiddleware", "caused", "payload",
           "storage_is_full"]
