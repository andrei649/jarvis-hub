"""H076 — ``/model`` and ``/reasoning``: the owner's runtime choices, made and read in chat.

``/model`` alone shows what is in force here: the model and where it runs, which layer chose
it, the effort, the personality, the channel's instructions and what the last reply used.
Both commands are the owner's. What they may choose is decided in :mod:`session_runtime`,
again on every turn; this module only records a choice and says what it means.
"""

from __future__ import annotations

import asyncio
import logging
import re
from typing import Any

from . import agent_overrides
from . import session_runtime as runtime

logger = logging.getLogger("jarvis.runtime_commands")

MODEL_USAGE = "[status | <provider>:<model> | <local model> | default | reset] [--once | --global]"
REASONING_USAGE = "[none|minimal|low|medium|high|xhigh|max|ultra | default | show | hide] [--once | --global]"

_SCOPE_WORDS = {"once": "your next message", "session": "this conversation",
                "global": "every conversation without a choice of its own"}
_NOT_SAVED = "The choice could not be saved; nothing changed."


def _parse(args: str) -> tuple[str, str]:
    """``(target, scope)``; raises :class:`~.session_runtime.RuntimeChoiceError`."""
    target, scopes = [], []
    for word in (args or "").split():
        if word in ("--once", "--global"):
            scopes.append(word[2:])
        elif word.startswith("--"):
            raise runtime.RuntimeChoiceError(f"Unknown option {word[:24]}; nothing changed.")
        else:
            target.append(word)
    if len(scopes) > 1:
        raise runtime.RuntimeChoiceError("Use either --once or --global; nothing changed.")
    if len(target) > 1:
        raise runtime.RuntimeChoiceError("One choice at a time; nothing changed.")
    return (target[0] if target else ""), (scopes[0] if scopes else "session")


def _session(ctx: Any) -> str:
    return str(getattr(ctx.orch, "session_id", None) or "default")


def _peek(ctx: Any):
    return runtime.peek(ctx.orch, channel=ctx.principal.channel, chat=ctx.principal.chat,
                        thread=getattr(ctx.principal, "thread", None), session=_session(ctx))


async def _local_models() -> tuple[list[tuple[str, str]], set[str]]:
    """``([(provider, model)], online providers)`` as the running hub's own inventory sees them now."""
    from .llm.local_model_inventory import get_local_model_inventory

    listing = await get_local_model_inventory(force_refresh=True)
    rows = [(str(row.get("provider")), str(row.get("id"))) for row in listing.get("models") or []
            if row.get("provider") in runtime.LOCAL_PROVIDERS and row.get("available") is not False]
    return rows, {str(p.get("name")) for p in listing.get("providers") or [] if p.get("online")}


async def _other_name(prefix: str, rest: str, compatible: str, target: str) -> bool:
    """Whether "glm:glm-5.2" is the hub's cloud provider under another name (H359). A local model
    may be written the same way ("glm:9b"), so the catalog has to know the model there."""
    from .llm import model_catalog
    from .llm.catalog_identity import provider_id

    if provider_id(prefix) != compatible:
        return False
    try:
        known = model_catalog.about(compatible, model_catalog.choice(compatible, rest)) is not None
    except model_catalog.AmbiguousModel:
        known = True
    return known and all(model != target for _server, model in (await _local_models())[0])


async def _away_problem(orch: Any, provider: str, name: str, scope: str) -> str | None:
    """Why a model that Ollama passes on to its own cloud cannot be chosen, or None. It is listed
    by the server on this machine, and the text leaves this machine all the same."""
    from .env_config import env_flag
    from .llm.local_model_inventory import get_local_model_inventory

    listing = await get_local_model_inventory()          # just read by _local_models
    if not any(row.get("cloud") and (row.get("provider"), row.get("id")) == (provider, name)
               for row in listing.get("models") or []):
        return None
    said = f"Ollama runs {name} in its own cloud, not on this machine"
    if env_flag("JARVIS_STRICT_LOCAL", False):
        return f"{said}, and this hub is strictly local (JARVIS_STRICT_LOCAL)"
    if runtime._setting(orch, runtime.CLOUD_SETTING, False) is not True:
        return f"{said}, and the admin setting {runtime.CLOUD_SETTING} is off"
    return f"{said}, and a hub-wide choice is always a local model" if scope == "global" else None


