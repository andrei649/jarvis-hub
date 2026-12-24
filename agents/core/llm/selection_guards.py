"""H378 — be warned before choosing a model that is very expensive or trains on your data.

Choosing a model was an ordinary settings write. A $50-per-million-tokens model, or an
OpenRouter ``:free`` variant served by providers that may train on the prompts, was stored
at once with no price shown and nothing asked. Now every model choice passes one registry
of guards, server-side and before it is stored, on every surface that picks a model: the
settings write (HUD and v1 console), a settings import, ``nerva config set`` and a job's
model pin. A guard registered here appears on all of them at once.

- **cost** — a model whose output costs at least ``llm.cost_confirm_usd_per_mtok`` ($40 per
  million tokens by default; 0 never asks) needs ``confirm_expensive``. The finding names
  its input and output prices (``cost_estimator.MODELS``; an unpriced model is not asked).
- **data policy** — a model or route whose vendor trains on prompts (the provider profile's
  ``data_policy``, agents/core/llm/providers) needs ``acknowledge_training``. That
  acknowledgement is a consent event: it is written to the audit log before the choice is
  stored, and a choice whose consent row cannot be written is not stored.

- **local model** (H634) — a model on this machine whose context, memory or measurement says it
  cannot carry a Nerva conversation (``local_fitness``) is refused. No flag clears it.

A confirmation is never stored with the choice: the next choice asks again.
"""
from __future__ import annotations

import logging
import time
from collections.abc import Callable, Iterable
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Any

from .local_fitness import SERVERS, LocalFit
from .providers import DATA_POLICIES, get_profile, list_profiles

logger = logging.getLogger("jarvis.llm.selection_guards")

__all__ = ["DATA_POLICIES", "Choice", "Finding", "SelectionRefused", "UnsafeLocalModel", "GUARDS", "register", "evaluate",
           "enforce", "price_of", "choices_from_settings", "choices_from_changes", "choices_from_subagent",
           "choices_from_job", "choices_from_moa", "consent_rows", "refuse_unsafe_local"]

COST_SETTING = ("llm", "cost_confirm_usd_per_mtok")
DEFAULT_COST_LINE = 40.0
CONFIRM_EXPENSIVE = "confirm_expensive"
ACKNOWLEDGE_TRAINING = "acknowledge_training"


@dataclass(frozen=True)
class Choice:
    """One model being chosen: the setting (or pin) that picks it, its provider and model.
    ``route`` names a routing choice that is not a model (OpenRouter's data collection).
    ``fit`` is there when a server on this machine would, or may, run it (H634); provider
    ``local`` means that nothing else can."""

    setting: str
    provider: str
    model: str
    route: str = ""
    fit: LocalFit | None = field(default=None, compare=False)


@dataclass(frozen=True)
class Finding:
    guard: str
    needs: str
    choice: Choice
    message: str
    detail: dict = field(default_factory=dict)

    def as_dict(self) -> dict:
        return {"guard": self.guard, "needs": self.needs, "setting": self.choice.setting,
                "provider": self.choice.provider, "model": self.choice.model,
                "message": self.message, "detail": dict(self.detail)}


class SelectionRefused(ValueError):
    """A model choice a guard asked about and the caller did not clear."""

    def __init__(self, findings: list[Finding], missing: list[str]) -> None:
        self.findings = findings
        self.missing = missing
        super().__init__("; ".join(f.message for f in findings))

    def payload(self) -> dict:
        """The 409 body: every finding (so a caller resends every flag at once) and the
        flags still missing."""
        return {"error": "selection_guard", "detail": str(self), "needs": self.missing,
                "guards": [f.as_dict() for f in self.findings]}


class UnsafeLocalModel(SelectionRefused):
    """A local model that cannot carry a conversation here. There is nothing to confirm."""

    def __init__(self, findings: list[Finding]) -> None:
        super().__init__(findings, [])

    def payload(self) -> dict:
        found = self.findings[0]
        return {"error": "local_model_unsafe", "detail": str(self), "needs": [], "reason": found.detail["code"],
                "remedy": found.detail["remedy"], "guards": [f.as_dict() for f in self.findings]}


# ── the price table ──────────────────────────────────────────────────────────────

