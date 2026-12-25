"""Secret-safe provider failure reporting shared by cloud LLM clients."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import re
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Final

from ..log_safe import log_safe

GEMINI_DEGRADED_REPLY: Final[str] = "[Gemini error: provider request failed]"


def provider_http_status(exc: BaseException) -> int | None:
    """Return an HTTP status without inspecting exception text or response data."""
    response = getattr(exc, "response", None)
    status = getattr(response, "status_code", None)
    return status if isinstance(status, int) else None


def log_provider_failure(
    logger: logging.Logger,
    *,
    provider: str,
    operation: str,
    exc: BaseException,
    level: int = logging.WARNING,
    model: str | None = None,
) -> None:
    """Log only provider-safe diagnostics: operation, type, and numeric status. With
    *model*, the failure is also noted for the request (H681)."""
    if model is not None:
        note_provider_failure(provider.lower(), model, exc)
    status = provider_http_status(exc)
    logger.log(
        level,
        "%s %s failed (type=%s, status=%s)",
        provider,
        operation,
        type(exc).__name__,
        status if status is not None else "none",
    )


# ── H681: what a failed call was, for the request that made it ──────────────────────
#
# A backend answers a failed call with a degraded reply, never an exception, so the
# caller only sees "[OpenRouter error]". A caller that must say *why* (a batch of
# sub-agents that all hit a model the provider does not know) opens a
# ``provider_failure_scope`` and reads what the backends noted: the provider, the model
# they asked for, the HTTP status and one fixed kind. The provider's own text is read
# only to choose the kind and is never kept: it can echo a key, a prompt or a URL.

#: H394 — one name per kind of failure. Everything that reacts to a failure (the retry in
#: ``turn_retry``, the owner's fallback list, the texts below) reads the name; the provider's
#: answer is looked at once, in :func:`classify_failure`.
FAILURE_KINDS: Final = (
    "model_not_found", "not_found",
    "auth",               # the key or the account was refused
    "billing",            # no credit left: only paying helps, waiting does not
    "rate_limited",
    "overloaded",         # the provider has too much work for everyone
    "unreachable",        # no connection was made
    "idle_timeout",       # connected, then silent or cut off before the answer was finished
    "server_error",
    "context_overflow",   # the request is longer than the model can read
    "content_policy",     # refused for what it says
    "rejected",           # any other 4xx: the request itself
    "not_sent",           # one of Nerva's own rules stopped the request
    "internal",           # a fault in Nerva, not at the provider
    "error")

_MODEL_MISSING = re.compile(
    r"\bmodels?\b[^\n]{0,80}?\b(?:not found|does not exist|doesn't exist|unknown|not a valid|is invalid"
    r"|not available)"
    r"|\b(?:unknown|invalid|no such) model\b"
    r"|\bnot a valid model\b|model_not_found"
    r"|not_found_error[^\n]{0,40}\bmodel\b",
    re.IGNORECASE,
)
_CONTEXT_FULL = re.compile(
    r"context[_ ]length[_ ]exceeded|exceed_context_size|maximum context length|\bn_ctx\b"
    r"|\bcontext (?:window|length|size|limit)\b[^\n]{0,60}?\b(?:exceeded|exceeds|too (?:small|long)|overflow\w*|not enough)"
    r"|\b(?:exceed\w*|larger than|longer than|overflow\w*|too (?:long|large) for)\b[^\n]{0,60}?\bcontext (?:window|length|size|limit)"
    r"|\bprompt is too long\b|\binput (?:is too long|token count\b[^\n]{0,60}?\bexceeds)|\bcontext the overflows\b"
    r"|\bexceeds the maximum number of (?:input )?tokens\b|\breduce the length of the (?:messages|prompt|input)\b",
    re.IGNORECASE)
_NO_CREDIT = re.compile(
    r"insufficient[_ ](?:quota|credits?|balance|funds)|credit balance is too low|billing_hard_limit"
    r"|\bout of credits?\b|\b(?:requires|purchase|add) more credits\b|\bpayment required\b",
    re.IGNORECASE)
_POLICY = re.compile(
    r"content_filter|content_policy_violation|content management policy|ResponsibleAIPolicyViolation"
    r"|PROHIBITED_CONTENT|\bblocked by [^\n]{0,40}\bsafety\b", re.IGNORECASE)
_OVERLOADED = re.compile(r"\boverloaded(?:_error)?\b|\bmodel is overloaded\b|\bat capacity\b", re.IGNORECASE)
#: A proxy (or the provider's own edge) that stopped waiting for the model behind it.
_GAVE_UP_WAITING: Final = frozenset({408, 504, 524})
#: What a slip in Nerva's own code raises. An answer of a strange shape must not end as one of
#: these (:func:`first_choice`).
_OWN_FAULTS: Final = (NameError, TypeError, AttributeError, AssertionError, NotImplementedError)
_FAILURES: ContextVar[list | None] = ContextVar("provider_failures", default=None)


#: The model servers of the owner's own.
LOCAL_PROVIDERS: Final = frozenset({"lm-studio", "ollama"})


def is_local(provider: str) -> bool:
    return provider in LOCAL_PROVIDERS


@dataclass(frozen=True)
class ProviderFailure:
    provider: str
    model: str | None
    status: int | None
    kind: str
    retryable_local: bool = False
    unsent: bool = False   # the request never reached the provider, so nothing was generated
    retry_in: float | None = None   # seconds the provider asked to be left alone for

    def message(self) -> str:
        """A line composed from the fields alone (no provider text)."""
        what = {"model_not_found": "not found", "not_found": "not found", "auth": "authentication failed",
                "billing": "no credit left", "rate_limited": "rate limited", "overloaded": "overloaded",
                "unreachable": "unreachable", "idle_timeout": "stopped answering before it finished",
                "server_error": "server error", "context_overflow": "request longer than the context window",
                "content_policy": "refused for its content", "rejected": "request rejected",
                "not_sent": "not sent", "internal": "internal fault"}.get(self.kind, "request failed")
        head = f"{self.provider}: model '{self.model}' {what}" if self.model else f"{self.provider}: {what}"
        return f"{head} (HTTP {self.status})" if self.status is not None else head

    def as_dict(self) -> dict:
        return {"provider": self.provider, "model": self.model, "status": self.status, "kind": self.kind,
                "message": self.message()}


ERROR_HEAD_BYTES: Final = 8192
ERROR_HEAD_SECONDS: Final = 5.0


async def read_error_head(response) -> None:
    """Read at most ``ERROR_HEAD_BYTES`` of a streamed error response's body onto it
    (``nerva_error_head``), so its failure can be classified; the rest is never read. An
    answer that is no error is left alone."""
    if not getattr(response, "is_error", True):
        return
    head = bytearray()
    try:
        async with asyncio.timeout(ERROR_HEAD_SECONDS):
            async for chunk in response.aiter_bytes():
                head.extend(chunk)
                if len(head) >= ERROR_HEAD_BYTES:
                    break
    except Exception:  # noqa: BLE001 — classification is best-effort
        logging.getLogger(__name__).debug("error body not readable for classification", exc_info=True)
    with contextlib.suppress(Exception):
        response.nerva_error_head = bytes(head[:ERROR_HEAD_BYTES]).decode("utf-8", "replace")


def _error_text(exc: BaseException) -> str:
    """The provider's own words, for classifying only; empty when unreadable."""
    parts = [str(exc), getattr(exc, "text", "") if isinstance(exc, ProviderSaidNo) else ""]
    response = getattr(exc, "response", None)
    if response is not None:
        head = getattr(response, "nerva_error_head", None)
        if isinstance(head, str):
            parts.append(head)
        else:
            with contextlib.suppress(Exception):   # a streamed body that was never read
                parts.append(response.text or "")
    return " ".join(parts)[:4000]


