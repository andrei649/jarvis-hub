import hashlib
import heapq
import json
import logging
import time
import uuid
from collections.abc import Callable, Iterator
from typing import Any

import httpx

from agents.core.outbound import sync_client_options

from .store import VectorRecord, VectorStore

logger = logging.getLogger("jarvis.memory.qdrant")


def _recorded(request: httpx.Request, allowed: bool = True) -> None:
    from ..http_client import host_is_local
    from ..observability.egress_monitor import EGRESS_MONITOR, request_port

    url = request.url
    EGRESS_MONITOR.record("search-memory", url.host, request.method, allowed=allowed, local=host_is_local(url.host),
                          port=request_port(url.scheme, url.port))


def _record_id_to_uuid(record_id: str) -> str:
    return str(uuid.uuid5(uuid.NAMESPACE_DNS, record_id))


class QdrantVectorStore(VectorStore):
    def __init__(self, url: str = "http://localhost:6333", collection: str = "jarvis_memory", dimension: int = 768,
                 refused: Callable[[], str | None] = lambda: None):
        self._refused = refused
        self.url = url.rstrip("/")
        self.collection = collection
        self.dimension = dimension
        # Every request is in the record of what leaves the hub, like a plugin's or a model's.
        self._client = httpx.Client(timeout=10.0, event_hooks={"request": [self._may_go]},
                                    **sync_client_options(base_url=self.url))
        self._collection_ready = False
        self.problem: str | None = None      # why nothing is stored or found, for the memory page
        logger.info(f"QdrantVectorStore initialized (url={url}, collection={collection}, dim={dimension})")

    def _may_go(self, request: httpx.Request) -> None:
        """A text or a question goes out only while the owner agrees (``refused``); the rest reads or
        deletes what is there already."""
        why = self._refused() if request.method == "PUT" or request.url.path.endswith("/points/search") else None
        _recorded(request, allowed=not why)
        if why:
            raise PermissionError(why)

    def _ensure_collection(self):
        if self._collection_ready:
            return
        try:
            resp = self._client.get(f"{self.url}/collections/{self.collection}")
            if resp.status_code == 200 and self._right_size(resp):
                self._collection_ready = True
                return
            if self.problem:
                return
        except Exception:
            # Collection-exists probe failed → fall through to create below, which
            # logs the real error if Qdrant is unreachable. Intentionally quiet here.
            pass
        try:
            payload = {
                "vectors": {
                    "size": self.dimension,
                    "distance": "Cosine",
                }
            }
            resp = self._client.put(f"{self.url}/collections/{self.collection}", json=payload)
            if resp.status_code == 200:
                self._collection_ready = True
                logger.info(f"Created Qdrant collection '{self.collection}' (dim={self.dimension})")
            else:
                logger.warning(f"Failed to create Qdrant collection: {resp.status_code} {resp.text}")
        except Exception as exc:
            logger.warning(f"Qdrant unreachable — cannot create collection: {exc}")

    @staticmethod
    def _shape(resp) -> tuple[Any, Any]:
        """``(numbers per vector, how many records)`` of the collection *resp* describes."""
        try:
            result = resp.json().get("result") or {}
            size = (((result.get("config") or {}).get("params") or {}).get("vectors") or {}).get("size")
            return size, result.get("points_count")
        except (AttributeError, ValueError):
            return None, None

    def _wrong_size(self, size: int) -> str:
        return (f"The Qdrant collection {self.collection!r} holds vectors of {size} numbers and this hub makes "
                f"{self.dimension}, so nothing is stored or found. Go back to the earlier embedding model, or set "
                f"VECTOR_DIMENSION={size} if the model gives that many.")

    def texts_in(self, collection: str) -> int:
        """How many records another collection of this service holds; 0 when there is none."""
        try:
            resp = self._client.get(f"{self.url}/collections/{collection}")
            return int(self._shape(resp)[1] or 0) if resp.status_code == 200 else 0
        except Exception:
            return 0

    def answers(self) -> bool:
        """Whether a service is there that this profile can read. One read, whatever it holds."""
        try:
            return self._client.get(f"{self.url}/collections/{self.collection}").status_code in (200, 404)
        except Exception:
            return False

    def trouble(self) -> str | None:
        """Why nothing could be stored or found here now, or None (H045). One read: nothing is made
        or dropped, and the address is named without the user and password it may hold."""
        from urllib.parse import urlsplit

        at = urlsplit(self.url)
        where = f"Qdrant at {at.hostname or 'an address without a host'}{f':{at.port}' if at.port else ''}"
        try:
            resp = self._client.get(f"{self.url}/collections/{self.collection}")
        except Exception as exc:
            return f"{where} does not answer ({type(exc).__name__}). Start it, or check QDRANT_URL."
        if resp.status_code not in (200, 404):
            return f"{where} refused the question with status {resp.status_code}."
        size, points = self._shape(resp) if resp.status_code == 200 else (None, None)
        if type(size) is not int or size == self.dimension or points == 0:
            return None
        return self._wrong_size(size)

    def _right_size(self, resp) -> bool:
        """Whether the collection that is there holds vectors of this store's size. An empty one of another
        size (made for another model) is dropped, to be made anew; one with records stays."""
        size, points = self._shape(resp)
        if type(size) is not int or size == self.dimension:
            self.problem = None
            return True
        if points == 0:
            self._client.delete(f"{self.url}/collections/{self.collection}")
            self.problem = None
            return False
        problem = self._wrong_size(size)
        if problem != self.problem:
            logger.error(problem)
        self.problem = problem
        return False

    def close(self) -> None:
        self._client.close()

    def add(self, record_id: str, vector: list[float], metadata: dict = None):
        if len(vector) != self.dimension:
            raise ValueError(f"Expected dim={self.dimension}, got {len(vector)}")
        try:
            self._ensure_collection()
            point_id = _record_id_to_uuid(record_id)
            payload = {"_record_id": record_id, **(metadata or {})}
            body = {
                "points": [
                    {
                        "id": point_id,
                        "vector": vector,
                        "payload": payload,
                    }
                ]
            }
            resp = self._client.put(
                f"{self.url}/collections/{self.collection}/points",
                json=body,
            )
            if resp.status_code != 200:
                logger.warning(f"Qdrant upsert failed: {resp.status_code} {resp.text}")
        except Exception as exc:
            logger.warning(f"Qdrant add error (degraded): {exc}")

    def search(self, query: list[float], k: int = 5) -> list[dict[str, Any]]:
        try:
            self._ensure_collection()
            body = {
                "vector": query,
                "limit": k,
                "with_payload": True,
            }
            resp = self._client.post(
                f"{self.url}/collections/{self.collection}/points/search",
                json=body,
            )
            if resp.status_code != 200:
                logger.warning(f"Qdrant search failed: {resp.status_code} {resp.text}")
                return []
            results = resp.json().get("result", [])
            return [
                {
                    "id": r["payload"].get("_record_id", str(r["id"])),
                    "score": r["score"],
                    "metadata": {k: v for k, v in r.get("payload", {}).items() if k != "_record_id"},
                    "vector_revision": self._revision(r.get("payload", {})),
                }
                for r in results
            ]
        except Exception as exc:
            logger.warning(f"Qdrant search error (degraded): {exc}")
            return []

    # ── a reviewed change (H605): made only to the record that was shown, and read back ──

    def _ask(self, method: str, path: str, body: dict | None = None) -> dict | None:
        """The answer about this collection's points; None when there is no such record or no
        collection yet. Raises on anything else, unlike :meth:`add` and :meth:`remove`: a change the
        service refused is not reported as made."""
        call = getattr(self._client, method)
        url = f"{self.url}/collections/{self.collection}/points{path}"
        try:
            resp = call(url) if body is None else call(url, json=body)
        except Exception as exc:
            raise RuntimeError(f"Qdrant does not answer ({type(exc).__name__})") from exc
        if resp.status_code == 404:
            return None
        if resp.status_code != 200:
            raise RuntimeError(f"Qdrant refused the request with status {resp.status_code}")
        return resp.json().get("result") or {}

    def _payload(self, record_id: str) -> dict | None:
        point = self._ask("get", f"/{_record_id_to_uuid(record_id)}")
        return None if point is None else point.get("payload") or {}

    def _revision(self, payload: dict) -> str:
        """Tells one version of a record from the next: all that is kept with it, and where."""
        return hashlib.sha256(json.dumps([self.url, self.collection, payload], sort_keys=True).encode()).hexdigest()

    def _scroll(self, only: dict | None = None, *, vectors: bool = False) -> Iterator[dict]:
        """Every point that matches, read a page at a time."""
        ask = {"limit": 256, "with_payload": True, "with_vector": vectors, **({"filter": only} if only else {})}
        while True:
            page = self._ask("post", "/scroll", ask) or {}
            yield from page.get("points", [])
            if page.get("next_page_offset") is None:
                return
            ask["offset"] = page["next_page_offset"]

    def recent(self, k: int) -> list[dict]:
        """The *k* records written or corrected last, without asking for an embedding."""
        def written(point):
            payload = point.get("payload") or {}
            return max([0, *(payload[when] for when in ("created_at", "corrected_at")
                             if type(payload.get(when)) in (int, float))])

        newest = heapq.nlargest(max(0, k), self._scroll(), key=written)
        return [{"id": point["payload"].get("_record_id", str(point["id"])),
                 "metadata": {key: value for key, value in point["payload"].items() if key != "_record_id"},
                 "vector_revision": self._revision(point["payload"])} for point in newest if point.get("payload")]

    def is_current(self, record_id: str, revision: str) -> bool:
        payload = self._payload(record_id)
        return payload is not None and self._revision(payload) == revision

    def change_if_current(self, record_id: str, revision: str, *, text: str | None = None,
                          vector: list[float] | None = None) -> bool:
        """Correct (or, without a text, delete) the record as it was shown; False when it is another by
        now. Raises when the service refused or did not keep the change. Qdrant has no way to compare
        and write in one step: this hub's own writes wait for each other, another program's do not."""
        if (text is None) != (vector is None):
            raise ValueError("text and vector must be supplied together")
        payload = self._payload(record_id)
        if payload is None or self._revision(payload) != revision:
            return False
        if vector is None:
            self.remove_verified(record_id)
            return True
        payload = {**payload, "text": text, "corrected_at": time.time()}
        point = {"id": _record_id_to_uuid(record_id), "vector": vector, "payload": payload}
        self._ask("put", "?wait=true", {"points": [point]})
        if (self._payload(record_id) or {}).get("text") != text:
            raise RuntimeError("Qdrant did not keep the correction")
        return True

    def add_verified(self, record_id: str, vector: list[float], metadata: dict | None = None) -> None:
        """Store the record, and RAISE unless the service gives it back as it was sent."""
        if len(vector) != self.dimension:
            raise ValueError(f"Expected dim={self.dimension}, got {len(vector)}")
        self._ensure_collection()
        payload = json.loads(json.dumps({"_record_id": record_id, **(metadata or {})}))
        self._ask("put", "?wait=true", {"points": [{"id": _record_id_to_uuid(record_id), "vector": vector,
                                                    "payload": payload}]})
        if self._payload(record_id) != payload:
            raise RuntimeError("Qdrant did not keep the record")

    def every(self) -> Iterator[dict]:
        for point in self._scroll(vectors=True):
            payload = point.get("payload") or {}
            yield {"id": payload.get("_record_id", str(point.get("id"))), "vector": point.get("vector") or [],
                   "metadata": {key: value for key, value in payload.items() if key != "_record_id"}}

    def remove_verified(self, record_id: str) -> None:
        self._ask("post", "/delete?wait=true", {"points": [_record_id_to_uuid(record_id)]})
        if self._payload(record_id) is not None:
            raise RuntimeError("Qdrant still holds the record")

    def get(self, record_id: str) -> VectorRecord | None:
        try:
            self._ensure_collection()
            point_id = _record_id_to_uuid(record_id)
            resp = self._client.get(
                f"{self.url}/collections/{self.collection}/points/{point_id}"
            )
            if resp.status_code == 404:
                return None
            if resp.status_code != 200:
                logger.warning(f"Qdrant get failed: {resp.status_code} {resp.text}")
                return None
            result = resp.json().get("result", {})
            if not result:
                return None
            payload = result.get("payload", {})
            metadata = {k: v for k, v in payload.items() if k != "_record_id"}
            return VectorRecord(record_id, result.get("vector", []), metadata)
        except Exception as exc:
            logger.warning(f"Qdrant get error (degraded): {exc}")
            return None

    def clear(self) -> None:
        """Drop the collection, and RAISE if it did not happen.

        Deliberately unlike the rest of this class, which logs "degraded" and carries on
        because a failed read or write costs a stale answer. A failed wipe during
        ``POST /api/admin/forget`` costs the owner a promise: every embedding of every
        thing they asked to be forgotten stays on disk while the API reports success.
        That is the AUDIT-2 finding (adversarial audit 2026-07-25), so this one reports.

        Deleting the collection rather than the points also releases the payload index,
        so nothing survives in a stale segment. ``_ensure_collection`` rebuilds it on the
        next write; a 404 here means it was already gone, which is the desired end state.
        """
        try:
            resp = self._client.delete(f"{self.url}/collections/{self.collection}")
        except Exception as exc:
            raise RuntimeError(
                f"vector-store wipe failed: Qdrant at {self.url} is unreachable ({exc}). "
                "Your embeddings are still there — do not report this forget as complete."
            ) from exc
        if resp.status_code not in (200, 404):
            raise RuntimeError(
                f"vector-store wipe failed: Qdrant returned {resp.status_code} "
                f"deleting collection {self.collection!r}"
            )
        self._collection_ready = False

    def remove(self, record_id: str):
        try:
            self._ensure_collection()
            point_id = _record_id_to_uuid(record_id)
            body = {"points": [point_id]}
            resp = self._client.post(
                f"{self.url}/collections/{self.collection}/points/delete",
                json=body,
            )
            if resp.status_code != 200:
                logger.warning(f"Qdrant delete failed: {resp.status_code} {resp.text}")
        except Exception as exc:
            logger.warning(f"Qdrant remove error (degraded): {exc}")

    def remove_where(self, key: str, value: Any) -> int:
        """Delete every point whose payload ``key`` is ``value``; how many there were.

        Raises like :meth:`clear`, not "degraded": a permanent session delete that left
        the chat's turns in recall would otherwise report success (H218). A 404 means
        there is no collection yet, so nothing to remove.
        """
        only = {"must": [{"key": key, "match": {"value": value}}]}
        points = f"{self.url}/collections/{self.collection}/points"
        try:
            counted = self._client.post(f"{points}/count", json={"filter": only, "exact": True})
            if counted.status_code == 404:
                return 0
            deleted = self._client.post(f"{points}/delete?wait=true", json={"filter": only}) \
                if counted.status_code == 200 else counted
        except Exception as exc:
            raise RuntimeError(
                f"vector-store delete failed: Qdrant at {self.url} is unreachable ({exc})") from exc
        if deleted.status_code != 200:
            raise RuntimeError(
                f"vector-store delete failed: Qdrant returned {deleted.status_code} "
                f"removing {key}={value!r} from {self.collection!r}")
        return int(counted.json().get("result", {}).get("count", 0))

    def records_where(self, key: str, value: Any) -> list[dict] | None:
        """Every point whose payload ``key`` is ``value``; None when the store did not answer."""
        only = {"must": [{"key": key, "match": {"value": value}}]}
        try:
            return [{"id": payload.get("_record_id", str(point.get("id"))), "vector": point.get("vector") or [],
                     "metadata": {k: v for k, v in payload.items() if k != "_record_id"}}
                    for point in self._scroll(only, vectors=True) for payload in (point.get("payload") or {},)]
        except Exception as exc:
            logger.warning(f"Qdrant scroll error (degraded): {exc}")
            return None

    def search_by_sender(self, sender: str, k: int = 10) -> list[dict]:
        try:
            self._ensure_collection()
            body = {
                "filter": {
                    "must": [
                        {"key": "sender", "match": {"value": sender}}
                    ]
                },
                "limit": k * 3,
                "with_payload": True,
                "with_vector": False,
            }
            resp = self._client.post(
                f"{self.url}/collections/{self.collection}/points/scroll",
                json=body,
            )
            if resp.status_code != 200:
                logger.warning(f"Qdrant scroll failed: {resp.status_code} {resp.text}")
                return []
            points = resp.json().get("result", {}).get("points", [])
            results = []
            for p in points:
                payload = p.get("payload", {})
                metadata = {key: val for key, val in payload.items() if key not in ("_record_id", "timestamp")}
                results.append({
                    "id": payload.get("_record_id", str(p["id"])),
                    "metadata": metadata,
                    "timestamp": payload.get("timestamp", 0),
                })
            results.sort(key=lambda r: r["timestamp"], reverse=True)
            return results[:k]
        except Exception as exc:
            logger.warning(f"Qdrant search_by_sender error (degraded): {exc}")
            return []

    def search_by_text_subset(self, query: list[float], sender: str = None, k: int = 5) -> list[dict[str, Any]]:
        try:
            self._ensure_collection()
            body: dict[str, Any] = {
                "vector": query,
                "limit": k * 3,
                "with_payload": True,
            }
            if sender:
                body["filter"] = {
                    "must": [
                        {"key": "sender", "match": {"value": sender}}
                    ]
                }
            resp = self._client.post(
                f"{self.url}/collections/{self.collection}/points/search",
                json=body,
            )
            if resp.status_code != 200:
                logger.warning(f"Qdrant search failed: {resp.status_code} {resp.text}")
                return []
            results = resp.json().get("result", [])
            return [
                {
                    "id": r["payload"].get("_record_id", str(r["id"])),
                    "score": r["score"],
                    "metadata": {key: val for key, val in r.get("payload", {}).items() if key != "_record_id"},
                }
                for r in results[:k]
            ]
        except Exception as exc:
            logger.warning(f"Qdrant search_by_text_subset error (degraded): {exc}")
            return []

    def __len__(self):
        try:
            self._ensure_collection()
            resp = self._client.post(
                f"{self.url}/collections/{self.collection}/points/count",
                json={},
            )
            if resp.status_code == 200:
                return resp.json().get("result", {}).get("count", 0)
        except Exception as exc:
            logger.warning(f"Qdrant count error (degraded): {exc}")
        return 0
