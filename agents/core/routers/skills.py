"""Skills, sandbox, and skill-marketplace endpoints — extracted from web.py (CLN-3).

Covers the skills surface: `/skills` listing, `/skills/import` + `/skills/imported`,
the `/sandbox/*` execution endpoints, and the `/api/skills/marketplace/*`
agent-marketplace endpoints (H5.8 / H12.12).

`sandbox_execute` gates on web.py's `DEV_MODE` flag. Remote skill import is
admin-gated and binds its own live kernel and governed egress for each request.
"""

import asyncio
import hashlib
import json
import os
import re
import unicodedata
from pathlib import Path
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Query, Request
from fastapi import Path as PathParam
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictStr, field_validator, model_validator

from agents.core.autonomy.decision_reasons import Responder, responder_scope
from agents.core.routers._deps import user_guard, admin_guard
from agents.core.routers._component import component_unavailable, require_component

from agents.core.session_access import without_words
from agents.core.security.log_redaction import scrub_record
from agents.core.security.store_seal import MaskedEdit, restore_edit
from agents.core.web_helpers import error_json, logger, nocache_json
from agents.core import app_state
from agents.core.app_state import get_orch
from agents.core.skills import catalog_package, hermes_catalog, pinned_update
from agents.core.skills.authoring import MAX_TOPIC
from agents.core.skills.marketplace import BrokerOnlyInstall, PackageLayout, StaleMarketplaceRevision
from agents.core.skills.mutation_ledger import SkillLedgerError
from agents.core.skills.bundles import MAX_MEMBER_PATH_CHARS
from agents.core.skills.load_check import CHANGED, HOLD_TEXT
from agents.core.skills.signing import SkillSourceSnapshotError
from agents.core.skills.validate import SkillDocumentInvalid
from agents.core.paths import app_root
from agents.core.skills.importer import SkillImportError, SkillImporter, _load_hermes_pin, _safe_slug
from agents.core.skills.loader import _writable_skills_dir
from agents.core.skills.signing import source_snapshot
from agents.core.skills.usage import WRITE_REVIEWED_REPLY
from agents.core.extensions.store_lock import StoreLockError, locked_store


router = APIRouter(tags=["skills"])


# H696 — these product-owned skills are shipped as an inactive catalog. A
# source name from a request can select one of these exact entries only.
OPTIONAL_SKILL_NAMES = frozenset({
    "calendar", "content", "email_triage", "family_store", "health",
    "spotify", "web_research",
})


def _optional_skills_root():
    return app_root() / "optional-skills"


def _optional_install_gate(payload: dict) -> str:
    from agents.core.acquisition.promotion import hub_skill_kernel_gate

    return hub_skill_kernel_gate("skill.install", title="Install an optional skill")(payload)


class OptionalSkillInstallBody(BaseModel):
    name: str = Field(..., min_length=1, max_length=64)


def _optional_skill_md_sha256(root, name: str) -> str | None:
    """The sha256 of the SKILL.md an install of ``name`` would write (the same snapshot
    the install route reads), or None when it cannot be read as plain files."""
    try:
        if root.is_symlink():
            return None
        raw = source_snapshot(root / name).read_bytes("SKILL.md")
    except (OSError, SkillSourceSnapshotError):
        return None
    return hashlib.sha256(raw).hexdigest() if raw is not None else None


@router.get("/api/skills/optional/catalog", dependencies=[Depends(admin_guard)])
async def optional_skills_catalog():
    """The shipped optional skills; ``content_sha256`` is the SKILL.md an install would
    write, so a client can tell this hub's version from another's (H025 snapshot import)."""
    import asyncio

    if not get_orch():
        return JSONResponse({"error": "not initialized"}, status_code=503)
    root = _optional_skills_root()
    installed = _writable_skills_dir()

    def rows():
        return [{"name": name, "tier": "optional", "installed": (installed / name).exists(),
                 "available": (root / name / "SKILL.md").is_file(),
                 "content_sha256": _optional_skill_md_sha256(root, name)}
                for name in sorted(OPTIONAL_SKILL_NAMES)]

    return {"skills": await asyncio.to_thread(rows)}


async def _rediscover(orch) -> None:
    """Load what an install changed. New content is scored first, off the event loop: a load on
    it holds a skill it would have to wait for (H343)."""
    prescan = getattr(orch.skills, "prescan", None)
    if callable(prescan):
        await asyncio.to_thread(prescan)
    orch.skills.discover()


@router.get("/skills/hermes/catalog", dependencies=[Depends(user_guard)])
async def pinned_hermes_catalog():
    """Read-only local pin inventory; listing it never fetches upstream bytes."""
    try:
        pin = _load_hermes_pin()
    except SkillImportError:
        return JSONResponse({"error": "Hermes pin unavailable"}, status_code=503)
    decided = {entry.slug: hermes_catalog.pin_decision(entry.slug) for entry in pin.skills}
    return {"repository": pin.repository, "release_tag": pin.release_tag,
            "commit": pin.commit, "tree": pin.tree,
            "skills": [{"slug": entry.slug, "tier": entry.tier, "reference_count": len(entry.files),
                        "decision": decided[entry.slug][0], "why": decided[entry.slug][1]} for entry in pin.skills]}


@router.post("/api/skills/optional/install", dependencies=[Depends(admin_guard)])
async def optional_skills_install(body: OptionalSkillInstallBody):
    """Owner-selected install; kernel can refuse the write, but cannot approve execution."""
    orch = get_orch()
    if not orch:
        return JSONResponse({"error": "not initialized"}, status_code=503)
    name = body.name
    if name not in OPTIONAL_SKILL_NAMES:
        return JSONResponse({"status": "refused", "reason": "unknown_optional_skill"}, status_code=404)
    root = _optional_skills_root()
    source = root / name
    try:
        if root.is_symlink():
            raise SkillSourceSnapshotError("linked optional root")
        snapshot = source_snapshot(source)
        raw = snapshot.read_bytes("SKILL.md")
        if raw is None:
            raise SkillSourceSnapshotError("missing SKILL.md")
        from agents.core.skills.validate import validate_skill_md
        if validate_skill_md(raw):
            raise SkillSourceSnapshotError("invalid SKILL.md")
    except (OSError, SkillSourceSnapshotError):
        return JSONResponse({"status": "refused", "reason": "optional_source_refused"}, status_code=422)
    destination = _writable_skills_dir()
    if (destination / name).exists() or (destination / name).is_symlink():
        return JSONResponse({"status": "refused", "reason": "already_installed"}, status_code=409)
    payload = {"kind": "skill.install", "action": "install", "operation": "optional",
               "name": name, "source_fingerprint": snapshot.fingerprint,
               "content_sha256": hashlib.sha256(raw).hexdigest(),
               "requested_by": "owner", "risk_tier": 3, "reversible": True,
               "approval_mode": "owner"}
    try:
        verdict = str(_optional_install_gate(payload)).lower()
    except Exception:
        logger.warning("Optional skill kernel gate failed closed", exc_info=True)
        return JSONResponse({"status": "refused", "reason": "kernel_error"}, status_code=503)
    if verdict not in ("grant", "queue"):
        return JSONResponse({"status": "refused", "reason": "kernel_denied" if verdict == "deny" else "kernel_error"},
                            status_code=403 if verdict == "deny" else 503)
    importer = SkillImporter(str(destination))
    if not await importer.import_repo_optional(source, name, snapshot.fingerprint):
        if _import_outcome(importer)[0] == "ledger_unavailable":
            return JSONResponse({"status": "refused", "reason": "ledger_unavailable"}, status_code=503)
        blocked = _scan_refused(importer)
        if blocked is not None:
            return JSONResponse({"status": "refused", **blocked[0]}, status_code=blocked[1])
        return JSONResponse({"status": "refused", "reason": "source_changed_or_target_exists"}, status_code=409)
    await _rediscover(orch)
    return {"status": "installed_review_required", "name": name, "tier": "optional",
            "kernel": verdict, "quarantined": True}


def _not_recorded(exc: SkillLedgerError) -> JSONResponse:
    """H346 — a change the skill ledger could not record first, so it was not made: 503."""
    logger.warning("Skill change refused: the skill ledger could not record it (%s)", exc.reason)
    return JSONResponse({"error": f"nothing was changed: {exc}", "reason": "ledger_unavailable",
                         "ledger_reason": exc.reason}, status_code=503)


def _invalid_skill_md(exc: SkillDocumentInvalid, message: str) -> JSONResponse:
    """H350 — a SKILL.md a write refused: 422, with every problem and its field."""
    return JSONResponse({"error": message, "reason": "invalid_skill_md", "problems": exc.as_list()},
                        status_code=422)


# A user route (review-H329 F11): each skill says where the owner switched it off, and
# the switches name the owner's channels.
@router.get("/skills", dependencies=[Depends(user_guard)])
async def list_skills():
    orch = get_orch()
    if not orch:
        return JSONResponse({"error": "not initialized"}, status_code=503)
    from agents.core import load_set
    from agents.core.skills import switches
    from agents.core.skills.transfer import shared_by
    from agents.core.skills.usage import usage_summary
    from agents.core.skills.visibility import readiness

    try:
        switched = switches.state()
    except Exception:
        logger.warning("skill switches unreadable", exc_info=True)
        return JSONResponse({"error": "skill switches unavailable", "reason": "switches_unavailable"}, status_code=503)
    # H354: the usage sidecar the loader bumps on every run — read here, never written.
    usage_store = getattr(orch, "skill_usage", None)
    result = {}
    for name, skill in orch.skills.skills.items():
        key = skill.name.casefold()
        essential = switches.is_essential(skill)
        ready, why = readiness(skill)
        result[name] = {
            "name": skill.name,
            "version": skill.version,
            # H328: a skill for another operating system is listed, and says so.
            "readiness": ready,
            "readiness_reason": why,
            "description": skill.description,
            "agents": skill.agents,
            "commands": skill.commands_meta,
            # H329: switched off (kept installed) everywhere, or on these channels.
            "category": _skill_category(skill),
            "essential": essential,
            "disabled": not essential and key in {n.casefold() for n in switched[switches.GLOBAL_KEY]},
            "disabled_channels": [] if essential else sorted(
                ch for ch, names in switched[switches.CHANNEL_KEY].items()
                if key in {n.casefold() for n in names}),
            # H204: switched off for these agents only.
            "disabled_agents": [] if essential else sorted(
                agent for agent, names in switched.get(switches.AGENT_KEY, {}).items()
                if key in {n.casefold() for n in names}),
            # H354: how often it ran, was viewed and was patched, and when last.
            "usage": usage_summary(usage_store, skill.name),
            # H345: the hub or organisation member it was received from, if any.
            "shared_by": {k: v for k, v in shared_by(skill.path).items() if k != "address"},
        }
    from agents.core.skills.loader import missing_shipped_skills

    # H285: what the owner's load set switched off at discovery, and what it names in vain.
    return {"skills": result, "missing_shipped": await asyncio.to_thread(missing_shipped_skills), "load_set": load_set.status("skills"), "switches": switched}


def skill_switch_view(orch) -> dict:
    """``{registered name: {category, essential, disabled}}`` for the memory map (H445).
    Raises when the switches cannot be read: whether a skill is off is then not known."""
    from agents.core.skills import switches

    off = {n.casefold() for n in switches.state()[switches.GLOBAL_KEY]}
    view = {}
    for name, skill in list(orch.skills.skills.items()):
        essential = switches.is_essential(skill)
        view[name] = {"category": _skill_category(skill), "essential": essential,
                      "disabled": not essential and skill.name.casefold() in off}
    return view


def _skill_category(skill) -> str:
    """The category a SKILL.md declared (``metadata.hermes.category``), or ``""``."""
    value = (getattr(skill, "hermes_meta", None) or {}).get("category")
    return value.strip() if isinstance(value, str) else ""


class SkillSwitchBody(BaseModel):
    skill: str | None = Field(None, max_length=128)
    category: str | None = Field(None, max_length=64)
    # H026: the installed skills of one named bundle, as one unit.
    bundle: str | None = Field(None, max_length=64)
    # H204: the skills the owner was shown and named one by one.
    skills: list[Annotated[str, Field(min_length=1, max_length=128)]] | None = Field(None, min_length=1, max_length=1024)
    enabled: bool
    channel: str | None = Field(None, max_length=32)
    agent: str | None = Field(None, max_length=64)
    # H204: with a list, leave on each skill that was used within so many days after all.
    unused_days: int | None = Field(None, ge=1, le=3650)


@router.post("/api/skills/switch", dependencies=[Depends(admin_guard)])
async def switch_skill(body: SkillSwitchBody):
    """H329 — switch one skill, or every skill of a category, on or off: everywhere, or
    on one channel. Nothing is uninstalled. Off applies at once; on creates an
    exact once-scoped human approval task and stays pending until its worker runs.
    An essential skill is never switched off.

    H026 — ``bundle`` switches the installed members of one named bundle the same way,
    through the same exact-target approval for on, so a bundle grants nothing that
    switching each member would not. A member is a skill's name, or its path matched
    exactly as Hermes writes one (``bundles.find_member``); members that name no
    installed skill come back under ``missing``.

    H204 — ``agent`` instead of ``channel`` switches for that agent only, with the same two
    speeds: off at once, on by approval. ``skills`` names a list, which is switched as one
    request; a name that is not installed comes back under ``missing``. ``unused_days`` with
    such a list leaves on, and names under ``used_since``, a skill that was used meanwhile."""
    import asyncio

    from agents.core.skills import switches

    orch = get_orch()
    if not orch or getattr(orch, "skills", None) is None:
        return JSONResponse({"error": "not initialized"}, status_code=503)
    if sum(1 for target in (body.skill, body.category, body.bundle, body.skills) if target) != 1:
        return JSONResponse({"error": "name one skill, one category, one bundle or one list of skills",
                             "reason": "bad_target"},
                            status_code=422)
    channel = ""
    if body.channel:
        channel = switches.clean_channel(body.channel)
        if not channel:
            return JSONResponse({"error": f"{body.channel!r} is not a channel name", "reason": "bad_channel"},
                                status_code=422)
    agent, refused = _switch_agent(orch, body.agent, channel)
    if refused is not None:
        return refused
    if body.unused_days is not None and (body.enabled or not body.skills):
        return JSONResponse({"error": "unused_days goes with a list of skills to switch off", "reason": "bad_target"},
                            status_code=422)
    loaded = orch.skills.skills
    bundle_slug, missing, used_since = "", [], []
    if body.skill:
        found = switches.find(loaded.values(), body.skill)
        targets = [found] if found is not None else []
    elif body.category:
        wanted = body.category.strip().casefold()
        targets = [s for s in loaded.values() if _skill_category(s).casefold() == wanted and wanted]
    elif body.skills:
        found_by = {name: switches.find(loaded.values(), name) for name in dict.fromkeys(body.skills)}
        missing = [name for name, found in found_by.items() if found is None]
        targets = list({found.name: found for found in found_by.values() if found is not None}.values())
        if body.unused_days is not None:
            from agents.core.capability_hub import unused_skills

            unused = await asyncio.to_thread(unused_skills, orch, body.unused_days)
            if unused is None:
                return JSONResponse({"error": "how often the skills were used could not be read, so nothing was "
                                              "switched off", "reason": "usage_unavailable"}, status_code=503)
            used_since = [s.name for s in targets if s.name not in unused]
            targets = [s for s in targets if s.name in unused]
            if not targets:
                return JSONResponse({"error": "none of these skills is unused any more; nothing was switched off",
                                     "reason": "used_since", "used_since": used_since}, status_code=409)
    else:
        from agents.core.skills import bundles

        try:
            named = await asyncio.to_thread(bundles.get, body.bundle)
        except OSError:
            logger.warning("skill bundles unreadable", exc_info=True)
            return JSONResponse({"error": "the skill bundles could not be read", "reason": "bundles_unavailable"},
                                status_code=503)
        if named is None:
            return JSONResponse({"error": f"no bundle named {body.bundle!r}", "reason": "not_found"},
                                status_code=404)
        bundle_slug = named.slug
        # A member is a name, or a path matched exactly (bundles.find_member).
        targets, missing = await asyncio.to_thread(bundles.resolve, named.skills, list(loaded.values()))
        if not targets:
            return JSONResponse({"error": f"no skill of bundle {named.name!r} is installed",
                                 "reason": "not_found", "missing": missing}, status_code=404)
    if not targets:
        what = "skill" if body.skill or body.skills else "category"
        named_as = body.skill or body.category or ", ".join(body.skills or [])[:200]
        return JSONResponse({"error": f"no installed {what} named {named_as!r}",
                             "reason": "not_found"}, status_code=404)
    targets = targets[:1] if body.skill else targets
    if body.skill and not body.enabled and switches.is_essential(targets[0]):
        return JSONResponse({"error": f"{targets[0].name} is essential and cannot be switched off",
                             "reason": "essential"}, status_code=409)
    from agents.core.skills import switch_approval
    try:
        if body.enabled:
            outcome = await asyncio.to_thread(
                switch_approval.request_enable, orch, targets, channel=channel,
                category=body.category or "", requested_by="owner", bundle=bundle_slug,
                agent=agent, listed=bool(body.skills),
            )
        else:
            outcome = await asyncio.to_thread(switch_approval.disable, targets, channel=channel, actor="owner",
                                              agent=agent)
    except Exception as exc:
        return switch_failure(exc, "skill")
    if body.skill and not outcome.get("changed") and outcome.get("status") != "pending":
        name = targets[0].name
        if outcome["off_everywhere"]:
            return JSONResponse({"error": f"{name} is switched off everywhere; switch it on everywhere",
                                 "reason": "off_everywhere"}, status_code=409)
        if outcome["unstorable"]:
            return JSONResponse({"error": f"{name} cannot be stored as a switch",
                                 "reason": "unstorable"}, status_code=409)
    extra = {"bundle": bundle_slug, "missing": missing} if bundle_slug else {}
    if body.skills:
        extra = {"missing": missing, "used_since": used_since}
    if agent:
        extra["agent"] = agent
    if outcome.get("status") == "pending":
        return JSONResponse({"ok": True, "status": "pending", "task_id": outcome["task_id"],
                             "pending": outcome["pending"], "enabled": False,
                             "channel": channel or None, "switches": outcome["state"],
                             "off_everywhere": outcome["off_everywhere"], **extra}, status_code=202)
    audited = False
    if not body.enabled and outcome["changed"]:
        audit = getattr(orch, "intent_log", None)
        if callable(getattr(audit, "record", None)):
            metadata = {"skills": outcome["changed"], "channel": channel or None,
                        "category": body.category or None, **({"agent": agent} if agent else {})}
            if bundle_slug:
                metadata["bundle"] = bundle_slug
            try:
                audit.record(actor="owner", action="skill.disable",
                             why=f"the owner switched {', '.join(outcome['changed'])} off "
                                 f"{'on ' + channel if channel else 'for ' + agent if agent else 'everywhere'}",
                             cause="skills.switch", metadata=metadata)
                audited = True
            except Exception:
                logger.warning("optional skill switch intent projection failed", exc_info=True)
    return {"ok": True, "status": outcome.get("status", "applied"), "enabled": body.enabled,
            "channel": channel or None, "changed": outcome["changed"],
            "unchanged": outcome["unchanged"], "essential": outcome["essential"],
            "off_everywhere": outcome["off_everywhere"], "unstorable": outcome["unstorable"],
            "switches": outcome["state"], "audited": audited, **extra}


