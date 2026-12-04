"""Bounded, owner-operated portable copies of Workshop boards.

The digest checks file integrity, never authorship. Imported claims remain data.
"""

from __future__ import annotations

import copy
import hashlib
import json
import re
import threading
import time
import uuid
from typing import Any

from agents.core.workshop_studio import (
    CARD_KINDS,
    CONTEXT_REF_KINDS,
    MAX_BOARDS,
    MAX_CARDS_PER_BOARD,
    MAX_COMMENTS_PER_CARD,
    MAX_CONTENT_CHARS,
    MAX_CONTEXT_EXCERPT_CHARS,
    MAX_CONTEXT_TOTAL_CHARS,
    MAX_LINKS_PER_BOARD,
    MAX_VERSIONS_PER_CARD,
    STYLE_PRESETS,
    WorkshopStudioError,
    WorkshopStudioStore,
)

MAX_PACKAGE_BYTES = 2_000_000
_SHA = re.compile(r"[0-9a-f]{64}\Z")
_SRC = re.compile(r"src-[0-9a-f]{32}\Z")


def _json_bytes(value: Any) -> bytes:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")


def _require(condition: bool, reason: str = "invalid_portable_snapshot") -> None:
    if not condition:
        raise WorkshopStudioError(reason, 422)


def _text(value: Any, limit: int, *, required: bool = False) -> str:
    _require(isinstance(value, str) and len(value) <= limit and (not required or bool(value.strip())))
    return value


def _number(value: Any) -> float:
    _require(type(value) in (int, float) and 0 <= value < 10**12)
    return float(value)


def _receipt(raw: Any) -> dict[str, Any] | None:
    if not isinstance(raw, dict):
        return None
    result: dict[str, Any] = {}
    if "instruction" in raw:
        result["instruction"] = _text(raw["instruction"], 2000)
    if "base_version" in raw and raw["base_version"] is not None:
        _require(type(raw["base_version"]) is int and raw["base_version"] > 0)
        result["base_version"] = raw["base_version"]
    if "prior_versions" in raw:
        prior = raw["prior_versions"]
        _require(isinstance(prior, list) and len(prior) <= 6
                 and all(type(v) is int and v > 0 for v in prior) and len(set(prior)) == len(prior))
        result["prior_versions"] = prior
    if "comment_ids" in raw:
        _require(isinstance(raw["comment_ids"], list) and len(raw["comment_ids"]) <= MAX_COMMENTS_PER_CARD)
        result["comment_ids"] = [_text(item, 64, required=True) for item in raw["comment_ids"]]
    sources = raw.get("sources", [])
    _require(isinstance(sources, list) and len(sources) <= 24)
    clean_sources = []
    for source in sources:
        _require(isinstance(source, dict))
        source_id = _text(source.get("source_id"), 40, required=True)
        digest = _text(source.get("sha256"), 64, required=True)
        _require(_SRC.fullmatch(source_id) is not None and _SHA.fullmatch(digest) is not None)
        clean_sources.append({
            "source_id": source_id, "sha256": digest,
            "kind": _text(source.get("kind", "file"), 20),
            "label": _text(source.get("label", "Source"), 120),
            "ref": f"snapshot:{source_id}",
            "start_line": source.get("start_line", 1), "end_line": source.get("end_line", 1),
            "quote": _text(source.get("quote", ""), MAX_CONTEXT_EXCERPT_CHARS),
        })
        _require(type(clean_sources[-1]["start_line"]) is int and type(clean_sources[-1]["end_line"]) is int
                 and 1 <= clean_sources[-1]["start_line"] <= clean_sources[-1]["end_line"] <= 100_000)
    if clean_sources:
        result["sources"] = clean_sources
    return result or None