class ProviderSaidNo(Exception):
    """A failure the provider reported inside an answer that opened with HTTP 200.

    ``text`` is for classifying only: the exception's own words never hold it."""

    def __init__(self, status: int | None = None, text: str = "", kind: str = "") -> None:
        super().__init__(f"the provider reported a failure (status={status or 'none'})")
        self.status, self.text, self.kind = status, text, kind


def raise_if_reported(data: object) -> None:
    """Raise for ``{"error": ...}`` in place of an answer (OpenRouter, LM Studio and most
    compatible servers send one with HTTP 200 once the response has begun)."""
    if not isinstance(data, dict) or not data.get("error") or data.get("choices"):
        return
    import json

    error = data["error"]
    code = error.get("code") if isinstance(error, dict) else None
    status = code if type(code) is int and 400 <= code <= 599 else None
    if status is None and isinstance(error, dict):
        named = {str(error.get(name)) for name in ("code", "type")}
        status = next((number for word, number in _NAMED_ERRORS.items() if word in named), None)
    raise ProviderSaidNo(status, json.dumps(error, ensure_ascii=False, default=str)[:4000])


def first_choice(data: object) -> dict:
    """The first choice of a whole chat-completions answer. An answer of another shape is the
    provider's failure, and not a slip in the code that would have read it."""
    raise_if_reported(data)
    choices = data.get("choices") if isinstance(data, dict) else None
    choice = choices[0] if isinstance(choices, list) and choices else None
    if not isinstance(choice, dict) or not isinstance(choice.get("message"), dict):
        raise ProviderSaidNo()
    return choice