def _switch_agent(orch, named: str | None, channel: str):
    """``(agent id or "", refusal or None)`` of a switch for one agent (H204)."""
    from agents.core.skills import switches

    if not named:
        return "", None
    agent = switches.clean_agent(named)
    if agent not in (getattr(orch, "agents", None) or {}):
        return "", JSONResponse({"error": f"no agent named {named!r}", "reason": "unknown_agent"}, status_code=404)
    if channel:
        return "", JSONResponse({"error": "a switch is for one channel or for one agent, not both",
                                 "reason": "bad_target"}, status_code=422)
    return agent, None


def switch_failure(exc: Exception, what: str) -> JSONResponse:
    """The answer when a switch could not be requested or stored (a skill's or a toolset's)."""
    from agents.core.kernel.flags import kernel_enabled
    from agents.core.permission_ledger import PermissionRequestError
    from agents.core.settings_db import SettingsUnreadable
    from agents.core.skills.switch_approval import SourceChanged

    logger.warning("%s switch request failed", what, exc_info=exc)
    if isinstance(exc, SourceChanged):
        return JSONResponse({"error": str(exc), "reason": "source_changed"}, status_code=409)
    if isinstance(exc, PermissionRequestError) and not kernel_enabled():
        return JSONResponse({"error": f"switching a {what} on needs your approval, and approvals of this kind need "
                                      "the Action Kernel, which is off: set NERVA_ACTION_KERNEL=1 in the hub's "
                                      ".env, restart it and try again", "reason": "approval_unavailable"},
                            status_code=503)
    reason = ("approval_unavailable" if isinstance(exc, PermissionRequestError) else
              "switches_unavailable" if isinstance(exc, SettingsUnreadable) else "write_failed")
    denied = exc.kernel_detail if isinstance(exc, PermissionRequestError) else ""
    return JSONResponse({"error": denied or f"the {what} switch could not be requested or saved",
                         "reason": reason}, status_code=503)


class SkillPinBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    skill: str = Field(..., min_length=1, max_length=128)
    pinned: StrictBool


@router.post("/api/skills/pin", dependencies=[Depends(admin_guard)])
async def pin_skill(body: SkillPinBody):
    """H349 — pin or unpin one installed skill (Hermes: ``hermes curator pin|unpin``).

    A pin stops automation: the curator's lifecycle pass leaves a pinned skill alone
    (never marked stale or archived) and a batch the agent proposed does not delete it;
    it can still be patched. The journey's forget refuses it too, as Hermes's does. The
    owner's own removals are not blocked — the owner's batch delete, an uninstall, a
    reject from review — and retire the pin with the skill. A skill that ships with Nerva
    is not pinned (409 ``not_pinnable``): nothing ages it out or deletes it. Only a skill
    installed and loaded now can be pinned (404 ``not_found``).

    An admin route like the skill switch, applied at once like switching off (a pin only
    narrows what automation may do), and written to the intent log when it changed
    something. The one write is ``SkillUsageStore.pin``, which makes the same checks under
    the sidecar's lock, so the answer is what the sidecar file now holds."""
    import asyncio
    import contextlib

    from agents.core.skills import switches
    from agents.core.skills.usage import PinRefused, usage_summary

    orch, usage, unavailable = require_component(
        "skill_usage", "the skill usage sidecar is not available, so nothing was pinned")
    if unavailable is not None:
        return unavailable
    if getattr(orch, "skills", None) is None or not callable(getattr(usage, "pin", None)):
        return component_unavailable("the skill usage sidecar is not available, so nothing was pinned")
    # The exact registry name first (``spotify`` and ``Spotify`` are two skills), then the
    # case-insensitive name-or-folder match the switches use.
    found = orch.skills.skills.get(body.skill) or switches.find(orch.skills.skills.values(), body.skill)
    # An unpin also reaches a pinned skill that is no longer loaded, by its exact name.
    name = found.name if found is not None else body.skill

    def _write():
        # One hold of the sidecar's lock across the look at the folder, the sync of the row
        # and the pin: a removal (which takes the same lock for its move) cannot land in
        # between and be undone, or leave a pin on a skill that is gone.
        # The folder is read first, with no lock held (a slow volume must not stall a
        # counter bump on the event loop); only the check that it is still there, the
        # write of the row and the pin run inside the hold.
        observe = getattr(orch.skills, "observe", None)
        record = getattr(orch.skills, "record", None)
        seen = observe([name], strict=True) if found is not None and callable(observe) else {}
        hold = getattr(usage, "locked", None)
        with (hold() if callable(hold) else contextlib.nullcontext()):
            if found is not None:
                if callable(record):
                    # The row and its origin, as the folder is now. Strict: a sidecar that
                    # cannot be written is the 503 below, not "no such skill".
                    record(seen, strict=True)
            elif body.pinned:
                raise PinRefused("not_found", f"no installed skill named {body.skill!r}")
            return usage.pin(name, body.pinned)

    try:
        outcome = await asyncio.to_thread(_write)
    except PinRefused as exc:
        return JSONResponse({"error": str(exc), "reason": exc.reason},
                            status_code=404 if exc.reason == "not_found" else 409)
    except Exception:
        logger.warning("skill pin could not be saved", exc_info=True)
        return JSONResponse({"error": "the pin could not be saved; nothing changed", "reason": "write_failed"},
                            status_code=503)
    audited = False
    if outcome["changed"]:
        audit = getattr(orch, "intent_log", None)
        if callable(getattr(audit, "record", None)):
            try:
                audit.record(actor="owner", action="skill.pin" if body.pinned else "skill.unpin",
                             why=f"the owner {'pinned' if body.pinned else 'unpinned'} {name}",
                             cause="skills.pin",
                             metadata={"skill": name, "pinned": body.pinned, "origin": outcome.get("origin")})
                audited = True
            except Exception:
                logger.warning("optional skill pin intent projection failed", exc_info=True)
    return {"ok": True, "skill": name, "pinned": bool(outcome.get("pinned")), "changed": outcome["changed"],
            "audited": audited, "usage": usage_summary(usage, name)}


# ── H026: named skill bundles ────────────────────────────────────────────────────
#
# A bundle is a named list of skills kept as one YAML file (agents/core/skills/bundles.py).
# These routes keep the files; switching a bundle is `POST /api/skills/switch` with
# `bundle`, the same governed path one skill takes. Reads are user routes like
# `GET /skills`; writes are admin routes like the switch.

_BUNDLE_STATUS = {"not_found": 404, "exists": 409, "too_many_bundles": 409, "not_a_file": 409,
                  "no_free_file": 409, "write_failed": 503}


def _bundle_refusal(exc) -> JSONResponse:
    return JSONResponse({"error": str(exc), "reason": exc.reason, **exc.extra},
                        status_code=_BUNDLE_STATUS.get(exc.reason, 422))


def _bundles_unavailable() -> JSONResponse:
    logger.warning("skill bundles unavailable", exc_info=True)
    return JSONResponse({"error": "the skill bundles could not be read or written",
                         "reason": "bundles_unavailable"}, status_code=503)


def _installed_skills(orch) -> list:
    return list(getattr(getattr(orch, "skills", None), "skills", {}).values())


#: H435: what the owner wrote in a bundle, which a guest is not shown; its skills they are.
_BUNDLE_TEXT = ("description", "instruction")


@router.get("/api/skills/bundles", dependencies=[Depends(user_guard)])
async def list_skill_bundles():
    """H026 — every bundle with its skills, which of them are installed, and the files
    the folder holds that do not load (each with its reason)."""
    import asyncio

    from agents.core.skills import bundles

    orch = get_orch()
    if not orch or getattr(orch, "skills", None) is None:
        return JSONResponse({"error": "not initialized"}, status_code=503)
    try:
        rows, skipped = await asyncio.to_thread(bundles.snapshot)
    except OSError:
        return _bundles_unavailable()
    loaded = _installed_skills(orch)
    described = await asyncio.to_thread(lambda: [bundles.describe(row, loaded) for row in rows])
    return {"bundles": scrub_record(without_words(described, *_BUNDLE_TEXT)), "problems": skipped,
            "directory": str(bundles.bundles_dir()), "limits": {"bundles": bundles.MAX_BUNDLES,
                                                                 "skills": bundles.MAX_MEMBERS}}


@router.get("/api/skills/bundles/{name}", dependencies=[Depends(user_guard)])
async def show_skill_bundle(name: str = PathParam(..., min_length=1, max_length=64)):
    """H026 — one bundle; any casing, spaces or underscores name it (the slug decides)."""
    import asyncio

    from agents.core.skills import bundles

    orch = get_orch()
    if not orch or getattr(orch, "skills", None) is None:
        return JSONResponse({"error": "not initialized"}, status_code=503)
    try:
        bundle = await asyncio.to_thread(bundles.get, name)
    except OSError:
        return _bundles_unavailable()
    if bundle is None:
        return JSONResponse({"error": f"no bundle named {name!r}", "reason": "not_found"}, status_code=404)
    return {"bundle": scrub_record(without_words(
        await asyncio.to_thread(bundles.describe, bundle, _installed_skills(orch)), *_BUNDLE_TEXT))}


class SkillBundleBody(BaseModel):
    name: str = Field(..., min_length=1, max_length=64)
    skills: list[Annotated[str, Field(max_length=MAX_MEMBER_PATH_CHARS)]] = Field(..., min_length=1, max_length=64)
    description: str = Field("", max_length=200)
    # Hermes' `instruction`: guidance put before the skills when the bundle is loaded into a
    # turn. Left out (null), a replaced bundle keeps its own; "" drops it.
    instruction: str | None = Field(None, max_length=2000)
    overwrite: bool = False


@router.post("/api/skills/bundles", dependencies=[Depends(admin_guard)])
async def create_skill_bundle(body: SkillBundleBody):
    """H026 — create a bundle, or replace one with ``overwrite``. Every member must be an
    installed skill: its name or folder, or (Hermes' other form) its path relative to the
    skills folder, or an absolute path that is exactly its folder inside the skills
    folder, matched exactly and never through ``..`` or a link out of it. The bundle
    stores the skill's name. Creating a bundle switches nothing. Only the bundle's own
    file is ever replaced (``replaced`` says so); a new bundle whose file name another
    file holds is written beside it."""
    import asyncio

    from agents.core.skills import bundles

    orch = get_orch()
    if not orch or getattr(orch, "skills", None) is None:
        return JSONResponse({"error": "not initialized"}, status_code=503)
    loaded = _installed_skills(orch)
    members, unknown, why = [], [], {}
    for member in (m for m in body.skills if m.strip()):
        skill, reason = await asyncio.to_thread(bundles.find_member, loaded, member)
        if skill is None:
            unknown.append(member)
            why[member] = reason
        else:
            members.append(skill.name)
    if unknown:
        named = ", ".join(m if why[m] == bundles.NOT_INSTALLED else f"{m} ({why[m]})" for m in unknown)
        return JSONResponse({"error": f"not installed: {named}", "reason": "unknown_skill",
                             "unknown": unknown, "why": why}, status_code=422)
    try:
        kept = await asyncio.to_thread(bundles.get, body.name)
        # H495: a bundle is shown with its credentials masked; a mask left in place stands for the same text.
        description, instruction = restore_edit((kept.description, kept.instruction) if kept else ("", ""),
                                                (body.description, body.instruction))
        bundle, replaced = await asyncio.to_thread(
            bundles.save, body.name, members, description=description, instruction=instruction,
            overwrite=body.overwrite)
    except bundles.BundleError as exc:
        return _bundle_refusal(exc)
    except MaskedEdit as exc:
        return JSONResponse({"error": str(exc), "reason": "masked_edit"}, status_code=422)
    except OSError:
        return _bundles_unavailable()
    return {"ok": True, "replaced": replaced, "bundle": scrub_record(bundles.describe(bundle, loaded))}


@router.delete("/api/skills/bundles/{name}", dependencies=[Depends(admin_guard)])
async def delete_skill_bundle(name: str = PathParam(..., min_length=1, max_length=64)):
    """H026 — delete a bundle's file. Its skills, and whether each is switched on or off,
    are not touched."""
    import asyncio

    from agents.core.skills import bundles

    try:
        bundle = await asyncio.to_thread(bundles.delete, name)
    except bundles.BundleError as exc:
        return _bundle_refusal(exc)
    except OSError:
        return _bundles_unavailable()
    return {"ok": True, "deleted": bundle.as_dict()}


@router.post("/api/skills/bundles/reload", dependencies=[Depends(admin_guard)])
async def reload_skill_bundles():
    """H026 — re-read every bundle file and report what was added, removed or changed
    since the hub last looked, and which files do not load."""
    import asyncio

    from agents.core.skills import bundles

    try:
        report = await asyncio.to_thread(bundles.reload)
    except OSError:
        return _bundles_unavailable()
    return {"ok": True, **report}


@router.get("/sandbox/status", dependencies=[Depends(user_guard)])
async def sandbox_status():
    orch = get_orch()
    if not orch:
        return JSONResponse({"error": "not initialized"}, status_code=503)
    # DRA-08 — disclose whether the governed Tool-RPC pipeline mode is usable and
    # exactly which tools a script may reach. Honest and additive: `available`
    # false + an empty list means `tools: true` will be refused, not downgraded.
    server = getattr(orch, "tool_rpc", None)
    return nocache_json({
        "available": orch.sandbox._has_docker,
        "docker_image": orch.sandbox.docker_image,
        "timeout": orch.sandbox.timeout,
        # HF-6 — expose isolation posture so an active host-exec fallback is visible.
        **orch.sandbox.security_status(),
        "tool_rpc": {
            "available": server is not None,
            # Keep static H296 schemas; connected descriptions still need the user guard.
            "tools": server.tools(live=False) if server is not None else [],
        },
    })


# ── K3: the owner's window onto their own session kernels ────────────────────
#
# Two additive routes over what K2 already owns. Both derive the kernel key from the
# *request's* own authority — the same K0 binding `execute_code` uses — so neither
# takes a session id, a principal or a kernel token as input. That is the whole
# access-control story: there is no argument with which to name someone else's
# interpreter, so "another session cannot inspect or reset this one" is a property of
# the shape rather than a check that could be forgotten.
#
# What they publish is deliberately thin: the mode and why, and for the caller's own
# kernel its age, its cell count and whether it is alive. Never a cell's source, never
# a variable, never the reply token that frames a kernel's replies.

SESSIONS_OFF = "sessions_disabled"
CODE_OFF = "code_execution_disabled"
NOT_COMPOSED = "kernels_not_composed"
NOT_ISOLATED = "sandbox_not_isolated"
SESSION_MODE = "session"
ONE_SHOT_MODE = "one_shot"


def _kernel_mode(orch, get_setting) -> tuple[object, str, str]:
    """The manager, the mode a cell would run in, and the reason it is not `session`.

    Read in the order an owner would ask: is code execution on at all, are sessions
    on, is a manager composed, and is the backend really isolated. The first honest
    "no" wins, so the reason names the switch to change rather than the symptom.
    """
    from agents.core.code_tools import SESSION_SETTING, SETTING
    from agents.core.code_requests import SETTING as MACHINE_SETTING

    if get_setting is None:
        return None, ONE_SHOT_MODE, CODE_OFF
    if get_setting(SETTING, False) is not True:
        return None, ONE_SHOT_MODE, CODE_OFF
    if get_setting(SESSION_SETTING, True) is not True:
        return None, ONE_SHOT_MODE, SESSIONS_OFF
    kernels = getattr(orch, "session_kernels", None)
    if kernels is None:
        # Composed to None: the image is missing or unpinned. The coordinator logged
        # which; the route says the honest short version.
        return None, ONE_SHOT_MODE, NOT_COMPOSED
    if get_setting(MACHINE_SETTING, ""):
        return kernels, SESSION_MODE, ""      # H540: in a container on another machine
    sandbox = getattr(orch, "sandbox", None)
    try:
        isolated = bool(sandbox.is_isolated())
    except Exception:
        isolated = False
    if not isolated:
        return kernels, ONE_SHOT_MODE, NOT_ISOLATED
    return kernels, SESSION_MODE, ""


