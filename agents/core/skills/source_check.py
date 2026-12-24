"""source_check.py — which installed pinned skills are behind their source (H024, H147).

Pure: it compares the install records (``GET /skills/imported``) with the commits the
hub's skill sources name (``GET /api/skills/taps``). ``nerva skills check`` and the Skills
page both read their answer from here, so they never disagree about what is behind.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from pathlib import PurePosixPath
from typing import Any

from . import taps

OPTIONAL_SOURCE = "nerva-optional"
MAX_RECORDS = 5000

#: Why a pinned skill has no commit to compare with.
NO_REPOSITORY = "no_repository"
NO_SOURCE = "no_source"
SOURCE_UNAVAILABLE = "source_unavailable"

_SHA40 = re.compile(r"[0-9a-f]{40}\Z")
_SLUG = re.compile(r"[a-z0-9][a-z0-9._-]{0,63}\Z")


def tap_rows(reply: Any) -> list[Mapping]:
    rows = reply.get("taps") if isinstance(reply, Mapping) else None
    return [row for row in rows[:200] if isinstance(row, Mapping)] if isinstance(rows, list) else []


def held(imported_reply: Any) -> list[str] | None:
    """The skills the owner opted out of updates; None when the hub cannot say."""
    names = imported_reply.get("updates_opted_out") if isinstance(imported_reply, Mapping) else None
    if not isinstance(names, list):
        return None
    return sorted({n for n in names[:MAX_RECORDS] if isinstance(n, str) and _SLUG.fullmatch(n)})


def pinned_manifests(imported_reply: Any) -> list[Mapping]:
    """The install records that name a commit and a path: catalog, tap, import-pin and pinned imports."""
    manifests = imported_reply.get("imported") if isinstance(imported_reply, Mapping) else None
    return [m for m in (manifests if isinstance(manifests, list) else [])[:MAX_RECORDS]
            if isinstance(m, Mapping) and m.get("source") != OPTIONAL_SOURCE and isinstance(m.get("source_path"), str)
            and isinstance(m.get("source_commit"), str) and _SHA40.fullmatch(m["source_commit"])]


def tap_of(label: Any, repo: str) -> str:
    """The id of the source a pinned import follows: the built-in pin or a tap of its repository."""
    # Any other import is labelled with its repository's own name, so ``acme/hermes`` says
    # "hermes" as well; the pin's repository has another name.
    pin = label == taps.BUILTIN_PIN and repo.rsplit("/", 1)[-1] != taps.BUILTIN_PIN
    return taps.BUILTIN_PIN if pin else taps.tap_id(repo)


def not_read(tap: Any) -> bool:
    """Whether an accepted tap's index was never read, so what it lists is not known."""
    return isinstance(tap, Mapping) and not tap.get("builtin") and "refreshed_at" in tap and not tap["refreshed_at"]


def compare(imported_reply: Any, taps_reply: Any) -> tuple[list[dict], list[dict]]:
    """``(behind, unchecked)`` for the installed pinned skills: those whose source now names
    another commit, and those with no commit to compare with (``reason``). Every pinned
    skill in neither is at its source's current commit."""
    from . import hermes_catalog

    hub_taps = {str(row.get("id")): row for row in tap_rows(taps_reply)}
    opted_out = set(held(imported_reply) or [])
    behind, unchecked = [], []
    for manifest in pinned_manifests(imported_reply):
        commit, entry = manifest["source_commit"], PurePosixPath(manifest["source_path"])
        slug, folder, repo = entry.parent.name, entry.parent.as_posix(), manifest.get("source_repository")
        base = {"skill": slug, "installed_commit": commit, "opted_out": slug in opted_out, "folder": folder, "entry": entry.name,
                "repository": repo if taps.valid_repo(repo) else None}
        if manifest.get("source_catalog"):
            source, kind = taps.BUILTIN_CATALOG, "catalog"
        elif base["repository"] is None:
            unchecked.append({**base, "reason": NO_REPOSITORY, "source": None, "listed": False})
            continue
        else:
            source, kind = tap_of(manifest.get("source"), repo), "tap"
        tap = hub_taps.get(source) or {}
        now = tap.get("commit")
        if tap.get("status") == "active" and isinstance(now, str) and _SHA40.fullmatch(now):
            if now != commit:
                behind.append({**base, "kind": kind, "source_commit": now,
                               "source": hermes_catalog.REQUEST_SOURCE if kind == "catalog" else source,
                               "identifier": folder if kind == "catalog" else None,
                               "read_source_first": kind == "tap" and not_read(tap)})
        else:
            builtin = source in (taps.BUILTIN_CATALOG, taps.BUILTIN_PIN)
            unchecked.append({**base, "reason": SOURCE_UNAVAILABLE if builtin else NO_SOURCE, "source": source,
                              "listed": bool(tap)})
    return (sorted(behind, key=lambda r: (r["source"], r["skill"])),
            sorted(unchecked, key=lambda r: r["skill"]))
