import logging
import uuid
from typing import Any

import httpx

from .store import VectorRecord, VectorStore

logger = logging.getLogger("jarvis.memory.qdrant")


def _record_id_to_uuid(record_id: str) -> str:
    return str(uuid.uuid5(uuid.NAMESPACE_DNS, record_id))


class QdrantVectorStore(VectorStore):
    def __init__(self, url: str = "http://localhost:6333", collection: str = "jarvis_memory", dimension: int = 768):
        self.url = url.rstrip("/")
        self.collection = collection
        self.dimension = dimension
        self._client = httpx.Client(timeout=10.0)
        self._collection_ready = False
        self.problem: str | None = None      # why nothing is stored or found, for the memory page
        logger.info(f"QdrantVectorStore initialized (url={url}, collection={collection}, dim={dimension})")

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

    def _right_size(self, resp) -> bool:
        """Whether the collection that is there holds vectors of this store's size. An empty one of another
        size (made for another model) is dropped, to be made anew; one with records stays."""
        try:
            result = resp.json().get("result") or {}
            size = (((result.get("config") or {}).get("params") or {}).get("vectors") or {}).get("size")
            points = result.get("points_count")
        except (AttributeError, ValueError):
            size = points = None
        if type(size) is not int or size == self.dimension:
            self.problem = None
            return True
        if points == 0:
            self._client.delete(f"{self.url}/collections/{self.collection}")
            self.problem = None
            return False
        problem = (f"The Qdrant collection {self.collection!r} holds vectors of {size} numbers and this hub makes "
                   f"{self.dimension}, so nothing is stored or found. Go back to the earlier embedding model, or set "
                   f"VECTOR_DIMENSION={size} if the model gives that many.")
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
                }
                for r in results
            ]
        except Exception as exc:
            logger.warning(f"Qdrant search error (degraded): {exc}")
            return []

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
        found: list[dict] = []
        offset = None
        try:
            while True:
                answer = self._client.post(f"{self.url}/collections/{self.collection}/points/scroll", json={
                    "filter": only, "limit": 256, "with_payload": True, "with_vector": True,
                    **({"offset": offset} if offset is not None else {})})
                if answer.status_code == 404:
                    return []
                if answer.status_code != 200:
                    return None
                page = answer.json().get("result", {})
                for point in page.get("points", []):
                    payload = point.get("payload") or {}
                    found.append({"id": payload.get("_record_id", str(point.get("id"))),
                                  "vector": point.get("vector") or [],
                                  "metadata": {k: v for k, v in payload.items() if k != "_record_id"}})
                offset = page.get("next_page_offset")
                if offset is None:
                    return found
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
