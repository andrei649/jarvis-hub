"""
canvas.py — H12.18 Agent Canvas / A2UI (governed visual surface).

An agent can post **typed, sanitized** elements to a shared canvas that the HUD
renders over the network-brain view. "Governed" is the whole point: an agent
never emits raw HTML/script — only a small set of known-safe element types whose
fields are whitelisted and length/count-bounded (the same "validate down to a
known-safe config" discipline as the AI workflow builder). Every element is
attributed to its author and can be inspected, pinned, or cleared by the owner.

File-backed (JSON under ``memory_logs/canvas.json``), pure-Python, offline-testable.
The SVG/React rendering of these elements in HUD v2 is a separate frontend step.
"""

from __future__ import annotations

import secrets
import time
from pathlib import Path
from typing import Optional
from urllib.parse import urlparse

from agents.core.paths import data_path

from .persistence import JsonStore
from .session_access import signature

DEFAULT_PATH = data_path("canvas.json")

_MAX_ELEMENTS = 200          # bound the canvas (evict oldest unpinned)
_SAFE_SCHEMES = ("http", "https")


def _s(v, limit: int) -> str:
    """Coerce to a length-bounded, stripped string.

    Also drops unpaired UTF-16 surrogates: they survive JSON parsing but make a
    UTF-8 write (JsonStore._save) raise *after* the element is already appended,
    which poisons the live store (every later save fails) until restart. The
    trigger is a truncated astral char or a crafted ``\\udXXX`` JSON escape.
    """
    s = str(v if v is not None else "").strip()[:limit]
    if any("\ud800" <= c <= "\udfff" for c in s):
        s = s.encode("utf-8", "ignore").decode("utf-8")
    return s


# Browsers strip these ASCII control chars from a URL *before* parsing, so
# "/<TAB>/host" normalizes to "//host" (protocol-relative → cross-origin). Drop
# them here too, so the classification below sees what the browser will resolve.
_URL_STRIP = {0x09: None, 0x0A: None, 0x0D: None}


def _safe_url(v) -> str:
    u = _s(v, 500).translate(_URL_STRIP)
    if not u:
        return ""
    if u.startswith("//") or u.startswith("/\\"):
        # protocol-relative: //host (and its /\host browser-normalized twin)
        # resolves against the page scheme → cross-origin, NOT same-origin
        return ""
    if u.startswith("/"):                               # same-origin asset (/static/, ...)
        return u
    try:
        return u if urlparse(u).scheme in _SAFE_SCHEMES else ""
    except ValueError:
        return ""


def _list_of_str(v, max_items: int, item_len: int) -> list[str]:
    if not isinstance(v, (list, tuple)):
        return []
    return [_s(x, item_len) for x in list(v)[:max_items] if _s(x, item_len)]


#: H309 — the HUD places a tip or a tour step only on an element that carries one of
#: these ``data-anchor`` names (frontend/src/pointer.tsx holds the same list): the rail's
#: modes, the preview of a page, the message box, the Decision Inbox panel and the Console button. Nothing
#: else on the page can be pointed at, and never a single approve or reject button.
POINTER_ANCHORS = (
    "mode.cockpit", "mode.chat", "mode.projects", "mode.agents", "mode.trust", "mode.memory",
    "mode.autonomy", "mode.build", "mode.observe", "mode.interop", "mode.finance", "mode.health",
    "mode.knowledge", "mode.family", "mode.comms", "mode.admin",
    "preview", "composer", "decisions", "console",
)
MAX_TOUR_STEPS = 8
MAX_CAPTION = 160
#: Tips and tours point for a moment; they are not something the owner keeps. They live in
#: a ring of their own: at most ``_MAX_POINTERS``, each gone ``POINTER_TTL_SECONDS`` after it
#: was posted (unless pinned), and never counted against the other elements' 200, so a
#: flood of tips cannot push a saved reply off the canvas. The HUD overlay (pointer.tsx)
#: shows one for the same ten minutes.
POINTER_TYPES = ("tip", "tour")
POINTER_TTL_SECONDS = 600
_MAX_POINTERS = 20


