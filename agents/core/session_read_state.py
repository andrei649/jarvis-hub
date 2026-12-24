"""Owner read state for the latest retained assistant reply of one session instance."""

import hashlib
import hmac
import json
import secrets

from .session_continuation import ContinuationRefused, _load_locked, history_identity

# A preview expires on hub restart. Never expose a guessable digest of unredacted text.
_REVIEW_KEY = secrets.token_bytes(32)


def _latest(turns):
    # The retained index shifts when a new question evicts the oldest turn.
    for turn in reversed(turns):
        if turn["role"] == "assistant":
            return [turn.get("agent_id"), turn["timestamp"], turn["content"]]
    return None


def _revision(instance, digest, marker):
    data = json.dumps([instance, digest, marker]).encode()
    return hmac.digest(_REVIEW_KEY, data, "sha256").hex()


def read_state_locked(db, sid, instance, turns, change=None):
    if history_identity(db, sid)[0] != instance:
        raise ContinuationRefused("history_identity_changed")
    latest = _latest(turns)
    if latest is None:
        if change is not None:
            raise ContinuationRefused("reply_changed")
        return {"read_state": "empty", "read_revision": None}

    digest = hashlib.sha256(json.dumps([instance, latest]).encode()).hexdigest()
    (marker,) = db.execute(
        "SELECT read_marker FROM session_history_instances WHERE session_id=?", (sid,)
    ).fetchone()
    revision = _revision(instance, digest, marker)
    if change is not None:
        if not hmac.compare_digest(change.revision, revision):
            raise ContinuationRefused("reply_changed")
        state = "read" if change.read else "unread"
        marker = json.dumps([digest, state, secrets.token_hex(16)])
        db.execute(
            "UPDATE session_history_instances SET read_marker=? WHERE session_id=? AND instance_id=?",
            (marker, sid, instance),
        )
        revision = _revision(instance, digest, marker)
    elif marker is not None:
        saved, state, _ = json.loads(marker)
        if state not in ("read", "unread"):
            raise ContinuationRefused("invalid_read_marker")
        if saved != digest:
            state = "unread"
    else:
        # A carried reply is neither a fresh notification nor proof that the owner read it.
        seed = db.execute(
            "SELECT seed_json,seed_sha256 FROM session_continuations WHERE session_id=? AND instance_id=? "
            "UNION ALL SELECT seed_json,seed_sha256 FROM session_imports WHERE session_id=? AND instance_id=? LIMIT 1",
            (sid, instance, sid, instance),
        ).fetchone()
        if seed and hashlib.sha256(seed[0].encode()).hexdigest() != seed[1]:
            raise ContinuationRefused("invalid_history")
        carried = db.execute(
            "SELECT json_extract(metadata,'$.branch_from.carried_reply') FROM sessions "
            "WHERE id=? AND json_valid(metadata)", (sid,)).fetchone()
        copied = bool(carried and carried[0]) and carried[0] == hashlib.sha256(json.dumps(latest).encode()).hexdigest()
        state = "unmarked" if copied or (seed and _latest(json.loads(seed[0])) == latest) else "unread"
    return {"read_state": state, "read_revision": revision}


async def mark_reply(orch, sid, change):
    from .session_transcript import reviewed_transcript

    async with reviewed_transcript(orch, sid, page=True) as (_, expected, history):
        cp = orch.checkpoints
        # A stale in-memory view must not acknowledge a different reply saved by another writer.
        if _latest(_load_locked(orch, sid, saved_only=True)) != _latest(history):
            raise ContinuationRefused("reply_changed")
        with cp._lock, cp._conn as db:
            db.execute("BEGIN IMMEDIATE")
            result = read_state_locked(db, sid, expected[1], history, change)
        return {"session_id": sid, **result}
