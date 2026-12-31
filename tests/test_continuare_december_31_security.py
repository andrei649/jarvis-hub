"""Regression tests for December 31 security, mediation, keychain, and memory repairs."""

from __future__ import annotations

import base64
import secrets
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from fastapi import FastAPI

from agents.core import env_provenance, paths, settings_db
from agents.core.approval_commands import approve_command
from agents.core.autonomy import mediation_preflight
from agents.core.autonomy.mediation import DetachedHMACSigner
from agents.core.autonomy.mediation_head_store import make_task_mediation_anchor
from agents.core.autonomy.policy import AutonomyPolicy
from agents.core.autonomy.queue import TaskQueue, TaskQueueError
from agents.core.autonomy.worker import AutonomyWorker
from agents.core.commands import Principal
from agents.core.kernel import Decision, Verdict
from agents.core.memory import store as memory_store
from agents.core.routers import autonomy as autonomy_routes
from agents.core.routers._deps import admin_guard
from agents.core.secrets import SecretStore
from agents.core.security import key_places, os_keychain
from agents.core.security.anchor import IntentLog
from agents.core.security.audit import AuditLogger
from agents.core.security.os_keychain import KeychainError
from agents.core.security.types import SecurityEvent, SecurityEventType


def test_memory_store_without_argument_ignores_install_checkout_when_custom_root_or_frozen(
    tmp_path, monkeypatch
):
    fake_shipped = tmp_path / "install_bundle" / "agents" / "data" / "memory.db"
    fake_shipped.parent.mkdir(parents=True, exist_ok=True)
    fake_shipped.write_bytes(b"")

    monkeypatch.setattr(memory_store, "_SHIPPED_CHECKOUT_DB", fake_shipped)
    monkeypatch.setattr(memory_store, "_IN_THE_CHECKOUT", fake_shipped)

    # Custom JARVIS_HOME outside the installation checkout must write only under JARVIS_HOME.
    data_dir = tmp_path / "owner_data"
    monkeypatch.setenv("JARVIS_HOME", str(data_dir))
    monkeypatch.delenv("JARVIS_PROFILE", raising=False)
    resolved = memory_store.facts_path()
    assert resolved == data_dir / "memory.db"
    ms = memory_store.MemoryStore()
    assert ms._path == data_dir / "memory.db"

    # Frozen packaged installation also never opens the bundle checkout file.
    monkeypatch.setattr(paths, "is_frozen", lambda: True)
    assert memory_store.facts_path() != fake_shipped


