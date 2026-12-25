"""H348 — what the owner can do after a consolidation: see it, undo it, retire what stayed.

A consolidation (:mod:`skills.consolidation`) writes an umbrella skill and retires the
skills it replaces, each only once nothing names it any more (``run_batch(strict=True)``).
Three things follow from the record it leaves in the ``SkillBatchStore``:

* :func:`overview` — the applied consolidations: the umbrella, the skills it retired, and
  each skill that stayed active with what still names it, read now.
* :func:`propose_retire` — once those references are gone (or can be moved), the skills
  that stayed are proposed for retirement on a card of their own.
* :func:`undo` — the retired skills come back from the archive, byte for byte, with their
  usage row, their approval and the references that were moved off them. Every step looks
  at what is there: something changed since the consolidation is left alone and said, and a name
  that is in use again refuses the undo. Where it stages its copies is on the record before the
  first folder moves, so an undo cut short is finished by asking again: a reworded skill that is
  missing because the undo was moving it comes back, one the owner removed does not. Every
  folder it changes is an entry of the skill ledger (H346).
  The umbrella leaves by the rule its members left by: only when nothing names it. It goes
  to the archive too, with any edit made to it.
"""

from __future__ import annotations

import contextlib
import logging
import shutil
import time
import uuid
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from . import mutation_ledger, references
from .batch import (
    _BATCH_LOCK,
    CONSOLIDATION_ORIGIN,
    STATUS_APPLIED,
    STATUS_APPLYING,
    STATUS_PENDING,
    STATUS_SUPERSEDED,
    STATUS_UNDOING,
    STATUS_UNDONE,
    _fingerprint,
    blocking,
    run_batch,
    scan_note,
    still_named,
)

logger = logging.getLogger("jarvis.skills.umbrella")

#: How many applied consolidations the overview reads the references of.
SHOWN = 20


def _flagger(text: str) -> bool:
    from agents.core.security.quarantine import detect_injection_normalized

    return bool(detect_injection_normalized(text))


# ── proposing: retire what can be, keep the rest active ──────────────────────────────

def settle(operations: list[dict], loader: Any, *, expect: dict, holders: Any,
           batches: Any = None, run: Callable[..., dict] = run_batch) -> tuple[list[dict], dict, list[dict]]:
    """``(operations, dry run, held)``: the batch without the deletes of skills something would
    still name, its dry run, and each skill left out with what names it.

    A skill that stays can itself name another one of the batch, so the check runs again until
    nothing more is held. A pending consolidation of the same skills does not count: the one
    being proposed replaces it."""
    held: list[dict] = []
    ops = list(operations)
    holders = _without_older(holders, batches, set(expect))
    while True:
        checked = run(ops, loader, dry_run=True, actor=CONSOLIDATION_ORIGIN, flagger=_flagger, strict=True,
                      holders=holders)
        if not checked.get("ok"):
            return ops, checked, held
        moved = sorted(name for name, pin in (checked.get("fingerprints") or {}).items()
                       if pin is not None and expect.get(name, pin) != pin)
        if moved:
            return ops, {"ok": False, "reason": "skill_batch_drifted",
                         "detail": f"{moved[0]!r} changed while the umbrella was written from it"}, held
        stay = {}
        for entry in checked.get("references") or []:
            rows = blocking(entry)
            if rows:
                stay[entry["skill"]] = rows
        if not stay:
            return ops, checked, held
        held += [{"skill": name, "left": rows} for name, rows in stay.items()]
        ops = [op for op in ops if not (op["action"] == "delete" and op["name"] in stay)]
        if not ops:
            return ops, {**checked, "skills": [], "references": []}, held


def _older(batches: Any, members: set[str]) -> list[dict]:
    """The pending consolidations that would retire one of ``members``."""
    return [rec for rec in (batches.list(STATUS_PENDING) if batches is not None else [])
            if rec.get("origin") == CONSOLIDATION_ORIGIN
            and members & set(rec.get("drafted") or _retired(rec))]


