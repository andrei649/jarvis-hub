"""H512: one row per repeated admission per window; every wrong secret is its own row.

A guard admits every request, so a browser polling the HUD used to append one
identical ``auth_success`` row per request. The chain filled with copies, and a
burst of them could take all 64 queue slots, so a failure submitted during the
burst was dropped. These checks pin the merge rules: an identical per-request
admission (same tier, reason, client, surface and audit chain) is written once
per window, wrong secrets and explicit sign-in/sign-out or credential changes are
never merged, a failure lets that client's next admission through, and the
merge table is bounded and holds only already-sanitized fields. Refusals other than a
wrong secret are merged with a count: tests/test_h512_every_signin_decision.py.
"""

import sys
from pathlib import Path

repo_root = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(repo_root))
sys.path.insert(0, str(repo_root / "agents"))

import json  # noqa: E402
import threading  # noqa: E402
from types import SimpleNamespace  # noqa: E402

import pytest  # noqa: E402
from fastapi import HTTPException  # noqa: E402

from agents.core.security import auth_audit  # noqa: E402
from agents.core.security import token_store as token_store_mod  # noqa: E402
from agents.core.security.audit import AuditLogger  # noqa: E402
from agents.core.security.token_store import TokenStore  # noqa: E402


class Request:
    def __init__(self, headers=None, host="10.0.0.9"):
        self.headers = headers or {}
        self.client = type("Client", (), {"host": host})()


class Clock:
    """A controllable monotonic clock for the merge window."""

    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


@pytest.fixture
def hub(tmp_path, monkeypatch):
    from agents import web

    auth_audit.flush_pending()  # the queue-count checks below start from an empty queue
    audit = AuditLogger(db_path=str(tmp_path / "audit.db"))
    store = TokenStore(db_path=str(tmp_path / "tokens.db"), audit_sink=audit)
    clock = Clock()
    monkeypatch.setattr(token_store_mod, "_store", store)
    monkeypatch.setattr(auth_audit, "_resolve_sink", lambda: audit)
    monkeypatch.setattr(auth_audit, "_active_sink", lambda: audit)
    monkeypatch.setattr(auth_audit, "_dedup_clock", clock, raising=False)
    monkeypatch.setattr(web, "ADMIN_TOKEN", "")
    monkeypatch.setattr(web, "USER_TOKEN", "")
    monkeypatch.delenv("JARVIS_ADMIN_TOKEN", raising=False)
    monkeypatch.delenv("JARVIS_USER_TOKEN", raising=False)
    web._CONFIGURED_SCOPES.clear()
    yield SimpleNamespace(web=web, store=store, audit=audit, clock=clock)
    auth_audit.flush_pending()
    store.close()


def _auth_rows(audit):
    """Authentication rows oldest first as (kind, tier:reason, client)."""
    auth_audit.flush_pending()
    assert audit.verify_chain() == (True, None)
    rows = [r for r in reversed(audit.query(limit=500)) if r.event_type.value.startswith("auth_")]
    return [(r.event_type.value, r.action_taken, json.loads(r.content_preview)["client"])
            for r in rows]


def _blocking_sink(audit):
    entered = threading.Event()
    release = threading.Event()

    class Blocking:
        def log(self, event):
            entered.set()
            release.wait(timeout=5)
            audit.log(event)

    return Blocking(), entered, release


async def test_repeated_admission_is_one_row_per_window(hub):
    token = hub.store.issue("user")
    ok = Request({"x-user-token": token})
    for _ in range(5):
        await hub.web._user_guard(ok)
    assert _auth_rows(hub.audit) == [("auth_success", "user:credential", "10.0.0.9")]
    # Merged admissions do not stretch the window: it runs from the written row.
    hub.clock.now += auth_audit._DEDUP_WINDOW - 1
    await hub.web._user_guard(ok)
    assert len(_auth_rows(hub.audit)) == 1
    hub.clock.now += 1
    for _ in range(3):
        await hub.web._user_guard(ok)
    assert _auth_rows(hub.audit) == [("auth_success", "user:credential", "10.0.0.9")] * 2


