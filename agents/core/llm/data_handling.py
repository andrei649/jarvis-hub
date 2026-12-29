"""H513: data policy at routed dispatch, with configuration-bound owner consent.

Selection metadata is pure; ``authorize`` is the actual-use boundary. Independent
direct backend clients are outside this boundary. Routed tool runtime rounds recheck
through its optional pre-request hook. Consent does not suppress a warning.
"""
from __future__ import annotations

import hashlib
import hmac
import inspect
import json
import logging
import re
import time
import weakref
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass

from agents.core import settings_db

from .provider_routing import ProviderRoutingInvalid
from .providers import DATA_POLICIES, get_profile, list_profiles

logger = logging.getLogger("jarvis.llm.data_handling")
SETTING = ("security", "data_training_ack")
ROLE_SETTING = ("security", "data_training_role_ack")
JUDGE_TARGET = "role:approval_judge"
MEDIA_TARGET = "role:telegram_media_reader"
VIDEO_TARGET = "role:video_analysis"
VIDEO_FALLBACK_TARGETS = tuple(f"role:video_fallback_{slot}" for slot in range(1, 5))
ROLE_TARGETS = {
    JUDGE_TARGET: "Approval judge",
    MEDIA_TARGET: "Telegram image descriptions",
    VIDEO_TARGET: "Video analysis",
    **{target: f"Video fallback {slot}" for slot, target in enumerate(VIDEO_FALLBACK_TARGETS, 1)},
}
COVERAGE = (
    "routed agent dispatch, synthesis, tool-loop requests, Gemini cache writes, "
    "session titles, recall query rewriting, background/on-demand review, context compression, SOUL description drafts, "
    "acquisition drafting/generation, the approval judge, "
    "interactive composer vision, strict-local describe/screen-reflex, unattended Telegram image descriptions, approved video analysis, and local-only embeddings; "
    "unscoped multimodal library clients excluded"
)
_HEX = re.compile(r"[0-9a-f]{64}\Z")


@dataclass
class _RequestGuard:
    check: object
    request_check: object = None
    active: bool = True
    error: Exception | None = None
    auxiliary_task: str | None = None


_physical_guard: ContextVar[_RequestGuard | None] = ContextVar("h513_physical_request_guard", default=None)


def physical_request_guard_active() -> bool:
    return _physical_guard.get() is not None


def current_auxiliary_task() -> str | None:
    state = _physical_guard.get()
    return state.auxiliary_task if state is not None and state.active else None


@contextmanager
def physical_request_scope(check, *, request_check=None, auxiliary_task=None):
    """Bind a routed call's guard, never mutate the shared backend/client.

    Child tasks inherit the same lifetime; retries after scope close cannot send.
    Re-raise a remembered denial even when an adapter returns a degraded reply.
    Optional request_check validates the final Request too, including DELETE; old
    scopes retain their cleanup exemption when no request validator is installed.
    """
    if check is None and request_check is None:
        yield
        return
    state = _RequestGuard(check, request_check, auxiliary_task=auxiliary_task)
    token = _physical_guard.set(state)
    try:
        yield
    finally:
        state.active = False
        _physical_guard.reset(token)
        if state.error is not None:
            raise state.error


@contextmanager
def auxiliary_request_scope(router, backend, model, *, role, request_check=None):
    """Guard a selected auxiliary generation as internal, including physical retries.

    Capture the actual adapter/model, but resolve configuration and consent again
    at every request. An inherited interactive principal cannot authorize this
    unattended work; no optional router hook is needed by the base LLMRouter.
    """
    from agents.core.action_origin import DEFAULT_ACTION_ORIGIN
    from agents.core.commands import Principal
    from agents.core.security.credential_scope import hub_work

    principal = Principal(channel="internal", admin=False)

    def check():
        return authorize(router, backend, model, route=role,
                         principal=principal, origin=DEFAULT_ACTION_ORIGIN)

    from .request_context import without_primary_ollama

    # H496: the hub's own work is not paid with the key of the guest whose turn it runs in.
    with hub_work():
        check()
        with without_primary_ollama(), physical_request_scope(
                check, request_check=request_check, auxiliary_task=role):
            yield


