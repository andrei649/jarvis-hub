"""H211 - the installed UI plugins, the packages they came from, and the cards that ask for one.

Below ``<data>/ui_plugins``: ``state.json`` and ``packages/<digest>/``. A file of a package is kept
under the sha256 of its bytes, so no name a stranger chose ever becomes a path on this machine.

1. a probe (:mod:`.sources`) keeps the bytes it read: *staged*, shown to the owner, run nowhere;
2. :func:`request_install` queues a ``ui_plugins.install`` card for one staged digest. The card lists
   every file with its sha256, what the plugin may read and ask, and what it replaces;
3. :func:`apply_approved` runs on a person's accept only. It installs those bytes, checked again,
   and refuses a card that was superseded, used, changed, or computed against another version.

What narrows is immediate: turning a plugin or one of its permissions off, and removing it.
"""

from __future__ import annotations

import contextlib
import difflib
import hashlib
import json
import logging
import os
import shutil
import tempfile
import time
from pathlib import Path
from typing import Any

from agents.core.extensions.store_lock import StoreLockError, locked_store

from .package import (
    ACTIONS,
    DIGEST,
    MANIFEST,
    MAX_FILE_BYTES,
    MAX_MANIFEST_BYTES,
    PLUGIN_ID,
    READS,
    TEXT_SUFFIXES,
    Package,
    PluginRefused,
    build,
    parse_manifest,
    shown,
    suffix,
)

logger = logging.getLogger("jarvis.ui_plugins")

APPROVAL_KIND = "ui_plugins.install"
MAX_INSTALLED = 32
#: Reviewed packages kept for an install that was not asked for yet.
MAX_STAGED = 8
#: Cards that may wait at once; the oldest one is given up for a new one.
MAX_PENDING = 20
MAX_REQUESTS = 60
#: A larger file is compared by its digest alone (a line diff of minified code takes minutes).
MAX_DIFF_BYTES = 64 * 1024
MAX_DIFF_LINES = 3000
_SWITCHES = {**READS, **ACTIONS}


def root() -> Path:
    from agents.core.paths import data_path

    return Path(data_path("ui_plugins"))


def _state_path() -> Path:
    return root() / "state.json"


def _packages() -> Path:
    return root() / "packages"


@contextlib.contextmanager
def _locked():
    try:
        with locked_store(_state_path()):
            yield
    except StoreLockError as exc:
        raise PluginRefused("store_unavailable") from exc


def _row_ok(ident: object, row: object) -> bool:
    return (isinstance(ident, str) and bool(PLUGIN_ID.fullmatch(ident)) and isinstance(row, dict)
            and isinstance(row.get("digest"), str) and bool(DIGEST.fullmatch(row["digest"]))
            and isinstance(row.get("enabled"), bool) and isinstance(row.get("off"), list)
            and isinstance(row.get("source"), dict))


def _read() -> dict:
    """The state. An unreadable file is an error, never an empty list: a write after it would lose
    what is installed. An installed row that does not hold up is left out, never trusted."""
    try:
        data = json.loads(_state_path().read_text(encoding="utf-8"))
    except FileNotFoundError:
        data = {"installed": {}, "requests": {}, "staged": {}}
    except (OSError, ValueError) as exc:
        raise PluginRefused("store_unavailable") from exc
    if not isinstance(data, dict) or not all(isinstance(data.get(k), dict) for k in ("installed", "requests", "staged")):
        raise PluginRefused("store_unavailable")
    data["installed"] = {k: row for k, row in data["installed"].items() if _row_ok(k, row)}
    return data


