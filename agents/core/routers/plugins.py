"""Plugin registry endpoints — extracted from web.py (CLN-3).

Covers the `/plugins` surface: list registered plugins with status, and the
admin-guarded per-plugin enable/disable toggle.

The orchestrator (which owns `permission_gate.plugins`) is resolved at request
time via `get_orch()` (late binding to `web.orch`), matching the other extracted
routers. Behavior is unchanged — no singleton lives here.
"""

import asyncio
import contextlib
import json
import logging
import time

from core.log_safe import log_safe
from fastapi import APIRouter, Depends, HTTPException, Path, Request
from pydantic import BaseModel, ConfigDict, Field, field_validator

from agents.core.app_state import get_orch
from agents.core.plugins.honesty import check_bridges, failure_of, honesty_for
from agents.core.plugins.honesty import degradation_info as _plugin_degradation
from agents.core.plugins.honesty import live_plugin_for as _live_plugin_for
from agents.core.plugins.honesty import runtime_configuration as _plugin_runtime_configuration
from agents.core.routers._component import require_component
from agents.core.routers._deps import admin_guard, user_guard
from agents.core.web_helpers import nocache_json

from .skill_setup import WRITE_GUARDS

router = APIRouter(tags=["plugins"])

logger = logging.getLogger("jarvis.web")

# _plugin_runtime_configuration / _plugin_degradation / _live_plugin_for moved to
# agents.core.plugins.honesty (as runtime_configuration / degradation_info /
# live_plugin_for) so the capability registry can share the exact same resolution
# logic instead of re-deriving it — re-imported here under their prior names so
# nothing else in this module (or its tests) has to change.


@router.get("/plugins")
async def list_plugins():
    """Return all registered plugins with status."""
    orch = get_orch()
    if orch is None or orch.permission_gate is None:
        return nocache_json({"plugins": [], "total": 0})
    gate = orch.permission_gate
    await check_bridges(orch)
    plugins = []
    for _pid, manifest in gate.plugins.items():
        live_plugin = _live_plugin_for(orch, manifest.id)
        configured, configuration_source = _plugin_runtime_configuration(live_plugin)
        degradation = _plugin_degradation(live_plugin)
        plugins.append({
            "id": manifest.id,
            "name": manifest.name,
            "version": manifest.version,
            "description": manifest.description,
            "network_access": manifest.network_access.value,
            "data_scope": manifest.data_scope.value,
            "allowed_domains": manifest.allowed_domains,
            "agents_served": manifest.agents_served,
            "enabled": manifest.enabled,
            "configured": configured,
            "configuration_source": configuration_source,
            # Runtime honesty verdict the HUD badges render: live vs mock/degraded,
            # plus exactly what the owner must configure to make it live.
            "honesty": honesty_for(manifest.id, configured, configuration_source,
                                   degraded=degradation is not None,
                                   degraded_reason=(degradation or {}).get("reason", ""),
                                   degraded_needs=(degradation or {}).get("needs"),
                                   failed=failure_of(orch, manifest.id)),
            # Honesty layer (Live-vs-Plumbing): True when this plugin's calls
            # would currently return mock data instead of touching the real
            # service — so the HUD can badge it rather than read as live.
            "degraded": degradation is not None,
            "degraded_reason": (degradation or {}).get("reason", ""),
            "degraded_needs": list((degradation or {}).get("needs", [])),
            # CDX-11 — least-privilege posture: whether this plugin's "all" wildcard
            # is currently withheld (external-write under hardening), plus any
            # owner-declared per-agent grants.
            "wildcard_restricted": gate.wildcard_restricted(manifest.id),
            "grants": gate.grants(manifest.id),
            # H610: an update gave it permissions that the owner has not reviewed; they are not in force.
            "waits_for_review": manifest.id in gate.waiting,
        })
    live = sum(1 for p in plugins if p["honesty"]["status"] == "live")
    return nocache_json({
        "plugins": plugins,
        "total": len(plugins),
        "least_privilege": gate.least_privilege,
        # At-a-glance honesty rollup for the HUD: how many plugins are actually
        # live vs still running in a mock/degraded fallback awaiting config.
        "honesty_summary": {"live": live, "needs_config": len(plugins) - live},
        # H285: the plugins the owner's load set switched off at boot.
        "load_set": _load_set_status(),
    })