async def test_every_wrong_secret_is_written(hub):
    hub.store.issue("user")
    for _ in range(4):
        with pytest.raises(HTTPException) as denial:
            await hub.web._user_guard(Request({"x-user-token": "wrong-user-secret"}))
        assert denial.value.status_code == 401
    assert _auth_rows(hub.audit) == [("auth_failure", "user:invalid", "10.0.0.9")] * 4
    assert b"wrong-user-secret" not in hub.audit._db_path.read_bytes()


async def test_a_failure_lets_that_clients_next_admission_through(hub):
    token = hub.store.issue("user")
    ok = Request({"x-user-token": token})
    await hub.web._user_guard(ok)
    await hub.web._user_guard(ok)
    with pytest.raises(HTTPException):
        await hub.web._user_guard(Request({"x-user-token": "wrong-user-secret"}, host="10.0.0.5"))
    await hub.web._user_guard(ok)  # another address failed: still merged
    with pytest.raises(HTTPException):
        await hub.web._user_guard(Request({"x-user-token": "wrong-user-secret"}))
    await hub.web._user_guard(ok)  # failed, then admitted: always visible
    await hub.web._user_guard(ok)
    assert _auth_rows(hub.audit) == [
        ("auth_success", "user:credential", "10.0.0.9"),
        ("auth_failure", "user:invalid", "10.0.0.5"),
        ("auth_failure", "user:invalid", "10.0.0.9"),
        ("auth_success", "user:credential", "10.0.0.9"),
    ]


async def test_distinct_admissions_are_each_written_once(hub):
    user = hub.store.issue("user")
    admin = hub.store.issue("admin")
    for _ in range(3):
        await hub.web._user_guard(Request({"x-user-token": user}))
        await hub.web._user_guard(Request({"x-user-token": user}, host="10.0.0.10"))
        await hub.web._user_guard(Request({"x-admin-token": admin}))
        await hub.web._admin_guard(Request({"x-admin-token": admin}))
        auth_audit.submit_auth_event(
            "auth_success", tier="user", reason="credential", client="10.0.0.9", surface="mcp")
    auth_audit.flush_pending()
    rows = [json.loads(r.content_preview) for r in reversed(hub.audit.query(limit=100))
            if r.event_type.value == "auth_success"]
    assert rows == [
        {"tier": "user", "outcome": "success", "reason": "credential", "client": "10.0.0.9"},
        {"tier": "user", "outcome": "success", "reason": "credential", "client": "10.0.0.10"},
        {"tier": "user", "outcome": "success", "reason": "admin_credential", "client": "10.0.0.9"},
        {"tier": "admin", "outcome": "success", "reason": "credential", "client": "10.0.0.9"},
        {"tier": "user", "outcome": "success", "reason": "credential", "client": "10.0.0.9",
         "surface": "mcp"},
    ]


def test_sign_in_sign_out_and_credential_changes_are_never_merged(hub):
    for _ in range(2):
        auth_audit.submit_auth_event("auth_success", tier="admin", reason="sign_in", client="10.0.0.9")
        auth_audit.submit_auth_event("auth_success", tier="admin", reason="sign_out", client="10.0.0.9")
        auth_audit.submit_auth_event("token_issued", tier="user", reason="issue", count=1)
        auth_audit.submit_auth_event("token_revoked", tier="admin", reason="sign_out", count=1)
    auth_audit.flush_pending()
    assert [(r.event_type.value, r.action_taken) for r in reversed(hub.audit.query(limit=50))] == [
        ("auth_success", "admin:sign_in"), ("auth_success", "admin:sign_out"),
        ("token_issued", "user:issue"), ("token_revoked", "admin:sign_out"),
    ] * 2


def test_racing_identical_admissions_write_one_row(hub):
    barrier = threading.Barrier(8)

    def admit():
        barrier.wait(timeout=5)
        auth_audit.submit_auth_event(
            "auth_success", tier="user", reason="local_bypass", client="127.0.0.1")

    threads = [threading.Thread(target=admit) for _ in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=5)
    assert not any(thread.is_alive() for thread in threads)
    assert _auth_rows(hub.audit) == [("auth_success", "user:local_bypass", "127.0.0.1")]