def _without_older(holders: Any, batches: Any, members: set[str], umbrella: str = "") -> Any:
    """``holders`` without the pending consolidations the caller is about to replace or make moot:
    those of ``members``, and those into ``umbrella``. Any other one still names what it names."""
    from dataclasses import replace

    found = holders if holders is not None else references.hub_holders()
    if batches is None:
        return found
    listed = found.batches
    return replace(found, batches=lambda: [
        rec for rec in listed()
        if not (rec.get("origin") == CONSOLIDATION_ORIGIN
                and (members & set(rec.get("drafted") or _retired(rec)) or (umbrella and rec.get("umbrella") == umbrella)))])


def supersede(batches: Any, queue: Any, record: dict, members: set[str]) -> None:
    """Close every older pending consolidation of these skills and withdraw its card."""
    for older in _older(batches, members):
        if older["id"] == record["id"]:
            continue
        batches.mark(older["id"], STATUS_SUPERSEDED)
        if older.get("card") and queue is not None:
            try:
                queue.decide(older["card"], False, by="superseded")
            except Exception:
                logger.debug("superseded consolidation card not withdrawn", exc_info=True)


def record_batch(operations: list[dict], checked: dict, held: list[dict], *, umbrella: str, drafted: dict,
                 batches: Any, queue: Any, summary: str, parent: str = "",
                 mentioned: list | None = None) -> tuple[dict, str | None]:
    """Record the settled batch with its one approval card; ``(record, card id)``. ``drafted``
    pins the skills the umbrella was written from; ``mentioned`` is what already had the
    umbrella's name in it, which no undo takes for a reference to the umbrella."""
    pins = dict(checked.get("fingerprints") or {})
    record = batches.propose(operations, expect=pins, preview=checked.get("skills") or [],
                             origin=CONSOLIDATION_ORIGIN, references=checked.get("references") or [],
                             bundle_pins=checked.get("bundle_pins"), job_pins=checked.get("job_pins"),
                             umbrella=umbrella, held=held, drafted=drafted, parent=parent, mentioned=mentioned)
    supersede(batches, queue, record, set(drafted))
    card = None
    if queue is not None:
        # H332: what the package check found keeps its place when a long summary is cut.
        said = scan_note(checked.get("skills") or [])
        found = f"; package check: {said}"[:150] if said else ""
        try:
            card = batches.queue_card(record["id"], queue, agent="curator",
                                      summary=summary[:300 - len(found)] + found)
        except Exception:
            logger.warning("skill consolidation card could not be queued", exc_info=True)
    return record, card


def supporting_files(loader: Any, members: list[str]) -> list[str]:
    """``member/relative/path`` of every file a member has besides SKILL.md. None of them is
    carried into the umbrella (a script or reference the model never read would gain the
    umbrella's standing); they are archived with their skill and named on the card."""
    out: list[str] = []
    skills = getattr(loader, "skills", None) or {}
    for member in members:
        path = getattr(skills.get(member), "path", None)
        if not path:
            continue
        root = Path(path)
        try:
            for item in sorted(root.rglob("*")):
                if item.is_file() and not item.is_symlink() and item.relative_to(root).as_posix() != "SKILL.md":
                    out.append(f"{member}/{item.relative_to(root).as_posix()}")
        except OSError:
            out.append(f"{member}/(unreadable)")
    return out[:200]


def files_words(files: list[str]) -> str:
    return f"; {len(files)} supporting file(s) archived, not carried over" if files else ""


def moved_words(checked: dict, held: list[dict]) -> str:
    """The card's words for what else the batch changes and what it leaves active."""
    jobs = {m["name"] or m["id"] for ref in checked.get("references") or [] for m in ref.get("migrated") or []
            if m.get("holder") == "job"}
    out = f"; {len(jobs)} scheduled job(s) are reworded to name it" if jobs else ""
    if held:
        out += f"; {len(held)} stay(s) active because something still names it"
    return out


# ── reading the record ───────────────────────────────────────────────────────────────

def _consolidations(batches: Any) -> list[dict]:
    return [rec for rec in batches.list() if rec.get("origin") == CONSOLIDATION_ORIGIN]


def _retired(rec: dict) -> list[str]:
    return [op["name"] for op in rec.get("operations") or [] if op.get("action") == "delete"]