def _caption(v) -> str:
    """One line: every run of whitespace (newlines included) becomes a single space."""
    return _s(" ".join(str(v if v is not None else "").split()), MAX_CAPTION)


def _pointer_step(p: dict) -> dict:
    target = str(p.get("target") or "").strip() if isinstance(p, dict) else ""
    if target not in POINTER_ANCHORS:
        raise ValueError(f"unknown target: {target[:64]!r}")
    caption = _caption(p.get("caption"))
    if not caption:
        raise ValueError("caption is required")
    return {"target": target, "caption": caption}


def _sanitize(el_type: str, payload: dict, *, untrusted: bool = False) -> dict:
    """Return a sanitized payload for a known type, or raise ValueError.

    ``untrusted`` marks a tip or a tour. It is the poster's word (the tool knows whose
    turn it is, the route who called), never the payload's."""
    p = payload if isinstance(payload, dict) else {}
    if el_type == "tip":
        return {**_pointer_step(p), "untrusted": bool(untrusted)}
    if el_type == "tour":
        steps = p.get("steps")
        if not isinstance(steps, (list, tuple)) or not steps:
            raise ValueError("steps is required")
        if len(steps) > MAX_TOUR_STEPS:
            raise ValueError(f"at most {MAX_TOUR_STEPS} steps")
        return {"title": _caption(p.get("title"))[:120], "steps": [_pointer_step(x) for x in steps],
                "untrusted": bool(untrusted)}
    if el_type in ("text", "markdown"):
        body = _s(p.get("body"), 4000 if el_type == "markdown" else 2000)
        if not body:
            raise ValueError("body is required")
        return {"title": _s(p.get("title"), 120), "body": body}
    if el_type == "list":
        items = _list_of_str(p.get("items"), 50, 200)
        if not items:
            raise ValueError("items is required")
        return {"title": _s(p.get("title"), 120), "items": items}
    if el_type == "link":
        url = _safe_url(p.get("url"))
        if not url:
            raise ValueError("a valid http(s) url is required")
        return {"title": _s(p.get("title"), 120), "url": url, "label": _s(p.get("label"), 120)}
    if el_type == "metric":
        label = _s(p.get("label"), 120)
        if not label:
            raise ValueError("label is required")
        return {"label": label, "value": _s(p.get("value"), 60), "delta": _s(p.get("delta"), 60)}
    if el_type == "table":
        cols = _list_of_str(p.get("columns"), 12, 80)
        rows = [_list_of_str(r, 12, 200) for r in (p.get("rows") or [])[:50]
                if isinstance(r, (list, tuple))]
        if not cols and not rows:
            raise ValueError("columns or rows required")
        return {"title": _s(p.get("title"), 120), "columns": cols, "rows": rows}
    if el_type == "image_ref":
        src = _safe_url(p.get("src"))
        if not src:
            raise ValueError("a valid src is required")
        return {"title": _s(p.get("title"), 120), "src": src, "alt": _s(p.get("alt"), 200)}
    raise ValueError(f"unknown element type: {el_type}")


ALLOWED_TYPES = ("text", "markdown", "list", "link", "metric", "table", "image_ref", "tip", "tour")


def _age(el: dict, now: float) -> float:
    try:
        return now - float(el.get("created_at") or 0)
    except (TypeError, ValueError):
        return float("inf")


