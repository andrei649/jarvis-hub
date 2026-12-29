"""One effort ladder for every wire, clamped to what each wire actually accepts.

Nerva's only "think harder" lever used to be swapping to a different *local*
model, which is coarse and cloud-blind. This module is the other lever: one
ordered ladder the rest of the system speaks, plus a per-model capability table
that decides, per request, three separate things:

  1. whether the wire has an effort vocabulary at all (if not: send nothing),
  2. which level of ours it accepts (clamped to the nearest **weaker** one —
     asking for more thinking than a wire offers must never silently buy more
     than its own default), and
  3. which parameters the wire *rejects* once thinking is in play — the reason
     this module removes ``temperature`` rather than only adding keys.

Point 3 is not hypothetical: Anthropic removed the sampling parameters on the
4.7 generation and later, so a request that carries ``temperature`` to
``claude-opus-5`` is a 400 whether or not anyone asked for effort. That is why
``apply_anthropic`` runs on every call, not only when an effort is configured.

Nothing here changes behaviour on a default install: with no effort requested
and a model whose wire accepts sampling, the payload comes out unchanged.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass, field, replace

# The ladder is deliberately wider than any single vendor's vocabulary: it is the
# language the *caller* speaks, and each wire's table narrows it. Ordered weakest
# to strongest; "none" means "do not think", "ultra" means "everything you have".
LADDER: tuple[str, ...] = (
    "none",
    "minimal",
    "low",
    "medium",
    "high",
    "xhigh",
    "max",
    "ultra",
)

_RANK = {level: index for index, level in enumerate(LADDER)}

# Spellings people (and other products) actually use for the same rungs.
_ALIASES: dict[str, str] = {
    "off": "none",
    "disabled": "none",
    "zero": "none",
    "min": "minimal",
    "lowest": "minimal",
    "med": "medium",
    "normal": "medium",
    "default": "medium",
    "x-high": "xhigh",
    "extra-high": "xhigh",
    "veryhigh": "xhigh",
    "very-high": "xhigh",
    "maximum": "max",
    "highest": "ultra",
    "ultra-high": "ultra",
}


def normalize(value: object) -> str | None:
    """Return a ladder level for *value*, or None when it names no rung.

    None is the "say nothing" answer: an empty setting, a typo, or a level this
    build has never heard of all mean *leave the request alone*, never guess.
    """
    if value is None:
        return None
    text = str(value).strip().lower().replace("_", "-").replace(" ", "-")
    if not text:
        return None
    if text in _RANK:
        return text
    return _ALIASES.get(text)


def rank(level: str) -> int:
    """Position of *level* on the ladder; raises for anything not on it."""
    try:
        return _RANK[level]
    except KeyError as exc:
        raise ValueError(f"unknown reasoning effort level: {level!r}") from exc


def clamp(level: str, supported: tuple[str, ...] | list[str]) -> str | None:
    """The strongest supported level that is no stronger than *level*.

    This is the nearest-**weaker** rule: a wire that tops out at ``high`` answers
    a request for ``max`` with ``high``, never the other way round. Returns None
    when the wire supports nothing weak enough (``resolve`` distinguishes this
    refusal from an unsupported vocabulary).
    """
    ceiling = rank(level)
    best: str | None = None
    for candidate in supported:
        candidate_rank = _RANK.get(candidate)
        if candidate_rank is None or candidate_rank > ceiling:
            continue
        if best is None or candidate_rank > _RANK[best]:
            best = candidate
    return best


class ReasoningEffortRefused(ValueError):
    """The requested ceiling cannot be expressed safely; never retry as default."""

    def __init__(self):
        super().__init__("Requested reasoning effort cannot be honored by this model; choose a supported level or model.")

    def reply(self) -> str:
        """The turn's answer. The refusal comes while the request is built, so no model was asked."""
        return ("⚠️ The model was not asked: it cannot keep to the reasoning effort you asked for. "
                "Choose another effort, or another model.")


