"""media_director.py — ORIZONT 29 wave 1: the `present()` fabric (H29.1–H29.4).

The Nerva Media Director core: a device registry, a driver seam, content
resolvers, media-session state with interruption etiquette, and the governed
``present(content, target, mode, privacy, urgency, duration)`` capability —
registered on the O27 action plane as the kernel-mediated kind ``media.present``.

Design rules (repo discipline):

* **Default-off** — nothing constructs unless ``JARVIS_MEDIA_DIRECTOR`` is set;
  the router answers ``enabled: false`` honestly.
* **Drivers are host seams** — like H15's browser/desktop drivers, the real
  Chromecast/Spotify-Connect actuation is injectable; :class:`NullMediaDriver`
  is the default and *refuses honestly* instead of pretending to play.
* **Contract before enqueue** — ``MEDIA_PRESENT_CONTRACT`` validates every
  request (0.45 pattern) before the kernel sees it.
* **Verified, not asserted** — a present() only reports ``verified: true`` when
  the driver's own ``status()`` confirms the content is active on the target.
* **Rollback = restore** — the session snapshot taken before a present() is the
  machine-readable undo; ``restore()`` replays it through the same driver seam.
* Stores are bounded, atomically written and corrupt-safe (the 0.34/0.37 shape).
"""

from __future__ import annotations

import asyncio
import json
import logging
import math
import threading
import time
from collections.abc import Callable, Mapping
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Protocol
from urllib.parse import urlparse

from agents.core.automation_contracts import (
    ContractTemplate,
    contract_denial,
    field_present,
    one_of,
    predicate,
)
from agents.core.env_config import env_flag
from agents.core.paths import data_path
from agents.core.security.store_seal import open_text, seal_text

MEDIA_DIRECTOR_ENV = "JARVIS_MEDIA_DIRECTOR"

DEVICE_KINDS = frozenset({"chromecast", "spotify_connect", "browser_tab", "local", "speaker", "tv"})
CONTENT_TYPES = frozenset({"url", "local", "catalog", "query"})
MODES = frozenset({"play", "show", "announce"})
PRIVACY_LEVELS = frozenset({"ambient", "household", "private"})
URGENCIES = frozenset({"low", "normal", "high"})

_MAX_DEVICES = 200
_MAX_SESSIONS = 200
_MAX_STORE_BYTES = 1_000_000
_MAX_CONTENT_VALUE = 2_048
_MAX_QUERY_VALUE = 256
_MAX_CATALOG_CANDIDATES = 5
_MAX_POLICY_REASON = 256

logger = logging.getLogger(__name__)


def media_director_enabled() -> bool:
    return env_flag(MEDIA_DIRECTOR_ENV, default=False)


class MediaError(Exception):
    """Refused media operation (unknown device, unresolvable content, no driver)."""

    def __init__(self, reason: str, *, detail: dict | None = None) -> None:
        self.reason = str(reason)[:_MAX_POLICY_REASON]
        self.detail = dict(detail) if isinstance(detail, dict) else None
        super().__init__(self.reason)


# ── content resolution (pure; never fetches) ────────────────────────────────


def _catalog_target(item: dict) -> dict:
    value = item.get("path")
    if not isinstance(value, str) or not value.strip():
        raise MediaError("catalog_item_invalid")
    value = value.strip()
    ctype = "url" if urlparse(value).scheme.lower() in {"http", "https"} else "local"
    return {"type": ctype, "value": value}


def _candidate_metadata(items: list[dict]) -> list[dict]:
    candidates = []
    for item in items[:_MAX_CATALOG_CANDIDATES]:
        created_at = item.get("created_at")
        if isinstance(created_at, bool):
            created_at = 0.0
        try:
            created_at = float(created_at)
        except (OverflowError, TypeError, ValueError):
            created_at = 0.0
        if not math.isfinite(created_at):
            created_at = 0.0
        candidates.append(
            {
                "id": str(item.get("id", ""))[:64],
                "kind": str(item.get("kind", ""))[:32],
                "created_at": created_at,
            }
        )
    return candidates


def _canonical_navigation_preview(preview: Any) -> tuple[bool, str]:
    if not isinstance(preview, Mapping):
        return False, "governed browser preview is malformed"
    steps = preview.get("steps")
    if not isinstance(steps, list) or len(steps) != 1 or not isinstance(steps[0], Mapping):
        return False, "governed browser preview is malformed"
    step = steps[0]
    reason = step.get("reason")
    canonical = (
        type(step.get("i")) is int
        and step.get("i") == 0
        and step.get("action") == "navigate"
        and step.get("kind") == "read"
        and step.get("decision") == "run"
        and reason == ""
        and type(preview.get("blocked")) is int
        and preview.get("blocked") == 0
        and type(preview.get("needs_approval")) is int
        and preview.get("needs_approval") == 0
    )
    return canonical, str(reason or "governed browser preview is malformed")[:_MAX_POLICY_REASON]


def _normalized_content_reference(content: Any) -> tuple[str, str]:
    if not isinstance(content, dict):
        raise MediaError("content must be an object {type, value}")
    ctype = content.get("type")
    value = content.get("value")
    if ctype not in CONTENT_TYPES:
        raise MediaError(f"unsupported content type: {ctype!r}")
    if not isinstance(value, str) or not value.strip():
        raise MediaError("content value is required")
    value = value.strip()
    value_limit = _MAX_QUERY_VALUE if ctype == "query" else _MAX_CONTENT_VALUE
    if len(value) > value_limit:
        raise MediaError("content value exceeds its size limit")
    return ctype, value