def price_of(model: str, provider: str = "") -> dict | None:
    """``{"input", "output"}`` USD per million tokens for *model*, or None if unpriced. A routed
    slug (``vendor/model``) and a variant (``model:beta``) are priced by the model. With the cloud
    *provider* that would bill, its own price for exactly this model goes first (H369). It is the
    price of a short request; :func:`_dearest` has the one of a long request."""
    from . import cost_estimator

    name = str(model or "").strip()
    if not name:
        return None
    listed = cost_estimator.price_row(provider, name) if provider else None
    if listed is not None:
        return {"input": float(listed["input"]), "output": float(listed["output"])}
    base = name.split(":", 1)[0]
    for candidate in (name, base, base.rsplit("/", 1)[-1]):
        row = cost_estimator.MODELS.get(candidate)
        if row is not None:
            return {"input": float(row["input"]), "output": float(row["output"])}
    return None


def _dearest(model: str, provider: str) -> dict | None:
    """What the longest requests to *model* cost where the vendor asks more for them, else None."""
    from . import cost_estimator
    from .model_catalog import long_price_view

    known = cost_estimator.price_record(provider, str(model or "").strip()) if provider else None
    return max(long_price_view(known["long_prices"]), key=lambda row: row["output_usd"], default=None) if known else None


def _cost_line() -> float:
    try:
        from agents.core import safe_mode

        # H490: in safe mode, the stricter of the owner's line and the shipped $40.
        value = safe_mode.get_value(*COST_SETTING, DEFAULT_COST_LINE)
    except Exception:  # noqa: BLE001 — an unreadable store keeps the shipped line
        value = DEFAULT_COST_LINE
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value < 0:
        return DEFAULT_COST_LINE
    return float(value)


def _usd(amount: float) -> str:
    return f"${amount:g}"


# ── the guards ───────────────────────────────────────────────────────────────────

Guard = Callable[[Choice], "Finding | None"]
GUARDS: list[Guard] = []
_SIGNED_CANDIDATE: ContextVar[tuple | None] = ContextVar('signed_guard_candidate', default=None)
_CUSTOM_CANDIDATE: ContextVar[tuple | None] = ContextVar('custom_guard_candidate', default=None)


@contextmanager
def _signed_candidate(profile, provider: str, model: str):
    """Use the already verified signed declaration while its owner choice is checked.

    The current selection may be absent or stale, and looking it up while the
    selection/package leases are held would reacquire a nonreentrant lock.
    """
    if profile.id != provider or model not in profile.fallback_models:
        raise ValueError('signed guard candidate changed')
    token = _SIGNED_CANDIDATE.set((provider, model, profile))
    try:
        yield
    finally:
        _SIGNED_CANDIDATE.reset(token)


@contextmanager
def _custom_candidate(profile, provider: str, model: str):
    """Check the exact owner custom declaration without borrowing built-in rows."""
    if (profile.id != provider or model not in profile.fallback_models
            or not provider.startswith('custom:') or not profile.is_user_defined):
        raise ValueError('custom guard candidate changed')
    token = _CUSTOM_CANDIDATE.set((provider, model, profile))
    try:
        yield
    finally:
        _CUSTOM_CANDIDATE.reset(token)


def register(guard: Guard) -> Guard:
    """Add a guard; it runs on every model-selection surface from then on."""
    GUARDS.append(guard)
    return guard


@register
def cost_guard(choice: Choice) -> Finding | None:
    if not choice.model or choice.provider in ("chatgpt-plan", "local"):
        # A name in the API price table does not price usage through a ChatGPT plan, nor on
        # the owner's own machine.
        return None
    if _current_signed_choice(choice):
        # The static table describes built-in billing only. Selection already
        # required an audited unknown-price acknowledgement for this exact
        # signed binding; a matching model name does not supply vendor pricing.
        return None
    line = _cost_line()
    price = price_of(choice.model, choice.provider)
    if line <= 0 or price is None:
        return None
    long = _dearest(choice.model, choice.provider)       # a chat can grow into that price without a question
    if max(price["output"], long["output_usd"] if long else 0) < line:
        return None
    more = (f", and {_usd(long['input_usd'])} and {_usd(long['output_usd'])} for a request above "
            f"{long['above_tokens']:,} tokens" if long else "")
    return Finding("cost", CONFIRM_EXPENSIVE, choice,
                   f"{choice.model} costs {_usd(price['input'])}/M input and {_usd(price['output'])}/M output tokens{more} "
                   f"(the owner is asked at {_usd(line)}/M output and up, {COST_SETTING[0]}.{COST_SETTING[1]})",
                   {"input": price["input"], "output": price["output"], "threshold": line})


