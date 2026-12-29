"""The HUD's Channels panel: view and edit each messaging channel's settings (G21 · H151/H160).

Owner/admin only (``admin_guard``) on every route, reads included; writes also need this
origin (``integrations_setup.same_origin_write``). Validation errors are answered without
the request (``_QuietRoute``), so a malformed body can never echo a token. The rules live
in ``agents/core/channel_config.py``:

* ``GET    /api/admin/channels/config`` — every channel: whether it is running, each field's
  state (a plain value, or for a secret only ``set`` and where it was set), and whether a
  change waits for a restart.
* ``PUT    /api/admin/channels/{channel_id}/config`` — plain settings (``{"values": {NAME:
  value | null}}``) into the settings database (``channels.config``).
* ``PUT    /api/admin/channels/{channel_id}/secret`` — one secret (``{"name", "value"}``)
  into the encrypted integration-key store; the answer never carries it.
* ``DELETE /api/admin/channels/{channel_id}/secret/{name}`` — remove a stored secret.
* ``POST   /api/admin/channels/{channel_id}/test`` — ask the platform who the bot is (H017),
  with the values in effect, or with a token and a proxy that are only being tried: neither is
  stored. The answer names the bot, the way the connection went (H101: ``proxy``,
  ``environment`` or ``direct``), or the kind of failure; never the token or the proxy.
* ``POST   /api/admin/channels/{channel_id}/activate`` — run the same test with what is stored,
  then start the channel, or reopen it, without restarting the hub (H017). A test that fails
  changes nothing: a channel that runs keeps running. The browser and voice channels need no
  test: they are started, and voice is opened again with its settings (H118). It is also the
  "on" of the channel's switch.
* ``POST   /api/admin/channels/{channel_id}/deactivate`` — the "off" (H151): stop the channel now
  and leave it out of every later start, until it is activated again. Its settings stay stored.
* ``POST   /api/admin/channels/{channel_id}/trial`` — the delivery check (H018, H070): send a few
  labelled messages and two files to the owner through the running bot, and answer what Telegram
  confirmed (``channels/live_trial.py``). ``steps`` names other parts of it (H083, H092): formatting and
  a button, the command menu, a cut line, a pause, and a topic of the group ``topic_chat``; ``voice`` is a
  voice note there and back (H071).
  409 when it cannot start, with the reason.
* ``GET    /api/admin/channels/rules`` and ``PUT`` of the same path (``{"place", "rule"}``, a rule
  of null removes it) — who is answered on a channel, in one chat or in one topic, and at what
  hours (H111, ``channels/inbound_policy.py``). The GET says what holds in each place and where
  each value comes from, and what the rules left unanswered since the hub started: counts, no text.

* ``GET    /api/admin/channels/profiles`` and ``PUT`` of the same path (``{"place", "fields"}``) — the
  personality, the skills and the verbosity of a channel, a chat or a topic (H114,
  ``channels/profile.py``). The GET says what is in force in each place, where each value comes from
  and why a skill is not read; ``?also=telegram:42`` adds one more chat. The PUT stores the fields it
  names in ``llm.channel_overrides`` and leaves the rest of that entry alone; null takes one away.

``.env`` wins (409 ``env_managed``); an administrator's pin or managed mode refuses (409
``managed``, audited); a name on the shared denylist for persistent environment writes
refuses (H499, 409 ``env_write_refused`` naming the variable, audited); an unknown channel or
name is 404.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from typing import Any, Literal

from fastapi import APIRouter, Depends, Path, Query, Request
from pydantic import BaseModel, ConfigDict, Field, SecretStr, StrictStr

from agents.core import channel_config as cc
from agents.core.app_state import get_orch
from agents.core.channels.group_policy import GroupPolicy
from agents.core.code_env import EnvWriteRefused
from agents.core.integration_keys import InvalidKey
from agents.core.managed_scope import ManagedRefused
from agents.core.routers._deps import admin_guard
from agents.core.routers.integrations_setup import _QuietRoute, same_origin_write
from agents.core.web_helpers import nocache_json

logger = logging.getLogger("jarvis.routers.channel_config")

router = APIRouter(route_class=_QuietRoute, tags=["channels"])

WRITE_GUARDS = [Depends(admin_guard), Depends(same_origin_write)]
CHANNEL_PATTERN = r"^[a-z][a-z0-9-]{0,31}$"
NAME_PATTERN = r"^[A-Z][A-Z0-9_]{0,63}$"


class PlainBody(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    values: dict[StrictStr, StrictStr | int | bool | None] = Field(min_length=1, max_length=16)


class SecretBody(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    name: StrictStr = Field(min_length=1, max_length=64, pattern=NAME_PATTERN)
    value: SecretStr = Field(min_length=1, max_length=4096)


class TestBody(BaseModel):
    __test__ = False
    model_config = ConfigDict(extra="forbid", strict=True)
    token: SecretStr | None = Field(default=None, min_length=1, max_length=4096)
    #: Absent: what is set now. Empty: no proxy.
    proxy: SecretStr | None = Field(default=None, max_length=1024)


def _running() -> set[str]:
    orch = get_orch()
    channels = getattr(orch, "channels", None) if orch is not None else None
    try:
        return set(channels or {})
    except TypeError:
        return set()


async def _audit(preview: str, action: str) -> None:
    orch = get_orch()
    audit = getattr(orch, "audit", None) if orch is not None else None
    if audit is None:
        return
    from agents.core.security.types import SecurityEvent, SecurityEventType

    try:
        await asyncio.to_thread(audit.log, SecurityEvent(
            event_type=SecurityEventType.SETTINGS_CHANGE, timestamp=time.time(),
            content_preview=preview[:500], action_taken=action))
    except Exception:  # noqa: BLE001 — the write happened; a lost audit row is logged
        logger.warning("a channel settings audit row could not be written (%s)", action)


def _not_found() -> Any:
    return nocache_json({"error": "unknown_channel_setting"}, status_code=404)


def _env_owned(name: str) -> Any:
    from agents.core.integration_keys import externally_bound

    if externally_bound(name):
        return nocache_json({"error": "external_source", "name": name,
                             "detail": f"{name} comes from an external secret source; change it there, or "
                                       "take it off the source with nerva secrets"}, status_code=409)
    return nocache_json({"error": "env_managed", "name": name,
                         "detail": f"{name} is set in .env (or the hub's environment); change it there"},
                        status_code=409)


async def _managed(exc: ManagedRefused, channel_id: str) -> Any:
    await _audit(f"channels: {channel_id} write refused: {exc.names} {exc}", "settings_managed_refused")
    return nocache_json(exc.payload(), status_code=409)


async def _denied(exc: EnvWriteRefused, channel_id: str) -> Any:
    """H499 — a name on the shared denylist for persistent environment writes: 409 naming
    the variable (never the value), audited."""
    await _audit(f"channels: {channel_id} write refused: {exc}", "settings_env_write_refused")
    return nocache_json(exc.payload(), status_code=409)


def _health(channel_id: str) -> dict | None:
    """How the channel's connection is, as ``GET /status`` says it; None when it is not wired."""
    read = getattr(_adapter(channel_id), "health_snapshot", None)
    if not callable(read):
        return None
    found = read()
    return {key: found.get(key) for key in ("state", "error", "fatal", "failures", "retry_in_s")}


