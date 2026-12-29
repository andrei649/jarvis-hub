"""The environment registry as this checkout's generator writes it (H264), built once per
process: the tests about its content read this, and one test holds the committed file equal
to it (``test_h264_env_registry.py``)."""

from __future__ import annotations

import functools
from pathlib import Path

from agents.core import env_registry
from scripts import gen_env_registry


@functools.lru_cache(maxsize=1)
def document() -> dict:
    return gen_env_registry.build()


def use(monkeypatch, folder: Path, doc: dict | None = None) -> dict:
    """Point ``env_registry`` at *doc* (default: the built document), kept in *folder*, for
    one test. The caller calls :func:`clear` afterwards."""
    doc = document() if doc is None else doc
    path = folder / "env_registry.json"
    path.write_text(gen_env_registry.render(doc), encoding="utf-8")
    monkeypatch.setattr(env_registry, "REGISTRY_FILE", path)
    clear()
    return doc


def clear() -> None:
    env_registry.load.cache_clear()
    env_registry._spellings.cache_clear()