class CanvasStore(JsonStore):
    """Agent-posted, governed visual elements."""

    def __init__(self, path: "str | Path | None" = DEFAULT_PATH) -> None:
        super().__init__(path)

    def _serialize(self):
        return {"elements": self._elements}

    def _deserialize(self, raw) -> None:
        raw = raw if isinstance(raw, dict) else {}
        self._elements = raw.get("elements", [])

    def post(self, agent: str, el_type: str, payload: dict, *, pinned: bool = False,
             untrusted: bool = False) -> dict:
        """Validate + sanitize an element and add it. Raises ValueError if unsafe."""
        clean = _sanitize(el_type, payload, untrusted=untrusted)   # raises on unknown type / bad payload
        el = {
            "id": secrets.token_urlsafe(8),
            "agent": _s(agent, 64) or "agent",
            "type": el_type,
            "payload": clean,
            "pinned": bool(pinned),
            "created_at": time.time(),
            **signature(),                         # H435: a guest sees what guests put here
        }
        with self._lock:
            self._elements.append(el)
            self._evict()
            self._save()
        return dict(el)

    def _evict(self) -> None:
        # H309: pointers age out and are capped among themselves, apart from the rest.
        now = time.time()
        pointers = [e for e in self._elements if e.get("type") in POINTER_TYPES
                    and (e.get("pinned") or _age(e, now) <= POINTER_TTL_SECONDS)][-_MAX_POINTERS:]
        others = [e for e in self._elements if e.get("type") not in POINTER_TYPES]
        if len(others) > _MAX_ELEMENTS:
            # drop oldest *unpinned* first
            unpinned = [e for e in others if not e.get("pinned")]
            to_remove = {id(e) for e in unpinned[:len(others) - _MAX_ELEMENTS]}
            others = [e for e in others if id(e) not in to_remove][-_MAX_ELEMENTS:]
        keep = {id(e) for e in pointers} | {id(e) for e in others}
        self._elements = [e for e in self._elements if id(e) in keep]

    def list(self, agent: Optional[str] = None) -> list[dict]:
        items = [dict(e) for e in self._elements if agent is None or e.get("agent") == agent]
        return items[::-1]                         # newest first

    def pointers(self, now: Optional[float] = None) -> list[dict]:
        """H309 — the tips and tours posted in the last ``POINTER_TTL_SECONDS``, newest
        first: all the HUD's pointer overlay reads, aged by the hub's clock."""
        now = time.time() if now is None else now
        items = [dict(e) for e in self._elements
                 if e.get("type") in POINTER_TYPES and _age(e, now) <= POINTER_TTL_SECONDS]
        return items[::-1][:_MAX_POINTERS]

    def get(self, el_id: str) -> Optional[dict]:
        for e in self._elements:
            if e["id"] == el_id:
                return dict(e)
        return None

    def pin(self, el_id: str, pinned: bool = True) -> Optional[dict]:
        with self._lock:
            for e in self._elements:
                if e["id"] == el_id:
                    e["pinned"] = bool(pinned)
                    self._save()
                    return dict(e)
            return None

    def remove(self, el_id: str) -> bool:
        # Whole read-modify-write under the lock (matches post()), or a concurrent
        # writer's reassignment of self._elements races this one.
        with self._lock:
            before = len(self._elements)
            self._elements = [e for e in self._elements if e["id"] != el_id]
            if len(self._elements) != before:
                self._save()
                return True
            return False

    def clear_memory(self) -> None:
        """Drop all in-memory elements WITHOUT persisting.

        The forget flow snapshots + resets ``canvas.json`` on its own (backup
        first, then the PURGE_JSON reset). If a live-store clear persisted here,
        it would empty the file *before* the pre-forget backup captures it — so
        the saved artifacts would be missing from the recovery archive. Clearing
        only the in-memory ring still stops a running orchestrator from
        re-persisting forgotten elements on its next save.
        """
        with self._lock:
            self._elements = []

    def clear(self, agent: Optional[str] = None, *, keep_pinned: bool = True) -> int:
        """Clear elements (optionally only one agent's); pinned kept by default."""
        def _keep(e):
            if agent is not None and e.get("agent") != agent:
                return True
            if keep_pinned and e.get("pinned"):
                return True
            return False
        with self._lock:
            kept = [e for e in self._elements if _keep(e)]
            removed = len(self._elements) - len(kept)
            if removed:
                self._elements = kept
                self._save()
            return removed