def _caller_key(orch, request):
    """This request's kernel key, or None when no authority can be bound.

    Built from the same invocation `execute_code` binds, so the key a route resolves
    and the key a cell runs under cannot drift apart.
    """
    from agents.core.session_kernels import KernelKey

    server = getattr(orch, "tool_rpc", None)
    if server is None:
        return None
    invocation = _sandbox_invocation(orch, server, getattr(orch, "get_setting", None), request)
    if invocation is None:
        return None
    return KernelKey.from_invocation(invocation)


def _row_of(kernels, key):
    """The caller's own kernel. Its token also covers what it was started with, so it is found by whose it is."""
    whose = {name: value for name, value in key.as_dict().items() if name != "token"}
    return next((row for row in kernels.status() if all(row.get(name) == value for name, value in whose.items())), None)


@router.get("/sandbox/kernels", dependencies=[Depends(user_guard)])
async def sandbox_kernels(request: Request):
    """Report the mode, and the caller's own kernel if they have one."""
    orch = get_orch()
    if not orch:
        return JSONResponse({"error": "not initialized"}, status_code=503)
    get_setting = getattr(orch, "get_setting", None)
    kernels, mode, reason = _kernel_mode(orch, get_setting)
    body = {"mode": mode, "reason": reason, "kernel": None}
    if kernels is None:
        return body
    key = _caller_key(orch, request)
    if key is None:
        # No authority resolved: report the mode, claim no kernel. Returning someone
        # else's row here would be the exact leak these routes exist to avoid.
        return body
    body["kernel"] = _row_of(kernels, key)
    if body["kernel"] and body["kernel"].get("quarantined"):
        body["reason"] = body["kernel"]["reason"]
    return body


@router.post("/sandbox/kernels/reset", dependencies=[Depends(user_guard)])
async def sandbox_kernel_reset(request: Request):
    """Destroy the caller's own kernel. Says whether there was one to destroy."""
    orch = get_orch()
    if not orch:
        return JSONResponse({"error": "not initialized"}, status_code=503)
    kernels, mode, reason = _kernel_mode(orch, getattr(orch, "get_setting", None))
    if kernels is None:
        return {"reset": False, "mode": mode, "reason": reason}
    server = getattr(orch, "tool_rpc", None)
    invocation = _sandbox_invocation(
        orch, server, getattr(orch, "get_setting", None), request) if server else None
    if invocation is None:
        return {"reset": False, "mode": mode, "reason": "authority_unavailable"}
    # A false reset either names an empty seat or carries an explicit unresolved
    # teardown reason. Never tell the panel the worker is gone without evidence.
    from agents.core.session_kernels import KernelKey

    destroyed = await kernels.reset(invocation)
    key = KernelKey.from_invocation(invocation)
    row = _row_of(kernels, key)
    if row and row.get("quarantined"):
        reason = row["reason"]
    return {"reset": bool(destroyed), "mode": mode, "reason": reason,
            "kernel_token": key.token}


def _sandbox_invocation(orch, server, get_setting, request):
    """Resolve one sandbox run's authority. Never raises: a failure binds nothing,
    and a runtime without an invocation refuses every tool call it is asked for.

    The principal comes from *this request*, resolved the same way `/chat` resolves
    it. That matters more than it looks: nothing binds a turn principal on this
    route, so reading the ambient one would make every sandbox run resolve as the
    `internal`/`system` posture — and the profile would then withhold every gated
    tool, quietly withdrawing the documented "a gated call enqueues an approval"
    behaviour from the owner as well as from a guest. Binding what the door already
    authenticated keeps the owner's reach and narrows a guest's, which is the point.
    """
    from agents.core import sandbox_invocation
    from agents.core.action_origin import current_action_origin

    try:
        config = getattr(orch, "config", None)
        agents = getattr(config, "agents", None) or {}
        agent = getattr(server, "agent", "jarvis")
        live = getattr(config, "live_tools", None)       # H672
        invocation, _decision = sandbox_invocation.bind(
            tools=server.tools(),
            agent=agent,
            principal=_request_principal(request),
            origin=current_action_origin(),
            session_id=str(getattr(orch, "session_id", "") or ""),
            settings=(get_setting or (lambda key, default: default)),
            agent_patterns=live(agent) if callable(live) else getattr(agents.get(agent), "tools", None),
            refusal_for=getattr(server, "refusal_for", None),
        )
        return invocation
    except Exception:
        logger.warning("sandbox invocation binding failed; tool calls will be refused",
                       exc_info=True)
        return None


def _request_principal(request):
    """Who is at this door, by the same rule the chat route uses."""
    from agents import web

    resolver = getattr(web, "_web_principal", None)
    if resolver is None or request is None:
        return None
    try:
        return resolver(request)
    except Exception:
        # An unreadable request is nobody in particular: the guest posture, never
        # the owner's.
        from agents.core.commands import Principal

        return Principal(channel="web", sender=None, admin=False)


class SandboxExecuteBody(BaseModel):
    code: str = Field("", max_length=32768)
    language: str = "python"
    # DRA-08 — opt in to the governed Tool-RPC pipeline (Python only). Default
    # False keeps the existing plain-sandbox path byte-identical for every caller.
    tools: bool = False


@router.post("/sandbox/execute", dependencies=[Depends(user_guard)])
async def sandbox_execute(body: SandboxExecuteBody, request: Request):
    orch = get_orch()
    if not orch:
        return JSONResponse({"error": "not initialized"}, status_code=503)
    if not app_state.dev_mode():
        return JSONResponse({"error": "sandbox disabled — set DEV_MODE=1 to enable"}, status_code=403)
    code = body.code
    language = body.language
    # H493 — as for the model's own scripts: one that spells out a key the hub holds never runs.
    boundary = getattr(orch, "credential_boundary", None)
    if boundary is not None and await asyncio.to_thread(boundary.holds_known_value, code):
        return JSONResponse({"error": "raw_credential_refused"}, status_code=400)
    if body.tools:
        # DRA-08 phase 3 — run the script through ToolRPCSandboxRuntime so
        # `jarvis_tool_call(...)` inside it is serviced on the host by
        # ToolRPCServer.handle(): allowlist, risk gating (gated tools return
        # `approval_required` and enqueue an ask-tier task), Action-Kernel
        # mediation and secret scrubbing all still apply.
        if language != "python":
            # The file-RPC shim is a Python shim; never silently downgrade a
            # tools=true request into an ungoverned shell run.
            return JSONResponse(
                {"error": "tool_rpc_pipeline_python_only"}, status_code=422)
        server = getattr(orch, "tool_rpc", None)
        if server is None:
            # No governed server → refuse. Falling back to execute_python would
            # run the very same code ungoverned, which is what this wiring exists
            # to prevent.
            return component_unavailable("tool-rpc unavailable")
        from agents.core.tool_rpc_runtime import ToolRPCSandboxRuntime
        get_setting = getattr(orch, "get_setting", None)
        try:
            max_tool_calls = int(
                get_setting("security.sandbox_max_tool_calls", 50) if get_setting else 50)
        except (TypeError, ValueError):
            max_tool_calls = 50
        # K0 — bind this run's authority from what the host already knows about the
        # caller, before a line of the script runs. The body cannot name an identity
        # or a tool set: both are resolved here, and the same profile that narrows a
        # model turn narrows the script's reach.
        invocation = _sandbox_invocation(orch, server, get_setting, request)
        run = await ToolRPCSandboxRuntime(
            server, orch.sandbox, invocation=invocation, max_tool_calls=max_tool_calls,
        ).run_python(code)
        return {
            "stdout": run.result.stdout,
            "stderr": run.result.stderr,
            "exit_code": run.result.exit_code,
            "duration": run.result.duration,
            "success": run.result.success,
            "tool_calls": run.tool_calls,
            "timed_out": run.timed_out,
        }
    if language == "python":
        result = await orch.sandbox.execute_python(code)
    else:
        result = await orch.sandbox.execute_shell(code)
    return {
        "stdout": result.stdout,
        "stderr": result.stderr,
        "exit_code": result.exit_code,
        "duration": result.duration,
        "success": result.success,
    }


def _import_outcome(importer) -> tuple[str, list]:
    """Why this request's import was refused, and the SKILL.md problems when that is why."""
    outcome = getattr(importer, "outcome", None)
    if callable(outcome):
        try:
            got = outcome()
            return str(got.reason or ""), list(got.problems or [])
        except Exception:
            logger.warning("the import outcome could not be read", exc_info=True)
    # A stand-in importer: its own attributes are all there is.
    refusal = getattr(importer, "last_refusal", None)
    return str(getattr(importer, "last_conflict", "") or ""), list(refusal) if isinstance(refusal, list) else []


def _import_not_recorded(skill_name) -> JSONResponse:
    """H346 — an import the skill ledger could not record first, so nothing was written: 503."""
    return JSONResponse({"ok": False, "error": f"the skill '{skill_name}' was not written: the record of skill "
                                                "changes is not available", "reason": "ledger_unavailable"},
                        status_code=503)


def _scan_refusal(reason: str, scan: dict | None) -> tuple[dict, int]:
    """H332 — a package the scan (or the kernel, reading its report) refused: the reason, the
    findings, and the status. No parameter of any install route gets past it."""
    from agents.core.skills.package_scan import refusal_text

    found = refusal_text(scan) if scan and scan.get("findings") else "it holds a dangerous line"
    message = {"scan_dangerous": f"the package check refuses it: {found}. Nothing was installed or changed",
               "kernel_denied": "the action kernel refused this package; nothing was installed or changed",
               }.get(reason, "the package could not be checked; nothing was installed or changed")
    return ({"error": message, "reason": reason, **({"scan": scan} if scan else {})},
            403 if reason in ("scan_dangerous", "kernel_denied") else 503)


def _scan_refused(importer) -> tuple[dict, int] | None:
    """:func:`_scan_refusal` of this request's import, or None when something else refused it."""
    from agents.core.skills.package_scan import REFUSALS

    outcome = getattr(importer, "outcome", None)
    got = outcome() if callable(outcome) else None
    if getattr(got, "reason", "") not in REFUSALS:
        return None
    return _scan_refusal(got.reason, getattr(got, "scan", None))


def _scan_result(scan: dict) -> dict:
    """H332 — what the scan found in a package that was placed, when it found anything, and
    whether it waits for the owner's review (``PENDING_REVIEW``: it does not run and no
    model sees it until then)."""
    if not scan.get("findings"):
        return {}
    held = scan.get("decision") == "queue"
    return {"scan": scan, **({"status": "installed_review_required", "quarantined": True} if held else {})}


def _import_refused(importer, skill_name, source) -> JSONResponse:
    """Why an import that wrote nothing was refused."""
    blocked = _scan_refused(importer)
    if blocked is not None:
        return JSONResponse({"ok": False, **blocked[0]}, status_code=blocked[1])
    # The outcome of THIS request's import (a context variable), never the shared
    # importer's last_* attributes, which another request may have overwritten meanwhile.
    reason, refusal = _import_outcome(importer)
    if reason == "ledger_unavailable":
        return _import_not_recorded(skill_name)
    if reason == "write_failed":
        return JSONResponse({"ok": False, "error": f"the files of the skill '{skill_name}' could not be put in place; "
                                                    "nothing was installed", "reason": "write_failed"}, status_code=500)
    if reason == "name_taken":
        # H349: its SKILL.md declares the name of a skill installed from another folder.
        return JSONResponse({"ok": False, "error": f"the skill '{skill_name}' in {source} declares the name of a "
                                                    "skill that is already installed from another folder; nothing "
                                                    "was written. Remove or rename that one first",
                             "reason": "name_taken"}, status_code=409)
    if reason == "exists":
        # H349: the folder holds a skill this source did not import; nothing was written.
        return JSONResponse({"ok": False, "error": f"a skill folder named '{skill_name}' already exists and was "
                                                    f"not imported from {source}; it was left as it is. Remove or "
                                                    "rename it first", "reason": "exists"}, status_code=409)
    if isinstance(refusal, list) and refusal:
        # H350 — found, but its SKILL.md is not valid: say why, never "not found".
        return JSONResponse({"ok": False, "error": f"Skill '{skill_name}' in {source} has a SKILL.md that is "
                                                    "not valid, and was not imported",
                             "reason": "invalid_skill_md", "problems": [p.as_dict() for p in refusal]},
                            status_code=422)
    return JSONResponse({"ok": False, "error": f"Skill '{skill_name}' not found in {source}"}, status_code=404)


@router.post("/skills/import", dependencies=[Depends(admin_guard)])
async def skills_import(req: Request):
    orch = get_orch()
    if not orch:
        return JSONResponse({"error": "not initialized"}, status_code=503)
    try:
        body = await req.json()
    except Exception:
        return JSONResponse({"error": "invalid import request"}, status_code=400)
    if not isinstance(body, dict):
        return JSONResponse({"error": "invalid import request"}, status_code=400)
    source = body.get("source", "hermes")
    skill_name = body.get("skill", "")
    # A route-level refusal must never echo a prior import's validator findings.
    orch.skill_importer.last_refusal = []
    if not skill_name:
        return JSONResponse({"error": "skill name required"}, status_code=400)
    if not isinstance(source, str) or not isinstance(skill_name, str):
        return JSONResponse({"error": "invalid import request"}, status_code=400)
    if source == hermes_catalog.REQUEST_SOURCE:
        # Adopt lane slice 3: a skill of the vendored Hermes catalog, offline, through the
        # same _save_skill gates as the pinned import (no network call). Its bytes are
        # pinned to one upstream commit and verified against MANIFEST.json before a write.
        # One that carries code (H336) is fetched, scanned and quarantined instead.
        packaged = await _catalog_package(orch, skill_name)
        if packaged is not None:
            return packaged
        try:
            ok, refused = await hermes_catalog.install(orch.skill_importer, skill_name)
        except OSError:
            logger.warning("Hermes catalog install could not write its files", exc_info=True)
            return JSONResponse({"ok": False, "error": "the skill's files could not be written",
                                 "reason": "write_failed"}, status_code=500)
        if refused is not None:
            return _catalog_refusal(skill_name, refused)
        if ok:
            await _rediscover(orch)
            return {"ok": True, "source": source, "skill": skill_name}
        return _import_refused(orch.skill_importer, skill_name, source)
    return await _import_remote(orch, source, skill_name, body)