async def choose_committee(orch: Any, name: str, scope: str = "message") -> dict[str, str]:
    """H375: the Mixture-of-Agents preset *name* as a model choice, checked as any other is."""
    from .llm import moa
    from .llm.selection_guards import UnsafeLocalModel, choices_from_moa, refuse_unsafe_local

    presets = {p.name: p for p in await asyncio.to_thread(moa.list_presets)}
    if name not in presets:
        known = ", ".join(presets) or "none; make one in Admin → MoA Committees or with `nerva moa set`"
        raise runtime.RuntimeChoiceError(
            f"There is no Mixture-of-Agents preset named {name[:64] or '(nothing)'}. Saved: {known}. Nothing changed.")
    if scope == "global":
        raise runtime.RuntimeChoiceError(
            f"A preset for every conversation is set with `nerva moa activate {name}` or in Admin → MoA "
            "Committees. Nothing changed.")
    allowed = runtime._setting(orch, runtime.CLOUD_SETTING, False) is True
    problem = runtime.committee_problem(getattr(orch, "llm_router", None), name, allowed=allowed)
    if problem:
        raise runtime.RuntimeChoiceError(f"Not set: {problem}. Nothing changed.")
    try:
        await asyncio.to_thread(lambda: refuse_unsafe_local(choices_from_moa(presets[name])))
    except UnsafeLocalModel as exc:
        raise runtime.RuntimeChoiceError(f"{str(exc).rstrip('.')}. Nothing changed.") from None
    return {"provider": runtime.COMMITTEE, "model": name}


async def choose_model(orch: Any, target: str, scope: str, *, command: str = "/model ",
                       named: str = "") -> dict[str, str]:
    """The provider and model *target* names, checked against what this hub can use now.
    *command* is how the caller's own surface is told a name. With *named*, the provider was
    given apart and *target* is the model alone."""
    prefix, separator, rest = target.partition(":")
    router = getattr(orch, "llm_router", None)
    compatible = str(getattr(router, "_compatible_provider_id", "") or "")
    provider = runtime.PROVIDER_ALIASES.get(prefix.lower()) if separator else None
    if provider is None and separator and compatible and (
            prefix.lower() == compatible or await _other_name(prefix, rest, compatible, target)):
        provider = compatible
    provider = named or provider
    if provider == runtime.COMMITTEE or not named and separator and prefix.lower() == runtime.COMMITTEE:
        return await choose_committee(orch, rest if prefix.lower() == runtime.COMMITTEE else target, scope)
    name = rest if provider and not named else target
    if not runtime._MODEL_RE.fullmatch(name):
        raise runtime.RuntimeChoiceError("That is not a model name; nothing changed.")
    if provider is None or provider in runtime.LOCAL_PROVIDERS:
        rows, online = await _local_models()
        hosts = sorted({p for p, model in rows if model == name and provider in (None, p)})
        if len(hosts) > 1:
            raise runtime.RuntimeChoiceError(
                f"{name} is on more than one server. Say which: "
                + " or ".join(f"{command}{host}:{name}" for host in hosts) + ". Nothing changed.")
        if not hosts:
            if provider and provider not in online:
                raise runtime.RuntimeChoiceError(
                    f"{runtime.PROVIDER_LABELS[provider]} is not running, so its models cannot be "
                    "checked. Start it and try again; nothing changed.")
            where = f"on {runtime.PROVIDER_LABELS[provider]}" if provider else "on this hub's local servers"
            known = ", ".join(f"{p}:{model}" for p, model in rows[:8]) or "none"
            raise runtime.RuntimeChoiceError(
                f"There is no model named {name[:80]} {where}. Installed: {known}. A cloud model is "
                "named with its provider, as in gemini:<model>. Nothing changed.")
        if problem := await _away_problem(orch, hosts[0], name, scope):
            raise runtime.RuntimeChoiceError(f"{problem}; nothing changed.")
        from .llm import local_fitness

        unsafe = await local_fitness.refusal(hosts[0], name)       # H634
        if unsafe is not None:
            raise runtime.RuntimeChoiceError(f"{local_fitness.refusal_text(name, unsafe)} Nothing changed.")
        return {"provider": hosts[0], "model": name}
    if scope == "global":
        raise runtime.RuntimeChoiceError(
            "A hub-wide choice is always a local model. What may go to the cloud for every "
            "conversation is the admin setting llm.cloud_fallback; nothing changed.")
    if provider == "gemini" and "/" in name.removeprefix("google/"):
        raise runtime.RuntimeChoiceError("Gemini does not serve that model; nothing changed.")
    from .llm import model_catalog

    try:                                                    # H359: "opus", "Claude Opus 5.5"
        if provider != runtime.PORTAL and (provider, name) != (compatible, getattr(router, "_compatible_model", "")):     # that one is an ID
            name = model_catalog.choice(provider, name)
    except model_catalog.AmbiguousModel as exc:
        raise runtime.RuntimeChoiceError(f"{exc}. Nothing changed.") from None
    allowed = runtime._setting(orch, runtime.CLOUD_SETTING, False) is True
    problem = runtime.cloud_problem(router, provider, name, allowed=allowed)
    if problem:
        raise runtime.RuntimeChoiceError(f"Not set: {problem}. Nothing changed.")
    return {"provider": provider, "model": name}


