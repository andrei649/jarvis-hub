"""Task-aware, strict-local text generation for unattended auxiliary work.

One rail for every side task (H414, Hermes' ``auxiliary_client``): the fixed tasks in
``_TASKS`` and the open-ended ``run_oneshot`` all resolve the same way — the router's
fail-closed local backend, a task-scoped model override, the job-pin exclusion, the
auxiliary data-handling scope (an inherited owner principal cannot authorize the
unattended call) and the model usage scope that attributes the spend to the ambient
turn without threading a session id through the caller. Every call is stateless: no
history goes in unless the caller puts it in the prompt, and nothing here writes a turn.
"""

from __future__ import annotations

import asyncio
import copy
import json
import re
import threading
import time
from collections.abc import Awaitable, Callable, Mapping
from pathlib import Path
from types import MappingProxyType

from agents.core.env_config import env_str

from . import auxiliary_chain
from .auxiliary_recovery import (
    auxiliary_temperature_recovery_scope,
    may_omit_rejected_output_cap,
)
from .base import THINKING_EXHAUSTED_REPLY, LMStudioBackend, OllamaBackend, is_auto_max_tokens
from .data_handling import auxiliary_request_scope
from .job_selection import SelectionError, current_selection
from .model_config import DEFAULT_AGENT_MODEL, DEFAULT_LOCAL_MODEL


class AuxiliaryConfigError(ValueError):
    """An auxiliary task or explicit model override is invalid."""


class AuxiliaryBackendFailure(RuntimeError):
    """The local backend answered a one-shot with its fixed failure text (*reply*), not an answer."""

    def __init__(self, message: str, reply: str = ""):
        super().__init__(message)
        self.reply = reply


class TaskServerUnavailable(RuntimeError):
    """The local server the owner chose for this task cannot be used; no other one is asked."""

    def __init__(self, provider: str, place: str, why: str):
        super().__init__(why)
        self.provider, self.place = provider, place


#: H261: the local servers a task can be sent to by name, whichever of them serves the chat.
TASK_SERVERS: Mapping[str, str] = MappingProxyType({"lm-studio": "LM Studio", "ollama": "Ollama"})

_TASKS: Mapping[str, tuple[str, str, bool]] = MappingProxyType({
    "session_title": ("JARVIS_AUX_SESSION_TITLE_MODEL", DEFAULT_LOCAL_MODEL, True),
    "query_rewrite": ("JARVIS_AUX_QUERY_REWRITE_MODEL", DEFAULT_LOCAL_MODEL, True),
    "review": ("JARVIS_AUX_REVIEW_MODEL", DEFAULT_AGENT_MODEL, True),
    "compression": ("JARVIS_AUX_COMPRESSION_MODEL", DEFAULT_LOCAL_MODEL, True),
    "acquisition_capability": ("JARVIS_AUX_ACQUISITION_CAPABILITY_MODEL", "local", False),
    "acquisition_draft": ("JARVIS_AUX_ACQUISITION_DRAFT_MODEL", "local", False),
    "soul_description": ("JARVIS_AUX_SOUL_DESCRIPTION_MODEL", DEFAULT_LOCAL_MODEL, True),
    # H414: the open-ended stateless call (``run_oneshot``). Same rail, its own override.
    "oneshot": ("JARVIS_AUX_ONESHOT_MODEL", DEFAULT_LOCAL_MODEL, True),
})


def _model_override(raw: str) -> str:
    if not isinstance(raw, str) or _model_invalid(raw):
        raise AuxiliaryConfigError("invalid auxiliary model override")
    return raw.strip(" ")


def _parts(value: object) -> tuple[object, object]:
    """``(provider, model)`` of one saved choice: a model ID alone follows the chat's local
    server, ``{"provider", "model"}`` names the server (H261)."""
    if type(value) is dict and set(value) == {"provider", "model"}:
        return value["provider"], value["model"]
    return None, value


def _choice_valid(value: object, *, stored: bool = False) -> bool:
    from .fallback_settings import displayable_model_id

    provider, model = _parts(value)
    return ((type(value) is not dict or isinstance(provider, str) and provider in TASK_SERVERS)
            and isinstance(model, str) and bool(model.strip(" "))
            and model == model.strip(" ") and not _model_invalid(model)
            and (stored or displayable_model_id(model)))