def _current_signed_choice(choice: Choice) -> bool:
    if not choice.provider or not choice.model:
        return False
    candidate = _SIGNED_CANDIDATE.get()
    if candidate is not None and (choice.provider, choice.model) == candidate[:2]:
        return True
    candidate = _CUSTOM_CANDIDATE.get()
    if candidate is not None and (choice.provider, choice.model) == candidate[:2]:
        return True
    _service, selected = _selected_service_record()
    return (selected is not None and selected.binding.provider_id == choice.provider
            and selected.binding.model == choice.model)


def _selected_service_record():
    from agents.core.app_state import get_orch

    from .provider_selection import read_selection
    from .providers.install_service import get_install_service

    orch = get_orch()
    if get_install_service(orch) is None:
        return None, None
    runtime = getattr(getattr(orch, 'llm_router', None), '_selected_provider_runtime', None)
    return runtime, read_selection()


def _profiles_for(provider: str, model: str | None = None):
    if provider:
        candidate = _CUSTOM_CANDIDATE.get()
        if candidate is not None and (provider, model) == candidate[:2]:
            return [candidate[2]]
        candidate = _SIGNED_CANDIDATE.get()
        if candidate is not None and (provider, model) == candidate[:2]:
            return [candidate[2]]
        runtime, selected = _selected_service_record()
        if selected is not None and selected.binding.provider_id == provider:
            # A signed replacement can use a built-in identity. The signed
            # declaration wins over the name in the built-in profile table.
            from .providers.selected_runtime import SelectedProviderRuntime

            return ([runtime.profile] if type(runtime) is SelectedProviderRuntime
                    and runtime.active and runtime.selection == selected else [])
        try:
            return [get_profile(provider)]
        except KeyError:
            # An explicit unknown provider never inherits another vendor's
            # declaration just because no signed runtime is currently ready.
            return []
    return list_profiles()


@register
def data_policy_guard(choice: Choice) -> Finding | None:
    if choice.route == "data_collection=allow":
        return Finding("data_policy", ACKNOWLEDGE_TRAINING, choice,
                       "OpenRouter may then send your prompts to upstream providers that store or train on them "
                       "(llm.openrouter_data_collection=allow)",
                       {"policy": "trains-on-inputs", "provider": "openrouter"})
    if not choice.model:
        return None
    # An unknown provider (a job pin without one) is checked against every profile's
    # model rows: the stricter answer, since the pin may be served by any of them.
    for profile in _profiles_for(choice.provider, choice.model):
        policy, note = profile.data_policy_for(choice.model)
        if policy == "trains-on-inputs":
            return Finding("data_policy", ACKNOWLEDGE_TRAINING, choice,
                           f"{choice.model} on {profile.display_name}: the vendor may train on your prompts and "
                           f"completions — {note}",
                           {"policy": policy, "provider": profile.id, "note": note})
    return None


#: H680 — built-in providers that ask as the adopted ones do: nobody has verified with an
#: account how they handle prompts or what they bill.
UNVERIFIED_PROVIDERS = frozenset({"router", "tencent-tokenplan"})


def _adopted_profile_for(choice: Choice):
    """The adopted-from-Hermes or otherwise unverified profile *choice* selects, or None (a
    signed package that uses the same id is the owner's own declaration and is not this)."""
    from .hermes_profiles import is_adopted_profile

    if not choice.provider or not choice.model:
        return None
    profile = next((p for p in _profiles_for(choice.provider, choice.model)
                    if is_adopted_profile(p) or p.id in UNVERIFIED_PROVIDERS), None)
    return None if profile is None or _current_signed_choice(choice) else profile


