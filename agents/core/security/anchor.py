"""
anchor.py — H17.4 Externally-anchored audit + intent attribution.

Extends the existing Merkle audit chain (H4.10, `audit.py`) along three axes:

* **Signed identity per action** — every action record is HMAC-signed with the
  system identity key, so an entry can't be forged or silently edited.
* **Causal intent attribution** — each record carries *why* the agent did it
  (the triggering cause), not just *what* it did.
* **External anchoring** — the audit chain's head hash is periodically anchored
  into an append-only, hash-linked transparency log, so tampering with history is
  detectable against an independent record.

Offline + deterministic: keys/paths are injectable; the "external" transparency
log is a local append-only file standing in for a public log.
"""

from __future__ import annotations

import contextlib
import hashlib
import hmac
import itertools
import json
import logging
import os
import re
import secrets
import stat
import time
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Optional

from agents.core.paths import data_path

from ..extensions.store_lock import StoreLockError, locked_store
from ..persistence import JsonStore
from .log_redaction import REDACTION_UNAVAILABLE, scrub_record

logger = logging.getLogger(__name__)

INTENT_PATH = data_path("security/intent_log.json")
ANCHOR_PATH = data_path("security/transparency_log.json")


def _sha(s: str) -> str:
    return hashlib.sha256(s.encode("utf-8")).hexdigest()


#: How an entry of the log starts in its file. Line ends inside a text are escaped and what an
#: entry holds is indented further, so nothing else in the file looks like this.
_ENTRY = re.compile(rb"\n  \{")


def _array(raw: bytes) -> list:
    value = json.loads(raw)
    if not isinstance(value, list):
        raise ValueError("not a list of entries")
    return value


def _entries_in(raw: bytes) -> tuple[list[dict], int | None]:
    """The entries of a log file and where the next one goes.

    An entry that a crash cut off at the end is left out and written over. After any other
    damage the place is None, and the entries are all those that can still be read.
    """
    with contextlib.suppress(ValueError):
        return _array(raw), len(raw.rstrip()) - 1
    entries, end = [], raw.find(b"[") + 1
    starts = [match.end() - 1 for match in _ENTRY.finditer(raw)]
    for start, stop in itertools.pairwise([*starts, len(raw)]):
        with contextlib.suppress(ValueError):
            text = raw[start:stop].decode("utf-8", "surrogateescape")
            entry, length = json.JSONDecoder().raw_decode(text)
            end = start + len(text[:length].encode("utf-8"))
            entries.append(entry)
    with contextlib.suppress(ValueError):
        if _array(raw[:end] + b"]") == entries:
            return entries, end
    return entries, None


def _identity(path: Path) -> tuple[int, int, int] | None:
    """Which regular file this is, its size and who may read it. None for a link or no file."""
    with contextlib.suppress(OSError):
        info = path.lstat()
        if stat.S_ISREG(info.st_mode):
            return info.st_ino, info.st_size, stat.S_IMODE(info.st_mode)
    return None


def sign_with_key(key: bytes, payload: bytes) -> str:
    """The tag that ``sign_detached`` puts under *payload* with *key*."""
    return hmac.new(key, payload, hashlib.sha256).hexdigest()


def signing_key_paths(log_path: Path, environ: Mapping[str, str]) -> tuple[Path, Path]:
    """Where the key of the log at *log_path* is kept when ``JARVIS_AUDIT_KEY`` is not set:
    the file in the key folder, then the older place beside the log."""
    folder = Path(environ.get("JARVIS_KEY_DIR") or (Path.home() / ".config" / "jarvis"))
    return folder / f"{log_path.stem}.key", log_path.with_suffix(".key")  # 'intent_log.key'