def auxiliary_models_problem(value: object, *, stored: bool = False) -> str | None:
    """The saved task map uses the same bounded model IDs as environment overrides.

    A write (route, CLI, import) also needs IDs the Task models view can show;
    ``stored`` reads a saved map, where an older choice still applies and is withheld
    in the view instead of failing every task."""
    if (type(value) is not dict or len(value) > len(_TASKS)
            or any(not isinstance(task, str) or task not in _TASKS
                   or not _choice_valid(choice, stored=stored)
                   for task, choice in value.items())):
        return ("auxiliary_models: expected known task names mapped to non-empty model IDs of at most "
                "256 printable characters (not a path, URL, reference or credential), "
                'or to {"provider": "lm-studio" or "ollama", "model": ID}')
    return None


def _model_invalid(model: str) -> bool:
    return len(model) > 256 or not model.isprintable()


def _saved_choices() -> tuple[dict[str, str | dict], set[str]]:
    """Read the selected profile without creating a store for an untouched profile."""
    from agents.core import managed_scope, settings_db

    pin = settings_db.pin_in_force("llm", "auxiliary_models", managed_scope.setting_pin("llm", "auxiliary_models"))
    if pin is not None and auxiliary_models_problem(pin[0], stored=True):
        raise AuxiliaryConfigError("invalid managed auxiliary model settings")
    if Path(settings_db.DB_PATH).exists():
        try:
            found, saved = settings_db.read_raw_setting("llm", "auxiliary_models", readonly=True)
        except settings_db.SettingsUnreadable as exc:
            raise AuxiliaryConfigError("auxiliary model settings unavailable") from exc
        if not found:
            saved = {}
    else:
        saved = {}
    if auxiliary_models_problem(saved, stored=True):
        raise AuxiliaryConfigError("invalid auxiliary model settings")
    pinned = pin[0] if pin is not None else {}
    return {**saved, **pinned}, set(pinned)


def _task_choice(task: str, lookup: Callable[[str], str], saved: Mapping[str, str | dict],
                 pinned: set[str]) -> dict[str, str | None]:
    name, fallback, _ = _TASKS[task]
    override = _model_override(lookup(name))
    provider = None     # the server the owner named, or None for the one that serves the chat
    if task in pinned:
        (provider, model), source = _parts(saved[task]), "managed setting"
    elif override:
        model, source = override, "environment"
    elif task in saved:
        (provider, model), source = _parts(saved[task]), "profile"
    elif task == "session_title":
        model, source = fallback, "default"
    else:
        model, source = None, "active model"
    return {"task": task, "provider": provider, "model": model, "source": source,
            "fallback": fallback, "env_name": name}


def auxiliary_settings(*, lookup: Callable[[str], str] = env_str):
    """Read the editable map and its effective choices from the same snapshot.

    The map includes managed leaves for settings validation and preserves profile
    values hidden by environment overrides. Only the choices belong in a view.
    """
    saved, pinned = _saved_choices()
    return saved, [_task_choice(task, lookup, saved, pinned) for task in _TASKS]


def auxiliary_choices(*, lookup: Callable[[str], str]) -> list[dict[str, str | None]]:
    """Show each task's effective fixed choice, or its dynamic active-model fallback."""
    return auxiliary_settings(lookup=lookup)[1]

#: A one-shot's output budget: the ceiling a caller may ask for, and the default.
MAX_ONESHOT_TOKENS = 1024
DEFAULT_ONESHOT_TOKENS = 256
#: The prompt and the system text are each bounded; a one-shot is a side call, not a
#: context window. The compression summariser owns the long-input case.
MAX_ONESHOT_CHARS = 48_000
#: The ``/btw`` side question: how much of the conversation it reads, how long the
#: question may be, how long the answer may be.
BTW_SNAPSHOT_CHARS = 12_000
BTW_QUESTION_CHARS = 1_000
BTW_MAX_TOKENS = 400
#: H669 — the ``/btw`` fork reads the whole conversation, not a 12,000-character snapshot:
#: as much of it as the local model's window holds (less the answer and the question),
#: never more than this many characters.
BTW_FORK_MAX_CHARS = 480_000
#: Purposes are short labels (``btw``, ``plugin:weather``); the ledger keeps this many.
MAX_ONESHOT_PURPOSES = 64
_PURPOSE = re.compile(r"[a-z][a-z0-9_.:-]{0,63}")
_ONESHOT_USAGE: dict[str, dict] = {}
_ONESHOT_LOCK = threading.Lock()


