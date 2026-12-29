"""lifecycle_sweep.py — H262: one sweep for the data lifecycle, in a fixed order.

Hermes archives idle chats, prunes old ones and compacts its database in one maintenance
pass gated by a minimum interval. Nerva's pieces ran as two nightly jobs on two clocks
(the 03:30 retention glob by file mtime, the 03:40 archiver by the database); here they
are one hourly job (``data-retention-sweep``) that runs at most every
``retention.min_interval_hours``:

1. **Nothing to do** — ``memory.auto_archive_days`` 0, ``retention.enabled`` off and no
   idle conversation of a public door: the sweep is skipped and claims nothing.
2. **Whose sweep** (H262 review) — the hub's. Each process's "live" chats (the one in use,
   the channel chats) are only known in that process, so a process that does not hold
   ``hub.lock`` (the coordinator) skips the sweep while another process holds it
   (``hub_runs_it``, nothing claimed); with no hub running, the coordinator runs it.
   Residual: a hub that starts while a coordinator sweep is already running does not stop
   it, so that one sweep can still archive or delete a chat the new hub just opened.
3. **The claim** — ``CheckpointManager.claim_sweep``: one compare-and-set statement on
   checkpoints.db, which the hub and the coordinator share, so of two processes exactly
   one runs the sweep per interval. A store that cannot answer skips it (fail closed); a
   sweep that crashes keeps its claim, and the next one waits out the interval.
4. **Archive** (reversible, needs no approval) — idle chats older than
   ``memory.auto_archive_days`` are stamped archived; a pinned chat, and every chat a
   channel or the hub is on (``Orchestrator.live_session_ids``), never is. Idle time runs
   from the last turn or the owner's last unarchive or resume (``kept_at``), so a chat the
   owner kept is not archived again for another ``auto_archive_days``.
   H435: a website visitor's, a webhook's or a foreign MCP client's conversation is archived
   after ``session_access.PUBLIC_IDLE_DAYS`` whatever the setting says, and leaves the
   hub's working memory: strangers can start any number. A later message brings it back.
5. **Retention** (only when ``retention.enabled``) — at the wider of the settings' and the
   last approved horizon (``retention.effective_horizons``; no approval yet: nothing is
   deleted, ``awaiting_approval``):
   a. archived, unpinned chats idle past the horizon (the database clock, never a file
      mtime) and archived at least ``retention.DELETE_GRACE_DAYS`` (7) ago — so a chat is
      never archived and deleted in the same sweep, and sits in the Archived view a week
      first —, newest first, each through H218's backup-first delete under its turn lease
      (``session_archive.delete_expired``). A refusal is a skip with its reason; every
      backup this sweep's delete attempts may have written is kept until the next prune;
   b. compaction archives no transcript or session row claims; orphan transcripts are
      counted, not deleted;
   c. audit rows, private ingestion and attachments past their effective TTL.
6. **VACUUM** — each database a phase deleted rows from joins ``vacuum_pending`` (the
   owner's own deletes do too: :func:`compact_after_delete`); when
   ``retention.vacuum_after_prune`` is on and ``retention.min_vacuum_interval_days`` have
   passed since the last one, each pending database is compacted (checkpoints.db,
   audit.db, artifacts.db). One that could not be stays pending for the next due sweep.
   Before any of it, and with every setting off, the copies of files that replies handed over
   (:mod:`agents.core.reply_attachments`) go when their own time is up.
7. The report is kept in the ``lifecycle_sweep`` state row and logged in one line.

Not closed here: there is no cross-process turn lease, so a coordinator turn on an
archived, expired chat can still race the hub's delete (the in-lease re-check narrows it).
"""
from __future__ import annotations

import asyncio
import contextlib
import logging
import math
import sqlite3
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from agents.core import reply_attachments, retention, session_access, session_archive
from agents.core.paths import data_root

logger = logging.getLogger("jarvis.lifecycle_sweep")

#: The checkpoints.db state row: ``{last_vacuum_at, vacuum_pending, last_report}``.
SWEEP_STATE = "lifecycle_sweep"
#: How many expired chats one sweep deletes at most; the report says when more remain.
BATCH = 500
_DAY = 86400
_SKIPPED = {"_scheduler_status": "skipped"}


def _int_setting(orch: Any, key: str, default: int, low: int, high: int) -> int:
    raw = orch.get_setting(key, default)
    if isinstance(raw, bool):
        return default
    try:
        value = int(raw)
    except (TypeError, ValueError, OverflowError):
        return default
    return value if low <= value <= high else default