class IntentLog(JsonStore):
    """Hash-chained, HMAC-signed action records with causal intent attribution.

    The file is one JSON array. ``record`` writes only the new entry, over the closing bracket,
    so that a decision takes the same time in a long log as in a short one.
    """
    sealed = False   # its entries are scrubbed before they are signed


    def __init__(self, path: str | Path | None = None, secret_key: Optional[str] = None) -> None:
        super().__init__(INTENT_PATH if path is None else path)
        # The signing key must be STABLE across restarts, else past entries can't
        # verify. Priority: explicit arg → env → a persisted per-install key file.
        self._key = self._resolve_key(secret_key)

    def _serialize(self):
        return self._entries

    def _load(self) -> None:
        #: The file as last read or written here, and where its next entry goes. ``_seen`` is
        #: None while the file is not a plain copy of ``_entries``: the next write is a whole one.
        self._entries, self._seen, self._end, self._damaged = [], _identity(self.path), 0, False
        try:
            self._entries, end = _entries_in(self.path.read_bytes())
        except FileNotFoundError:
            return
        except OSError:
            end = None
        if end is None:
            self._seen, self._damaged = None, True
            logger.error("The audit log %s is damaged: %d entries can be read", self.path, len(self._entries))
        elif self._seen and self._seen[2] & 0o077 and os.name != "nt":
            self._seen = None  # other accounts could read it: a whole write makes it private
        else:
            self._end = end

    def _catch_up(self) -> None:
        """Take in what another process added: the terminal chat writes here beside the hub."""
        if self._seen is not None and self._seen == _identity(self.path):
            return
        mine = self._entries
        self._load()
        if mine and [entry.get("entry_hash") for entry in self._entries[len(mine) - 1:len(mine)]] != [mine[-1]["entry_hash"]]:
            self._entries, self._seen = mine, None  # not this log with more in it: write this one back

    def _save(self) -> None:
        """Write the whole log. A file that could not be read in full stays beside the new one."""
        if self._damaged:
            aside = self.path.with_name(f"{self.path.name}.damaged-{time.time_ns()}")
            try:
                os.link(self.path, aside)
            except OSError:  # no hard links on this disk, or another account's file
                os.replace(self.path, aside)
            logger.error("The damaged audit log is kept as %s", aside)
            self._damaged = False
        super()._save()
        self._seen = _identity(self.path)
        self._end = self._seen[1] - 1 if self._seen else 0

    def _append(self, entry: dict) -> None:
        if self._seen is None:
            return self._save()
        comma = "," if len(self._entries) > 1 else ""
        data = f"{comma}\n  {json.dumps(entry, ensure_ascii=False)}\n]".encode()
        (inode, _, mode), self._seen = self._seen, None  # until every byte is written
        with self.path.open("r+b", buffering=0) as handle:
            handle.seek(self._end)
            if handle.write(data) != len(data):
                raise OSError("the audit entry was written only in part")
            handle.truncate()
        self._end += len(data) - 1
        self._seen = inode, self._end + 1, mode

    def _resolve_key(self, secret_key: Optional[str]) -> bytes:
        if secret_key:
            return secret_key.encode("utf-8")
        env = os.environ.get("JARVIS_AUDIT_KEY")
        if env:
            return env.encode("utf-8")
        # Prefer a key stored OUTSIDE the audit-log directory: write access to the
        # log tree alone must not also hand over the signing key (HF-5). Order:
        #   1. an existing key in the secure dir (JARVIS_KEY_DIR, else ~/.config/jarvis)
        #   2. a legacy co-located key (<log>.key) — honoured for existing installs,
        #      with a warning to migrate
        #   3. a fresh key in the secure dir; only if that dir is unwritable do we
        #      fall back to co-locating it (so the chain always stays verifiable)
        secure_path, legacy_path = signing_key_paths(self.path, os.environ)
        secure_dir = secure_path.parent
        try:
            if secure_path.exists():
                return secure_path.read_text(encoding="utf-8").strip().encode("utf-8")
            if legacy_path.exists():
                logger.warning(
                    "Audit signing key is co-located with the log (%s). Set "
                    "JARVIS_AUDIT_KEY, or move it under %s, so write access to the "
                    "log dir alone can't forge the chain (HF-5).",
                    legacy_path,
                    secure_dir,
                )
                return legacy_path.read_text(encoding="utf-8").strip().encode("utf-8")
            key = secrets.token_hex(32)
            try:
                secure_dir.mkdir(parents=True, exist_ok=True)
                secure_path.write_text(key, encoding="utf-8")
                try:
                    secure_path.chmod(0o600)
                except Exception:
                    # chmod is best-effort (no-op on non-POSIX FS); the key is
                    # already written and usable regardless.
                    pass
                return key.encode("utf-8")
            except Exception:
                # Secure dir unwritable → keep the old behaviour (key next to the
                # log) so auditing still works, but make the weaker posture explicit.
                legacy_path.parent.mkdir(parents=True, exist_ok=True)
                legacy_path.write_text(key, encoding="utf-8")
                try:
                    legacy_path.chmod(0o600)
                except Exception:
                    # chmod is best-effort (no-op on non-POSIX FS); the key is
                    # already written and usable regardless.
                    pass
                logger.warning(
                    "Could not write the audit key to the secure dir (%s); stored it "
                    "next to the log (%s). Set JARVIS_AUDIT_KEY to harden (HF-5).",
                    secure_dir,
                    legacy_path,
                )
                return key.encode("utf-8")
        except Exception:
            return secrets.token_hex(32).encode("utf-8")

    def clear(self) -> None:
        with self._lock:
            self._entries.clear()
            self._save()

    def _sign(self, payload: str) -> str:
        return hmac.new(self._key, payload.encode("utf-8"), hashlib.sha256).hexdigest()

    def sign_detached(self, payload: bytes) -> str | None:
        """Sign bounded canonical bytes for security adapters without exposing the key."""

        try:
            if not isinstance(payload, bytes) or not payload or len(payload) > 65_536:
                return None
            return sign_with_key(self._key, payload)
        except Exception:
            return None

    def previous_file_signers(self) -> tuple[Callable[[bytes], str | None], ...]:
        """Detached HMAC signers for persisted per-install key files superseded by
        ``JARVIS_AUDIT_KEY``, used solely to authenticate an unbroken pre-key chain before
        appending a ``key_epoch`` transition."""
        out: list[Callable[[bytes], str | None]] = []
        seen: set[bytes] = {self._key}
        for candidate_path in signing_key_paths(self.path, os.environ):
            try:
                raw = candidate_path.read_text(encoding="utf-8").strip().encode("utf-8")
            except OSError:
                continue
            if not raw or raw in seen:
                continue
            seen.add(raw)

            def _sign_legacy(payload: bytes, key_bytes: bytes = raw) -> str | None:
                if not isinstance(payload, bytes) or not payload or len(payload) > 65_536:
                    return None
                return sign_with_key(key_bytes, payload)

            out.append(_sign_legacy)
        return tuple(out)

    @staticmethod
    def _body(prev_hash: str, entry: dict) -> str:
        """Canonical hashed body for an entry.

        v2 folds `metadata` into the hash (and thus the signature) so the kernel's
        recorded decision fields (verdict/tier/scope/agent) can't be edited without
        detection. v1 entries (no "v" key) keep the original 6-field body so
        already-persisted logs still verify.
        """
        base = (
            f"{prev_hash}|{entry['ts']}|{entry['actor']}|{entry['action']}"
            f"|{entry['why']}|{entry['cause']}"
        )
        if entry.get("v", 1) >= 2:
            meta = json.dumps(
                entry.get("metadata", {}), sort_keys=True, separators=(",", ":"), ensure_ascii=False
            )
            return f"{base}|{meta}"
        return base

    def record(
        self,
        actor: str,
        action: str,
        why: str,
        cause: str = "",
        metadata: Optional[dict] = None,
        ts: Optional[float] = None,
    ) -> dict:
        """Append a signed action record. `why`/`cause` = intent attribution.

        H495: every text of the record goes through the credential scrub first, so the
        hash and the signature cover what is stored and a credential a caller passed in
        (an exception's text, a command line) never enters the chain. The returned entry
        is the stored one. Text that could not be checked is stored as
        ``[redaction-unavailable]``.
        """
        ts = time.time() if ts is None else float(ts)
        # Outside the lock: the scrub reads the environment and the secret broker.
        actor, action, why, cause = (scrub_record(part) for part in (actor, action, why, cause))
        metadata = scrub_record(metadata or {})
        if metadata == REDACTION_UNAVAILABLE:  # it could not be walked: keep the slot an object
            metadata = {"withheld": REDACTION_UNAVAILABLE}
        with self._lock, contextlib.ExitStack() as held:
            with contextlib.suppress(StoreLockError):  # a disk without file locks still gets its entry
                held.enter_context(locked_store(self.path))
            self._catch_up()
            prev_hash = self._entries[-1]["entry_hash"] if self._entries else ""
            seq = len(self._entries) + 1
            entry = {
                "v": 2,
                "seq": seq,
                "ts": ts,
                "actor": actor,
                "action": action,
                "why": why,
                "cause": cause,
                "metadata": metadata,
                "prev_hash": prev_hash,
            }
            entry_hash = _sha(self._body(prev_hash, entry))
            entry["entry_hash"] = entry_hash
            entry["signature"] = self._sign(entry_hash)
            self._entries.append(entry)
            self._append(entry)
            return dict(entry)

    def head(self) -> str:
        with self._lock:
            return self._entries[-1]["entry_hash"] if self._entries else ""

    def verify(self) -> dict:
        """Verify the hash chain AND every signature. Returns {ok, bad_seq, n}."""
        with self._lock:
            entries, damaged = list(self._entries), self._damaged
        prev = ""
        for e in entries:
            body = self._body(prev, e)
            if _sha(body) != e["entry_hash"]:
                return {"ok": False, "bad_seq": e["seq"], "reason": "hash", "n": len(entries)}
            if not hmac.compare_digest(self._sign(e["entry_hash"]), e["signature"]):
                return {"ok": False, "bad_seq": e["seq"], "reason": "signature", "n": len(entries)}
            prev = e["entry_hash"]
        if damaged:
            return {"ok": False, "bad_seq": None, "reason": "unreadable", "n": len(entries)}
        return {"ok": True, "bad_seq": None, "n": len(entries)}

    def list(self, limit: int = 100) -> list[dict]:
        with self._lock:
            return [dict(e) for e in self._entries[-max(1, limit) :]][::-1]


