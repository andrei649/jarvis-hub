"""Bounded retained-text document shared by the hub and CLI."""

from __future__ import annotations

import json
import re
from typing import Any

from agents.core.validation import is_valid_session_id as valid_session_id

MAX_TRANSCRIPT_TURNS = 100
MAX_TRANSCRIPT_BYTES = 2 * 1024 * 1024
ARCHIVE_ORIGINS = ("manual", "auto_idle", "imported")
PROJECT_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,128}$")


def project_transcript(raw: Any, session_id: str, *, transfer: bool = False) -> dict:
    """Validate required known fields and copy only the public text and requested placement."""
    invalid = "Invalid retained session transcript received from the hub"
    if (not valid_session_id(session_id) or not isinstance(raw, dict)
            or type(raw.get("schema_version")) is not int or raw["schema_version"] != (2 if transfer else 1)
            or raw.get("session_id") != session_id
            or raw.get("scope") != "retained_current_history"
            or raw.get("redacted") is not True
            or not isinstance(raw.get("turns"), list)
            or len(raw["turns"]) > MAX_TRANSCRIPT_TURNS
            or type(raw.get("turn_count")) is not int
            or raw["turn_count"] != len(raw["turns"])):
        raise ValueError(invalid)
    turns = []
    for turn in raw["turns"]:
        if (not isinstance(turn, dict) or turn.get("role") not in ("user", "assistant")
                or not isinstance(turn.get("content"), str)
                or not isinstance(turn.get("timestamp"), str)
                or "agent_id" not in turn
                or not (turn["agent_id"] is None or isinstance(turn["agent_id"], str))):
            raise ValueError(invalid)
        if any(isinstance(turn[field], str) and len(turn[field]) > MAX_TRANSCRIPT_BYTES
               for field in ("content", "timestamp", "agent_id")):
            raise ValueError(invalid)
        turns.append({field: turn[field] for field in ("role", "content", "agent_id", "timestamp")})
        cut = turn.get("interrupted_reply")
        if cut is not None and not transfer:       # H678: this question has no whole answer
            if (turn["role"] != "user" or not isinstance(cut, dict) or not isinstance(cut.get("text"), str)
                    or len(cut["text"]) > MAX_TRANSCRIPT_BYTES or type(cut.get("truncated")) is not bool):
                raise ValueError(invalid)
            turns[-1]["interrupted_reply"] = {"text": cut["text"], "truncated": cut["truncated"]}
    document = {"schema_version": 1, "session_id": session_id,
                "scope": "retained_current_history", "redacted": True,
                "turn_count": len(turns), "turns": turns}
    if transfer:
        placement = raw.get("placement")
        required = {"title", "pinned", "archived"}
        allowed = required | {"archive_origin", "project_id"}
        if (not isinstance(placement, dict) or not required <= set(placement) <= allowed
                or type(placement["pinned"]) is not bool or type(placement["archived"]) is not bool
                or (placement["title"] is not None and not isinstance(placement["title"], str))):
            raise ValueError(invalid)
        if "archive_origin" in placement:
            origin = placement["archive_origin"]
            if origin is not None and (origin not in ARCHIVE_ORIGINS or not placement["archived"]):
                raise ValueError(invalid)
        if "project_id" in placement:
            project_id = placement["project_id"]
            if project_id is not None and (not isinstance(project_id, str)
                                           or PROJECT_ID_RE.fullmatch(project_id) is None):
                raise ValueError(invalid)
        document.update(schema_version=2, placement=dict(placement))
    # Bound the compact UTF-8 projection, never untrusted unknown fields.
    encode_document(document)
    return document


def encode_document(document: dict) -> bytes:
    data = json.dumps(document, ensure_ascii=False, allow_nan=False,
                      separators=(",", ":")).encode("utf-8")
    if len(data) > MAX_TRANSCRIPT_BYTES:
        raise ValueError("Invalid retained session transcript received from the hub")
    return data