def _direct_local_request_check(selected_backend, backend, model, prompt, system, max_tokens, temperature):
    """Bind a private auxiliary prompt to its owned loopback HTTPX route. ``selected_backend()``
    names the connection the route has now."""
    from .data_handling import DataHandlingRefused
    from .direct_transport import require_direct_async_transport
    from .model_roles import public_local_origin, same_origin

    if type(backend) not in (LMStudioBackend, OllamaBackend):
        raise DataHandlingRefused("private auxiliary backend is unsupported")
    endpoint = str(backend.base_url)
    client = backend.client
    hooks = client.event_hooks.get("request", [])
    if not hooks or getattr(hooks[-1], "_nerva_egress_recorder", False) is not True:
        raise DataHandlingRefused("private auxiliary final request guard is unavailable")
    final_hook = hooks[-1]
    lm_studio = type(backend) is LMStudioBackend
    path = "/v1/chat/completions" if lm_studio else "/api/generate"
    if (not public_local_origin(endpoint)
            or not same_origin(endpoint, str(client.base_url))):
        raise DataHandlingRefused("private auxiliary endpoint is not local")
    expected = client.build_request("POST", path).url
    if not same_origin(endpoint, str(expected)):
        raise DataHandlingRefused("private auxiliary endpoint changed")
    require_direct_async_transport(client, expected)

    def request_check(request):
        try:
            selected = selected_backend()
        except Exception as exc:
            raise DataHandlingRefused("private auxiliary backend changed") from exc
        current_hooks = client.event_hooks.get("request", [])
        if (selected is not backend or backend.client is not client
                or not public_local_origin(str(backend.base_url))
                or not same_origin(endpoint, str(backend.base_url))
                or not current_hooks or current_hooks[-1] is not final_hook
                or request.method != "POST" or request.url != expected):
            raise DataHandlingRefused("private auxiliary destination changed")
        require_direct_async_transport(client, request.url)
        try:
            if len(request.content) > 65536:
                raise ValueError("request too large")
            body = json.loads(request.content)
        except (RuntimeError, TypeError, ValueError) as exc:
            raise DataHandlingRefused("private auxiliary request changed") from exc
        if type(body) is not dict or body.get("model") != model or body.get("stream") is not False:
            raise DataHandlingRefused("private auxiliary model request changed")
        if lm_studio:
            messages = ([{"role": "system", "content": system}] if system and system.strip() else [])
            messages.append({"role": "user", "content": prompt})
            allowed = {"model", "messages", "stream", "max_tokens", "temperature"}
            cap_valid = (body["max_tokens"] == max_tokens if "max_tokens" in body
                         else is_auto_max_tokens(max_tokens) or may_omit_rejected_output_cap(backend, model))
            if (set(body) - allowed or body.get("messages") != messages
                    or not cap_valid
                    or ("temperature" in body and body["temperature"] != temperature)):
                raise DataHandlingRefused("private auxiliary prompt changed")
        else:
            options = body.get("options")
            from .request_context import ollama_no_think_bound

            fields = {"model", "prompt", "system", "stream", "options"}
            if ollama_no_think_bound(backend, model):
                fields.add("think")
            if (set(body) != fields or ("think" in fields and body["think"] is not False)
                    or body.get("prompt") != prompt or body.get("system") != system
                    or type(options) is not dict
                    or set(options) - {"num_ctx", "num_predict", "temperature"}
                    or options.get("num_predict") != max_tokens
                    or options.get("temperature") != temperature):
                raise DataHandlingRefused("private auxiliary prompt changed")

    return request_check


