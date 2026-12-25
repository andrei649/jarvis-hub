"""Provider-neutral values for LLM tool-calling turns."""

import json
import math
from dataclasses import dataclass, field
from typing import Any

MAX_PARSED_TOOL_CALLS = 33


@dataclass(frozen=True)
class ToolSpec:
    name: str
    description: str = ""
    input_schema: dict[str, Any] = field(
        default_factory=lambda: {"type": "object", "properties": {}}
    )

    def as_openai(self) -> dict[str, Any]:
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": self.description,
                "parameters": self.input_schema,
            },
        }


@dataclass(frozen=True)
class ToolCall:
    id: str
    name: str
    raw_arguments: str = "{}"
    arguments: dict[str, Any] | None = field(default_factory=dict)
    parse_error: str | None = None

    def as_openai(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "type": "function",
            "function": {
                "name": self.name,
                "arguments": self.raw_arguments,
            },
        }


@dataclass(frozen=True, slots=True)
class TokenUsage:
    """What the provider says the turn cost, as opposed to what we guessed.

    The meter has always estimated with the heuristic tokenizer because no backend
    carried the provider's own numbers back out — `GeminiBackend._extract_text`
    drops `usageMetadata`, and the Anthropic client never looked at `usage` at all.
    An estimate is fine for a budget check and wrong for a bill.

    Input and cache fields are disjoint token counts. When all prompt fields are
    available, their sum is the reported prompt occupancy. Inclusive adapters leave the cache
    fields zero rather than counting cached subsets twice.

    ``cache_read`` is what the vendor billed at the discounted rate; ``cache_write``
    is the premium paid to *create* the entry, which is not a saving and must not be
    reported as one. All four default to zero. With legacy ``counts_complete=None``,
    zeros mean no nonzero counts were observed; ``counts_complete=True`` can mark
    an explicitly supplied zero pair. Neither proves the whole turn was free.

    ``counts_complete`` describes whether a parsed response supplies the
    counters this adapter needs for its measured accounting mapping. It does
    not make optional provider fields wire-required, or account for retries
    and other model requests. None leaves legacy producers unchanged.

    ``prompt_counts_complete`` separately describes prompt-anchor availability:
    True means one response's mapped prompt categories are complete; False
    blocks a partial response or multi-response sum from anchoring; None keeps
    legacy raw producers unchanged. The marker does not prove current system
    or tool text, or physical context size.
    """

    input_tokens: int = 0
    output_tokens: int = 0
    cache_read: int = 0
    cache_write: int = 0
    counts_complete: bool | None = None
    prompt_counts_complete: bool | None = None
    # Display-only subset of input. Inclusive providers may report it without a billing split.
    observed_cache_read: int | None = None
    #: The ``(prompt, output, read from the cache, written to it)`` of every request in a sum. A
    #: vendor may ask more for a long request, and a sum of short ones is not one. Empty for the
    #: counts of a single request.
    requests: tuple[tuple[int, int, int, int], ...] = field(default=(), compare=False, repr=False)

    @property
    def each(self) -> tuple[tuple[int, int, int, int], ...]:
        """The prompt and output size of each request these counts are of, and how much of the
        prompt was read from the vendor's cache and written to it."""
        if self.requests or not self.reported:
            return self.requests
        return ((self.input_tokens + self.cache_read + self.cache_write, self.output_tokens,
                 self.cache_read, self.cache_write),)

    @property
    def reported(self) -> bool:
        """Legacy nonzero-count predicate, separate from counter availability."""
        return bool(self.input_tokens or self.output_tokens
                    or self.cache_read or self.cache_write)

    def as_dict(self) -> dict[str, int]:
        return {"input_tokens": self.input_tokens, "output_tokens": self.output_tokens,
                "cache_read": self.cache_read, "cache_write": self.cache_write}


#: H297 — the finish reason of a turn whose request the provider refused as invalid
#: (HTTP 400 ``invalid_request_error`` or 413 ``request_too_large``; the turn's content
#: is the provider's error text). A backend that carries tool-result images sets it so
#: the tool loop can detach the images and resend once instead of ending the turn with
#: the error. A transient failure (429, 5xx/529, timeout, network, auth, exhausted
#: profiles) is never marked: resending without the images would answer blind.
PROVIDER_REJECTED_FINISH = "provider_rejected"


@dataclass(frozen=True)
class ToolTurn:
    content: str = ""
    tool_calls: tuple[ToolCall, ...] = ()
    finish_reason: str | None = None
    usage: TokenUsage = TokenUsage()
    provider_replay: Any = field(default=None, repr=False, compare=False)
    #: H520: with ``PROVIDER_REJECTED_FINISH``, the request was refused for its size, so the loop
    #: sends its images once more as smaller copies before it gives them up.
    size_refused: bool = False

    def as_assistant_message(self) -> dict[str, Any]:
        message: dict[str, Any] = {"role": "assistant", "content": self.content}
        if self.tool_calls:
            message["tool_calls"] = [call.as_openai() for call in self.tool_calls]
        if self.provider_replay is not None:
            message["_provider_replay"] = self.provider_replay
        return message


