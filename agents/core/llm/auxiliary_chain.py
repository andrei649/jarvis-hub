"""H635 — the owner's ordered model list for one background task.

``llm.auxiliary_fallbacks`` (``fallback_settings``) holds a list per task, apart from the
conversation's own (``local_fallback``). When the task's model fails, the next row is asked
under the same rules: only after a failure that is known to have produced nothing, never
after a token was handed on, and never while a job pinned its model.

* A local row runs on the strict-local rail of ``auxiliary_text``: a model on a loopback
  server this hub is connected to, with that rail's own request checks.
* A cloud row exists only for the tasks that may be given a cloud provider at all, and goes
  through ``auxiliary_routes`` like a chosen cloud route: the agents of the conversation, the
  hub's cloud switches, the consent for the provider, the web chat's choice about earlier
  turns and whose words the text holds are all judged for that row when it is used, and again
  at the physical request. A row that may not be used is passed over.

A model that failed rests (``model_rests``), for the conversation's list too. With an empty
list nothing here runs, and a task asks its one model once, as before.
"""
from __future__ import annotations

import asyncio
import inspect
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from types import SimpleNamespace

from .fallback_settings import is_cloud_row, task_fallbacks, wire_model
from .model_rests import Rests, note, reason_of
from .model_rests import rests as failure_rests
from .provider_errors import ProviderFailure, moves_chain, provider_failure_scope

logger = logging.getLogger("jarvis.llm.auxiliary_chain")


class Skipped(RuntimeError):
    """This row cannot be asked now. The text is a fixed reason, never a provider's words."""


@dataclass
class Step:
    provider: str
    place: str           # the cloud host or the local origin
    model: str           # the wire model
    ask: Callable[[Callable | None], Awaitable[str]]    # takes the held token sink, or None
    cloud: bool = False
    origin: str = ""     # the address a failure is shown with, when *place* cannot say it

    @property
    def name(self) -> tuple:
        return self.provider, self.place, self.model


# ── the steps ─────────────────────────────────────────────────────────────────────

def _slot(router, task, row):
    """The connection of a local row. A server the owner named for the task itself (H261) is
    one, even when the chat does not use it."""
    from .auxiliary_text import (
        AuxiliaryConfigError,
        TaskServerUnavailable,
        server_backend,
        task_provider,
    )
    from .local_fallback import local_slot
    from .model_roles import public_local_origin

    slot = local_slot(router, row["provider"], row["origin"])
    if slot is not None:
        return slot
    try:
        if task_provider(task) != row["provider"]:
            return None
        named = server_backend(router, row["provider"])
    except (AuxiliaryConfigError, TaskServerUnavailable):
        return None
    return named if public_local_origin(named.base_url) == row["origin"] else None


def has_local_row(router, task: str) -> bool:
    return any(not is_cloud_row(row) and _slot(router, task, row) is not None for row in task_fallbacks(task))


def local_steps(router, task: str, request: dict, **options) -> list[Step]:
    """The local rows of the task's list. A caller that cannot name the agents of the
    conversation has no use for the cloud ones."""
    return [_local_step(router, task, row, request, options) for row in task_fallbacks(task) if not is_cloud_row(row)]


def row_steps(router, task: str, rows, request: dict, cloud_step) -> list[Step]:
    """Every row of *rows* in the owner's order; ``cloud_step(row)`` makes a cloud row's."""
    options = {"private_direct": False, "charge": True}
    return [cloud_step(row) if is_cloud_row(row) else _local_step(router, task, row, request, options) for row in rows]


def own_step(router, task: str, request: dict) -> Step:
    """The task's own local model, for a caller that walks the list itself."""
    from .auxiliary_text import own_call

    try:
        return chosen_step(*own_call(router, task, private_direct=False, charge=True), request)
    except Exception as exc:  # noqa: BLE001 - raised when it is this model's turn
        problem = exc

    async def ask(_on_token):
        raise problem

    return Step("", "", "", ask)


def _local_step(router, task, row, request, options) -> Step:
    async def ask(on_token):
        from .auxiliary_text import local_call

        backend = _slot(router, task, row)
        if backend is None:
            raise Skipped("that local server is not connected")
        if not _fits(backend, wire_model(row["provider"], row["model"]), request):
            raise Skipped("the text does not fit this model")
        call = local_call(router, task, backend, row["model"], lambda: _slot(router, task, row), **options)
        return await call(**({**request, "on_token": on_token} if on_token is not None else request))

    return Step(row["provider"], row["origin"], wire_model(row["provider"], row["model"]), ask)