def _load_set_status() -> dict:
    from agents.core import load_set

    return load_set.status("plugins")


@router.put("/plugins/{plugin_id}/toggle", dependencies=[Depends(admin_guard)])
async def toggle_plugin(plugin_id: str):
    """Toggle a plugin's enabled state."""
    orch = get_orch()
    manifest = orch.permission_gate.plugins.get(plugin_id)
    if not manifest:
        raise HTTPException(status_code=404, detail=f"Plugin '{plugin_id}' not found")
    from agents.core import safe_mode

    if safe_mode.enabled():
        # H490: plugins stay off in safe mode, and the saved choice is not rewritten.
        return nocache_json({"id": plugin_id, "error": safe_mode.REASON,
                             "message": "plugins cannot be switched in safe mode; restart normally first"},
                            status_code=409)
    gate = orch.permission_gate
    if manifest.enabled or (gate.held(plugin_id) and gate.wanted(plugin_id)):
        gate.disable(plugin_id)
        action = "disabled"
    elif gate.held(plugin_id):          # H610
        return nocache_json({"id": plugin_id, "enabled": False, "reason": "review_first", "error": gate.refusal(plugin_id)},
                            status_code=409)
    else:
        orch.permission_gate.enable(plugin_id)
        action = "enabled"
    # H285: kept across a restart, in the owner's load set.
    from agents.core import load_set

    try:
        changed = load_set.persist_plugin(plugin_id, manifest.enabled)
    except Exception:  # noqa: BLE001 - the live toggle stands; say it was not kept
        logger.warning("Plugin %s toggle not persisted", log_safe(plugin_id), exc_info=True)
        changed = []
    if not await _audit_toggle(plugin_id, action, changed) and manifest.enabled:
        # Never widened unrecorded (as the H329 skill switch): back off, live and kept.
        orch.permission_gate.disable(plugin_id)
        try:
            restored = bool(load_set.persist_plugin(plugin_id, False))
        except Exception:  # noqa: BLE001
            logger.warning("Plugin %s toggle not restored", log_safe(plugin_id), exc_info=True)
            restored = False
        return nocache_json({"id": plugin_id, "enabled": False, "reason": "audit_failed", "restored": restored,
                             "error": "switching a plugin back on is recorded in the audit log, "
                                      "which could not be written; it was not switched on"}, status_code=503)
    logger.info("Plugin %s %s", log_safe(plugin_id), action)
    # The lists only switch off: one that Nerva ships switched off is off again after a restart.
    kept = bool(changed) and (not manifest.enabled or _shipped_on(plugin_id))
    return nocache_json({"id": plugin_id, "enabled": manifest.enabled, "action": action, "persisted": kept})


def _shipped_on(plugin_id: str) -> bool:
    from agents.core.plugin_gate import BUILTIN_PLUGINS

    shipped = BUILTIN_PLUGINS.get(plugin_id)
    return shipped is None or shipped.enabled


@router.get("/api/plugins/permissions", dependencies=[Depends(admin_guard)])
async def plugin_permission_list():
    """H610: every plugin (shipped, extension, UI plugin) in one row shape: what it may do, whether it
    is on, what waits for the owner, and how it is switched off or removed."""
    from agents.core import plugin_permissions
    from agents.core.extensions import lifecycle

    orch, _gate, error = require_component("permission_gate", "the plugin gate is not available")
    if error is not None:
        return error
    with contextlib.suppress(lifecycle.LifecycleRefused):              # the list names the reason itself
        await lifecycle.settled(getattr(orch, "acquisition", None))    # composed here, on the loop
    return nocache_json(await asyncio.to_thread(plugin_permissions.inventory, orch))


class PluginReviewBody(BaseModel):
    """The permissions the owner was shown, by their digest."""

    model_config = ConfigDict(extra="forbid", strict=True)
    digest: str = Field(pattern=r"^[0-9a-f]{64}$")


