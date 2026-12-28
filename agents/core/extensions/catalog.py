"""H356: the owner's sources of extensions, each a Git repository at one exact commit.

Nerva ships no index of its own and trusts none. A source is a repository that the owner named: the
hub reads which extensions it holds at a commit, and an approval card (``extensions.source_add``,
irreversible tier) lists them. Only a person's yes puts the source on the list, and then for that
commit alone. What it holds can be searched without a network from then on, because a commit does not
change. To move a source to a newer commit is a card again, which names what is new, moved and gone.

**Indexed is not audited.** A source says what somebody published, not that anybody checked it, and
every list says so. Being listed grants nothing: an extension out of a source is reviewed, carded,
signed, agreed to and activated like one from an address (:mod:`.git_source`), and its provenance
names the source, the address and the commit.
"""

from __future__ import annotations

import asyncio
import contextlib
import difflib
import hashlib
import json
import logging
import os
import re
import tempfile
import time
from pathlib import Path
from typing import Any

from .git_read import COMMIT, Ask, GitRefused, Snapshot
from .git_source import Address, open_repository, three_files, valid_path, valid_ref
from .manifest import _NAME, _VERSION, MAX_MANIFEST_BYTES, ManifestError, parse_manifest
from .store_lock import StoreLockError, locked_store
from .submission import DESCRIPTOR_FILE, SubmissionError, _audit, _descriptor_object

logger = logging.getLogger("jarvis.extensions.catalog")

APPROVAL_KIND = "extensions.source_add"
NOTICE = "Indexed is not audited: a source says what somebody published, not that anybody checked it."
MAX_SOURCES = 32
MAX_ENTRIES = 100
MAX_STORE_BYTES = 16 * 1024 * 1024
SOURCE_NAME = re.compile(r"[a-z0-9][a-z0-9-]{0,39}")
_LISTS = ("capabilities", "tools", "commands", "events")


class SourceRefused(ValueError):
    def __init__(self, reason: str, detail: str):
        super().__init__(reason)
        self.reason = reason
        self.detail = detail


# ── reading a repository ─────────────────────────────────────────────────────

async def read_index(address: Address, ask: Ask) -> dict:
    """Which extensions *address* holds at the commit it names now: a row for the list, not yet trusted.
    A folder that does not hold up is a row with its reason, and is never offered."""
    address, repository = await open_repository(address, ask)
    snapshot = await repository.at(await repository.resolve(address.ref))
    where, entries, truncated = await asyncio.to_thread(_folders, snapshot, address.path)
    held = await snapshot.files(list(where.values()), MAX_MANIFEST_BYTES, leave_out=True) if where else {}
    seen: set[str] = set()
    for folder, oid in where.items():
        entry = _entry(folder, held.get(oid))
        if entry.get("id") in seen:
            entry = {"path": folder, "refused": "id_twice_in_source"}
        seen.add(entry.get("id") or "")
        entries.append(entry)
    if not any("id" in entry for entry in entries):
        raise GitRefused("no_extension_there", "that commit holds no extension that Nerva can offer")
    entries.sort(key=lambda entry: (entry.get("id") is None, entry.get("id") or entry["path"]))
    return {"url": address.url, "path": address.path, "ref": address.ref, "commit": snapshot.commit,
            "entries": entries, "truncated": truncated, "read_at": time.time()}


def _folders(snapshot: Snapshot, under: str) -> tuple[dict[str, str], list[dict], bool]:
    """folder -> object id of its descriptor, the folders that do not hold up, and whether there are more."""
    if snapshot.folder(under) is None:
        raise GitRefused("folder_not_found", f"that commit has no folder {under}")
    folders = snapshot.folders_with(DESCRIPTOR_FILE, under, MAX_ENTRIES)
    where, entries = {}, []
    for folder in folders[:MAX_ENTRIES]:
        if not valid_path(folder):
            entries.append({"path": "", "refused": "unsafe_path"})
            continue
        try:
            where[folder] = three_files(snapshot, folder)[DESCRIPTOR_FILE]
        except GitRefused as exc:
            entries.append({"path": folder, "refused": exc.reason})
    return where, entries, len(folders) > MAX_ENTRIES


