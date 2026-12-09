import os
import sqlite3
import threading
from concurrent.futures import ThreadPoolExecutor

import pytest
from pydantic import ValidationError

from agents.core.skills.marketplace import SkillMarketplace, StaleMarketplaceRevision
from agents.core.skills.skill_history import SkillHistory


def market(tmp_path, *, history=False):
    return SkillMarketplace(skills_dir=tmp_path / "skills", db_path=tmp_path / "market.db",
                            history=SkillHistory(tmp_path / "hist.json") if history else None)


def publish(m, version, body):
    path = m.skills_dir / "source"
    path.mkdir(exist_ok=True)
    (path / "SKILL.md").write_text(f"# foo\n> description\n**Version:** {version}\n", encoding="utf-8")
    (path / "main.py").write_text(body, encoding="utf-8")
    m.publish_skill("source")


def test_versions_guards_and_selected_rollback(tmp_path):
    m = market(tmp_path, history=True)
    publish(m, "1.0", "one")
    first = m.versions_view("foo")["current"]
    assert first["version"] == "1.0" and len(first["sha256"]) == 64
    assert first["review_status"] == "pending"
    m.set_review_status("foo", "approved", expected_revision=first["revision"])
    approved = m.versions_view("foo")["current"]
    assert approved["revision"] != first["revision"]
    with pytest.raises(StaleMarketplaceRevision):
        m.set_review_status("foo", "rejected", expected_revision=first["revision"])
    publish(m, "2.0", "two")
    publish(m, "3.0", "three")
    versions = m.versions_view("foo")
    assert [v["version"] for v in versions["archived"]] == ["2.0", "1.0"]
    with pytest.raises(StaleMarketplaceRevision):
        m.restore_prior_package("foo", expected_revision=approved["revision"],
                                target_revision=versions["archived"][1]["revision"])
    selected = versions["archived"][1]
    m.restore_prior_package("foo", expected_revision=versions["current"]["revision"],
                            target_revision=selected["revision"])
    after = m.versions_view("foo")
    assert after["current"]["revision"] == selected["revision"]
    assert {v["version"] for v in after["archived"]} == {"2.0", "3.0"}
    assert m.history_view("foo")["current_version"] == "1.0"
    assert m.history_view("foo")["rollback_target"] == "3.0"
    m.install_skill("foo", expected_revision=selected["revision"])
    assert (m.skills_dir / "foo" / "main.py").read_text(encoding="utf-8") == "one"


def test_guarded_install_requires_approval_and_exact_revision(tmp_path, monkeypatch):
    monkeypatch.delenv("JARVIS_REQUIRE_REVIEWED_SKILLS", raising=False)
    m = market(tmp_path)
    publish(m, "1.0", "one")
    pending = m.versions_view("foo")["current"]["revision"]
    with pytest.raises(PermissionError):
        m.install_skill("foo", expected_revision=pending)
    m.set_review_status("foo", "approved", expected_revision=pending)
    with pytest.raises(StaleMarketplaceRevision):
        m.install_skill("foo", expected_revision=pending)
    approved = m.versions_view("foo")["current"]["revision"]
    assert m.install_skill("foo", expected_revision=approved)
    publish(m, "2.0", "two")
    with pytest.raises(StaleMarketplaceRevision):
        m.install_skill("foo", expected_revision=approved)
    assert (m.skills_dir / "foo" / "main.py").read_text(encoding="utf-8") == "one"


def test_same_version_distinct_revisions_and_keep_unchosen_archive(tmp_path, monkeypatch):
    import agents.core.skills.marketplace as module
    monkeypatch.setattr(module, "_VERSION_KEEP", 2)
    m = market(tmp_path)
    for body in ("one", "two", "three"):
        publish(m, "1.0", body)
    versions = m.versions_view("foo")
    assert len({v["revision"] for v in [versions["current"], *versions["archived"]]}) == 3
    target = versions["archived"][0]
    m.restore_prior_package("foo", expected_revision=versions["current"]["revision"],
                            target_revision=target["revision"])
    after = m.versions_view("foo")
    assert {v["revision"] for v in after["archived"]} == {
        versions["current"]["revision"], versions["archived"][1]["revision"]}
    with sqlite3.connect(m.db_path) as conn:
        assert conn.execute("SELECT count(*) FROM marketplace_skill_versions").fetchone()[0] == 2


