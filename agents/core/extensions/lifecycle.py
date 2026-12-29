"""One installed extension from the owner's side: what it asked for against what it got, where it
came from, and how all of it goes away again (H028).

Installing is :mod:`.submission`, agreeing is :mod:`.consent`, running is :mod:`.runtime`; this
module reads across them. Nothing here grants anything. Removing only takes away, so the owner's
own command is enough and no card is asked for. Every step of it can be done twice: when the disk
refuses in the middle, nothing of the extension can run any more and the next call finishes.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
from collections.abc import Awaitable, Callable
from typing import Any

from . import descriptors
from .manifest import _NAME as NAME
from .submission import (
    SubmissionError,
    _audit,
    close_requests,
    forget_descriptors,
    settled_broker,
    waiting_cards,
)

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


async def settled(acquisition: Any) -> Any:
    """:func:`opened`, with what a crash left half installed finished or taken back first. A store that
    cannot do that now is no reason to show nothing."""
    broker = opened(acquisition)
    try:
        await settled_broker(acquisition)
    except Exception:  # noqa: BLE001 - asked again at the next look
        logger.warning("an interrupted extension install is not settled yet", exc_info=True)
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


def needed_by(broker: Any, ident: str, *, other_than: str | None = None) -> list[str]:
    """The installed extensions whose descriptor requires *ident*; with *other_than*, those that need
    another version of it than that one."""
    return sorted(record.name for record in broker.packages.list_records() if record.name != ident
                  for kept in [descriptors.read(record.manifest)]
                  if kept and dict(kept.manifest.extension_requires).get(ident, other_than) != other_than)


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
            "versions": [{"version": item.version, "package_hash": item.package_hash, "status": item.status,
                          "installed_at": item.installed_at}
                         for item in broker.packages.list_records(include_retained=True) if item.name == ident],
            "observer": _observer(record), "needed_by": needed_by(broker, ident)}


def _observer(record: Any) -> dict | None:
    """What the installed package did not take of its events since the hub started; None when all is well."""
    from .events import EXTENSION_EVENTS

    row = (EXTENSION_EVENTS.bus.trouble if EXTENSION_EVENTS.bus else {}).get(record.name)
    if row is None or row["package_hash"] != record.package_hash:
        return None
    return {key: row[key] for key in ("failed", "dropped", "reason")}


def files(acquisition: Any, ident: str) -> dict:
    """The author's three files of an installed extension. Only while they are what this hub signed and
    its descriptor is kept, so a copy is exactly the package the owner accepted."""
    broker = opened(acquisition)
    record = _found(broker, ident)
    if record is None:
        raise LifecycleRefused("not_installed", f"{ident} is not installed")
    kept = descriptors.read(record.manifest)
    if kept is None:
        raise LifecycleRefused("descriptor_not_kept", f"Nerva has not kept the descriptor of {ident}, so it cannot give the "
                                                      "extension out; install it again from its folder")
    try:
        texts = {name: (record.path / name).read_bytes().decode("utf-8") for name in ("main.py", "test_generated.py")}
        signed = {row["path"]: row["sha256"] for row in record.manifest["files"]}
        same = all(hashlib.sha256(text.encode("utf-8")).hexdigest() == signed[name] for name, text in texts.items())
    except (OSError, UnicodeDecodeError):
        same = False
    if not same or not broker.packages.intact(record):
        raise LifecycleRefused("package_damaged", f"the files of {ident} are not what this hub signed")
    return {"id": ident, "version": record.version, "package_hash": record.package_hash, "descriptor": kept.descriptor,
            "source": texts["main.py"], "test": texts["test_generated.py"]}


async def rollback(acquisition: Any, ident: str, *, orch: Any, package_hash: str, to: str) -> dict:
    """Bring back the kept version *to* in place of the installed *package_hash*, both by the hash the
    owner saw. He accepted a card for it once, so none is asked for again; it runs after he activates
    it, and after he agrees when it declares other things than he agreed to."""
    from agents.core.acquisition.package_store import PackageStoreError
    from agents.core.acquisition.promotion import PromotionError, SigningKeyUnusable

    broker = await settled(acquisition)
    record = _found(broker, ident)
    if record is None:
        raise LifecycleRefused("not_installed", f"{ident} is not installed")
    if record.package_hash != package_hash:
        raise LifecycleRefused("package_moved", f"another version of {ident} was installed since you looked; look again")
    target = broker.packages.kept(ident, to)
    if target is None or not _is_extension(target):
        raise LifecycleRefused("version_not_kept", f"that version of {ident} is not kept here, so it cannot come back; "
                                                   "install it again")
    if needed := needed_by(broker, ident, other_than=target.version):
        raise LifecycleRefused("needed_by_another", f"{', '.join(needed)} needs another version of {ident} than "
                                                    f"{target.version}; change that one first")
    try:
        await acquisition.rollback(ident, to)
    except SigningKeyUnusable as exc:
        raise LifecycleRefused("signing_store_unavailable", str(exc)) from exc
    except (PromotionError, PackageStoreError) as exc:
        raise LifecycleRefused("rollback_refused", f"{ident} {target.version} cannot come back: {exc}. "
                                                   f"{record.version} stays installed") from exc
    _audit(orch, "owner", "extension.rollback", f"extension {ident} went back from {record.version} to {target.version}",
           {"extension": ident, "version": target.version, "from_version": record.version, "package_hash": to})
    kept = descriptors.read(target.manifest)
    return {"restored": ident, "version": target.version, "from_version": record.version, "package_hash": to,
            "consent": _consent(acquisition).check(kept.manifest).as_dict()["consent"] if kept else None}


async def remove(acquisition: Any, ident: str, *, orch: Any, withdraw: Callable[[str], Awaitable[dict]],
                 package_hash: str | None = None) -> dict:
    """Take an extension away: its waiting card, the agreement, what runs of it, its restart hint,
    every version of its package and its descriptor. *withdraw* is the hub's own way to take an
    agreement back (``routers/plugins.withdraw_consent``). *package_hash* is the one the owner saw."""
    if NAME.fullmatch(ident) is None:
        raise LifecycleRefused("not_installed", "that is no extension id")
    broker = await settled(acquisition)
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


__all__ = ["LifecycleRefused", "files", "leftovers", "listing", "needed_by", "opened", "remove", "rollback", "settled", "show"]