def test_a_burst_of_identical_admissions_cannot_crowd_out_a_failure(hub, monkeypatch):
    blocking, entered, release = _blocking_sink(hub.audit)
    monkeypatch.setattr(auth_audit, "_active_sink", lambda: blocking)
    try:
        auth_audit.submit_auth_event("auth_failure", tier="user", reason="missing", client="10.0.0.7")
        assert entered.wait(timeout=2)
        for _ in range(200):
            auth_audit.submit_auth_event(
                "auth_success", tier="user", reason="session", client="10.0.0.9")
        auth_audit.submit_auth_event("auth_failure", tier="admin", reason="invalid", client="10.0.0.8")
        assert auth_audit._queue.unfinished_tasks == 3
    finally:
        release.set()
        auth_audit.flush_pending()
    assert _auth_rows(hub.audit) == [
        ("auth_failure", "user:missing", "10.0.0.7"),
        ("auth_success", "user:session", "10.0.0.9"),
        ("auth_failure", "admin:invalid", "10.0.0.8"),
    ]


def test_an_admission_dropped_at_the_queue_cap_is_written_next_time(hub, monkeypatch):
    blocking, entered, release = _blocking_sink(hub.audit)
    monkeypatch.setattr(auth_audit, "_active_sink", lambda: blocking)
    try:
        for _ in range(64):
            auth_audit.submit_auth_event("auth_failure", tier="admin", reason="invalid", client="10.0.0.7")
        assert entered.wait(timeout=2)
        assert auth_audit._queue.unfinished_tasks == 64
        auth_audit.submit_auth_event("auth_success", tier="user", reason="session", client="10.0.0.9")
        assert auth_audit._queue.unfinished_tasks == 64
    finally:
        release.set()
        auth_audit.flush_pending()
    auth_audit.submit_auth_event("auth_success", tier="user", reason="session", client="10.0.0.9")
    rows = _auth_rows(hub.audit)
    assert rows.count(("auth_success", "user:session", "10.0.0.9")) == 1
    assert rows.count(("auth_failure", "admin:invalid", "10.0.0.7")) == 64


@pytest.mark.parametrize("shared_address", [False, True])
def test_each_audit_chain_gets_its_own_first_admission(hub, tmp_path, monkeypatch, shared_address):
    other = AuditLogger(db_path=str(tmp_path / "other.db"))
    active = [hub.audit]
    monkeypatch.setattr(auth_audit, "_active_sink", lambda: active[0])
    if shared_address:
        # A replaced chain can reuse a collected one's address: identity, not the
        # address, decides whether an earlier row went to this chain.
        monkeypatch.setattr(auth_audit, "id", lambda _obj: 4242, raising=False)
    for sink in (hub.audit, other):
        active[0] = sink
        for _ in range(2):
            auth_audit.submit_auth_event(
                "auth_success", tier="admin", reason="session", client="10.0.0.9")
    assert _auth_rows(hub.audit) == [("auth_success", "admin:session", "10.0.0.9")]
    assert _auth_rows(other) == [("auth_success", "admin:session", "10.0.0.9")]


def test_a_sink_without_weak_references_is_never_merged(hub, monkeypatch):
    seen = []
    sink = SimpleNamespace(log=seen.append)
    monkeypatch.setattr(auth_audit, "_active_sink", lambda: sink)
    for _ in range(3):
        auth_audit.submit_auth_event("auth_success", tier="user", reason="session", client="10.0.0.9")
    auth_audit.flush_pending()
    assert [event.action_taken for event in seen] == ["user:session"] * 3


def test_the_merge_table_is_bounded_and_keeps_no_credential(hub):
    canary = "merge-table-credential-canary"
    extra = 40
    for i in range(auth_audit._DEDUP_MAX + extra):
        auth_audit.submit_auth_event(
            "auth_success", tier="user", reason="credential",
            client=f"10.1.{i // 200}.{i % 200 + 1}", token=canary, authorization=canary)
        if i % 32 == 31:
            auth_audit.flush_pending()
    assert len(auth_audit._dedup) <= auth_audit._DEDUP_MAX
    assert canary not in repr(auth_audit._dedup)
    # The oldest entry was evicted, so that client's next admission is written again:
    # a full table only ever costs an extra row, never a missing one.
    auth_audit.submit_auth_event("auth_success", tier="user", reason="credential", client="10.1.0.1")
    rows = _auth_rows(hub.audit)
    assert len(rows) == auth_audit._DEDUP_MAX + extra + 1
    assert rows[0] == rows[-1] == ("auth_success", "user:credential", "10.1.0.1")
    assert canary.encode() not in hub.audit._db_path.read_bytes()