@register
def adopted_data_policy_guard(choice: Choice) -> Finding | None:
    """A provider run from a Hermes profile has an unverified data policy: the owner
    acknowledges that, as for a custom endpoint or a signed package."""
    profile = _adopted_profile_for(choice)
    if profile is None:
        return None
    policy, note = profile.data_policy_for(choice.model)
    if policy not in {"unknown", "trains-on-inputs"}:
        return None
    return Finding("data_policy", ACKNOWLEDGE_TRAINING, choice,
                   f"{choice.model} on {profile.display_name}: how this vendor handles your prompts has not "
                   f"been verified — {note}",
                   {"policy": policy, "provider": profile.id, "note": note})


@register
def adopted_price_guard(choice: Choice) -> Finding | None:
    """Nerva has no price for most models of an adopted provider: the owner confirms
    choosing a model whose cost it cannot show."""
    profile = _adopted_profile_for(choice)
    if profile is None or price_of(choice.model, choice.provider) is not None:
        return None
    return Finding("cost", CONFIRM_EXPENSIVE, choice,
                   f"{choice.model} on {profile.display_name}: Nerva has no price for this model, so its cost "
                   "cannot be shown before use",
                   {"price": "unknown", "provider": profile.id})


@register
def local_fitness_guard(choice: Choice) -> Finding | None:
    """H634 — a model this machine cannot run well enough. What the servers say now is read by
    ``local_fitness.prepare`` before the guards; without it the saved measurement decides."""
    if choice.fit is None or not choice.model:
        return None
    from . import local_fitness

    verdict = local_fitness.judge(choice.model, choice.fit)
    if verdict is None or verdict["verdict"] != "unsafe":
        return None
    return Finding("local_fitness", "", choice, local_fitness.refusal_text(choice.model, verdict), verdict)


def refuse_unsafe_local(choices: Iterable[Choice]) -> None:
    """Raise :class:`UnsafeLocalModel` when a server on this machine would run one of *choices*
    and cannot do it well enough. For a surface that asks for no confirmations; it asks the
    servers first and waits for them, so it does not belong on an event loop."""
    from .local_fitness import prepare_sync

    choices = [choice for choice in choices if choice.fit is not None]
    prepare_sync(choices)
    if unsafe := [found for choice in choices if (found := local_fitness_guard(choice)) is not None]:
        raise UnsafeLocalModel(unsafe)


# ── running them ─────────────────────────────────────────────────────────────────

def evaluate(choices: Iterable[Choice]) -> list[Finding]:
    """Every guard, once per choice."""
    findings: list[Finding] = []
    for choice in choices:
        for guard in list(GUARDS):
            finding = guard(choice)
            if finding is not None:
                findings.append(finding)
    return findings


def enforce(choices: Iterable[Choice], *, confirm_expensive: bool = False,
            acknowledge_training: bool = False) -> list[Finding]:
    """The findings, all cleared — or :class:`SelectionRefused` naming the flags missing.
    A flag clears only a literal ``True``."""
    findings = evaluate(choices)
    unsafe = [f for f in findings if f.guard == "local_fitness"]
    if unsafe:
        raise UnsafeLocalModel(unsafe)
    given = {CONFIRM_EXPENSIVE: confirm_expensive is True, ACKNOWLEDGE_TRAINING: acknowledge_training is True}
    missing = sorted({f.needs for f in findings if not given.get(f.needs, False)})
    if missing:
        raise SelectionRefused(findings, missing)
    return findings


def consent_rows(findings: Iterable[Finding], surface: str) -> list[tuple[str, str, bool]]:
    """``(action, preview, required)`` audit rows for cleared findings. A training
    acknowledgement is a consent row that must land before the choice is stored; a cost
    confirmation is recorded best-effort."""
    rows = []
    for f in findings:
        what = f"{f.choice.provider or 'any provider'}/{f.choice.model}" if f.choice.model else f.choice.setting
        if f.needs == ACKNOWLEDGE_TRAINING:
            knowing = ("the vendor's data handling is unverified" if f.detail.get("policy") == "unknown"
                       else "the vendor may train on prompts")
            rows.append(("model_training_consent",
                         f"consent ({surface}): {f.choice.setting} → {what}, knowing {knowing} "
                         f"({f.detail.get('provider', f.choice.provider)})", True))
        elif f.needs == CONFIRM_EXPENSIVE and f.detail.get("price") == "unknown":
            rows.append(("model_cost_confirmed",
                         f"confirmed ({surface}): {f.choice.setting} → {what} with no known price", False))
        elif f.needs == CONFIRM_EXPENSIVE:
            rows.append(("model_cost_confirmed",
                         f"confirmed ({surface}): {f.choice.setting} → {what} at {_usd(f.detail['input'])}/M input, "
                         f"{_usd(f.detail['output'])}/M output", False))
    return rows