def asks_a_model(orch: Any, text: str) -> bool:
    """Whether a model sent with this message can answer it. A command that only shows or controls
    something asks none, and one that is down must not stop ``/stop``; ``/btw`` is answered by the
    hub's own local model whatever was chosen."""
    from .commands import ALIASES, CommandRegistry
    from .held_input import waits
    from .quick_commands import alias_target

    parsed = CommandRegistry.parse(text)
    if parsed is not None:
        name = ALIASES.get(parsed[0], parsed[0])
        if (alias_target(name) or name) == "retry":
            return True
    return waits(orch, text)


def _provider_named(router: Any, name: str) -> str:
    from .llm.catalog_identity import provider_id
    from .llm.providers import get_profile

    asked = name.strip().lower()
    if asked == runtime.COMMITTEE:
        return asked
    provider = runtime.PROVIDER_ALIASES.get(asked, asked)
    compatible = str(getattr(router, "_compatible_provider_id", "") or "")
    if provider != compatible and provider not in runtime.PROVIDER_LABELS:
        provider = provider_id(provider) or provider            # H359: "glm", "open-router"
    if provider in runtime.PROVIDER_LABELS or provider == compatible:
        return provider
    try:
        label = get_profile(provider).display_name
    except KeyError:
        known = ", ".join([*runtime.PROVIDER_LABELS, *([compatible] if compatible else [])])
        raise runtime.RuntimeChoiceError(f"There is no provider named {name[:80]} here. Use one of: {known}.") from None
    raise runtime.RuntimeChoiceError(f"{label} is not this hub's cloud provider. Choose it under Integrations first.")


def _own_model_of(router: Any, provider: str) -> str:
    """The model the hub itself uses at *provider* now, or ""."""
    from .llm.hybrid_router import LocalBackendUnavailableError

    if provider == "ollama" and getattr(router, "_backend_name", "") != "ollama":
        try:
            return str(router.ollama_default_model() or "")
        except (AttributeError, LocalBackendUnavailableError):
            return ""
    if provider == runtime.PORTAL:
        from .llm.nous_portal import chosen

        return (chosen() or {}).get("id", "")
    slot = {"gemini": "_gemini_model", "anthropic": "_claude_model"}.get(provider, "_compatible_model")
    if provider in runtime.LOCAL_PROVIDERS:
        slot = "_local_model" if getattr(router, "_backend_name", "") == provider else ""
    return str(getattr(router, slot, "") or "") if slot else ""