def resolve_auxiliary_model(
    task: str, active_model: str | None, *, env: Mapping[str, str] | None = None,
) -> str:
    """Resolve one task's model from managed, environment, profile and fallback layers."""
    return _resolve(task, active_model, env)[1]


def _resolve(task: str, active_model: str | None, env: Mapping[str, str] | None = None) -> tuple[str | None, str]:
    """``(provider, model)`` of the task from one reading of the settings."""
    if not isinstance(task, str) or task not in _TASKS:
        raise AuxiliaryConfigError("unknown auxiliary task")
    lookup = env_str if env is None else lambda name: env.get(name, "")
    saved, pinned = _saved_choices()
    choice = _task_choice(task, lookup, saved, pinned)
    return choice["provider"], choice["model"] or active_model or choice["fallback"]


# ── H261: the server of a task ────────────────────────────────────────────────────

def task_provider(task: str) -> str | None:
    """The local server the owner named for *task*, or None when it follows the chat's."""
    return _resolve(task, None)[0]


def server_url(router, provider: str) -> str:
    """The address this hub has for a local server. Nothing is contacted or connected."""
    return str(getattr(router, {"lm-studio": "lm_studio_url", "ollama": "ollama_url"}[provider], "") or "")


def server_backend(router, provider: str | None):
    """The connection of a task: the chat's local server, or the one named for the task. A
    named server that is not on this machine is refused, and never replaced by the other."""
    if provider is None:
        return router.local_backend
    from .auxiliary_routes import public_origin
    from .model_roles import public_local_origin

    name, find = TASK_SERVERS[provider], getattr(router, "task_backend", None)
    backend = find(provider) if callable(find) else None
    if backend is None:
        raise TaskServerUnavailable(provider, public_origin(server_url(router, provider)),
                                    f"this hub has no connection to {name}")
    if not public_local_origin(str(backend.base_url)):
        raise TaskServerUnavailable(provider, public_origin(backend.base_url),
                                    f"{name} was chosen for this task and its address is not on this machine")
    return backend


def task_backend(router, task: str):
    """The connection *task* would use now; raises RuntimeError when there is none."""
    return server_backend(router, task_provider(task))


def _auxiliary_wire_model(backend, model: str) -> str:
    if type(backend) is OllamaBackend:
        from .physical_local import ollama_local_selector
        return ollama_local_selector(model)
    return model


def json_schema_supported(backend, model: str) -> bool:
    """H440 — whether ``backend`` constrains an answer to a JSON schema for ``model``: it
    declares the capability and has not seen this model on this server refuse one."""
    if getattr(backend, "supports_json_schema", False) is not True:
        return False
    refused = getattr(backend, "json_schema_refused", None)
    return not (callable(refused) and refused(_auxiliary_wire_model(backend, model)) is True)


def local_json_schema_supported(router, task: str) -> bool:
    """The same question for the local backend and the model ``task`` would run on now."""
    active_model = None if task == "session_title" else getattr(router, "active_model", None)
    provider, model = _resolve(task, active_model)
    return json_schema_supported(server_backend(router, provider), model)


def prepare_local_auxiliary(router, task: str, *, private_direct: bool = False, charge: bool = True,
                            on_model: Callable[[str], None] | None = None):
    """Bind one local route; private calls also bind the final HTTP request.

    H635: when its model fails, the owner's list for this task is asked in order, local
    models only; *on_model* is told which model answered.

    H379: what the call used goes to the task's own row of the cost ledger, except where
    the caller charges it itself (``review`` and ``/btw``, to their conversation)."""
    options = {"private_direct": private_direct, "charge": charge}
    backend, model, chosen, missing = own_call(router, task, **options)
    if missing is not None and not auxiliary_chain.has_local_row(router, task):
        auxiliary_chain.note_missing(task, model, missing)
        raise missing     # H635: with a list, it may name a server the hub does have

    async def generate(**request) -> str:
        steps = auxiliary_chain.local_steps(router, task, request, **options)
        first = auxiliary_chain.chosen_step(backend, model, chosen, missing, request)
        if not steps and chosen is not None:
            return await auxiliary_chain.ask_alone(task, first, request.get("on_token"))
        return await auxiliary_chain.in_order(router, task, [first, *steps], on_token=request.get("on_token"),
                                              on_model=on_model)

    return generate