class ConsentNotRecorded(RuntimeError):
    """The audit log could not take a required consent row, so the choice is not stored."""


def _orch():
    from agents.core.app_state import get_orch

    return get_orch()


_HUB = object()


def record(findings: Iterable[Finding], surface: str, audit_log: Any = _HUB) -> None:
    """Write the rows of :func:`consent_rows` to *audit_log* (default: the hub's; None:
    there is none). Raises :class:`ConsentNotRecorded` when a required row cannot be
    written."""
    rows = consent_rows(findings, surface)
    if not rows:
        return
    if audit_log is _HUB:
        orch = _orch()
        audit_log = getattr(orch, "audit", None) if orch is not None else None
    from agents.core.security.types import SecurityEvent, SecurityEventType

    for action, preview, required in rows:
        try:
            if audit_log is None:
                raise RuntimeError("no audit log")
            audit_log.log(SecurityEvent(event_type=SecurityEventType.SETTINGS_CHANGE, timestamp=time.time(),
                                        content_preview=preview, action_taken=action))
        except Exception as exc:  # noqa: BLE001
            if required:
                raise ConsentNotRecorded("the acknowledgement could not be written to the audit log; "
                                         "nothing was changed") from exc
            logger.warning("could not audit a confirmed model choice (%s)", action)


# ── what a surface is choosing ───────────────────────────────────────────────────

#: The settings that give an agent, a channel or a chat its own model (H260, H076).
_OVERRIDES = frozenset({"agent_overrides", "channel_overrides"})


def _override_pins(table: Any) -> dict[str, tuple[str, str]]:
    """``{place: (server, model)}`` for each local model such a setting names."""
    from agents.core.session_runtime import PROVIDER_ALIASES

    pins = {}
    for name, entry in (table.items() if isinstance(table, dict) else ()):
        if not isinstance(entry, dict):
            continue
        channels = entry.get("channels")
        for place, row in ((name, entry), *((f"{name}.{channel}", row) for channel, row in
                                            (channels.items() if isinstance(channels, dict) else ()))):
            if isinstance(row, dict) and isinstance(row.get("model"), str) and row["model"].strip():
                provider = PROVIDER_ALIASES.get(str(row.get("provider")).lower())
                if provider in SERVERS:
                    pins[str(place)] = provider, row["model"].strip()
    return pins