def _active(rec: dict, loader: Any) -> list[str]:
    """The skills this consolidation's umbrella covers that are still installed as they were."""
    skills = getattr(loader, "skills", {}) or {}
    return [name for name in (row["skill"] for row in rec.get("held") or []) if name in skills]


def active_members(batches: Any, loader: Any) -> set[str]:
    """The skills an installed umbrella already covers that stayed active: a new analysis would
    only pair each with its own umbrella again."""
    installed = getattr(loader, "skills", {}) or {}
    return {name for rec in _consolidations(batches)
            if rec.get("status") in (STATUS_APPLIED, STATUS_UNDOING) and rec.get("umbrella") in installed
            for name in _active(rec, loader)}


def _gone(name: str, new: str | None, loader: Any) -> dict:
    return {name: ((getattr(loader, "skills", {}) or {})[name], new)}


def overview(batches: Any, loader: Any, *, holders: Any = None) -> list[dict]:
    """The consolidations that were applied, cut short or undone, newest first. What still names
    a skill that stayed active is read now, never repeated from the day it was proposed."""
    from dataclasses import replace

    holding = holders if holders is not None else references.hub_holders()
    seen: dict = {}
    texts: list = []

    def stored() -> tuple:                    # read once for the whole list
        if not texts:
            texts.append(holding.texts())
        return texts[0]

    found = replace(holding, texts=stored)
    rows = []
    for rec in reversed(_consolidations(batches)):
        if rec.get("status") not in (STATUS_APPLIED, STATUS_APPLYING, STATUS_UNDOING, STATUS_UNDONE):
            continue
        if len(rows) >= SHOWN:
            break
        row = {"id": rec["id"], "umbrella": rec.get("umbrella") or _umbrella_of(rec), "status": rec["status"],
               "ts": rec.get("ts"), "decided_ts": rec.get("decided_ts"), "retired": _retired(rec),
               "can_undo": rec["status"] != STATUS_UNDONE and bool(rec.get("undo")), "active": []}
        # The consolidation that wrote the umbrella lists what stayed; a later retirement does not repeat it.
        if rec["status"] == STATUS_APPLIED and not rec.get("parent"):
            for name in _active(rec, loader):
                [entry] = still_named(_gone(name, row["umbrella"], loader), loader,
                                      _without_older(found, batches, {name}), seen=seen)
                row["active"].append({"skill": name, "left": blocking(entry)})
        rows.append(row)
    return rows


def _umbrella_of(rec: dict) -> str:
    return next((str(op.get("absorbed_into") or "") for op in rec.get("operations") or []
                 if op.get("action") == "delete"), "")


# ── retiring what stayed active ──────────────────────────────────────────────────────

def propose_retire(batch_id: str, batches: Any, loader: Any, *, queue: Any = None, holders: Any = None) -> dict:
    """Propose retiring the skills consolidation ``batch_id`` left active, now that nothing it
    cannot move names them. Nothing changes until the owner approves the new card."""
    rec = batches.get(batch_id)
    if rec is None or rec.get("origin") != CONSOLIDATION_ORIGIN:
        return {"ok": False, "reason": "unknown_consolidation"}
    if rec.get("status") != STATUS_APPLIED:
        return {"ok": False, "reason": f"not_applied:{rec.get('status')}"}
    umbrella = str(rec.get("umbrella") or "")
    if umbrella not in (getattr(loader, "skills", {}) or {}):
        return {"ok": False, "reason": "umbrella_not_installed",
                "detail": f"{umbrella!r} is not installed, so nothing can take these skills' place"}
    names = _active(rec, loader)
    if not names:
        return {"ok": False, "reason": "nothing_left_to_retire"}
    # What the umbrella was written from; a skill a consolidation itself reworded counts as it left it.
    seen = dict(rec.get("drafted") or {})
    for other in _consolidations(batches):
        for row in (other.get("undo") or {}).get("skills") or []:
            if (other.get("status") == STATUS_APPLIED and row.get("change") == "changed"
                    and seen.get(row["name"]) == row["before_fp"]):
                seen[row["name"]] = row["after_fp"]
    changed = [name for name in names if _live_fp(Path(loader.skills[name].path)) != seen.get(name)]
    held = [{"skill": name, "left": [{"holder": "skill", "name": name, "field": "text",
                                      "why": "it changed after the umbrella was written from it"}]} for name in changed]
    ops = [{"name": name, "action": "delete", "absorbed_into": umbrella} for name in names if name not in changed]
    checked: dict = {"ok": True}
    if ops:
        ops, checked, more = settle(ops, loader, expect=seen, holders=holders, batches=batches)
        held += more
        if not checked.get("ok"):
            return {"ok": False, "reason": str(checked.get("reason")), "detail": str(checked.get("detail") or "")[:300]}
    if not ops:
        return {"ok": True, "status": "still_active", "held": held}
    gone = [op["name"] for op in ops]
    files = supporting_files(loader, gone)
    record, card = record_batch(
        ops, checked, held, umbrella=umbrella, drafted={name: seen[name] for name in gone},
        batches=batches, queue=queue, parent=batch_id,
        summary=f"Retire {', '.join(gone)}, which {umbrella} replaces; archived (reversible)"
                + moved_words(checked, held) + files_words(files))
    return {"ok": True, "status": "proposed", "batch_id": record["id"], "card": card, "retires": gone, "held": held,
            "diff": checked.get("skills") or [], "references": checked.get("references") or [],
            **({"not_carried_over": files} if files else {})}