def _vacuum_checkpoints(orch: Any, root: Path) -> str | None:
    return None if orch.checkpoints.vacuum() else "vacuum_failed"


def _vacuum_audit(orch: Any, root: Path) -> str | None:
    return retention.vacuum_audit(getattr(orch, "audit", None))


def _vacuum_artifacts(orch: Any, root: Path) -> str | None:
    from agents.core.artifact_store import BinaryArtifactStore

    try:
        BinaryArtifactStore(root).vacuum()
    except ValueError as exc:                 # artifact_store_busy, unsafe_artifact_store
        return str(exc)
    except sqlite3.Error as exc:
        logger.warning("artifacts.db VACUUM failed: %s", exc)
        return "vacuum_failed"
    return None


#: Each database the sweep may compact, in order: the name in ``vacuum_pending`` → how.
_VACUUMS = {"checkpoints": _vacuum_checkpoints, "audit": _vacuum_audit, "artifacts": _vacuum_artifacts}


def _days_or_none(value: float) -> int | None:
    return None if math.isinf(value) else int(value)


async def _delete_expired(orch: Any, candidates: list[str], before: str, archived_before: str, conv: dict) -> None:
    """Delete each candidate; a refusal is a skip with its reason. A parent met before its
    continued child (its last turn is newer) is tried once more after the child is gone.
    ``conv["attempts"]`` counts the deletes tried: each writes at most one backup."""
    pending = candidates
    for attempt in range(2):
        retry: list[str] = []
        for sid in pending:
            conv["attempts"] += 1
            try:
                await session_archive.delete_expired(orch, sid, before, archived_before=archived_before)
            except session_archive.SessionDeleteError as exc:
                conv["skipped"][sid] = exc.reason
                if exc.reason == "has_continuations":
                    retry.append(sid)
                continue
            except Exception as exc:          # one chat's failure never stops the sweep
                logger.warning("lifecycle sweep: deleting a chat failed (%s)", type(exc).__name__)
                conv["skipped"][sid] = "delete_failed"
                continue
            conv["deleted"].append(sid)
            conv["skipped"].pop(sid, None)
        if not retry or not conv["deleted"] or attempt:
            return
        pending = retry


async def _retention(orch: Any, checkpoints: Any, root: Path, now: float, deleted_from: set[str]) -> dict | str:
    from agents.core.env_config import env_int

    current = retention.horizons(retention.current_values(orch.get_setting))
    approved = await asyncio.to_thread(retention.approved_horizons, checkpoints)
    effective = retention.effective_horizons(current, approved)
    if effective is None:
        return "awaiting_approval"
    out: dict[str, Any] = {"horizons": {name: _days_or_none(days) for name, days in effective.items()}}
    conv: dict[str, Any] = {"deleted": [], "skipped": {}, "remaining": False, "backups_pruned": [], "attempts": 0}
    conv_days = effective["conversations"]
    if not math.isinf(conv_days):
        moment = datetime.fromtimestamp(now, UTC)
        before = (moment - timedelta(days=conv_days)).isoformat()
        archived_before = (moment - timedelta(days=retention.DELETE_GRACE_DAYS)).isoformat()
        candidates = await asyncio.to_thread(checkpoints.expired_sessions, before,
                                             archived_before=archived_before, limit=BATCH)
        conv["remaining"] = len(candidates) >= BATCH
        await _delete_expired(orch, candidates, before, archived_before, conv)
        if conv["deleted"]:
            deleted_from.add("checkpoints")
            # Keep every backup this sweep may have written — one per delete attempt, a
            # failed one included (its backup lands before the failure) — on top of the
            # usual few, so no deleted chat's backup is pruned in its own sweep. H440
            # third review: the count is in conversations (``session_archive.backup_sets``):
            # the backups of a continued chat's sessions — this sweep's, an earlier
            # delete's — are one set, kept whole or pruned whole.
            keep = env_int("JARVIS_SESSION_BACKUP_KEEP", session_archive.BACKUP_KEEP_DEFAULT, minimum=1)
            conv["backups_pruned"] = await asyncio.to_thread(
                session_archive.prune_backups, session_archive.default_backup_dir(), keep + conv["attempts"])
    out["conversations"] = conv
    known = await asyncio.to_thread(checkpoints.session_ids)
    out["orphans"] = await asyncio.to_thread(retention.orphan_transcripts, root, known)
    out["compaction_archives_deleted"] = 0 if math.isinf(conv_days) else await asyncio.to_thread(
        retention.purge_orphan_compaction_archives, root, now - conv_days * _DAY, live_ids=known)
    watcher = getattr(orch, "ingestion_watcher", None)
    ttls = {name: _days_or_none(effective[name]) or 0 for name in ("audit", "ingestion", "artifacts")}
    swept = await asyncio.to_thread(
        retention.run_retention, orch.get_setting, getattr(orch, "audit", None), root=root, now=now,
        ingestion_pipeline=getattr(watcher, "pipeline", None), ttls=ttls)
    for name in ("audit", "private_ingestion", "artifacts"):
        out[name] = swept.get(name, {})
    if out["audit"].get("deleted"):
        deleted_from.add("audit")
    if out["artifacts"].get("deleted"):
        deleted_from.add("artifacts")
    return out