async def check_physical_request(request):
    from agents.core.chat_cloud_history import check_physical_destination
    check_physical_destination(request)
    state = _physical_guard.get()
    if state is None or (request.method == "DELETE" and state.request_check is None):
        return
    if state.error is not None:
        raise state.error
    try:
        if not state.active:
            raise DataHandlingRefused("routed request scope is closed")
        if state.check is not None:
            checked = state.check()
            if inspect.isawaitable(checked):
                await checked
        if state.request_check is not None:
            checked = state.request_check(request)
            if inspect.isawaitable(checked):
                await checked
        if not state.active:
            raise DataHandlingRefused("routed request scope is closed")
    except Exception as exc:
        state.error = exc
        raise


def remember_refusal(exc: Exception) -> None:
    """A refusal after the policy check: the scope raises it again if the adapter hid it."""
    state = _physical_guard.get()
    if state is not None and state.active and state.error is None:
        state.error = exc


def check_physical_request_sync(request):
    """Synchronous counterpart for owned embedding clients; never run an event loop."""
    from agents.core.chat_cloud_history import check_physical_destination
    check_physical_destination(request)
    state = _physical_guard.get()
    if state is None or (request.method == "DELETE" and state.request_check is None):
        return
    if state.error is not None:
        raise state.error
    try:
        if not state.active:
            raise DataHandlingRefused("routed request scope is closed")
        for callback, args in ((state.check, ()), (state.request_check, (request,))):
            if callback is None:
                continue
            result = callback(*args)
            if inspect.isawaitable(result):
                if inspect.iscoroutine(result):
                    result.close()
                raise DataHandlingRefused("asynchronous policy check cannot authorize a synchronous request")
        if not state.active:
            raise DataHandlingRefused("routed request scope is closed")
    except Exception as exc:
        state.error = exc
        raise


class DataHandlingRefused(RuntimeError):
    """An unattended route has no current durable consent."""

    def reply(self):
        return f"[data handling error: {self}]"


class DailyLimitRefused(DataHandlingRefused):
    """H370: the request does not fit in what is left of the daily cloud limit; it was not sent."""

    PREFIX = "⚠️ The cloud model was not asked. "

    def reply(self):
        return f"{self.PREFIX}{self}"


class ChildBudgetRefused(DataHandlingRefused):
    """H608: the request does not fit in the cost limit of the sub-agent that asked; it was not sent."""


class TurnCostRefused(DailyLimitRefused):
    """H286: the request does not fit in what this one answer may spend; it was not sent."""


class CommitteeBudgetRefused(DataHandlingRefused):
    """H419: the request of one committee member does not fit in the preset's budget; it was not sent."""


class PortalRefused(DataHandlingRefused):
    """H385: the owner's Nous Portal account may not be used (now, or any more); nothing was sent."""

    PREFIX = "⚠️ Nothing was sent to Nous Portal: "

    def __init__(self, why):
        super().__init__(f"{self.PREFIX}{str(why).rstrip('.')}.")

    def reply(self):
        return str(self)


class StaleAcknowledgment(ValueError):
    """The configuration shown to the owner no longer matches."""


class ConsentUnavailable(RuntimeError):
    """Required consent audit or persistence failed."""


def _scope_key() -> bytes:
    # Domain-separated HMAC with the protected, persistent local secret-store key.
    # Public scopes cannot be used to check guesses of an API credential offline.
    from agents.core.secrets import SecretStore
    return hmac.digest(SecretStore()._key_b64, b"nerva:H513:scope:v1", "sha256")


def _unwrap(backend):
    for _ in range(8):
        child = getattr(backend, "_backend", None)
        if child is None or child is backend:
            break
        backend = child
    return backend


def _provider(router, backend):
    backend = _unwrap(backend)
    profile = getattr(backend, "profile", None)
    if profile is not None:
        return backend, profile
    known = (("_gemini_backend", "gemini"), ("_claude_backend", "anthropic"),
             ("_ollama_backend", "ollama"), ("_task_lm_studio", "lm-studio"), ("_backend", getattr(router, "_backend_name", "")))
    for attr, provider in known:
        if backend is getattr(router, attr, None) and provider:
            try:
                return backend, get_profile(provider)
            except KeyError:
                break
    replaced = getattr(router, "_replaced_local", None)
    if isinstance(replaced, weakref.WeakKeyDictionary) and backend in replaced:
        return backend, get_profile(replaced[backend])
    raise ValueError("routed backend provider is unknown")