# ── undo ─────────────────────────────────────────────────────────────────────────────

class _Refused(Exception):
    def __init__(self, reason: str, detail: str):
        super().__init__(detail)
        self.reason, self.detail = reason, detail


def _live_fp(folder: Path) -> str | None:
    """The folder's fingerprint, None when it is not there, "unreadable" when it cannot be read."""
    if not folder.exists() and not folder.is_symlink():
        return None
    try:
        return _fingerprint(folder)
    except OSError:
        return "unreadable"


def _undoing(rec: dict) -> dict:
    """What an undo that was cut short wrote before it moved anything: ``from`` (the status it
    found), its ``stages`` and, for each skill, where its ``fresh`` copy waited, the ``aside`` its
    folder was moved to and whether its old bytes were approved."""
    return (rec.get("undo") or {}).get("undoing") or {}


def _cut_short(rec: dict, row: dict) -> bool:
    """Whether a reworded skill's folder is missing because a crash fell between the two renames
    of its swap (its new folder is still in the staging) or of the swap's rollback. The last undo
    that meant to move the folder answers for it; before any did, the consolidation does."""
    moved = (_undoing(rec).get("rows") or {}).get(row["name"])
    if moved is not None:
        return Path(moved["fresh"]).is_dir() and (not moved["aside"] or Path(moved["aside"]).is_dir())
    staged = Path(str(row.get("staged") or ""))
    return _found_as(rec) == STATUS_APPLYING and bool(row.get("staged")) and (
        staged.is_dir() or staged.with_name(f"{staged.name}.undone").is_dir())


def _found_as(rec: dict) -> str:
    """The consolidation's status before any undo of it began."""
    return str(_undoing(rec).get("from") or rec.get("status") or "")


def _approval_stands(rec: dict, row: dict, live: Path, kept: Path, now: str | None, loader: Any) -> bool:
    """Whether a reworded skill's old bytes are approved again. An approval the owner took back
    since the consolidation is not given again. Where an undo was cut short the approval had moved
    to the old bytes already, or is on the record with the folder that is missing."""
    from .signing import source_snapshot

    if not row["approved"] or _found_as(rec) != STATUS_APPLIED:
        return bool(row["approved"])
    if now is None:
        return bool(((_undoing(rec).get("rows") or {}).get(row["name"]) or {}).get("approved"))
    if _approved_now(row["name"], loader):
        return True
    return bool(_undoing(rec)) and loader._approval_store.approved_snapshot(live, snapshot=source_snapshot(kept)) is not None


def _approved_now(name: str, loader: Any) -> bool:
    skill = (getattr(loader, "skills", {}) or {}).get(name)
    return skill is not None and bool(loader.owner_standing(skill).get("approved"))