def raise_for_stream_end(completed: bool, finish: object) -> None:
    """Name the end of a chat-completions stream that was cut off, or declined for its content."""
    if finish == "content_filter":
        raise ProviderSaidNo(kind="content_policy")
    if not completed and not finish:
        raise ProviderSaidNo(kind="idle_timeout")


def declined(exc: BaseException) -> bool:
    """Whether the answer itself was a refusal of what the message says."""
    return isinstance(exc, ProviderSaidNo) and exc.kind == "content_policy"


_NAMED_ERRORS: Final = {"rate_limit_exceeded": 429, "rate_limit_error": 429, "insufficient_quota": 429,
                        "overloaded_error": 529, "server_error": 500, "api_error": 500,
                        "authentication_error": 401, "permission_error": 403, "billing_error": 402}


def _spoken_kind(text: str) -> str:
    """The kind the provider's own words name, or ``""``."""
    from .key_pools import _REFUSED_CONTENT

    for kind, words in (("context_overflow", _CONTEXT_FULL), ("billing", _NO_CREDIT),
                        ("content_policy", _POLICY), ("content_policy", _REFUSED_CONTENT),
                        ("model_not_found", _MODEL_MISSING)):
        if words.search(text):
            return kind
    return ""


def _stopped_here(exc: BaseException) -> bool:
    """Whether one of Nerva's own rules refused the request, so nothing was sent."""
    from ..security.secret_sources.leases import WithdrawnCredential
    from .data_handling import DataHandlingRefused
    from .host_protocol import HostProtocolRefused
    from .key_pools import RemovedKeyRefused

    return isinstance(exc, (DataHandlingRefused, HostProtocolRefused, RemovedKeyRefused, WithdrawnCredential))


def _without_status(exc: BaseException) -> str:
    import httpx

    if _stopped_here(exc):
        return "not_sent"
    kind = getattr(exc, "failure_kind", "")      # H366: the sign-in's own refusals name theirs
    if kind in FAILURE_KINDS:
        return kind
    if isinstance(exc, (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout, ConnectionRefusedError)):
        return "unreachable"
    # A read that ended says nothing was refused and nothing was too long: the other side was
    # reached, and it (or a proxy in front of it) went silent or closed the connection.
    if isinstance(exc, (httpx.TimeoutException, httpx.ReadError, httpx.RemoteProtocolError, TimeoutError)):
        return "idle_timeout"
    if isinstance(exc, (httpx.TransportError, ConnectionError)):
        return "unreachable"
    if isinstance(exc, _OWN_FAULTS):
        return "internal"
    return _spoken_kind(_error_text(exc)) or "error"


def classify_failure(exc: BaseException | None) -> tuple[int | None, str]:
    """``(status, kind)`` for a failed provider call."""
    if exc is None:
        return None, "error"
    from .quota import ProviderRateLimited

    if isinstance(exc, ProviderRateLimited):
        # H373's shared guard refused the send because the provider answered 429 before.
        return 429, "rate_limited"
    said = isinstance(exc, ProviderSaidNo)
    status = exc.status if said else provider_http_status(exc)
    if said and exc.kind:
        return status, exc.kind
    if status is None:
        return None, _without_status(exc)
    text = _error_text(exc)
    if status == 402:
        return status, "billing"
    if status == 401:
        return status, "auth"
    if status in (403, 429):
        # An account without credit is also refused as a 429 (OpenAI) or a 403, and a message
        # can be refused as a 403: waiting does not help either.
        spoken = _spoken_kind(text)
        if spoken == "billing" or (status == 403 and spoken == "content_policy"):
            return status, spoken
        return status, "auth" if status == 403 else "rate_limited"
    if status in _GAVE_UP_WAITING:
        return status, "idle_timeout"
    if status >= 500:
        if _CONTEXT_FULL.search(text):       # llama.cpp and Ollama report it as a 500
            return status, "context_overflow"
        return status, "overloaded" if status == 529 or _OVERLOADED.search(text) else "server_error"
    if status == 400 and _names_a_bad_key(text):
        return status, "auth"
    spoken = _spoken_kind(text) if status in (400, 404, 413, 422, 451) else ""
    if spoken:
        return status, spoken
    if status == 413:
        return status, "context_overflow"
    return status, "not_found" if status == 404 else "rejected"