def resolve(level: str, supported: tuple[str, ...] | list[str]) -> tuple[str | None, str]:
    """Nearest weaker rung, with an explicit refusal reason below the minimum.

    Transports must refuse below-minimum requests, never omit the parameter and
    silently restore a potentially stronger provider default.
    """
    if not supported:
        return None, "unsupported"
    exact = clamp(level, supported)
    if exact is not None:
        return exact, "exact" if exact == level else "clamped"
    return None, "below-minimum"


@dataclass(frozen=True, slots=True)
class WireCapability:
    """What one model family accepts — both what to add and what to remove."""

    # Levels this family's effort vocabulary accepts, weakest first. Empty means
    # the family has no effort parameter and none must ever be sent.
    efforts: tuple[str, ...] = ()
    # "adaptive"  → thinking: {"type": "adaptive"}
    # "budget"    → thinking: {"type": "enabled", "budget_tokens": N}
    # "none"      → construct no thinking block at all
    thinking: str = "none"
    # True when the family thinks unless told otherwise (Opus 5, Sonnet 5,
    # Fable 5). Only then does "none" have to be *said*; elsewhere omitting the
    # thinking block already means off.
    thinking_default_on: bool = False
    # Strongest effort at which the family accepts thinking: {"type": "disabled"}.
    # None means thinking cannot be turned off on this family at all.
    disable_max: str | None = None
    # False when temperature/top_p/top_k return a 400 on this family.
    accepts_sampling: bool = True
    # Product rungs for a budget-only wire; never an output_config.effort schema.
    # None uses the existing built-in budget map; () explicitly suppresses controls.
    budget_efforts: tuple[str, ...] | None = None

    @property
    def reasoning_levels(self) -> tuple[str, ...]:
        if self.thinking == "budget":
            return tuple(_BUDGETS) if self.budget_efforts is None else self.budget_efforts
        return self.efforts

    def strongest(self) -> str | None:
        if not self.efforts:
            return None
        return max(self.efforts, key=lambda level: _RANK.get(level, -1))


#: The family that has no opinion: send nothing, remove nothing.
UNSUPPORTED = WireCapability()

# ── Anthropic ────────────────────────────────────────────────────────────────
# Four generations with four different contracts. Patterns are matched against a
# normalized model id, longest pattern first, so "claude-opus-4-8" is decided
# before the "claude-opus-4" catch-all can claim it.

_FIVE_LEVELS = ("low", "medium", "high", "xhigh", "max")
_FOUR_SIX_LEVELS = ("low", "medium", "high", "max")
_FOUR_FIVE_LEVELS = ("low", "medium", "high")

# Opus 5 / Sonnet 5: full ladder, thinking on by default, sampling rejected, and
# thinking may only be disabled at effort "high" or lower.
_CAP_FIVE = WireCapability(
    efforts=_FIVE_LEVELS,
    thinking="adaptive",
    thinking_default_on=True,
    disable_max="high",
    accepts_sampling=False,
)
# Fable 5 / 5.1: same ladder, but thinking is always on — there is no off switch.
_CAP_FABLE = WireCapability(
    efforts=_FIVE_LEVELS,
    thinking="adaptive",
    thinking_default_on=True,
    disable_max=None,
    accepts_sampling=False,
)
# Opus 4.7 / 4.8: full ladder and adaptive thinking, but omitting the thinking
# block already means "off", so "none" needs no disable block. Sampling rejected.
_CAP_FOUR_SEVEN = WireCapability(
    efforts=_FIVE_LEVELS,
    thinking="adaptive",
    thinking_default_on=False,
    disable_max=None,
    accepts_sampling=False,
)
# Opus 4.6 / Sonnet 4.6: adaptive thinking arrived here, "xhigh" had not; still
# accepts sampling parameters.
_CAP_FOUR_SIX = WireCapability(
    efforts=_FOUR_SIX_LEVELS,
    thinking="adaptive",
    thinking_default_on=False,
    disable_max=None,
    accepts_sampling=True,
)
# Opus 4.5: the first model with an effort parameter, before adaptive thinking.
# Effort alone carries the request — this build sends no thinking block here,
# which is the conservative reading of a contract we have not verified on a wire.
_CAP_FOUR_FIVE = WireCapability(
    efforts=_FOUR_FIVE_LEVELS,
    thinking="none",
    accepts_sampling=True,
)
# Older thinking families: no effort wire field; existing product rungs map
# to a manual token budget through reasoning_levels, never output_config.effort.
_CAP_BUDGET = WireCapability(efforts=(), thinking="budget", accepts_sampling=True)