def _snapshot(board: dict[str, Any]) -> dict[str, Any]:
    refs = []
    for ref in board.get("context_refs", []):
        if "excerpt" not in ref:
            continue  # Metadata-only local pointers cannot be carried as usable sources.
        source_id = ref["source_id"]
        refs.append({"kind": ref["kind"], "ref": f"snapshot:{source_id}", "label": ref["label"],
                     "source_id": source_id, "excerpt": ref["excerpt"]})
    cards = []
    for card in board.get("cards", []):
        versions = []
        for version in card.get("versions", []):
            item = {key: copy.deepcopy(version[key]) for key in ("version", "content", "summary", "created_at")}
            item["claimed_author"] = version.get("claimed_author", version.get("author", ""))
            receipt = _receipt(version.get("source_receipt"))
            if receipt:
                item["source_receipt"] = receipt
            versions.append(item)
        cards.append({"id": card["id"], "kind": card["kind"], "title": card["title"],
                      "col_span": card.get("col_span", 1), "pinned": bool(card.get("pinned")),
                      "versions": versions,
                      "comments": [{"id": row["id"], "anchor": row.get("anchor", "general"),
                                    "text": row["text"], "claimed_author": row.get("claimed_author", row.get("author", "")),
                                    "resolved": bool(row.get("resolved")), "created_at": row.get("created_at", 0)}
                                   for row in card.get("comments", [])]})
    return {"title": board["title"], "goal": board.get("goal", ""),
            "instructions": board.get("instructions", ""), "style_preset": board.get("style_preset", "architect"),
            "context_refs": refs, "cards": cards,
            "links": [{"from_card_id": row["from_card_id"], "to_card_id": row["to_card_id"],
                       "label": row.get("label", "relates")} for row in board.get("links", [])]}


def _manifest(snapshot: dict[str, Any]) -> list[dict[str, str]]:
    return sorted([{"source_id": ref["source_id"], "sha256": hashlib.sha256(ref["excerpt"].encode()).hexdigest()}
                   for ref in snapshot["context_refs"]], key=lambda item: item["source_id"])


def make_package(board: dict[str, Any]) -> tuple[bytes, dict[str, Any]]:
    snapshot = _snapshot(board)
    payload = {"format": "nerva.workshop.portable", "schema": 1, "board": snapshot,
               "source_manifest": _manifest(snapshot)}
    digest = hashlib.sha256(_json_bytes(payload)).hexdigest()
    data = _json_bytes({"payload": payload, "sha256": digest})
    if len(data) > MAX_PACKAGE_BYTES:
        raise WorkshopStudioError("portable_snapshot_too_large", 413)
    return data, _preview(payload, digest, len(data))


def _preview(payload: dict[str, Any], digest: str, size: int) -> dict[str, Any]:
    board = payload["board"]
    return {"title": board["title"], "sha256": digest, "bytes": size,
            "card_count": len(board["cards"]), "version_count": sum(len(c["versions"]) for c in board["cards"]),
            "source_manifest": payload["source_manifest"],
            "cards": [{"title": c["title"], "kind": c["kind"], "versions": len(c["versions"]),
                       "latest_excerpt": c["versions"][-1]["content"][:240]} for c in board["cards"]],
            "source_labels": [next(r["label"] for r in board["context_refs"] if r["source_id"] == item["source_id"])
                              for item in payload["source_manifest"]],
            "origin_verified": False}


