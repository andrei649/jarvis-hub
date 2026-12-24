"""schema_cache.py — the tool lists of MCP servers, kept between runs (H556).

With servers connected at boot, a hub that has seen a server before offers its tools from
here and starts the server at its first call (``MCPManager.register_saved``). Adding
servers then costs nothing at boot, and one that hangs is met only by whoever uses it.

What makes a saved list safe to offer:

* **Fingerprint.** An entry answers only to the configuration it was read from
  (:meth:`MCPServer.connection_fingerprint`: the whole saved row, the headers and stored
  secrets the connect would send, the signed-in account, the environment policy). Any
  difference is a miss, and the server is connected at boot instead.
* **Expiry.** An entry runs out after the ``ttlMs`` the server sent with the list
  (SEP-2549; the shortest of its pages), after :data:`DEFAULT_TTL` when it sent none, and
  after :data:`MAX_TTL` at the latest. A malformed ``ttlMs`` counts as 0.
* **Storage.** ``<data>/mcp_schema_cache.enc``, mode 0600, sealed with the hub's own key
  (``agents/core/secrets.py``), so a digest of a secret is never on disk in the clear and a
  changed byte makes the whole file a miss. A link, a file another user owns or could
  write, or an oversized file is not read.
* **The live call decides.** An entry only fills the offer. The call connects first and is
  then checked against the list the server gives now: visibility, quarantine, trust tier,
  approved definition, consent.

Every failure here means "not saved": the server is connected as it was before this cache.
"""

from __future__ import annotations

import hashlib
import json
import logging
import math
import os
import stat
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from agents.core.mcp.process_guard import file_lock, write_private

logger = logging.getLogger("jarvis.mcp.schemas")

CACHE_NAME = "mcp_schema_cache.enc"
FORMAT = 1
#: How long a list is offered when its server set no ``ttlMs``, and at most.
DEFAULT_TTL = 24 * 3600.0
MAX_TTL = 7 * 24 * 3600.0
#: Seconds an entry's time may lie in the future (a clock that was adjusted a little).
CLOCK_SLACK = 60.0
MAX_ENTRY_BYTES = 2 * 1024 * 1024
MAX_FILE_BYTES = 24 * 1024 * 1024
MAX_ENTRIES = 128

_thread_lock = threading.Lock()


@dataclass
class Listing:
    """What a server listed, exactly as it sent it."""

    rows: list[dict]
    capabilities: dict = field(default_factory=dict)
    ttl: float = DEFAULT_TTL
    listed_at: float = 0.0
    mirrored: bool = False         # calls repeat arguments as headers (stateless HTTP, H547)
    saved: bool = False            # read back from the cache, not from the server

    def fresh(self, now: float | None = None) -> bool:
        age = (time.time() if now is None else now) - self.listed_at
        return -CLOCK_SLACK <= age < self.ttl

    def status(self, now: float | None = None) -> dict[str, Any]:
        age = (time.time() if now is None else now) - self.listed_at
        return {"source": "saved" if self.saved else "live", "age_s": round(max(0.0, age), 1),
                "expires_in_s": round(max(0.0, self.ttl - age), 1)}


def page_ttl(result: object) -> float | None:
    """The seconds one ``tools/list`` page may be kept, or None when it does not say."""
    if not isinstance(result, dict) or result.get("ttlMs") is None:
        return None
    raw = result["ttlMs"]
    if isinstance(raw, bool) or not isinstance(raw, (int, float)) or raw < 0:
        return 0.0
    if isinstance(raw, float) and not math.isfinite(raw):
        return 0.0
    # Compared before it is divided: a whole number of any length may arrive here.
    return MAX_TTL if raw >= MAX_TTL * 1000 else raw / 1000.0


def digest(parts: Any) -> str:
    return hashlib.sha256(json.dumps(parts, sort_keys=True, separators=(",", ":"),
                                     ensure_ascii=True, default=str).encode()).hexdigest()


