"""
embedder.py — Text embedding for Howard's ingestion pipeline (H5.17).

Generates embeddings for chat messages using a local embedding model
(Ollama / nomic-embed-text) with a character-hash fallback when no model is
available.

H5.17 — Batch & Cache Embeddings Pipeline:
  * **Disk cache** (`EmbeddingCache`): content-addressed, sharded, crash-safe.
    Re-embedding text already seen is a cache hit, so a massive Howard ingest
    that is interrupted and re-run does not recompute everything.
  * **Batching** (`embed_batch`): resolves cache hits first, de-duplicates,
    and computes only the misses.
  * **Rate-limit resilience**: each backend call is retried with exponential
    backoff; after the budget is exhausted it degrades to the hash embedding
    so a single flaky call never aborts the whole ingest.
  * **Parallelism**: misses can be computed across a small thread pool.

H7.4 — Query-embedding cache + fast-fail for recall:
  * **In-process LRU** (`_PROC_CACHE`): bounded dict keyed by
    ``(versioned target/source namespace, text)``; skips even the disk read for hot queries
    within a single process.
  * **from_env default cache_dir**: when no ``cache_dir`` is supplied,
    defaults to ``memory_logs/embedding_cache/recall`` (overridable via
    ``EMBED_CACHE_DIR``) so recall always benefits from the disk cache.

All I/O is injectable / offline-capable, so the pipeline is unit-tested without
Ollama or the network.
"""

import hashlib
import json
import logging
import math
import os
import threading
import time
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from httpx import InvalidURL

from agents.core.env_config import env_int, env_str
from agents.core.llm.data_handling import DataHandlingRefused
from agents.core.paths import data_path

from . import embedding_policy
from .normalizer import NormalizedMessage

logger = logging.getLogger("jarvis.ingestion.embedder")

EMBEDDING_DIM = 768
#: How many numbers the usual local models give per text, by a part of their name as Ollama and
#: LM Studio write it. Any other model: VECTOR_DIMENSION.
_MODEL_SIZES = (("mxbai-embed-large", 1024), ("bge-m3", 1024), ("bge-large", 1024), ("bge-small", 384),
                ("all-minilm", 384), ("nomic-embed-text", 768), ("bge-base", 768), ("embeddinggemma", 768))


def configured_model(backend: str) -> str:
    return os.getenv("EMBED_MODEL", "text-embedding-nomic-embed-text-v1.5" if backend == "lmstudio" else "nomic-embed-text")


def vector_size() -> int:
    """How many numbers a stored vector has: VECTOR_DIMENSION, else what the configured embedding
    model gives, else 768. A store of another size takes nothing the model produces."""
    model = configured_model(env_str("EMBED_BACKEND", "lmstudio")).lower()
    known = next((size for part, size in _MODEL_SIZES if part in model), EMBEDDING_DIM)
    return env_int("VECTOR_DIMENSION", known, minimum=1)

# ── In-process LRU cache (H7.4) ──────────────────────────────────────────────
# Keyed by (versioned target/source namespace, text); semantic targets include
# actual endpoint/account identity, and hash fallback never fills semantic keys.
_PROC_CACHE_MAX = 256
_PROC_CACHE: "OrderedDict[tuple, list[float]]" = OrderedDict()
# BUG-12: embedding runs via asyncio.to_thread, so the module-global OrderedDict
# is touched concurrently from multiple threads. Guard every get/put/move/popitem
# under this lock — OrderedDict mutation is not thread-safe and a concurrent
# move_to_end/popitem can corrupt its internal linked list.
_PROC_CACHE_LOCK = threading.Lock()


def _proc_cache_get(key: tuple) -> Optional[list[float]]:
    with _PROC_CACHE_LOCK:
        if key in _PROC_CACHE:
            _PROC_CACHE.move_to_end(key)  # LRU: mark as recently used
            return _PROC_CACHE[key]
    return None


def _proc_cache_put(key: tuple, vec: list[float]) -> None:
    with _PROC_CACHE_LOCK:
        _PROC_CACHE[key] = vec
        _PROC_CACHE.move_to_end(key)
        while len(_PROC_CACHE) > _PROC_CACHE_MAX:
            _PROC_CACHE.popitem(last=False)  # evict LRU entry


