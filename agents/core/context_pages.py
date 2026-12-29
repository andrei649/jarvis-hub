"""H412 — read the web pages the owner's message names with ``@url:https://…``.

``context_refs`` finds the references; this module reads them once the turn is sure to reach a
model, so a command the hub answers itself, a refused message and one that waits its turn read
nothing, and a Stop ends the wait. Each page goes through the reader ``web_extract`` uses: its
own egress identity, the address check on every redirect, the owner's blocked sites, the kernel
and the byte cap. In front of it stand the emergency stop and the saved secrets, as they do
there. The address is the owner's own, so it is read also in a turn that has other content in it
already; what comes back is never the owner's words (``context_refs``).

Only the owner's turn reads a page. A page that cannot be read is a line in the attached
section, and the message goes on without it.
"""
from __future__ import annotations

import asyncio
import logging
import time
from typing import Any
from urllib.parse import unquote, urlsplit

from . import context_refs, turn_status

logger = logging.getLogger("jarvis.context_pages")

_NOT_READABLE = "the address is private, does not exist or did not answer with text"
_NOT_OWNER = "only the owner can attach a page, and this message came without the owner's sign-in"
_WHY = {
    "website_policy_unavailable": "the list of blocked sites could not be read",
    "site_blocked": "the site is on this hub's list of blocked sites",
    "fetch_failed": "the site could not be reached now",
    "parser_busy": "the PDF reader did not get to it in time",
    "too_large": "the document is too large",
}


def _why(read: Any) -> str:
    reason = str(getattr(read, "refusal", "") or "")
    if reason == "http_error" and getattr(read, "status", 0):
        return f"the site answered {read.status}"
    if reason == "parser_missing":
        return f"reading it needs {getattr(read, 'missing', '') or 'a parser'}, which is not installed here"
    return _WHY.get(reason, _NOT_READABLE)


async def _read(orch: Any, page: context_refs.PageRef) -> tuple[Any, str]:
    """``(what the reader answered, "")``, or ``(None, why nothing was read)``."""
    from . import estop
    from .web_tools import EXTRACT_CALL_BUDGET_SECONDS, EXTRACT_CALL_HARD_SECONDS, _carries_secret

    if await asyncio.to_thread(estop.is_engaged):
        return None, "the emergency stop is on"
    broker = getattr(orch, "secret_broker", None)
    if _carries_secret(broker, page.url) or _carries_secret(broker, unquote(page.url)):
        return None, "the address holds a saved secret"
    reader = getattr((getattr(orch, "plugins", None) or {}).get("websearch"), "read_page", None)
    if not callable(reader):
        return None, "this hub has no web reader"
    host = urlsplit(page.url).hostname or ""
    turn_status.say(turn_status.PAGE, "started", f"Reading {host}")
    try:
        read = await asyncio.wait_for(
            reader(page.url, full_chars=context_refs.MAX_REF_BYTES,
                   deadline=time.monotonic() + EXTRACT_CALL_BUDGET_SECONDS), EXTRACT_CALL_HARD_SECONDS)
    except TimeoutError:
        return None, "the site took too long to answer"
    except Exception as exc:  # noqa: BLE001 - the message goes on without the page
        logger.warning("a page named in a message was not read (%s)", type(exc).__name__)
        return None, _WHY["fetch_failed"]
    text = getattr(read, "text", None)
    if not isinstance(text, str):
        return None, _why(read)
    return (read, "") if text.strip() else (None, "the page holds no readable text")


async def read_pages(orch: Any) -> bool:
    """Read the pages this turn's message names, side by side. Whether any was attached."""
    from .orchestrator import current_principal

    expansion = context_refs.bound()
    if expansion is None or not expansion.pages:
        return False
    pages = list(expansion.pages)
    if current_principal().admin is not True:
        found = [(None, _NOT_OWNER)] * len(pages)
    else:
        found = await asyncio.gather(*(_read(orch, page) for page in pages))
    before = len(expansion.attached)
    expansion.pages = []
    for page, (read, why) in zip(pages, found, strict=True):
        if read is None:
            hidden = why == "the address holds a saved secret"
            label = f"{context_refs.URL_PREFIX}{urlsplit(page.url).hostname}/…" if hidden else page.label
            expansion.warnings.append(f"{label} — not attached: {why}")
        else:
            await asyncio.to_thread(context_refs.attach_page, expansion, page, read.text,
                                    cut=bool(getattr(read, "text_cut", False) or getattr(read, "body_cut", False)))
    expansion.compose()
    count = len(expansion.attached) - before
    if turn_status.unfinished(turn_status.PAGE):
        names = ", ".join(dict.fromkeys(urlsplit(record["name"]).hostname for record in expansion.attached[before:]))
        turn_status.say(turn_status.PAGE, turn_status.DONE, f"Read {names}" if count else "No page was attached")
    return count > 0


__all__ = ["read_pages"]
