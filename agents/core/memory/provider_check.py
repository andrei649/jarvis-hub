"""H045 — which store search memory uses at the hub's next start, and whether it would work.

The store is read once, when the hub starts, so a choice that cannot work used to show itself
as an empty recall after the restart. ``nerva memory provider`` asks here first. Nothing of the
owner's is read, embedded or sent: for Qdrant one request asks how its collection is made.
"""

from __future__ import annotations

import logging
from typing import Any

from ..env_config import env_str

logger = logging.getLogger("jarvis.memory")

STORES = ("memory", "sqlite", "qdrant", "off")
#: The stores that outlive the hub. What they keep is changed only by the owner, and only as it was
#: shown: a record that changed meanwhile is left alone (H605).
KEPT = ("sqlite", "qdrant")
#: The store of an owner who never chose one: it keeps what it is given, on this computer (H432).
DEFAULT = "sqlite"
#: What the owner can choose: a store, or ``environment`` for what ``VECTOR_BACKEND`` says.
CHOICES = ("environment", *STORES)
SETTING = "memory.vector_backend"


def named_in_the_environment() -> str:
    return env_str("VECTOR_BACKEND", DEFAULT)


def next_start() -> tuple[str, str]:
    """``(store, where the choice comes from)``: ``setting``, ``VECTOR_BACKEND``, ``default``, or
    ``unreadable`` (search memory is then off: a store nobody chose is not opened)."""
    from ..settings_db import SettingsUnreadable, read_setting

    try:
        found, value = read_setting("memory", "vector_backend")
    except SettingsUnreadable:
        logger.warning("Vector memory disabled because its setting could not be read")
        return "off", "unreadable"
    source = "setting"
    if not found or value == "environment":
        value, source = named_in_the_environment(), "VECTOR_BACKEND" if env_str("VECTOR_BACKEND", "") else "default"
    return value if value in STORES else "off", source


def embeds_as_configured(embedder: Any) -> bool:
    """Whether the embedding model is the configured one and can be told apart from others:
    stored vectors are only comparable with ones from the same model at the same place."""
    return embedder.backend == env_str("EMBED_BACKEND", "lmstudio") and bool(embedder._cache_identity())


def why_not(choice: str) -> str | None:
    """Why *choice* would not store or find anything after a restart, in the owner's words, or
    None. A model or a server that is only switched off is named too: it is off now."""
    from ..ingestion.embedder import Embedder, vector_size

    store = named_in_the_environment() if choice == "environment" else choice
    if store not in STORES:
        return f"VECTOR_BACKEND={store!r} is no store Nerva knows, so search memory would be off."
    if store == "sqlite" and not embeds_as_configured(Embedder.from_env()):
        return ("The embedding model is not set up as EMBED_BACKEND says, so the local store would not open. "
                "Check EMBED_BACKEND, EMBED_MODEL and the model's address.")
    if store == "qdrant":
        from . import providers
        from .qdrant_store import QdrantVectorStore

        refused = providers.refusal(store, choice == "environment")
        if refused:
            return refused
        qdrant = QdrantVectorStore(providers.address("qdrant"), providers.collection(), vector_size())
        try:
            return qdrant.trouble()
        finally:
            qdrant.close()
    return None


__all__ = ["CHOICES", "DEFAULT", "KEPT", "SETTING", "STORES", "embeds_as_configured", "next_start", "why_not"]