def _resolve_catalog_reference(
    ctype: str,
    value: str,
    *,
    local_roots: tuple[Path, ...],
    catalog,
    browser,
) -> dict:
    if catalog is None:
        raise MediaError("media_catalog_disabled")
    if ctype == "catalog":
        item = catalog.get(value)
        if not isinstance(item, dict):
            raise MediaError("catalog_item_missing")
        provenance = "catalog"
    else:
        matches = catalog.search(value, limit=_MAX_CATALOG_CANDIDATES + 1)
        if not matches:
            raise MediaError("catalog_query_missing", detail={"candidates": []})
        if len(matches) != 1:
            raise MediaError(
                "catalog_query_ambiguous",
                detail={"candidates": _candidate_metadata(matches)},
            )
        item = matches[0]
        provenance = "catalog_query"
    return resolve_content(
        _catalog_target(item),
        local_roots=local_roots,
        catalog=catalog,
        browser=browser,
        _provenance=provenance,
        _catalog_id=str(item.get("id", ""))[:64],
    )


def _validated_url(value: str, browser) -> str:
    scheme = urlparse(value).scheme.lower()
    if scheme not in ("http", "https"):
        raise MediaError(f"refusing non-http(s) url scheme: {scheme!r}")
    try:
        preview = browser.preview([{"action": "navigate", "url": value}])
        allowed, policy_reason = _canonical_navigation_preview(preview)
    except Exception:
        allowed, policy_reason = False, "governed browser unavailable"
    if not allowed:
        raise MediaError("url_refused", detail={"policy_reason": policy_reason})
    return value


def _validated_local(value: str, local_roots: tuple[Path, ...]) -> str:
    if not local_roots:
        raise MediaError("no media.roots configured — local content is disabled")
    candidate = Path(value)
    if not candidate.is_absolute():
        raise MediaError("local content must be an absolute path")
    resolved = candidate.resolve()
    if not any(resolved.is_relative_to(root.resolve()) for root in local_roots):
        raise MediaError("local content escapes the configured media roots")
    if not resolved.is_file():
        raise MediaError("local content must be an existing regular file")
    return str(resolved)


def resolve_content(
    content: Any,
    *,
    local_roots: tuple[Path, ...] = (),
    catalog=None,
    browser=None,
    _provenance: str = "direct",
    _catalog_id: str = "",
) -> dict:
    """Validate + normalize a content reference. Resolution never fetches —
    it only proves the reference is a shape we are willing to hand to a device.

    ``local`` paths must live under an owner-configured root (no path escapes);
    ``url`` must be http(s). Anything else is refused with a reason, never guessed.
    """
    ctype, value = _normalized_content_reference(content)
    if ctype in {"catalog", "query"}:
        return _resolve_catalog_reference(
            ctype,
            value,
            local_roots=local_roots,
            catalog=catalog,
            browser=browser,
        )
    if ctype == "url":
        value = _validated_url(value, browser)
    else:
        value = _validated_local(value, local_roots)
    resolved_content = {"type": ctype, "value": value, "provenance": _provenance}
    if _catalog_id:
        resolved_content["catalog_id"] = _catalog_id
    return resolved_content


# ── devices ──────────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class MediaDevice:
    id: str
    name: str
    kind: str
    room: str = ""
    supports: tuple[str, ...] = ("play",)
    room_default: bool = False

    def __post_init__(self) -> None:
        if not all(isinstance(value, str) for value in (self.id, self.name, self.kind, self.room)):
            raise MediaError("device id, name, kind and room must be strings")
        if not self.id or not self.name:
            raise MediaError("device id and name are required")
        if len(self.id) > 64 or len(self.name) > 120 or len(self.room) > 64:
            raise MediaError("device identity fields exceed their size limits")
        if self.kind not in DEVICE_KINDS:
            raise MediaError(f"unsupported device kind: {self.kind!r}")
        if isinstance(self.supports, (str, bytes)) or not isinstance(
            self.supports, (tuple, list, frozenset)
        ):
            raise MediaError("device supports must be a collection")
        supports = tuple(self.supports)
        if not supports:
            raise MediaError("device must support at least one operation")
        if not all(isinstance(operation, str) for operation in supports):
            raise MediaError("device supports must contain operation strings")
        unsupported = sorted(set(supports) - MODES)
        if unsupported:
            raise MediaError(f"unsupported device operation: {unsupported[0]!r}")
        object.__setattr__(self, "supports", supports)
        if not isinstance(self.room_default, bool):
            raise MediaError("device room_default must be a boolean")


class _BoundedJsonStore:
    """Atomic, corrupt-safe JSON array persistence (the 0.34 store discipline)."""

    def __init__(self, path: Path | None, max_keep: int) -> None:
        self._path = path
        self._max_keep = max_keep
        self._lock = threading.Lock()

    def load(self) -> list[dict]:
        if self._path is None or not self._path.exists():
            return []
        try:
            if self._path.stat().st_size > _MAX_STORE_BYTES:
                return []
            raw = json.loads(open_text(self._path.read_text(encoding="utf-8")))
            return [item for item in raw if isinstance(item, dict)] if isinstance(raw, list) else []
        except (ValueError, OSError):
            return []  # corrupt/missing degrades to empty, never crashes

    def save(self, items: list[dict]) -> None:
        if self._path is None:
            return
        with self._lock:
            pruned = items[-self._max_keep :]
            self._path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self._path.with_suffix(".tmp")
            tmp.write_text(seal_text(json.dumps(pruned, ensure_ascii=False, indent=1)), encoding="utf-8")      # H495
            tmp.replace(self._path)


