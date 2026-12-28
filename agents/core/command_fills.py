"""H243: what the ``<…>`` of a built-in command can be filled with, read when somebody asks.

Each takes the running hub and gives the one-word values, or pairs of a value and what it is. They
only read, and only the owner is shown them (``command_completion``).
"""

from __future__ import annotations

import argparse
from functools import lru_cache
from typing import Any

Values = list[tuple[str, str]]


def bundle_names(_orch: Any) -> Values:
    from .skills import bundles

    return [(bundle.slug, str(bundle.description or "")) for bundle in bundles.list_bundles()]


def personality_names(_orch: Any) -> Values:
    from .cognition import personality_presets

    return [(preset.name, preset.source) for preset in personality_presets.catalog() if not preset.blocked]


def skin_names(_orch: Any) -> Values:
    from .skins import list_skins

    return [(skin["name"], skin["description"]) for skin in list_skins()["skins"]]


def channel_names(orch: Any) -> Values:
    manager = getattr(orch, "channel_manager", None)
    return [(name, "") for name in sorted(getattr(manager, "channels", None) or {})]


def blueprint_names(_orch: Any) -> Values:
    from .autonomy.jobs import blueprint_catalog

    return [(row["id"], str(row.get("title") or row.get("name") or "")) for row in blueprint_catalog()]


def committee_names(_orch: Any) -> Values:
    from .llm.moa import list_presets

    return [(preset.name, "") for preset in list_presets()]


def _verbs(build: Any) -> Values:
    """The first words a command built on argparse takes, with their help."""
    parser = build(argparse.ArgumentParser(add_help=False).add_subparsers())
    [actions] = [action for action in parser._actions if isinstance(action, argparse._SubParsersAction)]
    return [(choice.dest, choice.help or "") for choice in actions._choices_actions]


@lru_cache(maxsize=1)
def _kanban_verbs() -> tuple[tuple[str, str], ...]:
    from .kanban.cli_parser import build_parser

    return tuple(_verbs(build_parser))


def kanban_verbs(_orch: Any) -> Values:
    return list(_kanban_verbs())


def project_verbs(_orch: Any) -> Values:
    from .kanban.cli_upstream.projects_commands import build_parser

    return _verbs(build_parser)