_ANTHROPIC_TABLE: tuple[tuple[str, WireCapability], ...] = (
    ("claude-fable-5", _CAP_FABLE),
    ("claude-mythos-5", _CAP_FABLE),
    ("claude-opus-5", _CAP_FIVE),
    ("claude-sonnet-5", _CAP_FIVE),
    ("claude-opus-4-8", _CAP_FOUR_SEVEN),
    ("claude-opus-4-7", _CAP_FOUR_SEVEN),
    ("claude-opus-4-6", _CAP_FOUR_SIX),
    ("claude-sonnet-4-6", _CAP_FOUR_SIX),
    ("claude-opus-4-5", _CAP_FOUR_FIVE),
    ("claude-sonnet-4-5", _CAP_BUDGET),
    ("claude-haiku-4-5", _CAP_BUDGET),
    ("claude-opus-4-1", _CAP_BUDGET),
    ("claude-opus-4", _CAP_BUDGET),
    ("claude-sonnet-4", _CAP_BUDGET),
    ("claude-3-7-sonnet", _CAP_BUDGET),
)

# Longest pattern first: prefix matching is only safe if the specific families
# get to answer before the generic ones.
_ANTHROPIC_PATTERNS: tuple[tuple[str, WireCapability], ...] = tuple(
    sorted(_ANTHROPIC_TABLE, key=lambda row: len(row[0]), reverse=True)
)

# How a ladder rung becomes a token budget on the families that only speak
# budgets. Anthropic's floor is 1024 and the budget must stay under max_tokens.
_MIN_BUDGET = 1024
_BUDGETS: dict[str, int] = {
    "minimal": 1024,
    "low": 2048,
    "medium": 4096,
    "high": 8192,
    "xhigh": 16384,
    "max": 24576,
    "ultra": 32768,
}


def _split_levels(raw: str) -> list[object]:
    """Split a human-written level list: commas and/or whitespace, either way."""

    return list(raw.replace(",", " ").split())


def _model_key(model: str) -> str:
    """Normalize a model id enough to match a family pattern against it."""
    return str(model or "").strip().lower().replace(".", "-").replace("_", "-")


def parse_overrides(raw: object) -> dict[str, tuple[str, ...]]:
    """Read the owner's per-model override map.

    Accepts a mapping or a JSON object string, ``{"model-prefix": ["low", ...]}``.
    An empty list is meaningful and is the point of the whole mechanism: it says
    "this model takes no effort key", which is how a family that starts
    rejecting the parameter gets silenced without a release.
    """
    if not raw:
        return {}
    data = raw
    if isinstance(raw, str):
        try:
            data = json.loads(raw)
        except (TypeError, ValueError):
            return {}
    if not isinstance(data, Mapping):
        return {}
    parsed: dict[str, tuple[str, ...]] = {}
    for key, value in data.items():
        pattern = _model_key(key)
        if not pattern:
            continue
        if isinstance(value, str):
            candidates: list[object] = _split_levels(value)
        elif isinstance(value, (list, tuple)):
            candidates = list(value)
        else:
            continue
        levels = tuple(
            level for level in (normalize(item) for item in candidates)
            if level is not None and level != "none"
        )
        parsed[pattern] = levels
    return parsed


def anthropic_capability(
    model: str, overrides: Mapping[str, tuple[str, ...]] | None = None
) -> WireCapability:
    """The capability record for an Anthropic model id.

    Unknown ids resolve to ``UNSUPPORTED`` on purpose: a model this build has
    never heard of gets exactly the request it would have got before this module
    existed. Silence is the only answer that cannot 400.
    """
    key = _model_key(model)
    base = UNSUPPORTED
    for pattern, capability in _ANTHROPIC_PATTERNS:
        if key.startswith(pattern) or pattern in key:
            base = capability
            break
    if not overrides:
        return base
    for pattern in sorted(overrides, key=len, reverse=True):
        if pattern and (key.startswith(pattern) or pattern in key):
            if base.thinking == "budget":
                return replace(base, budget_efforts=tuple(overrides[pattern]))
            return replace(base, efforts=tuple(overrides[pattern]))
    return base