async def _import_remote(orch, source: str, skill_name: str, body: dict, *,
                         update_from: str | None = None, force: bool = False, site_pin=None, plan=None):
    """The one remote import: an exact pin, ``skill.install`` crossed before and after the
    fetch, governed egress per request, a quarantined copy pending review. ``POST
    /skills/import`` and a skill tap's install (H025, routers/skill_taps.py) both end here.
    ``site_pin`` (H335) is the pin of an approved website or registry source, or of a catalog
    skill with code (H336, whose checked replacement is ``plan``); a request body cannot carry one.
    ``update_from`` (H024, the update routes) is the commit the owner saw installed: the skill
    this source put there is then replaced in place, the old folder kept as a copy."""
    from agents.core.action_origin import current_action_origin
    from agents.core.kernel import Action, Verdict
    from agents.core.kernel.binding import make_action_kernel
    from agents.core.skills.importer import OPENCLAW_REPO
    from agents.core.skills.remote_pin import (
        RemoteImportAuthorization, RemoteImportRefused, RemoteSkillPin,
    )

    orch.skill_importer.last_refusal = []
    slug = _safe_slug(skill_name)
    if slug is None:
        return JSONResponse({"ok": False, "error": f"Skill '{skill_name}' not found in {source}"}, status_code=404)
    pin = None
    entry = None
    remote_pin = None
    if source == "hermes":
        if "pin" in body:
            return JSONResponse({"error": "builtin Hermes pin is server-owned", "reason": "invalid_pin"},
                                status_code=422)
        try:
            pin = _load_hermes_pin()
        except SkillImportError:
            return JSONResponse({"error": "Hermes pin unavailable"}, status_code=503)
        entry = next((item for item in pin.skills if item.slug == slug), None)
        if entry is None:
            return JSONResponse({"ok": False, "error": f"Skill '{skill_name}' not found in hermes"}, status_code=404)
        decided, why = hermes_catalog.pin_decision(slug)
        if decided == hermes_catalog.EXCLUDED and update_from is None:
            return JSONResponse({"ok": False, "error": why, "reason": "excluded"}, status_code=422)
    elif site_pin is None:
        if "pin" not in body:
            return JSONResponse({"error": "immutable source pin required", "reason": "missing_pin"}, status_code=422)
        try:
            remote_pin = RemoteSkillPin.from_dict(body["pin"])
        except RemoteImportRefused as exc:
            return JSONResponse({"error": "invalid remote source pin", "reason": exc.code}, status_code=422)
        expected_repo = OPENCLAW_REPO if source == "openclaw" else source
        if remote_pin.repo != expected_repo:
            return JSONResponse({"error": "source and pin disagree", "reason": "invalid_pin"}, status_code=422)
    expected_pin = (RemoteSkillPin(pin.repository, pin.commit, entry.path,
                                   entry.content_sha256, entry.files)
                    if pin is not None and entry is not None else site_pin or remote_pin)
    refused_why = hermes_catalog.refused_by_owner(expected_pin.url_of(expected_pin.entry_path))
    if refused_why:
        return JSONResponse({"ok": False, "error": refused_why, "reason": "excluded"}, status_code=422)
    expected_files = [{"path": path, "content_sha256": digest} for path, digest in expected_pin.references]
    expected_source = (site_pin.kind if site_pin is not None else source if source in {"hermes", "openclaw"}
                       else source.rsplit("/", 1)[-1])
    expected_install = {
        "kind": "skill.install", "action": "import", "name": slug, "source": expected_source,
        **expected_pin.identity(),
        "commit": expected_pin.commit, "source_path": expected_pin.entry_path,
        "content_sha256": expected_pin.content_sha256, "files": expected_files,
        "pinned": True, "requested_by": "owner", "approval_mode": "owner",
        "quarantined": True, "risk_tier": 3,
    }
    replacing = {}
    if plan is not None:
        expected_install.update(plan.payload())
        replacing = {"update": plan}
    elif update_from is not None:
        try:
            plan = await asyncio.to_thread(
                pinned_update.prepare, orch.skill_importer.skills_dir, slug, repo=expected_pin.repo,
                commit=expected_pin.commit, expected_commit=update_from, force=force,
                folder="" if entry is not None else expected_pin.entry_path.rpartition("/")[0])
        except pinned_update.UpdateRefused as exc:
            return JSONResponse(exc.as_dict(), status_code=exc.status)
        if plan.current:
            return {"ok": True, "source": source, "skill": skill_name, "status": "current", "changed": False,
                    "commit": plan.commit, "previous_commit": plan.previous_commit}
        expected_install.update(plan.payload())
        replacing = {"update": plan}

    gate_verdicts: list[str] = []
    egress_grants = 0

    def install_gate(payload: dict) -> str:
        if not isinstance(payload, dict) or any(
            payload.get(field) != value for field, value in expected_install.items()
        ) or payload.get("pinned") is not True or payload.get("quarantined") is not True:
            return "error"
        try:
            kernel = make_action_kernel(orch)
            if kernel is None:
                return "error"
            decision = kernel(Action(kind="skill.install", agent="operator", title="Import a remote skill",
                                     payload={**payload, "risk_tier": 3, "requested_by": "owner",
                                              "approval_mode": "owner", "quarantined": True},
                                     origin=current_action_origin()))
            verdict = decision.verdict.value
            gate_verdicts.append(verdict)
            return verdict
        except Exception:
            logger.warning("Remote skill install kernel gate failed closed", exc_info=True)
            return "error"

    def egress_gate(plugin: str, method: str, url: str, host: str) -> str | None:
        nonlocal egress_grants
        try:
            kernel = make_action_kernel(orch)
            if kernel is None:
                return "governance_unavailable"
            decision = kernel(Action(kind="plugin.egress", agent=plugin,
                                     title=f"remote skill import {method} {host}",
                                     payload={"plugin": plugin, "method": method, "host": host,
                                              "url": url, "risk_tier": 2},
                                     origin=current_action_origin()))
            if decision.verdict is Verdict.GRANT:
                egress_grants += 1
                return None
            return decision.reason or "not_granted"
        except Exception:
            logger.warning("Remote skill egress kernel gate failed closed", exc_info=True)
            return "governance_unavailable"

    auth = RemoteImportAuthorization(install_gate=install_gate, egress_gate=egress_gate)
    try:
        if source == "hermes":
            ok = await orch.skill_importer.import_from_hermes(skill_name, pin=pin, entry=entry,
                                                               authorization=auth, **replacing)
        elif site_pin is not None:
            ok = await orch.skill_importer.import_from_site(skill_name, pin=site_pin, authorization=auth, **replacing)
        elif source == "openclaw":
            ok = await orch.skill_importer.import_from_openclaw(skill_name, pin=remote_pin,
                                                                 authorization=auth, **replacing)
        else:
            ok = await orch.skill_importer.import_from_github(source, skill_name, pin=remote_pin,
                                                               authorization=auth, **replacing)
    except pinned_update.UpdateRefused as exc:
        return JSONResponse(exc.as_dict(), status_code=exc.status)
    except RemoteImportRefused as exc:
        code = exc.code
        _reason, refusal = _import_outcome(orch.skill_importer)     # this request's, not the last one's
        if code == "invalid_skill" and refusal:
            return JSONResponse({"ok": False, "error": f"Skill '{skill_name}' in {source} has a SKILL.md that is "
                                                        "not valid, and was not imported",
                                 "reason": "invalid_skill_md", "problems": [p.as_dict() for p in refusal]},
                                status_code=422)
        status = (403 if code in {"install_denied", "egress_denied"}
                  else 503 if code == "authorization_unavailable" or code == "staging_failed"
                  else 409 if code == "already_exists"
                  else 502 if code == "fetch_failed"
                  else 422)
        return JSONResponse({"ok": False, "error": "remote skill import refused", "reason": code}, status_code=status)
    if ok:
        if len(gate_verdicts) < 2 or egress_grants < 1:
            return JSONResponse({"ok": False, "error": "remote import authority was not crossed",
                                 "reason": "authorization_unavailable"}, status_code=503)
        if plan is not None:
            return await _pinned_update_done(orch, source, skill_name, plan, gate_verdicts[-1])
        await _rediscover(orch)
        return {"ok": True, "source": source, "skill": skill_name,
                "kernel": gate_verdicts[-1], "lock": await _lock_state(orch, slug),
                "quarantined": True, "status": "installed_review_required"}
    return _import_refused(orch.skill_importer, skill_name, source)


async def _lock_state(orch, slug: str) -> str:
    """How the skill just written stands against its lock (H335)."""
    from agents.core.skills import source_lock

    folder = getattr(orch.skill_importer, "skills_dir", None)
    if folder is None:
        return ""
    try:
        rows = await asyncio.to_thread(source_lock.listing, folder)
    except OSError:
        logger.warning("the lock of a skill just installed could not be read", exc_info=True)
        return "unavailable"
    return next((row["state"] for row in rows if row["skill"] == slug), "not_locked")


async def _pinned_update_done(orch, source: str, skill_name: str, plan, verdict: str) -> dict:
    """After the swap (H024): the approval of the old bytes goes, the loader reads the new
    ones (quarantined by their ``PENDING_REVIEW``) and the owner's intent log says so."""
    revoke = getattr(orch.skills, "revoke_approval", None)
    revoked = bool(revoke(plan.target)) if callable(revoke) else False
    await _rediscover(orch)
    change = {"previous_commit": plan.previous_commit, "commit": plan.commit,
              "replaced_edits": list(plan.replaced[:20]), "approval_revoked": revoked}
    if plan.moved_from:
        change.update(folder=plan.folder, previous_folder=plan.moved_from)
    audited = _record_intent(
        orch, "skill.repair" if plan.current else "skill.update",
        f"the owner put back the files of {plan.target.name} from {plan.repo} @{plan.commit[:8]}" if plan.current
        else f"the owner updated {plan.target.name} from {plan.repo} @{plan.previous_commit[:8]} to @{plan.commit[:8]}",
        {"skill": plan.target.name, "source_repository": plan.repo, **change})
    return {"ok": True, "source": source, "skill": skill_name, "kernel": verdict, "changed": True,
            "quarantined": True, "status": "updated_review_required", "backup": str(plan.backup),
            "lock": await _lock_state(orch, plan.target.name),
            **change, "audited": audited}


def _record_intent(orch, action: str, why: str, metadata: dict) -> bool:
    record = getattr(getattr(orch, "intent_log", None), "record", None)
    if not callable(record):
        return False
    try:
        record(actor="owner", action=action, why=why, cause="skills.updates", metadata=metadata)
        return True
    except Exception:
        logger.warning("optional skill update intent projection failed", exc_info=True)
        return False


class SkillUpdatesBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    skill: str = Field(..., pattern=r"^[a-z0-9][a-z0-9._-]{0,63}$")
    opted_out: StrictBool


@router.post("/api/skills/updates", dependencies=[Depends(admin_guard)])
async def skill_updates(body: SkillUpdatesBody):
    """H024 — opt one installed skill out of source updates, or back in (``nerva skills
    opt-out|opt-in NAME``). While it is out, neither its tap, the import pin, the vendored
    catalog nor a commit the owner names replaces its bytes, forced or not (a marketplace
    install is not such an update). The choice is written to disk and belongs to this install:
    removing the skill and installing it again starts opted in. ``skill`` is the folder slug; one that no pinned source installed answers 409 ``no_source``."""
    orch = get_orch()
    if not orch or getattr(orch, "skill_importer", None) is None:
        return JSONResponse({"error": "not initialized"}, status_code=503)
    try:
        changed = await asyncio.to_thread(pinned_update.choose, orch.skill_importer.skills_dir, body.skill,
                                          body.opted_out)
    except pinned_update.UpdateRefused as exc:
        return JSONResponse(exc.as_dict(), status_code=exc.status)
    except OSError:
        logger.warning("a skill update choice could not be saved", exc_info=True)
        return JSONResponse({"ok": False, "error": "the choice could not be saved; nothing changed",
                             "reason": "write_failed"}, status_code=503)
    word = "out of" if body.opted_out else "in to"
    audited = changed and _record_intent(
        orch, "skill.updates.opt_out" if body.opted_out else "skill.updates.opt_in",
        f"the owner opted {body.skill} {word} source updates", {"skill": body.skill, "opted_out": body.opted_out})
    return {"ok": True, "skill": body.skill, "opted_out": body.opted_out, "changed": changed, "audited": audited}


def _opted_out_of_updates(importer) -> list[str] | None:
    """The skills the owner opted out of updates; None when that list cannot be read."""
    try:
        return pinned_update.list_opted_out(importer.skills_dir)
    except (pinned_update.UpdateRefused, OSError, AttributeError, TypeError):
        return None


@router.get("/api/skills/installed", dependencies=[Depends(admin_guard)])
async def skill_installed(name: str = Query(min_length=1, max_length=200)):
    """H147 — one installed skill as the Skills page opens it: SKILL.md and its other files as
    text (bounded; a file cut short, binary or behind a link says so), what the code-pattern
    check found, the ``fingerprint`` an edit is checked against, and ``not_editable``, the
    reason a batch would refuse to change it now. It names no local path."""
    import asyncio

    orch = get_orch()
    loader = getattr(orch, "skills", None) if orch else None
    if loader is None:
        return component_unavailable("skills are not available")
    view = await asyncio.to_thread(loader.installed_skill_detail, name)
    if view is None:
        return nocache_json({"error": "unknown_skill"}, status_code=404)
    return nocache_json(view)


@router.get("/skills/imported", dependencies=[Depends(user_guard)])   # manifests carry local source paths
async def skills_imported():
    orch = get_orch()
    if not orch:
        return JSONResponse({"error": "not initialized"}, status_code=503)
    imported = orch.skill_importer.list_imported()
    # Adopt lane slice 3: the vendored Hermes catalog the import above takes as
    # source "hermes-catalog" (counts, one row a skill, what each needs; no file bytes).
    return nocache_json({"imported": imported, "hermes_catalog": hermes_catalog.listing(imported),
                         "updates_opted_out": _opted_out_of_updates(orch.skill_importer)})


#: What a code of the remote import means for a catalog skill with code, and what helps.
_PACKAGE_WHY = {
    "authorization_unavailable": "the action kernel could not be asked, so nothing was fetched",
    "egress_denied": "the hub may not reach raw.githubusercontent.com, where the files of this skill are",
    "fetch_failed": "GitHub did not give the hub every file of this skill; try again",
    "source_identity_mismatch": "what GitHub answered is not this skill",
    "digest_mismatch": "a file GitHub served is not the one the catalog names",
    "install_denied": "the action kernel refused this install",
    "invalid_skill": "a file of this skill is not text, or its SKILL.md is not valid",
    "staging_failed": "the skill's files could not be written",
}


async def _catalog_package(orch, ident: str, *, repair: bool = False, force: bool = False,
                           update: bool = False):
    """H336 — install, repair or update a catalog skill that carries code; None when ``ident`` is
    no such skill. The files are fetched at the catalog's commit, each checked against the digest
    this release ships, the package is scanned, and it waits for the owner's review: nothing of
    it runs, and no model is offered it, before the owner approves the files they read."""
    from agents.core.skills import package_scan

    importer = orch.skill_importer
    try:
        catalog, entry = await asyncio.to_thread(catalog_package.locate, ident)
    except hermes_catalog.CatalogError as exc:
        return _catalog_refusal(ident, hermes_catalog.InstallRefusal("catalog_unavailable", str(exc)))
    if not catalog_package.carries_code(entry):
        return None
    slug = entry["slug"]
    target = Path(importer.skills_dir) / slug
    held = await asyncio.to_thread(hermes_catalog.catalog_record, target, entry) is not None
    pin, refused = catalog_package.offered(catalog, entry, held=held)
    if refused is not None:
        return _catalog_refusal(ident, refused)
    plan, about = None, {"skill": slug, "path": entry["path"], "commit": catalog.commit}
    if repair or held:
        try:
            plan = await asyncio.to_thread(catalog_package.plan, Path(importer.skills_dir), pin, entry, force=force,
                                           update=update)
        except pinned_update.UpdateRefused as exc:
            if exc.reason in ("local_edits", "not_installed", "not_from_catalog"):
                return _catalog_refusal(ident, hermes_catalog.InstallRefusal(exc.reason, exc.message, exc.files))
            return JSONResponse(exc.as_dict(), status_code=exc.status)
        if plan.intact:
            return {"ok": True, "action": "repair", "status": "intact", "changed": False, **about, "restored": [],
                    "replaced": [], "backed_up": [], "backup_dir": "", "audited": False}
    elif target.exists() or target.is_symlink():
        return JSONResponse({"ok": False, "reason": "exists",
                             "error": f"a skill folder or name '{slug}' is already taken by a skill the catalog did "
                                      "not install; nothing was written. Remove or rename it first"}, status_code=409)
    with package_scan.reporting() as scan:
        result = await _import_remote(orch, hermes_catalog.REQUEST_SOURCE, slug, {}, site_pin=pin, plan=plan)
    if isinstance(result, JSONResponse):
        said = json.loads(bytes(result.body))
        if said.get("reason") in _PACKAGE_WHY and "problems" not in said:
            said["error"] = f"the catalog skill '{slug}' was not installed: {_PACKAGE_WHY[said['reason']]}. " \
                            "Nothing was changed"
            return JSONResponse(said, status_code=result.status_code)
        return result
    result.update(about, quarantined=True, changed=True, action="install" if plan is None else "repair",
                  code_files=[f["path"] for f in entry["files"] if f.get("executable")],
                  restored=list(plan.restored) if plan else [], replaced=list(plan.replaced) if plan else [],
                  backed_up=list(plan.replaced) if plan else [], backup_dir=str(plan.backup or "") if plan else "")
    if scan.get("findings"):
        result["scan"] = scan
    if plan is None:
        result["audited"] = _record_intent(
            orch, "skill.install", f"the owner installed {slug}, which carries code, from the Hermes catalog "
                                   f"@{catalog.commit[:8]}; it waits for review",
            {**about, "status": result["status"], "scan": scan.get("verdict"), "package_sha256": scan.get("content_sha256")})
    return result


def _catalog_refusal(skill_name, refused) -> JSONResponse:
    """Why the Hermes catalog did not hand a skill to the importer."""
    if refused.reason == "not_found":
        return JSONResponse({"ok": False, "error": f"Skill '{skill_name}' not found in the Hermes catalog",
                             "reason": "not_found"}, status_code=404)
    if refused.reason == "upstream_only":
        return JSONResponse({"ok": False, "reason": "upstream_only", "code_files": list(refused.files),
                             "error": f"the Hermes skill '{skill_name}' carries code and was not fetched; nothing was "
                                      "written. Install it from the catalog (POST /api/skills/catalog/install)"},
                            status_code=422)
    if refused.reason in ("package_too_large", "package_unsafe"):
        return JSONResponse({"ok": False, "reason": refused.reason, "code_files": list(refused.files),
                             "error": f"the Hermes skill '{skill_name}' is not installed: {refused.detail}; nothing "
                                      "was written"}, status_code=422)
    if refused.reason == "excluded":
        return JSONResponse({"ok": False, "reason": "excluded", "why": refused.detail,
                             **({"code_files": list(refused.files)} if refused.files else {}),
                             "error": f"the Hermes skill '{skill_name}' is not in the installable catalog "
                                      f"({refused.detail}); nothing was written"}, status_code=422)
    if refused.reason == "not_installed":
        return JSONResponse({"ok": False, "reason": "not_installed",
                             "error": f"the Hermes skill '{skill_name}' is not installed; install it instead "
                                      "of repairing it"}, status_code=404)
    if refused.reason == "not_from_catalog":
        return JSONResponse({"ok": False, "reason": "not_from_catalog",
                             "error": f"the folder of '{skill_name}' was not written by a catalog install of "
                                      "that skill; it was left as it is"}, status_code=409)
    if refused.reason in ("opted_out", "choices_unavailable") or "lock" in refused.reason \
            or refused.reason == "unconfirmed":
        return JSONResponse({"ok": False, "reason": refused.reason, "error": refused.detail},
                            status_code=503 if refused.reason.endswith("_unavailable") else 409)
    if refused.reason == "local_edits":
        return JSONResponse({"ok": False, "reason": "local_edits", "files": list(refused.files),
                             "error": f"the installed files of '{skill_name}' were edited; nothing was written. "
                                      "Repair with force to replace them (a copy of each is kept)"},
                            status_code=409)
    if refused.reason == "not_plain":
        return JSONResponse({"ok": False, "reason": "not_plain", "files": list(refused.files),
                             "error": f"{', '.join(refused.files[:3])} in the folder of '{skill_name}' is a link, a "
                                      "folder where the catalog has a file, or a file where it has a folder; "
                                      "nothing was written. Move it out of that folder, then try again"},
                            status_code=409)
    logger.warning("Hermes catalog unavailable: %s", refused.detail)
    return JSONResponse({"ok": False, "reason": "catalog_unavailable",
                         "error": "the vendored Hermes catalog does not match its manifest; nothing was "
                                  "written (run scripts/hermes_vendor.py status)"}, status_code=503)


class CatalogInstallBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    skill: str = Field(..., min_length=1, max_length=200)
    repair: StrictBool = False
    #: H147 — with ``repair``: the owner asked for the newer version, so a file they deleted
    #: or added is an edit (409 ``local_edits``), not damage to put right.
    update: StrictBool = False
    force: StrictBool = False

    @model_validator(mode="after")
    def _update_is_a_repair(self):
        if self.update and not self.repair:
            raise ValueError("update goes with repair")
        return self


def _catalog_backups():
    """Where a forced repair keeps the owner's edited files: outside every skills tree."""
    from agents.core.paths import data_path

    return data_path(*hermes_catalog.REPAIR_BACKUP_PARTS)


@router.post("/api/skills/catalog/install", dependencies=[Depends(admin_guard)])
async def catalog_install(body: CatalogInstallBody):
    """H336 — the owner installs or repairs one skill of the vendored Hermes catalog
    (Hermes: ``hermes skills install official/<category>/<skill>``, ``repair-official``).

    An admin route, for this catalog only: its skills are pinned to one upstream commit and
    byte-verified before every write. Those of instructions and plain data ship with the hub;
    the files of one that carries code are fetched, scanned and quarantined for the owner's
    review (:func:`_catalog_package`). ``POST /skills/import`` (admin too) takes the same catalog as source
    ``hermes-catalog`` without repair; its remote sources cross the action kernel and
    governed egress for each request. ``skill`` is a slug, ``<category>/<skill>``,
    the upstream path or ``official/<category>/<skill>``. A skill a catalog install already
    wrote, or ``repair: true``, is repaired: deleted files are restored from the vendored
    bytes, an edited file refuses the repair (409 ``local_edits``) unless ``force``, which
    keeps a copy first; with ``update`` a file the owner deleted or added refuses it as well.
    A write is recorded in the intent log as ``skill.install`` or
    ``skill.repair``; a skill with code that moves to a newer version, as ``skill.update``."""
    orch = get_orch()
    if not orch or getattr(orch, "skill_importer", None) is None:
        return JSONResponse({"error": "not initialized"}, status_code=503)
    packaged = await _catalog_package(orch, body.skill, repair=body.repair, force=body.force, update=body.update)
    if packaged is not None:
        return packaged
    try:
        result, refused = await hermes_catalog.owner_install(
            orch.skill_importer, body.skill, repair_it=body.repair, force=body.force, update=body.update,
            backup_dir=await asyncio.to_thread(_catalog_backups))
    except OSError:
        logger.warning("Hermes catalog install could not write its files", exc_info=True)
        return JSONResponse({"ok": False, "error": "the skill's files could not be written",
                             "reason": "write_failed"}, status_code=500)
    if refused is not None:
        return _catalog_refusal(body.skill, refused)
    if result is None:
        blocked = _scan_refused(orch.skill_importer)
        if blocked is not None:
            return JSONResponse({"ok": False, **blocked[0]}, status_code=blocked[1])
        reason, problems = _import_outcome(orch.skill_importer)
        if reason == "ledger_unavailable":
            return _import_not_recorded(body.skill)
        if reason in ("name_taken", "exists"):
            return JSONResponse({"ok": False, "reason": reason,
                                 "error": f"a skill folder or name '{body.skill}' is already taken by a skill the "
                                          "catalog did not install; nothing was written. Remove or rename it "
                                          "first"}, status_code=409)
        if problems:
            return JSONResponse({"ok": False, "reason": "invalid_skill_md", "problems": [p.as_dict() for p in problems],
                                 "error": f"the catalog skill '{body.skill}' has a SKILL.md that is not valid"},
                                status_code=422)
        return JSONResponse({"ok": False, "reason": reason or "refused",
                             "error": f"the catalog skill '{body.skill}' was not written"}, status_code=409)
    audited = False
    if result.get("changed"):
        try:
            await _rediscover(orch)
        except Exception:
            logger.warning("skill discovery after a catalog install failed", exc_info=True)
        audit = getattr(orch, "intent_log", None)
        if callable(getattr(audit, "record", None)):
            action = "skill.install" if result["action"] == "install" else "skill.repair"
            why = (f"the owner installed {result['skill']} from the Hermes catalog @{result['commit'][:8]}"
                   if action == "skill.install" else
                   f"the owner repaired {result['skill']} from the Hermes catalog @{result['commit'][:8]}")
            try:
                audit.record(actor="owner", action=action, why=why, cause="skills.catalog",
                             metadata={k: result.get(k) for k in (
                                 "skill", "path", "commit", "status", "restored", "replaced", "backed_up")})
                audited = True
            except Exception:
                logger.warning("optional catalog install intent projection failed", exc_info=True)
    return {"ok": True, **result, "audited": audited}


# ── Agent Marketplace Endpoints (H5.8) ───────────────────────────

def _installed(marketplace, install, *args, **how) -> tuple[bool, dict]:
    """One install, and H507's code warnings of that package (warn-only) when there are any.
    Read here, in the worker thread that installed it: another install may end meanwhile."""
    ok = install(*args, **how)
    found = getattr(marketplace, "last_install_warnings", None)
    return bool(ok), {"code_warnings": list(found)} if isinstance(found, list) and found else {}


class PublishSkillBody(BaseModel):
    name: str


class InstallSkillBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str
    expected_revision: StrictStr | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")
    expected_source: StrictStr | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")

    @model_validator(mode="after")
    def require_guard_pair(self):
        if ("expected_revision" in self.model_fields_set or "expected_source" in self.model_fields_set) and (
                not self.expected_revision or not self.expected_source):
            raise ValueError("expected_revision and expected_source are required together")
        return self


class InstallZipBody(BaseModel):
    zip_base64: str


@router.get("/api/skills/marketplace", dependencies=[Depends(admin_guard)])
async def marketplace_list():
    orch = get_orch()
    if not orch:
        return JSONResponse({"error": "not initialized"}, status_code=503)
    try:
        skills = orch.marketplace.list_skills()
        return {"skills": skills}
    except Exception:
        logger.exception("Failed to list marketplace skills")
        return JSONResponse({"error": "internal error", "code": 500}, status_code=500)


@router.get("/api/skills/marketplace/history", dependencies=[Depends(admin_guard)])
async def marketplace_history(name: str | None = None):
    """0.58 read surface: the version-history ledger (publish/install/uninstall
    events + stats, and current/rollback-target for a given ``name``). Reports
    ``enabled: False`` when no ledger is attached (JARVIS_SKILL_HISTORY unset)."""
    orch = get_orch()
    if not orch:
        return JSONResponse({"error": "not initialized"}, status_code=503)
    try:
        return await asyncio.to_thread(orch.marketplace.history_view, name)
    except Exception:
        logger.exception("Failed to read marketplace history")
        return JSONResponse({"error": "internal error", "code": 500}, status_code=500)


@router.get("/api/skills/marketplace/{name}/versions", dependencies=[Depends(admin_guard)])
async def marketplace_versions(name: str):
    orch = get_orch()
    if not orch:
        return JSONResponse({"error": "not initialized"}, status_code=503)
    try:
        return await asyncio.to_thread(orch.marketplace.versions_view, name)
    except FileNotFoundError:
        return JSONResponse({"error": "skill not found in registry"}, status_code=404)
    except Exception:
        logger.exception("Failed to list marketplace versions")
        return JSONResponse({"error": "internal error", "code": 500}, status_code=500)


@router.get("/api/skills/marketplace/{name}/install-preview", dependencies=[Depends(admin_guard)])
async def marketplace_install_preview(name: str, expected_revision: str = Query(..., pattern=r"^[0-9a-f]{64}$")):
    orch = get_orch()
    if not orch:
        return JSONResponse({"error": "not initialized"}, status_code=503)
    try:
        from agents.core.skills import install_preview
        def inspect():
            zip_data = orch.marketplace.preview_package(name, expected_revision)
            # H332: the owner sees the scan, and what an install would do, before the click.
            return {**install_preview.preview(orch.marketplace, name, zip_data),
                    "scan": orch.marketplace.review_package(zip_data)}
        return await asyncio.to_thread(inspect)
    except StaleMarketplaceRevision:
        return JSONResponse({"error": "marketplace revision changed"}, status_code=409)
    except BrokerOnlyInstall:
        return JSONResponse({"error": "acquired packages deploy via the sandbox broker"}, status_code=403)
    except FileNotFoundError:
        return JSONResponse({"error": "skill not found in registry"}, status_code=404)
    except ValueError:
        return JSONResponse({"error": "skill preview could not be completed"}, status_code=422)
    except Exception:
        logger.exception("Failed to preview marketplace install")
        return JSONResponse({"error": "internal error", "code": 500}, status_code=500)


@router.get("/api/skills/install-scans", dependencies=[Depends(admin_guard)])
async def skill_install_scans(name: str | None = Query(default=None, max_length=200),
                              limit: int = Query(default=20, ge=1, le=200)):
    """H332 — what the package scan said of each skill package and what was decided, newest
    first, with the signature it carried: what was known at install time. Read-only."""
    orch = get_orch()
    if not orch or getattr(orch, "marketplace", None) is None:
        return JSONResponse({"error": "not initialized"}, status_code=503)
    try:
        rows = await asyncio.to_thread(orch.marketplace.scans.decisions, name=name, limit=limit)
    except Exception:
        logger.warning("the skill install scans could not be read", exc_info=True)
        return JSONResponse({"error": "the install scans could not be read"}, status_code=503)
    return JSONResponse({"decisions": rows}, headers={"Cache-Control": "no-store"})


class RollbackSkillBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expected_revision: StrictStr | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")
    target_revision: StrictStr | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")

    @model_validator(mode="after")
    def require_guard_pair(self):
        if self.model_fields_set and (not self.expected_revision or not self.target_revision):
            raise ValueError("expected_revision and target_revision are required together")
        return self


@router.post("/api/skills/marketplace/{name}/rollback", dependencies=[Depends(admin_guard)])
async def marketplace_rollback(name: str, body: RollbackSkillBody | None = None):
    """Restore a reviewed catalog revision, or the latest archive for legacy callers
    (reversible; the current package is archived first). The restored package replaces
    the registry row but is not installed — ``install_skill`` re-deploys it through the
    moderation gate. 422 when there's nothing to restore."""
    orch = get_orch()
    if not orch:
        return JSONResponse({"error": "not initialized"}, status_code=503)
    try:
        result = (await asyncio.to_thread(
            orch.marketplace.restore_prior_package, name,
            expected_revision=body.expected_revision, target_revision=body.target_revision)
            if body is not None and body.model_fields_set
            else await asyncio.to_thread(orch.marketplace.restore_prior_package, name))
        return JSONResponse(result, status_code=200 if result.get("ok") else 422)
    except StaleMarketplaceRevision:
        return JSONResponse({"error": "marketplace revision changed"}, status_code=409)
    except Exception:
        logger.exception("Failed to roll back marketplace skill")
        return JSONResponse({"error": "internal error", "code": 500}, status_code=500)


@router.post("/api/skills/marketplace/publish", dependencies=[Depends(admin_guard)])
async def marketplace_publish(body: PublishSkillBody):
    orch = get_orch()
    if not orch:
        return JSONResponse({"error": "not initialized"}, status_code=503)
    try:
        res = orch.marketplace.publish_skill(body.name)
        return {"ok": True, "published": res}
    except SkillDocumentInvalid as e:
        return _invalid_skill_md(e, f"skill '{body.name}' has a SKILL.md that is not valid, and was not published")
    except PermissionError:
        logger.warning("Skill publish blocked by supply-chain contract")
        return JSONResponse({"error": f"skill '{body.name}' blocked by supply-chain contract"},
                            status_code=403)
    except FileNotFoundError as e:
        return error_json(e, 404, "skill not found")
    except SkillSourceSnapshotError:
        # A link, a special file, or a file that could not be read stably: nothing was packed
        # (review-H318c m-7, review-H318f n-4).
        return JSONResponse({"error": f"skill '{body.name}' holds a link, a special file, or a file that "
                                      "could not be read stably, and was not published", "reason": "skill_source_refused"}, status_code=422)
    except Exception:
        logger.exception("Failed to publish skill")
        return JSONResponse({"error": "internal error", "code": 500}, status_code=500)


@router.post("/api/skills/marketplace/install", dependencies=[Depends(admin_guard)])
async def marketplace_install(body: InstallSkillBody):
    orch = get_orch()
    if not orch:
        return JSONResponse({"error": "not initialized"}, status_code=503)
    from agents.core.skills import package_scan

    try:
        reviewed = ({"expected_revision": body.expected_revision, "expected_source": body.expected_source}
                    if body.expected_revision is not None else {})
        with package_scan.reporting() as scan:
            ok, warned = await asyncio.to_thread(_installed, orch.marketplace, orch.marketplace.install_skill,
                                                 body.name, **reviewed)
        if ok:
            await _rediscover(orch)
            return {"ok": True, "installed": body.name, **warned, **_scan_result(scan)}
        return JSONResponse({"error": f"Failed to install skill '{body.name}'"}, status_code=500)
    except SkillDocumentInvalid as e:
        # Before the ValueError below: the package was found, its SKILL.md is the problem.
        return _invalid_skill_md(e, f"skill '{body.name}' has a SKILL.md that is not valid, and was not installed")
    except StaleMarketplaceRevision:
        return JSONResponse({"error": "marketplace package or local skill changed"}, status_code=409)
    except BrokerOnlyInstall:
        # Not a moderation verdict: an acquired package's code never lands in
        # skills/, so this endpoint is simply the wrong path for it. Reported
        # separately because "blocked by moderation/signature policy" sent
        # operators to moderate a package that moderation could never unblock.
        logger.warning("Skill install refused: acquired packages deploy via the sandbox broker")
        return JSONResponse(
            {
                "error": (
                    f"skill '{body.name}' is an acquired package — it deploys through "
                    "the sandbox broker, not this endpoint"
                ),
                "install_path": "sandbox-broker",
            },
            status_code=403,
        )
    except package_scan.PackageRefused as exc:
        payload, status = _scan_refusal(exc.reason, exc.as_dict())
        return JSONResponse(payload, status_code=status)
    except PermissionError:
        # Blocked by the moderation/signature gate (H12.12). Don't log the
        # caller-supplied name (log-injection); the response echoes it instead.
        logger.warning("Skill install blocked by moderation/signature policy")
        return JSONResponse(
            {"error": f"skill '{body.name}' blocked by moderation/signature policy"},
            status_code=403,
        )
    except ValueError:
        # Observed in a real session as three POSTs → 404 in two seconds: the
        # name reached the endpoint but is in neither registry table.
        logger.warning("Skill install failed: no such skill in the marketplace registry")
        return JSONResponse({"error": f"skill '{body.name}' not found in registry"}, status_code=404)
    except SkillLedgerError as exc:
        return _not_recorded(exc)
    except Exception:
        logger.exception("Failed to install skill")
        return JSONResponse({"error": "internal error", "code": 500}, status_code=500)


@router.post("/api/skills/marketplace/install-zip", dependencies=[Depends(admin_guard)])
async def marketplace_install_zip(body: InstallZipBody):
    orch = get_orch()
    if not orch:
        return JSONResponse({"error": "not initialized"}, status_code=503)
    from agents.core.skills import package_scan

    try:
        import base64
        zip_bytes = base64.b64decode(body.zip_base64)
        with package_scan.reporting() as scan:
            ok, warned = await asyncio.to_thread(_installed, orch.marketplace, orch.marketplace.install_from_zip,
                                                 zip_bytes)
        if ok:
            await _rediscover(orch)
            return {"ok": True, **warned, **_scan_result(scan)}
        return JSONResponse({"error": "Failed to install skill from zip"}, status_code=500)
    except SkillDocumentInvalid as e:
        return _invalid_skill_md(e, "the package's SKILL.md is not valid, and nothing was installed")
    except package_scan.PackageRefused as exc:
        payload, status = _scan_refusal(exc.reason, exc.as_dict())
        return JSONResponse(payload, status_code=status)
    except PackageLayout as exc:
        return JSONResponse({"error": f"skill package rejected: {exc}"}, status_code=400)
    except (PermissionError, ValueError):
        # Rejected by the zip-slip guard or the signature gate (H12.12).
        logger.warning("Skill zip install rejected (unsafe path or signature policy)")
        return JSONResponse(
            {"error": "skill package rejected (unsafe path or signature policy)"},
            status_code=400,
        )
    except SkillLedgerError as exc:
        return _not_recorded(exc)
    except Exception:
        logger.exception("Failed to install skill from zip")
        return JSONResponse({"error": "internal error", "code": 500}, status_code=500)