def own_call(router, task: str, **options):
    """``(backend, model, call, missing)`` for the task's own local model, on the server the
    owner named for it (H261) or the chat's. Without that server *missing* is the reason, and
    there is no backend or call."""
    if not isinstance(task, str) or task not in _TASKS:
        raise AuxiliaryConfigError("unknown auxiliary task")
    if _TASKS[task][2] and current_selection() is not None:
        raise SelectionError("job model pins exclude auxiliary calls")
    active_model = None if task == "session_title" else getattr(router, "active_model", None)
    provider, model = _resolve(task, active_model)
    try:
        backend = server_backend(router, provider)
    except RuntimeError as exc:
        return None, model, None, exc
    return backend, model, local_call(router, task, backend, model, lambda: server_backend(router, provider),
                                      **options), None


def local_call(router, task: str, backend, model: str, selected_backend, *, private_direct: bool, charge: bool):
    """One request of *task* to one local model, with every check of the auxiliary rail."""
    private_direct = private_direct or task == "review"
    exclude_job_pins = _TASKS[task][2]
    wire_model = _auxiliary_wire_model(backend, model)

    async def generate(*, system: str, prompt: str, max_tokens: int,
                       temperature: float, summary_idle: float | None = None,
                       on_token: Callable[[str], Awaitable[None] | None] | None = None,
                       json_schema: dict | None = None, recover_reasoning: bool = False,
                       prefer_no_think: bool = False) -> str:
        if exclude_job_pins and current_selection() is not None:
            raise SelectionError("job model pins exclude auxiliary calls")
        if task in {"session_title", "query_rewrite", "soul_description"} and "qwen3" in model.lower():
            prompt = f"{prompt}\n/no_think"
        request_check = (_direct_local_request_check(
            selected_backend, backend, wire_model, prompt, system, max_tokens, temperature)
                         if task == "soul_description" or private_direct else None)
        from .auxiliary_routes import metered

        if not charge or task == "review":
            return await run(system, prompt, max_tokens, temperature, summary_idle, on_token,
                             json_schema, recover_reasoning, prefer_no_think, request_check)
        with metered(task, wire_model, "local") as meter:
            answer = await run(system, prompt, max_tokens, temperature, summary_idle, on_token,
                               json_schema, recover_reasoning, prefer_no_think, request_check)
            meter.dispatched = max(1, len(meter.usages))    # answered: at least one request went out
            return answer

    async def run(system, prompt, max_tokens, temperature, summary_idle, on_token,
                  json_schema, recover_reasoning, prefer_no_think, request_check) -> str:
        from agents.core.session_runtime import answering
        from agents.core.turn_usage import model_usage_scope
        with answering(False), auxiliary_request_scope(
                router, backend, model, role=task, request_check=request_check), model_usage_scope(
                model=wire_model, route="local"):
            if task == "compression":
                from agents.core.compaction_hold import DEFAULT_IDLE, stream_summary

                recovery = ({"call_scope": lambda: auxiliary_temperature_recovery_scope(
                    backend, model, role=task)} if isinstance(backend, LMStudioBackend) else {})
                return await stream_summary(
                    backend, DEFAULT_IDLE if summary_idle is None else summary_idle,
                    model=wire_model, prompt=prompt, system=system,
                    max_tokens=max_tokens, temperature=temperature, **recovery,
                )
            # H414: a one-shot caller's stream hook rides the same guarded scope — the
            # whole-call guard covers a streamed request exactly as a whole one.
            kwargs = {"model": wire_model, "prompt": prompt, "system": system,
                      "max_tokens": max_tokens, "temperature": temperature}
            if on_token is not None:
                kwargs["on_token"] = on_token
            # H440: a schema goes only to a backend that declares it constrains the answer.
            elif json_schema is not None and json_schema_supported(backend, model):
                kwargs["json_schema"] = json_schema
            call = backend.generate_stream if on_token is not None else backend.generate
            if isinstance(backend, LMStudioBackend):
                with auxiliary_temperature_recovery_scope(backend, model, role=task):
                    return await call(**kwargs)
            if not (private_direct and type(backend) is OllamaBackend and (prefer_no_think or recover_reasoning)):
                return await call(**kwargs)
            from .request_context import primary_ollama_no_think

            def check_selection():
                if selected_backend() is not backend or current_selection() is not None:
                    raise SelectionError("local model selection changed during reasoning selection")

            # A short Workshop card can time out before a reasoning-only reply reaches recovery.
            if not prefer_no_think:
                answer = await call(**kwargs)
                if answer != THINKING_EXHAUSTED_REPLY:
                    return answer
            if await backend.verified_no_think(wire_model, check_selection, recovery=True):
                check_selection()
                with primary_ollama_no_think(backend, wire_model):
                    return await call(**kwargs)
            if prefer_no_think:
                check_selection()
                return await call(**kwargs)
            return THINKING_EXHAUSTED_REPLY

    return generate


