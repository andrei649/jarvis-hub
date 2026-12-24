"""H337 — every procedure of the upstream library has one decision, with a license Nerva may ship and a
reason the owner can read, and the hub follows it."""

import hashlib
import io
import json
import re
import sys
from collections import Counter
from pathlib import Path

import pytest

repo_root = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(repo_root))
sys.path.insert(0, str(repo_root / "agents"))

from agents.cli import nerva  # noqa: E402
from agents.core.security import quarantine  # noqa: E402
from agents.core.skills import hermes_catalog, importer  # noqa: E402
from tests.test_h349_skill_provenance_pin import ADMIN, hub  # noqa: E402,F401
from tests.test_hermes_skill_catalog import owner  # noqa: E402,F401

VENDOR = repo_root / "agents" / "vendor" / "hermes"
CATALOG = {row["slug"]: row for row in json.loads((VENDOR / "SKILLS_CATALOG.json").read_text(encoding="utf-8"))["skills"]}
PINNED = {entry.slug: entry for entry in importer._load_hermes_pin().skills}
HELD = json.loads((repo_root / "agents/core/skills/hermes_selection.json").read_text(encoding="utf-8"))


def test_each_skill_of_both_pins_has_exactly_one_decision_and_a_reason():
    named = Counter(slug for decided in hermes_catalog.DECISIONS for slugs in HELD[decided].values() for slug in slugs)
    assert named.keys() == CATALOG.keys() | PINNED.keys()
    assert [slug for slug, times in named.items() if times > 1] == []
    assert all(re.fullmatch(r"[A-Z].{10,}\.", why) for decided in hermes_catalog.DECISIONS for why in HELD[decided])
    assert set(HELD) == {"format", "decided", *hermes_catalog.DECISIONS}


def test_what_is_offered_can_be_installed_and_what_is_recommended_reaches_the_model():
    for slug, (decided, why) in hermes_catalog.selection().items():
        row = CATALOG.get(slug)
        if decided != "excluded":
            assert row["kind"] == "instruction", slug
        if decided == "recommended":                     # nothing more is needed for it to work
            assert not (row["injection_flags"] or row["required_env"] or row["required_credential_files"]), slug
            assert set(row["platforms"]) == {"linux", "macos", "windows"}, slug
        if "carries programs" in why:
            assert row["reason"] == "carries_code", slug
        if "no longer ships" in why:
            assert row is None and slug in PINNED
        if row and row["injection_flags"] and decided == "available":
            assert "leaves it out of the list" in why or slug == "claude-code", slug


def test_every_vendored_skill_says_its_license_and_nerva_may_ship_it():
    apache = set()
    for slug, row in CATALOG.items():
        assert row["license"] in ("MIT", "Apache-2.0"), slug
        if row["kind"] != "instruction":
            continue
        text = (VENDOR / row["path"] / "SKILL.md").read_text(encoding="utf-8")
        head = text.split("\n---", 1)[0]
        assert re.search(rf"^license:\s*[\"']?{re.escape(row['license'])}[\"']?\s*$", head, re.M), slug
        for name in ("LICENSE", "LICENSE.txt"):
            own = VENDOR / row["path"] / name
            if own.exists():                             # its own terms are the ones it declares
                assert "MIT License" in own.read_text(encoding="utf-8") and row["license"] == "MIT", slug
        apache |= {slug} if row["license"] == "Apache-2.0" else set()
    notice = (VENDOR / "NOTICE.md").read_text(encoding="utf-8")
    assert apache and all(f"`{slug}`" in notice for slug in apache)
    assert "Apache License" in (repo_root / "LICENSE").read_text(encoding="utf-8")


def test_the_two_pins_agree_on_what_is_the_same_text_and_the_guide_counts_them():
    both = CATALOG.keys() & PINNED.keys()
    same = {slug for slug in both if PINNED[slug].content_sha256
            == next(file["sha256"] for file in CATALOG[slug]["files"] if file["path"] == "SKILL.md")}
    for slug in same:
        if CATALOG[slug]["kind"] == "instruction":
            held = (VENDOR / CATALOG[slug]["path"] / "SKILL.md").read_bytes()
            assert hashlib.sha256(held).hexdigest() == PINNED[slug].content_sha256
    count = {decided: sum(map(len, HELD[decided].values())) for decided in hermes_catalog.DECISIONS}
    guide = (repo_root / "docs/hermes/ADOPT_LANE.md").read_text(encoding="utf-8")
    assert f"{len(both) - len(same)} of the {len(both)} changed upstream" in guide
    assert f"the {len(CATALOG)} of the" in guide and f"the {len(PINNED.keys() - CATALOG.keys())} that only" in guide
    for decided, number in count.items():
        assert f"| `{decided}` | {number} |" in guide