def _local_choices(values: dict, current: Callable[[str], Any]) -> list[Choice]:
    """H634: the local models an ``llm`` write chooses. One that is saved already is not asked
    about again, so a model in use never stops an unrelated change."""
    floor = values.get("min_context_tokens")
    terms = {"floor": floor if type(floor) is int else 0}
    num_ctx = values.get("ollama_num_ctx")
    if type(num_ctx) is int:
        terms["num_ctx"] = num_ctx

    def named(value: Any) -> str:
        return value.strip() if isinstance(value, str) else ""

    if not {"backend_type", "default_model", "howard_model", "ollama_num_ctx", "auxiliary_models", "local_fallbacks",
            "auxiliary_fallbacks", *_OVERRIDES} & set(values):
        return []
    rows = []
    saved_backend = current("backend_type")
    backend = values.get("backend_type") if "backend_type" in values else saved_backend
    server = backend if backend in (*SERVERS, "auto") else ""
    model = named(values.get("default_model"))
    if model and model != named(current("default_model")):
        rows.append(("default_model", model, LocalFit(server, **terms)))
    elif server != saved_backend and server:             # the same name, answered by another server
        rows.append(("backend_type", model or named(current("default_model")), LocalFit(server, **terms)))
    model = named(values.get("howard_model"))
    if model and model != named(current("howard_model")):
        rows.append(("howard_model", model, LocalFit("ollama", **terms)))
    if type(num_ctx) is int and num_ctx != current("ollama_num_ctx") and server != "lm-studio":
        rows.append(("ollama_num_ctx", named(values.get("default_model")) or named(current("default_model")) or "Ollama's model",
                     LocalFit("ollama", **terms)))
    if isinstance(values.get("auxiliary_models"), dict):
        saved = current("auxiliary_models")
        saved = saved if isinstance(saved, dict) else {}
        for task, choice in values["auxiliary_models"].items():
            if choice == saved.get(task):
                continue
            row = choice if isinstance(choice, dict) else {"model": choice, "provider": server}     # H261
            where = row.get("provider") if row.get("provider") in SERVERS else server
            rows.append((f"auxiliary_models.{task}", named(row.get("model")), LocalFit(where, task=True, **terms)))
    if isinstance(values.get("local_fallbacks"), list):
        saved = current("local_fallbacks")
        saved = saved if isinstance(saved, list) else []
        rows += [("local_fallbacks", named(row.get("model")), LocalFit(row["provider"], row["origin"], **terms))
                 for row in values["local_fallbacks"]
                 if isinstance(row, dict) and row.get("provider") in SERVERS and isinstance(row.get("origin"), str)
                 and row not in saved]
    for task, added in _added_task_rows(values, current):                    # H635
        rows += [(f"auxiliary_fallbacks.{task}", named(row.get("model")),
                  LocalFit(row["provider"], row["origin"], task=True, **terms))
                 for row in added if row.get("provider") in SERVERS and isinstance(row.get("origin"), str)]
    for key in _OVERRIDES & set(values):
        saved = _override_pins(current(key))
        rows += [(f"{key}.{place}", model, LocalFit(provider, **terms))
                 for place, (provider, model) in _override_pins(values[key]).items()
                 if saved.get(place) != (provider, model)]
    return [Choice(f"llm.{key}", "local", model, fit=fit) for key, model, fit in rows if model]


def _added_task_rows(values: dict, current: Callable[[str], Any]) -> list[tuple[str, list[dict]]]:
    """The rows a write adds to the background tasks' fallback lists (H635)."""
    lists = values.get("auxiliary_fallbacks")
    if not isinstance(lists, dict):
        return []
    saved = current("auxiliary_fallbacks")
    saved = saved if isinstance(saved, dict) else {}
    return [(task, [row for row in rows if isinstance(row, dict) and row not in (saved.get(task) or [])])
            for task, rows in lists.items() if isinstance(rows, list)]


def _pinned_fit(provider: str) -> LocalFit | None:
    """A pin that names no provider may be served by this machine too."""
    return LocalFit(provider) if provider in SERVERS or not provider else None


