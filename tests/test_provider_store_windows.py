"""Cross-platform proof for the signed provider package store, consent, and vault (F08b)."""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import pytest

from agents.core.acquisition.managed_signing import ManagedSigningKeyStore
from agents.core.acquisition.sandbox_profile import AcquisitionSandboxProfile
from agents.core.kernel import Decision, Verdict
from agents.core.llm.providers import ProviderProfile, lifecycle_gates
from agents.core.llm.providers.credentials import ProviderCredentialStore, credential_binding
from agents.core.llm.providers.packages import ProviderPackageError, ProviderPackageStore
from tests.private_file_permissions import assert_private_file, let_other_accounts_write


def _make_dir_link(link: Path, target: Path) -> None:
    if os.name == "nt":
        done = subprocess.run(
            ["cmd", "/c", "mklink", "/J", str(link), str(target)],
            capture_output=True,
            text=True,
            check=False,
        )
        assert done.returncode == 0, done.stdout + done.stderr
    else:
        link.symlink_to(target, target_is_directory=True)


def _candidate(tmp_path: Path) -> Path:
    pkg = tmp_path / "candidate"
    pkg.mkdir()
    (pkg / "provider.json").write_text(
        json.dumps({"schema_version": 1, "id": "example", "aliases": []}),
        encoding="utf-8",
    )
    (pkg / "main.py").write_bytes(
        b"def register_provider():\n    return {'id': 'example', 'hooks': []}\n"
    )
    (pkg / "assets").mkdir()
    (pkg / "assets" / "prompt.txt").write_bytes(b"synthetic\n")
    return pkg


def _store(tmp_path: Path, monkeypatch) -> ProviderPackageStore:
    monkeypatch.setenv("JARVIS_ACTION_KERNEL", "1")
    signing = ManagedSigningKeyStore(tmp_path / "signing")
    signing.provision(key_id="owner", version=1, key=b"s" * 32)
    return ProviderPackageStore(
        tmp_path / "store",
        signing=signing,
        authorizer=lambda _action: Decision(Verdict.GRANT, tier=3),
        enabled=lambda: True,
        owner_authorizer=lambda _proposal_id, _record, _actor: True,
    )


def test_stage_promote_revoke_and_credential_vault_roundtrip(tmp_path: Path, monkeypatch):
    pkg = _candidate(tmp_path)
    store = _store(tmp_path, monkeypatch)
    staged = store.stage(
        pkg,
        profile=ProviderProfile(
            id="example",
            display_name="Example",
            backend_kind="openai-compatible",
            auth_type="bearer",
            default_base_url="https://synthetic.invalid/v1",
            is_user_defined=True,
        ),
        hooks=("prepare_messages",),
        source="user",
        home="owner-home",
        sandbox_profile=AcquisitionSandboxProfile(image="python@sha256:" + "a" * 64),
    )
    assert_private_file(store.path)
    proposal = store.propose(staged.artifact_id)
    store.decide(proposal, approved=True, actor="owner", permanent=True)
    with lifecycle_gates.exclusive(tmp_path / "lifecycle-root", staged.provider_id):
        promoted = store.promote(proposal)
    runnable = store.require_runnable(
        "example", expected_hash=promoted.package_hash, home="owner-home"
    )
    binding = credential_binding(runnable, "owner-home")
    vault = ProviderCredentialStore(tmp_path / "credentials")
    assert vault.put(binding, "synthetic-secret-token") == {"configured": True, "generation": 1}
    assert_private_file(vault.path(binding))
    assert_private_file(vault.anchor_path(binding))
    assert vault.read(binding, 1) == "synthetic-secret-token"
    store.revoke("example")
    with pytest.raises(ProviderPackageError):
        store.require_runnable("example", home="owner-home")


def test_store_refuses_non_private_parent_directory(tmp_path: Path):
    unsafe = tmp_path / "unsafe"
    unsafe.mkdir()
    unsafe.chmod(0o777)
    let_other_accounts_write(unsafe)
    signing = ManagedSigningKeyStore(tmp_path / "signing")
    with pytest.raises(ProviderPackageError):
        ProviderPackageStore(unsafe / "store", signing=signing)
    assert not (unsafe / "store").exists()


def test_store_and_snapshot_refuse_directory_link_or_junction(tmp_path: Path, monkeypatch):
    real_target = tmp_path / "real"
    real_target.mkdir()
    linked_root = tmp_path / "linked-store"
    _make_dir_link(linked_root, real_target)
    signing = ManagedSigningKeyStore(tmp_path / "signing")
    signing.provision(key_id="owner", version=1, key=b"s" * 32)
    with pytest.raises(ProviderPackageError):
        ProviderPackageStore(linked_root, signing=signing)

    pkg = _candidate(tmp_path)
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "secret.txt").write_bytes(b"outside")
    _make_dir_link(pkg / "escaped", outside)
    store = _store(tmp_path, monkeypatch)
    with pytest.raises(ProviderPackageError):
        store.stage(
            pkg,
            profile=ProviderProfile(
                id="example",
                display_name="Example",
                backend_kind="openai-compatible",
                is_user_defined=True,
            ),
            hooks=(),
            source="user",
            home="owner-home",
            sandbox_profile=AcquisitionSandboxProfile(image="python@sha256:" + "a" * 64),
        )


def test_lifecycle_gate_rejects_concurrent_exclusive_lease(tmp_path: Path):
    root = tmp_path / "providers"
    with lifecycle_gates.exclusive(root, "example"):
        with pytest.raises(lifecycle_gates.LifecycleBusy):
            lifecycle_gates.acquire(root, "example", exclusive=True)
        with pytest.raises(lifecycle_gates.LifecycleBusy):
            lifecycle_gates.acquire(root, "example", exclusive=False)