def inspect_package(data: bytes) -> tuple[dict[str, Any], dict[str, Any]]:
    _require(len(data) <= MAX_PACKAGE_BYTES, "portable_snapshot_too_large")
    try:
        envelope = json.loads(data)
    except (UnicodeDecodeError, ValueError, RecursionError) as exc:
        raise WorkshopStudioError("invalid_portable_snapshot", 422) from exc
    _require(isinstance(envelope, dict) and set(envelope) == {"payload", "sha256"})
    payload, digest = envelope["payload"], envelope["sha256"]
    _require(isinstance(payload, dict) and set(payload) == {"format", "schema", "board", "source_manifest"})
    _require(payload["format"] == "nerva.workshop.portable" and type(payload["schema"]) is int
             and payload["schema"] == 1)
    _require(isinstance(digest, str) and _SHA.fullmatch(digest) is not None)
    _require(hashlib.sha256(_json_bytes(payload)).hexdigest() == digest, "portable_digest_mismatch")
    board = payload["board"]
    _require(isinstance(board, dict) and set(board) == {"title", "goal", "instructions", "style_preset", "context_refs", "cards", "links"})
    _text(board["title"], 140, required=True)
    _text(board["goal"], 600)
    _text(board["instructions"], 2000)
    _require(isinstance(board["style_preset"], str) and board["style_preset"] in STYLE_PRESETS)
    refs = board["context_refs"]
    _require(isinstance(refs, list) and len(refs) <= 24)
    source_ids: set[str] = set()
    total = 0
    for ref in refs:
        _require(isinstance(ref, dict) and set(ref) == {"kind", "ref", "label", "source_id", "excerpt"})
        source_id = _text(ref["source_id"], 40, required=True)
        _require(_SRC.fullmatch(source_id) is not None and source_id not in source_ids)
        source_ids.add(source_id)
        _require(ref["kind"] in CONTEXT_REF_KINDS and ref["ref"] == f"snapshot:{source_id}")
        _text(ref["label"], 120)
        total += len(_text(ref["excerpt"], MAX_CONTEXT_EXCERPT_CHARS))
    _require(total <= MAX_CONTEXT_TOTAL_CHARS)
    _require(payload["source_manifest"] == _manifest(board), "portable_manifest_mismatch")
    cards = board["cards"]
    _require(isinstance(cards, list) and len(cards) <= MAX_CARDS_PER_BOARD)
    card_ids: set[str] = set()
    all_comment_ids: set[str] = set()
    for card in cards:
        _require(isinstance(card, dict) and set(card) == {"id", "kind", "title", "col_span", "pinned", "versions", "comments"})
        card_id = _text(card["id"], 64, required=True)
        _require(card_id not in card_ids and card["kind"] in CARD_KINDS)
        card_ids.add(card_id)
        _text(card["title"], 140, required=True)
        _require(type(card["col_span"]) is int and card["col_span"] in (1, 2) and type(card["pinned"]) is bool)
        versions = card["versions"]
        _require(isinstance(versions, list) and 1 <= len(versions) <= MAX_VERSIONS_PER_CARD)
        prior = 0
        for version in versions:
            _require(isinstance(version, dict) and set(version) in ({"version", "content", "summary", "created_at", "claimed_author"},
                                                                     {"version", "content", "summary", "created_at", "claimed_author", "source_receipt"}))
            _require(type(version["version"]) is int and version["version"] > prior)
            prior = version["version"]
            _text(version["content"], MAX_CONTENT_CHARS)
            _text(version["summary"], 200)
            _text(version["claimed_author"], 80)
            _number(version["created_at"])
            if "source_receipt" in version:
                _require(_receipt(version["source_receipt"]) == version["source_receipt"])
        comments = card["comments"]
        _require(isinstance(comments, list) and len(comments) <= MAX_COMMENTS_PER_CARD)
        for comment in comments:
            _require(isinstance(comment, dict) and set(comment) == {"id", "anchor", "text", "claimed_author", "resolved", "created_at"})
            comment_id = _text(comment["id"], 64, required=True)
            _require(comment_id not in all_comment_ids and type(comment["resolved"]) is bool)
            all_comment_ids.add(comment_id)
            _text(comment["anchor"], 120)
            _text(comment["text"], 1000, required=True)
            _text(comment["claimed_author"], 80)
            _number(comment["created_at"])
    links = board["links"]
    _require(isinstance(links, list) and len(links) <= MAX_LINKS_PER_BOARD)
    for link in links:
        _require(isinstance(link, dict) and set(link) == {"from_card_id", "to_card_id", "label"})
        _require(isinstance(link["from_card_id"], str) and isinstance(link["to_card_id"], str)
                 and link["from_card_id"] in card_ids and link["to_card_id"] in card_ids
                 and link["from_card_id"] != link["to_card_id"])
        _text(link["label"], 60)
    return payload, _preview(payload, digest, len(data))


