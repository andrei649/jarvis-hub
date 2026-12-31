"""'Forget me' data purge (roadmap 0.14 · H23.9) — erase user content at rest.

Final piece of the data-rights trilogy (backup #302 → export #303 → **delete**). The
user can snapshot and export their content; this lets them *forget* it. The purge is
intentionally **backup-first**: it snapshots the data root and verifies the snapshot
restores before deleting anything, so a forget is always recoverable from the archive it
just made (``PurgeError`` aborts the purge if that snapshot fails verification).

Scope is the user's **structured content** at rest:

  * ``missions.db`` / ``autonomy.db`` / ``analytics.db`` — rows deleted, schema kept
  * ``notes.json`` / ``canvas.json``                     — reset to an empty object
  * Howard's raw ``ingestion/`` drop and derived ``archive/`` — covered recursively
  * the **memory subsystem** (when ``memory=True``, the CLI + ``/api/admin/forget`` default,
    AUD-2) — the fixed graph/entity/decay/cognition stores, the embedding cache, and
    conversation transcripts for confirmed sessions (see ``_purge_memory_at_rest``)

Rows are ``DELETE``\\ d (not the files dropped) and JSON is rewritten to ``{}`` so live
stores holding open handles read back empty rather than hitting a missing file — WAL keeps
the deletes visible across connections.

Excluded by design: ``settings.db`` (config + OAuth secrets — same boundary the export
draws), ``security/audit.db`` (append-only compliance chain), and system stores
(``checkpoints.db``/``marketplace.db``). Note: the **backup-first** safety net snapshots the
data root *before* deleting; that archive is encrypted only when a backup key is configured
(AUD-1) — until then it holds full plaintext PII, so secure or remove it after a forget, or
pass ``--no-backup``.

This list mirrors the export's content set; when the export module lands on main its
``EXPORT_DBS`` and these allow-lists should be reconciled (the export branch migrated notes
to a SQLite ``notes.db``; on main notes is still ``notes.json``, hence ``PURGE_JSON``).
The reconciliation invariant — nothing the export names may be on the forget KEEP list —
is now enforced by ``tests/test_forget_export_purge_parity.py``.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import json
import logging
import os
import shutil
import sqlite3
import time
from pathlib import Path
from typing import Iterable, Optional

from agents.core import backup as _backup
from agents.core import estop as _estop
from agents.core import install_identity as _install_identity
from agents.core import profile_endpoint as _profile_endpoint
from agents.core.automation_contracts import ContractTemplate, contract_denial, predicate
from agents.core.ingestion.lifecycle import PRIVATE_INGESTION_ROOTS, legacy_import_status
from agents.core.paths import LOCKS_DIR, data_root
from agents.core.persistence.json_store import live_stores
from agents.core.session_files import NON_SESSION_STEMS
from agents.core.validation import is_valid_session_id

logger = logging.getLogger("jarvis.purge")

# ── AUDIT-2: KEEP, not PURGE ─────────────────────────────────────────────────
# The adversarial audit (2026-07-25) found that a forget left twelve user-content stores
# untouched — run_history.json (per-agent input/output previews), channel_inbox.json (full
# inbound message bodies from other people), feedback.db, review_queue.json, rooms.json,
# passive_capture.json, autonomy_journal.jsonl, problems.jsonl, data_spaces.json,
# arena.json, checkpoints.db and notes.db. Two of them sit on NON_SESSION_STEMS, which
# stops the transcript pass treating them as sessions, so NOTHING deleted them ever.
#
# That is not a list of oversights; it is the allowlist shape failing as designed. Every
# store added to this repo — and stores get added often — is retained by default and only
# erased if somebody remembers to extend a tuple here. The list was stale within weeks and
# would be stale again by the next release.
#
# So the polarity is inverted: everything under the data root is user content and gets
# purged, EXCEPT what is named below. A new store is now forgotten by default, and the
# failure mode of forgetting to update this file flips from "silently retains personal
# data" to "erases something we meant to keep" — which is loud, testable, and recoverable
# from the pre-forget archive.
KEEP_FILES: frozenset[str] = frozenset({
    "settings.db",      # config + OAuth secrets; the export draws the same boundary
    "marketplace.db",   # installed-skill catalogue — software inventory, not user content
    # H689: the install's identity, not its content; and the lock the running hub holds
    # (unlinked, a second hub could lock a new file on the same root).
    _install_identity.ID_FILE, _install_identity.LOCK_FILE, _install_identity.HUB_LOCK_FILE,
    _profile_endpoint.FILE,  # The running named hub still needs to receive CLI commands.
    # H694: the kill switch every profile of the install obeys sits in the default root.
    # It is a safety control, not owner content: a forget must never resume the hubs.
    _estop.SENTINEL_NAME,
    # The stop of this data root. Emptied with the rest, it was lifted at the next start.
    "kill_switch.json",
    # H400: the owner's pause on new sub-agents (under ``subagents/``). A safety control
    # like the kill switch: a forget must never resume spawning. Its body is at most a
    # short reason the owner typed when pausing.
    _estop.SPAWN_PAUSE_SENTINEL,
})
# H423 review: the core rings' cross-process lock files (``<ring>.json.lock``). They hold
# no content (empty, or one placeholder byte for the Windows byte-range lock), and a
# writer may hold one while the sweep runs: unlinked, the next writer would lock a new
# inode and two writers would both hold "the" lock (the hazard HUB_LOCK_FILE is kept for).
KEEP_SUFFIXES: tuple[str, ...] = (".json.lock",)
KEEP_DIRS: frozenset[str] = frozenset({
    # The locks of a data root with no writable neighbour (paths.lock_beside): empty files that the
    # hub holds while it runs. Unlinked, a second holder would lock a new file beside the first.
    LOCKS_DIR,
    "security",         # append-only audit chain + intent log: compliance evidence
    # Nerva Workspace (`business/`: workspace.db, files/, secrets.enc): the COMPANY's
    # accounts, documents, reports and tamper-evident audit trail, not the owner's personal
    # data. The owner's "forget me" must never erase what other people put there; the
    # workspace has its own lifecycle (admins delete documents and users). Spec §3.
    # Not `workspace/`: that is the owner's file-tool / terminal root and holds the
    # tool-result spills (`workspace/tool_results`), which ARE owner content and are
    # purged (agents.core.workspace.config.DATA_DIRNAME, BACKLOG NWS-14).
    "business",
})

# Explicit lifecycle inventory for ADV-131/G35. The KEEP-inverted sweep below
# erases these recursively; naming them here lets parity tests and the runtime
# preflight catch a future exemption before a forget can claim success.
PURGE_PRIVATE_DIRS: tuple[str, ...] = PRIVATE_INGESTION_ROOTS

# `backups` used to be on that list, justified as "includes the pre-forget archive;
# deleting it mid-purge is absurd". That rationale was already stale when it was
# written: AUDIT-2c moved the pre-forget archive OUT of the data root — it is
# `<root>.parent / "<root.name>-forget-archives"` (backup.pre_forget_dir), a sibling
# directory the sweep never walks, so the purge's own recovery path was never at risk.
#
# What the entry actually retained was ordinary owner-triggered snapshots.
# `POST /api/admin/backup` called create_backup() with no key, so before H253, unless
# JARVIS_BACKUP_KEY happened to be set, the archive was an UNENCRYPTED .tar.gz of the whole
# data root — notes, canvas, session transcripts, run-history previews, tokens/,
# settings.db — written to `<root>/backups`.
#
# Net effect: back up on Monday, forget on Friday, and purge_data reported ok:true with a
# row count while a cleartext copy of everything it had just erased sat inside the folder
# it had just cleaned. The sibling path already drew the line correctly — data_export
# writes to `<root>/exports/*.json` and the sweep DOES purge those.
#
# So backups are purged like any other user content. The recovery archive lives outside
# the root and is untouched.

# Retained for callers and tests that name specific stores, and because the DB/JSON passes
# below still describe *how* each kind is erased. They are no longer the definition of
# WHAT is erased — the KEEP sets above are.
PURGE_DBS: tuple[str, ...] = (
    "missions.db", "autonomy.db", "analytics.db",
    # The consent ledger: which apps/sites/roots the owner allowed Nerva to touch,
    # and the audit of every widening. Owner content, so a forget clears it too.
    "permissions.db",
    # Company-mode work runs: the owner's goals, every step taken toward them and
    # the verdicts. As much owner content as a mission is.
    "work_runs.db",
)
# canvas.json holds explicitly saved assistant replies (Canvas artifacts) — user content;
# CanvasStore._deserialize({}) loads the reset file as an empty store.
PURGE_JSON: tuple[str, ...] = ("notes.json", "canvas.json")

# AUD-2 — the memory subsystem at rest. These FIXED-name stores hold extracted
# user content (the knowledge graph, named entities, decay activations); deleting
# them by exact name is unambiguous. Conversation transcripts are session-keyed
# (`<sid>.json` / `<sid>.jsonl`) and share the data root with config JSON, so they
# are removed only for *confirmed* sessions (see _purge_memory_at_rest), never by
# a blanket glob. The live in-memory stores are cleared first (clear_live_memory)
# so a running orchestrator doesn't re-persist what we delete.
PURGE_MEMORY_FILES: tuple[str, ...] = (
    "bitemporal_kg.json",
    "entities.json",
    "decay.json",
    # H423 review: both core rings and their digests are removed, never reset: a missing
    # ring is an empty one, while the sweep's "{}" reset of the user ring (it used to be
    # missing here) plus a deleted digest left a file every later write refused as drift.
    # H046 review: and the record of when each of their facts was added (``.added``).
    "cognition/core_memory.json",
    "cognition/core_memory.json.sha256",
    "cognition/core_memory.json.added",
    "cognition/user_core.json",
    "cognition/user_core.json.sha256",
    "cognition/user_core.json.added",
    "cognition/living_tiers.json",
    # H206: the entities the owner edited on the memory map, with their properties.
    "cognition/graph_edits.json",
    "house/private_graph.enc",
    "house/private_graph.cipher.salt",
)
# Directories removed wholesale (embedded recall cache derived from user content,
# A2A transcripts, and durable composer-vision image attachments).
# G14: the A2A transcripts and outbound audit (peer replies and the owner's messages).
PURGE_MEMORY_DIRS: tuple[str, ...] = ("embedding_cache", "a2a_hermes", "composer_vision", "subagents/trees")
# Top-level files that are NOT conversation transcripts — never treated as sessions.
# Shared with retention and memory.persistence (agents/core/session_files.py).
_NON_SESSION_JSONL: frozenset[str] = NON_SESSION_STEMS


class PurgeError(RuntimeError):
    """Raised when a purge cannot proceed safely (e.g. the pre-forget backup won't verify)."""


DATA_PURGE_CONTRACT_KIND = "data.purge"


def _data_purge_contract_template() -> ContractTemplate:
    """Contract form of the destructive user-content purge gate."""

    def data_purge_kind(view, now):
        return view.get("kind") == DATA_PURGE_CONTRACT_KIND

    def action_matches(view, now):
        return view.get("action") == "purge_data"

    def source_known(view, now):
        return view.get("source") in {"function", "api.admin.forget", "api.sessions.prune", "api.sessions.delete",
                                       "api.sessions.purge_copies", "api.admin.memory.clear"}

    def flags_are_bool(view, now):
        return isinstance(view.get("backup_first"), bool) and isinstance(view.get("memory"), bool)

    def session_count_valid(view, now):
        value = view.get("session_count")
        return isinstance(value, int) and not isinstance(value, bool) and value >= 0

    return ContractTemplate(kind=DATA_PURGE_CONTRACT_KIND, constraints=(
        predicate("data_purge_kind", data_purge_kind, reason="invalid_kind"),
        predicate("action_matches", action_matches, reason="invalid_action"),
        predicate("source_known", source_known, reason="unknown_source"),
        predicate("flags_are_bool", flags_are_bool, reason="invalid_flags"),
        predicate("session_count_valid", session_count_valid, reason="invalid_session_count"),
    ), requires_approval=False, description="Admissibility for destructive user-content purge.")


DATA_PURGE_CONTRACT = _data_purge_contract_template()


def purge_contract_denial(*, source: str = "function", backup_first: bool = True,
                          memory: bool = False, session_count: int = 0,
                          source_root: Optional[str] = None) -> str | None:
    """Return a stable contract denial for a purge request, or None."""
    payload = {
        "kind": DATA_PURGE_CONTRACT_KIND,
        "action": "purge_data",
        "source": source,
        "backup_first": bool(backup_first),
        "memory": bool(memory),
        "session_count": int(session_count),
        "source_root": "custom" if source_root else "default",
    }
    try:
        decision = DATA_PURGE_CONTRACT.evaluate(payload, now=time.time())
    except Exception:
        logger.warning("data purge contract evaluation failed", exc_info=True)
        return "contract_error"
    return contract_denial(decision)


# H574 — a virtual table (FTS5: ``memory_fts``, ``turn_fts``) keeps its index in shadow
# tables (``<name>_data``, ``_idx``, ``_content``, ``_docsize``, ``_config``; FTS3/4 and
# R*Tree have their own). Deleting rows from those directly — as a plain per-table DELETE
# did — wipes the FTS5 version row in ``_config`` and leaves an index every later open
# rejects ("invalid fts5 file format"). Deleting through the virtual table is not enough
# either: FTS5 records a DELETE as a delete marker and the terms stay in ``<name>_data``
# until segments merge, which neither secure_delete nor VACUUM does. So a virtual table
# is dropped (its shadow tables with it, their pages zeroed and then VACUUMed away) and
# recreated empty from its own ``CREATE VIRTUAL TABLE`` statement.
_SHADOW_SUFFIXES: frozenset[str] = frozenset({
    "data", "idx", "content", "docsize", "config",          # fts5
    "segments", "segdir", "stat",                            # fts3/4
    "node", "rowid", "parent",                               # rtree
})


def _is_virtual_table_sql(sql: object) -> bool:
    return isinstance(sql, str) and sql.lstrip().upper().startswith("CREATE VIRTUAL TABLE")


def _is_shadow_table(name: str, virtual: set[str]) -> bool:
    return any(name.startswith(vt + "_") and name[len(vt) + 1:] in _SHADOW_SUFFIXES
               for vt in virtual)


def _delete_all_virtual_rows(conn: sqlite3.Connection, table: str, sql: str,
                             path: Path) -> int:
    """Empty virtual *table* by dropping and recreating it; returns the rows it held.
    Any failure is an ``OSError`` — surfaced through the sweep's ``not_erased``, never
    skipped silently."""
    quoted = '"' + table.replace('"', '""') + '"'
    try:
        try:
            held = conn.execute(" ".join(("SELECT count(*) FROM", quoted))).fetchone()[0]
            conn.execute(" ".join(("DROP TABLE", quoted)))
        except sqlite3.DatabaseError:
            # H693: a damaged word index must not keep the owner's text from being erased.
            if "using fts5" not in sql.lower():
                raise
            from agents.core.memory import cjk_fts  # only here: its package loads the model router

            held = 0                             # what it cannot count is not claimed
            cjk_fts.drop_index(conn, table)
        # The statement SQLite itself stored for this table (sqlite_master), not input.
        conn.execute(sql)
    except sqlite3.Error as exc:
        raise OSError(f"could not erase virtual table {table} in {path.name}: {exc}") from exc
    return int(held)


def _purge_db(path: Path) -> dict:
    """Delete every row from each non-internal table in *path*; keep the schema.

    Table names come from the SQLite catalog (never caller input), so no external value
    reaches the SQL text. Returns ``{table: rows_deleted}``.

    **The VACUUM is not housekeeping — it is the erasure.** ``DELETE`` only unlinks rows;
    the bytes stay in freed pages until something rewrites the file, so the content of a
    "deleted" row is still readable in a hex editor. Whether that is true depends on how
    the local SQLite was COMPILED: with ``SQLITE_SECURE_DELETE`` on (the Linux build here)
    freed pages are zeroed and the data really is gone; on the Windows build it is not.

    So before this, ``POST /api/admin/forget`` genuinely erased on one operating system
    and left recoverable personal data on another — and the owner's machine is the one
    where it did not. It surfaced as a Windows-only CI failure of the byte-level test
    added with the KEEP inversion, which is exactly what that test was for: it looks for
    the marker in the FILE, not for a row count.

    ``secure_delete`` is set as well as VACUUMing. It is a no-op where the compile-time
    default already covers it, and belt-and-braces where it does not.
    """
    deleted: dict[str, int] = {}
    conn = sqlite3.connect(str(path))
    try:
        conn.execute("PRAGMA secure_delete = ON")
        catalog = conn.execute(
            "SELECT name, sql FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
        ).fetchall()
        virtual = {name for name, sql in catalog if _is_virtual_table_sql(sql)}
        for table, sql in catalog:
            if _is_shadow_table(table, virtual):
                continue
            if table in virtual:
                deleted[table] = _delete_all_virtual_rows(conn, table, sql, path)
                continue
            before = conn.total_changes
            conn.execute(_delete_all_rows_sql(table))
            deleted[table] = conn.total_changes - before
        conn.commit()
        # Must follow the commit: VACUUM cannot run inside a transaction. It rebuilds the
        # file from the live pages only, so nothing from a deleted row survives in the
        # freelist regardless of how this SQLite was built.
        conn.execute("VACUUM")
        # And empty the write-ahead log, which is where the pre-DELETE rows would
        # otherwise still be sitting. The sweep deliberately does not unlink sidecars
        # (that corrupts a live database), so the erasure has to reach them through the
        # connection. TRUNCATE checkpoints every frame into the db and zeroes the -wal.
        # Harmless on a journal-mode database, where this is simply a no-op.
        with contextlib.suppress(sqlite3.Error):
            conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    finally:
        conn.close()
    return deleted


def _delete_all_rows_sql(table: str) -> str:
    # Table names come from sqlite_master. Quote defensively anyway.
    quoted = '"' + table.replace('"', '""') + '"'
    return " ".join(("DELETE", "FROM", quoted))


# SQLite writes these alongside a database in WAL mode. They are part of the database,
# not separate files: deleting the -wal of a LIVE database discards every committed but
# un-checkpointed transaction and leaves the db unopenable ("disk I/O error"). The sweep
# used to unlink them, because `Path("settings.db-wal").suffix` is ".db-wal" — it matched
# none of the .db/.json/.jsonl branches and fell through to `path.unlink()`, and
# `_is_kept` compared the full name against KEEP_FILES so the sidecars of settings.db and
# marketplace.db were not kept either. Every forget therefore destroyed the config and
# OAuth store it was explicitly written to preserve. (backup.py already knew this class
# of file existed and skipped it.)
_SQLITE_SIDECARS: tuple[str, ...] = ("-wal", "-shm", "-journal")


def _sqlite_base_name(name: str) -> str:
    """`settings.db-wal` → `settings.db`; anything else unchanged."""
    for suffix in _SQLITE_SIDECARS:
        if name.endswith(suffix):
            return name[: -len(suffix)]
    return name


def _is_sqlite_sidecar(name: str) -> bool:
    return name.endswith(_SQLITE_SIDECARS)


def _is_kept(rel: Path) -> bool:
    """True when *rel* (relative to the data root) is on the KEEP allowlist.

    A sidecar inherits its base database's status, so the sidecars of a kept DB are
    kept too.
    """
    parts = rel.parts
    if not parts:
        return True
    if parts[0] in KEEP_DIRS:
        return True
    if rel.name.endswith(KEEP_SUFFIXES):
        return True
    # H451: the same hazard for the job store's locks, one of which the hub holds for life.
    if _backup.is_job_lock(parts):
        return True
    return _sqlite_base_name(rel.name) in KEEP_FILES


def _reset_json_preserving_shape(path: Path) -> str:
    """Empty a JSON store without changing the container type its loader expects.

    A store whose file holds a list must come back as ``[]``, not ``{}`` — several of
    these are read straight into code that indexes or iterates without a type check, and
    handing back the wrong container turns a forget into a crash on next boot.
    """
    try:
        head = path.read_text(encoding="utf-8").lstrip()[:1]
    except (OSError, UnicodeDecodeError):
        head = ""
    empty = "[]" if head == "[" else "{}"
    path.write_text(empty, encoding="utf-8")
    return empty


def _empty_live_stores(root: Path) -> tuple[int, list[str]]:
    """Empty the JSON stores that this process holds, before their files go. Afterwards would
    leave a moment in which a save writes the old text back. Returns how many, and what could
    not be emptied."""
    emptied, failed = 0, []
    for store in live_stores(root):
        rel = store.path.resolve().relative_to(root.resolve())
        if not store.emptied_by_forget or _is_kept(rel):
            continue
        try:
            if not store.empty_in_memory(STORE_LOCK_WAIT_S):
                raise TimeoutError(f"it stayed busy for {STORE_LOCK_WAIT_S:g} s")
            emptied += 1
        except Exception as exc:
            logger.warning("purge: %s could not be emptied in memory", rel.as_posix(), exc_info=True)
            failed.append(f"{rel.as_posix()}, which the hub still holds ({type(exc).__name__}): "
                          "restart the hub and run the forget again")
    return emptied, failed


def _purge_everything_but_keep(root: Path) -> dict:
    """Erase every user-content file under *root* except the KEEP allowlist (AUDIT-2).

    Erasure is by *kind*, chosen so a running process reads back empty rather than
    tripping over a missing file:

      ``*.db``     rows deleted from every non-internal table, schema kept
      ``*.json``   reset to an empty container of the same type
      ``*.jsonl``  truncated
      anything else  unlinked (the encrypted house graph and its salt live here)

    Conversation transcripts still go through ``_purge_memory_at_rest``'s confirmed-session
    path, which runs first; whatever it leaves behind is caught here as a plain file.
    """
    report: dict = {"dbs": {}, "json": [], "jsonl": [], "files": [], "rows": 0}
    if not root.is_dir():
        return report
    for path in sorted(root.rglob("*")):
        rel = path.relative_to(root)
        if _is_kept(rel):
            continue
        name = rel.as_posix()
        # The key directory can be inside the data root (a container whose home is the data volume). Its
        # keys open the recovery archive this forget has just made and the backups the owner keeps, and
        # sign the logs that stay: without theirs, every entry would read as tampered with.
        if _backup.is_a_key_in_use(path):
            report.setdefault("kept_keys", []).append(name)
            continue
        # Never follow an owner-controlled symlink during destructive erasure.
        # Remove the reference itself, whether it points at a file, directory, or
        # missing target; an external target is outside this data root's authority.
        if path.is_symlink():
            try:
                path.unlink()
                report["files"].append(name)
            except OSError:
                logger.warning("purge: could not unlink symlink %s", name, exc_info=True)
                report.setdefault("failed", []).append(name)
            continue
        if not path.is_file():
            continue
        # Never unlink a sidecar, even of a database we ARE purging. Its content is
        # erased through the connection by `_purge_db` (DELETE + VACUUM + a TRUNCATE
        # checkpoint), which is the safe way; removing the file out from under a live
        # database corrupts it instead.
        if _is_sqlite_sidecar(rel.name):
            continue
        try:
            if path.suffix == ".db":
                deleted = _purge_db(path)
                report["dbs"][name] = deleted
                report["rows"] += sum(deleted.values())
            elif path.suffix == ".json":
                _reset_json_preserving_shape(path)
                report["json"].append(name)
            elif path.suffix == ".jsonl":
                path.write_text("", encoding="utf-8")
                report["jsonl"].append(name)
            else:
                path.unlink()
                report["files"].append(name)
        except OSError:
            # A store we cannot erase must be visible, not skipped — this is the whole
            # point of the finding. Surfaced through purge_data's `not_erased`.
            logger.warning("purge: could not erase %s", name, exc_info=True)
            report.setdefault("failed", []).append(name)
    # Derived caches are directories; drop them wholesale so no empty tree is left behind.
    for name in PURGE_MEMORY_DIRS:
        d = root / name
        if d.is_dir():
            shutil.rmtree(d, ignore_errors=True)
    return report


def preview(source_root: Optional[str] = None) -> dict:
    """What :func:`purge_data` erases under the data root and what it leaves there, by the rules
    of the sweep above. Reads names and sizes only.

    ``{"erased": [...], "kept": [...], "chat_copies": n, "old_copies": n}``; a row is one entry of
    the data root: ``{"name", "files", "bytes"}``. Beside it go ``chat_copies``, the copies of
    deleted chats, and ``old_copies``, the safety copies that the new one replaces."""
    root = Path(source_root) if source_root else data_root()
    rows: dict[str, dict[str, dict]] = {"erased": {}, "kept": {}}
    for path in sorted(root.rglob("*")) if root.is_dir() else ():
        link = path.is_symlink()
        if not link and not path.is_file():
            continue
        rel = path.relative_to(root)
        kept = _is_kept(rel) or _backup.is_a_key_in_use(path)
        row = rows["kept" if kept else "erased"].setdefault(rel.parts[0], {"name": rel.parts[0], "files": 0, "bytes": 0})
        row["files"] += 1
        with contextlib.suppress(OSError):      # gone since it was listed
            row["bytes"] += path.lstat().st_size
    return {"erased": list(rows["erased"].values()), "kept": list(rows["kept"].values()),
            "chat_copies": len(_deleted_chat_copies(root)[1]),
            "old_copies": len(_backup._stale_pre_forget_archives(None, root, coming=1))}


#: H423 review — the core rings, each removed with its digest under the ring's own file
#: lock (``<ring>.json.lock``), so a writer that holds it finishes its save first and
#: never writes the forgotten facts back after the unlink.
_CORE_RING_FILES: tuple[str, ...] = ("cognition/core_memory.json", "cognition/user_core.json")


#: The files kept beside a core ring that go with it: its digest and when its facts were added.
_CORE_RING_SIDECARS: tuple[str, ...] = (".sha256", ".added")


def _unlink_core_ring(root: Path, ring: str) -> list[str]:
    """Remove *ring*, its ``.sha256`` digest and its ``.added`` record under the ring's
    file lock. Returns the names removed. When the lock stays held past
    ``CLEAR_LOCK_TIMEOUT_S`` the files are removed anyway (a forget must erase them) and
    a warning says so."""
    from agents.core.cognition.memory import CLEAR_LOCK_TIMEOUT_S, CoreMemoryLocked, _path_lock

    path = root / ring
    names = [ring, *(ring + suffix for suffix in _CORE_RING_SIDECARS)]
    if not any((root / name).exists() for name in names):
        return []
    lock = _path_lock(path.with_name(path.name + ".lock"))
    try:
        lock.acquire(CLEAR_LOCK_TIMEOUT_S)
    except CoreMemoryLocked:
        lock = None
        logger.warning("data purge: %s stayed locked; removing it without the lock", path)
    removed: list[str] = []
    try:
        for name in names:
            p = root / name
            if p.exists():
                p.unlink()
                removed.append(name)
    finally:
        if lock is not None:
            lock.release()
    return removed


def _purge_memory_at_rest(root: Path, live_session_ids: Iterable[str] = ()) -> dict:
    """Erase the memory subsystem's at-rest content under *root*.

    Removes the fixed-name graph/entity/decay stores and the embedding cache, then
    deletes conversation transcripts for *confirmed* sessions only: ids passed in
    from the live manager, plus the stems of any top-level ``*.jsonl`` that look
    like a session (validated id, not on the non-session denylist). Files like
    ``notes.json`` / ``canvas.json`` — which have no ``.jsonl`` and aren't live
    sessions — are never touched *here*; the ``PURGE_JSON`` pass resets them.
    """
    report: dict = {"files": [], "dirs": [], "sessions": []}

    for name in PURGE_MEMORY_FILES:
        if any(name.removesuffix(sfx) in _CORE_RING_FILES for sfx in _CORE_RING_SIDECARS):
            continue                      # a ring or a file beside it: removed below, under its lock
        p = root / name
        if p.exists():
            p.unlink()
            report["files"].append(name)
    for ring in _CORE_RING_FILES:
        report["files"].extend(_unlink_core_ring(root, ring))

    for name in PURGE_MEMORY_DIRS:
        d = root / name
        if d.is_dir():
            shutil.rmtree(d, ignore_errors=True)
            report["dirs"].append(name)

    sessions = {s for s in live_session_ids if is_valid_session_id(s)}
    for jl in root.glob("*.jsonl"):
        stem = jl.stem
        stem = stem.removesuffix(".earlier")          # H640: a full chat's older messages
        if stem not in _NON_SESSION_JSONL and is_valid_session_id(stem):
            sessions.add(stem)
    for sid in sorted(sessions):
        removed = False
        for suffix in (".json", ".jsonl", ".earlier.jsonl"):
            p = root / f"{sid}{suffix}"
            if p.exists():
                p.unlink()
                removed = True
        if removed:
            report["sessions"].append(sid)
    # H574: the session-search index holds every transcript's turns; a memory forget
    # empties it (the sweep below would too, but the index must not outlive this pass).
    from agents.core.memory import session_index

    if session_index.clear(root):
        report["files"].append(session_index.INDEX_NAME)
    return report


def _deleted_chat_copies(root: Path) -> tuple[Path, list[str], bool]:
    """Their folder, the names of the copies in it, and whether it could not be listed."""
    from agents.core.session_archive import BACKUP_SUFFIX

    folder = _backup.pre_forget_dir(root) / "sessions"
    try:
        names = sorted(os.listdir(folder))
    except FileNotFoundError:
        return folder, [], False
    except OSError:
        logger.warning("purge: the copies of deleted chats could not be listed", exc_info=True)
        return folder, [], True
    # A copy, or the half of one a stopped write left.
    return folder, [name for name in names if name.endswith(BACKUP_SUFFIX)
                    or (name.startswith(".session-") and name.endswith(".tmp"))], False


def _purge_deleted_chat_copies(root: Path) -> tuple[int, list[str]]:
    """Erase the backups that permanent chat deletes left beside the pre-forget archive:
    how many went, and which are still there. Never raises, so a copy another program holds
    open cannot stop the rest of a forget."""
    removed, left = 0, []
    folder, names, unreadable = _deleted_chat_copies(root)
    if unreadable:
        return 0, [f"copies of deleted chats: {folder}"]
    for name in names:
        try:
            (folder / name).unlink(missing_ok=True)
            removed += 1
        except OSError:
            logger.warning("purge: a copy of a deleted chat could not be erased", exc_info=True)
            left.append(f"copy of a deleted chat: {folder / name}")
    return removed, left


async def clear_live_memory(orch) -> tuple[list[str], list[str]]:
    """Clear the orchestrator's stores before a purge. Returns ``(cleared, failed)``.

    AUDIT-2 (adversarial audit 2026-07-25). This used to return only ``cleared`` and
    swallow everything, and the vector/KG branch was guarded by ``hasattr(store,
    "clear")`` against stores where **no implementation defined clear()** — so under the
    documented qdrant/neo4j backends the wipe was unreachable, silent, and the purge
    still reported ``ok: true``. Every embedding and every triple survived a forget
    permanently.

    Two changes. ``clear()`` is now abstract on ``VectorStore``/``KnowledgeGraph``, so a
    missing implementation is an import error rather than a no-op. And a failure here is
    **carried out to the caller** instead of being logged and forgotten, so
    ``POST /api/admin/forget`` can say what it could not erase rather than claiming
    success over surviving data. It still does not raise — a failed KG wipe must not
    abort the file purge — but it can no longer be invisible.
    """
    cleared: list[str] = []
    failed: list[str] = []

    def _note_failure(what: str, exc: BaseException) -> None:
        logger.warning("clear_live_memory: %s clear failed: %s", what, exc, exc_info=True)
        failed.append(f"{what}: {exc}")

    mem = getattr(orch, "memory", None)
    from .chat_reconnect import cancel

    await cancel()
    # H428 — a turn embedding still queued, or a recall still running, from before
    # the forget must never be stored or served after it. Done before the wipe and
    # again after it: a recall or embedding that started in between read or carries
    # pre-wipe data too. In between, recall serves nothing (the erasing window).
    _forget_in_flight(orch, mem, erasing=True)
    try:
        await _clear_live_stores(orch, mem, cleared, _note_failure)
        if (terminals := getattr(getattr(orch, "processes", None), "terminals", None)) is not None:
            terminals.forget()          # H138: what the open ones showed is in memory only
        from .environments import docker_session

        if (containers := docker_session.of(getattr(orch, "processes", None))) is not None:
            for name in await containers.forget():       # H280: one that runs would write its files again
                _note_failure(f"the container session of {name}", RuntimeError("its container could not be ended"))
    finally:
        _forget_in_flight(orch, mem, erasing=False)
        await cancel()
    return cleared, failed


def keep_where_data_is_left(orch) -> list[str]:
    """After the sweep of the files: write down again which services outside may still hold what was
    forgotten, by address only. Swept with the rest, the next start would not know of them and the
    next forget would answer that nothing is left. Returns what could not be written. Blocking."""
    failed, mem = [], getattr(orch, "memory", None)
    for name in ("graph_edits", "_places"):
        write = getattr(getattr(mem, name, None), "after_forget", None)
        if callable(write):
            try:
                write()
            except Exception as exc:
                logger.warning("the services that may still hold data could not be written down", exc_info=True)
                failed.append(f"the record of the services outside that may still hold data: {type(exc).__name__}")
    return failed


async def _clear_live_stores(orch, mem, cleared: list[str], _note_failure) -> None:
    from agents.core.after_turn import settled

    # H426: a write already under way ends before the files go, or the forget says so.
    if mem is not None and not await settled(orch, timeout=STORE_LOCK_WAIT_S):
        _note_failure("conversation being saved", TimeoutError("a chat was still being written"))
    # H432: the timeline of facts, from which recall answers and the map is drawn. Before
    # the map: a sentence said while a store is being emptied would draw the old facts again.
    facts = getattr(orch, "bitemporal", None)
    if facts is not None and hasattr(facts, "clear_memory"):
        try:
            facts.clear_memory()
            cleared.append("facts")
        except Exception as exc:
            _note_failure("facts", exc)
    if mem is not None and hasattr(mem, "clear"):
        try:
            await mem.clear()
            cleared.append("conversation")
        except Exception as exc:
            _note_failure("conversation", exc)
        # The vector store and the graph are wiped under the manager's store lock,
        # so a write already past its generation check lands before the wipe. A
        # search stuck on a dead backend, or a write slower than the bounded wait,
        # holds that lock: the wipe then goes ahead without it rather than never.
        # Such a write removes its own record when it lands (store_embedding), but
        # that cannot be confirmed here, so the forget reports it instead of
        # claiming a clean wipe (AUDIT-2).
        store_lock = getattr(mem, "_store_lock", None)
        locked = False
        if isinstance(store_lock, asyncio.Lock):
            try:
                await asyncio.wait_for(store_lock.acquire(), timeout=STORE_LOCK_WAIT_S)
                locked = True
            except TimeoutError:
                logger.warning("clear_live_memory: the store lock stayed busy for %ss; wiping without it",
                               STORE_LOCK_WAIT_S)
                _note_failure("store lock", RuntimeError(
                    f"busy for {STORE_LOCK_WAIT_S:g}s, so the wipe ran without it; a write still in flight "
                    "removes itself when it lands; run the forget again to confirm"))
        try:
            # No hasattr guard: the ABCs guarantee clear() exists. If one of these is a
            # duck-typed double without it, the AttributeError is a real defect and is
            # reported as a failure rather than skipped.
            for attr in ("graph", "vectors"):
                store = getattr(mem, attr, None)
                if store is None:
                    continue
                try:
                    store.clear()
                    cleared.append(attr)
                except Exception as exc:
                    _note_failure(attr, exc)
            left = getattr(mem, "_forget_where_left", None)     # the services search memory was moved from
            if callable(left):
                try:
                    await left({"all": True})
                except Exception as exc:
                    _note_failure("search memory left elsewhere", exc)
            left = getattr(getattr(mem, "graph_edits", None), "forget_where_left", None)
            if callable(left):                                  # H432: and the Neo4j it was moved from
                try:
                    if await asyncio.to_thread(left):
                        cleared.append("graph left in Neo4j")
                except Exception as exc:
                    _note_failure("graph left in Neo4j", exc)
        finally:
            if locked:
                store_lock.release()
    for attr in ("entities", "decay"):
        store = getattr(orch, attr, None)
        if store is not None and hasattr(store, "clear"):
            try:
                store.clear()
                cleared.append(attr)
            except Exception as exc:
                _note_failure(attr, exc)
    # Canvas artifacts are explicitly saved user replies: clear the LIVE store
    # too, so a running orchestrator can't re-persist forgotten elements over the
    # PURGE_JSON reset on its next save. Use the in-memory-only clear so this does
    # NOT rewrite canvas.json before purge_data's pre-forget backup snapshots it
    # (a persisting clear here would drop the artifacts from the recovery archive).
    canvas = getattr(orch, "canvas", None)
    if canvas is not None:
        try:
            if hasattr(canvas, "clear_memory"):
                canvas.clear_memory()
                cleared.append("canvas")
            elif hasattr(canvas, "clear"):
                canvas.clear(keep_pinned=False)
                cleared.append("canvas")
        except Exception as exc:
            _note_failure("canvas", exc)
    cognition = getattr(orch, "cognition", None)
    living = None
    if cognition is not None and hasattr(cognition, "module"):
        try:
            living = cognition.module("memory")
        except Exception as exc:
            _note_failure("cognition_memory_lookup", exc)
    if living is not None and hasattr(living, "clear"):
        try:
            # H423: the core rings' clear waits for their file lock (a forget never writes
            # without it), so it runs off the event loop; a ring that stays locked raises
            # and is reported here as not forgotten.
            await asyncio.to_thread(living.clear)
            cleared.append("cognition_memory")
        except Exception as exc:
            _note_failure("cognition_memory", exc)
    # H314: the rings as they were before each write of the model's memory tool. The
    # final sweep empties the file too, but an undo in between would write the facts this
    # forget just cleared back into the live rings.
    try:
        from agents.core.memory_tool import UNDO

        if UNDO.clear():
            cleared.append("memory_undo")
    except Exception as exc:
        _note_failure("memory_undo", exc)
    # H443: the memory writes held for the owner carry facts about the owner. The final
    # sweep erases their ledger file; the live store is emptied here (in memory only, so
    # the pre-forget backup still snapshots the file) or an approval given after the
    # forget would write a forgotten fact back into the rings.
    proposals = getattr(orch, "memory_proposals", None)
    if proposals is not None and hasattr(proposals, "clear_memory"):
        try:
            # Off the event loop: it takes the store's apply lock and withdraws the held
            # writes' cards from the Decision Inbox (a save of the queue).
            if await asyncio.to_thread(proposals.clear_memory, getattr(orch, "action_approvals", None)):
                cleared.append("memory_proposals")
        except Exception as exc:
            _note_failure("memory_proposals", exc)
    # H206: the owner's map edits, in memory only as above: the live copy would otherwise
    # write the forgotten entities back with the next edit.
    edits = getattr(getattr(orch, "memory", None), "graph_edits", None)
    if edits is not None and hasattr(edits, "clear_memory"):
        try:
            edits.clear_memory()
            cleared.append("graph_edits")
        except Exception as exc:
            _note_failure("graph_edits", exc)
    # H403: the review summaries waiting for the owner's next reply can preview the facts
    # a review wrote or held. The live pool is emptied and saved at once, not left to the
    # sweep: they are derived lines with nothing to recover from the pre-forget archive,
    # and a forget that stops before its sweep must not show them again after a restart.
    notices = getattr(orch, "_review_notices", None)
    if isinstance(notices, dict) and notices:
        notices.clear()
        cleared.append("review_notices")
        save = getattr(orch, "_save_review_notices", None)
        if callable(save):
            try:
                await save()
            except Exception as exc:
                _note_failure("review_notices", exc)
    # H315: the agent's checklists are process-wide and carry conversation text
    # ("book the flight for Ana"), so a forget drops every one of them. Named in
    # `cleared` only when there was a plan to drop.
    try:
        from agents.core.todo_tool import TODOS

        if TODOS.clear():
            cleared.append("todo_plans")
    except Exception as exc:
        _note_failure("todo_plans", exc)
    # What the hub shows of its last work: the runs of workflows, the last reflection, the sub-agents
    # and what the advisors of a committee said. Their files go with the sweep.
    from agents.core.llm import moa

    moa.clear_recent_runs()
    for attr, empty in (("workflow_engine", lambda engine: engine.recent_runs.clear()),
                        ("reflector", lambda reflector: reflector.forget()),
                        ("subagents", lambda children: children.forget())):
        if (holder := getattr(orch, attr, None)) is None:
            continue
        try:
            if running := empty(holder):
                raise RuntimeError(f"{running} still running; let them end or stop them, and run the forget again")
        except Exception as exc:
            _note_failure(attr, exc)
    # H20: drop the frozen core-block prompt snapshot — a purge is exactly the
    # case where snapshot staleness is unacceptable (forgotten facts must not
    # keep being injected until the session/day cache key rolls).
    if getattr(orch, "_core_block_cache", None) is not None:
        orch._core_block_cache = None
        cleared.append("core_block_cache")
    # H423 review: the turn's pending ring reread (with its drift notes) predates the
    # forget too; the next block rereads the rings afresh.
    if getattr(orch, "_core_rings_reread", None) is not None:
        orch._core_rings_reread = None
    try:
        from agents.core.ingestion.pipeline import clear_live_ingestion
        watcher = getattr(orch, "ingestion_watcher", None)
        ingestion = clear_live_ingestion(getattr(watcher, "pipeline", None))
        if ingestion["pipelines"] or ingestion["embedding_entries"]:
            cleared.append("ingestion_archive")
    except Exception as exc:
        _note_failure("ingestion_archive", exc)


STORE_LOCK_WAIT_S = 10.0


def _forget_in_flight(orch, mem, *, erasing: bool) -> None:
    """Queued turn embeddings are dropped and cached recall results invalidated (H428).

    ``erasing`` opens (True) or closes (False) the window in which recall serves
    nothing, because the stores still hold what is about to be wiped.
    """
    if mem is not None and hasattr(mem, "discard_pending_embeddings"):
        mem.discard_pending_embeddings()
    if mem is not None:
        # H426: nor is a message, or what a finished turn leaves behind, that is still queued.
        from agents.core.memory.persist_lane import LANE

        LANE.drop()
        queue = getattr(orch, "__dict__", {}).get("_after_turn")
        if queue is not None:
            queue.discard()
    if orch is not None:
        from .observability.trace_export import forget as drop_waiting_traces

        drop_waiting_traces(orch)
        if (tracer := getattr(orch, "tracer", None)) is not None:
            tracer.clear()                  # the first words of each question and answer
    if hasattr(orch, "_recall_purged"):
        orch._recall_purged(erasing=erasing)


def _json_entries(path: Path) -> int:
    """Best-effort count of top-level entries in a JSON store (for the report)."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return len(data) if isinstance(data, (dict, list)) else 0
    except (ValueError, OSError):
        return 0


def purge_data(source_root: Optional[str] = None, *, backup_first: bool = True,
               memory: bool = False, session_ids: Optional[Iterable[str]] = None) -> dict:
    """Erase the user's content under the data root. Irreversible.

    When ``backup_first`` (default), a snapshot is created **and verified** before any
    deletion; if it fails verification, ``PurgeError`` is raised and nothing is purged.
    (The snapshot is encrypted at rest when a backup key is configured — see AUD-1.)

    When ``memory`` (AUD-2), the memory subsystem at rest is also erased: the fixed
    graph/entity/decay/cognition stores, the embedding cache, and conversation
    transcripts for ``session_ids`` (plus any session-shaped ``*.jsonl``). Callers
    that have a live orchestrator should ``await clear_live_memory(orch)`` first
    so nothing is re-persisted, and pass its known ``session_ids``.

    Returns ``{ok, backup, purged, total_rows}``.
    """
    lifecycle_conflicts = sorted(set(PURGE_PRIVATE_DIRS) & set(KEEP_DIRS))
    if lifecycle_conflicts:
        raise PurgeError(
            "private ingestion root exempted from forget: " + ", ".join(lifecycle_conflicts)
        )

    sessions = tuple(session_ids or ())
    denial = purge_contract_denial(
        source="function",
        backup_first=backup_first,
        memory=memory,
        session_count=len(sessions),
        source_root=source_root,
    )
    if denial is not None:
        raise PurgeError(f"contract denied: {denial}")

    root = Path(source_root) if source_root else data_root()
    legacy_ingestion = legacy_import_status()
    report: dict = {
        "ok": True,
        "backup": None,
        "purged": {},
        "total_rows": 0,
        "legacy_private_ingestion": legacy_ingestion,
    }

    # Binary wave 2 explicitly excludes attachment bytes from recovery archives.
    # The disk-backed store has no live cache to re-persist after this deletion.
    from .artifact_store import BinaryArtifactStore
    from .observability.egress_monitor import EGRESS_MONITOR
    from .observability.tool_stats import TOOL_STATS
    from .observability.trace_history import TRACE_HISTORY
    from .token_calibration import CALIBRATION
    # The egress ledger's write-behind queue must not put back what this erases: events
    # recorded before the forget are dropped and the writer stays off the file until done.
    # The counts of tool calls (H047) and of tokens (H048) are written behind too.
    with (BinaryArtifactStore(root).forget(), EGRESS_MONITOR.forgetting(root), TOOL_STATS.forgetting(root),
          CALIBRATION.forgetting(root), TRACE_HISTORY.forgetting(root)):

        if backup_first:
            # AUDIT-2c. Three deliberate changes from the old call, each closing a way the
            # safety net worked against the user:
            #   out_dir=  the archive lands OUTSIDE the data root, so purging the root cannot
            #             leave a full copy of everything sitting inside the folder it just
            #             cleaned (it used to default to <data_root>/backups);
            #   encrypt=  unconditional. This archive is, by construction, the most
            #             concentrated copy of the user's data that will ever exist — every
            #             marker the audit planted was recoverable from the plaintext one,
            #             including a settings.db token. The cipher key resolves under
            #             $JARVIS_KEY_DIR, outside the archive, and is generated if unset;
            #   prune     old pre-forget archives are removed, because retaining N full copies
            #             of data the owner asked to be deleted is not a safety net.
            out_dir = _backup.pre_forget_dir(root)
            try:
                snap = _backup.create_backup(source_root=str(root), out_dir=str(out_dir),
                                             label="pre-forget", encrypt=True)
                verdict = _backup.verify_backup(snap["archive"])
            except Exception as exc:   # a damaged database, a full disk: nothing is erased yet
                raise PurgeError(f"the pre-forget backup could not be made ({type(exc).__name__}: {exc})") from exc
            if not verdict.get("ok"):
                raise PurgeError(
                    f"pre-forget backup failed verification ({snap['archive']}); aborting purge"
                )
            report["backup"] = {
                "archive": snap["archive"],
                "verified": True,
                "encrypted": True,
                "outside_data_root": True,
                "key_note": snap.get("key_note"),
                "pruned": _backup.prune_pre_forget_archives(source_root=root),
            }

        # Howard's RAG reader and embedding LRU hold private text outside the data
        # root. Drop them before erasing files so a successful forget is process-wide,
        # including the CLI/direct-function path that has no live orchestrator.
        from agents.core.ingestion.pipeline import clear_live_ingestion
        report["purged"]["live_ingestion"] = clear_live_ingestion()
        report["purged"]["live_stores"], still_held = _empty_live_stores(root)

        for name in PURGE_DBS:
            p = root / name
            if not p.exists():
                continue
            deleted = _purge_db(p)
            report["purged"][name] = deleted
            report["total_rows"] += sum(deleted.values())

        for name in PURGE_JSON:
            p = root / name
            if not p.exists():
                continue
            before = _json_entries(p)
            p.write_text("{}", encoding="utf-8")
            report["purged"][name] = {"reset": before}

        copies_left: list[str] = []
        if memory:
            report["purged"]["memory"] = _purge_memory_at_rest(root, sessions)
            # H141: the copies that let a deleted chat be brought back live outside the data
            # root; left there, "undo" would return a chat after the owner forgot everything.
            removed, copies_left = _purge_deleted_chat_copies(root)
            report["purged"]["memory"]["deleted_chat_copies"] = removed

        # AUDIT-2: the named passes above handle the stores whose erasure has a *specific*
        # shape (schema-preserving row deletes, the confirmed-session transcript rule). This
        # sweep then catches everything else under the data root that is not explicitly kept —
        # which is where the twelve surviving stores were, and where the thirteenth would have
        # been. It runs last so the specific rules win where they apply.
        sweep = _purge_everything_but_keep(root)
        report["purged"]["sweep"] = sweep
        report["total_rows"] += sweep["rows"]
        if "skill_ledger/entries.jsonl" in sweep["jsonl"] and root.resolve() == data_root().resolve():
            from agents.core.skills.mutation_ledger import note_erased
            note_erased()       # the audit log stays, and must not report the erased lines as cut
        not_erased = list(sweep.get("failed") or []) + copies_left + still_held
        legacy_remaining = legacy_import_status()
        report["legacy_private_ingestion"] = legacy_remaining
        if legacy_remaining["detected"]:
            not_erased.append(
                "legacy ingestion root outside configured data authority: "
                + str(legacy_remaining["path"])
            )
        if not_erased:
            report["ok"] = False
            report["not_erased"] = not_erased

        logger.info("forget purge complete: %s rows across %s targets (memory=%s, backup=%s)",
                    report["total_rows"], len(report["purged"]), memory,
                    report["backup"]["archive"] if report["backup"] else "none")
        return report



# ── CLI ───────────────────────────────────────────────────────────
def _main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python -m agents.core.data_purge",
                                 description="Nerva 'forget me' — erase user content at rest")
    ap.add_argument("--confirm", action="store_true",
                    help="required: acknowledge that this irreversibly erases user content")
    ap.add_argument("--no-backup", action="store_true",
                    help="skip the (default) backup-first safety net — NOT recommended")
    ap.add_argument("--no-memory", action="store_true",
                    help="leave the memory subsystem at rest (KG/entities/decay/embedding cache + "
                         "session transcripts) intact; by default a forget erases it too (AUD-2)")
    ap.add_argument("--source-root", default=None,
                    help="data root to purge (defaults to $JARVIS_HOME / memory_logs)")
    args = ap.parse_args(argv)

    if not args.confirm:
        print("refusing to purge without --confirm (this irreversibly erases user content)")
        return 2
    root = Path(args.source_root) if args.source_root else data_root()
    if _install_identity.hub_lock_held_elsewhere(root):
        print("Nerva is running on this folder. It holds in memory what this command erases from the disk, and "
              "would write it back. Use \"forget me\" on its page Home, Command center, Maintenance, or stop Nerva "
              "and run this again. Nothing was erased.")
        return 1
    try:
        # memory on by default so an offline CLI forget is as complete as the endpoint's
        # (which also clears the *live* stores first — the CLI can only reach what's at rest).
        report = purge_data(source_root=args.source_root, backup_first=not args.no_backup,
                            memory=not args.no_memory)
    except PurgeError as e:
        print(f"purge aborted: {e}")
        return 1
    print(json.dumps(report, indent=2))
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(_main())