@dataclass(frozen=True, slots=True)
class EffortPlan:
    """What one request should carry, decided before it is built."""

    effort: str | None = None
    thinking: dict | None = None
    drop_sampling: bool = False
    requested: str | None = None
    reason: str = "none"
    notes: tuple[str, ...] = field(default_factory=tuple)

    @property
    def changes_payload(self) -> bool:
        return bool(self.effort or self.thinking or self.drop_sampling)


def plan(
    capability: WireCapability,
    requested: str | None,
    *,
    max_tokens: int = 0,
) -> EffortPlan:
    """Turn a request for *requested* into the parameters this wire accepts.

    The three interesting outcomes: nothing asked (only the removals the wire
    demands survive), "none" asked (disable where supported, refuse where
    it cannot), and a level asked (clamped, with the matching thinking block).
    """
    drop = not capability.accepts_sampling
    if requested is None:
        # No effort asked for. The wire's own rejections still apply — that is
        # the 400 this row is named after, and it does not wait for a knob.
        return EffortPlan(drop_sampling=drop, reason="unset")

    if requested == "none":
        if capability.thinking == "adaptive" and capability.thinking_default_on:
            if capability.disable_max is not None:
                # Disabling is only accepted alongside a low enough effort, so the
                # two have to be decided together or the pair is a 400.
                effort, why = resolve(capability.disable_max, capability.efforts)
                if effort is None:
                    raise ReasoningEffortRefused()
                return EffortPlan(
                    effort=effort,
                    thinking={"type": "disabled"},
                    drop_sampling=drop,
                    requested=requested,
                    reason="disabled",
                    notes=(why,),
                )
            # A mandatory thinking mode cannot honor an explicit off request.
            raise ReasoningEffortRefused()
        # Everywhere else, omitting the thinking block already means off.
        return EffortPlan(drop_sampling=drop, requested=requested, reason="omitted")

    level, why = resolve(requested, capability.reasoning_levels)
    effort = None if capability.thinking == "budget" else level
    if why == "below-minimum":
        raise ReasoningEffortRefused()
    thinking: dict | None = None
    if capability.thinking == "adaptive":
        thinking = {"type": "adaptive"}
    elif capability.thinking == "budget":
        budget = _budget_for(level, max_tokens)
        if budget is not None:
            thinking = {"type": "enabled", "budget_tokens": budget}
            # A manual thinking budget and a custom temperature do not travel
            # together on these families; dropping it takes the wire default.
            drop = True
    if effort is None and thinking is None:
        return EffortPlan(drop_sampling=drop, requested=requested, reason="unsupported")
    return EffortPlan(
        effort=effort,
        thinking=thinking,
        drop_sampling=drop,
        requested=requested,
        # No effort field went out, but a thinking block did. Naming this
        # "budget" was wrong on the adaptive families, which never build one.
        reason=why if effort is not None else "thinking-only",
        notes=(why,),
    )


def _budget_for(level: str, max_tokens: int) -> int | None:
    """A thinking budget for *level* that fits under *max_tokens*, or None.

    None means "this answer has no room to think": a budget must be at least
    1024 tokens and strictly smaller than the answer budget, so a small
    ``max_tokens`` ends the conversation rather than buying a 400.
    """
    wanted = _BUDGETS.get(level)
    if wanted is None:
        return None
    ceiling = int(max_tokens or 0) - _MIN_BUDGET
    if ceiling < _MIN_BUDGET:
        return None
    return max(_MIN_BUDGET, min(wanted, ceiling))


_SAMPLING_KEYS = ("temperature", "top_p", "top_k")