def parse_openai_tool_calls(
    raw_calls: Any,
) -> tuple[ToolCall, ...]:
    """Normalize untrusted provider tool calls into a typed, fail-closed boundary."""
    if not isinstance(raw_calls, list):
        return (_invalid_tool_call("tool_calls_not_array"),)

    calls: list[ToolCall] = []
    for raw_call in raw_calls[:MAX_PARSED_TOOL_CALLS]:
        if not isinstance(raw_call, dict):
            calls.append(_invalid_tool_call("call_not_object"))
            continue

        raw_id = raw_call.get("id", "")
        function = raw_call.get("function")
        if isinstance(function, dict):
            raw_name = function.get("name", "")
            raw_arguments = function.get("arguments", "{}")
        else:
            raw_name = ""
            raw_arguments = ""

        call_id = raw_id if isinstance(raw_id, str) and _valid_unicode(raw_id) else ""
        name = raw_name if isinstance(raw_name, str) and _valid_unicode(raw_name) else ""
        arguments_text = (
            raw_arguments
            if isinstance(raw_arguments, str) and _valid_unicode(raw_arguments)
            else ""
        )

        if not isinstance(raw_id, str):
            calls.append(
                _invalid_tool_call(
                    "id_not_string",
                    name=name,
                    raw_arguments=arguments_text,
                )
            )
            continue
        if not _valid_unicode(raw_id):
            calls.append(
                _invalid_tool_call(
                    "id_invalid_unicode",
                    name=name,
                    raw_arguments=arguments_text,
                )
            )
            continue
        if not isinstance(function, dict):
            calls.append(
                _invalid_tool_call("function_not_object", call_id=call_id)
            )
            continue
        if not isinstance(raw_name, str):
            calls.append(
                _invalid_tool_call(
                    "name_not_string",
                    call_id=call_id,
                    raw_arguments=arguments_text,
                )
            )
            continue
        if not _valid_unicode(raw_name):
            calls.append(
                _invalid_tool_call(
                    "name_invalid_unicode",
                    call_id=call_id,
                    raw_arguments=arguments_text,
                )
            )
            continue
        if not isinstance(raw_arguments, str):
            calls.append(
                _invalid_tool_call(
                    "arguments_not_string",
                    call_id=call_id,
                    name=name,
                )
            )
            continue
        if not _valid_unicode(raw_arguments):
            calls.append(
                _invalid_tool_call(
                    "arguments_invalid_unicode",
                    call_id=call_id,
                    name=name,
                )
            )
            continue

        arguments, parse_error = parse_tool_arguments(raw_arguments)
        calls.append(
            ToolCall(
                id=call_id,
                name=name,
                raw_arguments=arguments_text,
                arguments=arguments,
                parse_error=parse_error,
            )
        )
    return tuple(calls)


def parse_tool_arguments(raw_arguments: str) -> tuple[dict[str, Any] | None, str | None]:
    """``(arguments, parse_error)`` for one call's JSON argument text — the one parse every
    path that turns model text into tool arguments uses (the provider parser above, and
    the tool-search bridge's inner arguments). Rejects invalid UTF-8, NaN/Infinity,
    nesting too deep to parse, a non-object, and unsafe values at any depth."""
    if not isinstance(raw_arguments, str):
        return None, "arguments_not_string"
    if not _valid_unicode(raw_arguments):
        return None, "arguments_invalid_unicode"
    try:
        parsed = json.loads(raw_arguments, parse_constant=_reject_non_finite_constant)
    except _NonFiniteNumber:
        return None, "non_finite_number"
    except (TypeError, RecursionError, ValueError):
        return None, "invalid_json"
    return validate_tool_arguments(parsed)


def validate_tool_arguments(value: Any) -> tuple[dict[str, Any] | None, str | None]:
    """``(arguments, parse_error)`` for arguments that arrived already decoded: an object
    whose every value is plain, finite, valid-Unicode JSON (iterative, any depth)."""
    if not isinstance(value, dict):
        return None, "arguments_not_object"
    error = _json_value_error(value)
    return (value if error is None else None), error


class _NonFiniteNumber(ValueError):
    pass


def _reject_non_finite_constant(value: str) -> None:
    raise _NonFiniteNumber(value)


def _valid_unicode(value: str) -> bool:
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        return False
    return True


def _json_value_error(value: Any) -> str | None:
    """Return a stable parse error for unsafe values at any JSON depth."""
    pending = [value]
    while pending:
        current = pending.pop()
        current_type = type(current)
        if current is None or current_type in {bool, int}:
            continue
        if current_type is float:
            if not math.isfinite(current):
                return "non_finite_number"
            continue
        if current_type is str:
            if not _valid_unicode(current):
                return "arguments_invalid_unicode"
            continue
        if current_type is list:
            pending.extend(current)
            continue
        if current_type is dict:
            for key, item in current.items():
                if type(key) is not str or not _valid_unicode(key):
                    return "arguments_invalid_unicode"
                pending.append(item)
            continue
        return "invalid_json_value"
    return None


def _invalid_tool_call(
    parse_error: str,
    *,
    call_id: str = "",
    name: str = "",
    raw_arguments: str = "",
) -> ToolCall:
    return ToolCall(
        id=call_id,
        name=name,
        raw_arguments=raw_arguments,
        arguments=None,
        parse_error=parse_error,
    )