def note_replaced(router, backend):
    """A local adapter that *router* takes out of use keeps its provider: a reply that began on it
    asks it again after a tool. A cloud adapter's is forgotten, and its next request refused."""
    try:
        backend, profile = _provider(router, backend)
        if profile.id in ("lm-studio", "ollama"):
            router.__dict__.setdefault("_replaced_local", weakref.WeakKeyDictionary())[backend] = profile.id
    except (TypeError, ValueError):
        pass                                # nothing to remember: it stays unknown, and refused


def _ack_map(raw):
    providers = {p.id for p in list_profiles()}
    if not isinstance(raw, dict) or len(raw) > len(providers):
        raise ValueError("invalid data-handling consent store")
    if any(p not in providers or not isinstance(scope, str) or not _HEX.fullmatch(scope)
           for p, scope in raw.items()):
        raise ValueError("invalid data-handling consent store")
    return raw


def _read_ack():
    try:
        found, raw = settings_db.read_setting(*SETTING)
        return _ack_map(raw if found else {}), True
    except (settings_db.SettingsUnreadable, ValueError):
        return {}, False


def _role_ack_map(raw):
    if (not isinstance(raw, dict) or len(raw) > len(ROLE_TARGETS)
            or any(f"role:{key}" not in ROLE_TARGETS or not isinstance(scope, str) or not _HEX.fullmatch(scope)
                   for key, scope in raw.items())):
        raise ValueError("invalid role consent store")
    return raw


def _read_role_ack():
    try:
        found, raw = settings_db.read_setting(*ROLE_SETTING)
        return (_role_ack_map(raw), True) if found else ({}, False)
    except (settings_db.SettingsUnreadable, ValueError):
        return {}, False


def _judge_target(router):
    from agents.core.autonomy.approval_judge import describe_data_target
    return describe_data_target(router)


def _role_target(router, target, *, role_context=None):
    if target == JUDGE_TARGET:
        return _judge_target(router)
    if target == MEDIA_TARGET:
        from .vision_policy import describe_media_data_target
        return describe_media_data_target()
    if target == VIDEO_TARGET or target in VIDEO_FALLBACK_TARGETS:
        from .video_policy import describe_video_data_target
        return describe_video_data_target(target)
    raise ValueError("invalid role target")


def role_target_scope(descriptor):
    if (descriptor.target_id not in ROLE_TARGETS or descriptor.provider not in {p.id for p in list_profiles()}
            or descriptor.mode not in {"active", "dedicated"} or descriptor.policy not in DATA_POLICIES
            or not isinstance(descriptor.model, str) or not 0 < len(descriptor.model) <= 256):
        raise ValueError("invalid role data target")
    # As for a chat provider (resolve, below), the consent covers every account of the pool:
    # which of them is ready does not change what the owner agreed to; another account does.
    from .key_pools import every_account

    material = [descriptor.target_id, descriptor.provider, descriptor.model, descriptor.mode,
                descriptor.policy, every_account(descriptor.provider, descriptor.binding)]
    try:
        wire = json.dumps(material, sort_keys=True, separators=(",", ":")).encode()
        return hmac.new(_scope_key(), b"H513:role-target:v1\0" + wire, hashlib.sha256).hexdigest()
    except Exception:
        return ""


def _role_public(descriptor, acks, readable, router):
    scope = role_target_scope(descriptor)
    warning = Resolved(descriptor.provider, descriptor.policy, descriptor.note, scope).warning
    used = getattr(router, "_data_handling_role_used", {}).get(descriptor.target_id, {})
    return {"target_id": descriptor.target_id, "label": ROLE_TARGETS[descriptor.target_id], "provider": descriptor.provider,
            "model": descriptor.model, "mode": descriptor.mode, "policy": descriptor.policy,
            "note": descriptor.note, "scope": scope, "warning": warning,
            "acknowledged": bool(scope) and readable and acks.get(descriptor.target_id.removeprefix("role:")) == scope,
            "last_used": used.get("at") if used.get("scope") == scope else None,
            "can_acknowledge": bool(scope) and readable,
            "acknowledgment_unavailable": "" if scope and readable else "role consent settings or configuration scope unavailable"}


