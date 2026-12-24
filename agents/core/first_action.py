"""first_action.py — how long from install to the first action the owner accepted.

NERVA_VISION S8 and GAP-0 both come down to one number: **time to first governed
action**. It is the adoption metric, and it is the one most easily flattered, so
each definition below is chosen against a specific way of flattering it.

* **The clock starts at install, not at first launch.** Someone who installed on
  Monday and opened it on Friday took five days. Starting at launch would report
  ninety seconds and describe nothing about the product's actual friction.
  ``scripts/bootstrap.py`` starts it (:func:`start_at_install`). An install made another
  way (a container, a packaged app) or before that step existed gets its clock at the
  hub's next start (:func:`infer_install_at_boot`), marked as inferred.
* **"First governed action" means one the owner ACCEPTED**, not one Nerva
  proposed. A product that proposes quickly and gets rejected has activated
  nobody; counting proposals would reward volume over usefulness.
* **A machine decision does not count.** An action auto-approved by policy is not
  the owner choosing to trust the product with something. The same
  ``MACHINE_DECIDERS`` rule as the permission ledger and the goal contract, spelled
  the same way on purpose.
* **The first is the first.** Activation is recorded once and then immutable; a
  later, faster action does not improve the number. Re-installing produces a new
  install id and therefore a new, honest clock.
* **Never-activated is reported as never-activated**, with how long it has been —
  not as a missing field, and never as zero. "Nobody has activated yet, and it has
  been three days" is the finding; a blank is the same fact with the urgency
  removed.

Nothing here is a funnel: the wizard's own steps live in the onboarding surface.
This records one moment and refuses to embellish it.

Persistence: a small JSON file at ``data_path('activation.json')`` — one record,
written once, never rewritten (a clock older than the durable install id takes
that id on, H689; nothing else in it changes). It survives restarts because the
number it holds would otherwise reset every time the process did, which would make
it useless exactly where it matters most. A forget resets it to ``{}``: no clock,
so the next one starts afresh.
"""

from __future__ import annotations

import json
import logging
import threading
import time
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from agents.core.paths import data_path

logger = logging.getLogger("jarvis.activation")

SCHEMA = "nerva.activation.v1"
_DEFAULT_FILE = "activation.json"

# Same rule, same words, as permission_ledger and goal_contract: an action decided
# by one of these had no human behind it.
MACHINE_DECIDERS = frozenset({"policy", "system", "kernel", "auto", "worker", "scheduler", ""})
# ``consent-*`` and ``owner-once`` are a person's yes on a card that offers more than yes and
# no; what a standing permission lets through afterwards is ``auto-consent-*``, not a person.
HUMAN_DECISIONS = frozenset({"accept", "approve", "edit",
                             "consent-session", "consent-always", "owner-once"})

# Any of these in a data folder: a hub has already lived there, so a clock started now
# would not be counting from the installation.
_USED_BEFORE = ("hub.lock", "install_id", "settings.db", "autonomy.db")

#: Reading the clock and writing it back is one step: two people can accept at once.
_lock = threading.RLock()

# The buckets the roadmap talks in. Reported alongside the raw seconds so a
# conversation about "under ten minutes" does not need a calculator, and so the
# raw number is always still there for anyone who wants it.
BANDS = (
    (600.0, "under_10_minutes"),
    (3_600.0, "under_an_hour"),
    (86_400.0, "under_a_day"),
    (604_800.0, "under_a_week"),
)


def _epoch(value: Any, fallback: float) -> float:
    """A timestamp from a record, tolerating a legitimate 0.0.

    Deliberately not ``float(value or fallback)``: epoch 0 is a real instant, and
    an ``or`` there silently discards it — which reads as "no install recorded"
    for any clock that genuinely started at zero, and makes every elapsed time
    computed from it wrong.
    """
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return float(value)
    return float(fallback)


def _band(seconds: float) -> str:
    for limit, name in BANDS:
        if seconds < limit:
            return name
    return "over_a_week"