class TransparencyAnchor(JsonStore):
    """Append-only, hash-linked external anchor log (stands in for a public log)."""
    sealed = False   # its entries are scrubbed before they are signed


    def __init__(self, path: str | Path = ANCHOR_PATH) -> None:
        super().__init__(path)

    def _serialize(self):
        return self._anchors

    def _deserialize(self, raw) -> None:
        self._anchors = raw if isinstance(raw, list) else []

    def anchor(self, root_hash: str, source: str = "audit", ts: Optional[float] = None) -> dict:
        """Anchor a chain head/root hash; returns the (hash-linked) receipt."""
        ts = time.time() if ts is None else float(ts)
        with self._lock:
            prev = self._anchors[-1]["anchor_hash"] if self._anchors else ""
            seq = len(self._anchors) + 1
            anchor_hash = _sha(f"{prev}|{ts}|{source}|{root_hash}")
            receipt = {
                "seq": seq,
                "ts": ts,
                "source": source,
                "root": root_hash,
                "prev_anchor_hash": prev,
                "anchor_hash": anchor_hash,
            }
            self._anchors.append(receipt)
            self._save()
            return dict(receipt)

    def latest(self) -> Optional[dict]:
        with self._lock:
            return dict(self._anchors[-1]) if self._anchors else None

    def verify(self) -> dict:
        """Verify the anchor log is an unbroken hash chain."""
        with self._lock:
            anchors = list(self._anchors)
        prev = ""
        for a in anchors:
            if _sha(f"{prev}|{a['ts']}|{a['source']}|{a['root']}") != a["anchor_hash"]:
                return {"ok": False, "bad_seq": a["seq"], "n": len(anchors)}
            prev = a["anchor_hash"]
        return {"ok": True, "bad_seq": None, "n": len(anchors)}

    def list(self, limit: int = 100) -> list[dict]:
        with self._lock:
            return [dict(a) for a in self._anchors[-max(1, limit) :]][::-1]

    def clear(self) -> None:
        with self._lock:
            self._anchors.clear()
            self._save()