async def choose_for_message(orch: Any, model: str | None, provider: str | None, agent: str) -> dict[str, str]:
    """H364: the model one message asks for, checked before anything of it is kept or sent.

    It selects among the routes ``/model`` may select, under the same rules; nothing is saved.
    :class:`~.session_runtime.RuntimeChoiceError` says why it cannot be used."""
    from .llm.howard_model import cloud_name
    from .llm.hybrid_router import LOCAL_ONLY_AGENTS, POLICY_LOCAL, HybridRouter

    router = getattr(orch, "llm_router", None)
    try:
        if not isinstance(router, HybridRouter):
            raise runtime.RuntimeChoiceError("This hub's model router cannot take a chosen model.")
        named = _provider_named(router, provider) if provider else ""
        wanted = model or _own_model_of(router, named)
        if not wanted:
            raise runtime.RuntimeChoiceError(
                f"Nerva uses no model at {runtime.PROVIDER_LABELS.get(named, named)} now, so name one.")
        choice = await choose_model(orch, wanted, "message", command="", named=named)
        label = f"{choice['provider']}:{choice['model']}"
        if agent == "howard" and label != f"ollama:{router.get_howard_model()}":
            raise runtime.RuntimeChoiceError("howard always works with his own local model "
                                             f"(ollama:{router.get_howard_model()}), so {label} cannot answer for him.")
        if (not runtime.stays_local(**choice) or cloud_name(choice["model"])) and (
                agent in LOCAL_ONLY_AGENTS or router.get_agent_policy(agent) == POLICY_LOCAL):
            raise runtime.RuntimeChoiceError(f"{agent} answers only on this machine, so {label} cannot answer for it.")
    except runtime.RuntimeChoiceError as exc:
        # The checks speak of a saved choice; here a message was not sent.
        said = re.sub(r"[;.]?\s*nothing changed\.?$", "", str(exc), flags=re.IGNORECASE)
        said = said.replace("Not set: ", "The model cannot be used: ", 1).rstrip(".")
        raise runtime.RuntimeChoiceError(f"{said}. Nothing was sent.") from None
    return choice


async def message_models(orch: Any) -> dict[str, Any]:
    """H364: what the composer offers for one message: this hub's local models, and each cloud
    provider that is set up, with why it cannot be used now. No provider is contacted."""
    from .llm.fallback_settings import fixed_models
    from .llm.local_model_inventory import get_local_model_inventory
    from .llm.model_facts import facts
    from .llm.providers import get_profile

    router = getattr(orch, "llm_router", None)
    listing = await get_local_model_inventory()
    local = [{"provider": row["provider"], "model": row["id"], "about": row.get("details") or {}}
             for row in listing.get("models") or []
             if row.get("provider") in runtime.LOCAL_PROVIDERS and row.get("available") is not False
             and not row.get("cloud") and not row.get("embedding")]     # neither answers here
    allowed = runtime._setting(orch, runtime.CLOUD_SETTING, False) is True
    cloud = []
    for provider, slot, chosen in (("gemini", "_gemini_backend", "_gemini_model"),
                                   ("anthropic", "_claude_backend", "_claude_model"),
                                   (str(getattr(router, "_compatible_provider_id", "") or ""),
                                    "_compatible_backend", "_compatible_model")):
        if not provider or getattr(router, slot, None) is None:
            continue
        current = str(getattr(router, chosen, "") or "")
        try:
            profile = get_profile(provider)
            name, offered = profile.display_name, fixed_models(provider) or profile.fallback_models
        except KeyError:                                    # the owner's own endpoint
            name, offered = runtime.PROVIDER_LABELS.get(provider, provider), ()
        # Any other compatible provider answers with the one model it is set up for.
        models = [current, *(offered if provider in ("gemini", "anthropic", "openrouter") else ())]
        problem = runtime.cloud_problem(router, provider, current, allowed=allowed)
        cloud.append({"provider": provider, "name": name, "problem": problem or "", "models": [
            {"model": model, "about": facts(provider, model)} for model in dict.fromkeys(filter(None, models))]})
    from .llm import nous_portal

    if (portal := await asyncio.to_thread(nous_portal.chosen)) is not None:             # H385
        cloud.append({"provider": runtime.PORTAL, "name": runtime.PROVIDER_LABELS[runtime.PORTAL],
                      "problem": runtime.cloud_problem(router, runtime.PORTAL, portal["id"], allowed=allowed) or "",
                      "models": [{"model": portal["id"], "about": facts(runtime.PORTAL, portal["id"])}]})
    return {"local": local, "cloud": cloud, "committees": await _committees(router, allowed)}