async def _vacuum(orch: Any, root: Path, now: float, state: dict, deleted_from: set[str]) -> tuple[dict, Any]:
    last = state.get("last_vacuum_at")
    last = last if isinstance(last, (int, float)) and not isinstance(last, bool) else None
    earlier = state.get("vacuum_pending")
    wanted = deleted_from | (set(earlier) if isinstance(earlier, list) else set())
    pending = [name for name in _VACUUMS if name in wanted]
    out: dict[str, Any] = {"done": [], "pending": pending, "failed": {}}
    interval = _int_setting(orch, "retention.min_vacuum_interval_days", 30, 0, 365) * _DAY
    switched_on = orch.get_setting("retention.vacuum_after_prune", True) is True
    if not (switched_on and pending and (last is None or now - last >= interval)):
        return out, last
    for name in pending:
        reason = await asyncio.to_thread(_VACUUMS[name], orch, root)
        if reason is None:
            out["done"].append(name)
        else:
            out["failed"][name] = reason
    out["pending"] = [name for name in pending if name not in out["done"]]
    return out, (now if out["done"] else last)


async def _put_visitors_away(orch: Any, checkpoints: Any, idle: list[str], moment: datetime) -> list[str]:
    """H435: archive the public doors' idle conversations and let go of their open copies.
    One the hub is on, or that is being answered right now, waits for a later sweep."""
    conversation = getattr(getattr(orch, "memory", None), "conversation", None)
    # Not every chat a door has open (``live_session_ids``): that is each visitor since the start.
    selected = {getattr(orch, "session_id", None), getattr(conversation, "current_session_id", None)}
    done = []
    for sid in idle:
        if sid in selected:
            continue
        async with orch.turn_lease(sid, idle_only=True) as free:
            if free and await asyncio.to_thread(checkpoints.set_archived, sid, True,
                                                at=moment.isoformat(), reason="auto_idle"):
                done.append(sid)
                session_archive.forget_skill_loads(sid)
                orch.forget_channel_session(sid)
                if conversation is not None:
                    await conversation.clear(sid)       # the next message loads it from its file again
    return done


#: One compaction after a delete at a time: two deletes at once do the work once.
_COMPACTING = "_session_compact_lock"


async def compact_after_delete(orch: Any, *, now: float | None = None) -> dict:
    """H438 — the owner's own delete frees pages like the sweep's does, and is compacted on the
    same terms: ``retention.vacuum_after_prune`` on, and at most once every
    ``retention.min_vacuum_interval_days``, counted together with the sweep's. One that is not
    due stays pending for the next sweep or delete. Never raises: the delete is done."""
    now = time.time() if now is None else now
    checkpoints = getattr(orch, "checkpoints", None)
    empty = {"done": [], "pending": [], "failed": {}}
    if not callable(getattr(checkpoints, "get_state", None)):
        return empty
    try:
        async with orch.__dict__.setdefault(_COMPACTING, asyncio.Lock()):
            state = (await asyncio.to_thread(checkpoints.get_state, SWEEP_STATE) or {}).get("value") or {}
            report, last = await _vacuum(orch, data_root(), now, state, {"checkpoints"})
            await asyncio.to_thread(checkpoints.put_state, SWEEP_STATE, {
                **state, "last_vacuum_at": last, "vacuum_pending": report["pending"]})
            return report
    except Exception:  # noqa: BLE001 - the chats are deleted; only the space waits
        logger.warning("the database was not compacted after a delete", exc_info=True)
        return empty