def _plan_undo(rec: dict, loader: Any, holders: Any) -> dict:
    """What an undo would do to the skills, bundles and jobs as they are now."""
    from . import bundles

    facts = rec.get("undo") or {}
    backup = Path(str(facts.get("backup") or ""))
    plan: dict[str, Any] = {"restore": [], "swap": [], "bundles": [], "jobs": [], "umbrella": None, "left": [],
                            "already": []}
    installed = getattr(loader, "skills", {}) or {}
    for row in facts.get("skills") or []:
        live, name = Path(row["folder"]), row["name"]
        now = _live_fp(live)
        if row["change"] == "created":
            plan["umbrella"] = {**row, "live": live, "there": now is not None, "edited": now != row["after_fp"]}
            continue
        if now == row["before_fp"]:
            plan["already"].append(name)
            continue
        kept = backup / (row.get("kept") or live.name)
        if row["change"] == "changed" and now is None and not _cut_short(rec, row):
            # Somebody removed the skill, and an undo does not bring back what they removed.
            plan["left"].append({"holder": "skill", "name": name, "field": "related_skills",
                                 "why": "it was removed after the consolidation, so it stays removed"})
            continue
        if row["change"] == "changed" and now not in (None, row["after_fp"]):
            plan["left"].append({"holder": "skill", "name": name, "field": "related_skills",
                                 "why": "it changed after the consolidation, so it is left as it is"})
            continue
        if row["change"] == "deleted":
            other = installed.get(name)
            if now is not None or (other is not None and Path(other.path) != live):
                raise _Refused("name_in_use", f"a skill named {name!r} is installed again, so the archived one was not "
                               f"put over it; remove or rename it first (the archived copy is {kept})")
        if _live_fp(kept) != row["before_fp"]:
            raise _Refused("archive_changed", f"the archived copy of {name!r} is missing or was changed ({kept}), so "
                           "nothing was undone")
        approved = row["approved"] if row["change"] == "deleted" else _approval_stands(rec, row, live, kept, now, loader)
        plan["restore" if now is None else "swap"].append(
            {**row, "live": live, "kept": kept, "approved": approved, "stood": _approved_now(name, loader)})
    for row in facts.get("bundles") or []:
        bundle, kept = bundles.get(row["slug"]), backup / "bundles" / row["file"]
        members = list(bundle.skills) if bundle is not None else None
        if members == row["before"]:
            continue
        if members == row["after"] and kept.is_file():
            plan["bundles"].append({**row, "path": bundle.path, "data": kept.read_bytes()})
        else:
            plan["left"].append({"holder": "bundle", "name": row["name"], "slug": row["slug"],
                                 "why": ("it changed after the consolidation, so it is left as it is" if members is not None
                                         else "it was removed after the consolidation, so it stays removed")})
    jobs = {str(job.id): job for job in holders.jobs()} if facts.get("jobs") else {}
    for row in facts.get("jobs") or []:
        job = jobs.get(row["id"])
        if job is None:
            plan["left"].append({"holder": "job", "id": row["id"], "name": row["name"],
                                 "why": "it was removed after the consolidation, so it stays removed"})
            continue
        if job.action == row["was"]:
            continue
        if job.action == row["action"] and holders.edit_job is not None:
            plan["jobs"].append(row)
        else:
            plan["left"].append({"holder": "job", "id": row["id"], "name": row["name"],
                                 "why": "it changed after the consolidation, so it is left as it is"})
    return plan


def _covers(batches: Any, rec: dict, umbrella: str) -> list[str]:
    """Skills other consolidations retired into ``umbrella`` and nobody brought back."""
    return sorted({op["name"] for other in _consolidations(batches)
                   if other["id"] != rec["id"] and other.get("status") in (STATUS_APPLIED, STATUS_APPLYING, STATUS_UNDOING)
                   for op in other.get("operations") or []
                   if op.get("action") == "delete" and op.get("absorbed_into") == umbrella})