def _adapter(channel_id: str) -> Any:
    orch = get_orch()
    return (getattr(orch, "channels", None) or {}).get(channel_id) if orch is not None else None


def _listing() -> dict:
    body = cc.listing(_running())
    for row in body["channels"]:
        row["health"] = _health(row["id"])
        name = getattr(_adapter(row["id"]), "bot_username", None)
        row["bot"] = name if isinstance(name, str) else None
    return body


def _row(channel_id: str) -> dict | None:
    return next((c for c in _listing()["channels"] if c["id"] == channel_id), None)


@router.get("/api/admin/channels/config", dependencies=[Depends(admin_guard)])
async def channels_config():
    """Every channel's settings; a secret only as set / where."""
    return nocache_json(await asyncio.to_thread(_listing))


@router.put("/api/admin/channels/{channel_id}/config", dependencies=WRITE_GUARDS)
async def channel_config_put(body: PlainBody, channel_id: str = Path(..., pattern=CHANNEL_PATTERN)):
    try:
        result = await asyncio.to_thread(cc.set_plain, channel_id, dict(body.values))
    except KeyError:
        return _not_found()
    except EnvWriteRefused as exc:
        return await _denied(exc, channel_id)
    except cc.InvalidValue as exc:
        return nocache_json({"error": "invalid_value", "field": str(exc)}, status_code=422)
    except cc.EnvOwned as exc:
        return _env_owned(str(exc))
    except cc.FrontDoorRefused as exc:
        return nocache_json({"error": "front_door", "detail": str(exc)}, status_code=409)
    except ManagedRefused as exc:
        return await _managed(exc, channel_id)
    if callable(reload := getattr(get_orch(), "load_runtime_settings", None)):
        reload()                                    # a row of the settings database is read from there
    await _audit(f"channels: {channel_id} settings set: {result['written']}", "channel_config_set")
    return nocache_json({"ok": True, **result, "channel": _row(channel_id)})