class DeviceRegistry:
    """The owner-curated inventory of output devices (H29.1).

    Discovery is a *seam*: ``discover(discoverers)`` merges whatever injectable
    callables report (a pychromecast/host scanner is owner-wired, never in-repo).
    """

    def __init__(self, path: Path | None = None) -> None:
        self._store = _BoundedJsonStore(path, _MAX_DEVICES)
        self._lock = threading.RLock()
        self._devices: dict[str, MediaDevice] = {}
        for item in self._store.load():
            try:
                device = MediaDevice(
                    **{k: (tuple(v) if k == "supports" else v) for k, v in item.items()}
                )
            except (MediaError, TypeError):
                continue
            self._devices[device.id] = device

    def register(self, device: MediaDevice) -> MediaDevice:
        with self._lock:
            if len(self._devices) >= _MAX_DEVICES and device.id not in self._devices:
                raise MediaError(f"device registry cap reached ({_MAX_DEVICES})")
            self._devices[device.id] = device
            self._persist()
            return device

    def remove(self, device_id: str) -> bool:
        with self._lock:
            removed = self._devices.pop(device_id, None) is not None
            if removed:
                self._persist()
            return removed

    def get(self, device_id: str) -> MediaDevice | None:
        with self._lock:
            return self._devices.get(device_id)

    def list(self) -> list[dict]:
        with self._lock:
            return [asdict(d) for d in sorted(self._devices.values(), key=lambda d: d.id)]

    def resolve_target(self, target: str) -> MediaDevice:
        """A target is a device id, or a room name (unique match required)."""
        with self._lock:
            device = self._devices.get(target)
            if device is not None:
                return device
            in_room = [d for d in self._devices.values() if d.room and d.room == target]
            if len(in_room) == 1:
                return in_room[0]
            if len(in_room) > 1:
                raise MediaError(
                    f"ambiguous target {target!r}: {len(in_room)} devices in that room"
                )
            raise MediaError(f"unknown target: {target!r}")

    def resolve_room_default(self, room: str, *, mode: str = "announce") -> MediaDevice:
        """Resolve a trusted room to one owner-curated default output device.

        The voice layer calls this pure registry lookup; it never receives a
        driver and therefore cannot actuate before the H29 action rail.
        """
        if not isinstance(room, str) or not room.strip() or len(room.strip()) > 64:
            raise MediaError("room_media_target_missing")
        if mode not in MODES:
            raise MediaError("unsupported_mode")
        normalized = room.strip()
        with self._lock:
            candidates = [
                device
                for device in self._devices.values()
                if device.room == normalized and mode in device.supports
            ]
            defaults = [device for device in candidates if device.room_default]
            if len(defaults) == 1:
                return defaults[0]
            if len(defaults) > 1 or len(candidates) > 1:
                raise MediaError("ambiguous_room_media_target")
            if len(candidates) == 1:
                return candidates[0]
            raise MediaError("room_media_target_missing")

    def discover(self, discoverers: list) -> int:
        """Merge devices reported by injectable discoverer callables. A broken
        discoverer is skipped (host seams must not take the registry down)."""
        added = 0
        for discoverer in discoverers:
            try:
                found = discoverer() or []
            except Exception:
                # A broken host-seam discoverer must not take the registry down.
                found = []
            for item in found:
                try:
                    device = item if isinstance(item, MediaDevice) else MediaDevice(**item)
                except (MediaError, TypeError):
                    continue
                if device.id not in self._devices:
                    try:
                        self.register(device)
                        added += 1
                    except MediaError:
                        # register() re-checks the device cap under the lock; a full
                        # registry must skip the extra device, not abort discovery.
                        continue
        return added

    def _persist(self) -> None:
        self._store.save(self.list())


# ── drivers (host seams) ─────────────────────────────────────────────────────


class MediaDriver(Protocol):  # pragma: no cover - protocol definition
    supports_duration: bool

    def play(
        self,
        device: MediaDevice,
        content: dict,
        *,
        duration_seconds: float | None = None,
    ) -> dict: ...
    def pause(self, device: MediaDevice) -> dict: ...
    def resume(self, device: MediaDevice) -> dict: ...
    def stop(self, device: MediaDevice) -> dict: ...
    def status(self, device: MediaDevice) -> dict: ...


class NullMediaDriver:
    """The default driver: refuses honestly. Real actuation (pychromecast,
    Spotify Connect, a kiosk tab) is an owner-wired host seam — mirroring the
    H15 Null browser/desktop drivers, governance is testable without hardware."""

    reason = "no media driver wired for this device (host seam — see NERVA_VISION §4-P5)"
    supports_duration = False

    def play(
        self,
        device: MediaDevice,
        content: dict,
        *,
        duration_seconds: float | None = None,
    ) -> dict:
        return {"ok": False, "state": "no_driver", "reason": self.reason}

    def pause(self, device: MediaDevice) -> dict:
        return {"ok": False, "state": "no_driver", "reason": self.reason}

    def resume(self, device: MediaDevice) -> dict:
        return {"ok": False, "state": "no_driver", "reason": self.reason}

    def stop(self, device: MediaDevice) -> dict:
        return {"ok": False, "state": "no_driver", "reason": self.reason}

    def status(self, device: MediaDevice) -> dict:
        return {"ok": False, "state": "no_driver", "reason": self.reason}