def apply_anthropic(
    payload: dict,
    model: str,
    requested: object = None,
    *,
    overrides: Mapping[str, tuple[str, ...]] | None = None,
) -> EffortPlan:
    """Fit *payload* to what *model* accepts, in place. Returns the plan applied.

    Called on every Anthropic request, including the ones nobody asked to think
    harder about: the sampling removal is a property of the model, not of the
    knob.
    """
    capability = anthropic_capability(model, overrides)
    # H679 — the registry is the front door, the family table only the source
    # behind it. A declaration recorded off the hot path (a catalog probe, an
    # operator correction) therefore reaches the wire without a release, and a
    # model nobody has declared stays exactly as silent as it was.
    vocabulary = supported_reasoning_efforts("anthropic", model, overrides=overrides)
    if vocabulary == ():
        # Explicitly unsupported means NO reasoning parameters, not merely no
        # effort field. Preserve independent output formatting and model wire rules.
        payload.pop("thinking", None)
        output = payload.get("output_config")
        if isinstance(output, dict):
            output.pop("effort", None)
            if not output:
                payload.pop("output_config", None)
        if not capability.accepts_sampling:
            for key in _SAMPLING_KEYS:
                payload.pop(key, None)
        return EffortPlan(drop_sampling=not capability.accepts_sampling,
                          requested=normalize(requested), reason="unsupported")
    if vocabulary is not None and vocabulary != capability.reasoning_levels:
        capability = (replace(capability, budget_efforts=vocabulary)
                      if capability.thinking == "budget" else replace(capability, efforts=vocabulary))
    decided = plan(
        capability,
        normalize(requested),
        max_tokens=int(payload.get("max_tokens") or 0),
    )
    if decided.drop_sampling:
        for key in _SAMPLING_KEYS:
            payload.pop(key, None)
    if decided.thinking is not None:
        payload["thinking"] = dict(decided.thinking)
    if decided.effort is not None:
        output_config = payload.get("output_config")
        if isinstance(output_config, dict):
            output_config["effort"] = decided.effort
        else:
            payload["output_config"] = {"effort": decided.effort}
    return decided



# ── H679 — the tri-state reasoning-effort registry ───────────────────────────
#
# One question, asked per request, with three genuinely different answers:
#
#   None          undeclared. Nobody has told this build what the model takes,
#                 so the transport keeps whatever defaults it already had. This
#                 is also the answer while a live catalog is still cold — the
#                 hot path never blocks on I/O to find out.
#   ()            declared empty. Omit all reasoning parameters (including
#                 previously supplied reasoning controls on a known wire).
#   ("low", ...)  declared vocabulary, weakest first. Clamp into it.
#
# Collapsing the first two is the bug this row exists to prevent: "we do not
# know" and "it rejects the parameter" produce opposite request bodies, and only
# one of them is safe to guess. Nerva shipped exactly that collapse — every
# non-Anthropic profile carried an empty tuple meaning "undeclared".
#
# The registry governs product reasoning levels; WireCapability owns their wire
# representation. A budget-only family advertises its mapped product rungs while
# keeping its effort-field vocabulary empty. Explicit registry () overrides both.

_VOCAB_CACHE: dict[tuple[str, str], tuple[str, ...]] = {}


def _vocab_key(provider_id: object, model: object) -> tuple[str, str]:
    return (
        str(provider_id or "").strip().lower(),
        _model_key(model),
    )


def declare_reasoning_efforts(
    provider_id: str, model: str, efforts: object
) -> tuple[str, ...]:
    """Record what one model accepts, so the hot path can answer from cache.

    This is the write half of the contract: a catalog probe, an admin setting or
    a provider's own ``/models`` response calls it once, off the request path,
    and every later request reads the answer without waiting. Passing an empty
    iterable declares "no effort level at all", which is a real answer and not
    the same as never having called this.

    Levels that are not on the ladder are dropped rather than trusted — a
    vocabulary is only useful if ``clamp`` can rank every rung in it.
    """
    ordered = normalize_efforts(efforts)
    _VOCAB_CACHE[_vocab_key(provider_id, model)] = ordered
    return ordered


def normalize_efforts(efforts: object) -> tuple[str, ...]:
    """Normalize a vocabulary without publishing it to the process registry."""
    if isinstance(efforts, str):
        candidates: list[object] = _split_levels(efforts)
    elif isinstance(efforts, (list, tuple, set, frozenset)):
        candidates = list(efforts)
    else:
        candidates = []
    levels = tuple(
        level for level in (normalize(item) for item in candidates)
        if level is not None and level != "none"
    )
    ordered = tuple(rung for rung in LADDER if rung in levels)
    return ordered