@router.post("/api/skills/marketplace/zip-preview", dependencies=[Depends(admin_guard)])
async def marketplace_zip_preview(body: InstallZipBody):
    """H647: what a ZIP would install, before it does: the skill's name, the files that would change,
    what it may do or needs, and what the package check says. Nothing is placed, run or recorded."""
    orch = get_orch()
    if not orch:
        return JSONResponse({"error": "not initialized"}, status_code=503)
    import base64

    from agents.core.skills import install_preview

    def inspect():
        zip_data = base64.b64decode(body.zip_base64)
        return {**install_preview.preview(orch.marketplace, None, zip_data),
                "scan": orch.marketplace.review_package(zip_data)}

    try:
        return await asyncio.to_thread(inspect)
    except SkillDocumentInvalid as e:
        return _invalid_skill_md(e, "the package's SKILL.md is not valid, so it cannot be installed")
    except PackageLayout as exc:
        return JSONResponse({"error": f"this is not a skill package that can be installed: {exc}"}, status_code=422)
    except (PermissionError, ValueError):
        logger.warning("Skill zip preview refused (unsafe path or not a package)")
        return JSONResponse({"error": "this is not a skill package that can be installed"}, status_code=422)
    except Exception:
        logger.exception("Failed to preview a skill zip")
        return JSONResponse({"error": "internal error", "code": 500}, status_code=500)


class ReviewSkillBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str
    status: str = Field(..., pattern="^(pending|approved|rejected)$")
    expected_revision: StrictStr | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")

    @model_validator(mode="after")
    def reject_null_guard(self):
        if "expected_revision" in self.model_fields_set and self.expected_revision is None:
            raise ValueError("expected_revision cannot be null")
        return self


@router.post("/api/skills/marketplace/review", dependencies=[Depends(admin_guard)])
async def marketplace_review(body: ReviewSkillBody):
    """Moderate a marketplace skill (H12.12): set review status to approved/rejected/pending."""
    orch = get_orch()
    if not orch:
        return JSONResponse({"error": "not initialized"}, status_code=503)
    try:
        if body.expected_revision is None:
            await asyncio.to_thread(orch.marketplace.set_review_status, body.name, body.status)
        else:
            await asyncio.to_thread(orch.marketplace.set_review_status, body.name, body.status,
                                    expected_revision=body.expected_revision)
        return {"ok": True, "name": body.name, "review_status": body.status}
    except StaleMarketplaceRevision:
        return JSONResponse({"error": "marketplace revision changed"}, status_code=409)
    except ValueError:
        return JSONResponse({"error": f"skill '{body.name}' not found in registry"}, status_code=404)
    except Exception:
        logger.exception("Failed to set skill review status")
        return JSONResponse({"error": "internal error", "code": 500}, status_code=500)


class UninstallSkillBody(BaseModel):
    name: str
    purge: bool = False


@router.post("/api/skills/marketplace/uninstall", dependencies=[Depends(admin_guard)])
async def marketplace_uninstall(body: UninstallSkillBody):
    """0.58 — uninstall an installed skill (remove its directory). With `purge`,
    also drop the marketplace registry row. The package is retained by default so
    `install` can restore it."""
    orch = get_orch()
    if not orch:
        return JSONResponse({"error": "not initialized"}, status_code=503)
    try:
        # Resolve the on-disk dir up front so we can drop it from the live loader
        # by path (the loader keys by manifest title, which may differ from the dir).
        removed_dir = (orch.marketplace.skills_dir / body.name).resolve()
        # The registry row is filed under the SKILL.md title, not the folder name, and
        # that title is only readable while the directory still exists — so resolve it
        # (and whether a row is actually there) BEFORE the uninstall.
        registry_key = orch.marketplace.registry_key(body.name)
        was_registered = bool(body.purge) and orch.marketplace.is_registered(registry_key)
        # H349: whose usage row goes is read off the folder while it is still there — the
        # name it registers under and the install id it carries.
        from agents.core.skills.loader import install_id_of, loader_name

        going_name, going_id = "", ""
        if removed_dir.is_dir():
            going_name, going_id = loader_name(removed_dir), install_id_of(removed_dir)
        # H346: the whole folder is read and kept first, so a large one takes a while.
        removed = await asyncio.to_thread(orch.marketplace.uninstall_skill, body.name, purge=body.purge)
        # OBSERVE the outcome. This used to return `body.purge` — the caller's own
        # request flag echoed back — so the HUD reported "registry row purged" even when
        # the delete matched nothing and the published package survived, blob and all.
        purged = was_registered and not orch.marketplace.is_registered(registry_key)
    except PermissionError:
        logger.warning("Skill uninstall blocked by supply-chain contract")
        return JSONResponse({"error": f"skill '{body.name}' blocked by supply-chain contract"},
                            status_code=403)
    except ValueError:
        return JSONResponse({"error": f"invalid skill name '{body.name}'"}, status_code=400)
    except SkillLedgerError as exc:
        return _not_recorded(exc)
    except Exception:
        logger.exception("Failed to uninstall skill")
        return JSONResponse({"error": "internal error", "code": 500}, status_code=500)
    if not removed and not body.purge:
        return JSONResponse({"error": f"skill '{body.name}' is not installed"}, status_code=404)
    if removed:
        # Forget the skill in the live loader (match by on-disk path, not name).
        import contextlib
        for key in [k for k, s in list(orch.skills.skills.items())
                    if Path(getattr(s, "path", "")).resolve() == removed_dir]:
            with contextlib.suppress(Exception):
                del orch.skills.skills[key]
        # H349: uninstalled for good, pinned or not (the owner's own act): ITS usage row
        # goes with it, so a later skill of the name inherits nothing. A row that belongs
        # to another folder still holding the name (the source a package was published
        # from, a duplicate) is left alone; that folder then takes the slot again.
        forget_removed = getattr(orch.skills, "forget_removed", None)
        if going_name and callable(forget_removed) and forget_removed(going_name, going_id):
            with contextlib.suppress(Exception):
                await _rediscover(orch)
        # DRA-54 — drop the owner approval bound to that path immediately, so a
        # re-created (byte-identical) tree at the same path cannot inherit it.
        with contextlib.suppress(Exception):
            orch.skills.revoke_approval(removed_dir)
    return {"ok": True, "uninstalled": body.name, "removed": removed, "purged": purged}


_PENDING_REASON = "pending review (CDX-8 quarantine)"


class ProcedureBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    agent: StrictStr = Field(..., pattern=r"^[a-z][a-z0-9_-]*$", max_length=64)
    description: StrictStr
    steps: list[StrictStr] = Field(..., min_length=1, max_length=20)
    request_id: StrictStr = Field(..., min_length=32, max_length=32, pattern=r"^[0-9a-f]{32}$")

    @field_validator("agent", "request_id")
    @classmethod
    def exact_identifier(cls, value, info):
        pattern = r"[a-z][a-z0-9_-]*" if info.field_name == "agent" else r"[0-9a-f]{32}"
        if re.fullmatch(pattern, value) is None:
            raise ValueError("invalid identifier")
        return value

    @field_validator("description", "steps")
    @classmethod
    def one_line(cls, value):
        lines = value if isinstance(value, list) else [value]
        if any(not line.strip() or len(line) > 300 or len(line.splitlines()) != 1
               or any(unicodedata.category(char)[0] == "C" for char in line) for line in lines):
            raise ValueError("each description and step must be one nonempty line of at most 300 characters")
        return value


class ProcedureSuccess(BaseModel):
    ok: Literal[True]
    pending: Literal[True]
    skill: str
    review_deferred: bool


def _procedure_reply(body: dict, status: int = 200) -> JSONResponse:
    return JSONResponse(body, status_code=status, headers={"Cache-Control": "no-store"})


def _procedure_pending_reply(loader, folder):
    try:
        marker = folder / "PENDING_REVIEW"
        if marker.is_symlink() or not marker.is_file():
            raise OSError("pending procedure is unreadable")
        raw = source_snapshot(folder).read_bytes("SKILL.md")
        if raw is None:
            raise OSError("procedure manifest is missing")
        name = loader.manifest_name(folder, raw.decode("utf-8"))
    except (OSError, UnicodeError, ValueError, SkillSourceSnapshotError):
        return _procedure_reply({"error": "procedure review is unavailable",
                                 "reason": "procedure_unavailable"}, 503)
    from agents.core import safe_mode

    # Safe mode writes the pending folder but leaves personal skills out of discovery.
    result = ProcedureSuccess(ok=True, pending=True, skill=name, review_deferred=safe_mode.enabled())
    return _procedure_reply(result.model_dump(), 202)


def _recover_interrupted_procedure(folder, request_id, digest):
    """A pre-publication reservation may be removed only under its request lock."""
    try:
        if (folder.is_symlink() or folder.resolve() != folder.parent.resolve() / folder.name
                or not folder.is_dir() or (folder / "SKILL.md").exists()):
            return False
        files = list(folder.iterdir())
        if any(item.is_symlink() or not item.is_file()
               or item.name not in {"PROCEDURE_REQUEST", "PROCEDURE_REQUEST.tmp",
                                    "PENDING_REVIEW", "SKILL.md.tmp"} for item in files):
            return False
        marker = folder / "PROCEDURE_REQUEST"
        if marker.is_file() and marker.read_text(encoding="ascii").splitlines() != [request_id, digest]:
            return False
        for item in files:
            item.unlink()
        folder.rmdir()
        return True
    except (OSError, UnicodeError):
        return False


def _submit_procedure(orch, loader, body: ProcedureBody):
    from agents.core.paths import data_path
    from agents import web

    digest = hashlib.sha256(json.dumps(
        {"agent": body.agent, "description": body.description, "steps": body.steps},
        ensure_ascii=False, sort_keys=True, separators=(",", ":"),
    ).encode("utf-8")).hexdigest()
    slug = f"procedure_{body.request_id}"
    destination = _writable_skills_dir() / slug
    archive = data_path("skills", "discarded")
    receipt_dir = data_path("skills", "procedure-requests")
    receipt = receipt_dir / body.request_id
    intent = receipt_dir / f"{body.request_id}.intent"
    with locked_store(receipt_dir / "submit"):
        try:
            if receipt_dir.is_symlink() or receipt.is_symlink() or intent.is_symlink():
                raise OSError("linked procedure receipt")
            recorded_digest = receipt.read_text(encoding="ascii").strip() if receipt.exists() else None
            intent_digest = intent.read_text(encoding="ascii").strip() if intent.exists() else None
        except (OSError, UnicodeError):
            return _procedure_reply({"error": "procedure receipt is unavailable",
                                     "reason": "procedure_unavailable"}, 503)
        if recorded_digest is not None and recorded_digest != digest:
            return _procedure_reply({"error": "request_id was used for a different procedure",
                                     "reason": "request_conflict"}, 409)
        if intent_digest is not None and intent_digest != digest:
            return _procedure_reply({"error": "request_id was used for a different procedure",
                                     "reason": "request_conflict"}, 409)

        def keep_receipt():
            if recorded_digest is not None:
                return True
            try:
                receipt_dir.mkdir(parents=True, exist_ok=True)
                with receipt.open("x", encoding="ascii") as output:
                    output.write(digest + "\n")
                    output.flush()
                    os.fsync(output.fileno())
                return True
            except OSError:
                logger.warning("Procedure request receipt could not be saved", exc_info=True)
                return False

        if (intent_digest == digest and recorded_digest is None and destination.is_dir()
                and not (destination / "SKILL.md").exists()
                and not _recover_interrupted_procedure(destination, body.request_id, digest)):
            return _procedure_reply({"error": "procedure generation is incomplete",
                                     "reason": "procedure_unavailable"}, 503)
        candidates = [*archive.glob(f"{slug}-*"), destination] if archive.is_dir() else [destination]
        for candidate in candidates:
            if not candidate.exists() and not candidate.is_symlink():
                continue
            candidate_receipt = candidate / "PROCEDURE_REQUEST"
            try:
                if candidate.is_symlink() or candidate_receipt.is_symlink():
                    raise OSError("linked procedure receipt")
                recorded = candidate_receipt.read_text(encoding="ascii").splitlines()
            except (OSError, UnicodeError):
                return _procedure_reply({"error": "procedure receipt is unavailable",
                                         "reason": "procedure_unavailable"}, 503)
            if recorded != [body.request_id, digest]:
                return _procedure_reply({"error": "request_id was used for a different procedure",
                                         "reason": "request_conflict"}, 409)
            if candidate != destination:
                if not keep_receipt():
                    return _procedure_reply({"error": "procedure receipt is unavailable",
                                             "reason": "procedure_unavailable"}, 503)
                return _procedure_reply({"error": "procedure is no longer pending review",
                                         "reason": "procedure_decided"}, 409)
            if not (destination / "PENDING_REVIEW").is_file() and not (destination / "SKILL.md").is_file():
                return _procedure_reply({"error": "procedure generation is incomplete",
                                         "reason": "procedure_unavailable"}, 503)
            if not (destination / "PENDING_REVIEW").is_file():
                if not keep_receipt():
                    return _procedure_reply({"error": "procedure receipt is unavailable",
                                             "reason": "procedure_unavailable"}, 503)
                return _procedure_reply({"error": "procedure is no longer pending review",
                                         "reason": "procedure_decided"}, 409)
            pending = _procedure_pending_reply(loader, destination)
            if pending.status_code == 202 and not keep_receipt():
                return _procedure_reply({"error": "procedure receipt is unavailable",
                                         "reason": "procedure_unavailable"}, 503)
            return pending
        if recorded_digest is not None:
            return _procedure_reply({"error": "procedure is no longer pending review",
                                     "reason": "procedure_decided"}, 409)
        registered = getattr(getattr(orch, "config", None), "agents", {}).get(body.agent)
        if (body.agent == "all" or registered is None or getattr(registered, "status", None) != "active"
                or (body.agent != "jarvis" and body.agent not in getattr(orch, "agents", {}))
                or web._get_agent_settings().get(body.agent, {}).get("enabled") is False):
            return _procedure_reply({"error": "agent is not active", "reason": "agent_unavailable"}, 422)
        if intent_digest is None:
            try:
                with intent.open("x", encoding="ascii") as output:
                    output.write(digest + "\n")
                    output.flush()
                    os.fsync(output.fileno())
            except OSError:
                return _procedure_reply({"error": "procedure intent is unavailable",
                                         "reason": "procedure_unavailable"}, 503)
        try:
            created = loader.generate_skill(body.agent, body.description, body.steps,
                                            write_origin=WRITE_REVIEWED_REPLY,
                                            procedure_agents=[body.agent],
                                            procedure_request=(body.request_id, digest))
        except Exception:
            logger.warning("Owner procedure generation failed", exc_info=True)
            return _procedure_reply({"error": "procedure generation is unavailable",
                                     "reason": "procedure_unavailable"}, 503)
        if not created:
            return _procedure_reply({"error": "procedure generation was refused",
                                     "reason": "generation_refused"}, 409)
        pending = _procedure_pending_reply(loader, destination)
        if pending.status_code == 202 and not keep_receipt():
            return _procedure_reply({"error": "procedure receipt is unavailable",
                                     "reason": "procedure_unavailable"}, 503)
        return pending


@router.post("/api/skills/procedures", dependencies=[Depends(admin_guard)],
             status_code=202, response_model=ProcedureSuccess)
async def submit_procedure(body: ProcedureBody):
    """Submit one owner-edited, single-agent procedure for quarantined skill review.

    Retries with the same request_id and content return the pending skill's registry name.
    A changed body or an already decided procedure returns 409.
    """
    import asyncio

    orch = get_orch()
    loader = getattr(orch, "skills", None) if orch else None
    if loader is None:
        return _procedure_reply({"error": "skills are not available", "reason": "procedure_unavailable"}, 503)
    try:
        return await asyncio.to_thread(_submit_procedure, orch, loader, body)
    except StoreLockError:
        return _procedure_reply({"error": "procedure request lock is unavailable",
                                 "reason": "procedure_unavailable"}, 503)


class ProcedureDraftBody(BaseModel):
    """H417: what a draft is written from: the owner's words, one conversation, or both."""

    model_config = ConfigDict(extra="forbid")

    agent: StrictStr = Field(..., pattern=r"^[a-z][a-z0-9_-]*$", max_length=64)
    topic: StrictStr = Field(default="", max_length=MAX_TOPIC)
    session_id: StrictStr | None = Field(default=None, min_length=1, max_length=200)
    kind: Literal["procedure", "knowledge"] = "procedure"      # authoring.KINDS


@router.post("/api/skills/procedures/draft", dependencies=[Depends(admin_guard)])
async def draft_procedure(body: ProcedureDraftBody):
    """H417 — a first draft of a skill, for the owner to edit: one description and its steps,
    written by the local model against Nerva's authoring standard (``skills/authoring.py``)
    from ``topic`` and the conversation ``session_id``. Nothing is saved; what the owner
    makes of it goes to ``POST /api/skills/procedures``."""
    from agents.core.skills.authoring import DraftRefused, draft

    orch = get_orch()
    if not orch:
        return _procedure_reply({"error": "not initialized", "reason": "procedure_unavailable"}, 503)
    try:
        found = await draft(orch, agent=body.agent, topic=body.topic, session_id=body.session_id, kind=body.kind)
    except DraftRefused as exc:
        return _procedure_reply({"error": str(exc), "reason": exc.reason}, exc.status)
    return _procedure_reply(found)


class ProcedureRevisionBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    agent: StrictStr = Field(..., min_length=1, max_length=64)
    command: StrictStr = Field(..., min_length=1, max_length=64)
    steps: list[StrictStr] = Field(..., min_length=1, max_length=20)
    base_hash: StrictStr = Field(..., min_length=64, max_length=64)

    @field_validator("agent", "command", "base_hash")
    @classmethod
    def exact_revision_identifier(cls, value, info):
        pattern = (r"[a-z][a-z0-9_-]*" if info.field_name == "agent" else
                   r"[a-z][a-z0-9_-]{0,63}" if info.field_name == "command" else r"[0-9a-f]{64}")
        if re.fullmatch(pattern, value) is None:
            raise ValueError("invalid identifier")
        return value

    @field_validator("steps")
    @classmethod
    def valid_steps(cls, value):
        return ProcedureBody.one_line(value)