class LocalFileMediaDriver:
    """A8-iii reference driver for the ``local`` device kind: real, hermetic state.

    It proves the *governed rail* — session board, restore, duration verification,
    the ``verified`` chip — with a durable now-playing record under
    ``data_path("media")``, no hardware, no sockets, no subprocesses. Honest
    limits: it produces no sound or image (AIO-032/033 stay SKIP on it), but its
    state is real — ``status()`` flips to ``idle`` past the declared duration, so
    the duration/interrupt rails exercise a genuine transition, not a claim. The
    state path resolves lazily at call time so ``$JARVIS_HOME`` is honored
    (the ``settings_db`` discipline); ``path=None`` stays fully in-memory like
    ``DeviceRegistry``/``SessionBoard``.
    """

    supports_duration = True

    def __init__(self, *, path: Path | None | str = "auto", clock=time.time) -> None:
        self._path_spec = path
        self._clock = clock
        self._lock = threading.RLock()
        self._records: dict[str, dict] | None = None

    def _path(self) -> Path | None:
        if self._path_spec == "auto":
            from agents.core.paths import data_path

            return Path(data_path("media")) / "now_playing.json"
        return self._path_spec  # an explicit Path, or None for in-memory

    def _store(self) -> _BoundedJsonStore:
        return _BoundedJsonStore(self._path(), _MAX_DEVICES)

    def _load(self) -> dict[str, dict]:
        if self._records is None:
            self._records = {
                str(item.get("device_id")): item
                for item in self._store().load()
                if item.get("device_id")
            }
        return self._records

    def _save(self) -> None:
        self._store().save(list(self._load().values()))

    def _record(self, device: MediaDevice) -> dict | None:
        record = self._load().get(device.id)
        if record is None:
            return None
        expires_at = record.get("expires_at")
        if isinstance(expires_at, (int, float)) and float(self._clock()) >= float(expires_at):
            self._load().pop(device.id, None)  # the declared duration elapsed → idle
            self._save()
            return None
        return record

    def play(
        self,
        device: MediaDevice,
        content: dict,
        *,
        duration_seconds: float | None = None,
    ) -> dict:
        if not isinstance(content, Mapping) or not content.get("value"):
            return {"ok": False, "state": "error", "reason": "invalid_content"}
        try:
            with self._lock:
                now = float(self._clock())
                self._load()[device.id] = {
                    "device_id": device.id,
                    "content": dict(content),
                    "state": "playing",
                    "started_at": now,
                    "duration_seconds": duration_seconds,
                    "expires_at": (now + float(duration_seconds)) if duration_seconds else None,
                }
                self._save()
        except OSError:
            return {"ok": False, "state": "error", "reason": "media_state_unwritable"}
        return {"ok": True, "state": "playing"}

    def pause(self, device: MediaDevice) -> dict:
        return self._flip(device, "paused")

    def resume(self, device: MediaDevice) -> dict:
        return self._flip(device, "playing")

    def _flip(self, device: MediaDevice, state: str) -> dict:
        with self._lock:
            record = self._record(device)
            if record is None:
                return {"ok": False, "state": "idle", "reason": "nothing_playing"}
            record["state"] = state
            try:
                self._save()
            except OSError:
                return {"ok": False, "state": "error", "reason": "media_state_unwritable"}
        return {"ok": True, "state": state}

    def stop(self, device: MediaDevice) -> dict:
        try:
            with self._lock:
                self._load().pop(device.id, None)
                self._save()
        except OSError:
            return {"ok": False, "state": "error", "reason": "media_state_unwritable"}
        return {"ok": True, "state": "idle"}

    def status(self, device: MediaDevice) -> dict:
        with self._lock:
            record = self._record(device)
        if record is None:
            return {"ok": True, "state": "idle", "content": {}}
        payload = {
            "ok": True,
            "state": str(record.get("state", "playing")),
            "content": dict(record.get("content") or {}),
        }
        if record.get("duration_seconds") is not None:
            payload["duration_seconds"] = record["duration_seconds"]
        return payload


# The name → constructor table for JARVIS_MEDIA_DRIVERS. Kinds bind to the
# EXISTING DEVICE_KINDS vocabulary (the HUD/mobile pickers pin it) — the
# reference driver serves the `local` kind under the config name `local_file`.
def _browser_tab() -> MediaDriver:
    from agents.core.media_screens import BrowserTabDriver

    return BrowserTabDriver()


BUILTIN_MEDIA_DRIVERS: dict[str, tuple[str, Callable[[], MediaDriver]]] = {
    "local_file": ("local", LocalFileMediaDriver),
    "browser_tab": ("browser_tab", _browser_tab),          # H535: a paired browser page (media_screens)
}


def build_drivers(spec: str) -> dict[str, MediaDriver]:
    """Resolve a comma-separated driver spec to a ``{device_kind: driver}`` map.

    Whole-list fail-closed like the sibling media env knobs: one unknown name
    (or a duplicate kind) returns ``{}``, keeping the default-off invariant the
    hermetic reality pack depends on."""
    raw = (spec or "").strip()
    if not raw:
        return {}
    drivers: dict[str, MediaDriver] = {}
    for item in raw.split(","):
        name = item.strip().lower()
        entry = BUILTIN_MEDIA_DRIVERS.get(name)
        if not name or entry is None or entry[0] in drivers:
            return {}
        kind, factory = entry
        drivers[kind] = factory()
    return drivers


# ── the present() contract (0.45 discipline: validate before the kernel) ────

MEDIA_PRESENT_CONTRACT = ContractTemplate(
    kind="media.present",
    constraints=(
        field_present("content", "target"),
        one_of("mode", MODES),
        one_of("privacy", PRIVACY_LEVELS),
        one_of("urgency", URGENCIES),
        predicate(
            "bounded_duration",
            lambda view, _now: (
                view.get("duration_seconds") is None
                or (
                    isinstance(view.get("duration_seconds"), (int, float))
                    and not isinstance(view.get("duration_seconds"), bool)
                    and 0 < float(view["duration_seconds"]) <= 24 * 3600
                )
            ),
            reason="duration_out_of_bounds",
        ),
    ),
)


# ── session state + interruption etiquette (H29.4) ──────────────────────────