def clear_process_cache() -> int:
    """Drop in-process embeddings and their raw-text keys; return entries removed.

    The disk cache participates in the data-root lifecycle, but this LRU lives
    outside it. Forget and ingestion-retention paths call this so a deleted
    archive cannot remain reconstructable from process memory.
    """
    with _PROC_CACHE_LOCK:
        removed = len(_PROC_CACHE)
        _PROC_CACHE.clear()
    return removed


class EmbeddingCache:
    """Content-addressed on-disk cache for embeddings.

    Key = ``sha256(namespace \\x00 text)``. Entries are sharded into subdirs by
    the first two hex chars (keeps any one directory small) and written as small
    JSON files via atomic temp-file rename (crash-safe). Tracks hit/miss stats.
    """

    def __init__(self, cache_dir, namespace: str = "default"):
        self.dir = Path(cache_dir)
        self.namespace = namespace
        self.dir.mkdir(parents=True, exist_ok=True)
        self.hits = 0
        self.misses = 0
        self.writes = 0

    def _key(self, text: str) -> str:
        h = hashlib.sha256()
        h.update(self.namespace.encode("utf-8"))
        h.update(b"\x00")
        h.update(text.encode("utf-8"))
        return h.hexdigest()

    def _path(self, key: str) -> Path:
        return self.dir / key[:2] / f"{key}.json"

    def get(self, text: str) -> Optional[list[float]]:
        path = self._path(self._key(text))
        if not path.exists():
            self.misses += 1
            return None
        try:
            vec = json.loads(path.read_text(encoding="utf-8"))["vector"]
            self.hits += 1
            return vec
        except Exception:
            # Corrupt entry — treat as a miss; it will be overwritten.
            self.misses += 1
            return None

    def put(self, text: str, vector: list[float]) -> None:
        key = self._key(text)
        path = self._path(key)
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".json.tmp")
        try:
            tmp.write_text(json.dumps({"vector": vector}), encoding="utf-8")
            os.replace(tmp, path)  # atomic on the same filesystem
            self.writes += 1
        except Exception as e:  # never let a cache write abort an ingest
            logger.warning(f"Embedding cache write failed for {key[:8]}: {e}")
            try:
                tmp.unlink(missing_ok=True)
            except Exception:
                pass

    @property
    def stats(self) -> dict:
        total = self.hits + self.misses
        return {
            "hits": self.hits,
            "misses": self.misses,
            "writes": self.writes,
            "hit_rate": (self.hits / total) if total else 0.0,
        }


@dataclass(frozen=True)
class _ProducedEmbedding:
    vector: list[float]
    namespace: str | None


class _BoundCacheView:
    """Keep archive cache.get compatible while re-resolving the current target."""
    def __init__(self, owner):
        self.owner = owner

    def get(self, text):
        cache = self.owner._cache_for(self.owner._cache_identity())
        return cache.get(text) if cache is not None else None

    @property
    def dir(self):
        """Expose a directory only for the current usable cache identity."""
        cache = self.owner._cache_for(self.owner._cache_identity())
        return cache.dir if cache is not None else None

    @property
    def stats(self):
        with self.owner._cache_lock:
            caches = list(self.owner._cache_stores.values())
        hits = sum(cache.hits for cache in caches)
        misses = sum(cache.misses for cache in caches)
        return {"hits": hits, "misses": misses, "writes": sum(cache.writes for cache in caches),
                "hit_rate": hits / (hits + misses) if hits + misses else 0.0}