async def _committees(router: Any, allowed: bool) -> list[dict[str, Any]]:
    from .llm.moa import list_presets

    return [{"provider": runtime.COMMITTEE, "model": p.name, "about": p.description, "local": p.is_pure_local,
             "members": [*p.proposers, p.aggregator],
             "problem": runtime.committee_problem(router, p.name, allowed=allowed) or ""}
            for p in await asyncio.to_thread(list_presets)]


async def model_command(ctx: Any) -> str:
    store = runtime.default_store()
    try:
        target, scope = _parse(ctx.args)
        if not target or target.lower() in ("status", "show"):
            if scope != "session":
                return f"Usage: /model {MODEL_USAGE}"
            report = await effective_report(ctx)
            if not target:                                  # H106: a chat with buttons gets the list to tap
                from .channels.model_picker import offer

                report = "\n\n".join(filter(None, (report, await offer(ctx))))
            return report
        if target.lower() in ("default", "reset", "clear"):
            return _forget_model(ctx, store, target.lower(), scope)
        if store.unreadable:
            raise runtime.RuntimeChoiceError(runtime.UNREADABLE)
        return await use_model(ctx, await choose_model(ctx.orch, target, scope), scope)
    except runtime.RuntimeChoiceError as exc:
        return str(exc)
    except OSError:
        logger.warning("/model could not save the choice", exc_info=True)
        return _NOT_SAVED


async def use_model(ctx: Any, choice: dict[str, str], scope: str) -> str:
    """Save *choice*, already checked by :func:`choose_model`, and say what it means. Raises
    :class:`~.session_runtime.RuntimeChoiceError` or ``OSError`` when nothing was saved."""
    was = await _reads(ctx)
    runtime.default_store().update(scope, _session(ctx), model=choice)
    label = f"{choice['provider']}:{choice['model']}"
    if choice["provider"] == runtime.COMMITTEE:
        where = await _committee_words(choice["model"])
    elif choice["provider"] in runtime.LOCAL_PROVIDERS:
        where = "It runs on the server this hub calls local; if that server is down, the message is refused, not sent elsewhere."
    else:
        where = (f"Your messages here now leave this machine for {runtime.PROVIDER_LABELS.get(choice['provider'], choice['provider'])}. "
                 "Agents that only work locally (frigga, ultron, howard) still answer locally."
                 + _price_words(choice))
    from .context_engines import switch_warning

    smaller = await switch_warning(ctx.orch, _session(ctx), was, await _reads(ctx)) if was else ""      # H434
    return (f"{label} now answers {_SCOPE_WORDS[scope]}. {where} /model default undoes it."
            + smaller + _still_next(ctx, scope, "model"))


def back_to_routing(ctx: Any) -> str:
    """``/model default``: this conversation has no model of its own any more."""
    return _forget_model(ctx, runtime.default_store(), "default", "session")