def authorize_role_target(router, descriptor, *, actual_use=True):
    from agents.core.turn_notices import record_turn_notice

    acks, readable = _read_role_ack()
    row = _role_public(descriptor, acks, readable, router)
    if row["warning"] and not row["acknowledged"]:
        raise DataHandlingRefused(f"{row['warning']} {row['label']} use requires the owner's audited role acknowledgment.")
    if actual_use:
        if row["warning"]:
            logger.warning("%s (target=%s, acknowledged=%s)", row["warning"], descriptor.target_id, row["acknowledged"])
            record_turn_notice(f"data_handling:{descriptor.target_id}", row["warning"])
        if router is not None and row["scope"]:
            used = {key: value for key, value in getattr(router, "_data_handling_role_used", {}).items() if key in ROLE_TARGETS}
            used[descriptor.target_id] = {"scope": row["scope"], "at": time.time()}
            router._data_handling_role_used = used
    return row


@dataclass(frozen=True)
class Resolved:
    provider: str
    policy: str
    note: str
    scope: str

    @property
    def warning(self):
        if self.policy == "unknown":
            return f"{self.provider}: data handling is unknown; prompts may be retained or used for training."
        if self.policy == "trains-on-inputs":
            return f"{self.provider}: this route may use prompts for training."
        return ""

    def public(self, acknowledged=False, last_used=None):
        return {"provider": self.provider, "policy": self.policy, "note": self.note,
                "scope": self.scope, "warning": self.warning,
                "acknowledged": acknowledged, "last_used": last_used}


def resolve(router, backend, model, route="") -> Resolved:
    """Resolve actual profile/account/endpoint without a request or usage side effects."""
    backend, profile = _provider(router, backend)
    custom = getattr(backend, '_custom_endpoint_runtime', None)
    if custom is not None:
        from .providers.custom_runtime import CustomEndpointRuntime

        if (type(custom) is not CustomEndpointRuntime or not custom.active
                or custom.backend is not backend or custom.router is not router
                or custom.profile is not profile or custom.endpoint.model != model
                or not custom.proven_consent()):
            raise DataHandlingRefused('custom endpoint scope changed')
        policy = custom.endpoint.data_policy
        try:
            scope = hmac.new(_scope_key(), json.dumps(custom.scope_material(), sort_keys=True).encode(),
                             hashlib.sha256).hexdigest()
        except Exception:
            scope = ''
        return Resolved(profile.id, policy, 'Owner named custom endpoint declaration.', scope)
    selected = getattr(backend, '_selected_provider_runtime', None)
    if selected is not None:
        from .providers.selected_runtime import SelectedProviderRuntime

        if (type(selected) is not SelectedProviderRuntime or not selected.active
                or selected.profile is not profile or selected.binding.model != model
                or selected.backend is not backend or selected.router is not router):
            raise DataHandlingRefused('selected provider scope changed')
        policy, _note = profile.data_policy_for(model)
        if policy not in DATA_POLICIES:
            raise DataHandlingRefused('selected provider data policy unavailable')
        try:
            material = [*selected.scope_material(), policy, profile.data_policy,
                        profile.data_policy_models]
            scope = hmac.new(_scope_key(), json.dumps(material, sort_keys=True).encode(),
                             hashlib.sha256).hexdigest()
        except Exception:
            scope = ''
        return Resolved(profile.id, policy, 'Signed selected provider declaration.', scope)
    policy, note = profile.data_policy_for(model)
    endpoint = getattr(backend, "endpoint", None) or getattr(backend, "base_url", None)
    if not endpoint and profile.id not in ("gemini", "anthropic"):
        # Those two adapters dial one fixed address and carry none. It stays out of the scope:
        # with it, every acknowledgment stored by an earlier build would stop counting.
        endpoint = profile.default_base_url
    if policy == "local":
        from .model_roles import _is_loopback_base
        if not _is_loopback_base(str(endpoint)):
            policy, note = "unknown", "The local adapter points outside loopback; data handling is unknown."
    routing = None
    if profile.id == "openrouter":
        # This reader is the exact H583 wire policy, including live owner changes.
        probe = getattr(backend, "_current_block", None)
        try:
            routing = probe() if callable(probe) else None
        except ProviderRoutingInvalid as exc:
            raise DataHandlingRefused(exc.why) from exc
        if routing and routing.get("data_collection") == "allow":
            policy, note = "trains-on-inputs", "OpenRouter data collection is allowed on this route."
        elif routing and routing.get("data_collection") == "deny":
            note = f"{note} Outgoing OpenRouter requests restrict data collection to deny.".strip()
    if policy not in DATA_POLICIES:
        policy, note = "unknown", "The configured provider declaration is invalid."
    pool = getattr(backend, "auth_pool", None)
    profiles = getattr(pool, "_profiles", ()) if pool is not None else ()
    keys = sorted({str(p.api_key) for p in profiles}) if profiles else [str(getattr(backend, "api_key", ""))]
    own = _guest_account(backend, profile.id)
    if own is not None:                # H496: another account, so no consent the owner gave covers it
        keys = ["guest", own]
    material = [profile.id, str(endpoint), keys, policy, profile.data_policy, profile.data_policy_models, routing]
    if profile.id == "chatgpt-plan":
        from agents.core import chatgpt_connection

        generation = getattr(backend, "generation", None)
        if not generation or chatgpt_connection.selected_chat_generation(model) != generation:
            raise DataHandlingRefused("ChatGPT plan selection changed")
        material.extend([model, generation])
    if profile.id == "nous-portal":
        from .nous_portal_backend import require_current

        require_current(backend, model)
        material.extend([model, backend.generation])
    try:
        scope = hmac.new(_scope_key(), json.dumps(material, sort_keys=True).encode(), hashlib.sha256).hexdigest()
    except Exception:
        # No public unkeyed fallback and no grant on missing scope. Safe local work
        # does not require consent and must not depend on the secret store.
        scope = ""
    return Resolved(profile.id, policy, note, scope)