@router.post("/api/plugins/permissions/{plugin_id}/review", dependencies=WRITE_GUARDS)
async def plugin_permission_review(body: PluginReviewBody, plugin_id: str = Path(max_length=64)):
    """H610: the owner reviewed what a shipped plugin asks for since an update; put it in force."""
    from agents.core import plugin_permissions, safe_mode

    _orch, gate, error = require_component("permission_gate", "the plugin gate is not available")
    if error is not None:
        return error
    if safe_mode.enabled():
        return nocache_json({"ok": False, "reason": safe_mode.REASON,
                             "detail": "plugins cannot be reviewed in safe mode; restart normally first"}, status_code=409)
    waiting = gate.waiting.get(plugin_id)
    if waiting is None and gate.declared(plugin_id) is not None:
        return nocache_json({"ok": True, "id": plugin_id, "changed": False, "enabled": gate.wanted(plugin_id)})
    try:
        what = ", ".join(plugin_permissions.words(item) for item in waiting.added) if waiting else ""
        plugin_permissions.check_seen(gate, plugin_id, body.digest)
        # Never widened unrecorded, as for the toggle.
        if not await _audit_toggle(plugin_id, "reviewed", [f"plugins/permissions.json, for: {what}"]):
            raise plugin_permissions.ReviewRefused("audit_failed", (
                "a review is recorded in the audit log, which could not be written; nothing changed"))
        await asyncio.to_thread(plugin_permissions.keep_review, gate, plugin_id, body.digest)
    except plugin_permissions.ReviewRefused as exc:
        if exc.reason == "not_kept":            # the audit row above said it was
            await _audit_toggle(plugin_id, "review_not_kept", [])
        status = {"not_found": 404, "permissions_moved": 409}.get(exc.reason, 503)
        return nocache_json({"ok": False, "reason": exc.reason, "detail": exc.detail}, status_code=status)
    gate.release(plugin_id)
    logger.info("Plugin %s reviewed", log_safe(plugin_id))
    return nocache_json({"ok": True, "id": plugin_id, "changed": True, "enabled": gate.plugins[plugin_id].enabled})


async def _audit_toggle(plugin_id: str, action: str, changed: list[str]) -> bool:
    """H285 review: the toggle writes durable settings, so it leaves a SETTINGS_CHANGE
    row naming the plugin and the keys it kept the choice in (as AUD-8 does for the
    settings page). Whether the row was written."""
    orch = get_orch()
    audit = getattr(orch, "audit", None) if orch else None
    if audit is None:
        return False
    from agents.core.security.types import SecurityEvent, SecurityEventType

    try:
        await asyncio.to_thread(audit.log, SecurityEvent(
            event_type=SecurityEventType.SETTINGS_CHANGE,
            timestamp=time.time(),
            content_preview=f"plugin {plugin_id} {action}; kept in: {sorted(changed) or 'nothing (not persisted)'}",
            action_taken=f"plugin_{action}",
        ))
    except Exception:  # noqa: BLE001
        logger.warning("Plugin %s toggle: the audit row could not be written", log_safe(plugin_id), exc_info=True)
        return False
    return True


@router.get("/api/plugins/extensions", dependencies=[Depends(user_guard)])
async def inspect_extensions():
    """Read extension metadata without loading, installing or promoting packages."""
    from agents.core.extensions.doctor import inspect_acquisition

    _, runtime, error = require_component("acquisition", "extension acquisition not available")
    if error is not None:
        return error
    return nocache_json(inspect_acquisition(runtime))


class ExtensionConsentBody(BaseModel):
    """The owner grants against a manifest they submitted, not against an id.

    That is the whole point of the consent hash: consenting to *an extension* would
    be consenting to whatever it declares next. Consenting to this exact document
    is a decision that can be checked later.
    """

    model_config = ConfigDict(extra="forbid")

    manifest: dict
    revoke: bool = False
    # H570: read the consent screen (risk sentences and the diff against what was
    # agreed before) without recording anything.
    preview: bool = False
    # H570: grant only these declared capabilities and leave the rest off. Absent
    # grants every declared capability. Only a grant may name them.
    capabilities: list[str] | None = Field(default=None, max_length=8)