class ProcedureRevisionSurface(BaseModel):
    skill: str
    description: str
    steps: list[str]
    base_hash: str


class ProcedureRevisionAccepted(BaseModel):
    proposal_id: str
    skill: str


def _revision_surface(orch, agent: str, command: str):
    from agents.core.command_shortcuts import MAX_ROWS, project
    from agents.core.commands import CommandRegistry
    from agents.core.skills import procedure_revision, slash_load

    loader = getattr(orch, "skills", None)
    registry = getattr(orch, "commands", None)
    if loader is None or not isinstance(registry, CommandRegistry):
        return None
    rows = project(registry, loader, slots=MAX_ROWS, agent=agent).rows
    if not any(row.get("kind") == "skill" and row.get("name") == command
               and row.get("editable_procedure") is True for row in rows):
        return None
    invocation = slash_load.resolve("/" + command, loader)
    if invocation is None or invocation.problem:
        return None
    skill = loader.skills.get(invocation.skill_name)
    proposals = getattr(orch, "skill_proposals", None)
    return procedure_revision.read(loader, skill, agent, proposals=proposals) if skill is not None else None


@router.get("/api/skills/procedures/revision", dependencies=[Depends(admin_guard)],
            response_model=ProcedureRevisionSurface)
async def get_procedure_revision(agent: str = Query(..., min_length=1, max_length=64),
                                 command: str = Query(..., min_length=1, max_length=64)):
    import asyncio

    if re.fullmatch(r"[a-z][a-z0-9_-]*", agent) is None or re.fullmatch(r"[a-z][a-z0-9_-]{0,63}", command) is None:
        return _procedure_reply({"reason": "invalid_identifier"}, 422)
    surface = await asyncio.to_thread(_revision_surface, get_orch(), agent, command)
    if surface is None:
        return _procedure_reply({"reason": "procedure_unavailable"}, 404)
    return _procedure_reply({
        k: surface[k]
        for k in ("skill", "description", "steps", "base_hash",
                  "prior_hashes", "source_files", "runtime_dependencies")
    })


@router.post("/api/skills/procedures/revision", dependencies=[Depends(admin_guard)],
             status_code=202, response_model=ProcedureRevisionAccepted)
async def submit_procedure_revision(body: ProcedureRevisionBody):
    import asyncio

    from agents.core.security import quarantine
    from agents.core.skills.validate import validate_skill_md

    orch = get_orch()
    store = getattr(orch, "skill_proposals", None)
    queue = getattr(orch, "action_approvals", None)
    if store is None or queue is None:
        return _procedure_reply({"reason": "review_unavailable"}, 503)
    surface = await asyncio.to_thread(_revision_surface, orch, body.agent, body.command)
    if surface is None:
        return _procedure_reply({"reason": "procedure_unavailable"}, 404)
    if surface["base_hash"] != body.base_hash:
        return _procedure_reply({"reason": "stale_baseline"}, 409)
    proposed = (surface["prefix"] + surface["newline"].join(
        f"{i}. {step}" for i, step in enumerate(body.steps, 1)) + surface["newline"])
    if quarantine.detect_injection_normalized(proposed) or validate_skill_md(proposed.strip()):
        return _procedure_reply({"reason": "unsafe_procedure"}, 422)
    def queue_revision():
        from agents.core.skills.proposals import scan_change

        if scan_change(orch.skills.skills[surface["skill"]].path, proposed)["decision"] == "block":   # H332
            return None, "unsafe_procedure"
        rec = store.propose(surface["skill"], surface["current"], proposed, origin="owner_procedure_revision")
        if rec is None:
            return None, "no_change"
        card = store.queue_card(rec["id"], queue, agent=body.agent,
                                summary=f"Revise the steps of procedure '{surface['skill']}'")
        if not card:
            return None, "review_unavailable"
        return rec, ""

    try:
        rec, error = await asyncio.to_thread(queue_revision)
    except Exception:
        logger.warning("Procedure revision could not be queued", exc_info=True)
        return _procedure_reply({"reason": "review_unavailable"}, 503)
    if error:
        return _procedure_reply({"reason": error}, {"no_change": 409, "unsafe_procedure": 422}.get(error, 503))
    return _procedure_reply({"proposal_id": rec["id"], "skill": surface["skill"]}, 202)


def _held(skill) -> bool:
    return getattr(skill, "hold", "") in HOLD_TEXT


@router.get("/api/skills/pending", dependencies=[Depends(admin_guard)])
async def list_pending_skills():
    """CDX-8: skills awaiting owner review — quarantined, NOT yet executable: the generated and
    imported ones, and (H343) an installed one held because its files changed or are dangerous.
    SW-04: the folders of approved skills are read here, so an edit is listed at once, before a
    message or a reload has held the skill (``changed_since_approval``); so is one that was signed
    with the owner's key and edited since. A held skill whose folder is gone holds nothing to review."""
    orch = get_orch()
    if not orch:
        return JSONResponse({"error": "not initialized"}, status_code=503)

    def read() -> list[dict]:
        now = getattr(orch.skills, "review_hold", None)
        rows = []
        for name, s in list(orch.skills.skills.items()):
            found = now(s.path) if callable(now) and getattr(s, "external", False) else ""
            edited = found == CHANGED
            hold = s.hold if _held(s) and Path(s.path).is_dir() else found
            if hold or getattr(s, "signature_reason", "") == _PENDING_REASON:
                rows.append({"name": name, "description": getattr(s, "description", ""),
                             "agents": getattr(s, "agents", []), "changed_since_approval": edited,
                             # H343: why the load check holds it (its files changed, a dangerous line).
                             **({"held": hold, "reason": HOLD_TEXT[hold]} if hold else {})})
        return rows

    pending = await asyncio.to_thread(read)
    return JSONResponse({"pending": pending, "count": len(pending)})


class ReviewedSkillBody(BaseModel):
    expected_fingerprint: str = Field(..., pattern=r"^sha256:[0-9a-f]{64}$")


def _approve(loader, name: str, fingerprint: str | None) -> tuple[bool, str]:
    """One approval and, when it was refused, why: read in the thread that asked for it."""
    ok = bool(loader.approve_generated_skill(name, fingerprint))
    return ok, "" if ok else str(getattr(loader, "last_approval_refusal", "") or "")


@router.post("/api/skills/{name}/approve", dependencies=[Depends(admin_guard)])
async def approve_generated_skill(name: str, body: ReviewedSkillBody):
    """CDX-8: owner-approve a quarantined auto-generated skill — sign + activate it. Only an
    admin can promote LLM-authored code from pending to executable, and the promotion
    crosses the ``skill.generation`` action kernel gate (H330): a halt answers 403
    ``kernel_denied`` and the skill stays quarantined."""
    orch = get_orch()
    if not orch:
        return JSONResponse({"error": "not initialized"}, status_code=503)
    approved, refused = await asyncio.to_thread(_approve, orch.skills, name, body.expected_fingerprint)
    if approved:
        from agents.core import safe_mode

        if safe_mode.enabled():
            # H275: approved and signed, but safe mode loads no skill that did not ship.
            return {"approved": True, "skill": name, "loaded": False,
                    "message": "approved; it loads on the next normal boot (safe mode)"}
        return {"approved": True, "skill": name}
    if refused:
        status = (403 if refused in ("kernel_denied", "scan_dangerous") else 409 if refused == "reviewed_source_changed"
                  else 422 if refused == "review_fingerprint_required" else 503)
        return JSONResponse({"error": f"skill '{name}' was not approved", "reason": refused,
                             "skill": name}, status_code=status)
    return JSONResponse({"error": f"no pending skill '{name}'"}, status_code=404)


# ── H331: the whole content before approval, a reject, and one move for many ─────────

def _discard_archive():
    """Where a discarded quarantined skill goes: outside every skills tree, kept."""
    from agents.core.paths import data_path

    return data_path("skills", "discarded")


@router.get("/api/skills/pending/{name}", dependencies=[Depends(admin_guard)])
async def pending_skill_detail(name: str):
    """H331: a quarantined skill as the owner reviews it before approving — every file of
    its folder with its text (SKILL.md, the code, the rest), the quarantine note and the
    code-guidance findings. Bounded; a file cut short or left out says so."""
    import asyncio

    orch = get_orch()
    loader = getattr(orch, "skills", None) if orch else None
    if loader is None:
        return component_unavailable("skills are not available")
    detail = await asyncio.to_thread(loader.pending_skill_detail, name)
    if detail is None:
        return JSONResponse({"error": f"no pending skill '{name}'"}, status_code=404)
    from agents.core.skills import pending_edit

    # H417: the description and the steps, when the owner can edit them here, of the same text.
    words = await asyncio.to_thread(pending_edit.read, loader, name)
    same = words is not None and words.fingerprint == detail.get("fingerprint")
    return JSONResponse({**detail, "quarantined": True,
                         "words": {"description": words.description, "steps": words.steps} if same else None},
                        headers={"Cache-Control": "no-store"})


class PendingWordsBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    description: StrictStr
    steps: list[StrictStr] = Field(..., min_length=1, max_length=20)
    expected_fingerprint: str = Field(..., pattern=r"^sha256:[0-9a-f]{64}$")

    @field_validator("description", "steps")
    @classmethod
    def one_line(cls, value):
        return ProcedureBody.one_line(value)


@router.post("/api/skills/pending/{name}/edit", dependencies=[Depends(admin_guard)])
async def edit_pending_skill(name: str, body: PendingWordsBody):
    """H417 — the owner's own words in a skill that waits for review: its description and its
    steps are replaced and it goes on waiting, under a new ``fingerprint`` to approve
    (``skills/pending_edit.py``). 409 when it changed or was decided after it was read."""
    from agents.core.skills.authoring import advice
    from agents.core.skills.pending_edit import PendingEditRefused, change

    orch = get_orch()
    loader = getattr(orch, "skills", None) if orch else None
    if loader is None:
        return component_unavailable("skills are not available")
    try:
        saved = await asyncio.to_thread(change, loader, name, body.description, body.steps, body.expected_fingerprint)
    except PendingEditRefused as exc:
        status = {"not_editable": 404, "reviewed_source_changed": 409, "invalid": 422, "unsafe_procedure": 422,
                  "scan_unavailable": 503, "kernel_error": 503}.get(exc.reason, 403)
        return _procedure_reply({"error": str(exc), "reason": exc.reason}, status)
    except SkillLedgerError as exc:
        return _not_recorded(exc)
    except OSError:
        logger.warning("the edit of a pending skill could not be saved", exc_info=True)
        return _procedure_reply({"error": "the skill could not be saved", "reason": "write_failed"}, 503)
    return _procedure_reply({"ok": True, "skill": name, "fingerprint": saved.fingerprint,
                             "advice": advice(saved.description, saved.steps)})      # the skill does not record its kind


@router.post("/api/skills/{name}/discard", dependencies=[Depends(admin_guard)])
async def discard_generated_skill(name: str):
    """H331: reject a quarantined skill — its folder leaves the skills tree for an archive
    (never loaded again), its registry entry and any approval bound to its path go. A skill
    that awaits no review is never touched (404)."""
    import asyncio

    orch = get_orch()
    loader = getattr(orch, "skills", None) if orch else None
    if loader is None:
        return component_unavailable("skills are not available")
    try:
        dest = await asyncio.to_thread(loader.discard_generated_skill, name, _discard_archive())
    except SkillLedgerError as exc:
        return _not_recorded(exc)
    if dest is None:
        return JSONResponse({"error": f"no pending skill '{name}'"}, status_code=404)
    return {"discarded": True, "skill": name, "archived_as": dest.name}


#: Items one bulk review decides, per kind.
BULK_REVIEW_MAX = 50


class BulkReviewBody(BaseModel):
    """H331: one decision over several pending skills, skill-change proposals and skill
    batches at once."""

    model_config = {"extra": "forbid"}

    approved: bool
    skills: list[str] = Field(default_factory=list, max_length=BULK_REVIEW_MAX)
    skill_fingerprints: dict[str, str] = Field(default_factory=dict)
    proposals: list[str] = Field(default_factory=list, max_length=BULK_REVIEW_MAX)
    batches: list[str] = Field(default_factory=list, max_length=BULK_REVIEW_MAX)
    reason: str | None = Field(default=None, max_length=500)


def _decide_card(queue, rec: dict, card_tool: str, approved: bool, reason: str | None) -> str:
    """Decide a proposal's or batch's own card; '' when it now says what was asked, else why not."""
    card = str(rec.get("card") or "")
    item = queue.get(card) if card else None
    if not isinstance(item, dict) or item.get("tool") != card_tool:
        return "card_not_found"
    if item.get("status") != "pending":
        return f"not_pending:{item.get('status')}"
    try:
        with responder_scope(Responder.owner_web()):
            decided = queue.decide(card, approved, by="admin", reason=reason)
    except ValueError as exc:
        return str(exc) or "refused"
    wanted = "approved" if approved else "rejected"
    if decided is None or decided.get("status") != wanted:
        return f"not_pending:{(decided or {}).get('status')}"
    return ""


def _bulk_review(orch, body: BulkReviewBody) -> dict:
    from agents.core.skills.batch import CARD_TOOL as BATCH_CARD_TOOL

    results: list[dict] = []
    loader = getattr(orch, "skills", None)
    queue = getattr(orch, "action_approvals", None)

    for name in dict.fromkeys(body.skills):
        if loader is None:
            results.append({"kind": "skill", "id": name, "ok": False, "error": "unavailable"})
            continue
        refused = ""
        try:
            if body.approved:
                ok, refused = _approve(loader, name, body.skill_fingerprints.get(name))
                done = {"approved": True}
            else:
                dest = loader.discard_generated_skill(name, _discard_archive())
                ok = dest is not None
                done = {"discarded": True}
        except Exception:
            logger.warning("bulk review: skill %s could not be decided", name, exc_info=True)
            results.append({"kind": "skill", "id": name, "ok": False, "error": "error"})
            continue
        results.append({"kind": "skill", "id": name, "ok": ok,
                        **(done if ok else {"error": refused or "not_pending"})})

    proposals = getattr(orch, "skill_proposals", None)
    decided_proposals: list[dict] = []
    for pid in dict.fromkeys(body.proposals):
        row = {"kind": "proposal", "id": pid}
        rec = proposals.get(pid) if proposals is not None else None
        if proposals is None or queue is None:
            results.append({**row, "ok": False, "error": "unavailable"})
            continue
        if rec is None:
            results.append({**row, "ok": False, "error": "not_found"})
            continue
        if rec.get("status") != "pending":
            results.append({**row, "ok": False, "error": f"not_pending:{rec.get('status')}"})
            continue
        if not rec.get("card"):
            try:
                proposals.queue_card(pid, queue, agent=str(rec.get("origin") or "agent"),
                                     summary=f"A change to skill '{rec.get('skill')}' is proposed")
                rec = proposals.get(pid) or rec
            except Exception:
                logger.warning("bulk review: proposal %s card could not be queued", pid, exc_info=True)
        error = _decide_card(queue, rec, "skill.patch_proposal", body.approved, body.reason)
        row = {**row, "ok": not error, **({"error": error} if error else {})}
        results.append(row)
        if not error:
            decided_proposals.append(row)
    curator = getattr(orch, "curator", None)
    applied: dict = {}
    apply_error = False
    can_apply = curator is not None and hasattr(curator, "apply_decisions")
    if decided_proposals and can_apply:
        try:
            applied = {o.get("proposal_id"): o for o in (curator.apply_decisions() or {}).get("outcomes") or []
                       if isinstance(o, dict)}
        except Exception:
            logger.warning("bulk review: applying the decided proposals failed", exc_info=True)
            apply_error = True
    want = "applied" if body.approved else "rejected"
    for row in decided_proposals:
        row["status"] = (proposals.get(row["id"]) or {}).get("status")
        # A decision counts only once it is carried out: the curator's outcome says so, or,
        # with none (its sync failed, another pass took the proposal first, no curator), the
        # ledger's final status must be the decided one. Otherwise the item failed, not
        # succeeded (Codex P2 on PR #1279).
        outcome = applied.get(row["id"]) if body.approved else None
        if outcome is not None:
            if not outcome.get("ok"):
                row.update(ok=False, error=str(outcome.get("reason") or "apply_failed"))
        elif row["status"] != want:
            error = ("apply_error" if apply_error else "curator_unavailable" if not can_apply
                     else f"not_applied:{row['status']}")
            row.update(ok=False, error=error)

    batches = getattr(orch, "skill_batches", None)
    for bid in dict.fromkeys(body.batches):
        row = {"kind": "batch", "id": bid}
        rec = batches.get(bid) if batches is not None else None
        if batches is None or queue is None or loader is None:
            results.append({**row, "ok": False, "error": "unavailable"})
            continue
        if rec is None:
            results.append({**row, "ok": False, "error": "not_found"})
            continue
        if rec.get("status") != "pending":
            results.append({**row, "ok": False, "error": f"not_pending:{rec.get('status')}"})
            continue
        error = _decide_card(queue, rec, BATCH_CARD_TOOL, body.approved, body.reason)
        if error:
            results.append({**row, "ok": False, "error": error})
            continue
        # The card's own status decides (review-H665 #2), now that it is decided.
        out = batches.decide(bid, rec["card"], queue, loader, backup_dir=_batch_archive())
        ok = bool(out.get("ok"))
        # H330: what the apply itself migrated and left (a bundle saved after the review is
        # reported here, not rewritten), as the single card's decide answers it.
        results.append({**row, "ok": ok, "status": (batches.get(bid) or {}).get("status"),
                        **({"references": out["references"]} if out.get("references") else {}),
                        **({} if ok else {"error": str(out.get("reason") or "apply_failed")})})

    failed = sum(1 for r in results if not r["ok"])
    return {"ok": failed == 0, "approved": body.approved, "decided": len(results) - failed,
            "failed": failed, "results": results}