def _entry(folder: str, raw: bytes | None) -> dict:
    if raw is None:
        return {"path": folder, "refused": "file_too_large"}
    try:
        manifest = parse_manifest(_descriptor_object(raw))
    except (ManifestError, SubmissionError) as exc:
        return {"path": folder, "refused": str(getattr(exc, "reason", "") or exc)[:64]}
    return {"id": manifest.id, "version": manifest.version, "path": folder, "capabilities": list(manifest.capabilities),
            "tools": list(manifest.qualified_tools), "commands": list(manifest.commands), "events": list(manifest.events)}


# ── the list (``<data>/extensions/sources.json``) ─────────────────────────────

def _path() -> Path:
    from ..paths import data_path

    return data_path("extensions", "sources.json")


def _entry_ok(entry: object) -> bool:
    if not isinstance(entry, dict) or not isinstance(entry.get("path"), str) or not valid_path(entry["path"]):
        return False
    if "refused" in entry:
        return isinstance(entry["refused"], str) and "id" not in entry
    return (isinstance(entry.get("id"), str) and _NAME.fullmatch(entry["id"]) is not None
            and isinstance(entry.get("version"), str) and _VERSION.fullmatch(entry["version"]) is not None
            and all(isinstance(entry.get(name), list) and all(isinstance(item, str) and len(item) <= 200 for item in entry[name])
                    for name in _LISTS))


def _row_ok(row: object) -> bool:
    from .git_source import parse_address

    try:
        return (isinstance(row, dict) and parse_address(row["url"]) == Address(row["url"]) and valid_path(row["path"])
                and valid_ref(row["ref"]) and COMMIT.fullmatch(row["commit"]) is not None
                and isinstance(row["entries"], list) and len(row["entries"]) <= MAX_ENTRIES
                and all(_entry_ok(entry) for entry in row["entries"]))
    except (KeyError, TypeError, AttributeError, GitRefused):
        return False


def _read() -> dict[str, dict]:
    """name -> {"active": row or None, "pending": {"task_id", "row"} or None}. A row that was edited out
    of shape is left out, never offered; a file that cannot be read is a refusal, so it is never replaced."""
    path = _path()
    try:
        if path.is_symlink():
            raise OSError("a link")
        with path.open("rb") as handle:
            raw = handle.read(MAX_STORE_BYTES + 1)
        if len(raw) > MAX_STORE_BYTES:
            raise ValueError("too large")
        value = json.loads(raw)
        rows = value["sources"] if value["version"] == 1 else None
        if not isinstance(rows, dict):
            raise ValueError("no list")
    except FileNotFoundError:
        return {}
    except (OSError, ValueError, KeyError, TypeError, RecursionError) as exc:
        raise SourceRefused("sources_unavailable", "the list of your extension sources cannot be read "
                                                   "(extensions/sources.json in the data folder); nothing was changed") from exc
    found = {}
    for name, held in rows.items():
        if SOURCE_NAME.fullmatch(name) is None or not isinstance(held, dict):
            continue
        active, pending = held.get("active"), held.get("pending")
        row = {"active": active if _row_ok(active) else None,
               "pending": pending if isinstance(pending, dict) and _row_ok(pending.get("row")) else None}
        if row["active"] or row["pending"]:
            found[name] = row
    return found


