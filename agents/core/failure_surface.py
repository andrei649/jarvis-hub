"""H394 — a failed model call as the person who asked sees it.

:func:`error_surface` turns one classified failure into a small, stable record that every
surface shows in its own way: the HUD beside the reply, ``nerva`` and Telegram as one line
(:func:`failure_line`). Every word in it is written here or is a name the hub already had (the
provider, the model that was asked). What the provider answered is never in it, because an
error text can repeat a key, the message or an address; a billing page is a fixed address per
provider for the same reason.

``nerva`` renders the line without a hub's packages, so this module imports nothing of ``llm``
when it is loaded.
"""
from __future__ import annotations

import math
import re
from typing import Any, Final

#: Who has to do something: the ``provider``, the owner's ``local`` model server, or Nerva
#: itself (``gateway``), which held the request back or failed on its own.
SOURCES: Final = ("provider", "local", "gateway")

BILLING_PAGES: Final = {
    "anthropic": "https://platform.claude.com/spending/billing",
    "openai-responses": "https://platform.openai.com/settings/organization/billing/overview",
    "openrouter": "https://openrouter.ai/settings/credits",
    "gemini": "https://aistudio.google.com/billing",
    "deepinfra": "https://deepinfra.com/dash/billing",
    "xai": "https://console.x.ai",
    "nous": "https://portal.nousresearch.com",
    "nous-portal": "https://portal.nousresearch.com",
}

#: What to try when the other side was reached and then went silent, the best first.
IDLE_STEPS: Final = (
    "ask for less thinking (/reasoning low)",
    "give it more time: raise agents.agent_timeout_seconds, or agents.reasoning_timeout_seconds for a thinking model",
    "if a proxy sits in front of the model, raise the time it waits without data",
)
#: What to try when the request is longer than the model can read, the best first.
OVERFLOW_STEPS: Final = (
    "shorten the conversation with /compress",
    "start a new one with /new",
    "use a model, or a loaded context, with a larger window",
)


def steps(rows) -> str:
    return " ".join(f"{number}. {row[0].upper()}{row[1:]}." for number, row in enumerate(rows, 1))


_TITLES: Final = {
    "model_not_found": "{who} does not have {model}",
    "not_found": "{who} does not have what was asked for",
    "auth": "{who} refused the key or the account",
    "billing": "The account at {who} has no credit left",
    "rate_limited": "{who} is limiting requests",
    "overloaded": "{who} is overloaded",
    "unreachable": "{who} could not be reached",
    "idle_timeout": "{who} stopped answering before it finished",
    "server_error": "{who} failed on its side",
    "context_overflow": "The conversation is longer than {model} can read",
    "content_policy": "{who} declined this message because of its content rules",
    "rejected": "{who} did not accept the request",
    "not_sent": "Nerva did not send the request",
    "internal": "Nerva failed while it prepared or read the answer",
    "error": "The call to {who} failed",
    "deadline": "The time limit for one answer ran out",
    "no_model": "No model could take this message",
}
_ACTIONS: Final = {
    "model_not_found": "Choose another model.",
    "not_found": "Check the model and the address in Settings.",
    "auth": "Replace the key in Settings, then ask again.",
    "billing": "Add credit there, or choose another model.",
    "rate_limited": "Ask again in a minute, or choose another model.",
    "overloaded": "Ask again in a minute, or choose another model.",
    "unreachable": "Check the network, then ask again.",
    "idle_timeout": steps(IDLE_STEPS),
    "server_error": "Ask again later, or choose another model.",
    "context_overflow": steps(OVERFLOW_STEPS),
    "content_policy": "Say it another way, or ask a model with other rules.",
    "rejected": "Choose another model, or start a new conversation with /new.",
    "not_sent": "One of its own rules stopped it. The hub's log names the rule.",
    "internal": "The hub's log says what happened.",
    "error": "Ask again. The hub's log has the kind of error.",
    "deadline": "Ask for less, or raise agents.agent_timeout_seconds (agents.reasoning_timeout_seconds for a "
                "thinking model) in Settings.",
    "no_model": "Start LM Studio or Ollama, or choose a cloud model in Settings.",
}
#: The codes a client can receive: every kind of failed call (``provider_errors.FAILURE_KINDS``)
#: and the two ends of a turn that are no failed call. A client that meets one it does not know
#: shows ``title`` and ``action``.
CODES: Final = tuple(_TITLES)
_LOCAL_ACTIONS: Final = {
    "unreachable": "Start it, then ask again.",
    "server_error": "Look at the server's own window or log, then ask again.",
    "overloaded": "Wait for its other work to end, then ask again.",
    "model_not_found": "Download or load the model there, or choose another one.",
}
#: H366 — where the ChatGPT plan's account is, instead of the words for a saved key.
_SIGN_IN = {
    "auth": ("Your ChatGPT sign-in has ended",
             "Sign in again under Console > Start > Integrations > ChatGPT plan, then choose the model again."),
    # Refused by an answer of the provider that did not end the sign-in: the next message renews first.
    "refused": ("{who} did not accept your sign-in",
                "Ask again: Nerva renews the sign-in first. If it stays refused, sign in again under Console > Start > "
                "Integrations > ChatGPT plan; your plan or its workspace may also not allow use in other apps."),
    "rate_limited": ("Your ChatGPT plan's limit is reached for now",
                     "ChatGPT shows what is used under Settings > Usage (chatgpt.com/settings/usage). Ask again later, "
                     "or choose another model."),
}
#: H385 — likewise for the Nous Portal account.
_PORTAL = {
    "auth": ("Nous Portal did not accept your sign-in",
             "Ask again: Nerva renews the sign-in first. If it stays refused, sign in again under Console > Start > "
             "Integrations > Nous Portal."),
}
_MODEL = re.compile(r"[\w./:@+-]{1,128}")
#: The longest wait worth naming in seconds; longer ones are said in minutes.
_LONG_WAIT = 120