def _fits(backend, model, request) -> bool:
    from ..turn_compaction import request_room
    from .effective_window import resolve_effective_window

    window = resolve_effective_window(backend, model)
    if not window.valid:
        return False
    charged, ceiling, _ = request_room(prompt=request["prompt"], system=request["system"], model=model,
                                       window_tokens=window.tokens, max_tokens=request["max_tokens"])
    return charged <= ceiling


def chosen_step(backend, model, call, missing, request) -> Step:
    """The task's own local model, asked exactly as without a list. *missing*: why the hub has
    no server for it."""
    from .auxiliary_routes import public_origin
    from .auxiliary_text import TaskServerUnavailable
    from .base import LMStudioBackend, OllamaBackend
    from .model_roles import public_local_origin

    provider = {LMStudioBackend: "lm-studio", OllamaBackend: "ollama"}.get(type(backend), "")

    async def ask(on_token):
        if call is None:
            raise Skipped(_missing(missing)) from missing
        return await call(**({**request, "on_token": on_token} if on_token is not None else request))

    # Any other local connection (an in-process one) has no address and never rests.
    place = public_local_origin(backend.base_url) if provider else ""
    origin = public_origin(backend.base_url) if provider else ""
    if isinstance(missing, TaskServerUnavailable):
        provider, origin = missing.provider, missing.place
    return Step(provider, place, wire_model(provider, model), ask, origin=origin)


def _missing(missing) -> str:
    from .auxiliary_text import TaskServerUnavailable

    return str(missing) if isinstance(missing, TaskServerUnavailable) else "no local model server is connected"


def note_missing(task: str, model: str, missing) -> None:
    """The task has no server to ask: the failure says which one, and why."""
    from .auxiliary_routes import note_failed

    note_failed(task, getattr(missing, "provider", ""), model, getattr(missing, "place", ""), _missing(missing))


# ── one model alone ───────────────────────────────────────────────────────────────

async def ask_alone(task: str, step: Step, on_token=None) -> str:
    """Ask the task's one model, once. A failure leaves the endpoint it was sent to (H261);
    the answer, the failure text or the exception goes to the caller unchanged."""
    from .base import is_backend_failure_reply
    from .job_selection import SelectionError

    with provider_failure_scope(pass_on=True) as failures:
        try:
            answer = await step.ask(on_token)
        except SelectionError:
            raise
        except (Exception, asyncio.CancelledError) as exc:
            _note_failed(task, step, failures, exc)
            raise
    if is_backend_failure_reply(answer):
        _note_failed(task, step, failures, None)
    return answer


def _note_failed(task: str, step: Step, failures, error) -> None:
    from .auxiliary_routes import note_failed

    note_failed(task, step.provider, step.model, step.origin or step.place, failure_words(failures, error))


def failure_words(failures, error) -> str:
    """Why a request gave no answer, in the hub's own words and never the server's."""
    from ..compaction_hold import SummaryStalled
    from .data_handling import DataHandlingRefused

    if isinstance(error, DataHandlingRefused):
        return f"refused by the hub: {error}"
    if failures:
        return reason_of(failures[-1])
    if isinstance(error, asyncio.CancelledError):
        return "stopped before it answered"
    return "stopped answering" if isinstance(error, SummaryStalled) else "no usable answer"


# ── the order ─────────────────────────────────────────────────────────────────────

def _definite(step: Step, failures) -> bool:
    """Whether every failed call of *step* is known to have produced nothing."""
    def one(failure: ProviderFailure) -> bool:
        move = moves_chain(failure)
        if step.cloud or move == "provider" or failure.kind == "model_not_found":
            return bool(move)
        return bool(move) and failure.retryable_local

    return bool(failures) and all(one(failure) for failure in failures)


def _may_be_running(error, failures) -> bool:
    """Whether a failed cloud call may still produce, and bill, an answer: it was sent and no
    reply came. An empty answer or a refusal is a reply."""
    from ..compaction_hold import SummaryUnusable
    from .auxiliary_routes import RouteHeld

    if not failures:
        return not isinstance(error, (RouteHeld, SummaryUnusable))
    return any(failure.status is None and not failure.unsent for failure in failures)