@pytest.mark.parametrize("slug", ["pinggy-tunnel", "obliteratus"])
def test_an_excluded_skill_is_not_installed_from_the_catalog(owner, slug):  # noqa: F811
    reply = owner.client.post("/skills/import", json={"source": "hermes-catalog", "skill": slug}, headers=ADMIN)
    assert reply.status_code == 422 and reply.json()["reason"] == "excluded"
    assert HELD["excluded"] and hermes_catalog.decision(slug)[1] in json.dumps(reply.json())
    assert not (owner.home / slug).exists()


def test_the_upstream_pdf_skill_stays_outside_both_imports(owner, monkeypatch):  # noqa: F811
    """Nerva's own Workspace reads and cites PDF scans (tests/test_workspace_ocr.py)."""
    monkeypatch.setattr(owner.orch.skill_importer, "import_from_hermes",
                        lambda *_a, **_k: pytest.fail("the network was asked"), raising=False)
    for source, status, words in (("hermes-catalog", 422, "carries code, which the catalog does not install"),
                                  ("hermes", 404, "not found in hermes")):
        reply = owner.client.post("/skills/import", json={"source": source, "skill": "pdf"}, headers=ADMIN)
        assert (reply.status_code, words in reply.json()["error"]) == (status, True), reply.text
    assert not (owner.home / "pdf").exists()
    assert hermes_catalog.decision("pdf")[0] == "excluded"
    assert not (VENDOR / CATALOG["pdf"]["path"]).exists()


def test_the_remote_import_follows_the_same_decision_before_it_asks_the_network(owner, monkeypatch):  # noqa: F811
    monkeypatch.setattr(owner.orch.skill_importer, "import_from_hermes",
                        lambda *_a, **_k: pytest.fail("the network was asked"), raising=False)
    reply = owner.client.post("/skills/import", json={"source": "hermes", "skill": "notion"}, headers=ADMIN)
    assert reply.status_code == 422 and reply.json()["reason"] == "excluded"
    rows = {row["slug"]: row for row in owner.client.get("/skills/hermes/catalog", headers=ADMIN).json()["skills"]}
    assert rows["notion"]["decision"] == "excluded" and "no longer ships" in rows["notion"]["why"]
    assert rows["spike"]["decision"] == "recommended"


def test_the_library_lists_the_recommended_ones_first_and_the_command_can_show_only_them(owner):  # noqa: F811
    listed = owner.client.get("/skills/imported", headers=ADMIN).json()["hermes_catalog"]
    order = [row["decision"] for row in listed["skills"]]
    assert order == sorted(order, key=hermes_catalog.DECISIONS.index)
    assert listed["decisions"]["recommended"] == order.count("recommended") == 14
    row = next(row for row in listed["skills"] if row["slug"] == "obsidian")
    installed = owner.client.post("/skills/import", json={"source": "hermes-catalog", "skill": "obsidian"}, headers=ADMIN)
    assert row["installable"] and installed.status_code == 200, installed.text

    class Client:
        def get(self, path):
            return owner.client.get(path, headers=ADMIN).json()

    out = io.StringIO()
    ctx = nerva.Context(environ={}, out=out, err=io.StringIO(), client_factory=lambda _env: Client())
    assert nerva.main(["skills", "catalog", "--recommended"], context=ctx) == 0
    said = out.getvalue()
    assert said.count("recommended: ") == 14 and "14 shown" in said and "mlops" not in said
    assert re.search(r"installed\s+note-taking/obsidian", said)


def test_nothing_recommended_reads_as_an_instruction_to_a_model():
    for slugs in HELD["recommended"].values():
        for slug in slugs:
            text = (VENDOR / CATALOG[slug]["path"] / "SKILL.md").read_text(encoding="utf-8")
            assert quarantine.detect_injection_normalized(text) == [], slug