def forget_reasoning_efforts(provider_id: str = "", model: str = "") -> None:
    """Drop declarations, so a refresh cannot be shadowed by a stale answer."""

    if not provider_id:
        _VOCAB_CACHE.clear()
        return
    wanted = str(provider_id).strip().lower()
    if model:
        _VOCAB_CACHE.pop(_vocab_key(provider_id, model), None)
        return
    for key in [key for key in _VOCAB_CACHE if key[0] == wanted]:
        del _VOCAB_CACHE[key]


def _builtin_vocab(
    provider_id: str,
    model: str,
    overrides: Mapping[str, tuple[str, ...]] | None = None,
) -> tuple[str, ...] | None:
    """The vocabulary this build knows synchronously, or None if it knows none.

    Anthropic is the one vendor whose families are pinned in-tree, so it answers
    without a catalog and is always warm. Everything else stays undeclared until
    something declares it — which is the honest answer, not a guess.
    """
    if provider_id != "anthropic":
        return None
    capability = anthropic_capability(model, overrides)
    if capability is UNSUPPORTED:
        # A model id this build has never seen. Undeclared, not "rejects".
        return None
    return capability.reasoning_levels


def supported_reasoning_efforts(
    provider_id: str,
    model: str,
    *,
    overrides: Mapping[str, tuple[str, ...]] | None = None,
) -> tuple[str, ...] | None:
    """The tri-state answer for one model. Never blocks; never guesses.

    Catalog declarations override built-ins/nonempty constructor vocabularies.
    An explicit empty constructor declaration is a no-controls boundary and wins
    over a nonempty catalog entry; a cached empty likewise suppresses controls.
    """
    configured = _builtin_vocab(str(provider_id or "").strip().lower(), model, overrides)
    # A constructor's explicit no-controls declaration cannot be widened by a
    # process catalog entry. Nonempty catalog corrections otherwise retain priority.
    if configured == ():
        return ()
    declared = _VOCAB_CACHE.get(_vocab_key(provider_id, model))
    if declared is not None:
        return declared
    return configured


def clamp_reasoning_effort(
    provider_id: str,
    model: str,
    level: object,
    *,
    overrides: Mapping[str, tuple[str, ...]] | None = None,
) -> tuple[str | None, str]:
    """``(effort_to_send, reason)`` for one model — the canonical clamp, once.

    ``reason`` is one of ``undeclared``, ``unsupported``, ``unreadable``,
    ``exact``, ``clamped`` or ``below-minimum`` (which requires local refusal). The two None-effort reasons are kept
    apart on purpose: ``undeclared`` means the transport should leave its own
    defaults alone, ``unsupported`` means the field must be omitted.

    Every caller goes through here rather than writing its own map. A hand-rolled
    ladder is what inverts — ``ultra`` quietly falling through to ``medium`` while
    ``xhigh`` maps to ``high`` — and an inverted ladder spends more on the cheap
    request and less on the expensive one, silently.
    """
    vocabulary = supported_reasoning_efforts(provider_id, model, overrides=overrides)
    return clamp_vocabulary(vocabulary, level)


def clamp_vocabulary(vocabulary: tuple[str, ...] | None, level: object) -> tuple[str | None, str]:
    """Canonical tri-state clamp shared by registry and owned snapshots."""
    if vocabulary is None:
        return None, "undeclared"
    if not vocabulary:
        return None, "unsupported"
    wanted = normalize(level)
    if wanted is None:
        return None, "unreadable"
    return resolve(wanted, vocabulary)


# ── H415 — LM Studio ─────────────────────────────────────────────────────────
#
# LM Studio publishes per model what its own switch accepts, in ``GET /api/v1/models``:
# ``capabilities.reasoning.allowed_options``, some of off, on, low, medium and high. Its
# OpenAI-compatible endpoint takes the choice as ``reasoning_effort``, spells off "none" and
# answers a level the model does not have with a 400. So the field is sent only for a model
# whose options were read, and only as one of them.

