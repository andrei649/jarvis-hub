"""Media Director endpoints (ORIZONT 29 wave 1) — the `present()` surface.

Default-off behind ``JARVIS_MEDIA_DIRECTOR``: every endpoint answers
``enabled: false`` honestly until the owner opts in. Presents and restores are
mediated by the O27 unified action facade; when the facade is off, the routes
refuse rather than bypassing mediation. What the kernel wants a person to decide waits
as a card in the decision queue (``agents/core/media_approval.py``).
"""

from __future__ import annotations

import ipaddress
import os
import re
from pathlib import Path

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field

from agents.core.routers._deps import admin_guard, user_guard
from agents.core.security.store_seal import MaskedEdit, restore_edit
from agents.core.session_access import kept_apart
from agents.core.web_helpers import MaskedRoute, error_json, nocache_json

router = APIRouter(tags=["media"], route_class=MaskedRoute)      # H495

_director = None
_DOMAIN_RE = re.compile(
    r"^(?=.{1,253}$)(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)*"
    r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$",
    re.IGNORECASE,
)


def _configured_media_roots(env=None) -> tuple[Path, ...]:
    from agents.core.env_config import env_str

    raw = (
        env_str("JARVIS_MEDIA_ROOTS") if env is None else str(env.get("JARVIS_MEDIA_ROOTS", ""))
    ).strip()
    if not raw:
        return ()
    roots = []
    for item in raw.split(os.pathsep):
        candidate = Path(item.strip())
        if not item.strip() or not candidate.is_absolute() or not candidate.is_dir():
            return ()
        roots.append(candidate.resolve())
    return tuple(roots)


def _configured_url_allowlist(env=None) -> list[str]:
    from agents.core.env_config import env_str

    raw = (
        env_str("JARVIS_MEDIA_URL_ALLOWLIST")
        if env is None
        else str(env.get("JARVIS_MEDIA_URL_ALLOWLIST", ""))
    ).strip()
    if not raw:
        return []
    domains = []
    for item in raw.split(","):
        domain = item.strip().lower().lstrip(".")
        if not domain:
            return []
        try:
            ipaddress.ip_address(domain)
        except ValueError:
            if not _DOMAIN_RE.fullmatch(domain):
                return []
        domains.append(domain)
    return domains


def _configured_drivers(env=None) -> dict:
    """A8-iii: resolve JARVIS_MEDIA_DRIVERS (e.g. ``local_file``) to real drivers.

    Same whole-list fail-closed discipline as the sibling media env knobs — any
    unknown name yields ``{}`` so an unset/typo'd config keeps every device on
    the honest NullMediaDriver refusal. Env-only (not a settings key) because
    the director is a process-lifetime singleton; media env changes need a
    restart and a live-editable setting would lie about that."""
    from agents.core.env_config import env_str
    from agents.core.media_director import build_drivers

    raw = (
        env_str("JARVIS_MEDIA_DRIVERS") if env is None else str(env.get("JARVIS_MEDIA_DRIVERS", ""))
    )
    return build_drivers(raw)


def _configured_presence_room(env=None) -> str:
    """A8-ii: JARVIS_MEDIA_PRESENCE_ROOM — the owner's room for ``presence:auto``.

    Blank/unset keeps the presence target default-off (an honest
    ``presence_unknown`` refusal). Env-only for the same singleton-lifetime
    reason as the sibling knobs; deliberately NOT a settings key."""
    import os

    source = os.environ if env is None else env
    return str(source.get("JARVIS_MEDIA_PRESENCE_ROOM", "")).strip()