def _umbrella_stays(plan: dict, rec: dict, batches: Any, loader: Any, holders: Any, *, after: bool) -> list[dict]:
    """Why the umbrella is not retired, empty when it is. Before the undo (``after`` False) what
    the undo itself is about to move does not count."""
    row = plan["umbrella"]
    name = row["name"]
    held = [{"holder": "skill", "name": other, "why": "the umbrella took its place in another consolidation"}
            for other in _covers(batches, rec, name)]
    usage = getattr(loader, "_usage", None)
    if usage is not None and usage.pin_blocks(name):
        held.append({"holder": "pin", "name": name, "why": "you pinned it"})
    skill = (getattr(loader, "skills", {}) or {}).get(name) or SimpleNamespace(name=name, path=row["live"])
    [entry] = still_named({name: (skill, None)}, loader, holders)
    before = {tuple(row) for row in rec.get("mentioned") or []}
    moving = set() if after else ({("skill", s["name"]) for s in plan["swap"]}
                                  | {("bundle", b["name"]) for b in plan["bundles"]}
                                  | {("job", j["name"]) for j in plan["jobs"]})
    return held + [ref for ref in entry["left"]
                   if (ref.get("holder"), ref.get("name")) not in moving and _where(ref) not in before]


def _where(ref: dict) -> tuple[str, str, str]:
    return (str(ref.get("holder") or ""), str(ref.get("id") or ref.get("name") or ref.get("setting") or ""),
            str(ref.get("file") or ref.get("field") or ""))


def mentions_of(name: str, loader: Any, holders: Any = None) -> list[list[str]]:
    """Where a name nothing uses yet already stands (an ordinary word can be a skill's name)."""
    found = holders if holders is not None else references.hub_holders()
    skill = SimpleNamespace(name=name, path=Path(name))
    [entry] = still_named({name: (skill, None)}, loader, found)
    return [list(_where(ref)) for ref in entry["left"] if not ref.get("unreadable")]


def _describe(plan: dict, stays: list[dict]) -> dict:
    row = plan["umbrella"]
    out = {"restores": [r["name"] for r in plan["restore"]], "already_back": plan["already"],
           "puts_back": ([{"holder": "skill", "name": r["name"]} for r in plan["swap"]]
                         + [{"holder": "bundle", "name": r["name"]} for r in plan["bundles"]]
                         + [{"holder": "job", "id": r["id"], "name": r["name"]} for r in plan["jobs"]]),
           "left": plan["left"]}
    if row is not None and row["there"]:
        out["umbrella"] = {"name": row["name"], "archived": not stays, "edited": row["edited"],
                           **({"stays_because": stays} if stays else {})}
    return out


def _cross(plan: dict, stays: list[dict], *, delete_gate: Any, write_gate: Any) -> None:
    """Both gates the consolidation crossed, for the undo: a halt stops it before anything moves."""
    from agents.core.acquisition.promotion import cross_skill_gate, hub_skill_kernel_gate

    base = {"requested_by": "owner", "risk_tier": 3, "reversible": True, "approval_mode": "owner"}
    row = plan["umbrella"]
    asks = [("skill.install", delete_gate, {"operation": "undo_consolidation",
                                            "names": [r["name"] for r in plan["restore"]],
                                            "archives": [row["name"]] if row and row["there"] and not stays else []}),
            ("skill.generation", write_gate, {"action": "write", "operation": "undo_consolidation", "agent": "owner",
                                              "changed": [r["name"] for r in plan["swap"]],
                                              "bundles": [r["slug"] for r in plan["bundles"]],
                                              "jobs": [r["id"] for r in plan["jobs"]]})]
    for kind, gate, payload in asks:
        refused = cross_skill_gate(gate or hub_skill_kernel_gate(kind, title="Undo a skill consolidation"),
                                   {"kind": kind, **base, **payload})
        if refused:
            raise _Refused(refused, f"the action kernel did not allow the undo ({kind}), so nothing was changed")