@dataclass
class MediaSession:
    device_id: str
    content: dict
    mode: str
    privacy: str
    started_at: float
    duration_seconds: float | None = None
    state: str = "playing"
    previous: dict | None = None  # snapshot for the restore() rollback
    #: How far a sound or film had got when something else cut into it, when the device said so.
    position_seconds: float | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.device_id, str) or not self.device_id or len(self.device_id) > 64:
            raise MediaError("session device_id is invalid")
        if not isinstance(self.content, dict):
            raise MediaError("session content is invalid")
        if self.content.get("type") not in CONTENT_TYPES or not isinstance(
            self.content.get("value"), str
        ):
            raise MediaError("session content is invalid")
        if self.mode not in MODES or self.privacy not in PRIVACY_LEVELS:
            raise MediaError("session mode or privacy is invalid")
        if (
            isinstance(self.started_at, bool)
            or not isinstance(self.started_at, (int, float))
            or not math.isfinite(float(self.started_at))
        ):
            raise MediaError("session started_at is invalid")
        if self.duration_seconds is not None and (
            isinstance(self.duration_seconds, bool)
            or not isinstance(self.duration_seconds, (int, float))
            or not math.isfinite(float(self.duration_seconds))
            or not 0 < float(self.duration_seconds) <= 24 * 3600
        ):
            raise MediaError("session duration_seconds is invalid")
        if self.position_seconds is not None and (
            isinstance(self.position_seconds, bool)
            or not isinstance(self.position_seconds, (int, float))
            or not math.isfinite(float(self.position_seconds))
            or float(self.position_seconds) < 0
        ):
            raise MediaError("session position_seconds is invalid")
        if self.state not in {"playing", "paused", "idle"}:
            raise MediaError("session state is invalid")
        if self.previous is not None and not isinstance(self.previous, dict):
            raise MediaError("session previous snapshot is invalid")

    def to_dict(self) -> dict:
        return asdict(self)


class SessionBoard:
    """What is playing where — the state `may_interrupt` reasons over."""

    def __init__(self, path: Path | None = None) -> None:
        self._store = _BoundedJsonStore(path, _MAX_SESSIONS)
        self._lock = threading.RLock()
        self._sessions: dict[str, MediaSession] = {}
        for item in self._store.load():
            try:
                session = MediaSession(**item)
            except (MediaError, TypeError):
                continue
            self._sessions[session.device_id] = session

    def get(self, device_id: str) -> MediaSession | None:
        with self._lock:
            return self._sessions.get(device_id)

    def set(self, session: MediaSession) -> None:
        with self._lock:
            self._sessions[session.device_id] = session
            self._persist()

    def clear(self, device_id: str) -> None:
        with self._lock:
            if self._sessions.pop(device_id, None) is not None:
                self._persist()

    def list(self) -> list[dict]:
        with self._lock:
            return [s.to_dict() for s in sorted(self._sessions.values(), key=lambda s: s.device_id)]

    def _persist(self) -> None:
        self._store.save(self.list())


def holds_device(session: MediaSession | None) -> bool:
    """Whether *session* is media the etiquette protects on its device.

    Playing or paused media holds the device. An ``announce`` never does: it is a
    one-shot notice, over once said, so the board's record of it is not something
    the owner is watching or listening to (H313 — otherwise every announcement
    would lock its speaker against the next one until a manual restore)."""
    return (
        session is not None
        and session.state in ("playing", "paused")
        and session.mode != "announce"
    )


def may_interrupt(session: MediaSession | None, *, urgency: str) -> bool:
    """Media etiquette (MOONSHOT §5.4 in the living room): an active playback
    session is only interrupted by a *high*-urgency present; everything else
    must pick another device or wait. No session, or only a finished-by-nature
    announcement → free."""
    if not holds_device(session):
        return True
    return urgency == "high"


# ── the director ─────────────────────────────────────────────────────────────


#: A restored item counts as back in its place this many seconds before and after where it was cut.
_POSITION_BEFORE, _POSITION_AFTER = 1.5, 10.0


def _verdict(verified: bool) -> dict:
    return {"verified": verified,
            "verification": "driver-status-match" if verified else "unverified-driver-status"}