def store_path(path: str | Path | None = None) -> Path:
    return Path(path) if path is not None else data_path(_DEFAULT_FILE)


def _read(path: Path) -> dict[str, Any] | None:
    try:
        stored = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):   # not JSON, or not even UTF-8 text
        return None
    if not isinstance(stored, Mapping) or stored.get("schema") != SCHEMA:
        return None
    return dict(stored)


def _write(path: Path, payload: Mapping[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(dict(payload), indent=2) + "\n", encoding="utf-8")
    tmp.replace(path)


def _emptied(path: Path) -> bool:
    """The ``{}`` a forget leaves behind: no clock at all, not an unreadable one."""
    try:
        return json.loads(path.read_text(encoding="utf-8")) == {}
    except (OSError, ValueError):
        return False


def _adopt_install_id(record: dict[str, Any], target: Path) -> bool:
    """Adopt the shared ID only for an old blank ID or a proven profile legacy ID."""
    from agents.core.install_identity import ID_RE, install_id

    current = install_id()
    if current is None:
        return False
    old = str(record.get("install_id") or "")
    if old == current:
        return False
    if ID_RE.fullmatch(old):
        from agents.core.paths import data_root, install_root

        try:
            profile_root = data_root()
        except RuntimeError:
            return False  # A refused profile path cannot prove that its old ID belongs here.
        if (profile_root == install_root() or target.parent != profile_root
                or target.is_symlink()):
            return False
        if profile_root.is_symlink() or profile_root.parent.is_symlink():
            return False
        try:
            from agents.core.install_identity import _read

            proven = _read(profile_root / "install_id") == old
        except (OSError, ValueError):
            proven = False
        if not proven or record.get("previous_install_id") not in (None, old):
            return False
        record["previous_install_id"] = old
    record["install_id"] = current
    return True


def _migration_required(record: Mapping[str, Any]) -> bool:
    """A foreign valid record must never be displayed as this install's identity."""
    from agents.core.install_identity import ID_RE, install_id

    old = str(record.get("install_id") or "")
    return bool(ID_RE.fullmatch(old) and old != install_id())


def _reported(record: dict[str, Any]) -> dict[str, Any]:
    if _migration_required(record):
        return {**record, "migration_required": True, "migration_reason":
                "activation identity differs from this install; reconcile the profile and re-pair"}
    return record


def mark_installed(
    path: str | Path | None = None, *, now: float | None = None, inferred: bool = False
) -> dict[str, Any]:
    """Start the clock. Idempotent — a second call never restarts it.

    ``inferred``: this is not the installation, only the first moment there was a clock.
    It reports a *shorter* elapsed time than the truth. That direction is the honest one to
    fail in — it never invents friction that did not happen — and the record says
    ``inferred_at_boot`` so a reader knows the start was reconstructed.
    """
    with _lock:
        return _mark_installed(path, now, inferred)


def _mark_installed(path: str | Path | None, now: float | None, inferred: bool) -> dict[str, Any]:
    target = store_path(path)
    existing = _read(target)
    if existing is not None:
        if _adopt_install_id(existing, target):
            _write(target, existing)
        return _reported(existing)
    from agents.core.install_identity import install_id

    if target.exists() and not _emptied(target):
        # H689: a record that cannot be read is kept, never re-minted over: the clock
        # it holds is the owner's, and a new one would restart it under a new id.
        logger.warning("activation clock at %s is unreadable; left as it is", target)
        return {"schema": SCHEMA, "install_id": install_id(), "installed_at": None,
                "inferred_at_boot": False, "activated": None, "unreadable": True}
    moment = time.time() if now is None else float(now)
    record = {
        "schema": SCHEMA,
        "install_id": install_id(),   # H689: the durable install id (None when unavailable)
        "installed_at": moment,
        "inferred_at_boot": inferred,
        "activated": None,
    }
    _write(target, record)
    logger.info("activation clock started: install %s", record["install_id"])
    return record


def infer_install_at_boot(
    path: str | Path | None = None, *, now: float | None = None
) -> dict[str, Any]:
    """Start the clock at boot when the bootstrap did not. Marks it as inferred."""
    return mark_installed(path, now=now, inferred=True)


def start_at_install(
    path: str | Path | None = None, *, now: float | None = None
) -> tuple[str, dict[str, Any]]:
    """The installer's step: ``(what happened, the record)``.

    ``started`` · ``started_late`` (a hub has already used this folder, so this is an update
    of an install that had no clock: inferred) · ``kept`` (it has one, which no update
    resets) · ``unreadable`` (left as it is).
    """
    target = store_path(path)
    if _read(target) is not None:
        return "kept", mark_installed(path, now=now)
    late = any((target.parent / name).exists() for name in _USED_BEFORE)
    record = mark_installed(path, now=now, inferred=late)
    if record.get("unreadable"):
        return "unreadable", record
    return ("started_late" if late else "started"), record


def record_first_action(
    task: Any,
    path: str | Path | None = None,
    *,
    now: float | None = None,
) -> dict[str, Any] | None:
    """Record the first owner-accepted governed action, once.

    Returns the activation record when this call is the one that recorded it, and
    ``None`` otherwise — including when the task does not qualify. Callers can wire
    this into every decision without checking anything first: the rules live here,
    so there is one place to read them and no chance of two callers disagreeing.
    """
    decided_by = str(getattr(task, "decided_by", "") or "").strip().lower()
    decision = str(getattr(task, "decision", "") or "").strip().lower()
    if decided_by in MACHINE_DECIDERS or decision not in HUMAN_DECISIONS:
        # Auto-approved by policy is not the owner choosing to trust the product.
        return None
    with _lock:
        return _record_first_action(task, path, now, decided_by, decision)


def _record_first_action(task: Any, path: str | Path | None, now: float | None,
                         decided_by: str, decision: str) -> dict[str, Any] | None:
    target = store_path(path)
    record = _read(target)
    if record is None:
        # No install record at all. Rather than dropping the activation, start the
        # clock now and mark it inferred — the elapsed time will read as ~0, which
        # is visibly wrong in the honest direction and is flagged as inferred.
        record = infer_install_at_boot(target, now=now)
    if record.get("unreadable"):
        return None   # H689: never write over a record that cannot be read
    if _adopt_install_id(record, target):
        _write(target, record)
    if _migration_required(record):
        return None
    if record.get("activated"):
        return None  # the first is the first

    moment = time.time() if now is None else float(now)
    elapsed = max(0.0, moment - _epoch(record.get("installed_at"), moment))
    record["activated"] = {
        "at": moment,
        "seconds": elapsed,
        "band": _band(elapsed),
        "task_id": getattr(task, "id", None),
        "task_kind": str(getattr(task, "kind", "") or "")[:64],
        "decided_by": decided_by[:64],
        "decision": decision,
    }
    _write(target, record)
    logger.info(
        "activation: first governed action accepted after %.1fs (%s)",
        elapsed, record["activated"]["band"],
    )
    return record


def note_decision(task: Any) -> None:
    """:func:`record_first_action` for the places a person's answer lands: the answer has
    already been given, so a clock that cannot be written never fails it. *task* may be a
    function that reads the task: then a read that fails does not fail the answer either."""
    try:
        record_first_action(task() if callable(task) else task)
    except Exception:  # noqa: BLE001 - a metric, not the decision
        logger.debug("activation record skipped", exc_info=True)


def activation_state(
    path: str | Path | None = None, *, now: float | None = None
) -> dict[str, Any]:
    """The metric, in the shape the north-star and the HUD read.

    Never-activated is a *reported state* carrying how long it has been, not an
    absent field: "nobody has activated, and it has been three days" is the
    finding, and a blank is that same fact with the urgency taken out.
    """
    record = _read(store_path(path))
    return _state(record, now, migration_required=record is not None and _migration_required(record))


def _state(record: Mapping[str, Any] | None, now: float | None, *,
           migration_required: bool) -> dict[str, Any]:
    moment = time.time() if now is None else float(now)
    if record is None:
        return {
            "schema": SCHEMA,
            "installed": False,
            "activated": False,
            # Not zero seconds: nothing has been measured, which is different from
            # having measured an instant activation.
            "seconds": None,
            "band": None,
            "reason": "no install record — the activation clock has not started",
        }
    installed_at = _epoch(record.get("installed_at"), moment)
    activated = record.get("activated")
    identity_fields = ({"install_id": None, "migration_required": True,
                        "migration_reason": "activation identity differs from this install; reconcile the profile and re-pair"}
                       if migration_required else {"install_id": record.get("install_id")})
    if not activated:
        waiting = max(0.0, moment - installed_at)
        return {
            "schema": SCHEMA,
            "installed": True,
            **identity_fields,
            "installed_at": installed_at,
            "inferred_start": bool(record.get("inferred_at_boot")),
            "activated": False,
            "seconds": None,
            "band": None,
            "waiting_seconds": waiting,
            "waiting_band": _band(waiting),
            "reason": ("activation identity migration required" if migration_required
                       else "no owner-accepted governed action yet"),
        }
    return {
        "schema": SCHEMA,
        "installed": True,
        **identity_fields,
        "installed_at": installed_at,
        "inferred_start": bool(record.get("inferred_at_boot")),
        "activated": True,
        "seconds": _epoch(activated.get("seconds"), 0.0),
        "band": activated.get("band"),
        "activated_at": activated.get("at"),
        "task_kind": activated.get("task_kind"),
        "decision": activation_decision(activated),
    }


def shareable(state: Mapping[str, Any]) -> dict[str, Any]:
    """What a feedback file may say about the clock: durations and yes or no.

    Built from an :func:`activation_state` answer field by field, so an id, a task or a date
    is in it only if someone adds it here. A clock that cannot be used answers ``measured``
    false and ``activated`` null: "nobody can tell" is not "never".
    """
    if state.get("installed") is not True or state.get("migration_required"):
        why = ("the activation clock belongs to another install" if state.get("migration_required")
               else "this install has no activation clock")
        return {"measured": False, "activated": None, "seconds": None, "waiting_seconds": None,
                "inferred_start": None, "reason": why}
    return {"measured": True, "activated": bool(state.get("activated")), "seconds": state.get("seconds"),
            "waiting_seconds": state.get("waiting_seconds"),
            "inferred_start": bool(state.get("inferred_start")), "reason": None}


def shareable_from(folder: str | Path, *, now: float | None = None) -> dict[str, Any]:
    """:func:`shareable` for the clock in one data folder, reading only that folder.

    :func:`activation_state` compares the clock with this process's own install and mints an
    id when there is none; a reader of another folder must do neither."""
    from agents.core.install_identity import ID_FILE
    from agents.core.install_identity import _read as read_id

    target = Path(folder) / _DEFAULT_FILE
    record = _read(target)
    if record is None and target.exists() and not _emptied(target):
        return shareable({}) | {"reason": "the activation clock cannot be read"}
    try:
        own = read_id(Path(folder) / ID_FILE)
    except (OSError, ValueError):
        own = None
    # A profile from before the shared id keeps its own id file; its clock names both.
    known = {str((record or {}).get(key) or "") for key in ("install_id", "previous_install_id")} - {""}
    return shareable(_state(record, now, migration_required=bool(own and known and own not in known)))


def activation_decision(activated: Mapping[str, Any]) -> str:
    """"accepted by owner" — who and how, in one readable phrase."""
    who = str(activated.get("decided_by") or "").strip() or "someone"
    how = str(activated.get("decision") or "").strip() or "decided"
    return f"{how} by {who}"


__all__ = [
    "BANDS",
    "HUMAN_DECISIONS",
    "MACHINE_DECIDERS",
    "SCHEMA",
    "activation_decision",
    "activation_state",
    "infer_install_at_boot",
    "mark_installed",
    "note_decision",
    "record_first_action",
    "shareable",
    "shareable_from",
    "start_at_install",
    "store_path",
]