def undo(batch_id: str, batches: Any, loader: Any, *, holders: Any = None, dry_run: bool = False,
         delete_gate: Any = None, write_gate: Any = None) -> dict:
    """Undo consolidation ``batch_id``, all of it or nothing. ``dry_run`` answers what it would do."""
    with batches._apply_lock, _BATCH_LOCK:
        rec = batches.get(batch_id)
        if rec is None or rec.get("origin") != CONSOLIDATION_ORIGIN:
            return {"ok": False, "reason": "unknown_consolidation"}
        if rec.get("status") not in (STATUS_APPLIED, STATUS_APPLYING, STATUS_UNDOING) or not rec.get("undo"):
            return {"ok": False, "reason": f"not_applied:{rec.get('status')}"}
        found = _without_older(holders, batches, set(_retired(rec)), str(rec.get("umbrella") or _umbrella_of(rec)))
        try:
            plan = _plan_undo(rec, loader, found)
            row = plan["umbrella"]
            stays = (_umbrella_stays(plan, rec, batches, loader, found, after=False)
                     if row is not None and row["there"] else [])
            if dry_run:
                return {"ok": True, "dry_run": True, **_describe(plan, stays)}
            _cross(plan, stays, delete_gate=delete_gate, write_gate=write_gate)
            stays = _apply_undo(plan, rec, batches, loader, found)
        except _Refused as exc:
            return {"ok": False, "reason": exc.reason, "detail": exc.detail}
        except mutation_ledger.SkillLedgerError as exc:
            return {"ok": False, "reason": "ledger_unavailable",
                    "detail": f"the skills as they are now could not be kept in the skill ledger ({exc}), so nothing "
                              "was undone"}
        except Exception as exc:
            logger.warning("skill consolidation %s could not be undone", batch_id, exc_info=True)
            half = (batches.get(batch_id) or {}).get("status") == STATUS_UNDOING
            return {"ok": False, "reason": "undo_failed",
                    "detail": f"the undo could not be completed ({type(exc).__name__}); "
                              + ("not everything it had changed could be put back, so ask for it again to finish it"
                                 if half else "what it had changed was put back, and it can be asked again")}
        said = _describe(plan, stays)
        facts = (batches.get(batch_id) or rec).get("undo") or {}
        for stage in [*(facts.get("stages") or []), *((facts.get("undoing") or {}).get("stages") or [])]:
            if Path(stage).name.startswith(".skill-batch-"):
                shutil.rmtree(stage, ignore_errors=True)       # what a consolidation or an undo cut short left behind
        batches.mark(batch_id, STATUS_UNDONE, undone={k: v for k, v in said.items() if v})
        return {"ok": True, "undone": True, **said}


def _begin(rec: dict, batches: Any, plan: dict, stages: set[Path], where: dict[str, dict]) -> None:
    """Record the staging before anything is written to it, and (``where``, once every copy in it
    is whole) what a retry needs to tell a folder this undo moved aside from one the owner removed."""
    facts, before = rec["undo"], _undoing(rec)
    row = plan["umbrella"]
    batches.mark(rec["id"], STATUS_UNDOING, decided_ts=rec.get("decided_ts"), undo={**facts, "undoing": {
        "from": _found_as(rec), "stages": sorted({*(before.get("stages") or []), *map(str, stages)}),
        "rows": {**(before.get("rows") or {}), **where},
        "umbrella_fp": (_live_fp(row["live"]) if row is not None and row["there"] else None) or before.get("umbrella_fp")}})