LMSTUDIO_EFFORT_FIELD = "reasoning_effort"
_LMSTUDIO_LEVELS = ("low", "medium", "high")
#: How "on" is asked for where a model has a switch and no levels.
_LMSTUDIO_ON = "medium"
_MAX_LMSTUDIO_MODELS = 512
_lmstudio_options: dict[str, dict[str, frozenset[str]]] = {}


def _server(base_url: object) -> str:
    return str(base_url or "").strip().rstrip("/").lower()


def declare_lmstudio_options(base_url: object, models: object) -> None:
    """Keep what one server's model list says about reasoning, in place of what it said before.

    *models* is the ``models`` list of ``GET /api/v1/models``. A model is known by its key and
    by the id of each loaded copy. A name that two rows describe differently is left out."""
    found: dict[str, frozenset[str] | None] = {}
    for row in (models if isinstance(models, list) else [])[:_MAX_LMSTUDIO_MODELS]:
        if not isinstance(row, Mapping):
            continue
        capabilities = row.get("capabilities")
        reasoning = capabilities.get("reasoning") if isinstance(capabilities, Mapping) else None
        allowed = reasoning.get("allowed_options") if isinstance(reasoning, Mapping) else None
        options = frozenset(word for word in (allowed if isinstance(allowed, list) else [])[:16]
                            if word in ("off", "on", *_LMSTUDIO_LEVELS))
        copies = row.get("loaded_instances")
        names = [row.get("key"), *(copy.get("id") for copy in (copies if isinstance(copies, list) else [])[:64]
                                   if isinstance(copy, Mapping))]
        for name in {name for name in names if isinstance(name, str) and name}:
            found[name] = options if found.get(name, options) == options else None
    _lmstudio_options[_server(base_url)] = {name: options for name, options in found.items() if options}


def forget_lmstudio_options(base_url: object = None, model: str | None = None) -> None:
    """Forget one model's options (the server refused one), one server's, or all of them."""
    if base_url is None:
        _lmstudio_options.clear()
    elif model is None:
        _lmstudio_options.pop(_server(base_url), None)
    else:
        _lmstudio_options.get(_server(base_url), {}).pop(model, None)


def lmstudio_effort(base_url: object, model: str, level: object) -> tuple[str | None, str]:
    """``(value to send, reason)`` for one LM Studio model, with the reasons of
    :func:`clamp_reasoning_effort`. A model with levels gets the strongest one that is not
    stronger than *level*. One with only a switch gets on for every level but ``none``."""
    options = _lmstudio_options.get(_server(base_url), {}).get(model)
    if not options:
        return None, "undeclared"
    wanted = normalize(level)
    if wanted is None:
        return None, "unreadable"
    if wanted == "none":
        return ("none", "exact") if "off" in options else (None, "below-minimum")
    levels = tuple(rung for rung in _LMSTUDIO_LEVELS if rung in options)
    if levels:
        return resolve(wanted, levels)
    return (_LMSTUDIO_ON, "clamped") if "on" in options else (None, "unsupported")


def vendor_efforts(vendor: str) -> tuple[str, ...]:
    """The union of levels one vendor can express, weakest first.

    This is what a provider profile advertises: not what a given model takes,
    which only ``anthropic_capability`` can answer, but the vocabulary the
    vendor's families draw from.
    """
    if str(vendor or "").strip().lower() != "anthropic":
        return ()
    union: set[str] = set()
    for _pattern, capability in _ANTHROPIC_TABLE:
        union.update(capability.reasoning_levels)
    return tuple(level for level in LADDER if level in union)


__all__ = [
    "LADDER",
    "ReasoningEffortRefused",
    "EffortPlan",
    "UNSUPPORTED",
    "WireCapability",
    "anthropic_capability",
    "apply_anthropic",
    "clamp",
    "clamp_reasoning_effort",
    "declare_lmstudio_options",
    "declare_reasoning_efforts",
    "forget_lmstudio_options",
    "forget_reasoning_efforts",
    "lmstudio_effort",
    "normalize",
    "parse_overrides",
    "plan",
    "rank",
    "resolve",
    "supported_reasoning_efforts",
    "vendor_efforts",
]