def _write(rows: dict[str, dict]) -> None:
    path = _path()
    path.parent.mkdir(parents=True, exist_ok=True)
    raw = json.dumps({"version": 1, "sources": rows}, sort_keys=True).encode("utf-8")
    if len(raw) > MAX_STORE_BYTES:
        raise SourceRefused("too_many_sources", "the list of your extension sources is full; remove one first")
    handle, temporary = tempfile.mkstemp(dir=path.parent, suffix=".tmp")
    try:
        with os.fdopen(handle, "wb") as out:
            out.write(raw)
        os.replace(temporary, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(temporary)
        raise


@contextlib.contextmanager
def _locked():
    try:
        with locked_store(_path()):
            yield
    except StoreLockError:
        raise SourceRefused("sources_unavailable", "the list of your extension sources is in use; try again") from None


def _waits(orch: Any, held: dict) -> bool:
    """Whether the card of a source can still be decided."""
    from ..skills.publish_targets import card_over

    return held["pending"] is not None and not card_over(orch, held["pending"].get("task_id"))


# ── asking, applying, removing ───────────────────────────────────────────────

def _offered(row: dict) -> list[dict]:
    return [entry for entry in row["entries"] if "id" in entry]


def _digest(row: dict) -> str:
    return hashlib.sha256(json.dumps(row["entries"], sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()


def _payload(name: str, row: dict, replaces: str) -> dict:
    return {"operation": APPROVAL_KIND, "source": name, "url": row["url"], "path": row["path"], "ref": row["ref"],
            "commit": row["commit"], "index_sha256": _digest(row), "replaces_commit": replaces}


def _moves(before: dict, row: dict) -> str:
    """What a newer commit of a source changes, for its card."""
    old = {entry["id"]: entry["version"] for entry in _offered(before)}
    new = {entry["id"]: entry["version"] for entry in _offered(row)}
    lines = [f"new: {name} {version}" for name, version in new.items() if name not in old]
    lines += [f"{name} {old[name]} becomes {version}" for name, version in new.items() if name in old and old[name] != version]
    lines += [f"gone: {name}" for name in old if name not in new]
    return "; ".join(lines) or "no extension has another version number; the code can still differ"


def request_add(orch: Any, name: str, row: dict) -> dict:
    """Queue the card for a source as it was just read, or for a newer commit of one on the list:
    ``{"pending": task id, …}``, or ``{"changed": False}`` when that commit is approved already."""
    from agents.core.autonomy import irreversible

    if SOURCE_NAME.fullmatch(name) is None:
        raise SourceRefused("invalid_source_name", "a source is named with small letters, digits and -, at most 40 of them")
    if not _row_ok(row):
        raise SourceRefused("source_unreadable", "what that repository holds cannot be listed")
    with _locked():
        # A source whose card was declined holds no place: nothing shows it, so nobody could remove it.
        rows = {key: row for key, row in _read().items() if key == name or row["active"] or _waits(orch, row)}
        held = rows.setdefault(name, {"active": None, "pending": None})
        active = held["active"]
        if active is not None and (active["url"], active["path"]) != (row["url"], row["path"]):
            raise SourceRefused("source_name_taken", f"{name} is the name of {active['url']} already; choose another with "
                                                     "--name (Name), or remove that one first")
        if active is not None and active["commit"] == row["commit"]:
            active.update(read_at=row["read_at"], ref=row["ref"])
            _write(rows)
            return {"changed": False, "source": name, "commit": row["commit"]}
        if _waits(orch, held):
            raise SourceRefused("source_waits", f"request {held['pending']['task_id']} about {name} waits for you already")
        if len(rows) > MAX_SOURCES:
            raise SourceRefused("too_many_sources", f"at most {MAX_SOURCES} sources; remove one first")
        offered, replaces = _offered(row), active["commit"] if active else ""
        payload = _payload(name, row, replaces)
        left_out = len(row["entries"]) - len(offered)
        queued = irreversible.enqueue(
            orch, APPROVAL_KIND, title=f"List the extensions of {row['url']} @{row['commit'][:8]}", payload=payload, preview={
                "action": f"Move the extension source {name} to a newer commit" if active else f"Add the extension source {name}",
                "source_url": row["url"], "commit": row["commit"], **({"folder": row["path"]} if row["path"] else {}),
                "extensions": ", ".join(f"{entry['id']} {entry['version']}" for entry in offered)
                              + (f"; {left_out} more could not be read and are not offered" if left_out else "")
                              + (f"; only the first {MAX_ENTRIES} folders were read" if row["truncated"] else ""),
                **({"replaces": f"commit {replaces}", "changes": _moves(active, row)} if active else {}),
                "effect": ("these extensions, at this exact commit, can be found and asked for. Nothing is installed. Each "
                           "install still shows its code and needs its own card, agreement and activation"),
                "notice": NOTICE})
        if "pending" not in queued:
            raise SourceRefused(str(queued.get("refused") or "approval_queue_unavailable"),
                                str(queued.get("detail") or "the approval queue did not take the request"))
        held["pending"] = {"task_id": queued["pending"], "row": row}
        _write(rows)
    return {"changed": True, "pending": queued["pending"], "source": name, "commit": row["commit"],
            "extensions": [{"id": entry["id"], "version": entry["version"]} for entry in offered]}


async def apply_approved(task: Any, orch: Any) -> dict:
    """A person accepted the card (``irreversible.execute`` checked who decided): the source counts
    from now on, exactly as the card listed it."""
    if str(getattr(task, "decision", "") or "").strip().lower() not in ("accept", "approve"):
        return {"status": "refused", "reason": "edit_not_supported"}
    payload = dict(getattr(task, "payload", {}) or {})
    try:
        with _locked():
            rows = _read()
            name = str(payload.get("source") or "")
            held = rows.get(name) or {"active": None, "pending": None}
            pending = held["pending"]
            if pending is None or pending.get("task_id") != getattr(task, "id", None):
                return {"status": "refused", "reason": "not_requested"}
            now = held["active"]["commit"] if held["active"] else ""
            expected = _payload(name, pending["row"], now)
            if any(payload.get(key) != value for key, value in expected.items()):
                return {"status": "refused", "reason": "payload_changed"}
            actor = str(getattr(task, "decided_by", "") or "owner")
            held["active"] = {**pending["row"], "approved_by": actor, "approved_at": time.time()}
            held["pending"] = None
            _write(rows)
    except SourceRefused as exc:
        return {"status": "refused", "reason": exc.reason, "detail": exc.detail}
    _audit(orch, actor, "extension.source.add", f"extension source {name} listed at {payload['commit'][:8]} (task {task.id})",
           {"source": name, "url": payload["url"], "commit": payload["commit"]})
    return {"status": "ok", "source": name}


def remove(orch: Any, name: str) -> dict:
    """Stop offering what a source lists. It narrows trust, so no card; what was installed from it stays."""
    with _locked():
        rows = _read()
        held = rows.pop(name, None)
        if held is None:
            raise SourceRefused("source_not_found", f"{name} is not on your list of extension sources")
        _write(rows)
    _audit(orch, "owner", "extension.source.remove", f"extension source {name} removed", {"source": name})
    return {"removed": name}


# ── looking ──────────────────────────────────────────────────────────────────

def _public(name: str, held: dict, orch: Any) -> dict | None:
    waits = _waits(orch, held)
    row = held["active"] or (held["pending"]["row"] if waits else None)
    if row is None:
        return None
    return {"name": name, "url": row["url"], "path": row["path"], "ref": row["ref"], "commit": row["commit"],
            "approved": held["active"] is not None, "waiting_card": held["pending"]["task_id"] if waits else None,
            "extensions": len(_offered(row)), "read_at": row["read_at"],
            "refused": [{"path": entry["path"], "reason": entry["refused"]} for entry in row["entries"] if "refused" in entry]}


def listing(orch: Any) -> list[dict]:
    return [shown for name, held in sorted(_read().items()) if (shown := _public(name, held, orch)) is not None]


def address_of(name: str) -> Address:
    held = _read().get(name)
    if held is None or held["active"] is None:
        raise SourceRefused("source_not_found", f"{name} is not on your list of approved extension sources")
    return Address(held["active"]["url"], held["active"]["ref"], held["active"]["path"])


def _score(needle: str, entry: dict) -> float | None:
    from ..skills.taps import _score as by_words

    said = by_words(needle, entry["id"], "", [*entry["tools"], *entry["commands"], *entry["capabilities"], *entry["events"]])
    if said is not None:
        return said
    near = difflib.SequenceMatcher(None, needle, entry["id"]).ratio()       # a slip of the finger
    return 5 - near if near >= 0.7 else None


def search(query: str = "", *, source: str = "", limit: int = 50) -> list[dict]:
    """The offered extensions of every approved source, best match first. Reads what is kept here."""
    needle, found = " ".join(str(query or "").casefold().split())[:100].lstrip("/"), []
    for name, held in _read().items():
        row = held["active"]
        if row is None or (source and source != name):
            continue
        for entry in _offered(row):
            if (score := _score(needle, entry)) is not None:
                found.append((score, entry["id"], name, {**entry, "source": name, "url": row["url"], "commit": row["commit"]}))
    found.sort(key=lambda item: item[:3])
    return [item[3] for item in found[:max(1, min(int(limit), 100))]]


def vouched(source: str, url: str, commit: str, path: str) -> dict:
    """The provenance of an extension asked for out of a source: only what that source lists, at the
    commit the owner approved."""
    held = _read().get(source)
    row = held["active"] if held else None
    entry = next((entry for entry in _offered(row) if entry["path"] == path), None) if row and (
        row["url"], row["commit"]) == (url, commit) else None
    if entry is None:
        raise SourceRefused("not_in_source", f"your source {source} does not list that now; search it again")
    return {"kind": "catalog", "source": source, "entry": entry["id"]}


__all__ = ["APPROVAL_KIND", "NOTICE", "SourceRefused", "address_of", "apply_approved", "listing", "read_index", "remove",
           "request_add", "search", "vouched"]