def _write_file(path: Path, data: bytes) -> None:
    fd, tmp = tempfile.mkstemp(prefix=".new-", dir=str(path.parent))
    try:
        with os.fdopen(fd, "wb") as out:
            out.write(data)
        os.replace(tmp, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise


def _write(data: dict) -> None:
    """Write the state, then drop every package that nothing in it names."""
    staged = sorted(data["staged"].items(), key=lambda item: item[1].get("at", 0), reverse=True)
    data["staged"] = dict(staged[:MAX_STAGED])
    body = {"format": "nerva-ui-plugins/1", **{k: data[k] for k in ("installed", "requests", "staged")}}
    try:
        _write_file(_state_path(), json.dumps(body, indent=1, sort_keys=True).encode("utf-8"))
    except OSError as exc:
        raise PluginRefused("store_unavailable") from exc
    kept = (set(data["staged"]) | {row["digest"] for row in data["installed"].values()}
            | {row["payload"]["package_sha256"] for row in data["requests"].values() if row.get("status") == "pending"})
    with contextlib.suppress(OSError):
        for folder in _packages().iterdir():
            if folder.name not in kept:
                shutil.rmtree(folder, ignore_errors=True)


# ── packages ────────────────────────────────────────────────────────────────────

def _name_of(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _read_kept(path: Path, limit: int) -> bytes:
    with path.open("rb") as held:
        data = held.read(limit + 1)
    if len(data) > limit:
        raise PluginRefused("package_changed")
    return data


def load(digest: str) -> Package:
    """The package kept under ``digest``, checked against it again."""
    if not DIGEST.fullmatch(digest):
        raise PluginRefused("not_found")
    folder = _packages() / digest
    try:
        raw = _read_kept(folder / "manifest", MAX_MANIFEST_BYTES)
        names = json.loads(_read_kept(folder / "names", MAX_MANIFEST_BYTES))
        files = {path: _read_kept(folder / names[path], MAX_FILE_BYTES) for path in parse_manifest(raw).paths
                 if DIGEST.fullmatch(names[path])}
        package = build(raw, files)
    except FileNotFoundError as exc:
        raise PluginRefused("not_found", "the hub no longer holds these files; review the plugin again") from exc
    except PluginRefused as exc:
        raise PluginRefused("package_changed", "the files kept for this plugin were changed on disk; it is not used") from exc
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise PluginRefused("package_changed", "the files kept for this plugin cannot be read; it is not used") from exc
    if package.digest != digest:
        raise PluginRefused("package_changed", "the files kept for this plugin were changed on disk; it is not used")
    return package


def _keep(package: Package) -> None:
    folder = _packages() / package.digest
    with contextlib.suppress(PluginRefused):
        load(package.digest)
        return
    _packages().mkdir(parents=True, exist_ok=True, mode=0o700)
    shutil.rmtree(folder, ignore_errors=True)
    fresh = Path(tempfile.mkdtemp(prefix=".new-", dir=str(_packages())))
    try:
        (fresh / "manifest").write_bytes(package.raw_manifest)
        for data in package.files.values():
            (fresh / _name_of(data)).write_bytes(data)
        names = {path: _name_of(data) for path, data in package.files.items()}
        (fresh / "names").write_bytes(json.dumps(names, sort_keys=True).encode("utf-8"))
        os.replace(fresh, folder)
    except BaseException:
        shutil.rmtree(fresh, ignore_errors=True)
        raise


def stage(package: Package, source: dict) -> dict:
    """Keep what a probe read, and answer with the review of it."""
    with _locked():
        data = _read()
        try:
            _keep(package)
        except OSError as exc:
            raise PluginRefused("store_unavailable") from exc
        data["staged"][package.digest] = {"source": source, "at": time.time()}
        _write(data)
    return review(package.digest)


# ── the review ──────────────────────────────────────────────────────────────────

def _diff(before: bytes | None, after: bytes | None) -> str | None:
    """The changed lines; None when a line diff would not help."""
    if any(side is not None and len(side) > MAX_DIFF_BYTES for side in (before, after)):
        return None
    old, new = (shown((side or b"").decode("utf-8", "replace"))[0].splitlines() for side in (before, after))
    if max(len(old), len(new)) > MAX_DIFF_LINES:
        return None
    return "\n".join(difflib.unified_diff(old, new, "installed", "this version", lineterm=""))


def _changes(package: Package, current: dict | None) -> dict | None:
    """What this version changes in the installed one."""
    if current is None:
        return None
    out = {"version": current.get("version"), "package_sha256": current["digest"],
           "same": current["digest"] == package.digest, "source": current["source"],
           "asks_more": sorted(set(package.manifest.reads + package.manifest.actions) - set(current.get("asks") or []))}
    try:
        old = load(current["digest"])
    except PluginRefused:
        return {**out, "readable": False}
    diffs = {path: _diff(old.files.get(path), package.files.get(path))
             for path in sorted(set(old.files) | set(package.files))
             if suffix(path) in TEXT_SUFFIXES and old.files.get(path) != package.files.get(path)}
    return {**out, "readable": True,
            "added": sorted(set(package.files) - set(old.files)), "removed": sorted(set(old.files) - set(package.files)),
            "changed": sorted(p for p in set(old.files) & set(package.files) if old.files[p] != package.files[p]),
            "diffs": diffs}


def _file_row(path: str, data: bytes) -> dict:
    row: dict[str, Any] = {"path": path, "sha256": _name_of(data), "bytes": len(data), "text": None, "notes": []}
    if path == MANIFEST or suffix(path) in TEXT_SUFFIXES:
        row["text"], row["notes"] = shown(data.decode("utf-8"))
    return row


def _source_of(data: dict, digest: str) -> dict:
    if digest in data["staged"]:
        return data["staged"][digest]["source"]
    for row in data["requests"].values():
        if row.get("status") == "pending" and row["payload"]["package_sha256"] == digest:
            return row["payload"]["source"]
    for row in data["installed"].values():
        if row["digest"] == digest:
            return row["source"]
    raise PluginRefused("not_found", "the hub no longer holds these files; review the plugin again")


def review(digest: str) -> dict:
    """Everything the owner reads before asking for the install, before signing its card, and later:
    each file in full."""
    data = _read()
    source, package = _source_of(data, digest), load(digest)
    manifest = package.manifest
    return {"package_sha256": digest, "id": manifest.id, "name": manifest.name, "version": manifest.version,
            "description": manifest.description, "source": source,
            "reads": [{"id": name, "what": READS[name]} for name in manifest.reads],
            "actions": [{"id": name, "what": ACTIONS[name]} for name in manifest.actions],
            "files": [_file_row(MANIFEST, package.raw_manifest),
                      *(_file_row(path, package.files[path]) for path in manifest.paths)],
            "installed": _changes(package, data["installed"].get(manifest.id))}


# ── the card ────────────────────────────────────────────────────────────────────

def source_line(source: dict) -> str:
    if source.get("kind") == "github":
        return f"https://github.com/{source['repo']}/tree/{source['commit']}" + (f"/{source['path']}" if source.get("path") else "")
    return f"the folder {source.get('folder')} on the hub's computer"


def _card(package: Package, source: dict, current: dict | None) -> tuple[dict, dict]:
    manifest = package.manifest
    files = [f"{MANIFEST} sha256 {_name_of(package.raw_manifest)}",
             *(f"{path} sha256 {_name_of(package.files[path])}" for path in manifest.paths)]
    payload = {"operation": APPROVAL_KIND, "plugin": manifest.id, "version": manifest.version,
               "package_sha256": package.digest, "source": source, "reads": list(manifest.reads),
               "actions": list(manifest.actions), "replaces_sha256": current["digest"] if current else ""}
    preview = {
        "action": f"Install the UI plugin {manifest.id} {manifest.version}, made by somebody else",
        "name_it_shows": manifest.name, "source": source_line(source), "package_sha256": package.digest, "files": files,
        "may_read": "; ".join(READS[name] for name in manifest.reads) or "nothing",
        "may_ask": "; ".join(ACTIONS[name] for name in manifest.actions) or "nothing",
        "replaces": f"version {current.get('version')} (sha256 {current['digest']})" if current else "nothing",
        "effect": ("its scripts run in a sealed frame on the UI plugins page when you open it there. They have no "
                   "access to the rest of the page, to the hub or to the internet. You can turn it off or remove it at any time."),
    }
    return payload, preview


def request_install(orch: Any, digest: str) -> dict:
    """Queue the card for one reviewed package: ``{"pending": task id, …}`` or :class:`PluginRefused`."""
    from agents.core.autonomy import irreversible

    with _locked():
        data = _read()
        held = data["staged"].get(digest)
        if held is None:
            raise PluginRefused("not_found", "review the plugin first; the hub installs only what it showed you")
        package = load(digest)
        ident, now = package.manifest.id, time.time()
        current = data["installed"].get(ident)
        if current is not None and current["digest"] == digest:
            raise PluginRefused("already_installed", "exactly these files are installed")
        if current is None and len(data["installed"]) >= MAX_INSTALLED:
            raise PluginRefused("too_many_plugins", f"at most {MAX_INSTALLED} plugins can be installed; remove one first")
        payload, preview = _card(package, held["source"], current)
        source = held["source"]
        where = f"{source['repo']} @{source['commit'][:12]}" if source.get("kind") == "github" else f"folder {source.get('folder')}"
        queued = irreversible.enqueue(orch, APPROVAL_KIND, title=f"Install UI plugin {ident} {package.manifest.version} from {where}",
                                      payload=payload, preview=preview)
        if "pending" not in queued:
            raise PluginRefused(str(queued.get("refused") or "approval_queue_unavailable"), str(queued.get("detail") or ""))
        waiting = sorted((row for row in data["requests"].values() if row.get("status") == "pending"),
                         key=lambda row: row.get("requested_at", 0))
        for row in waiting:
            if row["payload"]["plugin"] == ident:
                row["status"] = "superseded"
        for row in waiting[:max(0, len(waiting) - MAX_PENDING + 1)]:
            row["status"] = "superseded"
        data["requests"][str(queued["pending"])] = {"payload": payload, "status": "pending", "requested_at": now}
        newest = sorted(data["requests"].items(), key=lambda item: item[1].get("requested_at", 0), reverse=True)
        data["requests"] = dict(newest[:MAX_REQUESTS])
        _write(data)
    return {"pending": queued["pending"], "plugin": ident, "version": package.manifest.version, "package_sha256": digest}


async def apply_approved(task: Any, orch: Any) -> dict:
    """A person accepted the card (``irreversible.execute`` checked who decided): install exactly
    the package it names."""
    import asyncio

    decision = str(getattr(task, "decision", "") or "").strip().lower()
    if decision not in ("accept", "approve"):
        return {"status": "refused", "reason": "edit_not_supported"}
    try:
        done = await asyncio.to_thread(_apply, task)
    except PluginRefused as exc:
        return {"status": "refused", "reason": exc.code}
    if done["status"] == "ok":
        _audit(orch, done.pop("by"), "ui_plugin.install",
               f"UI plugin {done['plugin']} {done['version']} installed (task {getattr(task, 'id', None)})",
               {"plugin": done["plugin"], "version": done["version"], "package_sha256": done["package_sha256"]})
    return done


def _apply(task: Any) -> dict:
    payload = dict(getattr(task, "payload", {}) or {})
    with _locked():
        data = _read()
        row = data["requests"].get(str(getattr(task, "id", None)))
        if row is None:
            return {"status": "refused", "reason": "not_requested"}
        if row.get("status") != "pending":
            return {"status": "refused", "reason": "card_superseded" if row.get("status") == "superseded" else "already_applied"}
        expected = row["payload"]
        if any(payload.get(key) != value for key, value in expected.items()):
            return {"status": "refused", "reason": "payload_changed"}
        ident = expected["plugin"]
        current = data["installed"].get(ident)
        if (current["digest"] if current else "") != expected["replaces_sha256"]:
            # The card said what it replaces, and that is no longer what is installed.
            return {"status": "refused", "reason": "installed_plugin_moved"}
        package = load(expected["package_sha256"])
        manifest, by = package.manifest, str(getattr(task, "decided_by", "") or "owner")
        asks = [*manifest.reads, *manifest.actions]
        data["installed"][ident] = {
            "digest": package.digest, "name": manifest.name, "version": manifest.version, "description": manifest.description,
            "source": expected["source"], "asks": asks, "enabled": current["enabled"] if current else True,
            # A permission the owner took away stays away through an update.
            "off": [name for name in (current or {}).get("off", []) if name in asks],
            "approved_by": by, "approved_at": time.time()}
        row["status"] = "installed"
        data["staged"].pop(package.digest, None)
        _write(data)
    return {"status": "ok", "plugin": ident, "version": manifest.version, "package_sha256": package.digest, "by": by}


# ── what the owner does with an installed one ───────────────────────────────────

def installed(ident: str) -> dict:
    row = _read()["installed"].get(ident)
    if row is None:
        raise PluginRefused("not_installed")
    return row


def granted(row: dict, name: str) -> bool:
    return name in (row.get("asks") or []) and name not in row["off"] and name in _SWITCHES


def _public(ident: str, row: dict) -> dict:
    return {"id": ident, "name": row.get("name"), "version": row.get("version"), "description": row.get("description"),
            "package_sha256": row["digest"], "source": row["source"], "source_url": source_line(row["source"]),
            "enabled": row["enabled"], "approved_at": row.get("approved_at"),
            "permissions": [{"id": name, "what": _SWITCHES[name], "on": granted(row, name),
                             "kind": "read" if name in READS else "action"}
                            for name in row.get("asks") or [] if name in _SWITCHES]}


def listing(orch: Any) -> dict:
    from agents.core.autonomy import irreversible

    data = _read()
    waiting = {str(getattr(task, "id", "")) for task in irreversible.pending(orch, APPROVAL_KIND)}
    asked = {key: row["payload"] for key, row in sorted(data["requests"].items()) if row.get("status") == "pending"}
    return {"plugins": [_public(ident, row) for ident, row in sorted(data["installed"].items())],
            "waiting": [{"task_id": int(key), "plugin": card["plugin"], "version": card["version"],
                         "package_sha256": card["package_sha256"], "approved": key not in waiting}
                        for key, card in asked.items() if key in waiting or _approved(orch, key)]}


def _approved(orch: Any, task_id: str) -> bool:
    """Whether the owner accepted this card and the hub has yet to install it (its next round)."""
    get = getattr(getattr(getattr(orch, "autonomy", None), "queue", None), "get", None)
    task = get(int(task_id)) if callable(get) else None
    return str(getattr(task, "status", "")) in ("approved", "running")


def switch(orch: Any, ident: str, *, enabled: bool | None = None, permission: str = "", on: bool = False) -> dict:
    """Turn a plugin, or one permission the owner approved for it, on or off."""
    with _locked():
        data = _read()
        row = data["installed"].get(ident)
        if row is None:
            raise PluginRefused("not_installed")
        if permission:
            if permission not in (row.get("asks") or []) or permission not in _SWITCHES:
                raise PluginRefused("not_approved", "this version was not approved for that; only a new install can ask for it")
            row["off"] = [name for name in row["off"] if name != permission] + ([] if on else [permission])
        if enabled is not None:
            row["enabled"] = enabled
        _write(data)
    what = f"{permission} {'on' if on else 'off'}" if permission else ("on" if enabled else "off")
    _audit(orch, "owner", "ui_plugin.switch", f"UI plugin {ident}: {what}", {"plugin": ident, "permission": permission})
    return _public(ident, row)


def remove(orch: Any, ident: str) -> dict:
    """Remove a plugin, its files and its permissions. A card that waits for it stops counting."""
    with _locked():
        data = _read()
        row = data["installed"].pop(ident, None)
        if row is None:
            raise PluginRefused("not_installed")
        for asked in data["requests"].values():
            if asked.get("status") == "pending" and asked["payload"]["plugin"] == ident:
                asked["status"] = "superseded"
        data["staged"].pop(row["digest"], None)
        _write(data)
        left = (_packages() / row["digest"]).exists()
    _audit(orch, "owner", "ui_plugin.remove", f"UI plugin {ident} {row.get('version')} removed",
           {"plugin": ident, "package_sha256": row["digest"]})
    return {"removed": ident, "files_left": left}


def _audit(orch: Any, actor: str, action: str, why: str, metadata: dict) -> None:
    audit = getattr(orch, "intent_log", None)
    if callable(getattr(audit, "record", None)):
        try:
            audit.record(actor=actor, action=action, why=why, cause="ui_plugins", metadata=metadata)
        except Exception:  # noqa: BLE001 - a projection
            logger.warning("UI plugin intent projection failed", exc_info=True)


__all__ = ["APPROVAL_KIND", "MAX_PENDING", "MAX_STAGED", "apply_approved", "granted", "installed", "listing", "load",
           "remove", "request_install", "review", "root", "source_line", "stage", "switch"]