async def generate_local_auxiliary(
    router, task: str, *, system: str, prompt: str, max_tokens: int,
    temperature: float, summary_idle: float | None = None,
    json_schema: dict | None = None,
) -> str:
    """Generate once on the selected local backend with H513's whole-call guard."""
    generate = prepare_local_auxiliary(router, task)
    return await generate(system=system, prompt=prompt, max_tokens=max_tokens,
                          temperature=temperature, summary_idle=summary_idle, json_schema=json_schema)


# ── H414: the open-ended stateless call ───────────────────────────────────────────


def _bounded_text(value, *, name: str, required: bool) -> str:
    if value is None and not required:
        return ""
    if not isinstance(value, str) or (required and not value.strip()):
        raise AuxiliaryConfigError(f"one-shot {name} must be a non-empty string")
    if len(value) > MAX_ONESHOT_CHARS:
        raise AuxiliaryConfigError(f"one-shot {name} exceeds {MAX_ONESHOT_CHARS} characters")
    return value


def _record_oneshot(purpose: str, *, prompt_chars: int, max_tokens: int,
                    model: str | None, answered: bool) -> None:
    """Count the call under its purpose. Bounded: the oldest label makes room."""
    with _ONESHOT_LOCK:
        row = _ONESHOT_USAGE.get(purpose)
        if row is None:
            if len(_ONESHOT_USAGE) >= MAX_ONESHOT_PURPOSES:
                oldest = min(_ONESHOT_USAGE, key=lambda key: _ONESHOT_USAGE[key]["last_at"])
                del _ONESHOT_USAGE[oldest]
            row = _ONESHOT_USAGE[purpose] = {"calls": 0, "answered": 0, "refused": 0,
                                             "prompt_chars": 0, "max_tokens": 0, "model": None}
        row["calls"] += 1
        row["answered" if answered else "refused"] += 1
        row["prompt_chars"] += prompt_chars
        row["max_tokens"] = max(row["max_tokens"], max_tokens)
        if model is not None:
            row["model"] = model
        row["last_at"] = time.time()


def oneshot_usage() -> dict[str, dict]:
    """What ``run_oneshot`` has been asked to do, per purpose, since the hub started.

    Calls, answers, refusals, prompt characters, the largest output budget and the
    model that last answered. A copy: the ledger itself is not handed out."""
    with _ONESHOT_LOCK:
        return copy.deepcopy(_ONESHOT_USAGE)