def _guest_account(backend, provider, principal=None, origin=None) -> str | None:
    """H496 — the key the running turn's guest holds for *provider* itself, when *backend* would send
    it: an adapter takes its key from its pool, which asks for the bound turn. With *principal* that
    turn must also be the one being authorized. ``""`` when the hub cannot read what the guest holds."""
    from agents.core.security.credential_scope import (
        KIND_PROVIDER,
        CredentialNotShared,
        own_value,
        turn_identity,
    )

    if getattr(backend, "auth_pool", None) is None:
        return None
    if principal is not None and turn_identity(principal, origin).guest != turn_identity().guest:
        return None
    try:
        return own_value(KIND_PROVIDER, provider)
    except CredentialNotShared:
        return ""


def _configured(router):
    seen = set()
    for attr, model_attr in (("_backend", "_local_model"), ("_ollama_backend", "_howard_model"),
                             ("_gemini_backend", "_gemini_model"), ("_claude_backend", "_claude_model"),
                             ("_compatible_backend", "_compatible_model")):
        backend = getattr(router, attr, None)
        if backend is None or id(backend) in seen:
            continue
        seen.add(id(backend))
        yield resolve(router, backend, getattr(router, model_attr, "") or "")
    # H379: a background route the owner chose is listed (and acknowledged) like the
    # others, before its first call. The router's own adapter is not repeated.
    from . import nous_portal
    from .auxiliary_routes import configured_backends

    portal = nous_portal.chosen()          # H385: listed while the owner allows it, used or not
    if portal is not None and router is not None:
        from .nous_portal_backend import backend_for

        try:
            yield resolve(router, backend_for(router, portal["id"]), portal["id"])
        except (nous_portal.PortalError, DataHandlingRefused):
            logger.info("the Nous Portal account is not usable now")
    for backend, model in configured_backends(router):
        if id(backend) not in seen:
            seen.add(id(backend))
            yield resolve(router, backend, model)


