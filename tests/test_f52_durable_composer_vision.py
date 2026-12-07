"""F52 (B01): Durable local chat image attachment retention across hub restarts + delete & purge."""

from __future__ import annotations

import base64
import os
import stat
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from agents import web
from agents.core import data_purge, retention
from agents.core.llm.vision_history import ActiveImageHistory, ActiveImageUnavailable
from agents.core.memory import conversation, persistence
from agents.core.memory.conversation import ConversationMemory
from tests.test_composer_vision import PNG


def _png_bytes() -> bytes:
    return base64.b64decode(PNG.partition(",")[2])


@pytest.mark.asyncio
async def test_durable_active_images_survive_hub_restart_and_resume_without_leaking_to_transcript(
    monkeypatch, tmp_path
):
    monkeypatch.setenv("JARVIS_HOME", str(tmp_path))
    monkeypatch.setattr(conversation, "MEMORY_DIR", tmp_path)
    monkeypatch.setattr(persistence, "MEMORY_DIR", tmp_path)

    raw_png = _png_bytes()
    hub1 = ConversationMemory(persist=True)
    await hub1.new_session("session_first")
    await hub1.add_turn(
        "session_first",
        "user",
        "What is on this invoice?\n[1 image attached]",
        media={"kind": "image", "count": 1, "model": "llava", "backend": "ollama", "local": True},
    )
    await hub1.add_turn("session_first", "assistant", "Total is 118 EUR.", agent_id="jarvis")
    inst1 = hub1.active_image_instance("session_first")
    assert inst1 is not None
    handle1 = hub1.active_images.remember(
        "session_first",
        inst1,
        "jarvis",
        "What is on this invoice?",
        "Total is 118 EUR.",
        [raw_png],
    )
    assert isinstance(handle1, str)

    # Create a second newer session so session_first must be loaded via resume_session() on restart.
    await hub1.new_session("session_latest")
    await hub1.add_turn("session_latest", "user", "Check this chart.\n[1 image attached]")
    await hub1.add_turn("session_latest", "assistant", "Sales grew 12%.", agent_id="jarvis")
    inst_latest = hub1.active_image_instance("session_latest")
    handle_latest = hub1.active_images.remember(
        "session_latest",
        inst_latest,
        "jarvis",
        "Check this chart.",
        "Sales grew 12%.",
        [raw_png],
    )
    assert isinstance(handle_latest, str)

    vision_dir = tmp_path / "composer_vision"
    assert vision_dir.is_dir()
    meta_file = vision_dir / f"{handle1}.json"
    blob_file = vision_dir / f"{handle1}.0.img"
    assert meta_file.is_file() and blob_file.is_file()
    if os.name != "nt":
        assert stat.S_IMODE(vision_dir.stat().st_mode) == 0o700
        assert stat.S_IMODE(meta_file.stat().st_mode) == 0o600
        assert stat.S_IMODE(blob_file.stat().st_mode) == 0o600

    # Transcript files must never contain raw or base64 image bytes.
    snapshot_bytes = (tmp_path / "session_first.json").read_bytes()
    assert raw_png not in snapshot_bytes
    assert b"data:image/" not in snapshot_bytes

    # Simulate full hub restart: brand-new ConversationMemory(persist=True) instance.
    hub2 = ConversationMemory(persist=True)
    latest_inst2 = hub2.active_image_instance("session_latest")
    assert latest_inst2 == inst_latest
    latest_rows = hub2.active_images.list(
        "session_latest", latest_inst2, "jarvis", include_metadata=True
    )
    assert len(latest_rows) == 1
    assert latest_rows[0]["handle"] == handle_latest
    assert latest_rows[0]["persisted"] is True
    assert latest_rows[0]["byte_size"] == len(raw_png)
    assert isinstance(latest_rows[0]["retained_until"], str)

    # Resume the earlier conversation after restart and verify its image bytes are still selectable.
    assert await hub2.resume_session("session_first") is True
    resumed_inst = hub2.active_image_instance("session_first")
    assert resumed_inst == inst1
    turns = hub2.active_images.resolve_turns("session_first", resumed_inst, "jarvis", [handle1])
    assert len(turns) == 1
    assert turns[0].question == "What is on this invoice?"
    assert turns[0].answer == "Total is 118 EUR."
    assert turns[0].images == (raw_png,)

    # Explicit conversation clear deletes the on-disk handle and rotates instance on session ID reuse.
    await hub2.clear("session_first")
    assert not meta_file.exists() and not blob_file.exists()
    await hub2.new_session("session_first")
    rotated_inst = hub2.active_image_instance("session_first")
    assert rotated_inst != inst1
    with pytest.raises(ActiveImageUnavailable):
        hub2.active_images.resolve("session_first", rotated_inst, "jarvis", [handle1])