class ExtensionInstallBody(BaseModel):
    """H566: a third-party author's extension, read by the owner's CLI and sent as text.

    The hub never reads a path from a request: the descriptor and the two files arrive
    in the body, bounded, and go through the acquisition pipeline to an approval card.
    """

    model_config = ConfigDict(extra="forbid")

    manifest: dict
    source: str = Field(..., max_length=64 * 1024)
    test: str = Field(..., max_length=64 * 1024)
    provenance: dict | None = None
    # H028: this is an update of the installed version named here, so an older one, the same
    # package or one that is not installed is refused before any container runs.
    updates: str | None = Field(default=None, min_length=1, max_length=64)
    # H571: the signed pack this one is a member of, and the key of its publisher that the owner named.
    # The hub checks the signature and the pins itself.
    pack: str | None = Field(default=None, max_length=1024 * 1024)
    publisher: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")

    @field_validator("manifest", "provenance")
    @classmethod
    def _bounded(cls, value, info):
        """The descriptor is capped like a descriptor file (64 KiB) and the owner-asserted
        provenance at 1 KiB, before anything parses them."""
        if value is None:
            return value
        limit = 64 * 1024 if info.field_name == "manifest" else 1024
        try:
            size = len(json.dumps(value, ensure_ascii=False).encode("utf-8"))
        except (TypeError, ValueError, RecursionError):
            raise ValueError("unserializable") from None
        if size > limit:
            raise ValueError("too large")
        return value


def _extension_sandbox_runner():
    """Sandbox command runner override — ``None`` selects the real Docker runner
    (module-level so hermetic tests inject one, as the acquisition drive route does)."""
    return None


class ExtensionActivateBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    manifest: dict
    # H356: activate only this exact package; the agreement does not cover the version or the code.
    package_hash: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")


def _extension_manifest(body):
    from agents.core.extensions.manifest import ManifestError, parse_manifest

    try:
        return parse_manifest(body.manifest), None
    except ManifestError as exc:
        return None, nocache_json({"ok": False, "reason": str(exc)}, status_code=422)


def _extension_restart_status(source, extension_id, *, failure="save_failed"):
    getter = getattr(source, "extension_restoration_status", None)
    if not callable(getter):
        getter = getattr(source, "restoration_status", None)
    if not callable(getter):
        return {"state": "not_configured"}
    try:
        status = getter(extension_id)
        state = status.get("state") if isinstance(status, dict) else None
        if state in {"not_configured", "unknown", "saved", "save_failed", "removed", "remove_failed"}:
            return {"state": state}
    except Exception:
        return {"state": failure}
    return {"state": failure}


def _extension_menu_refresh(orch):
    manager = getattr(orch, "channel_manager", None)
    if manager is None:
        return
    try:
        manager.queue_command_menu_refresh(owner_current=lambda: (
            get_orch() is orch and getattr(orch, "channel_manager", None) is manager))
    except Exception:
        logger.warning("Extension commands changed; menu refresh could not be queued")


async def withdraw_consent(app, extension_id: str) -> dict:
    """Take the owner's agreement back, for the consent route and for a removal (H028).

    It also takes the tools off the surface, if a runtime is composed: a grant the owner took
    back must not stay callable."""
    from agents.core.extensions.consent import ExtensionConsentStore

    removed = ExtensionConsentStore().revoke(extension_id)
    packaged = getattr(app.state, "packaged_channels", None)
    if packaged is not None:
        try:
            await packaged.withdraw(extension_id)    # H091: a messenger it added stops at once
        except Exception:       # each of its requests asks for the consent as well, which is gone
            logger.warning("Extension consent revoked; its channels are not confirmed as closed", exc_info=True)
    orch, acquisition, error = require_component("acquisition", "extension acquisition not available")
    status = {"state": "remove_failed"}
    if error is None and callable(getattr(acquisition, "deactivate_extension", None)):
        try:
            await acquisition.deactivate_extension(extension_id)
            status = _extension_restart_status(acquisition, extension_id, failure="remove_failed")
        except Exception:
            logger.warning("Extension consent revoked; runtime cleanup unconfirmed")
    else:
        # Consent withdrawal is durable even when no runtime has been composed.
        from agents.core.extensions.activation_hints import ActivationHintStore

        try:
            ActivationHintStore().remove(extension_id)
            status = {"state": "removed"}
        except Exception:
            logger.warning("Extension consent revoked; restart hint removal unconfirmed")
        if error is None:
            runtime = acquisition.extensions()
            if runtime is not None:
                await runtime.deactivate(extension_id)
    if error is None:
        _extension_menu_refresh(orch)
    return {"revoked": removed, "restart_restore": status}