def needs_acknowledgment(router, backend, model) -> bool:
    """Whether unattended use of this route waits for the owner's acknowledgment."""
    resolved = resolve(router, backend, model)
    acks, readable = _read_ack()
    return bool(resolved.warning) and not (readable and bool(resolved.scope)
                                           and acks.get(resolved.provider) == resolved.scope)


def posture(router, *, role_context=None):
    acks, readable = _read_ack()
    used = getattr(router, "_data_handling_used", {})
    configured = list(_configured(router))
    registered = {p.id for p in list_profiles()}
    rows = []
    selected = getattr(router, '_selected_provider_runtime', None)
    custom = getattr(router, '_custom_endpoint_runtime', None)
    for resolved in configured:
        unique = sum(r.provider == resolved.provider for r in configured) == 1
        if (custom is not None and custom.active and custom.backend is
                getattr(router, '_compatible_backend', None)
                and resolved.provider == custom.endpoint.identity):
            row = resolved.public(bool(resolved.scope) and custom.proven_consent()
                                  and (not resolved.warning or custom.choice.data_policy_ack),
                                  used.get(resolved.scope))
            row['can_acknowledge'] = False
            row['acknowledgment_unavailable'] = 'owner activation controls custom endpoint consent'
        elif (selected is not None and selected.active and selected.backend is
                getattr(router, '_compatible_backend', None)
                and resolved.provider == selected.binding.provider_id):
            policy, _note = selected.profile.data_policy_for(selected.binding.model)
            row = resolved.public(bool(resolved.scope) and selected.binding.data_policy_ack
                                  and selected.proven_consent(selected.profile, policy),
                                  used.get(resolved.scope))
            row['can_acknowledge'] = False
            row['acknowledgment_unavailable'] = 'owner selection controls signed provider consent'
        elif resolved.provider == "nous-portal":
            row = resolved.public(bool(resolved.scope), used.get(resolved.scope))
            row["can_acknowledge"] = False
            row["acknowledgment_unavailable"] = "given and withdrawn under Integrations > Nous Portal"
        else:
            row = resolved.public(bool(resolved.scope) and acks.get(resolved.provider) == resolved.scope, used.get(resolved.scope))
            row["can_acknowledge"] = unique and resolved.provider in registered and bool(resolved.scope) and readable
            row["acknowledgment_unavailable"] = ("" if row["can_acknowledge"] else
                                                 "provider has multiple configured accounts" if not unique else
                                                 "provider is not registered" if resolved.provider not in registered else
                                                 "consent settings or configuration scope unavailable")
        rows.append(row)
    role_acks, role_readable = _read_role_ack()
    targets = []
    for target in ROLE_TARGETS:
        try:
            descriptor = _role_target(router, target, role_context=role_context)
            if descriptor is not None:
                targets.append(_role_public(descriptor, role_acks, role_readable, router))
        except Exception:
            logger.warning("role data target unavailable (target=%s)", target)
    return {"providers": rows, "settings_readable": readable, "targets": targets,
            "role_settings_readable": role_readable, "coverage": COVERAGE}