async def run_oneshot(
    router, prompt: str, *, purpose: str, system: str | None = None,
    max_tokens: int = DEFAULT_ONESHOT_TOKENS, temperature: float = 0.2,
    on_token: Callable[[str], Awaitable[None] | None] | None = None,
    private_direct: bool = False, recover_reasoning: bool = False, prefer_no_think: bool = False,
    on_model: Callable[[str], None] | None = None,
) -> str:
    """One stateless side call on the auxiliary rail (Hermes' ``run_oneshot``).

    For the side work the fixed tasks do not name — a ``/btw`` question, a plugin's own
    completion. It is the same rail, not a shortcut past it: ``prepare_local_auxiliary``
    picks the fail-closed local backend and the ``oneshot`` task's model, refuses under
    a job model pin, and wraps the request in the auxiliary data-handling scope and the
    model usage scope. What this adds is the bounds an open-ended caller needs — a
    short ``purpose`` label, a capped output budget, bounded prompt and system text —
    and a per-purpose usage ledger (``oneshot_usage``). It never reads or writes a
    session turn: history reaches the model only if the caller puts it in *prompt*.
    ``on_token`` streams the answer through the same guarded scope. ``private_direct``
    requires the approved loopback adapter and checks the final unstreamed request;
    Ollama uses its atomic ``:local`` selector so remote aliases cannot answer.
    ``on_model`` is told which model answered.
    """
    if not isinstance(purpose, str) or _PURPOSE.fullmatch(purpose) is None:
        raise AuxiliaryConfigError("one-shot purpose must be a short lowercase label")
    if type(private_direct) is not bool or private_direct and on_token is not None:
        raise AuxiliaryConfigError("private direct one-shot must be an unstreamed boolean selection")
    if type(recover_reasoning) is not bool or recover_reasoning and not private_direct:
        raise AuxiliaryConfigError("reasoning recovery requires a private direct one-shot")
    if type(prefer_no_think) is not bool or prefer_no_think and not private_direct:
        raise AuxiliaryConfigError("direct answers require a private direct one-shot")
    prompt = _bounded_text(prompt, name="prompt", required=True)
    system = _bounded_text(system, name="system", required=False)
    if isinstance(max_tokens, bool) or not isinstance(max_tokens, int) or not 1 <= max_tokens <= MAX_ONESHOT_TOKENS:
        raise AuxiliaryConfigError(f"one-shot max_tokens must be an int in 1..{MAX_ONESHOT_TOKENS}")
    if isinstance(temperature, bool) or not isinstance(temperature, (int, float)) or not 0 <= temperature <= 2:
        raise AuxiliaryConfigError("one-shot temperature must be a number in 0..2")
    prompt_chars = len(prompt) + len(system)
    model = None

    def served(name):
        nonlocal model
        model = name

    try:
        generate = prepare_local_auxiliary(router, "oneshot", private_direct=private_direct,
                                           charge=purpose != "btw", on_model=served)
        model = resolve_auxiliary_model("oneshot", getattr(router, "active_model", None))
        options = {"recover_reasoning": True} if recover_reasoning else {}
        if prefer_no_think:
            options["prefer_no_think"] = True
        answer = await generate(system=system, prompt=prompt, max_tokens=max_tokens,
                                temperature=temperature, on_token=on_token, **options)
        # The local backends answer a failed call with a fixed degraded text instead of
        # raising (H681); that is a failure, not an answer, and the ledger says so.
        from .base import is_backend_failure_reply

        if is_backend_failure_reply(answer):
            raise AuxiliaryBackendFailure("the local model did not answer", answer)
    except asyncio.CancelledError:
        raise            # a cancelled call is neither answered nor refused
    except Exception:
        _record_oneshot(purpose, prompt_chars=prompt_chars, max_tokens=max_tokens,
                        model=model, answered=False)
        raise
    if on_model is not None and model is not None:
        on_model(model)
    _record_oneshot(purpose, prompt_chars=prompt_chars, max_tokens=max_tokens,
                    model=model, answered=True)
    return answer


async def resolve_btw_fork_budget(router) -> int:
    """H669 — ``btw_fork_budget_chars`` against the window the local backend really serves:
    Ollama's effective ``num_ctx`` (``resolve_context_window``) or a backend's own
    ``context_window(model)``; the family table only when neither answers."""
    window = None
    try:
        backend = task_backend(router, "oneshot")
    except Exception:  # noqa: BLE001 — no local backend: the fork itself will say so
        backend = None
    try:
        model = resolve_auxiliary_model("oneshot", getattr(router, "active_model", None))
    except Exception:  # noqa: BLE001
        model = ""
    try:
        resolve = getattr(backend, "resolve_context_window", None)
        if callable(resolve):
            window = await resolve(_auxiliary_wire_model(backend, model))
        elif callable(getattr(backend, "context_window", None)):
            window = backend.context_window(model)
    except Exception:  # noqa: BLE001 — an unknown window takes the family table
        window = None
    if isinstance(window, bool) or not isinstance(window, int) or window <= 0:
        window = None
    return btw_fork_budget_chars(router, window=window)


