"""One installed extension from the owner's side: what it asked for against what it got, where it
came from, and how all of it goes away again (H028).

Installing is :mod:`.submission`, agreeing is :mod:`.consent`, running is :mod:`.runtime`; this
module reads across them. Nothing here grants anything. Removing only takes away, so the owner's
own command is enough and no card is asked for. Every step of it can be done twice: when the disk
refuses in the middle, nothing of the extension can run any more and the next call finishes.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from typing import Any

from . import descriptors
from .manifest import _NAME as NAME
from .submission import SubmissionError, _audit, close_requests, forget_descriptors, waiting_cards

logger = logging.getLogger("jarvis.extensions.lifecycle")

OWNER_SUBMITTED = "owner-submitted"


class LifecycleRefused(ValueError):
    """A reason code for a program and a sentence of ours for a person."""

    def __init__(self, reason: str, detail: str):
        super().__init__(reason)
        self.reason = reason
        self.detail = detail


def opened(acquisition: Any) -> Any:
    """The promotion broker, or the true reason why the installed packages cannot be read."""
    if acquisition is None:
        raise LifecycleRefused("acquisition_unavailable", "this hub has no part that keeps installed packages")
    if not acquisition.is_enabled():
        from agents.core import safe_mode

        raise LifecycleRefused("acquisition_disabled", (
            "installed packages are not opened in safe mode; restart the hub normally first" if safe_mode.enabled() else
            "installed packages are switched off (acquisition.enabled), so no extension runs. Switch it on under "
            "Build, Acquisition to look at one or remove it"))
    broker = acquisition.ensure_promotion()
    if broker is None:
        raise LifecycleRefused("acquisition_unavailable", (
            "the installed packages cannot be opened: JARVIS_ACQUISITION_SANDBOX_IMAGE has to name a container image "
            "by its sha256"))
    return broker


def _hints(acquisition: Any) -> set[str]:
    from .activation_hints import ActivationHintStore

    try:
        return {hint.manifest.id for hint in (getattr(acquisition, "activation_hints", None)
                                              or ActivationHintStore()).read_all()}
    except Exception:  # noqa: BLE001 - what cannot be read is not shown as left over
        return set()


def _consent(acquisition: Any):
    from .consent import ExtensionConsentStore

    return getattr(acquisition, "extension_consent", None) or ExtensionConsentStore()


def _is_extension(record: Any) -> bool:
    return record.manifest.get("model_route") == OWNER_SUBMITTED


def leftovers(acquisition: Any, broker: Any, orch: Any = None) -> list[dict]:
    """An agreement or a restart hint whose package is not there. One whose install card waits is
    no leftover: agreeing first is allowed."""
    held = {record.name for record in broker.packages.list_records(include_retained=True)} | set(waiting_cards(orch))
    agreed, hinted = set(_consent(acquisition).granted_ids()), _hints(acquisition)
    return [{"id": name, "consent": name in agreed, "restart": name in hinted}
            for name in sorted((agreed | hinted) - held)]


def _live(acquisition: Any, record: Any) -> tuple[list[str], list[str], bool]:
    """The tools and commands of *record* that can be called now, and whether it is active."""
    from .doctor import _activation_commands_current, _activation_shared_current

    runtime = getattr(acquisition, "extension_runtime", None)
    row = next((item for item in runtime.active() if item.manifest.id == record.name), None) if runtime else None
    if row is None or not _activation_shared_current(runtime, row, record):
        return [], [], False
    commands = list(row.surface.commands) if _activation_commands_current(runtime, row) else []
    return list(row.surface.qualified_tools), commands, True


def _row(acquisition: Any, broker: Any, record: Any, orch: Any) -> dict:
    kept = descriptors.read(record.manifest)
    decision = _consent(acquisition).check(kept.manifest).as_dict() if kept else None
    return {
        "id": record.name, "version": record.version, "status": record.status, "package_hash": record.package_hash,
        "extension": _is_extension(record),
        "signed": broker.packages.verify(record.name), "active": _live(acquisition, record)[2],
        "consent": decision, "provenance": kept.provenance if kept else None,
        "waiting_card": waiting_cards(orch).get(record.name),
    }


def listing(acquisition: Any, orch: Any = None) -> dict:
    """The installed extensions, and what was left over from ones that are gone. A capability that
    Nerva generated shares the store and is not one of them."""
    broker = opened(acquisition)
    return {"packages": [_row(acquisition, broker, record, orch) for record in broker.packages.list_records()
                         if _is_extension(record)],
            "leftovers": leftovers(acquisition, broker, orch)}


def _found(broker: Any, ident: str) -> Any:
    record = broker.packages.get(ident)
    if record is not None and not _is_extension(record):
        raise LifecycleRefused("not_an_extension", (
            f"{ident} is a capability that Nerva generated, not an extension; look at it or take it back under Build, "
            "Acquisition"))
    return record


def needed_by(broker: Any, ident: str) -> list[str]:
    """The installed extensions whose descriptor requires *ident*."""
    return sorted(record.name for record in broker.packages.list_records() if record.name != ident
                  for kept in [descriptors.read(record.manifest)]
                  if kept and ident in dict(kept.manifest.extension_requires))


def show(acquisition: Any, ident: str, orch: Any = None) -> dict:
    """Everything the owner may want to know before he agrees to an installed extension or takes it
    away. ``declared`` is None when the descriptor is not kept."""
    from .capabilities import consent_screen
    from .packs import pins

    broker = opened(acquisition)
    record = _found(broker, ident)
    if record is None:
        left = next((row for row in leftovers(acquisition, broker, orch) if row["id"] == ident), None)
        raise LifecycleRefused("not_installed", f"{ident} is not installed" + (
            f"; an agreement or a restart hint of it is left over, which `nerva extensions remove {ident}` clears"
            if left else ""))
    kept = descriptors.read(record.manifest)
    row = _row(acquisition, broker, record, orch)
    tools, commands, _active = _live(acquisition, record)
    files = {item["path"]: item["sha256"] for item in record.manifest["files"]}
    declared = None
    if kept is not None:
        screen, state = consent_screen(kept.manifest, row["consent"]), row["consent"]
        got = state.get("granted_capabilities")
        declared = {**{key: screen[key] for key in ("tools", "commands", "events", "event_risks", "channels")},
                    "capabilities": [{**{key: item[key] for key in ("id", "title", "risk")},
                                      "granted": state["consent"] == "granted" and (got is None or item["id"] in got)}
                                     for item in screen["capabilities"]]}
    return {**row, "installed_at": record.installed_at,
            "signature": {"key_id": record.signature.key_id, "key_version": record.signature.key_version},
            "source_sha256": files["main.py"], "test_sha256": files["test_generated.py"],
            "pins": pins(kept.manifest, files["main.py"], files["test_generated.py"]) if kept else None,
            "descriptor": kept.descriptor if kept else None, "declared": declared,
            "callable_tools": tools, "callable_commands": commands,
            "versions": [{"version": item.version, "package_hash": item.package_hash, "status": item.status}
                         for item in broker.packages.list_records(include_retained=True) if item.name == ident],
            "needed_by": needed_by(broker, ident)}


async def remove(acquisition: Any, ident: str, *, orch: Any, withdraw: Callable[[str], Awaitable[dict]],
                 package_hash: str | None = None) -> dict:
    """Take an extension away: its waiting card, the agreement, what runs of it, its restart hint,
    every version of its package and its descriptor. *withdraw* is the hub's own way to take an
    agreement back (``routers/plugins.withdraw_consent``). *package_hash* is the one the owner saw."""
    if NAME.fullmatch(ident) is None:
        raise LifecycleRefused("not_installed", "that is no extension id")
    broker = opened(acquisition)
    record = _found(broker, ident)
    held = [item for item in broker.packages.list_records(include_retained=True) if item.name == ident]
    left = next((row for row in leftovers(acquisition, broker, orch) if row["id"] == ident), None)
    if not held and left is None and ident not in waiting_cards():
        raise LifecycleRefused("not_installed", f"{ident} is not installed and nothing of it is left")
    if package_hash is not None and (record.package_hash if record else "") != package_hash:
        raise LifecycleRefused("package_moved", f"another version of {ident} was installed since you looked; look again")
    if needed := needed_by(broker, ident):
        raise LifecycleRefused("needed_by_another", f"{', '.join(needed)} needs {ident}; remove that first")
    try:
        cards = await asyncio.to_thread(close_requests, orch, broker, ident)
    except SubmissionError as exc:
        raise LifecycleRefused(exc.reason, exc.detail) from None
    kept = descriptors.read(record.manifest) if record else None
    try:
        withdrawn = await withdraw(ident)
        gone = await acquisition.remove_package(ident)
    except Exception as exc:  # noqa: BLE001 - a store or the disk; said, never taken for done
        logger.warning("removing an extension did not finish (type=%s)", type(exc).__name__, exc_info=True)
        raise LifecycleRefused("remove_incomplete", (
            f"{ident} could not be removed completely: the disk or a store of the hub refused. Ask again to finish "
            "it; the log of the hub says what refused")) from exc
    await asyncio.to_thread(forget_descriptors, broker)
    _audit(orch, "owner", "extension.remove", f"extension {ident} removed with every version of its package",
           {"extension": ident, "versions": [item.version for item in gone]})
    return {"removed": ident, "versions": [item.version for item in gone],
            "consent_withdrawn": bool(withdrawn.get("revoked")), "cards_closed": cards,
            "channels": list(kept.manifest.qualified_channels) if kept else [],
            "restart_restore": withdrawn.get("restart_restore")}


__all__ = ["LifecycleRefused", "leftovers", "listing", "needed_by", "opened", "remove", "show"]