def cloud_models(orch: Any, choice: dict[str, str]) -> list[tuple[str, str]]:
    """``(provider, model)`` of each model off this machine that a cloud *choice* asks: itself, or
    the cloud members of a preset."""
    if choice["provider"] != runtime.COMMITTEE:
        return [(choice["provider"], choice["model"])]
    from .llm.moa import _spec_is_local_only, get_preset

    preset = get_preset(choice["model"])
    members = (*preset.proposers, preset.aggregator) if preset is not None else ()
    return list(dict.fromkeys(runtime.cloud_member(getattr(orch, "llm_router", None), spec)
                              for spec in members if not _spec_is_local_only(spec)))


async def leaves_words(choice: dict[str, str], models: list[tuple[str, str]]) -> str:
    """What a choice that sends messages off this machine to *models* does, and what each of them
    costs, before it is made."""
    if choice["provider"] == runtime.COMMITTEE:
        return "\n".join([await _committee_words(choice["model"]), *(
            f"{provider}:{model}:{_price_words({'provider': provider, 'model': model})}" for provider, model in models)])
    return ("Your messages in this conversation would leave this machine for "
            f"{runtime.PROVIDER_LABELS.get(choice['provider'], choice['provider'])}." + _price_words(choice))


async def _committee_words(name: str) -> str:
    from .llm.moa import get_preset

    preset = await asyncio.to_thread(get_preset, name)
    if preset is None:
        return ""
    members = [*preset.proposers, preset.aggregator]
    where = ("all on this hub's own servers" if preset.is_pure_local else
             "and your messages here leave this machine for its cloud members")
    return (f"Each message is sent to {len(members)} models, {where}: {', '.join(preset.proposers)} advise and "
            f"{preset.aggregator} writes the reply. Each of them costs what it costs alone.")


def _price_words(choice: dict[str, str]) -> str:
    """H377: what the model costs, said where it is chosen."""
    from .llm.model_facts import facts

    cost = facts(choice["provider"], choice["model"]) or {}
    if cost.get("input_usd") is None:
        return " Nerva has no price for it."
    dearer = "".join(f"; above {row['above_tokens']:,} tokens ${row['input_usd']:g} in, ${row['output_usd']:g} out"
                     for row in cost.get("long_prices") or ())
    return (f" List price ${cost['input_usd']:g} in, ${cost['output_usd']:g} out per million tokens{dearer} "
            f"(checked {cost['price_checked']}).")


async def _reads(ctx: Any) -> Any:
    """How many tokens the model of the next message here reads at once (``Capacity`` or None)."""
    from .context_engines import reads

    with _peek(ctx):
        return await reads(ctx.orch)


def _still_next(ctx: Any, scope: str, field: str) -> str:
    """The next-message choice that still comes before the one just made, or ""."""
    once = runtime.default_store().get("once", _session(ctx)).get(field) if scope != "once" else None
    if not once:
        return ""
    name = f"{once['provider']}:{once['model']}" if isinstance(once, dict) else once
    return f" Your next message still runs with {name}, set with --once."


def _forget_model(ctx: Any, store: runtime.RuntimeChoiceStore, word: str, scope: str) -> str:
    if store.unreadable:
        if word != "reset":
            raise runtime.RuntimeChoiceError(runtime.UNREADABLE)
        kept = store.start_over()
        return ("Started a new file of model choices" + (f"; the damaged one is kept as {kept}" if kept else "")
                + ". Conversations that were set to a model follow Nerva's own routing again: set "
                  "them with /model.")
    if scope == "global":
        store.update("global", None, model=None)
        return "The hub-wide model choice is cleared."
    if scope == "session":
        store.update("session", _session(ctx), model=None)
    store.update("once", _session(ctx), model=None)
    if scope == "once":
        return "Your next message has no model of its own any more."
    with _peek(ctx):
        choice = runtime.choice_for(getattr(ctx.orch, "llm_router", None), "jarvis")
        now = (f"{choice.label} ({runtime.SOURCES[choice.model_source]})" if choice
               else "Nerva's own routing")
    return f"This conversation's model choice is cleared; it follows {now}."