def authorize(router, backend, model, route="", *, principal=None, origin=None, actual_use=True):
    from agents.core.action_origin import current_action_origin
    from agents.core.tool_profiles import SURFACE_INTERNAL, classify_turn
    from agents.core.turn_notices import record_turn_notice
    if principal is None:
        from agents.core.orchestrator import current_principal
        principal = current_principal()
    resolved = resolve(router, backend, model, route)
    if resolved.policy != "local":
        if actual_use:
            from agents.core.chat_cloud_history import check_cloud_call
            check_cloud_call(resolved, model)
        # H496: a cloud route spends the owner's provider credential, unless the guest whose turn
        # this is holds a key of its own; else a guest turn may use it only when the owner
        # shared that provider with guests.
        from agents.core.security.credential_scope import KIND_PROVIDER, CredentialNotShared, check
        from agents.core.security.guest_credentials import GuestCredentialUnreadable

        from .key_pools import not_for_this_guest

        try:
            own = _guest_account(_unwrap(backend), resolved.provider, principal, origin)
            if own is None:
                check(KIND_PROVIDER, resolved.provider, principal=principal, origin=origin)
            elif not own:
                raise GuestCredentialUnreadable(resolved.provider)
        except CredentialNotShared as exc:
            raise DataHandlingRefused(not_for_this_guest(exc, resolved.provider)) from None
        if actual_use:
            from . import cloud_ledger

            cloud_ledger.note_route(router, guest_pays=bool(own))
    selected = getattr(_unwrap(backend), '_selected_provider_runtime', None)
    custom = getattr(_unwrap(backend), '_custom_endpoint_runtime', None)
    if custom is not None:
        if (not resolved.scope or not custom.proven_consent()
                or resolved.warning and not custom.choice.data_policy_ack):
            raise DataHandlingRefused('custom endpoint consent scope unavailable')
        acknowledged = custom.choice.data_policy_ack
    elif selected is not None:
        policy, _note = selected.profile.data_policy_for(model)
        if (not resolved.scope or not selected.proven_consent(selected.profile, policy)
                or resolved.warning and not selected.binding.data_policy_ack):
            raise DataHandlingRefused('selected provider consent scope unavailable')
        acknowledged = selected.binding.data_policy_ack
    elif resolved.provider == "nous-portal":
        acknowledged = bool(resolved.scope)        # H385: resolve() refuses without the owner's consent
    else:
        acks, readable = _read_ack()
        acknowledged = readable and acks.get(resolved.provider) == resolved.scope
    surface = classify_turn(principal, current_action_origin() if origin is None else origin).surface
    channel = str(getattr(principal, "channel", "") or "").strip().lower()
    unattended = surface == SURFACE_INTERNAL or channel in {"", "unknown"}
    if resolved.warning and unattended and not acknowledged:
        raise DataHandlingRefused(f"{resolved.warning} Unattended use requires the owner's audited acknowledgment.")
    if not actual_use:
        return resolved.public(acknowledged)
    if resolved.policy != "local":
        from .cloud_spend import request_refusal

        if reason := request_refusal(router):
            raise DailyLimitRefused(reason)
    if resolved.warning:
        logger.warning("%s (surface=%s, acknowledged=%s)", resolved.warning, surface, acknowledged)
        record_turn_notice(f"data_handling:{resolved.provider}", resolved.warning)
    if not resolved.scope:
        # Without a scope, do not conflate different unavailable configurations
        # under the same empty-key last-used entry.
        return resolved.public(acknowledged)
    # Bounded by live configured provider scopes; historical revisions are not retained.
    used = getattr(router, "_data_handling_used", {})
    if len(used) >= 32 and resolved.scope not in used:
        used.clear()
    used[resolved.scope] = time.time()
    router._data_handling_used = used
    return resolved.public(acknowledged, used[resolved.scope])


def acknowledge(router, provider, acknowledged, scope, audit, *, target=None, role_context=None):
    if target is not None:
        return _acknowledge_role(router, provider, acknowledged, scope, audit, target, role_context=role_context)
    if not isinstance(provider, str) or type(acknowledged) is not bool or not isinstance(scope, str) or not _HEX.fullmatch(scope):
        raise ValueError("expected provider, strict acknowledged boolean and current scope")
    if provider not in {p.id for p in list_profiles()}:
        raise ValueError("provider must be registered")
    matches = [r for r in _configured(router) if r.provider == provider]
    if len(matches) != 1:
        raise ValueError("provider must identify one configured route")
    resolved = matches[0]
    if not hmac.compare_digest(scope, resolved.scope):
        raise StaleAcknowledgment("provider configuration changed; reload security posture")
    from agents.core.security.types import SecurityEvent, SecurityEventType
    try:
        settings_db.ensure_initialized()
        conn = settings_db.get_conn()
    except Exception as exc:
        raise ConsentUnavailable("consent settings unavailable") from exc
    try:
        # Serializes concurrent grant/revoke across processes; audit has its own store.
        # A successful audit with a failed settings commit grants nothing; retry is safe.
        conn.execute("BEGIN IMMEDIATE")
        settings_db._require_readable_store()
        row = conn.execute("SELECT value FROM settings WHERE category=? AND key=?", SETTING).fetchone()
        values = _ack_map(json.loads(row["value"]) if row else {})
        if audit is None:
            raise ConsentUnavailable("required consent audit unavailable")
        audit.log(SecurityEvent(event_type=SecurityEventType.SETTINGS_CHANGE, timestamp=time.time(),
                               action_taken="model_training_consent" if acknowledged else "model_training_consent_revoked",
                               content_preview=f"H513 unattended {'acknowledged' if acknowledged else 'revoked'}: {provider}; policy={resolved.policy}; scope={scope}"))
        # A blocking audit may race with a configuration reload in another thread.
        current = [r for r in _configured(router) if r.provider == provider]
        if len(current) != 1 or current[0].scope != scope:
            raise ConsentUnavailable("configuration changed while recording consent")
        if acknowledged:
            values[provider] = scope
        else:
            values.pop(provider, None)
        _ack_map(values)
        from agents.core.managed_scope import check_setting_write

        check_setting_write(*SETTING, values)                           # G1
        conn.execute("UPDATE settings SET value=? WHERE category=? AND key=?", (json.dumps(values), *SETTING))
        if row is None:
            raise ConsentUnavailable("consent setting missing")
        conn.commit()
    except Exception as exc:
        conn.rollback()
        raise ConsentUnavailable("consent audit or settings write failed; no permission was granted") from exc
    finally:
        conn.close()
    settings_db._changed(SETTING[0], {SETTING[1]: values})
    return {"ok": True, "provider": provider, "acknowledged": acknowledged, "scope": scope, "warning": resolved.warning}