def _get_director():
    global _director
    if _director is None:
        from agents.core.app_state import get_orch
        from agents.core.browser_agent import BrowserPolicy, GovernedBrowser
        from agents.core.media_catalog import default_catalog_if_enabled
        from agents.core.media_director import MediaDirector
        from agents.core.voice.room_voice import spoken_room

        _director = MediaDirector(
            local_roots=_configured_media_roots(),
            catalog=default_catalog_if_enabled(),
            browser=GovernedBrowser(
                policy=BrowserPolicy(_configured_url_allowlist()),
            ),
            drivers=_configured_drivers(),
            # Lazy: the singleton is often built before the orchestrator exists.
            presence=lambda: getattr(get_orch(), "owner_presence", None),
            presence_room=_configured_presence_room(),
            spoken_room=spoken_room,
        )
    return _director


def _disabled_body() -> dict:
    return {
        "enabled": False,
        "hint": "set JARVIS_MEDIA_DIRECTOR=1 to enable the Media Director (O29)",
    }


def _enabled() -> bool:
    from agents.core.media_director import media_director_enabled

    return media_director_enabled()


class DeviceBody(BaseModel):
    id: str = Field(..., max_length=64)
    name: str = Field(..., max_length=120)
    kind: str = Field(..., max_length=32)
    room: str = Field("", max_length=64)
    supports: list[str] = Field(default_factory=lambda: ["play"], max_length=16)


class PresentBody(BaseModel):
    content: dict = Field(...)
    target: str = Field(..., max_length=120)
    mode: str = Field("play", max_length=16)
    privacy: str = Field("household", max_length=16)
    urgency: str = Field("normal", max_length=16)
    duration_seconds: float | None = Field(None, gt=0)


async def perform_media(capability_id: str, params: dict, *, title: str, agent: str = "jarvis",
                        origin: str = "user", authorize=None):
    """Build the request-scoped facade and bind both governed media actions. *authorize* wraps
    the kernel for a card a person already accepted (``media_approval``)."""
    from agents.core.app_state import get_orch
    from agents.core.capability_actions import CapabilityActionAPI, PerformContext
    from agents.core.kernel.binding import make_action_kernel
    from agents.core.media_director import register_media_capability

    orch = get_orch()
    kernel = make_action_kernel(orch) if orch else None
    if authorize is not None and kernel is not None:
        kernel = authorize(kernel)
    api = CapabilityActionAPI(authorizer=kernel)
    autonomy = getattr(orch, "autonomy", None)
    interrupt_budget = getattr(autonomy, "budget", None)
    register_media_capability(
        api,
        _get_director(),
        interrupt_budget=interrupt_budget,
    )
    return await api.perform(
        capability_id,
        params,
        PerformContext(agent=agent, title=title, origin=origin),
    )


async def _present_or_ask(kind: str, params: dict, *, title: str) -> dict:
    """Run the action, or put it in the decision queue when the kernel wants a person to decide."""
    result = await perform_media(f"action:{kind}", params, title=title)
    payload = _perform_payload(result)
    if result.status != "queued" or result.stage != "decision":
        return payload
    from agents.core.app_state import get_orch
    from agents.core.media_approval import request_approval

    asked = request_approval(get_orch(), _get_director(), kind, params)
    if "pending" in asked:
        return {**payload, "task_id": asked["pending"]}
    payload.pop("card", None)          # nothing waits, so there is no card to look at
    if "refusal" in asked:
        refusal = asked["refusal"]
        return {**payload, "status": "refused", "reason": refusal["reason"], "output": refusal}
    return {**payload, "status": "failed", "reason": asked["refused"],
            **({"detail": asked["detail"]} if "detail" in asked else {})}


def _perform_payload(result) -> dict:
    payload = {
        "enabled": True,
        "status": result.status,
        "reason": result.reason,
        "output": result.output,
    }
    if result.card is not None:
        payload["card"] = result.card
    return payload


@router.get("/api/media/devices", dependencies=[Depends(user_guard)])
async def media_devices():
    if not _enabled():
        return nocache_json(_disabled_body())
    return nocache_json({"enabled": True, "devices": _get_director().registry.list()})