@router.post("/api/skills/review/bulk", dependencies=[Depends(admin_guard)])
async def bulk_review(body: BulkReviewBody):
    """H331: approve or reject several pending skills, skill-change proposals and skill
    batches in one move. A pending skill approved is signed and activated, rejected is
    discarded; a proposal's or batch's own approval card is decided and the change applied
    (or closed) as one decision on its card would. Each item reports its own outcome; one
    failure never undoes the others."""
    import asyncio

    if not (body.skills or body.proposals or body.batches):
        return JSONResponse({"error": "nothing to review: name skills, proposals or batches"}, status_code=400)
    orch = get_orch()
    if not orch:
        return JSONResponse({"error": "not initialized"}, status_code=503)
    if body.approved and body.skills:
        orch, loader, unavailable = require_component("skills", "skills are not available")
        if unavailable is not None:
            return unavailable
        for name in dict.fromkeys(body.skills):
            expected = body.skill_fingerprints.get(name)
            if not isinstance(expected, str) or not expected.startswith("sha256:"):
                return JSONResponse({"error": "reviewed fingerprint required for every skill",
                                     "reason": "review_fingerprint_required", "skill": name}, status_code=422)
            if loader.pending_skill_fingerprint(name) != expected:
                return JSONResponse({"error": "a skill changed since review; nothing was approved",
                                     "reason": "reviewed_source_changed", "skill": name}, status_code=409)
    out = await asyncio.to_thread(_bulk_review, orch, body)
    return JSONResponse(out, headers={"Cache-Control": "no-store"})


#: Proposals one answer carries, whole diffs included (review-H318c n-2: forty review
#: proposals of a large skill made an 8 MB answer). The rest are counted in ``more``.
PROPOSALS_SHOWN = 20


@router.get("/api/skills/proposals", dependencies=[Depends(admin_guard)])
async def skill_proposals(focus: str | None = Query(None, max_length=13)):
    """The skill changes awaiting the owner, as they review them (review-H318b M-2): each
    pending proposal with the whole diff built from the ledger against the live SKILL.md
    (never a card's own text), whether the skill drifted since, what the change does beyond
    its text (a rename, a bundled skill), and the one approval card that decides it
    (``POST /api/actions/{card}/decide``). A proposal from before cards were bound gets its
    card here."""
    orch = get_orch()
    store = getattr(orch, "skill_proposals", None) if orch else None
    if store is None:
        return component_unavailable("skill proposals are not available")
    loader = getattr(orch, "skills", None)
    queue = getattr(orch, "action_approvals", None)
    out = []
    pending = store.list("pending")
    if focus is not None:
        if re.fullmatch(r"sp-[0-9a-f]{10}", focus) is None:
            return _procedure_reply({"reason": "invalid_proposal_id"}, 422)
        selected = next((rec for rec in pending if rec.get("id") == focus), None)
        if selected is not None:
            pending = [selected, *(rec for rec in pending if rec.get("id") != focus)]
    cards = []
    for index, rec in enumerate(pending):
        if queue is not None:
            # A proposal from before cards were bound gets its card here, and so does one
            # whose card is gone from the queue (review-H318c m-6).
            try:
                store.queue_card(rec["id"], queue, agent=str(rec.get("origin") or "agent"),
                                 summary=f"A change to skill '{rec.get('skill')}' is proposed")
                rec = store.get(rec["id"]) or rec
            except Exception:
                logger.warning("skill proposal %s: its card could not be queued", rec.get("id"), exc_info=True)
        if rec.get("card"):
            cards.append(rec["card"])
        if index < PROPOSALS_SHOWN:
            out.append(await asyncio.to_thread(store.describe, rec, loader))     # H332: it scores the change
    # Every pending proposal's card is re-bound and named, the page's and the rest's: a
    # console can then hold a card it has no diff for instead of calling it inert
    # (review-H318d m-4).
    return JSONResponse({"proposals": out, "count": len(out), "more": max(0, len(pending) - len(out)),
                         "cards": cards}, headers={"Cache-Control": "no-store"})


# ── H665: several skills in one atomic batch ──────────────────────────────────────────

class SkillBatchBody(BaseModel):
    """Hermes's skill_manage ``operations`` array: ordered, across several skills."""

    model_config = {"extra": "forbid"}

    operations: list[dict] = Field(..., min_length=1, max_length=20)
    dry_run: bool = False
    #: H147 — what a dry run answered (``fingerprints``, ``bundle_pins``), sent back with the
    #: same operations: the batch applies only to the skills and bundles as they were checked.
    expect_fingerprints: dict[str, str | None] | None = Field(default=None, max_length=1000)
    expect_bundles: dict[str, str | None] | None = Field(default=None, max_length=1000)
    #: ``references_pin`` of the dry run: what it said still names each deleted skill.
    expect_references: str | None = Field(default=None, max_length=64)


def _batch_archive():
    from agents.core.paths import data_path

    return data_path("skills", "batch-archive")


@router.post("/api/skills/batch", dependencies=[Depends(admin_guard)])
async def skills_batch(body: SkillBatchBody):
    """The owner edits several skills in one call, applied atomically (H665): create,
    patch, write_file, remove_file and delete, in order, on staging copies first; the live
    folders are swapped only when every operation and every resulting SKILL.md passed, and
    any failure in the swap puts every touched skill back. With ``expect_fingerprints`` (the
    answer of a dry run) a skill that changed since refuses the whole batch (409
    ``skill_batch_drifted``), and only the bundles ``expect_bundles`` names are rewritten.
    ``expect_references`` (its ``references_pin``) refuses it as well when what still names a
    deleted skill is no longer what the dry run listed. ``dry_run`` answers the diffs
    without changing anything. A refusal is 422 with the failing operation, hints and a
    preview of the file as the batch had it.

    H332: every folder the batch would leave goes through the package check first, whole:
    ``skills[].scan`` is what it found, and a dangerous one is 422
    ``skill_batch_scan_dangerous`` with its ``scan``, in a dry run too.

    H330: a delete may share the batch with edits to other skills and name the skill that
    absorbs it (``absorbed_into``); the answer's ``references`` say what was migrated to it
    and what still names the deleted skill. Before any folder moves a delete crosses the
    ``skill.install`` kernel gate and every other write (a create, a patch, a file, a
    related_skills migration, a bundle rewrite) the ``skill.generation`` one; a DENY answers
    422 ``skill_batch_kernel_denied`` and nothing changes."""
    import asyncio

    from agents.core.skills.batch import references_pin, run_batch

    orch = get_orch()
    loader = getattr(orch, "skills", None) if orch else None
    if loader is None:
        return component_unavailable("skills are not available")
    checked = body.expect_fingerprints
    bundles = body.expect_bundles if body.expect_bundles is not None else {} if checked is not None else None
    result = await asyncio.to_thread(run_batch, body.operations, loader, backup_dir=_batch_archive(),
                                     dry_run=body.dry_run, expect=checked, allow_bundles=bundles,
                                     expect_references=body.expect_references)
    if body.dry_run and result.get("ok"):
        result["references_pin"] = references_pin(result.get("references"))
    pinned = checked is not None or body.expect_references is not None
    drifted = pinned and result.get("reason") == "skill_batch_drifted"
    return JSONResponse(result, status_code=200 if result.get("ok") else 409 if drifted else 422,
                        headers={"Cache-Control": "no-store"})


# ── H346: the skill ledger — what every change replaced, and its undo ─────────────────

_ENTRY_ID = r"^[0-9a-f]{32}$"
#: What a refused restore answers: 409 for a state that moved on, 503 for one unreadable.
_RESTORE_STATUS = {"unknown_entry": 404, "changed_since_review": 409, "already_restored": 409,
                   "name_taken": 409, "root_changed": 409, "busy": 409, "kernel_denied": 403}


class LedgerRestoreBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    #: ``current`` as the entry's detail answered it: the state the owner reviewed.
    expected_current: StrictStr = Field(..., pattern=r"^([0-9a-f]{64}|absent)$")


def _tainted_ledger_origin() -> JSONResponse | None:
    from agents.core.action_origin import current_action_origin
    from agents.core.security.taint import is_untrusted_source

    if is_untrusted_source(current_action_origin()):
        return nocache_json({"error": "untrusted_origin"}, status_code=403)
    return None


def _ledger_roots(orch) -> list:
    """The one skills folder outside the loader's roots that this hub itself installs into."""
    folder = getattr(getattr(orch, "marketplace", None), "skills_dir", None)
    return [folder] if folder else []


@router.get("/api/skills/ledger", dependencies=[Depends(admin_guard)])
async def skill_ledger(name: Annotated[str | None, Query(max_length=128)] = None,
                       limit: Annotated[int, Query(ge=1, le=200)] = 50):
    """H346: every recorded change to an installed skill, newest first: who made it, what it
    was, and whether the file is still what was written (its hash chain, and the digests in
    the audit log). ``name`` keeps one skill's."""
    from agents.core.skills import mutation_ledger

    try:
        return nocache_json(await asyncio.to_thread(mutation_ledger.ledger().history, name or None, limit=limit))
    except SkillLedgerError as exc:
        return nocache_json({"error": "the skill ledger could not be read", "reason": exc.reason}, status_code=503)


@router.get("/api/skills/ledger/{entry_id}", dependencies=[Depends(admin_guard)])
async def skill_ledger_entry(entry_id: Annotated[str, PathParam(pattern=_ENTRY_ID)]):
    """H346: one change, the files it touched, and what undoing it would do to the skill as it
    is now. ``current`` names that state; the restore must send it back."""
    from agents.core.skills import mutation_ledger

    orch = get_orch()
    try:
        detail = await asyncio.to_thread(mutation_ledger.ledger().preview, entry_id,
                                         loader=getattr(orch, "skills", None), roots=_ledger_roots(orch))
    except SkillLedgerError as exc:
        return nocache_json({"error": "the skill ledger could not be read", "reason": exc.reason}, status_code=503)
    if detail is None:
        return nocache_json({"error": "no such ledger entry", "reason": "unknown_entry"}, status_code=404)
    return nocache_json(detail)


@router.post("/api/skills/ledger/{entry_id}/restore", dependencies=[Depends(admin_guard)])
async def skill_ledger_restore(entry_id: Annotated[str, PathParam(pattern=_ENTRY_ID)], body: LedgerRestoreBody):
    """H346: put back what was there before this change, byte for byte; for a snapshot, the
    whole skills folder. It crosses the ``skill.install`` kernel gate, is recorded like any
    other change (so it can be undone the same way), and never brings an approval back: bytes
    the owner had approved come back waiting for review."""
    from agents.core.skills import mutation_ledger

    refused = _tainted_ledger_origin()
    if refused is not None:
        return refused
    orch = get_orch()
    loader = getattr(orch, "skills", None) if orch else None
    if loader is None:
        return component_unavailable("skills are not available")
    try:
        result = await asyncio.to_thread(mutation_ledger.ledger().restore, entry_id, loader=loader,
                                         expected_current=body.expected_current, roots=_ledger_roots(orch))
    except SkillLedgerError as exc:
        result = {"ok": False, "reason": exc.reason}
    if result["ok"]:
        return nocache_json(result)
    return nocache_json({"error": "the change was not undone", **result},
                        status_code=_RESTORE_STATUS.get(result["reason"], 503))


class SkillConsolidationBody(BaseModel):
    """H348: the owner asks which skills overlap and, with ``draft``, for umbrella proposals."""

    model_config = {"extra": "forbid"}

    threshold: float = Field(0.35, ge=0.1, le=1.0)
    max_groups: int = Field(3, ge=1, le=3)
    draft: StrictBool = True


@router.post("/api/skills/consolidation/analyze", dependencies=[Depends(admin_guard)])
async def skills_consolidation_analyze(body: SkillConsolidationBody):
    """H348 — find overlapping skills locally (TF-IDF similarity) and, with ``draft``, have the
    local model draft one umbrella skill per group. Each draft becomes one skill batch
    (create the umbrella, delete each member ``absorbed_into`` it) with one approval card;
    nothing changes until the owner approves that card. Only ever runs when the owner asks."""
    from agents.core.skills.consolidation import ConsolidationLedger, analyze

    orch = get_orch()
    loader = getattr(orch, "skills", None) if orch else None
    if loader is None:
        return component_unavailable("skills are not available")
    from agents.core.paths import data_path

    result = await analyze(loader, usage=getattr(orch, "skill_usage", None),
                           batches=getattr(orch, "skill_batches", None),
                           queue=getattr(orch, "action_approvals", None),
                           ledger=ConsolidationLedger(data_path("learning", "skill_consolidations.json")),
                           router=getattr(orch, "llm_router", None), threshold=body.threshold,
                           max_groups=body.max_groups, draft=body.draft)
    return JSONResponse(result, headers={"Cache-Control": "no-store"})


_CONSOLIDATION_ID = r"^sb-[0-9a-f]{10}$"
#: What a refused undo or retirement answers; anything else is a failure the owner can retry.
_CONSOLIDATION_STATUS = {"unknown_consolidation": 404, "kernel_denied": 403, "undo_failed": 503,
                         "ledger_unavailable": 503,
                         "kernel_error": 503}


class ConsolidationUndoBody(BaseModel):
    model_config = {"extra": "forbid"}

    dry_run: StrictBool = False


def _consolidation_hub():
    orch = get_orch()
    return getattr(orch, "skills", None), getattr(orch, "skill_batches", None), getattr(orch, "action_approvals", None)


def _consolidation_reply(result: dict) -> JSONResponse:
    status = 200 if result.get("ok") else _CONSOLIDATION_STATUS.get(str(result.get("reason")), 409)
    return JSONResponse(result, status_code=status, headers={"Cache-Control": "no-store"})


@router.get("/api/skills/consolidation", dependencies=[Depends(admin_guard)])
async def skills_consolidations():
    """H348 — the consolidations that were applied: each umbrella, the skills it retired, and each
    one that stayed active with what still names it, read now."""
    import asyncio

    from agents.core.skills import umbrella

    loader, batches, _queue = _consolidation_hub()
    if loader is None or batches is None:
        return component_unavailable("skill consolidations are not available")
    rows = await asyncio.to_thread(umbrella.overview, batches, loader)
    return JSONResponse({"consolidations": rows}, headers={"Cache-Control": "no-store"})


@router.post("/api/skills/consolidation/{batch_id}/retire", dependencies=[Depends(admin_guard)])
async def skills_consolidation_retire(batch_id: Annotated[str, PathParam(pattern=_CONSOLIDATION_ID)]):
    """H348 — propose retiring the skills a consolidation left active, those nothing it cannot
    move names any more. They retire when the owner approves the card this queues."""
    import asyncio

    from agents.core.skills import umbrella

    loader, batches, queue = _consolidation_hub()
    if loader is None or batches is None:
        return component_unavailable("skill consolidations are not available")
    return _consolidation_reply(await asyncio.to_thread(umbrella.propose_retire, batch_id, batches, loader, queue=queue))


@router.post("/api/skills/consolidation/{batch_id}/undo", dependencies=[Depends(admin_guard)])
async def skills_consolidation_undo(batch_id: Annotated[str, PathParam(pattern=_CONSOLIDATION_ID)],
                                    body: ConsolidationUndoBody):
    """H348 — undo an applied consolidation, all of it or nothing: the retired skills come back
    from the archive byte for byte, with their usage and the references moved off them, and the
    umbrella goes to the archive unless something still names it. ``dry_run`` says what it would
    do. It crosses the same kernel gates as the consolidation."""
    import asyncio

    from agents.core.skills import umbrella

    loader, batches, _queue = _consolidation_hub()
    if loader is None or batches is None:
        return component_unavailable("skill consolidations are not available")
    return _consolidation_reply(await asyncio.to_thread(umbrella.undo, batch_id, batches, loader, dry_run=body.dry_run))


@router.get("/api/skills/batches", dependencies=[Depends(admin_guard)])
async def skill_batches():
    """The skill batches the model proposed and the owner has not decided (H665): each
    with its operations, the diffs its dry run produced, and the one approval card that
    applies it whole (``POST /api/actions/{card}/decide``)."""
    orch = get_orch()
    store = getattr(orch, "skill_batches", None) if orch else None
    if store is None:
        return component_unavailable("skill batches are not available")
    queue = getattr(orch, "action_approvals", None)
    if queue is not None:
        store.sync_rejections(queue)
    out = []
    for rec in store.list("pending")[:PROPOSALS_SHOWN]:
        if queue is not None and not rec.get("card"):
            try:
                store.queue_card(rec["id"], queue, agent=str(rec.get("origin") or "agent"),
                                 summary=f"A batch of skill changes is proposed: {', '.join(rec.get('skills', []))}")
                rec = store.get(rec["id"]) or rec
            except Exception:
                logger.warning("skill batch %s: its card could not be queued", rec.get("id"), exc_info=True)
        # H330: what the batch's deletes migrate and leave, reviewed with the diffs.
        out.append({k: rec.get(k) for k in ("id", "origin", "status", "ts", "card", "skills", "operations",
                                            "preview", "references")})
        if rec.get("held"):              # H348: the skills a consolidation leaves active, and what names each
            out[-1]["held"] = rec["held"]
    return JSONResponse({"batches": out, "count": len(out)}, headers={"Cache-Control": "no-store"})