class Embedder:
    def __init__(self, backend: str = "ollama", model: str = "nomic-embed-text",
                 cache_dir=None, *, base_url: str = None, http_client=None,
                 max_retries: int = 3, backoff_base: float = 0.5,
                 backoff_max: float = 8.0, max_workers: int = 1, dimension: int = EMBEDDING_DIM):
        self.backend = backend
        self.dimension = dimension   # of the fallback, so that a text without a model still fits the store
        self.model = model
        self.base_url = base_url
        self.max_retries = max_retries
        self.backoff_base = backoff_base
        self.backoff_max = backoff_max
        self.max_workers = max(1, max_workers)
        self._client = None          # owned Ollama SDK client
        self._http_client = http_client  # injectable httpx-like client (lmstudio)
        # Degraded-state latch (log-noise discipline): once the primary backend
        # exhausts retries and we fall back to hash embeddings, warn ONCE with
        # guidance, then stay quiet until it recovers — a fresh install with no
        # embedding model would otherwise flood the log on every embed and look
        # broken when it's actually degrading gracefully.
        self._degraded = False
        self._setup()
        # Namespace the cache by the backend that actually produces vectors, so
        # ollama and hash embeddings are never mixed under one key.
        self._cache_dir = cache_dir
        self._cache_stores = {}
        self._cache_lock = threading.Lock()
        self.cache = _BoundCacheView(self) if cache_dir is not None else None
        # Per-instance hit counter that includes both proc-cache and disk-cache
        # hits so that cache_stats["hits"] remains meaningful even when the
        # in-process LRU absorbs calls before they reach the disk layer.
        self._proc_hits = 0

    def _setup(self):
        if self.backend == "ollama":
            try:
                import ollama

                from agents.core.llm.egress import llm_sync_request_hook
                from agents.core.tls_trust import verify_for

                self._client = ollama.Client(host=os.getenv("OLLAMA_HOST"), timeout=30.0,
                                             follow_redirects=False, trust_env=False,
                                             event_hooks={"request": [llm_sync_request_hook("ollama")]},
                                             verify=verify_for("ollama", os.getenv("OLLAMA_HOST")))
                logger.info(f"Embedder: Ollama/{self.model}")
            except ImportError:
                logger.warning("Ollama not installed, falling back to hash embeddings")
                self.backend = "hash"
            except (ValueError, InvalidURL):
                logger.warning("Invalid embedding client configuration; using hash fallback")
                self.backend = "hash"
        elif self.backend == "lmstudio":
            self.base_url = self.base_url or "http://localhost:1234"
            if self._http_client is None:
                try:
                    from agents.core.llm.egress import llm_sync_client

                    self._http_client = llm_sync_client("lm-studio", base_url=self.base_url,
                                                       timeout=30.0, follow_redirects=False, trust_env=False)
                except ImportError:
                    logger.warning("httpx not installed, falling back to hash embeddings")
                    self.backend = "hash"
                except (ValueError, InvalidURL):
                    logger.warning("Invalid embedding client configuration; using hash fallback")
                    self.backend = "hash"
            embedding_policy.install_hook(self._http_client, "lm-studio")
            logger.info("Embedder: %s", self.backend)
        else:
            logger.info(f"Embedder: {self.backend}")

    @classmethod
    def from_env(cls, cache_dir=None):
        """Build an Embedder from EMBED_* env vars.

        Defaults to LM Studio's OpenAI-compatible ``/v1/embeddings`` endpoint
        (on-theme with the local-first stack); set EMBED_BACKEND=ollama to use a
        dedicated Ollama embedding model instead. Either degrades to the
        deterministic hash embedding if the backend is unreachable, so recall
        never hard-fails. Retries are kept short here because this runs on the
        interactive query path (unlike the bulk ingestion embedder).

        H7.4: when ``cache_dir`` is None, defaults to
        ``memory_logs/embedding_cache/recall`` (relative to the repo root).
        Override with the ``EMBED_CACHE_DIR`` env var."""
        backend = os.getenv("EMBED_BACKEND", "lmstudio")
        model = configured_model(backend)
        base_url = os.getenv("EMBED_BASE_URL", "http://localhost:1234")
        if cache_dir is None:
            _repo_root = Path(__file__).resolve().parent.parent.parent.parent
            _default_cache = data_path("embedding_cache", "recall")
            cache_dir = os.getenv("EMBED_CACHE_DIR") or str(_default_cache)
        return cls(backend=backend, model=model, cache_dir=cache_dir, dimension=vector_size(),
                   base_url=base_url, max_retries=1, backoff_base=0.2, backoff_max=1.0)

    # ── public API ────────────────────────────────────────────────────────────

    def embed(self, text: str, *, required_namespace: str | None = None) -> list[float]:
        """Embed one text (in-process cache → disk cache → backend).

        Checks the bounded in-process LRU first (keyed by target/source+text)
        before touching disk or the network backend.
        """
        if not text or not text.strip():
            return [0.0] * self.dimension
        namespace = self._cache_identity()
        if required_namespace is not None and namespace != required_namespace:
            raise ValueError("embedding destination changed")
        proc_key = (namespace, text)
        cached_proc = _proc_cache_get(proc_key) if namespace is not None else None
        if cached_proc is not None:
            self._proc_hits += 1
            return cached_proc
        cache = self._cache_for(namespace)
        if cache is not None:
            cached_disk = cache.get(text)
            if cached_disk is not None:
                _proc_cache_put(proc_key, cached_disk)
                return cached_disk
        produced = (self._embed_resilient(text) if required_namespace is None else
                    self._embed_resilient(text, required_namespace=required_namespace))
        if required_namespace is not None and produced.namespace != required_namespace:
            # A temporary hash fallback cannot be compared to the stored model vectors.
            raise ValueError("the configured embedding model did not produce this vector")
        self._cache_produced(text, produced)
        return produced.vector

    def embed_batch(self, texts: list[str], *, batch_size: int = 32) -> list[list[float]]:
        """Embed many texts with caching, de-duplication, and parallel misses.

        Returns a list aligned 1:1 with ``texts``. ``batch_size`` bounds how many
        unique misses are dispatched per wave (keeps memory + a remote backend's
        in-flight load in check).
        """
        results: list[Optional[list[float]]] = [None] * len(texts)
        misses: dict[str, list[int]] = {}  # unique text -> positions needing it

        for i, text in enumerate(texts):
            if not text or not text.strip():
                results[i] = [0.0] * self.dimension
                continue
            if self.cache is not None:
                cached = self.cache.get(text)
                if cached is not None:
                    results[i] = cached
                    continue
            misses.setdefault(text, []).append(i)

        unique_texts = list(misses.keys())
        for start in range(0, len(unique_texts), max(1, batch_size)):
            wave = unique_texts[start:start + max(1, batch_size)]
            computed = self._compute_wave(wave)
            for text, produced in zip(wave, computed):
                self._cache_produced(text, produced)
                for pos in misses[text]:
                    results[pos] = produced.vector

        return [r if r is not None else [0.0] * self.dimension for r in results]

    def embed_many(self, messages: list[NormalizedMessage]) -> list[NormalizedMessage]:
        """Embed a list of NormalizedMessages in place (batched + cached)."""
        vectors = self.embed_batch([m.text for m in messages])
        for msg, vec in zip(messages, vectors):
            msg.embedding = vec
        return messages

    @property
    def cache_stats(self) -> Optional[dict]:
        """Return cache statistics.

        ``hits`` combines both proc-cache hits (in-process LRU) and disk-cache
        hits so that callers see the full picture regardless of which layer
        served the request.
        """
        if self.cache is None:
            return None
        stats = dict(self.cache.stats)
        total_hits = stats["hits"] + self._proc_hits
        total = total_hits + stats["misses"]
        stats["hits"] = total_hits
        stats["proc_hits"] = self._proc_hits
        stats["disk_hits"] = stats["hits"] - self._proc_hits
        stats["hit_rate"] = (total_hits / total) if total else 0.0
        return stats

    # ── internals ─────────────────────────────────────────────────────────────

    def _policy_client(self):
        return self._client._client if self.backend == "ollama" and self._client else self._http_client

    def _cache_identity(self):
        if self.backend == "hash":
            size = "" if self.dimension == EMBEDDING_DIM else f":{self.dimension}"
            return f"embedding:v2:hash:{self.model}{size}"
        try:
            provider = "lm-studio" if self.backend == "lmstudio" else "ollama"
            return embedding_policy.describe(self._policy_client(), provider, self.model).namespace
        except Exception:
            return None

    def _cache_for(self, namespace):
        if namespace is None or self._cache_dir is None:
            return None
        with self._cache_lock:
            if namespace not in self._cache_stores:
                if len(self._cache_stores) >= 16:
                    self._cache_stores.clear()
                self._cache_stores[namespace] = EmbeddingCache(self._cache_dir, namespace)
            return self._cache_stores[namespace]

    def _cache_produced(self, text, produced):
        if produced.namespace is None:
            return
        _proc_cache_put((produced.namespace, text), produced.vector)
        cache = self._cache_for(produced.namespace)
        if cache is not None:
            cache.put(text, produced.vector)

    def _compute_wave(self, texts: list[str]) -> list[_ProducedEmbedding]:
        """Compute embeddings for a wave of unique misses, optionally in parallel."""
        if self.max_workers == 1 or len(texts) == 1:
            return [self._embed_resilient(t) for t in texts]
        with ThreadPoolExecutor(max_workers=self.max_workers) as pool:
            return list(pool.map(self._embed_resilient, texts))

    def _embed_resilient(self, text: str, *, required_namespace: str | None = None) -> _ProducedEmbedding:
        """Call the primary backend with retry+backoff; degrade to hash on failure.

        Log-noise discipline: retry attempts log at DEBUG (transient plumbing);
        the *first* fall-through to hash logs ONE actionable WARNING and latches
        the degraded state; while degraded, further fall-throughs log at DEBUG;
        a later success logs a single recovery INFO and clears the latch. This
        keeps a healthy-but-embedding-less install from flooding the log while
        still surfacing the condition once, with guidance.
        """
        last_exc: Optional[Exception] = None
        backend, model = self.backend, self.model
        client = self._client if backend == "ollama" else self._http_client
        wire_client = getattr(client, "_client", None) if backend == "ollama" else client
        provider = "lm-studio" if backend == "lmstudio" else "ollama"
        expected_target = None
        for attempt in range(self.max_retries + 1):
            try:
                if backend == "hash":
                    vec, namespace = self._embed_primary(text), self._cache_identity()
                else:
                    if expected_target is None:
                        expected_target = embedding_policy.describe(wire_client, provider, model)
                        if required_namespace is not None and expected_target.namespace != required_namespace:
                            raise DataHandlingRefused("embedding destination changed")
                    with embedding_policy.request_scope(wire_client, provider, model, expected=expected_target) as target:
                        vec = self._embed_primary(text, backend=backend, model=model, client=client)
                    namespace = target.namespace
                if self._degraded:
                    logger.info(
                        "embedding backend recovered (%s/%s); resuming semantic embeddings",
                        self.backend, self.model,
                    )
                    self._degraded = False
                return _ProducedEmbedding(vec, namespace)
            except DataHandlingRefused as e:
                last_exc = e
                break  # Policy refusal is never a retryable model/network failure.
            except Exception as e:  # rate limit, transient network, model busy…
                last_exc = e
                if attempt < self.max_retries:
                    delay = min(self.backoff_base * (2 ** attempt), self.backoff_max)
                    logger.debug(
                        "embed attempt %s/%s failed (%s), retrying in %.2fs",
                        attempt + 1, self.max_retries + 1, type(e).__name__, delay,
                    )
                    if delay > 0:
                        time.sleep(delay)
        if not self._degraded:
            self._degraded = True
            logger.warning(
                "no embedding model reachable (%s/%s: %s) — using hash fallback; "
                "load an embedding model in LM Studio/Ollama for semantic recall "
                "(further failures in this state log at DEBUG)",
                self.backend, self.model, last_exc,
            )
        else:
            logger.debug("embed still degraded (%s); using hash fallback", last_exc)
        return _ProducedEmbedding(self._embed_hash(text), self._cache_identity() if self.backend == "hash" else None)

    def _embed_primary(self, text: str, *, backend=None, model=None, client=None) -> list[float]:
        """Raw backend call. Ollama may raise (caught by `_embed_resilient`);
        the hash backend is deterministic and never raises."""
        backend = self.backend if backend is None else backend
        model = self.model if model is None else model
        client = (self._client if backend == "ollama" else self._http_client) if client is None else client
        if backend == "ollama" and client:
            response = client.embeddings(model=model, prompt=text[:2048])
            vec = response.get("embedding")
            if not vec:
                raise ValueError("empty embedding from ollama")
            return vec
        if backend == "lmstudio" and client:
            resp = client.post(
                "/v1/embeddings",
                json={"model": model, "input": text[:2048]},
            )
            resp.raise_for_status()
            data = resp.json()
            vec = (data.get("data") or [{}])[0].get("embedding")
            if not vec:
                raise ValueError("empty embedding from lm studio")
            return vec
        return self._embed_hash(text)

    def _embed_hash(self, text: str) -> list[float]:
        text_bytes = text.encode("utf-8")
        if not text_bytes:
            return [0.0] * self.dimension
        vec = [0.0] * self.dimension
        chunk_size = max(1, len(text_bytes) // self.dimension)

        for i in range(self.dimension):
            start = (i * chunk_size) % len(text_bytes)
            end = min(start + chunk_size, len(text_bytes))
            chunk = text_bytes[start:end] if end > start else text_bytes[start:start + 1]
            # Deterministic hash→float for the fallback embedding (not security).
            hash_bytes = hashlib.md5(chunk, usedforsecurity=False).digest()
            vec[i] = (int.from_bytes(hash_bytes[:4], "big") / 2**32) * 2 - 1

        norm = math.sqrt(sum(v * v for v in vec))
        if norm > 0:
            vec = [v / norm for v in vec]
        return vec