def sweep_summary(orch: Any) -> dict:
    """H438 — what the automatic sweep is set to do and when it last ran, for the stats."""
    checkpoints = getattr(orch, "checkpoints", None)
    state = checkpoints.get_state(SWEEP_STATE) if callable(getattr(checkpoints, "get_state", None)) else None
    value = (state or {}).get("value") or {}
    getter = getattr(orch, "get_setting", None)
    setting = getter if callable(getter) else (lambda _key, default=None: default)
    wanted = retention.horizons(retention.current_values(setting))["conversations"]
    approved = retention.effective_horizons({"conversations": wanted}, retention.approved_horizons(checkpoints))
    ran, compacted = (state or {}).get("last_run_at"), value.get("last_vacuum_at")
    return {"archive_after_days": session_archive.auto_archive_days(setting(session_archive.SETTING_AUTO_DAYS, 0)),
            # 0: nothing is deleted by itself. Deletion runs only as deep as a person approved.
            "delete_after_days": (_days_or_none(approved["conversations"]) or 0) if approved else 0,
            "delete_awaits_approval": approved is None and wanted != math.inf,
            "last_run_at": _iso(ran), "last_compacted_at": _iso(compacted),
            "waiting_to_compact": "checkpoints" in (value.get("vacuum_pending") or [])}


def _iso(stamp: Any) -> str | None:
    if isinstance(stamp, bool) or not isinstance(stamp, (int, float)):
        return None
    try:
        return datetime.fromtimestamp(stamp, UTC).isoformat()
    except (OverflowError, OSError, ValueError):
        return None


def _ours(root: Path) -> bool:
    """Whether this process runs the sweep: it holds ``hub.lock`` (the hub), or no other
    process does (a coordinator with no hub running)."""
    from agents.core import install_identity

    return install_identity.holds_hub_lock() or not install_identity.hub_lock_held_elsewhere(root)


async def run_sweep(orch: Any, *, now: float | None = None, root: Path | None = None) -> dict:
    """Run the lifecycle sweep once, if it is due (see the module docstring); the report,
    or ``{"_scheduler_status": "skipped"}`` with the reason."""
    now = time.time() if now is None else now
    with contextlib.suppress(OSError, sqlite3.Error):       # H580: each has its own end, whatever is set below
        await asyncio.to_thread(reply_attachments.Store(root).sweep, now=now)
    days = session_archive.auto_archive_days(orch.get_setting(session_archive.SETTING_AUTO_DAYS, 0))
    enabled = orch.get_setting("retention.enabled", False) is True
    moment = datetime.fromtimestamp(now, UTC)
    visitors = await asyncio.to_thread(session_access.idle_public, getattr(orch, "checkpoints", None), moment)
    if not days and not enabled and not visitors:
        return dict(_SKIPPED)
    root = Path(root) if root is not None else data_root()
    if not await asyncio.to_thread(_ours, root):
        return {**_SKIPPED, "reason": "hub_runs_it"}
    checkpoints = getattr(orch, "checkpoints", None)
    claim = getattr(checkpoints, "claim_sweep", None)
    interval = _int_setting(orch, "retention.min_interval_hours", 24, 1, 720) * 3600
    claimed = await asyncio.to_thread(claim, SWEEP_STATE, now, interval) if callable(claim) else None
    if claimed is None:
        return {**_SKIPPED, "reason": "state_unavailable"}
    if not claimed:
        return {**_SKIPPED, "reason": "not_due"}
    report: dict[str, Any] = {"archived": [], "retention": "off"}
    if days:
        report["archived"] = await asyncio.to_thread(
            session_archive.run_auto_archive, checkpoints, days,
            active=session_archive.live_session_ids(orch), now=moment)
    if visitors:
        report["archived"] = report["archived"] + await _put_visitors_away(orch, checkpoints, visitors, moment)
    deleted_from: set[str] = set()
    if enabled:
        report["retention"] = await _retention(orch, checkpoints, root, now, deleted_from)
    async with orch.__dict__.setdefault(_COMPACTING, asyncio.Lock()):
        # Read here, not at the start: the owner may have deleted chats while the sweep ran.
        state = (await asyncio.to_thread(checkpoints.get_state, SWEEP_STATE) or {}).get("value") or {}
        report["vacuum"], last_vacuum = await _vacuum(orch, root, now, state, deleted_from)
        await asyncio.to_thread(checkpoints.put_state, SWEEP_STATE, {
            "last_vacuum_at": last_vacuum, "vacuum_pending": report["vacuum"]["pending"], "last_report": report})
    swept = report["retention"] if isinstance(report["retention"], dict) else {}
    logger.info("lifecycle sweep: %d archived, retention %s, %d chat(s) deleted, vacuumed %s",
                len(report["archived"]), "on" if swept else report["retention"],
                len(swept.get("conversations", {}).get("deleted", [])), report["vacuum"]["done"] or "nothing")
    return report


__all__ = ["BATCH", "SWEEP_STATE", "compact_after_delete", "run_sweep", "sweep_summary"]
