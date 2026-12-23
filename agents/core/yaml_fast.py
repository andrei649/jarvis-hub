"""Read trusted-size YAML with libyaml when PyYAML was built with it, several times faster.

The hub reads some thirty small YAML blocks each time it starts (the roster, every persona
header, every heartbeat). The Python parser stays the judge: a document libyaml refuses is read
again by ``yaml.safe_load``, so what is accepted, and the message for what is not, do not change.
"""

from __future__ import annotations

from typing import Any

import yaml


def safe_load(text: str) -> Any:
    """``yaml.safe_load(text)``: the same types, no Python objects, the same errors."""
    if not hasattr(yaml, "CSafeLoader"):
        return yaml.safe_load(text)
    try:
        return yaml.load(text, Loader=yaml.CSafeLoader)
    except yaml.YAMLError:
        return yaml.safe_load(text)