async def in_order(router, task: str, steps: list[Step], *, on_token=None, on_model=None, on_cloud=None,
                   resting: bool = True) -> str:
    """Ask *steps* in order and return the first answer. When none answers, the outcome is the
    one of the task's own local model: its failure text, or its exception.

    A cloud step may always be followed by a local one, as a chosen cloud route always was;
    after a cloud call that may still be running, no second cloud is asked. *resting* is off
    for a task without a list: nothing rests then, and nothing is passed over."""
    from ..compaction_hold import SummaryStalled
    from .auxiliary_routes import RouteHeld, note_outcome
    from .base import is_backend_failure_reply
    from .data_handling import DataHandlingRefused
    from .job_selection import SelectionError

    rests = Rests() if resting else SimpleNamespace(of=lambda *_: None, answered=lambda *_: None)
    queue, waiting, last_round = list(steps), [], False
    tried, first_code, uncertain = [], "", False
    asked, refused = set(), set()   # names that failed in this run; providers that refused the key
    kept, missing = None, None      # (cloud, answer, error, sink) to end with; why there was no server
    while queue or waiting:
        if not queue:
            queue, waiting, last_round = [step for step, _ in waiting], [], True
        step = queue.pop(0)
        if not last_round and (rest := rests.of(*step.name)) is not None:
            waiting.append((step, rest.words()))
            continue
        if step.cloud and uncertain:
            tried.append(_line(step, "not asked: an earlier cloud request may still be running"))
            continue
        if all(step.name) and step.name in asked:
            continue        # a row that repeats the task's own model
        if (step.provider, step.place) in refused:
            tried.append(_line(step, "not asked: the provider refused the key or account"))
            continue
        sink = _Sink(on_token)
        with provider_failure_scope() as failures:
            sink.failures = failures
            try:
                answer = await step.ask(sink.take if on_token is not None else None)
                error = None
            except Skipped as exc:
                missing = missing or exc.__cause__
                tried.append(_line(step, str(exc)))
                if exc.__cause__ is not None:
                    note_missing(task, step.model, exc.__cause__)
                continue
            except asyncio.CancelledError as exc:
                _note_failed(task, step, failures, exc)
                raise
            except (RouteHeld, DataHandlingRefused) as exc:
                if not step.cloud:
                    _note_failed(task, step, failures, exc)
                    raise
                code = exc.code if isinstance(exc, RouteHeld) else "consent"
                if code != "failed":
                    first_code = first_code or code
                    tried.append(_line(step, _held(code)))
                    continue
                answer, error = "", exc
            except SelectionError:
                raise
            except Exception as exc:  # noqa: BLE001 - judged below, and raised when nothing answers
                answer, error = "", exc
        if error is None and not is_backend_failure_reply(answer):
            await sink.release()
            rests.answered(*step.name)
            tried = [_line(passed, why) for passed, why in waiting] + tried
            note_outcome(task, local=not step.cloud, reason=first_code, provider=step.provider, model=step.model,
                         tried=tried)
            if tried:
                logger.info("background task %s was answered by %s/%s after %d other model(s)",
                            task, step.provider, step.model, len(tried))
            if on_model is not None:
                on_model(step.model)
            if step.cloud and on_cloud is not None:
                on_cloud()
            return answer
        failure = failures[-1] if failures else None
        _note_failed(task, step, failures, error)
        asked.add(step.name)
        if failure is not None and moves_chain(failure) == "provider":
            refused.add((step.provider, step.place))
        if isinstance(error, SummaryStalled) and failure is None:
            failure = ProviderFailure(step.provider, step.model, None, "unreachable")
        if resting and failure is not None and failure_rests(failure) and all(step.name):
            note(*step.name, failure)
        tried.append(_line(step, reason_of(failure) if failure is not None else "failed"))
        if step.cloud:
            first_code = first_code or "failed"
            uncertain |= _may_be_running(error, failures)
            kept = kept or (True, answer, error, sink)
            continue
        if kept is None or kept[0]:
            kept = (False, answer, error, sink)
        if sink.sent or not _definite(step, failures):
            break
    note_outcome(task, local=True, reason=first_code, provider="", model="", tried=tried)
    if missing is not None and (kept is None or kept[0]):
        raise missing
    if kept is None:
        raise RuntimeError("No model could take this background task.")
    _, answer, error, sink = kept
    if error is not None:
        raise error
    await sink.release()
    return answer


class _Sink:
    """The caller's token sink for one attempt. An adapter emits its fixed failure text like an
    answer, right after it noted the failure: that text is held until nothing else is asked."""

    def __init__(self, on_token) -> None:
        self.on_token, self.failures, self.sent, self.held = on_token, [], False, []

    async def take(self, piece) -> None:
        if self.failures and not self.sent:
            self.held.append(piece)
            return
        self.sent = True
        await _call(self.on_token, piece)

    async def release(self) -> None:
        held, self.held = self.held, []
        for piece in held:
            await _call(self.on_token, piece)


async def _call(function, *args) -> None:
    result = function(*args)
    if inspect.isawaitable(result):
        await result


def _line(step: Step, why: str) -> dict:
    return {"provider": step.provider or "local", "model": step.model, "reason": why}


def _held(code: str) -> str:
    from .auxiliary_routes import hold_text

    return hold_text(code) or "not allowed"


__all__ = ["Skipped", "Step", "chosen_step", "has_local_row", "in_order", "local_steps", "own_step", "row_steps"]