@pytest.mark.parametrize("as_passphrase", [False, True])
def test_jarvis_secret_key_in_env_file_moves_cleanly_into_keychain(
    tmp_path, monkeypatch, as_passphrase
):
    ring: dict[tuple[str, str], str] = {}
    monkeypatch.setattr(os_keychain, "here", lambda: {"test-ring": ""})
    monkeypatch.setattr(os_keychain, "label", lambda name: "the test keychain")
    monkeypatch.setattr(
        os_keychain,
        "put",
        lambda name, item, value: ring.__setitem__((name, item), value),
    )

    def _get(name: str, item: str) -> str:
        if (name, item) not in ring:
            raise KeychainError("missing item")
        return ring[(name, item)]

    monkeypatch.setattr(os_keychain, "get", _get)
    monkeypatch.setattr(os_keychain, "forget", lambda name, item: ring.pop((name, item), None))
    monkeypatch.setattr(key_places, "_known", {})
    monkeypatch.setattr(key_places, "_failed", {})

    root = tmp_path / "data"
    env_file = tmp_path / "user.env"
    secret = (
        "my-long-owner-passphrase-2026-secret"
        if as_passphrase
        else base64.urlsafe_b64encode(secrets.token_bytes(32)).decode("ascii")
    )
    env_file.write_text(
        f"# owner config\nJARVIS_SECRET_KEY={secret}\nJARVIS_PORT=8080\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("JARVIS_HOME", str(root))
    monkeypatch.delenv("JARVIS_SECRET_KEY", raising=False)
    monkeypatch.delenv("NERVA_SECRET_KEY", raising=False)
    monkeypatch.setattr(env_provenance, "_HUB_LOADED", None)
    monkeypatch.setattr(
        env_provenance,
        "hub_env_files",
        lambda environ: [(env_provenance.USER_ENV, "the user's .env", env_file)],
    )
    monkeypatch.setattr(env_provenance, "profile_env_file", lambda environ: env_file)

    for rel in ("security/secrets.enc", "providers/cipher.json"):
        SecretStore(root / rel).set("token", f"secret-in-{rel}")

    assert key_places.status(root)["place"] == "environment"

    moved = key_places.to_keychain(root)
    assert moved["place"] == "keychain" and moved["plain"] is False
    assert secret not in env_file.read_text(encoding="utf-8")
    assert "JARVIS_PORT=8080" in env_file.read_text(encoding="utf-8")
    assert len(ring) == 1

    # Fresh process reading through the keychain opens every store without JARVIS_SECRET_KEY.
    monkeypatch.setattr(key_places, "_known", {})
    for rel in ("security/secrets.enc", "providers/cipher.json"):
        assert SecretStore(root / rel).get("token") == f"secret-in-{rel}"

    # An external process-environment JARVIS_SECRET_KEY is still refused.
    monkeypatch.setenv("JARVIS_SECRET_KEY", secret)
    with pytest.raises(KeychainError, match="NERVA_SECRET_KEY gives the key"):
        key_places.to_keychain(root)


@pytest.mark.asyncio
@pytest.mark.parametrize("strict_mode", ["ask", "off"])
async def test_approving_kernel_receipt_request_under_ask_or_off_warns_before_decision(
    tmp_path, monkeypatch, strict_mode
):
    monkeypatch.setenv("JARVIS_HOME", str(tmp_path))
    monkeypatch.setenv("JARVIS_ACTION_KERNEL", "1")
    monkeypatch.setattr(settings_db, "DB_PATH", tmp_path / "settings.db")
    monkeypatch.setattr(settings_db, "_initialized", False)
    settings_db.init_db(force=True)
    settings_db.put_category("autonomy", {"mode": strict_mode})

    queue = TaskQueue(str(tmp_path / "autonomy.db")).initialize()
    worker = AutonomyWorker(queue, policy=AutonomyPolicy(mode=strict_mode))
    orch = SimpleNamespace(
        autonomy=worker,
        autonomy_queue=queue,
        action_approvals=None,
        get_setting=lambda k, d=None: strict_mode if k == "autonomy.mode" else d,
    )
    task_id = worker.govern_enqueue(
        "jarvis",
        "toolrpc.terminal_run",
        "Run build check",
        payload={"tool": "terminal_run", "args": {"command": "echo ok"}},
        risk_tier=3,
        autonomy_level="ask",
    )
    assert queue.get(task_id).status == "blocked"

    # 1. HTTP decision route (used by `nerva approvals accept` and the Decisions page):
    monkeypatch.setattr(autonomy_routes, "get_orch", lambda: orch)
    app = FastAPI()
    app.include_router(autonomy_routes.router)
    app.dependency_overrides[admin_guard] = lambda: None
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        refused = await client.post(
            f"/autonomy/tasks/{task_id}/decision", json={"action": "accept"}
        )
        assert refused.status_code == 409, refused.text
        body = refused.json()
        assert body["reason"] == "approval_mode_blocks_execution"
        assert f"approval mode is {strict_mode}" in body["detail"]
        assert "auto" in body["detail"]
    # The task was NOT consumed or failed — it stays waiting for the owner!
    assert queue.get(task_id).status == "blocked"

    # 2. Chat `/approve <id> <code>`:
    owner = Principal(channel="telegram", sender="42", chat="42", admin=True, scope="dm")
    shown = await approve_command(
        SimpleNamespace(name="approve", args=str(task_id), orch=orch, principal=owner)
    )
    import re

    code = re.search(rf"/approve {task_id} ([0-9a-f]{{6}})", shown).group(1)
    chat_reply = await approve_command(
        SimpleNamespace(
            name="approve", args=f"{task_id} {code}", orch=orch, principal=owner
        )
    )
    assert f"approval mode is {strict_mode}" in chat_reply
    assert "auto" in chat_reply
    assert queue.get(task_id).status == "blocked"

    # 3. Switching to `auto` lets the exact same waiting request be approved!
    settings_db.put_category("autonomy", {"mode": "auto"})
    worker.policy.mode = "auto"
    approved_reply = await approve_command(
        SimpleNamespace(
            name="approve", args=f"{task_id} {code}", orch=orch, principal=owner
        )
    )
    assert "Approved request" in approved_reply
    assert queue.get(task_id).status == "approved"
    queue.close()


def test_adding_nerva_audit_key_later_transitions_mediated_chain_and_catches_tampering(
    tmp_path, monkeypatch
):
    data_root = tmp_path / "data"
    key_dir = tmp_path / "keys"
    data_root.mkdir()
    key_dir.mkdir()
    monkeypatch.setenv("JARVIS_HOME", str(data_root))
    monkeypatch.setenv("JARVIS_KEY_DIR", str(key_dir))
    monkeypatch.setenv("JARVIS_ACTION_KERNEL", "1")
    monkeypatch.setenv("JARVIS_TASK_MEDIATION", "enforce")
    monkeypatch.delenv("JARVIS_AUDIT_KEY", raising=False)

    head_path = data_root / "security" / "task_mediation_head.json"
    db_path = str(data_root / "autonomy.db")

    def _boot_queue():
        ilog = IntentLog(data_root / "security" / "intent_log.json")
        signer = DetachedHMACSigner(ilog.sign_detached)
        legacy = tuple(DetachedHMACSigner(fn) for fn in ilog.previous_file_signers())
        q = TaskQueue(
            db_path,
            mediation_mode="enforce",
            mediation_signer=signer,
            mediation_legacy_signers=legacy,
            mediation_head_anchor=make_task_mediation_anchor(head_path),
            mediation_scope="*",
            mediation_policy_revision="nerva.action.v1",
        ).initialize()
        w = AutonomyWorker(
            q,
            policy=AutonomyPolicy(mode="auto"),
            kernel=lambda _action: Decision(Verdict.QUEUE, tier=3, reason="ask owner"),
            mediation_signer=signer,
        )
        w.bind_mediation(
            lambda _action: Decision(Verdict.QUEUE, tier=3, reason="ask owner"),
            signer,
        )
        return q, w

    # Phase 1: Installation runs with NERVA_TASK_MEDIATION=enforce and no NERVA_AUDIT_KEY.
    q1, w1 = _boot_queue()
    t1 = w1.govern_enqueue(
        "jarvis", "checkpoint.restore", "Restore pre-key", payload={"checkpoint_id": 1}, risk_tier=3
    )
    assert t1 > 0 and q1.verified_mediation_stats()["valid"] is True
    audit_log = AuditLogger(data_root / "security" / "audit.db")
    audit_log.log(
        SecurityEvent(
            event_type=SecurityEventType.AUDIT_LOG,
            timestamp=1000.0,
            findings=[],
            content_preview="before audit key",
            action_taken="pre_key",
        )
    )
    audit_log._conn.close()
    q1.close()

    # Phase 2: Owner sets NERVA_AUDIT_KEY on the existing mediated installation!
    monkeypatch.setenv("JARVIS_AUDIT_KEY", "owner-strong-audit-secret-key-2026")
    pf = mediation_preflight.preflight(
        {
            "JARVIS_TASK_MEDIATION": "enforce",
            "JARVIS_ACTION_KERNEL": "1",
            "JARVIS_KEY_DIR": str(key_dir),
            "JARVIS_AUDIT_KEY": "owner-strong-audit-secret-key-2026",
        },
        data_root,
    )
    assert pf.judged is True

    q2, w2 = _boot_queue()
    assert q2.verified_mediation_stats()["valid"] is True
    events = q2.mediation_events()
    assert any(ev["outcome"] == "key_epoch" for ev in events)
    t2 = w2.govern_enqueue(
        "jarvis", "checkpoint.restore", "Restore post-key", payload={"checkpoint_id": 2}, risk_tier=3
    )
    assert t2 > t1 and q2.verified_mediation_stats()["valid"] is True
    audit_keyed = AuditLogger(data_root / "security" / "audit.db")
    audit_keyed.log(
        SecurityEvent(
            event_type=SecurityEventType.AUDIT_LOG,
            timestamp=1001.0,
            findings=[],
            content_preview="with audit key",
            action_taken="with_key",
        )
    )
    assert audit_keyed.chain_status()["valid"] is True
    audit_keyed._conn.close()
    q2.close()

    # Phase 3: Owner accidentally removes NERVA_AUDIT_KEY -> fails closed with actionable
    # instructions WITHOUT destroying the stored signature on disk!
    monkeypatch.delenv("JARVIS_AUDIT_KEY", raising=False)
    q3, w3 = _boot_queue()
    with pytest.raises(TaskQueueError, match="restore the NERVA_AUDIT_KEY"):
        w3.govern_enqueue(
            "jarvis", "checkpoint.restore", "Without key", payload={"checkpoint_id": 3}, risk_tier=3
        )
    audit_missing = AuditLogger(data_root / "security" / "audit.db")
    status_missing = audit_missing.chain_status()
    assert status_missing["valid"] is False
    assert "restore JARVIS_AUDIT_KEY" in status_missing["reason"]
    audit_missing._conn.close()
    q3.close()

    # Phase 4: Putting NERVA_AUDIT_KEY back recovers the chain cleanly!
    monkeypatch.setenv("JARVIS_AUDIT_KEY", "owner-strong-audit-secret-key-2026")
    q4, w4 = _boot_queue()
    assert q4.verified_mediation_stats()["valid"] is True
    t4 = w4.govern_enqueue(
        "jarvis", "checkpoint.restore", "Recovered", payload={"checkpoint_id": 4}, risk_tier=3
    )
    assert t4 > t2

    # Phase 5: Tampering with a pre-key event breaks the SHA-256 chain into key_epoch and is caught!
    q4._conn.execute(
        "UPDATE task_mediation_events SET occurred_at_ms = occurred_at_ms + 1 WHERE sequence = 1"
    )
    q4._conn.commit()
    assert q4.verified_mediation_stats()["valid"] is False
    q4.close()
