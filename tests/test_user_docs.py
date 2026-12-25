"""H23.18 — user docs exist, cover the essentials, and are discoverable.

Light guard against bit-rot for USER_GUIDE / FAQ / UPGRADE.
"""

import re
from pathlib import Path

from agents.core.repository_address import REPOSITORY, REPOSITORY_URL
from scripts import gen_package_manifests

REPO = Path(__file__).resolve().parents[1]


def _read(rel: str) -> str:
    return (REPO / rel).read_text(encoding="utf-8")


def test_user_guide_covers_install_run_and_data():
    g = _read("docs/USER_GUIDE.md").lower()
    for topic in ("install", "start", "admin", "model", "127.0.0.1:8080"):
        assert topic in g, f"USER_GUIDE missing: {topic}"


def test_faq_answers_core_privacy_and_update_questions():
    f = _read("docs/FAQ.md").lower()
    assert "leave my machine" in f          # the #1 question
    assert "telemetry" in f
    assert "gpu" in f
    assert "update" in f or "upgrade" in f


def test_upgrade_doc_has_steps_and_migration_note():
    u = _read("docs/UPGRADE.md").lower()
    assert "migration" in u                 # automatic schema migrations
    assert "back up" in u or "backup" in u  # rollback path
    assert "rollback" in u


def test_user_docs_are_discoverable():
    readme = _read("README.md")
    for name in ("USER_GUIDE.md", "FAQ.md", "UPGRADE.md"):
        assert name in readme, f"README does not link {name}"


OFFICIAL = "docs/OFFICIAL_SOURCES.md"


def _workflow_images() -> dict[str, str]:
    """``{image address: tag expression}`` of what the release workflow pushes."""
    owner = REPOSITORY.split("/")[0]
    text = _read(".github/workflows/release.yml").replace("${{ github.repository_owner }}", owner)
    return {tag: image for image, tag in re.findall(r"^\s+(ghcr\.io/\S+?):(\$\{\{.+?\}\})$", text, re.M)}


def test_one_page_names_the_official_download_verify_support_and_security_places():
    page = _read(OFFICIAL)
    sections = dict(re.findall(r"^## (.+?)\n(.*?)(?=^## |\Z)", page, re.M | re.S))
    assert "nothing else is official" in page.lower()
    assert f"<{REPOSITORY_URL}/releases>" in sections["Download"]
    assert "SHA256SUMS" in sections["Verify a download"]
    assert f"<{REPOSITORY_URL}/issues>" in sections["Get help"]
    assert f"<{REPOSITORY_URL}/security/advisories/new>" in sections["Report a security problem"]
    assert "address on the GitHub profile" in " ".join(sections["Report a security problem"].split())   # as SECURITY.md
    # No second home slips in: every web address on the page is in the one repository.
    raw = f"https://raw.githubusercontent.com/{REPOSITORY}/"
    for url in re.findall(r"https?://[^\s<>`)]+", page):
        assert url == REPOSITORY_URL or url.startswith((REPOSITORY_URL + "/", raw)), url
    for target in re.findall(r"\]\(([^)#:]+)\)", page):
        assert (REPO / "docs" / target).is_file(), f"dead link: {target}"


def test_the_first_pages_a_user_opens_link_to_the_official_sources():
    for rel, link in (("README.md", OFFICIAL), ("docs/INSTALL.md", "OFFICIAL_SOURCES.md"),
                      ("SECURITY.md", OFFICIAL), ("docs/RELEASE.md", "OFFICIAL_SOURCES.md")):
        assert f"]({link})" in _read(rel), f"{rel} does not link {OFFICIAL}"


def test_the_official_addresses_are_the_ones_the_release_and_the_installers_use(tmp_path):
    page = _read(OFFICIAL)
    pushed = _workflow_images()
    assert len(pushed) == 2 and len(set(pushed.values())) == 1, pushed
    image = next(iter(pushed.values()))
    for rel in (OFFICIAL, "docs/RELEASE.md"):
        assert set(re.findall(r"ghcr\.io/[\w./-]+", _read(rel))) == {image}, rel
    # The channel names the page explains are the tags the generator hands to the workflow.
    assert "`stable` is the newest full release" in page and gen_package_manifests.channel_for("1.2.3") == "stable"
    assert "`latest` the newest release candidate" in page and gen_package_manifests.channel_for("1.2.3-rc1") == "latest"

    names = ("jarvis-1.2.3.tar.gz", "jarvis-1.2.3.zip")
    (tmp_path / "SHA256SUMS").write_text("".join(f"{'a' * 64}  {name}\n" for name in names), encoding="utf-8")
    out = tmp_path / "packaging"
    assert gen_package_manifests.main(["--dist", str(tmp_path), "--version", "1.2.3", "--out", str(out)]) == 0
    urls = {url for path in out.iterdir() for url in re.findall(r"https://[^\s\"',]+", path.read_text(encoding="utf-8"))
            if "schema" not in url}
    assert urls == {REPOSITORY_URL} | {f"{REPOSITORY_URL}/releases/download/v1.2.3/{name}" for name in names}
    assert "`jarvis-<version>.tar.gz` or `.zip`" in page

    installer = f"https://raw.githubusercontent.com/{REPOSITORY}/main/install.sh"
    for rel in (OFFICIAL, "README.md", "docs/INSTALL.md"):
        assert installer in _read(rel), rel


def test_the_release_guide_says_the_image_is_published_and_both_pages_say_it_is_not_public_yet():
    # The day the owner makes the package public (OWNER_TASKS P10), the pages and this test change together.
    guide = " ".join(_read("docs/RELEASE.md").split())
    assert "Publishing a prebuilt image to a registry" not in guide      # the workflow already does
    assert "each tagged release pushes the image" in guide and "package starts private" in guide
    page = " ".join(_read(OFFICIAL).split())
    assert "cannot be pulled by the public yet" in page and "private until the maintainer makes it public" in page
