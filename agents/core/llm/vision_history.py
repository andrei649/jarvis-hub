"""Bounded active image parts for explicitly reviewed follow-up turns.

This store is not an authorization source. A handle can select active bytes only
after a fresh owner review binds those exact bytes to the current model route.
Nothing here is serialized into conversation snapshots or logs; when ``storage_dir``
is provided (persistent hub conversations), validated raster bytes and bounded
handle sidecars live in a private ``0o700``/``0o600`` directory under ``data_root``
subject to TTL expiry, explicit owner deletion, retention sweeps, and forget-me purge.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import secrets
import tempfile
import threading
import time
from collections import OrderedDict
from collections.abc import Callable
from contextlib import suppress
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

from agents.core.paths import data_root
from agents.core.security.store_seal import SealUnavailable, open_text, seal_text

_HANDLE_RE = re.compile(r"^[-_A-Za-z0-9]{20,128}$")
_INSTANCES_FILENAME = "_instances.json"


class ActiveImageUnavailable(ValueError):
    def __init__(self):
        super().__init__("active image unavailable")


@dataclass(frozen=True)
class _Entry:
    session_id: str
    instance: str
    agent_id: str
    question: str = field(repr=False)
    answer: str = field(repr=False)
    label: str = field(repr=False)
    images: tuple[bytes, ...] = field(repr=False)
    expires_at: float = field(repr=False)
    created_at: float = field(default=0.0, repr=False)


@dataclass(frozen=True)
class ActiveImageTurn:
    question: str = field(repr=False)
    answer: str = field(repr=False)
    images: tuple[bytes, ...] = field(repr=False)


def _has_symlink(path: Path) -> bool:
    for candidate in (path, *path.parents):
        with suppress(OSError):
            if candidate.is_symlink():
                return True
    return False


def _ensure_private_dir(directory: Path) -> bool:
    if _has_symlink(directory):
        return False
    try:
        directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        if directory.is_symlink() or not directory.is_dir():
            return False
        if os.name != "nt":
            # Owner-only private directory: 0o700 is stricter than world-readable 0o644/0o755.
            os.chmod(directory, 0o700)  # nosemgrep: python.lang.security.audit.insecure-file-permissions.insecure-file-permissions
        return True
    except OSError:
        return False


def _atomic_write_private(target: Path, payload: bytes) -> bool:
    if not _ensure_private_dir(target.parent) or target.is_symlink():
        return False
    fd = -1
    tmp_name: str | None = None
    try:
        fd, tmp_name = tempfile.mkstemp(
            prefix=f".{target.name}.", suffix=".tmp", dir=str(target.parent)
        )
        if os.name != "nt":
            os.fchmod(fd, 0o600)
        with os.fdopen(fd, "wb") as handle:
            fd = -1
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_name, target)
        tmp_name = None
        return True
    except OSError:
        if fd >= 0:
            with suppress(OSError):
                os.close(fd)
        if tmp_name is not None:
            with suppress(OSError):
                os.unlink(tmp_name)
        return False


def _unlink_handle_files(directory: Path, handle: str) -> None:
    if not _HANDLE_RE.match(handle) or _has_symlink(directory) or not directory.is_dir():
        return
    with suppress(OSError):
        meta = directory / f"{handle}.json"
        if not meta.is_symlink() and meta.is_file():
            meta.unlink()
    for idx in range(8):
        with suppress(OSError):
            blob = directory / f"{handle}.{idx}.img"
            if not blob.is_symlink() and blob.is_file():
                blob.unlink()


class ActiveImageHistory:
    """Per-conversation-memory cache with fixed production upper bounds."""

    MAX_BYTES = 16 * 1024 * 1024
    MAX_HANDLES = 32
    MAX_IMAGE_BYTES = 4 * 1024 * 1024
    TTL_SECONDS = 1800

    DURABLE_MAX_BYTES = 64 * 1024 * 1024
    DURABLE_MAX_HANDLES = 32
    DURABLE_TTL_SECONDS = 7 * 86400

    def __init__(
        self,
        *,
        clock: Callable[[], float] | None = None,
        ttl_seconds: float | None = None,
        max_bytes: int | None = None,
        max_handles: int | None = None,
        max_image_bytes: int = MAX_IMAGE_BYTES,
        storage_dir: Path | Callable[[], Path] | None = None,
    ):
        durable = storage_dir is not None
        if clock is None:
            clock = time.time if durable else time.monotonic
        ttl_cap = self.DURABLE_TTL_SECONDS if durable else self.TTL_SECONDS
        bytes_cap = self.DURABLE_MAX_BYTES if durable else self.MAX_BYTES
        handles_cap = self.DURABLE_MAX_HANDLES if durable else self.MAX_HANDLES
        effective_ttl = ttl_cap if ttl_seconds is None else ttl_seconds
        effective_max_bytes = bytes_cap if max_bytes is None else max_bytes
        effective_max_handles = handles_cap if max_handles is None else max_handles

        if (
            not callable(clock)
            or not 0 < effective_ttl <= ttl_cap
            or type(effective_max_bytes) is not int
            or not 0 < effective_max_bytes <= bytes_cap
            or type(effective_max_handles) is not int
            or not 0 < effective_max_handles <= handles_cap
            or type(max_image_bytes) is not int
            or not 0 < max_image_bytes <= self.MAX_IMAGE_BYTES
        ):
            raise ValueError("invalid active image history limits")
        self._clock = clock
        self._ttl = effective_ttl
        self._max_bytes = effective_max_bytes
        self._max_handles = effective_max_handles
        self._max_image_bytes = max_image_bytes
        self._storage_dir = storage_dir
        self._loaded_root: Path | None = None
        self._instances: dict[str, str] = {}
        self._entries: OrderedDict[str, _Entry] = OrderedDict()
        self._resident_bytes = 0
        self._lock = threading.Lock()

    @staticmethod
    def _identity(session_id: str, instance: str, agent_id: str) -> bool:
        return all(
            type(value) is str and 0 < len(value) <= 128
            for value in (session_id, instance, agent_id)
        )

    def _resolve_root(self) -> Path | None:
        if self._storage_dir is None:
            return None
        resolved = self._storage_dir() if callable(self._storage_dir) else self._storage_dir
        return Path(resolved)

    def _sync_root_locked(self, now: float) -> Path | None:
        root = self._resolve_root()
        if root is None:
            return None
        if self._loaded_root == root:
            return root
        self._entries.clear()
        self._instances.clear()
        self._resident_bytes = 0
        self._loaded_root = root
        if _has_symlink(root) or not root.is_dir():
            return root

        inst_path = root / _INSTANCES_FILENAME
        if inst_path.is_file() and not inst_path.is_symlink():
            with suppress(OSError, ValueError, TypeError):
                raw_inst = json.loads(inst_path.read_text(encoding="utf-8"))
                if isinstance(raw_inst, dict):
                    for sid, tok in raw_inst.items():
                        if (
                            isinstance(sid, str)
                            and 0 < len(sid) <= 128
                            and isinstance(tok, str)
                            and _HANDLE_RE.match(tok)
                        ):
                            self._instances[sid] = tok

        loaded: list[tuple[float, str, _Entry]] = []
        for item in sorted(root.glob("*.json")):
            if item.name == _INSTANCES_FILENAME or item.is_symlink():
                continue
            handle = item.stem
            if not _HANDLE_RE.match(handle):
                continue
            entry = self._read_disk_entry(root, handle, item, now)
            if entry is None:
                _unlink_handle_files(root, handle)
                continue
            loaded.append((entry.created_at, handle, entry))

        loaded.sort(key=lambda row: row[0])
        for _created_at, handle, entry in loaded:
            size = sum(map(len, entry.images))
            if size > self._max_bytes:
                _unlink_handle_files(root, handle)
                continue
            while (
                len(self._entries) >= self._max_handles
                or self._resident_bytes + size > self._max_bytes
            ):
                oldest = next(iter(self._entries))
                self._remove_locked(oldest, root)
            self._entries[handle] = entry
            self._resident_bytes += size
        return root

    def _read_disk_entry(
        self, root: Path, handle: str, meta_path: Path, now: float
    ) -> _Entry | None:
        try:
            if meta_path.stat().st_size > 64 * 1024:
                return None
            meta = json.loads(open_text(meta_path.read_text(encoding="utf-8")))
        except (OSError, ValueError, TypeError):
            return None
        if not isinstance(meta, dict) or meta.get("handle") != handle:
            return None
        session_id = meta.get("session_id")
        instance = meta.get("instance")
        agent_id = meta.get("agent_id")
        question = meta.get("question")
        answer = meta.get("answer")
        label = meta.get("label")
        expires_at = meta.get("expires_at")
        created_at = meta.get("created_at", 0.0)
        digests = meta.get("sha256s")
        if (
            not self._identity(session_id, instance, agent_id)
            or type(question) is not str
            or not 0 < len(question) <= 4000
            or not question.strip()
            or type(answer) is not str
            or not 0 < len(answer) <= 16000
            or not answer.strip()
            or type(label) is not str
            or not 0 < len(label) <= 120
            or not isinstance(expires_at, (int, float))
            or not isinstance(created_at, (int, float))
            or float(expires_at) <= now
            or not isinstance(digests, list)
            or not 1 <= len(digests) <= 8
        ):
            return None
        images: list[bytes] = []
        for idx, expected_sha in enumerate(digests):
            if not isinstance(expected_sha, str) or len(expected_sha) != 64:
                return None
            blob_path = root / f"{handle}.{idx}.img"
            try:
                if blob_path.is_symlink() or not blob_path.is_file():
                    return None
                size = blob_path.stat().st_size
                if not 0 < size <= self._max_image_bytes:
                    return None
                raw = blob_path.read_bytes()
            except OSError:
                return None
            if len(raw) != size or hashlib.sha256(raw).hexdigest() != expected_sha:
                return None
            images.append(raw)
        return _Entry(
            session_id=session_id,
            instance=instance,
            agent_id=agent_id,
            question=question,
            answer=answer,
            label=label,
            images=tuple(images),
            expires_at=float(expires_at),
            created_at=float(created_at),
        )

    def _persist_entry_locked(self, root: Path | None, handle: str, entry: _Entry) -> None:
        if root is None or not _ensure_private_dir(root):
            return
        digests: list[str] = []
        for idx, image in enumerate(entry.images):
            if not _atomic_write_private(root / f"{handle}.{idx}.img", image):
                _unlink_handle_files(root, handle)
                return
            digests.append(hashlib.sha256(image).hexdigest())
        meta = {
            "handle": handle,
            "session_id": entry.session_id,
            "instance": entry.instance,
            "agent_id": entry.agent_id,
            "question": entry.question,
            "answer": entry.answer,
            "label": entry.label,
            "created_at": entry.created_at,
            "expires_at": entry.expires_at,
            "image_count": len(entry.images),
            "byte_size": sum(map(len, entry.images)),
            "sha256s": digests,
        }
        try:
            encoded = seal_text(json.dumps(meta, ensure_ascii=False, separators=(",", ":"))).encode("utf-8")      # H495
        except SealUnavailable:                  # kept in memory only, like any entry that cannot be written
            _unlink_handle_files(root, handle)
            return
        if not _atomic_write_private(root / f"{handle}.json", encoded):
            _unlink_handle_files(root, handle)

    def _persist_instances_locked(self, root: Path | None) -> None:
        if root is None:
            return
        inst_path = root / _INSTANCES_FILENAME
        if not self._instances:
            with suppress(OSError):
                if not inst_path.is_symlink() and inst_path.is_file():
                    inst_path.unlink()
            return
        encoded = json.dumps(self._instances, ensure_ascii=False, sort_keys=True).encode("utf-8")
        _atomic_write_private(inst_path, encoded)

    def session_instance(self, session_id: str) -> str:
        if type(session_id) is not str or not 0 < len(session_id) <= 128:
            raise ActiveImageUnavailable()
        with self._lock:
            now = self._clock()
            root = self._sync_root_locked(now)
            existing = self._instances.get(session_id)
            if existing is not None:
                return existing
            token = secrets.token_urlsafe(24)
            self._instances[session_id] = token
            self._persist_instances_locked(root)
            return token

    def _remove_locked(self, handle: str, root: Path | None) -> None:
        entry = self._entries.pop(handle)
        self._resident_bytes -= sum(map(len, entry.images))
        if root is not None:
            _unlink_handle_files(root, handle)

    def _expire_locked(self, now: float, root: Path | None) -> None:
        for handle, entry in tuple(self._entries.items()):
            if entry.expires_at <= now:
                self._remove_locked(handle, root)

    def remember(
        self,
        session_id: str,
        instance: str,
        agent_id: str,
        question: str,
        answer: str,
        images: list[bytes] | tuple[bytes, ...],
    ) -> str | None:
        """Copy a validated selected turn after commit; None means not retained."""
        if not self._identity(session_id, instance, agent_id):
            raise ActiveImageUnavailable()
        if (
            type(question) is not str
            or not 0 < len(question) <= 4000
            or not question.strip()
            or type(answer) is not str
            or not 0 < len(answer) <= 16000
            or not answer.strip()
        ):
            raise ActiveImageUnavailable()
        if type(images) not in (list, tuple) or not 1 <= len(images) <= 8:
            raise ActiveImageUnavailable()
        if any(type(item) not in (bytes, bytearray, memoryview) or not item for item in images):
            raise ActiveImageUnavailable()
        if any(len(item) > self._max_image_bytes for item in images):
            return None
        size = sum(map(len, images))
        if size > self._max_bytes:
            return None
        copied = tuple(bytes(item) for item in images)
        label = " ".join(question.split())[:120]
        with self._lock:
            now = self._clock()
            root = self._sync_root_locked(now)
            self._expire_locked(now, root)
            while (
                len(self._entries) >= self._max_handles
                or self._resident_bytes + size > self._max_bytes
            ):
                self._remove_locked(next(iter(self._entries)), root)
            handle = secrets.token_urlsafe(24)
            while handle in self._entries:
                handle = secrets.token_urlsafe(24)
            entry = _Entry(
                session_id=session_id,
                instance=instance,
                agent_id=agent_id,
                question=question,
                answer=answer,
                label=label,
                images=copied,
                expires_at=now + self._ttl,
                created_at=now,
            )
            self._entries[handle] = entry
            self._resident_bytes += size
            self._persist_entry_locked(root, handle, entry)
            return handle

    def list(
        self,
        session_id: str,
        instance: str,
        agent_id: str,
        *,
        include_metadata: bool = False,
    ) -> list[dict]:
        if not self._identity(session_id, instance, agent_id):
            return []
        with self._lock:
            now = self._clock()
            root = self._sync_root_locked(now)
            self._expire_locked(now, root)
            rows: list[dict] = []
            for handle, entry in self._entries.items():
                if (entry.session_id, entry.instance, entry.agent_id) != (
                    session_id,
                    instance,
                    agent_id,
                ):
                    continue
                item: dict[str, object] = {
                    "handle": handle,
                    "count": len(entry.images),
                    "question": entry.label,
                }
                if include_metadata:
                    persisted = root is not None
                    item["persisted"] = persisted
                    item["byte_size"] = sum(map(len, entry.images))
                    if persisted:
                        item["retained_until"] = datetime.fromtimestamp(
                            entry.expires_at, tz=UTC
                        ).isoformat()
                rows.append(item)
            return rows

    def _select(
        self,
        session_id: str,
        instance: str,
        agent_id: str,
        handles: list[str] | tuple[str, ...],
    ) -> list[_Entry]:
        if (
            not self._identity(session_id, instance, agent_id)
            or type(handles) not in (list, tuple)
            or not 1 <= len(handles) <= 8
            or any(type(handle) is not str for handle in handles)
            or len(set(handles)) != len(handles)
        ):
            raise ActiveImageUnavailable()
        with self._lock:
            now = self._clock()
            root = self._sync_root_locked(now)
            self._expire_locked(now, root)
            selected: list[_Entry] = []
            for handle in handles:
                entry = self._entries.get(handle)
                if (
                    entry is None
                    or (entry.session_id, entry.instance, entry.agent_id)
                    != (session_id, instance, agent_id)
                ):
                    raise ActiveImageUnavailable()
                selected.append(entry)
            if sum(len(entry.images) for entry in selected) > 8:
                raise ActiveImageUnavailable()
            return selected

    def resolve(
        self,
        session_id: str,
        instance: str,
        agent_id: str,
        handles: list[str] | tuple[str, ...],
    ) -> tuple[bytes, ...]:
        return tuple(
            image
            for entry in self._select(session_id, instance, agent_id, handles)
            for image in entry.images
        )

    def resolve_turns(
        self,
        session_id: str,
        instance: str,
        agent_id: str,
        handles: list[str] | tuple[str, ...],
    ) -> tuple[ActiveImageTurn, ...]:
        return tuple(
            ActiveImageTurn(entry.question, entry.answer, entry.images)
            for entry in self._select(session_id, instance, agent_id, handles)
        )

    def delete(self, session_id: str, instance: str, agent_id: str, handle: str) -> bool:
        if (
            not self._identity(session_id, instance, agent_id)
            or type(handle) is not str
            or not _HANDLE_RE.match(handle)
        ):
            return False
        with self._lock:
            now = self._clock()
            root = self._sync_root_locked(now)
            self._expire_locked(now, root)
            entry = self._entries.get(handle)
            if (
                entry is None
                or (entry.session_id, entry.instance, entry.agent_id)
                != (session_id, instance, agent_id)
            ):
                return False
            self._remove_locked(handle, root)
            return True

    def delete_for_agent(self, session_id: str, instance: str, agent_id: str) -> int:
        if not self._identity(session_id, instance, agent_id):
            return 0
        with self._lock:
            now = self._clock()
            root = self._sync_root_locked(now)
            self._expire_locked(now, root)
            deleted = 0
            for handle, entry in tuple(self._entries.items()):
                if (entry.session_id, entry.instance, entry.agent_id) == (
                    session_id,
                    instance,
                    agent_id,
                ):
                    self._remove_locked(handle, root)
                    deleted += 1
            return deleted

    def clear(self, session_id: str | None = None) -> None:
        with self._lock:
            now = self._clock()
            root = self._sync_root_locked(now)
            if session_id is None:
                handles = tuple(self._entries.keys())
                for handle in handles:
                    self._remove_locked(handle, root)
                self._instances.clear()
                self._persist_instances_locked(root)
                if root is not None and not _has_symlink(root) and root.is_dir():
                    for item in tuple(root.iterdir()):
                        with suppress(OSError):
                            if not item.is_symlink() and item.is_file():
                                item.unlink()
            else:
                for handle, entry in tuple(self._entries.items()):
                    if entry.session_id == session_id:
                        self._remove_locked(handle, root)
                if self._instances.pop(session_id, None) is not None:
                    self._persist_instances_locked(root)


def purge_expired_composer_vision(
    ttl_days: int = 0,
    *,
    root: Path | None = None,
    now: float | None = None,
) -> dict[str, object]:
    """Prune expired or TTL-aged durable composer-vision handles on disk.

    Refuses symlinked roots or children fail-closed without following links.
    """
    report: dict[str, object] = {"deleted": [], "failed": [], "ttl_days": ttl_days}
    base = Path(root) if root is not None else data_root()
    vision_dir = base / "composer_vision"
    if not vision_dir.exists() and not vision_dir.is_symlink():
        return report
    failed: list[dict[str, str]] = report["failed"]  # type: ignore[assignment]
    deleted: list[str] = report["deleted"]  # type: ignore[assignment]
    if _has_symlink(vision_dir) or not vision_dir.is_dir():
        failed.append({"root": "composer_vision", "reason": "unsafe_root"})
        return report

    for child in vision_dir.iterdir():
        if child.is_symlink():
            failed.append({"root": "composer_vision", "reason": "symlink_refused"})
            return report

    current = time.time() if now is None else float(now)
    cutoff = (current - ttl_days * 86400) if ttl_days > 0 else None
    live_handles: set[str] = set()

    for meta_file in sorted(vision_dir.glob("*.json")):
        if meta_file.name == _INSTANCES_FILENAME:
            continue
        handle = meta_file.stem
        if not _HANDLE_RE.match(handle):
            continue
        expired = False
        try:
            meta = json.loads(open_text(meta_file.read_text(encoding="utf-8")))
            expires_at = float(meta.get("expires_at", 0.0))
            created_at = float(meta.get("created_at", meta_file.stat().st_mtime))
            if expires_at <= current or (cutoff is not None and created_at < cutoff):
                expired = True
        except (OSError, ValueError, TypeError, AttributeError):
            expired = True
        if expired:
            _unlink_handle_files(vision_dir, handle)
            deleted.append(handle)
        else:
            live_handles.add(handle)

    for blob_file in sorted(vision_dir.glob("*.img")):
        stem_handle = blob_file.name.split(".", 1)[0]
        if stem_handle not in live_handles:
            with suppress(OSError):
                blob_file.unlink()
    return report