def _provider_name(provider: str) -> str:
    if provider.startswith("custom:"):
        return "Your own endpoint"
    try:
        from .llm.providers import get_profile

        return get_profile(provider).display_name
    except Exception:  # noqa: BLE001 - an unknown name is simply not shown
        return "The model provider"


def _wait_words(seconds: float) -> str:
    if seconds <= _LONG_WAIT:
        return f"Ask again in {max(1, math.ceil(seconds))} seconds, or choose another model."
    return f"Ask again in about {math.ceil(seconds / 60)} minutes, or choose another model."


def error_surface(failure: Any, *, owner: bool = True) -> dict:
    """The record for *failure* (a ``ProviderFailure``). For anyone but the owner it names no provider, model, status
    or account page: which services the owner pays for is not theirs to read."""
    from .llm.provider_errors import is_local
    from .llm.turn_retry import can_retry

    code = failure.kind if failure.kind in CODES else "error"
    local = is_local(failure.provider)
    source = "gateway" if code in ("not_sent", "internal", "deadline", "no_model") else (
        "local" if local else "provider")
    model = failure.model if failure.model and _MODEL.fullmatch(failure.model) else None
    who = _provider_name(failure.provider) if owner else "The model provider"
    named = f"the model {model}" if owner and model else "the model"
    refused = code == "auth" and failure.status is not None
    own = _SIGN_IN.get("refused" if refused else code) if owner and failure.provider == "chatgpt-plan" else None
    if owner and failure.provider == "nous-portal":
        own = _PORTAL.get(code)
    title = (own[0] if own else _TITLES[code]).format(who=who, model=named)
    wait = failure.retry_in if code == "rate_limited" and failure.retry_in else None
    action = (_wait_words(wait) if wait else
              own[1] if own else (_LOCAL_ACTIONS.get(code) if local else None) or _ACTIONS[code])
    return {
        "code": code, "source": source, "title": title, "action": action,
        "provider": failure.provider if owner and source != "gateway" else None,
        "model": model if owner and source != "gateway" else None,
        "status": failure.status if owner else None,
        "retryable": can_retry(code) or code == "deadline",
        "retry_after": None if wait is None else min(math.ceil(wait), 86400),
        "billing_url": BILLING_PAGES.get(failure.provider) if owner and code == "billing" else None,
    }


def turn_end_surface(kind: str) -> dict | None:
    """The record of a turn that ended without a failed model call to name."""
    code = {"timeout": "deadline", "unavailable": "no_model"}.get(kind)
    if code is None:
        return None
    from .llm.provider_errors import ProviderFailure

    return error_surface(ProviderFailure("", None, None, code))


def failure_line(record: object) -> str:
    """One line for a surface without a place of its own for it: the terminal, a channel."""
    if not isinstance(record, dict):
        return ""
    title, action, page = (record.get(name) for name in ("title", "action", "billing_url"))
    if not isinstance(title, str) or not isinstance(action, str):
        return ""
    where = f" {page}" if page in BILLING_PAGES.values() else ""
    line = " ".join(f"{title}. {action}{where}".split())
    return "".join(char for char in line if char.isprintable())[:600]


__all__ = ["BILLING_PAGES", "CODES", "IDLE_STEPS", "OVERFLOW_STEPS", "SOURCES", "error_surface", "failure_line",
           "steps", "turn_end_surface"]