def btw_fork_budget_chars(router, *, window: int | None = None) -> int:
    """H669 — how much of the conversation a ``/btw`` fork may replay: the local one-shot
    model's window (``context_compressor.window_for``, the conservative per-family table)
    in characters, less the answer's budget and a margin, capped at ``BTW_FORK_MAX_CHARS``."""
    from ..context_compressor import window_for

    try:
        model = resolve_auxiliary_model("oneshot", getattr(router, "active_model", None))
    except Exception:  # noqa: BLE001 — an unknown model takes the conservative default
        model = ""
    window_tokens = window_for(model) if window is None else int(window)
    usable = max(0, window_tokens - BTW_MAX_TOKENS - 1_024)
    budget = min(BTW_FORK_MAX_CHARS, usable * 3)
    # The 12,000-character floor only stands in for an unknown window; a window the
    # backend reports is never exceeded.
    return budget if window is not None else max(BTW_SNAPSHOT_CHARS, budget)


def side_transcript(conversation: str, question: str) -> str:
    """The request of a side question that replays the conversation as a transcript."""
    return f"Conversation:\n{conversation}\n\nQuestion about this conversation: {question}"


async def run_side_fork(router, conversation: str, question: str, *, system: str,
                        max_tokens: int = BTW_MAX_TOKENS, temperature: float = 0.2,
                        continued: str | None = None, on_model: Callable[[str], None] | None = None) -> str:
    """H669 — the ``/btw`` fork: the whole conversation replayed once, beside it, on the
    same strict-local auxiliary rail as ``run_oneshot`` (``prepare_local_auxiliary``: the
    fail-closed local backend, no job pin, the auxiliary data-handling and usage scopes).
    Like every auxiliary call it offers the model no tools, so the fork cannot act; it
    reads and writes no session turn. Its bound is the model's window
    (``btw_fork_budget_chars``), not the one-shot's 48,000 characters. Counted in the
    one-shot ledger under ``btw``; the caller charges its usage to the parent session.
    *continued* is the whole request instead, with *system* the one it continues
    (``side_fork.continued``, which keeps both within the model's window). *on_model* is told
    which model answered."""
    if not isinstance(conversation, str) or not conversation.strip():
        raise AuxiliaryConfigError("a side fork needs a conversation")
    if len(conversation) > BTW_FORK_MAX_CHARS:
        raise AuxiliaryConfigError(f"a side fork reads at most {BTW_FORK_MAX_CHARS} characters")
    question = _bounded_text(question, name="question", required=True)
    if continued is None:
        system = _bounded_text(system, name="system", required=False)
        prompt = side_transcript(conversation, question)
    elif len(system) + len(continued) > BTW_FORK_MAX_CHARS:
        raise AuxiliaryConfigError(f"a side fork reads at most {BTW_FORK_MAX_CHARS} characters")
    else:
        prompt = continued
    model = None

    def served(name):
        nonlocal model
        model = name

    try:
        generate = prepare_local_auxiliary(router, "oneshot", charge=False, on_model=served)
        model = resolve_auxiliary_model("oneshot", getattr(router, "active_model", None))
        answer = await generate(system=system, prompt=prompt, max_tokens=max_tokens,
                                temperature=temperature)
        from .base import is_backend_failure_reply

        if is_backend_failure_reply(answer):
            raise AuxiliaryBackendFailure("the local model did not answer")
    except asyncio.CancelledError:
        raise
    except Exception:
        _record_oneshot("btw", prompt_chars=len(prompt) + len(system), max_tokens=max_tokens,
                        model=model, answered=False)
        raise
    _record_oneshot("btw", prompt_chars=len(prompt) + len(system), max_tokens=max_tokens,
                    model=model, answered=True)
    if on_model is not None and model is not None:
        on_model(model)
    return answer
