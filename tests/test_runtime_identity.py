"""SW-01. Compare boot and disk without disclosing profile paths or guessing a build."""

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from agents.core import support_bundle
from agents.core.routers import status


def test_runtime_guard_and_changed_checkout(tmp_path, monkeypatch):
    root = tmp_path / "private-home"
    git = root / ".git"
    git.mkdir(parents=True)
    head = git / "HEAD"
    head.write_text("a" * 40, encoding="ascii")
    hud = root / "agents/web/v2"
    (hud / "assets").mkdir(parents=True)
    (hud / "assets/index-Z_1.js").touch()
    (hud / "index.html").write_text(
        '<script type="module" crossorigin src="./assets/index-Z_1.js"></script>', encoding="utf-8"
    )
    monkeypatch.setattr(status, "_ROOT", root)
    monkeypatch.setattr(status, "_STARTUP_REVISION", support_bundle.checkout_revision(root))
    app = FastAPI()
    app.state.runtime_profile = ("studio", "named")
    app.include_router(status.router)

    def deny():
        raise HTTPException(401)

    app.dependency_overrides[status.user_guard] = deny
    with TestClient(app) as client:
        assert client.get("/api/status/runtime").status_code == 401
        app.dependency_overrides[status.user_guard] = lambda: None
        assert client.get("/api/status/runtime").json()["checkout_revision"] == "a" * 12
        head.write_text("b" * 40, encoding="ascii")
        response = client.get("/api/status/runtime")
        assert "no-store" in response.headers["cache-control"]
        assert response.json() == {
            "startup_revision": "a" * 12,
            "checkout_revision": "b" * 12,
            "hud_entry": "index-Z_1.js",
            "profile": "studio",
            "scope": "named",
        }
        (hud / "assets/index-Z_1.js").unlink()
        assert client.get("/api/status/runtime").json()["hud_entry"] is None


def test_unknown_build_is_neither_a_match_nor_arbitrary_text(tmp_path):
    assert support_bundle.checkout_revision(tmp_path) is None
    git = tmp_path / ".git"
    git.mkdir()
    head = git / "HEAD"
    for bad in ("private value", "ref: ../private", "a" * 12, "0" * 40 + "secret"):
        head.write_text(bad, encoding="utf-8")
        assert support_bundle.checkout_revision(tmp_path) is None
    head.write_text("ref: refs/heads/main", encoding="ascii")
    (git / "packed-refs").write_text("f" * 40 + " refs/heads/main\n", encoding="ascii")
    assert support_bundle.checkout_revision(tmp_path) == "f" * 12
    (tmp_path / "index.html").write_text(
        '<script type="module" src="https://example.invalid/assets/index-abc.js"></script>',
        encoding="utf-8",
    )
    assert status._hud_entry(tmp_path) is None


def test_linked_checkout_reports_its_own_revision(tmp_path):
    common = tmp_path / "repo/.git"
    private = common / "worktrees/linked"
    private.mkdir(parents=True)
    (common / "HEAD").write_text("a" * 40, encoding="ascii")
    (private / "commondir").write_text("../..", encoding="ascii")
    (private / "HEAD").write_text("ref: refs/heads/topic", encoding="ascii")
    (common / "refs/heads").mkdir(parents=True)
    (common / "refs/heads/topic").write_text("b" * 40, encoding="ascii")
    (tmp_path / ".git").write_text("gitdir: repo/.git/worktrees/linked", encoding="ascii")
    assert support_bundle.checkout_revision(tmp_path) == "b" * 12
    assert support_bundle.checkout_revision(common.parent) == "a" * 12


@pytest.mark.parametrize(("env", "expected"), [
    ({}, ("default", "default")),
    ({"JARVIS_HOME": "private"}, ("default", "custom")),
    ({"JARVIS_MEMORY_DIR": "private"}, ("default", "custom")),
    ({"JARVIS_USER_HOME": "private"}, ("default", "custom")),
    ({"JARVIS_PROFILE": "studio", "JARVIS_HOME": "private"}, ("studio", "named")),
    ({"JARVIS_PROFILE": "../invalid"}, (None, None)),
])
def test_profile_scope_never_exposes_root(env, expected):
    assert status.profile_scope(env) == expected
