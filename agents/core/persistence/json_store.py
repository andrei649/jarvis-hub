"""
json_store.py — shared base for JSON-file-backed stores (audit A3/Q1).

Captures the load / atomic-save / lock boilerplate that ~13 stores re-implemented.
Subclasses keep their own in-memory attribute(s) and override two tiny hooks:

    class WidgetStore(JsonStore):
        def _serialize(self) -> Any:        return self._widgets
        def _deserialize(self, raw) -> None: self._widgets = raw if isinstance(raw, dict) else {}

The base provides ``self.path`` and ``self._lock`` (a ``threading.Lock`` — these
stores are touched from sync code and async handlers alike) and atomic writes via
a temp file + ``replace``. Corrupt/missing files deserialize from ``{}`` so a bad
file never crashes startup.
"""

from __future__ import annotations

import json
import sys
import threading
import weakref
from pathlib import Path
from typing import Any

from .private_file import atomic_private_write


def atomic_write_json(
    path: "str | Path",
    data: Any,
    *,
    indent: int = 2,
    ensure_ascii: bool = False,
    sealed: bool = False,
) -> None:
    """Write ``data`` as JSON to ``path`` atomically (serialize → scratch → replace).

    Module-level twin of ``JsonStore._save`` for the writers that are not stores
    (the per-turn memory snapshot, the ingestion watcher state, the Oracle
    session file). Serialization happens BEFORE the target is touched, and the
    payload lands on a unique sibling that is ``replace``d over the target, so a
    raising serializer, a full disk or a kill mid-write leaves the previous good
    file intact instead of a truncated one. On failure the scratch is removed.

    No fsync: this matches ``JsonStore._save`` and closes the truncation window
    the audit (Q6) describes. Full durability (fsync of tmp + parent dir) would
    change behaviour for every migrated store and belongs in its own change.

    The empty scratch is created 0600 on POSIX. Windows creates it with an
    explicit protected DACL for the current user, SYSTEM and Administrators, and
    verifies that DACL before writing. The verified Windows handle stays open
    through the write and denies deletion until publication. A parent directory
    writable by other accounts still permits path replacement or deletion after
    the handle closes; callers must keep that directory trusted for integrity.
    """
    path = Path(path)
    payload = json.dumps(data, ensure_ascii=ensure_ascii, indent=indent)
    if sealed:
        from ..security.store_seal import seal_text

        payload = seal_text(payload)
    path.parent.mkdir(parents=True, exist_ok=True)
    atomic_private_write(path, lambda tmp: tmp.write_text(payload, encoding="utf-8"))


#: Every store of this process, for as long as it is in use (``live_stores``).
_LIVE: weakref.WeakSet[JsonStore] = weakref.WeakSet()
_LIVE_LOCK = threading.Lock()       # a store can be made on one thread while another lists them


def live_stores(root: Path) -> list[JsonStore]:
    """The stores this process holds whose files are under *root*. The hub imports the package as
    ``core`` and as ``agents.core``, and each has a list of its own."""
    root = root.resolve()
    modules = {id(module): module for name in ("agents.core.persistence.json_store", "core.persistence.json_store")
               if (module := sys.modules.get(name)) is not None}
    stores: list[JsonStore] = []
    for module in modules.values():
        with module._LIVE_LOCK:
            stores += list(module._LIVE)
    return sorted((store for store in stores if store.path is not None and store.path.resolve().is_relative_to(root)),
                  key=lambda store: str(store.path))


class JsonStore:
    #: H495: the store keeps text exactly as it was given, so a credential in it is encrypted
    #: in the file (``security/store_seal.py``). A store that turns this off has masked its text
    #: before (one that is saved on every turn), or must be saved whatever happens; it says which.
    sealed = True

    #: "Forget everything" empties the store in memory as well as its file: it saves its whole
    #: content on the next change, so what it still held would come back. A store that turns this
    #: off is emptied by the forget in its own way; it says which.
    emptied_by_forget = True

    def __init__(self, path: "str | Path | None") -> None:
        # path=None → in-memory only (load/save become no-ops); useful for stores
        # whose persistence is opt-in (e.g. tests, ephemeral runtime state).
        self.path = Path(path) if path else None
        self._lock = threading.Lock()
        self._load()
        with _LIVE_LOCK:
            _LIVE.add(self)

    # ── hooks (override in subclasses) ────────────────────────────────────────

    def _serialize(self) -> Any:
        """Return the JSON-serializable snapshot to persist."""
        return getattr(self, "_data", {})

    def _deserialize(self, raw: Any) -> None:
        """Populate in-memory state from parsed JSON (``{}`` if file missing/corrupt)."""
        self._data = raw if isinstance(raw, dict) else {}

    # ── persistence ───────────────────────────────────────────────────────────

    def _load(self) -> None:
        raw: Any = {}
        if self.path is not None and self.path.exists():
            try:
                from ..security.store_seal import open_text

                raw = json.loads(open_text(self.path.read_text(encoding="utf-8")))
            except Exception:
                raw = {}
        self._deserialize(raw)

    def empty_in_memory(self, timeout: float = -1) -> bool:
        """Empty the store in memory, not its file. False when it stayed busy for *timeout* seconds."""
        if not self._lock.acquire(timeout=timeout):
            return False
        try:
            self._deserialize({})
        finally:
            self._lock.release()
        return True

    def _save(self) -> None:
        if self.path is None:
            return  # in-memory mode
        atomic_write_json(self.path, self._serialize(), sealed=self.sealed)