def test_guarded_install_serializes_competing_review_writer(tmp_path, monkeypatch):
    m = market(tmp_path)
    other = market(tmp_path)
    publish(m, "1.0", "one")
    pending = m.versions_view("foo")["current"]["revision"]
    m.set_review_status("foo", "approved", expected_revision=pending)
    approved = m.versions_view("foo")["current"]["revision"]
    entered, release = threading.Event(), threading.Event()
    original = m.install_from_zip

    def held_install(*args, **kwargs):
        entered.set()
        assert release.wait(5)
        return original(*args, **kwargs)

    monkeypatch.setattr(m, "install_from_zip", held_install)
    with ThreadPoolExecutor(max_workers=2) as pool:
        installing = pool.submit(m.install_skill, "foo", expected_revision=approved)
        assert entered.wait(5)
        reviewing = pool.submit(other.set_review_status, "foo", "rejected",
                                expected_revision=approved)
        assert not reviewing.done()
        release.set()
        assert installing.result(timeout=10)
        assert reviewing.result(timeout=10)
    assert m.versions_view("foo")["current"]["review_status"] == "rejected"


def test_guarded_install_refuses_aliased_target(tmp_path):
    from agents.core.skills import install_preview

    m = market(tmp_path)
    publish(m, "1.0", "one")
    pending = m.versions_view("foo")["current"]["revision"]
    m.set_review_status("foo", "approved", expected_revision=pending)
    approved = m.versions_view("foo")["current"]["revision"]

    source = m.skills_dir / "source"
    alias = m.skills_dir / "foo"
    if os.name == "nt":
        import _winapi

        _winapi.CreateJunction(str(source), str(alias))
    else:
        alias.symlink_to(source, target_is_directory=True)
    try:
        (source / "keep.txt").write_bytes(b"local edit")
        with pytest.raises(ValueError, match="direct skill folder"):
            install_preview.preview(m, "foo", m.preview_package("foo", approved))
        with pytest.raises(StaleMarketplaceRevision):
            m.install_skill("foo", expected_revision=approved,
                            expected_source=install_preview.source_revision(source))
        assert (source / "keep.txt").read_bytes() == b"local edit"
    finally:
        if os.name == "nt":
            alias.rmdir()
        else:
            alias.unlink()


def test_guarded_body_validation_and_empty_legacy_rollback():
    from agents.core.routers.skills import InstallSkillBody, ReviewSkillBody, RollbackSkillBody

    assert RollbackSkillBody.model_validate({}).model_fields_set == set()
    for model, payload in (
            (RollbackSkillBody, {"expected_revision": "a" * 64}),
            (RollbackSkillBody, {"unexpected": "x"}),
            (InstallSkillBody, {"name": "foo", "expected_revision": "a" * 64}),
            (InstallSkillBody, {"name": "foo", "expected_revision": None}),
            (ReviewSkillBody, {"name": "foo", "status": "approved", "expected_revision": None}),
            (ReviewSkillBody, {"name": "foo", "status": "approved", "expect_revision": "a" * 64}),
    ):
        with pytest.raises(ValidationError):
            model.model_validate(payload)


def test_admin_routes_bind_guarded_preview_install_review_and_rollback(tmp_path, monkeypatch):
    from types import SimpleNamespace

    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from agents.core.routers import skills as routes
    from agents.core.routers._deps import admin_guard

    m = market(tmp_path)
    publish(m, "1.0", "one")
    publish(m, "2.0", "two")
    app = FastAPI()
    app.include_router(routes.router)
    app.dependency_overrides[admin_guard] = lambda: None
    monkeypatch.setattr(routes, "get_orch", lambda: SimpleNamespace(
        marketplace=m, skills=SimpleNamespace(discover=lambda: None)))
    client = TestClient(app)
    versions = client.get("/api/skills/marketplace/foo/versions").json()
    current, old = versions["current"], versions["archived"][0]
    assert client.post("/api/skills/marketplace/foo/rollback", json={"typo": "x"}).status_code == 422
    assert client.post("/api/skills/marketplace/foo/rollback", json={
        "expected_revision": "0" * 64, "target_revision": old["revision"]}).status_code == 409
    assert client.post("/api/skills/marketplace/install", json={
        "name": "foo", "expected_revision": current["revision"]}).status_code == 422
    preview = client.get("/api/skills/marketplace/foo/install-preview",
                         params={"expected_revision": current["revision"]})
    assert preview.status_code == 200
    assert client.post("/api/skills/marketplace/review", json={
        "name": "foo", "status": "approved", "expected_revision": current["revision"]}).status_code == 200
    assert client.get("/api/skills/marketplace/foo/install-preview",
                      params={"expected_revision": current["revision"]}).status_code == 409
    approved = client.get("/api/skills/marketplace/foo/versions").json()["current"]
    assert client.post("/api/skills/marketplace/install", json={
        "name": "foo", "expected_revision": approved["revision"],
        "expected_source": preview.json()["source_revision"]}).status_code == 200
    assert client.post("/api/skills/marketplace/foo/rollback", json={
        "expected_revision": approved["revision"], "target_revision": old["revision"]}).status_code == 200
    assert client.post("/api/skills/marketplace/foo/rollback", json={}).status_code == 200