@router.post("/api/media/devices", dependencies=[Depends(admin_guard)])
async def media_register_device(body: DeviceBody):
    """Owner-curated device registration (discovery stays a host seam)."""
    if not _enabled():
        return nocache_json(_disabled_body())
    from agents.core.media_director import MediaDevice, MediaError

    try:
        kept = next((row for row in _get_director().registry.list() if row.get("id") == body.id), {})
        body.name, body.room = restore_edit((kept.get("name", ""), kept.get("room", "")), (body.name, body.room))
    except MaskedEdit as exc:                 # H495: a device is listed with its credentials masked
        return nocache_json({"error": str(exc)}, status_code=422)
    try:
        device = _get_director().registry.register(
            MediaDevice(
                id=body.id,
                name=body.name,
                kind=body.kind,
                room=body.room,
                supports=tuple(body.supports),
            )
        )
    except MediaError as exc:
        return error_json(exc, 422, "invalid media device")
    from dataclasses import asdict

    return nocache_json({"enabled": True, "device": asdict(device)})


@router.delete("/api/media/devices/{device_id}", dependencies=[Depends(admin_guard)])
async def media_remove_device(device_id: str):
    if not _enabled():
        return nocache_json(_disabled_body())
    if not _get_director().registry.remove(device_id):
        return nocache_json({"enabled": True, "error": "unknown device"}, status_code=404)
    from agents.core import media_screens

    _get_director().sessions.clear(device_id)        # a device that gets this name later starts without a past
    media_screens.hub().forget(device_id)
    return nocache_json({"enabled": True, "removed": device_id})


def _shown_to_the_caller(session: dict) -> dict:
    """*session* whole for the owner. A guest reads that the device is in use, and neither what plays
    nor what it cut into where that was marked ``private``."""
    if not kept_apart():
        return session
    if session["privacy"] == "private":
        return {**session, "content": {"type": session["content"]["type"], "value": ""}, "previous": None,
                **({"position_seconds": None} if "position_seconds" in session else {})}
    before = session["previous"]
    return session if before is None or before.get("privacy") in ("ambient", "household") else {
        **session, "previous": None}


def _session_with_live(session: dict) -> dict:
    shown = _shown_to_the_caller(session)
    live = _get_director().live(session["device_id"])
    if live is None:
        return shown
    if kept_apart() and session["privacy"] == "private":
        live = {k: v for k, v in live.items() if k != "position_seconds"}
    return {**shown, "live": live}


@router.get("/api/media/session", dependencies=[Depends(user_guard)])
async def media_sessions():
    if not _enabled():
        return nocache_json(_disabled_body())
    return nocache_json({"enabled": True, "sessions": [
        _session_with_live(session) for session in _get_director().sessions.list()]})


@router.post("/api/media/present", dependencies=[Depends(user_guard)])
async def media_present(body: PresentBody):
    """Present content on a device — kernel-mediated through the O27 facade.

    The facade path is the only execution path: with the unified action API off
    this refuses honestly instead of driving devices unmediated. When the kernel
    asks for a person, ``task_id`` names the card that waits in the decision queue.
    """
    if not _enabled():
        return nocache_json(_disabled_body())
    # perform() gates on the unified-API + kernel flags before touching the
    # authorizer, so a missing orchestrator still yields an honest refusal
    # ("kernel_unavailable") instead of a 503 on the disabled path.
    return nocache_json(await _present_or_ask(
        "media.present", body.model_dump(), title=f"present on {body.target}"))


@router.post("/api/media/restore/{device_id}", dependencies=[Depends(user_guard)])
async def media_restore(device_id: str):
    """The rollback contract: replay the pre-present snapshot on a device."""
    if not _enabled():
        return nocache_json(_disabled_body())
    return nocache_json(await _present_or_ask(
        "media.restore", {"device_id": device_id}, title=f"restore {device_id}"))


def get_director():
    """The process-wide director these routes use — one device registry, one session
    board. The ``speak`` tool (H313) presents through the same instance, so a device
    the owner registered here is the device the tool can speak on."""
    return _get_director()