def choices_from_settings(category: str, values: dict, current: Callable[[str], Any]) -> list[Choice]:
    """The model choices a settings write to *category* makes (``llm``, and ``autonomy``'s
    sub-agent model, H681). *current* reads a stored key of that category, for the half
    of a provider/model pair the write leaves as it is."""
    if category == "autonomy" and isinstance(values, dict):
        if "subagent_model" not in values and "subagent_provider" not in values:
            return []
        model = values["subagent_model"] if "subagent_model" in values else current("subagent_model")
        provider = values["subagent_provider"] if "subagent_provider" in values else current("subagent_provider")
        if not isinstance(model, str) or not model.strip():
            return []
        provider = provider if isinstance(provider, str) else ""
        return [Choice("autonomy.subagent_model", provider, model.strip(), fit=_pinned_fit(provider))]
    if category != "llm" or not isinstance(values, dict):
        return []
    from .fallback_settings import fallback_problem, is_cloud_row

    choices = _local_choices(values, current)
    if isinstance(values.get("claude_model"), str) and values["claude_model"].strip():
        choices.append(Choice("llm.claude_model", "anthropic", values["claude_model"].strip()))
    if isinstance(values.get("gemini_model"), str) and values["gemini_model"].strip():
        choices.append(Choice("llm.gemini_model", "gemini", values["gemini_model"].strip()))
    if "compatible_model" in values or "compatible_provider" in values:
        provider = values["compatible_provider"] if "compatible_provider" in values else current("compatible_provider")
        model = values["compatible_model"] if "compatible_model" in values else current("compatible_model")
        # An empty provider routes the compatible slot to Gemini's own model setting.
        if isinstance(provider, str) and provider and isinstance(model, str) and model.strip():
            choices.append(Choice("llm.compatible_model", provider, model.strip()))
    if isinstance(values.get("local_fallbacks"), list):
        # H374: a cloud model added to the fallback list is chosen like a primary model.
        # Rows already saved (a reorder, a removal) are not asked about again.
        rows = values["local_fallbacks"]
        if not fallback_problem(rows):
            saved = current("local_fallbacks")
            saved = saved if isinstance(saved, list) else []
            choices += [Choice("llm.local_fallbacks", row["provider"], row["model"])
                        for row in rows if is_cloud_row(row) and row not in saved]
    for task, added in _added_task_rows(values, current):         # H635: as a chosen background route
        choices += [Choice(f"llm.auxiliary_fallbacks.{task}", str(row.get("provider")), str(row.get("model")))
                    for row in added if is_cloud_row(row)]
    if isinstance(values.get("auxiliary_routes"), dict):          # H379: background routes
        from .auxiliary_routes import default_model

        for task, row in values["auxiliary_routes"].items():
            if isinstance(row, dict) and isinstance(row.get("provider"), str):
                model = str(row.get("model") or "").strip() or default_model(task, row["provider"])
                choices.append(Choice(f"llm.auxiliary_routes.{task}", row["provider"], model))
    if values.get("openrouter_data_collection") == "allow":
        choices.append(Choice("llm.openrouter_data_collection", "openrouter", "", route="data_collection=allow"))
    return choices


def choices_from_changes(changes: Any, current: Callable[[str, str], Any]) -> list[Choice]:
    """The model choices a write over several categories makes (a settings import).
    *current* reads a stored ``(category, key)``."""
    if not isinstance(changes, dict):
        return []
    choices: list[Choice] = []
    for category in ("llm", "autonomy"):
        values = changes.get(category)
        if isinstance(values, dict):
            choices += choices_from_settings(category, values, lambda key, _cat=category: current(_cat, key))
    return choices


def choices_from_subagent(model: Any, provider: Any = "") -> list[Choice]:
    """The choice a sub-agent spawn's model pin makes (none without a model, H681)."""
    if not isinstance(model, str) or not model.strip():
        return []
    provider = provider if isinstance(provider, str) else ""
    return [Choice("subagent.model", provider, model.strip(), fit=_pinned_fit(provider))]


def choices_from_job(options: Any) -> list[Choice]:
    """The choice a job's model pin makes (none without a model pin)."""
    if not isinstance(options, dict) or not isinstance(options.get("model"), str) or not options["model"].strip():
        return []
    provider = options.get("provider") if isinstance(options.get("provider"), str) else ""
    return [Choice("job.model", provider, options["model"].strip(), fit=_pinned_fit(provider))]


def choices_from_moa(preset: Any, before: Any = None) -> list[Choice]:
    """The local models a Mixture-of-Agents *preset* names (H634), without those that *before*,
    the saved one, has already. ``local``, ``local-deep`` and ``ollama`` alone name none: they
    are whatever the hub uses."""
    from .moa import _LOCAL_PREFIXES, _LOCAL_SPECS, _spec_is_local_only

    members = dict.fromkeys((*preset.proposers, preset.aggregator))
    held = {*before.proposers, before.aggregator} if before is not None else set()
    choices = []
    for spec in members:
        if spec in held or not _spec_is_local_only(spec) or spec.lower() in _LOCAL_SPECS:
            continue
        prefix = next((start for start in _LOCAL_PREFIXES if spec.lower().startswith(start)), "")
        # Only ``ollama:`` picks its server; the others run on the chosen one (moa.resolve_member_spec).
        fit = LocalFit("ollama" if prefix == "ollama:" else "")
        if model := spec[len(prefix):].strip():
            choices.append(Choice("moa.member", "local", model, fit=fit))
    return choices