class SchemaCache:
    """The sealed file. Its methods block (file, key): call them on a worker thread."""

    def __init__(self, path: Path | None = None) -> None:
        self._path = path

    def path(self) -> Path:
        if self._path is not None:
            return self._path
        from agents.core.paths import data_path

        return data_path(CACHE_NAME)

    @staticmethod
    def _cipher():
        from agents.core.mcp.catalog import _store

        return _store()

    def _read(self) -> dict[str, dict]:
        try:
            fd = os.open(str(self.path()), os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
                         | getattr(os, "O_BINARY", 0))
        except FileNotFoundError:
            return {}
        with os.fdopen(fd, "rb") as handle:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode) or info.st_size > MAX_FILE_BYTES:
                raise ValueError("not a cache file")
            if os.name == "posix" and (info.st_uid != os.geteuid() or info.st_mode & 0o077):
                raise ValueError("another user can reach the file")
            sealed = handle.read(MAX_FILE_BYTES + 1)
        data = json.loads(self._cipher().decrypt_bytes(sealed))
        rows = data.get("servers") if isinstance(data, dict) and data.get("format") == FORMAT else None
        return {k: v for k, v in rows.items() if isinstance(v, dict)} if isinstance(rows, dict) else {}

    def _entries(self) -> dict[str, dict]:
        try:
            return self._read()
        except Exception as exc:
            logger.warning("saved MCP tool lists not used (%s); servers are connected instead",
                           type(exc).__name__)
            return {}

    def load(self, wanted: dict[str, str], *, now: float | None = None) -> dict[str, Listing]:
        """The saved lists of *wanted* (server name to fingerprint) that match and still stand."""
        if not wanted:
            return {}
        entries, out = self._entries(), {}
        for name, fingerprint in wanted.items():
            row = entries.get(name)
            if row is None or not fingerprint or row.get("fingerprint") != fingerprint:
                continue
            try:
                listing = Listing(rows=[dict(tool) for tool in row["tools"]],
                                  capabilities=dict(row["capabilities"]), ttl=float(row["ttl"]),
                                  listed_at=float(row["listed_at"]),
                                  mirrored=row.get("mirrored") is True, saved=True)
            except (KeyError, TypeError, ValueError):
                continue
            if listing.fresh(now):
                out[name] = listing
        return out

    def save(self, name: str, fingerprint: str, listing: Listing) -> bool:
        """Keep *listing* for *name*, or drop the entry when it cannot be kept."""
        row = {"fingerprint": fingerprint, "tools": listing.rows, "ttl": listing.ttl,
               "capabilities": listing.capabilities, "listed_at": listing.listed_at,
               "mirrored": listing.mirrored}
        keep = bool(fingerprint) and listing.ttl > 0 and len(json.dumps(row)) <= MAX_ENTRY_BYTES
        return self._change(name, row if keep else None)

    def forget(self, name: str) -> bool:
        return self._change(name, None)

    def _change(self, name: str, row: dict | None) -> bool:
        path = self.path()
        if row is None and not path.exists():
            return False
        with _thread_lock, file_lock(path.with_name(f"{path.name}.lock")):
            before = self._entries()
            now = time.time()
            # What ran out is dropped here, so a server that is gone does not stay for good.
            after = {k: v for k, v in before.items() if k != name
                     and isinstance(v.get("listed_at"), (int, float))
                     and isinstance(v.get("ttl"), (int, float)) and now < v["listed_at"] + v["ttl"]}
            if row is not None:
                after[name] = row
            newest = sorted(after, key=lambda k: after[k]["listed_at"], reverse=True)[:MAX_ENTRIES]
            after = {k: after[k] for k in newest}
            if after == before:
                return row is not None
            data = json.dumps({"format": FORMAT, "servers": after}).encode()
            while len(data) * 1.4 > MAX_FILE_BYTES and len(after) > 1:
                after.pop(min(after, key=lambda k: after[k]["listed_at"]))
                data = json.dumps({"format": FORMAT, "servers": after}).encode()
            write_private(path, self._cipher().encrypt_bytes(data))
        return row is not None
