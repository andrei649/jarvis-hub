"""Preview exactly the local files a marketplace replacement would affect."""

import io
import zipfile

import pytest

from agents.core.skills import install_preview
from agents.core.skills.marketplace import SkillMarketplace


def package(**files):
    data = io.BytesIO()
    with zipfile.ZipFile(data, "w") as archive:
        archive.writestr("SKILL.md", "# sample\n> example\n")
        for name, body in files.items():
            archive.writestr(name, body)
    return data.getvalue()


def test_preview_is_read_only_and_binds_the_local_tree(tmp_path):
    market = SkillMarketplace(str(tmp_path / "skills"), str(tmp_path / "registry.db"))
    root = market.skills_dir / "sample"
    content = package(**{"main.py": "new", "docs/note": "extra"})
    first = install_preview.preview(market, "sample", content)
    assert not root.exists() and not first["installed"]
    assert first["added"] == ["SKILL.md", "docs/note", "main.py"]
    root.mkdir()
    assert install_preview.source_revision(root) != first["source_revision"]
    (root / "SKILL.md").write_bytes(b"# sample\n> example\n")
    (root / "main.py").write_bytes(b"old")
    (root / "personal").write_bytes(b"keep private")
    (root / "OWNER_APPROVED_IN_PROCESS").write_bytes(b"marker")
    view = install_preview.preview(market, "sample", content)
    assert view == {
        "installed": True, "source_revision": install_preview.source_revision(root),
        "signature_check": "unverified",
        "added": ["docs/note"], "changed": ["main.py"], "removed": ["personal"], "unchanged": 1,
    }
    assert (root / "personal").read_bytes() == b"keep private"
    (root / "OWNER_APPROVED_IN_PROCESS").unlink()
    after = install_preview.source_revision(root)
    assert after != view["source_revision"]
    (root / "main.py").write_bytes(b"edit")
    assert after != install_preview.source_revision(root)


def test_refuse_wrong_package_and_unreadable_or_oversize_local_tree(tmp_path, monkeypatch):
    from agents.core import archive_safe
    from agents.core.skills import marketplace

    market = SkillMarketplace(str(tmp_path / "skills"), str(tmp_path / "registry.db"))
    with pytest.raises(ValueError):
        install_preview.preview(market, "another", package())
    with monkeypatch.context() as alias:
        alias.setattr(market, "_safe_skill_dir", lambda name: market.skills_dir / "other")
        with pytest.raises(ValueError, match="direct skill folder"):
            install_preview.preview(market, "sample", package())
    root = market.skills_dir / "sample"
    root.mkdir()
    (root / "big").write_bytes(b"1234")
    monkeypatch.setattr(marketplace, "SKILL_PACKAGE_LIMITS", archive_safe.ArchiveLimits(10, 3))
    with pytest.raises(ValueError):
        install_preview.source_revision(root)
    (root / "big").unlink()
    (root / "linked").write_bytes(b"x")
    (root / "other").hardlink_to(root / "linked")
    with pytest.raises(ValueError):
        install_preview.source_revision(root)


def test_restored_signed_instructions_reach_a_new_turn_only_after_install(tmp_path, monkeypatch):
    import secrets

    from agents.core.skills import bundles, loader, slash_load

    monkeypatch.setenv("JARVIS_HOME", str(tmp_path))
    monkeypatch.setenv("JARVIS_USER_HOME", str(tmp_path))
    monkeypatch.setenv("JARVIS_SKILL_SIGNING_KEY", secrets.token_hex(32))
    monkeypatch.setenv("JARVIS_REQUIRE_SIGNED_SKILLS", "1")
    root = tmp_path / "skills"
    monkeypatch.setattr(loader, "SKILLS_DIR", root)
    db = tmp_path / "market.db"
    market = SkillMarketplace(str(root), str(db))
    folder = root / "trial-notes"
    folder.mkdir()
    manifest = folder / "SKILL.md"
    for text in ("First instruction", "Second instruction"):
        manifest.write_bytes(f"# trial-notes\n> Example\n**Version:** 1.0\n\n{text}\n".encode())
        market.publish_skill(folder.name)
        market.approve_skill(folder.name)
    market = SkillMarketplace(str(root), str(db))
    versions = market.versions_view(folder.name)
    rev = versions["archived"][0]["revision"]
    assert market.restore_prior_package(folder.name, expected_revision=versions["current"]["revision"],
                                        target_revision=rev)["ok"]
    data = market.preview_package(folder.name, rev)
    preview = install_preview.preview(market, folder.name, data)
    assert preview["signature_check"] == "verified"
    with monkeypatch.context() as changed_key:
        changed_key.setenv("JARVIS_SKILL_SIGNING_KEY", secrets.token_hex(32))
        assert install_preview.preview(market, folder.name, data)["signature_check"] == "unverified"
        with pytest.raises(PermissionError):
            market.install_skill(folder.name, expected_revision=rev, expected_source=preview["source_revision"])
    assert b"Second instruction" in manifest.read_bytes()
    assert market.install_skill(folder.name, expected_revision=rev, expected_source=preview["source_revision"])
    fresh = loader.SkillLoader()
    fresh.discover()
    invocation = slash_load.resolve("/trial-notes summarize", fresh)
    assert invocation is not None
    token = bundles.bind_turn()
    try:
        assert slash_load.begin_load(invocation, fresh, owner=True, session="trial") is None
        prompt = bundles.turn_block(fresh, "jarvis", session="trial")
        assert "First instruction" in prompt and "Second instruction" not in prompt
    finally:
        bundles.reset_turn(token)