def _apply_undo(plan: dict, rec: dict, batches: Any, loader: Any, holders: Any) -> list[dict]:
    """Make the undo; on any failure put back, in reverse, whatever it had done."""
    import os

    from . import bundles
    from .signing import source_snapshot

    token = f".skill-batch-undo-{uuid.uuid4().hex[:10]}"
    back: list[Callable[[], Any]] = []
    skills = getattr(loader, "skills", {}) or {}
    usage, approvals = getattr(loader, "_usage", None), loader._approval_store
    row = plan["umbrella"]
    items = plan["restore"] + plan["swap"]
    stages = {live.parent / token for live in [item["live"] for item in items]
              + ([row["live"]] if row is not None and row["there"] else [])}

    def stage(live: Path) -> Path:
        root = live.parent / token
        root.mkdir(exist_ok=True)
        return root

    def load(folder: Path) -> None:
        loader._load_skill(folder, discovery_root=folder.parent)

    def approve(live: Path, folder: Path) -> None:
        loader.restore_standing(live, {"approved": True}, snapshot=source_snapshot(folder))

    def put_aside_back(aside: Path, item: dict) -> None:
        os.rename(aside, item["live"])
        if item["stood"]:
            approve(item["live"], item["live"])
        load(item["live"])

    def take_out(fresh: Path, item: dict) -> None:
        os.rename(item["live"], fresh)
        skills.pop(item["name"], None)
        if usage is not None:
            usage.unregister(item["name"])
        approvals.prune_missing()

    done = clean = False
    with contextlib.ExitStack() as ledger:
        try:
            where: dict[str, dict] = {}
            _begin(rec, batches, plan, stages, where)
            for item in items:
                fresh = stage(item["live"]) / item["live"].name
                shutil.copytree(item["kept"], fresh, symlinks=True)
                if _fingerprint(fresh) != item["before_fp"]:
                    raise _Refused("archive_changed", f"the archived copy of {item['name']!r} changed while it was read")
                aside = fresh.with_name(f"{fresh.name}.after")
                where[item["name"]] = {"fresh": str(fresh), "approved": bool(item["approved"]),
                                       "aside": str(aside) if item in plan["swap"] else ""}
            for name, live in [(i["name"], i["live"]) for i in items] + (
                    [(row["name"], row["live"])] if row is not None and row["there"] else []):
                ledger.enter_context(mutation_ledger.mutation(live, "undo_consolidation", actor="owner", origin="batch",
                                                              group=token[1:], skill=name, approvals=approvals))
            _begin(rec, batches, plan, stages, where)
            for item in items:
                fresh = Path(where[item["name"]]["fresh"])
                if item["approved"]:
                    # The same bytes the owner approved, so the approval stands again. It is bound to
                    # them, and given first: a crash after the move must not leave them unapproved.
                    approve(item["live"], fresh)
                if where[item["name"]]["aside"]:
                    aside = Path(where[item["name"]]["aside"])
                    os.rename(item["live"], aside)
                    back.append(lambda aside=aside, item=item: put_aside_back(aside, item))
                os.rename(fresh, item["live"])
                back.append(lambda fresh=fresh, item=item: take_out(fresh, item))
                load(item["live"])
            for item in plan["bundles"]:
                now = item["path"].read_bytes()
                bundles.restore_file(item["path"], item["data"])
                back.append(lambda now=now, item=item: bundles.restore_file(item["path"], now))
            for item in plan["jobs"]:
                holders.edit_job(item["id"], item["was"])
                back.append(lambda item=item: holders.edit_job(item["id"], item["action"]))
            stays: list[dict] = []
            gone = ""                              # the umbrella's bytes, when it has left
            if row is not None and row["there"]:
                stays = _umbrella_stays(plan, rec, batches, loader, holders, after=True)
                if not stays:
                    away = Path(rec["undo"]["backup"]) / f"umbrella-{time.strftime('%Y%m%dT%H%M%S')}-{uuid.uuid4().hex[:6]}"
                    shutil.copytree(row["live"], away / row["live"].name, symlinks=True)
                    gone = _live_fp(row["live"]) or ""
                    aside = stage(row["live"]) / f"{row['live'].name}.umbrella"
                    os.rename(row["live"], aside)
                    back.append(lambda: (os.rename(aside, row["live"]), load(row["live"])))
                    skills.pop(row["name"], None)
            elif row is not None:
                gone = str(_undoing(rec).get("umbrella_fp") or "")       # an undo cut short had moved it
            if gone and usage is not None:
                try:
                    usage.retire(row["name"], gone)
                except OSError:
                    logger.warning("the umbrella's usage row could not be retired yet", exc_info=True)
            done = clean = True
            return stays
        finally:
            if not done:
                clean = True
                for step in reversed(back):
                    try:
                        step()
                    except Exception:
                        clean = False              # a folder may still be in the staging: keep it
                        logger.error("skill consolidation undo: a step could not be put back", exc_info=True)
                if clean:
                    with contextlib.suppress(OSError):      # unwritten, the record still says what is true: ask again
                        batches.mark(rec["id"], rec["status"], decided_ts=rec.get("decided_ts"), undo=rec["undo"])
            for root in stages if clean and not done else ():
                shutil.rmtree(root, ignore_errors=True)


__all__ = ["active_members", "mentions_of", "overview", "propose_retire", "record_batch", "files_words", "moved_words", "settle", "supersede",
           "supporting_files", "undo"]