async def reasoning_command(ctx: Any) -> str:
    from .llm.reasoning_effort import LADDER

    store = runtime.default_store()
    try:
        target, scope = _parse(ctx.args)
        word = target.lower()
        if not word:
            with _peek(ctx) as frame:
                return f"{_effort_line(frame)}\n{_thinking_line(frame)}\nUsage: /reasoning {REASONING_USAGE}"
        if word in ("show", "hide"):
            if scope != "session":
                raise runtime.RuntimeChoiceError(
                    "Showing the thinking is set for a conversation; nothing changed.")
            store.update("session", _session(ctx), show_thinking=True if word == "show" else None)
            if word == "hide":
                return "The model's thinking is no longer shown here."
            return ("The model's thinking is shown beside its replies here, to you only and never in a "
                    "group. It is not part of the conversation. The desktop lists it among the "
                    "steps of each reply, shown or not. LM Studio, Ollama, Anthropic and servers that speak "
                    "OpenAI's format return it when the model thinks; Gemini's is not shown.")
        if word in ("default", "reset"):
            store.update(scope, _session(ctx), reasoning=None)
            return f"The reasoning effort is cleared for {_SCOPE_WORDS[scope]}."
        if word not in LADDER:
            raise runtime.RuntimeChoiceError(
                f"Reasoning is one of: {', '.join(LADDER)}, default. Nothing changed.")
        store.update(scope, _session(ctx), reasoning=word)
    except runtime.RuntimeChoiceError as exc:
        return str(exc)
    except OSError:
        logger.warning("/reasoning could not save the choice", exc_info=True)
        return _NOT_SAVED
    return (f"Reasoning effort is {word} for {_SCOPE_WORDS[scope]}. A cloud model gets the closest "
            "level it accepts that is not stronger, and so does a model in LM Studio that lists its "
            "levels. Ollama takes only none (no thinking), when the model can switch thinking off." + _still_next(ctx, scope, "reasoning"))


# ── what is in force ─────────────────────────────────────────────────────────


def _effort_line(frame: runtime.TurnRuntime) -> str:
    if frame.reasoning is None:
        return "Reasoning effort: the model's own default"
    return f"Reasoning effort: {frame.reasoning} ({runtime.SOURCES[frame.reasoning_source]})"


def _thinking_line(frame: runtime.TurnRuntime) -> str:
    return f"Thinking: {'shown beside the reply' if frame.show_thinking else 'hidden'} (/reasoning show or hide)"


def effective(orch: Any, frame: runtime.TurnRuntime, *, session: object, agent: str = "jarvis") -> dict[str, Any]:
    """What the next message would run with, as data: the inspector and ``/model`` read it.
    Nothing is sent and no choice is used up."""
    from .cognition import personality_presets as presets
    from .llm.hybrid_router import LocalBackendUnavailableError

    choice = runtime.choice_for(getattr(orch, "llm_router", None), agent)   # H260: the agent's own too
    out: dict[str, Any] = {"agent": agent, "source": choice.model_source if choice else "policy",
                           "chosen": choice.label if choice else None,
                           "model": None, "route": None, "leaves_machine": None, "problem": None}
    try:
        _backend, model, route = orch.llm_router.preview_backend(agent, "")
        out.update(model=model, route=route,
                   leaves_machine=not route.startswith(("local", "ollama")))
    except LocalBackendUnavailableError as exc:
        out["problem"] = exc.public_reply
    except Exception:  # noqa: BLE001 — a router with nothing set up says why in its own words
        logger.debug("no route could be previewed", exc_info=True)
        out["problem"] = "No model is available for this agent."
    style = presets.overlay_block(session)
    name, source = presets.in_force(session)
    out.update(reasoning=frame.reasoning, reasoning_source=frame.reasoning_source,
               show_thinking=frame.show_thinking, personality=name if style else None,
               personality_source=source,
               personality_problem=(presets.not_applied(name) if name and not style else "") or None,
               channel_instructions=bool(runtime.instructions_block()),
               message_timestamps=frame.stamps, one_turn=sorted(frame.pending))
    return out


