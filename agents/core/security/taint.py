"""taint.py — H23.6: a minimal taint flag for content from untrusted external sources.

The first slice of cross-channel / indirect-injection defense (TASK-3). Content ingested
from an untrusted source (web fetch, OSINT, RSS, an inbound channel message) is *tainted*;
the action kernel then refuses to let a tainted action **auto-execute** — it escalates a
grant to approval. This is the **flag + enforcement mechanism**; full data-flow
*propagation* (carrying taint through derived content) is deliberately deferred.
"""

from __future__ import annotations

TAINT_KEY = "tainted"

# SEC-B5: the turn-scoped origin a tainted *recall* raises (see ``security/recall_taint.py``).
# Derived provenance rather than an ingested source, so it is listed below explicitly
# instead of matching by luck on another entry's substring.
TAINTED_RECALL_ORIGIN = "recall:untrusted"

# Source labels whose content is untrusted by default (substring match, case-insensitive).
UNTRUSTED_SOURCES = frozenset({
    "web", "websearch", "rss", "news", "osint", "worldview", "inbound", "external", "channel",
    TAINTED_RECALL_ORIGIN,
})


def is_untrusted_source(source: str | None) -> bool:
    """True if *source* names an untrusted external origin."""
    s = (source or "").strip().lower()
    return bool(s) and any(u in s for u in UNTRUSTED_SOURCES)


def mark(metadata: dict | None, source: str | None = None) -> dict:
    """Return a copy of *metadata* with the taint flag set (and the source recorded)."""
    meta = dict(metadata or {})
    meta[TAINT_KEY] = True
    if source:
        meta.setdefault("taint_source", source)
    return meta


def mark_if_untrusted(metadata: dict | None, source: str | None) -> dict:
    """Taint *metadata* only when *source* is untrusted; otherwise return it unchanged (copied)."""
    meta = dict(metadata or {})
    return mark(meta, source) if is_untrusted_source(source) else meta


class TaintedStr(str):
    """A ``str`` carrying dataflow taint provenance across scope resets (SEC-B5).

    Behaves identically to ``str`` for equality, formatting, and JSON serialization, while
    preserving ``.tainted`` and ``.taint_source`` for callers inspecting returned text
    after ``Orchestrator.process_detailed`` restores the entry ``action_origin``.
    """

    tainted: bool = True
    taint_source: str = TAINTED_RECALL_ORIGIN

    def __new__(cls, value: str, source: str = TAINTED_RECALL_ORIGIN):
        inst = super().__new__(cls, value)
        inst.tainted = True
        inst.taint_source = source or TAINTED_RECALL_ORIGIN
        return inst

    def as_tainted_value(self):
        """Convert to a ``quarantine.TaintedValue`` preserving provenance (TASK-3)."""
        from .quarantine import TaintedValue

        return TaintedValue.from_untrusted(str(self), source=self.taint_source)


class TaintedDict(dict):
    """A ``dict`` carrying dataflow taint provenance without mutating caller schema keys."""

    tainted: bool = True
    taint_source: str = TAINTED_RECALL_ORIGIN

    def __init__(self, mapping=(), *, source: str = TAINTED_RECALL_ORIGIN):
        super().__init__(mapping)
        self.tainted = True
        self.taint_source = source or TAINTED_RECALL_ORIGIN


def is_tainted(obj) -> bool:
    """True if *obj* (a metadata/payload dict or TaintedStr/TaintedDict) carries the taint flag."""
    if isinstance(obj, dict):
        return bool(getattr(obj, "tainted", False) or obj.get(TAINT_KEY))
    return bool(getattr(obj, "tainted", False))
