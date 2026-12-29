"""H569 — the seams Nerva exposes grow only through methods that have defaults, and the
published "I want to add X" table names the right seam for each kind of addition.

What a contributor can rely on: an implementation written against ProviderBase,
LLMBackend, ChannelAdapter, VectorStore or a provider package's hook set keeps
instantiating when Nerva adds a method, because a new method must come with a default.

What cannot happen silently: an abstract method (or a required provider hook) appearing
on a seam — that breaks every implementation outside this file — without this fixture
and docs/EXTENDING.md changing in the same commit.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from agents.core.channels.base import ChannelAdapter
from agents.core.llm.base import LLMBackend
from agents.core.llm.providers import hook_runtime
from agents.core.media_providers import ProviderBase
from agents.core.memory.store import VectorStore
from agents.core.plugins.web_providers import SearchProvider

REPO = Path(__file__).resolve().parent.parent
DOC = REPO / "docs" / "EXTENDING.md"

REQUIRED = {
    ProviderBase: frozenset({"name", "kind"}),
    LLMBackend: frozenset({"generate"}),
    ChannelAdapter: frozenset({"start", "stop", "send"}),
    VectorStore: frozenset({"add", "get", "remove", "remove_where", "search", "search_by_sender",
                            "search_by_text_subset", "clear", "__len__"}),
    SearchProvider: frozenset({"configured", "search"}),
}


@pytest.mark.parametrize("seam", list(REQUIRED), ids=lambda seam: seam.__name__)
def test_the_required_methods_of_each_seam_are_frozen(seam):
    assert frozenset(seam.__abstractmethods__) == REQUIRED[seam]


def _minimal(seam):
    namespace = {}
    for name in REQUIRED[seam]:
        if name in {"name", "kind"}:
            namespace[name] = property(lambda self: "minimal")
        elif name == "__len__":
            namespace[name] = lambda self: 0
        else:
            namespace[name] = lambda self, *args, **kwargs: None
    return type(f"Minimal{seam.__name__}", (seam,), namespace)


@pytest.mark.parametrize("seam", list(REQUIRED), ids=lambda seam: seam.__name__)
def test_an_implementation_with_only_the_required_methods_still_builds(seam):
    cls = _minimal(seam)
    assert not getattr(cls, "__abstractmethods__", frozenset())
    if seam is ChannelAdapter:
        return  # its constructor takes the hub's wiring; abstractness is what is pinned
    try:
        cls()
    except TypeError as exc:
        assert "abstract" not in str(exc)


def test_provider_package_hooks_grow_only_as_optional_hooks():
    required, optional = hook_runtime._REQUIRED_HOOKS, hook_runtime._OPTIONAL_HOOKS
    assert required == {"prepare_messages", "build_extra_body", "build_api_kwargs_extras"}
    assert {"get_max_tokens", "supported_reasoning_efforts"} <= optional
    assert not hook_runtime._REQUIRED_HOOKS & hook_runtime._OPTIONAL_HOOKS


def test_the_published_table_matches_the_frozen_contract_and_names_real_paths():
    text = DOC.read_text(encoding="utf-8")
    for seam, names in REQUIRED.items():
        row = next(line for line in text.splitlines() if line.startswith(f"| `{seam.__name__}` |"))
        assert set(re.findall(r"`([A-Za-z_]+)`", row.split("|")[2])) == set(names), seam.__name__
    for path in set(re.findall(r"`((?:agents|docs)/[A-Za-z0-9_./-]+\.(?:py|md))`", text)):
        assert (REPO / path).exists(), path
    for needle in ("I want to add", "extensions install", "hooks.define", "provider package",
                   "source of keys"):
        assert needle in text


def test_the_contract_of_each_replaceable_part_names_what_the_code_takes():
    """The second table of the guide, against the code each row speaks of."""
    from agents.core.browser_transport import PINNED_BROWSERS
    from agents.core.plugins import web_providers
    from agents.core.security.secret_sources import command
    from agents.core.voice.local_providers import SIDE_PLACEHOLDERS

    text = DOC.read_text(encoding="utf-8")
    table = text[text.index("## What each replaceable part promises"):]
    rows = {line.split("|")[1].split(":")[0].strip(): line for line in table.splitlines()
            if line.startswith("| ") and line.count("|") == 7}
    assert {"models", "memory", "web search", "browser", "speech", "secrets"} <= set(rows)
    allowed = frozenset().union(*(names for names, _once in SIDE_PLACEHOLDERS.values()))
    assert set(re.findall(r"`(\{\w+\})`", rows["speech"])) == allowed
    for _names, once in SIDE_PLACEHOLDERS.values():
        assert f"`{once}` (one time)" in rows["speech"]
    for name in ("register_search_provider", "unregister_search_provider", "ProviderFailure", "PolicyBlock"):
        assert hasattr(web_providers, name) and f"`{name}`" in rows["web search"]
    assert web_providers.BACKEND_ENV in rows["web search"] and f"{web_providers.RESCUE_ENV}=1" in rows["web search"]
    described = command.parse_extension({
        "version": 1, "id": "acme-keys", "label": "Acme", "program": "acme-keys", "argv": ["read", "{entry}"],
        "params": {"entry": []}, "missing_exits": [4]})
    assert described.missing_exits and "`missing_exits`" in rows["secrets"] and "`{parameter}`" in rows["secrets"]
    assert {"chromium"} == PINNED_BROWSERS and "Chromium only" in text
