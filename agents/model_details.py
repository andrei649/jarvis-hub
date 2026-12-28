"""Shared, bounded public fields for local model catalog details."""

import re

_NUMBERS = ("context_tokens", "max_context_tokens", "size_bytes", "vram_bytes")
_LABELS = ("parameters", "quantization")
_FLAGS = ("vision", "tool_use")
_SHORT_LABEL = re.compile(r"[A-Za-z0-9][A-Za-z0-9._+-]{0,31}\Z")


def clean_details(value: object) -> dict:
    if not isinstance(value, dict):
        return {}
    result = {}
    for key in _NUMBERS:
        number = value.get(key)
        if (
            type(number) is int
            and (number >= 0 if key == "vram_bytes" else number > 0)
            and number <= 2**53 - 1
        ):
            result[key] = number
    for key in _LABELS:
        label = value.get(key)
        if isinstance(label, str) and _SHORT_LABEL.fullmatch(label):
            result[key] = label
    for key in _FLAGS:
        flag = value.get(key)
        if type(flag) is bool:
            result[key] = flag
    return result