@router.put("/api/admin/channels/{channel_id}/secret", dependencies=WRITE_GUARDS)
async def channel_secret_put(body: SecretBody, channel_id: str = Path(..., pattern=CHANNEL_PATTERN)):
    try:
        state = await asyncio.to_thread(cc.set_secret, channel_id, body.name, body.value.get_secret_value())
    except KeyError:
        return _not_found()
    except EnvWriteRefused as exc:
        return await _denied(exc, channel_id)
    except ValueError as exc:
        why = {"detail": str(exc)} if isinstance(exc, InvalidKey) else {}     # holds no part of the value
        return nocache_json({"error": "invalid_value", "field": body.name, **why}, status_code=422)
    except cc.EnvOwned as exc:
        return _env_owned(str(exc))
    except cc.FrontDoorRefused as exc:
        return nocache_json({"error": "front_door", "detail": str(exc)}, status_code=409)
    except ManagedRefused as exc:
        return await _managed(exc, channel_id)
    await _audit(f"channels: {channel_id} secret {body.name} set", "channel_secret_set")
    return nocache_json({"ok": True, "secret": state, "channel": _row(channel_id)})


@router.delete("/api/admin/channels/{channel_id}/secret/{name}", dependencies=WRITE_GUARDS)
async def channel_secret_delete(channel_id: str = Path(..., pattern=CHANNEL_PATTERN),
                                name: str = Path(..., pattern=NAME_PATTERN)):
    try:
        state = await asyncio.to_thread(cc.clear_secret, channel_id, name)
    except KeyError:
        return _not_found()
    except cc.EnvOwned as exc:
        return _env_owned(str(exc))
    except cc.FrontDoorRefused as exc:
        return nocache_json({"error": "front_door", "detail": str(exc)}, status_code=409)
    except ManagedRefused as exc:
        return await _managed(exc, channel_id)
    await _audit(f"channels: {channel_id} secret {name} removed", "channel_secret_cleared")
    return nocache_json({"ok": True, "secret": state, "channel": _row(channel_id)})


# ── who is answered, where and when (H111) ───────────────────────────────────