def chosen_here(orch: Any, who: Any, channel: str) -> str:
    """The sentence after "I am running …" in a conversation that is set to a model, else ""."""
    with runtime.peek(orch, channel=channel, chat=who.chat, thread=who.thread,
                      session=getattr(orch, "session_id", None)):
        choice = runtime.choice_for(getattr(orch, "llm_router", None), "jarvis")
    return f" Your messages here are answered by {choice.label} ({runtime.SOURCES[choice.model_source]})." if choice else ""


async def _last_usage(orch: Any, session: str) -> str:
    """What the last answered message here used, from the reply's own stored receipt."""
    memory = getattr(orch, "memory", None)
    if memory is None:
        return ""
    for turn in reversed(await memory.get_history(session)):
        if turn.get("role") != "assistant" or turn.get("agent_id") == "commands":
            continue
        calls = turn.get("model_calls") or []
        if not calls:
            return "Last reply here: no model receipt was kept for it"
        used = ", ".join(sorted({f"{c['model']} on {runtime.PROVIDER_LABELS.get(c['provider'], c['provider'])}" for c in calls}))
        usage = turn.get("reply_usage") or {}
        counts = [f"{usage[key]:,} {word} tokens" for key, word in
                  (("input_tokens", "input"), ("output_tokens", "output")) if type(usage.get(key)) is int]
        return f"Last reply here used: {used}" + (f", {' and '.join(counts)}" if counts else "")
    return ""


async def effective_report(ctx: Any) -> str:
    orch, session = ctx.orch, _session(ctx)
    with _peek(ctx) as frame:
        state = effective(orch, frame, session=session)
        lines = []
        if state["problem"]:
            lines.append(f"Next message here: {state['problem']}")
        else:
            place = "leaves this machine" if state["leaves_machine"] else "local server"
            lines.append(f"Next message here: {state['model']} — route {state['route']}, {place}; "
                         f"{runtime.SOURCES[state['source']]}")
            if not frame.model:
                lines.append("A long message, or another agent, may be routed differently.")
            elif frame.provider == runtime.COMMITTEE:
                lines.append(await _committee_words(frame.model))
            elif frame.local:
                lines.append("howard always works with his own local model.")
            else:
                lines.append("frigga, ultron and howard work on this machine only: a reply one of "
                             "them takes part in is written by a local model.")
        lines += agent_overrides.summary(orch, frame.channel)   # H260
        if frame.pending:
            lines.append(f"Set for the next message only: {', '.join(sorted(frame.pending))}")
        lines += [_effort_line(frame), _thinking_line(frame),
                  f"Personality: {state['personality'] or 'none'}"
                  + (f", {state['personality_problem']}" if state["personality_problem"] else "")
                  + (f" ({runtime.SOURCES[state['personality_source']]})"
                     if state["personality_source"] != "policy" else ""),
                  "Channel instructions: " + (f"set for {frame.channel}" if state["channel_instructions"] else "none"),
                  f"Message times in the model's context: {'on' if frame.stamps else 'off'}"]
        if frame.hold:
            lines.insert(0, frame.hold)
        router = getattr(orch, "llm_router", None)
        lines.append(f"Cloud models by /model: {'allowed' if frame.cloud_allowed else 'not allowed'} "
                     f"({runtime.CLOUD_SETTING}); cloud fallback: "
                     f"{getattr(router, '_cloud_fallback_mode', 'unknown')}")
        if state["leaves_machine"] and frame.channel == "web":
            lines.append("Earlier messages of this chat go to the cloud model only for a message where you allow it.")
    lines.append(await _last_usage(orch, session))
    lines.append(f"Usage: /model {MODEL_USAGE}")
    return "\n".join(line for line in lines if line)