def import_package(store: WorkshopStudioStore, data: bytes, expected_sha256: str) -> dict[str, Any]:
    payload, preview = inspect_package(data)
    _require(preview["sha256"] == expected_sha256, "portable_digest_mismatch")
    source_map: dict[str, str] = {}
    comment_map: dict[str, str] = {}
    card_map: dict[str, str] = {}
    raw = payload["board"]
    for ref in raw["context_refs"]:
        source_map[ref["source_id"]] = "src-" + uuid.uuid4().hex
    for card in raw["cards"]:
        card_map[card["id"]] = "card-" + uuid.uuid4().hex[:10]
        for comment in card["comments"]:
            comment_map[comment["id"]] = "cmt-" + uuid.uuid4().hex[:8]
    refs = store._sanitize_context_refs([
        {"kind": ref["kind"], "ref": f"snapshot:{source_map[ref['source_id']]}", "label": ref["label"],
         "source_id": source_map[ref["source_id"]], "excerpt": ref["excerpt"]}
        for ref in raw["context_refs"]
    ])
    cards = []
    for card in raw["cards"]:
        versions = []
        for version in card["versions"]:
            entry = {key: version[key] for key in ("version", "content", "summary", "created_at")}
            entry["author"] = "imported:unverified"
            entry["claimed_author"] = version["claimed_author"]
            if "source_receipt" in version:
                receipt = copy.deepcopy(version["source_receipt"])
                receipt["comment_ids"] = [comment_map.get(value, "unmatched-import-comment") for value in receipt.get("comment_ids", [])]
                for source in receipt.get("sources", []):
                    source_id = source["source_id"]
                    source_map.setdefault(source_id, "src-" + uuid.uuid4().hex)
                    source["source_id"] = source_map[source_id]
                    source["ref"] = f"snapshot:{source['source_id']}"
                receipt["imported_unverified"] = True
                entry["source_receipt"] = receipt
            versions.append(entry)
        cards.append({"id": card_map[card["id"]], "kind": card["kind"], "title": card["title"],
                      "col_span": card["col_span"], "pinned": card["pinned"], "versions": versions,
                      "comments": [{"id": comment_map[row["id"]], "anchor": row["anchor"], "text": row["text"],
                                    "author": "imported:unverified", "claimed_author": row["claimed_author"],
                                    "resolved": row["resolved"], "created_at": row["created_at"]}
                                   for row in card["comments"]]})
    links = store._sanitize_links([
        {"from_card_id": card_map[row["from_card_id"]], "to_card_id": card_map[row["to_card_id"]], "label": row["label"]}
        for row in raw["links"]
    ], set(card_map.values()))
    now = time.time()
    board = {"id": "board-" + uuid.uuid4().hex[:10], "title": raw["title"], "goal": raw["goal"],
             "instructions": raw["instructions"], "style_preset": raw["style_preset"],
             "context_refs": refs, "cards": cards, "links": links,
             "created_at": now, "updated_at": now, "imported_unverified": True,
             "portable_sha256": preview["sha256"]}
    with store._lock:
        state = store._load_unlocked()
        if len(state["boards"]) >= MAX_BOARDS:
            raise WorkshopStudioError("board_limit_reached", 409)
        state["boards"].insert(0, board)
        store._save_unlocked(state)
    return store.get_board(board["id"])


class SnapshotCache:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._items: dict[str, tuple[float, bytes, dict[str, Any]]] = {}

    def add(self, data: bytes, preview: dict[str, Any]) -> str:
        now = time.monotonic()
        token = uuid.uuid4().hex
        with self._lock:
            self._items = {key: row for key, row in self._items.items() if row[0] > now}
            if len(self._items) >= 8:
                self._items.pop(next(iter(self._items)))
            self._items[token] = (now + 600, data, preview)
        return token

    def get(self, token: str) -> tuple[bytes, dict[str, Any]]:
        with self._lock:
            row = self._items.get(token)
        if row is None or row[0] <= time.monotonic():
            raise WorkshopStudioError("portable_snapshot_expired", 404)
        return row[1], row[2]


snapshot_cache = SnapshotCache()
