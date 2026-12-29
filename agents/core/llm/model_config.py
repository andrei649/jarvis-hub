"""Shared LLM model-name defaults and env overrides.

AUD-14 wants model names to live in one place instead of being scattered
through routing code. This module is intentionally tiny and side-effect-free:
it reads overrides at call time (the H277 role table, through env_config) and never
probes backends.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

# The default local model of an agent whose registry row names none: the agents, their roster
# rows and the conversation-review helper all read it, through ``agent_model`` or by name.
DEFAULT_AGENT_MODEL = "google/gemma-4-31b-a4b"
# What the "Default local model" setting ships with: the model the router looks for on the
# local server. An owner who picks another one saves it over this.
DEFAULT_LOCAL_MODEL_SETTING = "google/gemma-4-12b"
# The small local model of the text helpers (session titles, query rewriting, compression),
# and the router's floor when that setting cannot be read.
DEFAULT_LOCAL_MODEL = "qwen3:7b"
DEFAULT_CLAUDE_MODEL = "claude-sonnet-4-6"
RETIRED_CLAUDE_DEFAULT = "claude-sonnet-4-20250514"
DEFAULT_GEMINI_FLASH_MODEL = "gemini-2.5-flash"
DEFAULT_GEMINI_PRO_MODEL = "gemini-2.5-pro"
DEFAULT_OPENAI_MODEL = "gpt-4o"
DEFAULT_DEEP_MODEL = "deepseek-r1-distill-qwen-32b"

HOWARD_OLLAMA_MODEL = "howard-lora-qwen-14b"
HOWARD_OLLAMA_URL = "http://localhost:11434"
HOWARD_FALLBACK_MODEL = "google/gemma-4-26b-a4b"


def agent_model(config: Mapping[str, Any] | None) -> str:
    """The model an agent's config names, else the default every agent shares."""
    return (config or {}).get("model", DEFAULT_AGENT_MODEL)


def deep_model_name() -> str:
    """Configured deep-slot model: the H277 ``deep`` role (``JARVIS_ROLE_DEEP_MODEL``,
    then ``JARVIS_DEEP_MODEL``), falling back to the shipped default."""
    from . import model_roles

    return model_roles.resolve("deep").model


def deep_model_override_configured() -> bool:
    """True when the owner explicitly pinned the deep-slot model via env
    (``JARVIS_ROLE_DEEP_MODEL`` or ``JARVIS_DEEP_MODEL``), never the default. The shipped name is no
    pin: the ``.env.example`` that the first start copies named it until December 2026, so on many
    computers nobody chose it. It is used where the server lists it, like the default."""
    from . import model_roles

    deep = model_roles.resolve("deep")
    return deep.source["model"] != "default" and deep.model != DEFAULT_DEEP_MODEL