class MediaDirector:
    """The `present()` capability owner (H29.2), bound to the O27 action plane.

    ``KIND`` enrolls it in the action-auth registry enumeration; the kernel
    mediates every present through ``CapabilityActionAPI`` (facade mediation).
    """

    KIND = "media.present"
    RESTORE_KIND = "media.restore"
    #: The target that means the room the owner is in.
    PRESENCE_TARGET = "presence:auto"

    def __init__(
        self,
        *,
        registry: DeviceRegistry | None = None,
        sessions: SessionBoard | None = None,
        drivers: dict[str, MediaDriver] | None = None,
        local_roots: tuple[Path, ...] = (),
        catalog=None,
        browser=None,
        clock=None,
        presence=None,
        presence_room: str = "",
        spoken_room: Callable[[], str] | None = None,
    ) -> None:
        self.registry = (
            registry
            if registry is not None
            else DeviceRegistry(data_path("media") / "devices.json")
        )
        self.sessions = (
            sessions if sessions is not None else SessionBoard(data_path("media") / "sessions.json")
        )
        self._drivers = drivers or {}
        self._null = NullMediaDriver()
        self._local_roots = local_roots
        self._catalog = catalog
        self._browser = browser
        self._clock = clock or time.time
        # A8-ii: `presence` is a lazy zero-arg callable returning the owner
        # presence store (or None) — lazy because the route-owned director is
        # built before the orchestrator may exist. `presence_room` is the
        # owner's configured desk room; blank keeps presence:auto default-off.
        self._presence = presence
        #: One present or restore of a device at a time: the driver may wait for the device's answer.
        self._device_locks: dict[str, threading.Lock] = {}
        self._locks_guard = threading.Lock()
        self._presence_room = str(presence_room or "").strip()
        # H534: the room somebody asked Nerva something in a moment ago (voice/room_voice.py).
        self._spoken_room = spoken_room

    @property
    def local_roots(self) -> tuple[Path, ...]:
        """The owner-configured roots ``local`` content must live under (read-only)."""
        return tuple(self._local_roots)

    @property
    def driver_kinds(self) -> frozenset[str]:
        """The device kinds something here can drive."""
        return frozenset(self._drivers)

    @property
    def presence_room(self) -> str:
        """The room ``presence:auto`` resolves to: the one somebody spoke in a moment ago, else the
        one the owner configured; blank = neither."""
        return self._room_spoken_in() or self._presence_room

    def _room_spoken_in(self) -> str:
        """H534 — that room, as the device registry writes its name."""
        try:
            spoken = str(self._spoken_room() if callable(self._spoken_room) else "").strip()
        except Exception:
            logger.warning("the room somebody spoke in could not be read")
            return ""
        return next((row["room"] for row in self.registry.list() if row["room"].casefold() == spoken.casefold()),
                    spoken) if spoken else ""

    def driver_for(self, device: MediaDevice) -> MediaDriver:
        return self._drivers.get(device.kind, self._null)

    def _resolve_presence_target(self, mode: str) -> MediaDevice:
        """``presence:auto`` → the owner's room default, on a FRESH present signal.

        The owner-presence store (H34.2) supplies the temporal gate only — it
        deliberately carries no room. The spatial half is the owner-configured
        presence room; both must hold or the refusal is ``presence_unknown``
        (a guess about where the owner is would be a lie). Room-level refusals
        (``room_media_target_missing``/``ambiguous_room_media_target``) pass
        through from resolve_room_default unchanged.

        A room somebody spoke in through a paired satellite a moment ago (H534) needs no such
        signal: the voice was there. It comes before the configured room.
        """
        spoken = self._room_spoken_in()
        if spoken:
            return self.registry.resolve_room_default(spoken, mode=mode)
        room = self._presence_room
        try:
            store = self._presence() if callable(self._presence) else self._presence
        except Exception:
            store = None
        if store is None or not room:
            raise MediaError("presence_unknown")
        try:
            snapshot = store.snapshot()
        except Exception:
            raise MediaError("presence_unknown") from None
        if getattr(snapshot, "stale", True) or getattr(snapshot, "state", "") != "present":
            raise MediaError("presence_unknown")
        return self.registry.resolve_room_default(room, mode=mode)

    @staticmethod
    def _supports_duration(driver: MediaDriver) -> bool:
        try:
            return driver.supports_duration is True
        except Exception:
            return False

    @staticmethod
    def _supports_position(driver: MediaDriver) -> bool:
        try:
            return getattr(driver, "supports_position", False) is True
        except Exception:
            return False

    def _device_lock(self, device_id: str) -> threading.Lock:
        with self._locks_guard:
            return self._device_locks.setdefault(device_id, threading.Lock())

    def _is_over(self, device: MediaDevice) -> bool:
        """Whether the device itself says that nothing plays there any more: the song ended, or
        its time was up. A device that does not answer, or whose driver cannot ask it, keeps what
        the board says of it."""
        driver = self.driver_for(device)
        return self._supports_position(driver) and self._is_silent(driver, device)

    def _is_silent(self, driver: MediaDriver, device: MediaDevice) -> bool:
        status = self._drive(driver, "status", device) or {}
        return bool(status.get("ok")) and status.get("state") in ("idle", "finished")

    def _unplayable(self, device: MediaDevice, content: dict) -> str | None:
        """The driver's own reason why *content* cannot play on the device now, when it knows one."""
        ask = getattr(self.driver_for(device), "refusal", None)
        try:
            reason = ask(device, content) if callable(ask) else None
        except Exception:
            logger.warning("media driver could not be asked: kind=%s device=%s", device.kind, device.id)
            return None
        return reason if isinstance(reason, str) and reason else None

    @staticmethod
    def _drive(
        driver: MediaDriver,
        operation: str,
        device: MediaDevice,
        *args,
        **kwargs,
    ) -> dict | None:
        """Call an untrusted host seam without leaking transport details.

        ``None`` means the driver raised or returned a malformed response.  Callers
        decide whether that is a refused actuation or an unverified status probe.
        """
        try:
            outcome = getattr(driver, operation)(device, *args, **kwargs)
        except Exception:
            logger.warning(
                "media driver operation failed: operation=%s kind=%s device=%s",
                operation,
                device.kind,
                device.id,
            )
            return None
        if not isinstance(outcome, dict):
            logger.warning(
                "media driver returned invalid outcome: operation=%s kind=%s device=%s",
                operation,
                device.kind,
                device.id,
            )
            return None
        return outcome

    @staticmethod
    def _consume_interrupt_budget(current, urgency: str, interrupt_budget) -> str | None:
        # Cutting into an announcement interrupts nothing of the owner's: no spend.
        if not holds_device(current) or urgency != "high":
            return None
        try:
            consume = getattr(interrupt_budget, "consume", None)
        except Exception:
            logger.warning("media interrupt budget is unavailable")
            return "interrupt_budget_unavailable"
        if not callable(consume):
            return "interrupt_budget_unavailable"
        try:
            allowed = consume()
        except Exception:
            logger.warning("media interrupt budget is unavailable")
            return "interrupt_budget_unavailable"
        if allowed is False:
            return "interrupt_budget_exhausted"
        if allowed is not True:
            return "interrupt_budget_unavailable"
        return None

    def _play(
        self,
        driver: MediaDriver,
        device: MediaDevice,
        content: dict,
        duration,
        position=None,
    ) -> dict | None:
        options = {} if duration is None else {"duration_seconds": float(duration)}
        if position and self._supports_position(driver):
            options["position_seconds"] = float(position)
        return self._drive(driver, "play", device, content, **options)

    @staticmethod
    def _duration_verified(status: dict, duration) -> bool:
        if duration is None:
            return True
        reported = status.get("duration_seconds")
        return bool(
            isinstance(reported, (int, float))
            and not isinstance(reported, bool)
            and math.isfinite(float(reported))
            and float(reported) == float(duration)
        )

    def _verified(self, driver: MediaDriver, device: MediaDevice, content: dict, duration, position=None) -> bool:
        """Whether the device itself says that it plays *content* (or has already played it to its
        end), for the time asked, and from *position* on."""
        status = self._drive(driver, "status", device) or {}
        shown = status.get("content")
        if not (status.get("ok") and status.get("state") in ("playing", "finished")
                and isinstance(shown, Mapping) and shown.get("value") == content["value"]
                and self._duration_verified(status, duration)):
            return False
        if not position or status["state"] == "finished":
            return True
        reached = status.get("position_seconds")
        return (isinstance(reached, (int, float)) and not isinstance(reached, bool)
                and position - _POSITION_BEFORE <= reached <= position + _POSITION_AFTER)

    def _checked_present(self, payload: dict) -> dict | tuple[dict, MediaDevice]:
        """Contract → resolve → mode → etiquette → duration: the refusal, or the resolved
        content and the device a present of *payload* would use now. Drives nothing."""
        denial = contract_denial(MEDIA_PRESENT_CONTRACT.evaluate(payload))
        if denial is not None:
            return {"ok": False, "reason": denial}
        try:
            content = resolve_content(
                payload["content"],
                local_roots=self._local_roots,
                catalog=self._catalog,
                browser=self._browser,
            )
            target = str(payload["target"])
            # A8-ii: the sentinel is branched BEFORE resolve_target so a
            # registered device id can never shadow it; every other target
            # string resolves exactly as before.
            if target == self.PRESENCE_TARGET:
                device = self._resolve_presence_target(str(payload.get("mode", "play")))
            else:
                device = self.registry.resolve_target(target)
        except MediaError as exc:
            refusal = {"ok": False, "reason": exc.reason}
            if exc.detail is not None:
                refusal["detail"] = exc.detail
            return refusal

        mode = payload.get("mode", "play")
        if mode not in device.supports:
            return {"ok": False, "reason": "unsupported_mode"}

        urgency = payload.get("urgency", "normal")
        current = self.sessions.get(device.id)
        if not may_interrupt(current, urgency=urgency) and not self._is_over(device):
            return {
                "ok": False,
                "reason": "session_etiquette",
                "detail": f"{device.id} is {current.state} and urgency={urgency} does not "
                "override an active session (only high does)",
            }

        if payload.get("duration_seconds") is not None and not self._supports_duration(
            self.driver_for(device)
        ):
            return {"ok": False, "reason": "duration_unsupported"}
        unplayable = self._unplayable(device, content)
        if unplayable is not None:
            return {"ok": False, "reason": unplayable}
        return content, device

    def _no_driver(self, device: MediaDevice) -> dict | None:
        """The null driver's refusal, for a device nothing here can drive."""
        driver = self.driver_for(device)
        return driver.status(device) if isinstance(driver, NullMediaDriver) else None

    @staticmethod
    def _device_card(device: MediaDevice) -> dict:
        return {"id": device.id, "name": device.name, "kind": device.kind, "room": device.room}

    def plan_present(self, payload: dict) -> dict:
        """What a present of *payload* would do now, for the person asked to approve it:
        ``{ok: True, content, device}``, or the refusal it would meet. Drives nothing."""
        checked = self._checked_present(payload)
        if isinstance(checked, dict):
            return checked
        content, device = checked
        return self._no_driver(device) or {
            "ok": True, "content": content, "device": self._device_card(device)}

    def plan_restore(self, device_id: str) -> dict:
        """What a restore would do now: ``{ok: True, device, session, back_to}`` (``back_to``
        is None when it stops the device), or the refusal it would meet. Drives nothing."""
        checked = self._checked_restore(device_id)
        if isinstance(checked, dict):
            return checked
        device, session, previous = checked

        def known(found: MediaSession) -> dict:
            return {"content": {key: found.content[key] for key in ("type", "value")},
                    "privacy": found.privacy, "started_at": found.started_at}

        return self._no_driver(device) or {
            "ok": True, "device": self._device_card(device), "session": known(session),
            "back_to": known(previous) if previous is not None else None}

    def present(self, payload: dict, *, interrupt_budget=None) -> dict:
        """Contract → resolve → etiquette → drive → verify → record.

        Never raises for a refusable reason — returns ``{ok: False, reason}`` so
        the facade/approval card carries an honest denial instead of a traceback.
        """
        checked = self._checked_present(payload)
        if isinstance(checked, dict):
            return checked
        with self._device_lock(checked[1].id):
            again = self._checked_present(payload)          # another present may have been first
            if isinstance(again, dict):
                return again
            if again[1].id != checked[1].id:
                return {"ok": False, "reason": "target_changed"}
            return self._present(payload, *again, interrupt_budget)

    def _present(self, payload: dict, content: dict, device: MediaDevice, interrupt_budget) -> dict:
        mode = payload.get("mode", "play")
        urgency = payload.get("urgency", "normal")
        current = self.sessions.get(device.id)
        driver = self.driver_for(device)
        duration = payload.get("duration_seconds")
        if holds_device(current) and self._is_over(device):
            current = None                                  # it ended by itself: nothing to cut into

        budget_refusal = self._consume_interrupt_budget(current, urgency, interrupt_budget)
        if budget_refusal is not None:
            return {"ok": False, "reason": budget_refusal}

        if current is not None and current.mode == "announce":
            # An announcement is never the restore point: whatever it cut into
            # stays the snapshot, so restore brings back the owner's media rather
            # than replaying a notice (whose clip may already be gone).
            previous = dict(current.previous) if current.previous is not None else None
        else:
            previous = current.to_dict() if current else None
            if previous is not None and self._supports_position(driver):
                before = self._drive(driver, "status", device) or {}
                if (before.get("ok") and isinstance(before.get("content"), Mapping)
                        and before["content"].get("value") == previous["content"]["value"]):
                    previous["position_seconds"] = before.get("position_seconds")
        if previous is not None:
            previous["previous"] = None
        outcome = self._play(driver, device, content, duration)
        if outcome is None:
            return {"ok": False, "reason": "driver_error", "state": "unavailable"}
        if not outcome.get("ok"):
            return {
                "ok": False,
                "reason": outcome.get("reason", "driver_refused"),
                "state": outcome.get("state"),
            }

        verified = self._verified(driver, device, content, duration)
        self.sessions.set(
            MediaSession(
                device_id=device.id,
                content=content,
                mode=mode,
                privacy=payload.get("privacy", "household"),
                started_at=float(self._clock()),
                duration_seconds=float(duration) if duration is not None else None,
                state="playing",
                previous=previous,
            )
        )
        return {
            "ok": True,
            "device": device.id,
            "content": content,
            **_verdict(verified),
        }

    def live(self, device_id: str) -> dict | None:
        """What the device says of itself now, ``{state, reason?, position_seconds?}``, when its
        driver asks the device; never what plays. None for any other driver."""
        device = self.registry.get(device_id)
        if device is None or not self._supports_position(self.driver_for(device)):
            return None
        status = self._drive(self.driver_for(device), "status", device) or {"state": "unreachable"}
        return {name: status[name] for name in ("state", "reason", "position_seconds") if name in status}

    def _checked_restore(
        self, device_id: str
    ) -> dict | tuple[MediaDevice, MediaSession, MediaSession | None]:
        """The refusal, or the device, its session and the snapshot a restore would replay
        (None: it stops the device). Drives nothing."""
        session = self.sessions.get(device_id)
        if session is None:
            return {"ok": False, "reason": f"no session on {device_id!r}"}
        device = self.registry.get(device_id)
        if device is None:
            return {"ok": False, "reason": f"unknown device: {device_id!r}"}
        if session.previous is None:
            return device, session, None
        try:
            previous = MediaSession(**session.previous)
        except (MediaError, TypeError):
            return {"ok": False, "reason": "corrupt_session_snapshot"}
        if previous.duration_seconds is not None and not self._supports_duration(
            self.driver_for(device)
        ):
            return {"ok": False, "reason": "duration_unsupported"}
        return device, session, previous

    def restore(self, device_id: str) -> dict:
        """The machine-readable rollback: replay the pre-present snapshot, from where it was cut
        when the device can. ``verified`` is the device's own word, as for :meth:`present`."""
        with self._device_lock(str(device_id)):
            checked = self._checked_restore(device_id)
            return checked if isinstance(checked, dict) else self._restore(*checked)

    def _restore(self, device: MediaDevice, _session: MediaSession, previous: MediaSession | None) -> dict:
        device_id = device.id
        driver = self.driver_for(device)
        if previous is None:
            outcome = self._drive(driver, "stop", device)
            if outcome is None:
                return {"ok": False, "reason": "driver_error"}
            if not outcome.get("ok"):
                return {"ok": False, "restored": "idle", "reason": outcome.get("reason", "")}
            self.sessions.clear(device_id)
            return {"ok": True, "restored": "idle", "reason": outcome.get("reason", ""),
                    **_verdict(self._is_silent(driver, device))}
        outcome = self._play(driver, device, previous.content, previous.duration_seconds, previous.position_seconds)
        if outcome is None:
            return {"ok": False, "reason": "driver_error"}
        if outcome.get("ok"):
            self.sessions.set(previous)
            position = previous.position_seconds if self._supports_position(driver) else None
            return {"ok": True, "restored": "previous_session", **_verdict(
                self._verified(driver, device, previous.content, previous.duration_seconds, position))}
        return {"ok": False, "reason": outcome.get("reason", "driver_refused")}

    # ── O27 facade binding ───────────────────────────────────────────────────

    async def handle_perform(self, payload: dict, ctx, *, interrupt_budget=None) -> dict:
        """The ``action:media.present`` handler for ``CapabilityActionAPI``. In a thread: a driver
        may wait for the device, whose answer comes in over the event loop."""
        return await asyncio.to_thread(self.present, dict(payload), interrupt_budget=interrupt_budget)

    async def handle_restore(self, payload: dict, ctx) -> dict:
        """The separately mediated ``action:media.restore`` handler."""
        return await asyncio.to_thread(self.restore, str(payload["device_id"]))


def register_media_capability(api, director: MediaDirector, *, interrupt_budget=None):
    """Bind present + restore onto the unified action facade (kernel-mediated)."""

    def handle_perform(payload, ctx):
        return director.handle_perform(payload, ctx, interrupt_budget=interrupt_budget)

    api.register(f"action:{MediaDirector.KIND}", handle_perform)
    return api.register(f"action:{MediaDirector.RESTORE_KIND}", director.handle_restore)