@router.post("/api/plugins/extensions/consent", dependencies=[Depends(admin_guard)])
async def extension_consent(body: ExtensionConsentBody, request: Request):
    """Record or withdraw the owner's consent to exactly these declarations."""
    from agents.core.extensions.consent import ExtensionConsentStore

    manifest, refusal = _extension_manifest(body)
    if refusal is not None:
        return refusal
    if body.capabilities is not None and (body.preview or body.revoke):
        return nocache_json({"ok": False, "reason": "capabilities_only_when_granting"}, status_code=422)
    store = ExtensionConsentStore()
    if body.preview:
        if body.revoke:
            return nocache_json({"ok": False, "reason": "preview_with_revoke"}, status_code=422)
        from agents.core.extensions.capabilities import consent_screen

        decision = store.check(manifest).as_dict()
        return nocache_json({"ok": True, "preview": True, "revoked": False, **decision,
                             "screen": consent_screen(manifest, decision)})
    if body.revoke:
        done = await withdraw_consent(request.app, manifest.id)
        return nocache_json({"ok": True, **done, **store.check(manifest).as_dict()})
    try:
        decision = store.grant(manifest, capabilities=body.capabilities)
    except ValueError as exc:
        return nocache_json({"ok": False, "reason": str(exc)}, status_code=422)
    # H615: an event it is being told under what was agreed before ends now, if that changed.
    _orch, acquisition, error = require_component("acquisition", "extension acquisition not available")
    runtime = getattr(acquisition, "extension_runtime", None) if error is None else None
    if callable(getattr(runtime, "stop_outdated_deliveries", None)):
        runtime.stop_outdated_deliveries(manifest.id)
    return nocache_json({"ok": True, "revoked": False, **decision.as_dict()})


@router.post("/api/plugins/extensions/install", dependencies=[Depends(admin_guard)])
async def extension_install(body: ExtensionInstallBody):
    """Verify an authored extension in the sandbox and queue the owner's install card.

    Nothing is installed here: a person must accept the ``extensions.install`` card, and
    the installed package still needs consent and activation before anything is callable.
    """
    from agents.core.extensions.submission import SubmissionError, from_parts, submit, vouch

    try:
        authored = from_parts(body.manifest, body.source, body.test, body.provenance)
        authored = await asyncio.to_thread(vouch, authored, body.pack, body.publisher)
    except SubmissionError as exc:
        return nocache_json({"ok": False, "reason": exc.reason, "detail": exc.detail[:200]}, status_code=422)
    orch, acquisition, error = require_component("acquisition", "extension acquisition not available")
    if error is not None:
        return error
    try:
        result = await submit(acquisition, authored, orch=orch, runner=_extension_sandbox_runner(),
                              updates=body.updates)
    except SubmissionError as exc:
        unavailable = {"acquisition_unavailable", "approval_queue_unavailable", "install_requests_unavailable"}
        return nocache_json({"ok": False, "reason": exc.reason, "detail": exc.detail[:200]},
                            status_code=503 if exc.reason in unavailable else 422)
    return nocache_json({"ok": True, **result})


@router.post("/api/plugins/extensions/activate", dependencies=[Depends(admin_guard)])
async def extension_activate(body: ExtensionActivateBody):
    """Prove the declared surface in the sandbox, then expose its tools and commands."""
    from agents.core.extensions.runtime import ExtensionRuntimeError

    manifest, refusal = _extension_manifest(body)
    if refusal is not None:
        return refusal
    orch, acquisition, error = require_component("acquisition", "extension acquisition not available")
    if error is not None:
        return error
    runtime = acquisition.extensions()
    if runtime is None:
        # This admin request explicitly asks to activate; inspection/startup never
        # enters promotion composition merely to display a command route.
        prepare = getattr(acquisition, "ensure_promotion", None)
        if callable(prepare):
            try:
                prepare()
                runtime = acquisition.extensions()
            except Exception:
                logger.warning("Extension activation composition unavailable")
    if runtime is None:
        return nocache_json({"ok": False, "reason": "extensions_unavailable"}, status_code=503)
    try:
        activation = await runtime.activate(
            manifest, **({"expected_package_hash": body.package_hash} if body.package_hash else {}))
    except ExtensionRuntimeError as exc:
        # Bounded reason codes only; nothing the extension printed reaches here.
        return nocache_json({"ok": False, "reason": exc.reason}, status_code=422)
    _extension_menu_refresh(orch)
    return nocache_json({"ok": True, "activation": activation.as_dict(),
                         "restart_restore": _extension_restart_status(runtime, manifest.id)})