def _acknowledge_role(router, provider, acknowledged, scope, audit, target, *, role_context=None):
    if (target not in ROLE_TARGETS or not isinstance(provider, str) or type(acknowledged) is not bool
            or not isinstance(scope, str) or not _HEX.fullmatch(scope)):
        raise ValueError("expected finite role target, provider, strict boolean and current scope")
    descriptor = _role_target(router, target, role_context=role_context)
    if descriptor is None or provider != descriptor.provider:
        raise ValueError("provider must match the configured role target")
    if not hmac.compare_digest(scope, role_target_scope(descriptor)):
        raise StaleAcknowledgment("role configuration changed; reload security posture")
    from agents.core.security.types import SecurityEvent, SecurityEventType
    try:
        settings_db.ensure_initialized()
        conn = settings_db.get_conn()
    except Exception as exc:
        raise ConsentUnavailable("role consent settings unavailable") from exc
    try:
        conn.execute("BEGIN IMMEDIATE")
        settings_db._require_readable_store()
        row = conn.execute("SELECT value FROM settings WHERE category=? AND key=?", ROLE_SETTING).fetchone()
        values = _role_ack_map(json.loads(row["value"]) if row else {})
        if audit is None:
            raise ConsentUnavailable("required consent audit unavailable")
        audit.log(SecurityEvent(event_type=SecurityEventType.SETTINGS_CHANGE, timestamp=time.time(),
                               action_taken="model_training_consent" if acknowledged else "model_training_consent_revoked",
                               content_preview=f"H513 role {'acknowledged' if acknowledged else 'revoked'}: {target}; provider={provider}; policy={descriptor.policy}; scope={scope}"))
        current = _role_target(router, target, role_context=role_context)
        if current is None or current.provider != provider or role_target_scope(current) != scope:
            raise ConsentUnavailable("role configuration changed while recording consent")
        if acknowledged:
            values[target.removeprefix("role:")] = scope
        else:
            values.pop(target.removeprefix("role:"), None)
        _role_ack_map(values)
        if row is None:
            raise ConsentUnavailable("role consent setting missing")
        from agents.core.managed_scope import check_setting_write

        check_setting_write(*ROLE_SETTING, values)                      # G1
        conn.execute("UPDATE settings SET value=? WHERE category=? AND key=?", (json.dumps(values), *ROLE_SETTING))
        conn.commit()
    except Exception as exc:
        conn.rollback()
        raise ConsentUnavailable("role consent audit or settings write failed; no permission was granted") from exc
    finally:
        conn.close()
    settings_db._changed(ROLE_SETTING[0], {ROLE_SETTING[1]: values})
    return {"ok": True, "target": target, "provider": provider, "acknowledged": acknowledged,
            "scope": scope, "warning": Resolved(provider, descriptor.policy, descriptor.note, scope).warning}