class RuleBody(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    place: StrictStr = Field(min_length=1, max_length=80)
    rule: dict[StrictStr, Any] | None = Field(max_length=8)


def _rules(request: Request) -> dict:
    """What the running gateway goes by; what is stored, while there is none."""
    from agents.core.channels.inbound_policy import InboundPolicy

    policy = getattr(request.app.state, "inbound_policy", None) or InboundPolicy()
    return policy.view(getattr(_adapter("telegram"), "group_policy", None) or GroupPolicy.from_env())


@router.get("/api/admin/channels/rules", dependencies=[Depends(admin_guard)])
async def channel_rules(request: Request):
    """Every place with a rule of its own, and what holds there."""
    return nocache_json(await asyncio.to_thread(_rules, request))


@router.put("/api/admin/channels/rules", dependencies=WRITE_GUARDS)
async def channel_rules_put(body: RuleBody, request: Request):
    from agents.core.autonomy.mode import locked_settings_write
    from agents.core.channels import inbound_policy

    place = "".join(ch for ch in body.place if ch.isprintable())
    try:
        inbound_policy.split_place(body.place)
        if body.rule is not None:
            inbound_policy.parse_rule(body.place, body.rule)
    except inbound_policy.InboundRuleError as exc:
        return nocache_json({"error": "invalid_rule", "detail": str(exc)}, status_code=422)
    try:
        await asyncio.to_thread(locked_settings_write, get_orch(), inbound_policy.save, body.place, body.rule)
    except inbound_policy.StoredRulesDamaged as exc:
        return nocache_json({"error": "settings_damaged", "detail": f"the stored rules are not valid ({exc}). Remove "
                             f"them with: nerva config unset {inbound_policy.SETTING}"}, status_code=409)
    except inbound_policy.InboundRuleError as exc:
        return nocache_json({"error": "invalid_rule", "detail": str(exc)}, status_code=422)
    except ManagedRefused as exc:
        return await _managed(exc, "rules")
    await _audit(f"channels: the rule for {place} was {'removed' if body.rule is None else 'set'}", "channel_rule_set")
    return nocache_json({"ok": True, **await asyncio.to_thread(_rules, request)})


# ── in whose voice, with which skills, how talkatively (H114) ────────────────

class ProfileFields(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    personality: StrictStr | None = Field(default=None, max_length=64)
    skills: list[StrictStr] | None = Field(default=None, max_length=8)
    verbosity: StrictStr | None = Field(default=None, max_length=16)


class ProfileBody(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    place: StrictStr = Field(min_length=1, max_length=80)
    fields: ProfileFields


@router.get("/api/admin/channels/profiles", dependencies=[Depends(admin_guard)])
async def channel_profiles(also: str | None = Query(default=None, max_length=80)):
    """What is in force on every channel, and in each chat and topic with a value of its own."""
    from agents.core.channels import profile

    try:
        return nocache_json(await asyncio.to_thread(profile.view, get_orch(), also=also))
    except profile.ProfileError as exc:
        return nocache_json({"error": "invalid_place", "detail": str(exc)}, status_code=422)


@router.put("/api/admin/channels/profiles", dependencies=WRITE_GUARDS)
async def channel_profiles_put(body: ProfileBody):
    from agents.core.autonomy.mode import locked_settings_write
    from agents.core.channels import profile
    from agents.core.session_runtime import CHANNEL_SETTING

    orch, fields = get_orch(), body.fields.model_dump(exclude_unset=True)
    try:
        profile.split_place(body.place)
        fields = await asyncio.to_thread(profile.known_names, orch, fields)
        await asyncio.to_thread(locked_settings_write, orch, profile.save, body.place, fields)
    except profile.StoredDamaged as exc:
        return nocache_json({"error": "settings_damaged", "detail": f"what is stored is not valid ({exc}). Correct "
                             f"{CHANNEL_SETTING} in Settings, or clear it with: nerva config unset {CHANNEL_SETTING}"},
                            status_code=409)
    except profile.ProfileError as exc:
        return nocache_json({"error": "invalid_profile", "detail": str(exc)}, status_code=422)
    except ManagedRefused as exc:
        return await _managed(exc, "profiles")
    await _audit(f"channels: {', '.join(sorted(fields)) or 'nothing'} set for {body.place}", "channel_profile_set")
    return nocache_json({"ok": True, **await asyncio.to_thread(profile.view, orch, also=body.place)})


# ── try it, and start it without a restart (H017, H101) ───────────────────────────

async def _read_again(channel_id: str) -> None:
    """What the terminal stored or the owner wrote in ``.env`` since the hub read them last.
    What cannot be read now stays as the hub has it."""
    from agents.core import owner_config

    try:
        await asyncio.to_thread(owner_config.reread, [field.name for field in cc.channel(channel_id).fields])
    except Exception as exc:  # noqa: BLE001 — a busy or unreadable store; its text can name a value
        logger.warning("the settings of a channel were not read again (type=%s)", type(exc).__name__)


async def _checked_here(channel_id: str) -> dict:
    """The test of a channel that has no token (H118)."""
    from agents.core.channels import local_check

    adapter = _adapter(channel_id)
    if channel_id == "web":
        return await local_check.check_web(adapter)
    from agents.core.routers.voice import voice_capabilities

    engines = json.loads((await voice_capabilities()).body)
    return await asyncio.to_thread(local_check.check_voice, adapter, engines)


async def _tested(channel_id: str, token: str | None = None, proxy: str | None = None) -> dict:
    from agents.core.channels import setup_check

    if channel_id in setup_check.TOKEN_NAMES:
        found = await setup_check.check(channel_id, token=token, proxy=proxy)
    else:
        found = await _checked_here(channel_id)
    await _audit(f"channels: {channel_id} access test: {found['kind']}, via {found['via']}", "channel_tested")
    return found


@router.post("/api/admin/channels/{channel_id}/test", dependencies=WRITE_GUARDS)
async def channel_test(body: TestBody | None = None, channel_id: str = Path(..., pattern=CHANNEL_PATTERN)):
    if cc.channel(channel_id) is None:
        return _not_found()
    token = body.token.get_secret_value() if body is not None and body.token is not None else None
    proxy = body.proxy.get_secret_value() if body is not None and body.proxy is not None else None
    await _read_again(channel_id)
    return nocache_json({"test": await _tested(channel_id, token, proxy)})


class TrialBody(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    #: Which steps to run; absent, the two that send messages and files.
    steps: list[Literal["addressed-send", "media", "rich", "menu", "reconnect", "pause", "topics",
                        "voice"]] | None = Field(default=None, min_length=1, max_length=8)
    #: For ``topics``: the number of a group with topics, and of one of its topics (1 is General).
    topic_chat: int | None = Field(default=None, ge=-(2 ** 53), lt=0)
    topic_id: int | None = Field(default=None, ge=2, lt=2 ** 31)


@router.post("/api/admin/channels/{channel_id}/trial", dependencies=WRITE_GUARDS)
async def channel_trial(body: TrialBody | None = None, channel_id: str = Path(..., pattern=CHANNEL_PATTERN)):
    from agents.core.channels import live_trial

    if channel_id not in live_trial.CHANNELS:
        return _not_found()
    orch = get_orch()
    if orch is None:
        return nocache_json({"error": "not_ready", "detail": "the hub is starting or stopping"}, status_code=503)
    body = body or TrialBody()
    steps = tuple(body.steps) if body.steps else live_trial.DEFAULT_STEPS
    try:
        report = await live_trial.run(orch, channel_id, steps, topic_chat=body.topic_chat, topic_id=body.topic_id)
    except live_trial.Refused as exc:
        return nocache_json({"error": exc.code, "detail": str(exc)}, status_code=409)
    await _audit(f"channels: {channel_id} delivery check, {report['mode']}: "
                 + ", ".join(f"{step['step']} {step['status']}" for step in report["steps"]), "channel_trial")
    return nocache_json(report)


@router.post("/api/admin/channels/{channel_id}/activate", dependencies=WRITE_GUARDS)
async def channel_activate(request: Request, channel_id: str = Path(..., pattern=CHANNEL_PATTERN)):
    return await _switch(request, channel_id, on=True)


@router.post("/api/admin/channels/{channel_id}/deactivate", dependencies=WRITE_GUARDS)
async def channel_deactivate(request: Request, channel_id: str = Path(..., pattern=CHANNEL_PATTERN)):
    return await _switch(request, channel_id, on=False)


async def _switch(request: Request, channel_id: str, *, on: bool) -> Any:
    if cc.channel(channel_id) is None:
        return _not_found()
    orch = get_orch()
    wiring = (getattr(request.app.state, "channel_wiring", None) or {}).get(channel_id)
    manager = getattr(orch, "channel_manager", None)
    if wiring is None or manager is None:
        return nocache_json({"error": "not_ready", "detail": "the hub is starting or stopping; try again when it "
                                                             "is ready"}, status_code=503)
    build, refresh, one_at_a_time = wiring
    try:
        async with one_at_a_time:           # each caller is told how its own start went
            if not on:
                answer = await _deactivate(orch, manager, channel_id)
            elif refresh is None:
                answer = await _open(manager, channel_id, build)
            else:
                answer = await _activate(orch, manager, channel_id, build, refresh)
    except ManagedRefused as exc:
        return await _managed(exc, channel_id)
    return nocache_json(answer)


async def _said(channel_id: str, status: str) -> dict:
    from agents.core.channels import local_check

    ok, detail = local_check.verdict(channel_id, status, _health(channel_id))
    return {"ok": ok, "status": status, "detail": detail, "test": None,
            "channel": await asyncio.to_thread(_row, channel_id)}


async def _deactivate(orch: Any, manager: Any, channel_id: str) -> dict:
    """H151 — the choice is stored first: a hub that stops in between starts without the channel."""
    from agents.core.channels import setup_check

    await asyncio.to_thread(cc.set_switch, channel_id, False)
    setup_check.silence_plugin(orch, channel_id)
    status = (await manager.deactivate(channel_id))["status"]
    if status == "stopped":
        setup_check.after_stop(orch, channel_id)
    await _audit(f"channels: {channel_id} turned off: {status}", "channel_deactivated")
    return await _said(channel_id, status)


async def _open(manager: Any, channel_id: str, build: Any) -> dict:
    """H118 — turn on a channel that has no token, with the settings in effect. An open browser
    window is not disconnected for it; the voice channel is opened again."""
    from agents.core import safe_mode

    if safe_mode.enabled():
        return await _said(channel_id, "safe_mode")
    started_with = await asyncio.to_thread(cc.in_effect, channel_id)
    await asyncio.to_thread(cc.set_switch, channel_id, True)
    status = (await manager.open(channel_id, build=build, anew=channel_id == "voice"))["status"]
    if status == "resumed":
        await asyncio.to_thread(cc.mark_applied, channel_id, started_with)
    await _audit(f"channels: {channel_id} activated: {status}", "channel_activated")
    return await _said(channel_id, status)


async def _activate(orch: Any, manager: Any, channel_id: str, build: Any, refresh: Any) -> dict:
    from agents.core.channels import setup_check
    from agents.core.env_config import env_str

    await _read_again(channel_id)
    started_with = await asyncio.to_thread(cc.in_effect, channel_id)
    token = env_str(setup_check.TOKEN_NAMES[channel_id]).strip()
    tested = None
    if token or manager.get(channel_id) is None:       # with no token, a channel that exists is closed
        tested = await _tested(channel_id, token or None)
        if not tested["ok"]:
            return {"ok": False, "status": "test_failed", "detail": tested["detail"], "test": tested,
                    "channel": await asyncio.to_thread(_row, channel_id)}
    from agents.core import safe_mode

    if not safe_mode.enabled():         # refused there: the switch stays as it is too
        await asyncio.to_thread(cc.set_switch, channel_id, True)
    outcome = await manager.activate(channel_id, token, build=build, refresh=refresh)
    status = outcome["status"]
    if status in ("resumed", "no_credential"):
        await asyncio.to_thread(cc.mark_applied, channel_id, started_with)
    if manager.get(channel_id) is not None and status not in ("safe_mode", "shutdown"):
        await setup_check.after_start(orch, channel_id, token)
    if status == "resumed":
        await setup_check.settled(manager.get(channel_id))
    health = _health(channel_id)
    ok, detail = setup_check.verdict(status, health)
    await _audit(f"channels: {channel_id} activated: {status}, {(health or {}).get('state')}", "channel_activated")
    return {"ok": ok, "status": status, "detail": detail, "test": tested,
            "channel": await asyncio.to_thread(_row, channel_id)}