def test_delete_single_and_bulk_active_image_endpoints_enforce_owner_auth_and_session_scope(
    monkeypatch, tmp_path
):
    monkeypatch.setenv("JARVIS_HOME", str(tmp_path))
    monkeypatch.setattr(conversation, "MEMORY_DIR", tmp_path)
    monkeypatch.setattr(persistence, "MEMORY_DIR", tmp_path)

    memory = ConversationMemory(persist=True)
    memory.sessions["sess_a"] = []
    memory.sessions["sess_b"] = []
    inst_a = memory.active_image_instance("sess_a")
    inst_b = memory.active_image_instance("sess_b")
    raw_png = _png_bytes()

    h1 = memory.active_images.remember("sess_a", inst_a, "jarvis", "First shot", "Ans 1", [raw_png])
    h2 = memory.active_images.remember("sess_a", inst_a, "jarvis", "Second shot", "Ans 2", [raw_png])
    h3 = memory.active_images.remember("sess_a", inst_a, "jarvis", "Third shot", "Ans 3", [raw_png])
    h_other_agent = memory.active_images.remember(
        "sess_a", inst_a, "ultron", "Ultron shot", "Ans U", [raw_png]
    )
    h_other_sess = memory.active_images.remember(
        "sess_b", inst_b, "jarvis", "Other session shot", "Ans B", [raw_png]
    )

    orch = SimpleNamespace(
        session_id="sess_a",
        agents={"jarvis": object(), "ultron": object()},
        memory=SimpleNamespace(conversation=memory),
    )
    monkeypatch.setattr(web, "orch", orch)
    monkeypatch.setattr(web, "USER_TOKEN", "f52-user")
    monkeypatch.setattr(web, "ADMIN_TOKEN", "f52-admin")
    monkeypatch.setenv("JARVIS_USER_TOKEN", "f52-user")
    monkeypatch.setenv("JARVIS_ADMIN_TOKEN", "f52-admin")

    owner = TestClient(
        web.app, headers={"X-User-Token": "f52-user", "X-Admin-Token": "f52-admin"}
    )
    user_only = TestClient(web.app, headers={"X-User-Token": "f52-user"})
    try:
        # User-scoped caller cannot delete single or bulk active images.
        assert (
            user_only.delete(
                f"/api/vlm/composer/active-images/{h1}",
                params={"session_id": "sess_a", "agent": "jarvis"},
            ).status_code
            == 401
        )
        assert (
            user_only.delete(
                "/api/vlm/composer/active-images",
                params={"session_id": "sess_a", "agent": "jarvis"},
            ).status_code
            == 401
        )

        # Listing includes durable retention metadata.
        listed = owner.get(
            "/api/vlm/composer/active-images",
            params={"session_id": "sess_a", "agent": "jarvis"},
        )
        assert listed.status_code == 200
        items = listed.json()["images"]
        assert [row["handle"] for row in items] == [h1, h2, h3]
        assert all(row["persisted"] is True and row["byte_size"] == len(raw_png) for row in items)

        # Cross-agent handle cannot be deleted through another agent scope.
        wrong_scope = owner.delete(
            f"/api/vlm/composer/active-images/{h_other_agent}",
            params={"session_id": "sess_a", "agent": "jarvis"},
        )
        assert wrong_scope.status_code == 404

        # Single delete removes h1 from memory and disk.
        deleted_one = owner.delete(
            f"/api/vlm/composer/active-images/{h1}",
            params={"session_id": "sess_a", "agent": "jarvis"},
        )
        assert deleted_one.status_code == 200
        assert deleted_one.json() == {
            "ok": True,
            "deleted": True,
            "handle": h1,
            "session_id": "sess_a",
        }
        assert not (tmp_path / "composer_vision" / f"{h1}.json").exists()
        assert not (tmp_path / "composer_vision" / f"{h1}.0.img").exists()
        assert (
            owner.delete(
                f"/api/vlm/composer/active-images/{h1}",
                params={"session_id": "sess_a", "agent": "jarvis"},
            ).status_code
            == 404
        )

        # Bulk delete clears remaining handles for (sess_a, jarvis) while preserving ultron & sess_b.
        cleared = owner.delete(
            "/api/vlm/composer/active-images",
            params={"session_id": "sess_a", "agent": "jarvis"},
        )
        assert cleared.status_code == 200
        assert cleared.json() == {"ok": True, "session_id": "sess_a", "deleted_count": 2}
        assert (
            owner.get(
                "/api/vlm/composer/active-images",
                params={"session_id": "sess_a", "agent": "jarvis"},
            ).json()["images"]
            == []
        )
        assert len(
            owner.get(
                "/api/vlm/composer/active-images",
                params={"session_id": "sess_a", "agent": "ultron"},
            ).json()["images"]
        ) == 1
        assert len(
            owner.get(
                "/api/vlm/composer/active-images",
                params={"session_id": "sess_b", "agent": "jarvis"},
            ).json()["images"]
        ) == 1
        assert (tmp_path / "composer_vision" / f"{h_other_sess}.0.img").is_file()
    finally:
        owner.close()
        user_only.close()


def test_retention_and_data_purge_clean_durable_composer_vision(monkeypatch, tmp_path):
    monkeypatch.setenv("JARVIS_HOME", str(tmp_path))
    now = [1_000_000.0]
    store = ActiveImageHistory(
        clock=lambda: now[0],
        ttl_seconds=10 * 86400 if False else 7 * 86400,
        storage_dir=tmp_path / "composer_vision",
    )
    raw_png = _png_bytes()
    old_handle = store.remember("s1", "i1", "jarvis", "Old screenshot", "Ans old", [raw_png])
    now[0] += 3 * 86400
    fresh_handle = store.remember("s1", "i1", "jarvis", "Fresh screenshot", "Ans fresh", [raw_png])
    assert old_handle and fresh_handle

    # Retention sweep with artifact_ttl_days=2 prunes the 3-day-old screenshot and keeps the fresh one.
    settings = {"retention.enabled": True, "retention.artifact_ttl_days": 2}
    report = retention.run_retention(
        lambda key, default=None: settings.get(key, default),
        root=tmp_path,
        now=now[0],
    )
    assert report["composer_vision"]["deleted"] == [old_handle]
    assert not (tmp_path / "composer_vision" / f"{old_handle}.json").exists()
    assert (tmp_path / "composer_vision" / f"{fresh_handle}.json").is_file()

    # Full forget-me data purge erases composer_vision completely.
    purge_report = data_purge.purge_data(str(tmp_path), backup_first=False, memory=True)
    assert purge_report["ok"] is True
    assert not (tmp_path / "composer_vision").exists()