def _names_a_bad_key(text: str) -> bool:
    from .key_checks import BAD_KEY_REASONS

    return ("Incorrect API key" in text or "invalid_api_key" in text
            or any(reason in text for reason in BAD_KEY_REASONS))


def _never_sent(exc: BaseException | None) -> bool:
    """The shared 429 guard refused it, or no connection was made."""
    import httpx

    from .quota import ProviderRateLimited

    return isinstance(exc, (ProviderRateLimited, httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout))


def _retry_in(exc: BaseException | None) -> float | None:
    """The wait a refusal names, from its headers or from the shared 429 guard (H606)."""
    from .quota import ProviderRateLimited, retry_after

    if isinstance(exc, ProviderRateLimited):
        return exc.retry_in or None
    headers = getattr(getattr(exc, "response", None), "headers", None)
    return None if headers is None else retry_after(headers)


#: H374 — statuses that say the account or key is refused, whatever the model.
ACCOUNT_REFUSED_STATUSES: Final = frozenset({401, 402, 403})


def moves_chain(failure: ProviderFailure) -> str:
    """What a failure allows the owner's ordered model list to do (H374).

    ``"model"``: rate limit, overload, no connection, or the provider does not have the
    model (H606); the next row may be tried.
    ``"provider"``: the key or account was refused; only another provider's row may be.
    ``""``: anything else. An invalid request fails everywhere, and a request that may
    still be running (a read timeout, a broken answer) must not be generated twice.
    """
    if failure.status in ACCOUNT_REFUSED_STATUSES or failure.kind in ("auth", "billing"):
        return "provider"
    if failure.kind in ("rate_limited", "model_not_found") or (failure.status or 0) >= 500 or failure.unsent:
        return "model"
    return ""


@contextmanager
def provider_failure_scope(notes: list | None = None, *, pass_on: bool = False):
    """Collect the failures noted while the block runs (and in tasks it starts), in *notes*
    when the caller brings its own list. *pass_on* hands them to the scope around this one as
    well, which would have had them."""
    notes = [] if notes is None else notes
    around = _FAILURES.get() if pass_on else None
    token = _FAILURES.set(notes)
    try:
        yield notes
    finally:
        _FAILURES.reset(token)
        if around is not None:
            around.extend(notes)


def note_provider_failure(provider: str, model: str | None, exc: BaseException | None = None, *,
                          kind: str | None = None, status: int | None = None,
                          retryable_local: bool = False) -> None:
    """Record a failed call for the open scope; a no-op outside one. Never raises. A request that
    was too long also tells how much the model reads (H673), scope or not."""
    _note_too_long(provider, model, exc)
    notes = _FAILURES.get()
    if notes is None:
        return
    try:
        found_status, found_kind = classify_failure(exc)
        if found_kind in ("not_sent", "internal"):
            # Nerva's own doing: the text for the reader sends the owner to this line.
            logging.getLogger(__name__).warning(
                "%s call %s (%s): %s", provider, "stopped by Nerva" if found_kind == "not_sent" else "failed in Nerva",
                type(exc).__name__, log_safe(exc, 200), exc_info=exc if found_kind == "internal" else None)
        notes.append(ProviderFailure(
            provider=str(provider or "unknown"), model=str(model) if model else None,
            status=status if status is not None else found_status,
            kind=kind if kind in FAILURE_KINDS else found_kind,
            retryable_local=retryable_local, unsent=_never_sent(exc), retry_in=_retry_in(exc)))
    except Exception:  # noqa: BLE001 — a note is never worth a failed reply
        logging.getLogger(__name__).debug("provider failure not noted", exc_info=True)


def _note_too_long(provider: str, model: str | None, exc: BaseException | None) -> None:
    try:
        if exc is None or classify_failure(exc)[1] != "context_overflow":
            return
        text = _error_text(exc)
        if _CONTEXT_FULL.search(text):      # a bare 413 can also mean too many bytes, as of images
            from .effective_window import note_refused_size

            note_refused_size(provider, model, text)
    except Exception:  # noqa: BLE001 — a note is never worth a failed reply
        logging.getLogger(__name__).debug("the refused size was not noted", exc_info=True)


def raised_failure(exc: BaseException) -> ProviderFailure:
    """The failure of a turn that raised instead of answering. No provider is named: which one
    was asked, if any, is not known here."""
    status, kind = classify_failure(exc)
    if "No LLM backend available" in str(exc):     # the router's own words for having none
        kind = "no_model"
    return ProviderFailure("", None, status, kind)


def forward_failures(failures) -> None:
    """Hand what an inner scope collected to the scope around it, unchanged."""
    notes = _FAILURES.get()
    if notes is not None:
        notes.extend(failures)
